from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
import atexit
from dataclasses import asdict
import hashlib
import json
import logging
import multiprocessing
import os
from pathlib import Path
import shutil
from queue import Full, Queue
import tempfile
import threading
from threading import Thread
from typing import Dict, List, Tuple, Optional, Callable

import numpy as np
from tqdm import tqdm

from music_id.config import AUDIO, BUILD, DEBUG, FINGERPRINT, INDEX, MATCH, PEAKS, SPECTROGRAM, load_config, validate_config

load_config()

from music_id.audio import AudioLoadError, get_duration_seconds, load_audio, validate_query_duration
from music_id.fingerprint import extract_fingerprints
from music_id.index_db import FingerprintIndex
from music_id.matcher import MatchResult, match_query
from music_id.utils import ensure_dir, get_index_paths, resolve_path, save_json, scan_audio_files

logger = logging.getLogger(__name__)


class LibraryBuildError(RuntimeError):
    pass


class BuildCancelledError(LibraryBuildError):
    pass


class QueryError(RuntimeError):
    pass


class StaleIndexError(QueryError):
    pass


class EmptyIndexError(RuntimeError):
    pass


def _worker_config_payload() -> Dict[str, Dict]:
    return {
        "AUDIO": asdict(AUDIO),
        "SPECTROGRAM": asdict(SPECTROGRAM),
        "PEAKS": asdict(PEAKS),
        "FINGERPRINT": asdict(FINGERPRINT),
    }


_WORKER_STOP_EVENT = None
_WORKER_SHARD = None
_NUMERIC_THREAD_ENV = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
)


def _limit_numeric_library_threads() -> None:
    """One BLAS thread per process. The pool supplies the parallelism."""
    for name in _NUMERIC_THREAD_ENV:
        os.environ.setdefault(name, "1")
    try:
        from threadpoolctl import threadpool_limits
    except ImportError:
        return
    threadpool_limits(limits=1)


def _worker_cancelled(explicit_event=None) -> bool:
    event = explicit_event if explicit_event is not None else _WORKER_STOP_EVENT
    return bool(event is not None and event.is_set())


def _close_worker_shard() -> None:
    global _WORKER_SHARD
    shard = _WORKER_SHARD
    _WORKER_SHARD = None
    if shard is None:
        return
    try:
        shard.finish_bulk_load(rebuild_indexes=False)
    finally:
        shard.close()


def _initialize_build_worker(
    config_payload: Dict[str, Dict],
    stop_event=None,
    shard_dir: str | None = None,
) -> None:
    global _WORKER_SHARD, _WORKER_STOP_EVENT
    _WORKER_STOP_EVENT = stop_event
    if shard_dir and _WORKER_SHARD is None:
        _WORKER_SHARD = FingerprintIndex(Path(shard_dir) / f"{os.getpid()}.db", mode="build")
        _WORKER_SHARD.begin_bulk_load()
        atexit.register(_close_worker_shard)
    config_objects = {
        "AUDIO": AUDIO,
        "SPECTROGRAM": SPECTROGRAM,
        "PEAKS": PEAKS,
        "FINGERPRINT": FINGERPRINT,
    }
    for object_name, values in config_payload.items():
        config_object = config_objects.get(object_name)
        if config_object is None:
            continue
        for field_name, value in values.items():
            setattr(config_object, field_name, value)


def _process_audio_for_index(audio_path_str: str, stop_event: Optional[threading.Event] = None) -> Dict:
    """
    Worker-side full pipeline:
    read -> preprocess -> fingerprint extraction -> return serializable result.
    """
    _limit_numeric_library_threads()
    validate_config()
    if _worker_cancelled(stop_event):
        raise BuildCancelledError("Library build cancelled before file processing.")
    audio_path = Path(audio_path_str)
    stat = audio_path.stat()
    file_size = int(stat.st_size)
    mtime = float(stat.st_mtime)

    y, sr = load_audio(audio_path, sample_rate=AUDIO.sample_rate)
    if _worker_cancelled(stop_event):
        raise BuildCancelledError("Library build cancelled while loading audio.")
    duration = get_duration_seconds(y, sr)
    _, fingerprints, _ = extract_fingerprints(
        y,
        sr,
        stop_event=stop_event if stop_event is not None else _WORKER_STOP_EVENT,
    )
    if _worker_cancelled(stop_event):
        raise BuildCancelledError("Library build cancelled during fingerprint extraction.")

    if _WORKER_SHARD is not None:
        _WORKER_SHARD.add_song_result_batch(
            [
                {
                    "path": str(audio_path),
                    "file_size": file_size,
                    "mtime": mtime,
                    "duration": float(duration),
                    "fingerprints": fingerprints,
                }
            ]
        )
        return {
            "path": str(audio_path),
            "file_size": file_size,
            "mtime": mtime,
            "duration": float(duration),
            "fingerprints": [],
            "shard": True,
        }

    # One int64 buffer crosses the process boundary much faster than thousands of
    # Fingerprint objects, so a finished worker is not stuck waiting to be unpickled.
    packed = np.empty((len(fingerprints), 2), dtype=np.int64)
    for index, fingerprint in enumerate(fingerprints):
        packed[index, 0] = fingerprint.hash_value
        packed[index, 1] = fingerprint.anchor_time

    return {
        "path": str(audio_path),
        "file_size": file_size,
        "mtime": mtime,
        "duration": float(duration),
        "fingerprints": packed,
    }


def _create_rebuild_database_path(index_dir: Path) -> Path:
    file_descriptor, path = tempfile.mkstemp(
        prefix=".music-id-rebuild-",
        suffix=".db",
        dir=index_dir,
    )
    os.close(file_descriptor)
    return Path(path)


def _cleanup_database_files(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


def _iter_files_to_update(
    files: List[Path],
    song_records: Dict[str, Dict],
    rebuild: bool,
) -> Tuple[List[Path], int]:
    to_process: List[Path] = []
    skipped = 0

    for audio_path in files:
        if rebuild:
            to_process.append(audio_path)
            continue

        stat = audio_path.stat()
        file_size = int(stat.st_size)
        mtime = float(stat.st_mtime)
        path_str = str(audio_path)

        existing = song_records.get(path_str)
        if (
            existing is not None
            and existing.get("file_size") == file_size
            and existing.get("mtime") == mtime
        ):
            skipped += 1
            continue

        to_process.append(audio_path)

    return to_process, skipped


def _resolve_build_runtime(thread_count: int | None) -> Dict[str, int]:
    """
    Drive runtime build knobs from a single user-facing thread count.
    If thread_count is None, use the global BUILD.max_workers configuration.
    Capped at CPU cores * 2 to prevent resource exhaustion.
    """
    cpu_count = os.cpu_count() or 1
    limit = cpu_count * 2
    if thread_count is not None:
        effective_threads = max(1, min(thread_count, limit))
    else:
        effective_threads = max(1, min(BUILD.max_workers, limit))
        
    # Two queued files per worker keeps every process busy without staging a
    # whole extra wave. Writes stay small so SQLite can drain while the other
    # workers continue; a batch of hundreds stalls the pool until it commits.
    max_pending_futures = max(effective_threads * 2, 2)
    write_batch_size = 4
    write_queue_size = max(effective_threads * 2, 4)

    return {
        "effective_threads": effective_threads,
        "max_pending_futures": max_pending_futures,
        "write_batch_size": write_batch_size,
        "write_queue_size": write_queue_size,
    }


def _prepare_build_database(
    db_path: Path,
    existing_paths: List[str],
    rebuild: bool,
) -> int:
    """
    Do all pre-build DB maintenance in the main thread before the writer thread
    starts, so the writer owns the only active build-mode SQLite connection.
    """
    index = FingerprintIndex(db_path, mode="build")
    try:
        if rebuild:
            index.clear()
            return 0
        return index.remove_missing_songs(existing_paths)
    finally:
        index.close()


def _load_song_records(db_path: Path, rebuild: bool) -> Dict[str, Dict]:
    if rebuild:
        return {}

    index = FingerprintIndex(db_path, mode="query")
    try:
        return index.get_song_records_by_path()
    finally:
        index.close()


def _query_index_progress_value(message: str) -> float | None:
    if "正在写入并优化索引" in message:
        return 0.95
    if message.endswith("构建完成"):
        return 1.0
    if "更新曲库索引 [" not in message:
        return None
    try:
        fraction = message.split("更新曲库索引 [", 1)[1].split("]", 1)[0]
        current, total = (int(part) for part in fraction.split("/", 1))
    except (IndexError, TypeError, ValueError):
        return None
    return 0.9 * current / total if total else 0.0


_QUERY_STAGE_PROGRESS = {
    "检查曲库索引...": 0.05,
    "索引不存在，开始构建曲库指纹...": 0.08,
    "索引已过期，开始更新曲库指纹...": 0.08,
    "加载音频...": 0.14,
    "验证音频时长...": 0.18,
    "提取指纹...": 0.22,
    "计算频谱...": 0.34,
    "检测峰值...": 0.48,
    "生成指纹...": 0.58,
    "检索曲库...": 0.62,
}


def _bracket_ratio(message: str, label: str) -> float | None:
    prefix = f"{label} ["
    if not message.startswith(prefix):
        return None
    try:
        fraction = message.split(prefix, 1)[1].split("]", 1)[0]
        current, total = (int(part) for part in fraction.split("/", 1))
    except (IndexError, TypeError, ValueError):
        return None
    if total <= 0:
        return 0.0
    return max(0.0, min(1.0, current / total))


def query_progress_fraction(message: str, index_updated: bool = False) -> float | None:
    """Map a query status line to a 0–1 bar position.

    Index maintenance stays in the first portion. Identification itself then
    advances through loading, fingerprinting, and library search.
    """
    index_value = _query_index_progress_value(message)
    if index_value is not None:
        return min(0.60, 0.05 + 0.55 * index_value)
    raw: float | None = None
    if message in _QUERY_STAGE_PROGRESS:
        raw = _QUERY_STAGE_PROGRESS[message]
    else:
        search_ratio = _bracket_ratio(message, "检索曲库")
        if search_ratio is not None:
            raw = 0.62 + 0.38 * search_ratio
    if raw is None:
        return None
    if index_updated and raw >= 0.14:
        return 0.60 + 0.40 * ((raw - 0.14) / (1.0 - 0.14))
    return raw


def _fingerprint_config_payload() -> Dict:
    fingerprint_config = asdict(FINGERPRINT)
    fingerprint_config.pop("query_neighbor_freq_bins", None)
    return {
        "audio": asdict(AUDIO),
        "spectrogram": asdict(SPECTROGRAM),
        "peaks": asdict(PEAKS),
        "fingerprint": fingerprint_config,
    }


def _fingerprint_config_signature() -> str:
    serialized = json.dumps(
        _fingerprint_config_payload(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _load_index_metadata(db_path: Path) -> Dict:
    if not db_path.exists():
        return {}
    index = FingerprintIndex(db_path, mode="query")
    try:
        metadata = index.get_metadata("library_info")
        return metadata or {}
    finally:
        index.close()


def _relative_index_path(stored_path: str, library_root: Path | None) -> str:
    path = Path(stored_path)
    if not path.is_absolute():
        return path.as_posix()
    if library_root is None:
        return str(resolve_path(path))
    try:
        return path.relative_to(library_root).as_posix()
    except ValueError:
        pass
    try:
        return resolve_path(path).relative_to(resolve_path(library_root)).as_posix()
    except ValueError:
        return str(resolve_path(path))


def _rebase_index_paths(db_path: Path, old_root: str | None, new_root: Path) -> None:
    if not old_root:
        return
    old_path = resolve_path(old_root)
    new_path = resolve_path(new_root)
    if os.path.normcase(str(old_path)) == os.path.normcase(str(new_path)):
        return

    index = FingerprintIndex(db_path, mode="build")
    try:
        index.rebase_song_paths(old_path, new_path)
        metadata = index.get_metadata("library_info") or {}
        metadata["library_dir"] = str(new_path)
        index.set_metadata("library_info", metadata)
    finally:
        index.close()


def _current_library_files(files: List[Path], library_dir: Path) -> Dict[str, Dict[str, int | float]]:
    inventory: Dict[str, Dict[str, int | float]] = {}
    for path in files:
        stat = path.stat()
        key = _relative_index_path(str(path), library_dir)
        inventory[key] = {
            "file_size": int(stat.st_size),
            "mtime": float(stat.st_mtime),
        }
    return inventory


def _migrate_legacy_index_metadata(
    db_path: Path,
    metadata_path: Path,
    library_dir: Path,
    files: List[Path],
    metadata: Dict,
) -> bool:
    if metadata.get("library_files") is not None:
        return False
    if metadata.get("fingerprint_config_signature") is not None:
        return False

    stored_root = metadata.get("library_dir")
    if not stored_root:
        return False
    try:
        if os.path.normcase(str(resolve_path(stored_root))) != os.path.normcase(str(resolve_path(library_dir))):
            return False
    except (OSError, RuntimeError):
        return False

    legacy_config = metadata.get("config")
    if not isinstance(legacy_config, dict):
        return False
    legacy_fingerprint = legacy_config.get("fingerprint")
    if not isinstance(legacy_fingerprint, dict):
        return False
    legacy_fingerprint = dict(legacy_fingerprint)
    legacy_fingerprint.pop("query_neighbor_freq_bins", None)
    legacy_payload = {
        "audio": legacy_config.get("audio"),
        "spectrogram": legacy_config.get("spectrogram"),
        "peaks": legacy_config.get("peaks"),
        "fingerprint": legacy_fingerprint,
    }
    if legacy_payload != _fingerprint_config_payload():
        return False

    index = FingerprintIndex(db_path, mode="query")
    try:
        records = index.get_song_records_by_path()
    finally:
        index.close()
    if len(records) != len(files):
        return False

    for audio_path in files:
        resolved_path = str(resolve_path(audio_path))
        record = records.get(resolved_path)
        if record is None:
            return False
        stat = audio_path.stat()
        if record.get("file_size") != int(stat.st_size):
            return False
        if record.get("mtime") != float(stat.st_mtime):
            return False

    processed_files = metadata.get("processed_files")
    skipped_files = metadata.get("skipped_files", 0)
    failed_files = metadata.get("failed_files", [])
    if processed_files is None:
        return False
    if int(processed_files) + int(skipped_files) < len(files):
        return False
    if failed_files:
        return False

    migrated_metadata = dict(metadata)
    migrated_metadata["library_dir"] = str(resolve_path(library_dir))
    migrated_metadata["library_files"] = _current_library_files(files, library_dir)
    migrated_metadata["fingerprint_config_signature"] = _fingerprint_config_signature()
    index = FingerprintIndex(db_path, mode="build")
    try:
        index.set_metadata("library_info", migrated_metadata)
    finally:
        index.close()
    save_json(metadata_path, migrated_metadata)
    return True


def _index_freshness_from_metadata(
    metadata: Dict,
    library_dir: Path,
    files: List[Path],
) -> Tuple[bool, str]:
    if not metadata:
        return False, "index metadata is missing"
    stored_files = metadata.get("library_files")
    if not isinstance(stored_files, dict):
        return False, "index file inventory is missing"
    if stored_files != _current_library_files(files, library_dir):
        return False, "library files have changed"
    if metadata.get("fingerprint_config_signature") != _fingerprint_config_signature():
        return False, "fingerprint settings have changed"
    return True, ""


def _index_freshness(
    db_path: Path,
    library_dir: Path,
    files: List[Path],
) -> Tuple[bool, str]:
    metadata = _load_index_metadata(db_path)
    return _index_freshness_from_metadata(metadata, library_dir, files)


def _remove_failed_song_records(db_path: Path, failed: List[Dict]) -> None:
    if not failed or not db_path.exists():
        return
    index = FingerprintIndex(db_path, mode="build")
    try:
        for item in failed:
            index.remove_song_by_path(str(item["file"]))
    finally:
        index.close()


def _enqueue_writer_item(write_queue: Queue, item: Dict, state: Dict) -> None:
    while True:
        if state["error"] is not None:
            raise state["error"]
        try:
            write_queue.put(item, timeout=0.1)
            return
        except Full:
            continue


def _terminate_executor(executor: ProcessPoolExecutor) -> None:
    processes = list(getattr(executor, "_processes", {}).values())
    executor.shutdown(wait=False, cancel_futures=True)
    for process in processes:
        if process.is_alive():
            process.terminate()
    for process in processes:
        process.join(timeout=1)
        if process.is_alive() and hasattr(process, "kill"):
            process.kill()


def _stop_writer(write_queue: Queue, writer: Thread, state: Dict) -> None:
    while writer.is_alive() and state["error"] is None:
        try:
            write_queue.put(None, timeout=0.1)
            break
        except Full:
            continue
    writer.join()
    if state["error"] is not None:
        raise state["error"]


def _writer_loop(
    db_path: Path,
    write_queue: Queue,
    write_batch_size: int,
    state: Dict,
    defer_hash_index: bool = False,
    use_shards: bool = False,
) -> None:
    """
    Dedicated writer thread:
    - owns SQLite connection (unless worker shards own their own DBs)
    - receives processed song results from queue
    - flushes buffered results in batches
    """
    index = None
    buffer: List[Dict] = []
    written = 0

    try:
        if not use_shards:
            index = FingerprintIndex(db_path, mode="build")
            if defer_hash_index:
                index.begin_bulk_load()
        while True:
            item = write_queue.get()
            if item is None:
                break
            if item.get("shard"):
                written += 1
                continue
            if index is None:
                continue

            buffer.append(item)
            if len(buffer) >= write_batch_size:
                written += index.add_song_result_batch(buffer)
                buffer.clear()

        if buffer and index is not None:
            written += index.add_song_result_batch(buffer)
        if defer_hash_index and index is not None:
            index.finish_bulk_load()
        state["written"] = written
    except Exception as exc:
        if index is not None:
            try:
                index.rollback()
            except Exception:
                pass
        state["error"] = exc
    finally:
        if index is not None:
            try:
                index.close()
            except Exception as exc:
                if state["error"] is None:
                    state["error"] = exc


def _report_build_progress(
    progress_callback: Optional[Callable],
    current: int,
    total: int,
    message: str,
) -> None:
    if progress_callback:
        progress_callback(current, total, message)


def _build_sequential_with_buffer(
    db_path: Path,
    files_to_process: List[Path],
    failed: List[Dict],
    write_batch_size: int,
    progress_callback: Optional[Callable] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    defer_hash_index: bool = False,
) -> int:
    write_queue: Queue = Queue(maxsize=max(write_batch_size, 1))
    state: Dict = {"written": 0, "error": None}
    writer = Thread(
        target=_writer_loop,
        args=(db_path, write_queue, write_batch_size, state, defer_hash_index),
        daemon=True,
    )
    writer.start()

    try:
        for i, audio_path in enumerate(files_to_process):
            if stop_event and stop_event.is_set():
                break
            if log_callback:
                log_callback("DEBUG", f"处理文件 [{i+1}/{len(files_to_process)}]: {audio_path.name}")

            try:
                item = _process_audio_for_index(str(audio_path), stop_event=stop_event)
                if stop_event and stop_event.is_set():
                    raise BuildCancelledError("Library build cancelled during audio processing.")
                _enqueue_writer_item(write_queue, item, state)
            except BuildCancelledError:
                raise
            except Exception as exc:
                if log_callback:
                    log_callback("WARN", f"文件处理失败 {audio_path.name}: {str(exc)}")
                failed.append(
                    {
                        "file": str(audio_path),
                        "error": str(exc),
                    }
                )
            processed_count = i + 1
            _report_build_progress(
                progress_callback,
                processed_count,
                len(files_to_process),
                f"Processed files: {processed_count}/{len(files_to_process)}",
            )
    finally:
        _stop_writer(write_queue, writer, state)

    if state["error"] is not None:
        raise state["error"]

    return int(state["written"])


def _build_async_writer_pipeline(
    db_path: Path,
    files_to_process: List[Path],
    failed: List[Dict],
    thread_count: int,
    max_pending_futures: int,
    write_batch_size: int,
    write_queue_size: int,
    progress_callback: Optional[Callable] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    defer_hash_index: bool = False,
) -> int:
    """
    Async pipeline:
    - worker processes do read + compute
    - writer thread flushes results to SQLite in the background
    - queue provides backpressure but avoids compute/write lockstep
    """
    use_shards = bool(defer_hash_index)
    write_queue: Queue = Queue(maxsize=write_queue_size)
    writer_state: Dict = {"written": 0, "error": None}
    writer_args = (
        (db_path, write_queue, write_batch_size, writer_state, defer_hash_index, use_shards)
        if use_shards
        else (db_path, write_queue, write_batch_size, writer_state, defer_hash_index)
    )
    writer = Thread(
        target=_writer_loop,
        args=writer_args,
        daemon=True,
    )
    writer.start()

    next_submit = 0
    in_flight: Dict[Future, str] = {}
    process_context = multiprocessing.get_context("spawn")
    process_stop_event = process_context.Event()
    bridge_finished = threading.Event()
    bridge_thread: Thread | None = None
    shard_dir: Path | None = None
    executor: ProcessPoolExecutor | None = None
    progress = None
    cancelled = False
    abnormal_exit = False

    def bridge_cancellation() -> None:
        if stop_event is None:
            return
        while not bridge_finished.wait(0.05):
            if stop_event.is_set():
                process_stop_event.set()
                return

    try:
        bridge_thread = Thread(target=bridge_cancellation, daemon=True)
        bridge_thread.start()
        if use_shards:
            shard_dir = Path(tempfile.mkdtemp(prefix=".music-id-shards-", dir=db_path.parent))
        _limit_numeric_library_threads()
        initargs = (
            (_worker_config_payload(), process_stop_event, str(shard_dir))
            if shard_dir is not None
            else (_worker_config_payload(), process_stop_event)
        )
        executor = ProcessPoolExecutor(
            max_workers=thread_count,
            mp_context=process_context,
            initializer=_initialize_build_worker,
            initargs=initargs,
        )
        progress = tqdm(total=len(files_to_process), desc="Building fingerprints", unit="file")
        processed_count = 0
        while next_submit < len(files_to_process) and len(in_flight) < max_pending_futures:
            if _worker_cancelled(stop_event):
                cancelled = True
                break
            audio_path = str(files_to_process[next_submit])
            future = executor.submit(_process_audio_for_index, audio_path)
            in_flight[future] = audio_path
            if log_callback:
                log_callback("DEBUG", f"提交任务: {audio_path}")
            next_submit += 1

        while in_flight and not cancelled:
            if _worker_cancelled(stop_event):
                cancelled = True
                break
            done, _ = wait(in_flight.keys(), timeout=0.1, return_when=FIRST_COMPLETED)
            if not done:
                continue

            for future in done:
                audio_path = in_flight.pop(future)
                item = None
                try:
                    item = future.result()
                    if _worker_cancelled(stop_event):
                        cancelled = True
                        break
                    if writer_state["error"] is not None:
                        raise writer_state["error"]
                except BuildCancelledError:
                    cancelled = True
                    break
                except Exception as exc:
                    if writer_state["error"] is not None:
                        raise writer_state["error"]
                    if log_callback:
                        log_callback("WARN", f"任务失败 {audio_path}: {str(exc)}")
                    failed.append({"file": audio_path, "error": str(exc)})
                    item = None

                # Replace the finished task before waiting on SQLite. Otherwise a
                # full write queue stalls submission and every worker goes idle
                # until the current wave has been committed.
                while next_submit < len(files_to_process) and len(in_flight) < max_pending_futures:
                    if _worker_cancelled(stop_event):
                        cancelled = True
                        break
                    next_audio_path = str(files_to_process[next_submit])
                    next_future = executor.submit(_process_audio_for_index, next_audio_path)
                    in_flight[next_future] = next_audio_path
                    next_submit += 1
                if cancelled:
                    break

                if item is not None:
                    _enqueue_writer_item(write_queue, item, writer_state)
                    if log_callback:
                        log_callback("DEBUG", f"完成处理: {audio_path}")

                progress.update(1)
                processed_count += 1
                _report_build_progress(
                    progress_callback,
                    processed_count,
                    len(files_to_process),
                    f"Processed files: {processed_count}/{len(files_to_process)}",
                )
    except BaseException:
        abnormal_exit = True
        process_stop_event.set()
        raise
    finally:
        if _worker_cancelled(stop_event):
            cancelled = True
            process_stop_event.set()
        bridge_finished.set()
        if bridge_thread is not None:
            bridge_thread.join(timeout=0.2)
        if progress is not None:
            progress.close()
        if executor is not None:
            if cancelled or abnormal_exit:
                for future in in_flight:
                    future.cancel()
                _terminate_executor(executor)
            else:
                executor.shutdown(wait=True, cancel_futures=False)
        if executor is None or abnormal_exit:
            try:
                _stop_writer(write_queue, writer, writer_state)
            except Exception:
                pass
        if abnormal_exit and shard_dir is not None:
            shutil.rmtree(shard_dir, ignore_errors=True)

    try:
        _stop_writer(write_queue, writer, writer_state)
    except Exception:
        if not cancelled:
            raise

    try:
        if cancelled:
            raise BuildCancelledError("Library build cancelled; worker processes stopped.")
        if writer_state["error"] is not None:
            raise writer_state["error"]
        if use_shards and shard_dir is not None:
            _report_build_progress(
                progress_callback,
                len(files_to_process),
                len(files_to_process),
                "正在合并分片索引...",
            )
            writer_state["written"] = _merge_worker_shards(
                db_path,
                shard_dir,
                stop_event=stop_event,
            )
        return int(writer_state["written"])
    finally:
        if shard_dir is not None:
            shutil.rmtree(shard_dir, ignore_errors=True)


def _merge_worker_shards(
    db_path: Path,
    shard_dir: Path,
    stop_event: Optional[threading.Event] = None,
) -> int:
    index = FingerprintIndex(db_path, mode="build")
    try:
        index.begin_bulk_load()
        written = 0
        for shard_path in sorted(shard_dir.glob("*.db")):
            if stop_event is not None and stop_event.is_set():
                raise BuildCancelledError("Library build cancelled while merging worker shards.")
            written += index.merge_shard(shard_path)
        index.finish_bulk_load()
        return written
    finally:
        index.close()


def build_library(
    library_dir: Path,
    rebuild: bool = False,
    thread_count: int | None = None,
    progress_callback: Optional[Callable] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> Dict:
    library_dir = resolve_path(library_dir)
    validate_config()
    files = scan_audio_files(library_dir)
    index_paths = get_index_paths(library_dir)
    db_path = index_paths["db_path"]
    ensure_dir(index_paths["index_dir"])
    staging_db_path = _create_rebuild_database_path(index_paths["index_dir"]) if rebuild else None
    working_db_path = staging_db_path or db_path
    staging_metadata_path: Path | None = None

    try:
        existing_paths = [str(p) for p in files]
        previous_metadata = _load_index_metadata(db_path)
        stored_root = previous_metadata.get("library_dir")
        if not rebuild and stored_root:
            _rebase_index_paths(db_path, stored_root, library_dir)
            previous_metadata = _load_index_metadata(db_path)

        if not rebuild:
            _migrate_legacy_index_metadata(
                db_path,
                index_paths["metadata_path"],
                library_dir,
                files,
                previous_metadata,
            )
            previous_metadata = _load_index_metadata(db_path)

        config_changed = (
            not rebuild
            and previous_metadata.get("fingerprint_config_signature")
            != _fingerprint_config_signature()
        )
        if config_changed:
            rebuild = True
            staging_db_path = _create_rebuild_database_path(index_paths["index_dir"])
            working_db_path = staging_db_path

        song_records = _load_song_records(db_path, rebuild=rebuild)
        removed_files = _prepare_build_database(
            db_path=working_db_path,
            existing_paths=existing_paths,
            rebuild=rebuild,
        )

        files_to_process, skipped = _iter_files_to_update(files, song_records, rebuild=rebuild)
        if log_callback:
            log_callback("INFO", f"扫描完成: 发现 {len(files)} 个文件, 需处理 {len(files_to_process)} 个, 跳过 {skipped} 个")

        failed: List[Dict] = []
        runtime = _resolve_build_runtime(thread_count)
        effective_threads = runtime["effective_threads"]
        max_pending_futures = runtime["max_pending_futures"]
        write_batch_size = runtime["write_batch_size"]
        write_queue_size = runtime["write_queue_size"]

        if effective_threads <= 1:
            updated = _build_sequential_with_buffer(
                db_path=working_db_path,
                files_to_process=files_to_process,
                failed=failed,
                write_batch_size=write_batch_size,
                progress_callback=progress_callback,
                log_callback=log_callback,
                stop_event=stop_event,
                defer_hash_index=rebuild,
            )
        else:
            updated = _build_async_writer_pipeline(
                db_path=working_db_path,
                files_to_process=files_to_process,
                failed=failed,
                thread_count=effective_threads,
                max_pending_futures=max_pending_futures,
                write_batch_size=write_batch_size,
                write_queue_size=write_queue_size,
                progress_callback=progress_callback,
                log_callback=log_callback,
                stop_event=stop_event,
                defer_hash_index=rebuild,
            )

        if stop_event and stop_event.is_set():
            raise BuildCancelledError("Library build cancelled; existing index was preserved.")
        if not rebuild and failed:
            _remove_failed_song_records(db_path, failed)
            first_failure = failed[0]
            raise LibraryBuildError(
                f"Incremental update failed for {len(failed)} file(s); stale index entry was removed. "
                f"First failure: {first_failure['file']}: {first_failure['error']}"
            )
        if rebuild and failed:
            first_failure = failed[0]
            raise LibraryBuildError(
                f"Rebuild failed for {len(failed)} file(s); existing index was preserved. "
                f"First failure: {first_failure['file']}: {first_failure['error']}"
            )

        _report_build_progress(
            progress_callback,
            len(files_to_process),
            len(files_to_process),
            "正在写入并优化索引...",
        )
        index = FingerprintIndex(working_db_path, mode="build")
        try:
            index.optimize()
            metadata = build_metadata(
                library_dir=library_dir,
                song_count=index.get_song_count(),
                fingerprint_count=index.get_fingerprint_count(),
                processed_files=updated,
                failed_files=failed,
                skipped_files=skipped,
                updated_files=updated,
                removed_files=removed_files,
                rebuild=rebuild,
                thread_count=effective_threads,
                max_pending_futures=max_pending_futures,
                write_batch_size=write_batch_size,
                write_queue_size=write_queue_size,
            )
            metadata["library_files"] = _current_library_files(files, library_dir)
            metadata["fingerprint_config_signature"] = _fingerprint_config_signature()
            index.set_metadata("library_info", metadata)
            if rebuild:
                index.prepare_for_atomic_replace()
                file_descriptor, metadata_path = tempfile.mkstemp(
                    prefix=".music-id-metadata-",
                    suffix=".json",
                    dir=index_paths["index_dir"],
                )
                os.close(file_descriptor)
                staging_metadata_path = Path(metadata_path)
                save_json(staging_metadata_path, metadata)
            else:
                save_json(index_paths["metadata_path"], metadata)
        finally:
            index.close()

        if rebuild:
            for sidecar in ("-wal", "-shm"):
                Path(f"{db_path}{sidecar}").unlink(missing_ok=True)
            os.replace(working_db_path, db_path)
            os.replace(staging_metadata_path, index_paths["metadata_path"])
        _report_build_progress(
            progress_callback,
            len(files_to_process),
            len(files_to_process),
            "构建完成",
        )
        return metadata
    finally:
        if staging_db_path is not None:
            _cleanup_database_files(staging_db_path)
        if staging_metadata_path is not None:
            staging_metadata_path.unlink(missing_ok=True)


def ensure_index_exists(
    library_dir: Path,
    auto_build: bool = True,
    thread_count: int | None = None,
    progress_callback: Optional[Callable] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
    stop_event=None,
) -> Path:
    library_dir = resolve_path(library_dir)
    files = scan_audio_files(library_dir)
    index_paths = get_index_paths(library_dir)
    db_path = index_paths["db_path"]

    index_missing = not db_path.exists()
    reason = "index does not exist"
    if not index_missing:
        index = FingerprintIndex(db_path, mode="query")
        try:
            song_count = index.get_song_count()
            metadata = index.get_metadata("library_info") or {}
        finally:
            index.close()

        if song_count == 0 and not files:
            raise EmptyIndexError(f"Index file exists but is empty: {db_path}")

        fresh, reason = _index_freshness_from_metadata(metadata, library_dir, files)
        if not fresh and _migrate_legacy_index_metadata(
            db_path,
            index_paths["metadata_path"],
            library_dir,
            files,
            metadata,
        ):
            fresh, reason = _index_freshness(db_path, library_dir, files)
            if fresh and log_callback:
                log_callback("INFO", "旧索引内容与当前曲库一致，已迁移索引元数据；跳过重新提取")
        if fresh:
            stored_root = metadata.get("library_dir")
            if stored_root:
                _rebase_index_paths(db_path, stored_root, library_dir)
            return db_path
        if not auto_build:
            raise StaleIndexError(
                f"Fingerprint index is out of date because {reason}. "
                "Update the library index before querying."
            )
    elif not auto_build:
        raise FileNotFoundError(
            f"Fingerprint index not found: {db_path}. Run build command first."
        )

    if stop_event is not None and stop_event.is_set():
        raise BuildCancelledError("Library update cancelled before it started.")
    if progress_callback:
        if index_missing:
            progress_callback("索引不存在，开始构建曲库指纹...")
        else:
            progress_callback("索引已过期，开始更新曲库指纹...")
    if log_callback:
        log_callback("INFO", f"索引需要更新：{reason}；开始处理 {len(files)} 个曲库文件")
    build_library(
        library_dir,
        rebuild=False,
        thread_count=thread_count,
        progress_callback=(
            lambda current, total, message: progress_callback(
                f"更新曲库索引 [{current}/{total}]: {message}"
            )
        ) if progress_callback else None,
        log_callback=log_callback,
        stop_event=stop_event,
    )
    if stop_event is not None and stop_event.is_set():
        raise BuildCancelledError("Library update cancelled before query processing.")
    fresh, reason = _index_freshness(db_path, library_dir, files)
    if not fresh:
        raise StaleIndexError(
            f"Fingerprint index could not be updated because {reason}. "
            "Update the library index before querying."
        )
    return db_path


def get_library_info(library_dir: Path) -> Dict:
    """
    Retrieve detailed information about the library and its index status.
    """
    library_dir = resolve_path(library_dir)
    files = scan_audio_files(library_dir)
    file_count = len(files)

    index_paths = get_index_paths(library_dir)
    db_path = index_paths["db_path"]

    info = {
        "library_dir": str(library_dir),
        "file_count": file_count,
        "index_exists": False,
        "db_mtime": None,
        "song_count": 0,
        "fingerprint_count": 0,
        "needs_update": True,
        "empty_library": file_count == 0,
        "stale_reason": "index does not exist",
    }

    if db_path.exists():
        info["index_exists"] = True
        info["db_mtime"] = float(db_path.stat().st_mtime)

        try:
            index = FingerprintIndex(db_path, mode="query")
            try:
                song_count = index.get_song_count()
                info["song_count"] = song_count
                info["fingerprint_count"] = index.get_fingerprint_count()
                metadata = index.get_metadata("library_info") or {}
            finally:
                index.close()

            fresh, reason = _index_freshness_from_metadata(metadata, library_dir, files)
            info["needs_update"] = not fresh
            info["stale_reason"] = reason
            info["index_exists"] = song_count > 0
        except Exception as e:
            logger.debug("Error reading index for info: %s", e)
            info["index_exists"] = False
            info["needs_update"] = True
            info["stale_reason"] = str(e)

    return info


def list_indexed_songs(
    library_dir: Path,
    search: str = "",
    sort_by: str = "path",
    descending: bool = False,
    limit: int = 500,
    offset: int = 0,
) -> Tuple[List[Dict], int]:
    """Read-only paginated listing of songs in the local fingerprint index."""
    library_dir = resolve_path(library_dir)
    paths = get_index_paths(library_dir)
    db_path = paths["db_path"]
    if not db_path.exists():
        return [], 0
    index = FingerprintIndex(db_path, mode="query")
    try:
        return index.list_songs(
            search=search,
            sort_by=sort_by,
            descending=descending,
            limit=limit,
            offset=offset,
        )
    except Exception as exc:
        logger.debug("Error listing indexed songs: %s", exc)
        return [], 0
    finally:
        index.close()


def match_audio_samples(
    y: np.ndarray,
    sample_rate: int,
    index: FingerprintIndex,
    *,
    neighbor_freq_bins: int | None = None,
    progress_callback: Optional[Callable[[str], None]] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    validate_duration: bool = True,
    allow_empty_fingerprints: bool = False,
) -> MatchResult:
    if stop_event and stop_event.is_set():
        raise QueryError("任务已停止")
    if validate_duration:
        if progress_callback:
            progress_callback("验证音频时长...")
        if log_callback:
            log_callback("DEBUG", "验证音频时长...")
        try:
            validate_query_duration(y, sample_rate)
        except ValueError as exc:
            raise QueryError(str(exc)) from exc

    if stop_event and stop_event.is_set():
        raise QueryError("任务已停止")
    if progress_callback:
        progress_callback("提取指纹...")
    if log_callback:
        log_callback("INFO", "提取指纹中...")
    peaks, query_fingerprints, stats = extract_fingerprints(
        y,
        sample_rate,
        stop_event=stop_event,
        progress_callback=progress_callback,
    )
    if stop_event and stop_event.is_set():
        raise QueryError("任务已停止")
    if not query_fingerprints:
        if allow_empty_fingerprints:
            return match_query(
                query_fingerprints=[],
                index=index,
                sample_rate=sample_rate,
                hop_length=SPECTROGRAM.hop_length,
                query_peak_count=stats.peak_count if stats.peak_count > 0 else len(peaks),
                neighbor_freq_bins=0,
                progress_callback=None,
                stop_event=stop_event,
            )
        raise QueryError("No fingerprints extracted from query audio.")

    if stop_event and stop_event.is_set():
        raise QueryError("任务已停止")
    if progress_callback:
        progress_callback("检索曲库...")
    if log_callback:
        log_callback("INFO", "开始检索曲库...")
    resolved_neighbor_bins = (
        FINGERPRINT.query_neighbor_freq_bins
        if neighbor_freq_bins is None
        else neighbor_freq_bins
    )
    result = match_query(
        query_fingerprints=query_fingerprints,
        index=index,
        sample_rate=sample_rate,
        hop_length=SPECTROGRAM.hop_length,
        query_peak_count=stats.peak_count if stats.peak_count > 0 else len(peaks),
        neighbor_freq_bins=resolved_neighbor_bins,
        progress_callback=progress_callback,
        stop_event=stop_event,
    )
    if stop_event and stop_event.is_set():
        raise QueryError("任务已停止")
    return result


def query_library(
    library_dir: Path,
    query_file: Path,
    auto_build: bool = True,
    thread_count: int | None = None,
    progress_callback: Optional[Callable[[str], None]] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> MatchResult:
    library_dir = resolve_path(library_dir)
    query_file = resolve_path(query_file)
    validate_config()
    logger.debug("query_library received library_dir=%s, query_file=%s", library_dir, query_file)

    if not query_file.exists():
        raise QueryError(f"Query file does not exist: {query_file}")

    if stop_event is not None and stop_event.is_set():
        raise QueryError("任务已停止")
    if progress_callback:
        progress_callback("检查曲库索引...")
    db_path = ensure_index_exists(
        library_dir,
        auto_build=auto_build,
        thread_count=thread_count,
        progress_callback=progress_callback,
        log_callback=log_callback,
        stop_event=stop_event,
    )
    index = FingerprintIndex(db_path, mode="query")

    try:
        if stop_event and stop_event.is_set():
            raise QueryError("任务已停止")
        if progress_callback:
            progress_callback("加载音频...")
        if log_callback:
            log_callback("INFO", f"加载查询文件: {query_file.name}")
        try:
            y, sr = load_audio(query_file, sample_rate=AUDIO.sample_rate)
        except AudioLoadError as exc:
            raise QueryError(str(exc)) from exc

        return match_audio_samples(
            y,
            sr,
            index,
            progress_callback=progress_callback,
            log_callback=log_callback,
            stop_event=stop_event,
            validate_duration=True,
            allow_empty_fingerprints=False,
        )
    finally:
        index.close()


def build_metadata(
    library_dir: Path,
    song_count: int,
    fingerprint_count: int,
    processed_files: int,
    failed_files: List[Dict],
    skipped_files: int,
    updated_files: int,
    removed_files: int,
    rebuild: bool,
    thread_count: int,
    max_pending_futures: int,
    write_batch_size: int,
    write_queue_size: int,
) -> Dict:
    return {
        "library_dir": str(library_dir),
        "song_count": int(song_count),
        "fingerprint_count": int(fingerprint_count),
        "processed_files": int(processed_files),
        "skipped_files": int(skipped_files),
        "updated_files": int(updated_files),
        "removed_files": int(removed_files),
        "rebuild": bool(rebuild),
        "thread_count": int(thread_count),
        "max_pending_futures": int(max_pending_futures),
        "write_batch_size": int(write_batch_size),
        "write_queue_size": int(write_queue_size),
        "failed_files": failed_files,
        "config": {
            "audio": asdict(AUDIO),
            "spectrogram": asdict(SPECTROGRAM),
            "peaks": asdict(PEAKS),
            "fingerprint": asdict(FINGERPRINT),
            "match": asdict(MATCH),
            "build": asdict(BUILD),
            "debug": asdict(DEBUG),
            "index": asdict(INDEX),
        },
    }


def summarize_build_metadata(metadata: Dict, library_dir: Path) -> str:
    failed_files = metadata.get("failed_files", [])
    lines = [
        "Build finished:",
        f"  library: {library_dir}",
        f"  rebuild: {metadata.get('rebuild', False)}",
        f"  thread_count: {metadata.get('thread_count', 1)}",
        f"  max_pending_futures: {metadata.get('max_pending_futures', 0)}",
        f"  write_batch_size: {metadata.get('write_batch_size', 0)}",
        f"  write_queue_size: {metadata.get('write_queue_size', 0)}",
        f"  songs_indexed: {metadata.get('song_count', 0)}",
        f"  fingerprints: {metadata.get('fingerprint_count', 0)}",
        f"  processed_files: {metadata.get('processed_files', 0)}",
        f"  updated_files: {metadata.get('updated_files', 0)}",
        f"  skipped_files: {metadata.get('skipped_files', 0)}",
        f"  removed_files: {metadata.get('removed_files', 0)}",
        f"  failed_files: {len(failed_files)}",
    ]

    if failed_files:
        lines.append("  failed_examples:")
        for item in failed_files[:5]:
            lines.append(f"    - {item['file']}: {item['error']}")

    return "\n".join(lines) + "\n"
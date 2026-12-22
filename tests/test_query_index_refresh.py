import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from music_id.fingerprint import Fingerprint
from music_id.index_db import FingerprintIndex
from music_id.service import (
    BuildCancelledError,
    _build_async_writer_pipeline,
    _current_library_files,
    _fingerprint_config_payload,
    _fingerprint_config_signature,
    _load_index_metadata,
    _migrate_legacy_index_metadata,
    ensure_index_exists,
    query_library,
)
from music_id.utils import get_index_paths


class CancellingFuture:
    def cancel(self):
        return True

    def result(self):
        raise RuntimeError("cancelled")


class FakeWriter:
    def __init__(self, *args, **kwargs):
        self.started = False

    def start(self):
        self.started = True

    def is_alive(self):
        return False

    def join(self):
        return None


class FakeProgress:
    def __init__(self, *args, **kwargs):
        self.closed = False

    def close(self):
        self.closed = True

    def update(self, amount):
        pass


class FakeProcess:
    def __init__(self):
        self.terminated = False
        self.joined = False
        self.killed = False

    def is_alive(self):
        return not self.terminated

    def terminate(self):
        self.terminated = True

    def join(self, timeout=None):
        self.joined = True

    def kill(self):
        self.killed = True
        self.terminated = True


class FakeExecutor:
    cancel_event = None

    def __init__(self, *args, **kwargs):
        self.process = FakeProcess()
        self._processes = {123: self.process}
        self.submitted = []
        FakeExecutor.last = self

    def submit(self, fn, *args, **kwargs):
        future = CancellingFuture()
        self.submitted.append((future, args))
        if FakeExecutor.cancel_event is not None:
            FakeExecutor.cancel_event.set()
        return future

    def shutdown(self, wait=True, cancel_futures=False):
        self.shutdown_args = (wait, cancel_futures)


class IndexRefreshQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.library = Path(self.temp_dir.name) / "library"
        self.library.mkdir()
        self.audio_path = self.library / "track.wav"
        self.audio_path.write_bytes(b"legacy audio")
        self.db_path = get_index_paths(self.library)["db_path"]
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        stat = self.audio_path.stat()
        self.index = FingerprintIndex(self.db_path, mode="build")
        self.index.add_song_result_batch([
            {
                "path": str(self.audio_path.resolve()),
                "file_size": stat.st_size,
                "mtime": stat.st_mtime,
                "duration": 30.0,
                "fingerprints": [Fingerprint(123, 4, 1, 2, 3)],
            }
        ])
        current_payload = _fingerprint_config_payload()
        legacy_config = {
            "audio": current_payload["audio"],
            "spectrogram": current_payload["spectrogram"],
            "peaks": current_payload["peaks"],
            "fingerprint": dict(current_payload["fingerprint"]),
        }
        legacy_config["fingerprint"]["query_neighbor_freq_bins"] = 1
        self.index.set_metadata("library_info", {
            "library_dir": str(self.library.resolve()),
            "song_count": 1,
            "fingerprint_count": 1,
            "processed_files": 1,
            "failed_files": [],
            "config": legacy_config,
        })
        self.index.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_compatible_legacy_index_migrates_without_reprocessing(self):
        build = Mock(side_effect=AssertionError("compatible legacy index rebuilt"))
        progress = Mock()
        with patch("music_id.service.build_library", build):
            db_path = ensure_index_exists(
                self.library,
                progress_callback=progress,
            )

        self.assertEqual(Path(db_path).resolve(), self.db_path.resolve())
        build.assert_not_called()
        metadata = _load_index_metadata(self.db_path)
        self.assertEqual(metadata["library_files"], _current_library_files([self.audio_path], self.library))
        self.assertEqual(metadata["fingerprint_config_signature"], _fingerprint_config_signature())
        index = FingerprintIndex(self.db_path, mode="query")
        try:
            self.assertEqual(len(index.query_hashes([123])), 1)
        finally:
            index.close()

    def test_query_passes_progress_and_stop_event_into_automatic_index_update(self):
        progress = Mock()
        log = Mock()
        stop_event = Event()
        query_file = self.library / "query.wav"
        query_file.write_bytes(b"query audio")

        def cancel_auto_update(library_dir, **kwargs):
            self.assertIs(kwargs["stop_event"], stop_event)
            self.assertIsNotNone(kwargs["progress_callback"])
            kwargs["progress_callback"]("正在处理曲库文件 1/1")
            stop_event.set()
            raise BuildCancelledError("worker processes stopped")

        with patch("music_id.service.ensure_index_exists", side_effect=cancel_auto_update):
            with self.assertRaises(BuildCancelledError):
                query_library(
                    self.library,
                    query_file,
                    progress_callback=progress,
                    log_callback=log,
                    stop_event=stop_event,
                )

        self.assertEqual(progress.call_args_list[0].args[0], "检查曲库索引...")
        self.assertIn("处理曲库文件", progress.call_args_list[1].args[0])
        log.assert_not_called()

    def test_legacy_empty_fingerprint_song_can_migrate_when_build_metadata_proves_success(self):
        index = FingerprintIndex(self.db_path, mode="build")
        try:
            row = index.conn.execute("SELECT id FROM songs LIMIT 1").fetchone()
            index.conn.execute(
                "UPDATE songs SET fingerprint_count = 0 WHERE id = ?",
                (int(row[0]),),
            )
            index.conn.execute(
                "DELETE FROM fingerprints WHERE song_id = ?",
                (int(row[0]),),
            )
            index.commit()
        finally:
            index.close()

        metadata = _load_index_metadata(self.db_path)
        self.assertTrue(_migrate_legacy_index_metadata(
            self.db_path,
            get_index_paths(self.library)["metadata_path"],
            self.library,
            [self.audio_path],
            metadata,
        ))

    def test_stale_index_update_relays_progress_and_cancellation(self):
        progress = Mock()
        log = Mock()
        stop_event = Event()
        self.audio_path.write_bytes(b"changed audio; freshness migration must reject it")

        def fake_build(library_dir, **kwargs):
            self.assertIs(kwargs["stop_event"], stop_event)
            self.assertIsNotNone(kwargs["progress_callback"])
            kwargs["progress_callback"](1, 1, "Processed files: 1/1")
            stop_event.set()
            raise BuildCancelledError("cancelled")

        with patch("music_id.service.build_library", side_effect=fake_build):
            with self.assertRaises(BuildCancelledError):
                ensure_index_exists(
                    self.library,
                    progress_callback=progress,
                    log_callback=log,
                    stop_event=stop_event,
                )

        self.assertTrue(any("开始更新曲库指纹" in call.args[0] for call in progress.call_args_list))
        self.assertTrue(any("Processed files: 1/1" in call.args[0] for call in progress.call_args_list))
        self.assertTrue(any("开始处理" in call.args[1] for call in log.call_args_list))

    def test_async_cancel_terminates_in_flight_workers_without_join_wait(self):
        stop_event = Event()
        process_stop_event = Event()
        FakeExecutor.cancel_event = stop_event
        executor = FakeExecutor()
        progress = FakeProgress()

        class FakeContext:
            def Event(self):
                return process_stop_event

        original_thread = __import__("threading").Thread

        def thread_factory(target, *args, **kwargs):
            if getattr(target, "__name__", None) == "_writer_loop":
                return FakeWriter()
            return original_thread(target=target, *args, **kwargs)

        with patch("music_id.service.Thread", side_effect=thread_factory), patch(
            "music_id.service._writer_loop"
        ), patch("music_id.service.multiprocessing.get_context", return_value=FakeContext()), patch(
            "music_id.service.ProcessPoolExecutor", return_value=executor
        ), patch("music_id.service.tqdm", return_value=progress):
            with self.assertRaisesRegex(BuildCancelledError, "worker processes stopped"):
                _build_async_writer_pipeline(
                    db_path=self.db_path,
                    files_to_process=[self.audio_path],
                    failed=[],
                    thread_count=1,
                    max_pending_futures=1,
                    write_batch_size=1,
                    write_queue_size=1,
                    stop_event=stop_event,
                )

        self.assertTrue(process_stop_event.is_set())
        self.assertTrue(executor.process.terminated)
        self.assertTrue(executor.process.joined)
        self.assertEqual(executor.shutdown_args, (False, True))
        self.assertTrue(progress.closed)
        FakeExecutor.cancel_event = None

    def test_first_auto_build_with_log_callback_does_not_fail_on_missing_reason(self):
        with tempfile.TemporaryDirectory() as missing_dir:
            library = Path(missing_dir) / "fresh_lib"
            library.mkdir()
            audio = library / "track.wav"
            audio.write_bytes(b"audio")
            progress = Mock()
            log = Mock()
            db_path = get_index_paths(library)["db_path"]

            def fake_build(library_dir, **kwargs):
                index = FingerprintIndex(db_path, mode="build")
                try:
                    stat = audio.stat()
                    index.add_song_result_batch([
                        {
                            "path": str(audio.resolve()),
                            "file_size": stat.st_size,
                            "mtime": stat.st_mtime,
                            "duration": 1.0,
                            "fingerprints": [],
                        }
                    ])
                    index.set_metadata("library_info", {
                        "library_dir": str(library.resolve()),
                        "library_files": _current_library_files([audio], library),
                        "fingerprint_config_signature": _fingerprint_config_signature(),
                    })
                finally:
                    index.close()
                return {}

            with patch("music_id.service.build_library", side_effect=fake_build):
                result_db = ensure_index_exists(
                    library,
                    auto_build=True,
                    progress_callback=progress,
                    log_callback=log,
                )

            self.assertEqual(Path(result_db).resolve(), db_path.resolve())
            self.assertTrue(any("索引不存在" in call.args[0] for call in progress.call_args_list))
            self.assertTrue(any("index does not exist" in call.args[1] for call in log.call_args_list))

    def test_query_library_does_not_print_debug_to_stdout(self):
        import io
        from contextlib import redirect_stdout

        query_file = self.library / "missing.wav"
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            with self.assertRaises(Exception):
                query_library(self.library, query_file)
        self.assertNotIn("[DEBUG]", stdout.getvalue())

    def test_query_progress_fraction_is_monotonic_after_auto_build(self):
        from music_id.service import query_progress_fraction

        stages = [
            ("检查曲库索引...", False),
            ("索引不存在，开始构建曲库指纹...", False),
            ("更新曲库索引 [1/2]: Processed files: 1/2", False),
            ("更新曲库索引 [2/2]: 构建完成", False),
            ("加载音频...", True),
            ("验证音频时长...", True),
            ("提取指纹...", True),
            ("计算频谱...", True),
            ("检测峰值...", True),
            ("生成指纹...", True),
            ("检索曲库...", True),
            ("检索曲库 [1/2]", True),
            ("检索曲库 [2/2]", True),
        ]
        values = [query_progress_fraction(msg, index_updated=updated) for msg, updated in stages]
        self.assertTrue(all(v is not None for v in values))
        for prev, curr in zip(values, values[1:]):
            self.assertGreaterEqual(curr, prev)
        self.assertAlmostEqual(values[-1], 1.0)


if __name__ == "__main__":
    unittest.main()

import json
import os
import tempfile
from pathlib import Path
from typing import Dict, Iterable, List

from music_id.config import INDEX, SUPPORTED_EXTENSIONS


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def resolve_path(path: Path) -> Path:
    """Absolute path that still works when the volume cannot be canonicalized.

    WinFsp memory drives accept open and stat, but reject the final-path query
    used by Path.resolve() with WinError 1005.
    """
    path = Path(path)
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def is_audio_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS


def scan_audio_files(library_dir: Path) -> List[Path]:
    if not library_dir.exists():
        raise FileNotFoundError(f"Library directory does not exist: {library_dir}")
    if not library_dir.is_dir():
        raise NotADirectoryError(f"Library path is not a directory: {library_dir}")

    files: List[Path] = []
    visited_dirs = set()
    index_dir_name = INDEX.index_dir_name

    def ignore_error(_exc: OSError) -> None:
        return

    for current_root, dirnames, filenames in os.walk(
        library_dir,
        topdown=True,
        onerror=ignore_error,
        followlinks=True,
    ):
        root_path = Path(current_root)
        try:
            stat = root_path.stat()
            dir_key = (stat.st_dev, stat.st_ino)
        except OSError:
            dirnames[:] = []
            continue
        if dir_key in visited_dirs:
            dirnames[:] = []
            continue
        visited_dirs.add(dir_key)

        dirnames[:] = [name for name in dirnames if name != index_dir_name]
        for filename in filenames:
            candidate = root_path / filename
            try:
                if is_audio_file(candidate):
                    files.append(candidate)
            except OSError:
                continue

    files.sort()
    return files


def get_index_paths(library_dir: Path) -> Dict[str, Path]:
    return {
        "index_dir": INDEX.index_dir(library_dir),
        "db_path": INDEX.db_path(library_dir),
        "metadata_path": INDEX.metadata_path(library_dir),
    }


def save_json(path: Path, data: Dict) -> None:
    ensure_dir(path.parent)
    file_descriptor, temporary_path = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary_path, path)
    except Exception:
        Path(temporary_path).unlink(missing_ok=True)
        raise


def load_json(path: Path) -> Dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def relative_to_or_self(path: Path, base: Path) -> str:
    try:
        return str(path.relative_to(base))
    except ValueError:
        return str(path)


def chunked(items: Iterable, batch_size: int):
    batch = []
    for item in items:
        batch.append(item)
        if len(batch) >= batch_size:
            yield batch
            batch = []
    if batch:
        yield batch


def seconds_from_frames(frame_index: int, sample_rate: int, hop_length: int) -> float:
    return frame_index * hop_length / float(sample_rate)


def format_seconds(value: float) -> str:
    return f"{value:.2f}s"
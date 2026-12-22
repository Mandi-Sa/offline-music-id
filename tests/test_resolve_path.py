import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from music_id.fingerprint import Fingerprint
from music_id.index_db import FingerprintIndex
from music_id.service import _current_library_files, _fingerprint_config_signature, ensure_index_exists, get_library_info
from music_id.utils import get_index_paths, resolve_path


class ResolvePathTests(unittest.TestCase):
    def test_uses_canonical_path_when_available(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            audio = Path(temporary) / "clip.wav"
            audio.write_bytes(b"x")
            self.assertEqual(resolve_path(audio), audio.resolve())

    def test_falls_back_when_volume_rejects_canonical_path(self) -> None:
        audio = Path(r"R:\clip.m4a")
        with patch.object(Path, "resolve", side_effect=OSError(1005, "unrecognized volume", str(audio))):
            self.assertEqual(resolve_path(audio), audio.absolute())

    def test_library_info_ensure_index_and_rebase_work_when_resolve_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            library = Path(temporary) / "library"
            library.mkdir()
            audio = library / "clip.wav"
            audio.write_bytes(b"audio")
            stat = audio.stat()
            db_path = get_index_paths(library)["db_path"]
            index = FingerprintIndex(db_path, mode="build")
            try:
                index.add_song_result_batch([
                    {
                        "path": str(audio.absolute()),
                        "file_size": stat.st_size,
                        "mtime": stat.st_mtime,
                        "duration": 10.0,
                        "fingerprints": [Fingerprint(1, 2, 3, 4, 5)],
                    }
                ])
                index.set_metadata("library_info", {
                    "library_dir": str(library.absolute()),
                    "library_files": _current_library_files([audio], library),
                    "fingerprint_config_signature": _fingerprint_config_signature(),
                })
            finally:
                index.close()

            with patch.object(Path, "resolve", side_effect=OSError(1005, "unrecognized volume")):
                info = get_library_info(library)
                self.assertTrue(info["index_exists"])
                self.assertFalse(info["needs_update"])
                self.assertEqual(ensure_index_exists(library, auto_build=False), db_path.absolute())

                rebased = FingerprintIndex(db_path, mode="build")
                try:
                    new_root = Path(temporary) / "moved"
                    self.assertEqual(rebased.rebase_song_paths(library, new_root), 1)
                    self.assertEqual(rebased.get_song_path(1), str(new_root.absolute() / "clip.wav"))
                finally:
                    rebased.close()


if __name__ == "__main__":
    unittest.main()

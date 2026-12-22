from pathlib import Path
import tempfile
import unittest

from music_id.fingerprint import Fingerprint
from music_id.index_db import FingerprintIndex
from music_id.service import (
    _current_library_files,
    _fingerprint_config_payload,
    _fingerprint_config_signature,
    _load_index_metadata,
    _migrate_legacy_index_metadata,
)
from music_id.utils import get_index_paths


class LegacyIndexMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.library = Path(self.temp_dir.name) / "library"
        self.library.mkdir()
        self.audio = self.library / "track.wav"
        self.audio.write_bytes(b"indexed audio")
        self.db_path = get_index_paths(self.library)["db_path"]
        self.db_path.parent.mkdir(parents=True)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _make_legacy_index(self, processed_files=1, failed_files=None, fingerprints=None):
        stat = self.audio.stat()
        index = FingerprintIndex(self.db_path, mode="build")
        index.add_song_result_batch([
            {
                "path": str(self.audio.resolve()),
                "file_size": stat.st_size,
                "mtime": stat.st_mtime,
                "duration": 10.0,
                "fingerprints": fingerprints if fingerprints is not None else [Fingerprint(55, 1, 1, 2, 3)],
            }
        ])
        current = _fingerprint_config_payload()
        legacy_config = {
            "audio": current["audio"],
            "spectrogram": current["spectrogram"],
            "peaks": current["peaks"],
            "fingerprint": dict(current["fingerprint"]),
        }
        legacy_config["fingerprint"]["query_neighbor_freq_bins"] = 1
        index.set_metadata("library_info", {
            "library_dir": str(self.library.resolve()),
            "song_count": 1,
            "fingerprint_count": len(fingerprints if fingerprints is not None else [1]),
            "processed_files": processed_files,
            "failed_files": failed_files or [],
            "config": legacy_config,
        })
        index.close()

    def test_compatible_complete_legacy_index_migrates_inventory_only(self):
        self._make_legacy_index(fingerprints=[Fingerprint(55, 1, 1, 2, 3)])
        metadata = _load_index_metadata(self.db_path)

        migrated = _migrate_legacy_index_metadata(
            self.db_path,
            get_index_paths(self.library)["metadata_path"],
            self.library,
            [self.audio],
            metadata,
        )

        self.assertTrue(migrated)
        index = FingerprintIndex(self.db_path, mode="query")
        try:
            self.assertEqual(len(index.query_hashes([55])), 1)
            self.assertEqual(index.get_song_count(), 1)
        finally:
            index.close()
        updated = _load_index_metadata(self.db_path)
        self.assertEqual(updated["library_files"], _current_library_files([self.audio], self.library))
        self.assertEqual(updated["fingerprint_config_signature"], _fingerprint_config_signature())

    def test_successfully_processed_and_skipped_files_allow_migration(self):
        self._make_legacy_index(processed_files=1)
        metadata = _load_index_metadata(self.db_path)
        metadata["processed_files"] = 0
        metadata["skipped_files"] = 1

        self.assertTrue(_migrate_legacy_index_metadata(
            self.db_path,
            get_index_paths(self.library)["metadata_path"],
            self.library,
            [self.audio],
            metadata,
        ))

    def test_incomplete_or_failed_legacy_index_is_not_migrated(self):
        self._make_legacy_index(processed_files=0)
        metadata = _load_index_metadata(self.db_path)
        self.assertFalse(_migrate_legacy_index_metadata(
            self.db_path,
            get_index_paths(self.library)["metadata_path"],
            self.library,
            [self.audio],
            metadata,
        ))

        metadata["processed_files"] = 1
        metadata["failed_files"] = [{"file": str(self.audio), "error": "decode failed"}]
        self.assertFalse(_migrate_legacy_index_metadata(
            self.db_path,
            get_index_paths(self.library)["metadata_path"],
            self.library,
            [self.audio],
            metadata,
        ))

    def test_changed_file_is_not_migrated_even_if_old_build_completed(self):
        self._make_legacy_index()
        self.audio.write_bytes(b"changed audio contents")
        metadata = _load_index_metadata(self.db_path)

        self.assertFalse(_migrate_legacy_index_metadata(
            self.db_path,
            get_index_paths(self.library)["metadata_path"],
            self.library,
            [self.audio],
            metadata,
        ))


if __name__ == "__main__":
    unittest.main()

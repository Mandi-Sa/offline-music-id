import sqlite3
import tempfile
import unittest
from pathlib import Path

from music_id.index_db import FingerprintIndex


class IndexDbHardeningTests(unittest.TestCase):
    def test_close_rolls_back_uncommitted_transaction(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "index.db"
            index = FingerprintIndex(db_path, mode="build")
            index.begin()
            index.add_song("uncommitted.wav", 1, 1.0, 2.0)
            index.close()

            reopened = FingerprintIndex(db_path, mode="query")
            try:
                self.assertEqual(reopened.get_song_count(), 0)
            finally:
                reopened.close()

    def test_merge_shard_preserves_original_exception(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dest = root / "index.db"
            bad_shard = root / "bad.db"
            conn = sqlite3.connect(str(bad_shard))
            conn.execute("CREATE TABLE unrelated (id INTEGER)")
            conn.commit()
            conn.close()

            index = FingerprintIndex(dest, mode="build")
            try:
                with self.assertRaisesRegex(sqlite3.OperationalError, "shard\\.songs"):
                    index.merge_shard(bad_shard)
            finally:
                index.close()

    def test_query_hashes_uses_covering_index(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "index.db"
            index = FingerprintIndex(db_path, mode="build")
            try:
                index.add_song_result_batch([
                    {
                        "path": "song.wav",
                        "file_size": 10,
                        "mtime": 1.0,
                        "duration": 5.0,
                        "fingerprints": [(42, 7)],
                    }
                ])
                plan = " ".join(
                    row[3]
                    for row in index.conn.execute(
                        "EXPLAIN QUERY PLAN SELECT hash_value, song_id, anchor_time "
                        "FROM fingerprints WHERE hash_value IN (?, ?)",
                        (42, 43),
                    ).fetchall()
                )
            finally:
                index.close()

            self.assertIn("COVERING INDEX idx_fingerprints_hash", plan)

    def test_add_song_result_batch_deduplicates_duplicate_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "index.db"
            index = FingerprintIndex(db_path, mode="build")
            try:
                written = index.add_song_result_batch([
                    {
                        "path": "dup.wav",
                        "file_size": 10,
                        "mtime": 1.0,
                        "duration": 5.0,
                        "fingerprints": [(1, 1), (2, 2)],
                    },
                    {
                        "path": "dup.wav",
                        "file_size": 20,
                        "mtime": 2.0,
                        "duration": 6.0,
                        "fingerprints": [(3, 3)],
                    },
                ])
                self.assertEqual(written, 1)
                self.assertEqual(index.get_song_count(), 1)
                self.assertEqual(index.get_fingerprint_count(), 1)
                self.assertEqual(index.fingerprint_rows_for_song(1), [(3, 3)])
            finally:
                index.close()

    def test_prepare_for_atomic_replace_removes_wal_sidecars(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "index.db"
            index = FingerprintIndex(db_path, mode="build")
            try:
                index.add_song("a.wav", 1, 1.0, 2.0)
                index.prepare_for_atomic_replace()
            finally:
                index.close()

            self.assertTrue(db_path.exists())
            self.assertFalse(Path(f"{db_path}-wal").exists())
            self.assertFalse(Path(f"{db_path}-shm").exists())


if __name__ == "__main__":
    unittest.main()

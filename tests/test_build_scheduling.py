import tempfile
import unittest
import wave
from concurrent.futures import Future
from pathlib import Path
from queue import Queue
from unittest.mock import patch

import numpy as np

from music_id.index_db import FingerprintIndex
from music_id.service import _build_async_writer_pipeline, build_library


class RecordingQueue(Queue):
    latest = None

    def __init__(self, maxsize=0):
        super().__init__(maxsize=maxsize)
        self.submitted_at_put = []
        self.executor = None
        RecordingQueue.latest = self

    def put(self, item, block=True, timeout=None):
        if item is not None and self.executor is not None:
            self.submitted_at_put.append(len(self.executor.submitted))
        return super().put(item, block=block, timeout=timeout)


class ImmediateExecutor:
    def __init__(self, *args, **kwargs):
        self.submitted = []
        self._processes = {}
        self.shutdown_args = None
        RecordingQueue.latest.executor = self

    def submit(self, fn, audio_path):
        self.submitted.append(audio_path)
        future = Future()
        future.set_result(
            {
                "path": audio_path,
                "file_size": 1,
                "mtime": 1.0,
                "duration": 1.0,
                "fingerprints": [],
            }
        )
        return future

    def shutdown(self, wait=True, cancel_futures=False):
        self.shutdown_args = (wait, cancel_futures)


class BuildSchedulingTests(unittest.TestCase):
    def test_next_file_is_submitted_before_the_finished_one_waits_to_be_written(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "index.db"
            files = [Path(directory) / f"track-{index}.wav" for index in range(4)]

            def complete_all(in_flight, timeout=None, return_when=None):
                return set(in_flight), set()

            with patch("music_id.service.Queue", RecordingQueue), patch(
                "music_id.service.ProcessPoolExecutor", ImmediateExecutor
            ), patch("music_id.service.wait", side_effect=complete_all), patch(
                "music_id.service.tqdm"
            ) as progress:
                progress.return_value.update.return_value = None
                progress.return_value.close.return_value = None
                written = _build_async_writer_pipeline(
                    db_path,
                    files,
                    [],
                    thread_count=2,
                    max_pending_futures=2,
                    write_batch_size=8,
                    write_queue_size=8,
                )

            self.assertEqual(written, 4)
            self.assertEqual(RecordingQueue.latest.submitted_at_put[0], 3)

    def test_packed_fingerprint_array_is_stored(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "index.db"
            packed = np.asarray([[11, 5], [12, 9]], dtype=np.int64)
            index = FingerprintIndex(db_path, mode="build")
            try:
                stored = index.add_song_result_batch(
                    [
                        {
                            "path": "song.wav",
                            "file_size": 3,
                            "mtime": 4.0,
                            "duration": 5.0,
                            "fingerprints": packed,
                        }
                    ]
                )
                self.assertEqual(stored, 1)
                self.assertEqual(index.get_fingerprint_count(), 2)
                self.assertEqual(
                    index.fingerprint_rows_for_song(1),
                    [(11, 5), (12, 9)],
                )
            finally:
                index.close()

    def test_bulk_load_drops_hash_index_until_the_database_is_reopened(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "index.db"
            index = FingerprintIndex(db_path, mode="build")
            try:
                index.begin_bulk_load()
                names = {
                    row[0]
                    for row in index.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
                }
                self.assertNotIn("idx_fingerprints_hash", names)
                index.add_song_result_batch(
                    [
                        {
                            "path": "song.wav",
                            "file_size": 3,
                            "mtime": 4.0,
                            "duration": 5.0,
                            "fingerprints": [(11, 5)],
                        }
                    ]
                )
                index.finish_bulk_load()
            finally:
                index.close()

            reopened = FingerprintIndex(db_path, mode="query")
            try:
                names = {
                    row[0]
                    for row in reopened.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
                }
                self.assertIn("idx_fingerprints_hash", names)
                self.assertEqual(reopened.query_hashes([11]), [(11, 1, 5)])
            finally:
                reopened.close()

    def test_merge_shard_remaps_song_ids_and_reopens_with_hash_index(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "index.db"
            shard_path = root / "shard.db"
            shard = FingerprintIndex(shard_path, mode="build")
            try:
                shard.begin_bulk_load()
                shard.add_song_result_batch(
                    [
                        {
                            "path": "a.wav",
                            "file_size": 1,
                            "mtime": 2.0,
                            "duration": 3.0,
                            "fingerprints": [(4, 5), (6, 7)],
                        }
                    ]
                )
                shard.finish_bulk_load()
            finally:
                shard.close()

            merged = FingerprintIndex(destination, mode="build")
            try:
                merged.begin_bulk_load()
                self.assertEqual(merged.merge_shard(shard_path), 1)
                merged.finish_bulk_load()
            finally:
                merged.close()

            reopened = FingerprintIndex(destination, mode="query")
            try:
                self.assertCountEqual(reopened.query_hashes([4, 6]), [(4, 1, 5), (6, 1, 7)])
            finally:
                reopened.close()

    def test_rebuild_leaves_a_queryable_hash_index(self):
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "library"
            library.mkdir()
            audio = library / "tone.wav"
            with wave.open(str(audio), "w") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(8000)
                handle.writeframes(b"\x00\x01" * 8000)
            build_library(library, rebuild=True, thread_count=1)
            db_path = library / ".fingerprint_index" / "index.db"
            index = FingerprintIndex(db_path, mode="query")
            try:
                names = {
                    row[0]
                    for row in index.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
                }
                self.assertIn("idx_fingerprints_hash", names)
                self.assertGreaterEqual(index.get_song_count(), 1)
            finally:
                index.close()

    def test_parallel_rebuild_merges_per_worker_shards(self):
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "library"
            library.mkdir()
            for name in ("a.wav", "b.wav"):
                with wave.open(str(library / name), "w") as handle:
                    handle.setnchannels(1)
                    handle.setsampwidth(2)
                    handle.setframerate(8000)
                    handle.writeframes(b"\x00\x01" * 8000)
            metadata = build_library(library, rebuild=True, thread_count=2)
            self.assertEqual(metadata["song_count"], 2)
            index = FingerprintIndex(library / ".fingerprint_index" / "index.db", mode="query")
            try:
                names = {
                    row[0]
                    for row in index.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
                }
                self.assertIn("idx_fingerprints_hash", names)
                self.assertEqual(index.get_song_count(), 2)
                self.assertGreater(index.get_fingerprint_count(), 0)
            finally:
                index.close()


if __name__ == "__main__":
    unittest.main()

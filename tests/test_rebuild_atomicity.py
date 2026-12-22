import tempfile
import unittest
from pathlib import Path
from queue import Queue
from shutil import move
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from music_id.fingerprint import Fingerprint
from music_id.index_db import FingerprintIndex
from music_id.service import (
    BuildCancelledError,
    EmptyIndexError,
    LibraryBuildError,
    StaleIndexError,
    _current_library_files,
    _enqueue_writer_item,
    _fingerprint_config_signature,
    _stop_writer,
    build_library,
    ensure_index_exists,
    get_library_info,
)
from music_id.utils import get_index_paths


class AtomicRebuildTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.library_dir = Path(self.temp_dir.name) / "library"
        self.library_dir.mkdir()
        self.audio_path = self.library_dir / "track.wav"
        self.audio_path.write_bytes(b"placeholder audio")
        self.db_path = get_index_paths(self.library_dir)["db_path"]
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._seed_existing_index()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _seed_existing_index(self):
        stat = self.audio_path.stat()
        index = FingerprintIndex(self.db_path, mode="build")
        try:
            index.add_song_result_batch([
                {
                    "path": str(self.audio_path.resolve()),
                    "file_size": stat.st_size,
                    "mtime": stat.st_mtime,
                    "duration": 10.0,
                    "fingerprints": [Fingerprint(123, 4, 1, 2, 3)],
                }
            ])
        finally:
            index.close()

    def _existing_fingerprint_count(self):
        index = FingerprintIndex(self.db_path, mode="query")
        try:
            return index.get_fingerprint_count()
        finally:
            index.close()

    def _mock_processed_item(self, *args, **kwargs):
        stat = self.audio_path.stat()
        return {
            "path": str(self.audio_path.resolve()),
            "file_size": stat.st_size,
            "mtime": stat.st_mtime,
            "duration": 11.0,
            "fingerprints": [Fingerprint(456, 5, 2, 3, 4)],
        }

    def test_cancelled_rebuild_preserves_existing_index(self):
        stop_event = Event()

        def cancel_after_first_progress(current, total, message):
            stop_event.set()

        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item):
            with self.assertRaises(BuildCancelledError):
                build_library(
                    self.library_dir,
                    rebuild=True,
                    thread_count=1,
                    stop_event=stop_event,
                    progress_callback=cancel_after_first_progress,
                )

        self.assertEqual(self._existing_fingerprint_count(), 1)

    def test_cancelled_incremental_song_preserves_previous_fingerprints(self):
        self.audio_path.write_bytes(b"changed audio contents")
        stop_event = Event()
        stat = self.audio_path.stat()

        def cancelled_item(*args, **kwargs):
            stop_event.set()
            return {
                "path": str(self.audio_path.resolve()),
                "file_size": stat.st_size,
                "mtime": stat.st_mtime,
                "duration": 11.0,
                "fingerprints": [],
            }

        with patch("music_id.service._process_audio_for_index", side_effect=cancelled_item):
            with self.assertRaises(BuildCancelledError):
                build_library(
                    self.library_dir,
                    rebuild=False,
                    thread_count=1,
                    stop_event=stop_event,
                )

        index = FingerprintIndex(self.db_path, mode="query")
        try:
            self.assertEqual(index.get_fingerprint_count(), 1)
            self.assertEqual(len(index.query_hashes([123])), 1)
        finally:
            index.close()

        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item):
            metadata = build_library(self.library_dir, rebuild=False, thread_count=1)

        self.assertEqual(metadata["processed_files"], 1)
        index = FingerprintIndex(self.db_path, mode="query")
        try:
            self.assertEqual(len(index.query_hashes([456])), 1)
            self.assertEqual(index.query_hashes([123]), [])
        finally:
            index.close()

    def test_failed_incremental_update_removes_stale_song_and_blocks_queries(self):
        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item):
            build_library(self.library_dir, rebuild=True, thread_count=1)

        self.audio_path.write_bytes(b"changed audio that can no longer be decoded")
        with patch("music_id.service._process_audio_for_index", side_effect=RuntimeError("decode failed")):
            with self.assertRaisesRegex(LibraryBuildError, "stale index entry was removed"):
                build_library(self.library_dir, rebuild=False, thread_count=1)

        index = FingerprintIndex(self.db_path, mode="query")
        try:
            self.assertEqual(index.query_hashes([123]), [])
            self.assertEqual(index.get_song_count(), 0)
        finally:
            index.close()

        info = get_library_info(self.library_dir)
        self.assertTrue(info["needs_update"])
        with self.assertRaises(StaleIndexError):
            ensure_index_exists(self.library_dir, auto_build=False)

    def test_empty_library_build_removes_stale_song_records(self):
        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item):
            build_library(self.library_dir, rebuild=True, thread_count=1)

        self.audio_path.unlink()
        metadata = build_library(self.library_dir, rebuild=False, thread_count=1)

        self.assertEqual(metadata["song_count"], 0)
        self.assertEqual(metadata["fingerprint_count"], 0)
        info = get_library_info(self.library_dir)
        self.assertTrue(info["empty_library"])
        self.assertFalse(info["needs_update"])
        self.assertEqual(info["song_count"], 0)
        with self.assertRaises(EmptyIndexError):
            ensure_index_exists(self.library_dir, auto_build=False)
        with self.assertRaises(EmptyIndexError):
            ensure_index_exists(self.library_dir, auto_build=True)

    def test_file_failure_during_rebuild_preserves_existing_index(self):
        with patch("music_id.service._process_audio_for_index", side_effect=RuntimeError("decode failed")):
            with self.assertRaisesRegex(LibraryBuildError, "existing index was preserved"):
                build_library(self.library_dir, rebuild=True, thread_count=1)

        self.assertEqual(self._existing_fingerprint_count(), 1)

    def test_writer_failure_during_rebuild_preserves_existing_index(self):
        def fail_writer(db_path, write_queue, write_batch_size, state, defer_hash_index=False):
            state["error"] = RuntimeError("database write failed")

        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item):
            with patch("music_id.service._writer_loop", side_effect=fail_writer):
                with self.assertRaisesRegex(RuntimeError, "database write failed"):
                    build_library(self.library_dir, rebuild=True, thread_count=1)

        self.assertEqual(self._existing_fingerprint_count(), 1)

    def test_writer_initialization_failure_preserves_existing_index(self):
        original_index = FingerprintIndex
        staging_instances = 0

        def fail_writer_initialization(db_path, mode="query"):
            nonlocal staging_instances
            if Path(db_path).name.startswith(".music-id-rebuild-"):
                staging_instances += 1
                if staging_instances == 2:
                    raise RuntimeError("database writer initialization failed")
            return original_index(db_path, mode=mode)

        with patch("music_id.service.FingerprintIndex", side_effect=fail_writer_initialization):
            with self.assertRaisesRegex(RuntimeError, "writer initialization failed"):
                build_library(self.library_dir, rebuild=True, thread_count=1)

        self.assertEqual(self._existing_fingerprint_count(), 1)

    def test_rebuild_metadata_tracks_inventory_and_fingerprint_configuration(self):
        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item):
            metadata = build_library(self.library_dir, rebuild=True, thread_count=1)

        self.assertEqual(metadata["library_files"]["track.wav"]["file_size"], self.audio_path.stat().st_size)
        self.assertEqual(
            metadata["fingerprint_config_signature"],
            _fingerprint_config_signature(),
        )
        self.assertFalse(get_library_info(self.library_dir)["needs_update"])

    def test_changed_library_inventory_is_marked_stale_and_query_is_blocked(self):
        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item):
            build_library(self.library_dir, rebuild=True, thread_count=1)

        self.audio_path.write_bytes(b"different content with changed size")
        info = get_library_info(self.library_dir)
        self.assertTrue(info["needs_update"])
        self.assertEqual(info["stale_reason"], "library files have changed")

        with self.assertRaisesRegex(StaleIndexError, "library files have changed"):
            ensure_index_exists(self.library_dir, auto_build=False)

    def test_changed_fingerprint_configuration_forces_full_rebuild(self):
        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item) as process:
            build_library(self.library_dir, rebuild=True, thread_count=1)
            process.reset_mock()
            with patch("music_id.service._fingerprint_config_signature", return_value="changed-signature"):
                metadata = build_library(self.library_dir, rebuild=False, thread_count=1)

        self.assertEqual(process.call_count, 1)
        self.assertEqual(metadata["fingerprint_config_signature"], "changed-signature")

    def test_moved_library_rebases_song_paths_and_keeps_index_fresh(self):
        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item):
            build_library(self.library_dir, rebuild=True, thread_count=1)

        old_root = self.library_dir
        new_root = old_root.parent / f"{old_root.name}-moved"
        move(str(old_root), str(new_root))
        self.library_dir = new_root
        self.audio_path = new_root / "track.wav"
        self.db_path = get_index_paths(new_root)["db_path"]

        self.assertFalse(get_library_info(new_root)["needs_update"])
        ensure_index_exists(new_root, auto_build=False)
        index = FingerprintIndex(self.db_path, mode="query")
        try:
            song = next(iter(index.get_song_info_map().values()))
            self.assertEqual(Path(song["path"]), self.audio_path.resolve())
        finally:
            index.close()

    def test_writer_queue_operations_surface_errors_when_queue_is_full(self):
        write_queue = Queue(maxsize=1)
        write_queue.put({"queued": True})
        state = {"error": RuntimeError("database write failed")}
        dead_writer = SimpleNamespace(is_alive=lambda: False, join=lambda: None)

        with self.assertRaisesRegex(RuntimeError, "database write failed"):
            _enqueue_writer_item(write_queue, {"next": True}, state)

        with self.assertRaisesRegex(RuntimeError, "database write failed"):
            _stop_writer(write_queue, dead_writer, state)

    def test_successful_rebuild_atomically_replaces_existing_index(self):
        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item):
            metadata = build_library(self.library_dir, rebuild=True, thread_count=1)

        self.assertEqual(metadata["song_count"], 1)
        index = FingerprintIndex(self.db_path, mode="query")
        try:
            self.assertEqual(index.get_fingerprint_count(), 1)
            self.assertEqual(len(index.query_hashes([456])), 1)
            self.assertEqual(index.query_hashes([123]), [])
        finally:
            index.close()

        leftovers = list(self.db_path.parent.glob(".music-id-rebuild-*.db*"))
        self.assertEqual(leftovers, [])

    def test_rebuild_removes_stale_wal_and_shm_sidecars(self):
        wal_path = Path(f"{self.db_path}-wal")
        shm_path = Path(f"{self.db_path}-shm")
        wal_path.write_bytes(b"stale wal")
        shm_path.write_bytes(b"stale shm")

        with patch("music_id.service._process_audio_for_index", side_effect=self._mock_processed_item):
            build_library(self.library_dir, rebuild=True, thread_count=1)

        self.assertFalse(wal_path.exists())
        self.assertFalse(shm_path.exists())
        self.assertEqual(self._existing_fingerprint_count(), 1)

    def test_external_path_in_inventory_never_uses_none_key(self):
        from music_id.service import _relative_index_path

        external = self.library_dir.parent / "outside.wav"
        key = _relative_index_path(str(external), self.library_dir)
        self.assertIsInstance(key, str)
        self.assertEqual(key, str(external.resolve()))

        in_library_alias = self.library_dir / "linked.wav"
        self.assertEqual(_relative_index_path(str(in_library_alias), self.library_dir), "linked.wav")

    def test_scan_audio_files_skips_index_directory(self):
        from music_id.utils import scan_audio_files

        index_audio = self.db_path.parent / "stray.wav"
        index_audio.write_bytes(b"ignore me")
        found = scan_audio_files(self.library_dir)
        self.assertIn(self.audio_path, found)
        self.assertNotIn(index_audio, found)


if __name__ == "__main__":
    unittest.main()

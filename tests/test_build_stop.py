from concurrent.futures import Future, ProcessPoolExecutor
import multiprocessing
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from music_id.fingerprint import Fingerprint
from music_id.index_db import FingerprintIndex
from music_id.service import (
    BuildCancelledError,
    _initialize_build_worker,
    _worker_cancelled,
    _worker_config_payload,
    build_library,
)
from music_id.utils import get_index_paths


class BlockingProcess:
    def __init__(self):
        self.alive = False
        self.terminated = False
        self.killed = False
        self.joined = False

    def start(self):
        self.alive = True

    def is_alive(self):
        return self.alive

    def terminate(self):
        self.terminated = True
        self.alive = False

    def join(self, timeout=None):
        self.joined = True

    def kill(self):
        self.killed = True
        self.alive = False


class FakeExecutor:
    def __init__(self, stop_event, process_stop_event):
        self.process = BlockingProcess()
        self._processes = {1: self.process}
        self.stop_event = stop_event
        self.process_stop_event = process_stop_event
        self.shutdown_args = None

    def submit(self, fn, *args):
        self.process.start()
        self.stop_event.set()
        return Future()

    def shutdown(self, wait=True, cancel_futures=False):
        self.shutdown_args = (wait, cancel_futures)



def _set_shared_event(event):
    event.set()


class FakeContext:
    def __init__(self, process_stop_event):
        self.process_stop_event = process_stop_event

    def Event(self):
        return self.process_stop_event


def _check_worker_stop_event():
    return _worker_cancelled()


class BuildStopBehaviorTests(unittest.TestCase):
    def test_cancellation_event_reaches_real_spawned_process_pool_worker(self):
        context = multiprocessing.get_context("spawn")
        stop_event = context.Event()
        config = _worker_config_payload()
        with ProcessPoolExecutor(
            max_workers=1,
            mp_context=context,
            initializer=_initialize_build_worker,
            initargs=(config, stop_event),
        ) as executor:
            self.assertFalse(executor.submit(_check_worker_stop_event).result(timeout=15))
            stop_event.set()
            self.assertTrue(executor.submit(_check_worker_stop_event).result(timeout=15))

    def test_cancellation_event_is_shared_with_spawned_worker_process(self):
        context = multiprocessing.get_context("spawn")
        event = context.Event()
        process = context.Process(target=_set_shared_event, args=(event,))
        process.start()
        process.join(timeout=10)

        self.assertFalse(process.is_alive())
        self.assertEqual(process.exitcode, 0)
        self.assertTrue(event.is_set())

    def test_stop_event_terminates_active_process_pool_workers(self):
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "library"
            library.mkdir()
            audio = library / "track.wav"
            audio.write_bytes(b"audio")
            db_path = get_index_paths(library)["db_path"]
            index = FingerprintIndex(db_path, mode="build")
            stat = audio.stat()
            index.add_song_result_batch([
                {
                    "path": str(audio.resolve()),
                    "file_size": stat.st_size,
                    "mtime": stat.st_mtime,
                    "duration": 10.0,
                    "fingerprints": [Fingerprint(123, 1, 1, 2, 3)],
                }
            ])
            index.close()

            stop_event = threading.Event()
            process_stop_event = threading.Event()
            executor = FakeExecutor(stop_event, process_stop_event)
            progress = type("Progress", (), {"close": lambda self: None, "update": lambda self, value: None})()

            def wait_for_bridge(*args, **kwargs):
                deadline = time.time() + 1
                while time.time() < deadline and not process_stop_event.is_set():
                    time.sleep(0.005)
                return set(), set()

            with patch("music_id.service.multiprocessing.get_context", return_value=FakeContext(process_stop_event)), patch(
                "music_id.service.ProcessPoolExecutor", return_value=executor
            ), patch("music_id.service.wait", side_effect=wait_for_bridge), patch(
                "music_id.service.tqdm", return_value=progress
            ), patch("music_id.service._writer_loop"):
                with self.assertRaisesRegex(BuildCancelledError, "worker processes stopped"):
                    build_library(
                        library,
                        rebuild=False,
                        thread_count=3,
                        stop_event=stop_event,
                    )

            self.assertTrue(process_stop_event.is_set())
            self.assertTrue(executor.process.terminated or executor.process.killed)
            self.assertTrue(executor.process.joined)
            self.assertEqual(executor.shutdown_args, (False, True))

    def test_executor_init_failure_cleans_shard_dir_and_env(self):
        import os
        from music_id.service import _build_async_writer_pipeline

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "index.db"
            before_env = os.environ.get("MUSIC_ID_SHARD_DIR")
            with patch("music_id.service.ProcessPoolExecutor", side_effect=RuntimeError("pool boom")):
                with self.assertRaisesRegex(RuntimeError, "pool boom"):
                    _build_async_writer_pipeline(
                        db_path=db_path,
                        files_to_process=[Path(directory) / "a.wav"],
                        failed=[],
                        thread_count=2,
                        max_pending_futures=2,
                        write_batch_size=2,
                        write_queue_size=4,
                        defer_hash_index=True,
                    )

            self.assertEqual(os.environ.get("MUSIC_ID_SHARD_DIR"), before_env)
            self.assertEqual(list(Path(directory).glob(".music-id-shards-*")), [])

    def test_keyboard_interrupt_terminates_workers_instead_of_waiting(self):
        from music_id.service import _build_async_writer_pipeline

        class InterruptExecutor:
            def __init__(self, *args, **kwargs):
                self.process = BlockingProcess()
                self.process.start()
                self._processes = {1: self.process}
                self.shutdown_args = None

            def submit(self, fn, *args):
                raise KeyboardInterrupt()

            def shutdown(self, wait=True, cancel_futures=False):
                self.shutdown_args = (wait, cancel_futures)

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "index.db"
            executor = InterruptExecutor()
            process_stop_event = threading.Event()
            with patch(
                "music_id.service.multiprocessing.get_context",
                return_value=FakeContext(process_stop_event),
            ), patch("music_id.service.ProcessPoolExecutor", return_value=executor), patch(
                "music_id.service._writer_loop"
            ):
                with self.assertRaises(KeyboardInterrupt):
                    _build_async_writer_pipeline(
                        db_path=db_path,
                        files_to_process=[Path(directory) / "a.wav"],
                        failed=[],
                        thread_count=2,
                        max_pending_futures=2,
                        write_batch_size=2,
                        write_queue_size=4,
                        defer_hash_index=True,
                    )

            self.assertTrue(process_stop_event.is_set())
            self.assertTrue(executor.process.terminated or executor.process.killed)
            self.assertEqual(executor.shutdown_args, (False, True))
            self.assertEqual(list(Path(directory).glob(".music-id-shards-*")), [])


if __name__ == "__main__":
    unittest.main()

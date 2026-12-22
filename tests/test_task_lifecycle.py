import unittest
from threading import Event, Thread

from music_id.task_lifecycle import TaskCoordinator


class TaskCoordinatorTests(unittest.TestCase):
    def test_active_task_blocks_build_and_query_until_worker_finishes(self):
        coordinator = TaskCoordinator()
        build = coordinator.try_start("build")

        self.assertIsNotNone(build)
        self.assertIsNone(coordinator.try_start("query"))
        self.assertEqual(coordinator.active_kind(), "build")

        self.assertTrue(coordinator.finish(build))
        query = coordinator.try_start("query")
        self.assertIsNotNone(query)
        self.assertEqual(coordinator.active_kind(), "query")

    def test_cancel_requests_stop_without_releasing_task_ownership(self):
        coordinator = TaskCoordinator()
        task = coordinator.try_start("build")

        cancelled = coordinator.cancel_active()

        self.assertIs(cancelled, task)
        self.assertTrue(task.cancel_event.is_set())
        self.assertIsNone(coordinator.try_start("build"))
        self.assertTrue(coordinator.is_active(task))

        self.assertTrue(coordinator.finish(task))
        self.assertIsNone(coordinator.active_kind())

    def test_each_task_gets_a_fresh_cancel_event(self):
        coordinator = TaskCoordinator()
        first = coordinator.try_start("query")
        coordinator.cancel_active()
        coordinator.finish(first)

        second = coordinator.try_start("query")

        self.assertIsNot(first.cancel_event, second.cancel_event)
        self.assertFalse(second.cancel_event.is_set())

    def test_stop_and_immediate_restart_waits_for_worker_exit(self):
        for kind in ("build", "query"):
            with self.subTest(kind=kind):
                coordinator = TaskCoordinator()
                task = coordinator.try_start(kind)
                worker_entered = Event()
                allow_worker_exit = Event()

                def worker():
                    worker_entered.set()
                    allow_worker_exit.wait(timeout=1)
                    coordinator.finish(task)

                thread = Thread(target=worker)
                thread.start()
                self.assertTrue(worker_entered.wait(timeout=1))

                coordinator.cancel_active()
                self.assertIsNone(coordinator.try_start(kind))

                allow_worker_exit.set()
                thread.join(timeout=1)
                self.assertFalse(thread.is_alive())
                restarted = coordinator.try_start(kind)
                self.assertIsNotNone(restarted)

    def test_stale_completion_cannot_release_a_newer_task(self):
        coordinator = TaskCoordinator()
        first = coordinator.try_start("build")
        coordinator.finish(first)
        second = coordinator.try_start("query")

        self.assertFalse(coordinator.finish(first))
        self.assertTrue(coordinator.is_active(second))
        self.assertEqual(coordinator.active_kind(), "query")


if __name__ == "__main__":
    unittest.main()

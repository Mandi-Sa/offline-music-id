import unittest
from dataclasses import asdict

from music_id.config import BUILD


class BuildSettingsTests(unittest.TestCase):
    def test_worker_count_defaults_to_all_logical_cores_and_allows_user_tuning(self):
        import os
        from music_id.service import _resolve_build_runtime

        original = BUILD.max_workers
        try:
            BUILD.max_workers = os.cpu_count() or 1
            runtime = _resolve_build_runtime(None)
            self.assertEqual(runtime["effective_threads"], os.cpu_count() or 1)

            BUILD.max_workers = 24
            runtime = _resolve_build_runtime(None)
            self.assertEqual(runtime["effective_threads"], min(24, (os.cpu_count() or 1) * 2))
        finally:
            BUILD.max_workers = original

    def test_build_settings_only_expose_runtime_worker_control(self):
        self.assertEqual(asdict(BUILD), {"max_workers": BUILD.max_workers})
        self.assertFalse(hasattr(BUILD, "sequential_scan"))
        self.assertFalse(hasattr(BUILD, "prefetch_window"))
        self.assertFalse(hasattr(BUILD, "commit_every_n_files"))
        self.assertFalse(hasattr(BUILD, "prefer_locality_order"))


if __name__ == "__main__":
    unittest.main()

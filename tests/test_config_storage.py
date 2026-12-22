import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from music_id import config


class ConfigStorageTests(unittest.TestCase):
    def test_default_path_is_under_windows_appdata(self):
        with patch.object(config.sys, "platform", "win32"), patch.dict(
            os.environ,
            {"APPDATA": r"C:\Users\tester\AppData\Roaming"},
            clear=True,
        ):
            path = config._default_config_path()

        self.assertEqual(path, Path(r"C:\Users\tester\AppData\Roaming") / "MusicID" / "config.json")

    def test_environment_override_is_resolved(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {"MUSIC_ID_CONFIG": str(Path(directory) / "nested" / "config.json")},
            clear=True,
        ):
            path = config._default_config_path()

        self.assertTrue(path.is_absolute())
        self.assertEqual(path.name, "config.json")

    def test_save_and_load_work_from_different_current_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stable_config = root / "user-config" / "config.json"
            launch_a = root / "launch-a"
            launch_b = root / "launch-b"
            launch_a.mkdir()
            launch_b.mkdir()
            original_cwd = Path.cwd()
            original_sample_rate = config.AUDIO.sample_rate
            try:
                with patch.object(config, "CONFIG_FILE", stable_config):
                    os.chdir(launch_a)
                    config.AUDIO.sample_rate = 16000
                    config.save_config()
                    os.chdir(launch_b)
                    config.AUDIO.sample_rate = original_sample_rate
                    config.load_config()
            finally:
                os.chdir(original_cwd)
                config.AUDIO.sample_rate = original_sample_rate

            self.assertEqual(config.AUDIO.sample_rate, 16000)
            self.assertTrue(stable_config.is_file())
            self.assertFalse((launch_a / "config.json").exists())
            self.assertFalse((launch_b / "config.json").exists())

    def test_save_failure_raises_instead_of_reporting_success(self):
        with tempfile.TemporaryDirectory() as directory:
            unwritable_target = Path(directory) / "file" / "config.json"
            (Path(directory) / "file").write_text("not a directory", encoding="utf-8")
            with patch.object(config, "CONFIG_FILE", unwritable_target):
                with self.assertRaises(OSError):
                    config.save_config()


class ConfigMigrationTests(unittest.TestCase):
    def test_legacy_cwd_config_is_copied_to_stable_location_without_deleting_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "config.json"
            stable = root / "user" / "config.json"
            legacy.write_text('{"AUDIO": {"sample_rate": 16000}}', encoding="utf-8")
            with patch.object(config, "LEGACY_CONFIG_FILE", legacy), patch.object(
                config, "CONFIG_FILE", stable
            ):
                config.load_config()

            self.assertEqual(config.AUDIO.sample_rate, 16000)
            self.assertTrue(stable.is_file())
            self.assertTrue(legacy.is_file())


if __name__ == "__main__":
    unittest.main()

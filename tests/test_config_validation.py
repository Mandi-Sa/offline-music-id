import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from music_id import config


class ConfigValidationTests(unittest.TestCase):
    def setUp(self):
        self.objects = {
            "AUDIO": config.AUDIO,
            "SPECTROGRAM": config.SPECTROGRAM,
            "PEAKS": config.PEAKS,
            "FINGERPRINT": config.FINGERPRINT,
            "MATCH": config.MATCH,
            "LIVE": config.LIVE,
            "BUILD": config.BUILD,
            "DEBUG": config.DEBUG,
            "INDEX": config.INDEX,
        }
        self.snapshots = {
            name: config.asdict(obj)
            for name, obj in self.objects.items()
        }
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(self._restore_config)

    def _restore_config(self):
        for name, values in self.snapshots.items():
            obj = self.objects[name]
            for field_name, value in values.items():
                setattr(obj, field_name, value)

    def test_rejects_zero_offset_bin_before_matcher_division(self):
        config.MATCH.offset_bin_size_frames = 0
        with self.assertRaisesRegex(ValueError, "offset_bin_size_frames"):
            config.validate_config()

    def test_legacy_mono_flag_is_ignored(self):
        path = Path(self.temp_dir.name) / "config.json"
        path.write_text(
            json.dumps({"AUDIO": {"mono": False, "sample_rate": 16000}}),
            encoding="utf-8",
        )

        with patch.object(config, "CONFIG_FILE", path):
            config.load_config()

        self.assertEqual(config.AUDIO.sample_rate, 16000)
        self.assertFalse(hasattr(config.AUDIO, "mono"))

    def test_stereo_file_is_downmixed_to_one_channel(self):
        import numpy as np
        import soundfile as sf

        from music_id.audio import load_audio

        path = Path(self.temp_dir.name) / "stereo.wav"
        samples = 11025
        tone = np.linspace(-0.5, 0.5, samples, dtype=np.float32)
        sf.write(str(path), np.stack([tone, -tone], axis=1), 11025)

        loaded, sample_rate = load_audio(path, sample_rate=11025)

        self.assertEqual(loaded.ndim, 1)
        self.assertEqual(sample_rate, 11025)
        self.assertEqual(len(loaded), samples)

    def test_rejects_incompatible_transform_and_peak_ranges(self):
        config.SPECTROGRAM.hop_length = config.SPECTROGRAM.n_fft + 1
        with self.assertRaisesRegex(ValueError, "hop_length"):
            config.validate_config()

        config.SPECTROGRAM.hop_length = 256
        config.PEAKS.max_freq_hz = config.AUDIO.sample_rate
        with self.assertRaisesRegex(ValueError, "Nyquist"):
            config.validate_config()

    def test_rejects_nan_and_nonpositive_integer_settings(self):
        config.MATCH.min_confident_score = float("nan")
        with self.assertRaisesRegex(ValueError, "finite"):
            config.validate_config()

        config.MATCH.min_confident_score = 10.0
        config.FINGERPRINT.anchor_step = True
        with self.assertRaisesRegex(ValueError, "anchor_step"):
            config.validate_config()

    def test_invalid_saved_config_is_rolled_back_atomically(self):
        path = Path(self.temp_dir.name) / "config.json"
        path.write_text(
            json.dumps({"MATCH": {"offset_bin_size_frames": 0}, "AUDIO": {"sample_rate": 16000}}),
            encoding="utf-8",
        )

        with patch.object(config, "CONFIG_FILE", path):
            config.load_config()

        self.assertEqual(config.MATCH.offset_bin_size_frames, self.snapshots["MATCH"]["offset_bin_size_frames"])
        self.assertEqual(config.AUDIO.sample_rate, self.snapshots["AUDIO"]["sample_rate"])

    def test_invalid_gui_setting_is_rejected_before_saving(self):
        config.MATCH.offset_bin_size_frames = 0
        with self.assertRaisesRegex(ValueError, "offset_bin_size_frames"):
            config.save_config()

    def test_rejects_bool_as_float_and_non_bool_include_freq_delta(self):
        config.AUDIO.pre_emphasis = False
        with self.assertRaisesRegex(ValueError, "pre_emphasis"):
            config.validate_config()

        config.AUDIO.pre_emphasis = 0.97
        config.PEAKS.min_freq_hz = True
        with self.assertRaisesRegex(ValueError, "min_freq_hz"):
            config.validate_config()

        config.PEAKS.min_freq_hz = 120.0
        config.FINGERPRINT.include_freq_delta = "yes"
        with self.assertRaisesRegex(ValueError, "include_freq_delta"):
            config.validate_config()

    def test_rejects_odd_n_fft_extreme_whiten_window_and_invalid_hash_mod(self):
        config.SPECTROGRAM.n_fft = 2047
        with self.assertRaisesRegex(ValueError, "even"):
            config.validate_config()

        config.SPECTROGRAM.n_fft = 2048
        config.SPECTROGRAM.whiten_time_window_s = 120.0
        with self.assertRaisesRegex(ValueError, "whiten_time_window_s"):
            config.validate_config()

        config.SPECTROGRAM.whiten_time_window_s = 1.5
        for bad_mod in (1, 2**63):
            config.FINGERPRINT.hash_mod = bad_mod
            with self.subTest(hash_mod=bad_mod):
                with self.assertRaisesRegex(ValueError, "hash_mod"):
                    config.validate_config()

    def test_rejects_path_traversal_and_non_string_index_names(self):
        for bad_name in ("../escape", "sub/dir", "sub\\dir", "..", ".", 123):
            config.INDEX.index_dir_name = bad_name
            with self.subTest(index_dir_name=bad_name):
                with self.assertRaisesRegex(ValueError, "index_dir_name"):
                    config.validate_config()

    def test_supported_extensions_include_common_audio_formats(self):
        for ext in (".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus", ".aac", ".wma"):
            self.assertIn(ext, config.SUPPORTED_EXTENSIONS)

    def test_rejects_invalid_live_capture_settings(self):
        config.LIVE.min_listen_s = 0.5
        with self.assertRaisesRegex(ValueError, "min_listen_s"):
            config.validate_config()

        config.LIVE.min_listen_s = 10.0
        config.LIVE.max_listen_s = 8.0
        with self.assertRaisesRegex(ValueError, "max_listen_s"):
            config.validate_config()

        config.LIVE.min_listen_s = 4.0
        config.LIVE.max_listen_s = 15.0
        config.LIVE.probe_interval_s = float("nan")
        with self.assertRaisesRegex(ValueError, "probe_interval_s"):
            config.validate_config()

        config.LIVE.probe_interval_s = 2.0
        config.LIVE.silence_threshold_db = -1.0
        with self.assertRaisesRegex(ValueError, "silence_threshold_db"):
            config.validate_config()

        config.LIVE.silence_threshold_db = -50.0
        config.LIVE.early_stop_score_multiplier = 1.2
        with self.assertRaisesRegex(ValueError, "early_stop_score_multiplier"):
            config.validate_config()

        config.LIVE.early_stop_score_multiplier = 2.5
        config.LIVE.early_stop_min_votes = True
        with self.assertRaisesRegex(ValueError, "early_stop_min_votes"):
            config.validate_config()

        config.LIVE.early_stop_min_votes = 25
        config.LIVE.fallback_neighbor_freq_bins = 9
        with self.assertRaisesRegex(ValueError, "fallback_neighbor_freq_bins"):
            config.validate_config()

    def test_invalid_saved_live_config_is_rolled_back_atomically(self):
        path = Path(self.temp_dir.name) / "config.json"
        path.write_text(
            json.dumps({"LIVE": {"max_listen_s": 2.0, "min_listen_s": 5.0}, "AUDIO": {"sample_rate": 16000}}),
            encoding="utf-8",
        )

        with patch.object(config, "CONFIG_FILE", path):
            config.load_config()

        self.assertEqual(config.LIVE.min_listen_s, self.snapshots["LIVE"]["min_listen_s"])
        self.assertEqual(config.LIVE.max_listen_s, self.snapshots["LIVE"]["max_listen_s"])
        self.assertEqual(config.AUDIO.sample_rate, self.snapshots["AUDIO"]["sample_rate"])

    def test_legacy_config_without_live_section_loads_defaults(self):
        path = Path(self.temp_dir.name) / "config.json"
        path.write_text(
            json.dumps({"AUDIO": {"sample_rate": 16000}}),
            encoding="utf-8",
        )

        with patch.object(config, "CONFIG_FILE", path):
            config.load_config()

        self.assertEqual(config.AUDIO.sample_rate, 16000)
        self.assertEqual(config.LIVE.min_listen_s, self.snapshots["LIVE"]["min_listen_s"])
        self.assertEqual(config.LIVE.max_listen_s, self.snapshots["LIVE"]["max_listen_s"])

    def test_save_config_persists_live_section(self):
        path = Path(self.temp_dir.name) / "config.json"
        config.LIVE.max_listen_s = 20.0
        with patch.object(config, "CONFIG_FILE", path):
            config.save_config()

        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("LIVE", saved)
        self.assertEqual(saved["LIVE"]["max_listen_s"], 20.0)


if __name__ == "__main__":
    unittest.main()

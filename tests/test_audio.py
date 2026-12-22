import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

from music_id.audio import AudioLoadError, _load_with_ffmpeg, compute_rms_db, load_audio, preprocess_audio, save_wav
from music_id.config import AUDIO


class AudioTests(unittest.TestCase):
    def test_ffmpeg_writes_to_unopened_temp_wav_and_cleans_up(self):
        captured = {}

        def fake_run(command, **kwargs):
            output_path = Path(command[-1])
            captured["output_path"] = output_path
            captured["creationflags"] = kwargs.get("creationflags", 0)
            captured["timeout"] = kwargs.get("timeout")
            # Simulate an external process opening and writing the output file.
            sf.write(str(output_path), np.linspace(-0.2, 0.2, 11025, dtype=np.float32), 11025)
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with patch("music_id.audio.subprocess.run", side_effect=fake_run):
            data, sr = _load_with_ffmpeg(Path("input.m4a"), sample_rate=11025, timeout_s=45.0)

        self.assertEqual(sr, 11025)
        self.assertEqual(len(data), 11025)
        self.assertEqual(captured["timeout"], 45.0)
        self.assertFalse(captured["output_path"].parent.exists())
        if sys.platform == "win32":
            self.assertEqual(captured["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_ffmpeg_errors_raise_audio_load_error(self):
        cases = [
            ("missing", FileNotFoundError("ffmpeg")),
            ("timeout", subprocess.TimeoutExpired(["ffmpeg"], 5.0)),
            ("nonzero", subprocess.CompletedProcess(["ffmpeg"], 1, stdout="", stderr="decode boom")),
        ]
        for label, outcome in cases:
            with self.subTest(case=label):
                if isinstance(outcome, Exception):
                    patcher = patch("music_id.audio.subprocess.run", side_effect=outcome)
                else:
                    patcher = patch("music_id.audio.subprocess.run", return_value=outcome)
                with patcher:
                    with self.assertRaises(AudioLoadError):
                        _load_with_ffmpeg(Path("broken.m4a"), sample_rate=11025, timeout_s=5.0)

    def test_load_audio_reads_current_default_sample_rate(self):
        with tempfile.TemporaryDirectory() as directory:
            audio_path = Path(directory) / "tone.wav"
            sf.write(str(audio_path), np.sin(np.linspace(0, 100, 16000)).astype(np.float32), 16000)
            with patch.object(AUDIO, "sample_rate", 16000):
                y, sr = load_audio(audio_path)

        self.assertEqual(sr, 16000)
        self.assertEqual(len(y), 16000)

    def test_load_audio_rejects_nan_and_inf_samples(self):
        for bad_value in (np.nan, np.inf):
            with self.subTest(bad_value=bad_value):
                bad = np.array([0.0, bad_value, 0.1] * 10, dtype=np.float32)
                with patch("music_id.audio._load_with_soundfile", return_value=(bad, 11025)):
                    with self.assertRaisesRegex(AudioLoadError, "non-finite"):
                        load_audio(Path("bad.wav"), sample_rate=11025)

    def test_preprocess_audio_matches_load_audio_output(self):
        with tempfile.TemporaryDirectory() as directory:
            audio_path = Path(directory) / "stereo.wav"
            t = np.linspace(0, 1.0, 22050, endpoint=False, dtype=np.float32)
            raw = np.stack([0.5 * np.sin(2 * np.pi * 440 * t), 0.3 * np.sin(2 * np.pi * 880 * t)], axis=1)
            sf.write(str(audio_path), raw, 22050, subtype="FLOAT")

            loaded, loaded_sr = load_audio(audio_path, sample_rate=11025)
            processed, processed_sr = preprocess_audio(raw, orig_sr=22050, sample_rate=11025)

        self.assertEqual(loaded_sr, processed_sr)
        np.testing.assert_allclose(loaded, processed, atol=1e-6, rtol=1e-6)

    def test_preprocess_audio_rejects_empty_and_non_finite_arrays(self):
        with self.assertRaisesRegex(AudioLoadError, "Empty audio"):
            preprocess_audio(np.array([], dtype=np.float32), orig_sr=11025)
        with self.assertRaisesRegex(AudioLoadError, "Invalid sample rate"):
            preprocess_audio(np.ones(16, dtype=np.float32), orig_sr=0)
        with self.assertRaisesRegex(AudioLoadError, "non-finite"):
            preprocess_audio(np.array([0.1, np.nan, 0.2], dtype=np.float32), orig_sr=11025)

    def test_compute_rms_db_handles_silence_and_sine_wave(self):
        self.assertEqual(compute_rms_db(np.array([], dtype=np.float32)), -120.0)
        self.assertEqual(compute_rms_db(np.zeros(256, dtype=np.float32), floor_db=-100.0), -100.0)
        t = np.linspace(0, 1.0, 11025, endpoint=False, dtype=np.float32)
        sine = np.sin(2 * np.pi * 440 * t)
        self.assertAlmostEqual(compute_rms_db(sine), -3.0103, places=2)

    def test_save_wav_round_trips_and_creates_parent_dirs(self):
        with tempfile.TemporaryDirectory() as directory:
            out_path = Path(directory) / "nested" / "clip.wav"
            t = np.linspace(0, 0.2, 2205, endpoint=False, dtype=np.float32)
            samples = 0.5 * np.sin(2 * np.pi * 440 * t)
            returned = save_wav(out_path, samples, 11025)
            self.assertEqual(returned, out_path)
            self.assertTrue(out_path.is_file())
            read_back, sr = sf.read(str(out_path), always_2d=False)
        self.assertEqual(sr, 11025)
        self.assertEqual(len(read_back), len(samples))
        np.testing.assert_allclose(read_back, samples, atol=1e-3)


if __name__ == "__main__":
    unittest.main()

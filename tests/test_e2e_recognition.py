import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, filtfilt

from music_id.service import QueryError, build_library, query_library

SR = 11025


def _synth_track(seed: int, duration_s: float, step_s: float, amp: float = 0.6) -> np.ndarray:
    rng = np.random.default_rng(seed)
    total = int(SR * duration_s)
    signal = np.zeros(total, dtype=np.float32)
    step = int(SR * step_s)
    for start in range(0, total - step, step):
        length = int(step * 0.85)
        t = np.arange(length, dtype=np.float32) / SR
        envelope = np.exp(-t * 4.5).astype(np.float32)
        freqs = rng.uniform(220.0, 4200.0, size=4)
        burst = np.zeros(length, dtype=np.float32)
        for freq in freqs:
            burst += np.sin(2.0 * np.pi * float(freq) * t)
        signal[start:start + length] += (amp * burst * envelope / len(freqs)).astype(np.float32)
    signal += (0.002 * amp * rng.standard_normal(total)).astype(np.float32)
    return signal


class EndToEndRecognitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp_dir.name)
        cls.library_dir = cls.root / "library"
        cls.library_dir.mkdir()
        cls.query_dir = cls.root / "queries"
        cls.query_dir.mkdir()

        cls.track_1_data = _synth_track(seed=101, duration_s=24.0, step_s=0.35, amp=0.8)
        loud_chorus = _synth_track(seed=202, duration_s=12.0, step_s=0.22, amp=1.0)
        quiet_verse = _synth_track(seed=203, duration_s=12.0, step_s=0.40, amp=0.05)
        cls.track_2_quiet = quiet_verse
        cls.track_2_data = np.concatenate([loud_chorus, quiet_verse])
        cls.track_3_data = _synth_track(seed=303, duration_s=24.0, step_s=0.30, amp=0.7)

        cls.track_1 = cls.library_dir / "track_1.wav"
        cls.track_2 = cls.library_dir / "track_2.wav"
        cls.track_3 = cls.library_dir / "track_3.wav"
        sf.write(str(cls.track_1), cls.track_1_data, SR)
        sf.write(str(cls.track_2), cls.track_2_data, SR)
        sf.write(str(cls.track_3), cls.track_3_data, SR)

        build_library(cls.library_dir, rebuild=True, thread_count=1)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def test_clean_excerpt_matches_top1_with_accurate_offset(self):
        offset_s = 6.0
        excerpt = self.track_1_data[int(offset_s * SR):int((offset_s + 8.0) * SR)]
        query_path = self.query_dir / "clean.wav"
        sf.write(str(query_path), excerpt, SR)

        result = query_library(self.library_dir, query_path, auto_build=False)

        self.assertIsNotNone(result.best)
        self.assertTrue(result.best.confident)
        self.assertEqual(Path(result.best.path).resolve(), self.track_1.resolve())
        self.assertLessEqual(abs(result.best.best_offset_seconds - offset_s), 0.25)

    def test_degraded_noisy_excerpt_matches_top1_confidently(self):
        offset_s = 6.0
        excerpt = self.track_1_data[int(offset_s * SR):int((offset_s + 8.0) * SR)].copy()
        rng = np.random.default_rng(999)
        b, a = butter(2, 3200.0 / (SR / 2.0), btype="lowpass")
        colored = filtfilt(b, a, excerpt).astype(np.float32) * 0.3
        rms = float(np.sqrt(np.mean(colored ** 2)))
        noise = rng.standard_normal(len(colored)).astype(np.float32) * (rms * 0.15)
        query_path = self.query_dir / "degraded.wav"
        sf.write(str(query_path), colored + noise, SR)

        result = query_library(self.library_dir, query_path, auto_build=False)

        self.assertIsNotNone(result.best)
        self.assertTrue(result.best.confident)
        self.assertEqual(Path(result.best.path).resolve(), self.track_1.resolve())

    def test_quiet_verse_after_loud_chorus_matches_top1_confidently(self):
        excerpt = self.track_2_quiet[int(1.0 * SR):int(9.0 * SR)]
        query_path = self.query_dir / "quiet_verse.wav"
        sf.write(str(query_path), excerpt, SR)

        result = query_library(self.library_dir, query_path, auto_build=False)

        self.assertIsNotNone(result.best)
        self.assertTrue(result.best.confident)
        self.assertEqual(Path(result.best.path).resolve(), self.track_2.resolve())

    def test_out_of_library_audio_has_no_confident_match(self):
        unrelated = _synth_track(seed=777, duration_s=8.0, step_s=0.33, amp=0.7)
        query_path = self.query_dir / "unrelated.wav"
        sf.write(str(query_path), unrelated, SR)

        result = query_library(self.library_dir, query_path, auto_build=False)

        self.assertIsNone(result.best)

    def test_silent_query_raises_no_fingerprints_error(self):
        query_path = self.query_dir / "silent.wav"
        sf.write(str(query_path), np.zeros(SR * 5, dtype=np.float32), SR)

        with self.assertRaisesRegex(QueryError, "No fingerprints extracted"):
            query_library(self.library_dir, query_path, auto_build=False)


if __name__ == "__main__":
    unittest.main()

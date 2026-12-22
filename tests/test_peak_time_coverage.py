import unittest

import numpy as np

from music_id.config import PEAKS
from music_id.fingerprint import find_spectral_peaks


SR = 11025
HOP = 256
N_BINS = 1025
BACKGROUND_DB = -60.0
QUIET_PEAK_DB = -6.0
LOUD_PEAK_DB = 0.0


def _empty_spec(frames: int) -> np.ndarray:
    return np.full((N_BINS, frames), BACKGROUND_DB, dtype=np.float32)


def _add_peaks(spec: np.ndarray, frame: int, freqs, db: float) -> None:
    for freq in freqs:
        spec[freq, frame] = db


def _second_frames() -> int:
    return max(1, int(round(SR / float(HOP))))


def _expected_total_budget(frames: int) -> int:
    return max(
        PEAKS.max_peaks_per_frame,
        int(round(frames * HOP / float(SR) * PEAKS.max_peaks_per_second)),
    )


class PeakTimeCoverageTests(unittest.TestCase):
    """Regression cover for the peak-density limits of find_spectral_peaks."""

    def test_per_frame_limit_is_preserved(self):
        frames = _second_frames()
        spec = _empty_spec(frames)
        target_frame = 10
        freqs = tuple(80 + 30 * i for i in range(8))
        for rank, freq in enumerate(freqs):
            spec[freq, target_frame] = float(-rank)

        peaks = [
            p
            for p in find_spectral_peaks(spec, sr=SR, hop_length=HOP)
            if p.time_bin == target_frame
        ]

        self.assertEqual(len(peaks), PEAKS.max_peaks_per_frame)
        self.assertEqual([p.magnitude_db for p in peaks], [0.0, -1.0, -2.0, -3.0, -4.0])

    def test_dense_sustained_signal_respects_global_budget(self):
        frames = 300
        spec = _empty_spec(frames)
        freqs = (300, 340, 380, 420, 460)
        for frame in range(frames):
            _add_peaks(spec, frame, freqs, LOUD_PEAK_DB)

        peaks = find_spectral_peaks(spec, sr=SR, hop_length=HOP)

        self.assertEqual(len(peaks), _expected_total_budget(frames))
        self.assertLess(len(peaks), frames * len(freqs))

    def test_no_peaks_returns_empty(self):
        spec = _empty_spec(_second_frames())
        self.assertEqual(find_spectral_peaks(spec, sr=SR, hop_length=HOP), [])

    def test_output_is_deterministic_and_time_sorted(self):
        frames = _second_frames() * 2
        spec = _empty_spec(frames)
        for frame in range(0, frames, 3):
            _add_peaks(spec, frame, (160, 200, 240, 280, 320), QUIET_PEAK_DB)

        first = find_spectral_peaks(spec, sr=SR, hop_length=HOP)
        second = find_spectral_peaks(spec, sr=SR, hop_length=HOP)

        self.assertTrue(first)
        self.assertEqual(first, second)
        self.assertEqual(
            first,
            sorted(first, key=lambda p: (p.time_bin, -p.magnitude_db, p.freq_bin)),
        )

    def test_silent_audio_produces_no_peaks_or_fingerprints(self):
        from music_id.fingerprint import extract_fingerprints

        silent = np.zeros(SR * 5, dtype=np.float32)
        peaks, fingerprints, stats = extract_fingerprints(silent, SR)
        self.assertEqual(peaks, [])
        self.assertEqual(fingerprints, [])
        self.assertEqual(stats.peak_count, 0)
        self.assertEqual(stats.fingerprint_count, 0)

    def test_quiet_verse_after_loud_chorus_retains_peaks_and_hash_overlap(self):
        from unittest.mock import patch
        from music_id.config import SPECTROGRAM
        from music_id.fingerprint import extract_fingerprints

        rng = np.random.default_rng(42)
        t = np.linspace(0, 10, SR * 10, endpoint=False)
        loud = np.zeros_like(t)
        for k in range(0, len(t) - 200, SR // 10):
            loud[k:k + 200] += 5.0 * np.sin(
                2 * np.pi * (400 + (k % 10) * 250) * np.arange(200) / SR
            )
        loud += 0.2 * rng.standard_normal(len(t))

        quiet = np.zeros_like(t)
        for k in range(0, len(t) - SR // 3, SR // 2):
            seg = np.arange(SR // 3) / SR
            for freq in (440, 880, 1320, 1760):
                quiet[k:k + SR // 3] += 0.01 * np.sin(2 * np.pi * freq * seg)
        quiet += 0.001 * rng.standard_normal(len(t))

        full = np.concatenate([loud, quiet]).astype(np.float32)
        half_frame = int(10 * SR / HOP)
        for whiten_flag in (True, False):
            with self.subTest(whiten=whiten_flag), patch.object(SPECTROGRAM, "whiten", whiten_flag):
                full_peaks, full_fps, _ = extract_fingerprints(full, SR)
                quiet_peaks, quiet_fps, _ = extract_fingerprints(quiet.astype(np.float32), SR)
                quiet_in_full = [p for p in full_peaks if p.time_bin >= half_frame]
                full_hashes = {fp.hash_value for fp in full_fps if fp.anchor_time >= half_frame}
                quiet_hashes = {fp.hash_value for fp in quiet_fps}
                overlap = len(full_hashes & quiet_hashes)
                self.assertGreater(len(quiet_in_full), len(quiet_peaks) // 2)
                self.assertGreater(overlap, len(quiet_hashes) // 3)

    def test_build_fingerprints_selects_strongest_targets_beyond_one_second(self):
        from music_id.fingerprint import Peak, build_fingerprints

        anchor = Peak(freq_bin=100, time_bin=0, magnitude_db=0.0)
        # 12 weak early peaks around 0.4s..0.9s
        weak_early = [
            Peak(freq_bin=120 + i * 5, time_bin=18 + i * 2, magnitude_db=-15.0)
            for i in range(12)
        ]
        # Strong late peak around 2.0s (~86 frames)
        strong_late = Peak(freq_bin=300, time_bin=86, magnitude_db=-1.0)
        fps = build_fingerprints([anchor, *weak_early, strong_late], sr=SR, hop_length=HOP, n_fft=2048)
        dt_bins = [fp.delta_t_bin for fp in fps if fp.anchor_time == 0]
        self.assertTrue(any(dt * 2 * HOP / float(SR) > 1.5 for dt in dt_bins))


if __name__ == "__main__":
    unittest.main()

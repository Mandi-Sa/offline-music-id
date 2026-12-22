import unittest
from concurrent.futures import ProcessPoolExecutor
from unittest.mock import patch

import numpy as np

from music_id.config import AUDIO, FINGERPRINT, PEAKS, SPECTROGRAM
from music_id.fingerprint import Peak, build_fingerprints, compute_spectrogram_db
from music_id.service import _initialize_build_worker, _worker_config_payload


def _read_worker_config():
    return (
        AUDIO.sample_rate,
        SPECTROGRAM.n_fft,
        SPECTROGRAM.hop_length,
        PEAKS.amp_min_db,
        FINGERPRINT.freq_quantization_hz,
    )


class RuntimeConfigTests(unittest.TestCase):
    def test_spectrogram_uses_current_fft_and_hop_settings(self):
        signal = np.ones(4096, dtype=np.float32)
        with patch.object(SPECTROGRAM, "n_fft", 512), patch.object(SPECTROGRAM, "hop_length", 128):
            with patch("music_id.fingerprint.librosa.stft", return_value=np.ones((257, 9))) as stft:
                compute_spectrogram_db(signal, sr=11025)

        self.assertEqual(stft.call_args.kwargs["n_fft"], 512)
        self.assertEqual(stft.call_args.kwargs["hop_length"], 128)

    def test_fingerprint_quantization_uses_current_fft_and_hop_settings(self):
        peaks = [
            Peak(freq_bin=100, time_bin=0, magnitude_db=0.0),
            Peak(freq_bin=300, time_bin=20, magnitude_db=0.0),
        ]
        with patch.object(FINGERPRINT, "target_zone_start_s", 0.1), patch.object(
            FINGERPRINT, "target_zone_end_s", 1.0
        ), patch.object(FINGERPRINT, "freq_quantization_hz", 30), patch.object(
            FINGERPRINT, "delta_t_quantization", 1
        ):
            narrow_bins = build_fingerprints(peaks, sr=10000, hop_length=100, n_fft=1000)
            wide_bins = build_fingerprints(peaks, sr=10000, hop_length=100, n_fft=2000)

        self.assertEqual(len(narrow_bins), 1)
        self.assertEqual(len(wide_bins), 1)
        self.assertNotEqual(narrow_bins[0].freq1_bin, wide_bins[0].freq1_bin)
        self.assertNotEqual(narrow_bins[0].freq2_bin, wide_bins[0].freq2_bin)

    def test_spawned_process_receives_parent_transform_configuration(self):
        payload = _worker_config_payload()
        payload["AUDIO"]["sample_rate"] = 16000
        payload["SPECTROGRAM"]["n_fft"] = 4096
        payload["SPECTROGRAM"]["hop_length"] = 512
        payload["PEAKS"]["amp_min_db"] = 24.0
        payload["FINGERPRINT"]["freq_quantization_hz"] = 45

        with ProcessPoolExecutor(
            max_workers=1,
            initializer=_initialize_build_worker,
            initargs=(payload,),
        ) as executor:
            config = executor.submit(_read_worker_config).result(timeout=30)

        self.assertEqual(config, (16000, 4096, 512, 24.0, 45))

    def test_worker_initializer_applies_parent_audio_and_fingerprint_settings(self):
        payload = _worker_config_payload()
        payload["AUDIO"]["sample_rate"] = 16000
        payload["SPECTROGRAM"]["n_fft"] = 4096
        payload["SPECTROGRAM"]["hop_length"] = 512
        payload["PEAKS"]["amp_min_db"] = 24.0
        payload["FINGERPRINT"]["freq_quantization_hz"] = 45
        originals = {
            "AUDIO": AUDIO.sample_rate,
            "SPECTROGRAM": (SPECTROGRAM.n_fft, SPECTROGRAM.hop_length),
            "PEAKS": PEAKS.amp_min_db,
            "FINGERPRINT": FINGERPRINT.freq_quantization_hz,
        }
        self.addCleanup(setattr, AUDIO, "sample_rate", originals["AUDIO"])
        self.addCleanup(setattr, SPECTROGRAM, "n_fft", originals["SPECTROGRAM"][0])
        self.addCleanup(setattr, SPECTROGRAM, "hop_length", originals["SPECTROGRAM"][1])
        self.addCleanup(setattr, PEAKS, "amp_min_db", originals["PEAKS"])
        self.addCleanup(setattr, FINGERPRINT, "freq_quantization_hz", originals["FINGERPRINT"])

        _initialize_build_worker(payload)

        self.assertEqual(AUDIO.sample_rate, 16000)
        self.assertEqual(SPECTROGRAM.n_fft, 4096)
        self.assertEqual(SPECTROGRAM.hop_length, 512)
        self.assertEqual(PEAKS.amp_min_db, 24.0)
        self.assertEqual(FINGERPRINT.freq_quantization_hz, 45)


if __name__ == "__main__":
    unittest.main()

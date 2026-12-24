import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

from music_id.capture import AudioCaptureBuffer, AudioDevice, SourceMode
from music_id.config import FINGERPRINT, LIVE, MATCH
from music_id.live_query import (
    LiveMatchOutcome,
    evaluate_early_stop,
    format_live_match_output,
    live_query_library,
)
from music_id.matcher import MatchCandidate, MatchDebugInfo, MatchResult
from music_id.service import build_library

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
        signal[start : start + length] += (amp * burst * envelope / len(freqs)).astype(np.float32)
    signal += (0.002 * amp * rng.standard_normal(total)).astype(np.float32)
    return signal


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeCaptureSession:
    """Deterministic capture session that feeds a scripted signal step by step."""

    def __init__(
        self,
        device: AudioDevice,
        signal: np.ndarray,
        clock: FakeClock,
        *,
        step_s: float = 0.5,
        on_poll=None,
    ) -> None:
        self.device = device
        self.sample_rate = device.sample_rate
        self._signal = np.asarray(signal, dtype=np.float32)
        self._clock = clock
        self._step_samples = max(1, int(round(step_s * self.sample_rate)))
        self._step_s = step_s
        self._cursor = 0
        self._buffer = AudioCaptureBuffer(self.sample_rate, max_duration_s=180.0, clock=clock)
        self.started = False
        self.stopped = False
        self._on_poll = on_poll

    def _feed_next(self) -> None:
        if self.stopped:
            return
        if self._on_poll is not None:
            self._on_poll(self._cursor / float(self.sample_rate))
        if self._cursor < self._signal.size:
            end = min(self._signal.size, self._cursor + self._step_samples)
            self._buffer.append(self._signal[self._cursor : end])
            self._cursor = end
        self._clock.advance(self._step_s)

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def snapshot(self, start_sample: int = 0) -> np.ndarray:
        return self._buffer.snapshot(start_sample)

    def total_samples(self) -> int:
        return self._buffer.total_samples()

    def duration_seconds(self, start_sample: int = 0) -> float:
        return self._buffer.duration_seconds(start_sample)

    def current_level_db(self) -> float:
        self._feed_next()
        return self._buffer.current_level_db(stale_after_s=1.0, floor_db=-100.0)

    def active_audio_seconds(self, threshold_db: float, start_time_s: float = 0.0) -> float:
        return self._buffer.active_audio_seconds(threshold_db, start_time_s=start_time_s)

    def stream_error(self) -> Exception | None:
        return None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, _exc_type, _exc, _tb):
        self.stop()


class FakeCaptureBackend:
    def __init__(self, signal: np.ndarray, clock: FakeClock, *, step_s: float = 0.5, on_poll=None) -> None:
        self.signal = signal
        self.clock = clock
        self.step_s = step_s
        self.on_poll = on_poll
        self.last_session: FakeCaptureSession | None = None

    def list_devices(self, source: SourceMode | None = None):
        return []

    def resolve_device(self, source: SourceMode, device=None) -> AudioDevice:
        return AudioDevice(index=0, name=f"Fake {source}", source=source, sample_rate=SR, channels=1, is_default=True)

    def open_session(self, source: SourceMode = "loopback", device=None) -> FakeCaptureSession:
        self.last_session = FakeCaptureSession(
            self.resolve_device(source, device),
            self.signal,
            self.clock,
            step_s=self.step_s,
            on_poll=self.on_poll,
        )
        return self.last_session


def _candidate(song_id: int, score: float, votes: int, confidence: str, offset_s: float = 10.0) -> MatchCandidate:
    return MatchCandidate(
        song_id=song_id,
        path=f"track_{song_id}.wav",
        score=score,
        matched_hashes=votes,
        unique_matched_hashes=votes,
        coverage_ratio=0.35,
        offset_concentration=0.8,
        best_offset_frames=int(offset_s * 43),
        best_offset_seconds=offset_s,
        best_offset_votes=votes,
        confidence=confidence,
        confident=confidence in ("high", "medium"),
    )


def _result_with(cand: MatchCandidate | None) -> MatchResult:
    return MatchResult(
        best=cand if (cand is not None and cand.confident) else None,
        top_candidates=[cand] if cand is not None else [],
        query_fingerprint_count=100,
        debug=MatchDebugInfo(20, 100, 80, 1 if cand else 0, []),
    )


class LiveQueryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.library_dir = Path(cls.temp_dir.name) / "library"
        cls.library_dir.mkdir()

        cls.track_1_data = _synth_track(seed=101, duration_s=28.0, step_s=0.35, amp=0.8)
        cls.track_2_data = _synth_track(seed=202, duration_s=28.0, step_s=0.30, amp=0.75)
        cls.track_3_data = _synth_track(seed=303, duration_s=28.0, step_s=0.25, amp=0.7)
        cls.unrelated = _synth_track(seed=777, duration_s=16.0, step_s=0.33, amp=0.7)

        cls.track_1 = cls.library_dir / "track_1.wav"
        sf.write(str(cls.track_1), cls.track_1_data, SR)
        sf.write(str(cls.library_dir / "track_2.wav"), cls.track_2_data, SR)
        sf.write(str(cls.library_dir / "track_3.wav"), cls.track_3_data, SR)
        build_library(cls.library_dir, rebuild=True, thread_count=1)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def test_evaluate_early_stop_strong_and_borderline_confirmation(self):
        strong = _result_with(_candidate(1, score=MATCH.min_confident_score * 3.0, votes=40, confidence="high"))
        stop, source, prev = evaluate_early_stop(strong, None)
        self.assertTrue(stop)
        self.assertEqual(source, "early_stop_strong")
        self.assertEqual(prev, 1)

        borderline = _result_with(_candidate(2, score=MATCH.min_confident_score * 2.0, votes=20, confidence="high"))
        stop1, source1, prev1 = evaluate_early_stop(borderline, None)
        self.assertFalse(stop1)
        self.assertEqual(source1, "")
        self.assertEqual(prev1, 2)

        stop2, source2, prev2 = evaluate_early_stop(borderline, prev1)
        self.assertTrue(stop2)
        self.assertEqual(source2, "early_stop_confirmed")
        self.assertEqual(prev2, 2)

        # Different song resets confirmation.
        other = _result_with(_candidate(3, score=MATCH.min_confident_score * 2.0, votes=20, confidence="high"))
        stop3, _, prev3 = evaluate_early_stop(other, prev1)
        self.assertFalse(stop3)
        self.assertEqual(prev3, 3)

    def test_loopback_wait_for_audio_timeout_returns_no_audio(self):
        clock = FakeClock()
        backend = FakeCaptureBackend(np.zeros(SR * 4, dtype=np.float32), clock, step_s=0.5)
        with patch.object(LIVE, "wait_for_audio_timeout_s", 2.0):
            outcome = live_query_library(
                self.library_dir,
                source="loopback",
                auto_build=False,
                backend=backend,
                poll_interval_s=0.0,
                clock=clock,
            )

        self.assertEqual(outcome.status, "no_audio")
        self.assertIsNone(outcome.result)
        self.assertTrue(backend.last_session.stopped)

    def test_clean_loopback_trims_leading_silence_and_early_stops(self):
        silence = np.zeros(SR * 2, dtype=np.float32)
        excerpt = self.track_1_data[int(4.0 * SR) : int(19.0 * SR)]
        clock = FakeClock()
        backend = FakeCaptureBackend(np.concatenate([silence, excerpt]), clock, step_s=0.5)

        outcome = live_query_library(
            self.library_dir,
            source="loopback",
            auto_build=False,
            backend=backend,
            poll_interval_s=0.0,
            clock=clock,
        )

        self.assertEqual(outcome.status, "high_match")
        self.assertEqual(outcome.match_source, "early_stop_strong")
        self.assertEqual(Path(outcome.result.best.path).resolve(), self.track_1.resolve())
        self.assertLess(outcome.recorded_duration_s, 8.0)
        self.assertTrue(backend.last_session.stopped)

    def test_mid_stream_song_switch_rescued_by_tail_window(self):
        mixed = np.concatenate([self.unrelated[: int(6.0 * SR)], self.track_1_data[int(5.0 * SR) : int(14.0 * SR)]])
        clock = FakeClock()
        backend = FakeCaptureBackend(mixed, clock, step_s=0.5)

        with patch.object(LIVE, "max_listen_s", 15.0), patch.object(LIVE, "fallback_window_s", 8.0):
            outcome = live_query_library(
                self.library_dir,
                source="loopback",
                auto_build=False,
                backend=backend,
                poll_interval_s=0.0,
                clock=clock,
            )

        self.assertEqual(outcome.status, "high_match")
        self.assertEqual(Path(outcome.result.best.path).resolve(), self.track_1.resolve())
        self.assertIn(outcome.match_source, ("early_stop_strong", "early_stop_confirmed", "timeout_tail_window", "timeout_full"))

    def test_timeout_fuzzy_fallback_invokes_wider_neighbor_bins(self):
        clock = FakeClock()
        backend = FakeCaptureBackend(self.unrelated[: int(6.0 * SR)], clock, step_s=0.5)
        seen_bins = []
        rescued = _result_with(_candidate(1, score=MATCH.min_confident_score * 2.5, votes=30, confidence="high"))

        def fake_match(y, sr, index, **kwargs):
            bins = kwargs.get("neighbor_freq_bins")
            seen_bins.append(bins)
            if bins is not None and bins > FINGERPRINT.query_neighbor_freq_bins:
                return rescued
            return _result_with(None)

        with patch("music_id.live_query.match_audio_samples", side_effect=fake_match), patch.object(
            LIVE, "max_listen_s", 6.0
        ), patch.object(LIVE, "fallback_neighbor_freq_bins", 2):
            outcome = live_query_library(
                self.library_dir,
                source="loopback",
                auto_build=False,
                backend=backend,
                poll_interval_s=0.0,
                clock=clock,
            )

        self.assertEqual(outcome.status, "high_match")
        self.assertEqual(outcome.match_source, "timeout_fuzzy")
        self.assertTrue(any(b is not None and b >= 2 for b in seen_bins))

    def test_out_of_library_audio_preserves_raw_audio_and_formats_output(self):
        clock = FakeClock()
        backend = FakeCaptureBackend(self.unrelated[: int(6.0 * SR)], clock, step_s=0.5)
        with patch.object(LIVE, "max_listen_s", 6.0):
            outcome = live_query_library(
                self.library_dir,
                source="loopback",
                auto_build=False,
                backend=backend,
                poll_interval_s=0.0,
                clock=clock,
            )

        self.assertIn(outcome.status, ("low_match", "no_match"))
        self.assertIsNotNone(outcome.raw_audio)
        self.assertGreater(outcome.raw_audio.size, SR * 5)
        formatted = format_live_match_output(outcome)
        self.assertIn("Live recognition:", formatted)
        self.assertIn(outcome.status, formatted)

    def test_extend_recording_corroborates_advancing_offset_for_same_song(self):
        prev_cand = _candidate(1, score=12.0, votes=18, confidence="medium", offset_s=3.0)
        prev_outcome = LiveMatchOutcome(
            status="medium_match",
            result=_result_with(prev_cand),
            match_source="timeout_full",
            reason="prev",
            recorded_duration_s=10.0,
            probe_count=4,
            raw_audio=None,
            sample_rate=SR,
            device_name="Fake",
            source="loopback",
        )
        later_excerpt = self.track_1_data[int(10.0 * SR) : int(20.0 * SR)]
        clock = FakeClock()
        backend = FakeCaptureBackend(later_excerpt, clock, step_s=0.5)

        outcome = live_query_library(
            self.library_dir,
            source="loopback",
            auto_build=False,
            previous_outcome=prev_outcome,
            backend=backend,
            poll_interval_s=0.0,
            clock=clock,
        )

        self.assertEqual(outcome.status, "high_match")
        self.assertTrue(outcome.corroborated)
        self.assertIn("交叉确认", outcome.reason)

    def test_cancel_event_stops_session_and_returns_cancelled(self):
        stop_event = threading.Event()
        clock = FakeClock()

        def trigger_cancel(elapsed):
            if elapsed >= 2.0:
                stop_event.set()

        backend = FakeCaptureBackend(
            self.track_1_data[: int(10.0 * SR)],
            clock,
            step_s=0.5,
            on_poll=trigger_cancel,
        )
        outcome = live_query_library(
            self.library_dir,
            source="mic",
            auto_build=False,
            backend=backend,
            stop_event=stop_event,
            poll_interval_s=0.0,
            clock=clock,
        )

        self.assertEqual(outcome.status, "cancelled")
        self.assertTrue(backend.last_session.stopped)

    def test_mic_mode_skips_waiting_audio_and_matches_immediately(self):
        clock = FakeClock()
        excerpt = self.track_2_data[int(3.0 * SR) : int(13.0 * SR)]
        backend = FakeCaptureBackend(excerpt, clock, step_s=0.5)
        stages = []

        outcome = live_query_library(
            self.library_dir,
            source="mic",
            auto_build=False,
            backend=backend,
            progress_callback=lambda p: stages.append(p.stage),
            poll_interval_s=0.0,
            clock=clock,
        )

        self.assertNotIn("waiting_audio", stages)
        self.assertEqual(outcome.status, "high_match")
        self.assertEqual(outcome.source, "mic")

    def test_low_volume_loopback_is_detected_and_matched(self):
        silence = np.zeros(SR * 1, dtype=np.float32)
        low_vol_excerpt = self.track_1_data[int(4.0 * SR) : int(18.0 * SR)] * 0.004
        clock = FakeClock()
        backend = FakeCaptureBackend(np.concatenate([silence, low_vol_excerpt]), clock, step_s=0.5)

        outcome = live_query_library(
            self.library_dir,
            source="loopback",
            auto_build=False,
            backend=backend,
            poll_interval_s=0.0,
            clock=clock,
        )

        self.assertEqual(outcome.status, "high_match")
        self.assertEqual(Path(outcome.result.best.path).resolve(), self.track_1.resolve())
        self.assertGreaterEqual(outcome.recorded_duration_s, 3.0)


if __name__ == "__main__":
    unittest.main()

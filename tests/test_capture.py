import sys
import types
import unittest
from unittest.mock import patch

import numpy as np

from music_id.capture import (
    AudioCaptureBuffer,
    AudioDevice,
    CaptureDependencyError,
    CaptureError,
    PyAudioWPatchBackend,
    PyAudioWPatchSession,
)


def _fake_pyaudio_module(devices, *, wasapi_info=None, fail_float32=False, default_loopback=None):
    device_map = {item["index"]: item for item in devices}

    class FakeStream:
        def __init__(self, fmt, callback):
            self.fmt = fmt
            self.callback = callback
            self.started = False
            self.stopped = False
            self.closed = False

        def start_stream(self):
            self.started = True

        def stop_stream(self):
            self.stopped = True

        def close(self):
            self.closed = True

    created_streams = []

    class FakePyAudio:
        def __init__(self):
            self.terminated = False

        def get_host_api_info_by_type(self, host_type):
            if wasapi_info is None:
                raise OSError("WASAPI unavailable")
            return wasapi_info

        def get_default_host_api_info(self):
            return {"index": 0, "defaultInputDevice": 1}

        def get_default_wasapi_loopback(self):
            if default_loopback is None:
                raise OSError("No default loopback")
            return default_loopback

        def get_loopback_device_info_generator(self):
            return (d for d in devices if d.get("isLoopbackDevice"))

        def get_device_count(self):
            return len(devices)

        def get_device_info_by_index(self, index):
            return device_map[index]

        def open(self, **kwargs):
            if fail_float32 and kwargs["format"] == "float32":
                raise RuntimeError("float32 unsupported")
            stream = FakeStream(kwargs["format"], kwargs["stream_callback"])
            created_streams.append(stream)
            return stream

        def terminate(self):
            self.terminated = True

    mod = types.SimpleNamespace(
        PyAudio=FakePyAudio,
        paWASAPI=13,
        paFloat32="float32",
        paInt16="int16",
        paContinue=0,
        _created_streams=created_streams,
    )
    return mod


class AudioCaptureBufferTests(unittest.TestCase):
    def test_downmixes_multichannel_and_sanitizes_non_finite_samples(self):
        now = [0.0]
        buf = AudioCaptureBuffer(sample_rate=100, clock=lambda: now[0])
        spatial = np.full((50, 6), 0.5, dtype=np.float32)
        spatial[0, 0] = np.nan
        buf.append(spatial)

        snap = buf.snapshot()
        self.assertEqual(snap.ndim, 1)
        self.assertEqual(snap.shape, (50,))
        self.assertTrue(np.all(np.isfinite(snap)))
        self.assertAlmostEqual(float(snap[1]), 0.5, places=5)
        self.assertEqual(buf.total_samples(), 50)
        self.assertAlmostEqual(buf.duration_seconds(), 0.5, places=5)
        self.assertAlmostEqual(buf.duration_seconds(start_sample=20), 0.3, places=5)

    def test_level_decays_to_floor_when_wasapi_stops_delivering_frames(self):
        now = [1.0]
        buf = AudioCaptureBuffer(sample_rate=1000, clock=lambda: now[0])
        self.assertEqual(buf.current_level_db(floor_db=-100.0), -100.0)

        t = np.linspace(0, 0.1, 100, endpoint=False, dtype=np.float32)
        buf.append(np.sin(2 * np.pi * 100 * t))
        self.assertGreater(buf.current_level_db(stale_after_s=0.35), -10.0)

        now[0] = 1.5
        self.assertEqual(buf.current_level_db(stale_after_s=0.35, floor_db=-100.0), -100.0)

    def test_active_audio_seconds_and_start_sample_slicing(self):
        now = [0.0]
        buf = AudioCaptureBuffer(sample_rate=100, clock=lambda: now[0])
        buf.append(np.zeros(100, dtype=np.float32))
        now[0] = 0.1
        buf.append(np.full(100, 0.25, dtype=np.float32))
        now[0] = 0.2
        buf.append(np.full(100, 0.25, dtype=np.float32))

        self.assertAlmostEqual(buf.active_audio_seconds(-30.0), 2.0, places=5)
        self.assertAlmostEqual(buf.active_audio_seconds(-30.0, start_time_s=1.5), 1.5, places=5)
        sliced = buf.snapshot(start_sample=150)
        self.assertEqual(len(sliced), 150)
        self.assertAlmostEqual(float(sliced[0]), 0.25, places=5)

    def test_ring_cap_trims_oldest_samples_and_keeps_monotonic_indices(self):
        buf = AudioCaptureBuffer(sample_rate=10, max_duration_s=1.0)
        buf.append(np.arange(15, dtype=np.float32) * 0.01)
        self.assertEqual(buf.total_samples(), 15)
        snap = buf.snapshot(start_sample=0)
        self.assertEqual(len(snap), 10)
        np.testing.assert_allclose(snap[0], 0.05, atol=1e-6)
        self.assertAlmostEqual(buf.duration_seconds(start_sample=12), 0.3, places=5)


class PyAudioWPatchBackendTests(unittest.TestCase):
    def _sample_devices(self):
        return [
            {
                "index": 0,
                "name": "Speakers (Realtek)",
                "hostApi": 2,
                "maxInputChannels": 0,
                "maxOutputChannels": 2,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": False,
            },
            {
                "index": 1,
                "name": "Microphone (USB)",
                "hostApi": 2,
                "maxInputChannels": 1,
                "maxOutputChannels": 0,
                "defaultSampleRate": 44100.0,
                "isLoopbackDevice": False,
            },
            {
                "index": 2,
                "name": "Headphones (BT) [Loopback]",
                "hostApi": 2,
                "maxInputChannels": 2,
                "maxOutputChannels": 0,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": True,
            },
            {
                "index": 3,
                "name": "Speakers (Realtek) [Loopback]",
                "hostApi": 2,
                "maxInputChannels": 2,
                "maxOutputChannels": 0,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": True,
            },
        ]

    def test_lists_and_resolves_loopback_and_mic_devices(self):
        devices = self._sample_devices()
        wasapi = {"index": 2, "defaultOutputDevice": 0, "defaultInputDevice": 1}
        fake_mod = _fake_pyaudio_module(devices, wasapi_info=wasapi)
        backend = PyAudioWPatchBackend()

        with patch.dict(sys.modules, {"pyaudiowpatch": fake_mod}):
            loopbacks = backend.list_devices("loopback")
            mics = backend.list_devices("mic")
            default_lb = backend.resolve_device("loopback")
            by_idx = backend.resolve_device("loopback", "2")
            by_name = backend.resolve_device("mic", "usb")

        self.assertEqual([d.index for d in loopbacks], [3, 2])
        self.assertTrue(loopbacks[0].is_default)
        self.assertFalse(loopbacks[1].is_default)
        self.assertEqual([d.index for d in mics], [1])
        self.assertTrue(mics[0].is_default)
        self.assertEqual(default_lb.index, 3)
        self.assertEqual(by_idx.index, 2)
        self.assertEqual(by_name.index, 1)

        with patch.dict(sys.modules, {"pyaudiowpatch": fake_mod}):
            with self.assertRaises(CaptureError):
                backend.resolve_device("loopback", "nonexistent")

    def test_session_falls_back_to_int16_and_downmixes_callback_bytes(self):
        devices = self._sample_devices()
        wasapi = {"index": 2, "defaultOutputDevice": 0, "defaultInputDevice": 1}
        fake_mod = _fake_pyaudio_module(devices, wasapi_info=wasapi, fail_float32=True)
        device = AudioDevice(index=3, name="Speakers [Loopback]", source="loopback", sample_rate=48000, channels=2, is_default=True)

        session = PyAudioWPatchSession(fake_mod, device)
        session.start()
        stream = fake_mod._created_streams[0]
        self.assertEqual(stream.fmt, "int16")
        pcm = np.array([16384, -16384, 8192, 8192], dtype=np.int16).tobytes()
        stream.callback(pcm, 2, {}, 0)

        snap = session.snapshot()
        self.assertEqual(len(snap), 2)
        np.testing.assert_allclose(snap, [0.0, 0.25], atol=1e-4)
        self.assertIsNone(session.stream_error())

        session.stop()
        session.stop()  # idempotent
        self.assertTrue(stream.stopped)
        self.assertTrue(stream.closed)

    def test_missing_dependency_raises_capture_dependency_error(self):
        backend = PyAudioWPatchBackend()
        with patch("music_id.capture._load_pyaudiowpatch", side_effect=CaptureDependencyError("missing")):
            with self.assertRaises(CaptureDependencyError):
                backend.list_devices("loopback")

    def test_missing_wasapi_raises_for_loopback(self):
        fake_mod = _fake_pyaudio_module(self._sample_devices(), wasapi_info=None)
        backend = PyAudioWPatchBackend()
        with patch.dict(sys.modules, {"pyaudiowpatch": fake_mod}):
            with self.assertRaises(CaptureDependencyError):
                backend.list_devices("loopback")


if __name__ == "__main__":
    unittest.main()

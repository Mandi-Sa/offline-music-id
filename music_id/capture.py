from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, List, Literal, Protocol, Tuple

import numpy as np

from music_id.audio import compute_rms_db

SourceMode = Literal["loopback", "mic"]


class CaptureError(RuntimeError):
    """Raised when system audio or microphone capture cannot be started or queried."""


class CaptureDependencyError(CaptureError):
    """Raised when the platform audio capture dependency or host API is unavailable."""


@dataclass(frozen=True)
class AudioDevice:
    index: int
    name: str
    source: SourceMode
    sample_rate: int
    channels: int
    is_default: bool = False


class AudioCaptureBuffer:
    """Thread-safe mono float32 PCM accumulator with RMS tracking and staleness decay."""

    def __init__(
        self,
        sample_rate: int,
        max_duration_s: float = 180.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if int(sample_rate) <= 0:
            raise ValueError(f"sample_rate must be positive, got {sample_rate}")
        if float(max_duration_s) <= 0.0:
            raise ValueError(f"max_duration_s must be positive, got {max_duration_s}")
        self.sample_rate = int(sample_rate)
        self._max_samples = max(1, int(round(float(max_duration_s) * self.sample_rate)))
        self._clock = clock
        self._lock = threading.Lock()
        self._chunks: List[np.ndarray] = []
        self._chunk_stats: List[Tuple[float, float, float]] = []  # (start_s, dur_s, rms_db)
        self._buffered_samples = 0
        self._dropped_samples = 0
        self._total_written = 0
        self._last_level_db = -100.0
        self._last_chunk_time: float | None = None

    def append(self, samples: np.ndarray) -> None:
        arr = np.asarray(samples, dtype=np.float32)
        if arr.size == 0:
            return
        if arr.ndim > 1:
            arr = np.mean(arr, axis=1, dtype=np.float32)
        else:
            arr = arr.reshape(-1)
        if not np.all(np.isfinite(arr)):
            arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32, copy=False)
        else:
            arr = np.array(arr, dtype=np.float32, copy=True)

        rms_db = compute_rms_db(arr, floor_db=-100.0)
        now = float(self._clock())
        chunk_len = int(arr.size)
        chunk_dur_s = chunk_len / float(self.sample_rate)

        with self._lock:
            start_s = self._total_written / float(self.sample_rate)
            self._chunks.append(arr)
            self._chunk_stats.append((start_s, chunk_dur_s, rms_db))
            self._buffered_samples += chunk_len
            self._total_written += chunk_len
            self._last_level_db = rms_db
            self._last_chunk_time = now

            overflow = self._buffered_samples - self._max_samples
            while overflow > 0 and self._chunks:
                head = self._chunks[0]
                if head.size <= overflow:
                    self._chunks.pop(0)
                    self._chunk_stats.pop(0)
                    self._buffered_samples -= int(head.size)
                    self._dropped_samples += int(head.size)
                    overflow -= int(head.size)
                else:
                    trimmed = np.array(head[overflow:], dtype=np.float32, copy=True)
                    stat_start, stat_dur, stat_rms = self._chunk_stats[0]
                    trimmed_dur = overflow / float(self.sample_rate)
                    self._chunks[0] = trimmed
                    self._chunk_stats[0] = (stat_start + trimmed_dur, max(0.0, stat_dur - trimmed_dur), stat_rms)
                    self._buffered_samples -= overflow
                    self._dropped_samples += overflow
                    overflow = 0

    def snapshot(self, start_sample: int = 0) -> np.ndarray:
        with self._lock:
            if not self._chunks:
                return np.empty(0, dtype=np.float32)
            rel_start = max(0, int(start_sample) - self._dropped_samples)
            if rel_start >= self._buffered_samples:
                return np.empty(0, dtype=np.float32)
            joined = (
                self._chunks[0]
                if len(self._chunks) == 1
                else np.concatenate(self._chunks)
            )
            return np.ascontiguousarray(joined[rel_start:], dtype=np.float32)

    def total_samples(self) -> int:
        with self._lock:
            return self._total_written

    def duration_seconds(self, start_sample: int = 0) -> float:
        with self._lock:
            effective_start = max(int(start_sample), self._dropped_samples)
            remaining = max(0, self._total_written - effective_start)
            return remaining / float(self.sample_rate)

    def current_level_db(self, stale_after_s: float = 0.35, floor_db: float = -100.0) -> float:
        now = float(self._clock())
        with self._lock:
            if self._last_chunk_time is None or (now - self._last_chunk_time) > stale_after_s:
                return float(floor_db)
            return float(max(floor_db, self._last_level_db))

    def recent_samples(self, count: int = 2048, stale_after_s: float = 0.35) -> np.ndarray:
        target = int(count)
        if target <= 0:
            return np.empty(0, dtype=np.float32)
        now = float(self._clock())
        with self._lock:
            if not self._chunks or self._last_chunk_time is None or (now - self._last_chunk_time) > stale_after_s:
                return np.empty(0, dtype=np.float32)
            collected: List[np.ndarray] = []
            needed = target
            for chunk in reversed(self._chunks):
                if chunk.size >= needed:
                    collected.append(chunk[-needed:])
                    needed = 0
                    break
                collected.append(chunk)
                needed -= int(chunk.size)
            if not collected:
                return np.empty(0, dtype=np.float32)
            if len(collected) == 1:
                return np.array(collected[0], dtype=np.float32, copy=True)
            collected.reverse()
            return np.ascontiguousarray(np.concatenate(collected), dtype=np.float32)

    def active_audio_seconds(self, threshold_db: float, start_time_s: float = 0.0) -> float:
        start_s = max(0.0, float(start_time_s))
        total = 0.0
        with self._lock:
            for chunk_start, chunk_dur, rms_db in self._chunk_stats:
                if rms_db < threshold_db:
                    continue
                chunk_end = chunk_start + chunk_dur
                if chunk_end <= start_s:
                    continue
                total += chunk_end - max(chunk_start, start_s)
        return float(total)


class CaptureSession(Protocol):
    device: AudioDevice
    sample_rate: int

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def snapshot(self, start_sample: int = 0) -> np.ndarray: ...

    def total_samples(self) -> int: ...

    def duration_seconds(self, start_sample: int = 0) -> float: ...

    def current_level_db(self) -> float: ...

    def recent_samples(self, count: int = 2048) -> np.ndarray: ...

    def active_audio_seconds(self, threshold_db: float, start_time_s: float = 0.0) -> float: ...

    def stream_error(self) -> Exception | None: ...

    def __enter__(self) -> "CaptureSession": ...

    def __exit__(self, exc_type, exc, tb) -> None: ...


class CaptureBackend(Protocol):
    def list_devices(self, source: SourceMode | None = None) -> List[AudioDevice]: ...

    def resolve_device(self, source: SourceMode, device: int | str | None = None) -> AudioDevice: ...

    def open_session(
        self,
        source: SourceMode = "loopback",
        device: int | str | None = None,
    ) -> CaptureSession: ...


def _load_pyaudiowpatch() -> Any:
    try:
        import pyaudiowpatch  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CaptureDependencyError(
            "PyAudioWPatch is required for live audio capture on Windows. "
            "Install it with: pip install PyAudioWPatch"
        ) from exc
    return pyaudiowpatch


def _device_to_model(info: dict, source: SourceMode, is_default: bool) -> AudioDevice:
    return AudioDevice(
        index=int(info["index"]),
        name=str(info["name"]),
        source=source,
        sample_rate=max(8000, int(round(float(info.get("defaultSampleRate", 48000))))),
        channels=max(1, int(info.get("maxInputChannels", 1))),
        is_default=bool(is_default),
    )


def _find_default_loopback_index(pyaudio_mod: Any, pa: Any, wasapi_info: dict, loopbacks: List[dict]) -> int | None:
    if hasattr(pa, "get_default_wasapi_loopback"):
        try:
            default_lb = pa.get_default_wasapi_loopback()
            if default_lb and int(default_lb.get("maxInputChannels", 0)) > 0:
                return int(default_lb["index"])
        except Exception:
            pass

    default_out_idx = wasapi_info.get("defaultOutputDevice", -1)
    if default_out_idx is not None and int(default_out_idx) >= 0:
        try:
            speakers = pa.get_device_info_by_index(int(default_out_idx))
        except Exception:
            speakers = None
        if speakers is not None:
            if speakers.get("isLoopbackDevice"):
                return int(speakers["index"])
            speaker_name = str(speakers.get("name", ""))
            for lb in loopbacks:
                if speaker_name and speaker_name in str(lb.get("name", "")):
                    return int(lb["index"])
    return int(loopbacks[0]["index"]) if loopbacks else None


def _enumerate_pyaudio_devices(
    pyaudio_mod: Any,
    pa: Any,
    source: SourceMode | None = None,
) -> List[AudioDevice]:
    devices: List[AudioDevice] = []
    want_loopback = source in (None, "loopback")
    want_mic = source in (None, "mic")

    wasapi_info = None
    try:
        wasapi_info = pa.get_host_api_info_by_type(pyaudio_mod.paWASAPI)
    except Exception:
        wasapi_info = None

    if want_loopback:
        if wasapi_info is None:
            if source == "loopback":
                hint = (
                    "WASAPI loopback capture is only supported on Windows."
                    if sys.platform != "win32"
                    else "Windows WASAPI audio host API is unavailable."
                )
                raise CaptureDependencyError(hint)
        else:
            raw_loopbacks = [
                info
                for info in pa.get_loopback_device_info_generator()
                if int(info.get("maxInputChannels", 0)) > 0
            ]
            default_lb_index = _find_default_loopback_index(pyaudio_mod, pa, wasapi_info, raw_loopbacks)
            loopback_models = [
                _device_to_model(info, "loopback", int(info["index"]) == default_lb_index)
                for info in raw_loopbacks
            ]
            loopback_models.sort(key=lambda d: (not d.is_default, d.index))
            devices.extend(loopback_models)

    if want_mic:
        mic_infos: List[dict] = []
        default_in_idx: int | None = None
        if wasapi_info is not None:
            wasapi_idx = int(wasapi_info["index"])
            raw_default = wasapi_info.get("defaultInputDevice", -1)
            if raw_default is not None and int(raw_default) >= 0:
                default_in_idx = int(raw_default)
            for idx in range(int(pa.get_device_count())):
                info = pa.get_device_info_by_index(idx)
                if (
                    int(info.get("hostApi", -1)) == wasapi_idx
                    and int(info.get("maxInputChannels", 0)) > 0
                    and not info.get("isLoopbackDevice", False)
                ):
                    mic_infos.append(info)

        if not mic_infos:
            try:
                default_api = pa.get_default_host_api_info()
                default_api_idx = int(default_api["index"])
                raw_default = default_api.get("defaultInputDevice", -1)
                default_in_idx = int(raw_default) if raw_default is not None and int(raw_default) >= 0 else None
            except Exception:
                default_api_idx = None
                default_in_idx = None
            for idx in range(int(pa.get_device_count())):
                info = pa.get_device_info_by_index(idx)
                if int(info.get("maxInputChannels", 0)) <= 0 or info.get("isLoopbackDevice", False):
                    continue
                if default_api_idx is None or int(info.get("hostApi", -1)) == default_api_idx:
                    mic_infos.append(info)

        mic_models = [
            _device_to_model(info, "mic", int(info["index"]) == default_in_idx)
            for info in mic_infos
        ]
        mic_models.sort(key=lambda d: (not d.is_default, d.index))
        devices.extend(mic_models)

    return devices


class PyAudioWPatchSession:
    """Callback-driven PyAudioWPatch capture session (never blocks on stream.read())."""

    def __init__(
        self,
        pyaudio_mod: Any,
        device: AudioDevice,
        *,
        frames_per_buffer: int = 1024,
        max_duration_s: float = 180.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._pyaudio_mod = pyaudio_mod
        self.device = device
        self.sample_rate = device.sample_rate
        self._frames_per_buffer = max(256, int(frames_per_buffer))
        self._buffer = AudioCaptureBuffer(
            sample_rate=self.sample_rate,
            max_duration_s=max_duration_s,
            clock=clock,
        )
        self._pa: Any = None
        self._stream: Any = None
        self._error: Exception | None = None
        self._error_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._closed = False

    def _set_error(self, exc: Exception) -> None:
        with self._error_lock:
            if self._error is None:
                self._error = exc

    def _make_callback(self, sample_format: str):
        channels = self.device.channels
        pa_continue = self._pyaudio_mod.paContinue

        def callback(in_data, _frame_count, _time_info, _status):
            try:
                if in_data:
                    if sample_format == "float32":
                        raw = np.frombuffer(in_data, dtype=np.float32)
                    else:
                        raw = np.frombuffer(in_data, dtype=np.int16).astype(np.float32) / 32768.0
                    if raw.size > 0:
                        if channels > 1:
                            usable = (raw.size // channels) * channels
                            if usable > 0:
                                raw = raw[:usable].reshape(-1, channels)
                            else:
                                raw = np.empty(0, dtype=np.float32)
                        if raw.size > 0:
                            self._buffer.append(raw)
            except Exception as exc:
                self._set_error(exc)
            return (None, pa_continue)

        return callback

    def start(self) -> None:
        with self._state_lock:
            if self._stream is not None:
                return
            self._closed = False
            pa = self._pyaudio_mod.PyAudio()
            self._pa = pa
            open_errors: List[str] = []
            for label, fmt in (
                ("float32", self._pyaudio_mod.paFloat32),
                ("int16", self._pyaudio_mod.paInt16),
            ):
                try:
                    stream = pa.open(
                        format=fmt,
                        channels=self.device.channels,
                        rate=self.device.sample_rate,
                        input=True,
                        input_device_index=self.device.index,
                        frames_per_buffer=self._frames_per_buffer,
                        stream_callback=self._make_callback(label),
                    )
                    stream.start_stream()
                    self._stream = stream
                    return
                except Exception as exc:
                    open_errors.append(f"{label}: {exc}")

            self._pa = None
            try:
                pa.terminate()
            except Exception:
                pass
            raise CaptureError(
                f"Failed to open audio capture stream on '{self.device.name}': "
                + " | ".join(open_errors)
            )

    def stop(self) -> None:
        with self._state_lock:
            if self._closed and self._stream is None and self._pa is None:
                return
            self._closed = True
            stream = self._stream
            pa = self._pa
            self._stream = None
            self._pa = None

        if stream is not None:
            try:
                stream.stop_stream()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        if pa is not None:
            try:
                pa.terminate()
            except Exception:
                pass

    def snapshot(self, start_sample: int = 0) -> np.ndarray:
        return self._buffer.snapshot(start_sample)

    def total_samples(self) -> int:
        return self._buffer.total_samples()

    def duration_seconds(self, start_sample: int = 0) -> float:
        return self._buffer.duration_seconds(start_sample)

    def current_level_db(self) -> float:
        return self._buffer.current_level_db()

    def recent_samples(self, count: int = 2048) -> np.ndarray:
        return self._buffer.recent_samples(count)

    def active_audio_seconds(self, threshold_db: float, start_time_s: float = 0.0) -> float:
        return self._buffer.active_audio_seconds(threshold_db, start_time_s=start_time_s)

    def stream_error(self) -> Exception | None:
        with self._error_lock:
            return self._error

    def __enter__(self) -> "PyAudioWPatchSession":
        self.start()
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.stop()


class PyAudioWPatchBackend:
    """Windows WASAPI loopback + microphone backend powered by PyAudioWPatch."""

    def list_devices(self, source: SourceMode | None = None) -> List[AudioDevice]:
        pyaudio_mod = _load_pyaudiowpatch()
        pa = pyaudio_mod.PyAudio()
        try:
            return _enumerate_pyaudio_devices(pyaudio_mod, pa, source=source)
        finally:
            try:
                pa.terminate()
            except Exception:
                pass

    def resolve_device(self, source: SourceMode, device: int | str | None = None) -> AudioDevice:
        devices = self.list_devices(source=source)
        if not devices:
            label = "WASAPI loopback" if source == "loopback" else "microphone input"
            raise CaptureError(f"No {label} devices found.")

        if device is None:
            for item in devices:
                if item.is_default:
                    return item
            return devices[0]

        if isinstance(device, int):
            for item in devices:
                if item.index == device:
                    return item
            raise CaptureError(f"Audio device index {device} not found for source '{source}'.")

        raw = str(device).strip()
        if not raw:
            return self.resolve_device(source, None)
        try:
            parsed_index = int(raw)
        except ValueError:
            parsed_index = None
        if parsed_index is not None:
            for item in devices:
                if item.index == parsed_index:
                    return item
            raise CaptureError(f"Audio device index {parsed_index} not found for source '{source}'.")

        needle = raw.lower()
        for item in devices:
            if needle in item.name.lower():
                return item
        raise CaptureError(f"No '{source}' audio device matched '{raw}'.")

    def open_session(
        self,
        source: SourceMode = "loopback",
        device: int | str | None = None,
    ) -> PyAudioWPatchSession:
        resolved = self.resolve_device(source=source, device=device)
        pyaudio_mod = _load_pyaudiowpatch()
        return PyAudioWPatchSession(pyaudio_mod, resolved)


def compute_spectrum_bands(
    samples: np.ndarray,
    sample_rate: int,
    num_bands: int = 40,
    min_freq_hz: float = 60.0,
    max_freq_hz: float = 8000.0,
    floor_db: float = -62.0,
    auto_gain: bool = False,
) -> Tuple[float, ...]:
    """Compute log-spaced normalized FFT energy bands in [0.0, 1.0] for visualization."""
    bands = max(1, int(num_bands))
    if samples is None or sample_rate <= 0:
        return (0.0,) * bands
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size == 0:
        return (0.0,) * bands
    if arr.ndim > 1:
        arr = np.mean(arr, axis=1, dtype=np.float32)
    else:
        arr = arr.reshape(-1)
    if arr.size > 2048:
        arr = arr[-2048:]
    if not np.all(np.isfinite(arr)):
        arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    peak = float(np.max(np.abs(arr)))
    if peak < (1e-5 if auto_gain else 1e-6):
        return (0.0,) * bands
    gain_db = 0.0
    if auto_gain:
        peak_db = 20.0 * float(np.log10(peak))
        if peak_db < -14.0:
            gain_db = min(50.0, 0.82 * (-14.0 - peak_db))

    fft_size = max(512, int(arr.size))
    if arr.size < fft_size:
        padded = np.zeros(fft_size, dtype=np.float32)
        padded[-arr.size:] = arr
        arr = padded
    window = np.hanning(fft_size).astype(np.float32)
    window_sum = float(np.sum(window)) or 1.0
    spectrum = np.abs(np.fft.rfft(arr * window)) * (2.0 / window_sum)
    freqs = np.fft.rfftfreq(fft_size, d=1.0 / float(sample_rate))

    nyquist = float(sample_rate) * 0.5
    hi = max(min_freq_hz * 1.5, min(float(max_freq_hz), nyquist))
    lo = max(20.0, min(float(min_freq_hz), hi * 0.5))
    edges = np.geomspace(lo, hi, bands + 1)

    values: List[float] = []
    denom = max(1.0, -float(floor_db))
    for i in range(bands):
        f_lo = edges[i]
        f_hi = edges[i + 1]
        mask = (freqs >= f_lo) & (freqs < f_hi)
        if np.any(mask):
            seg = spectrum[mask]
            rms = float(np.sqrt(np.mean(seg * seg)))
            peak = float(np.max(seg))
            energy = 0.55 * rms + 0.45 * peak
        else:
            nearest = int(np.argmin(np.abs(freqs - (f_lo + f_hi) * 0.5)))
            energy = float(spectrum[nearest])
        db = 20.0 * float(np.log10(max(energy, 1e-10)))
        # Mild high-frequency tilt so treble stays lively without clipping bass.
        tilt_db = (i / max(1, bands - 1)) * 7.5
        norm = (db + gain_db + tilt_db - floor_db) / denom
        norm = max(0.0, min(1.0, norm))
        values.append(round(norm, 4))
    return tuple(values)


def get_default_backend() -> PyAudioWPatchBackend:
    return PyAudioWPatchBackend()


def list_capture_devices(source: SourceMode | None = None) -> List[AudioDevice]:
    return get_default_backend().list_devices(source=source)

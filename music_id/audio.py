import subprocess
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Tuple

import librosa
import numpy as np
import soundfile as sf
from scipy.signal import butter, filtfilt

from music_id.config import AUDIO, MATCH


class AudioLoadError(RuntimeError):
    pass


def load_audio(path: Path, sample_rate: int | None = None) -> Tuple[np.ndarray, int]:
    """
    Load audio with a resilient multi-backend fallback strategy:

    1. Try SoundFile first (usually stable for WAV / FLAC).
    2. Fallback to librosa for broader codec support.
    3. If both fail, fallback to system ffmpeg by transcoding to a temporary WAV.

    This improves compatibility with files that are technically playable by
    media players but not fully supported by Python audio backends.
    """
    if sample_rate is None:
        sample_rate = AUDIO.sample_rate
    path = Path(path)

    y = None
    sr = None
    errors = []

    try:
        y, sr = _load_with_soundfile(path)
    except Exception as exc:
        errors.append(f"soundfile: {exc}")

    if y is None or sr is None:
        try:
            y, sr = _load_with_librosa(path, sample_rate=sample_rate)
        except Exception as exc:
            errors.append(f"librosa: {exc}")

    if y is None or sr is None:
        try:
            y, sr = _load_with_ffmpeg(path, sample_rate=sample_rate)
        except Exception as exc:
            errors.append(f"ffmpeg: {exc}")

    if y is None or sr is None or len(y) == 0:
        hint = (
            "Please verify the file is readable. If needed, install ffmpeg or "
            "convert the file to a standard WAV / FLAC file first."
        )
        detail = " | ".join(errors) if errors else "unknown backend error"
        raise AudioLoadError(f"Failed to load audio file: {path}. {detail}. {hint}")

    return preprocess_audio(y, sr, sample_rate=sample_rate, source_label=str(path))


def preprocess_audio(
    y: np.ndarray,
    orig_sr: int,
    sample_rate: int | None = None,
    *,
    source_label: str = "<memory>",
) -> Tuple[np.ndarray, int]:
    """Normalize raw PCM samples into the mono, preprocessed query/index format."""
    if sample_rate is None:
        sample_rate = AUDIO.sample_rate
    if orig_sr <= 0:
        raise AudioLoadError(f"Invalid sample rate ({orig_sr}) for: {source_label}")

    y = np.asarray(y, dtype=np.float32)
    if y.size == 0 or len(y) == 0:
        raise AudioLoadError(f"Empty audio data: {source_label}")
    if not np.all(np.isfinite(y)):
        raise AudioLoadError(f"Audio contains non-finite samples: {source_label}")
    if y.ndim > 1:
        y = np.mean(y, axis=1).astype(np.float32, copy=False)
    sr = int(orig_sr)
    if sr != sample_rate:
        y = librosa.resample(y, orig_sr=sr, target_sr=sample_rate)
        sr = sample_rate
    y = remove_dc(y)

    if AUDIO.highpass_cutoff_hz > 0:
        y = highpass_filter(y, sr, cutoff_hz=AUDIO.highpass_cutoff_hz)

    if AUDIO.normalize:
        y = peak_normalize(y)

    if AUDIO.pre_emphasis > 0:
        y = pre_emphasis(y, coeff=AUDIO.pre_emphasis)

    if not np.all(np.isfinite(y)):
        raise AudioLoadError(f"Audio contains non-finite samples after preprocessing: {source_label}")

    return y, sr


def _load_with_soundfile(path: Path) -> Tuple[np.ndarray, int]:
    data, sr = sf.read(str(path), always_2d=False)
    if data is None or len(data) == 0:
        raise AudioLoadError(f"Empty audio returned by soundfile for: {path}")
    return np.asarray(data, dtype=np.float32), int(sr)


def _load_with_librosa(path: Path, sample_rate: int) -> Tuple[np.ndarray, int]:
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="PySoundFile failed. Trying audioread instead.",
            category=UserWarning,
        )
        warnings.filterwarnings(
            "ignore",
            message="librosa.core.audio.__audioread_load",
            category=FutureWarning,
        )
        y, sr = librosa.load(path, sr=sample_rate, mono=True)

    if y is None or len(y) == 0:
        raise AudioLoadError(f"Empty audio returned by librosa for: {path}")
    return np.asarray(y, dtype=np.float32), int(sr)


def _load_with_ffmpeg(path: Path, sample_rate: int, timeout_s: float = 120.0) -> Tuple[np.ndarray, int]:
    """
    Fallback path using system ffmpeg:
    transcode input audio to a temporary WAV file, then read with SoundFile.

    ffmpeg must be available in PATH.
    """
    with tempfile.TemporaryDirectory(prefix="music-id-ffmpeg-") as tmp_dir:
        output_path = Path(tmp_dir) / "decoded.wav"
        command = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(path),
            "-vn",
            "-acodec",
            "pcm_s16le",
            "-ar",
            str(sample_rate),
            "-ac",
            "1",
            str(output_path),
        ]

        run_kwargs = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "check": False,
            "timeout": timeout_s,
        }
        if sys.platform == "win32":
            run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            result = subprocess.run(command, **run_kwargs)
        except FileNotFoundError as exc:
            raise AudioLoadError("ffmpeg executable not found in PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise AudioLoadError(f"ffmpeg timed out after {timeout_s:.1f}s for: {path}") from exc

        if result.returncode != 0:
            stderr = result.stderr.strip() or "unknown ffmpeg error"
            raise AudioLoadError(stderr)

        data, sr = sf.read(str(output_path), always_2d=False)
        if data is None or len(data) == 0:
            raise AudioLoadError(f"Empty audio returned after ffmpeg transcoding for: {path}")

        return np.asarray(data, dtype=np.float32), int(sr)


def remove_dc(y: np.ndarray) -> np.ndarray:
    if y.size == 0:
        return y
    return y - np.mean(y)


def highpass_filter(y: np.ndarray, sr: int, cutoff_hz: float, order: int = 3) -> np.ndarray:
    """
    Suppress low-frequency rumble / handling noise commonly present in
    mobile-recorded playback.
    """
    if y.size < max(16, order * 4):
        return y
    nyquist = sr / 2.0
    if cutoff_hz <= 0 or cutoff_hz >= nyquist * 0.95:
        return y

    normalized_cutoff = cutoff_hz / nyquist
    b, a = butter(order, normalized_cutoff, btype="highpass")
    try:
        filtered = filtfilt(b, a, y)
    except Exception:
        return y
    return np.asarray(filtered, dtype=np.float32)


def peak_normalize(y: np.ndarray, eps: float = 1e-8) -> np.ndarray:
    peak = np.max(np.abs(y))
    if peak < eps:
        return y
    return y / peak


def pre_emphasis(y: np.ndarray, coeff: float = 0.97) -> np.ndarray:
    if y.size < 2:
        return y
    emphasized = np.empty_like(y)
    emphasized[0] = y[0]
    emphasized[1:] = y[1:] - coeff * y[:-1]
    return emphasized


def get_duration_seconds(y: np.ndarray, sr: int) -> float:
    if sr <= 0:
        return 0.0
    return float(len(y)) / float(sr)


def validate_query_duration(y: np.ndarray, sr: int) -> None:
    duration = get_duration_seconds(y, sr)
    if duration < MATCH.min_query_duration_s:
        raise ValueError(
            f"Query audio is too short ({duration:.2f}s). "
            f"Please provide at least {MATCH.min_query_duration_s:.2f}s."
        )


def compute_rms_db(y: np.ndarray, floor_db: float = -120.0) -> float:
    """Return the RMS level in dBFS, clamped at floor_db for silence or invalid input."""
    arr = np.asarray(y, dtype=np.float32)
    if arr.size == 0:
        return float(floor_db)
    safe = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    rms = float(np.sqrt(np.mean(np.square(safe, dtype=np.float64))))
    if rms <= 0.0:
        return float(floor_db)
    return float(max(floor_db, 20.0 * np.log10(rms)))


def save_wav(path: Path, y: np.ndarray, sample_rate: int) -> Path:
    """Persist mono or multi-channel float samples to a 16-bit PCM WAV file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = np.asarray(y, dtype=np.float32)
    if data.size == 0:
        raise ValueError("Cannot save empty audio buffer.")
    if int(sample_rate) <= 0:
        raise ValueError(f"sample_rate must be positive, got {sample_rate}")
    sanitized = np.nan_to_num(data, nan=0.0, posinf=1.0, neginf=-1.0)
    clipped = np.clip(sanitized, -1.0, 1.0)
    sf.write(str(target), clipped, int(sample_rate), subtype="PCM_16")
    return target
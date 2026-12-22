from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import librosa
import numpy as np
from scipy.ndimage import maximum_filter, maximum_filter1d, uniform_filter1d

from music_id.config import FINGERPRINT, PEAKS, SPECTROGRAM


@dataclass(frozen=True)
class Peak:
    freq_bin: int
    time_bin: int
    magnitude_db: float


@dataclass(frozen=True)
class Fingerprint:
    hash_value: int
    anchor_time: int
    freq1_bin: int
    freq2_bin: int
    delta_t_bin: int


@dataclass(frozen=True)
class FingerprintExtractionStats:
    peak_count: int
    fingerprint_count: int
    spectrogram_frames: int
    spectrogram_freq_bins: int


def apply_spectral_whitening(magnitude: np.ndarray, sr: int, hop_length: int) -> np.ndarray:
    """
    Flatten stationary per-frequency coloration with a local temporal AGC.

    Phone-recorded playback is degraded by a (roughly) time-invariant channel:
    microphone frequency response, room resonances and a stationary noise
    floor. Because the library is fingerprinted from clean studio files, this
    coloration shifts which spectral peaks survive the absolute dB threshold and
    breaks hash alignment.

    Each frequency bin is divided by a *local* moving average of its own
    magnitude (window = ``whiten_time_window_s``). Dividing bin ``f`` by an
    estimate of its own level cancels a time-invariant channel gain ``|H(f)|``
    and a stationary noise floor, turning the spectrogram into an approximate
    per-bin SNR that is far more consistent between a clean library file and a
    noisy recording of it. The window is *local* so the transform stays
    (approximately) shift-invariant: a short query excerpt and the full library
    track compute the same envelope at matching time positions, keeping their
    peaks aligned. A lower bound on the divisor (relative to the median
    envelope) prevents near-silent bins from being amplified into noise.
    """
    if magnitude.size == 0 or magnitude.shape[1] <= 2:
        return magnitude

    window_frames = int(round(SPECTROGRAM.whiten_time_window_s * sr / max(1, hop_length)))
    if window_frames <= 1:
        return magnitude

    envelope = uniform_filter1d(magnitude, size=window_frames, axis=1, mode="nearest")
    # Per-frame median floor keeps whitening shift-invariant across loud/quiet sections.
    local_ref = np.median(envelope, axis=0, keepdims=True)
    min_env = SPECTROGRAM.whiten_min_floor_ratio * local_ref
    denom = np.maximum(envelope, min_env) + 1e-9
    return magnitude / denom


def compute_spectrogram_db(
    y: np.ndarray,
    sr: int,
    n_fft: int | None = None,
    hop_length: int | None = None,
) -> np.ndarray:
    """
    Compute magnitude spectrogram in a shift-invariant local dB scale.
    """
    if n_fft is None:
        n_fft = SPECTROGRAM.n_fft
    if hop_length is None:
        hop_length = SPECTROGRAM.hop_length

    stft = librosa.stft(
        y,
        n_fft=n_fft,
        hop_length=hop_length,
        window=SPECTROGRAM.window,
    )
    magnitude = np.abs(stft)
    top_db = float(SPECTROGRAM.top_db)
    if magnitude.size == 0 or float(np.max(magnitude)) <= 1e-7:
        return np.full(magnitude.shape, -top_db, dtype=np.float32)

    if SPECTROGRAM.whiten:
        magnitude = apply_spectral_whitening(magnitude, sr, hop_length)

    frame_max = np.max(magnitude, axis=0)
    ref_window = max(1, int(round(3.0 * sr / max(1, hop_length))))
    local_peak = maximum_filter1d(frame_max, size=ref_window, mode="nearest")
    spec_db = 20.0 * np.log10(
        np.maximum(magnitude, 1e-10) / np.maximum(local_peak[None, :], 1e-7)
    )
    spec_db = np.clip(spec_db, -top_db, 0.0).astype(np.float32)
    silent_frames = frame_max <= 1e-7
    if np.any(silent_frames):
        spec_db[:, silent_frames] = -top_db
    return spec_db


def _select_peaks_by_time_window(
    peaks: List[Peak],
    num_frames: int,
    max_total_peaks: int,
    sr: int,
    hop_length: int,
) -> List[Peak]:
    if len(peaks) <= max_total_peaks or num_frames <= 0:
        return peaks

    window_frames = max(1, int(round(sr / float(max(1, hop_length)))))
    num_windows = (num_frames + window_frames - 1) // window_frames
    grouped: Dict[int, List[Peak]] = {}
    for peak in peaks:
        window_index = min(num_windows - 1, max(0, peak.time_bin // window_frames))
        grouped.setdefault(window_index, []).append(peak)

    raw_quotas: List[Tuple[int, float]] = []
    quotas: Dict[int, int] = {}
    assigned = 0
    for window_index in range(num_windows):
        start = window_index * window_frames
        end = min(num_frames, start + window_frames)
        exact = max_total_peaks * (end - start) / float(num_frames)
        base = int(exact)
        quotas[window_index] = base
        assigned += base
        raw_quotas.append((window_index, exact - base))

    remainder = max_total_peaks - assigned
    if remainder > 0:
        raw_quotas.sort(key=lambda item: (-item[1], item[0]))
        for window_index, _frac in raw_quotas[:remainder]:
            quotas[window_index] += 1

    selected: List[Peak] = []
    for window_index in sorted(grouped):
        candidates = grouped[window_index]
        candidates.sort(key=lambda p: (-p.magnitude_db, p.time_bin, p.freq_bin))
        selected.extend(candidates[: quotas[window_index]])
    return selected


def find_spectral_peaks(
    spec_db: np.ndarray,
    sr: int,
    hop_length: int | None = None,
    stop_event: Optional[Any] = None,
) -> List[Peak]:
    """
    Detect stable local maxima with basic noise suppression and peak-density control.

    Robustness strategies:
    - frequency band limiting to suppress low-frequency hum / handling noise
    - local-maximum filtering (rejecting flat/silent plateaus)
    - local dB floor (``-amp_min_db`` below the local reference; smaller is stricter)
    - frame-adaptive percentile threshold
    - per-frame and proportional time-windowed peak density limits
    """
    if spec_db.size == 0:
        return []

    if hop_length is None:
        hop_length = SPECTROGRAM.hop_length

    n_fft = (spec_db.shape[0] - 1) * 2
    freqs_hz = librosa.fft_frequencies(sr=sr, n_fft=n_fft)

    freq_mask = (
        (freqs_hz >= PEAKS.min_freq_hz)
        & (freqs_hz <= PEAKS.max_freq_hz)
    )
    if not np.any(freq_mask):
        return []

    working_spec = spec_db.copy()
    working_spec[~freq_mask, :] = -np.inf

    neighborhood = (
        PEAKS.neighborhood_freq_bins,
        PEAKS.neighborhood_time_bins,
    )
    local_max = maximum_filter(working_spec, size=neighborhood, mode="constant", cval=-np.inf)
    peak_mask = (working_spec == local_max) & np.isfinite(working_spec)

    num_frames = working_spec.shape[1]
    max_total_peaks = max(
        PEAKS.max_peaks_per_frame,
        int(
            round(
                (num_frames * hop_length / float(sr))
                * PEAKS.max_peaks_per_second
            )
        ),
    )

    peaks: List[Peak] = []
    for t in range(num_frames):
        if stop_event is not None and t % 32 == 0 and stop_event.is_set():
            return []
        frame_values = working_spec[:, t]
        finite_values = frame_values[np.isfinite(frame_values)]
        if finite_values.size == 0:
            continue

        frame_min = float(np.min(finite_values))
        frame_max = float(np.max(finite_values))
        if frame_max - frame_min <= 1e-6:
            continue

        frame_dynamic_threshold = np.percentile(
            finite_values,
            PEAKS.min_frame_peak_percentile,
        )
        # Larger amp_min_db lowers the -amp_min_db floor (more permissive).
        threshold = max(frame_dynamic_threshold, -PEAKS.amp_min_db)

        freq_indices = np.flatnonzero(
            peak_mask[:, t]
            & (working_spec[:, t] >= threshold)
            & (working_spec[:, t] > frame_min + 1e-6)
        )
        if freq_indices.size == 0:
            continue

        magnitudes = working_spec[freq_indices, t]
        order = np.argsort(magnitudes)[::-1]
        selected = freq_indices[order[: PEAKS.max_peaks_per_frame]]

        for f in selected:
            peaks.append(
                Peak(
                    freq_bin=int(f),
                    time_bin=int(t),
                    magnitude_db=float(working_spec[f, t]),
                )
            )

    if len(peaks) > max_total_peaks:
        peaks = _select_peaks_by_time_window(
            peaks,
            num_frames=num_frames,
            max_total_peaks=max_total_peaks,
            sr=sr,
            hop_length=hop_length,
        )

    peaks.sort(key=lambda p: (p.time_bin, -p.magnitude_db, p.freq_bin))
    return peaks


def build_fingerprints(
    peaks: Sequence[Peak],
    sr: int,
    hop_length: int | None = None,
    n_fft: int | None = None,
    stop_event: Optional[Any] = None,
) -> List[Fingerprint]:
    """
    Build anchor-target fingerprints using a forward target zone.

    Selects the strongest targets across the entire target zone rather than
    truncating to the earliest peaks in time.
    """
    if not peaks:
        return []

    if hop_length is None:
        hop_length = SPECTROGRAM.hop_length
    if n_fft is None:
        n_fft = SPECTROGRAM.n_fft

    start_dt_frames = max(1, int(round(FINGERPRINT.target_zone_start_s * sr / hop_length)))
    end_dt_frames = max(start_dt_frames + 1, int(round(FINGERPRINT.target_zone_end_s * sr / hop_length)))
    freq_resolution_hz = sr / float(n_fft)
    freq_quant = max(1, int(round(FINGERPRINT.freq_quantization_hz / max(freq_resolution_hz, 1e-9))))
    target_limit = min(FINGERPRINT.fan_value, FINGERPRINT.max_targets_per_anchor)

    fingerprints: List[Fingerprint] = []

    for i in range(0, len(peaks), max(1, FINGERPRINT.anchor_step)):
        if stop_event and stop_event.is_set():
            return []
        anchor = peaks[i]
        candidates: List[Peak] = []

        for j in range(i + 1, len(peaks)):
            target = peaks[j]
            dt = target.time_bin - anchor.time_bin

            if dt < start_dt_frames:
                continue
            if dt > end_dt_frames:
                break
            candidates.append(target)

        if not candidates:
            continue

        if len(candidates) > target_limit:
            candidates.sort(key=lambda p: (-p.magnitude_db, p.time_bin, p.freq_bin))
            candidates = candidates[:target_limit]
            candidates.sort(key=lambda p: (p.time_bin, -p.magnitude_db, p.freq_bin))

        f1_bin = anchor.freq_bin // freq_quant
        for target in candidates:
            dt = target.time_bin - anchor.time_bin
            f2_bin = target.freq_bin // freq_quant
            dt_bin = max(1, dt // max(1, FINGERPRINT.delta_t_quantization))

            hash_value = hash_triplet(f1_bin, f2_bin, dt_bin)
            fingerprints.append(
                Fingerprint(
                    hash_value=hash_value,
                    anchor_time=anchor.time_bin,
                    freq1_bin=int(f1_bin),
                    freq2_bin=int(f2_bin),
                    delta_t_bin=int(dt_bin),
                )
            )

    return fingerprints


def hash_triplet(freq1_bin: int, freq2_bin: int, delta_t_bin: int) -> int:
    """
    Compact deterministic integer hash for inverted index key.

    Note: ``include_freq_delta`` is retained for index/config compatibility; it
    is a bijection of ``(freq1_bin, freq2_bin, delta_t_bin)`` and does not add
    extra entropy beyond those three fields.
    """
    freq_delta = max(0, freq2_bin - freq1_bin)

    if FINGERPRINT.include_freq_delta:
        value = (
            (int(freq1_bin) & 0xFFFF) << 40
            | (int(freq2_bin) & 0xFFFF) << 24
            | (int(freq_delta) & 0xFF) << 16
            | (int(delta_t_bin) & 0xFFFF)
        )
    else:
        value = (
            (int(freq1_bin) & 0xFFFF) << 32
            | (int(freq2_bin) & 0xFFFF) << 16
            | (int(delta_t_bin) & 0xFFFF)
        )

    return int(value % FINGERPRINT.hash_mod)


def neighbor_hashes(
    freq1_bin: int,
    freq2_bin: int,
    delta_t_bin: int,
    freq_radius: int,
) -> List[int]:
    """
    Query-side fuzzy probe hashes for one landmark.

    Returns hashes formed by shifting each frequency component by +/-1..radius
    quantization bins, one component at a time (cardinal perturbations). The
    canonical hash itself is excluded. Used to tolerate peaks that jittered
    across a frequency-bin boundary in a noisy recording.
    """
    if freq_radius <= 0:
        return []

    out: List[int] = []
    for d in range(1, freq_radius + 1):
        for df1, df2 in ((d, 0), (-d, 0), (0, d), (0, -d)):
            nf1 = freq1_bin + df1
            nf2 = freq2_bin + df2
            if nf1 < 0 or nf2 < 0:
                continue
            out.append(hash_triplet(nf1, nf2, delta_t_bin))
    return out


def extract_fingerprints(
    y: np.ndarray,
    sr: int,
    stop_event: Optional[Any] = None,
    progress_callback: Optional[Any] = None,
) -> Tuple[List[Peak], List[Fingerprint], FingerprintExtractionStats]:
    if progress_callback:
        progress_callback("计算频谱...")
    spec_db = compute_spectrogram_db(
        y,
        sr,
        n_fft=SPECTROGRAM.n_fft,
        hop_length=SPECTROGRAM.hop_length,
    )
    if progress_callback:
        progress_callback("检测峰值...")
    peaks = find_spectral_peaks(
        spec_db,
        sr=sr,
        hop_length=SPECTROGRAM.hop_length,
        stop_event=stop_event,
    )
    if stop_event and stop_event.is_set():
        return [], [], FingerprintExtractionStats(0, 0, 0, 0)
    if progress_callback:
        progress_callback("生成指纹...")
    fingerprints = build_fingerprints(
        peaks,
        sr,
        hop_length=SPECTROGRAM.hop_length,
        n_fft=SPECTROGRAM.n_fft,
        stop_event=stop_event,
    )
    stats = FingerprintExtractionStats(
        peak_count=len(peaks),
        fingerprint_count=len(fingerprints),
        spectrogram_frames=int(spec_db.shape[1]),
        spectrogram_freq_bins=int(spec_db.shape[0]),
    )
    return peaks, fingerprints, stats
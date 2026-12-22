import json
import logging
import math
import os
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

SUPPORTED_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus", ".aac", ".wma"}

logger = logging.getLogger(__name__)


@dataclass
class AudioConfig:
    sample_rate: int = 11025
    normalize: bool = True
    pre_emphasis: float = 0.97
    highpass_cutoff_hz: float = 80.0


@dataclass
class SpectrogramConfig:
    n_fft: int = 2048
    hop_length: int = 256
    window: str = "hann"
    top_db: float = 80.0
    # Spectral whitening: per-frequency local temporal AGC that flattens
    # stationary coloration (mic / room frequency response, stationary
    # background noise) before peak picking. It cancels a time-invariant
    # channel |H(f)| while staying shift-invariant, so a short query excerpt and
    # the full library track still produce aligned peaks. Greatly improves
    # robustness for phone-recorded playback.
    # NOTE: changing these requires rebuilding the library index, because the
    # same transform is applied when building fingerprints and when querying.
    whiten: bool = True
    whiten_time_window_s: float = 1.5
    whiten_min_floor_ratio: float = 0.05


@dataclass
class PeakDetectionConfig:
    amp_min_db: float = 18.0
    neighborhood_freq_bins: int = 17
    neighborhood_time_bins: int = 17
    max_peaks_per_frame: int = 5
    max_peaks_per_second: int = 32
    min_freq_hz: float = 120.0
    max_freq_hz: float = 5000.0
    min_frame_peak_percentile: float = 75.0


@dataclass
class FingerprintConfig:
    fan_value: int = 10
    target_zone_start_s: float = 0.35
    target_zone_end_s: float = 2.8
    max_targets_per_anchor: int = 10
    anchor_step: int = 1
    delta_t_quantization: int = 2
    freq_quantization_hz: int = 30
    hash_mod: int = 2**63 - 1
    include_freq_delta: bool = True
    # Query-side fuzzy probing: also look up hashes formed by shifting each
    # frequency component of a query landmark by +/-N quantization bins, so a
    # peak that jittered across a bin boundary in a noisy recording still hits
    # the library entry. 0 disables it. Query-only: does not require rebuilding.
    query_neighbor_freq_bins: int = 1


@dataclass
class MatchConfig:
    top_k: int = 3
    min_query_duration_s: float = 3.0
    min_confident_score: float = 10.0
    min_confident_matched_hashes: int = 18
    min_confident_coverage_ratio: float = 0.08
    min_confident_offset_ratio: float = 0.18
    offset_bin_size_frames: int = 2
    score_offset_weight: float = 0.55
    score_hash_weight: float = 0.25
    score_coverage_weight: float = 0.12
    score_concentration_weight: float = 0.08


@dataclass
class LiveCaptureConfig:
    min_listen_s: float = 4.0
    probe_interval_s: float = 2.0
    max_listen_s: float = 15.0
    extend_listen_s: float = 10.0
    wait_for_audio_timeout_s: float = 10.0
    silence_threshold_db: float = -50.0
    early_stop_score_multiplier: float = 2.5
    early_stop_min_votes: int = 25
    fallback_window_s: float = 8.0
    fallback_neighbor_freq_bins: int = 2


@dataclass
class BuildConfig:
    max_workers: int = os.cpu_count() or 2


@dataclass
class DebugConfig:
    enabled: bool = True
    top_candidate_details: int = 3


@dataclass
class IndexConfig:
    index_dir_name: str = ".fingerprint_index"
    db_name: str = "index.db"
    metadata_name: str = "metadata.json"
    fingerprints_batch_size: int = 10000

    def index_dir(self, library_dir: Path) -> Path:
        return library_dir / self.index_dir_name

    def db_path(self, library_dir: Path) -> Path:
        return self.index_dir(library_dir) / self.db_name

    def metadata_path(self, library_dir: Path) -> Path:
        return self.index_dir(library_dir) / self.metadata_name


def _default_config_path() -> Path:
    override = os.environ.get("MUSIC_ID_CONFIG")
    if override:
        override_path = Path(override).expanduser()
        try:
            return override_path.resolve()
        except OSError:
            return override_path.absolute()

    if sys.platform == "win32":
        app_data = os.environ.get("APPDATA")
        base_dir = Path(app_data) if app_data else Path.home() / "AppData" / "Roaming"
        return base_dir / "MusicID" / "config.json"

    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base_dir = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base_dir / "music-id" / "config.json"


CONFIG_FILE = _default_config_path()
LEGACY_CONFIG_FILE = Path.cwd() / "config.json"


def validate_config() -> None:
    def require(condition: bool, message: str) -> None:
        if not condition:
            raise ValueError(message)

    def integer(value: object, name: str, minimum: int = 1) -> None:
        require(type(value) is int and value >= minimum, f"{name} must be an integer >= {minimum}")

    def boolean(value: object, name: str) -> None:
        require(type(value) is bool, f"{name} must be a boolean")

    def finite(value: object, name: str) -> None:
        require(type(value) in (int, float) and math.isfinite(float(value)), f"{name} must be finite")

    integer(AUDIO.sample_rate, "sample_rate", 8000)
    require(AUDIO.sample_rate <= 192000, "sample_rate must be at most 192000 Hz")
    boolean(AUDIO.normalize, "normalize")
    finite(AUDIO.pre_emphasis, "pre_emphasis")
    require(0.0 <= AUDIO.pre_emphasis < 1.0, "pre_emphasis must be in [0, 1)")
    finite(AUDIO.highpass_cutoff_hz, "highpass_cutoff_hz")
    require(0.0 <= AUDIO.highpass_cutoff_hz < AUDIO.sample_rate * 0.475, "highpass_cutoff_hz is outside the valid range")

    integer(SPECTROGRAM.n_fft, "n_fft", 256)
    require(SPECTROGRAM.n_fft % 2 == 0, "n_fft must be even")
    integer(SPECTROGRAM.hop_length, "hop_length")
    require(SPECTROGRAM.hop_length <= SPECTROGRAM.n_fft, "hop_length must not exceed n_fft")
    require(SPECTROGRAM.window in {"hann", "hamming", "blackman", "bartlett"}, "window must be a supported window name")
    boolean(SPECTROGRAM.whiten, "whiten")
    finite(SPECTROGRAM.top_db, "top_db")
    require(SPECTROGRAM.top_db > 0.0, "top_db must be positive")
    finite(SPECTROGRAM.whiten_time_window_s, "whiten_time_window_s")
    require(0.0 < SPECTROGRAM.whiten_time_window_s <= 60.0, "whiten_time_window_s must be in (0, 60]")
    finite(SPECTROGRAM.whiten_min_floor_ratio, "whiten_min_floor_ratio")
    require(0.0 <= SPECTROGRAM.whiten_min_floor_ratio <= 1.0, "whiten_min_floor_ratio must be in [0, 1]")

    integer(PEAKS.neighborhood_freq_bins, "neighborhood_freq_bins")
    integer(PEAKS.neighborhood_time_bins, "neighborhood_time_bins")
    integer(PEAKS.max_peaks_per_frame, "max_peaks_per_frame")
    integer(PEAKS.max_peaks_per_second, "max_peaks_per_second")
    integer(FINGERPRINT.fan_value, "fan_value")
    finite(PEAKS.min_freq_hz, "min_freq_hz")
    finite(PEAKS.max_freq_hz, "max_freq_hz")
    require(0.0 <= PEAKS.min_freq_hz < PEAKS.max_freq_hz <= AUDIO.sample_rate / 2, "peak frequency range must fit below Nyquist")
    finite(PEAKS.amp_min_db, "amp_min_db")
    require(PEAKS.amp_min_db >= 0.0, "amp_min_db must be nonnegative")
    finite(PEAKS.min_frame_peak_percentile, "min_frame_peak_percentile")
    require(0.0 <= PEAKS.min_frame_peak_percentile <= 100.0, "min_frame_peak_percentile must be in [0, 100]")

    require(FINGERPRINT.fan_value > 0, "fan_value must be positive")
    finite(FINGERPRINT.target_zone_start_s, "target_zone_start_s")
    finite(FINGERPRINT.target_zone_end_s, "target_zone_end_s")
    require(0.0 <= FINGERPRINT.target_zone_start_s < FINGERPRINT.target_zone_end_s, "fingerprint target zone must have a positive duration")
    integer(FINGERPRINT.max_targets_per_anchor, "max_targets_per_anchor")
    integer(FINGERPRINT.anchor_step, "anchor_step")
    integer(FINGERPRINT.delta_t_quantization, "delta_t_quantization")
    integer(FINGERPRINT.freq_quantization_hz, "freq_quantization_hz")
    integer(FINGERPRINT.hash_mod, "hash_mod", 2)
    require(FINGERPRINT.hash_mod <= 2**63 - 1, "hash_mod must fit in signed 64-bit integer")
    boolean(FINGERPRINT.include_freq_delta, "include_freq_delta")
    integer(FINGERPRINT.query_neighbor_freq_bins, "query_neighbor_freq_bins", 0)

    require(FINGERPRINT.query_neighbor_freq_bins <= 8, "query_neighbor_freq_bins must be at most 8")

    integer(MATCH.top_k, "top_k")
    finite(MATCH.min_query_duration_s, "min_query_duration_s")
    require(MATCH.min_query_duration_s >= 0.0, "min_query_duration_s must be nonnegative")
    finite(MATCH.min_confident_score, "min_confident_score")
    require(MATCH.min_confident_score >= 0.0, "min_confident_score must be nonnegative")
    integer(MATCH.min_confident_matched_hashes, "min_confident_matched_hashes")
    finite(MATCH.min_confident_coverage_ratio, "min_confident_coverage_ratio")
    require(0.0 <= MATCH.min_confident_coverage_ratio <= 1.0, "min_confident_coverage_ratio must be in [0, 1]")
    finite(MATCH.min_confident_offset_ratio, "min_confident_offset_ratio")
    require(0.0 <= MATCH.min_confident_offset_ratio <= 1.0, "min_confident_offset_ratio must be in [0, 1]")
    integer(MATCH.offset_bin_size_frames, "offset_bin_size_frames")
    for field_name in (
        "score_offset_weight",
        "score_hash_weight",
        "score_coverage_weight",
        "score_concentration_weight",
    ):
        value = getattr(MATCH, field_name)
        finite(value, field_name)
        require(value >= 0.0, f"{field_name} must be nonnegative")
    require(
        MATCH.score_offset_weight + MATCH.score_hash_weight
        + MATCH.score_coverage_weight + MATCH.score_concentration_weight > 0.0,
        "at least one score weight must be positive",
    )

    finite(LIVE.min_listen_s, "min_listen_s")
    require(1.0 <= LIVE.min_listen_s <= 60.0, "min_listen_s must be in [1, 60]")
    finite(LIVE.probe_interval_s, "probe_interval_s")
    require(0.5 <= LIVE.probe_interval_s <= 30.0, "probe_interval_s must be in [0.5, 30]")
    finite(LIVE.max_listen_s, "max_listen_s")
    require(LIVE.min_listen_s <= LIVE.max_listen_s <= 120.0, "max_listen_s must be in [min_listen_s, 120]")
    finite(LIVE.extend_listen_s, "extend_listen_s")
    require(2.0 <= LIVE.extend_listen_s <= 60.0, "extend_listen_s must be in [2, 60]")
    finite(LIVE.wait_for_audio_timeout_s, "wait_for_audio_timeout_s")
    require(1.0 <= LIVE.wait_for_audio_timeout_s <= 120.0, "wait_for_audio_timeout_s must be in [1, 120]")
    finite(LIVE.silence_threshold_db, "silence_threshold_db")
    require(-100.0 <= LIVE.silence_threshold_db <= -5.0, "silence_threshold_db must be in [-100, -5]")
    finite(LIVE.early_stop_score_multiplier, "early_stop_score_multiplier")
    require(LIVE.early_stop_score_multiplier >= 1.8, "early_stop_score_multiplier must be >= 1.8")
    integer(LIVE.early_stop_min_votes, "early_stop_min_votes", 1)
    finite(LIVE.fallback_window_s, "fallback_window_s")
    require(3.0 <= LIVE.fallback_window_s <= 60.0, "fallback_window_s must be in [3, 60]")
    integer(LIVE.fallback_neighbor_freq_bins, "fallback_neighbor_freq_bins", 0)
    require(LIVE.fallback_neighbor_freq_bins <= 8, "fallback_neighbor_freq_bins must be at most 8")

    integer(BUILD.max_workers, "max_workers")
    integer(DEBUG.top_candidate_details, "top_candidate_details", 0)
    integer(INDEX.fingerprints_batch_size, "fingerprints_batch_size")
    boolean(DEBUG.enabled, "debug.enabled")
    for name, value in (("index_dir_name", INDEX.index_dir_name), ("db_name", INDEX.db_name), ("metadata_name", INDEX.metadata_name)):
        require(type(value) is str and bool(value.strip()), f"{name} must be a non-empty string")
        require(
            value not in (".", "..")
            and "/" not in value
            and "\\" not in value
            and not Path(value).is_absolute()
            and len(Path(value).parts) == 1,
            f"{name} must be a single path segment",
        )


def save_config():
    """Saves all global configuration objects to a JSON file."""
    validate_config()
    config_data = {
        "AUDIO": asdict(AUDIO),
        "SPECTROGRAM": asdict(SPECTROGRAM),
        "PEAKS": asdict(PEAKS),
        "FINGERPRINT": asdict(FINGERPRINT),
        "MATCH": asdict(MATCH),
        "LIVE": asdict(LIVE),
        "BUILD": asdict(BUILD),
        "DEBUG": asdict(DEBUG),
        "INDEX": asdict(INDEX),
    }
    target = Path(CONFIG_FILE)
    target.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_path = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=target.parent,
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as config_file:
            json.dump(config_data, config_file, indent=4)
            config_file.flush()
            os.fsync(config_file.fileno())
        os.replace(temporary_path, target)
    except Exception:
        Path(temporary_path).unlink(missing_ok=True)
        raise


def load_config():
    """Loads user configuration and migrates a legacy working-directory file once."""
    target = Path(CONFIG_FILE)
    if not target.exists() and LEGACY_CONFIG_FILE.exists() and LEGACY_CONFIG_FILE != target:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            import shutil
            shutil.copy2(LEGACY_CONFIG_FILE, target)
        except OSError as exc:
            logger.warning("Failed to migrate config: %s", exc)

    if not target.exists():
        return
    try:
        with target.open("r", encoding="utf-8") as f:
            data = json.load(f)
            objs = {
                "AUDIO": AUDIO,
                "SPECTROGRAM": SPECTROGRAM,
                "PEAKS": PEAKS,
                "FINGERPRINT": FINGERPRINT,
                "MATCH": MATCH,
                "LIVE": LIVE,
                "BUILD": BUILD,
                "DEBUG": DEBUG,
                "INDEX": INDEX,
            }
            snapshots = {name: asdict(obj) for name, obj in objs.items()}
            try:
                for obj_name, values in data.items():
                    obj = objs.get(obj_name)
                    if obj and isinstance(values, dict):
                        allowed_fields = obj.__dataclass_fields__
                        for field_name, value in values.items():
                            if field_name in allowed_fields:
                                setattr(obj, field_name, value)
                validate_config()
            except Exception:
                for obj_name, values in snapshots.items():
                    obj = objs[obj_name]
                    for field_name, value in values.items():
                        setattr(obj, field_name, value)
                raise
    except Exception as e:
        logger.warning("Failed to load config: %s", e)


AUDIO = AudioConfig()
SPECTROGRAM = SpectrogramConfig()
PEAKS = PeakDetectionConfig()
FINGERPRINT = FingerprintConfig()
MATCH = MatchConfig()
LIVE = LiveCaptureConfig()
BUILD = BuildConfig()
DEBUG = DebugConfig()
INDEX = IndexConfig()
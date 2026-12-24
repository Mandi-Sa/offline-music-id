from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Literal, Optional, Tuple

import numpy as np

from music_id.audio import AudioLoadError, compute_rms_db, preprocess_audio
from music_id.capture import (
    CaptureBackend,
    CaptureError,
    SourceMode,
    compute_spectrum_bands,
    get_default_backend,
)
from music_id.config import AUDIO, FINGERPRINT, LIVE, MATCH, validate_config
from music_id.index_db import FingerprintIndex
from music_id.matcher import MatchCandidate, MatchResult, format_match_output
from music_id.service import QueryError, ensure_index_exists, match_audio_samples

LiveStage = Literal["preparing", "waiting_audio", "listening", "matching", "fallback", "completed"]
LiveOutcomeStatus = Literal["high_match", "medium_match", "low_match", "no_match", "no_audio", "cancelled"]

_MATCH_SOURCE_LABELS = {
    "early_stop_strong": "高置信秒出",
    "early_stop_confirmed": "二次确认命中",
    "timeout_full": "全段匹配",
    "timeout_tail_window": "后半段滑窗复检",
    "timeout_mid_window": "中段滑窗复检",
    "timeout_fuzzy": "宽容邻域复检",
    "none": "未匹配",
}


@dataclass(frozen=True)
class LiveProgress:
    stage: LiveStage
    message: str
    elapsed_s: float
    target_s: float
    level_db: float
    probe_count: int
    leading_candidate: MatchCandidate | None = None
    spectrum_bands: Tuple[float, ...] = ()


@dataclass
class LiveMatchOutcome:
    status: LiveOutcomeStatus
    result: MatchResult | None
    match_source: str
    reason: str
    recorded_duration_s: float
    probe_count: int
    raw_audio: np.ndarray | None
    sample_rate: int
    device_name: str
    source: SourceMode
    corroborated: bool = False


def match_source_label(match_source: str) -> str:
    return _MATCH_SOURCE_LABELS.get(match_source, match_source)


def evaluate_early_stop(
    result: MatchResult,
    previous_high_song_id: int | None,
) -> Tuple[bool, str, int | None]:
    """Decide whether a progressive probe can stop recording early.

    Returns ``(should_stop, match_source, next_previous_high_song_id)``.
    """
    best = result.best
    if best is None or not best.confident or best.confidence != "high":
        return False, "", None

    strong_score = MATCH.min_confident_score * LIVE.early_stop_score_multiplier
    if best.score >= strong_score and best.best_offset_votes >= LIVE.early_stop_min_votes:
        return True, "early_stop_strong", best.song_id

    if previous_high_song_id == best.song_id:
        return True, "early_stop_confirmed", best.song_id
    return False, "", best.song_id


def _describe_medium_reason(result: MatchResult) -> str:
    candidates = result.top_candidates
    if (
        len(candidates) >= 2
        and candidates[0].confident
        and candidates[1].confident
        and candidates[0].best_offset_votes >= 10
        and candidates[1].best_offset_votes >= candidates[0].best_offset_votes * 0.85
    ):
        return "与次优候选票数接近，可能存在同曲不同版本"
    return "已达到可信匹配，但综合得分尚未达到高置信度阈值"


def _check_extend_corroboration(
    previous_outcome: LiveMatchOutcome | None,
    current_result: MatchResult | None,
) -> bool:
    if previous_outcome is None or previous_outcome.result is None or current_result is None:
        return False
    prev_best = previous_outcome.result.best
    curr_best = current_result.best
    if prev_best is None or curr_best is None:
        return False
    if not prev_best.confident or not curr_best.confident:
        return False
    return (
        prev_best.song_id == curr_best.song_id
        and curr_best.best_offset_seconds > prev_best.best_offset_seconds + 0.5
    )


def _result_confidence_tier(result: MatchResult | None) -> int:
    if result is None:
        return 0
    if result.best is not None and result.best.confident:
        return 3 if result.best.confidence == "high" else 2
    if result.top_candidates and result.top_candidates[0].score > 0:
        return 1
    return 0


def _result_rank_key(result: MatchResult | None, source_tag: str) -> Tuple[int, float, int, int]:
    tier = _result_confidence_tier(result)
    top = None
    if result is not None:
        top = result.best or (result.top_candidates[0] if result.top_candidates else None)
    score = float(top.score) if top is not None else 0.0
    votes = int(top.best_offset_votes) if top is not None else 0
    prefer_full = 1 if source_tag == "timeout_full" else 0
    return (tier, score, votes, prefer_full)


def _safe_match_slice(
    samples: np.ndarray,
    capture_sr: int,
    index: FingerprintIndex,
    *,
    neighbor_freq_bins: int | None = None,
    stop_event: Optional[threading.Event] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
) -> MatchResult | None:
    if samples.size == 0:
        return None
    if stop_event is not None and stop_event.is_set():
        return None
    try:
        processed, sr = preprocess_audio(samples, capture_sr, sample_rate=AUDIO.sample_rate, source_label="<live>")
    except AudioLoadError as exc:
        if log_callback:
            log_callback("DEBUG", f"跳过无效实时音频片段: {exc}")
        return None
    try:
        return match_audio_samples(
            processed,
            sr,
            index,
            neighbor_freq_bins=neighbor_freq_bins,
            stop_event=stop_event,
            validate_duration=True,
            allow_empty_fingerprints=True,
        )
    except QueryError as exc:
        if stop_event is not None and stop_event.is_set():
            return None
        if log_callback:
            log_callback("DEBUG", f"跳过实时匹配片段: {exc}")
        return None


def _run_timeout_fallback(
    captured: np.ndarray,
    capture_sr: int,
    index: FingerprintIndex,
    full_result: MatchResult | None,
    stop_event: Optional[threading.Event] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
) -> Tuple[str, MatchResult | None]:
    best_source = "timeout_full"
    best_result = full_result
    best_slice = captured
    best_key = _result_rank_key(best_result, best_source)

    duration_s = captured.size / float(capture_sr) if capture_sr > 0 else 0.0
    window_s = max(LIVE.fallback_window_s, MATCH.min_query_duration_s)
    window_samples = int(round(window_s * capture_sr))

    slices: List[Tuple[str, np.ndarray]] = []
    if duration_s > window_s + 1.5 and window_samples < captured.size:
        slices.append(("timeout_tail_window", captured[-window_samples:]))
    if duration_s >= window_s * 1.5 and window_samples < captured.size:
        mid_start = max(0, (captured.size - window_samples) // 2)
        slices.append(("timeout_mid_window", captured[mid_start : mid_start + window_samples]))

    for tag, seg in slices:
        if stop_event is not None and stop_event.is_set():
            return best_source, best_result
        if log_callback:
            log_callback("DEBUG", f"超时二次抢救：尝试 {match_source_label(tag)}")
        candidate = _safe_match_slice(
            seg,
            capture_sr,
            index,
            stop_event=stop_event,
            log_callback=log_callback,
        )
        if candidate is None:
            continue
        key = _result_rank_key(candidate, tag)
        if key > best_key:
            best_source, best_result, best_slice, best_key = tag, candidate, seg, key

    if _result_confidence_tier(best_result) < 3:
        fuzzy_bins = max(FINGERPRINT.query_neighbor_freq_bins + 1, LIVE.fallback_neighbor_freq_bins)
        if fuzzy_bins > FINGERPRINT.query_neighbor_freq_bins:
            targets: List[np.ndarray] = [captured]
            if best_slice is not captured and best_slice.size > 0:
                targets.append(best_slice)
            for seg in targets:
                if stop_event is not None and stop_event.is_set():
                    return best_source, best_result
                if log_callback:
                    log_callback("DEBUG", f"超时二次抢救：宽容邻域复检 (neighbor_freq_bins={fuzzy_bins})")
                candidate = _safe_match_slice(
                    seg,
                    capture_sr,
                    index,
                    neighbor_freq_bins=fuzzy_bins,
                    stop_event=stop_event,
                    log_callback=log_callback,
                )
                if candidate is None:
                    continue
                key = _result_rank_key(candidate, "timeout_fuzzy")
                if key > best_key:
                    best_source, best_result, best_key = "timeout_fuzzy", candidate, key

    return best_source, best_result


def _sleep_or_stop(stop_event: Optional[threading.Event], seconds: float) -> bool:
    if seconds <= 0.0:
        return bool(stop_event is not None and stop_event.is_set())
    if stop_event is not None:
        return stop_event.wait(seconds)
    time.sleep(seconds)
    return False


def _emit(progress_callback: Optional[Callable[[LiveProgress], None]], progress: LiveProgress) -> None:
    if progress_callback is not None:
        progress_callback(progress)


def _session_spectrum(session, num_bands: int = 40, *, auto_gain: bool = False) -> Tuple[float, ...]:
    if not hasattr(session, "recent_samples"):
        return ()
    try:
        samples = session.recent_samples(2048)
        return compute_spectrum_bands(
            samples,
            int(session.sample_rate),
            num_bands=num_bands,
            auto_gain=auto_gain,
        )
    except Exception:
        return ()


def _cancelled_outcome(
    *,
    recorded_duration_s: float,
    probe_count: int,
    sample_rate: int,
    device_name: str,
    source: SourceMode,
) -> LiveMatchOutcome:
    return LiveMatchOutcome(
        status="cancelled",
        result=None,
        match_source="none",
        reason="实时识曲已停止",
        recorded_duration_s=recorded_duration_s,
        probe_count=probe_count,
        raw_audio=None,
        sample_rate=sample_rate,
        device_name=device_name,
        source=source,
    )


def _leading_candidate(result: MatchResult | None) -> MatchCandidate | None:
    if result is None:
        return None
    if result.best is not None:
        return result.best
    return result.top_candidates[0] if result.top_candidates else None


def live_query_library(
    library_dir: Path,
    *,
    source: SourceMode = "loopback",
    device: int | str | None = None,
    auto_build: bool = True,
    thread_count: int | None = None,
    max_listen_s: float | None = None,
    previous_outcome: LiveMatchOutcome | None = None,
    backend: CaptureBackend | None = None,
    progress_callback: Optional[Callable[[LiveProgress], None]] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    poll_interval_s: float = 0.05,
    clock: Callable[[], float] = time.monotonic,
) -> LiveMatchOutcome:
    """Capture live playback or microphone audio and progressively match against the local index."""
    validate_config()
    if source not in ("loopback", "mic"):
        raise ValueError(f"Unsupported capture source: {source}")

    target_s = (
        float(max_listen_s)
        if max_listen_s is not None
        else (LIVE.extend_listen_s if previous_outcome is not None else LIVE.max_listen_s)
    )
    if target_s <= 0.0:
        raise ValueError(f"max_listen_s must be positive, got {target_s}")

    if stop_event is not None and stop_event.is_set():
        return _cancelled_outcome(
            recorded_duration_s=0.0,
            probe_count=0,
            sample_rate=AUDIO.sample_rate,
            device_name="",
            source=source,
        )

    _emit(
        progress_callback,
        LiveProgress(
            stage="preparing",
            message="正在检查曲库索引...",
            elapsed_s=0.0,
            target_s=target_s,
            level_db=-100.0,
            probe_count=0,
        ),
    )
    db_path = ensure_index_exists(
        library_dir,
        auto_build=auto_build,
        thread_count=thread_count,
        progress_callback=(
            lambda msg: _emit(
                progress_callback,
                LiveProgress(
                    stage="preparing",
                    message=msg,
                    elapsed_s=0.0,
                    target_s=target_s,
                    level_db=-100.0,
                    probe_count=0,
                ),
            )
        )
        if progress_callback
        else None,
        log_callback=log_callback,
        stop_event=stop_event,
    )

    if stop_event is not None and stop_event.is_set():
        return _cancelled_outcome(
            recorded_duration_s=0.0,
            probe_count=0,
            sample_rate=AUDIO.sample_rate,
            device_name="",
            source=source,
        )

    index = FingerprintIndex(db_path, mode="query")
    capture_backend = backend if backend is not None else get_default_backend()
    session = None
    probe_count = 0
    active_start_sample = 0
    device_name = ""
    capture_sr = AUDIO.sample_rate

    try:
        session = capture_backend.open_session(source=source, device=device)
        device_name = session.device.name
        capture_sr = session.sample_rate
        if log_callback:
            source_label = "系统内录" if source == "loopback" else "麦克风"
            log_callback("INFO", f"开始采集 ({source_label}): {device_name} ({capture_sr} Hz)")
        session.start()

        # Phase 1: For loopback, wait for audible playback before consuming the recognition timeout.
        if source == "loopback":
            wait_start = float(clock())
            while True:
                if stop_event is not None and stop_event.is_set():
                    session.stop()
                    return _cancelled_outcome(
                        recorded_duration_s=0.0,
                        probe_count=0,
                        sample_rate=capture_sr,
                        device_name=device_name,
                        source=source,
                    )
                err = session.stream_error()
                if err is not None:
                    raise CaptureError(f"Audio capture stream error: {err}") from err

                level_db = session.current_level_db()
                has_audio = (
                    level_db >= LIVE.silence_threshold_db
                    or session.active_audio_seconds(LIVE.silence_threshold_db) > 0.0
                )
                if has_audio:
                    lead_in = int(round(0.25 * capture_sr))
                    active_start_sample = max(0, session.total_samples() - lead_in)
                    break

                waited_s = float(clock()) - wait_start
                if waited_s >= LIVE.wait_for_audio_timeout_s:
                    session.stop()
                    return LiveMatchOutcome(
                        status="no_audio",
                        result=None,
                        match_source="none",
                        reason="未检测到系统声音，请检查音量、播放状态或切换输出设备",
                        recorded_duration_s=0.0,
                        probe_count=0,
                        raw_audio=None,
                        sample_rate=capture_sr,
                        device_name=device_name,
                        source=source,
                    )
                _emit(
                    progress_callback,
                    LiveProgress(
                        stage="waiting_audio",
                        message=f"等待系统播放声音... ({waited_s:.1f}/{LIVE.wait_for_audio_timeout_s:.0f}s)",
                        elapsed_s=0.0,
                        target_s=target_s,
                        level_db=level_db,
                        probe_count=0,
                        spectrum_bands=_session_spectrum(session, auto_gain=(source == "loopback")),
                    ),
                )
                if _sleep_or_stop(stop_event, poll_interval_s):
                    session.stop()
                    return _cancelled_outcome(
                        recorded_duration_s=0.0,
                        probe_count=0,
                        sample_rate=capture_sr,
                        device_name=device_name,
                        source=source,
                    )

        # Phase 2: Progressive capture and snapshot matching.
        effective_min_listen = max(LIVE.min_listen_s, MATCH.min_query_duration_s)
        next_probe_s = min(effective_min_listen, target_s)
        listen_start = float(clock())
        previous_high_song_id: int | None = None
        last_result: MatchResult | None = None
        last_matched_len = 0

        while True:
            if stop_event is not None and stop_event.is_set():
                break
            err = session.stream_error()
            if err is not None:
                raise CaptureError(f"Audio capture stream error: {err}") from err

            recorded_s = session.duration_seconds(active_start_sample)
            listen_elapsed = float(clock()) - listen_start
            level_db = session.current_level_db()

            if recorded_s >= next_probe_s and recorded_s >= MATCH.min_query_duration_s:
                captured_snapshot = session.snapshot(active_start_sample)
                if captured_snapshot.size > last_matched_len:
                    _emit(
                        progress_callback,
                        LiveProgress(
                            stage="matching",
                            message=f"正在匹配 ({recorded_s:.1f}s)...",
                            elapsed_s=recorded_s,
                            target_s=target_s,
                            level_db=level_db,
                            probe_count=probe_count + 1,
                            leading_candidate=_leading_candidate(last_result),
                            spectrum_bands=_session_spectrum(session, auto_gain=(source == "loopback")),
                        ),
                    )
                    probe_count += 1
                    last_matched_len = int(captured_snapshot.size)
                    candidate_result = _safe_match_slice(
                        captured_snapshot,
                        capture_sr,
                        index,
                        stop_event=stop_event,
                        log_callback=log_callback,
                    )
                    if stop_event is not None and stop_event.is_set():
                        break
                    if candidate_result is not None:
                        last_result = candidate_result
                        should_stop, stop_source, previous_high_song_id = evaluate_early_stop(
                            candidate_result,
                            previous_high_song_id,
                        )
                        if should_stop:
                            session.stop()
                            corroborated = _check_extend_corroboration(previous_outcome, candidate_result)
                            best = candidate_result.best
                            reason = f"已在 {recorded_s:.1f}s 内通过{match_source_label(stop_source)}锁定结果"
                            if corroborated:
                                reason += "（连续两段录音交叉确认）"
                            _emit(
                                progress_callback,
                                LiveProgress(
                                    stage="completed",
                                    message=reason,
                                    elapsed_s=recorded_s,
                                    target_s=target_s,
                                    level_db=level_db,
                                    probe_count=probe_count,
                                    leading_candidate=best,
                                ),
                            )
                            return LiveMatchOutcome(
                                status="high_match",
                                result=candidate_result,
                                match_source=stop_source,
                                reason=reason,
                                recorded_duration_s=recorded_s,
                                probe_count=probe_count,
                                raw_audio=captured_snapshot,
                                sample_rate=capture_sr,
                                device_name=device_name,
                                source=source,
                                corroborated=corroborated,
                            )
                    next_probe_s = recorded_s + LIVE.probe_interval_s

            if recorded_s >= target_s or listen_elapsed >= target_s:
                break

            _emit(
                progress_callback,
                LiveProgress(
                    stage="listening",
                    message=f"正在录制并监听 ({recorded_s:.1f}/{target_s:.0f}s)...",
                    elapsed_s=recorded_s,
                    target_s=target_s,
                    level_db=level_db,
                    probe_count=probe_count,
                    leading_candidate=_leading_candidate(last_result),
                    spectrum_bands=_session_spectrum(session, auto_gain=(source == "loopback")),
                ),
            )
            if _sleep_or_stop(stop_event, poll_interval_s):
                break

        # Phase 3: Stop capture before final full match and timeout rescue.
        session.stop()
        if stop_event is not None and stop_event.is_set():
            return _cancelled_outcome(
                recorded_duration_s=session.duration_seconds(active_start_sample),
                probe_count=probe_count,
                sample_rate=capture_sr,
                device_name=device_name,
                source=source,
            )
        err = session.stream_error()
        if err is not None:
            raise CaptureError(f"Audio capture stream error: {err}") from err

        captured = session.snapshot(active_start_sample)
        recorded_s = captured.size / float(capture_sr) if capture_sr > 0 else 0.0
        if captured.size == 0 or float(np.max(np.abs(captured))) < 1e-5:
            return LiveMatchOutcome(
                status="no_audio",
                result=None,
                match_source="none",
                reason="未检测到有效音频输入，请检查设备是否静音或已授权",
                recorded_duration_s=recorded_s,
                probe_count=probe_count,
                raw_audio=captured if captured.size > 0 else None,
                sample_rate=capture_sr,
                device_name=device_name,
                source=source,
            )

        if source == "loopback":
            overall_rms_db = compute_rms_db(captured, floor_db=-120.0)
            active_s = session.active_audio_seconds(
                LIVE.silence_threshold_db,
                start_time_s=active_start_sample / float(capture_sr),
            )
            if overall_rms_db < LIVE.silence_threshold_db - 6.0 and active_s < 0.5:
                return LiveMatchOutcome(
                    status="no_audio",
                    result=None,
                    match_source="none",
                    reason="录制音频音量过低或中断，请提高音量后重试",
                    recorded_duration_s=recorded_s,
                    probe_count=probe_count,
                    raw_audio=captured,
                    sample_rate=capture_sr,
                    device_name=device_name,
                    source=source,
                )

        if recorded_s < MATCH.min_query_duration_s:
            return LiveMatchOutcome(
                status="no_audio",
                result=None,
                match_source="none",
                reason=(
                    f"有效音频时长不足（{recorded_s:.1f}s < {MATCH.min_query_duration_s:.1f}s），"
                    "请确认播放未暂停后重试"
                ),
                recorded_duration_s=recorded_s,
                probe_count=probe_count,
                raw_audio=captured,
                sample_rate=capture_sr,
                device_name=device_name,
                source=source,
            )

        if captured.size > last_matched_len or last_result is None:
            probe_count += 1
            final_full = _safe_match_slice(
                captured,
                capture_sr,
                index,
                stop_event=stop_event,
                log_callback=log_callback,
            )
            if stop_event is not None and stop_event.is_set():
                return _cancelled_outcome(
                    recorded_duration_s=recorded_s,
                    probe_count=probe_count,
                    sample_rate=capture_sr,
                    device_name=device_name,
                    source=source,
                )
            if final_full is not None:
                last_result = final_full

        winning_source = "timeout_full"
        winning_result = last_result
        if _result_confidence_tier(winning_result) < 3:
            _emit(
                progress_callback,
                LiveProgress(
                    stage="fallback",
                    message="达到超时上限，正在执行滑窗与宽容复检...",
                    elapsed_s=recorded_s,
                    target_s=target_s,
                    level_db=-100.0,
                    probe_count=probe_count,
                    leading_candidate=_leading_candidate(winning_result),
                ),
            )
            winning_source, winning_result = _run_timeout_fallback(
                captured,
                capture_sr,
                index,
                winning_result,
                stop_event=stop_event,
                log_callback=log_callback,
            )
            if stop_event is not None and stop_event.is_set():
                return _cancelled_outcome(
                    recorded_duration_s=recorded_s,
                    probe_count=probe_count,
                    sample_rate=capture_sr,
                    device_name=device_name,
                    source=source,
                )

        corroborated = _check_extend_corroboration(previous_outcome, winning_result)
        tier = _result_confidence_tier(winning_result)
        if tier == 3:
            status: LiveOutcomeStatus = "high_match"
            reason = f"通过{match_source_label(winning_source)}获得高置信度匹配"
        elif tier == 2 and winning_result is not None:
            status = "medium_match"
            reason = _describe_medium_reason(winning_result)
        elif tier == 1:
            status = "low_match"
            reason = "已达到超时上限，仅找到低置信度候选（可能存在干扰或曲库未收录）"
        else:
            status = "no_match"
            reason = "已达到超时上限，本地曲库未找到匹配歌曲"

        if corroborated:
            reason += "（连续两段录音交叉确认）"

        _emit(
            progress_callback,
            LiveProgress(
                stage="completed",
                message=reason,
                elapsed_s=recorded_s,
                target_s=target_s,
                level_db=-100.0,
                probe_count=probe_count,
                leading_candidate=_leading_candidate(winning_result),
            ),
        )
        return LiveMatchOutcome(
            status=status,
            result=winning_result,
            match_source=winning_source if winning_result is not None else "none",
            reason=reason,
            recorded_duration_s=recorded_s,
            probe_count=probe_count,
            raw_audio=captured,
            sample_rate=capture_sr,
            device_name=device_name,
            source=source,
            corroborated=corroborated,
        )
    finally:
        if session is not None:
            session.stop()
        index.close()


def format_live_match_output(outcome: LiveMatchOutcome) -> str:
    source_label = "loopback" if outcome.source == "loopback" else "mic"
    lines = [
        "Live recognition:",
        f"  source: {source_label}",
        f"  device: {outcome.device_name or '<none>'}",
        f"  recorded: {outcome.recorded_duration_s:.2f}s",
        f"  probes: {outcome.probe_count}",
        f"  status: {outcome.status}",
        f"  match_source: {outcome.match_source}",
        f"  reason: {outcome.reason}",
    ]
    if outcome.corroborated:
        lines.append("  corroborated: yes")
    header = "\n".join(lines) + "\n"
    if outcome.result is None:
        return header
    return header + "\n" + format_match_output(outcome.result)

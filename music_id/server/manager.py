"""Thread-safe application state manager, task runner, and WebSocket event broadcaster."""

from __future__ import annotations

import asyncio
import datetime
import os
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import WebSocket
import numpy as np

from music_id.audio import save_wav
from music_id.capture import CaptureError, list_capture_devices
from music_id.config import (
    BUILD,
    FINGERPRINT,
    LIVE,
    MATCH,
    load_config,
    save_config,
    validate_config,
)
from music_id.live_query import (
    LiveMatchOutcome,
    LiveProgress,
    live_query_library,
    match_source_label,
)
from music_id.server.store import (
    VALID_ACCENTS,
    VALID_THEMES,
    DesktopStateStore,
    parse_track_metadata,
)
from music_id.service import (
    EmptyIndexError,
    build_library,
    get_library_info,
    list_indexed_songs,
    query_library,
    query_progress_fraction,
)
from music_id.task_lifecycle import TaskCoordinator

EXPOSED_SETTINGS: tuple[tuple[str, tuple[tuple[object, str], ...]], ...] = (
    (
        "查询",
        (
            (FINGERPRINT, "query_neighbor_freq_bins"),
            (MATCH, "min_query_duration_s"),
            (MATCH, "top_k"),
            (MATCH, "min_confident_score"),
            (MATCH, "min_confident_matched_hashes"),
            (MATCH, "min_confident_coverage_ratio"),
            (MATCH, "min_confident_offset_ratio"),
        ),
    ),
    (
        "实时识曲",
        (
            (LIVE, "min_listen_s"),
            (LIVE, "probe_interval_s"),
            (LIVE, "max_listen_s"),
            (LIVE, "extend_listen_s"),
            (LIVE, "wait_for_audio_timeout_s"),
            (LIVE, "silence_threshold_db"),
        ),
    ),
    (
        "构建",
        ((BUILD, "max_workers"),),
    ),
)

SETTING_META: dict[str, dict[str, Any]] = {
    "query_neighbor_freq_bins": {
        "label": "模糊探测邻域范围 (查询侧)",
        "hint": "容忍峰值跨 bin 抖动；噪音大时可适当调高（无需重建索引）",
        "min": 0,
        "max": 4,
        "step": 1,
        "type": "int",
    },
    "top_k": {
        "label": "返回结果数量",
        "hint": "每次查询返回的最佳候选歌曲数量",
        "min": 1,
        "max": 10,
        "step": 1,
        "type": "int",
    },
    "min_query_duration_s": {
        "label": "最短查询时长 (s)",
        "hint": "允许提交匹配的最小音频片段长度",
        "min": 1.0,
        "max": 15.0,
        "step": 0.5,
        "type": "float",
    },
    "min_confident_score": {
        "label": "最低置信得分",
        "hint": "综合加权分达到此阈值才视为可信匹配",
        "min": 4.0,
        "max": 40.0,
        "step": 1.0,
        "type": "float",
    },
    "min_confident_matched_hashes": {
        "label": "最低命中哈希数",
        "hint": "可信匹配所需的最低去重规范哈希命中数",
        "min": 5,
        "max": 60,
        "step": 1,
        "type": "int",
    },
    "min_confident_coverage_ratio": {
        "label": "最低覆盖率",
        "hint": "查询指纹在候选歌曲中的最低命中比例",
        "min": 0.02,
        "max": 0.40,
        "step": 0.01,
        "type": "float",
    },
    "min_confident_offset_ratio": {
        "label": "最低偏移集中度",
        "hint": "命中哈希集中在最佳时间偏移的比例下限",
        "min": 0.05,
        "max": 0.60,
        "step": 0.01,
        "type": "float",
    },
    "min_listen_s": {
        "label": "首次匹配时长 (s)",
        "hint": "实时识曲启动后首次尝试匹配前的最短采集时长",
        "min": 2.0,
        "max": 12.0,
        "step": 0.5,
        "type": "float",
    },
    "probe_interval_s": {
        "label": "渐进匹配间隔 (s)",
        "hint": "渐进匹配每一轮之间的时间间隔",
        "min": 0.5,
        "max": 6.0,
        "step": 0.5,
        "type": "float",
    },
    "max_listen_s": {
        "label": "单次录制超时 (s)",
        "hint": "单次实时录制自动结束并进入复检的上限时长",
        "min": 6.0,
        "max": 45.0,
        "step": 1.0,
        "type": "float",
    },
    "extend_listen_s": {
        "label": "续录追加时长 (s)",
        "hint": "点击「续录」时追加监听的时长",
        "min": 4.0,
        "max": 30.0,
        "step": 1.0,
        "type": "float",
    },
    "wait_for_audio_timeout_s": {
        "label": "等待发声超时 (s)",
        "hint": "系统内录等待扬声器发声的最大时长",
        "min": 3.0,
        "max": 30.0,
        "step": 1.0,
        "type": "float",
    },
    "silence_threshold_db": {
        "label": "静音门限 (dBFS)",
        "hint": "高于此 RMS 电平才判定为有效发声（系统内录支持低音量，默认 -85 dBFS）",
        "min": -95.0,
        "max": -20.0,
        "step": 1.0,
        "type": "float",
    },
    "max_workers": {
        "label": "并行处理进程数",
        "hint": "建库并行处理的子进程数量",
        "min": 1,
        "max": max(4, (os.cpu_count() or 4) * 2),
        "step": 1,
        "type": "int",
    },
}

PRESETS: dict[str, dict[str, Any]] = {
    "balanced": {
        "key": "balanced",
        "title": "均衡默认",
        "desc": "官方推荐参数，兼顾速度与识别率",
        "values": {
            "query_neighbor_freq_bins": 1,
            "top_k": 3,
            "min_query_duration_s": 3.0,
            "min_confident_score": 10.0,
            "min_confident_matched_hashes": 18,
            "min_confident_coverage_ratio": 0.08,
            "min_confident_offset_ratio": 0.18,
            "min_listen_s": 4.0,
            "probe_interval_s": 2.0,
            "max_listen_s": 15.0,
            "extend_listen_s": 10.0,
            "wait_for_audio_timeout_s": 10.0,
            "silence_threshold_db": -85.0,
        },
    },
    "noisy": {
        "key": "noisy",
        "title": "手机外放 / 嘈杂环境",
        "desc": "放宽频域探测并适当延长采集",
        "values": {
            "query_neighbor_freq_bins": 2,
            "min_confident_score": 9.0,
            "min_confident_matched_hashes": 14,
            "min_confident_coverage_ratio": 0.05,
            "min_confident_offset_ratio": 0.15,
            "min_listen_s": 5.0,
            "max_listen_s": 22.0,
            "extend_listen_s": 12.0,
            "silence_threshold_db": -85.0,
        },
    },
    "fast_loopback": {
        "key": "fast_loopback",
        "title": "电脑内录极速",
        "desc": "内录高保真音源更快触发秒出结果",
        "values": {
            "query_neighbor_freq_bins": 1,
            "min_confident_score": 11.0,
            "min_confident_matched_hashes": 18,
            "min_listen_s": 3.0,
            "probe_interval_s": 1.0,
            "max_listen_s": 12.0,
            "silence_threshold_db": -85.0,
        },
    },
}


def _serialize_candidate(cand: Any) -> dict[str, Any]:
    path_str = str(getattr(cand, "path", "") or "")
    info = parse_track_metadata(path_str)
    return {
        "song_id": int(getattr(cand, "song_id", 0) or 0),
        "path": path_str,
        "title": info.title,
        "artist_or_folder": info.artist_or_folder,
        "ext_badge": info.ext_badge,
        "size_str": info.size_str,
        "score": round(float(getattr(cand, "score", 0.0) or 0.0), 2),
        "matched_hashes": int(getattr(cand, "matched_hashes", 0) or 0),
        "raw_matched_hashes": int(getattr(cand, "raw_matched_hashes", 0) or 0),
        "coverage_ratio": float(getattr(cand, "coverage_ratio", 0.0) or 0.0),
        "offset_concentration": float(getattr(cand, "offset_concentration", 0.0) or 0.0),
        "best_offset_seconds": float(getattr(cand, "best_offset_seconds", 0.0) or 0.0),
        "best_offset_votes": int(getattr(cand, "best_offset_votes", 0) or 0),
        "confidence": str(getattr(cand, "confidence", "low") or "low"),
        "is_confident": bool(getattr(cand, "confident", getattr(cand, "is_confident", False))),
    }


def _serialize_match_result(result: Any) -> dict[str, Any] | None:
    if result is None:
        return None
    dbg = getattr(result, "debug", None)
    uniq = int(getattr(dbg, "query_unique_hash_count", 0) or 0) if dbg is not None else 0
    return {
        "best": _serialize_candidate(result.best) if getattr(result, "best", None) else None,
        "top_candidates": [_serialize_candidate(c) for c in (getattr(result, "top_candidates", None) or [])],
        "query_unique_hashes": uniq,
    }


def _serialize_live_outcome(outcome: LiveMatchOutcome | None) -> dict[str, Any] | None:
    if outcome is None:
        return None
    src_name = "电脑播放内录" if outcome.source == "loopback" else "麦克风"
    summary_text = (
        f"音源: {src_name} ({outcome.device_name or '默认'})  ·  "
        f"录制: {outcome.recorded_duration_s:.1f}s  ·  匹配轮次: {outcome.probe_count}"
    )
    return {
        "status": outcome.status,
        "match_source": outcome.match_source,
        "match_source_label": match_source_label(outcome.match_source),
        "reason": outcome.reason,
        "summary_text": summary_text,
        "recorded_duration_s": round(float(outcome.recorded_duration_s), 2),
        "probe_count": int(outcome.probe_count),
        "corroborated": bool(outcome.corroborated),
        "source": outcome.source,
        "device_name": outcome.device_name,
        "has_audio": outcome.raw_audio is not None and outcome.raw_audio.size > 0,
        "extend_listen_s": float(LIVE.extend_listen_s),
        "result": _serialize_match_result(outcome.result),
    }


class EventHub:
    """Asyncio WebSocket fan-out hub callable safely from worker threads."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._loop = loop

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        with self._lock:
            self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        with self._lock:
            self._clients.discard(ws)

    async def _send_all(self, message: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._clients)
        if not targets:
            return
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(message)
            except Exception:
                stale.append(ws)
        if stale:
            with self._lock:
                for ws in stale:
                    self._clients.discard(ws)

    def broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        msg = {"type": event_type, "payload": payload}
        with self._lock:
            loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
            if running is loop:
                loop.create_task(self._send_all(msg))
                return
        except RuntimeError:
            pass
        try:
            asyncio.run_coroutine_threadsafe(self._send_all(msg), loop)
        except Exception:
            pass


class AppStateManager:
    """Centralized desktop application backend driving FastAPI & WebView2."""

    def __init__(self, state_path: Path | None = None) -> None:
        load_config()
        self.store = DesktopStateStore(state_path)
        self.hub = EventHub()
        self.task_coordinator = TaskCoordinator()
        self._lock = threading.RLock()

        self.current_library_dir: Path | None = None
        self.library_info: dict[str, Any] | None = None
        self.is_library_ready: bool = False

        self.build_progress: float = 0.0
        self.build_status_message: str = "准备就绪"
        self.build_status_level: str = "neutral"
        self.build_meta_text: str = ""
        self.build_failure_details: list[dict[str, str]] = []
        self._build_started_at: float | None = None

        self.query_mode: str = "live"
        self.current_query_file: Path | None = None
        self.query_progress: float = 0.0
        self.query_status: str = "准备就绪"
        self.query_result_data: dict[str, Any] | None = None
        self.query_notice: dict[str, str] | None = None

        self.live_source: str = "loopback"
        self.live_devices: list[dict[str, Any]] = []
        self.live_device_error: str | None = None
        self.selected_live_device: int | None = None
        self.live_stage: str = "idle"
        self.live_message: str = "点击中心按钮开始实时识曲"
        self.live_elapsed_s: float = 0.0
        self.live_target_s: float = float(LIVE.max_listen_s)
        self.live_progress: float = 0.0
        self.live_level_db: float = -100.0
        self.live_spectrum_bands: list[float] = []
        self.live_leading_path: str | None = None
        self.live_leading_title: str = ""
        self.live_leading_score: float = 0.0
        self.live_leading_confident: bool = False
        self.live_outcome_obj: LiveMatchOutcome | None = None
        self.live_outcome_data: dict[str, Any] | None = None
        self._live_preview_wav: Path | None = None

        self._log_seq = 0
        self.logs: list[dict[str, Any]] = []

        # Restore last library if it still exists on disk.
        last_dir = self.store.data.last_library_dir
        if last_dir:
            candidate = Path(last_dir)
            if candidate.is_dir():
                self.current_library_dir = candidate
                self._inspect_sync_quiet(candidate)

        self.refresh_live_devices(broadcast=False)

    # ------------------------------------------------------------------
    # Logging & notifications
    # ------------------------------------------------------------------

    def log(self, level: str, message: str) -> None:
        with self._lock:
            self._log_seq += 1
            entry = {
                "id": self._log_seq,
                "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
                "level": level,
                "message": str(message),
            }
            self.logs.append(entry)
            del self.logs[:-500]
        self.hub.broadcast("log", entry)

    def clear_logs(self) -> None:
        with self._lock:
            self.logs.clear()
        self.hub.broadcast("logs_cleared", {})

    def emit_toast(self, message: str, level: str = "info") -> None:
        self.hub.broadcast("toast", {"message": message, "level": level})

    # ------------------------------------------------------------------
    # State snapshot
    # ------------------------------------------------------------------

    def get_settings_schema(self) -> dict[str, Any]:
        groups = []
        for group_name, fields in EXPOSED_SETTINGS:
            items = []
            for obj, field_name in fields:
                meta = SETTING_META[field_name]
                items.append(
                    {
                        "key": field_name,
                        "label": meta["label"],
                        "hint": meta["hint"],
                        "value": getattr(obj, field_name),
                        "min": meta["min"],
                        "max": meta["max"],
                        "step": meta["step"],
                        "type": meta["type"],
                    }
                )
            groups.append({"title": group_name, "items": items})
        return {
            "groups": groups,
            "presets": [
                {"key": spec["key"], "title": spec["title"], "desc": spec["desc"]}
                for spec in PRESETS.values()
            ],
        }

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            qf = None
            if self.current_query_file is not None:
                meta = parse_track_metadata(str(self.current_query_file))
                qf = asdict(meta)
            lib_info = dict(self.library_info) if self.library_info is not None else None
            if lib_info is not None:
                for k, v in list(lib_info.items()):
                    if isinstance(v, Path):
                        lib_info[k] = str(v)
            return {
                "preferences": {
                    "theme": self.store.data.theme,
                    "accent": self.store.data.accent,
                    "sidebar_collapsed": self.store.data.sidebar_collapsed,
                    "auto_query_on_drop": self.store.data.auto_query_on_drop,
                },
                "active_task": self.task_coordinator.active_kind(),
                "library": {
                    "dir": str(self.current_library_dir) if self.current_library_dir else None,
                    "name": self.current_library_dir.name if self.current_library_dir else None,
                    "recent": list(self.store.data.recent_libraries),
                    "info": lib_info,
                    "is_ready": self.is_library_ready,
                },
                "build": {
                    "progress": self.build_progress,
                    "message": self.build_status_message,
                    "level": self.build_status_level,
                    "meta_text": self.build_meta_text,
                    "failures": list(self.build_failure_details),
                },
                "recognize": {
                    "mode": self.query_mode,
                    "query_file": qf,
                    "query_progress": self.query_progress,
                    "query_status": self.query_status,
                    "query_result": self.query_result_data,
                    "query_notice": self.query_notice,
                    "live": {
                        "source": self.live_source,
                        "devices": list(self.live_devices),
                        "selected_device": self.selected_live_device,
                        "device_error": self.live_device_error,
                        "stage": self.live_stage,
                        "message": self.live_message,
                        "elapsed_s": self.live_elapsed_s,
                        "target_s": self.live_target_s,
                        "progress": self.live_progress,
                        "level_db": self.live_level_db,
                        "spectrum_bands": list(self.live_spectrum_bands),
                        "leading_path": self.live_leading_path,
                        "leading_title": self.live_leading_title,
                        "leading_score": self.live_leading_score,
                        "leading_confident": self.live_leading_confident,
                        "outcome": self.live_outcome_data,
                    },
                },
                "recent_matches": [asdict(m) for m in self.store.data.recent_matches],
                "logs": list(self.logs),
                "settings": self.get_settings_schema(),
            }

    def broadcast_state(self) -> None:
        self.hub.broadcast("state", self.get_snapshot())

    # ------------------------------------------------------------------
    # Preferences & Settings
    # ------------------------------------------------------------------

    def update_preferences(
        self,
        *,
        theme: str | None = None,
        accent: str | None = None,
        sidebar_collapsed: bool | None = None,
        auto_query_on_drop: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if theme is not None and theme in VALID_THEMES:
                self.store.data.theme = theme
            if accent is not None and accent in VALID_ACCENTS:
                self.store.data.accent = accent
            if sidebar_collapsed is not None:
                self.store.data.sidebar_collapsed = bool(sidebar_collapsed)
            if auto_query_on_drop is not None:
                self.store.data.auto_query_on_drop = bool(auto_query_on_drop)
            self.store.save()
        self.broadcast_state()
        return self.get_snapshot()["preferences"]

    def _find_setting_target(self, key: str) -> tuple[object, str] | None:
        for _group, fields in EXPOSED_SETTINGS:
            for obj, field_name in fields:
                if field_name == key:
                    return obj, field_name
        return None

    def update_setting(self, key: str, raw_value: Any) -> dict[str, Any]:
        target = self._find_setting_target(key)
        if target is None:
            raise ValueError(f"未知配置项: {key}")
        obj, field_name = target
        old_val = getattr(obj, field_name)
        meta = SETTING_META[field_name]
        try:
            if meta["type"] == "int":
                parsed: Any = int(round(float(raw_value)))
            else:
                parsed = float(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"数值格式无效: {raw_value}") from exc

        if parsed == old_val:
            return self.get_settings_schema()

        setattr(obj, field_name, parsed)
        try:
            validate_config()
            save_config()
        except Exception as exc:
            setattr(obj, field_name, old_val)
            raise ValueError(str(exc)) from exc

        self.log("INFO", f"已保存配置 {meta['label']} = {parsed}")
        self.broadcast_state()
        return self.get_settings_schema()

    def apply_preset(self, preset_key: str) -> dict[str, Any]:
        preset = PRESETS.get(preset_key)
        if preset is None:
            raise ValueError(f"未知预设: {preset_key}")
        values = preset["values"]
        snapshots: list[tuple[object, str, Any]] = []
        for field_name, new_val in values.items():
            target = self._find_setting_target(field_name)
            if target is None:
                continue
            obj, name = target
            snapshots.append((obj, name, getattr(obj, name)))
            setattr(obj, name, new_val)
        try:
            validate_config()
            save_config()
        except Exception as exc:
            for obj, name, prev in snapshots:
                setattr(obj, name, prev)
            raise ValueError(str(exc)) from exc

        self.log("INFO", f"已应用调优预设：{preset['title']}")
        self.emit_toast(f"已切换为「{preset['title']}」预设", "success")
        self.broadcast_state()
        return self.get_settings_schema()

    # ------------------------------------------------------------------
    # Library inspection, songs browser, and building
    # ------------------------------------------------------------------

    def _inspect_sync_quiet(self, directory: Path) -> None:
        try:
            info = get_library_info(directory)
            self.library_info = info
            self.is_library_ready = bool(
                info.get("index_exists") and info.get("song_count", 0) > 0 and not info.get("empty_library")
            )
        except Exception:
            self.library_info = None
            self.is_library_ready = False

    def select_library(self, folder_path: str) -> dict[str, Any]:
        directory = Path(folder_path)
        if not directory.is_dir():
            raise ValueError(f"曲库目录不存在: {folder_path}")
        if self.task_coordinator.active_kind() is not None:
            raise RuntimeError("当前有任务正在执行，请先停止后再切换曲库")
        with self._lock:
            self.current_library_dir = directory
            self.library_info = None
            self.is_library_ready = False
            self.build_progress = 0.0
            self.build_status_message = "正在检查曲库状态..."
            self.build_status_level = "primary"
            self.build_meta_text = ""
            self.build_failure_details = []
            self.store.remember_library(directory)
        self.log("INFO", f"已选择曲库目录: {directory}")
        self.broadcast_state()
        self.begin_library_inspection()
        return self.get_snapshot()["library"]

    def begin_library_inspection(self) -> None:
        directory = self.current_library_dir
        if directory is None:
            return
        task = self.task_coordinator.try_start("inspect")
        if task is None:
            return
        self.broadcast_state()

        def worker() -> None:
            try:
                info = get_library_info(directory)
                with self._lock:
                    if self.current_library_dir == directory:
                        self.library_info = info
                        self.is_library_ready = bool(
                            info.get("index_exists") and info.get("song_count", 0) > 0 and not info.get("empty_library")
                        )
                        if self.build_status_message == "正在检查曲库状态...":
                            self.build_status_message = "准备就绪"
                            self.build_status_level = "neutral"
            except Exception as exc:
                self.log("ERROR", f"检查曲库失败: {exc}")
                self.emit_toast(f"检查曲库失败: {exc}", "danger")
            finally:
                self.task_coordinator.finish(task)
                self.broadcast_state()

        threading.Thread(target=worker, daemon=True).start()

    def list_songs(self, *, search: str = "", sort_by: str = "path", limit: int = 120, offset: int = 0) -> dict[str, Any]:
        directory = self.current_library_dir
        if directory is None:
            return {"rows": [], "total": 0}
        try:
            rows, total = list_indexed_songs(directory, search=search, sort_by=sort_by, limit=limit, offset=offset)
            enriched = []
            for item in rows:
                path_str = str(item["path"])
                meta = parse_track_metadata(path_str, include_disk_size=False)
                enriched.append(
                    {
                        "path": path_str,
                        "title": meta.title,
                        "artist_or_folder": meta.artist_or_folder,
                        "ext_badge": meta.ext_badge,
                        "duration": float(item.get("duration") or 0.0),
                        "fingerprint_count": int(item.get("fingerprint_count") or 0),
                        "file_size": item.get("file_size"),
                    }
                )
            return {"rows": enriched, "total": int(total)}
        except Exception as exc:
            self.log("WARN", f"读取已索引曲目列表失败: {exc}")
            return {"rows": [], "total": 0}

    def start_build(self, *, force_rebuild: bool = False) -> None:
        directory = self.current_library_dir
        if directory is None:
            raise ValueError("请先选择一个曲库目录")
        task = self.task_coordinator.try_start("build")
        if task is None:
            raise RuntimeError("已有任务正在执行中")

        with self._lock:
            self.build_progress = 0.0
            self.build_status_message = "正在扫描音频文件..."
            self.build_status_level = "primary"
            self.build_meta_text = ""
            self.build_failure_details = []
            self._build_started_at = time.monotonic()

        self.log("INFO", f"开始构建索引 (force_rebuild={force_rebuild}): {directory}")
        self.broadcast_state()

        def on_progress(current: int, total: int, msg: str) -> None:
            if not self.task_coordinator.is_active(task):
                return
            if msg == "构建完成":
                frac = 1.0
                meta = ""
            elif "写入并优化" in msg:
                frac = 0.95
                meta = "写入与索引优化阶段…"
            else:
                frac = (current / total * 0.9) if total > 0 else 0.0
                elapsed = max(0.01, time.monotonic() - (self._build_started_at or time.monotonic()))
                if current > 0 and total > 0:
                    rate = current / elapsed
                    eta_s = max(0.0, (total - current) / max(rate, 1e-4))
                    mins, secs = divmod(int(round(eta_s)), 60)
                    meta = f"{current}/{total} · {rate:.1f} 首/s · 剩余 {mins:02d}:{secs:02d}"
                else:
                    meta = ""
            with self._lock:
                self.build_progress = frac
                self.build_status_message = msg
                self.build_status_level = "primary"
                self.build_meta_text = meta
            self.hub.broadcast(
                "build_progress",
                {"progress": frac, "message": msg, "level": "primary", "meta_text": meta},
            )

        def worker() -> None:
            try:
                summary = build_library(
                    library_dir=directory,
                    rebuild=bool(force_rebuild),
                    progress_callback=on_progress,
                    log_callback=self.log,
                    stop_event=task.cancel_event,
                )
                failures = [
                    {"file": str(item.get("file", "")), "error": str(item.get("error", ""))}
                    for item in (summary.get("failed_files") or [])
                ]
                if task.cancel_event.is_set():
                    msg, lvl = "索引构建已停止", "warning"
                elif failures:
                    msg = (
                        f"部分完成: 处理 {summary.get('processed_files', 0)} 首，"
                        f"跳过 {summary.get('skipped_files', 0)} 首，失败 {len(failures)} 首"
                    )
                    lvl = "warning"
                else:
                    msg = (
                        f"构建完成! 索引了 {summary.get('song_count', 0)} 首歌曲；"
                        f"处理 {summary.get('processed_files', 0)} 首，跳过 {summary.get('skipped_files', 0)} 首"
                    )
                    lvl = "success"
                with self._lock:
                    self.build_progress = 1.0 if not task.cancel_event.is_set() else self.build_progress
                    self.build_status_message = msg
                    self.build_status_level = lvl
                    self.build_failure_details = failures
                    self.build_meta_text = ""
                self.log("INFO" if lvl != "warning" else "WARN", msg)
                self.emit_toast(msg, lvl)
            except Exception as exc:
                msg = "索引构建已停止" if task.cancel_event.is_set() else f"索引构建失败: {exc}"
                lvl = "warning" if task.cancel_event.is_set() else "danger"
                with self._lock:
                    self.build_status_message = msg
                    self.build_status_level = lvl
                    self.build_meta_text = ""
                self.log("WARN" if lvl == "warning" else "ERROR", msg)
                self.emit_toast(msg, lvl)
            finally:
                if self.task_coordinator.finish(task):
                    if self.current_library_dir is not None:
                        self._inspect_sync_quiet(self.current_library_dir)
                    self.broadcast_state()

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # Recognition (File + Live)
    # ------------------------------------------------------------------

    def set_query_mode(self, mode: str) -> None:
        if mode not in ("file", "live"):
            return
        if self.task_coordinator.active_kind() is not None:
            return
        with self._lock:
            self.query_mode = mode
        if mode == "live" and not self.live_devices and self.live_device_error is None:
            self.refresh_live_devices(broadcast=False)
        self.broadcast_state()

    def select_query_file(self, path_str: str, *, switch_mode: bool = True) -> dict[str, Any]:
        p = Path(path_str)
        with self._lock:
            self.current_query_file = p
            self.query_notice = None
            if switch_mode:
                self.query_mode = "file"
        self.log("INFO", f"已选择识曲文件: {p}")
        self.broadcast_state()
        return asdict(parse_track_metadata(str(p)))

    def start_file_query(self, file_path: str | None = None) -> None:
        if file_path:
            self.select_query_file(file_path, switch_mode=True)
        directory = self.current_library_dir
        query_file = self.current_query_file
        if directory is None or not self.is_library_ready:
            raise ValueError("请先在「曲库管理」中构建就绪的曲库索引")
        if query_file is None:
            raise ValueError("请先选择一个音频或视频文件")
        if not query_file.is_file():
            msg = f"所选文件已经不存在: {query_file.name}"
            with self._lock:
                self.query_notice = {"title": msg, "level": "warning"}
                self.query_result_data = None
            self.broadcast_state()
            raise ValueError(msg)

        task = self.task_coordinator.try_start("query")
        if task is None:
            raise RuntimeError("已有任务正在执行中")

        with self._lock:
            self.query_mode = "file"
            self.query_progress = 0.05
            self.query_status = "正在检查曲库索引..."
            self.query_notice = None
        self.log("INFO", f"开始文件识曲: {query_file.name}")
        self.broadcast_state()

        index_updated = [False]

        def on_progress(msg: str) -> None:
            if not self.task_coordinator.is_active(task):
                return
            if any(token in msg for token in ("更新曲库索引", "构建曲库指纹", "更新曲库指纹")):
                index_updated[0] = True
            frac = query_progress_fraction(msg, index_updated=index_updated[0])
            with self._lock:
                if frac is not None:
                    self.query_progress = max(self.query_progress, frac)
                cur_frac = self.query_progress
                self.query_status = f"{msg}  {round(cur_frac * 100)}%"
                cur_status = self.query_status
            self.hub.broadcast("query_progress", {"progress": cur_frac, "status": cur_status})

        def worker() -> None:
            try:
                result = query_library(
                    library_dir=directory,
                    query_file=query_file,
                    progress_callback=on_progress,
                    log_callback=self.log,
                    stop_event=task.cancel_event,
                )
                serialized = _serialize_match_result(result)
                with self._lock:
                    self.query_result_data = serialized
                    self.query_notice = None
                    self.query_progress = 1.0
                    self.query_status = "识别完成"
                    if result.best is not None:
                        self.store.record_match(
                            path=result.best.path,
                            score=result.best.score,
                            confidence=result.best.confidence,
                            offset_seconds=float(getattr(result.best, "best_offset_seconds", 0.0) or 0.0),
                            mode="file",
                        )
                if result.best is not None:
                    self.log("INFO", f"文件识别命中: {Path(result.best.path).name} (score={result.best.score:.2f})")
                else:
                    self.log("WARN", "文件识别未找到可信匹配")
            except EmptyIndexError:
                with self._lock:
                    self.query_result_data = None
                    self.query_notice = {"title": "索引库为空，请先在「曲库管理」构建索引", "level": "warning"}
            except Exception as exc:
                msg = "任务已停止" if task.cancel_event.is_set() else f"识别失败: {exc}"
                lvl = "warning" if task.cancel_event.is_set() else "danger"
                with self._lock:
                    self.query_notice = {"title": msg, "level": lvl}
                self.log("WARN" if lvl == "warning" else "ERROR", msg)
            finally:
                if self.task_coordinator.finish(task):
                    if index_updated[0] and self.current_library_dir == directory:
                        self._inspect_sync_quiet(directory)
                    self.broadcast_state()

        threading.Thread(target=worker, daemon=True).start()

    def refresh_live_devices(self, *, broadcast: bool = True) -> list[dict[str, Any]]:
        try:
            devices = list_capture_devices()
            serialized = [
                {
                    "index": int(d.index),
                    "name": str(d.name),
                    "source": str(d.source),
                    "sample_rate": int(d.sample_rate),
                    "channels": int(d.channels),
                    "is_default": bool(d.is_default),
                }
                for d in devices
            ]
            with self._lock:
                self.live_devices = serialized
                self.live_device_error = None
                if self.selected_live_device is not None:
                    valid_ids = {d["index"] for d in serialized if d["source"] == self.live_source}
                    if self.selected_live_device not in valid_ids:
                        self.selected_live_device = None
        except CaptureError as exc:
            with self._lock:
                self.live_devices = []
                self.live_device_error = str(exc)
        except Exception as exc:
            with self._lock:
                self.live_devices = []
                self.live_device_error = str(exc)
        if broadcast:
            self.broadcast_state()
        return list(self.live_devices)

    def set_live_source(self, source: str) -> None:
        if source not in ("loopback", "mic"):
            return
        if self.task_coordinator.active_kind() is not None:
            return
        with self._lock:
            self.live_source = source
            self.selected_live_device = None
        self.broadcast_state()

    def set_live_device(self, device_index: int | None) -> None:
        if self.task_coordinator.active_kind() is not None:
            return
        with self._lock:
            self.selected_live_device = device_index
        self.broadcast_state()

    def start_live_query(self, *, extend: bool = False) -> None:
        directory = self.current_library_dir
        if directory is None or not self.is_library_ready:
            raise ValueError("请先在「曲库管理」中构建就绪的曲库索引")
        if self.live_device_error:
            raise ValueError(f"音频设备不可用: {self.live_device_error}")

        prior = self.live_outcome_obj if extend else None
        task = self.task_coordinator.try_start("live_query")
        if task is None:
            raise RuntimeError("已有任务正在执行中")

        source = self.live_source
        device_idx = self.selected_live_device
        with self._lock:
            self.query_mode = "live"
            self.query_notice = None
            self.live_stage = "preparing"
            self.live_message = "正在打开音频采集流..."
            self.live_elapsed_s = 0.0
            self.live_target_s = float(LIVE.extend_listen_s if extend else LIVE.max_listen_s)
            self.live_progress = 0.0
            self.live_level_db = -100.0
            self.live_spectrum_bands = []
            self.live_leading_path = None
            self.live_leading_title = ""
            self.live_leading_score = 0.0
            self.live_leading_confident = False

        self.log("INFO", f"开始实时识曲 (source={source}, extend={extend})")
        self.broadcast_state()

        def on_progress(prog: LiveProgress) -> None:
            if not self.task_coordinator.is_active(task):
                return
            lead = prog.leading_candidate
            leading_path = lead.path if lead is not None else None
            leading_title = parse_track_metadata(leading_path, include_disk_size=False).title if leading_path else ""
            leading_score = float(lead.score) if lead is not None else 0.0
            leading_confident = bool(lead.confident) if lead is not None else False
            bands = [round(float(b), 4) for b in (getattr(prog, "spectrum_bands", ()) or ())]
            target = max(1.0, float(prog.target_s or LIVE.max_listen_s))
            if prog.stage == "preparing":
                progress_frac = max(self.live_progress, 0.05)
            elif prog.stage == "waiting_audio":
                progress_frac = max(self.live_progress, 0.08)
            elif prog.stage in ("listening", "matching"):
                progress_frac = max(self.live_progress, 0.1 + 0.8 * min(1.0, float(prog.elapsed_s) / target))
            elif prog.stage == "fallback":
                progress_frac = max(self.live_progress, 0.92)
            elif prog.stage == "completed":
                progress_frac = 1.0
            else:
                progress_frac = min(1.0, max(0.0, float(prog.elapsed_s) / target))
            with self._lock:
                self.live_stage = prog.stage
                self.live_message = prog.message
                self.live_elapsed_s = float(prog.elapsed_s)
                self.live_target_s = target
                self.live_progress = progress_frac
                self.live_level_db = float(prog.level_db)
                self.live_spectrum_bands = bands
                self.live_leading_path = leading_path
                self.live_leading_title = leading_title
                self.live_leading_score = leading_score
                self.live_leading_confident = leading_confident
            self.hub.broadcast(
                "live_progress",
                {
                    "stage": prog.stage,
                    "message": prog.message,
                    "elapsed_s": round(float(prog.elapsed_s), 2),
                    "target_s": round(target, 2),
                    "progress": round(progress_frac, 4),
                    "level_db": round(float(prog.level_db), 1),
                    "spectrum_bands": bands,
                    "leading_path": leading_path,
                    "leading_title": leading_title,
                    "leading_score": round(leading_score, 1),
                    "leading_confident": leading_confident,
                },
            )

        def worker() -> None:
            try:
                outcome = live_query_library(
                    library_dir=directory,
                    source=source,
                    device=device_idx,
                    previous_outcome=prior,
                    progress_callback=on_progress,
                    log_callback=self.log,
                    stop_event=task.cancel_event,
                )
                serialized = _serialize_live_outcome(outcome)
                with self._lock:
                    self._cleanup_live_preview_wav_locked()
                    if task.cancel_event.is_set() or outcome.status == "cancelled":
                        self.live_outcome_obj = None
                        self.live_outcome_data = None
                        self.live_stage = "idle"
                        self.live_message = "实时识曲已停止"
                        self.live_spectrum_bands = []
                        self.query_notice = {"title": "实时识曲已停止", "level": "warning"}
                    else:
                        self.live_outcome_obj = outcome
                        self.live_outcome_data = serialized
                        self.live_stage = "completed" if outcome.status in ("high_match", "medium_match") else "idle"
                        self.live_message = outcome.reason or "点击中心按钮开始实时识曲"
                        self.live_spectrum_bands = []
                        if outcome.status in ("high_match", "medium_match") and outcome.result and outcome.result.best:
                            top = outcome.result.best
                            self.store.record_match(
                                path=top.path,
                                score=top.score,
                                confidence=top.confidence,
                                offset_seconds=float(getattr(top, "best_offset_seconds", 0.0) or 0.0),
                                mode="live",
                            )
                self.log("INFO", f"实时识曲结束: status={outcome.status}, {outcome.reason}")
            except Exception as exc:
                msg = "实时识曲已停止" if task.cancel_event.is_set() else f"实时识曲失败: {exc}"
                lvl = "warning" if task.cancel_event.is_set() else "danger"
                with self._lock:
                    self.live_stage = "idle"
                    self.live_message = msg
                    self.live_spectrum_bands = []
                    if not task.cancel_event.is_set():
                        self.query_notice = {"title": msg, "level": lvl}
                self.log("WARN" if lvl == "warning" else "ERROR", msg)
                self.emit_toast(msg, lvl)
            finally:
                if self.task_coordinator.finish(task):
                    self.broadcast_state()

        threading.Thread(target=worker, daemon=True).start()

    def stop_active_task(self) -> None:
        task = self.task_coordinator.cancel_active()
        if task is None:
            return
        self.log("WARN", f"已请求停止任务 ({task.kind})")
        self.broadcast_state()

    # ------------------------------------------------------------------
    # Live recording preview WAV & export
    # ------------------------------------------------------------------

    def _cleanup_live_preview_wav_locked(self) -> None:
        preview = self._live_preview_wav
        self._live_preview_wav = None
        if preview is not None:
            try:
                preview.unlink(missing_ok=True)
            except OSError:
                pass

    def ensure_live_preview_wav(self) -> Path:
        with self._lock:
            outcome = self.live_outcome_obj
            if outcome is None or outcome.raw_audio is None or outcome.raw_audio.size == 0:
                raise ValueError("没有可试听的录音")
            if self._live_preview_wav is not None and self._live_preview_wav.is_file():
                return self._live_preview_wav
            fd, raw_path = tempfile.mkstemp(prefix="music-id-live-", suffix=".wav")
            os.close(fd)
            preview = Path(raw_path)
            preview_audio = np.nan_to_num(
                np.asarray(outcome.raw_audio, dtype=np.float32),
                nan=0.0,
                posinf=1.0,
                neginf=-1.0,
            )
            if preview_audio.size > 0:
                peak = float(np.max(np.abs(preview_audio)))
                if 1e-5 < peak < 0.25:
                    preview_audio = preview_audio * min(400.0, 0.8 / peak)
            try:
                save_wav(preview, preview_audio, outcome.sample_rate)
            except Exception:
                preview.unlink(missing_ok=True)
                raise
            self._live_preview_wav = preview
            return preview

    def export_live_recording(self, target_path: str) -> Path:
        with self._lock:
            outcome = self.live_outcome_obj
            if outcome is None or outcome.raw_audio is None or outcome.raw_audio.size == 0:
                raise ValueError("没有可保存的录音")
            audio_arr = outcome.raw_audio
            sr = outcome.sample_rate
        saved = save_wav(Path(target_path), audio_arr, sr)
        self.log("INFO", f"已保存录音: {saved}")
        self.emit_toast(f"已保存录音: {saved.name}", "success")
        return saved

    def shutdown(self) -> None:
        self.task_coordinator.cancel_active()
        with self._lock:
            self._cleanup_live_preview_wav_locked()

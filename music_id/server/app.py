"""FastAPI application factory: REST API, WebSocket 60fps stream, Range media server, static UI."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from music_id.server.manager import AppStateManager
from music_id.server.store import QUERY_EXTENSIONS, extract_embedded_cover

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def _detect_os_dark() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(val) == 0
    except Exception:
        return False


def _render_boot_html(index_path: Path, state: AppStateManager) -> str:
    """Inject synchronous initial theme, accent, and state snapshot so Frame 0 has zero flash."""
    html = index_path.read_text(encoding="utf-8")
    snapshot = state.get_snapshot()
    sys_dark = _detect_os_dark()
    prefs = snapshot.get("preferences") or {}
    theme = prefs.get("theme", "system")
    accent = prefs.get("accent", "rose")
    is_dark = theme == "dark" or (theme == "system" and sys_dark)
    boot_json = json.dumps(
        {"snapshot": snapshot, "system_dark": sys_dark, "is_dark": is_dark},
        ensure_ascii=False,
    ).replace("</", "<\\/")
    boot_script = (
        f"<script>"
        f"window.__MUSIC_ID_BOOT__={boot_json};"
        f"(function(){{"
        f"var d=document.documentElement;"
        f"if(window.__MUSIC_ID_BOOT__.is_dark)d.classList.add('dark');"
        f"d.setAttribute('data-accent',{json.dumps(accent)});"
        f"}})();"
        f"</script>"
    )
    if "</head>" in html:
        return html.replace("</head>", f"  {boot_script}\n  </head>", 1)
    return boot_script + html


class PreferencesPatch(BaseModel):
    theme: str | None = None
    accent: str | None = None
    sidebar_collapsed: bool | None = None
    auto_query_on_drop: bool | None = None


class LibrarySelectBody(BaseModel):
    path: str


class BuildStartBody(BaseModel):
    force_rebuild: bool = False


class QueryModeBody(BaseModel):
    mode: str


class QueryFileBody(BaseModel):
    path: str
    auto_start: bool = False


class LiveSourceBody(BaseModel):
    source: str


class LiveDeviceBody(BaseModel):
    device_index: int | None = None


class LiveStartBody(BaseModel):
    extend: bool = False


class SettingUpdateBody(BaseModel):
    key: str
    value: Any


class PresetApplyBody(BaseModel):
    key: str


class ExportRecordingBody(BaseModel):
    path: str


def _guess_audio_mime(path: Path) -> str:
    ext = path.suffix.lower()
    explicit = {
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".flac": "audio/flac",
        ".m4a": "audio/mp4",
        ".aac": "audio/aac",
        ".ogg": "audio/ogg",
        ".opus": "audio/ogg",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mkv": "video/x-matroska",
        ".mov": "video/quicktime",
        ".m4v": "video/mp4",
        ".wma": "audio/x-ms-wma",
    }
    if ext in explicit:
        return explicit[ext]
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _stream_file_range(path: Path, request: Request) -> Response:
    if not path.is_file():
        raise HTTPException(status_code=404, detail="音频文件不存在")
    file_size = path.stat().st_size
    media_type = _guess_audio_mime(path)
    range_header = request.headers.get("range")

    if not range_header:
        return FileResponse(
            path,
            media_type=media_type,
            headers={"Accept-Ranges": "bytes", "Cache-Control": "no-store"},
        )

    try:
        units, _, range_spec = range_header.partition("=")
        if units.strip().lower() != "bytes":
            raise ValueError("unsupported range unit")
        first_range = range_spec.split(",")[0].strip()
        start_s, _, end_s = first_range.partition("-")
        if start_s == "":
            length = int(end_s)
            start = max(0, file_size - length)
            end = file_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else file_size - 1
        start = max(0, min(start, max(0, file_size - 1)))
        end = max(start, min(end, max(0, file_size - 1)))
    except Exception as exc:
        raise HTTPException(status_code=416, detail="Invalid Range header") from exc

    chunk_total = end - start + 1

    def file_iterator(offset: int, remaining: int) -> Iterator[bytes]:
        with path.open("rb") as fh:
            fh.seek(offset)
            while remaining > 0:
                data = fh.read(min(65536, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers = {
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(chunk_total),
        "Cache-Control": "no-store",
    }
    return StreamingResponse(
        file_iterator(start, chunk_total),
        status_code=206,
        media_type=media_type,
        headers=headers,
    )


def create_app(manager: AppStateManager | None = None, *, dist_dir: Path | None = None) -> FastAPI:
    state = manager or AppStateManager()
    static_root = dist_dir or FRONTEND_DIST

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        state.hub.attach_loop(asyncio.get_running_loop())
        try:
            yield
        finally:
            state.shutdown()

    app = FastAPI(title="Music-ID Desktop API", lifespan=lifespan)
    app.state.manager = state

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1",
            "http://localhost",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    async def health():
        return {"ok": True}

    @app.get("/api/state")
    async def get_state():
        return state.get_snapshot()

    @app.patch("/api/preferences")
    async def patch_preferences(body: PreferencesPatch):
        return state.update_preferences(
            theme=body.theme,
            accent=body.accent,
            sidebar_collapsed=body.sidebar_collapsed,
            auto_query_on_drop=body.auto_query_on_drop,
        )

    @app.post("/api/library/select")
    async def select_library(body: LibrarySelectBody):
        try:
            return state.select_library(body.path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/library/refresh")
    async def refresh_library():
        state.begin_library_inspection()
        return {"ok": True}

    @app.post("/api/library/build")
    async def build_index(body: BuildStartBody):
        try:
            state.start_build(force_rebuild=body.force_rebuild)
            return {"ok": True}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/library/songs")
    async def library_songs(
        search: str = Query(default=""),
        sort_by: str = Query(default="path"),
        limit: int = Query(default=120, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ):
        return state.list_songs(search=search, sort_by=sort_by, limit=limit, offset=offset)

    @app.post("/api/tasks/stop")
    async def stop_task():
        state.stop_active_task()
        return {"ok": True}

    @app.post("/api/recognize/mode")
    async def set_mode(body: QueryModeBody):
        state.set_query_mode(body.mode)
        return {"mode": state.query_mode}

    @app.post("/api/recognize/file/select")
    async def select_file(body: QueryFileBody):
        info = state.select_query_file(body.path, switch_mode=True)
        if body.auto_start and state.is_library_ready and state.task_coordinator.active_kind() is None:
            try:
                state.start_file_query()
            except Exception:
                pass
        return info

    @app.post("/api/recognize/file/start")
    async def start_file_query(body: QueryFileBody | None = None):
        try:
            state.start_file_query(body.path if body else None)
            return {"ok": True}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/recognize/live/devices/refresh")
    async def refresh_devices():
        devices = state.refresh_live_devices(broadcast=True)
        return {"devices": devices, "error": state.live_device_error}

    @app.post("/api/recognize/live/source")
    async def set_live_source(body: LiveSourceBody):
        state.set_live_source(body.source)
        return {"source": state.live_source}

    @app.post("/api/recognize/live/device")
    async def set_live_device(body: LiveDeviceBody):
        state.set_live_device(body.device_index)
        return {"device_index": state.selected_live_device}

    @app.post("/api/recognize/live/start")
    async def start_live(body: LiveStartBody):
        try:
            state.start_live_query(extend=body.extend)
            return {"ok": True}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/recognize/live/export")
    async def export_live(body: ExportRecordingBody):
        try:
            saved = state.export_live_recording(body.path)
            return {"path": str(saved)}
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/settings/update")
    async def update_setting(body: SettingUpdateBody):
        try:
            return state.update_setting(body.key, body.value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/settings/preset")
    async def apply_preset(body: PresetApplyBody):
        try:
            return state.apply_preset(body.key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/logs/clear")
    async def clear_logs():
        state.clear_logs()
        return {"ok": True}

    @app.get("/api/media/audio")
    async def stream_audio(request: Request, path: str = Query(...)):
        target = Path(path)
        if target.suffix.lower() not in QUERY_EXTENSIONS:
            raise HTTPException(status_code=403, detail="不支持的媒体格式")
        return _stream_file_range(target, request)

    @app.get("/api/media/live-preview")
    async def stream_live_preview(request: Request):
        try:
            preview = state.ensure_live_preview_wav()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _stream_file_range(preview, request)

    @app.get("/api/media/cover")
    async def get_cover(path: str = Query(...)):
        cover = extract_embedded_cover(path)
        if cover is None:
            return Response(status_code=204)
        data, mime = cover
        return Response(content=data, media_type=mime, headers={"Cache-Control": "public, max-age=3600"})

    @app.websocket("/api/ws")
    async def websocket_endpoint(ws: WebSocket):
        await state.hub.connect(ws)
        try:
            await ws.send_json({"type": "state", "payload": state.get_snapshot()})
            while True:
                # Keep connection alive; accept optional ping frames.
                msg = await ws.receive_text()
                if msg == "ping":
                    await ws.send_text("pong")
        except WebSocketDisconnect:
            state.hub.disconnect(ws)
        except Exception:
            state.hub.disconnect(ws)

    # Serve compiled React SPA when frontend/dist exists.
    if static_root.is_dir():
        assets_dir = static_root / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not found")
            candidate = static_root / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return HTMLResponse(
                content=_render_boot_html(static_root / "index.html", state),
                headers={"Cache-Control": "no-store"},
            )

    return app

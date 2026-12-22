"""Edge WebView2 (pywebview) native frameless desktop shell for Music-ID."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import uvicorn

from music_id import config as _config
from music_id.server.app import FRONTEND_DIST, create_app
from music_id.server.manager import AppStateManager
from music_id.server.store import choose_dropped_directory, choose_dropped_query_file

logger = logging.getLogger(__name__)

APP_USER_MODEL_ID = "MusicID.Desktop.App"
APP_ICON_PATH = Path(__file__).resolve().parent / "assets" / "app_icon.ico"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _resolve_webview_storage_dir() -> Path:
    """Return a persistent local WebView2 UserDataFolder.

    Using a persistent folder with ``private_mode=False`` avoids pywebview's
    unreferenced ``tempfile.TemporaryDirectory().name`` bug, skips cold-start
    shader/profile creation on every launch, and prevents ``clear_user_data()``
    from crashing with ``'NoneType' object has no attribute 'BrowserProcessId'``
    if the WebView2 browser process exits unexpectedly.
    """
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            path = Path(local_app_data) / "MusicID" / "webview2_cache"
            path.mkdir(parents=True, exist_ok=True)
            return path
    path = Path(_config.CONFIG_FILE).parent / "webview2_cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _detect_windows_dark_theme() -> bool:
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


def _detect_overlay_injector() -> str | None:
    """Detect common third-party OSD injectors (e.g. RTSS/Afterburner) known to hook WebView2."""
    if sys.platform != "win32":
        return None
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq RTSS.exe", "/NH"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if "RTSS.exe" in out:
            return "RivaTuner Statistics Server (RTSS)"
    except Exception:
        pass
    return None


def _set_windows_app_user_model_id(app_id: str = APP_USER_MODEL_ID) -> None:
    """Assign an explicit AppUserModelID so Windows uses Music-ID's icon instead of python.exe."""
    if sys.platform != "win32":
        return
    try:
        set_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_id.argtypes = [wintypes.LPCWSTR]
        set_id.restype = ctypes.c_long
        set_id(app_id)
    except Exception:
        pass


def _destroy_win32_icons(handles: tuple[int, int]) -> None:
    """Destroy previously loaded Win32 HICON handles when the window closes."""
    if sys.platform != "win32":
        return
    try:
        destroy_icon = ctypes.windll.user32.DestroyIcon
        destroy_icon.argtypes = [wintypes.HICON]
        destroy_icon.restype = wintypes.BOOL
        for handle in handles:
            if handle:
                destroy_icon(wintypes.HICON(handle))
    except Exception:
        pass


def _apply_win32_window_icons(hwnd: int | None, icon_path: Path) -> tuple[int, int]:
    """Load DPI-appropriate big/small icons from .ico and apply them via WM_SETICON.

    Returns ``(hicon_big, hicon_small)`` which must remain alive until the window closes.
    """
    if sys.platform != "win32" or not hwnd or not icon_path.is_file():
        return (0, 0)
    try:
        user32 = ctypes.windll.user32
        get_metric = user32.GetSystemMetrics
        get_metric.argtypes = [ctypes.c_int]
        get_metric.restype = ctypes.c_int

        load_image = user32.LoadImageW
        load_image.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        load_image.restype = wintypes.HANDLE

        send_message = user32.SendMessageW
        send_message.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        send_message.restype = ctypes.c_ssize_t

        image_icon = 1
        lr_loadfromfile = 0x00000010
        wm_seticon = 0x0080
        icon_small = 0
        icon_big = 1

        big_w = get_metric(11) or 32  # SM_CXICON
        big_h = get_metric(12) or 32  # SM_CYICON
        sm_w = get_metric(49) or 16  # SM_CXSMICON
        sm_h = get_metric(50) or 16  # SM_CYSMICON

        path_str = str(icon_path)
        h_big = int(load_image(None, path_str, image_icon, big_w, big_h, lr_loadfromfile) or 0)
        h_small = int(load_image(None, path_str, image_icon, sm_w, sm_h, lr_loadfromfile) or 0)

        target = wintypes.HWND(hwnd)
        if h_big:
            send_message(target, wm_seticon, icon_big, h_big)
        if h_small:
            send_message(target, wm_seticon, icon_small, h_small)
        return (h_big, h_small)
    except Exception:
        return (0, 0)


def _apply_win11_dwm(hwnd: int | None, title: str, is_dark: bool) -> None:
    """Apply Windows 11 rounded corners & dark/light DWM chrome on the native WebView2 host HWND."""
    if sys.platform != "win32":
        return
    try:
        target_hwnd = hwnd
        if not target_hwnd:
            user32 = ctypes.windll.user32
            target_hwnd = int(user32.FindWindowW(None, title) or 0)
        if not target_hwnd:
            return
        dwmapi = ctypes.windll.dwmapi
        dwm_set = dwmapi.DwmSetWindowAttribute
        dwm_set.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwm_set.restype = ctypes.c_long
        use_dark = ctypes.c_int(1 if is_dark else 0)
        dwm_set(wintypes.HWND(target_hwnd), 20, ctypes.byref(use_dark), ctypes.sizeof(use_dark))
        corner_pref = ctypes.c_int(2)  # DWMWCP_ROUND
        dwm_set(wintypes.HWND(target_hwnd), 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref))
    except Exception:
        pass


class WebViewRecoveryPolicy:
    """Thread-safe retry & backoff state machine for WebView2 browser-process crashes."""

    def __init__(
        self,
        *,
        max_consecutive_failures: int = 6,
        healthy_reset_s: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_failures = max(1, int(max_consecutive_failures))
        self._healthy_reset_s = float(healthy_reset_s)
        self._clock = clock
        self._lock = threading.Lock()
        self._closed = False
        self._recovering = False
        self._generation = 0
        self._consecutive_failures = 0
        self._total_recoveries = 0
        self._last_healthy_at = 0.0
        self._loaded_generation = -1

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def total_recoveries(self) -> int:
        with self._lock:
            return self._total_recoveries

    def mark_closed(self) -> None:
        with self._lock:
            self._closed = True

    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    def is_current(self, generation: int) -> bool:
        with self._lock:
            return (not self._closed) and generation == self._generation

    def mark_loaded(self, generation: int | None = None) -> None:
        with self._lock:
            gen = self._generation if generation is None else generation
            if gen == self._generation:
                self._loaded_generation = gen
                self._last_healthy_at = self._clock()

    def is_loaded_for(self, generation: int) -> bool:
        with self._lock:
            return self._loaded_generation == generation

    def request_recovery(self) -> tuple[bool, float, int]:
        """Request permission to schedule a WebView2 recreation.

        Returns ``(allowed, delay_seconds, attempt_number)``.
        """
        with self._lock:
            if self._closed or self._recovering:
                return False, 0.0, self._consecutive_failures
            now = self._clock()
            if self._last_healthy_at > 0.0 and (now - self._last_healthy_at) >= self._healthy_reset_s:
                self._consecutive_failures = 0
            if self._consecutive_failures >= self._max_failures:
                return False, 0.0, self._consecutive_failures
            self._consecutive_failures += 1
            self._recovering = True
            delay = min(0.25 * self._consecutive_failures, 1.5)
            return True, delay, self._consecutive_failures

    def begin_recreate(self) -> int | None:
        """Advance generation right before replacing the dead WebView2 control."""
        with self._lock:
            if self._closed:
                self._recovering = False
                return None
            self._generation += 1
            self._total_recoveries += 1
            return self._generation

    def finish_recreate(self) -> None:
        with self._lock:
            self._recovering = False


class DesktopBridge:
    """Native Windows APIs exposed to React via window.pywebview.api."""

    def __init__(self, manager: AppStateManager, window_title: str, *, initial_dark: bool = False) -> None:
        self._manager = manager
        self._window = None
        self._hwnd: int | None = None
        self._window_title = window_title
        self._maximized = False
        self._revealed = False
        self._initial_dark = initial_dark
        self._reveal_lock = threading.Lock()
        self._icon_handles: tuple[int, int] = (0, 0)
        self._icon_lock = threading.Lock()

    def bind_window(self, window: Any) -> None:
        self._window = window

    @property
    def hwnd(self) -> int | None:
        return self._hwnd

    def bind_hwnd(self, hwnd: int | None) -> None:
        if hwnd:
            self._hwnd = int(hwnd)

    def set_icon_handles(self, handles: tuple[int, int]) -> None:
        with self._icon_lock:
            old = self._icon_handles
            self._icon_handles = handles
        if any(old):
            _destroy_win32_icons(old)

    def release_icons(self) -> None:
        with self._icon_lock:
            old = self._icon_handles
            self._icon_handles = (0, 0)
        if any(old):
            _destroy_win32_icons(old)

    def reveal_window(self, is_dark: bool | None = None) -> None:
        dark = self._initial_dark if is_dark is None else bool(is_dark)
        with self._reveal_lock:
            already = self._revealed
            self._revealed = True
        if not already and self._window is not None:
            try:
                _apply_win11_dwm(self._hwnd, self._window_title, dark)
                self._window.show()
                _apply_win11_dwm(self._hwnd, self._window_title, dark)
            except Exception:
                pass
        else:
            _apply_win11_dwm(self._hwnd, self._window_title, dark)

    def minimize(self) -> None:
        if self._window is not None:
            self._window.minimize()

    def toggle_maximize(self) -> bool:
        if self._window is None:
            return False
        if self._maximized:
            self._window.restore()
            self._maximized = False
        else:
            self._window.maximize()
            self._maximized = True
        return self._maximized

    def is_maximized(self) -> bool:
        return self._maximized

    def close(self) -> None:
        if self._window is not None:
            self._window.destroy()

    def set_dwm_dark(self, is_dark: bool) -> None:
        _apply_win11_dwm(self._hwnd, self._window_title, bool(is_dark))

    def pick_folder(self) -> str | None:
        if self._window is None:
            return None
        import webview

        result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if result and len(result) > 0:
            return str(result[0])
        return None

    def pick_query_file(self) -> str | None:
        if self._window is None:
            return None
        import webview

        file_types = (
            "音视频文件 (*.mp3;*.wav;*.flac;*.m4a;*.ogg;*.opus;*.aac;*.wma;*.mp4;*.mkv;*.webm;*.mov;*.m4v)",
            "所有文件 (*.*)",
        )
        result = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False, file_types=file_types)
        if result and len(result) > 0:
            return str(result[0])
        return None

    def save_recording_dialog(self) -> str | None:
        if self._window is None:
            return None
        import webview

        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename="live_capture.wav",
            file_types=("WAV 音频 (*.wav)",),
        )
        if isinstance(result, (list, tuple)):
            return str(result[0]) if result else None
        return str(result) if result else None

    def reveal_in_explorer(self, path_str: str) -> bool:
        try:
            path = Path(path_str)
            if os.name == "nt":
                if path.exists():
                    subprocess.Popen(["explorer", "/select,", str(path)])
                    return True
                if path.parent.exists():
                    os.startfile(str(path.parent))
                    return True
            return False
        except Exception:
            return False

    def open_folder(self, path_str: str) -> bool:
        try:
            path = Path(path_str)
            if os.name == "nt" and path.exists():
                os.startfile(str(path))
                return True
            return False
        except Exception:
            return False


def _start_embedded_server(app: Any, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        ws="websockets",
    )
    server = uvicorn.Server(config)
    # Disable signal handlers when running in background thread.
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if server.started:
            return server, thread
        if not thread.is_alive():
            break
        time.sleep(0.03)
    return server, thread


def _install_winforms_webview_guard(
    window: Any,
    bridge: DesktopBridge,
    manager: AppStateManager,
    policy: WebViewRecoveryPolicy,
    storage_dir: Path,
    target_url: str,
    start_dark: bool,
) -> None:
    """Attach CoreWebView2 crash/init-failure listeners and auto-recovery on Windows EdgeChromium.

    When third-party OSD hooks (such as RivaTuner Statistics Server / RTSSHooks64.dll)
    or GPU resets crash ``msedgewebview2.exe``, pywebview leaves the host WinForms
    window alive showing an empty black client surface. This guard detects both
    ``CoreWebView2.ProcessFailed`` (``BrowserProcessExited`` / ``RenderProcessExited``)
    and failed/stalled startup initialization, then cleanly recreates the WebView2
    control on the WinForms STA thread without losing backend state.
    """
    if sys.platform != "win32":
        return

    active_timers: list[threading.Timer] = []
    timers_lock = threading.Lock()
    overlay_hint_logged = False

    def _track_timer(delay: float, fn: Callable[[], None]) -> None:
        t = threading.Timer(delay, fn)
        t.daemon = True
        with timers_lock:
            if policy.is_closed():
                return
            active_timers.append(t)
        t.start()

    def _cancel_timers() -> None:
        with timers_lock:
            timers = list(active_timers)
            active_timers.clear()
        for t in timers:
            t.cancel()

    def _attach_core_handlers(core: Any, generation: int) -> None:
        def _on_process_failed(sender: Any, args: Any) -> None:
            try:
                if not policy.is_current(generation):
                    return
                kind = str(getattr(args, "ProcessFailedKind", "Unknown"))
                logger.warning("WebView2 ProcessFailed (gen=%d, kind=%s)", generation, kind)
                manager.log("warning", f"[WebView2] 渲染/浏览器进程异常退出 ({kind})，正在自动恢复界面…")
                if "BrowserProcessExited" in kind:
                    _schedule_recovery(f"ProcessFailed:{kind}")
                elif any(
                    k in kind
                    for k in ("RenderProcessExited", "FrameRenderProcessExited", "RenderProcessUnresponsive")
                ):
                    try:
                        sender.Reload()
                    except Exception:
                        _schedule_recovery(f"ReloadFailed:{kind}")
                elif "GpuProcessExited" in kind:
                    form = getattr(window, "native", None)
                    if form is not None:
                        try:
                            form.Invalidate(True)
                        except Exception:
                            pass
            except Exception:
                logger.exception("Error inside WebView2 ProcessFailed handler")

        core.ProcessFailed += _on_process_failed

    def _attach_control_handlers(wv: Any, generation: int) -> None:
        def _on_init_completed(sender: Any, args: Any) -> None:
            try:
                if not policy.is_current(generation):
                    return
                if not getattr(args, "IsSuccess", False):
                    exc = getattr(args, "InitializationException", None)
                    logger.warning("WebView2 initialization failed (gen=%d): %s", generation, exc)
                    manager.log("warning", f"[WebView2] 初始化失败: {exc}，正在自动重试…")
                    _schedule_recovery(f"InitFailed:{exc}")
                    return
                core = getattr(sender, "CoreWebView2", None)
                if core is not None:
                    _attach_core_handlers(core, generation)
                form = getattr(window, "native", None)
                if form is not None and getattr(form, "Visible", False):
                    try:
                        sender.Focus()
                    except Exception:
                        pass
            except Exception:
                logger.exception("Error inside WebView2 CoreWebView2InitializationCompleted handler")

        wv.CoreWebView2InitializationCompleted += _on_init_completed
        existing_core = getattr(wv, "CoreWebView2", None)
        if existing_core is not None:
            _attach_core_handlers(existing_core, generation)

    def _arm_startup_watchdog(generation: int, timeout_s: float = 4.5) -> None:
        def _check() -> None:
            if not policy.is_current(generation) or policy.is_loaded_for(generation):
                return
            form = getattr(window, "native", None)
            if form is None:
                return
            try:
                from System import Func, Type  # type: ignore[import-not-found]

                def _inspect_on_ui() -> None:
                    if not policy.is_current(generation) or policy.is_loaded_for(generation):
                        return
                    if getattr(form, "IsDisposed", False):
                        return
                    edge = getattr(form, "browser", None)
                    wv = getattr(edge, "webview", None) if edge is not None else None
                    core = getattr(wv, "CoreWebView2", None) if wv is not None else None
                    if core is None:
                        logger.warning("WebView2 startup watchdog triggered (gen=%d, CoreWebView2=None)", generation)
                        manager.log("warning", "[WebView2] 启动超时且内核未就绪，正在自动重建界面…")
                        _schedule_recovery("StartupWatchdog:CoreWebView2None")

                if form.InvokeRequired:
                    form.Invoke(Func[Type](_inspect_on_ui))
                else:
                    _inspect_on_ui()
            except Exception:
                pass

        _track_timer(timeout_s, _check)

    def _recreate_webview_on_ui() -> None:
        form = getattr(window, "native", None)
        if policy.is_closed() or form is None or getattr(form, "IsDisposed", False):
            policy.finish_recreate()
            return
        try:
            from System import Func, Type  # type: ignore[import-not-found]
            from webview.platforms import edgechromium as Chromium  # type: ignore[import-not-found]
        except Exception as exc:
            logger.warning("Cannot import WinForms/EdgeChromium for WebView2 recovery: %s", exc)
            policy.finish_recreate()
            return

        def _do_recreate() -> None:
            nonlocal overlay_hint_logged
            try:
                if policy.is_closed() or getattr(form, "IsDisposed", False):
                    return
                new_gen = policy.begin_recreate()
                if new_gen is None:
                    return

                old_edge = getattr(form, "browser", None)
                old_wv = getattr(old_edge, "webview", None) if old_edge is not None else None
                if old_wv is not None:
                    try:
                        form.Controls.Remove(old_wv)
                    except Exception:
                        pass
                    try:
                        if not old_wv.IsDisposed:
                            old_wv.Dispose()
                    except Exception:
                        pass

                window.real_url = target_url
                window.events.loaded.clear()
                window.events.before_load.clear()
                window.events._pywebviewready.clear()

                new_edge = Chromium.EdgeChrome(form, window, str(storage_dir))
                form.browser = new_edge
                form.webview = new_edge.webview
                _attach_control_handlers(new_edge.webview, new_gen)
                _arm_startup_watchdog(new_gen, timeout_s=5.0)
                form.Invalidate(True)

                if not overlay_hint_logged:
                    overlay_hint_logged = True

                    def _check_injector() -> None:
                        injector = _detect_overlay_injector()
                        if injector and not policy.is_closed():
                            manager.log(
                                "warning",
                                f"[WebView2] 检测到 {injector} 正在运行；如频繁触发重载，建议在 RTSS 中添加 "
                                "msedgewebview2.exe 并将 Application detection level 设为 None。",
                            )

                    threading.Thread(target=_check_injector, daemon=True).start()
            except Exception as exc:
                logger.exception("WebView2 recovery failed: %s", exc)
            finally:
                policy.finish_recreate()

        try:
            if form.InvokeRequired:
                form.Invoke(Func[Type](_do_recreate))
            else:
                _do_recreate()
        except Exception:
            policy.finish_recreate()

    def _schedule_recovery(reason: str) -> None:
        allowed, delay, attempt = policy.request_recovery()
        if not allowed:
            if not policy.is_closed() and attempt >= 6:
                logger.error("WebView2 recovery exhausted after %d attempts (%s)", attempt, reason)
                bridge.reveal_window(start_dark)
            return
        logger.warning("Scheduling WebView2 recovery #%d in %.2fs (%s)", attempt, delay, reason)
        _track_timer(delay, _recreate_webview_on_ui)

    def _on_before_show() -> None:
        form = getattr(window, "native", None)
        if form is None:
            return
        try:
            hwnd = int(form.Handle.ToInt64())
            bridge.bind_hwnd(hwnd)
            _apply_win11_dwm(hwnd, window.title, start_dark)
            bridge.set_icon_handles(_apply_win32_window_icons(hwnd, APP_ICON_PATH))
        except Exception:
            pass
        edge = getattr(form, "browser", None)
        wv = getattr(edge, "webview", None) if edge is not None else None
        if wv is not None:
            gen = policy.generation
            _attach_control_handlers(wv, gen)
            _arm_startup_watchdog(gen, timeout_s=4.5)

    def _on_closed_cleanup() -> None:
        policy.mark_closed()
        _cancel_timers()

    window.events.before_show += _on_before_show
    window.events.closed += _on_closed_cleanup


def run_desktop_app(*, dev_url: str | None = None, debug: bool = False) -> None:
    """Launch Music-ID inside a native Edge WebView2 frameless window."""
    import webview
    from webview.dom import DOMEventHandler

    if dev_url is None and not (FRONTEND_DIST / "index.html").is_file():
        raise RuntimeError(f"前端构建产物不存在: {FRONTEND_DIST / 'index.html'}，请先运行 pnpm build")

    manager = AppStateManager()
    app = create_app(manager)
    port = _find_free_port()
    server, server_thread = _start_embedded_server(app, port)

    window_title = "Music-ID 离线识曲"
    theme_pref = manager.store.data.theme
    start_dark = theme_pref == "dark" or (theme_pref == "system" and _detect_windows_dark_theme())
    bg_color = "#121215" if start_dark else "#F3F4F7"
    target_url = dev_url or f"http://127.0.0.1:{port}/"
    storage_dir = _resolve_webview_storage_dir()
    bridge = DesktopBridge(manager, window_title, initial_dark=start_dark)
    recovery_policy = WebViewRecoveryPolicy()

    window = webview.create_window(
        title=window_title,
        url=target_url,
        js_api=bridge,
        width=1200,
        height=780,
        min_size=(960, 640),
        hidden=True,
        frameless=True,
        easy_drag=False,
        resizable=True,
        shadow=True,
        background_color=bg_color,
    )
    bridge.bind_window(window)

    _install_winforms_webview_guard(
        window=window,
        bridge=bridge,
        manager=manager,
        policy=recovery_policy,
        storage_dir=storage_dir,
        target_url=target_url,
        start_dark=start_dark,
    )

    def _on_drop(event: dict[str, Any]) -> None:
        files = ((event.get("dataTransfer") or {}).get("files") or [])
        paths = [f.get("pywebviewFullPath") for f in files if isinstance(f, dict) and f.get("pywebviewFullPath")]
        if not paths:
            return
        query_file = choose_dropped_query_file(paths)
        if query_file is not None:
            manager.hub.broadcast("native_drop", {"kind": "file", "path": str(query_file)})
            return
        folder = choose_dropped_directory(paths)
        if folder is not None:
            manager.hub.broadcast("native_drop", {"kind": "folder", "path": str(folder)})
            return
        manager.emit_toast("请拖入支持的音频/视频文件或曲库文件夹", "warning")

    def _on_loaded() -> None:
        recovery_policy.mark_loaded()
        _apply_win11_dwm(bridge.hwnd, window_title, start_dark)
        try:
            window.dom.document.events.drop += DOMEventHandler(_on_drop, True, True)
        except Exception:
            pass
        if recovery_policy.total_recoveries > 0:
            toast_timer = threading.Timer(
                0.6,
                lambda: (not recovery_policy.is_closed())
                and manager.emit_toast("界面渲染进程已自动恢复", "info"),
            )
            toast_timer.daemon = True
            toast_timer.start()
        # Safety fallback: guarantee reveal even if frontend callback is delayed.
        reveal_timer = threading.Timer(1.2, lambda: bridge.reveal_window(start_dark))
        reveal_timer.daemon = True
        reveal_timer.start()

    def _on_closed() -> None:
        recovery_policy.mark_closed()
        bridge.release_icons()
        manager.shutdown()
        server.should_exit = True

    window.events.loaded += _on_loaded
    window.events.closed += _on_closed

    _set_windows_app_user_model_id(APP_USER_MODEL_ID)
    icon_arg = str(APP_ICON_PATH) if APP_ICON_PATH.is_file() else None

    try:
        webview.start(
            gui="edgechromium",
            debug=debug,
            private_mode=False,
            storage_path=str(storage_dir),
            icon=icon_arg,
        )
    finally:
        recovery_policy.mark_closed()
        bridge.release_icons()
        manager.shutdown()
        server.should_exit = True
        server_thread.join(timeout=2.0)

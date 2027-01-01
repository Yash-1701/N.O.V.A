from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import mimetypes
import os
import re
import socket
import sys
import threading
import time
import uuid
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from meet_listener import MeetListener
from meet_overlay import MeetOverlay

_WS_CLOSE_LIST: List[type] = [WebSocketDisconnect, RuntimeError, ConnectionResetError, BrokenPipeError, OSError]
try:
    from websockets import exceptions as _ws_exc

    for _exc_name in ("InvalidState", "ConnectionClosed", "ConnectionClosedOK", "ConnectionClosedError"):
        _exc_cls = getattr(_ws_exc, _exc_name, None)
        if isinstance(_exc_cls, type) and issubclass(_exc_cls, BaseException):
            _WS_CLOSE_LIST.append(_exc_cls)
except Exception:
    pass
_WS_CLOSE_EXCEPTIONS: Tuple[type, ...] = tuple(_WS_CLOSE_LIST)

async def _safe_ws_send_text(ws: WebSocket, payload: str) -> bool:
    try:
        await ws.send_text(payload)
        return True
    except _WS_CLOSE_EXCEPTIONS:
        return False

async def _safe_ws_close(ws: WebSocket, code: int = 1000) -> None:
    try:
        await ws.close(code=code)
    except _WS_CLOSE_EXCEPTIONS:
        pass

BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)
load_dotenv(BASE_DIR / ".env")

from agent_router import AgentRouter, save_code_to_workspace, search_memories_db
from auto_fixer import auto_fixer
from audio_engine import AudioEngine
from capture_controller import capture_controller
from flash_briefing import get_live_weather, load_schedule
from media_controller import media_controller
from music_engine import music_engine
from nova_events import event_bus
from nova_store import nova_store
from notification_utils import show_toast
from pc_controller import pc_controller
from screen_doc_helper import screen_watcher
from smart_home_controller import smart_home_controller
from sound_utils import play_chime
from timer_reminder_engine import reminder_engine
from wake_listener import WakeListener, match_sleep_phrase

UI_DIR = BASE_DIR / "ui"
UPLOADS_DIR = BASE_DIR / "uploads"
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_UPLOAD_EXTS = {
    ".pdf", ".docx", ".doc", ".png", ".jpg", ".jpeg", ".webp", ".txt", ".csv", ".md",
    ".py", ".java", ".kt", ".cpp", ".cc", ".c", ".h", ".cs", ".js", ".ts", ".jsx", ".tsx",
    ".html", ".htm", ".css", ".sql", ".json", ".ps1", ".sh",
}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_UPLOAD_MIME_FALLBACKS = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".py": "text/plain",
    ".java": "text/plain",
    ".kt": "text/plain",
    ".cpp": "text/plain",
    ".cc": "text/plain",
    ".c": "text/plain",
    ".h": "text/plain",
    ".cs": "text/plain",
    ".js": "text/plain",
    ".ts": "text/plain",
    ".jsx": "text/plain",
    ".tsx": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
    ".css": "text/css",
    ".sql": "text/plain",
    ".json": "application/json",
    ".ps1": "text/plain",
    ".sh": "text/plain",
}

def _sanitize_upload_filename(raw_name: str) -> str:
    base = Path(raw_name or "file").name
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(base).stem).strip("._-") or "upload"
    ext = Path(base).suffix.lower()
    return f"{stem[:60]}{ext}"

def get_time_of_day_greeting(now: Optional[datetime.datetime] = None) -> str:
    dt = now or datetime.datetime.now()
    hour = dt.hour
    if 5 <= hour <= 11:
        return "Good morning, Boss. How is your day going?"
    if 12 <= hour <= 16:
        return "Good afternoon, Boss. How is your day going?"
    if 17 <= hour <= 20:
        return "Good evening, Boss. How is your day going?"
    return "Hey Boss, burning the midnight oil? How is your day going?"

class ChatRequest(BaseModel):
    text: str = ""
    speak: bool = True
    attachments: List[int] = []

class WakeModeRequest(BaseModel):
    enabled: bool

class MicSelectRequest(BaseModel):
    device_index: Optional[int] = None

class SaveCodeRequest(BaseModel):
    path: str
    content: str

class ConfirmRequest(BaseModel):
    confirm_id: str
    approved: bool

class SmartHomeRequest(BaseModel):
    command: str

class MiniModeRequest(BaseModel):
    enabled: bool

class WindowMoveRequest(BaseModel):
    dx: int
    dy: int

class WatchToggleRequest(BaseModel):
    enabled: bool
    live_alerts: Optional[bool] = None

class WatchLiveAlertsRequest(BaseModel):
    enabled: bool

class LocalAnalyzeRequest(BaseModel):
    target_type: str = "code"
    content: str = ""
    path: str = ""
    language: str = ""

class DeliverablePathRequest(BaseModel):
    path: str

class NovaRuntime:

    def __init__(self) -> None:
        self.audio = AudioEngine()
        self.agent = AgentRouter(speak_fn=self.audio.speak, audio_engine=self.audio)
        self.wake = WakeListener(
            audio_engine=self.audio,
            on_command=self._on_voice_command,
            on_shutdown=self.request_shutdown,
        )
        capture_controller.bind_audio_context(self.audio, self.wake)
        music_engine.bind_pa_lock(self.audio._pa_lock)
        self.meet = MeetListener(on_question=self._on_meet_question)
        self.meet_overlay = MeetOverlay(
            on_exit=lambda: self.set_meet_mode(False),
            on_shutdown=self.immediate_shutdown,
            on_answer_now=self.trigger_meet_answer_now,
        )
        self._meet_mode = False
        self._pre_meet_mini_mode = False
        self._pre_meet_session_active = False
        self._meet_clickthrough = False
        self._ws_clients: Set[WebSocket] = set()
        event_bus.subscribe(self._relay_meet_event_to_overlay)
        self._ws_lock = threading.Lock()
        self._ws_loop: Optional[asyncio.AbstractEventLoop] = None
        self._shutdown_lock = threading.Lock()
        self._shutdown_once = threading.Event()
        self._shutdown_requested = threading.Event()
        self._uvicorn_server: Optional[uvicorn.Server] = None
        self._webview_window: Any = None
        self._telemetry_stop = threading.Event()
        self._telemetry_thread: Optional[threading.Thread] = None
        self._store_stop = threading.Event()
        self._store_thread: Optional[threading.Thread] = None
        self._dedup_lock = threading.Lock()
        self._recent_requests: Dict[str, float] = {}
        self._dedup_window_s: float = 3.5
        self._cached_weather: str = "Syncing weather..."
        self._last_weather_fetch: float = 0.0
        self._started = False
        self._greeting_lock = threading.Lock()
        self._greeting_sent = False
        self._win_lock = threading.Lock()
        self._mini_mode: bool = False
        self._native_hwnd: int = 0
        self._saved_geom: Tuple[int, int, int, int] = (100, 80, 1280, 820)
        self._saved_style: Optional[int] = None
        self._saved_border_style: Any = None
        self._saved_min_size: Any = None

        self._default_wake: bool = True

        self.agent.bind_window_controls(self.set_mini_mode, lambda: self._mini_mode)
        screen_watcher.bind(
            is_mini_mode_fn=lambda: self._mini_mode,
            on_new_frame_cb=self.agent.run_live_watch_alert_check,
        )
        reminder_engine.set_speech_callback(lambda msg: self.audio.speak(msg, save=False))
        event_bus.subscribe(self._on_bus_event)

    def _get_win_hwnd(self) -> int:
        if sys.platform != "win32":
            return 0
        if self._native_hwnd:
            return self._native_hwnd
        win = self._webview_window
        if win is not None:
            try:
                native = getattr(win, "native", None)
                if native is not None and hasattr(native, "Handle"):
                    h_val = int(native.Handle.ToInt64())
                    if h_val:
                        self._native_hwnd = h_val
                        return h_val
            except Exception:
                pass
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            for title_try in ("N.O.V.A. — Tactical Desktop AI", "N.O.V.A. — Tactical HUD"):
                found = int(user32.FindWindowW(None, title_try) or 0)
                if found:
                    self._native_hwnd = found
                    return found

            my_pid = os.getpid()
            matched: List[int] = []
            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

            def _enum_cb(hwnd: int, _lparam: int) -> bool:
                if not user32.IsWindowVisible(hwnd):
                    return True
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == my_pid:
                    buf = ctypes.create_unicode_buffer(256)
                    user32.GetWindowTextW(hwnd, buf, 256)
                    if "n.o.v.a" in buf.value.lower():
                        matched.append(int(hwnd))
                return True

            user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
            if matched:
                self._native_hwnd = matched[0]
                return matched[0]
        except Exception:
            pass
        return 0

    def _compute_mini_rect(self, mini_w: int = 152, mini_h: Optional[int] = None, margin: int = 20) -> Tuple[int, int, int, int]:
        h_val = int(mini_h if mini_h is not None else mini_w)
        if sys.platform != "win32":
            return (1100, 560, int(mini_w), h_val)
        try:
            import ctypes
            from ctypes import wintypes

            wa = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(wa), 0)
            tx = max(wa.left + 8, wa.right - int(mini_w) - margin)
            ty = max(wa.top + 8, wa.bottom - h_val - margin)
            return (int(tx), int(ty), int(mini_w), h_val)
        except Exception:
            return (1100, 560, int(mini_w), h_val)

    def set_mini_mode(self, enabled: bool, width: int = 152, height: Optional[int] = None) -> Dict[str, Any]:
        want = bool(enabled)
        applied_rect: Tuple[int, int, int, int] = (0, 0, 0, 0)
        method_used = "none"
        with self._win_lock:
            self._mini_mode = want
            win = self._webview_window
            native = getattr(win, "native", None) if win is not None else None
            tx, ty, mini_w, mini_h = self._compute_mini_rect(width, height, 20)

            winforms_ok = False
            if native is not None and sys.platform == "win32":
                try:
                    import System
                    import System.Drawing as Drawing
                    import System.Windows.Forms as WinForms

                    done_evt = threading.Event()
                    err_box: List[str] = []

                    def _apply_winforms() -> None:
                        try:
                            if want:
                                b = native.Bounds
                                if b.Width >= 300 and b.Height >= 240:
                                    self._saved_geom = (int(b.X), int(b.Y), int(b.Width), int(b.Height))
                                if self._saved_border_style is None:
                                    self._saved_border_style = native.FormBorderStyle
                                if self._saved_min_size is None:
                                    self._saved_min_size = native.MinimumSize
                                native.WindowState = WinForms.FormWindowState.Normal
                                native.MinimumSize = Drawing.Size(120, 120)
                                native.FormBorderStyle = getattr(WinForms.FormBorderStyle, "None")
                                native.TopMost = True
                                native.Bounds = Drawing.Rectangle(tx, ty, mini_w, mini_h)
                            else:
                                native.TopMost = False
                                if self._saved_border_style is not None:
                                    native.FormBorderStyle = self._saved_border_style
                                    self._saved_border_style = None
                                if self._saved_min_size is not None:
                                    native.MinimumSize = self._saved_min_size
                                    self._saved_min_size = None
                                sx, sy, sw, sh = self._saved_geom
                                native.Bounds = Drawing.Rectangle(sx, sy, sw, sh)
                            native.Refresh()
                            if hasattr(native, "Handle"):
                                self._native_hwnd = int(native.Handle.ToInt64())
                        except Exception as inner_exc:
                            err_box.append(str(inner_exc))
                        finally:
                            done_evt.set()

                    if getattr(native, "InvokeRequired", False):
                        native.Invoke(System.Action(_apply_winforms))
                        done_evt.wait(timeout=2.0)
                    else:
                        _apply_winforms()

                    if err_box:
                        event_bus.log("WARNING", "nova_server", f"WinForms mini_mode invoke note: {err_box[0]}")
                    else:
                        winforms_ok = True
                        method_used = "winforms_invoke"
                        applied_rect = (tx, ty, mini_w, mini_h) if want else self._saved_geom
                except Exception as wf_exc:
                    event_bus.log("INFO", "nova_server", f"WinForms direct control unavailable ({wf_exc}); using Win32 fallback.")

            hwnd = self._get_win_hwnd()
            if sys.platform == "win32" and hwnd:
                try:
                    import ctypes
                    from ctypes import wintypes

                    user32 = ctypes.windll.user32
                    GWL_STYLE = -16
                    WS_CAPTION = 0x00C00000
                    WS_THICKFRAME = 0x00040000
                    WS_MINIMIZEBOX = 0x00020000
                    WS_MAXIMIZEBOX = 0x00010000
                    WS_SYSMENU = 0x00080000
                    HWND_TOPMOST = -1
                    HWND_NOTOPMOST = -2
                    SWP_FRAMECHANGED = 0x0020
                    SWP_SHOWWINDOW = 0x0040
                    SW_RESTORE = 9

                    if want:
                        if not winforms_ok:
                            rect = wintypes.RECT()
                            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                                w_cur = rect.right - rect.left
                                h_cur = rect.bottom - rect.top
                                if w_cur >= 300 and h_cur >= 240:
                                    self._saved_geom = (rect.left, rect.top, w_cur, h_cur)
                            cur_style = user32.GetWindowLongW(hwnd, GWL_STYLE)
                            if self._saved_style is None:
                                self._saved_style = cur_style
                            user32.ShowWindow(hwnd, SW_RESTORE)
                            new_style = cur_style & ~(WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU)
                            user32.SetWindowLongW(hwnd, GWL_STYLE, new_style)
                        user32.SetWindowPos(hwnd, HWND_TOPMOST, tx, ty, mini_w, mini_h, SWP_FRAMECHANGED | SWP_SHOWWINDOW)
                        applied_rect = (tx, ty, mini_w, mini_h)
                        if not winforms_ok:
                            method_used = "win32_setwindowpos"
                    else:
                        if not winforms_ok and self._saved_style is not None:
                            user32.SetWindowLongW(hwnd, GWL_STYLE, self._saved_style)
                            self._saved_style = None
                        sx, sy, sw, sh = self._saved_geom
                        user32.SetWindowPos(hwnd, HWND_NOTOPMOST, sx, sy, sw, sh, SWP_FRAMECHANGED | SWP_SHOWWINDOW)
                        applied_rect = (sx, sy, sw, sh)
                        if not winforms_ok:
                            method_used = "win32_setwindowpos"
                except Exception as exc:
                    event_bus.log("WARNING", "nova_server", f"Win32 mini_mode toggle failed: {exc}")

            if win is not None and not winforms_ok:
                try:
                    win.on_top = want
                    if want:
                        win.resize(mini_w, mini_h)
                        win.move(tx, ty)
                    else:
                        sx, sy, sw, sh = self._saved_geom
                        win.resize(sw, sh)
                        win.move(sx, sy)
                except Exception:
                    pass

        event_bus.log("INFO", "nova_server", f"Mini mode={'ON' if want else 'OFF'} (method={method_used}, hwnd={hwnd}, rect={applied_rect})")
        event_bus.emit("mini_mode", {"enabled": want, "rect": list(applied_rect), "method": method_used})
        msg = "Switched to Mini Orb Mode, Boss." if want else "Expanded back to full HUD, Boss."
        return {"ok": True, "mini_mode": want, "hwnd": hwnd, "rect": list(applied_rect), "method": method_used, "message": msg}

    def move_window_delta(self, dx: int, dy: int) -> Dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False}
        hwnd = self._get_win_hwnd()
        if not hwnd:
            return {"ok": False}
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            rect = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                SWP_NOSIZE = 0x0001
                SWP_NOZORDER = 0x0004
                SWP_NOACTIVATE = 0x0010
                user32.SetWindowPos(hwnd, 0, rect.left + int(dx), rect.top + int(dy), 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
                return {"ok": True}
        except Exception:
            pass
        return {"ok": False}

    def maybe_send_startup_greeting(self, speak: bool = True) -> Optional[Dict[str, Any]]:
        with self._greeting_lock:
            if self._greeting_sent:
                return None
            self._greeting_sent = True
        greeting = get_time_of_day_greeting()
        msg = event_bus.emit_message(
            "assistant",
            greeting,
            spoken_text=greeting,
            tools=[],
            suggestions=["Give me my flash briefing", "Check system stats", "Play Karan Aujla"],
            model="startup_greeting",
            source="startup",
        )
        event_bus.log("INFO", "nova_server", f"Startup greeting dispatched (speak={speak}): {greeting}")
        if speak:
            try:
                self.audio.speak(greeting, save=False, interrupt=False)
            except Exception as exc:
                event_bus.log("WARNING", "nova_server", "Startup greeting TTS failed", exc)
        return msg

    def _relay_meet_event_to_overlay(self, ev: Dict[str, Any]) -> None:
        ev_type = ev.get("type")
        if ev_type == "meet_question" and self._meet_mode:
            self.meet_overlay.update_question(str(ev.get("question") or ""))
        elif ev_type == "meet_answer" and self._meet_mode:
            self.meet_overlay.update_answer(ev)

    def trigger_meet_answer_now(self) -> Dict[str, Any]:
        if not self._meet_mode:
            return {"ok": False, "error": "meet_not_active"}
        from local_checks import run_all_local
        from screen_doc_helper import capture_screen_png

        ocr_txt = ""
        try:
            cap = capture_screen_png()
            png_bytes = cap.get("png_bytes") if isinstance(cap, dict) else None
            if png_bytes:
                loc = run_all_local("screen_ocr", png_bytes)
                ocr_txt = (loc.report.extracted_text or "").strip()
        except Exception as exc:
            event_bus.log("INFO", "nova_server", f"Answer-Now OCR note: {exc}")

        recent_txt = ""
        try:
            recent_txt = self.meet.get_recent_audio_transcript(window_sec=15.0)
        except Exception as exc:
            event_bus.log("INFO", "nova_server", f"Answer-Now audio note: {exc}")

        prompt_q = recent_txt.strip() or ("Explain what is currently shown on this screen" if ocr_txt else "Summarize the current question")
        event_bus.emit("meet_question", {"question": prompt_q, "reason": "ctrl_alt_a"})
        res = self.agent.handle_meet_question(prompt_q, reason="ctrl_alt_a", ocr_override=ocr_txt)
        if res.get("ok") and res.get("answer"):
            self.meet.record_answer(res["answer"])
        return res

    def _on_meet_question(self, question: str, reason: str) -> None:
        if not self._meet_mode:
            return
        res = self.agent.handle_meet_question(question, reason=reason)
        if res.get("ok") and res.get("answer"):
            self.meet.record_answer(res["answer"])

    def set_meet_clickthrough(self, enabled: bool) -> Dict[str, Any]:
        want = bool(enabled)
        self._meet_clickthrough = want
        ov_st = self.meet_overlay.set_clickthrough(want)
        event_bus.emit("meet_state", {**self.meet.get_status(), "overlay": bool(self._meet_mode), "overlay_native": True, "overlay_status": ov_st, "clickthrough": self._meet_clickthrough})
        return {"ok": True, "clickthrough": self._meet_clickthrough, "overlay_status": ov_st}

    def set_meet_mode(self, enabled: bool) -> Dict[str, Any]:
        want = bool(enabled)
        if want:
            if not self._meet_mode:
                self._pre_meet_mini_mode = bool(self._mini_mode)
                self._pre_meet_session_active = bool(self.wake.session_active)
            self._meet_mode = True
            self.audio.set_silent_mode(True)
            st = self.meet.start()
            if not st.get("ok"):
                self._meet_mode = False
                self.audio.set_silent_mode(False)
                return st
            self.set_mini_mode(True)
            ov_st = self.meet_overlay.show()
            event_bus.set_state("listening", "MEET (SILENT)")
            event_bus.emit("meet_state", {**st, "active": True, "silent": True, "overlay": True, "overlay_native": bool(ov_st.get("supported")), "overlay_status": ov_st, "clickthrough": self._meet_clickthrough})
            event_bus.log("INFO", "nova_server", f"Meet co-pilot mode ENABLED (wake_bypass=True, prev_session={self._pre_meet_session_active}, TTS suppressed).")
            return {"ok": True, **st, "active": True, "silent": True, "overlay": True, "overlay_native": bool(ov_st.get("supported")), "overlay_status": ov_st, "clickthrough": self._meet_clickthrough}

        self._meet_mode = False
        self._meet_clickthrough = False
        ov_st = self.meet_overlay.hide()
        st = self.meet.stop()
        self.audio.set_silent_mode(False)
        self.set_mini_mode(self._pre_meet_mini_mode)
        if not self._pre_meet_session_active:
            try:
                self.wake.sleep_session(reason="meet_exit")
            except Exception:
                pass
        event_bus.set_state("idle", "Standing by")
        event_bus.emit("meet_state", {**st, "active": False, "silent": False, "overlay": False, "overlay_native": bool(ov_st.get("supported")), "overlay_status": ov_st, "clickthrough": False})
        event_bus.log("INFO", "nova_server", f"Meet co-pilot mode DISABLED (restored_session={self._pre_meet_session_active}, TTS restored).")
        return {"ok": True, **st, "active": False, "silent": False, "overlay": False, "overlay_native": bool(ov_st.get("supported")), "overlay_status": ov_st, "clickthrough": False}

    def start_background(self, enable_wake: bool = True) -> None:
        if self._started:
            return
        self._started = True
        try:
            reminder_engine.start()
        except Exception as exc:
            event_bus.log("ERROR", "nova_server", "Failed starting reminder engine", exc)

        self.wake.start(enable_wake=enable_wake)

        self._telemetry_stop.clear()
        self._telemetry_thread = threading.Thread(
            target=self._telemetry_loop,
            daemon=True,
            name="NOVA_Telemetry",
        )
        self._telemetry_thread.start()

        try:
            stale = nova_store.clear_stale_reminders(grace_minutes=2)
            if stale:
                event_bus.log("INFO", "nova_server", f"Cleared {stale} stale past reminder(s)/alarm(s) on startup.")
        except Exception as exc:
            event_bus.log("WARNING", "nova_server", "Failed clearing stale reminders on startup", exc)

        try:
            purged = nova_store.purge_expired_memories()
            if purged:
                event_bus.log("INFO", "nova_server", f"Purged {purged} expired TTL memory item(s) on startup.")
        except Exception as exc:
            event_bus.log("WARNING", "nova_server", "Failed purging expired memories on startup", exc)

        self._store_stop.clear()
        self._store_thread = threading.Thread(
            target=self._store_scheduler_loop,
            daemon=True,
            name="NOVA_StoreScheduler",
        )
        self._store_thread.start()

        event_bus.log("INFO", "nova_server", "All Nova subsystems online.")
        event_bus.set_state("idle", "Sleeping — say 'Nova' to wake")

    def set_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._ws_loop = loop

    def _on_bus_event(self, event: Dict[str, Any]) -> None:
        if self._shutdown_once.is_set() and event.get("type") != "shutdown":
            return
        loop = self._ws_loop
        if not loop or loop.is_closed():
            return
        with self._ws_lock:
            if not self._ws_clients:
                return
        payload = json.dumps(event, default=str)
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast_raw(payload), loop)
        except RuntimeError:
            pass

    async def _broadcast_raw(self, payload: str) -> None:
        with self._ws_lock:
            clients = list(self._ws_clients)
        dead: List[WebSocket] = []
        for ws in clients:
            if not await _safe_ws_send_text(ws, payload):
                dead.append(ws)
        if dead:
            with self._ws_lock:
                for ws in dead:
                    self._ws_clients.discard(ws)

    async def _close_all_ws(self, code: int = 1001) -> None:
        with self._ws_lock:
            clients = list(self._ws_clients)
            self._ws_clients.clear()
        for ws in clients:
            await _safe_ws_close(ws, code=code)

    def _is_duplicate_request(self, text: str) -> bool:
        key = re.sub(r"\s+", " ", text.lower()).strip()
        if not key:
            return True
        now = time.monotonic()
        with self._dedup_lock:
            expired = [k for k, ts in self._recent_requests.items() if now - ts > 15.0]
            for k in expired:
                self._recent_requests.pop(k, None)
            prev = self._recent_requests.get(key)
            if prev is not None and (now - prev) < self._dedup_window_s:
                return True
            self._recent_requests[key] = now
        return False

    def _push_meet_result_to_overlay(self, question: str, result: Dict[str, Any]) -> None:
        if not self._meet_mode:
            return
        md_raw = str(result.get("full_markdown") or result.get("reply") or "").strip()
        md_clean = re.sub(r"`?\[RESEARCH\s*->\s*LOCAL\s*COMPOSE\]`?\s*(?:\(cached\))?", "", md_raw, flags=re.IGNORECASE)
        md_clean = re.sub(r"\n*\*Freshness note:[\s\S]*?\*\s*$", "", md_clean, flags=re.IGNORECASE)
        md_clean = re.sub(r"\n*###\s+Sources\s*\n[\s\S]*$", "", md_clean, flags=re.IGNORECASE).strip()

        fence_re = re.compile(r"(```[a-zA-Z0-9_+#.-]*[ \t]*\r?\n[\s\S]*?```)")
        segments = fence_re.split(md_clean)
        out_parts: List[str] = []
        bullets: List[str] = []
        for idx, seg in enumerate(segments):
            if idx % 2 == 1:
                out_parts.append(seg.rstrip("\r\n"))
            else:
                plain_lines: List[str] = []
                for ln in seg.splitlines():
                    s = ln.rstrip()
                    if s.startswith("### "):
                        plain_lines.append(s[4:].strip().upper())
                    elif s.startswith("## "):
                        plain_lines.append(s[3:].strip().upper())
                    elif s.startswith("# "):
                        plain_lines.append(s[2:].strip().upper())
                    else:
                        plain_lines.append(re.sub(r"\*\*([^*]+)\*\*", r"\1", s))
                    if re.match(r"^\s*[-*•]\s+", s):
                        bullets.append(s.lstrip("-*• ").strip())
                cleaned_seg = "\n".join(plain_lines).strip()
                if cleaned_seg:
                    out_parts.append(cleaned_seg)

        full_text = re.sub(r"\n{3,}", "\n\n", "\n\n".join(out_parts)).strip()
        spoken = str(result.get("spoken_summary") or "").strip()
        direct = spoken or (full_text.splitlines()[0] if full_text else "Done.")
        entry = {
            "question": question,
            "direct_answer": direct,
            "full_text": full_text or spoken,
            "bullets": bullets,
            "visual_context": "",
            "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
            "silent": True,
        }
        self.meet.record_answer(entry)
        event_bus.emit("meet_answer", entry)

    def _on_voice_command(self, text: str, source: str) -> None:
        if self._is_duplicate_request(text):
            event_bus.log("INFO", "nova_server", f"Ignored duplicate voice transcript: '{text}'")
            return
        if match_sleep_phrase(text):
            self.wake.sleep_session(reason="stop_listening")

            def _sleep_worker() -> None:
                self.agent.process_message(text, source=source, speak_reply=True)
                self.wake.sleep_session(reason="stop_listening")

            threading.Thread(target=_sleep_worker, daemon=True, name="NOVA_SleepTurn").start()
            return
        self.wake.touch_session(reason=source)

        def _worker() -> None:
            if self._meet_mode:
                event_bus.emit("meet_question", {"question": text, "reason": source})
            result = self.agent.process_message(text, source=source, speak_reply=not self._meet_mode)
            if self._meet_mode and result.get("ok"):
                self._push_meet_result_to_overlay(text, result)
            if result.get("sleep"):
                self.wake.sleep_session(reason="stop_listening")
            elif result.get("exit"):
                self.request_shutdown()

        threading.Thread(target=_worker, daemon=True, name="NOVA_VoiceTurn").start()

    def handle_chat_async(self, text: str, speak: bool = True, attachments: Optional[List[int]] = None) -> Dict[str, Any]:
        att_ids = [int(a) for a in (attachments or []) if str(a).isdigit()]
        if not att_ids and self._is_duplicate_request(text):
            return {"ok": True, "duplicate": True, "exit": False}
        is_sleep = match_sleep_phrase(text)
        if not is_sleep and not self._meet_mode:
            self.wake.touch_session(reason="chat")
        if self._meet_mode:
            event_bus.emit("meet_question", {"question": text, "reason": "chat"})
        result = self.agent.process_message(text, source="chat", speak_reply=(speak and not self._meet_mode), attachment_ids=att_ids or None)
        if self._meet_mode and result.get("ok"):
            self._push_meet_result_to_overlay(text, result)
        if is_sleep or result.get("sleep"):
            self.wake.sleep_session(reason="stop_listening")
        elif result.get("exit"):
            threading.Thread(target=self.request_shutdown, daemon=True).start()
        return result

    def build_status_snapshot(self) -> Dict[str, Any]:
        now = time.time()
        if now - self._last_weather_fetch > 600:
            self._last_weather_fetch = now
            threading.Thread(target=self._refresh_weather, daemon=True).start()

        stats = pc_controller.get_system_stats()
        alerts_text = reminder_engine.list_active()
        active_alerts_count = 0 if "no active" in alerts_text.lower() else len(alerts_text.split(","))
        from local_composer import is_local_compose_only, research_cache

        return {
            "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "state": event_bus.state,
            "state_detail": event_bus.state_detail,
            "local_compose_only": is_local_compose_only(),
            "research_cache_entries": research_cache.stats()["entries"],
            "meet_mode": bool(self._meet_mode),
            "wake_enabled": self.wake.wake_enabled,
            "session": self.wake.get_session_state(),
            "language": self.audio.get_language_state(),
            "speaking": self.audio.is_speaking(),
            "paused": self.audio.is_paused(),
            "active_mic_name": self.wake.current_mic_name,
            "mic_index": self.audio.selected_mic_index,
            "tts_voice": self.audio.voice,
            "weather": self._cached_weather,
            "smart_home_summary": smart_home_controller.get_summary(),
            "alerts_summary": alerts_text,
            "alerts_count": active_alerts_count,
            "schedule_count": len(load_schedule().get("events", [])),
            "spotify": media_controller.get_spotify_status(),
            "brain": self.agent.get_status(),
            "system": stats,
        }

    def _refresh_weather(self) -> None:
        try:
            city = os.getenv("NOVA_CITY", "").strip()
            if not city:
                try:
                    import urllib.request as _urlreq

                    req = _urlreq.Request("https://ipapi.co/json/", headers={"User-Agent": "Nova-Assistant/2.0"})
                    with _urlreq.urlopen(req, timeout=3.5) as resp:
                        geo = json.loads(resp.read().decode("utf-8"))
                    detected = str(geo.get("city") or "").strip()
                    if detected and detected.lower() not in ("cooria", "unknown", "none"):
                        city = detected
                except Exception:
                    city = ""
            report = get_live_weather(city if city else "auto")
            if "cooria" in report.lower() and city:
                report = re.sub(r"cooria", city, report, flags=re.IGNORECASE)
            elif "cooria" in report.lower():
                report = re.sub(r"Weather in Cooria:", "Weather (local):", report, flags=re.IGNORECASE)
            self._cached_weather = report
        except Exception as exc:
            event_bus.log("WARNING", "nova_server", "Weather refresh failed", exc)
            self._cached_weather = "Weather offline"

    def _fire_store_reminder(self, item: Dict[str, Any]) -> None:
        kind = str(item.get("kind") or "reminder").lower()
        text = str(item.get("message") or ("Alarm" if kind == "alarm" else "Reminder")).strip()
        label = "ALARM" if kind == "alarm" else "REMINDER"
        alert_msg = f"[{label}] {text}"
        spoken_msg = f"Boss, {kind}: {text}."
        event_bus.emit_message(
            "assistant",
            alert_msg,
            spoken_text=spoken_msg,
            tools=[{"name": f"store_{kind}", "status": "ok", "summary": text[:120]}],
            suggestions=["Show reminders", "Check my week"],
            model="nova_store",
            source="scheduler",
        )
        event_bus.log("INFO", "nova_server", f"Fired {kind}: {text}")
        try:
            show_toast(f"N.O.V.A. {label.title()}", text)
        except Exception as exc:
            event_bus.log("WARNING", "nova_server", "Toast notification failed", exc)
        try:
            play_chime("timer" if kind == "alarm" else "alert", block=False)
        except Exception as exc:
            event_bus.log("WARNING", "nova_server", "Chime playback failed", exc)
        if self.audio.is_speech_enabled():
            try:
                self.audio.speak(spoken_msg, save=False, interrupt=False)
            except Exception as exc:
                event_bus.log("WARNING", "nova_server", "Reminder TTS failed", exc)

    def _store_scheduler_loop(self) -> None:
        while not self._store_stop.is_set():
            try:
                purged = nova_store.purge_expired_memories()
                if purged:
                    event_bus.log("INFO", "nova_server", f"Purged {purged} expired TTL memory item(s).")
                due_items = nova_store.pop_due_reminders()
                for item in due_items:
                    if self._store_stop.is_set():
                        break
                    self._fire_store_reminder(item)
            except Exception as exc:
                event_bus.log("WARNING", "nova_server", "Store scheduler poll error", exc)
            self._store_stop.wait(timeout=10.0)

    def _telemetry_loop(self) -> None:
        self._refresh_weather()
        while not self._telemetry_stop.is_set():
            try:
                event_bus.emit("telemetry", {"status": self.build_status_snapshot()})
            except Exception as exc:
                event_bus.log("WARNING", "nova_server", "Telemetry push error", exc)
            self._telemetry_stop.wait(timeout=4.0)

    def execute_confirmation(self, confirm_id: str, approved: bool) -> Dict[str, Any]:
        item = event_bus.pop_confirmation(confirm_id)
        if not item:
            return {"ok": False, "error": "Confirmation token expired or not found."}
        if not approved:
            event_bus.log("INFO", "nova_server", f"User cancelled action: {item['description']}")
            return {"ok": True, "cancelled": True, "message": "Action cancelled, Boss."}

        action = item.get("action")
        payload = item.get("payload") or {}
        if action == "pc_power":
            res = pc_controller.request_power_action(payload.get("power_action", ""), confirmed=True)
            event_bus.log("INFO", "pc_controller", res.get("message") or res.get("error", ""))
            return res
        if action == "recycle_file":
            res = pc_controller.recycle_file_with_confirm(Path(payload.get("path", "")), confirmed=True)
            return res
        return {"ok": False, "error": f"Unknown confirmation action: {action}"}

    def shutdown(self) -> None:
        with self._shutdown_lock:
            if self._shutdown_once.is_set():
                return
            self._shutdown_once.set()

        event_bus.log("INFO", "nova_server", "Initiating graceful Nova shutdown...")
        self._store_stop.set()
        self._telemetry_stop.set()

        loop = self._ws_loop
        if loop and not loop.is_closed():
            try:
                fut = asyncio.run_coroutine_threadsafe(self._close_all_ws(1001), loop)
                fut.result(timeout=1.5)
            except Exception:
                pass

        try:
            screen_watcher.shutdown()
        except Exception as exc:
            print(f"[SHUTDOWN] screen watcher stop error: {exc}")

        try:
            music_engine.shutdown()
        except Exception as exc:
            print(f"[SHUTDOWN] music engine stop error: {exc}")

        try:
            capture_controller.shutdown()
        except Exception as exc:
            print(f"[SHUTDOWN] capture stop error: {exc}")

        try:
            self.wake.stop()
        except Exception as exc:
            print(f"[SHUTDOWN] wake stop error: {exc}")

        try:
            if hasattr(self, "meet"):
                self.meet.stop()
            if hasattr(self, "meet_overlay"):
                self.meet_overlay.destroy()
            event_bus.unsubscribe(self._relay_meet_event_to_overlay)
        except Exception as exc:
            print(f"[SHUTDOWN] meet stop error: {exc}")

        try:
            reminder_engine.stop()
        except Exception as exc:
            print(f"[SHUTDOWN] reminder stop error: {exc}")

        try:
            self.audio.shutdown()
        except Exception as exc:
            print(f"[SHUTDOWN] audio shutdown error: {exc}")

        with self._shutdown_lock:
            srv = self._uvicorn_server
            if srv is not None:
                srv.should_exit = True

    def immediate_shutdown(self, *, exit_process: bool = True) -> None:
        with self._shutdown_lock:
            if self._shutdown_once.is_set():
                return
            self._shutdown_requested.set()
        self._meet_mode = False
        try:
            self.audio.set_silent_mode(True)
            self.audio.stop_speaking(silent=True)
        except Exception:
            pass
        self.shutdown()
        win = self._webview_window
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        try:
            if sys.stdout is not None:
                sys.stdout.flush()
            if sys.stderr is not None:
                sys.stderr.flush()
        except Exception:
            pass
        if exit_process:
            os._exit(0)

    def request_shutdown(self) -> None:
        with self._shutdown_lock:
            if self._shutdown_requested.is_set() or self._shutdown_once.is_set():
                return
            self._shutdown_requested.set()

        def _teardown() -> None:
            try:
                if not self._shutdown_once.is_set():
                    self.audio.speak("Shutting down cleanly. Goodbye, Boss.", save=False, block=True, interrupt=True)
            except Exception:
                pass
            self.shutdown()
            win = self._webview_window
            if win is not None:
                try:
                    win.destroy()
                except Exception:
                    pass

        threading.Thread(target=_teardown, daemon=True, name="NOVA_Shutdown").start()

runtime: Optional[NovaRuntime] = None

def get_runtime() -> NovaRuntime:
    global runtime
    if runtime is None:
        runtime = NovaRuntime()
    return runtime

@asynccontextmanager
async def lifespan(app: FastAPI):
    rt = get_runtime()
    rt.set_event_loop(asyncio.get_running_loop())
    rt.start_background(enable_wake=rt._default_wake)
    yield
    rt.shutdown()

app = FastAPI(title="Nova Local HUD Backend", version="2.0.0", lifespan=lifespan)

if UI_DIR.exists():
    app.mount("/ui", StaticFiles(directory=str(UI_DIR)), name="ui")

@app.get("/")
async def index():
    index_file = UI_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="ui/index.html missing")
    return FileResponse(str(index_file))

@app.get("/api/status")
async def api_status():
    return get_runtime().build_status_snapshot()

@app.get("/api/snapshot")
async def api_snapshot():
    rt = get_runtime()
    snap = event_bus.get_snapshot()
    snap["status"] = rt.build_status_snapshot()
    snap["microphones"] = rt.audio.list_microphones()
    return snap

@app.post("/api/chat")
async def api_chat(req: ChatRequest):
    rt = get_runtime()
    result = await asyncio.to_thread(rt.handle_chat_async, req.text, req.speak, req.attachments)
    return JSONResponse(result)

@app.post("/api/upload")
async def api_upload(files: List[UploadFile] = File(...)):
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    saved: List[Dict[str, Any]] = []
    errors: List[str] = []
    for uf in files:
        orig_name = Path(uf.filename or "upload").name
        ext = Path(orig_name).suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXTS:
            msg = f"Unsupported file type '{ext or 'unknown'}' for '{orig_name}'."
            event_bus.log("WARNING", "nova_server", msg)
            errors.append(msg)
            continue
        safe_display = _sanitize_upload_filename(orig_name)
        stored_name = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}_{safe_display}"
        dest = (UPLOADS_DIR / stored_name).resolve()
        if not dest.is_relative_to(UPLOADS_DIR.resolve()):
            msg = f"Rejected invalid upload path for '{orig_name}'."
            event_bus.log("ERROR", "nova_server", msg)
            errors.append(msg)
            continue
        try:
            total = 0
            with open(dest, "wb") as out_f:
                while True:
                    chunk = await uf.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        raise ValueError("File exceeds 50 MB upload limit.")
                    out_f.write(chunk)
            mime = _UPLOAD_MIME_FALLBACKS.get(ext) or uf.content_type or mimetypes.guess_type(orig_name)[0] or "application/octet-stream"
            rec = nova_store.save_upload(orig_name, mime, str(dest))
            saved.append(rec)
            event_bus.log("INFO", "nova_server", f"Uploaded file '{orig_name}' ({total} bytes, {mime}, id={rec['id']}).")
        except Exception as exc:
            if dest.exists():
                try:
                    dest.unlink(missing_ok=True)
                except Exception:
                    pass
            msg = f"Upload failed for '{orig_name}': {type(exc).__name__}: {exc}"
            event_bus.log("ERROR", "nova_server", msg, exc)
            errors.append(msg)
    if not saved:
        return JSONResponse({"ok": False, "attachments": [], "errors": errors, "error": "; ".join(errors) or "No files saved."}, status_code=400)
    return JSONResponse({"ok": True, "attachments": saved, "errors": errors})

@app.get("/api/uploads")
async def api_uploads_list():
    return nova_store.list_uploads()

@app.get("/api/uploads/{upload_id}/file")
async def api_upload_file(upload_id: int):
    rec = nova_store.get_upload(upload_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Upload not found")
    fp = Path(str(rec.get("path") or "")).resolve()
    if not fp.is_file() or not fp.is_relative_to(UPLOADS_DIR.resolve()):
        raise HTTPException(status_code=404, detail="Uploaded file missing on disk")
    return FileResponse(str(fp), media_type=rec.get("mime_type") or "application/octet-stream", filename=rec.get("filename") or fp.name)

@app.delete("/api/uploads/{upload_id}")
async def api_upload_delete(upload_id: int):
    rt = get_runtime()
    res = nova_store.delete_upload(upload_id, uploads_root=UPLOADS_DIR)
    if res.get("removed_ids"):
        rm_set = set(res["removed_ids"])
        rt.agent._last_attachment_ids = [i for i in rt.agent._last_attachment_ids if i not in rm_set]
        rt.agent._emit_active_uploads()
    return JSONResponse(res, status_code=200 if res.get("ok") else 404)

@app.post("/api/uploads/clear-context")
async def api_uploads_clear_context():
    return get_runtime().agent.clear_active_uploads()

@app.post("/api/talk")
async def api_talk():
    get_runtime().wake.trigger_push_to_talk()
    return {"ok": True, "message": "Push-to-talk triggered."}

@app.post("/api/stop-speaking")
async def api_stop_speaking():
    get_runtime().audio.stop()
    return {"ok": True, "message": "Speech stopped."}

@app.post("/api/pause-speaking")
async def api_pause_speaking():
    ok = get_runtime().audio.pause()
    return {"ok": ok, "paused": get_runtime().audio.is_paused()}

@app.post("/api/resume-speaking")
async def api_resume_speaking():
    ok = get_runtime().audio.resume()
    return {"ok": ok, "paused": get_runtime().audio.is_paused()}

@app.post("/api/wake-mode")
async def api_wake_mode(req: WakeModeRequest):
    enabled = get_runtime().wake.set_wake_enabled(req.enabled)
    return {"ok": True, "wake_enabled": enabled}

@app.get("/api/mics")
async def api_mics():
    rt = get_runtime()
    return {"ok": True, "selected": rt.audio.selected_mic_index, "microphones": rt.audio.list_microphones()}

@app.post("/api/mics/select")
async def api_mics_select(req: MicSelectRequest):
    return get_runtime().audio.set_microphone(req.device_index)

@app.get("/api/briefing")
async def api_briefing():
    rt = get_runtime()
    res = await asyncio.to_thread(
        rt.handle_chat_async,
        "Give me my tactical flash briefing.",
        True,
    )
    return res

@app.get("/api/smart-home")
async def api_smart_home_get():
    return {"ok": True, "summary": smart_home_controller.get_summary(), "devices": smart_home_controller.devices}

@app.post("/api/smart-home")
async def api_smart_home_cmd(req: SmartHomeRequest):
    handled, resp = smart_home_controller.handle_command(req.command)
    return {"ok": handled, "message": resp, "devices": smart_home_controller.devices}

@app.get("/api/alerts")
async def api_alerts():
    return {"ok": True, "summary": reminder_engine.list_active(), "store": nova_store.list_reminders()}

@app.get("/api/memories")
async def api_memories(q: str = "", limit: int = 30, tier: str = ""):
    store_rows = nova_store.search_memories(q, limit=limit, tier=tier or None)
    forever_rows = [r for r in store_rows if r.get("tier") == "forever"]
    ttl_rows = [r for r in store_rows if r.get("tier") != "forever"]
    legacy_rows = [] if tier else search_memories_db(q, limit=limit)
    return {
        "ok": True,
        "memories": store_rows or legacy_rows,
        "store_memories": store_rows,
        "forever_memories": forever_rows,
        "ttl_memories": ttl_rows,
    }

@app.post("/api/memories/purge")
async def api_memories_purge():
    purged = nova_store.purge_expired_memories()
    return {"ok": True, "purged": purged}

@app.post("/api/code/save")
async def api_code_save(req: SaveCodeRequest):
    res = save_code_to_workspace(req.path, req.content)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)

@app.post("/api/confirm")
async def api_confirm(req: ConfirmRequest):
    res = get_runtime().execute_confirmation(req.confirm_id, req.approved)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)

@app.get("/api/platforms")
async def api_platforms():
    from platform_executor import list_all_platforms_status

    return {"ok": True, "platforms": list_all_platforms_status()}

@app.get("/api/research/cache")
async def api_research_cache():
    from local_composer import is_local_compose_only, research_cache

    return {
        "ok": True,
        "local_compose_only": is_local_compose_only(),
        "cache": research_cache.stats(),
    }

@app.post("/api/research/cache/clear")
async def api_research_cache_clear():
    from local_composer import research_cache

    cleared = research_cache.clear()
    return {"ok": True, "cleared": cleared}

class MailOpenRequest(BaseModel):
    provider: str = "gmail"
    url: Optional[str] = None

class MailDraftRequest(BaseModel):
    target: str
    body: str = ""
    provider: Optional[str] = None

@app.get("/api/mail/status")
async def api_mail_status():
    from mail_assistant import mail_assistant

    return {"ok": True, "mail": mail_assistant.get_status()}

@app.get("/api/mail/messages")
async def api_mail_messages(provider: Optional[str] = None):
    from mail_assistant import mail_assistant

    return {"ok": True, "messages": mail_assistant.get_last_messages(provider=provider)}

@app.post("/api/mail/open")
async def api_mail_open(req: MailOpenRequest):
    from mail_assistant import mail_assistant

    return mail_assistant.open_inbox(req.provider, url=req.url)

@app.post("/api/mail/draft")
async def api_mail_draft(req: MailDraftRequest):
    from mail_assistant import mail_assistant

    d_res = mail_assistant.draft_reply(req.target, req.body, provider=req.provider)
    if not d_res.get("ok"):
        return JSONResponse(d_res, status_code=404)
    pf = auto_fixer.queue_email_reply(d_res["draft"])
    return {"ok": True, "draft": d_res["draft"], "pending_fix": pf.to_dict()}

class CrossDeviceRequest(BaseModel):
    app: str
    query: str = ""
    target: str = "laptop"

@app.post("/api/devices/open")
async def api_devices_open(req: CrossDeviceRequest):
    from home_controller import home_controller
    from media_controller import media_controller

    tgt = (req.target or "laptop").lower().strip()
    app_n = (req.app or "").strip()
    qry = (req.query or "").strip()
    results: List[Dict[str, Any]] = []
    if tgt in ("laptop", "both"):
        results.append(media_controller.open_laptop_app_or_ott(app_n, qry))
    if tgt in ("tv", "both"):
        tr = home_controller.tv_search_and_open(qry, app_name=app_n) if qry else home_controller.tv_open_app(app_n)
        tr.setdefault("device", "tv")
        tr.setdefault("app", tr.get("app_name") or app_n)
        tr.setdefault("method", tr.get("method") or ("tv_search" if qry else "tv_app"))
        tr.setdefault("fallback_reason", tr.get("fallback_reason") or "")
        results.append(tr)
    payload = {"app": app_n, "query": qry, "target": tgt, "results": results}
    event_bus.emit("device_status", payload)
    return {"ok": any(r.get("ok") for r in results), **payload}

@app.post("/api/deliverable/open-file")
async def api_deliverable_open_file(req: DeliverablePathRequest):
    p = Path(req.path or "").resolve()
    if not p.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    try:
        if sys.platform == "win32":
            os.startfile(str(p))
        return {"ok": True, "path": str(p)}
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

@app.post("/api/deliverable/open-folder")
async def api_deliverable_open_folder(req: DeliverablePathRequest):
    p = Path(req.path or "").resolve()
    if not p.exists():
        raise HTTPException(status_code=404, detail="Path not found")
    try:
        if sys.platform == "win32":
            import subprocess as _sp

            if p.is_file():
                _sp.Popen(["explorer.exe", f"/select,{p}"])
            else:
                os.startfile(str(p))
        return {"ok": True, "path": str(p)}
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

@app.get("/api/autofix/pending")
async def api_autofix_pending():
    pf = auto_fixer.get_pending()
    return {"ok": True, "pending_fix": pf.to_dict() if pf else None}

@app.post("/api/autofix/execute")
async def api_autofix_execute():
    return auto_fixer.execute_pending_fix(exports_dir=BASE_DIR / "exports")

@app.post("/api/autofix/clear")
async def api_autofix_clear():
    auto_fixer.clear_pending()
    return {"ok": True}

@app.post("/api/analyze/local")
async def api_analyze_local(req: LocalAnalyzeRequest):
    from local_analyzer import run_local_checks

    target = req.path.strip() if req.path.strip() else req.content
    report = run_local_checks(req.target_type, target, language=req.language.strip() or None)
    return {"ok": True, "report": report.to_dict()}

@app.get("/api/watch/status")
async def api_watch_status():
    return {"ok": True, **screen_watcher.get_status()}

@app.post("/api/watch/toggle")
async def api_watch_toggle(req: WatchToggleRequest):
    if req.enabled:
        return screen_watcher.start(live_alerts=req.live_alerts)
    return screen_watcher.stop()

@app.post("/api/watch/live-alerts")
async def api_watch_live_alerts(req: WatchLiveAlertsRequest):
    return screen_watcher.set_live_alerts(req.enabled)

@app.post("/api/watch/clear-findings")
async def api_watch_clear_findings():
    return screen_watcher.clear_findings()

class MeetToggleRequest(BaseModel):
    enabled: bool = False

@app.get("/api/meet/status")
async def api_meet_status():
    rt = get_runtime()
    return {"ok": True, **rt.meet.get_status(), "overlay": bool(rt._meet_mode), "overlay_status": rt.meet_overlay.get_status(), "clickthrough": bool(rt._meet_clickthrough), "answers": rt.meet.get_answers()}

@app.post("/api/meet/toggle")
async def api_meet_toggle(req: MeetToggleRequest):
    return get_runtime().set_meet_mode(req.enabled)

@app.post("/api/meet/clickthrough")
async def api_meet_clickthrough(req: MeetToggleRequest):
    return get_runtime().set_meet_clickthrough(req.enabled)

@app.post("/api/meet/answer-now")
async def api_meet_answer_now():
    return await asyncio.to_thread(get_runtime().trigger_meet_answer_now)

@app.post("/api/meet/pause-on-mic")
async def api_meet_pause_on_mic(req: MeetToggleRequest):
    enabled = get_runtime().meet.set_pause_on_mic(req.enabled)
    return {"ok": True, "pause_on_mic": enabled}

@app.post("/api/meet/clear")
async def api_meet_clear():
    rt = get_runtime()
    rt.meet.clear_answers()
    event_bus.emit("meet_answers_cleared", {})
    return {"ok": True}

@app.post("/api/window/mini-mode")
async def api_window_mini_mode(req: MiniModeRequest):
    return get_runtime().set_mini_mode(req.enabled)

@app.post("/api/window/move")
async def api_window_move(req: WindowMoveRequest):
    return get_runtime().move_window_delta(req.dx, req.dy)

@app.post("/api/shutdown")
async def api_shutdown():
    get_runtime().request_shutdown()
    return {"ok": True, "message": "Graceful shutdown initiated."}

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    rt = get_runtime()
    try:
        await ws.accept()
    except _WS_CLOSE_EXCEPTIONS:
        return
    with rt._ws_lock:
        rt._ws_clients.add(ws)
    try:
        snap = event_bus.get_snapshot()
        snap["type"] = "snapshot"
        snap["status"] = rt.build_status_snapshot()
        snap["microphones"] = rt.audio.list_microphones()
        snap["active_uploads"] = rt.agent.get_active_uploads_meta()
        snap["mini_mode"] = bool(rt._mini_mode)
        snap["watch"] = screen_watcher.get_status()
        snap["meet"] = {**rt.meet.get_status(), "overlay": bool(rt._meet_mode), "overlay_native": True, "overlay_status": rt.meet_overlay.get_status(), "clickthrough": bool(rt._meet_clickthrough), "answers": rt.meet.get_answers()}
        if not await _safe_ws_send_text(ws, json.dumps(snap, default=str)):
            return

        while not rt._shutdown_once.is_set():
            try:
                raw = await ws.receive_text()
            except _WS_CLOSE_EXCEPTIONS:
                break
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                if not await _safe_ws_send_text(ws, json.dumps({"type": "log", "level": "ERROR", "source": "ws", "message": "Invalid JSON"})):
                    break
                continue

            mtype = msg.get("type")
            if mtype == "chat":
                text = str(msg.get("text", "")).strip()
                speak = bool(msg.get("speak", True))
                att_ids = msg.get("attachments") or []
                rt.audio.set_speech_enabled(speak)
                if text or att_ids:
                    threading.Thread(
                        target=rt.handle_chat_async,
                        args=(text, speak, att_ids),
                        daemon=True,
                        name="NOVA_ChatTurn",
                    ).start()
            elif mtype == "talk":
                rt.wake.trigger_push_to_talk()
            elif mtype == "stop_speaking":
                rt.audio.stop()
            elif mtype == "wake_mode":
                rt.wake.set_wake_enabled(bool(msg.get("enabled", False)))
            elif mtype == "tts_mode":
                rt.audio.set_speech_enabled(bool(msg.get("enabled", True)))
            elif mtype == "hud_ready":
                speak_pref = bool(msg.get("speak", True))
                rt.audio.set_speech_enabled(speak_pref)
                rt.maybe_send_startup_greeting(speak=speak_pref)
            elif mtype == "mini_mode":
                rt.set_mini_mode(bool(msg.get("enabled", False)))
            elif mtype == "move_window":
                rt.move_window_delta(int(msg.get("dx", 0)), int(msg.get("dy", 0)))
            elif mtype == "watch_toggle":
                if bool(msg.get("enabled", False)):
                    screen_watcher.start(live_alerts=msg.get("live_alerts"))
                else:
                    screen_watcher.stop()
            elif mtype == "watch_live_alerts":
                screen_watcher.set_live_alerts(bool(msg.get("enabled", False)))
            elif mtype == "ping":
                if not await _safe_ws_send_text(ws, json.dumps({"type": "pong"})):
                    break
            elif mtype == "shutdown":
                rt.request_shutdown()
                break
    except _WS_CLOSE_EXCEPTIONS:
        pass
    except Exception as exc:
        if not rt._shutdown_once.is_set():
            event_bus.log("WARNING", "ws", "WebSocket error", exc)
    finally:
        with rt._ws_lock:
            rt._ws_clients.discard(ws)
        await _safe_ws_close(ws, code=1000)

def _find_free_port(preferred: int = 8765) -> int:
    for port in (preferred, *range(8766, 8790)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])

def _wait_for_server(host: str, port: int, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.1)
    return False

def launch_hud(host: str = "127.0.0.1", port: int = 0, browser_only: bool = False, enable_wake: bool = True) -> None:
    chosen_port = port or _find_free_port(8765)
    url = f"http://{host}:{chosen_port}"

    rt = get_runtime()
    rt._default_wake = enable_wake

    config = uvicorn.Config(
        app,
        host=host,
        port=chosen_port,
        log_level="warning",
        access_log=False,
        log_config=None,
    )
    server = uvicorn.Server(config)
    rt._uvicorn_server = server

    server_thread = threading.Thread(target=server.run, daemon=True, name="NOVA_FastAPI")
    server_thread.start()

    if not _wait_for_server(host, chosen_port, timeout=12.0):
        print(f"[ERROR] Server failed to start at {url}")
        rt.shutdown()
        sys.exit(1)

    print(f"\n[*] N.O.V.A. HUD Backend online at {url}")
    print("[*] Press Ctrl+C or click Shutdown in the HUD to exit cleanly.\n")

    use_browser = browser_only
    if not use_browser:
        try:
            import webview

            window = webview.create_window(
                title="N.O.V.A. — Tactical Desktop AI",
                url=url,
                width=1280,
                height=820,
                min_size=(140, 140),
                background_color="#070b12",
            )
            rt._webview_window = window

            def _on_closed() -> None:
                rt.shutdown()

            window.events.closed += _on_closed
            webview.start(debug=False)
            rt.shutdown()
            server_thread.join(timeout=3.0)
            return
        except Exception as exc:
            event_bus.log("WARNING", "nova_server", "pywebview unavailable; opening default browser instead", exc)
            use_browser = True

    if use_browser:
        webbrowser.open(url)
        try:
            while server_thread.is_alive() and not rt._shutdown_once.is_set():
                time.sleep(0.4)
        except KeyboardInterrupt:
            print("\n[*] KeyboardInterrupt received. Shutting down...")
        finally:
            rt.shutdown()
            server_thread.join(timeout=3.0)

def run_smoke_tests(test_tts: bool, test_mic: bool, test_brain: bool) -> int:
    failed = False
    audio = AudioEngine()
    try:
        if test_tts:
            print("\n=== TTS Smoke Test ===")
            res = audio.test_tts()
            print(json.dumps(res, indent=2))
            if not res.get("ok"):
                failed = True

        if test_mic:
            print("\n=== Microphone Smoke Test ===")
            mics = audio.list_microphones()
            print(f"Detected {len(mics)} non-loopback input device(s):")
            for m in mics:
                mark = " (DEFAULT)" if m["is_default"] else ""
                print(f"  [{m['index']}] {m['name']} — {m['channels']}ch @ {m['sample_rate']}Hz{mark}")
            if not mics:
                print("[ERROR] No valid microphones found!")
                failed = True
            else:
                print("\nListening for up to 5 seconds (speak Hinglish or English, or stay silent to test timeout)...")
                res = audio.listen_once(timeout=5.0, phrase_time_limit=6.0, ambient_duration=0.3, emit_state=False)
                print(json.dumps(res, indent=2))
                if not res.get("ok") and res.get("error") not in ("timeout", "no_speech"):
                    failed = True

        if test_brain:
            print("\n=== Gemini Brain & Tool-Calling Smoke Test ===")
            agent = AgentRouter(speak_fn=None)
            res = agent.smoke_test()
            print(json.dumps(res, indent=2))
            if not res.get("ok"):
                failed = True
    finally:
        audio.shutdown()

    return 1 if failed else 0

def main() -> None:
    parser = argparse.ArgumentParser(description="N.O.V.A. v2 Desktop HUD & Backend")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0, help="Port to bind (0 = auto free port starting 8765)")
    parser.add_argument("--browser", action="store_true", help="Open HUD in default browser instead of pywebview")
    parser.add_argument("--no-wake", action="store_true", help="Start with continuous wake-word mode paused")
    parser.add_argument("--wake", action="store_true", help="Force continuous wake-word mode enabled (default)")
    parser.add_argument("--test-tts", action="store_true", help="Run TTS synthesis/playback/cleanup smoke test")
    parser.add_argument("--test-mic", action="store_true", help="Run microphone enumeration & STT smoke test")
    parser.add_argument("--test-brain", action="store_true", help="Run Gemini tool-calling brain smoke test")
    args = parser.parse_args()

    if args.test_tts or args.test_mic or args.test_brain:
        code = run_smoke_tests(args.test_tts, args.test_mic, args.test_brain)
        sys.exit(code)

    launch_hud(
        host=args.host,
        port=args.port,
        browser_only=args.browser,
        enable_wake=(not args.no_wake),
    )

if __name__ == "__main__":
    main()

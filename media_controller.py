from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from nova_events import event_bus

try:
    import spotipy
    from spotipy.oauth2 import SpotifyOAuth
except Exception:
    spotipy = None
    SpotifyOAuth = None

try:
    import yt_dlp
except Exception:
    yt_dlp = None

BASE_DIR = Path(__file__).resolve().parent
SPOTIFY_CACHE_PATH = str(BASE_DIR / ".spotipy_cache")
SPOTIFY_SCOPES = "user-read-playback-state user-modify-playback-state user-read-currently-playing"

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3

def _tap_vk(vk_code: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        user32.keybd_event(vk_code, 0, 0, 0)
        user32.keybd_event(vk_code, 0, 2, 0)
        return True
    except Exception as exc:
        event_bus.log("WARNING", "media_controller", f"Media key tap failed (0x{vk_code:X})", exc)
        return False

_APP_SIGNATURES: Dict[str, Dict[str, Any]] = {
    "prime_video": {
        "display_name": "Amazon Prime Video",
        "appx_pattern": "PrimeVideo|AmazonVideo",
        "shortcut_keywords": ("prime video", "amazon prime"),
        "app_path_keys": ("primevideo", "amazonprime"),
        "folder_keywords": ("prime video", "amazon prime"),
    },
    "netflix": {
        "display_name": "Netflix",
        "appx_pattern": "Netflix",
        "shortcut_keywords": ("netflix",),
        "app_path_keys": ("netflix",),
        "folder_keywords": ("netflix",),
    },
    "jiohotstar": {
        "display_name": "JioHotstar",
        "appx_pattern": "Hotstar|JioHotstar|JioCinema",
        "shortcut_keywords": ("jiohotstar", "hotstar", "jiocinema"),
        "app_path_keys": ("hotstar", "jiohotstar"),
        "folder_keywords": ("hotstar", "jiohotstar"),
    },
    "jiocinema": {
        "display_name": "JioCinema",
        "appx_pattern": "JioCinema",
        "shortcut_keywords": ("jiocinema",),
        "app_path_keys": ("jiocinema",),
        "folder_keywords": ("jiocinema",),
    },
    "spotify": {
        "display_name": "Spotify",
        "appx_pattern": "SpotifyAB\\.SpotifyMusic|Spotify",
        "shortcut_keywords": ("spotify",),
        "app_path_keys": ("spotify.exe",),
        "folder_keywords": ("spotify",),
    },
}

class MediaController:

    def __init__(self) -> None:
        self._spotify_client: Any = None
        self._spotify_mode: str = "fallback"
        self._app_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._init_spotify()

    def check_platform_installed(self, platform: str, force_refresh: bool = False) -> Dict[str, Any]:
        key = platform.lower().strip()
        sig = _APP_SIGNATURES.get(key)
        if not sig:
            return {"installed": True, "method": "web_only", "display_name": platform, "target": ""}

        now = time.time()
        cached = self._app_cache.get(key)
        if not force_refresh and cached and (now - cached[0]) < 120.0:
            return dict(cached[1])

        res: Dict[str, Any] = {
            "installed": False,
            "method": "none",
            "display_name": sig["display_name"],
            "target": "",
            "package_family": "",
        }

        if sys.platform == "win32":
            try:
                from pc_controller import find_start_app_id

                hit = find_start_app_id(key, refresh=force_refresh)
                if hit:
                    aid = hit["app_id"]
                    res.update(
                        {
                            "installed": True,
                            "method": "start_apps",
                            "app_id": aid,
                            "name": hit["name"],
                            "target": f"shell:AppsFolder\\{aid}",
                        }
                    )
            except Exception as exc:
                event_bus.log("WARNING", "media_controller", f"Get-StartApps check failed for {key}", exc)

            if not res["installed"]:
                try:
                    ps_cmd = (
                        f"Get-AppxPackage | Where-Object {{ $_.Name -match '{sig['appx_pattern']}' }} "
                        "| Select-Object -First 1 -ExpandProperty PackageFamilyName"
                    )
                    proc = subprocess.run(
                        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                        capture_output=True,
                        text=True,
                        timeout=8,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    pfn = (proc.stdout or "").strip()
                    if pfn:
                        res.update({"installed": True, "method": "appx", "package_family": pfn, "target": f"shell:AppsFolder\\{pfn}!App"})
                except Exception as exc:
                    event_bus.log("WARNING", "media_controller", f"Appx check failed for {key}", exc)

            if not res["installed"]:
                shortcut_roots = [
                    Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
                    Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
                    Path(os.environ.get("USERPROFILE", "")) / "Desktop",
                ]
                for root in shortcut_roots:
                    if not root.exists():
                        continue
                    try:
                        for lnk in root.rglob("*.lnk"):
                            lname = lnk.stem.lower()
                            if any(kw in lname for kw in sig["shortcut_keywords"]):
                                res.update({"installed": True, "method": "shortcut_or_pwa", "target": str(lnk)})
                                break
                    except Exception:
                        continue
                    if res["installed"]:
                        break

            if not res["installed"]:
                try:
                    import winreg

                    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                        try:
                            with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths") as base_k:
                                idx = 0
                                while True:
                                    try:
                                        sub_name = winreg.EnumKey(base_k, idx)
                                        idx += 1
                                    except OSError:
                                        break
                                    if any(k in sub_name.lower() for k in sig["app_path_keys"]):
                                        with winreg.OpenKey(base_k, sub_name) as app_k:
                                            exe_path, _ = winreg.QueryValueEx(app_k, "")
                                            res.update({"installed": True, "method": "registry_app_path", "target": str(exe_path)})
                                            break
                        except OSError:
                            continue
                        if res["installed"]:
                            break
                except Exception:
                    pass

            if not res["installed"]:
                folder_roots = [
                    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
                    Path(os.environ.get("PROGRAMFILES", "")),
                    Path(os.environ.get("PROGRAMFILES(X86)", "")),
                    Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data" / "Default" / "Web Applications",
                    Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "User Data" / "Default" / "Web Applications",
                ]
                for root in folder_roots:
                    if not root.exists():
                        continue
                    try:
                        for child in root.iterdir():
                            if any(kw in child.name.lower() for kw in sig["folder_keywords"]):
                                res.update({"installed": True, "method": "install_folder", "target": str(child)})
                                break
                    except Exception:
                        continue
                    if res["installed"]:
                        break

        self._app_cache[key] = (now, dict(res))
        return res

    def _force_foreground_hwnd(self, hwnd: int) -> bool:
        if sys.platform != "win32" or not hwnd:
            return False
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)
            else:
                user32.ShowWindow(hwnd, 5)
            try:
                user32.AllowSetForegroundWindow(-1)
            except Exception:
                pass
            fg_hwnd = user32.GetForegroundWindow()
            cur_tid = kernel32.GetCurrentThreadId()
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
            attached_fg = False
            attached_tgt = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
                if tgt_tid and tgt_tid != cur_tid:
                    attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
                user32.BringWindowToTop(hwnd)
                res = bool(user32.SetForegroundWindow(hwnd))
            finally:
                if attached_fg:
                    user32.AttachThreadInput(cur_tid, fg_tid, False)
                if attached_tgt:
                    user32.AttachThreadInput(cur_tid, tgt_tid, False)
            time.sleep(0.15)
            return bool(user32.GetForegroundWindow() == hwnd) or res
        except Exception as exc:
            event_bus.log("INFO", "media_controller", f"SetForegroundWindow fallback note: {exc}")
            return False

    def _foreground_window_title(self) -> str:
        if sys.platform != "win32":
            return ""
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return ""
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            return buf.value.strip()
        except Exception:
            return ""

    def _is_window_focused(self, title_keywords: Tuple[str, ...]) -> bool:
        fg_title = self._foreground_window_title().lower()
        return bool(fg_title) and any(kw in fg_title for kw in title_keywords)

    def _window_class_name(self, hwnd: int) -> str:
        if sys.platform != "win32" or not hwnd:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(128)
            ctypes.windll.user32.GetClassNameW(hwnd, buf, 128)
            return buf.value.strip()
        except Exception:
            return ""

    def _wait_for_window(
        self,
        title_keywords: Tuple[str, ...],
        timeout_s: float = 12.0,
        poll_s: float = 0.35,
    ) -> Tuple[Optional[Any], bool]:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                import pygetwindow as _gw

                matches = []
                for w in _gw.getAllWindows():
                    wt = (w.title or "").strip().lower()
                    if wt and any(kw in wt for kw in title_keywords):
                        hwnd = int(getattr(w, "_hWnd", 0) or 0)
                        cls = self._window_class_name(hwnd)
                        prio = 0 if cls in ("ApplicationFrameWindow", "Chrome_WidgetWin_1") else 1
                        matches.append((prio, w))
                if matches:
                    matches.sort(key=lambda pair: pair[0])
                    win = matches[0][1]
                    focused = False
                    hwnd = getattr(win, "_hWnd", 0)
                    if hwnd:
                        focused = self._force_foreground_hwnd(int(hwnd))
                    if not focused:
                        try:
                            if getattr(win, "isMinimized", False):
                                win.restore()
                            win.activate()
                            time.sleep(0.25)
                            focused = self._is_window_focused(title_keywords)
                        except Exception:
                            focused = False
                    return win, focused
            except Exception:
                pass
            time.sleep(poll_s)
        return None, False

    def focus_browser_window(self, browser: Optional[str] = None, timeout_s: float = 4.0) -> Dict[str, Any]:
        b_low = (browser or "").strip().lower()
        if "chrome" in b_low:
            kws: Tuple[str, ...] = ("google chrome", "chrome")
        elif "brave" in b_low:
            kws = ("brave",)
        elif "edge" in b_low:
            kws = ("microsoft edge", "edge")
        elif "firefox" in b_low:
            kws = ("firefox",)
        else:
            kws = ("netflix", "prime video", "google chrome", "microsoft edge", "brave", "firefox", "chrome", "edge")
        win, focused = self._wait_for_window(kws, timeout_s=timeout_s, poll_s=0.35)
        if win is not None and focused:
            step = f"browser_focused:{getattr(win, 'title', '')[:60]}"
            event_bus.log("INFO", "media_controller", f"Browser focus step: {step}")
            return {"ok": True, "focused": True, "title": getattr(win, "title", ""), "step": step}
        if win is not None:
            step = f"browser_found_not_focused:{getattr(win, 'title', '')[:60]}"
            event_bus.log("WARNING", "media_controller", f"Browser focus step: {step}")
            return {"ok": True, "focused": False, "title": getattr(win, "title", ""), "step": step}
        step = "browser_window_not_detected"
        event_bus.log("INFO", "media_controller", f"Browser focus step: {step}")
        return {"ok": False, "focused": False, "title": "", "step": step}

    def _retry_foreground_focus(
        self,
        win: Any,
        keywords: Tuple[str, ...],
        *,
        wait_s: float = 0.65,
    ) -> bool:
        time.sleep(wait_s)
        try:
            hwnd = getattr(win, "_hWnd", 0)
            if hwnd and self._force_foreground_hwnd(int(hwnd)):
                return True
        except Exception:
            pass
        try:
            if getattr(win, "isMinimized", False):
                win.restore()
            win.activate()
            time.sleep(0.25)
            if self._is_window_focused(keywords):
                return True
        except Exception:
            pass
        re_win, re_focused = self._wait_for_window(keywords, timeout_s=2.5, poll_s=0.35)
        return bool(re_win is not None and re_focused)

    def _automate_ott_search_and_play(
        self,
        platform: str,
        title: str,
        *,
        display_name: str,
        fallback_url: str = "",
        browser: Optional[str] = None,
    ) -> Dict[str, Any]:
        kw_map: Dict[str, Tuple[str, ...]] = {
            "prime_video": ("prime video", "amazon prime"),
            "netflix": ("netflix",),
            "jiohotstar": ("jiohotstar", "hotstar"),
            "jiocinema": ("jiocinema",),
        }
        keywords = kw_map.get(platform, (display_name.lower(),))
        steps: List[str] = ["native_app_launched"]

        win, focused = self._wait_for_window(keywords, timeout_s=12.0, poll_s=0.35)
        if win is None:
            steps.append("window_not_found")
            event_bus.log("WARNING", "media_controller", f"{display_name} window did not appear within 12s for '{title}'.")
            return self._ott_native_manual_notice(display_name, title, steps, reason="app_window_not_found")

        steps.append(f"window_found:{(getattr(win, 'title', '') or '')[:50]}")
        if not focused:
            steps.append("focus_retry_initial")
            focused = self._retry_foreground_focus(win, keywords, wait_s=0.7)
            steps.append("focus_retry_ok" if focused else "focus_retry_failed")
        if not focused:
            steps.append("foreground_focus_failed")
            event_bus.log("WARNING", "media_controller", f"{display_name} window found but could not gain foreground focus after retry.")
            return self._ott_native_manual_notice(display_name, title, steps, reason="focus_denied")

        steps.append("foreground_focused")
        time.sleep(2.2)

        uia_ok = False
        try:
            import uiautomation as _auto

            hwnd = getattr(win, "_hWnd", 0)
            root = _auto.ControlFromHandle(int(hwnd)) if hwnd else _auto.GetForegroundControl()
            search_ctrl = root.EditControl(searchDepth=10, RegexName="(?i)search")
            if not search_ctrl.Exists(1.0, 0.2):
                btn = root.ButtonControl(searchDepth=10, RegexName="(?i)search")
                if btn.Exists(1.0, 0.2):
                    btn.Click(simulateMove=False)
                    steps.append("uia_clicked_search_button")
                    time.sleep(0.5)
                    search_ctrl = root.EditControl(searchDepth=10, RegexName="(?i)search")
            if search_ctrl.Exists(1.0, 0.2):
                search_ctrl.Click(simulateMove=False)
                search_ctrl.SendKeys("{Ctrl}a")
                search_ctrl.SendKeys(title + "{Enter}")
                steps.append("uia_typed_search_and_enter")
                uia_ok = True
        except Exception:
            uia_ok = False

        if not uia_ok:
            try:
                import pyautogui as _pg
                import pyperclip as _clip

                if not self._is_window_focused(keywords):
                    steps.append("focus_retry_before_search")
                    if self._retry_foreground_focus(win, keywords, wait_s=0.5):
                        steps.append("focus_retry_ok")
                    else:
                        steps.append("focus_lost_before_search")
                        return self._ott_native_manual_notice(display_name, title, steps, reason="focus_lost")

                _clip.copy(title)
                if platform == "prime_video":
                    _pg.hotkey("ctrl", "f")
                    steps.append("sent_ctrl_f")
                    time.sleep(0.45)
                else:
                    _pg.press("/")
                    steps.append("sent_slash_search")
                    time.sleep(0.45)

                if not self._is_window_focused(keywords):
                    steps.append("focus_retry_during_search")
                    if self._retry_foreground_focus(win, keywords, wait_s=0.5):
                        steps.append("focus_retry_ok")
                    else:
                        steps.append("focus_lost_during_search")
                        return self._ott_native_manual_notice(display_name, title, steps, reason="focus_lost")

                _pg.hotkey("ctrl", "a")
                _pg.hotkey("ctrl", "v")
                time.sleep(0.25)
                _pg.press("enter")
                steps.append("pasted_title_and_enter")
            except Exception as exc:
                steps.append(f"keyboard_search_failed:{type(exc).__name__}")
                event_bus.log("WARNING", "media_controller", f"{display_name} keyboard automation failed for '{title}'", exc)
                return self._ott_native_manual_notice(display_name, title, steps, reason="automation_error")

        event_bus.log("INFO", "media_controller", f"{display_name} automation steps for '{title}': {steps}")
        if uia_ok:
            return {
                "ok": True,
                "automation_steps": steps,
                "fallback_used": False,
                "manual_search_needed": False,
                "message": f"Opened {display_name} app and searched for '{title}'.",
            }
        return {
            "ok": True,
            "automation_steps": steps,
            "fallback_used": False,
            "manual_search_needed": False,
            "message": f"Opened {display_name} app and sent search for '{title}'. Results are left open inside the app.",
        }

    def _ott_native_manual_notice(
        self,
        display_name: str,
        title: str,
        steps: List[str],
        reason: str,
    ) -> Dict[str, Any]:
        short_name = "Prime Video" if "prime" in display_name.lower() else display_name
        msg = (
            f"Boss, {short_name} is open, but I couldn't complete the in-app search automatically—"
            f"please search '{title}' inside the app."
        )
        event_bus.log("WARNING", "media_controller", f"{short_name} native search incomplete ({reason}): {steps}")
        return {
            "ok": True,
            "automation_steps": steps,
            "fallback_used": False,
            "manual_search_needed": True,
            "reason": reason,
            "message": msg,
        }

    def _has_uri_protocol(self, proto: str) -> bool:
        if sys.platform != "win32" or not proto:
            return False
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, proto) as k:
                winreg.QueryValueEx(k, "URL Protocol")
                return True
        except OSError:
            return False
        except Exception:
            return False

    def _build_native_deep_link(self, platform: str, direct_url: str, title: str = "") -> Optional[str]:
        if not direct_url:
            return None
        try:
            parsed = urllib.parse.urlparse(direct_url)
            qs = urllib.parse.parse_qs(parsed.query)
        except Exception:
            return None

        if platform == "prime_video":
            gti = (qs.get("gti") or [""])[0].strip()
            for proto in ("primevideo", "aiv"):
                if self._has_uri_protocol(proto):
                    if gti:
                        return f"{proto}://detail?gti={urllib.parse.quote(gti)}"
                    return f"{proto}://search?phrase={urllib.parse.quote(title.strip())}" if title.strip() else None
        elif platform == "netflix":
            if self._has_uri_protocol("netflix"):
                m = re.search(r"/title/(\d+)", parsed.path)
                if m:
                    return f"netflix://title/{m.group(1)}"
        elif platform == "jiohotstar":
            for proto in ("jiohotstar", "hotstar"):
                if self._has_uri_protocol(proto) and parsed.path:
                    return f"{proto}://{parsed.path.lstrip('/')}"
        elif platform in ("jiocinema", "zee5", "sonyliv"):
            if self._has_uri_protocol(platform) and parsed.path:
                return f"{platform}://{parsed.path.lstrip('/')}"
        return None

    def launch_installed_app(
        self,
        platform: str,
        title: str = "",
        browser_search_url: str = "",
        browser: Optional[str] = None,
        direct_url: str = "",
    ) -> Dict[str, Any]:
        info = self.check_platform_installed(platform)
        if not info.get("installed"):
            return {"ok": False, "installed": False, "display_name": info.get("display_name", platform)}
        method = info.get("method")
        target = info.get("target", "")
        app_id = info.get("app_id", "")
        display_name = info.get("display_name", platform)

        if direct_url and sys.platform == "win32":
            deep_link = self._build_native_deep_link(platform, direct_url, title=title)
            if deep_link:
                try:
                    os.startfile(deep_link)
                    event_bus.log("INFO", "media_controller", f"Launched {display_name} via protocol deep link: {deep_link}")
                    return {
                        "ok": True,
                        "installed": True,
                        "method": "protocol_deep_link",
                        "deep_link": deep_link,
                        "app_id": app_id,
                        "target": target,
                        "automation_steps": [f"protocol_deep_link:{deep_link}"],
                        "fallback_used": False,
                        "manual_search_needed": False,
                        "message": f"Opened '{title.strip() or display_name}' directly in the installed {display_name} app.",
                    }
                except Exception as exc:
                    event_bus.log("WARNING", "media_controller", f"Protocol deep link failed for {display_name}; falling back to AppsFolder launch", exc)

        try:
            launched = False
            if method == "start_apps" and app_id:
                from pc_controller import launch_start_app

                lr = launch_start_app(app_id)
                launched = bool(lr.get("ok"))
                if not launched:
                    return {"ok": False, "installed": True, "app_id": app_id, "target": target, "error": lr.get("error", "launch failed")}
            elif method == "appx" and target:
                subprocess.Popen(["explorer.exe", target])
                launched = True
            elif method in ("shortcut_or_pwa", "registry_app_path") and target:
                os.startfile(target)
                launched = True
            if launched:
                if title.strip() and platform in ("prime_video", "netflix", "jiohotstar", "jiocinema"):
                    auto = self._automate_ott_search_and_play(
                        platform,
                        title.strip(),
                        display_name=display_name,
                        fallback_url=browser_search_url,
                        browser=browser,
                    )
                    return {
                        "ok": bool(auto.get("ok", True)),
                        "installed": True,
                        "method": method,
                        "app_id": app_id,
                        "target": target,
                        "automation_steps": auto.get("automation_steps", []),
                        "fallback_used": False,
                        "manual_search_needed": bool(auto.get("manual_search_needed")),
                        "message": auto.get("message") or f"Launched installed {display_name} app ({target}) for '{title.strip()}'.",
                    }
                if title.strip():
                    return {
                        "ok": True,
                        "installed": True,
                        "method": method,
                        "app_id": app_id,
                        "target": target,
                        "automation_steps": ["native_app_launched"],
                        "fallback_used": False,
                        "message": f"Launched installed {display_name} app ({target}) for '{title.strip()}'.",
                    }
                return {
                    "ok": True,
                    "installed": True,
                    "method": method,
                    "app_id": app_id,
                    "target": target,
                    "automation_steps": ["native_app_launched"],
                    "fallback_used": False,
                    "message": f"Launched installed {display_name} app ({target}).",
                }
        except Exception as exc:
            event_bus.log("ERROR", "media_controller", f"Launching local app for {platform} failed", exc)
            return {"ok": False, "installed": True, "target": target, "error": str(exc)}
        return {"ok": False, "installed": True, "method": method, "target": target}

    def _spotify_creds_present(self) -> bool:
        return bool(
            os.getenv("SPOTIPY_CLIENT_ID", "").strip()
            and os.getenv("SPOTIPY_CLIENT_SECRET", "").strip()
            and os.getenv("SPOTIPY_REDIRECT_URI", "").strip()
        )

    def _init_spotify(self) -> None:
        if not self._spotify_creds_present() or spotipy is None or SpotifyOAuth is None:
            self._spotify_client = None
            self._spotify_mode = "fallback"
            return

        try:
            auth = SpotifyOAuth(
                client_id=os.getenv("SPOTIPY_CLIENT_ID", "").strip(),
                client_secret=os.getenv("SPOTIPY_CLIENT_SECRET", "").strip(),
                redirect_uri=os.getenv("SPOTIPY_REDIRECT_URI", "").strip(),
                scope=SPOTIFY_SCOPES,
                cache_path=SPOTIFY_CACHE_PATH,
                open_browser=False,
            )
            token_info = auth.get_cached_token()
            if token_info:
                self._spotify_client = spotipy.Spotify(auth_manager=auth)
                self._spotify_mode = "api"
                event_bus.log("INFO", "media_controller", "Spotify Web API authenticated from cached token.")
            else:
                self._spotify_client = None
                self._spotify_mode = "api_needs_auth"
                event_bus.log(
                    "WARNING",
                    "media_controller",
                    "Spotify credentials found, but no OAuth token cached yet. Using URI/media-key fallback.",
                )
        except Exception as exc:
            self._spotify_client = None
            self._spotify_mode = "fallback"
            event_bus.log("WARNING", "media_controller", "Spotify Web API init failed; using fallback", exc)

    def get_spotify_status(self) -> Dict[str, Any]:
        return {
            "mode": self._spotify_mode,
            "creds_configured": self._spotify_creds_present(),
            "api_ready": self._spotify_client is not None,
            "spotipy_installed": spotipy is not None,
        }

    def get_spotify_auth_url(self) -> Dict[str, Any]:
        if not self._spotify_creds_present() or SpotifyOAuth is None:
            return {
                "ok": False,
                "error": "Set SPOTIPY_CLIENT_ID, SPOTIPY_CLIENT_SECRET, and SPOTIPY_REDIRECT_URI in .env first.",
            }
        auth = SpotifyOAuth(
            client_id=os.getenv("SPOTIPY_CLIENT_ID", "").strip(),
            client_secret=os.getenv("SPOTIPY_CLIENT_SECRET", "").strip(),
            redirect_uri=os.getenv("SPOTIPY_REDIRECT_URI", "").strip(),
            scope=SPOTIFY_SCOPES,
            cache_path=SPOTIFY_CACHE_PATH,
            open_browser=False,
        )
        return {"ok": True, "auth_url": auth.get_authorize_url()}

    def _active_spotify_device_id(self) -> Optional[str]:
        if not self._spotify_client:
            return None
        try:
            devices = (self._spotify_client.devices() or {}).get("devices", [])
            for d in devices:
                if d.get("is_active"):
                    return d.get("id")
            if devices:
                return devices[0].get("id")
        except Exception as exc:
            event_bus.log("WARNING", "media_controller", "Spotify devices lookup failed", exc)
        return None

    def _launch_spotify_uri(self, uri: str) -> bool:
        try:
            if sys.platform == "win32":
                os.startfile(uri)
            else:
                webbrowser.open(uri)
            return True
        except Exception as exc:
            event_bus.log("ERROR", "media_controller", f"Failed opening Spotify URI '{uri}'", exc)
            return False

    def spotify_control(
        self,
        action: str,
        query: str = "",
        volume_percent: Optional[int] = None,
        media_kind: str = "track",
    ) -> Dict[str, Any]:
        act = action.lower().strip()
        kind = (media_kind or "track").lower().strip()
        want_playlist = kind in ("playlist", "artist_playlist")

        if self._spotify_client is None and self._spotify_mode == "api_needs_auth":
            self._init_spotify()

        if self._spotify_client is not None:
            try:
                device_id = self._active_spotify_device_id()

                if act == "status":
                    pb = self._spotify_client.current_playback()
                    if not pb or not pb.get("item"):
                        return {"ok": True, "mode": "api", "message": "Spotify is idle (nothing playing right now)."}
                    item = pb["item"]
                    artists = ", ".join(a.get("name", "") for a in item.get("artists", []))
                    playing = "Playing" if pb.get("is_playing") else "Paused"
                    return {
                        "ok": True,
                        "mode": "api",
                        "is_playing": bool(pb.get("is_playing")),
                        "track": item.get("name"),
                        "artists": artists,
                        "message": f"{playing}: {item.get('name')} by {artists}.",
                    }

                if act in ("pause", "stop"):
                    self._spotify_client.pause_playback(device_id=device_id)
                    return {"ok": True, "mode": "api", "message": "Spotify paused."}

                if act == "resume" or (act == "play" and not query.strip()):
                    self._spotify_client.start_playback(device_id=device_id)
                    return {"ok": True, "mode": "api", "message": "Spotify playback resumed."}

                if act in ("next", "skip"):
                    self._spotify_client.next_track(device_id=device_id)
                    return {"ok": True, "mode": "api", "message": "Skipped to the next Spotify track."}

                if act in ("previous", "prev", "back"):
                    self._spotify_client.previous_track(device_id=device_id)
                    return {"ok": True, "mode": "api", "message": "Returned to the previous Spotify track."}

                if act == "volume" and volume_percent is not None:
                    vol = max(0, min(100, int(volume_percent)))
                    self._spotify_client.volume(vol, device_id=device_id)
                    return {"ok": True, "mode": "api", "message": f"Spotify volume set to {vol}%."}

                if act in ("play", "search") and query.strip():
                    if want_playlist:
                        res = self._spotify_client.search(q=query.strip(), type="playlist", limit=3)
                        playlists = [p for p in (res.get("playlists") or {}).get("items", []) if p]
                        if playlists:
                            top_pl = playlists[0]
                            uri = top_pl["uri"]
                            name = top_pl.get("name", f"{query.strip()} playlist")
                            if act == "search":
                                return {
                                    "ok": True,
                                    "mode": "api",
                                    "media_kind": kind,
                                    "uri": uri,
                                    "message": f"Top Spotify playlist: {name}.",
                                }
                            if device_id:
                                self._spotify_client.start_playback(device_id=device_id, context_uri=uri)
                                event_bus.log("INFO", "media_controller", f"Spotify API started playlist '{name}' ({uri}) on device {device_id}.")
                                return {
                                    "ok": True,
                                    "mode": "api_playlist",
                                    "media_kind": kind,
                                    "playlist": name,
                                    "uri": uri,
                                    "automation_steps": ["spotify_api_search_playlist", "spotify_api_start_playback"],
                                    "fallback_used": False,
                                    "message": f"Playing playlist {name} on Spotify.",
                                }
                            self._launch_spotify_uri(uri)
                            trig = self._trigger_spotify_desktop_playback(delay_s=2.0)
                            return {
                                "ok": True,
                                "mode": "api_playlist_uri",
                                "media_kind": kind,
                                "playlist": name,
                                "uri": uri,
                                "automation_steps": ["spotify_api_search_playlist", "spotify_uri_launched", *trig["steps"]],
                                "fallback_used": True,
                                "autoplay_triggered": trig["triggered"],
                                "message": f"Opened playlist {name} in Spotify" + (" and triggered playback." if trig["triggered"] else " (manual play may be needed—window not focused)."),
                            }

                    res = self._spotify_client.search(q=query.strip(), type="track", limit=3)
                    tracks = (res.get("tracks") or {}).get("items", [])
                    if not tracks:
                        return {"ok": False, "mode": "api", "message": f"No Spotify tracks found for '{query}'."}
                    top = tracks[0]
                    uri = top["uri"]
                    name = top.get("name", query)
                    artists = ", ".join(a.get("name", "") for a in top.get("artists", []))
                    if act == "search":
                        return {
                            "ok": True,
                            "mode": "api",
                            "media_kind": "track",
                            "results": [
                                {
                                    "name": t.get("name"),
                                    "artists": ", ".join(a.get("name", "") for a in t.get("artists", [])),
                                    "uri": t.get("uri"),
                                }
                                for t in tracks
                            ],
                            "message": f"Top match on Spotify: {name} by {artists}.",
                        }
                    if device_id:
                        self._spotify_client.start_playback(device_id=device_id, uris=[uri])
                        event_bus.log("INFO", "media_controller", f"Spotify API started track '{name}' ({uri}) on device {device_id}.")
                        return {
                            "ok": True,
                            "mode": "api_track",
                            "media_kind": "track",
                            "track": name,
                            "artists": artists,
                            "uri": uri,
                            "automation_steps": ["spotify_api_search_track", "spotify_api_start_playback"],
                            "fallback_used": False,
                            "message": f"Playing {name} by {artists} on Spotify.",
                        }
                    self._launch_spotify_uri(uri)
                    trig = self._trigger_spotify_desktop_playback(delay_s=2.0)
                    return {
                        "ok": True,
                        "mode": "api_track_uri",
                        "media_kind": "track",
                        "track": name,
                        "artists": artists,
                        "uri": uri,
                        "automation_steps": ["spotify_api_search_track", "spotify_uri_launched", *trig["steps"]],
                        "fallback_used": True,
                        "autoplay_triggered": trig["triggered"],
                        "message": f"Opened {name} by {artists} in Spotify desktop" + (" and triggered playback." if trig["triggered"] else " (manual play may be needed—window not focused)."),
                    }
            except Exception as exc:
                event_bus.log(
                    "WARNING",
                    "media_controller",
                    f"Spotify Web API action '{act}' failed; falling back to URI/media keys",
                    exc,
                )

        if act in ("pause", "resume") or (act == "play" and not query.strip()):
            ok = _tap_vk(VK_MEDIA_PLAY_PAUSE)
            return {
                "ok": ok,
                "mode": "fallback_media_key",
                "message": "Sent play/pause media key." if ok else "Failed to send media key.",
            }

        if act in ("next", "skip"):
            ok = _tap_vk(VK_MEDIA_NEXT_TRACK)
            return {"ok": ok, "mode": "fallback_media_key", "message": "Skipped to next track via media key."}

        if act in ("previous", "prev", "back"):
            ok = _tap_vk(VK_MEDIA_PREV_TRACK)
            return {"ok": ok, "mode": "fallback_media_key", "message": "Went to previous track via media key."}

        if act == "stop":
            ok = _tap_vk(VK_MEDIA_STOP)
            return {"ok": ok, "mode": "fallback_media_key", "message": "Sent stop media key."}

        if act in ("play", "search") and query.strip():
            search_term = query.strip()
            if want_playlist and "playlist" not in search_term.lower():
                search_term = f"{search_term} playlist"
            encoded = urllib.parse.quote(search_term)
            uri = f"spotify:search:{encoded}"
            web_url = f"https://open.spotify.com/search/{encoded}"
            steps: List[str] = []
            ok = self._launch_spotify_uri(uri)
            if ok:
                steps.append(f"spotify_uri_launched:{uri}")
            else:
                try:
                    ok = bool(webbrowser.open(web_url))
                    if ok:
                        steps.append("spotify_browser_fallback_opened")
                except Exception as exc:
                    event_bus.log("ERROR", "media_controller", f"Spotify browser fallback failed for '{web_url}'", exc)
                    ok = False
            if not ok:
                steps.append("spotify_launch_failed")
                return {
                    "ok": False,
                    "mode": "error",
                    "media_kind": kind,
                    "uri": uri,
                    "web_url": web_url,
                    "autoplay_triggered": False,
                    "automation_steps": steps,
                    "fallback_used": True,
                    "message": f"Could not launch Spotify or your browser for '{search_term}'.",
                }
            trig: Dict[str, Any] = {"triggered": False, "steps": []}
            if ok and act == "play":
                trig = self._trigger_spotify_desktop_playback(delay_s=2.0)
                steps.extend(trig["steps"])
            triggered = bool(trig["triggered"])
            label = "playlist" if want_playlist else "track"
            if triggered:
                msg = (
                    f"Opened Spotify desktop for {label} '{search_term}' and sent playback trigger while focused "
                    "(configure SPOTIPY_* in .env for direct API autoplay)."
                )
            else:
                msg = (
                    f"Opened Spotify {label} search for '{search_term}' without sending keys (Spotify window was not focused; "
                    "configure SPOTIPY_* in .env for direct API autoplay)."
                )
            event_bus.log("INFO", "media_controller", f"Spotify fallback steps for '{search_term}': {steps}")
            return {
                "ok": ok,
                "mode": "fallback_uri_triggered" if triggered else "fallback_uri",
                "media_kind": kind,
                "uri": uri,
                "web_url": web_url,
                "autoplay_triggered": triggered,
                "automation_steps": steps,
                "fallback_used": True,
                "message": msg,
            }

        if act == "status":
            return {
                "ok": True,
                "mode": "fallback",
                "message": "Spotify is in URI/media-key fallback mode. Configure SPOTIPY_* keys in .env for live API status.",
            }

        if act == "volume":
            return {
                "ok": False,
                "mode": "fallback",
                "message": "Spotify app-specific volume requires Spotify Web API auth; use PC volume control instead.",
            }

        return {"ok": False, "mode": "fallback", "message": f"Unsupported Spotify action: {action}"}

    def _trigger_spotify_desktop_playback(self, delay_s: float = 2.0) -> Dict[str, Any]:
        steps: List[str] = []
        try:
            time.sleep(delay_s)
            win, focused = self._wait_for_window(("spotify",), timeout_s=6.0, poll_s=0.35)
            if win is None:
                steps.append("spotify_window_not_found")
                event_bus.log("WARNING", "media_controller", "Spotify window not found; skipped playback key trigger.")
                return {"triggered": False, "steps": steps}
            if not focused or not self._is_window_focused(("spotify",)):
                steps.append("spotify_not_focused_skipped_keys")
                event_bus.log("WARNING", "media_controller", "Spotify window did not gain foreground focus; skipped Enter/Space keys.")
                return {"triggered": False, "steps": steps}

            steps.append("spotify_focused")
            sent_any = False
            try:
                import pyautogui as _pg

                if self._is_window_focused(("spotify",)):
                    _pg.press("enter")
                    steps.append("sent_enter")
                    sent_any = True
                    time.sleep(0.45)
                if self._is_window_focused(("spotify",)):
                    _pg.press("space")
                    steps.append("sent_space")
                    sent_any = True
                    time.sleep(0.25)
            except Exception as exc:
                steps.append(f"key_error:{type(exc).__name__}")
                event_bus.log("INFO", "media_controller", f"Spotify pyautogui key send skipped: {exc}")

            if self._is_window_focused(("spotify",)):
                if _tap_vk(VK_MEDIA_PLAY_PAUSE):
                    steps.append("sent_media_play_pause")
                    sent_any = True
            return {"triggered": sent_any, "steps": steps}
        except Exception as exc:
            steps.append(f"trigger_exception:{type(exc).__name__}")
            event_bus.log("WARNING", "media_controller", f"Best-effort Spotify play trigger failed: {exc}")
            return {"triggered": False, "steps": steps}

    def set_spotify_volume_local(self, level: int) -> Dict[str, Any]:
        from pc_controller import pc_controller

        return pc_controller.set_app_volume("spotify", level=level, action="set")

    def _youtube_search_api(self, query: str, max_results: int = 3, sort_by_date: bool = False) -> List[Dict[str, Any]]:
        api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
        if not api_key:
            return []
        payload: Dict[str, Any] = {
            "part": "snippet",
            "type": "video",
            "q": query,
            "maxResults": max_results,
            "key": api_key,
        }
        if sort_by_date:
            payload["order"] = "date"
        params = urllib.parse.urlencode(payload)
        url = f"https://www.googleapis.com/youtube/v3/search?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "Nova-Assistant/2.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        results: List[Dict[str, Any]] = []
        for item in data.get("items", []):
            vid = (item.get("id") or {}).get("videoId")
            snip = item.get("snippet") or {}
            if vid:
                results.append(
                    {
                        "title": snip.get("title", "YouTube Video"),
                        "channel": snip.get("channelTitle", ""),
                        "upload_date": snip.get("publishedAt", ""),
                        "url": f"https://www.youtube.com/watch?v={vid}",
                        "source": "youtube_api",
                    }
                )
        return results

    def _youtube_search_ytdlp(self, query: str, max_results: int = 3, sort_by_date: bool = False) -> List[Dict[str, Any]]:
        if yt_dlp is None:
            return []
        fetch_n = max(max_results, 6) if sort_by_date else max_results
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": True,
            "default_search": f"ytsearch{fetch_n}",
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{fetch_n}:{query}", download=False)
        entries = (info or {}).get("entries") or []
        results: List[Dict[str, Any]] = []
        for e in entries:
            if not e:
                continue
            vid = e.get("id")
            url = e.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else "")
            if url and not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={url}"
            if url:
                results.append(
                    {
                        "title": e.get("title", "YouTube Video"),
                        "channel": e.get("uploader") or e.get("channel") or "",
                        "duration": e.get("duration"),
                        "upload_date": e.get("upload_date") or "",
                        "timestamp": e.get("timestamp") or 0,
                        "url": url,
                        "source": "yt_dlp",
                    }
                )
        if sort_by_date and results:
            results.sort(key=lambda r: (str(r.get("upload_date") or ""), int(r.get("timestamp") or 0)), reverse=True)
        return results[:max_results]

    def _youtube_search_scrape(self, query: str, max_results: int = 3, sort_by_date: bool = False) -> List[Dict[str, Any]]:
        sp_suffix = "&sp=CAI%3D" if sort_by_date else ""
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}{sp_suffix}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        ids: List[str] = []
        for match in re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', html):
            if match not in ids:
                ids.append(match)
            if len(ids) >= max_results:
                break
        return [
            {
                "title": f"{query} (YouTube result {i + 1})",
                "channel": "",
                "url": f"https://www.youtube.com/watch?v={vid}",
                "source": "scrape_latest" if sort_by_date else "scrape_fallback",
            }
            for i, vid in enumerate(ids)
        ]

    def search_youtube(self, query: str, max_results: int = 3, sort_by_date: bool = False) -> List[Dict[str, Any]]:
        q = query.strip()
        if not q:
            return []

        if sort_by_date:
            order = (
                ("youtube_api", self._youtube_search_api),
                ("scrape", self._youtube_search_scrape),
                ("yt_dlp", self._youtube_search_ytdlp),
            )
        else:
            order = (
                ("youtube_api", self._youtube_search_api),
                ("yt_dlp", self._youtube_search_ytdlp),
                ("scrape", self._youtube_search_scrape),
            )
        errors: List[str] = []
        for label, fn in order:
            try:
                res = fn(q, max_results=max_results, sort_by_date=sort_by_date)
                if res:
                    return res
            except Exception as exc:
                tb_tail = traceback.format_exc().strip()
                err_txt = f"{label}: {type(exc).__name__}: {exc}"
                errors.append(err_txt)
                event_bus.log("WARNING", "media_controller", f"YouTube search via {err_txt}\n{tb_tail}")
        if errors:
            event_bus.log("ERROR", "media_controller", f"All YouTube search backends failed for '{q}': {' | '.join(errors)}")
        return []

    def play_youtube(
        self,
        query: str,
        open_video: bool = True,
        use_mpv: bool = False,
        sort_by_date: bool = False,
    ) -> Dict[str, Any]:
        results = self.search_youtube(query, max_results=3, sort_by_date=sort_by_date)
        sp_suffix = "&sp=CAI%3D" if sort_by_date else ""
        if not results:
            fallback_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query.strip())}{sp_suffix}"
            launched_ok = True
            if open_video:
                try:
                    launched_ok = bool(webbrowser.open(fallback_url))
                except Exception as exc:
                    launched_ok = False
                    event_bus.log("ERROR", "media_controller", f"YouTube fallback open failed for '{fallback_url}': {type(exc).__name__}: {exc}\n{traceback.format_exc().strip()}")
            return {
                "ok": launched_ok,
                "url": fallback_url,
                "sort_by_date": sort_by_date,
                "launched_via": "browser_search_fallback" if launched_ok else "error",
                "message": (
                    f"Direct YouTube result lookup returned no match, so I opened YouTube search results for '{query}'."
                    if launched_ok
                    else f"Failed to open YouTube search for '{query}'."
                ),
            }

        top = results[0]
        launched_via = "none"
        if open_video:
            if use_mpv and shutil.which("mpv"):
                try:
                    subprocess.Popen(["mpv", top["url"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    launched_via = "mpv"
                except Exception as exc:
                    event_bus.log("WARNING", "media_controller", "mpv launch failed; falling back to browser", exc)
            if launched_via == "none":
                try:
                    if webbrowser.open(top["url"]):
                        launched_via = "browser"
                    else:
                        launched_via = "error"
                except Exception as exc:
                    event_bus.log("ERROR", "media_controller", f"YouTube video open failed for '{top['url']}'", exc)
                    launched_via = "error"

        if open_video and launched_via == "error":
            return {
                "ok": False,
                "top": top,
                "results": results,
                "launched_via": "error",
                "message": f"Failed to open '{top['title']}' in your browser.",
            }

        return {
            "ok": True,
            "top": top,
            "results": results,
            "launched_via": launched_via,
            "message": f"Playing '{top['title']}' on YouTube ({top['source']} -> {launched_via}).",
        }

    def open_laptop_app_or_ott(
        self,
        app_name: str,
        query: str = "",
        *,
        prefer_browser_search: bool = True,
    ) -> Dict[str, Any]:
        raw_app = (app_name or "").strip()
        q = (query or "").strip()
        key = re.sub(r"\s+", " ", raw_app.lower()).strip()
        alias_map = {
            "nf": "netflix",
            "pv": "prime video",
            "prime": "prime video",
            "amazon prime": "prime video",
            "amazon prime video": "prime video",
            "yt": "youtube",
            "hotstar": "jiohotstar",
            "disney hotstar": "jiohotstar",
            "disney+ hotstar": "jiohotstar",
            "sp": "spotify",
            "apple": "apple tv",
        }
        canon = alias_map.get(key, key)
        ott_urls = {
            "netflix": {
                "home": "https://www.netflix.com/browse",
                "search": "https://www.netflix.com/search?q={q}",
            },
            "prime video": {
                "home": "https://www.primevideo.com/",
                "search": "https://www.primevideo.com/search/ref=atv_nb_sr?phrase={q}",
            },
            "youtube": {
                "home": "https://www.youtube.com/",
                "search": "https://www.youtube.com/results?search_query={q}",
            },
            "jiohotstar": {
                "home": "https://www.hotstar.com/in",
                "search": "https://www.hotstar.com/in/explore?search_query={q}",
            },
            "jiocinema": {
                "home": "https://www.jiocinema.com/",
                "search": "https://www.jiocinema.com/search/{q}",
            },
            "zee5": {
                "home": "https://www.zee5.com/",
                "search": "https://www.zee5.com/search?q={q}",
            },
            "sonyliv": {
                "home": "https://www.sonyliv.com/",
                "search": "https://www.sonyliv.com/search/{q}",
            },
            "spotify": {
                "home": "https://open.spotify.com/",
                "search": "https://open.spotify.com/search/{q}",
            },
            "apple tv": {
                "home": "https://tv.apple.com/",
                "search": "https://tv.apple.com/search?term={q}",
            },
            "mx player": {
                "home": "https://www.mxplayer.in/",
                "search": "https://www.mxplayer.in/search?query={q}",
            },
        }
        urls = ott_urls.get(canon)

        if q and urls and prefer_browser_search:
            encoded = urllib.parse.quote_plus(q)
            search_url = urls["search"].format(q=encoded)
            try:
                webbrowser.open(search_url)
                event_bus.log("INFO", "media_controller", f"Laptop OTT search opened in browser: {search_url}")
                return {
                    "ok": True,
                    "device": "laptop",
                    "app": canon.title(),
                    "query": q,
                    "method": "browser_search_url",
                    "url": search_url,
                    "fallback_reason": "",
                    "message": f"Opened {canon.title()} search for '{q}' in your default browser, Boss.",
                }
            except Exception as exc:
                event_bus.log("ERROR", "media_controller", f"Failed opening browser search URL ({search_url}): {exc}", exc)
                return {
                    "ok": False,
                    "device": "laptop",
                    "app": canon.title(),
                    "query": q,
                    "method": "browser_error",
                    "error": str(exc),
                    "fallback_reason": str(exc),
                    "message": f"Couldn't open {canon.title()} search in browser: {exc}",
                }

        install_info = self.check_platform_installed(canon)
        if install_info.get("installed"):
            l_res = self.launch_installed_app(canon, direct_url="", title=q, allow_browser_fallback=False)
            if l_res.get("launched") or l_res.get("ok"):
                reason = ""
                if q and not l_res.get("searched"):
                    reason = "Native app opened; manual in-app search may be needed if keyboard focus is blocked."
                return {
                    "ok": True,
                    "device": "laptop",
                    "app": canon.title(),
                    "query": q,
                    "method": "native_app",
                    "url": "",
                    "fallback_reason": reason,
                    "message": f"Opened {canon.title()} app on laptop, Boss." + (f" ({reason})" if reason else ""),
                }

        if urls:
            target_url = urls["search"].format(q=urllib.parse.quote_plus(q)) if q else urls["home"]
            try:
                webbrowser.open(target_url)
                reason = "Native app not installed; opened in default browser."
                return {
                    "ok": True,
                    "device": "laptop",
                    "app": canon.title(),
                    "query": q,
                    "method": "browser_fallback",
                    "url": target_url,
                    "fallback_reason": reason,
                    "message": f"Opened {canon.title()} in your default browser, Boss.",
                }
            except Exception as exc:
                return {
                    "ok": False,
                    "device": "laptop",
                    "app": canon.title(),
                    "query": q,
                    "method": "browser_error",
                    "error": str(exc),
                    "fallback_reason": str(exc),
                    "message": f"Couldn't open {canon.title()} on laptop: {exc}",
                }

        return {
            "ok": False,
            "device": "laptop",
            "app": raw_app,
            "query": q,
            "method": "not_found",
            "fallback_reason": "App not installed and no web URL registered.",
            "message": f"Couldn't find '{raw_app}' on laptop, Boss.",
        }

media_controller = MediaController()

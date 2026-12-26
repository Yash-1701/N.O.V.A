from __future__ import annotations

import ctypes
import datetime
import io
import json
import os
import re
import shutil
import string
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil
import pyperclip

from nova_events import event_bus

try:
    import pyautogui
except Exception:
    pyautogui = None

try:
    import pygetwindow as gw
except Exception:
    gw = None

try:
    import screen_brightness_control as sbc
except Exception:
    sbc = None

try:
    from AppOpener import close as app_close, open as app_open
except Exception:
    app_open = None
    app_close = None

try:
    from send2trash import send2trash
except Exception:
    send2trash = None

BASE_DIR = Path(__file__).resolve().parent
CAPTURES_DIR = BASE_DIR / "captures"
CAPTURES_DIR.mkdir(parents=True, exist_ok=True)

ALLOWLISTED_APPS: Dict[str, List[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "cmd": ["cmd.exe"],
    "powershell": ["powershell.exe"],
    "terminal": ["wt.exe"],
    "windows terminal": ["wt.exe"],
    "task manager": ["taskmgr.exe"],
    "taskmgr": ["taskmgr.exe"],
    "paint": ["mspaint.exe"],
    "settings": ["cmd", "/c", "start", "ms-settings:"],
    "control panel": ["control.exe"],
    "chrome": ["cmd", "/c", "start", "chrome"],
    "brave": ["cmd", "/c", "start", "brave"],
    "edge": ["cmd", "/c", "start", "msedge"],
    "vscode": ["cmd", "/c", "code"],
    "vs code": ["cmd", "/c", "code"],
    "spotify": ["cmd", "/c", "start", "spotify:"],
}

APP_ALIASES: Dict[str, Dict[str, Any]] = {
    "spotify": {"label": "Spotify", "exes": ("spotify.exe", "spotifywebhelper.exe", "spotifylauncher.exe"), "appx": "SpotifyAB\\.SpotifyMusic|Spotify", "win_titles": ("spotify",)},
    "chrome": {"label": "Google Chrome", "exes": ("chrome.exe",), "appx": "", "win_titles": ("google chrome",)},
    "google chrome": {"label": "Google Chrome", "exes": ("chrome.exe",), "appx": "", "win_titles": ("google chrome",)},
    "edge": {"label": "Microsoft Edge", "exes": ("msedge.exe",), "appx": "", "win_titles": ("microsoft edge",)},
    "microsoft edge": {"label": "Microsoft Edge", "exes": ("msedge.exe",), "appx": "", "win_titles": ("microsoft edge",)},
    "brave": {"label": "Brave", "exes": ("brave.exe",), "appx": "", "win_titles": ("brave",)},
    "discord": {"label": "Discord", "exes": ("discord.exe", "update.exe"), "appx": "", "win_titles": ("discord",)},
    "whatsapp": {"label": "WhatsApp", "exes": ("whatsapp.exe", "whatsappdesktop.exe"), "appx": "WhatsApp", "win_titles": ("whatsapp",)},
    "vscode": {"label": "VS Code", "exes": ("code.exe",), "appx": "", "win_titles": ("visual studio code",)},
    "vs code": {"label": "VS Code", "exes": ("code.exe",), "appx": "", "win_titles": ("visual studio code",)},
    "obs": {"label": "OBS Studio", "exes": ("obs64.exe", "obs32.exe"), "appx": "", "win_titles": ("obs studio",)},
    "prime video": {"label": "Amazon Prime Video", "exes": ("primevideo.exe", "amazonprimevideo.exe"), "appx": "PrimeVideo|AmazonVideo", "win_titles": ("prime video", "amazon prime")},
    "amazon prime": {"label": "Amazon Prime Video", "exes": ("primevideo.exe", "amazonprimevideo.exe"), "appx": "PrimeVideo|AmazonVideo", "win_titles": ("prime video", "amazon prime")},
    "prime": {"label": "Amazon Prime Video", "exes": ("primevideo.exe", "amazonprimevideo.exe"), "appx": "PrimeVideo|AmazonVideo", "win_titles": ("prime video", "amazon prime")},
    "netflix": {"label": "Netflix", "exes": ("netflix.exe",), "appx": "Netflix", "win_titles": ("netflix",)},
    "jiocinema": {"label": "JioCinema", "exes": ("jiocinema.exe",), "appx": "JioCinema", "win_titles": ("jiocinema",)},
    "hotstar": {"label": "JioHotstar", "exes": ("hotstar.exe", "jiohotstar.exe"), "appx": "Hotstar|JioHotstar", "win_titles": ("hotstar", "jiohotstar")},
    "jiohotstar": {"label": "JioHotstar", "exes": ("hotstar.exe", "jiohotstar.exe"), "appx": "Hotstar|JioHotstar", "win_titles": ("hotstar", "jiohotstar")},
    "notepad": {"label": "Notepad", "exes": ("notepad.exe",), "appx": "WindowsNotepad", "win_titles": ("notepad",)},
    "calculator": {"label": "Calculator", "exes": ("calculatorapp.exe", "calc.exe"), "appx": "WindowsCalculator", "win_titles": ("calculator",)},
    "calc": {"label": "Calculator", "exes": ("calculatorapp.exe", "calc.exe"), "appx": "WindowsCalculator", "win_titles": ("calculator",)},
    "vlc": {"label": "VLC", "exes": ("vlc.exe",), "appx": "", "win_titles": ("vlc media player",)},
    "telegram": {"label": "Telegram", "exes": ("telegram.exe",), "appx": "Telegram", "win_titles": ("telegram",)},
    "slack": {"label": "Slack", "exes": ("slack.exe",), "appx": "Slack", "win_titles": ("slack",)},
    "steam": {"label": "Steam", "exes": ("steam.exe", "steamwebhelper.exe"), "appx": "", "win_titles": ("steam",)},
    "paint": {"label": "Paint", "exes": ("mspaint.exe",), "appx": "Paint", "win_titles": ("paint",)},
    "explorer": {"label": "File Explorer", "exes": (), "appx": "", "win_titles": ("file explorer",)},
    "terminal": {"label": "Windows Terminal", "exes": ("windowsterminal.exe", "wt.exe"), "appx": "WindowsTerminal", "win_titles": ("terminal",)},
}

COMMON_SITES: Dict[str, Tuple[str, str]] = {
    "linkedin": ("LinkedIn", "https://www.linkedin.com"),
    "youtube": ("YouTube", "https://www.youtube.com"),
    "yt": ("YouTube", "https://www.youtube.com"),
    "github": ("GitHub", "https://github.com"),
    "gmail": ("Gmail", "https://mail.google.com"),
    "mail": ("Gmail", "https://mail.google.com"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com"),
    "google": ("Google", "https://www.google.com"),
    "instagram": ("Instagram", "https://www.instagram.com"),
    "insta": ("Instagram", "https://www.instagram.com"),
    "twitter": ("X (Twitter)", "https://x.com"),
    "x": ("X (Twitter)", "https://x.com"),
    "reddit": ("Reddit", "https://www.reddit.com"),
    "stackoverflow": ("Stack Overflow", "https://stackoverflow.com"),
    "stack overflow": ("Stack Overflow", "https://stackoverflow.com"),
    "amazon": ("Amazon", "https://www.amazon.in"),
    "flipkart": ("Flipkart", "https://www.flipkart.com"),
    "whatsapp web": ("WhatsApp Web", "https://web.whatsapp.com"),
    "netflix": ("Netflix", "https://www.netflix.com"),
    "prime video": ("Prime Video", "https://www.primevideo.com"),
    "amazon prime": ("Prime Video", "https://www.primevideo.com"),
    "hotstar": ("JioHotstar", "https://www.hotstar.com/in"),
    "jiohotstar": ("JioHotstar", "https://www.hotstar.com/in"),
    "jiocinema": ("JioCinema", "https://www.jiocinema.com"),
    "spotify": ("Spotify Web", "https://open.spotify.com"),
    "spotify web": ("Spotify Web", "https://open.spotify.com"),
    "wikipedia": ("Wikipedia", "https://www.wikipedia.org"),
    "notion": ("Notion", "https://www.notion.so"),
    "drive": ("Google Drive", "https://drive.google.com"),
    "google drive": ("Google Drive", "https://drive.google.com"),
    "docs": ("Google Docs", "https://docs.google.com"),
    "google docs": ("Google Docs", "https://docs.google.com"),
}

BROWSER_SPECS: Dict[str, Dict[str, Any]] = {
    "chrome": {
        "label": "Google Chrome",
        "exes": ("chrome.exe", "google-chrome"),
        "paths": (
            r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
            r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
            r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        ),
    },
    "edge": {
        "label": "Microsoft Edge",
        "exes": ("msedge.exe",),
        "paths": (
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
        ),
    },
    "brave": {
        "label": "Brave",
        "exes": ("brave.exe",),
        "paths": (
            r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"%ProgramFiles(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
        ),
    },
    "firefox": {
        "label": "Mozilla Firefox",
        "exes": ("firefox.exe", "firefox"),
        "paths": (
            r"%ProgramFiles%\Mozilla Firefox\firefox.exe",
            r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe",
        ),
    },
}

_BROWSER_ALIASES: Dict[str, str] = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "msedge": "edge",
    "brave": "brave",
    "brave browser": "brave",
    "firefox": "firefox",
    "mozilla firefox": "firefox",
}

def _resolve_browser_exe(browser: str) -> Tuple[Optional[str], str]:
    raw = re.sub(r"\s+", " ", (browser or "").strip().lower())
    canon = _BROWSER_ALIASES.get(raw)
    if not canon:
        return None, browser.strip()
    spec = BROWSER_SPECS[canon]
    label = str(spec["label"])

    for exe_name in spec["exes"]:
        found = shutil.which(exe_name)
        if found:
            return found, label

    if sys.platform == "win32":
        try:
            import winreg

            for exe_name in spec["exes"]:
                if not exe_name.endswith(".exe"):
                    continue
                reg_sub = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
                for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                    try:
                        with winreg.OpenKey(hive, reg_sub) as k:
                            val, _ = winreg.QueryValueEx(k, "")
                            if val and Path(str(val)).is_file():
                                return str(val), label
                    except OSError:
                        continue
        except Exception:
            pass

    for tpl in spec["paths"]:
        expanded = os.path.expandvars(tpl)
        if expanded and Path(expanded).is_file():
            return expanded, label

    return None, label

FILE_TYPE_EXTS: Dict[str, Tuple[str, ...]] = {
    "pdf": (".pdf",),
    "word": (".docx", ".doc"),
    "doc": (".doc", ".docx"),
    "docx": (".docx", ".doc"),
    "txt": (".txt", ".md", ".log"),
    "text": (".txt", ".md", ".log"),
    "excel": (".xlsx", ".xls", ".csv"),
    "xlsx": (".xlsx", ".xls"),
    "csv": (".csv",),
    "ppt": (".pptx", ".ppt"),
    "pptx": (".pptx", ".ppt"),
    "python": (".py", ".pyw"),
    "py": (".py", ".pyw"),
    "image": (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"),
    "photo": (".jpg", ".jpeg", ".png", ".webp"),
    "jpg": (".jpg", ".jpeg"),
    "png": (".png",),
    "video": (".mp4", ".mkv", ".avi", ".mov", ".webm"),
    "mp4": (".mp4",),
    "audio": (".mp3", ".wav", ".flac", ".m4a"),
    "mp3": (".mp3",),
    "zip": (".zip", ".rar", ".7z"),
}

_SKIP_SEARCH_DIRS = {
    "windows",
    "program files",
    "program files (x86)",
    "$recycle.bin",
    "system volume information",
    ".git",
    "node_modules",
    "__pycache__",
    "perflogs",
    "recovery",
    "$winreagent",
    "programdata",
}

def _get_local_drives() -> List[Path]:
    if sys.platform != "win32":
        return [Path("/")]
    drives: List[Path] = []
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    for letter in string.ascii_uppercase:
        if bitmask & 1:
            p = Path(f"{letter}:\\")
            if p.exists():
                drives.append(p)
        bitmask >>= 1
    return drives

MEDIA_KEY_MAP = {
    "play_pause": 0xB3,
    "next": 0xB0,
    "prev": 0xB1,
    "previous": 0xB1,
    "stop": 0xB2,
    "mute": 0xAD,
    "vol_down": 0xAE,
    "vol_up": 0xAF,
}

START_APP_ALIASES: Dict[str, Tuple[str, ...]] = {
    "prime video": ("prime video", "amazonvideo", "primevideo", "amazon prime"),
    "prime_video": ("prime video", "amazonvideo", "primevideo", "amazon prime"),
    "amazon prime": ("prime video", "amazonvideo", "primevideo", "amazon prime"),
    "prime": ("prime video", "amazonvideo", "primevideo", "amazon prime"),
    "pv": ("prime video", "amazonvideo", "primevideo"),
    "netflix": ("netflix",),
    "nf": ("netflix",),
    "spotify": ("spotify",),
    "sp": ("spotify",),
    "jiohotstar": ("jiohotstar", "hotstar"),
    "hotstar": ("jiohotstar", "hotstar"),
    "jiocinema": ("jiocinema", "jio cinema"),
    "jio cinema": ("jiocinema", "jio cinema"),
    "zee5": ("zee5",),
    "sonyliv": ("sonyliv", "sony liv"),
    "whatsapp": ("whatsapp",),
    "telegram": ("telegram",),
    "discord": ("discord",),
    "vscode": ("visual studio code", "vscode"),
    "vs code": ("visual studio code", "vscode"),
    "calculator": ("calculator",),
    "notepad": ("notepad",),
    "terminal": ("terminal",),
    "chrome": ("google chrome", "chrome"),
    "edge": ("microsoft edge", "msedge"),
    "brave": ("brave",),
    "obs": ("obs studio",),
    "vlc": ("vlc media player", "vlc"),
}

_START_APPS_LOCK = threading.Lock()
_START_APPS_CACHE: Optional[List[Dict[str, str]]] = None

def get_start_apps(refresh: bool = False) -> List[Dict[str, str]]:
    global _START_APPS_CACHE
    with _START_APPS_LOCK:
        if not refresh and _START_APPS_CACHE is not None:
            return list(_START_APPS_CACHE)
    if sys.platform != "win32":
        return []
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", "Get-StartApps | ConvertTo-Json -Depth 2"],
            capture_output=True,
            text=True,
            timeout=12,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        raw = (proc.stdout or "").strip()
        if not raw:
            err = (proc.stderr or "").strip()
            if err:
                event_bus.log("WARNING", "pc_controller", f"Get-StartApps stderr: {err[:200]}")
            return []
        data = json.loads(raw)
        items = data if isinstance(data, list) else [data]
        parsed: List[Dict[str, str]] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            nm = str(it.get("Name") or "").strip()
            aid = str(it.get("AppID") or "").strip()
            if nm and aid:
                parsed.append({"Name": nm, "AppID": aid})
        with _START_APPS_LOCK:
            _START_APPS_CACHE = parsed
        return list(parsed)
    except Exception as exc:
        event_bus.log("ERROR", "pc_controller", "Get-StartApps lookup failed", exc)
        return []

def find_start_app_id(name: str, refresh: bool = False) -> Optional[Dict[str, str]]:
    raw = (name or "").strip().lower()
    if not raw:
        return None
    terms: List[str] = list(START_APP_ALIASES.get(raw, (raw,)))
    if raw not in terms:
        terms.insert(0, raw)
    apps = get_start_apps(refresh=refresh)
    for term in terms:
        for app in apps:
            if app["Name"].lower() == term:
                return {"name": app["Name"], "app_id": app["AppID"]}
    for term in terms:
        for app in apps:
            if term in app["Name"].lower() or term in app["AppID"].lower():
                return {"name": app["Name"], "app_id": app["AppID"]}
    return None

def launch_start_app(app_id: str) -> Dict[str, Any]:
    if not app_id or sys.platform != "win32":
        return {"ok": False, "error": "Missing AppID or unsupported OS."}
    target = f"shell:AppsFolder\\{app_id}"
    try:
        subprocess.Popen(["explorer.exe", target])
        return {"ok": True, "app_id": app_id, "target": target}
    except Exception as exc:
        event_bus.log("ERROR", "pc_controller", f"Failed launching {target}", exc)
        return {"ok": False, "app_id": app_id, "target": target, "error": str(exc)}

class PCController:

    def _tap_vk(self, vk_code: int, times: int = 1) -> None:
        if sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        for _ in range(max(1, times)):
            user32.keybd_event(vk_code, 0, 0, 0)
            user32.keybd_event(vk_code, 0, 2, 0)

    def _get_pycaw_endpoint(self) -> Any:
        if sys.platform != "win32":
            return None
        import comtypes
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        comtypes.CoInitialize()
        devices = AudioUtilities.GetSpeakers()
        if hasattr(devices, "EndpointVolume"):
            return devices.EndpointVolume
        interface = devices.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
        return ctypes.cast(interface, ctypes.POINTER(IAudioEndpointVolume))

    def get_volume(self) -> Dict[str, Any]:
        try:
            endpoint = self._get_pycaw_endpoint()
            if endpoint is None:
                return {"ok": False, "error": "Volume control unavailable on this OS."}
            level = round(endpoint.GetMasterVolumeLevelScalar() * 100)
            muted = bool(endpoint.GetMute())
            return {"ok": True, "level": level, "muted": muted}
        except Exception as exc:
            event_bus.log("WARNING", "pc_controller", "pycaw get_volume failed", exc)
            return {"ok": False, "error": str(exc)}

    def set_volume(
        self,
        level: Optional[int] = None,
        action: str = "set",
        step: int = 10,
    ) -> Dict[str, Any]:
        act = action.lower().strip()
        try:
            endpoint = self._get_pycaw_endpoint()
            if endpoint is not None:
                if act == "mute":
                    endpoint.SetMute(1, None)
                    return {"ok": True, "muted": True, "message": "System audio muted."}
                if act == "unmute":
                    endpoint.SetMute(0, None)
                    return {"ok": True, "muted": False, "message": "System audio unmuted."}
                if act == "toggle_mute":
                    cur = bool(endpoint.GetMute())
                    endpoint.SetMute(0 if cur else 1, None)
                    return {"ok": True, "muted": not cur, "message": f"Audio {'unmuted' if cur else 'muted'}."}
                if act == "up":
                    cur = round(endpoint.GetMasterVolumeLevelScalar() * 100)
                    target = min(100, cur + step)
                    endpoint.SetMasterVolumeLevelScalar(target / 100.0, None)
                    endpoint.SetMute(0, None)
                    return {"ok": True, "level": target, "message": f"Volume increased to {target}%."}
                if act == "down":
                    cur = round(endpoint.GetMasterVolumeLevelScalar() * 100)
                    target = max(0, cur - step)
                    endpoint.SetMasterVolumeLevelScalar(target / 100.0, None)
                    return {"ok": True, "level": target, "message": f"Volume decreased to {target}%."}
                if act == "get":
                    cur = round(endpoint.GetMasterVolumeLevelScalar() * 100)
                    muted = bool(endpoint.GetMute())
                    return {"ok": True, "level": cur, "muted": muted, "message": f"Volume is {cur}% ({'muted' if muted else 'unmuted'})."}
                if level is not None:
                    target = max(0, min(100, int(level)))
                    endpoint.SetMasterVolumeLevelScalar(target / 100.0, None)
                    if target > 0:
                        endpoint.SetMute(0, None)
                    return {"ok": True, "level": target, "message": f"System volume set to {target}%."}
        except Exception as exc:
            event_bus.log("WARNING", "pc_controller", "pycaw volume control failed; using keybd_event fallback", exc)

        if act in ("mute", "unmute", "toggle_mute"):
            self._tap_vk(MEDIA_KEY_MAP["mute"])
            return {"ok": True, "message": "Toggled audio mute."}
        if act == "up":
            self._tap_vk(MEDIA_KEY_MAP["vol_up"], times=max(1, step // 2))
            return {"ok": True, "message": f"Turned volume up by ~{step}%."}
        if act == "down":
            self._tap_vk(MEDIA_KEY_MAP["vol_down"], times=max(1, step // 2))
            return {"ok": True, "message": f"Turned volume down by ~{step}%."}
        if level is not None:
            target = max(0, min(100, int(level)))
            self._tap_vk(MEDIA_KEY_MAP["vol_down"], times=50)
            self._tap_vk(MEDIA_KEY_MAP["vol_up"], times=target // 2)
            return {"ok": True, "level": target, "message": f"Volume set to ~{target}% (fallback keys)."}
        return {"ok": False, "error": "Invalid volume parameters."}

    def _find_browser_hosts_for_keyword(self, keywords: Tuple[str, ...]) -> Tuple[List[str], List[str]]:
        if gw is None:
            return [], []
        matched_titles: List[str] = []
        browsers: List[str] = []
        try:
            for win in gw.getAllWindows():
                title = (win.title or "").strip()
                if not title:
                    continue
                low = title.lower()
                if any(kw in low for kw in keywords):
                    matched_titles.append(title)
                    if "brave" in low and "brave.exe" not in browsers:
                        browsers.append("brave.exe")
                    elif "edge" in low and "msedge.exe" not in browsers:
                        browsers.append("msedge.exe")
                    elif "chrome" in low and "chrome.exe" not in browsers:
                        browsers.append("chrome.exe")
                    elif "firefox" in low and "firefox.exe" not in browsers:
                        browsers.append("firefox.exe")
        except Exception:
            pass
        return matched_titles, browsers

    def set_app_volume(
        self,
        target: str,
        *,
        level: Optional[int] = None,
        action: str = "set",
    ) -> Dict[str, Any]:
        tgt = target.lower().strip()
        act = action.lower().strip()
        if sys.platform != "win32":
            return {"ok": False, "error": "Per-app audio mixer is only supported on Windows."}

        canonical = tgt
        if "spotify" in tgt:
            canonical = "spotify"
            label = "Spotify"
            proc_matches = ["spotify.exe"]
            title_keywords: Tuple[str, ...] = ()
        elif "prime" in tgt:
            canonical = "prime_video"
            label = "Prime Video"
            proc_matches = ["primevideo", "amazonvideo", "applicationframehost.exe"]
            title_keywords = ("prime video", "amazon prime", "primevideo")
        elif "youtube" in tgt or tgt == "yt":
            canonical = "youtube"
            label = "YouTube"
            proc_matches = []
            title_keywords = ("youtube",)
        else:
            label = target.strip().title()
            proc_matches = [tgt]
            title_keywords = (tgt,)

        matched_titles, browser_procs = self._find_browser_hosts_for_keyword(title_keywords) if title_keywords else ([], [])
        shared_browser_note = False
        if canonical in ("youtube", "prime_video"):
            for bp in browser_procs:
                if bp not in proc_matches:
                    proc_matches.append(bp)
            if not proc_matches:
                proc_matches = ["brave.exe", "msedge.exe", "chrome.exe", "firefox.exe"]
            if browser_procs or canonical == "youtube":
                shared_browser_note = True

        try:
            import comtypes
            from pycaw.pycaw import AudioUtilities

            comtypes.CoInitialize()
            sessions = AudioUtilities.GetAllSessions()
            matched_sessions = []
            for sess in sessions:
                proc = getattr(sess, "Process", None)
                if proc is None:
                    continue
                try:
                    pname = proc.name().lower()
                except Exception:
                    continue
                if any(pm in pname for pm in proc_matches):
                    if pname == "applicationframehost.exe" and canonical == "prime_video":
                        if not matched_titles:
                            continue
                    matched_sessions.append((pname, sess))

            if not matched_sessions:
                if canonical == "youtube" and act in ("mute", "unmute") and matched_titles:
                    return {
                        "ok": False,
                        "target": canonical,
                        "error": f"No active OS audio session found for {label} yet; make sure the video is playing.",
                        "message": f"No active OS audio session found for {label} yet; make sure the video is playing.",
                    }
                return {
                    "ok": False,
                    "target": canonical,
                    "error": f"No active audio session found for {label}. Open {label} and start playback first.",
                    "message": f"No active audio session found for {label}. Open {label} and start playback first.",
                }

            applied_procs: List[str] = []
            for pname, sess in matched_sessions:
                vol_iface = sess.SimpleAudioVolume
                if act == "mute":
                    vol_iface.SetMute(1, None)
                elif act == "unmute":
                    vol_iface.SetMute(0, None)
                elif act == "toggle_mute":
                    cur = bool(vol_iface.GetMute())
                    vol_iface.SetMute(0 if cur else 1, None)
                elif act == "get":
                    lvl = round(vol_iface.GetMasterVolume() * 100)
                    muted = bool(vol_iface.GetMute())
                    return {
                        "ok": True,
                        "target": canonical,
                        "process": pname,
                        "level": lvl,
                        "muted": muted,
                        "message": f"{label} volume is {lvl}% ({'muted' if muted else 'unmuted'}).",
                    }
                elif level is not None:
                    clamped = max(0, min(100, int(level)))
                    vol_iface.SetMasterVolume(clamped / 100.0, None)
                    if clamped > 0:
                        vol_iface.SetMute(0, None)
                if pname not in applied_procs:
                    applied_procs.append(pname)

            browser_used = any(p in ("brave.exe", "msedge.exe", "chrome.exe", "firefox.exe") for p in applied_procs)
            note = ""
            if browser_used and shared_browser_note:
                note = f" (Note: OS mixer controls the whole browser process {', '.join(applied_procs)}, so other tabs in that browser share this audio level.)"

            if act == "mute":
                msg = f"Muted {label} audio via {', '.join(applied_procs)}.{note}"
            elif act == "unmute":
                msg = f"Unmuted {label} audio via {', '.join(applied_procs)}.{note}"
            elif act == "toggle_mute":
                msg = f"Toggled mute on {label} via {', '.join(applied_procs)}.{note}"
            else:
                clamped = max(0, min(100, int(level or 0)))
                msg = f"{label} volume set to {clamped}% via {', '.join(applied_procs)}.{note}"

            return {
                "ok": True,
                "target": canonical,
                "processes": applied_procs,
                "shared_browser_session": bool(browser_used and shared_browser_note),
                "level": max(0, min(100, int(level))) if level is not None else None,
                "action": act,
                "message": msg,
            }
        except Exception as exc:
            event_bus.log("ERROR", "pc_controller", f"Per-app audio control failed for {label}", exc)
            return {"ok": False, "target": canonical, "error": str(exc), "message": f"Failed controlling {label} audio: {exc}"}

    def set_wifi(self, action: str = "toggle") -> Dict[str, Any]:
        act = action.lower().strip()
        if sys.platform != "win32":
            return {"ok": False, "error": "Wi-Fi control is only supported on Windows."}
        try:
            ps_get = (
                "Get-NetAdapter | Where-Object { "
                "($_.Name -match 'Wi-?Fi|Wireless' -or $_.InterfaceDescription -match 'Wi-?Fi|Wireless|802\\.11') "
                "-and $_.Status -ne 'Not Present' } | Select-Object -First 1 Name,Status | ConvertTo-Json -Compress"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_get],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            import json as _json

            raw = (proc.stdout or "").strip()
            if not raw:
                return {"ok": False, "error": "No active Wi-Fi adapter detected.", "message": "No active Wi-Fi adapter detected."}
            adapter = _json.loads(raw)
            name = str(adapter.get("Name") or "Wi-Fi")
            status = str(adapter.get("Status") or "").strip().lower()
            is_on = status in ("up", "connected", "enabled")

            if act == "status":
                return {"ok": True, "adapter": name, "enabled": is_on, "message": f"Wi-Fi ({name}) is currently {'ON' if is_on else 'OFF'}."}

            if act == "toggle":
                desired_on = not is_on
            elif act in ("on", "enable"):
                desired_on = True
            elif act in ("off", "disable"):
                desired_on = False
            else:
                return {"ok": False, "error": f"Unknown Wi-Fi action: {action}"}

            cmdlet = "Enable-NetAdapter" if desired_on else "Disable-NetAdapter"
            ps_set = f"{cmdlet} -Name '{name.replace(chr(39), '')}' -Confirm:$false -ErrorAction Stop"
            set_proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_set],
                capture_output=True,
                text=True,
                timeout=12,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if set_proc.returncode == 0:
                state_txt = "ON" if desired_on else "OFF"
                return {"ok": True, "adapter": name, "enabled": desired_on, "message": f"Wi-Fi ({name}) turned {state_txt}."}

            err_txt = (set_proc.stderr or set_proc.stdout or "").strip()
            if any(tok in err_txt.lower() for tok in ("access is denied", "permission", "elevation", "administrator")):
                return {
                    "ok": False,
                    "requires_admin": True,
                    "adapter": name,
                    "error": "Administrator permission is required to toggle the Wi-Fi adapter.",
                    "message": f"Boss, toggling Wi-Fi ({name}) requires Administrator privileges. Run Nova as Administrator to switch it directly.",
                }
            return {"ok": False, "adapter": name, "error": err_txt, "message": f"Could not toggle Wi-Fi ({name}): {err_txt[:160]}"}
        except Exception as exc:
            event_bus.log("ERROR", "pc_controller", "Wi-Fi control failed", exc)
            return {"ok": False, "error": str(exc), "message": f"Wi-Fi control failed: {exc}"}

    def set_flight_mode(self, action: str = "toggle") -> Dict[str, Any]:
        act = action.lower().strip()
        if sys.platform != "win32":
            return {"ok": False, "error": "Flight mode control is only supported on Windows."}
        try:
            ps_radio = (
                "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
                "$null = [Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType=WindowsRuntime]; "
                "$op = [Windows.Devices.Radios.Radio]::GetRadiosAsync(); "
                "Write-Output 'WINRT_OK'"
            )
            probe = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_radio],
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            target_label = "Flight mode" if act == "toggle" else f"Flight mode ({act})"
            subprocess.Popen(["cmd", "/c", "start", "ms-settings:network-airplanemode"], creationflags=subprocess.CREATE_NO_WINDOW)
            return {
                "ok": False,
                "manual_confirmation_required": True,
                "winrt_available": "WINRT_OK" in (probe.stdout or ""),
                "action": act,
                "message": (
                    f"Windows blocks direct programmatic {target_label} switching without OS confirmation. "
                    "I opened Airplane Mode settings so you can flip it in one click, Boss."
                ),
            }
        except Exception as exc:
            event_bus.log("ERROR", "pc_controller", "Flight mode control failed", exc)
            return {"ok": False, "error": str(exc), "message": f"Could not open Flight mode settings: {exc}"}

    def set_brightness(self, level: Optional[int] = None, action: str = "set", step: int = 15) -> Dict[str, Any]:
        if sbc is None:
            return {"ok": False, "error": "screen_brightness_control is not installed."}
        act = action.lower().strip()
        try:
            current_list = sbc.get_brightness()
            cur = int(current_list[0]) if isinstance(current_list, list) and current_list else int(current_list)
            if act == "get":
                return {"ok": True, "level": cur, "message": f"Screen brightness is {cur}%."}
            if act == "up":
                target = min(100, cur + step)
            elif act == "down":
                target = max(0, cur - step)
            elif level is not None:
                target = max(0, min(100, int(level)))
            else:
                return {"ok": False, "error": "Specify brightness level (0-100) or action (get/up/down)."}
            sbc.set_brightness(target)
            return {"ok": True, "level": target, "message": f"Screen brightness set to {target}%."}
        except Exception as exc:
            event_bus.log("ERROR", "pc_controller", "Brightness control failed", exc)
            return {"ok": False, "error": str(exc)}

    def press_media_key(self, key: str) -> Dict[str, Any]:
        k = key.lower().strip()
        vk = MEDIA_KEY_MAP.get(k)
        if not vk:
            return {"ok": False, "error": f"Unknown media key '{key}'. Allowed: {sorted(MEDIA_KEY_MAP.keys())}"}
        self._tap_vk(vk)
        return {"ok": True, "message": f"Pressed media key '{k}'."}

    def _resolve_app_meta(self, app_name: str) -> Dict[str, Any]:
        key = app_name.lower().strip()
        if key in APP_ALIASES:
            return APP_ALIASES[key]
        for k, v in APP_ALIASES.items():
            if k in key or key in k:
                return v
        guess_exe = key if key.endswith(".exe") else f"{key.replace(' ', '')}.exe"
        return {"label": app_name.strip().title(), "exes": (guess_exe,), "appx": re.escape(key.replace(" ", "")), "win_titles": (key,)}

    def _find_matching_processes(self, meta: Dict[str, Any], raw_key: str) -> List[psutil.Process]:
        target_exes = {e.lower() for e in meta.get("exes", ())}
        skip_exes = {"update.exe"} if "discord" in raw_key else set()
        matches: List[psutil.Process] = []
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pname = (proc.info.get("name") or "").lower()
                if not pname or pname in skip_exes:
                    continue
                if pname in target_exes or (raw_key and len(raw_key) >= 4 and raw_key in pname):
                    matches.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return matches

    def open_app(self, app_name: str) -> Dict[str, Any]:
        key = app_name.lower().strip()
        if not key:
            return {"ok": False, "error": "App name cannot be empty.", "message": "App name cannot be empty."}

        if key in ALLOWLISTED_APPS:
            try:
                cmd = ALLOWLISTED_APPS[key]
                creationflags = subprocess.CREATE_NO_WINDOW if (sys.platform == "win32" and cmd[0] == "cmd") else 0
                subprocess.Popen(cmd, creationflags=creationflags)
                return {"ok": True, "app": key, "method": "allowlist", "message": f"Opened {app_name}."}
            except Exception as exc:
                event_bus.log("WARNING", "pc_controller", f"Allowlist open failed for '{key}'", exc)

        if sys.platform == "win32":
            start_hit = find_start_app_id(app_name)
            if start_hit:
                launched = launch_start_app(start_hit["app_id"])
                if launched.get("ok"):
                    return {
                        "ok": True,
                        "app": key,
                        "method": "start_apps",
                        "app_id": start_hit["app_id"],
                        "target": launched["target"],
                        "message": f"Opened {start_hit['name']}.",
                    }
                event_bus.log("WARNING", "pc_controller", f"StartApps launch error for {start_hit['name']}: {launched.get('error')}")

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
                        if key in lnk.stem.lower():
                            os.startfile(str(lnk))
                            return {"ok": True, "app": key, "method": "shortcut", "path": str(lnk), "message": f"Opened {lnk.stem}."}
                except Exception:
                    continue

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
                                if key.replace(" ", "") in sub_name.lower():
                                    with winreg.OpenKey(base_k, sub_name) as app_k:
                                        exe_path, _ = winreg.QueryValueEx(app_k, "")
                                        if exe_path and Path(exe_path).exists():
                                            os.startfile(str(exe_path))
                                            return {"ok": True, "app": key, "method": "registry_app_path", "path": str(exe_path), "message": f"Opened {app_name}."}
                    except OSError:
                        continue
            except Exception:
                pass

            meta = self._resolve_app_meta(app_name)
            appx_pat = meta.get("appx") or re.escape(key.replace(" ", ""))
            if appx_pat:
                try:
                    ps_cmd = (
                        f"Get-AppxPackage | Where-Object {{ $_.Name -match '{appx_pat}' }} "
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
                        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{pfn}!App"])
                        return {"ok": True, "app": key, "method": "appx", "package": pfn, "message": f"Opened {meta['label']}."}
                except Exception as exc:
                    event_bus.log("WARNING", "pc_controller", f"Appx launch check failed for '{key}'", exc)

            folder_roots = [
                Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
                Path(os.environ.get("PROGRAMFILES", "")),
                Path(os.environ.get("PROGRAMFILES(X86)", "")),
            ]
            exe_targets = {e.lower() for e in meta.get("exes", ())}
            for root in folder_roots:
                if not root.exists():
                    continue
                try:
                    for child in root.iterdir():
                        if key.replace(" ", "") in child.name.lower().replace(" ", "") and child.is_dir():
                            for exe in child.rglob("*.exe"):
                                if exe.name.lower() in exe_targets or key.replace(" ", "") in exe.stem.lower():
                                    os.startfile(str(exe))
                                    return {"ok": True, "app": key, "method": "install_folder", "path": str(exe), "message": f"Opened {app_name}."}
                except Exception:
                    continue

        if app_open is not None:
            buf = io.StringIO()
            try:
                with redirect_stdout(buf):
                    app_open(key, match_closest=True, throw_error=True)
                out = buf.getvalue()
                if "NOT FOUND" not in out.upper():
                    return {"ok": True, "app": key, "method": "appopener", "message": f"Opened {app_name}."}
            except Exception as exc:
                event_bus.log("WARNING", "pc_controller", f"AppOpener failed for '{key}'", exc)

        return {"ok": False, "error": f"Could not find installed app '{app_name}'.", "message": f"I couldn't find '{app_name}' installed on your laptop, Boss."}

    def close_app(self, app_name: str) -> Dict[str, Any]:
        key = app_name.lower().strip()
        if not key:
            return {"ok": False, "error": "App name cannot be empty.", "message": "App name cannot be empty."}

        meta = self._resolve_app_meta(app_name)
        label = meta["label"]
        running = self._find_matching_processes(meta, key)

        uwp_windows = []
        if gw is not None and meta.get("win_titles"):
            try:
                for w in gw.getAllWindows():
                    wt = (w.title or "").lower()
                    if any(t in wt for t in meta["win_titles"]):
                        uwp_windows.append(w)
            except Exception:
                pass

        if not running and not uwp_windows:
            return {"ok": False, "not_running": True, "app": label, "message": f"{label} is not running, Boss."}

        errors: List[str] = []
        killed_exes: List[str] = []

        for exe in meta.get("exes", ()):
            if sys.platform == "win32":
                try:
                    tk = subprocess.run(
                        ["taskkill", "/F", "/IM", exe, "/T"],
                        capture_output=True,
                        text=True,
                        timeout=8,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    if tk.returncode == 0:
                        killed_exes.append(exe)
                    elif "not found" not in (tk.stderr or tk.stdout or "").lower():
                        err_clean = (tk.stderr or tk.stdout or "").strip()
                        if err_clean:
                            errors.append(err_clean)
                except Exception as exc:
                    errors.append(str(exc))

        for proc in running:
            try:
                if proc.is_running():
                    proc.kill()
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                errors.append(f"Access denied terminating {proc.info.get('name')} (PID {proc.pid}).")
            except Exception as exc:
                errors.append(str(exc))

        for w in uwp_windows:
            try:
                w.close()
            except Exception:
                pass

        time.sleep(0.55)
        remaining = self._find_matching_processes(meta, key)
        if not remaining:
            return {"ok": True, "app": label, "verified_closed": True, "killed_exes": killed_exes, "message": f"Boss, {label} is closed."}

        rem_names = sorted({f"{p.info.get('name')}(PID {p.pid})" for p in remaining})
        err_detail = "; ".join(errors[:2]) if errors else "process is still running"
        return {
            "ok": False,
            "app": label,
            "verified_closed": False,
            "remaining": rem_names,
            "error": err_detail,
            "message": f"Could not fully close {label} ({', '.join(rem_names)} still running: {err_detail}).",
        }

    def restart_app(self, app_name: str, wait_s: float = 0.8) -> Dict[str, Any]:
        key = (app_name or "").strip()
        if not key:
            return {"ok": False, "error": "App name cannot be empty.", "message": "Please tell me which app to restart, Boss."}
        meta = self._resolve_app_meta(key)
        label = meta["label"]
        close_res = self.close_app(key)
        killed_ok = bool(close_res.get("ok")) or bool(close_res.get("not_running"))
        if not killed_ok:
            event_bus.log("WARNING", "pc_controller", f"restart_app({label}) close step failed: {close_res.get('message')}")
            return {
                "ok": False,
                "app": label,
                "stage": "close",
                "close_result": close_res,
                "error": close_res.get("error") or close_res.get("message", ""),
                "message": f"Couldn't close {label} before restarting: {close_res.get('message')}",
            }
        time.sleep(max(0.3, float(wait_s)))
        open_res = self.open_app(key)
        ok = bool(open_res.get("ok"))
        if ok:
            msg = f"Restarted {label} cleanly, Boss." if not close_res.get("not_running") else f"{label} wasn't running — launched it fresh for you, Boss."
            event_bus.log("INFO", "pc_controller", f"restart_app({label}): {msg}")
        else:
            msg = f"Closed {label}, but relaunching failed: {open_res.get('message') or open_res.get('error')}"
            event_bus.log("ERROR", "pc_controller", f"restart_app({label}) open step failed: {msg}")
        return {
            "ok": ok,
            "app": label,
            "stage": "done" if ok else "open",
            "close_result": close_res,
            "open_result": open_res,
            "message": msg,
        }

    def _score_match(self, query_lower: str, name_stem: str) -> int:
        stem = name_stem.lower()
        if stem == query_lower:
            return 100
        if stem.startswith(query_lower):
            return 85
        if query_lower in stem:
            return 70
        q_tokens = [t for t in re.split(r"[\s_\-.]+", query_lower) if t]
        if q_tokens and all(t in stem for t in q_tokens):
            return 60
        overlap = sum(1 for t in q_tokens if t in stem)
        if q_tokens and overlap > 0:
            return int(40 * (overlap / len(q_tokens)))
        return 0

    def _search_roots(self) -> List[Path]:
        user_prof = Path(os.environ.get("USERPROFILE", ""))
        priority = [
            user_prof / "Desktop",
            user_prof / "Documents",
            user_prof / "Downloads",
            user_prof / "Pictures",
            user_prof / "Videos",
            user_prof / "Music",
            user_prof / "OneDrive",
        ]
        roots = [p for p in priority if p.exists()]
        for drv in _get_local_drives():
            if drv not in roots:
                roots.append(drv)
        return roots

    def find_and_open_file(
        self,
        query: str,
        file_type: Optional[str] = None,
        *,
        open_result: bool = True,
        max_seconds: float = 8.0,
    ) -> Dict[str, Any]:
        q = query.strip().strip('"').strip("'")
        if not q:
            return {"ok": False, "message": "File search query cannot be empty."}
        q_low = q.lower()
        allowed_exts: Optional[Tuple[str, ...]] = None
        if file_type:
            ft = file_type.lower().strip().lstrip(".")
            allowed_exts = FILE_TYPE_EXTS.get(ft, (f".{ft}",))
        else:
            ext_in_q = Path(q_low).suffix
            if ext_in_q:
                allowed_exts = (ext_in_q,)
                q_low = Path(q_low).stem

        deadline = time.monotonic() + max_seconds
        seen: set = set()
        hits: List[Tuple[int, str]] = []

        for root in self._search_roots():
            if time.monotonic() > deadline:
                break
            is_drive_root = root.parent == root
            for cur_root, dirs, files in os.walk(str(root), topdown=True):
                if time.monotonic() > deadline:
                    break
                cur_low = cur_root.lower()
                if "appdata\\local\\temp" in cur_low or "appdata\\local\\packages" in cur_low:
                    dirs[:] = []
                    continue
                dirs[:] = [
                    d for d in dirs
                    if d.lower() not in _SKIP_SEARCH_DIRS and not d.startswith(".")
                ]
                if is_drive_root and cur_root.count(os.sep) > 5:
                    dirs[:] = []
                for fname in files:
                    fp = Path(cur_root) / fname
                    fp_str = str(fp)
                    if fp_str in seen:
                        continue
                    seen.add(fp_str)
                    if allowed_exts and fp.suffix.lower() not in allowed_exts:
                        continue
                    score = self._score_match(q_low, fp.stem)
                    if score < 40 and q_low in fname.lower():
                        score = 65
                    if score >= 40:
                        hits.append((score, fp_str))
                        if score == 100:
                            break
                if any(s == 100 for s, _ in hits):
                    break
            if any(s == 100 for s, _ in hits):
                break

        if not hits:
            return {"ok": False, "matches": [], "message": f"I couldn't find a file matching '{query}', Boss."}

        hits.sort(key=lambda x: (-x[0], len(x[1])))
        top_path = hits[0][1]
        others = [p for _, p in hits[1:6]]
        if open_result and sys.platform == "win32":
            try:
                os.startfile(top_path)
            except Exception as exc:
                return {"ok": False, "path": top_path, "error": str(exc), "message": f"Found '{top_path}' but failed to open it: {exc}"}

        msg = f"Opened file '{Path(top_path).name}' ({top_path})."
        if others:
            msg += f" Found {len(others)} other close match(es)."
        return {"ok": True, "path": top_path, "matches": [top_path, *others], "others": others, "message": msg}

    def find_and_open_folder(
        self,
        query: str,
        *,
        open_result: bool = True,
        max_seconds: float = 8.0,
    ) -> Dict[str, Any]:
        q = query.strip().strip('"').strip("'")
        if not q:
            return {"ok": False, "message": "Folder search query cannot be empty."}
        q_low = q.lower()
        deadline = time.monotonic() + max_seconds
        seen: set = set()
        hits: List[Tuple[int, str]] = []

        for root in self._search_roots():
            if time.monotonic() > deadline:
                break
            is_drive_root = root.parent == root
            for cur_root, dirs, _ in os.walk(str(root), topdown=True):
                if time.monotonic() > deadline:
                    break
                cur_low = cur_root.lower()
                if "appdata\\local\\temp" in cur_low or "appdata\\local\\packages" in cur_low:
                    dirs[:] = []
                    continue
                dirs[:] = [
                    d for d in dirs
                    if d.lower() not in _SKIP_SEARCH_DIRS and not d.startswith(".")
                ]
                if is_drive_root and cur_root.count(os.sep) > 4:
                    dirs[:] = []
                for dname in dirs:
                    dp = str(Path(cur_root) / dname)
                    if dp in seen:
                        continue
                    seen.add(dp)
                    score = self._score_match(q_low, dname)
                    if score >= 50:
                        hits.append((score, dp))
                        if score == 100:
                            break
                if any(s == 100 for s, _ in hits):
                    break
            if any(s == 100 for s, _ in hits):
                break

        if not hits:
            return {"ok": False, "matches": [], "message": f"I couldn't find a folder matching '{query}', Boss."}

        hits.sort(key=lambda x: (-x[0], len(x[1])))
        top_path = hits[0][1]
        others = [p for _, p in hits[1:6]]
        if open_result and sys.platform == "win32":
            try:
                os.startfile(top_path)
            except Exception as exc:
                return {"ok": False, "path": top_path, "error": str(exc), "message": f"Found '{top_path}' but failed to open it: {exc}"}

        msg = f"Opened folder '{Path(top_path).name}' ({top_path})."
        if others:
            msg += f" Found {len(others)} other close match(es)."
        return {"ok": True, "path": top_path, "matches": [top_path, *others], "others": others, "message": msg}

    def focus_window(self, title_query: str) -> Dict[str, Any]:
        if gw is None:
            return {"ok": False, "error": "pygetwindow is unavailable."}
        q = title_query.lower().strip()
        matches = [w for w in gw.getAllWindows() if q and q in (w.title or "").lower() and (w.title or "").strip()]
        if not matches:
            return {"ok": False, "error": f"No open window matching '{title_query}'."}
        win = matches[0]
        try:
            if win.isMinimized:
                win.restore()
            win.activate()
            return {"ok": True, "title": win.title, "message": f"Focused window '{win.title}'."}
        except Exception as exc:
            event_bus.log("WARNING", "pc_controller", f"Could not focus window '{win.title}'", exc)
            return {"ok": False, "error": str(exc)}

    def list_open_windows(self) -> List[str]:
        if gw is None:
            return []
        try:
            titles = [w.title.strip() for w in gw.getAllWindows() if (w.title or "").strip()]
            return list(dict.fromkeys(titles))[:25]
        except Exception:
            return []

    def open_url(self, url: str, browser: Optional[str] = None) -> Dict[str, Any]:
        clean = url.strip()
        if not clean.startswith(("http://", "https://", "spotify:")):
            return {"ok": False, "error": "Only http://, https://, and spotify: URLs are allowed.", "message": f"Cannot open unsupported URL: {clean}"}
        if browser and browser.strip():
            exe, label = _resolve_browser_exe(browser)
            if not exe:
                msg = f"Could not find {label} installed on your laptop, Boss."
                event_bus.log("WARNING", "pc_controller", msg)
                return {"ok": False, "url": clean, "browser": label, "error": msg, "message": msg}
            try:
                subprocess.Popen(
                    [exe, clean],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return {
                    "ok": True,
                    "url": clean,
                    "browser": label,
                    "executable": exe,
                    "method": "browser_exe",
                    "message": f"Opening {clean} in {label}.",
                }
            except Exception as exc:
                event_bus.log("ERROR", "pc_controller", f"Failed launching {label} for '{clean}'", exc)
                return {"ok": False, "url": clean, "browser": label, "error": str(exc), "message": f"Failed to open {label}: {exc}"}
        try:
            opened = bool(webbrowser.open(clean))
            if not opened:
                msg = f"Your system browser did not accept opening {clean}."
                event_bus.log("WARNING", "pc_controller", msg)
                return {"ok": False, "url": clean, "method": "default_browser", "error": msg, "message": msg}
            return {"ok": True, "url": clean, "browser": "default", "method": "default_browser", "message": f"Opening {clean}."}
        except Exception as exc:
            event_bus.log("ERROR", "pc_controller", f"webbrowser.open failed for '{clean}'", exc)
            return {"ok": False, "url": clean, "error": str(exc), "message": f"Failed to open {clean}: {exc}"}

    def open_site(self, site: str, browser: Optional[str] = None) -> Dict[str, Any]:
        key = re.sub(r"\s+", " ", (site or "").strip().lower()).rstrip("./")
        if key in COMMON_SITES:
            display_name, url = COMMON_SITES[key]
        elif re.match(r"^(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/.*)?$", key):
            url = key if key.startswith(("http://", "https://")) else f"https://{key}"
            display_name = key
        else:
            return {"ok": False, "error": f"Unknown site '{site}'.", "message": f"I don't recognize the site '{site}', Boss."}
        res = self.open_url(url, browser=browser)
        if res.get("ok"):
            b_label = res.get("browser")
            if b_label and b_label != "default":
                res["message"] = f"Opening {display_name} on {b_label}."
            else:
                res["message"] = f"Opening {display_name}."
            res["site"] = display_name
        return res

    def take_screenshot(self, label: str = "nova") -> Dict[str, Any]:
        if pyautogui is None:
            return {"ok": False, "error": "PyAutoGUI is unavailable."}
        try:
            safe_label = "".join(c for c in label if c.isalnum() or c in ("-", "_")) or "nova"
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            path = CAPTURES_DIR / f"screenshot_{safe_label}_{ts}.png"
            img = pyautogui.screenshot()
            img.save(str(path))
            return {"ok": True, "path": str(path), "message": f"Screenshot saved to {path}."}
        except Exception as exc:
            event_bus.log("ERROR", "pc_controller", "Screenshot failed", exc)
            return {"ok": False, "error": str(exc)}

    def clipboard(self, action: str = "read", text: str = "") -> Dict[str, Any]:
        act = action.lower().strip()
        try:
            if act == "read":
                content = pyperclip.paste()
                return {"ok": True, "text": content, "message": f"Clipboard read ({len(content)} chars)."}
            if act == "write":
                pyperclip.copy(text)
                return {"ok": True, "message": f"Copied {len(text)} characters to clipboard."}
            return {"ok": False, "error": "Clipboard action must be 'read' or 'write'."}
        except Exception as exc:
            event_bus.log("ERROR", "pc_controller", "Clipboard operation failed", exc)
            return {"ok": False, "error": str(exc)}

    def get_system_stats(self) -> Dict[str, Any]:
        try:
            cpu = psutil.cpu_percent(interval=None)
            mem = psutil.virtual_memory()
            disk = psutil.disk_usage(str(BASE_DIR.anchor or BASE_DIR))
            batt = None
            try:
                b = psutil.sensors_battery()
                if b is not None:
                    batt = {"percent": round(b.percent), "plugged": bool(b.power_plugged)}
            except Exception:
                batt = None
            vol = self.get_volume()
            return {
                "ok": True,
                "cpu_percent": round(cpu, 1),
                "ram_percent": round(mem.percent, 1),
                "ram_used_gb": round(mem.used / (1024 ** 3), 1),
                "ram_total_gb": round(mem.total / (1024 ** 3), 1),
                "disk_percent": round(disk.percent, 1),
                "battery": batt,
                "volume": vol.get("level") if vol.get("ok") else None,
                "muted": vol.get("muted") if vol.get("ok") else None,
            }
        except Exception as exc:
            event_bus.log("ERROR", "pc_controller", "Failed reading system stats", exc)
            return {"ok": False, "error": str(exc)}

    def request_power_action(self, action: str, confirmed: bool = False) -> Dict[str, Any]:
        act = action.lower().strip()
        if act == "lock":
            if sys.platform == "win32":
                ctypes.windll.user32.LockWorkStation()
                return {"ok": True, "message": "Workstation locked, Boss."}
            return {"ok": False, "error": "Lock workstation is only supported on Windows."}

        allowed_destructive = {
            "shutdown": "Shut down this PC in 10 seconds",
            "restart": "Restart this PC in 10 seconds",
            "sleep": "Put this PC to sleep immediately",
            "cancel_shutdown": "Cancel a scheduled Windows shutdown",
        }
        if act not in allowed_destructive:
            return {"ok": False, "error": f"Unsupported power action '{action}'. Allowed: lock, sleep, restart, shutdown, cancel_shutdown."}

        if act == "cancel_shutdown":
            subprocess.run(["shutdown", "/a"], capture_output=True)
            return {"ok": True, "message": "Attempted to cancel pending shutdown."}

        if not confirmed:
            cid = f"confirm_{uuid.uuid4().hex[:8]}"
            desc = allowed_destructive[act]
            event_bus.register_confirmation(
                confirm_id=cid,
                action="pc_power",
                description=f"Confirm PC power action: {desc}?",
                payload={"power_action": act},
            )
            return {
                "ok": True,
                "requires_confirmation": True,
                "confirm_id": cid,
                "message": f"Confirmation requested in the HUD before executing '{act}', Boss.",
            }

        if sys.platform != "win32":
            return {"ok": False, "error": "Power actions are only supported on Windows."}
        try:
            if act == "shutdown":
                subprocess.Popen(["shutdown", "/s", "/t", "10"])
                return {"ok": True, "message": "PC shutdown scheduled in 10 seconds."}
            if act == "restart":
                subprocess.Popen(["shutdown", "/r", "/t", "10"])
                return {"ok": True, "message": "PC restart scheduled in 10 seconds."}
            if act == "sleep":
                subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
                return {"ok": True, "message": "Putting PC to sleep."}
        except Exception as exc:
            event_bus.log("ERROR", "pc_controller", f"Power action '{act}' failed", exc)
            return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": "Unhandled power action."}

    def recycle_file_with_confirm(self, target_path: Path, confirmed: bool = False) -> Dict[str, Any]:
        if not target_path.exists():
            return {"ok": False, "error": f"Path does not exist: {target_path}"}
        if not confirmed:
            cid = f"confirm_{uuid.uuid4().hex[:8]}"
            event_bus.register_confirmation(
                confirm_id=cid,
                action="recycle_file",
                description=f"Move '{target_path.name}' to the Recycle Bin?",
                payload={"path": str(target_path)},
            )
            return {
                "ok": True,
                "requires_confirmation": True,
                "confirm_id": cid,
                "message": f"Requested confirmation to recycle '{target_path.name}'.",
            }
        if send2trash is None:
            return {"ok": False, "error": "send2trash package unavailable."}
        send2trash(str(target_path))
        return {"ok": True, "message": f"Moved '{target_path.name}' to the Recycle Bin."}

    def open_standard_folder(self, folder_name: str) -> Dict[str, Any]:
        key = re.sub(r"\s+", " ", (folder_name or "").lower()).strip()
        user_prof = Path(os.environ.get("USERPROFILE", ""))
        mapping: Dict[str, Path] = {
            "desktop": user_prof / "Desktop",
            "downloads": user_prof / "Downloads",
            "download": user_prof / "Downloads",
            "documents": user_prof / "Documents",
            "docs": user_prof / "Documents",
            "pictures": user_prof / "Pictures",
            "photos": user_prof / "Pictures",
            "videos": user_prof / "Videos",
            "music": user_prof / "Music",
            "onedrive": user_prof / "OneDrive",
            "nova": BASE_DIR,
            "nova folder": BASE_DIR,
            "project": BASE_DIR,
            "project folder": BASE_DIR,
            "uploads": BASE_DIR / "uploads",
            "exports": BASE_DIR / "exports",
            "captures": CAPTURES_DIR,
        }
        target = mapping.get(key)
        if target is None:
            return self.find_and_open_folder(folder_name)
        if not target.exists():
            return {"ok": False, "path": str(target), "message": f"Folder '{target}' does not exist, Boss."}
        if sys.platform == "win32":
            try:
                os.startfile(str(target))
            except Exception as exc:
                return {"ok": False, "path": str(target), "error": str(exc), "message": f"Failed opening '{target}': {exc}"}
        return {"ok": True, "path": str(target), "message": f"Opened folder '{target.name}' ({target})."}

    def _find_steam_game_appid(self, search_terms: List[str]) -> Optional[Tuple[str, str]]:
        steam_roots: List[Path] = []
        for candidate in (
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Steam",
            Path(os.environ.get("PROGRAMFILES", "")) / "Steam",
            Path("D:/Steam"),
            Path("D:/SteamLibrary"),
            Path("E:/Steam"),
            Path("E:/SteamLibrary"),
        ):
            if candidate.exists():
                steam_roots.append(candidate)
        for sr in list(steam_roots):
            vdf = sr / "steamapps" / "libraryfolders.vdf"
            if vdf.is_file():
                try:
                    raw = vdf.read_text(encoding="utf-8", errors="ignore")
                    for m in re.finditer(r'"path"\s+"([^"]+)"', raw):
                        lib = Path(m.group(1).replace("\\\\", "\\"))
                        if lib.exists() and lib not in steam_roots:
                            steam_roots.append(lib)
                except Exception:
                    pass
        for sr in steam_roots:
            apps_dir = sr / "steamapps"
            if not apps_dir.is_dir():
                continue
            for acf in apps_dir.glob("appmanifest_*.acf"):
                try:
                    txt = acf.read_text(encoding="utf-8", errors="ignore")
                    m_id = re.search(r'"appid"\s+"(\d+)"', txt)
                    m_nm = re.search(r'"name"\s+"([^"]+)"', txt)
                    if not m_id or not m_nm:
                        continue
                    g_name = m_nm.group(1).strip()
                    g_low = g_name.lower()
                    if any(t in g_low for t in search_terms):
                        return m_id.group(1), g_name
                except Exception:
                    continue
        return None

    def _find_epic_game_app(self, search_terms: List[str]) -> Optional[Tuple[str, str]]:
        manifest_dir = Path(os.environ.get("PROGRAMDATA", "")) / "Epic" / "EpicGamesLauncher" / "Data" / "Manifests"
        if not manifest_dir.is_dir():
            return None
        for item_f in manifest_dir.glob("*.item"):
            try:
                data = json.loads(item_f.read_text(encoding="utf-8", errors="ignore"))
                disp = str(data.get("DisplayName") or "").strip()
                app_name = str(data.get("AppName") or "").strip()
                if not disp or not app_name:
                    continue
                if any(t in disp.lower() for t in search_terms):
                    return app_name, disp
            except Exception:
                continue
        return None

    def launch_game(self, game_name: str) -> Dict[str, Any]:
        raw = re.sub(r"\s+", " ", (game_name or "").strip(" .!?"))
        if not raw:
            return {"ok": False, "error": "Game name cannot be empty.", "message": "Please tell me which game to launch, Boss."}
        low = raw.lower()
        alias_map: Dict[str, Tuple[str, ...]] = {
            "gta 5": ("grand theft auto v", "gta v", "gta 5", "gtav", "playgtav"),
            "gta v": ("grand theft auto v", "gta v", "gta 5", "gtav", "playgtav"),
            "gtav": ("grand theft auto v", "gta v", "gta 5", "gtav", "playgtav"),
            "rdr2": ("red dead redemption 2", "rdr2"),
            "rdr 2": ("red dead redemption 2", "rdr2"),
            "val": ("valorant",),
            "valorant": ("valorant",),
            "cs2": ("counter-strike 2", "counter strike 2", "cs2"),
            "csgo": ("counter-strike 2", "counter-strike", "csgo"),
            "fc 24": ("fc 24", "ea sports fc 24", "fifa 24"),
            "fc 25": ("fc 25", "ea sports fc 25", "fifa 25"),
            "fifa": ("ea sports fc", "fifa"),
            "minecraft": ("minecraft",),
            "cyberpunk": ("cyberpunk 2077", "cyberpunk"),
            "rocket league": ("rocket league",),
            "fortnite": ("fortnite",),
            "apex": ("apex legends",),
            "elden ring": ("elden ring",),
            "witcher 3": ("the witcher 3", "witcher 3"),
        }
        terms = list(alias_map.get(low, (low,)))
        if low not in terms:
            terms.append(low)

        steam_hit = self._find_steam_game_appid(terms)
        if steam_hit:
            appid, disp = steam_hit
            uri = f"steam://rungameid/{appid}"
            if sys.platform == "win32":
                try:
                    os.startfile(uri)
                    event_bus.log("INFO", "pc_controller", f"Launched Steam game '{disp}' ({uri}).")
                    return {"ok": True, "game": disp, "method": "steam", "target": uri, "message": f"Launching {disp} via Steam, Boss."}
                except Exception as exc:
                    return {"ok": False, "error": str(exc), "message": f"Found {disp} on Steam, but failed launching it: {exc}"}
            return {"ok": True, "game": disp, "method": "steam", "target": uri, "message": f"Launching {disp} via Steam, Boss."}

        epic_hit = self._find_epic_game_app(terms)
        if epic_hit:
            epic_id, disp = epic_hit
            uri = f"com.epicgames.launcher://apps/{epic_id}?action=launch&silent=true"
            if sys.platform == "win32":
                try:
                    os.startfile(uri)
                    event_bus.log("INFO", "pc_controller", f"Launched Epic game '{disp}' ({uri}).")
                    return {"ok": True, "game": disp, "method": "epic", "target": uri, "message": f"Launching {disp} via Epic Games, Boss."}
                except Exception as exc:
                    return {"ok": False, "error": str(exc), "message": f"Found {disp} on Epic Games, but failed launching it: {exc}"}
            return {"ok": True, "game": disp, "method": "epic", "target": uri, "message": f"Launching {disp} via Epic Games, Boss."}

        shortcut_roots = [
            Path(os.environ.get("USERPROFILE", "")) / "Desktop",
            Path(os.environ.get("PUBLIC", "")) / "Desktop",
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        for root in shortcut_roots:
            if not root.exists():
                continue
            try:
                for pat in ("*.lnk", "*.url"):
                    for sc in root.rglob(pat):
                        sc_low = sc.stem.lower()
                        if any(t in sc_low for t in terms):
                            if sys.platform == "win32":
                                os.startfile(str(sc))
                            event_bus.log("INFO", "pc_controller", f"Launched game shortcut '{sc}'.")
                            return {"ok": True, "game": sc.stem, "method": "shortcut", "path": str(sc), "message": f"Launching {sc.stem}, Boss."}
            except Exception:
                continue

        game_roots: List[Path] = [
            Path(os.environ.get("PROGRAMFILES", "")) / "Rockstar Games",
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Rockstar Games",
            Path(os.environ.get("PROGRAMFILES", "")) / "Riot Games",
            Path("C:/Riot Games"),
            Path("C:/Games"),
            Path("D:/Games"),
            Path("E:/Games"),
        ]
        for root in game_roots:
            if not root.exists():
                continue
            try:
                for child in root.iterdir():
                    if not child.is_dir():
                        continue
                    if any(t in child.name.lower() for t in terms):
                        for exe in child.glob("*.exe"):
                            ex_low = exe.stem.lower()
                            if "unins" in ex_low or "crash" in ex_low or "redist" in ex_low:
                                continue
                            if any(t.replace(" ", "") in ex_low.replace(" ", "") for t in terms) or "launcher" in ex_low:
                                if sys.platform == "win32":
                                    os.startfile(str(exe))
                                event_bus.log("INFO", "pc_controller", f"Launched game executable '{exe}'.")
                                return {"ok": True, "game": child.name, "method": "executable", "path": str(exe), "message": f"Launching {child.name}, Boss."}
            except Exception:
                continue

        msg = f"Boss, I couldn't find '{raw}' installed via Steam, Epic Games, Rockstar/Riot folders, or shortcuts."
        event_bus.log("WARNING", "pc_controller", msg)
        return {"ok": False, "error": "game_not_found", "message": msg}

    def create_document(
        self,
        title: str,
        content: str = "",
        *,
        doc_type: str = "docx",
        location: str = "desktop",
        open_after: bool = True,
    ) -> Dict[str, Any]:
        dt = (doc_type or "docx").lower().strip().lstrip(".")
        if dt in ("word", "doc", "docx"):
            ext = ".docx"
        elif dt in ("notepad", "txt", "text", "note"):
            ext = ".txt"
        else:
            ext = ".docx" if "word" in dt else ".txt"

        loc = (location or "desktop").lower().strip()
        if loc in ("project", "nova", "exports", "workspace"):
            out_dir = BASE_DIR / "exports"
        else:
            desk = Path(os.environ.get("USERPROFILE", "")) / "Desktop"
            out_dir = desk if desk.exists() else (BASE_DIR / "exports")
        out_dir.mkdir(parents=True, exist_ok=True)

        clean_title = re.sub(r'[<>:"/\\|?*]+', "_", (title or "").strip()).strip(" ._-")
        if not clean_title:
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            clean_title = f"NOVA_Document_{ts}"
        if clean_title.lower().endswith((".docx", ".doc", ".txt")):
            clean_title = Path(clean_title).stem
        target = out_dir / f"{clean_title[:70]}{ext}"
        body = content or ""

        try:
            if ext == ".docx":
                try:
                    import docx as _docx
                except ImportError as exc:
                    return {"ok": False, "error": "python-docx is not installed.", "message": "python-docx is required to create Word documents, Boss."}
                doc = _docx.Document()
                if title and title.strip() and not body.startswith(title.strip()):
                    doc.add_heading(title.strip(), level=1)
                for line in body.splitlines():
                    doc.add_paragraph(line)
                if not body.strip() and not title.strip():
                    doc.add_paragraph("")
                doc.save(str(target))
            else:
                target.write_text(body, encoding="utf-8")

            if open_after and sys.platform == "win32":
                try:
                    if ext == ".txt":
                        subprocess.Popen(["notepad.exe", str(target)])
                    else:
                        os.startfile(str(target))
                except Exception as open_exc:
                    event_bus.log("WARNING", "pc_controller", f"Created '{target}' but failed to auto-open: {open_exc}")

            label = "Word document" if ext == ".docx" else "Notepad file"
            msg = f"Created {label} '{target.name}' at {target}."
            event_bus.log("INFO", "pc_controller", msg)
            return {"ok": True, "path": str(target), "filename": target.name, "doc_type": ext.lstrip("."), "message": msg}
        except Exception as exc:
            event_bus.log("ERROR", "pc_controller", f"create_document failed for '{target}'", exc)
            return {"ok": False, "error": str(exc), "message": f"Failed creating document '{target.name}': {exc}"}

pc_controller = PCController()

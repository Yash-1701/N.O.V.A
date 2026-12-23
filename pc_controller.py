from __future__ import annotations

import ctypes
import datetime
import io
import os
import re
import subprocess
import sys
import uuid
import webbrowser
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, List, Optional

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

    def open_app(self, app_name: str) -> Dict[str, Any]:
        key = app_name.lower().strip()
        if not key:
            return {"ok": False, "error": "App name cannot be empty."}

        if key in ALLOWLISTED_APPS:
            try:
                cmd = ALLOWLISTED_APPS[key]
                creationflags = subprocess.CREATE_NO_WINDOW if (sys.platform == "win32" and cmd[0] == "cmd") else 0
                subprocess.Popen(cmd, creationflags=creationflags)
                return {"ok": True, "app": key, "method": "allowlist", "message": f"Opened {app_name}."}
            except Exception as exc:
                event_bus.log("WARNING", "pc_controller", f"Allowlist open failed for '{key}'", exc)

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

        return {"ok": False, "error": f"Could not find allowlisted or installed app '{app_name}'."}

    def close_app(self, app_name: str) -> Dict[str, Any]:
        key = app_name.lower().strip()
        if not key:
            return {"ok": False, "error": "App name cannot be empty."}
        if app_close is not None:
            buf = io.StringIO()
            try:
                with redirect_stdout(buf):
                    app_close(key, match_closest=True)
                out = buf.getvalue()
                if "NOT FOUND" not in out.upper():
                    return {"ok": True, "message": f"Requested closing {app_name}."}
            except Exception as exc:
                event_bus.log("WARNING", "pc_controller", f"AppOpener close failed for '{key}'", exc)

        if gw is not None:
            matches = [w for w in gw.getAllWindows() if key in (w.title or "").lower()]
            if matches:
                try:
                    matches[0].close()
                    return {"ok": True, "message": f"Closed window '{matches[0].title}'."}
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": f"No active window found matching '{app_name}'."}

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

    def open_url(self, url: str) -> Dict[str, Any]:
        clean = url.strip()
        if not clean.startswith(("http://", "https://", "spotify:")):
            return {"ok": False, "error": "Only http://, https://, and spotify: URLs are allowed."}
        webbrowser.open(clean)
        return {"ok": True, "url": clean, "message": f"Opened {clean}."}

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

pc_controller = PCController()

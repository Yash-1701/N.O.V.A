from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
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

    def launch_installed_app(self, platform: str, title: str = "") -> Dict[str, Any]:
        info = self.check_platform_installed(platform)
        if not info.get("installed"):
            return {"ok": False, "installed": False, "display_name": info.get("display_name", platform)}
        method = info.get("method")
        target = info.get("target", "")
        app_id = info.get("app_id", "")
        display_name = info.get("display_name", platform)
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
                if title.strip():
                    return {
                        "ok": True,
                        "installed": True,
                        "method": method,
                        "app_id": app_id,
                        "target": target,
                        "message": f"Launched installed {display_name} app ({target}) for '{title.strip()}'.",
                    }
                return {
                    "ok": True,
                    "installed": True,
                    "method": method,
                    "app_id": app_id,
                    "target": target,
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
                                return {
                                    "ok": True,
                                    "mode": "api_playlist",
                                    "media_kind": kind,
                                    "playlist": name,
                                    "uri": uri,
                                    "message": f"Playing playlist {name} on Spotify.",
                                }
                            self._launch_spotify_uri(uri)
                            return {
                                "ok": True,
                                "mode": "api_playlist_uri",
                                "media_kind": kind,
                                "playlist": name,
                                "uri": uri,
                                "message": f"Opened playlist {name} in Spotify.",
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
                        return {
                            "ok": True,
                            "mode": "api_track",
                            "media_kind": "track",
                            "track": name,
                            "artists": artists,
                            "uri": uri,
                            "message": f"Playing {name} by {artists} on Spotify.",
                        }
                    self._launch_spotify_uri(uri)
                    return {
                        "ok": True,
                        "mode": "api_track_uri",
                        "media_kind": "track",
                        "track": name,
                        "artists": artists,
                        "uri": uri,
                        "message": f"Opened {name} by {artists} in Spotify desktop.",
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
            ok = self._launch_spotify_uri(uri)
            if not ok:
                webbrowser.open(web_url)
                ok = True
            triggered = False
            if ok and act == "play":
                triggered = self._trigger_spotify_desktop_playback()
            label = "playlist" if want_playlist else "track"
            if triggered:
                msg = (
                    f"Opened Spotify desktop for {label} '{search_term}' and sent best-effort play trigger "
                    "(configure SPOTIPY_* in .env for direct API autoplay)."
                )
            else:
                msg = (
                    f"Opened Spotify {label} search for '{search_term}' "
                    "(configure SPOTIPY_* in .env for direct API autoplay)."
                )
            return {
                "ok": ok,
                "mode": "fallback_uri_triggered" if triggered else "fallback_uri",
                "media_kind": kind,
                "uri": uri,
                "web_url": web_url,
                "autoplay_triggered": triggered,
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

    def _trigger_spotify_desktop_playback(self, delay_s: float = 2.0) -> bool:
        try:
            time.sleep(delay_s)
            try:
                import pygetwindow as _gw

                wins = [w for w in _gw.getAllWindows() if "spotify" in (w.title or "").lower()]
                if wins:
                    win = wins[0]
                    if win.isMinimized:
                        win.restore()
                    win.activate()
                    time.sleep(0.35)
            except Exception:
                pass
            try:
                import pyautogui as _pg

                _pg.press("enter")
                time.sleep(0.4)
            except Exception:
                pass
            _tap_vk(VK_MEDIA_PLAY_PAUSE)
            return True
        except Exception as exc:
            event_bus.log("INFO", "media_controller", f"Best-effort Spotify play trigger skipped: {exc}")
            return False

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
        for label, fn in order:
            try:
                res = fn(q, max_results=max_results, sort_by_date=sort_by_date)
                if res:
                    return res
            except Exception as exc:
                event_bus.log("WARNING", "media_controller", f"YouTube search via {label} failed", exc)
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
            if open_video:
                webbrowser.open(fallback_url)
            return {
                "ok": True,
                "url": fallback_url,
                "sort_by_date": sort_by_date,
                "launched_via": "browser_search_fallback",
                "message": f"Opened YouTube search results for '{query}'.",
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
                webbrowser.open(top["url"])
                launched_via = "browser"

        return {
            "ok": True,
            "top": top,
            "results": results,
            "launched_via": launched_via,
            "message": f"Playing '{top['title']}' on YouTube ({top['source']} -> {launched_via}).",
        }

media_controller = MediaController()

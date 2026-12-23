"""Spotify (Web API + URI/media-key fallback) & YouTube (Data API / yt-dlp / scrape) controller."""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional

from nova_events import event_bus

try:
    import spotipy  # type: ignore
    from spotipy.oauth2 import SpotifyOAuth  # type: ignore
except Exception:
    spotipy = None  # type: ignore
    SpotifyOAuth = None  # type: ignore

try:
    import yt_dlp  # type: ignore
except Exception:
    yt_dlp = None  # type: ignore

BASE_DIR = Path(__file__).resolve().parent
SPOTIFY_CACHE_PATH = str(BASE_DIR / ".spotipy_cache")
SPOTIFY_SCOPES = "user-read-playback-state user-modify-playback-state user-read-currently-playing"

# Windows Virtual-Key codes for media control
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


class MediaController:
    """Unified Spotify & YouTube playback controller with graceful zero-key fallbacks."""

    def __init__(self) -> None:
        self._spotify_client: Any = None
        self._spotify_mode: str = "fallback"
        self._init_spotify()

    # ------------------------------------------------------------------
    # Spotify
    # ------------------------------------------------------------------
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
                os.startfile(uri)  # type: ignore[attr-defined]
            else:
                webbrowser.open(uri)
            return True
        except Exception as exc:
            event_bus.log("ERROR", "media_controller", f"Failed opening Spotify URI '{uri}'", exc)
            return False

    def spotify_control(self, action: str, query: str = "", volume_percent: Optional[int] = None) -> Dict[str, Any]:
        """Controls Spotify: play, search, pause, resume, next, previous, volume, status."""
        act = action.lower().strip()

        # Re-check if cached token became available
        if self._spotify_client is None and self._spotify_mode == "api_needs_auth":
            self._init_spotify()

        # --- Try Spotify Web API path first ---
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
                            "mode": "api",
                            "track": name,
                            "artists": artists,
                            "uri": uri,
                            "message": f"Playing {name} by {artists} on Spotify.",
                        }
                    # No active Connect device -> open direct track URI in desktop app
                    self._launch_spotify_uri(uri)
                    return {
                        "ok": True,
                        "mode": "api_uri_launch",
                        "track": name,
                        "artists": artists,
                        "uri": uri,
                        "message": f"Opened {name} by {artists} in Spotify desktop (no active Connect device found).",
                    }
            except Exception as exc:
                event_bus.log(
                    "WARNING",
                    "media_controller",
                    f"Spotify Web API action '{act}' failed; falling back to URI/media keys",
                    exc,
                )

        # --- Automatic Fallback: spotify: URI / Windows Media Keys ---
        if act in ("pause", "resume") or (act == "play" and not query.strip()):
            ok = _tap_vk(VK_MEDIA_PLAY_PAUSE)
            return {
                "ok": ok,
                "mode": "fallback_media_key",
                "message": "Sent play/pause media key (Spotify Web API not authenticated)." if ok else "Failed to send media key.",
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
            encoded = urllib.parse.quote(query.strip())
            uri = f"spotify:search:{encoded}"
            ok = self._launch_spotify_uri(uri)
            return {
                "ok": ok,
                "mode": "fallback_uri",
                "uri": uri,
                "message": (
                    f"Opened Spotify search for '{query.strip()}' (authenticate Spotify Web API in .env for direct autoplay)."
                    if ok
                    else f"Could not launch Spotify URI for '{query.strip()}'."
                ),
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

    # ------------------------------------------------------------------
    # YouTube
    # ------------------------------------------------------------------
    def _youtube_search_api(self, query: str, max_results: int = 3) -> List[Dict[str, Any]]:
        api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
        if not api_key:
            return []
        params = urllib.parse.urlencode(
            {
                "part": "snippet",
                "type": "video",
                "q": query,
                "maxResults": max_results,
                "key": api_key,
            }
        )
        url = f"https://www.googleapis.com/youtube/v3/search?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "NOVA-Assistant/2.0"})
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
                        "url": f"https://www.youtube.com/watch?v={vid}",
                        "source": "youtube_api",
                    }
                )
        return results

    def _youtube_search_ytdlp(self, query: str, max_results: int = 3) -> List[Dict[str, Any]]:
        if yt_dlp is None:
            return []
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": True,
            "default_search": f"ytsearch{max_results}",
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{max_results}:{query}", download=False)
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
                        "url": url,
                        "source": "yt_dlp",
                    }
                )
        return results

    def _youtube_search_scrape(self, query: str, max_results: int = 3) -> List[Dict[str, Any]]:
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}"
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
                "source": "scrape_fallback",
            }
            for i, vid in enumerate(ids)
        ]

    def search_youtube(self, query: str, max_results: int = 3) -> List[Dict[str, Any]]:
        """Searches YouTube via Data API -> yt-dlp -> HTML scrape fallback."""
        q = query.strip()
        if not q:
            return []

        for label, fn in (
            ("youtube_api", self._youtube_search_api),
            ("yt_dlp", self._youtube_search_ytdlp),
            ("scrape", self._youtube_search_scrape),
        ):
            try:
                res = fn(q, max_results=max_results)
                if res:
                    return res
            except Exception as exc:
                event_bus.log("WARNING", "media_controller", f"YouTube search via {label} failed", exc)
        return []

    def play_youtube(self, query: str, open_video: bool = True, use_mpv: bool = False) -> Dict[str, Any]:
        """Searches YouTube and optionally plays/opens the top matching video."""
        results = self.search_youtube(query, max_results=3)
        if not results:
            fallback_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query.strip())}"
            if open_video:
                webbrowser.open(fallback_url)
            return {
                "ok": False,
                "url": fallback_url,
                "message": f"Couldn't resolve a direct YouTube video for '{query}'; opened search results page instead.",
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

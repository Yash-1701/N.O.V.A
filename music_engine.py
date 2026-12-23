from __future__ import annotations

import math
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any, Deque, Dict, List, Optional, Tuple

from nova_events import event_bus

try:
    import yt_dlp
except Exception:
    yt_dlp = None

try:
    import pyaudiowpatch
except Exception:
    pyaudiowpatch = None

try:
    import imageio_ffmpeg
except Exception:
    imageio_ffmpeg = None

try:
    import numpy as _np
except Exception:
    _np = None

_SKIP_TITLE_TOKENS = (
    "jukebox",
    "non stop",
    "nonstop",
    "1 hour",
    "2 hour",
    "mashup mix",
    "full album",
    "playlist",
    "best of",
    "all songs",
    "slowed + reverb",
    "slowed and reverb",
    "interview",
    "podcast",
    "reaction",
)

def _find_ffmpeg_exe() -> Optional[str]:
    if imageio_ffmpeg is not None:
        try:
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and os.path.isfile(exe):
                return exe
        except Exception:
            pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    return None

def _rms_norm_s16le(buf: bytes) -> float:
    if not buf or len(buf) < 2:
        return 0.0
    usable = len(buf) - (len(buf) % 2)
    raw = buf[:usable]
    if _np is not None:
        samples = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32)
        if samples.size == 0:
            return 0.0
        rms = float(_np.sqrt(_np.mean(samples * samples)))
        return min(1.0, (rms / 32768.0) * 3.6)
    count = usable // 2
    if count <= 0:
        return 0.0
    total = 0.0
    for (val,) in struct.iter_unpack("<h", raw):
        total += float(val * val)
    return min(1.0, (math.sqrt(total / count) / 32768.0) * 3.6)

def _scale_pcm_s16le(buf: bytes, gain: float) -> bytes:
    if gain >= 0.995 or not buf or len(buf) < 2:
        return buf
    if gain <= 0.005:
        return bytes(len(buf))
    usable = len(buf) - (len(buf) % 2)
    raw = buf[:usable]
    if _np is not None:
        arr = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32)
        scaled = _np.clip(arr * gain, -32768.0, 32767.0).astype(_np.int16)
        return scaled.tobytes()
    out = bytearray(usable)
    idx = 0
    for (val,) in struct.iter_unpack("<h", raw):
        nv = max(-32768, min(32767, int(val * gain)))
        struct.pack_into("<h", out, idx, nv)
        idx += 2
    return bytes(out)

@dataclass
class Track:
    title: str
    artist: str
    url: str
    stream_url: str = ""
    duration_s: Optional[int] = None
    source: str = "youtube_audio"

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d.pop("stream_url", None)
        return d

_FILLER_MUSIC_RE = re.compile(
    r"\b(?:official\s+(?:music\s+)?video|official\s+audio|lyrical\s+video|lyrics|full\s+song|video\s+song|audio\s+song|ke\s+gaane|ke\s+gane|ka\s+gaana|ka\s+gana|ki\s+playlist|ke\s+songs?|ki\s+songs?|songs?|song|tracks?|track|gaane|gane|gaana|gana|geet|playlist|audio|music)\b",
    re.IGNORECASE,
)
_ARTIST_HINT_RE = re.compile(
    r"\b(?:ke\s+gaane|ke\s+gane|ke\s+songs?|ki\s+songs?|ki\s+playlist|songs|gaane|gane|geet|playlist)\b",
    re.IGNORECASE,
)
_KNOWN_ARTIST_NAMES = {
    "karan aujla", "arijit singh", "diljit dosanjh", "sidhu moose wala", "ap dhillon",
    "shubh", "honey singh", "yo yo honey singh", "badshah", "raftaar", "krsna",
    "divine", "eminem", "the weeknd", "weeknd", "drake", "taylor swift", "ed sheeran",
    "imagine dragons", "billie eilish", "coldplay", "linkin park", "atif aslam",
    "shreya ghoshal", "sonu nigam", "kk", "pritam", "a r rahman", "ar rahman",
    "anirudh", "talwiinder", "king", "mc stan", "seedhe maut", "alan walker",
}

def _clean_music_query(query: str) -> str:
    raw = re.sub(r"\s+", " ", (query or "").strip())
    if not raw:
        return ""
    cleaned = re.sub(r"^(?:(?:please|pls|nova|hey\s+nova)\s+)*(?:play|stream|put\s+on)\s+", "", raw, flags=re.IGNORECASE)
    cleaned = _FILLER_MUSIC_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-!?")
    return cleaned or raw

def _classify_music_query(raw_query: str, explicit_kind: str = "auto") -> Tuple[str, str]:
    cleaned = _clean_music_query(raw_query)
    ek = (explicit_kind or "auto").lower().strip()
    if ek in ("artist", "artist_playlist", "playlist"):
        return "artist", cleaned
    if ek in ("track", "song"):
        return "track", cleaned
    low_raw = (raw_query or "").lower()
    low_clean = cleaned.lower()
    if re.search(r"\bby\b", low_raw):
        return "track", cleaned
    if _ARTIST_HINT_RE.search(low_raw) or low_clean in _KNOWN_ARTIST_NAMES:
        return "artist", cleaned
    return "track", cleaned

class MusicEngine:

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pa_lock: threading.RLock = threading.RLock()
        self._queue: Deque[Track] = deque()
        self._current_track: Optional[Track] = None
        self._state: str = "IDLE"
        self._playing = threading.Event()
        self._paused = threading.Event()
        self._skip_event = threading.Event()
        self._stop_event = threading.Event()
        self._shutdown_event = threading.Event()
        self._volume: float = 0.85
        self._play_id: int = 0
        self._generation: int = 0
        self._ffmpeg_proc: Optional[subprocess.Popen] = None
        self._worker: Optional[threading.Thread] = None
        self._last_error: str = ""

    def bind_pa_lock(self, pa_lock: threading.RLock) -> None:
        self._pa_lock = pa_lock

    def _emit_zero_level(self) -> None:
        try:
            event_bus.emit_audio_level("music", 0.0)
        except Exception:
            pass

    def _check_backends(self) -> Optional[str]:
        if yt_dlp is None:
            return "yt-dlp package is missing (install yt-dlp)."
        if pyaudiowpatch is None:
            return "PyAudioWPatch package is missing (install PyAudioWPatch)."
        if _find_ffmpeg_exe() is None:
            return "ffmpeg binary is unavailable (install imageio-ffmpeg or add ffmpeg to PATH)."
        return None

    def _search_tracks(self, query: str, max_results: int = 8, artist_mode: bool = False) -> List[Track]:
        if yt_dlp is None:
            raise RuntimeError("yt-dlp package is not installed.")
        clean_q = query.strip()
        if not clean_q:
            return []
        fetch_n = max(max_results, 15) if artist_mode else max(max_results, 10)
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "format": "bestaudio/best",
            "extract_flat": "in_playlist",
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"scsearch{fetch_n}:{clean_q}", download=False)
        entries = (info or {}).get("entries") or []
        full_tracks: List[Track] = []
        preview_tracks: List[Track] = []
        seen_titles: set = set()
        for e in entries:
            if not e:
                continue
            title = str(e.get("title") or "").strip()
            page_url = str(e.get("webpage_url") or e.get("url") or "").strip()
            stream_url = str(e.get("url") or "").strip() if e.get("formats") or (str(e.get("protocol") or "").startswith(("http", "m3u8"))) else ""
            if not title or not page_url:
                continue
            low_t = title.lower()
            if artist_mode and any(tok in low_t for tok in _SKIP_TITLE_TOKENS):
                continue
            dur = e.get("duration")
            try:
                dur_int = int(dur) if dur is not None else None
            except Exception:
                dur_int = None
            if artist_mode and dur_int is not None and dur_int > 600:
                continue
            norm_key = re.sub(r"[^a-z0-9]+", "", low_t)[:32]
            if norm_key in seen_titles:
                continue
            seen_titles.add(norm_key)
            artist = str(e.get("uploader") or e.get("artist") or (clean_q if artist_mode else "")).strip()
            tr = Track(
                title=title,
                artist=artist,
                url=page_url,
                stream_url=stream_url if stream_url.startswith("http") else "",
                duration_s=dur_int,
                source="inbuilt_soundcloud",
            )
            if dur_int is not None and dur_int < 60:
                preview_tracks.append(tr)
            else:
                full_tracks.append(tr)
        combined = full_tracks if full_tracks else preview_tracks
        return combined[:max_results]

    def _resolve_stream_url(self, page_url: str) -> str:
        if yt_dlp is None:
            raise RuntimeError("yt-dlp package is not installed.")
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "format": "bestaudio/best",
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(page_url, download=False)
        stream_url = str((info or {}).get("url") or "").strip()
        if not stream_url:
            raise RuntimeError(f"No direct audio stream URL returned for {page_url}")
        return stream_url

    def _terminate_ffmpeg(self) -> None:
        with self._lock:
            proc = self._ffmpeg_proc
            self._ffmpeg_proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.5)
                    except Exception:
                        proc.kill()
            except Exception:
                pass

    def _start_queue(self, tracks: List[Track], label: str, expected_play_id: int) -> Dict[str, Any]:
        with self._lock:
            if expected_play_id != self._play_id or self._shutdown_event.is_set():
                return {"ok": False, "cancelled": True, "message": f"Playback request for '{label}' was superseded."}
        if not tracks:
            with self._lock:
                if expected_play_id == self._play_id:
                    self._state = "IDLE"
            msg = f"No playable audio tracks found for '{label}'."
            event_bus.log("WARNING", "music_engine", msg)
            return {"ok": False, "error": msg, "message": msg}

        with self._lock:
            if expected_play_id != self._play_id or self._shutdown_event.is_set():
                return {"ok": False, "cancelled": True, "message": f"Playback request for '{label}' was superseded."}
            self._queue.clear()
            for tr in tracks:
                self._queue.append(tr)
            first = self._queue[0]
            self._generation = expected_play_id
            self._state = "PLAYING"
            self._stop_event.clear()
            self._skip_event.clear()
            self._paused.clear()
            self._worker = threading.Thread(
                target=self._worker_loop,
                args=(expected_play_id,),
                daemon=True,
                name="NOVA_MusicEngine",
            )
            self._worker.start()

        q_count = len(tracks)
        msg = (
            f"Playing '{first.title}' inside N.O.V.A. ({q_count} track(s) queued)."
            if q_count > 1
            else f"Playing '{first.title}' inside N.O.V.A."
        )
        event_bus.log("INFO", "music_engine", f"{msg} [source=inbuilt_audio, play_id={expected_play_id}]")
        return {
            "ok": True,
            "mode": "inbuilt_audio",
            "state": "PLAYING",
            "play_id": expected_play_id,
            "track": first.to_dict(),
            "queue_length": q_count,
            "queue": [t.to_dict() for t in tracks[:5]],
            "message": msg,
        }

    def _begin_new_play(self) -> int:
        with self._lock:
            self._play_id += 1
            new_id = self._play_id
            self._generation = new_id
            self._queue.clear()
            self._current_track = None
            self._state = "STOPPED"
        self._stop_event.set()
        self._paused.clear()
        self._skip_event.clear()
        self._terminate_ffmpeg()
        self._playing.clear()
        self._emit_zero_level()
        return new_id

    def play(self, query: str, kind: str = "auto") -> Dict[str, Any]:
        mode, cleaned = _classify_music_query(query, explicit_kind=kind)
        if not cleaned:
            return {"ok": False, "error": "Empty music query.", "message": "Please tell me which song or artist to play, Boss."}
        if mode == "artist":
            return self.play_artist(cleaned)
        return self.play_track(cleaned, queue_related=True)

    def play_artist(self, name: str, limit: int = 8) -> Dict[str, Any]:
        clean_name = _clean_music_query(name)
        play_id = self._begin_new_play()
        err = self._check_backends()
        if err:
            event_bus.log("ERROR", "music_engine", f"Cannot play artist '{clean_name}': {err}")
            return {"ok": False, "error": err, "message": f"In-built music playback unavailable: {err}"}
        try:
            tracks = self._search_tracks(clean_name, max_results=limit, artist_mode=True)
            if not tracks:
                tracks = self._search_tracks(clean_name, max_results=limit, artist_mode=False)
            return self._start_queue(tracks, clean_name, expected_play_id=play_id)
        except Exception as exc:
            if play_id != self._play_id:
                return {"ok": False, "cancelled": True, "message": f"Playback request for '{clean_name}' was superseded."}
            err_msg = f"{type(exc).__name__}: {exc}"
            self._last_error = err_msg
            with self._lock:
                if play_id == self._play_id:
                    self._state = "IDLE"
            event_bus.log("ERROR", "music_engine", f"play_artist('{clean_name}') failed: {err_msg}\n{traceback.format_exc().strip()}")
            return {"ok": False, "error": err_msg, "message": f"Could not load songs for '{clean_name}' ({err_msg})."}

    def play_track(self, query: str, queue_related: bool = True) -> Dict[str, Any]:
        clean_q = _clean_music_query(query)
        play_id = self._begin_new_play()
        err = self._check_backends()
        if err:
            event_bus.log("ERROR", "music_engine", f"Cannot play track '{clean_q}': {err}")
            return {"ok": False, "error": err, "message": f"In-built music playback unavailable: {err}"}
        try:
            limit = 5 if queue_related else 1
            tracks = self._search_tracks(clean_q, max_results=limit, artist_mode=False)
            return self._start_queue(tracks, clean_q, expected_play_id=play_id)
        except Exception as exc:
            if play_id != self._play_id:
                return {"ok": False, "cancelled": True, "message": f"Playback request for '{clean_q}' was superseded."}
            err_msg = f"{type(exc).__name__}: {exc}"
            self._last_error = err_msg
            with self._lock:
                if play_id == self._play_id:
                    self._state = "IDLE"
            event_bus.log("ERROR", "music_engine", f"play_track('{clean_q}') failed: {err_msg}\n{traceback.format_exc().strip()}")
            return {"ok": False, "error": err_msg, "message": f"Could not play '{clean_q}' ({err_msg})."}

    def pause(self) -> Dict[str, Any]:
        with self._lock:
            if not self._playing.is_set():
                return {"ok": False, "state": self._state, "message": "No in-built music is playing right now, Boss."}
            if self._paused.is_set():
                return {"ok": True, "paused": True, "state": "PAUSED", "message": "Music is already paused."}
            self._paused.set()
            self._state = "PAUSED"
            cur = self._current_track.title if self._current_track else "music"
        self._emit_zero_level()
        event_bus.log("INFO", "music_engine", f"Paused '{cur}'.")
        return {"ok": True, "paused": True, "state": "PAUSED", "message": f"Paused '{cur}'."}

    def resume(self) -> Dict[str, Any]:
        with self._lock:
            if not self._playing.is_set():
                return {"ok": False, "state": self._state, "message": "No paused music track to resume, Boss."}
            self._paused.clear()
            self._state = "PLAYING"
            cur = self._current_track.title if self._current_track else "music"
        event_bus.log("INFO", "music_engine", f"Resumed '{cur}'.")
        return {"ok": True, "paused": False, "state": "PLAYING", "message": f"Resumed '{cur}'."}

    def skip(self) -> Dict[str, Any]:
        with self._lock:
            has_more = len(self._queue) > 0
            cur = self._current_track.title if self._current_track else ""
            next_title = self._queue[0].title if has_more else ""
            if not self._playing.is_set() and not has_more:
                return {"ok": False, "state": self._state, "message": "Queue is empty—nothing to skip, Boss."}
            self._paused.clear()
            self._skip_event.set()
            self._state = "PLAYING" if has_more else "STOPPED"
        self._terminate_ffmpeg()
        self._emit_zero_level()
        if next_title:
            return {"ok": True, "skipped": cur, "next": next_title, "state": "PLAYING", "message": f"Skipping to '{next_title}'."}
        return {"ok": True, "skipped": cur, "next": "", "state": "STOPPED", "message": "Skipped track; queue is now empty."}

    def _stop_current_internal(self, clear_queue: bool = True) -> None:
        with self._lock:
            self._play_id += 1
            self._generation = self._play_id
            if clear_queue:
                self._queue.clear()
            self._state = "STOPPED"
        self._stop_event.set()
        self._paused.clear()
        self._skip_event.clear()
        self._terminate_ffmpeg()
        self._playing.clear()
        self._emit_zero_level()

    def stop(self, clear_queue: bool = True) -> Dict[str, Any]:
        with self._lock:
            was_playing = self._playing.is_set() or bool(self._current_track) or self._state in ("PLAYING", "PAUSED")
        self._stop_current_internal(clear_queue=clear_queue)
        with self._lock:
            self._current_track = None
        self._emit_zero_level()
        if not was_playing:
            return {"ok": True, "state": "STOPPED", "message": "Music stopped, Boss."}
        event_bus.log("INFO", "music_engine", "Music playback stopped.")
        return {"ok": True, "state": "STOPPED", "message": "Stopped music playback, Boss."}

    def set_volume(self, level: int) -> Dict[str, Any]:
        lvl = max(0, min(100, int(level)))
        with self._lock:
            self._volume = lvl / 100.0
        return {"ok": True, "volume": lvl, "message": f"In-built music volume set to {lvl}%."}

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "play_id": self._play_id,
                "playing": self._playing.is_set(),
                "paused": self._paused.is_set(),
                "volume": int(round(self._volume * 100)),
                "current_track": self._current_track.to_dict() if self._current_track else None,
                "queue_length": len(self._queue),
                "queue_preview": [t.title for t in list(self._queue)[:5]],
                "last_error": self._last_error,
            }

    def is_active(self) -> bool:
        return self._playing.is_set()

    def _play_single_track(self, gen: int, track: Track) -> None:
        ffmpeg_exe = _find_ffmpeg_exe()
        if not ffmpeg_exe:
            raise RuntimeError("ffmpeg binary missing.")
        if pyaudiowpatch is None:
            raise RuntimeError("PyAudioWPatch missing.")

        stream_url = track.stream_url or self._resolve_stream_url(track.url)
        if self._shutdown_event.is_set() or self._stop_event.is_set() or gen != self._generation:
            return

        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        cmd = [
            ffmpeg_exe,
            "-loglevel", "error",
            "-i", stream_url,
            "-vn",
            "-f", "s16le",
            "-ac", "2",
            "-ar", "44100",
            "pipe:1",
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
        with self._lock:
            self._ffmpeg_proc = proc

        pa = None
        out_stream = None
        try:
            with self._pa_lock:
                pa = pyaudiowpatch.PyAudio()
                out_stream = pa.open(
                    format=pyaudiowpatch.paInt16,
                    channels=2,
                    rate=44100,
                    output=True,
                    frames_per_buffer=2048,
                )

            last_emit = 0.0
            assert proc.stdout is not None
            while not self._shutdown_event.is_set() and not self._stop_event.is_set() and not self._skip_event.is_set() and gen == self._generation:
                if self._paused.is_set():
                    time.sleep(0.08)
                    continue
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                with self._lock:
                    gain = self._volume
                scaled = _scale_pcm_s16le(chunk, gain)
                now = time.monotonic()
                if now - last_emit >= 0.055:
                    last_emit = now
                    event_bus.emit_audio_level("music", _rms_norm_s16le(scaled))
                out_stream.write(scaled)

            if proc.returncode not in (0, None) and not self._stop_event.is_set() and not self._skip_event.is_set():
                stderr_txt = ""
                try:
                    if proc.stderr is not None:
                        stderr_txt = proc.stderr.read().decode("utf-8", errors="ignore").strip()
                except Exception:
                    pass
                if stderr_txt:
                    raise RuntimeError(f"ffmpeg exited {proc.returncode}: {stderr_txt[:240]}")
        finally:
            self._terminate_ffmpeg()
            if out_stream is not None:
                try:
                    out_stream.stop_stream()
                    out_stream.close()
                except Exception:
                    pass
            if pa is not None:
                try:
                    with self._pa_lock:
                        pa.terminate()
                except Exception:
                    pass
            self._emit_zero_level()

    def _worker_loop(self, gen: int) -> None:
        self._playing.set()
        try:
            while not self._shutdown_event.is_set() and not self._stop_event.is_set() and gen == self._generation:
                with self._lock:
                    if not self._queue:
                        break
                    track = self._queue.popleft()
                    self._current_track = track
                self._skip_event.clear()
                event_bus.log("INFO", "music_engine", f"Now playing: '{track.title}' ({len(self._queue)} left in queue).")
                try:
                    self._play_single_track(gen, track)
                except Exception as exc:
                    err_msg = f"{type(exc).__name__}: {exc}"
                    self._last_error = err_msg
                    event_bus.log("ERROR", "music_engine", f"Playback failed for '{track.title}': {err_msg}\n{traceback.format_exc().strip()}")
                    if self._stop_event.is_set() or gen != self._generation:
                        break
                    continue
        finally:
            with self._lock:
                if gen == self._generation:
                    self._current_track = None
                    self._playing.clear()
                    self._paused.clear()
                    if self._state != "STOPPED":
                        self._state = "IDLE"
            self._emit_zero_level()

    def shutdown(self) -> None:
        self._shutdown_event.set()
        self._stop_current_internal(clear_queue=True)
        with self._lock:
            self._current_track = None
        event_bus.log("INFO", "music_engine", "Music engine shut down cleanly.")

music_engine = MusicEngine()

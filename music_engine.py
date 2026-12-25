from __future__ import annotations

import difflib
import json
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
import urllib.parse
import urllib.request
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
    "full album",
    "playlist",
    "best of",
    "all songs",
    "interview",
    "podcast",
    "reaction",
)

_STYLE_MODIFIERS = (
    "remix",
    "lofi",
    "lo-fi",
    "slowed",
    "reverb",
    "acoustic",
    "live",
    "spanish",
    "hindi",
    "punjabi",
    "english",
    "korean",
    "movie",
    "ost",
    "soundtrack",
    "unplugged",
    "cover",
    "instrumental",
    "karaoke",
    "dj",
    "mashup",
    "bass boosted",
    "rock",
    "reprise",
    "extended",
    "version",
    "female",
    "male",
)

_WRAPPER_LEADING_RE = re.compile(
    r"^(?:(?:please|pls|bhai|yaar|nova|hey\s+nova|ok\s+nova|hi\s+nova)\s+)*(?:play|stream|put\s+on|listen\s+to|baja|bajao|chala|chalao|laga|lagao)\s+",
    re.IGNORECASE,
)

_WRAPPER_PHRASE_RE = re.compile(
    r"\b(?:ka\s+gaana|ka\s+gana|ke\s+gaane|ke\s+gane|ki\s+playlist|ke\s+songs?|ki\s+songs?|songs?|song|gaane|gane|gaana|gana|geet|bajao|baja|chalao|chala|lagao|laga)\b",
    re.IGNORECASE,
)

_WRAPPER_TRAILING_RE = re.compile(
    r"\s+(?:please|pls|now|yaar|bhai|karo|kar|de|do)$",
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
    "bad bunny", "luis fonsi", "shakira", "enrique iglesias", "j balvin",
    "jubin nautiyal", "shilpa rao", "vishal mishra", "sunidhi chauhan",
}

def _find_ffmpeg_exe() -> Optional[str]:
    if imageio_ffmpeg is not None:
        try:
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and os.path.isfile(exe):
                return exe
        except Exception:
            pass
    return shutil.which("ffmpeg")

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

def _tokenize(text: str) -> List[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if t and t not in ("from", "of", "the", "a", "an", "and", "in", "by", "feat", "ft")]

def _phonetic_key(word: str) -> str:
    w = re.sub(r"[^a-z]", "", (word or "").lower())
    if not w:
        return ""
    w = re.sub(r"(.)\1+", r"\1", w)
    head = w[0]
    tail = re.sub(r"[aeiouhwy]", "", w[1:])
    tail = re.sub(r"[bp]", "b", tail)
    tail = re.sub(r"[ckq]", "k", tail)
    tail = re.sub(r"[dt]", "d", tail)
    tail = re.sub(r"[fv]", "f", tail)
    tail = re.sub(r"[gj]", "j", tail)
    tail = re.sub(r"[sz]", "s", tail)
    tail = re.sub(r"(.)\1+", r"\1", tail)
    return (head + tail)[:6]

def _word_similarity(a: str, b: str) -> float:
    al, bl = a.lower(), b.lower()
    if al == bl:
        return 1.0
    seq = difflib.SequenceMatcher(None, al, bl).ratio()
    pa, pb = _phonetic_key(al), _phonetic_key(bl)
    phon = difflib.SequenceMatcher(None, pa, pb).ratio() if pa and pb else 0.0
    if al in bl or bl in al:
        return max(seq, 0.78)
    return max(seq, phon * 0.92)

def _extract_style_modifiers(text: str) -> List[str]:
    low = f" {(text or '').lower()} "
    found: List[str] = []
    for mod in _STYLE_MODIFIERS:
        if re.search(rf"\b{re.escape(mod)}\b", low):
            found.append(mod)
    return found

def _strip_style_modifiers(text: str) -> str:
    out = text or ""
    for mod in sorted(_STYLE_MODIFIERS, key=len, reverse=True):
        out = re.sub(rf"\b{re.escape(mod)}\b", " ", out, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", out).strip(" ,.-!?")

def _score_title_match(query: str, title: str, artist: str = "", modifiers: Optional[List[str]] = None) -> float:
    q_tokens = _tokenize(query)
    if not q_tokens:
        return 0.0
    cand_text = f"{title} {artist}".lower()
    c_tokens = _tokenize(cand_text)
    if not c_tokens:
        return 0.0
    token_scores: List[float] = []
    for qt in q_tokens:
        best = max(_word_similarity(qt, ct) for ct in c_tokens)
        token_scores.append(best)
    avg_score = sum(token_scores) / len(token_scores)
    exact_hits = sum(1 for qt in q_tokens if qt in c_tokens)
    coverage = exact_hits / len(q_tokens)
    score = avg_score * 0.65 + coverage * 0.35
    if modifiers:
        mod_hits = sum(1 for m in modifiers if m.replace("-", "") in re.sub(r"[^a-z0-9]", "", cand_text))
        if mod_hits > 0:
            score += min(0.18, 0.09 * mod_hits)
        else:
            score -= 0.08
    return max(0.0, min(1.0, score))

def _clean_music_query(query: str) -> str:
    raw = re.sub(r"\s+", " ", (query or "").strip())
    if not raw:
        return ""
    cleaned = _WRAPPER_LEADING_RE.sub("", raw)
    cleaned = _WRAPPER_PHRASE_RE.sub(" ", cleaned)
    cleaned = _WRAPPER_TRAILING_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-!?")
    return cleaned or raw

def _split_movie_song(cleaned_query: str) -> Tuple[str, str]:
    m = re.match(r"^(?P<song>.+?)\s+(?:from|of)\s+(?P<movie>.+?)$", (cleaned_query or "").strip(), flags=re.IGNORECASE)
    if not m:
        return "", ""
    song = re.sub(r"\s+", " ", m.group("song").strip(" ,.-"))
    movie = re.sub(r"\s+", " ", m.group("movie").strip(" ,.-"))
    if not song or not movie:
        return "", ""
    return song, movie

def _clean_album_movie_name(album: str) -> str:
    cleaned = re.sub(r"\s*[\(\[]\s*(?:original\s+motion\s+picture\s+soundtrack|extended\s+album|deluxe|single|ep).*?[\)\]]", "", album or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*-\s*(?:single|ep)$", "", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip(" ,.-")

def _clean_catalog_track_name(name: str) -> str:
    cleaned = re.sub(r"\s*\(\s*from\s+[\"'].*?[\"']\s*\)", "", name or "", flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip(" ,.-")

def _classify_music_query(raw_query: str, explicit_kind: str = "auto") -> Tuple[str, str, str]:
    cleaned = _clean_music_query(raw_query)
    ek = (explicit_kind or "auto").lower().strip()
    if ek in ("artist", "artist_playlist", "playlist"):
        return "artist", cleaned, ""
    if ek == "movie_song":
        song, movie = _split_movie_song(cleaned)
        return ("movie_song", song or cleaned, movie)
    if ek in ("track", "song"):
        return "track", cleaned, ""
    song, movie = _split_movie_song(cleaned)
    if song and movie:
        return "movie_song", song, movie
    low_raw = (raw_query or "").lower()
    low_clean = cleaned.lower()
    if re.search(r"\bby\b", low_raw):
        return "track", cleaned, ""
    base_no_mod = _strip_style_modifiers(low_clean)
    if _ARTIST_HINT_RE.search(low_raw) or low_clean in _KNOWN_ARTIST_NAMES or base_no_mod in _KNOWN_ARTIST_NAMES:
        return "artist", cleaned, ""
    return "track", cleaned, ""

@dataclass
class Track:
    title: str
    artist: str
    url: str
    stream_url: str = ""
    duration_s: Optional[int] = None
    source: str = "inbuilt_soundcloud"
    score: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d.pop("stream_url", None)
        return d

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

    def _lookup_catalog_candidates(self, term: str, entity: str = "song") -> List[Dict[str, str]]:
        clean_term = re.sub(r"\s+", " ", (term or "").strip())
        if not clean_term:
            return []
        for country in ("IN", "US"):
            url = (
                "https://itunes.apple.com/search?term="
                + urllib.parse.quote_plus(clean_term)
                + f"&entity={entity}&limit=6&country={country}"
            )
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "NovaAssistant/2.0"})
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                results = data.get("results") or []
                if results:
                    out: List[Dict[str, str]] = []
                    for item in results:
                        out.append(
                            {
                                "track": _clean_catalog_track_name(str(item.get("trackName") or "")),
                                "artist": str(item.get("artistName") or "").strip(),
                                "album": _clean_album_movie_name(str(item.get("collectionName") or "")),
                            }
                        )
                    return out
            except Exception as exc:
                event_bus.log("INFO", "music_engine", f"Catalog lookup ({country}) note for '{clean_term}': {exc}")
        return []

    def _resolve_catalog_correction(
        self,
        raw_query: str,
        *,
        song_hint: str = "",
        movie_hint: str = "",
        modifiers: Optional[List[str]] = None,
    ) -> Optional[Dict[str, str]]:
        base_song = _strip_style_modifiers(song_hint) if song_hint else ""
        base_movie = _strip_style_modifiers(movie_hint) if movie_hint else ""
        lookup_term = f"{base_song} {base_movie}".strip() if (base_song or base_movie) else _strip_style_modifiers(raw_query)
        if not lookup_term:
            return None
        candidates = self._lookup_catalog_candidates(lookup_term, entity="song")
        if not candidates and base_song:
            candidates = self._lookup_catalog_candidates(base_song, entity="song")
        if not candidates:
            return None

        best_cand: Optional[Dict[str, str]] = None
        best_score = -1.0
        for cand in candidates:
            t_name = cand["track"]
            a_name = cand["artist"]
            al_name = cand["album"]
            if not t_name:
                continue
            if base_song:
                s_score = _score_title_match(base_song, t_name)
                m_score = _score_title_match(base_movie, f"{al_name} {a_name} {t_name}") if base_movie else 0.5
                combo = s_score * 0.65 + m_score * 0.35
            else:
                combo = _score_title_match(lookup_term, f"{t_name} {a_name} {al_name}")
            if combo > best_score:
                best_score = combo
                best_cand = cand

        if not best_cand or best_score < 0.48:
            return None

        mod_tail = " ".join(m for m in (modifiers or []) if m != "movie")
        t_clean = best_cand["track"]
        al_clean = best_cand["album"]
        art_clean = best_cand["artist"]

        if base_song and al_clean and _word_similarity(al_clean, t_clean) < 0.9:
            rebuilt = f"{t_clean} {al_clean} {mod_tail}".strip()
            display_label = f"{t_clean} from {al_clean}" + (f" ({mod_tail})" if mod_tail else "")
        elif base_song and art_clean:
            rebuilt = f"{t_clean} {art_clean.split('&')[0].strip()} {mod_tail}".strip()
            display_label = f"{t_clean} by {art_clean}" + (f" ({mod_tail})" if mod_tail else "")
        else:
            rebuilt = f"{t_clean} {al_clean or art_clean.split('&')[0].strip()} {mod_tail}".strip()
            display_label = f"{t_clean}" + (f" from {al_clean}" if al_clean else "") + (f" ({mod_tail})" if mod_tail else "")

        orig_norm = re.sub(r"[^a-z0-9]+", "", lookup_term.lower())
        new_norm = re.sub(r"[^a-z0-9]+", "", rebuilt.lower())
        corrected = orig_norm != new_norm and (
            not base_movie or _score_title_match(base_movie, al_clean) < 0.95
        )
        return {
            "search_query": re.sub(r"\s+", " ", rebuilt).strip(),
            "display_label": re.sub(r"\s+", " ", display_label).strip(),
            "track": t_clean,
            "artist": art_clean,
            "album": al_clean,
            "score": str(round(best_score, 3)),
            "corrected": "1" if corrected else "0",
        }

    def _search_tracks(
        self,
        query: str,
        max_results: int = 8,
        artist_mode: bool = False,
        score_query: str = "",
        modifiers: Optional[List[str]] = None,
    ) -> List[Track]:
        if yt_dlp is None:
            raise RuntimeError("yt-dlp package is not installed.")
        clean_q = query.strip()
        if not clean_q:
            return []
        fetch_n = max(max_results, 15) if artist_mode else max(max_results, 12)
        low_q_all = f"{clean_q} {score_query}".lower()
        active_skips = tuple(tok for tok in _SKIP_TITLE_TOKENS if tok not in low_q_all)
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
        target_q = score_query.strip() or clean_q
        full_tracks: List[Track] = []
        preview_tracks: List[Track] = []
        seen_titles: set = set()
        for e in entries:
            if not e:
                continue
            title = str(e.get("title") or "").strip()
            page_url = str(e.get("webpage_url") or e.get("url") or "").strip()
            stream_url = (
                str(e.get("url") or "").strip()
                if e.get("formats") or (str(e.get("protocol") or "").startswith(("http", "m3u8")))
                else ""
            )
            if not title or not page_url:
                continue
            low_t = title.lower()
            if active_skips and any(tok in low_t for tok in active_skips):
                continue
            dur = e.get("duration")
            try:
                dur_int = int(dur) if dur is not None else None
            except Exception:
                dur_int = None
            if artist_mode and dur_int is not None and dur_int > 600:
                continue
            norm_key = re.sub(r"[^a-z0-9]+", "", low_t)[:36]
            if norm_key in seen_titles:
                continue
            seen_titles.add(norm_key)
            artist = str(e.get("uploader") or e.get("artist") or (clean_q if artist_mode else "")).strip()
            sc = _score_title_match(target_q, title, artist=artist, modifiers=modifiers)
            tr = Track(
                title=title,
                artist=artist,
                url=page_url,
                stream_url=stream_url if stream_url.startswith("http") else "",
                duration_s=dur_int,
                source="inbuilt_soundcloud",
                score=round(sc, 3),
            )
            if dur_int is not None and dur_int < 60:
                preview_tracks.append(tr)
            else:
                full_tracks.append(tr)

        full_tracks.sort(key=lambda t: t.score, reverse=True)
        preview_tracks.sort(key=lambda t: t.score, reverse=True)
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

    def _start_queue(
        self,
        tracks: List[Track],
        label: str,
        expected_play_id: int,
        *,
        matched_query: str = "",
        corrected_from: str = "",
        corrected_to: str = "",
    ) -> Dict[str, Any]:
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
        if corrected_from and corrected_to:
            msg = (
                f"Playing {corrected_to} inside Nova (matched from '{corrected_from}', {q_count} track(s) queued)."
                if q_count > 1
                else f"Playing {corrected_to} inside Nova (matched from '{corrected_from}')."
            )
        else:
            msg = (
                f"Playing '{first.title}' inside Nova ({q_count} track(s) queued)."
                if q_count > 1
                else f"Playing '{first.title}' inside Nova."
            )
        event_bus.log("INFO", "music_engine", f"{msg} [source=inbuilt_audio, play_id={expected_play_id}, matched={matched_query or label}]")
        return {
            "ok": True,
            "mode": "inbuilt_audio",
            "state": "PLAYING",
            "play_id": expected_play_id,
            "matched_query": matched_query or label,
            "corrected_from": corrected_from,
            "corrected_to": corrected_to,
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
        mode, main_q, movie_q = _classify_music_query(query, explicit_kind=kind)
        if not main_q:
            return {"ok": False, "error": "Empty music query.", "message": "Please tell me which song or artist to play, Boss."}
        if mode == "movie_song" and movie_q:
            return self.play_movie_song(main_q, movie_q)
        if mode == "artist":
            return self.play_artist(main_q)
        return self.play_track(main_q, queue_related=True)

    def _search_with_fallback(
        self,
        raw_label: str,
        search_q: str,
        *,
        limit: int = 6,
        artist_mode: bool = False,
        song_hint: str = "",
        movie_hint: str = "",
        modifiers: Optional[List[str]] = None,
    ) -> Tuple[List[Track], str, str, str]:
        tracks = self._search_tracks(
            search_q,
            max_results=limit,
            artist_mode=artist_mode,
            score_query=search_q,
            modifiers=modifiers,
        )
        best_score = tracks[0].score if tracks else 0.0
        strong_threshold = 0.68 if movie_hint else 0.58

        if tracks and best_score >= strong_threshold:
            return tracks, search_q, "", ""

        hint = self._resolve_catalog_correction(
            search_q,
            song_hint=song_hint,
            movie_hint=movie_hint,
            modifiers=modifiers,
        )
        if hint:
            hint_q = hint["search_query"]
            if hint_q.lower() != search_q.lower():
                hint_tracks = self._search_tracks(
                    hint_q,
                    max_results=limit,
                    artist_mode=artist_mode,
                    score_query=hint_q,
                    modifiers=modifiers,
                )
                hint_best = hint_tracks[0].score if hint_tracks else 0.0
                if hint_tracks and (hint_best >= best_score or not tracks or bool(movie_hint)):
                    corrected_from = raw_label if hint["corrected"] == "1" else ""
                    corrected_to = hint["display_label"] if hint["corrected"] == "1" else ""
                    return hint_tracks, hint_q, corrected_from, corrected_to

        if movie_hint and song_hint:
            mod_tail = " ".join(m for m in (modifiers or []) if m != "movie")
            song_only_q = f"{song_hint} {mod_tail}".strip()
            s_tracks = self._search_tracks(
                song_only_q,
                max_results=limit,
                artist_mode=False,
                score_query=song_only_q,
                modifiers=modifiers,
            )
            if s_tracks and (not tracks or s_tracks[0].score > best_score):
                return s_tracks, song_only_q, raw_label, s_tracks[0].title

        return tracks, search_q, "", ""

    def play_movie_song(self, song: str, movie: str, queue_related: bool = True) -> Dict[str, Any]:
        clean_song = _clean_music_query(song)
        clean_movie = _clean_music_query(movie)
        modifiers = _extract_style_modifiers(f"{clean_song} {clean_movie}")
        raw_label = f"{clean_song} from {clean_movie}".strip()
        base_search = f"{clean_song} {clean_movie}".strip()
        play_id = self._begin_new_play()
        err = self._check_backends()
        if err:
            event_bus.log("ERROR", "music_engine", f"Cannot play movie song '{raw_label}': {err}")
            return {"ok": False, "error": err, "message": f"In-built music playback unavailable: {err}"}
        try:
            limit = 6 if queue_related else 1
            tracks, matched_q, corr_from, corr_to = self._search_with_fallback(
                raw_label,
                base_search,
                limit=limit,
                artist_mode=False,
                song_hint=clean_song,
                movie_hint=clean_movie,
                modifiers=modifiers,
            )
            return self._start_queue(
                tracks,
                raw_label,
                expected_play_id=play_id,
                matched_query=matched_q,
                corrected_from=corr_from,
                corrected_to=corr_to,
            )
        except Exception as exc:
            if play_id != self._play_id:
                return {"ok": False, "cancelled": True, "message": f"Playback request for '{raw_label}' was superseded."}
            err_msg = f"{type(exc).__name__}: {exc}"
            self._last_error = err_msg
            with self._lock:
                if play_id == self._play_id:
                    self._state = "IDLE"
            event_bus.log("ERROR", "music_engine", f"play_movie_song('{raw_label}') failed: {err_msg}\n{traceback.format_exc().strip()}")
            return {"ok": False, "error": err_msg, "message": f"Could not play '{raw_label}' ({err_msg})."}

    def play_artist(self, name: str, limit: int = 8) -> Dict[str, Any]:
        clean_name = _clean_music_query(name)
        modifiers = _extract_style_modifiers(clean_name)
        play_id = self._begin_new_play()
        err = self._check_backends()
        if err:
            event_bus.log("ERROR", "music_engine", f"Cannot play artist '{clean_name}': {err}")
            return {"ok": False, "error": err, "message": f"In-built music playback unavailable: {err}"}
        try:
            tracks = self._search_tracks(clean_name, max_results=limit, artist_mode=True, modifiers=modifiers)
            if not tracks:
                tracks = self._search_tracks(clean_name, max_results=limit, artist_mode=False, modifiers=modifiers)
            matched_q = clean_name
            corr_from = ""
            corr_to = ""
            if not tracks or (tracks[0].score < 0.45):
                artists = self._lookup_catalog_candidates(_strip_style_modifiers(clean_name), entity="musicArtist")
                if artists and artists[0].get("artist"):
                    fixed_artist = artists[0]["artist"]
                    mod_tail = " ".join(modifiers)
                    retry_q = f"{fixed_artist} {mod_tail}".strip()
                    retry_tracks = self._search_tracks(retry_q, max_results=limit, artist_mode=True, modifiers=modifiers)
                    if retry_tracks:
                        tracks = retry_tracks
                        matched_q = retry_q
                        if fixed_artist.lower() not in clean_name.lower():
                            corr_from = clean_name
                            corr_to = retry_q
            return self._start_queue(
                tracks,
                clean_name,
                expected_play_id=play_id,
                matched_query=matched_q,
                corrected_from=corr_from,
                corrected_to=corr_to,
            )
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
        song_part, movie_part = _split_movie_song(clean_q)
        if song_part and movie_part:
            return self.play_movie_song(song_part, movie_part, queue_related=queue_related)
        modifiers = _extract_style_modifiers(clean_q)
        play_id = self._begin_new_play()
        err = self._check_backends()
        if err:
            event_bus.log("ERROR", "music_engine", f"Cannot play track '{clean_q}': {err}")
            return {"ok": False, "error": err, "message": f"In-built music playback unavailable: {err}"}
        try:
            limit = 6 if queue_related else 1
            tracks, matched_q, corr_from, corr_to = self._search_with_fallback(
                clean_q,
                clean_q,
                limit=limit,
                artist_mode=False,
                modifiers=modifiers,
            )
            return self._start_queue(
                tracks,
                clean_q,
                expected_play_id=play_id,
                matched_query=matched_q,
                corrected_from=corr_from,
                corrected_to=corr_to,
            )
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

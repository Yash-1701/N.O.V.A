from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
import urllib.parse
import webbrowser
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from media_controller import media_controller
from music_engine import music_engine
from nova_events import event_bus
from pc_controller import pc_controller

try:
    import pyautogui
except Exception:
    pyautogui = None

PLATFORM_REGISTRY: Dict[str, Dict[str, Any]] = {
    "prime_video": {
        "display_name": "Prime Video",
        "category": "video_ott",
        "aliases": [
            "prime video",
            "amazon prime video",
            "amazon prime",
            "primevideo",
            "prime",
            "pv",
            "apv",
        ],
        "home_url": "https://www.primevideo.com/",
        "movies_url": "https://www.primevideo.com/movies",
        "search_url": "https://www.primevideo.com/search/ref=atv_nb_sr?phrase={query}",
        "app_uri": None,
    },
    "netflix": {
        "display_name": "Netflix",
        "category": "video_ott",
        "aliases": ["netflix", "nf", "net flix"],
        "home_url": "https://www.netflix.com/",
        "movies_url": "https://www.netflix.com/browse/genre/34399",
        "search_url": "https://www.netflix.com/search?q={query}",
        "app_uri": "netflix:",
    },
    "jiohotstar": {
        "display_name": "JioHotstar",
        "category": "video_ott",
        "aliases": [
            "jiohotstar",
            "jio hotstar",
            "disney+ hotstar",
            "disney plus hotstar",
            "disney hotstar",
            "jiocinema",
            "jio cinema",
            "hotstar",
            "jio",
            "hs",
        ],
        "home_url": "https://www.hotstar.com/in/home",
        "movies_url": "https://www.hotstar.com/in/movies",
        "search_url": "https://www.hotstar.com/in/explore?search_query={query}",
        "app_uri": None,
    },
    "youtube": {
        "display_name": "YouTube",
        "category": "video_ugc",
        "aliases": ["youtube", "you tube", "yt"],
        "home_url": "https://www.youtube.com/",
        "movies_url": "https://www.youtube.com/feed/storefront",
        "search_url": "https://www.youtube.com/results?search_query={query}",
        "app_uri": None,
    },
    "spotify": {
        "display_name": "Spotify",
        "category": "music",
        "aliases": ["spotify", "sp", "spoti"],
        "home_url": "https://open.spotify.com/",
        "movies_url": "https://open.spotify.com/",
        "search_url": "https://open.spotify.com/search/{query}",
        "app_uri": "spotify:",
        "search_uri": "spotify:search:{query}",
    },
    "zee5": {
        "display_name": "ZEE5",
        "category": "video_ott",
        "aliases": ["zee5", "zee 5", "zee"],
        "home_url": "https://www.zee5.com/",
        "movies_url": "https://www.zee5.com/movies",
        "search_url": "https://www.zee5.com/search?q={query}",
        "app_uri": None,
    },
    "sonyliv": {
        "display_name": "SonyLIV",
        "category": "video_ott",
        "aliases": ["sonyliv", "sony liv", "sliv", "sony"],
        "home_url": "https://www.sonyliv.com/",
        "movies_url": "https://www.sonyliv.com/listing/movies",
        "search_url": "https://www.sonyliv.com/search/{query}",
        "app_uri": None,
    },
    "mxplayer": {
        "display_name": "MX Player",
        "category": "video_ott",
        "aliases": ["mx player", "mxplayer", "mx"],
        "home_url": "https://www.mxplayer.in/",
        "movies_url": "https://www.mxplayer.in/movies",
        "search_url": "https://www.mxplayer.in/search?q={query}",
        "app_uri": None,
    },
    "jiosaavn": {
        "display_name": "JioSaavn",
        "category": "music",
        "aliases": ["jiosaavn", "jio saavn", "saavn"],
        "home_url": "https://www.jiosaavn.com/",
        "movies_url": "https://www.jiosaavn.com/",
        "search_url": "https://www.jiosaavn.com/search/song/{query}",
        "app_uri": None,
    },
    "apple_music": {
        "display_name": "Apple Music",
        "category": "music",
        "aliases": ["apple music", "applemusic", "am"],
        "home_url": "https://music.apple.com/in/home",
        "movies_url": "https://music.apple.com/in/home",
        "search_url": "https://music.apple.com/in/search?term={query}",
        "app_uri": None,
    },
}

_ALIAS_TO_PLATFORM: Dict[str, str] = {}
for _key, _info in PLATFORM_REGISTRY.items():
    _ALIAS_TO_PLATFORM[_key] = _key
    _ALIAS_TO_PLATFORM[_info["display_name"].lower()] = _key
    for _alias in _info["aliases"]:
        _ALIAS_TO_PLATFORM[_alias.lower()] = _key

_SORTED_ALIASES = sorted(_ALIAS_TO_PLATFORM.keys(), key=len, reverse=True)
_PLATFORM_ALT = "|".join(re.escape(a) for a in _SORTED_ALIASES)

_BARE_CATEGORY_WORDS = {
    "movie": "movie",
    "movies": "movie",
    "film": "movie",
    "films": "movie",
    "picture": "movie",
    "something": "movie",
    "anything": "movie",
    "koi movie": "movie",
    "koi film": "movie",
    "kuch": "browse",
    "kuch bhi": "browse",
    "show": "show",
    "shows": "show",
    "series": "show",
    "web series": "show",
    "webseries": "show",
    "song": "music",
    "songs": "music",
    "music": "music",
    "gaana": "music",
    "video": "video",
    "videos": "video",
    "home": "browse",
    "app": "browse",
}

_MUSIC_HINTS = (
    "song", "songs", "music", "track", "album", "playlist", "gaana", "gaane", "gane", "geet",
    "audio", "lo-fi", "lofi", "remix", "instrumental", "bhajan", "rap", "beats",
    "slowed", "reverb", "acoustic", "spanish", "ost", "soundtrack", "unplugged",
    "cover", "mashup", "reprise", "dj", "karaoke",
)
_VIDEO_HINTS = (
    "clip", "tutorial", "gameplay", "montage", "trailer", "teaser", "vlog",
    "podcast", "review", "shorts", "short", "highlights", "walkthrough",
    "video", "live", "stream", "explained", "reaction", "unboxing", "edit",
)
_SERIES_HINTS = (
    "web series", "webseries", "series", "tv show", "show", "episode",
    "season", "anime", "sitcom", "kdrama", "k-drama",
)
_MOVIE_HINTS = (
    "movie", "film", "cinema", "documentary", "action movie",
)

_NON_MEDIA_PREFIXES = (
    "turn on", "turn off", "switch on", "switch off", "power on", "power off",
    "set timer", "set a timer", "set reminder", "remind me", "set alarm", "wake me",
    "compare", "explain", "what is", "what are", "who is", "where is", "why ", "how ",
    "write ", "create ", "build ", "generate ", "patch ", "fix ", "debug ", "remember ",
    "delete ", "close ", "lock ", "unlock ", "shutdown", "restart", "sleep", "broadcast",
    "announce", "list ", "check ", "cancel ", "stop ", "pause", "resume", "mute", "unmute",
    "take a photo", "take screenshot", "screenshot", "volume", "brightness", "wifi", "bluetooth",
    "play trivia", "play riddle", "play riddles", "play game",
)

_TRAILING_HINGLISH_VERBS = r"(?:\s+(?:chala|chalao|laga|lagao|baja|bajao|play\s*karo|play\s*kar|dikha|dikhao|khol|kholo|open\s*karo|dekhna\s*hai|dekhna))?"
_LEADING_VERBS = r"(?:(?:please|pls|bhai|nova|hey\s+nova|ok\s+nova)\s+)*(?:play|watch|open|stream|search|find|put\s+on|start|chala|chalao|laga|lagao|baja|bajao|dikhao)\s+"
_TRAILING_NOISE = re.compile(r"\s+(?:please|pls|now|for\s+me|yaar|bhai|karo|kar|de|do)$", re.IGNORECASE)
_RECENCY_RE = re.compile(r"\b(?:latest|newest|new|recent|nayi|naya|taza|abhi)\b", re.IGNORECASE)
_PLAYLIST_RE = re.compile(r"\b(?:playlist|mix|radio|top\s+songs|best\s+of|hits)\b", re.IGNORECASE)
_TRACK_RE = re.compile(r"\b(?:song|track|gaana|gana|single|audio)\b", re.IGNORECASE)

_KNOWN_ARTISTS = {
    "karan aujla", "arijit singh", "diljit dosanjh", "sidhu moose wala", "ap dhillon",
    "shubh", "honey singh", "yo yo honey singh", "badshah", "raftaar", "krsna", "kr$na",
    "divine", "eminem", "the weeknd", "weeknd", "drake", "taylor swift", "ed sheeran",
    "imagine dragons", "billie eilish", "coldplay", "linkin park", "atif aslam",
    "shreya ghoshal", "sonu nigam", "kk", "pritam", "a r rahman", "ar rahman",
    "anirudh", "talwiinder", "king", "mc stan", "seedhe maut", "alan walker",
}

_KNOWN_SONGS = {
    "kesariya", "believer", "tum hi ho", "apna bana le", "chaleya", "heeriye",
    "tauba tauba", "pasoori", "blinding lights", "shape of you", "softly",
    "admiring you", "winning speech", "excuses", "brown munde", "husn",
    "satranga", "aaj ki raat", "channa mereya", "raataan lambiyan", "shivers",
}

_GENERIC_MUSIC_TRIGGERS = {
    "koi gaana", "koi gana", "koi song", "koi music", "kuch music", "kuch gaana",
    "any song", "random song", "some music", "some songs",
}

@dataclass
class MediaRequest:
    raw: str
    title: str
    platform: Optional[str]
    action: str
    media_type: Optional[str] = None
    media_kind: Optional[str] = None
    sort_by_date: bool = False
    explicit_platform: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

def resolve_platform_alias(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    cleaned = re.sub(r"\s+", " ", name.strip().lower())
    return _ALIAS_TO_PLATFORM.get(cleaned)

def infer_media_type(title: str, explicit_type: Optional[str] = None) -> Optional[str]:
    if explicit_type:
        et = explicit_type.strip().lower()
        if et in ("music", "song", "track", "audio", "album", "playlist"):
            return "music"
        if et in ("video", "clip", "tutorial", "gameplay", "trailer", "montage", "vlog"):
            return "video"
        if et in ("show", "series", "web_series", "anime"):
            return "series"
        if et in ("movie", "film"):
            return "movie"

    low = f" {title.lower()} "
    if any(re.search(rf"\b{re.escape(h)}\b", low) for h in _VIDEO_HINTS):
        return "video"
    if any(re.search(rf"\b{re.escape(h)}\b", low) for h in _MUSIC_HINTS):
        return "music"
    if any(re.search(rf"\b{re.escape(h)}\b", low) for h in _SERIES_HINTS):
        return "series"
    if any(re.search(rf"\b{re.escape(h)}\b", low) for h in _MOVIE_HINTS):
        return "movie"
    return None

def _infer_media_kind(title: str, raw: str, media_type: Optional[str]) -> Tuple[str, str]:
    low_raw = raw.lower()
    low_title = title.lower().strip()
    if low_title in _GENERIC_MUSIC_TRIGGERS:
        return "playlist", "top hindi songs"
    if media_type == "video" or infer_media_type(title) == "video":
        return "video", title
    if media_type in ("series", "show") or infer_media_type(title) == "series" or infer_media_type(raw) == "series":
        return "series", title
    if media_type == "movie" or infer_media_type(title) == "movie":
        return "movie", title
    if _PLAYLIST_RE.search(low_raw):
        cleaned = re.sub(r"\s+(?:ki|ke|ka)\s+playlist\b", "", title, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bplaylist\b", "", cleaned, flags=re.IGNORECASE).strip(" ,.-")
        return "playlist", cleaned or title
    m_artist_songs = re.match(r"^(?P<artist>.+?)\s+(?:ke\s+gaane|ke\s+gane|ke\s+songs?|ki\s+songs?|ka\s+gaana|songs|gaane|gane|geet)$", title.strip(), flags=re.IGNORECASE)
    if m_artist_songs:
        artist_clean = m_artist_songs.group("artist").strip(" ,.-")
        if artist_clean:
            return "artist_playlist", artist_clean
    if re.match(r"^(?P<song>.+?)\s+(?:from|of)\s+(?P<movie>.+?)$", title.strip(), flags=re.IGNORECASE):
        if media_type not in ("video", "movie", "series", "show"):
            return "movie_song", title
    if _TRACK_RE.search(low_raw) or low_title in _KNOWN_SONGS:
        return "track", title
    if low_title in _KNOWN_ARTISTS:
        return "artist_playlist", title
    if media_type == "music":
        return "track", title
    return "unknown", title

def _clean_title(title: str) -> str:
    t = re.sub(r"\s+", " ", title.strip(" ,.!?:;\"'"))
    t = re.sub(_LEADING_VERBS, "", t, flags=re.IGNORECASE).strip()
    t = _TRAILING_NOISE.sub("", t).strip(" ,.!?:;\"'")
    t = re.sub(r"\s+(?:chala|chalao|laga|lagao|baja|bajao|dikha|dikhao|khol|kholo)$", "", t, flags=re.IGNORECASE).strip()
    if not re.match(r"^(?:movie|film|web\s*series|series|tv\s+show|show)$", t, flags=re.IGNORECASE):
        t = re.sub(r"\s+(?:movie|film|web\s*series|series|tv\s+show|show)$", "", t, flags=re.IGNORECASE).strip()
    return t

_PRONOUN_REFS = {
    "it", "this", "that", "iska", "uska", "iske", "uske", "yeh", "ye", "woh", "wo",
    "is", "us", "same", "that one", "this one", "that video", "this video", "its video",
    "ye video", "yeh video", "wo video", "woh video", "iska video", "uska video",
    "something", "anything", "again", "next", "previous",
}

def _strip_media_type_prefix(title: str) -> Tuple[str, Optional[str]]:
    m = re.match(
        r"^(?:(?:a|an|the|ek)\s+)?(?P<kind>video|clip|tutorial|song|track|music|gaana|movie|film|show|series)\s+(?:of|on|about|for\s+)?(?P<rest>.+)$",
        title.strip(),
        flags=re.IGNORECASE,
    )
    if not m:
        return title.strip(), None
    kind = m.group("kind").lower()
    rest = m.group("rest").strip()
    if not rest:
        return title.strip(), None
    if kind in ("video", "clip", "tutorial"):
        return rest, "video"
    if kind in ("song", "track", "music", "gaana"):
        return rest, "music"
    if kind in ("movie", "film"):
        return rest, "movie"
    return rest, "show"

def is_pronoun_reference(text: str) -> bool:
    low = re.sub(r"[^\w\s]", "", text.lower()).strip()
    low = re.sub(r"\s+(?:chala|chalao|laga|lagao|baja|bajao|play\s*karo|play\s*kar)$", "", low).strip()
    if low in _PRONOUN_REFS:
        return True
    tokens = set(low.split())
    return bool(tokens & {"iska", "uska", "iske", "uske", "pehle", "dusra", "wala"})

def parse_media_request(text: str) -> Optional[MediaRequest]:
    raw = text.strip()
    if not raw:
        return None

    low = re.sub(r"\s+", " ", raw.lower()).strip(" .!?")
    low = re.sub(r"^(?:hey\s+nova|ok\s+nova|hi\s+nova|nova)[,\s]+", "", low).strip()
    if not low:
        return None

    if any(low.startswith(prefix) for prefix in _NON_MEDIA_PREFIXES):
        return None

    m_hp_tail = re.match(
        rf"^(?P<title>.+?)\s+(?:chala|chalao|laga|lagao|baja|bajao|dikha|dikhao|khol|kholo|play\s*karo|play\s*kar|open\s*karo|open\s*kar|start\s*karo|start\s*kar)\s+(?P<plat>{_PLATFORM_ALT})\s+(?:pe|par|per|p|mein|me|main)$",
        low,
        flags=re.IGNORECASE,
    )
    if m_hp_tail:
        plat = resolve_platform_alias(m_hp_tail.group("plat"))
        raw_chunk = m_hp_tail.group("title")
        title = _clean_title(raw_chunk)
        return _build_request(raw, title, plat, explicit_platform=True, hint_text=raw_chunk)

    m_hp1 = re.match(
        rf"^(?P<plat>{_PLATFORM_ALT})\s+(?:pe|par|per|p|mein|me|main)\s+(?P<title>.+?){_TRAILING_HINGLISH_VERBS}$",
        low,
        flags=re.IGNORECASE,
    )
    if m_hp1:
        plat = resolve_platform_alias(m_hp1.group("plat"))
        raw_chunk = m_hp1.group("title")
        title = _clean_title(raw_chunk)
        return _build_request(raw, title, plat, explicit_platform=True, hint_text=raw_chunk)

    m_hp2 = re.match(
        rf"^(?P<title>.+?)\s+(?:pe|par|per|p|mein|me|main)\s+(?P<plat>{_PLATFORM_ALT}){_TRAILING_HINGLISH_VERBS}$",
        low,
        flags=re.IGNORECASE,
    )
    if m_hp2:
        plat = resolve_platform_alias(m_hp2.group("plat"))
        raw_chunk = m_hp2.group("title")
        title = _clean_title(raw_chunk)
        return _build_request(raw, title, plat, explicit_platform=True, hint_text=raw_chunk)

    m_en = re.match(
        rf"^(?:{_LEADING_VERBS})?(?P<title>.+?)\s+(?:on|in|at|via|from)\s+(?P<plat>{_PLATFORM_ALT}){_TRAILING_HINGLISH_VERBS}$",
        low,
        flags=re.IGNORECASE,
    )
    if m_en:
        plat = resolve_platform_alias(m_en.group("plat"))
        raw_chunk = m_en.group("title")
        title = _clean_title(raw_chunk)
        if title and title not in ("help", "info", "account", "login", "price", "cost", "plan", "subscription"):
            return _build_request(raw, title, plat, explicit_platform=True, hint_text=raw_chunk)

    m_bare = re.match(
        rf"^(?:open|launch|start|khol|kholo)\s+(?P<plat>{_PLATFORM_ALT})$",
        low,
        flags=re.IGNORECASE,
    )
    if m_bare:
        plat = resolve_platform_alias(m_bare.group("plat"))
        return MediaRequest(raw=raw, title="", platform=plat, action="browse", media_type=None, media_kind="browse", explicit_platform=True)

    m_short = re.match(
        rf"^(?:play|watch|stream|open)\s+(?P<title>.+?)\s+(?P<plat>{_PLATFORM_ALT})$",
        low,
        flags=re.IGNORECASE,
    )
    if m_short:
        plat = resolve_platform_alias(m_short.group("plat"))
        raw_chunk = m_short.group("title")
        title = _clean_title(raw_chunk)
        return _build_request(raw, title, plat, explicit_platform=True, hint_text=raw_chunk)

    m_imp = re.match(
        rf"^(?:play|watch|stream|put\s+on|listen\s+to)\s+(?P<title>.+)$",
        low,
        flags=re.IGNORECASE,
    )
    if m_imp:
        raw_orig = m_imp.group("title").strip()
        raw_t = _clean_title(raw_orig)
        if raw_t and raw_t not in ("music", "something", "it", "this", "that", "again"):
            clean_t, forced_type = _strip_media_type_prefix(raw_t)
            if clean_t.lower() in _PRONOUN_REFS:
                return None
            req = _build_request(raw, clean_t, None, explicit_platform=False, hint_text=raw_orig)
            if forced_type:
                req.media_type = forced_type
                if forced_type == "video":
                    req.media_kind = "video"
                elif forced_type == "movie":
                    req.media_kind = "movie"
                elif forced_type in ("show", "series"):
                    req.media_kind = "series"
                    req.media_type = "series"
            return req
        if raw_t == "music":
            return MediaRequest(raw=raw, title="", platform="spotify", action="browse", media_type="music", media_kind="browse", explicit_platform=False)

    m_imp_hi = re.match(
        r"^(?P<title>.+?)\s+(?:chala|chalao|laga|lagao|baja|bajao|play\s+karo|play\s+kar)$",
        low,
        flags=re.IGNORECASE,
    )
    if m_imp_hi:
        raw_orig = m_imp_hi.group("title").strip()
        raw_t = _clean_title(raw_orig)
        if raw_t and not is_pronoun_reference(raw_t):
            clean_t, forced_type = _strip_media_type_prefix(raw_t)
            req = _build_request(raw, clean_t, None, explicit_platform=False, hint_text=raw_orig)
            if forced_type:
                req.media_type = forced_type
                if forced_type == "video":
                    req.media_kind = "video"
                elif forced_type == "movie":
                    req.media_kind = "movie"
                elif forced_type in ("show", "series"):
                    req.media_kind = "series"
                    req.media_type = "series"
            return req

    return None

def _build_request(
    raw: str,
    cleaned_title: str,
    platform: Optional[str],
    explicit_platform: bool,
    hint_text: str = "",
) -> MediaRequest:
    display_title = _recover_casing(raw, cleaned_title)
    low_title = cleaned_title.lower().strip()
    sort_by_date = bool(_RECENCY_RE.search(raw))

    if not low_title or low_title in _BARE_CATEGORY_WORDS:
        cat_type = _BARE_CATEGORY_WORDS.get(low_title, "browse")
        return MediaRequest(
            raw=raw,
            title="",
            platform=platform,
            action="browse",
            media_type=None if cat_type == "browse" else cat_type,
            media_kind="browse",
            sort_by_date=sort_by_date,
            explicit_platform=explicit_platform,
        )

    m_type = infer_media_type(hint_text or cleaned_title)
    m_kind, refined_title = _infer_media_kind(display_title, raw, m_type)
    if m_kind in ("artist_playlist", "playlist", "track", "movie_song") and not m_type:
        m_type = "music"
    return MediaRequest(
        raw=raw,
        title=refined_title,
        platform=platform,
        action="play",
        media_type=m_type,
        media_kind=m_kind,
        sort_by_date=sort_by_date,
        explicit_platform=explicit_platform,
    )

_TITLE_MINOR_WORDS = {"of", "the", "and", "in", "on", "at", "to", "for", "a", "an", "ke", "ki", "ka"}

def _normalize_title_case(text: str) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return ""
    words = clean.split(" ")
    out: List[str] = []
    for idx, w in enumerate(words):
        if not w:
            continue
        if w.isupper() and len(w) >= 2:
            out.append(w)
        elif any(c.isupper() for c in w[1:]):
            out.append(w)
        elif idx > 0 and w.lower() in _TITLE_MINOR_WORDS:
            out.append(w.lower())
        elif w[0].islower():
            out.append(w[0].upper() + w[1:])
        else:
            out.append(w)
    return " ".join(out)

def _recover_casing(raw: str, cleaned_lower: str) -> str:
    if not cleaned_lower:
        return ""
    idx = raw.lower().find(cleaned_lower)
    extracted = raw[idx : idx + len(cleaned_lower)].strip() if idx >= 0 else cleaned_lower
    return _normalize_title_case(extracted)

def build_platform_url(platform: str, title: str = "", media_type: Optional[str] = None) -> str:
    info = PLATFORM_REGISTRY.get(platform)
    if not info:
        raise ValueError(f"Unknown platform '{platform}'.")
    if not title.strip():
        if media_type == "movie" and info.get("movies_url"):
            return str(info["movies_url"])
        return str(info["home_url"])
    encoded = urllib.parse.quote_plus(title.strip())
    if platform == "spotify":
        encoded = urllib.parse.quote(title.strip())
    return str(info["search_url"]).format(query=encoded)

OTT_PLATFORMS = ("prime_video", "netflix", "jiohotstar", "jiocinema", "zee5", "sonyliv", "mxplayer")

_OTT_ALLOWED_DOMAINS: Dict[str, Tuple[str, ...]] = {
    "prime_video": ("primevideo.com", "amazon.in", "amazon.com"),
    "netflix": ("netflix.com",),
    "jiohotstar": ("hotstar.com",),
    "jiocinema": ("jiocinema.com",),
    "zee5": ("zee5.com",),
    "sonyliv": ("sonyliv.com",),
    "mxplayer": ("mxplayer.in",),
}

def _match_ott_platform_name(pkg_name: str) -> Optional[str]:
    cname = (pkg_name or "").lower()
    if "netflix" in cname:
        return "netflix"
    if "prime" in cname:
        return "prime_video"
    if "hotstar" in cname:
        return "jiohotstar"
    if "jiocinema" in cname or "jio cinema" in cname:
        return "jiocinema"
    if "zee5" in cname:
        return "zee5"
    if "sonyliv" in cname or "sony liv" in cname:
        return "sonyliv"
    if "mx player" in cname or "mxplayer" in cname:
        return "mxplayer"
    return None

def _is_valid_ott_url(platform: str, url: str) -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return False
    allowed = _OTT_ALLOWED_DOMAINS.get(platform, ())
    if not allowed:
        return False
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return any(host == d or host.endswith(f".{d}") for d in allowed)

def resolve_direct_ott_link(title: str, platform: Optional[str] = None) -> Dict[str, Any]:
    clean_t = (title or "").strip()
    if not clean_t:
        return {"platform": platform, "direct_url": "", "source": "none", "error": ""}
    pref_plat = resolve_platform_alias(platform) if platform else None
    try:
        import urllib.request as _urlreq

        safe_q = clean_t.replace("\\", "").replace('"', "")
        gql = (
            f'query {{ popularTitles(country:"IN", first:1, filter:{{searchQuery:"{safe_q}"}}) '
            '{ edges { node { offers(country:"IN", platform:WEB) { standardWebURL package { clearName } } } } } }'
        )
        req = _urlreq.Request(
            "https://apis.justwatch.com/graphql",
            data=json.dumps({"query": gql}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Accept-Language": "en-IN,en;q=0.9",
                "Origin": "https://www.justwatch.com",
                "Referer": "https://www.justwatch.com/",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            },
        )
        with _urlreq.urlopen(req, timeout=7) as resp:
            raw_body = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw_body)
        if data.get("errors"):
            err_detail = f"JustWatch GraphQL errors: {data['errors']}"
            event_bus.log("WARNING", "media_router", f"Direct OTT link resolver returned errors for '{clean_t}': {err_detail}")
            return {"platform": pref_plat, "direct_url": "", "source": "none", "error": err_detail}
        edges = (((data.get("data") or {}).get("popularTitles") or {}).get("edges")) or []
        if edges:
            offers = ((edges[0].get("node") or {}).get("offers")) or []
            parsed_offers: List[Tuple[str, str]] = []
            for offer in offers:
                pkg = str(((offer.get("package") or {}).get("clearName")) or "")
                url = str(offer.get("standardWebURL") or "").strip()
                plat_key = _match_ott_platform_name(pkg)
                if plat_key and _is_valid_ott_url(plat_key, url):
                    parsed_offers.append((plat_key, url))
            if pref_plat:
                for plat_key, url in parsed_offers:
                    if plat_key == pref_plat:
                        return {"platform": plat_key, "direct_url": url, "source": "justwatch_in", "error": ""}
            elif parsed_offers:
                plat_key, url = parsed_offers[0]
                return {"platform": plat_key, "direct_url": url, "source": "justwatch_in", "error": ""}
        return {"platform": pref_plat, "direct_url": "", "source": "none", "error": ""}
    except Exception as exc:
        tb_tail = traceback.format_exc().strip()
        err_msg = f"{type(exc).__name__}: {exc}"
        event_bus.log("WARNING", "media_router", f"Direct OTT link resolver failed for '{clean_t}' ({err_msg})\n{tb_tail}")
        return {"platform": pref_plat, "direct_url": "", "source": "none", "error": err_msg}

def resolve_platform_for_request(
    title: str,
    platform: Optional[str] = None,
    media_type: Optional[str] = None,
    lookup_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> Tuple[str, str]:
    if platform:
        canon = resolve_platform_alias(platform)
        if canon:
            return canon, "explicit_override"

    inferred = infer_media_type(title, explicit_type=media_type)

    if inferred == "music":
        return "spotify", "inferred_music"

    if inferred == "video":
        return "youtube", "inferred_video"

    if title.strip() and lookup_fn is not None:
        try:
            suggested = lookup_fn(title.strip())
            canon = resolve_platform_alias(suggested)
            if canon:
                return canon, "india_ott_lookup"
        except Exception as exc:
            event_bus.log("WARNING", "media_router", f"India OTT lookup failed for '{title}'", exc)

    return ("prime_video" if inferred in ("movie", "show", "series") else "youtube"), "default_fallback"

def should_auto_dispatch_media(parsed: Optional[MediaRequest]) -> bool:
    if parsed is None:
        return False
    if parsed.explicit_platform:
        return True
    if is_pronoun_reference(parsed.raw):
        return False
    if parsed.media_kind in ("video", "artist_playlist", "playlist", "track", "movie_song", "movie", "series") and bool(parsed.title):
        return True
    if parsed.media_type in ("video", "music", "movie", "show", "series") and bool(parsed.title):
        return True
    return False

def _maybe_best_effort_autoplay(platform: str, delay_s: float = 3.5) -> bool:
    if pyautogui is None:
        return False
    try:
        time.sleep(delay_s)
        pyautogui.press("enter")
        event_bus.log("INFO", "media_router", f"Best-effort autoplay Enter sent for {platform}.")
        return True
    except Exception as exc:
        event_bus.log("WARNING", "media_router", f"Best-effort autoplay failed for {platform}", exc)
        return False

def open_media(
    title: str,
    platform: Optional[str] = None,
    media_type: Optional[str] = None,
    *,
    media_kind: Optional[str] = None,
    sort_by_date: bool = False,
    auto_play: bool = False,
    dry_run: bool = False,
    check_app: bool = True,
    browser: Optional[str] = None,
    lookup_fn: Optional[Callable[[str], Optional[str]]] = None,
    speak_fn: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    clean_title = (title or "").strip()
    display_title = _normalize_title_case(clean_title)
    eff_kind = media_kind
    if not eff_kind:
        if media_type == "music":
            eff_kind = "artist_playlist" if clean_title.lower() in _KNOWN_ARTISTS else "track"
        elif media_type == "video":
            eff_kind = "video"
        elif media_type in ("series", "show"):
            eff_kind = "series"
        elif media_type == "movie":
            eff_kind = "movie"
    canon_platform, reason = resolve_platform_for_request(
        clean_title,
        platform=platform,
        media_type=media_type or ("music" if eff_kind in ("playlist", "artist_playlist", "track", "movie_song") else None),
        lookup_fn=lookup_fn,
    )
    direct_url = ""
    direct_source = "none"
    direct_error = ""
    should_resolve_direct = (
        bool(clean_title)
        and (not dry_run or media_type in ("movie", "series", "show") or eff_kind in ("movie", "series"))
        and canon_platform in OTT_PLATFORMS
        and media_type not in ("music", "video")
        and eff_kind not in ("music", "track", "playlist", "artist_playlist", "movie_song", "video")
    )
    if should_resolve_direct and not dry_run:
        dl = resolve_direct_ott_link(clean_title, platform=canon_platform if platform else None)
        if dl.get("error"):
            direct_error = str(dl["error"])
        if dl.get("direct_url"):
            direct_url = str(dl["direct_url"])
            direct_source = str(dl.get("source") or "direct_link")
        if not platform and dl.get("platform") in PLATFORM_REGISTRY:
            canon_platform = str(dl["platform"])
            reason = "direct_link_resolver"

    info = PLATFORM_REGISTRY[canon_platform]
    display_name = info["display_name"]
    search_query_for_url = clean_title
    if canon_platform == "spotify" and eff_kind in ("playlist", "artist_playlist") and clean_title and "playlist" not in clean_title.lower():
        search_query_for_url = f"{clean_title} playlist"
    search_url = build_platform_url(canon_platform, search_query_for_url, media_type=media_type)
    if canon_platform == "youtube" and sort_by_date and clean_title:
        search_url = f"{search_url}&sp=CAI%3D"
    url = direct_url or search_url
    if direct_url:
        event_bus.log("INFO", "media_router", f"Resolved direct link for '{display_title}' on {display_name} ({direct_source}): {direct_url}")

    app_check: Optional[Dict[str, Any]] = None
    if check_app and canon_platform in ("prime_video", "netflix", "jiohotstar", "jiocinema"):
        try:
            app_check = media_controller.check_platform_installed(canon_platform)
        except Exception as exc:
            event_bus.log("INFO", "media_router", f"Local app check fallback for {canon_platform}: {exc}")
            app_check = {"installed": False, "display_name": display_name, "method": "error"}

    if display_title:
        if canon_platform == "spotify" and not platform:
            announcement = f"Playing {display_title} inside Nova."
        elif canon_platform == "spotify" and eff_kind in ("playlist", "artist_playlist"):
            announcement = f"Opening {display_title} playlist on {display_name}."
        elif canon_platform == "youtube" and sort_by_date:
            announcement = f"Opening the latest video for {display_title} on YouTube."
        else:
            announcement = f"Opening {display_title} on {display_name}."
    elif media_type == "movie":
        announcement = f"Opening {display_name} movies, Boss."
    else:
        announcement = f"Opening {display_name}, Boss."

    result: Dict[str, Any] = {
        "ok": True,
        "title": display_title,
        "platform": canon_platform,
        "platform_name": display_name,
        "reason": reason,
        "media_type": infer_media_type(clean_title, media_type),
        "media_kind": eff_kind or "unknown",
        "sort_by_date": sort_by_date,
        "url": url,
        "direct_url": direct_url,
        "direct_url_source": direct_source,
        "direct_url_error": direct_error,
        "search_url": search_url,
        "announcement": announcement,
        "app_installed": app_check.get("installed") if app_check is not None else None,
        "launch_method": "dry_run" if dry_run else "browser",
    }

    if app_check is not None and not app_check.get("installed"):
        app_label = app_check.get("display_name") or display_name
        if display_title:
            fallback_msg = f"Boss, {app_label} app isn't installed on your laptop, so I opened {display_title} on {app_label} in your browser."
            if direct_error and not direct_url:
                fallback_msg += f" (Direct title link lookup failed: {direct_error}; used search URL fallback.)"
        else:
            fallback_msg = f"Boss, {app_label} app isn't installed on your laptop, so I opened it in your browser."
        opened_ok = True
        open_res: Dict[str, Any] = {}
        steps: List[str] = ["native_app_not_installed"]
        if not dry_run:
            open_res = pc_controller.open_url(url, browser=browser)
            opened_ok = bool(open_res.get("ok"))
            if not opened_ok:
                err_txt = open_res.get("error") or open_res.get("message") or "unknown browser error"
                steps.append(f"browser_open_failed:{err_txt}")
                event_bus.log("ERROR", "media_router", f"Browser fallback failed for {url}: {err_txt}")
                fallback_msg = f"Boss, {app_label} app isn't installed and opening the browser failed: {err_txt}"
            else:
                steps.append(f"browser_search_opened:{url}")
                focus_res = media_controller.focus_browser_window(browser=browser, timeout_s=4.0)
                steps.append(focus_res.get("step", "browser_focus_attempted"))
                if browser and open_res.get("browser") and open_res.get("browser") != "default":
                    b_name = open_res["browser"]
                    fallback_msg = (
                        f"Boss, {app_label} app isn't installed on your laptop, so I opened {display_title} on {app_label} in {b_name}."
                        if display_title
                        else f"Boss, {app_label} app isn't installed on your laptop, so I opened it in {b_name}."
                    )
                event_bus.log("INFO", "media_router", f"{app_label} fallback steps for '{display_title}': {steps}")
        result.update(
            {
                "ok": opened_ok,
                "installed": False,
                "browser_fallback_url": url,
                "browser": open_res.get("browser") if open_res else browser,
                "automation_steps": steps,
                "fallback_used": True,
                "announcement": fallback_msg,
                "message": fallback_msg,
                "launch_method": "browser_fallback" if opened_ok else "error",
            }
        )
        if not dry_run and speak_fn is not None:
            try:
                speak_fn(fallback_msg)
            except Exception as exc:
                event_bus.log("WARNING", "media_router", "Fallback browser speech failed", exc)
        return result

    if dry_run:
        if app_check is not None and app_check.get("installed"):
            result["launch_method"] = "native_app"
            result["installed"] = True
            result["app_id"] = app_check.get("app_id", "")
            result["target"] = app_check.get("target", "")
            result["message"] = (
                f"Opening {clean_title} in the installed {display_name} app ({app_check.get('target', '')})."
                if clean_title
                else f"Opening installed {display_name} app ({app_check.get('target', '')})."
            )
        return result

    if speak_fn is not None:
        try:
            speak_fn(announcement)
        except Exception as exc:
            event_bus.log("WARNING", "media_router", "Announcement speech failed", exc)

    event_bus.log("INFO", "media_router", f"{announcement} (reason={reason}, kind={eff_kind})")

    if canon_platform == "youtube":
        if clean_title:
            try:
                yt_res = media_controller.play_youtube(clean_title, open_video=True, sort_by_date=sort_by_date)
                result["ok"] = bool(yt_res.get("ok"))
                result["url"] = (yt_res.get("top") or {}).get("url") or yt_res.get("url") or url
                result["launch_method"] = yt_res.get("launched_via", "browser")
                result["message"] = yt_res.get("message", announcement)
                return result
            except Exception as exc:
                event_bus.log("ERROR", "media_router", f"YouTube dispatch failed for '{clean_title}'; opening search URL", exc)
                fb = pc_controller.open_url(url, browser=browser)
                fb_ok = bool(fb.get("ok"))
                result["ok"] = fb_ok
                result["url"] = url
                result["launch_method"] = "browser_search_fallback" if fb_ok else "error"
                result["message"] = f"Opened YouTube search for {clean_title}." if fb_ok else (fb.get("message") or f"Failed to open YouTube search for {clean_title}.")
                if not fb_ok:
                    result["announcement"] = result["message"]
                return result
        fb = pc_controller.open_url(url, browser=browser)
        result["ok"] = bool(fb.get("ok"))
        result["launch_method"] = fb.get("method", "browser") if result["ok"] else "error"
        result["message"] = announcement if result["ok"] else (fb.get("message") or f"Failed to open {display_name}.")
        if not result["ok"]:
            result["announcement"] = result["message"]
        return result

    if canon_platform == "spotify":
        if clean_title and not platform:
            m_ms = re.match(r"^(?P<song>.+?)\s+(?:from|of)\s+(?P<movie>.+?)$", clean_title, flags=re.IGNORECASE)
            if eff_kind == "movie_song" and m_ms:
                me_res = music_engine.play_movie_song(m_ms.group("song").strip(), m_ms.group("movie").strip(), queue_related=True)
            elif eff_kind in ("artist_playlist", "playlist"):
                me_res = music_engine.play_artist(clean_title)
            else:
                me_res = music_engine.play_track(clean_title, queue_related=True)
            result["ok"] = bool(me_res.get("ok"))
            result["platform"] = "nova_music"
            result["platform_name"] = "N.O.V.A. Music"
            result["launch_method"] = "music_engine"
            result["url"] = (me_res.get("track") or {}).get("url") or ""
            result["queue_length"] = me_res.get("queue_length", 0)
            result["queue"] = me_res.get("queue", [])
            result["track"] = me_res.get("track")
            result["matched_query"] = me_res.get("matched_query", "")
            result["corrected_from"] = me_res.get("corrected_from", "")
            result["corrected_to"] = me_res.get("corrected_to", "")
            result["message"] = me_res.get("message") or announcement
            result["announcement"] = result["message"]
            result["fallback_used"] = False
            if not result["ok"]:
                result["error"] = me_res.get("error", "")
            return result
        if clean_title:
            sp_kind = eff_kind if eff_kind in ("playlist", "artist_playlist", "track") else "track"
            sp_res = media_controller.spotify_control("play", query=clean_title, media_kind=sp_kind)
            if sp_res.get("ok"):
                result["launch_method"] = sp_res.get("mode", "spotify")
                result["url"] = sp_res.get("web_url") or sp_res.get("uri") or url
                result["automation_steps"] = sp_res.get("automation_steps", [])
                result["fallback_used"] = bool(sp_res.get("fallback_used"))
                result["autoplay_triggered"] = sp_res.get("autoplay_triggered")
                result["message"] = sp_res.get("message", announcement)
                return result
            if reason == "inferred_music":
                yt_res = media_controller.play_youtube(clean_title, open_video=True)
                result["platform"] = "youtube"
                result["platform_name"] = "YouTube"
                result["reason"] = "spotify_fallback_to_youtube"
                result["ok"] = bool(yt_res.get("ok"))
                result["url"] = (yt_res.get("top") or {}).get("url") or yt_res.get("url") or url
                result["message"] = f"Spotify unavailable; playing '{clean_title}' on YouTube instead." if result["ok"] else (yt_res.get("message") or "Spotify and YouTube fallback both failed.")
                if not result["ok"]:
                    result["announcement"] = result["message"]
                return result
            fb = pc_controller.open_url(url, browser=browser)
            result["ok"] = bool(fb.get("ok"))
            result["message"] = announcement if result["ok"] else (fb.get("message") or f"Failed to open {display_name}.")
            if not result["ok"]:
                result["announcement"] = result["message"]
            return result
        app_uri = info.get("app_uri")
        if app_uri and sys.platform == "win32" and not browser:
            try:
                os.startfile(app_uri)
                result["launch_method"] = "app_uri"
                result["message"] = announcement
                return result
            except Exception:
                pass
        fb = pc_controller.open_url(url, browser=browser)
        result["ok"] = bool(fb.get("ok"))
        result["message"] = announcement if result["ok"] else (fb.get("message") or f"Failed to open {display_name}.")
        if not result["ok"]:
            result["announcement"] = result["message"]
        return result

    if app_check is not None and app_check.get("installed"):
        app_launch = media_controller.launch_installed_app(
            canon_platform,
            title=clean_title,
            browser_search_url="",
            browser=None,
            direct_url=direct_url,
        )
        result["installed"] = True
        result["app_id"] = app_launch.get("app_id", app_check.get("app_id", ""))
        result["target"] = app_launch.get("target", app_check.get("target", ""))
        result["app_method"] = app_launch.get("method", "app")
        result["automation_steps"] = app_launch.get("automation_steps", [])
        result["fallback_used"] = False
        if app_launch.get("deep_link"):
            result["deep_link"] = app_launch["deep_link"]
        if app_launch.get("ok"):
            result["launch_method"] = str(app_launch.get("method") or "native_app")
            result["manual_search_needed"] = bool(app_launch.get("manual_search_needed"))
            result["message"] = app_launch.get("message") or announcement
            if app_launch.get("manual_search_needed"):
                result["announcement"] = result["message"]
            return result
        err_msg = f"Boss, {display_name} is installed, but launching the app failed: {app_launch.get('error', 'unknown error')}. I did not open the browser."
        event_bus.log("ERROR", "media_router", err_msg)
        result["ok"] = False
        result["launch_method"] = "native_app_error"
        result["announcement"] = err_msg
        result["message"] = err_msg
        return result

    launched = False
    if not clean_title and info.get("app_uri") and sys.platform == "win32" and not browser:
        try:
            os.startfile(info["app_uri"])
            result["launch_method"] = "app_uri"
            launched = True
        except Exception as exc:
            event_bus.log("WARNING", "media_router", f"App URI launch failed for {display_name}; using browser", exc)

    if not launched:
        fb = pc_controller.open_url(url, browser=browser)
        launched = bool(fb.get("ok"))
        result["launch_method"] = fb.get("method", "browser") if launched else "error"
        if not launched:
            err_msg = fb.get("message") or f"Failed to open {display_name}."
            result["ok"] = False
            result["announcement"] = err_msg
            result["message"] = err_msg
            return result

    if auto_play and clean_title:
        result["autoplay_sent"] = _maybe_best_effort_autoplay(canon_platform)

    result["message"] = announcement
    return result

def list_platforms() -> List[Dict[str, Any]]:
    return [
        {
            "key": k,
            "display_name": v["display_name"],
            "category": v["category"],
            "aliases": v["aliases"],
        }
        for k, v in PLATFORM_REGISTRY.items()
    ]

def _run_unit_tests() -> int:
    cases = [
        ("play Kalki on prime", "Kalki", "prime_video", "play"),
        ("Interstellar on nf", "Interstellar", "netflix", "play"),
        ("movie on prime", "", "prime_video", "browse"),
        ("Believer on sp", "Believer", "spotify", "play"),
        ("Valorant montage on yt", "Valorant montage", "youtube", "play"),
        ("KGF 2 pe hotstar chala", "KGF 2", "jiohotstar", "play"),
        ("hotstar pe Pushpa 2 chala", "Pushpa 2", "jiohotstar", "play"),
        ("something on netflix", "", "netflix", "browse"),
        ("open Mirzapur in pv", "Mirzapur", "prime_video", "play"),
        ("watch Dune netflix", "Dune", "netflix", "play"),
        ("play Kesariya song", "Kesariya song", None, "play"),
        ("open zee5", "", "zee5", "browse"),
        ("play Scam 1992 on sony liv", "Scam 1992", "sonyliv", "play"),
    ]
    non_media = [
        "turn on living room lights",
        "set timer for 5 minutes",
        "open notepad",
        "compare fastapi vs flask",
        "remember that my exam is Friday",
        "what is the weather today",
    ]

    failures = 0
    print("=== Media Router Parser Tests ===")
    for phrase, exp_title, exp_plat, exp_action in cases:
        parsed = parse_media_request(phrase)
        ok = (
            parsed is not None
            and parsed.title.lower() == exp_title.lower()
            and parsed.platform == exp_plat
            and parsed.action == exp_action
        )
        status = "PASS" if ok else "FAIL"
        if not ok:
            failures += 1
        print(f"[{status}] {phrase!r} -> {parsed.to_dict() if parsed else None}")

    print("\n=== Non-Media False-Positive Guard Tests ===")
    for phrase in non_media:
        parsed = parse_media_request(phrase)
        ok = parsed is None
        status = "PASS" if ok else "FAIL"
        if not ok:
            failures += 1
        print(f"[{status}] {phrase!r} -> {parsed}")

    print("\n=== Dry-Run Dispatch URL Tests ===")
    for title, plat, mtype, exp_sub in [
        ("Kalki", "prime", None, "primevideo.com/search/ref=atv_nb_sr?phrase=Kalki"),
        ("Interstellar", "nf", None, "netflix.com/search?q=Interstellar"),
        ("KGF 2", "hotstar", None, "hotstar.com/in/explore?search_query=KGF+2"),
        ("", "prime", "movie", "primevideo.com/movies"),
        ("Believer", "sp", None, "open.spotify.com/search/Believer"),
        ("Kesariya song", None, None, "open.spotify.com/search/Kesariya%20song"),
        ("Valorant montage", None, None, "youtube.com/results?search_query=Valorant+montage"),
    ]:
        res = open_media(title, platform=plat, media_type=mtype, dry_run=True)
        ok = exp_sub in res["url"]
        if not ok:
            failures += 1
        print(f"[{'PASS' if ok else 'FAIL'}] ({title!r}, {plat!r}) -> {res['platform']} | {res['url']}")

    print(f"\nResult: {'ALL PASSED' if failures == 0 else f'{failures} FAILED'}")
    return 0 if failures == 0 else 1

def main() -> None:
    parser = argparse.ArgumentParser(description="N.O.V.A. Cross-Platform Media Router")
    parser.add_argument("--test", action="store_true", help="Run parser and dry-run dispatch unit tests")
    parser.add_argument("--query", default="", help="Parse and dry-run a single media phrase")
    parser.add_argument("--launch", action="store_true", help="Actually open the resolved platform for --query")
    args = parser.parse_args()

    if args.test:
        sys.exit(_run_unit_tests())

    if args.query:
        parsed = parse_media_request(args.query)
        print("Parsed:", json.dumps(parsed.to_dict() if parsed else None, indent=2))
        if parsed:
            res = open_media(
                parsed.title,
                platform=parsed.platform,
                media_type=parsed.media_type,
                media_kind=parsed.media_kind,
                dry_run=not args.launch,
            )
            print("Dispatch:", json.dumps(res, indent=2))
        return

    print("Supported platforms:")
    for p in list_platforms():
        print(f"  - {p['display_name']} ({p['key']}): {', '.join(p['aliases'])}")

if __name__ == "__main__":
    main()

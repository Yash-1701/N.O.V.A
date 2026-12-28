from __future__ import annotations

import asyncio
import math
import os
import queue
import re
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import speech_recognition as sr

from nova_events import event_bus

try:
    import pyaudiowpatch

    sys.modules["pyaudio"] = pyaudiowpatch
except Exception as _pa_exc:
    pyaudiowpatch = None
    event_bus.log("WARNING", "audio_engine", "PyAudioWPatch import failed; falling back to default pyaudio", _pa_exc)

try:
    import edge_tts
except Exception as _edge_exc:
    edge_tts = None
    event_bus.log("WARNING", "audio_engine", "edge-tts unavailable; offline pyttsx3 fallback only", _edge_exc)

try:
    import pygame
except Exception as _pg_exc:
    pygame = None
    event_bus.log("WARNING", "audio_engine", "pygame-ce unavailable; offline pyttsx3 fallback only", _pg_exc)

try:
    import pyttsx3
except Exception:
    pyttsx3 = None

TTS_VOICE_EN_IN = os.getenv("NOVA_TTS_VOICE_EN", "en-IN-NeerjaExpressiveNeural")
TTS_VOICE_HI_IN = os.getenv("NOVA_TTS_VOICE_HI", "hi-IN-SwaraNeural")
TTS_VOICE = TTS_VOICE_EN_IN
TTS_RATE = os.getenv("NOVA_TTS_RATE", "+4%")
TTS_PITCH = os.getenv("NOVA_TTS_PITCH", "+0Hz")
DEFAULT_TTS_VOICE = TTS_VOICE_EN_IN
AUDIO_TEMP_DIR = Path(tempfile.gettempdir()) / "nova_audio"

_HINGLISH_MARKERS = {
    "hai", "hain", "ho", "karo", "kar", "karna", "kya", "kyu", "kyun", "kaise", "kaisa",
    "mera", "meri", "mere", "tera", "teri", "aap", "aapka", "aapki", "aapko", "main", "mein",
    "hum", "nahi", "nahin", "chalao", "chala", "bajao", "baja", "dikhao", "dikha", "batao",
    "bata", "raha", "rahi", "rahe", "gaya", "gayi", "gaye", "abhi", "aaj", "kal", "bohot",
    "bahut", "accha", "achha", "theek", "thik", "samajh", "dekho", "suno", "yaar", "bhai",
    "chahiye", "milega", "hoga", "hogi", "wala", "wali", "wale", "toh", "bhi", "aur", "lekin",
    "phir", "ab", "ki", "ka", "ke", "ko", "se", "par", "pe", "kijiye", "bhej", "kholo",
}

_HINGLISH_STRONG_MARKERS = {
    "karo", "chalao", "bajao", "batao", "dikhao", "nahi", "nahin", "kya", "kaise",
    "aapka", "aapki", "aapko", "kijiye", "chahiye", "theek", "thik", "accha", "achha",
    "bahut", "bohot", "raha", "rahi", "gaya", "gayi", "samajh", "kholo", "kyun", "kyu",
}

LANGUAGE_PROFILES: Dict[str, Dict[str, Any]] = {
    "english": {
        "code": "en",
        "label": "English / Hinglish",
        "voice": TTS_VOICE_EN_IN,
        "alt_voice": "en-IN-PrabhatNeural",
        "stt_locales": ("en-IN", "hi-IN"),
        "native_script": False,
        "aliases": ("english", "hinglish", "en", "en-in", "indian english", "default"),
    },
    "english_us": {
        "code": "en-US",
        "label": "English (US)",
        "voice": "en-US-AndrewNeural",
        "alt_voice": "en-US-AriaNeural",
        "stt_locales": ("en-US", "en-IN"),
        "native_script": False,
        "aliases": ("english us", "american english", "us english", "en-us", "american"),
    },
    "hindi": {
        "code": "hi",
        "label": "Hindi",
        "voice": "hi-IN-SwaraNeural",
        "alt_voice": "hi-IN-MadhurNeural",
        "stt_locales": ("hi-IN", "en-IN"),
        "native_script": False,
        "aliases": ("hindi", "hi", "hi-in", "shudh hindi"),
    },
    "spanish": {
        "code": "es",
        "label": "Spanish",
        "voice": "es-ES-ElviraNeural",
        "alt_voice": "es-MX-DaliaNeural",
        "stt_locales": ("es-ES", "en-IN"),
        "native_script": True,
        "aliases": ("spanish", "espanol", "español", "es", "es-es"),
    },
    "german": {
        "code": "de",
        "label": "German",
        "voice": "de-DE-KatjaNeural",
        "alt_voice": "de-DE-ConradNeural",
        "stt_locales": ("de-DE", "en-IN"),
        "native_script": True,
        "aliases": ("german", "deutsch", "de", "de-de"),
    },
    "japanese": {
        "code": "ja",
        "label": "Japanese",
        "voice": "ja-JP-NanamiNeural",
        "alt_voice": "ja-JP-KeitaNeural",
        "stt_locales": ("ja-JP", "en-IN"),
        "native_script": True,
        "aliases": ("japanese", "nihongo", "ja", "ja-jp"),
    },
    "italian": {
        "code": "it",
        "label": "Italian",
        "voice": "it-IT-ElsaNeural",
        "alt_voice": "it-IT-DiegoNeural",
        "stt_locales": ("it-IT", "en-IN"),
        "native_script": True,
        "aliases": ("italian", "italiano", "it", "it-it"),
    },
    "french": {
        "code": "fr",
        "label": "French",
        "voice": "fr-FR-DeniseNeural",
        "alt_voice": "fr-FR-HenriNeural",
        "stt_locales": ("fr-FR", "en-IN"),
        "native_script": True,
        "aliases": ("french", "francais", "français", "fr", "fr-fr"),
    },
}

_LANG_ALIAS_MAP: Dict[str, str] = {}
for _lk, _lv in LANGUAGE_PROFILES.items():
    _LANG_ALIAS_MAP[_lk] = _lk
    _LANG_ALIAS_MAP[_lv["label"].lower()] = _lk
    for _al in _lv["aliases"]:
        _LANG_ALIAS_MAP[_al.lower()] = _lk

_JAPANESE_SCRIPT_RE = re.compile(r"[\u3040-\u30FF\u4E00-\u9FFF]")

def resolve_language_key(name: str) -> Optional[str]:
    if not name:
        return None
    cleaned = re.sub(r"\s+", " ", name.strip().lower())
    return _LANG_ALIAS_MAP.get(cleaned)

def detect_language_switch(text: str) -> Optional[Tuple[str, bool]]:
    if not text:
        return None
    low = re.sub(r"\s+", " ", text.lower()).strip(" .!?")
    alias_alt = "|".join(re.escape(a) for a in sorted(_LANG_ALIAS_MAP.keys(), key=len, reverse=True))

    if re.search(r"\b(?:reset|switch\s+back|back\s+to)\s+(?:to\s+)?(?:the\s+)?(?:language|voice|english|hinglish|default)\b", low):
        return "english", False

    m_en = re.search(
        rf"\b(?:speak|talk|reply|respond|chat|answer|switch|change\s+language)\s+(?:to\s+me\s+|with\s+me\s+)?(?:in|to)\s+(?P<lang>{alias_alt})\b",
        low,
    )
    if m_en:
        key = resolve_language_key(m_en.group("lang"))
        if key:
            use_male = bool(re.search(r"\b(?:male|man|boy|madhur|conrad|keita|diego|henri|andrew)\b", low))
            return key, use_male

    m_hi = re.search(
        rf"\b(?P<lang>{alias_alt})\s+(?:mein|me|main)\s+(?:baat\s+karo|baat\s+kar|bol|bolo|jawab\s+do|reply\s+karo|sunao)\b",
        low,
    )
    if m_hi:
        key = resolve_language_key(m_hi.group("lang"))
        if key:
            use_male = bool(re.search(r"\b(?:male|man|ladka|madhur|conrad|keita|diego|henri|andrew)\b", low))
            return key, use_male

    return None

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

_HINDI_WORD_MAP = {
    "इनोवा": "nova",
    "नोवा": "nova",
    "नौवा": "nova",
    "हे": "hey",
    "हाय": "hi",
    "हेलो": "hello",
    "ओके": "ok",
    "बॉस": "boss",
    "चलाओ": "chalao",
    "चला": "chala",
    "लगाओ": "lagao",
    "लगा": "laga",
    "खोलो": "kholo",
    "बंद": "band",
    "करो": "karo",
    "कर": "kar",
    "है": "hai",
    "हैं": "hain",
    "क्या": "kya",
    "कैसे": "kaise",
    "क्यों": "kyun",
    "मेरा": "mera",
    "मेरी": "meri",
    "मुझे": "mujhe",
    "यह": "yeh",
    "ये": "ye",
    "वो": "wo",
    "और": "aur",
    "पर": "par",
    "पे": "pe",
    "में": "mein",
    "से": "se",
    "का": "ka",
    "की": "ki",
    "के": "ke",
    "गुडबाय": "goodbye",
    "बाय": "bye",
    "अलविदा": "alvida",
    "रुको": "ruko",
    "स्टॉप": "stop",
}

_DEV_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f",
}
_DEV_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
}
_DEV_MATRAS = {
    "ा": "a", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
    "ं": "n", "ँ": "n", "ः": "h",
}
_HALANT = "्"

def transliterate_devanagari_to_roman(text: str) -> str:
    if not text or not _DEVANAGARI_RE.search(text):
        return text

    out_words: List[str] = []
    for word in text.split():
        clean_w = word.strip("।,!?.;:")
        punct = word[len(clean_w):] if len(clean_w) < len(word) else ""
        if clean_w in _HINDI_WORD_MAP:
            out_words.append(_HINDI_WORD_MAP[clean_w] + punct)
            continue
        if not _DEVANAGARI_RE.search(word):
            out_words.append(word)
            continue

        buf: List[str] = []
        i = 0
        n = len(word)
        while i < n:
            ch = word[i]
            if ch in _DEV_CONSONANTS:
                buf.append(_DEV_CONSONANTS[ch])
                nxt = word[i + 1] if i + 1 < n else ""
                if nxt == _HALANT:
                    i += 2
                    continue
                if nxt in _DEV_MATRAS:
                    buf.append(_DEV_MATRAS[nxt])
                    i += 2
                    continue
                if nxt and _DEVANAGARI_RE.match(nxt):
                    buf.append("a")
                i += 1
            elif ch in _DEV_VOWELS:
                buf.append(_DEV_VOWELS[ch])
                i += 1
            elif ch in _DEV_MATRAS:
                buf.append(_DEV_MATRAS[ch])
                i += 1
            elif ch in (_HALANT, "़"):
                i += 1
            elif ch == "।":
                buf.append(".")
                i += 1
            else:
                buf.append(ch)
                i += 1
        out_words.append("".join(buf))
    return " ".join(out_words)

def _normalize_pronunciation(text: str) -> str:
    out = re.sub(r"\btechno\s+gamerz\b", "Techno Gamers", text, flags=re.IGNORECASE)
    out = re.sub(r"\bgamerz\b", "gamers", out, flags=re.IGNORECASE)
    out = re.sub(r"\bN\.?\s*O\.?\s*V\.?\s*A\.?(?=\s|$|[,.!?;:])", "Nova", out, flags=re.IGNORECASE)
    out = re.sub(r"\bNOVA\b", "Nova", out)
    out = re.sub(r"\bOTT\b", "O T T", out)
    out = re.sub(r"\bWi[\s-]?Fi\b", "WiFi", out, flags=re.IGNORECASE)
    out = re.sub(r"\bURLs?\b", lambda m: "U R Ls" if m.group(0).lower().endswith("s") else "U R L", out)
    out = re.sub(r"\bAPIs?\b", lambda m: "A P Is" if m.group(0).lower().endswith("s") else "A P I", out)
    out = re.sub(r"\bA\.I\.(?=\s|$|[,.!?;:])", "AI", out)
    out = re.sub(r"\bP\.C\.(?=\s|$|[,.!?;:])", "PC", out)
    out = re.sub(r"\bU\.I\.(?=\s|$|[,.!?;:])", "UI", out)
    out = re.sub(r"\bI\.D\.(?=\s|$|[,.!?;:])", "ID", out)
    return out

def _normalize_units_and_numbers(text: str, lang_key: str) -> str:
    out = text
    if lang_key in ("english", "english_us", "hindi"):
        out = re.sub(r"(\d+)\s*%", r"\1 percent", out)
        out = re.sub(r"(\d+)\s*(?:°C|deg(?:rees)?\s*C)\b", r"\1 degrees Celsius", out, flags=re.IGNORECASE)
        out = re.sub(r"(\d+)\s*km/h\b", r"\1 kilometers per hour", out, flags=re.IGNORECASE)
        out = re.sub(r"(\d+)\s*(GB|MB|KB|TB|Hz|kHz|ms|fps)\b", r"\1 \2", out)
    else:
        out = re.sub(r"(\d+)\s*(GB|MB|KB|TB|Hz|kHz|ms|fps|%)", r"\1 \2", out)
    return out

def normalize_for_tts(text: str, lang_key: str = "english") -> str:
    if not text:
        return ""
    has_code = "```" in text
    has_audit_list = bool(re.search(r"(?im)^###\s*(?:Issues\s+Found|Confirmed\s+Errors|Better\s+Alternatives|Doc\s*/\s*Grammar\s+Issues)\b", text))
    cleaned = re.sub(r"```[\s\S]*?```", " ", text)
    if has_audit_list:
        bullet_count = len(re.findall(r"(?m)^\s*(?:[-*•]|\d+\.)\s+", cleaned))
        if bullet_count >= 3:
            return "Review complete hai, Boss. Errors aur suggestions HUD mein list kar diye hain."
    cleaned = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = cleaned.replace("`", "").replace("**", "").replace("*", "").replace("#", "").replace("_", " ")
    cleaned = re.sub(r"\|[-:\s]+\|", " ", cleaned)
    cleaned = cleaned.replace("|", ", ")
    cleaned = _normalize_units_and_numbers(cleaned, lang_key)
    cleaned = _normalize_pronunciation(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if has_code and len(cleaned) < 18:
        return "Code ready hai, Boss. HUD mein copy button ke saath display kar diya hai."
    return cleaned

def _clean_text_for_speech(text: str, lang_key: str = "english") -> str:
    return normalize_for_tts(text, lang_key=lang_key)

class AudioEngine:

    def __init__(self, voice: str = DEFAULT_TTS_VOICE) -> None:
        self.voice = voice
        self.active_language: str = "english"
        self.voice_override: Optional[str] = None
        self.temp_dir = AUDIO_TEMP_DIR
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self._sweep_stale_temp_files()

        self._mixer_lock = threading.Lock()
        self.mic_lock = threading.Lock()
        self._pa_lock = threading.RLock()
        self._mic_cache: Optional[List[Dict[str, Any]]] = None
        self._mic_cache_ts: float = 0.0

        self._tts_queue: "queue.Queue[Optional[Tuple[int, str, bool, Optional[Callable[[], None]]]]]" = queue.Queue()
        self._gen_lock = threading.Lock()
        self._generation: int = 0
        self._speaking_event = threading.Event()
        self._paused_event = threading.Event()
        self._shutdown_event = threading.Event()
        self._speech_enabled = threading.Event()
        self._speech_enabled.set()
        self._silent_mode = threading.Event()
        self._tts_thread: Optional[threading.Thread] = None
        self._offline_engine: Any = None
        self._current_file: Optional[Path] = None

        env_mic = os.getenv("NOVA_MIC_INDEX", "").strip()
        self.selected_mic_index: Optional[int] = int(env_mic) if env_mic.isdigit() else None
        self.last_spoken_text: str = ""
        self.last_error: Optional[str] = None

        self._init_mixer()
        self._start_tts_worker()

    def _sweep_stale_temp_files(self) -> None:
        try:
            for item in self.temp_dir.glob("nova_tts_*.mp3"):
                try:
                    item.unlink(missing_ok=True)
                except OSError:
                    pass
        except Exception as exc:
            event_bus.log("WARNING", "audio_engine", "Failed sweeping stale temp audio", exc)

    def _init_mixer(self) -> bool:
        if pygame is None:
            return False
        with self._mixer_lock:
            try:
                if not pygame.mixer.get_init():
                    pygame.mixer.init()
                return True
            except Exception as exc:
                self.last_error = f"pygame mixer init failed: {exc}"
                event_bus.log("ERROR", "audio_engine", "pygame mixer init failed", exc)
                return False

    def _safe_mixer_unload(self) -> None:
        if pygame is None:
            return
        with self._mixer_lock:
            try:
                if pygame.mixer.get_init():
                    pygame.mixer.music.stop()
            except Exception as exc:
                event_bus.log("WARNING", "audio_engine", "mixer stop error", exc)
            try:
                if pygame.mixer.get_init():
                    pygame.mixer.music.unload()
            except Exception as exc:
                event_bus.log("WARNING", "audio_engine", "mixer unload error", exc)
        time.sleep(0.08)

    def _is_cancelled(self, gen: int) -> bool:
        with self._gen_lock:
            return self._shutdown_event.is_set() or gen != self._generation

    def _safe_mixer_load(self, path: Path, gen: int, retries: int = 10, delay: float = 0.08) -> bool:
        if pygame is None:
            return False
        self._safe_mixer_unload()
        for attempt in range(retries):
            if self._is_cancelled(gen):
                return False
            try:
                with self._mixer_lock:
                    if not pygame.mixer.get_init():
                        pygame.mixer.init()
                    pygame.mixer.music.load(str(path))
                return True
            except Exception as exc:
                if attempt == retries - 1:
                    event_bus.log("ERROR", "audio_engine", f"Failed loading TTS file {path.name}", exc)
                time.sleep(delay)
        return False

    def _safe_remove(self, path: Optional[Path], retries: int = 10, delay: float = 0.08) -> None:
        if path is None:
            return
        for _ in range(retries):
            try:
                if path.exists():
                    path.unlink()
                return
            except OSError:
                time.sleep(delay)
        event_bus.log("WARNING", "audio_engine", f"Temp audio file still locked after retries: {path.name}")

    def _start_tts_worker(self) -> None:
        if self._tts_thread and self._tts_thread.is_alive():
            return
        self._tts_thread = threading.Thread(
            target=self._tts_worker_loop,
            daemon=True,
            name="NOVA_TTS_Worker",
        )
        self._tts_thread.start()

    def _get_offline_engine(self) -> Any:
        if pyttsx3 is None:
            return None
        if self._offline_engine is None:
            try:
                engine = pyttsx3.init()
                voices = engine.getProperty("voices") or []
                for v in voices:
                    vname = (getattr(v, "name", "") or "").lower()
                    if "india" in vname or "heera" in vname or "neerja" in vname or "zira" in vname:
                        engine.setProperty("voice", v.id)
                        break
                engine.setProperty("rate", 185)
                self._offline_engine = engine
            except Exception as exc:
                event_bus.log("ERROR", "audio_engine", "Offline pyttsx3 init failed", exc)
                self._offline_engine = False
        return self._offline_engine if self._offline_engine is not False else None

    def set_language(self, lang_key: str, *, use_alt_voice: bool = False) -> Dict[str, Any]:
        resolved = resolve_language_key(lang_key) or "english"
        profile = LANGUAGE_PROFILES[resolved]
        self.active_language = resolved
        self.voice_override = profile["alt_voice"] if use_alt_voice else profile["voice"]
        self.voice = self.voice_override
        event_bus.log(
            "INFO",
            "audio_engine",
            f"Language switched to {profile['label']} (voice={self.voice}, stt={profile['stt_locales']}).",
        )
        event_bus.emit("language", self.get_language_state())
        return self.get_language_state()

    def get_stt_locales(self) -> Tuple[str, ...]:
        profile = LANGUAGE_PROFILES.get(self.active_language, LANGUAGE_PROFILES["english"])
        return tuple(profile["stt_locales"])

    def get_language_state(self) -> Dict[str, Any]:
        profile = LANGUAGE_PROFILES.get(self.active_language, LANGUAGE_PROFILES["english"])
        return {
            "language": self.active_language,
            "code": profile["code"],
            "label": profile["label"],
            "voice": self.voice,
            "stt_locales": list(profile["stt_locales"]),
            "native_script": bool(profile["native_script"]),
        }

    def _is_hinglish_or_hindi(self, text: str) -> bool:
        if _DEVANAGARI_RE.search(text):
            return True
        tokens = re.findall(r"[a-zA-Z]+", text.lower())
        if not tokens:
            return False
        if any(t in _HINGLISH_STRONG_MARKERS for t in tokens):
            return True
        hits = sum(1 for t in tokens if t in _HINGLISH_MARKERS)
        return hits >= 2

    def _select_effective_voice(self, spoken_text: str) -> str:
        if _JAPANESE_SCRIPT_RE.search(spoken_text):
            return LANGUAGE_PROFILES["japanese"]["voice"]
        if self.active_language in ("english", "hindi"):
            if _DEVANAGARI_RE.search(spoken_text):
                return TTS_VOICE_HI_IN
            if self._is_hinglish_or_hindi(spoken_text):
                return TTS_VOICE_HI_IN
            return TTS_VOICE_EN_IN
        return self.voice

    async def _synthesize_edge_tts(self, text: str, output_path: Path, voice: Optional[str] = None) -> None:
        if edge_tts is None:
            raise RuntimeError("edge-tts package is not installed")
        target_voice = voice or self.voice
        communicate = edge_tts.Communicate(text, target_voice, rate=TTS_RATE, pitch=TTS_PITCH)
        await communicate.save(str(output_path))

    def _play_offline_fallback(self, text: str) -> None:
        engine = self._get_offline_engine()
        if not engine:
            event_bus.log("ERROR", "audio_engine", "Both edge-tts and offline pyttsx3 failed; speech skipped.")
            return
        try:
            event_bus.log("WARNING", "audio_engine", "Using offline pyttsx3 fallback voice.")
            engine.say(text)
            engine.runAndWait()
        except Exception as exc:
            event_bus.log("ERROR", "audio_engine", "Offline pyttsx3 playback failed", exc)

    def _build_audio_envelope(self, path: Path, bin_ms: int = 50) -> Optional[List[float]]:
        if pygame is None:
            return None
        try:
            import numpy as _np

            with self._mixer_lock:
                init_info = pygame.mixer.get_init()
            if not init_info:
                return None
            sample_rate, fmt, channels = init_info
            snd = pygame.mixer.Sound(str(path))
            raw = snd.get_raw()
            if not raw:
                return None
            if abs(fmt) == 16:
                arr = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32) / 32768.0
            elif abs(fmt) == 32:
                arr = _np.frombuffer(raw, dtype=_np.float32)
            else:
                return None
            if channels > 1:
                usable = (arr.size // channels) * channels
                arr = arr[:usable].reshape(-1, channels).mean(axis=1)
            step = max(1, int(sample_rate * (bin_ms / 1000.0)))
            bins: List[float] = []
            for start in range(0, arr.size, step):
                chunk = arr[start : start + step]
                if chunk.size == 0:
                    continue
                rms = float(_np.sqrt(_np.mean(chunk * chunk)))
                bins.append(min(1.0, rms * 3.8))
            peak = max(bins) if bins else 0.0
            if peak > 0.05:
                scale = 0.95 / peak
                bins = [min(1.0, round(v * scale, 3)) for v in bins]
            return bins if bins else None
        except Exception:
            return None

    def set_silent_mode(self, enabled: bool) -> None:
        if enabled:
            self._silent_mode.set()
            self.stop_speaking(silent=True)
            event_bus.emit_audio_level("tts", 0.0)
        else:
            self._silent_mode.clear()

    def is_silent_mode(self) -> bool:
        return self._silent_mode.is_set()

    def _speak_once(self, gen: int, text: str, save: bool = True) -> None:
        if self._silent_mode.is_set():
            return
        spoken = _clean_text_for_speech(text, lang_key=self.active_language)
        if not spoken or self._is_cancelled(gen):
            return
        if save:
            self.last_spoken_text = spoken

        effective_voice = self._select_effective_voice(spoken)
        self._paused_event.clear()
        self._speaking_event.set()
        event_bus.set_state("speaking", f"Speaking ({effective_voice})...")

        tmp_path = self.temp_dir / f"nova_tts_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}.mp3"
        self._current_file = tmp_path

        try:
            if edge_tts is not None and pygame is not None:
                asyncio.run(self._synthesize_edge_tts(spoken, tmp_path, voice=effective_voice))

                if self._is_cancelled(gen):
                    return

                if not tmp_path.exists() or tmp_path.stat().st_size == 0:
                    raise RuntimeError("edge-tts produced an empty audio file")

                if not self._safe_mixer_load(tmp_path, gen):
                    if self._is_cancelled(gen):
                        return
                    raise RuntimeError(f"pygame-ce could not load {tmp_path.name}")

                if self._is_cancelled(gen):
                    return

                envelope = self._build_audio_envelope(tmp_path, bin_ms=50)
                with self._mixer_lock:
                    pygame.mixer.music.play()

                clock = pygame.time.Clock()
                last_level_emit = 0.0
                play_t0 = time.monotonic()
                while not self._is_cancelled(gen):
                    if self._paused_event.is_set():
                        event_bus.emit_audio_level("tts", 0.0)
                        clock.tick(20)
                        continue
                    with self._mixer_lock:
                        busy = pygame.mixer.get_init() and pygame.mixer.music.get_busy()
                        pos_ms = pygame.mixer.music.get_pos() if busy else -1
                    if not busy:
                        break
                    now_m = time.monotonic()
                    if now_m - last_level_emit >= 0.055:
                        last_level_emit = now_m
                        if envelope and pos_ms >= 0:
                            idx = min(len(envelope) - 1, pos_ms // 50)
                            lvl = envelope[idx]
                        else:
                            t = now_m - play_t0
                            lvl = 0.18 + 0.62 * abs(math.sin(t * 7.5)) * (0.6 + 0.4 * abs(math.sin(t * 2.9)))
                        event_bus.emit_audio_level("tts", lvl)
                    if sys.platform == "win32":
                        try:
                            import ctypes

                            if ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000:
                                self.stop(silent=True)
                                break
                        except Exception:
                            pass
                    clock.tick(25)
            else:
                self._play_offline_fallback(spoken)
        except Exception as exc:
            self.last_error = f"TTS error: {exc}"
            event_bus.log("ERROR", "audio_engine", f"edge-tts/pygame playback failed ({self.voice})", exc)
            if not self._is_cancelled(gen):
                self._play_offline_fallback(spoken)
        finally:
            event_bus.emit_audio_level("tts", 0.0)
            self._safe_mixer_unload()
            self._safe_remove(tmp_path)
            self._current_file = None
            self._paused_event.clear()
            self._speaking_event.clear()
            if not self._shutdown_event.is_set():
                if event_bus.state == "speaking":
                    event_bus.set_state("idle", "Standing by")

    def _tts_worker_loop(self) -> None:
        while not self._shutdown_event.is_set():
            try:
                item = self._tts_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if item is None:
                self._tts_queue.task_done()
                break
            gen, text, save, on_done = item
            try:
                if not self._is_cancelled(gen):
                    self._speak_once(gen, text, save=save)
            except Exception as exc:
                event_bus.log("ERROR", "audio_engine", "Unexpected TTS worker failure", exc)
            finally:
                if on_done is not None:
                    try:
                        on_done()
                    except Exception as cb_exc:
                        event_bus.log("WARNING", "audio_engine", "TTS on_done callback failed", cb_exc)
                self._tts_queue.task_done()

    def set_speech_enabled(self, enabled: bool) -> bool:
        if enabled:
            self._speech_enabled.set()
        else:
            self._speech_enabled.clear()
        return self._speech_enabled.is_set()

    def is_speech_enabled(self) -> bool:
        return self._speech_enabled.is_set()

    def is_speaking(self) -> bool:
        return self._speaking_event.is_set()

    def is_paused(self) -> bool:
        return self._paused_event.is_set()

    def pause(self) -> bool:
        if not self._speaking_event.is_set() or self._paused_event.is_set():
            return False
        self._paused_event.set()
        if pygame is not None:
            with self._mixer_lock:
                try:
                    if pygame.mixer.get_init():
                        pygame.mixer.music.pause()
                except Exception as exc:
                    event_bus.log("WARNING", "audio_engine", "mixer pause error", exc)
        event_bus.emit_audio_level("tts", 0.0)
        event_bus.log("INFO", "audio_engine", "Speech paused for barge-in.")
        event_bus.set_state("listening", "Paused — listening...")
        return True

    def resume(self) -> bool:
        if not self._speaking_event.is_set() or not self._paused_event.is_set():
            return False
        self._paused_event.clear()
        if pygame is not None:
            with self._mixer_lock:
                try:
                    if pygame.mixer.get_init():
                        pygame.mixer.music.unpause()
                except Exception as exc:
                    event_bus.log("WARNING", "audio_engine", "mixer unpause error", exc)
        event_bus.log("INFO", "audio_engine", "No barge-in command; resuming speech.")
        event_bus.set_state("speaking", f"Speaking ({self.voice})...")
        return True

    def stop(self, silent: bool = False) -> None:
        self.stop_speaking(silent=silent)

    def cancel_active(self, silent: bool = True) -> None:
        self.stop_speaking(silent=silent)
        event_bus.emit_audio_level("tts", 0.0)

    def repeat_last(self, *, interrupt: bool = True) -> bool:
        last_txt = (self.last_spoken_text or "").strip()
        if not last_txt:
            return False
        self.speak(last_txt, save=False, interrupt=interrupt)
        return True

    def speak(
        self,
        text: str,
        *,
        save: bool = True,
        block: bool = False,
        interrupt: bool = False,
        on_done: Optional[Callable[[], None]] = None,
    ) -> None:
        if self._shutdown_event.is_set() or self._silent_mode.is_set() or not text or not text.strip():
            if on_done is not None:
                try:
                    on_done()
                except Exception:
                    pass
            return
        if interrupt:
            self.stop_speaking(silent=True)

        with self._gen_lock:
            gen = self._generation

        if block:
            done_evt = threading.Event()

            def _finish() -> None:
                if on_done:
                    on_done()
                done_evt.set()

            self._tts_queue.put((gen, text, save, _finish))
            done_evt.wait(timeout=120)
        else:
            self._tts_queue.put((gen, text, save, on_done))

    def stop_speaking(self, silent: bool = False) -> None:
        self._paused_event.clear()
        with self._gen_lock:
            self._generation += 1
        while True:
            try:
                item = self._tts_queue.get_nowait()
                self._tts_queue.task_done()
                if item is None:
                    break
            except queue.Empty:
                break

        self._safe_mixer_unload()
        if self._offline_engine and self._offline_engine is not False:
            try:
                self._offline_engine.stop()
            except Exception:
                pass
        event_bus.emit_audio_level("tts", 0.0)
        self._speaking_event.clear()
        if not silent:
            event_bus.log("INFO", "audio_engine", "Speech stopped by user.")
            if event_bus.state in ("speaking", "listening"):
                event_bus.set_state("idle", "Speech stopped")

    def list_microphones(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        now = time.time()
        with self._pa_lock:
            if not force_refresh and self._mic_cache is not None and (now - self._mic_cache_ts) < 30.0:
                return list(self._mic_cache)

            devices: List[Dict[str, Any]] = []
            pa_mod = pyaudiowpatch
            if pa_mod is None:
                try:
                    import pyaudio

                    pa_mod = pyaudio
                except Exception as exc:
                    event_bus.log("ERROR", "audio_engine", "No PyAudio backend available to list mics", exc)
                    return devices

            pa = None
            try:
                pa = pa_mod.PyAudio()
                default_idx: Optional[int] = None
                try:
                    default_info = pa.get_default_input_device_info()
                    default_idx = int(default_info.get("index"))
                except Exception:
                    default_idx = None

                count = pa.get_device_count()
                for idx in range(count):
                    try:
                        info = pa.get_device_info_by_index(idx)
                    except Exception:
                        continue
                    if info.get("maxInputChannels", 0) <= 0:
                        continue
                    name = str(info.get("name", f"Device {idx}"))
                    if "[loopback]" in name.lower():
                        continue
                    devices.append(
                        {
                            "index": idx,
                            "name": name,
                            "channels": int(info.get("maxInputChannels", 0)),
                            "sample_rate": int(info.get("defaultSampleRate", 44100)),
                            "is_default": (idx == default_idx),
                        }
                    )
                self._mic_cache = list(devices)
                self._mic_cache_ts = now
            except Exception as exc:
                self.last_error = f"Mic enumeration failed: {exc}"
                event_bus.log("ERROR", "audio_engine", "Failed enumerating microphones", exc)
            finally:
                if pa is not None:
                    try:
                        pa.terminate()
                    except Exception:
                        pass
            return devices

    def set_microphone(self, device_index: Optional[int]) -> Dict[str, Any]:
        if device_index is not None:
            valid = {d["index"] for d in self.list_microphones()}
            if device_index not in valid:
                msg = f"Microphone index {device_index} not found or is a loopback device."
                event_bus.log("WARNING", "audio_engine", msg)
                return {"ok": False, "error": msg, "selected": self.selected_mic_index}
        self.selected_mic_index = device_index
        label = "auto-default" if device_index is None else f"index {device_index}"
        event_bus.log("INFO", "audio_engine", f"Microphone set to {label}.")
        return {"ok": True, "selected": self.selected_mic_index}

    def _candidate_mic_indices(self) -> List[Optional[int]]:
        candidates: List[Optional[int]] = []
        if self.selected_mic_index is not None:
            candidates.append(self.selected_mic_index)
        candidates.append(None)
        mics = self.list_microphones()
        for mic in sorted(mics, key=lambda d: (not d["is_default"], "mapper" in d["name"].lower())):
            idx = mic["index"]
            if idx not in candidates:
                candidates.append(idx)
        return candidates

    def listen_once(
        self,
        *,
        timeout: float = 8.0,
        phrase_time_limit: float = 15.0,
        pause_threshold: float = 1.3,
        ambient_duration: float = 0.25,
        emit_state: bool = True,
        emit_transcript_events: bool = True,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        if self._shutdown_event.is_set() or (cancel_event and cancel_event.is_set()):
            return {"ok": False, "text": "", "language": "", "error": "cancelled"}

        if not self.mic_lock.acquire(timeout=1.5):
            return {"ok": False, "text": "", "language": "", "error": "Microphone busy"}

        recognizer = sr.Recognizer()
        recognizer.dynamic_energy_threshold = True
        recognizer.pause_threshold = pause_threshold
        recognizer.non_speaking_duration = min(0.55, pause_threshold * 0.45)

        audio = None
        last_err: Optional[str] = None
        used_mic: Optional[int] = None

        try:
            if emit_state:
                event_bus.set_state("listening", "Listening (en-IN / Hinglish)...")

            for mic_idx in self._candidate_mic_indices():
                if self._shutdown_event.is_set() or (cancel_event and cancel_event.is_set()):
                    return {"ok": False, "text": "", "language": "", "error": "cancelled"}
                try:
                    mic = sr.Microphone(device_index=mic_idx) if mic_idx is not None else sr.Microphone()
                    with self._pa_lock:
                        source_cm = mic.__enter__()
                    try:
                        if ambient_duration > 0:
                            recognizer.adjust_for_ambient_noise(source_cm, duration=ambient_duration)
                        audio = recognizer.listen(
                            source_cm,
                            timeout=timeout,
                            phrase_time_limit=phrase_time_limit,
                        )
                    finally:
                        with self._pa_lock:
                            mic.__exit__(None, None, None)
                    used_mic = mic_idx
                    last_err = None
                    break
                except sr.WaitTimeoutError:
                    return {"ok": False, "text": "", "language": "", "error": "timeout"}
                except Exception as exc:
                    last_err = f"mic({mic_idx}): {exc}"
                    event_bus.log("WARNING", "audio_engine", f"Mic attempt {mic_idx} failed, trying fallback", exc)
                    continue

            if audio is None:
                self.last_error = last_err or "No working microphone found"
                event_bus.log("ERROR", "audio_engine", f"Speech capture failed: {self.last_error}")
                return {"ok": False, "text": "", "language": "", "error": self.last_error}

            transcript = ""
            detected_lang = ""
            locales = self.get_stt_locales()
            for lang in locales:
                try:
                    res = recognizer.recognize_google(audio, language=lang)
                    if res and res.strip():
                        raw_text = res.strip()
                        if lang == "hi-IN" and _DEVANAGARI_RE.search(raw_text) and self.active_language != "hindi":
                            transcript = transliterate_devanagari_to_roman(raw_text)
                            detected_lang = "en-IN (from hi-IN)"
                        elif lang == "hi-IN" and _DEVANAGARI_RE.search(raw_text):
                            transcript = transliterate_devanagari_to_roman(raw_text)
                            detected_lang = "hi-IN (roman)"
                        else:
                            transcript = raw_text
                            detected_lang = lang
                        break
                except sr.UnknownValueError:
                    continue
                except sr.RequestError as req_exc:
                    last_err = f"Speech recognition API error ({lang}): {req_exc}"
                    event_bus.log("ERROR", "audio_engine", last_err)
                except Exception as rec_exc:
                    last_err = f"Recognition error ({lang}): {rec_exc}"
                    event_bus.log("WARNING", "audio_engine", last_err)

            if not transcript:
                return {"ok": False, "text": "", "language": "", "error": last_err or "no_speech"}

            if _DEVANAGARI_RE.search(transcript):
                transcript = transliterate_devanagari_to_roman(transcript)

            if emit_transcript_events:
                event_bus.emit_transcript(transcript, language=detected_lang, final=True)
            return {
                "ok": True,
                "text": transcript,
                "language": detected_lang,
                "mic_index": used_mic,
                "error": None,
            }
        finally:
            self.mic_lock.release()
            if emit_state and event_bus.state == "listening" and not self._shutdown_event.is_set():
                event_bus.set_state("idle", "Standing by")

    def test_tts(self, text: str = "Systems check complete. Nova voice engine online, Boss.") -> Dict[str, Any]:
        t0 = time.time()
        try:
            self.speak(text, save=False, block=True, interrupt=True)
            elapsed = round(time.time() - t0, 2)
            return {"ok": True, "voice": self.voice, "elapsed_s": elapsed, "temp_dir": str(self.temp_dir)}
        except Exception as exc:
            event_bus.log("ERROR", "audio_engine", "TTS smoke test failed", exc)
            return {"ok": False, "error": str(exc)}

    def shutdown(self) -> None:
        self._shutdown_event.set()
        self.stop_speaking(silent=True)
        try:
            self._tts_queue.put_nowait(None)
        except Exception:
            pass
        if self._tts_thread and self._tts_thread.is_alive():
            self._tts_thread.join(timeout=2.5)
        self._safe_mixer_unload()
        if pygame is not None:
            with self._mixer_lock:
                try:
                    if pygame.mixer.get_init():
                        pygame.mixer.quit()
                except Exception:
                    pass
        self._safe_remove(self._current_file)
        self._sweep_stale_temp_files()
        event_bus.log("INFO", "audio_engine", "Audio engine shut down cleanly.")

"""Isolated, crash-proof Hinglish voice engine (edge-tts + pygame-ce + PyAudioWPatch + SpeechRecognition)."""
from __future__ import annotations

import asyncio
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

# Ensure SpeechRecognition always binds PyAudioWPatch when available
try:
    import pyaudiowpatch  # type: ignore

    sys.modules["pyaudio"] = pyaudiowpatch
except Exception as _pa_exc:
    pyaudiowpatch = None  # type: ignore
    event_bus.log("WARNING", "audio_engine", "PyAudioWPatch import failed; falling back to default pyaudio", _pa_exc)

try:
    import edge_tts  # type: ignore
except Exception as _edge_exc:
    edge_tts = None  # type: ignore
    event_bus.log("WARNING", "audio_engine", "edge-tts unavailable; offline pyttsx3 fallback only", _edge_exc)

try:
    import pygame  # type: ignore
except Exception as _pg_exc:
    pygame = None  # type: ignore
    event_bus.log("WARNING", "audio_engine", "pygame-ce unavailable; offline pyttsx3 fallback only", _pg_exc)

try:
    import pyttsx3  # type: ignore
except Exception:
    pyttsx3 = None  # type: ignore

DEFAULT_TTS_VOICE = os.getenv("NOVA_TTS_VOICE", "en-IN-NeerjaNeural")
AUDIO_TEMP_DIR = Path(tempfile.gettempdir()) / "nova_audio"


_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

# Common Hinglish word overrides for clean readable transliteration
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
    """Converts any Devanagari STT fallback output into readable Roman Hinglish."""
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
                # Omit inherent trailing schwa 'a' at word end for natural Hinglish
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
    """Ensures edge-tts pronounces 'Nova' as a word and never spells N-O-V-A."""
    # N.O.V.A. / N.O.V.A / N O V A / standalone NOVA -> Nova
    out = re.sub(r"\bN\.?\s*O\.?\s*V\.?\s*A\.?(?=\s|$|[,.!?;:])", "Nova", text, flags=re.IGNORECASE)
    out = re.sub(r"\bNOVA\b", "Nova", out)
    # Strip stray dots in common acronyms so TTS flows smoothly
    out = re.sub(r"\bA\.I\.(?=\s|$|[,.!?;:])", "AI", out)
    out = re.sub(r"\bP\.C\.(?=\s|$|[,.!?;:])", "PC", out)
    out = re.sub(r"\bU\.I\.(?=\s|$|[,.!?;:])", "UI", out)
    out = re.sub(r"\bI\.D\.(?=\s|$|[,.!?;:])", "ID", out)
    return out


def _clean_text_for_speech(text: str) -> str:
    """Strips markdown syntax, normalizes acronyms, and prevents Devanagari spelling noise."""
    if not text:
        return ""
    # Replace fenced code blocks with a spoken placeholder
    cleaned = re.sub(r"```[\s\S]*?```", " Code block sent to the code drawer. ", text)
    # Strip inline markdown links [label](url) -> label
    cleaned = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", cleaned)
    # Strip bare URLs
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    # Strip markdown symbols
    cleaned = cleaned.replace("`", "").replace("**", "").replace("*", "").replace("#", "")
    # Collapse pipe-delimited table borders
    cleaned = re.sub(r"\|[-:\s]+\|", " ", cleaned)
    cleaned = cleaned.replace("|", ", ")
    # Normalize pronunciation ("N.O.V.A." -> "Nova")
    cleaned = _normalize_pronunciation(cleaned)
    # Collapse whitespace
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


class AudioEngine:
    """Dedicated-thread TTS playback and lock-safe Hinglish STT engine."""

    def __init__(self, voice: str = DEFAULT_TTS_VOICE) -> None:
        self.voice = voice
        self.temp_dir = AUDIO_TEMP_DIR
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self._sweep_stale_temp_files()

        # Shared locks to guarantee zero race between TTS, mixer, mic, and PortAudio
        self._mixer_lock = threading.Lock()
        self.mic_lock = threading.Lock()
        self._pa_lock = threading.RLock()
        self._mic_cache: Optional[List[Dict[str, Any]]] = None
        self._mic_cache_ts: float = 0.0

        # Speech queue + cancel control (per-utterance generation prevents races)
        self._tts_queue: "queue.Queue[Optional[Tuple[int, str, bool, Optional[Callable[[], None]]]]]" = queue.Queue()
        self._gen_lock = threading.Lock()
        self._generation: int = 0
        self._speaking_event = threading.Event()
        self._shutdown_event = threading.Event()
        self._tts_thread: Optional[threading.Thread] = None
        self._offline_engine: Any = None
        self._current_file: Optional[Path] = None

        # Microphone configuration
        env_mic = os.getenv("NOVA_MIC_INDEX", "").strip()
        self.selected_mic_index: Optional[int] = int(env_mic) if env_mic.isdigit() else None
        self.last_spoken_text: str = ""
        self.last_error: Optional[str] = None

        self._init_mixer()
        self._start_tts_worker()

    # ------------------------------------------------------------------
    # Temp directory & pygame-ce safety helpers
    # ------------------------------------------------------------------
    def _sweep_stale_temp_files(self) -> None:
        """Removes leftover MP3 files from previous crashed sessions."""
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
        # Allow Windows kernel to release the MP3 file handle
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

    # ------------------------------------------------------------------
    # Dedicated TTS worker thread
    # ------------------------------------------------------------------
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

    async def _synthesize_edge_tts(self, text: str, output_path: Path) -> None:
        if edge_tts is None:
            raise RuntimeError("edge-tts package is not installed")
        communicate = edge_tts.Communicate(text, self.voice)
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

    def _speak_once(self, gen: int, text: str, save: bool = True) -> None:
        spoken = _clean_text_for_speech(text)
        if not spoken or self._is_cancelled(gen):
            return
        if save:
            self.last_spoken_text = spoken

        self._speaking_event.set()
        event_bus.set_state("speaking", "Speaking response...")

        tmp_path = self.temp_dir / f"nova_tts_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}.mp3"
        self._current_file = tmp_path

        try:
            if edge_tts is not None and pygame is not None:
                # Synthesize cleanly on an isolated event loop inside this worker thread
                asyncio.run(self._synthesize_edge_tts(spoken, tmp_path))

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

                with self._mixer_lock:
                    pygame.mixer.music.play()

                clock = pygame.time.Clock()
                while not self._is_cancelled(gen):
                    with self._mixer_lock:
                        busy = pygame.mixer.get_init() and pygame.mixer.music.get_busy()
                    if not busy:
                        break
                    # Check Escape key on Windows for hardware barge-in
                    if sys.platform == "win32":
                        try:
                            import ctypes

                            if ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000:
                                self.stop_speaking(silent=True)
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
            self._safe_mixer_unload()
            self._safe_remove(tmp_path)
            self._current_file = None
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

    # ------------------------------------------------------------------
    # Public TTS API
    # ------------------------------------------------------------------
    def is_speaking(self) -> bool:
        return self._speaking_event.is_set()

    def speak(
        self,
        text: str,
        *,
        save: bool = True,
        block: bool = False,
        interrupt: bool = False,
        on_done: Optional[Callable[[], None]] = None,
    ) -> None:
        """Queues text for TTS playback without blocking the UI or asyncio loop."""
        if self._shutdown_event.is_set() or not text or not text.strip():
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
        """Instant barge-in: halts active playback and drains any queued utterances."""
        with self._gen_lock:
            self._generation += 1
        # Drain queue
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
        self._speaking_event.clear()
        if not silent:
            event_bus.log("INFO", "audio_engine", "Speech interrupted by user.")
            if event_bus.state == "speaking":
                event_bus.set_state("idle", "Speech stopped")

    # ------------------------------------------------------------------
    # Microphone enumeration & Hinglish STT API
    # ------------------------------------------------------------------
    def list_microphones(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        """Lists valid input microphones, excluding WASAPI [Loopback] output mirrors.

        Thread-safe and cached (30s TTL) because PortAudio/PyAudioWPatch init/terminate
        is not safe to invoke concurrently across threads.
        """
        now = time.time()
        with self._pa_lock:
            if not force_refresh and self._mic_cache is not None and (now - self._mic_cache_ts) < 30.0:
                return list(self._mic_cache)

            devices: List[Dict[str, Any]] = []
            pa_mod = pyaudiowpatch
            if pa_mod is None:
                try:
                    import pyaudio  # type: ignore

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
        """Selects preferred microphone device index (None = auto/default)."""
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
        """Builds an ordered fallback list of valid non-loopback mic indices."""
        candidates: List[Optional[int]] = []
        if self.selected_mic_index is not None:
            candidates.append(self.selected_mic_index)
        candidates.append(None)  # System default
        mics = self.list_microphones()
        # Prefer default or real hardware mics over virtual mappers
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
        """Captures one utterance with PyAudioWPatch + SpeechRecognition (en-IN primary, hi-IN fallback)."""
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

            # Primary: en-IN (clean English/Roman script). Fallback: hi-IN transliterated to Roman.
            transcript = ""
            detected_lang = ""
            for lang in ("en-IN", "hi-IN"):
                try:
                    res = recognizer.recognize_google(audio, language=lang)
                    if res and res.strip():
                        raw_text = res.strip()
                        if lang == "hi-IN" and _DEVANAGARI_RE.search(raw_text):
                            transcript = transliterate_devanagari_to_roman(raw_text)
                            detected_lang = "en-IN (from hi-IN)"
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

            # Final guard: never leak raw Devanagari into transcript UI or chat log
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
        """Runs a synchronous TTS smoke test (synth + load + play + cleanup)."""
        t0 = time.time()
        try:
            self.speak(text, save=False, block=True, interrupt=True)
            elapsed = round(time.time() - t0, 2)
            return {"ok": True, "voice": self.voice, "elapsed_s": elapsed, "temp_dir": str(self.temp_dir)}
        except Exception as exc:
            event_bus.log("ERROR", "audio_engine", "TTS smoke test failed", exc)
            return {"ok": False, "error": str(exc)}

    def shutdown(self) -> None:
        """Gracefully stops TTS worker, unloads mixer, and sweeps temp files."""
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

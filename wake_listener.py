from __future__ import annotations

import os
import math
import re
import struct
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

import speech_recognition as sr

from audio_engine import AudioEngine, _DEVANAGARI_RE, transliterate_devanagari_to_roman
from nova_events import event_bus

WAKE_PATTERNS = (
    "good morning nova",
    "good afternoon nova",
    "good evening nova",
    "good night nova",
    "good morning innova",
    "good afternoon innova",
    "good evening innova",
    "good night innova",
    "good morning inova",
    "good evening inova",
    "good night inova",
    "hello nova",
    "hello innova",
    "hello inova",
    "hey innova",
    "hey inova",
    "hey enova",
    "hey nova",
    "hi nova",
    "hi innova",
    "hi inova",
    "ok nova",
    "ok innova",
    "okay nova",
    "okay innova",
    "namaste nova",
    "hey noah",
    "innova",
    "inova",
    "enova",
    "no va",
    "know va",
    "nova",
    "noah",
    "nava",
    "nowa",
    "noba",
    "इनोवा",
    "नोवा",
)

_WAKE_STRIP_RE = re.compile(
    r"(?:^|[\s,]+)(?:" + "|".join(re.escape(p) for p in sorted(WAKE_PATTERNS, key=len, reverse=True)) + r")(?:[\s,.:!?-]+|$)",
    flags=re.IGNORECASE,
)

EXIT_WAKE_PATTERNS = (
    "goodbye nova",
    "good bye nova",
    "bye nova",
    "shutdown nova",
    "shut down nova",
    "exit nova",
    "quit nova",
    "goodbye innova",
    "bye innova",
    "shutdown innova",
)

_GREETING_REPLIES = (
    (("good morning nova", "good morning innova", "good morning inova"), "Good morning, Boss."),
    (("good afternoon nova", "good afternoon innova"), "Good afternoon, Boss."),
    (("good evening nova", "good evening innova", "good evening inova"), "Good evening, Boss."),
    (("good night nova", "good night innova", "good night inova"), "Good night, Boss."),
    (("hello nova", "hello innova", "hello inova", "hi nova", "hi innova", "hi inova"), "Hello, Boss."),
    (("namaste nova",), "Namaste, Boss."),
)

def match_greeting_reply(text: str) -> Optional[str]:
    low = re.sub(r"[^\w\s]", "", text.lower()).strip()
    low = re.sub(r"\s+", " ", low)
    for phrases, reply in _GREETING_REPLIES:
        if any(phrase in low for phrase in phrases):
            return reply
    return None

HARD_STOP_PATTERNS = (
    "stop nova",
    "nova stop",
    "stop innova",
    "stop inova",
    "stop speaking",
    "stop talking",
    "quiet nova",
    "be quiet",
    "shut up",
    "chup ho ja",
    "chup",
    "ruko nova",
    "ruko",
    "bas karo",
    "bas",
)

SLEEP_PHRASES = (
    "stop listening",
    "go to sleep",
    "sleep mode",
    "sunna band karo",
    "so jao",
)

SLEEP_CONFIRMATION = "Going to sleep, Boss. Say Nova when you need me."

REPEAT_PHRASES = (
    "repeat",
    "repeat that",
    "repeat last",
    "repeat last answer",
    "repeat please",
    "say that again",
    "say again",
    "phir se bolo",
    "phir se bol",
    "phir se batao",
    "fir se bolo",
    "fir se bol",
    "dobara bolo",
    "dobara batao",
    "ek baar aur bolo",
)

CANCEL_PHRASES = (
    "cancel",
    "cancel search",
    "cancel that",
    "cancel it",
    "cancel request",
    "stop search",
    "abort search",
    "never mind",
    "nevermind",
    "chhod do",
    "chhodo",
    "chod do",
    "rehne do",
    "rehnde",
    "ruk jao",
    "ruk ja",
    "leave it",
    "forget it",
)

def match_repeat_phrase(text: str) -> bool:
    clean = re.sub(r"[^\w\s]", " ", (text or "").lower())
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return False
    clean = re.sub(r"^(?:hey\s+|ok\s+|okay\s+|hi\s+|hello\s+)?(?:nova|innova|inova|noah)\s+", "", clean).strip()
    clean = re.sub(r"\s+(?:please|pls|boss|yaar|bhai)$", "", clean).strip()
    return clean in REPEAT_PHRASES

def match_cancel_phrase(text: str) -> bool:
    clean = re.sub(r"[^\w\s]", " ", (text or "").lower())
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return False
    clean = re.sub(r"^(?:hey\s+|ok\s+|okay\s+|hi\s+|hello\s+)?(?:nova|innova|inova|noah)\s+", "", clean).strip()
    clean = re.sub(r"\s+(?:please|pls|boss|yaar|bhai)$", "", clean).strip()
    return clean in CANCEL_PHRASES

def match_sleep_phrase(text: str) -> bool:
    clean = re.sub(r"[^\w\s]", " ", (text or "").lower())
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return False
    clean = re.sub(r"^(?:hey\s+|ok\s+|okay\s+|hi\s+|hello\s+)?(?:nova|innova|inova|noah)\s+", "", clean).strip()
    if clean in SLEEP_PHRASES:
        return True
    if any(clean.startswith(p) and len(clean.split()) <= len(p.split()) + 2 for p in SLEEP_PHRASES):
        return True
    return False

def match_hard_stop(text: str) -> bool:
    clean = re.sub(r"[^\w\s]", "", text.lower()).strip()
    clean = re.sub(r"\s+", " ", clean)
    if not clean:
        return False
    if match_sleep_phrase(clean):
        return False
    if clean == "stop":
        return True
    if any(pat in clean for pat in HARD_STOP_PATTERNS):
        if len(clean.split()) <= 5:
            return True
    return False

def _clamp_buffer(seconds: float) -> float:
    return max(2.0, min(3.0, float(seconds)))

def _clamp_barge_in_buffer(seconds: float) -> float:
    return max(2.0, min(5.0, float(seconds)))

def _compute_pcm_rms_norm(buf: bytes) -> float:
    if not buf or len(buf) < 2:
        return 0.0
    usable = len(buf) - (len(buf) % 2)
    raw = buf[:usable]
    try:
        import numpy as _np

        samples = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32)
        if samples.size == 0:
            return 0.0
        rms = float(_np.sqrt(_np.mean(samples * samples)))
        return min(1.0, rms / 32768.0)
    except Exception:
        count = usable // 2
        if count <= 0:
            return 0.0
        total = 0.0
        for (val,) in struct.iter_unpack("<h", raw):
            total += float(val * val)
        return min(1.0, math.sqrt(total / count) / 32768.0)

class _LevelMeterStream:

    def __init__(
        self,
        stream: Any,
        *,
        is_muted_fn: Callable[[], bool],
        noise_gate: float = 0.018,
        gain_ceiling: float = 0.16,
        min_emit_interval: float = 0.055,
    ) -> None:
        self._stream = stream
        self._is_muted_fn = is_muted_fn
        self._noise_gate = noise_gate
        self._gain_ceiling = gain_ceiling
        self._min_emit_interval = min_emit_interval
        self._smoothed = 0.0
        self._last_emit = 0.0

    def read(self, size: int) -> bytes:
        data = self._stream.read(size)
        if self._is_muted_fn():
            return data
        now = time.monotonic()
        if now - self._last_emit < self._min_emit_interval:
            return data
        self._last_emit = now
        rms = _compute_pcm_rms_norm(data)
        if rms < self._noise_gate:
            gated = 0.0
        else:
            gated = min(1.0, (rms - self._noise_gate) / max(0.01, self._gain_ceiling))
        self._smoothed = (0.55 * self._smoothed) + (0.45 * gated)
        level = 0.0 if self._smoothed < 0.02 else self._smoothed
        event_bus.emit_audio_level("mic", level)
        return data

    def reset_level(self) -> None:
        self._smoothed = 0.0
        event_bus.emit_audio_level("mic", 0.0)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)

class WakeListener:

    def __init__(
        self,
        audio_engine: AudioEngine,
        on_command: Callable[[str, str], None],
        on_shutdown: Callable[[], None],
        *,
        post_wake_buffer_s: Optional[float] = None,
        barge_in_buffer_s: Optional[float] = None,
        session_timeout_s: Optional[float] = None,
        pause_threshold_s: float = 3.0,
        non_speaking_duration_s: float = 1.2,
        phrase_time_limit_s: float = 22.0,
    ) -> None:
        self.audio = audio_engine
        self.on_command = on_command
        self.on_shutdown = on_shutdown

        env_buf = os.getenv("NOVA_POST_WAKE_BUFFER_SECONDS", "").strip()
        raw_buf = post_wake_buffer_s if post_wake_buffer_s is not None else (float(env_buf) if env_buf else 2.5)
        self.post_wake_buffer_s: float = _clamp_buffer(raw_buf)

        env_barge = os.getenv("NOVA_BARGE_IN_BUFFER_SECONDS", "").strip()
        raw_barge = barge_in_buffer_s if barge_in_buffer_s is not None else (float(env_barge) if env_barge else 3.5)
        self.barge_in_buffer_s: float = _clamp_barge_in_buffer(raw_barge)

        env_sess = os.getenv("NOVA_ACTIVE_SESSION_SECONDS", "").strip()
        raw_sess = session_timeout_s if session_timeout_s is not None else (float(env_sess) if env_sess else 600.0)
        self.session_timeout_s: float = max(30.0, float(raw_sess))

        self.pause_threshold_s: float = max(2.0, min(4.0, float(pause_threshold_s)))
        self.non_speaking_duration_s: float = max(0.8, min(1.8, float(non_speaking_duration_s)))
        self.phrase_time_limit_s: float = max(15.0, min(30.0, float(phrase_time_limit_s)))

        self._stop_event = threading.Event()
        self._wake_enabled = threading.Event()
        self._ptt_event = threading.Event()
        self._session_lock = threading.Lock()
        self._session_expires_at: float = 0.0
        self._last_default_mic_name: str = ""
        self._last_mic_probe_ts: float = 0.0
        self._thread: Optional[threading.Thread] = None

    @property
    def current_mic_name(self) -> str:
        return self._last_default_mic_name or "Windows Default"

    def _query_default_mic_name(self, force: bool = False) -> Tuple[Optional[int], str]:
        now = time.monotonic()
        if not force and self._last_default_mic_name and (now - self._last_mic_probe_ts) < 5.0:
            return None, self._last_default_mic_name
        self._last_mic_probe_ts = now
        try:
            import pyaudiowpatch as _pa_mod

            with self.audio._pa_lock:
                pa = _pa_mod.PyAudio()
                try:
                    info = pa.get_default_input_device_info()
                    idx = int(info.get("index")) if info.get("index") is not None else None
                    name = str(info.get("name") or f"Device {idx}").strip()
                finally:
                    pa.terminate()
            if self._last_default_mic_name and name != self._last_default_mic_name:
                event_bus.log(
                    "INFO",
                    "wake_listener",
                    f"Windows default microphone switched: '{self._last_default_mic_name}' -> '{name}'.",
                )
                self.audio._mic_cache = None
                self.audio._mic_cache_ts = 0.0
                self.audio.selected_mic_index = None
            self._last_default_mic_name = name
            return idx, name
        except Exception:
            return None, self._last_default_mic_name or "Windows Default"

    @property
    def wake_enabled(self) -> bool:
        return self._wake_enabled.is_set()

    @property
    def session_active(self) -> bool:
        with self._session_lock:
            return self._session_expires_at > time.monotonic()

    @property
    def session_remaining_s(self) -> int:
        with self._session_lock:
            rem = self._session_expires_at - time.monotonic()
            return max(0, int(round(rem)))

    def _emit_session_state(self, active: bool, reason: str = "") -> None:
        event_bus.emit(
            "session",
            {
                "active": active,
                "remaining_s": self.session_remaining_s,
                "timeout_s": int(self.session_timeout_s),
                "reason": reason,
            },
        )

    def activate_session(self, reason: str = "wake") -> None:
        with self._session_lock:
            was_active = self._session_expires_at > time.monotonic()
            self._session_expires_at = time.monotonic() + self.session_timeout_s
        if not was_active:
            mins = round(self.session_timeout_s / 60.0, 1)
            event_bus.log(
                "INFO",
                "wake_listener",
                f"Active session unlocked for {mins:g} min (trigger={reason}). No wake word needed.",
            )
        self._emit_session_state(True, reason=reason)

    def touch_session(self, reason: str = "interaction") -> None:
        self.activate_session(reason=reason)

    def sleep_session(self, reason: str = "timeout") -> None:
        with self._session_lock:
            was_active = self._session_expires_at > 0.0
            self._session_expires_at = 0.0
        event_bus.emit_audio_level("mic", 0.0)
        if was_active or reason in ("stop_listening", "manual"):
            event_bus.log("INFO", "wake_listener", f"Returning to strict wake-word sleep mode ({reason}).")
            self._emit_session_state(False, reason=reason)
            if not self._stop_event.is_set():
                event_bus.set_state("idle", "Standing by")

    def get_session_state(self) -> Dict[str, Any]:
        return {
            "active": self.session_active,
            "remaining_s": self.session_remaining_s,
            "timeout_s": int(self.session_timeout_s),
            "post_wake_buffer_s": self.post_wake_buffer_s,
            "pause_threshold_s": self.pause_threshold_s,
            "non_speaking_duration_s": self.non_speaking_duration_s,
            "phrase_time_limit_s": self.phrase_time_limit_s,
        }

    def start(self, enable_wake: bool = True) -> None:
        if enable_wake:
            self._wake_enabled.set()
        else:
            self._wake_enabled.clear()
        if self._thread and self._thread.is_alive():
            return

        self.audio.selected_mic_index = None
        def_idx, def_name = self._query_default_mic_name(force=True)
        active_desc = f"default [{def_idx}] {def_name}" if def_idx is not None else def_name

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            daemon=True,
            name="NOVA_WakeListener",
        )
        self._thread.start()
        event_bus.log(
            "INFO",
            "wake_listener",
            (
                f"Wake listener online (wake_mode={'ON' if self.wake_enabled else 'OFF'}, "
                f"mic={active_desc}, buffer={self.post_wake_buffer_s:g}s, "
                f"pause={self.pause_threshold_s:g}s, non_speaking={self.non_speaking_duration_s:g}s, "
                f"phrase_limit={self.phrase_time_limit_s:g}s, session={int(self.session_timeout_s)}s)."
            ),
        )
        event_bus.emit("wake_mode", {"enabled": self.wake_enabled})
        self._emit_session_state(self.session_active, reason="startup")

    def set_wake_enabled(self, enabled: bool) -> bool:
        if enabled:
            self._wake_enabled.set()
            event_bus.log("INFO", "wake_listener", "Continuous wake-word listening ENABLED.")
        else:
            self._wake_enabled.clear()
            self.sleep_session(reason="wake_disabled")
            event_bus.log("INFO", "wake_listener", "Continuous wake-word listening PAUSED.")
        event_bus.emit("wake_mode", {"enabled": enabled})
        return enabled

    def trigger_push_to_talk(self) -> None:
        if self.audio.is_speaking():
            self.audio.stop_speaking(silent=True)
        self.activate_session(reason="push_to_talk")
        self._ptt_event.set()

    def _strip_wake_word(self, text: str) -> str:
        cleaned = _WAKE_STRIP_RE.sub(" ", text).strip(" ,.:!?-")
        return re.sub(r"\s+", " ", cleaned).strip()

    def _is_exit_wake(self, text: str) -> bool:
        clean = re.sub(r"[^\w\s]", "", text.lower()).strip()
        return any(phrase in clean for phrase in EXIT_WAKE_PATTERNS)

    def _is_wake(self, text: str) -> bool:
        low = text.lower()
        return any(
            re.search(rf"(?:^|\W){re.escape(pat)}(?:\W|$)", low) if pat.isascii() else (pat in low)
            for pat in WAKE_PATTERNS
        )

    def _listen_tolerant(
        self,
        *,
        timeout: float,
        phrase_time_limit: float,
        pause_threshold: float,
        non_speaking_duration: float,
        ambient_duration: float = 0.2,
        emit_state: bool = True,
        emit_transcript_events: bool = True,
    ) -> Dict[str, Any]:
        if self._stop_event.is_set() or self.audio._shutdown_event.is_set():
            return {"ok": False, "text": "", "language": "", "error": "cancelled"}

        if not self.audio.mic_lock.acquire(timeout=1.5):
            return {"ok": False, "text": "", "language": "", "error": "Microphone busy"}

        recognizer = sr.Recognizer()
        recognizer.dynamic_energy_threshold = True
        recognizer.pause_threshold = pause_threshold
        recognizer.non_speaking_duration = min(non_speaking_duration, pause_threshold - 0.1)

        audio = None
        last_err: Optional[str] = None
        used_mic: Optional[int] = None

        try:
            if emit_state:
                event_bus.set_state("listening", "Listening...")

            self._query_default_mic_name(force=False)
            candidates = [None]
            for c_idx in self.audio._candidate_mic_indices():
                if c_idx is not None and c_idx not in candidates:
                    candidates.append(c_idx)

            for mic_idx in candidates:
                if self._stop_event.is_set() or self.audio._shutdown_event.is_set():
                    return {"ok": False, "text": "", "language": "", "error": "cancelled"}
                try:
                    mic = sr.Microphone(device_index=mic_idx) if mic_idx is not None else sr.Microphone()
                    with self.audio._pa_lock:
                        source_cm = mic.__enter__()
                    orig_stream = getattr(source_cm, "stream", None)
                    meter: Optional[_LevelMeterStream] = None
                    try:
                        if ambient_duration > 0:
                            recognizer.adjust_for_ambient_noise(source_cm, duration=ambient_duration)
                        if orig_stream is not None:
                            meter = _LevelMeterStream(
                                orig_stream,
                                is_muted_fn=lambda: (self.audio.is_speaking() and not self.audio.is_paused()) or not self.session_active,
                            )
                            source_cm.stream = meter
                        audio = recognizer.listen(
                            source_cm,
                            timeout=timeout,
                            phrase_time_limit=phrase_time_limit,
                        )
                    finally:
                        if meter is not None:
                            try:
                                source_cm.stream = orig_stream
                            except Exception:
                                pass
                            meter.reset_level()
                        with self.audio._pa_lock:
                            mic.__exit__(None, None, None)
                    used_mic = mic_idx
                    last_err = None
                    break
                except sr.WaitTimeoutError:
                    return {"ok": False, "text": "", "language": "", "error": "timeout"}
                except Exception as exc:
                    last_err = f"mic({mic_idx}): {exc}"
                    old_name = self._last_default_mic_name
                    _, new_name = self._query_default_mic_name(force=True)
                    self.audio._mic_cache = None
                    self.audio._mic_cache_ts = 0.0
                    if old_name != new_name:
                        event_bus.log("INFO", "wake_listener", f"Input stream reset; switched to '{new_name}'.")
                    else:
                        event_bus.log("INFO", "wake_listener", f"Audio stream disconnected on {mic_idx or 'default'}; re-querying Windows default input.")
                    continue

            if audio is None:
                self.audio.last_error = last_err or "No working microphone found"
                event_bus.log("ERROR", "wake_listener", f"Speech capture failed: {self.audio.last_error}")
                return {"ok": False, "text": "", "language": "", "error": self.audio.last_error}

            transcript = ""
            detected_lang = ""
            locales = self.audio.get_stt_locales()
            for lang in locales:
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
                    event_bus.log("ERROR", "wake_listener", last_err)
                except Exception as rec_exc:
                    last_err = f"Recognition error ({lang}): {rec_exc}"
                    event_bus.log("WARNING", "wake_listener", last_err)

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
            self.audio.mic_lock.release()
            if emit_state and event_bus.state == "listening" and not self._stop_event.is_set():
                label = (
                    f"Active session ({max(1, self.session_remaining_s // 60)}m left)"
                    if self.session_active
                    else "Sleeping — say 'Nova' to wake"
                )
                event_bus.set_state("idle", label)

    def _dispatch_command(self, text: str, source: str) -> None:
        self.activate_session(reason=source)
        self.on_command(text, source)

    def _handle_ptt(self) -> None:
        self._ptt_event.clear()
        result = self._listen_tolerant(
            timeout=self.post_wake_buffer_s,
            phrase_time_limit=self.phrase_time_limit_s,
            pause_threshold=self.pause_threshold_s,
            non_speaking_duration=self.non_speaking_duration_s,
            ambient_duration=0.25,
            emit_state=True,
            emit_transcript_events=True,
        )
        if not result.get("ok"):
            err = result.get("error")
            if err not in ("timeout", "no_speech", "cancelled"):
                event_bus.set_state("error", f"Mic error: {err}")
                event_bus.log("ERROR", "wake_listener", f"Push-to-talk failed: {err}")
            elif err == "timeout":
                event_bus.log("INFO", "wake_listener", "Listening timed out (no speech detected).")
            return

        text = result.get("text", "").strip()
        if text:
            self._dispatch_command(text, "voice_ptt")

    def _handle_barge_in_transcript(self, text: str, language: str = "") -> bool:
        clean = text.strip()
        if not clean:
            return False

        if self._is_exit_wake(clean):
            self.audio.stop(silent=True)
            event_bus.emit_transcript(clean, language=language, final=True)
            event_bus.log("INFO", "wake_listener", f"Exit phrase during speech: '{clean}'")
            self.on_shutdown()
            return True

        if match_cancel_phrase(clean):
            event_bus.emit_transcript(clean, language=language, final=True)
            event_bus.log("INFO", "wake_listener", f"Cancel phrase during speech: '{clean}'")
            self.audio.cancel_active(silent=True)
            self._dispatch_command(clean, "voice_barge_in")
            return True

        if match_repeat_phrase(clean):
            event_bus.emit_transcript(clean, language=language, final=True)
            event_bus.log("INFO", "wake_listener", f"Repeat phrase during speech: '{clean}'")
            self.audio.cancel_active(silent=True)
            self._dispatch_command(clean, "voice_barge_in")
            return True

        if match_hard_stop(clean):
            event_bus.emit_transcript(clean, language=language, final=True)
            event_bus.log("INFO", "wake_listener", f"Hard stop barge-in detected: '{clean}'")
            self.audio.stop(silent=False)
            self.activate_session(reason="hard_stop")
            label = f"Active session ({max(1, self.session_remaining_s // 60)}m left)"
            event_bus.set_state("idle", label)
            return True

        if self._is_wake(clean):
            remainder = self._strip_wake_word(clean)
            if len(remainder) >= 3:
                event_bus.emit_transcript(remainder, language=language, final=True)
                event_bus.log("INFO", "wake_listener", f"Barge-in interrupt command: '{remainder}'")
                self.audio.stop(silent=True)
                self._dispatch_command(remainder, "voice_barge_in")
                return True

            event_bus.emit_transcript(clean, language=language, final=True)
            if not self.audio.pause():
                return False
            event_bus.log(
                "INFO",
                "wake_listener",
                f"Speech paused on wake; waiting {self.barge_in_buffer_s:g}s for new command.",
            )
            follow = self._listen_tolerant(
                timeout=self.barge_in_buffer_s,
                phrase_time_limit=self.phrase_time_limit_s,
                pause_threshold=self.pause_threshold_s,
                non_speaking_duration=self.non_speaking_duration_s,
                ambient_duration=0.0,
                emit_state=True,
                emit_transcript_events=True,
            )
            if follow.get("ok") and follow.get("text"):
                cmd_raw = follow["text"].strip()
                if match_hard_stop(cmd_raw):
                    event_bus.log("INFO", "wake_listener", f"Hard stop during barge-in pause: '{cmd_raw}'")
                    self.audio.stop(silent=False)
                    self.activate_session(reason="hard_stop")
                    return True
                cmd_clean = self._strip_wake_word(cmd_raw) if self._is_wake(cmd_raw) else cmd_raw
                if cmd_clean:
                    event_bus.log("INFO", "wake_listener", f"New command during barge-in pause: '{cmd_clean}'")
                    self.audio.stop(silent=True)
                    self._dispatch_command(cmd_clean, "voice_barge_in")
                    return True

            self.audio.resume()
            return True

        return False

    def _loop(self) -> None:
        consecutive_errors = 0
        while not self._stop_event.is_set():
            if self._ptt_event.is_set():
                self._handle_ptt()
                consecutive_errors = 0
                continue

            with self._session_lock:
                expired = self._session_expires_at > 0.0 and self._session_expires_at <= time.monotonic()
            if expired:
                self.sleep_session(reason="10-minute inactivity timeout")

            if not self._wake_enabled.is_set():
                time.sleep(0.15)
                continue

            if self.audio.is_speaking():
                result = self._listen_tolerant(
                    timeout=1.4,
                    phrase_time_limit=3.0,
                    pause_threshold=0.75,
                    non_speaking_duration=0.35,
                    ambient_duration=0.0,
                    emit_state=False,
                    emit_transcript_events=False,
                )
                if self._ptt_event.is_set():
                    continue
                if result.get("ok") and result.get("text"):
                    self._handle_barge_in_transcript(result["text"], language=result.get("language", ""))
                else:
                    time.sleep(0.05)
                continue

            in_active_session = self.session_active

            if in_active_session:
                result = self._listen_tolerant(
                    timeout=3.5,
                    phrase_time_limit=self.phrase_time_limit_s,
                    pause_threshold=self.pause_threshold_s,
                    non_speaking_duration=self.non_speaking_duration_s,
                    ambient_duration=0.15,
                    emit_state=False,
                    emit_transcript_events=False,
                )
            else:
                result = self._listen_tolerant(
                    timeout=4.0,
                    phrase_time_limit=self.phrase_time_limit_s,
                    pause_threshold=self.pause_threshold_s,
                    non_speaking_duration=self.non_speaking_duration_s,
                    ambient_duration=0.2,
                    emit_state=False,
                    emit_transcript_events=False,
                )

            if self._ptt_event.is_set():
                continue

            if not result.get("ok"):
                err = result.get("error")
                if err in ("timeout", "no_speech", "cancelled", "Microphone busy"):
                    consecutive_errors = 0
                    time.sleep(0.08)
                else:
                    consecutive_errors += 1
                    if consecutive_errors >= 5:
                        event_bus.log(
                            "ERROR",
                            "wake_listener",
                            f"Too many consecutive mic errors ({err}); pausing wake mode.",
                        )
                        self.set_wake_enabled(False)
                        consecutive_errors = 0
                    else:
                        time.sleep(0.5)
                continue

            consecutive_errors = 0
            text = result.get("text", "").strip()
            if not text:
                continue

            if self._is_exit_wake(text):
                event_bus.emit_transcript(text, language=result.get("language", ""), final=True)
                event_bus.log("INFO", "wake_listener", f"Exit wake phrase detected: '{text}'")
                self.on_shutdown()
                return

            if in_active_session:
                cleaned = self._strip_wake_word(text) if self._is_wake(text) else text
                if cleaned and match_cancel_phrase(cleaned):
                    event_bus.emit_transcript(cleaned, language=result.get("language", ""), final=True)
                    event_bus.log("INFO", "wake_listener", f"Cancel phrase detected: '{cleaned}'")
                    self.audio.cancel_active(silent=True)
                    self._dispatch_command(cleaned, "voice_session")
                    continue
                if cleaned and match_sleep_phrase(cleaned):
                    event_bus.emit_transcript(cleaned, language=result.get("language", ""), final=True)
                    event_bus.log("INFO", "wake_listener", f"Sleep phrase detected: '{cleaned}'")
                    self.sleep_session(reason="stop_listening")
                    event_bus.emit_message(
                        "assistant",
                        SLEEP_CONFIRMATION,
                        spoken_text=SLEEP_CONFIRMATION,
                        tools=[{"name": "sleep_mode", "status": "ok", "summary": "Returned to wake-word-only sleep"}],
                        suggestions=["Hey Nova"],
                        model="sleep_router",
                        source="voice_session",
                    )
                    self.audio.speak(SLEEP_CONFIRMATION, save=False, block=True, interrupt=True)
                    event_bus.emit_audio_level("mic", 0.0)
                    event_bus.set_state("idle", "Standing by")
                    continue
                if cleaned:
                    event_bus.emit_transcript(cleaned, language=result.get("language", ""), final=True)
                    self._dispatch_command(cleaned, "voice_session")
                else:
                    self.activate_session(reason="wake_refresh")
                continue

            if self._is_wake(text):
                remainder = self._strip_wake_word(text)
                if len(remainder) >= 3:
                    if match_sleep_phrase(remainder):
                        self.sleep_session(reason="stop_listening")
                        event_bus.emit_audio_level("mic", 0.0)
                        event_bus.set_state("idle", "Standing by")
                        self.audio.speak(SLEEP_CONFIRMATION, save=False, block=True, interrupt=True)
                        continue
                    event_bus.emit_transcript(remainder, language=result.get("language", ""), final=True)
                    event_bus.log("INFO", "wake_listener", f"One-shot wake command captured: '{remainder}'")
                    self._dispatch_command(remainder, "voice_wake")
                else:
                    event_bus.emit_transcript(text, language=result.get("language", ""), final=True)
                    greeting = match_greeting_reply(text)
                    if greeting:
                        event_bus.log("INFO", "wake_listener", f"Greeting wake detected; replying '{greeting}' before {self.post_wake_buffer_s:g}s buffer.")
                        self.audio.speak(greeting, save=False, block=True, interrupt=True)
                        if self._stop_event.is_set():
                            return
                    else:
                        event_bus.log(
                            "INFO",
                            "wake_listener",
                            f"Bare wake detected; waiting silently for up to {self.post_wake_buffer_s:g}s buffer.",
                        )
                    event_bus.set_state("listening", f"Ready — waiting up to {self.post_wake_buffer_s:g}s...")
                    follow = self._listen_tolerant(
                        timeout=self.post_wake_buffer_s,
                        phrase_time_limit=self.phrase_time_limit_s,
                        pause_threshold=self.pause_threshold_s,
                        non_speaking_duration=self.non_speaking_duration_s,
                        ambient_duration=0.15,
                        emit_state=True,
                        emit_transcript_events=True,
                    )
                    if follow.get("ok") and follow.get("text"):
                        cmd = follow["text"].strip()
                        cmd_clean = self._strip_wake_word(cmd) if self._is_wake(cmd) else cmd
                        if cmd_clean:
                            if match_sleep_phrase(cmd_clean):
                                self.sleep_session(reason="stop_listening")
                                event_bus.emit_audio_level("mic", 0.0)
                                event_bus.set_state("idle", "Standing by")
                                self.audio.speak(SLEEP_CONFIRMATION, save=False, block=True, interrupt=True)
                                continue
                            self._dispatch_command(cmd_clean, "voice_wake")
                            continue
                    if greeting:
                        self.activate_session(reason="greeting_wake")
                    else:
                        event_bus.log("INFO", "wake_listener", "Post-wake buffer expired with no command; returning to passive sleep.")
                        event_bus.emit_audio_level("mic", 0.0)
                        event_bus.set_state("idle", "Standing by")

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_enabled.clear()
        self._ptt_event.clear()
        with self._session_lock:
            self._session_expires_at = 0.0
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.5)
        event_bus.log("INFO", "wake_listener", "Wake listener stopped cleanly.")

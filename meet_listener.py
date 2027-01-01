from __future__ import annotations

import array
import difflib
import math
import os
import queue
import re
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

import speech_recognition as sr

from audio_engine import transliterate_devanagari_to_roman
from nova_events import event_bus

try:
    import pyaudiowpatch as pyaudio
except Exception:
    pyaudio = None

_FILLER_PHRASES = {
    "yeah", "yes", "yep", "ok", "okay", "hmm", "uh", "um", "hello", "hi",
    "hey", "thanks", "thank you", "sure", "right", "got it", "alright",
    "can you hear me", "am i audible", "is my screen visible", "you are on mute",
}

_INTERROGATIVE_START_RE = re.compile(
    r"^(?:what|why|how|when|where|who|which|whose|whom|can|could|would|should|is|are|was|were|do|does|did|will|have|has|tell\s+me|explain|define|describe|compare|walk\s+me\s+through|give\s+me)\b",
    re.IGNORECASE,
)

_QUESTION_CUE_RE = re.compile(
    r"\b(?:what\s+is|what\s+are|what\s+happens|why\s+does|why\s+do|why\s+is|how\s+does|how\s+do|how\s+would\s+you|difference\s+between|explain\s+this|tell\s+me\s+about|kya\s+hota\s+hai|kaise\s+kaam|batao|samjhao)\b",
    re.IGNORECASE,
)

_VISUAL_REF_RE = re.compile(
    r"\b(?:this|that|these|those|here|screen|slide|slides|code|diagram|chart|graph|table|image|screenshot|error|bug|above|below|shown|visible)\b",
    re.IGNORECASE,
)

def classify_question(text: str) -> Tuple[bool, str]:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return False, "empty"
    low = clean.lower().strip(" .!?,")
    if low in _FILLER_PHRASES:
        return False, "filler"
    words = low.split()
    if clean.endswith("?") and len(words) >= 3:
        return True, "question_mark"
    if _QUESTION_CUE_RE.search(low) and len(words) >= 4:
        return True, "direct_prompt"
    if _INTERROGATIVE_START_RE.match(low) and len(words) >= 4:
        return True, "interrogative"
    return False, "statement"

def needs_visual_context(text: str) -> bool:
    return bool(_VISUAL_REF_RE.search(text or ""))

def _pcm_rms_norm(raw_bytes: bytes) -> float:
    if not raw_bytes or len(raw_bytes) < 2:
        return 0.0
    samples = array.array("h")
    usable = len(raw_bytes) - (len(raw_bytes) % 2)
    samples.frombytes(raw_bytes[:usable])
    if not samples:
        return 0.0
    step = max(1, len(samples) // 256)
    acc = 0.0
    count = 0
    for idx in range(0, len(samples), step):
        val = samples[idx] / 32768.0
        acc += val * val
        count += 1
    if count == 0:
        return 0.0
    return min(1.0, math.sqrt(acc / count))

def _to_mono_16k(raw_bytes: bytes, channels: int, src_rate: int) -> bytes:
    if not raw_bytes:
        return b""
    samples = array.array("h")
    usable = len(raw_bytes) - (len(raw_bytes) % 2)
    samples.frombytes(raw_bytes[:usable])
    if channels > 1:
        mono = array.array("h", (int(sum(samples[i:i + channels]) / channels) for i in range(0, len(samples) - channels + 1, channels)))
    else:
        mono = samples
    if src_rate > 16000 and len(mono) > 0:
        ratio = src_rate / 16000.0
        out_len = max(1, int(len(mono) / ratio))
        down = array.array("h", (mono[min(len(mono) - 1, int(i * ratio))] for i in range(out_len)))
        return down.tobytes()
    return mono.tobytes()

class MeetListener:

    def __init__(
        self,
        on_question: Optional[Callable[[str, str], None]] = None,
        *,
        silence_sec: float = 1.15,
        min_speech_sec: float = 0.65,
        max_turn_sec: float = 16.0,
        rms_threshold: float = 0.008,
        dedup_window_sec: float = 45.0,
        enable_mic_fallback: bool = True,
    ) -> None:
        self._on_question = on_question
        self._silence_sec = silence_sec
        self._min_speech_sec = min_speech_sec
        self._max_turn_sec = max_turn_sec
        self._rms_threshold = rms_threshold
        self._dedup_window_sec = dedup_window_sec
        self._enable_mic_fallback = enable_mic_fallback
        self._lock = threading.RLock()
        self._pa_lock = threading.RLock()
        self._pa: Any = None
        self._stop_event = threading.Event()
        self._active = False
        self._thread: Optional[threading.Thread] = None
        self._mic_thread: Optional[threading.Thread] = None
        self._worker: Optional[threading.Thread] = None
        self._last_loopback_voice_ts: float = 0.0
        self._last_mic_voice_ts: float = 0.0
        env_pom = str(os.getenv("MEET_PAUSE_ON_MIC", "true")).strip().lower()
        self._pause_on_mic: bool = env_pom in ("1", "true", "yes", "on")
        self._recent_audio: Deque[Tuple[float, bytes, int, int, str]] = deque(maxlen=150)
        self._segment_queue: "queue.Queue[Optional[Tuple[bytes, int, int, str]]]" = queue.Queue(maxsize=16)
        self._recent_questions: Deque[Tuple[float, str]] = deque(maxlen=25)
        self._device_name: str = ""
        self._last_error: str = ""
        self._answers: Deque[Dict[str, Any]] = deque(maxlen=30)
        self._recognizer = sr.Recognizer()

    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def set_pause_on_mic(self, enabled: bool) -> bool:
        with self._lock:
            self._pause_on_mic = bool(enabled)
        return self._pause_on_mic

    def get_recent_audio_transcript(self, window_sec: float = 15.0) -> str:
        cutoff = time.time() - max(2.0, float(window_sec))
        with self._lock:
            chunks = [c for c in self._recent_audio if c[0] >= cutoff]
        if not chunks:
            return ""
        lb = [c for c in chunks if c[4] == "loopback"]
        chosen = lb if lb else [c for c in chunks if c[4] == "mic"]
        if not chosen:
            return ""
        _, _, ch, rate, _ = chosen[0]
        raw = b"".join(c[1] for c in chosen)
        return self._transcribe_pcm(raw, ch, rate)

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "silent": self._active,
                "device": self._device_name,
                "last_error": self._last_error,
                "pause_on_mic": self._pause_on_mic,
                "answers_count": len(self._answers),
            }

    def get_answers(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._answers)

    def record_answer(self, entry: Dict[str, Any]) -> None:
        with self._lock:
            self._answers.append(entry)

    def clear_answers(self) -> None:
        with self._lock:
            self._answers.clear()
            self._recent_questions.clear()

    def _is_duplicate(self, text: str) -> bool:
        norm = re.sub(r"[^a-z0-9\s]", "", (text or "").lower()).strip()
        norm = re.sub(r"\s+", " ", norm)
        if not norm:
            return True
        now = time.time()
        with self._lock:
            while self._recent_questions and now - self._recent_questions[0][0] > self._dedup_window_sec:
                self._recent_questions.popleft()
            for _, prev in self._recent_questions:
                if prev == norm:
                    return True
                if difflib.SequenceMatcher(None, prev, norm).ratio() >= 0.78:
                    return True
            self._recent_questions.append((now, norm))
        return False

    def process_transcript_text(self, text: str) -> Dict[str, Any]:
        clean = transliterate_devanagari_to_roman((text or "").strip())
        is_q, reason = classify_question(clean)
        if not is_q:
            return {"accepted": False, "reason": reason, "text": clean}
        if self._is_duplicate(clean):
            return {"accepted": False, "reason": "duplicate", "text": clean}
        event_bus.emit("meet_question", {"question": clean, "reason": reason})
        if self._on_question is not None:
            threading.Thread(target=self._on_question, args=(clean, reason), daemon=True, name="meet-qa").start()
        return {"accepted": True, "reason": reason, "text": clean}

    def _transcribe_pcm(self, raw_bytes: bytes, channels: int, rate: int) -> str:
        mono_16k = _to_mono_16k(raw_bytes, channels, rate)
        if not mono_16k:
            return ""
        audio_data = sr.AudioData(mono_16k, 16000, 2)
        for lang in ("en-IN", "hi-IN"):
            try:
                txt = self._recognizer.recognize_google(audio_data, language=lang)
                if txt and txt.strip():
                    return transliterate_devanagari_to_roman(txt.strip())
            except sr.UnknownValueError:
                continue
            except Exception as exc:
                event_bus.log("WARNING", "meet_listener", f"STT ({lang}) note: {exc}")
                break
        return ""

    def _check_output_muted(self) -> None:
        try:
            from pycaw.pycaw import AudioUtilities

            speakers = AudioUtilities.GetSpeakers()
            if speakers is None:
                return
            vol = getattr(speakers, "EndpointVolume", None)
            if vol is not None and bool(vol.GetMute()):
                event_bus.log("WARNING", "meet_listener", "Windows output audio is MUTED — loopback will receive silence until unmuted.")
        except Exception:
            pass

    def _segment_worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._segment_queue.get(timeout=0.4)
            except queue.Empty:
                continue
            if item is None:
                break
            raw_bytes, channels, rate, src_tag = item
            try:
                text = self._transcribe_pcm(raw_bytes, channels, rate)
                if text:
                    event_bus.log("INFO", "meet_listener", f'Heard: "{text[:140]}" ({src_tag})')
                    self.process_transcript_text(text)
            except Exception as exc:
                event_bus.log("WARNING", "meet_listener", f"Segment error: {exc}")

    def _pick_default_mic_device(self, pa: Any) -> Optional[Dict[str, Any]]:
        try:
            dev = pa.get_default_input_device_info()
            if dev and int(dev.get("maxInputChannels") or 0) > 0:
                return dev
        except Exception:
            pass
        return None

    def _mic_loop(self) -> None:
        stream = None
        try:
            with self._pa_lock:
                pa = self._pa
                if pa is None:
                    return
                dev = self._pick_default_mic_device(pa)
                if dev is None:
                    event_bus.log("WARNING", "meet_listener", "No default microphone available for Meet fallback.")
                    return
                mic_name = str(dev.get("name") or "Default Microphone")
                rate = int(dev.get("defaultSampleRate") or 16000)
                channels = max(1, min(2, int(dev.get("maxInputChannels") or 1)))
                chunk_frames = max(512, int(rate * 0.1))
                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=rate,
                    input=True,
                    input_device_index=int(dev["index"]),
                    frames_per_buffer=chunk_frames,
                )
            event_bus.log("INFO", "meet_listener", f"Audio source: {mic_name} (mic fallback)")
            buf: List[bytes] = []
            speaking = False
            speech_start = 0.0
            last_voice = 0.0
            while not self._stop_event.is_set():
                try:
                    data = stream.read(chunk_frames, exception_on_overflow=False)
                except Exception:
                    if self._stop_event.is_set():
                        break
                    time.sleep(0.25)
                    continue
                now = time.time()
                rms = _pcm_rms_norm(data)
                if rms >= max(0.012, self._rms_threshold):
                    self._last_mic_voice_ts = now
                    with self._lock:
                        self._recent_audio.append((now, data, channels, rate, "mic"))
                if now - self._last_loopback_voice_ts < 2.0:
                    buf = []
                    speaking = False
                    continue
                if rms >= max(0.012, self._rms_threshold):
                    if not speaking:
                        speaking = True
                        speech_start = now
                        buf = []
                    last_voice = now
                    buf.append(data)
                elif speaking:
                    buf.append(data)
                if speaking and ((now - last_voice) >= self._silence_sec or (now - speech_start) >= self._max_turn_sec):
                    if (now - speech_start) >= self._min_speech_sec and buf:
                        try:
                            self._segment_queue.put_nowait((b"".join(buf), channels, rate, "mic"))
                        except queue.Full:
                            pass
                    buf = []
                    speaking = False
        except Exception as exc:
            event_bus.log("WARNING", "meet_listener", f"Mic fallback note: {exc}")
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass

    def _pick_loopback_device(self, pa: Any) -> Optional[Dict[str, Any]]:
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            def_out = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
            def_name = str(def_out.get("name") or "")
        except Exception:
            def_name = ""
        loops = list(pa.get_loopback_device_info_generator())
        if not loops:
            return None
        for dev in loops:
            if def_name and def_name in str(dev.get("name") or ""):
                return dev
        return loops[0]

    def _capture_loop(self) -> None:
        stream = None
        try:
            with self._pa_lock:
                pa = self._pa
                if pa is None:
                    return
                dev = self._pick_loopback_device(pa)
                if dev is None:
                    msg = "No Windows WASAPI loopback audio device exposed; relying on microphone fallback."
                    with self._lock:
                        self._last_error = msg
                    event_bus.log("WARNING", "meet_listener", msg)
                    event_bus.emit("meet_state", self.get_status())
                    return

                rate = int(dev.get("defaultSampleRate") or 48000)
                channels = max(1, int(dev.get("maxInputChannels") or 2))
                chunk_frames = max(512, int(rate * 0.1))
                with self._lock:
                    self._device_name = str(dev.get("name") or "WASAPI Loopback")
                    self._last_error = ""
                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=rate,
                    input=True,
                    input_device_index=int(dev["index"]),
                    frames_per_buffer=chunk_frames,
                )
            self._check_output_muted()
            event_bus.log("INFO", "meet_listener", f"Audio source: {self._device_name}")
            event_bus.emit("meet_state", self.get_status())

            buf: List[bytes] = []
            speaking = False
            speech_start = 0.0
            last_voice = 0.0

            while not self._stop_event.is_set():
                try:
                    data = stream.read(chunk_frames, exception_on_overflow=False)
                except Exception as read_exc:
                    if self._stop_event.is_set():
                        break
                    with self._lock:
                        self._last_error = str(read_exc)
                    event_bus.log("WARNING", "meet_listener", f"Loopback read error: {read_exc}")
                    time.sleep(0.25)
                    continue

                now = time.time()
                rms = _pcm_rms_norm(data)
                if self._pause_on_mic and (now - self._last_mic_voice_ts < 1.6):
                    buf = []
                    speaking = False
                    continue
                if rms >= self._rms_threshold:
                    if not speaking:
                        speaking = True
                        speech_start = now
                        buf = []
                    last_voice = now
                    self._last_loopback_voice_ts = now
                    with self._lock:
                        self._recent_audio.append((now, data, channels, rate, "loopback"))
                    buf.append(data)
                elif speaking:
                    buf.append(data)

                if speaking:
                    dur = now - speech_start
                    sil = now - last_voice
                    if sil >= self._silence_sec or dur >= self._max_turn_sec:
                        if dur >= self._min_speech_sec and buf:
                            raw_turn = b"".join(buf)
                            try:
                                self._segment_queue.put_nowait((raw_turn, channels, rate, "loopback"))
                            except queue.Full:
                                pass
                        buf = []
                        speaking = False
        except Exception as exc:
            with self._lock:
                self._last_error = f"{type(exc).__name__}: {exc}"
            event_bus.log("ERROR", "meet_listener", f"Meet loopback failed: {exc}", exc)
            event_bus.emit("meet_state", self.get_status())
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass

    def start(self) -> Dict[str, Any]:
        with self._lock:
            if self._active:
                return {"ok": True, **self.get_status()}
            if pyaudio is None:
                msg = "PyAudioWPatch is not installed; Windows WASAPI loopback unavailable."
                self._last_error = msg
                event_bus.log("ERROR", "meet_listener", msg)
                return {"ok": False, "error": msg, "message": msg, **self.get_status()}
            self._stop_event.clear()
            self._active = True
            self._last_error = ""
            with self._pa_lock:
                self._pa = pyaudio.PyAudio()
            while not self._segment_queue.empty():
                try:
                    self._segment_queue.get_nowait()
                except queue.Empty:
                    break
            self._worker = threading.Thread(target=self._segment_worker, daemon=True, name="meet-stt")
            self._thread = threading.Thread(target=self._capture_loop, daemon=True, name="meet-loopback")
            self._worker.start()
            self._thread.start()
            if self._enable_mic_fallback:
                self._mic_thread = threading.Thread(target=self._mic_loop, daemon=True, name="meet-mic")
                self._mic_thread.start()
        event_bus.emit("meet_state", self.get_status())
        return {"ok": True, **self.get_status()}

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            self._stop_event.set()
            self._active = False
            t_cap = self._thread
            t_mic = self._mic_thread
            t_wrk = self._worker
            self._thread = None
            self._mic_thread = None
            self._worker = None
        try:
            self._segment_queue.put_nowait(None)
        except Exception:
            pass
        if t_cap is not None and t_cap.is_alive():
            t_cap.join(timeout=1.5)
        if t_mic is not None and t_mic.is_alive():
            t_mic.join(timeout=1.2)
        if t_wrk is not None and t_wrk.is_alive():
            t_wrk.join(timeout=1.0)
        with self._pa_lock:
            if self._pa is not None:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None
        while not self._segment_queue.empty():
            try:
                self._segment_queue.get_nowait()
            except queue.Empty:
                break
        with self._lock:
            self._recent_questions.clear()
        event_bus.emit("meet_state", self.get_status())
        return {"ok": True, **self.get_status()}

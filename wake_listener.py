"""Dedicated wake-word & push-to-talk background listener thread."""
from __future__ import annotations

import re
import threading
import time
from typing import Callable, Optional

from audio_engine import AudioEngine
from nova_events import event_bus

WAKE_PATTERNS = (
    "hey nova",
    "ok nova",
    "hi nova",
    "hello nova",
    "nova",
    "no va",
    "know va",
    "नोवा",
)

EXIT_WAKE_PATTERNS = (
    "goodbye nova",
    "good bye nova",
    "bye nova",
    "shutdown nova",
    "shut down nova",
    "exit nova",
    "quit nova",
)


class WakeListener:
    """Runs passive wake-word listening or on-demand push-to-talk without blocking UI."""

    def __init__(
        self,
        audio_engine: AudioEngine,
        on_command: Callable[[str, str], None],
        on_shutdown: Callable[[], None],
    ) -> None:
        self.audio = audio_engine
        self.on_command = on_command
        self.on_shutdown = on_shutdown

        self._stop_event = threading.Event()
        self._wake_enabled = threading.Event()
        self._ptt_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def wake_enabled(self) -> bool:
        return self._wake_enabled.is_set()

    def start(self, enable_wake: bool = False) -> None:
        """Starts the listener thread; wake-word starts paused unless requested."""
        if enable_wake:
            self._wake_enabled.set()
        if self._thread and self._thread.is_alive():
            return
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
            f"Wake listener thread ready (wake_mode={'ON' if self.wake_enabled else 'OFF'}).",
        )

    def set_wake_enabled(self, enabled: bool) -> bool:
        if enabled:
            self._wake_enabled.set()
            event_bus.log("INFO", "wake_listener", "Continuous wake-word listening ENABLED.")
        else:
            self._wake_enabled.clear()
            event_bus.log("INFO", "wake_listener", "Continuous wake-word listening PAUSED.")
        event_bus.emit("wake_mode", {"enabled": enabled})
        return enabled

    def trigger_push_to_talk(self) -> None:
        """Interrupts any TTS playback and triggers an immediate single command listen."""
        if self.audio.is_speaking():
            self.audio.stop_speaking(silent=True)
        self._ptt_event.set()

    def _strip_wake_word(self, text: str) -> str:
        cleaned = text.strip()
        for pat in WAKE_PATTERNS:
            cleaned = re.sub(rf"\b{re.escape(pat)}\b[,:\s]*", "", cleaned, flags=re.IGNORECASE).strip()
        return cleaned

    def _is_exit_wake(self, text: str) -> bool:
        clean = re.sub(r"[^\w\s]", "", text.lower()).strip()
        return any(phrase in clean for phrase in EXIT_WAKE_PATTERNS)

    def _is_wake(self, text: str) -> bool:
        low = text.lower()
        return any(pat in low for pat in WAKE_PATTERNS)

    def _handle_ptt(self) -> None:
        self._ptt_event.clear()
        result = self.audio.listen_once(
            timeout=7.0,
            phrase_time_limit=18.0,
            ambient_duration=0.25,
            emit_state=True,
            emit_transcript_events=True,
            cancel_event=self._stop_event,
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
            self.on_command(text, "voice_ptt")

    def _loop(self) -> None:
        consecutive_errors = 0
        while not self._stop_event.is_set():
            # 1. Push-to-talk always takes immediate priority
            if self._ptt_event.is_set():
                self._handle_ptt()
                consecutive_errors = 0
                continue

            # 2. If wake mode is off or NOVA is currently speaking, sleep briefly
            if not self._wake_enabled.is_set() or self.audio.is_speaking():
                time.sleep(0.15)
                continue

            # 3. Passive wake-word scan
            result = self.audio.listen_once(
                timeout=3.5,
                phrase_time_limit=4.0,
                ambient_duration=0.2,
                emit_state=False,
                emit_transcript_events=False,
                cancel_event=self._stop_event,
            )

            if self._ptt_event.is_set():
                continue

            if not result.get("ok"):
                err = result.get("error")
                if err in ("timeout", "no_speech", "cancelled", "Microphone busy"):
                    consecutive_errors = 0
                    time.sleep(0.1)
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
                        time.sleep(0.6)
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

            if self._is_wake(text):
                event_bus.emit_transcript(text, language=result.get("language", ""), final=True)
                remainder = self._strip_wake_word(text)
                if len(remainder) >= 3:
                    # One-shot command like "Nova, turn on living room lights"
                    self.on_command(remainder, "voice_wake")
                else:
                    # Just "Nova" -> acknowledge and listen for the follow-up command
                    self.audio.speak("Yes Boss, listening.", save=False, block=True)
                    follow = self.audio.listen_once(
                        timeout=7.0,
                        phrase_time_limit=16.0,
                        ambient_duration=0.2,
                        emit_state=True,
                        emit_transcript_events=True,
                        cancel_event=self._stop_event,
                    )
                    if follow.get("ok") and follow.get("text"):
                        self.on_command(follow["text"], "voice_wake")

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_enabled.clear()
        self._ptt_event.clear()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.5)
        event_bus.log("INFO", "wake_listener", "Wake listener stopped cleanly.")

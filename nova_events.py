from __future__ import annotations

import datetime
import threading
import traceback
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional

EventListener = Callable[[Dict[str, Any]], None]

VALID_STATES = {"idle", "listening", "thinking", "speaking", "error"}

class NovaEventBus:

    def __init__(self, max_history: int = 200) -> None:
        self._lock = threading.RLock()
        self._listeners: List[EventListener] = []
        self._state: str = "idle"
        self._state_detail: str = "Standing by"
        self._logs: Deque[Dict[str, Any]] = deque(maxlen=max_history)
        self._messages: Deque[Dict[str, Any]] = deque(maxlen=max_history)
        self._code_artifacts: Deque[Dict[str, Any]] = deque(maxlen=50)
        self._pending_confirmations: Dict[str, Dict[str, Any]] = {}

    def subscribe(self, listener: EventListener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: EventListener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def state_detail(self) -> str:
        with self._lock:
            return self._state_detail

    def _timestamp(self) -> str:
        return datetime.datetime.now().strftime("%H:%M:%S")

    def emit(self, event_type: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        event = {
            "type": event_type,
            "timestamp": self._timestamp(),
            **(payload or {}),
        }
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception as exc:
                print(f"[EVENT BUS ERROR] Listener failed for {event_type}: {exc}")
        return event

    def set_state(self, state: str, detail: str = "") -> None:
        if state not in VALID_STATES:
            state = "error"
        with self._lock:
            self._state = state
            self._state_detail = detail or state.capitalize()
        self.emit("state", {"state": state, "detail": self._state_detail})

    def log(self, level: str, source: str, message: str, exc: Optional[BaseException] = None) -> Dict[str, Any]:
        level_up = level.upper()
        detail = message
        if exc is not None:
            detail = f"{message}: {type(exc).__name__}: {exc}"
        entry = {
            "type": "log",
            "timestamp": self._timestamp(),
            "level": level_up,
            "source": source,
            "message": detail,
        }
        prefix = f"[{entry['timestamp']}] [{level_up}] [{source}]"
        print(f"{prefix} {detail}", flush=True)
        if exc is not None and level_up in ("ERROR", "CRITICAL"):
            tb = traceback.format_exception_only(type(exc), exc)
            if tb:
                print(f"    -> {''.join(tb).strip()}", flush=True)
        with self._lock:
            self._logs.append(entry)
        self.emit("log", {k: v for k, v in entry.items() if k != "type"})
        return entry

    def emit_message(
        self,
        role: str,
        text: str,
        spoken_text: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        suggestions: Optional[List[str]] = None,
        model: Optional[str] = None,
        source: str = "chat",
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        msg = {
            "id": f"msg_{int(datetime.datetime.now().timestamp() * 1000)}_{len(self._messages)}",
            "role": role,
            "text": text,
            "spoken_text": spoken_text,
            "tools": tools or [],
            "suggestions": suggestions or [],
            "model": model,
            "source": source,
            "attachments": attachments or [],
            "timestamp": self._timestamp(),
        }
        with self._lock:
            self._messages.append(msg)
        self.emit("message", {"message": msg})
        return msg

    def emit_code(
        self,
        title: str,
        language: str,
        code: str,
        file_path: str = "",
        saved: bool = False,
    ) -> Dict[str, Any]:
        artifact = {
            "id": f"code_{int(datetime.datetime.now().timestamp() * 1000)}_{len(self._code_artifacts)}",
            "title": title or (file_path if file_path else f"snippet.{language or 'txt'}"),
            "language": (language or "text").lower(),
            "code": code,
            "file_path": file_path,
            "saved": saved,
            "timestamp": self._timestamp(),
        }
        with self._lock:
            self._code_artifacts.append(artifact)
        self.emit("code", {"artifact": artifact})
        return artifact

    def emit_transcript(self, text: str, language: str = "", final: bool = False) -> None:
        self.emit("transcript", {"text": text, "language": language, "final": final})

    def emit_audio_level(self, source: str, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))
        self.emit("audio_level", {"source": source, "level": round(clamped, 3)})

    def emit_tool(self, name: str, status: str, summary: str = "") -> None:
        self.emit("tool", {"name": name, "status": status, "summary": summary})

    def register_confirmation(self, confirm_id: str, action: str, description: str, payload: Dict[str, Any]) -> None:
        item = {
            "id": confirm_id,
            "action": action,
            "description": description,
            "payload": payload,
            "timestamp": self._timestamp(),
        }
        with self._lock:
            self._pending_confirmations[confirm_id] = item
        self.emit("confirm_request", {"confirmation": item})

    def pop_confirmation(self, confirm_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._pending_confirmations.pop(confirm_id, None)

    def get_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "state_detail": self._state_detail,
                "messages": list(self._messages),
                "logs": list(self._logs),
                "code_artifacts": list(self._code_artifacts),
                "pending_confirmations": list(self._pending_confirmations.values()),
            }

event_bus = NovaEventBus()

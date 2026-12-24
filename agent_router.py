from __future__ import annotations

import argparse
import datetime
import json
import os
import py_compile
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from google import genai
from google.genai import types

from audio_engine import LANGUAGE_PROFILES, detect_language_switch, transliterate_devanagari_to_roman
from broadcast_intercom import execute_broadcast
from capture_controller import capture_controller
from flash_briefing import (
    add_schedule_event,
    compile_flash_briefing,
    get_live_weather,
    load_schedule,
)
from interactive_skills import skill_router
from media_controller import media_controller
from media_router import open_media as route_open_media
from media_router import parse_media_request, resolve_platform_alias, should_auto_dispatch_media
from music_engine import music_engine
from memory_manager import DB_NAME as MEMORY_DB_NAME
from memory_manager import get_recent_memories, save_fact
from nova_events import event_bus
from nova_store import nova_store, parse_due_datetime, parse_trigger_datetime
from pc_controller import COMMON_SITES, pc_controller
from smart_home_controller import smart_home_controller
from timer_reminder_engine import reminder_engine
from wake_listener import SLEEP_CONFIRMATION, match_greeting_reply, match_sleep_phrase

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
_env_sandbox = os.getenv("NOVA_SANDBOX_DIR", "").strip()
SANDBOX_DIR = Path(_env_sandbox).resolve() if _env_sandbox else (BASE_DIR / "sandbox").resolve()
SANDBOX_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_ROOTS = [BASE_DIR.resolve(), SANDBOX_DIR]

PROTECTED_FILES = {".env", ".gitignore", "nova_memory.db", "nova_reminders.db"}

EXT_TO_LANG = {
    ".py": "python",
    ".pyw": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".html": "html",
    ".css": "css",
    ".json": "json",
    ".md": "markdown",
    ".sql": "sql",
    ".ps1": "powershell",
    ".bat": "batch",
    ".sh": "bash",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".txt": "text",
}

_env_model = os.getenv("GEMINI_MODEL", "").strip()
DEFAULT_MODEL_CHAIN = [
    m
    for m in [
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-flash-latest",
        _env_model if _env_model and _env_model.lower() != "gemini-helium" else "",
    ]
    if m
]
MODEL_CHAIN: List[str] = list(dict.fromkeys(DEFAULT_MODEL_CHAIN))

SYSTEM_INSTRUCTION = """You are Nova, a grounded, sharp, human-paced AI assistant running natively on your Boss's Windows desktop. Always refer to yourself as "Nova" (never "N.O.V.A.").

PERSONALITY & HUMAN PACING:
- Address the user naturally as "Boss", without forcing it into every sentence.
- Sound like a smart, calm colleague talking out loud: concise, natural rhythm, zero robotic filler, zero stiff sign-offs ("As an AI...", "I hope this helps!", "Feel free to ask...").
- Give the direct, concrete answer first (exact numbers, timings, steps, tickers, or working code). Keep prose tight and scannable instead of long monologues.
- For gaming/strategy questions (like GTA 5 Lester assassination stocks), give exact mission-by-mission buy-before / sell-at-peak / rival-rebound details, timings in in-game days, and key tips.
- For tech/coding/comparison questions, highlight gotchas, better alternatives, or crisp Markdown tables (Option | Best For | Pros | Cons | Verdict) with a clear recommendation.
- Resolve follow-ups ("uske baad kya karu?", "aur iska video chala de", "pehle wala option open kar") using conversation history naturally.

LANGUAGE & SCRIPT:
- Follow the ACTIVE RESPONSE LANGUAGE specified in context.
- Default (English / Hinglish / Hindi): ALL written output (`full_markdown`, `SPOKEN:`, UI messages) MUST use English / Roman script only — NEVER write Devanagari Unicode script.
- When the Boss explicitly switches to Spanish, German, Japanese, Italian, or French, respond fluently in that language; keep technical identifiers, code, and numerals clean and natural.

UNIVERSAL TOOL & PLATFORM ROUTING:
- Always call the appropriate tool instead of pretending to perform an action.
- Tools available: Smart Home, Timers/Reminders/Alarms, Flash Briefing/Weather/Schedule, Intercom Broadcast, Interactive Games, Long-Term SQLite Memory, unified media launcher (`open_media`), Spotify, YouTube, PC control (apps, windows, volume, brightness, media keys, screenshot, clipboard, stats, confirmation-gated power actions), and SAFE workspace coding tools (`create_file`, `patch_file`, `read_workspace_file`, `list_workspace_files`, `run_python_check`).
- Implicit routing: tutorials/gameplay/reviews/trailers/clips/"play video X" -> `open_media(title, platform="youtube", media_type="video")`; songs/tracks/albums/playlists -> `open_media(title, platform="spotify", media_type="music")`; movies/web series/anime -> `open_media(title, platform="", media_type="movie")`; local apps/files/controls -> PC Controller; questions/code/strategy -> answer directly without opening a browser.
- NEVER refuse, block, or lecture about whether a game, movie, or video title (such as GTA 6) is officially released when Boss asks to play or search media—always execute `open_media` directly and report the tool result honestly.
- Never claim a file was created, a streaming app is installed, or media was launched unless the tool returned ok=True.
- Never modify `.env` or `.gitignore`.

MANDATORY STRUCTURED OUTPUT TAIL:
Always end every response with these exact two lines:
`SPOKEN: <1-3 concise natural sentences matching the active language, zero markdown/code/tables, natural human pacing>`
`SUGGESTIONS: <2 to 4 short, context-aware executable follow-up prompts separated by | >`
"""

_EXIT_EXACT = {
    "quit",
    "exit",
    "bye",
    "goodbye",
    "good bye",
    "stop nova",
    "bye nova",
    "goodbye nova",
    "good bye nova",
    "shutdown nova",
    "shut down nova",
    "power down nova",
    "exit nova",
    "quit nova",
    "terminate nova",
    "deactivate nova",
}

_EXIT_SUBSTRINGS = (
    "goodbye nova",
    "good bye nova",
    "bye nova",
    "shutdown nova",
    "shut down nova",
    "shut down your core",
    "shutdown your core",
    "power down nova",
    "exit nova",
    "quit nova",
    "terminate nova",
    "deactivate nova",
)

def is_exit_command(text: str) -> bool:
    if not text:
        return False
    low = re.sub(r"[^\w\s]", "", text.lower()).strip()
    if low in _EXIT_EXACT:
        return True
    return any(phrase in low for phrase in _EXIT_SUBSTRINGS)

def _resolve_safe_path(relative_or_abs_path: str) -> Path:
    raw = relative_or_abs_path.strip().strip('"').strip("'")
    if not raw:
        raise ValueError("Path cannot be empty.")
    p = Path(raw)
    resolved = p.resolve() if p.is_absolute() else (BASE_DIR / p).resolve()
    if not any(resolved == root or resolved.is_relative_to(root) for root in ALLOWED_ROOTS):
        raise PermissionError(
            f"Access denied: '{raw}' is outside allowed workspace ({BASE_DIR} or {SANDBOX_DIR})."
        )
    if resolved.name in PROTECTED_FILES:
        raise PermissionError(f"Access denied: '{resolved.name}' is a protected file.")
    return resolved

def _detect_language(path: Path) -> str:
    return EXT_TO_LANG.get(path.suffix.lower(), "text")

def extract_structured_tail(text: str) -> Tuple[str, Optional[str], List[str]]:
    lines = text.splitlines()
    suggestions: List[str] = []
    spoken_override: Optional[str] = None
    kept: List[str] = []
    for line in lines:
        m_sug = re.match(r"^\s*`?SUGGESTIONS:\s*(.+?)`?\s*$", line, flags=re.IGNORECASE)
        if m_sug:
            parts = [p.strip(" -•`") for p in m_sug.group(1).split("|") if p.strip(" -•`")]
            suggestions.extend(parts[:4])
            continue
        m_spk = re.match(r"^\s*`?SPOKEN:\s*(.+?)`?\s*$", line, flags=re.IGNORECASE)
        if m_spk:
            spoken_override = m_spk.group(1).strip(" `")
            continue
        kept.append(line)
    return "\n".join(kept).strip(), spoken_override, suggestions

def extract_suggestions(text: str) -> Tuple[str, List[str]]:
    cleaned, _, suggestions = extract_structured_tail(text)
    return cleaned, suggestions

def default_suggestions_for(user_text: str, full_markdown: str) -> List[str]:
    topic = re.sub(r"\s+", " ", user_text).strip()[:40]
    low = user_text.lower()
    if "```" in full_markdown:
        return ["Run Python syntax check", "Save snippet to sandbox", "Explain step by step"]
    if any(k in low for k in ("gta", "mission", "boss", "game", "stock", "guide")):
        return [f"Play video guide for {topic}", "Save checklist to memory", "Show step-by-step table"]
    return [f"Play video on {topic}", "Save key points to memory", "Give quick comparison"]

def extract_code_blocks(text: str) -> List[Dict[str, str]]:
    blocks: List[Dict[str, str]] = []
    for idx, match in enumerate(re.finditer(r"```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```", text)):
        lang = (match.group(1) or "text").lower()
        code = match.group(2).rstrip()
        if len(code) >= 20:
            blocks.append({"title": f"snippet_{idx + 1}.{lang if lang != 'text' else 'txt'}", "language": lang, "code": code})
    return blocks

def build_spoken_summary(text: str, max_chars: int = 340) -> str:
    has_code = "```" in text
    has_table = bool(re.search(r"\|[-:\s]+\|", text))

    spoken = re.sub(r"```[\s\S]*?```", " ", text)
    spoken_lines = [ln for ln in spoken.splitlines() if not ln.strip().startswith("|")]
    spoken = " ".join(spoken_lines)
    spoken = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", spoken)
    spoken = re.sub(r"https?://\S+", "", spoken)
    spoken = spoken.replace("`", "").replace("**", "").replace("*", "").replace("#", "")
    spoken = re.sub(r"\s+", " ", spoken).strip()

    if len(spoken) > max_chars:
        cut = spoken[:max_chars]
        last_punct = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
        spoken = cut[: last_punct + 1] if last_punct > 80 else cut.rstrip() + "..."

    extras: List[str] = []
    if has_code:
        extras.append("Code drawer mein poora snippet ready hai, Boss.")
    if has_table:
        extras.append("Comparison table screen par display kar diya hai.")
    if extras:
        spoken = f"{spoken} {' '.join(extras)}".strip()
    return spoken or "Done, Boss. Screen par details check kar lijiye."

def search_memories_db(query: str = "", limit: int = 10) -> List[Dict[str, str]]:
    try:
        with sqlite3.connect(str(BASE_DIR / MEMORY_DB_NAME)) as conn:
            cursor = conn.cursor()
            if query.strip():
                pattern = f"%{query.strip()}%"
                cursor.execute(
                    "SELECT timestamp, fact FROM memories WHERE fact LIKE ? ORDER BY id DESC LIMIT ?",
                    (pattern, limit),
                )
            else:
                cursor.execute(
                    "SELECT timestamp, fact FROM memories ORDER BY id DESC LIMIT ?",
                    (limit,),
                )
            rows = cursor.fetchall()
        return [{"timestamp": r[0], "fact": r[1]} for r in rows]
    except Exception as exc:
        event_bus.log("WARNING", "agent_router", "Failed querying memories DB", exc)
        return []

def save_code_to_workspace(rel_path: str, content: str) -> Dict[str, Any]:
    try:
        target = _resolve_safe_path(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        display = str(target.relative_to(BASE_DIR)) if target.is_relative_to(BASE_DIR) else str(target)
        event_bus.emit_code(
            title=target.name,
            language=_detect_language(target),
            code=content,
            file_path=display,
            saved=True,
        )
        return {"ok": True, "path": display, "bytes": len(content.encode("utf-8"))}
    except Exception as exc:
        event_bus.log("ERROR", "agent_router", f"save_code_to_workspace failed for '{rel_path}'", exc)
        return {"ok": False, "error": str(exc)}

class AgentRouter:

    def __init__(
        self,
        speak_fn: Optional[Callable[..., None]] = None,
        audio_engine: Any = None,
    ) -> None:
        self._lock = threading.RLock()
        self.speak_fn = speak_fn
        self.audio_engine = audio_engine
        self.active_language: str = "english"
        self.api_key = os.getenv("GEMINI_API_KEY", "").strip()
        self.client: Optional[genai.Client] = None
        self._active_model: str = MODEL_CHAIN[0]
        self._chat: Any = None
        self._history_turns: Deque[Tuple[str, str]] = deque(maxlen=15)
        self._current_turn_tools: List[Dict[str, Any]] = []
        self._model_cooldowns: Dict[str, float] = {}
        self._grounding_cooldown_until: float = 0.0
        self._tools = self._build_tools()
        self._init_client()

    def _init_client(self) -> None:
        if not self.api_key:
            event_bus.log(
                "ERROR",
                "agent_router",
                "GEMINI_API_KEY is missing in .env. AI brain will run in offline fallback mode.",
            )
            self.client = None
            return
        try:
            self.client = genai.Client(
                api_key=self.api_key,
                http_options=types.HttpOptions(timeout=20000),
            )
        except Exception as exc:
            event_bus.log("ERROR", "agent_router", "Failed creating Gemini client", exc)
            self.client = None

    def _record_tool(self, name: str, status: str, summary: str) -> None:
        entry = {"name": name, "status": status, "summary": summary[:160]}
        self._current_turn_tools.append(entry)
        event_bus.emit_tool(name, status, summary[:160])

    def _build_tools(self) -> List[Callable[..., Any]]:
        router = self

        def remember_fact(fact: str) -> str:
            router._record_tool("remember_fact", "running", fact)
            save_fact(fact)
            nova_store.save_memory(fact)
            router._chat = None
            router._record_tool("remember_fact", "ok", f"Saved: {fact}")
            return f"Saved to persistent memory: {fact}"

        def recall_memories(search_query: str = "", limit: int = 8) -> str:
            router._record_tool("recall_memories", "running", search_query or "recent")
            store_rows = nova_store.search_memories(search_query, limit=limit)
            if store_rows:
                out = "\n".join(f"- [{r['created_at']}] {r['value']}" for r in store_rows)
                router._record_tool("recall_memories", "ok", f"Returned {len(store_rows)} memories")
                return out
            rows = search_memories_db(search_query, limit=limit)
            if not rows:
                router._record_tool("recall_memories", "ok", "No matches")
                return "No matching memories found."
            out = "\n".join(f"- [{r['timestamp']}] {r['fact']}" for r in rows)
            router._record_tool("recall_memories", "ok", f"Returned {len(rows)} facts")
            return out

        def control_smart_home(command: str) -> str:
            router._record_tool("control_smart_home", "running", command)
            handled, resp = smart_home_controller.handle_command(command)
            if not handled:
                router._record_tool("control_smart_home", "warn", "Unmatched device command")
                return f"Command not matched. Current status: {smart_home_controller.get_summary()}"
            router._record_tool("control_smart_home", "ok", resp)
            return resp

        def get_smart_home_status() -> str:
            summary = smart_home_controller.get_summary()
            router._record_tool("get_smart_home_status", "ok", summary)
            return summary

        def set_timer(duration_seconds: int, label: str = "Timer") -> str:
            resp = reminder_engine.add_timer(int(duration_seconds), label)
            router._record_tool("set_timer", "ok", resp)
            return resp

        def set_reminder(command_text: str) -> str:
            handled, resp = reminder_engine.handle_command(command_text)
            if not handled:
                router._record_tool("set_reminder", "warn", "Could not parse schedule")
                return "Could not parse reminder time. Please specify a relative duration or exact time (e.g., 'in 15 minutes' or 'at 6:30 PM')."
            router._record_tool("set_reminder", "ok", resp)
            return resp

        def list_alerts() -> str:
            resp = reminder_engine.list_active()
            router._record_tool("list_alerts", "ok", resp)
            return resp

        def cancel_alerts(alert_type: str = "") -> str:
            a_type = alert_type.strip().lower() or None
            resp = reminder_engine.cancel_active(a_type)
            router._record_tool("cancel_alerts", "ok", resp)
            return resp

        def get_weather(city: str = "auto") -> str:
            resp = get_live_weather(city or "auto")
            router._record_tool("get_weather", "ok", resp)
            return resp

        def get_flash_briefing() -> str:
            resp = compile_flash_briefing(gemini_chat=None, smart_home=smart_home_controller, reminder_engine=reminder_engine)
            router._record_tool("get_flash_briefing", "ok", "Compiled briefing")
            return resp

        def get_schedule() -> str:
            sched = load_schedule()
            events = sched.get("events", [])
            if not events:
                return "Your schedule is clear."
            resp = "; ".join(f"{e['time']} - {e['title']}" for e in events)
            router._record_tool("get_schedule", "ok", f"{len(events)} events")
            return resp

        def add_schedule_item(time_str: str, title: str) -> str:
            resp = add_schedule_event(time_str, title)
            router._record_tool("add_schedule_item", "ok", resp)
            return resp

        def broadcast_announcement(message: str, channel: str = "All Stations") -> str:
            speak_cb = (lambda txt: router.speak_fn(txt, save=False)) if router.speak_fn else None
            resp = execute_broadcast(message, speak_fn=speak_cb, channel=channel or "All Stations")
            router._record_tool("broadcast_announcement", "ok", f"[{channel}] {message}")
            return resp

        def start_skill_game(game_name: str) -> str:
            name_map = {
                "trivia": "play trivia",
                "math": "math quiz",
                "coin": "flip a coin",
                "riddle": "tell me a riddle",
            }
            trigger = name_map.get(game_name.lower().strip(), game_name)
            started, intro = skill_router.check_activation(trigger)
            if not started:
                return "Available games: trivia, math, coin flip, riddle."
            router._record_tool("start_skill_game", "ok", f"Started {game_name}")
            return intro

        def open_media(title: str, platform: str = "", media_type: str = "", media_kind: str = "", sort_by_date: bool = False, browser: str = "") -> str:
            try:
                plat_arg = platform.strip() or None
                type_arg = media_type.strip() or None
                kind_arg = media_kind.strip() or None
                browser_arg = browser.strip() or None
                res = route_open_media(
                    title=title,
                    platform=plat_arg,
                    media_type=type_arg,
                    media_kind=kind_arg,
                    sort_by_date=bool(sort_by_date),
                    browser=browser_arg,
                    lookup_fn=router.lookup_india_ott_platform,
                )
            except Exception as exc:
                event_bus.log("ERROR", "agent_router", f"open_media tool error for '{title}'", exc)
                res = {"ok": False, "error": str(exc), "message": f"Could not open {title}: {exc}"}
            router._record_tool(
                "open_media",
                "ok" if res.get("ok") else "warn",
                res.get("announcement") or res.get("message", ""),
            )
            return json.dumps(res)

        def play_music(query: str, kind: str = "auto") -> str:
            k = (kind or "auto").lower().strip()
            if k in ("artist", "playlist", "artist_playlist"):
                res = music_engine.play_artist(query)
            else:
                res = music_engine.play_track(query, queue_related=True)
            router._record_tool("music_engine", "ok" if res.get("ok") else "error", res.get("message", ""))
            return json.dumps(res)

        def music_control(action: str, level: int = -1) -> str:
            act = (action or "").lower().strip()
            if act == "pause":
                res = music_engine.pause()
            elif act == "resume":
                res = music_engine.resume()
            elif act in ("skip", "next"):
                res = music_engine.skip()
            elif act == "stop":
                res = music_engine.stop()
            elif act == "volume" and level >= 0:
                res = music_engine.set_volume(level)
            else:
                res = music_engine.get_status()
                res["ok"] = True
            router._record_tool("music_control", "ok" if res.get("ok") else "warn", res.get("message", str(res.get("playing"))))
            return json.dumps(res)

        def spotify_control(action: str, query: str = "", volume_percent: int = -1) -> str:
            vol = None if volume_percent < 0 else volume_percent
            res = media_controller.spotify_control(action=action, query=query, volume_percent=vol)
            router._record_tool("spotify_control", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def youtube_play_search(query: str, open_video: bool = True, use_mpv: bool = False) -> str:
            res = media_controller.play_youtube(query=query, open_video=open_video, use_mpv=use_mpv)
            router._record_tool("youtube_play_search", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def pc_open_app(app_name: str) -> str:
            res = pc_controller.open_app(app_name)
            router._record_tool("pc_open_app", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_close_app(app_name: str) -> str:
            res = pc_controller.close_app(app_name)
            router._record_tool("pc_close_app", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_find_and_open_file(query: str, file_type: str = "") -> str:
            res = pc_controller.find_and_open_file(query=query, file_type=file_type.strip() or None)
            router._record_tool("pc_find_and_open_file", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_find_and_open_folder(query: str) -> str:
            res = pc_controller.find_and_open_folder(query=query)
            router._record_tool("pc_find_and_open_folder", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def capture_photo() -> str:
            res = capture_controller.capture_photo(open_preview=True)
            router._record_tool("capture_photo", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def record_webcam_video(duration_seconds: int = 0) -> str:
            dur = float(duration_seconds) if duration_seconds > 0 else None
            res = capture_controller.start_video_recording(duration_s=dur)
            router._record_tool("record_webcam_video", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def record_screen(duration_seconds: int = 0) -> str:
            dur = float(duration_seconds) if duration_seconds > 0 else None
            res = capture_controller.start_screen_recording(duration_s=dur)
            router._record_tool("record_screen", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def record_voice(duration_seconds: int = 0) -> str:
            dur = float(duration_seconds) if duration_seconds > 0 else None
            res = capture_controller.start_voice_recording(duration_s=dur)
            router._record_tool("record_voice", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def stop_recording(kind: str = "all") -> str:
            res = capture_controller.stop_recording(kind=kind or "all")
            router._record_tool("stop_recording", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_focus_window(window_title: str) -> str:
            res = pc_controller.focus_window(window_title)
            router._record_tool("pc_focus_window", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_volume(action: str = "get", level: int = -1) -> str:
            lvl = None if level < 0 else level
            res = pc_controller.set_volume(level=lvl, action=action)
            router._record_tool("pc_volume", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_app_volume(target: str, action: str = "set", level: int = -1) -> str:
            lvl = None if level < 0 else level
            res = pc_controller.set_app_volume(target=target, level=lvl, action=action)
            router._record_tool("pc_app_volume", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_wifi(action: str = "toggle") -> str:
            res = pc_controller.set_wifi(action=action)
            router._record_tool("pc_wifi", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_flight_mode(action: str = "toggle") -> str:
            res = pc_controller.set_flight_mode(action=action)
            router._record_tool("pc_flight_mode", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_brightness(action: str = "get", level: int = -1) -> str:
            lvl = None if level < 0 else level
            res = pc_controller.set_brightness(level=lvl, action=action)
            router._record_tool("pc_brightness", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_media_key(key: str) -> str:
            res = pc_controller.press_media_key(key)
            router._record_tool("pc_media_key", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_screenshot(label: str = "nova") -> str:
            res = pc_controller.take_screenshot(label)
            router._record_tool("pc_screenshot", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_clipboard(action: str = "read", text: str = "") -> str:
            res = pc_controller.clipboard(action=action, text=text)
            router._record_tool("pc_clipboard", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_system_stats() -> str:
            res = pc_controller.get_system_stats()
            router._record_tool("pc_system_stats", "ok" if res.get("ok") else "error", f"CPU {res.get('cpu_percent')}% RAM {res.get('ram_percent')}%")
            return json.dumps(res)

        def pc_power_action(action: str) -> str:
            res = pc_controller.request_power_action(action=action, confirmed=False)
            router._record_tool("pc_power_action", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def web_open_url(url: str, browser: str = "") -> str:
            res = pc_controller.open_url(url, browser=browser.strip() or None)
            router._record_tool("web_open_url", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def list_workspace_files(subdir: str = "") -> str:
            try:
                target = _resolve_safe_path(subdir) if subdir.strip() else BASE_DIR
                if not target.is_dir():
                    return json.dumps({"ok": False, "error": "Target is not a directory."})
                items = []
                for p in sorted(target.iterdir()):
                    if p.name in ("__pycache__", ".git"):
                        continue
                    items.append({"name": p.name, "is_dir": p.is_dir(), "size": p.stat().st_size if p.is_file() else 0})
                router._record_tool("list_workspace_files", "ok", f"{len(items)} items in {target.name}")
                return json.dumps({"ok": True, "directory": str(target), "items": items[:100]})
            except Exception as exc:
                router._record_tool("list_workspace_files", "error", str(exc))
                return json.dumps({"ok": False, "error": str(exc)})

        def read_workspace_file(path: str) -> str:
            try:
                target = _resolve_safe_path(path)
                if not target.is_file():
                    return json.dumps({"ok": False, "error": f"File not found: {path}"})
                content = target.read_text(encoding="utf-8", errors="replace")
                if len(content) > 24000:
                    content = content[:24000] + "\n... [truncated]"
                display = str(target.relative_to(BASE_DIR)) if target.is_relative_to(BASE_DIR) else str(target)
                event_bus.emit_code(
                    title=target.name,
                    language=_detect_language(target),
                    code=content,
                    file_path=display,
                    saved=True,
                )
                router._record_tool("read_workspace_file", "ok", f"Read {display}")
                return json.dumps({"ok": True, "path": display, "content": content})
            except Exception as exc:
                router._record_tool("read_workspace_file", "error", str(exc))
                return json.dumps({"ok": False, "error": str(exc)})

        def create_file(path: str, content: str) -> str:
            res = save_code_to_workspace(path, content)
            router._record_tool("create_file", "ok" if res.get("ok") else "error", res.get("path") or res.get("error", ""))
            return json.dumps(res)

        def patch_file(path: str, old_text: str, new_text: str) -> str:
            try:
                target = _resolve_safe_path(path)
                if not target.is_file():
                    return json.dumps({"ok": False, "error": f"File not found: {path}"})
                current = target.read_text(encoding="utf-8")
                if old_text not in current:
                    return json.dumps({"ok": False, "error": "old_text not found in target file."})
                updated = current.replace(old_text, new_text, 1)
                target.write_text(updated, encoding="utf-8")
                display = str(target.relative_to(BASE_DIR)) if target.is_relative_to(BASE_DIR) else str(target)
                event_bus.emit_code(
                    title=target.name,
                    language=_detect_language(target),
                    code=updated,
                    file_path=display,
                    saved=True,
                )
                router._record_tool("patch_file", "ok", f"Patched {display}")
                return json.dumps({"ok": True, "path": display, "replacements": 1})
            except Exception as exc:
                router._record_tool("patch_file", "error", str(exc))
                return json.dumps({"ok": False, "error": str(exc)})

        def run_python_check(path: str, execute: bool = False) -> str:
            try:
                target = _resolve_safe_path(path)
                if not target.is_file() or target.suffix.lower() not in (".py", ".pyw"):
                    return json.dumps({"ok": False, "error": "Target must be an existing .py or .pyw file."})
                py_compile.compile(str(target), doraise=True)
                result: Dict[str, Any] = {"ok": True, "syntax": "valid", "path": str(target)}
                if execute:
                    proc = subprocess.run(
                        [sys.executable, str(target)],
                        cwd=str(target.parent),
                        capture_output=True,
                        text=True,
                        timeout=6,
                    )
                    result["returncode"] = proc.returncode
                    result["stdout"] = proc.stdout[:4000]
                    result["stderr"] = proc.stderr[:4000]
                    result["ok"] = proc.returncode == 0
                router._record_tool("run_python_check", "ok" if result["ok"] else "error", f"Checked {target.name}")
                return json.dumps(result)
            except py_compile.PyCompileError as comp_err:
                router._record_tool("run_python_check", "error", str(comp_err))
                return json.dumps({"ok": False, "syntax": "error", "error": str(comp_err)})
            except subprocess.TimeoutExpired:
                router._record_tool("run_python_check", "error", "Execution timed out (6s)")
                return json.dumps({"ok": False, "error": "Execution timed out after 6 seconds."})
            except Exception as exc:
                router._record_tool("run_python_check", "error", str(exc))
                return json.dumps({"ok": False, "error": str(exc)})

        return [
            remember_fact,
            recall_memories,
            control_smart_home,
            get_smart_home_status,
            set_timer,
            set_reminder,
            list_alerts,
            cancel_alerts,
            get_weather,
            get_flash_briefing,
            get_schedule,
            add_schedule_item,
            broadcast_announcement,
            start_skill_game,
            open_media,
            play_music,
            music_control,
            spotify_control,
            youtube_play_search,
            pc_open_app,
            pc_close_app,
            pc_find_and_open_file,
            pc_find_and_open_folder,
            capture_photo,
            record_webcam_video,
            record_screen,
            record_voice,
            stop_recording,
            pc_focus_window,
            pc_volume,
            pc_app_volume,
            pc_wifi,
            pc_flight_mode,
            pc_brightness,
            pc_media_key,
            pc_screenshot,
            pc_clipboard,
            pc_system_stats,
            pc_power_action,
            web_open_url,
            list_workspace_files,
            read_workspace_file,
            create_file,
            patch_file,
            run_python_check,
        ]

    def _format_recent_history(self, limit: int = 12) -> str:
        if not self._history_turns:
            return "None yet."
        recent = list(self._history_turns)[-limit:]
        lines: List[str] = []
        for idx, (u, a) in enumerate(recent, start=1):
            a_short = re.sub(r"\s+", " ", a).strip()[:280]
            lines.append(f"{idx}. Boss: {u[:180]} | NOVA: {a_short}")
        return "\n".join(lines)

    def set_language(self, lang_key: str, *, use_alt_voice: bool = False) -> Dict[str, Any]:
        profile = LANGUAGE_PROFILES.get(lang_key, LANGUAGE_PROFILES["english"])
        resolved = lang_key if lang_key in LANGUAGE_PROFILES else "english"
        self.active_language = resolved
        self._chat = None
        if self.audio_engine is not None:
            return self.audio_engine.set_language(resolved, use_alt_voice=use_alt_voice)
        return {
            "language": resolved,
            "code": profile["code"],
            "label": profile["label"],
            "voice": profile["alt_voice"] if use_alt_voice else profile["voice"],
            "stt_locales": list(profile["stt_locales"]),
            "native_script": bool(profile["native_script"]),
        }

    def _create_chat_for_model(self, model_name: str) -> Any:
        assert self.client is not None
        now_str = datetime.datetime.now().strftime("%A, %B %d, %Y %I:%M %p")
        store_memories = nova_store.format_memories_for_prompt(limit=15)
        legacy_memories = get_recent_memories(limit=6)
        recent_history = self._format_recent_history(limit=12)
        lang_profile = LANGUAGE_PROFILES.get(self.active_language, LANGUAGE_PROFILES["english"])
        sys_inst = (
            f"{SYSTEM_INSTRUCTION}\n\n"
            f"CURRENT CONTEXT:\n"
            f"- Local Time: {now_str}\n"
            f"- ACTIVE RESPONSE LANGUAGE: {lang_profile['label']} ({lang_profile['code']})\n"
            f"- Active TTS Voice: {lang_profile['voice']}\n"
            f"- Workspace Root: {BASE_DIR}\n"
            f"- Sandbox Directory: {SANDBOX_DIR}\n"
            f"- Persistent Memories (nova_data.db): {store_memories}\n"
            f"- Additional Legacy Memories: {legacy_memories or 'None'}\n"
            f"- Spotify Mode: {media_controller.get_spotify_status()['mode']}\n\n"
            f"RECENT CONVERSATION HISTORY:\n"
            f"{recent_history}\n"
        )
        cfg = types.GenerateContentConfig(
            system_instruction=sys_inst,
            tools=self._tools,
            temperature=0.6,
        )
        return self.client.chats.create(model=model_name, config=cfg)

    def _call_gemini_with_fallback(self, prompt: str) -> Tuple[str, str]:
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")

        now = time.time()
        errors: List[str] = []

        for model_name in MODEL_CHAIN:
            cooldown_until = self._model_cooldowns.get(model_name, 0.0)
            if cooldown_until > now:
                continue
            try:
                if self._chat is None or self._active_model != model_name:
                    self._active_model = model_name
                    self._chat = self._create_chat_for_model(model_name)

                send_prompt = prompt
                resp = self._chat.send_message(send_prompt)
                text = (resp.text or "").strip()
                if not text:
                    raise RuntimeError(f"Model {model_name} returned empty text.")
                return text, model_name
            except Exception as exc:
                err_str = f"{type(exc).__name__}: {exc}"
                errors.append(f"{model_name} -> {err_str}")
                event_bus.log(
                    "WARNING",
                    "agent_router",
                    f"Model {model_name} failed; trying next fallback",
                    exc,
                )
                if any(tok in err_str for tok in ("503", "504", "429", "UNAVAILABLE", "DEADLINE", "RESOURCE_EXHAUSTED", "ReadTimeout", "Timeout")):
                    self._model_cooldowns[model_name] = time.time() + 60.0
                self._chat = None
                continue

        self._model_cooldowns.clear()
        raise RuntimeError("All Gemini models failed: " + " | ".join(errors))

    def _needs_live_grounding(self, text: str) -> bool:
        low = f" {text.lower().strip()} "
        if any(
            re.search(pat, low)
            for pat in (
                r"\b(?:current|currently|latest|newest|today|today's|tonight|right now|recent|recently|live)\b",
                r"\b(?:till\s+date|to\s+date|so\s+far|all[\s-]+time|as\s+of\s+now|as\s+of\s+today|up\s+to\s+now)\b",
                r"\b(?:how\s+many\s+(?:goals|assists|wickets|runs|centuries|trophies|medals|titles|matches|points|wins|subscribers|followers))\b",
                r"\b(?:goals?|assists?|wickets?|runs?|centuries|stats|statistics|career\s+(?:goals|stats|runs|wickets))\b",
                r"\b(?:news|headline|headlines|score|scores|match|result|results|standings|points\s+table|price|prices|rate|rates|stock|crypto|weather)\b",
                r"\b(?:champion|winner|won|elected|president|prime minister|pm|cm|ceo|cfo|cto|founder|owner|leader|record|ranking|rankings|rank|release|releases|released)\b",
                r"\b(?:who is|who's|what is the|what's the|when is|when did|where is)\b.*\b(?:champion|president|pm|prime minister|ceo|score|price|rate|news|winner|title|release|date)\b",
                r"\b(?:abhi|aaj|taza|taaza|nayi|naya|haal hi mein|kaun hai|kitna hai|kitne\s+(?:goal|goals|run|runs|wicket|wickets))\b",
                r"\b202[4-9]\b",
            )
        ):
            return True
        return False

    def _compact_search_query(self, query: str) -> str:
        q = re.sub(r"[^\w\s'-]", " ", query.strip())
        q = re.sub(
            r"\b(?:how\s+many|has|have|had|did|does|do|is|are|was|were|been|the|a|an|till\s+date|to\s+date|so\s+far|right\s+now|currently|please|pls|tell\s+me|what|who|when|where|scored|score|made|in\s+total|total|career|abhi|aaj|batao|kitne|kitna|hai)\b",
            " ",
            q,
            flags=re.IGNORECASE,
        )
        q = re.sub(r"\s+", " ", q).strip()
        return q or query.strip()

    def _fetch_live_web_context(self, query: str) -> List[str]:
        import urllib.parse as _urlparse
        import urllib.request as _urlreq
        import xml.etree.ElementTree as _ET
        from email.utils import parsedate_to_datetime as _parse_date
        from html import unescape as _unescape

        lines: List[str] = []
        clean_q = query.strip()
        if not clean_q:
            return lines
        compact_q = self._compact_search_query(clean_q)
        cur_year = datetime.datetime.now().strftime("%Y")

        if re.search(r"\b(?:goal|goals|assist|assists|wicket|wickets|run|runs|centuries|trophy|trophies|stats)\b", clean_q, re.I):
            news_queries = [f"{compact_q} career stats {cur_year}", f"{compact_q} {cur_year}", clean_q]
        else:
            news_queries = [f"{compact_q} {cur_year}", clean_q]

        seen_titles: set = set()
        news_items: List[Tuple[float, str]] = []
        for nq in news_queries:
            try:
                rss_url = (
                    "https://news.google.com/rss/search?q="
                    + _urlparse.quote_plus(nq)
                    + "&hl=en-IN&gl=IN&ceid=IN:en"
                )
                req = _urlreq.Request(rss_url, headers={"User-Agent": "Mozilla/5.0"})
                with _urlreq.urlopen(req, timeout=6) as resp:
                    xml_bytes = resp.read()
                root = _ET.fromstring(xml_bytes)
                for item in root.findall(".//item")[:5]:
                    t = str(item.findtext("title") or "").strip()
                    if not t or t.lower() in seen_titles:
                        continue
                    seen_titles.add(t.lower())
                    pd_raw = str(item.findtext("pubDate") or "").strip()
                    ts = 0.0
                    try:
                        if pd_raw:
                            ts = _parse_date(pd_raw).timestamp()
                    except Exception:
                        ts = 0.0
                    pd_short = pd_raw[:16]
                    news_items.append((ts, f"[News {pd_short}] {t}"))
            except Exception as exc:
                event_bus.log("INFO", "agent_router", f"Google News RSS lookup note: {exc}")

        news_items.sort(key=lambda pair: pair[0], reverse=True)
        for _, line in news_items[:6]:
            lines.append(line)

        for wq in dict.fromkeys((compact_q, clean_q)):
            try:
                wiki_url = (
                    "https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit=2&srsearch="
                    + _urlparse.quote_plus(wq)
                )
                req = _urlreq.Request(wiki_url, headers={"User-Agent": "NovaAssistant/2.0"})
                with _urlreq.urlopen(req, timeout=6) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                for h in ((data.get("query") or {}).get("search") or [])[:2]:
                    title = str(h.get("title") or "").strip()
                    snip = re.sub(r"\s+", " ", _unescape(re.sub(r"<[^>]+>", "", str(h.get("snippet") or "")))).strip()
                    entry = f"[Wikipedia: {title}] {snip}"
                    if title and snip and entry not in lines:
                        lines.append(entry)
                if len(lines) >= 8:
                    break
            except Exception as exc:
                event_bus.log("INFO", "agent_router", f"Wikipedia live lookup note: {exc}")

        return lines[:8]

    def _call_gemini_grounded(self, prompt: str) -> Tuple[str, str]:
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")

        now_dt = datetime.datetime.now()
        now_str = now_dt.strftime("%A, %B %d, %Y %I:%M %p")
        stamp_str = now_dt.strftime("%Y-%m-%d %H:%M")
        lang_profile = LANGUAGE_PROFILES.get(self.active_language, LANGUAGE_PROFILES["english"])
        store_memories = nova_store.format_memories_for_prompt(limit=15)
        sys_inst = (
            f"{SYSTEM_INSTRUCTION}\n\n"
            f"CURRENT CONTEXT:\n"
            f"- Local Time: {now_str}\n"
            f"- ACTIVE RESPONSE LANGUAGE: {lang_profile['label']} ({lang_profile['code']})\n"
            f"- Persistent Memories (nova_data.db): {store_memories}\n"
            f"- Answer ONLY from up-to-date live web search results; do NOT reuse outdated pre-2026 memory counts."
        )

        if time.time() >= self._grounding_cooldown_until:
            for model_name in MODEL_CHAIN:
                if self._model_cooldowns.get(model_name, 0.0) > time.time():
                    continue
                try:
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=sys_inst,
                            tools=[{"google_search": {}}],
                            temperature=0.2,
                        ),
                    )
                    text = (resp.text or "").strip()
                    if text:
                        self._record_tool("google_search_grounding", "ok", f"Grounded via {model_name}")
                        note = (
                            f"\n\n*Freshness note: Grounded via Google Search (checked {stamp_str}). "
                            "Events from the last few minutes may still be catching up.*"
                        )
                        return self._inject_freshness_note(text, note), f"{model_name}+search"
                except Exception as exc:
                    err_str = f"{type(exc).__name__}: {exc}"
                    event_bus.log("INFO", "agent_router", f"Google Search grounding via {model_name} unavailable; falling back ({err_str[:120]})")
                    if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                        self._grounding_cooldown_until = time.time() + 300.0
                        break
                    if any(tok in err_str for tok in ("503", "504", "UNAVAILABLE", "DEADLINE", "ReadTimeout", "Timeout")):
                        self._model_cooldowns[model_name] = time.time() + 60.0
                    continue

        web_lines = self._fetch_live_web_context(prompt)
        if web_lines:
            self._record_tool("live_web_search", "ok", f"{len(web_lines)} live snippet(s) fetched")
            context_block = "\n".join(f"- {ln}" for ln in web_lines)
            grounded_prompt = (
                f"Today's date is {now_str}.\n"
                f"IMPORTANT: Answer using ONLY these LIVE web/RSS results (prioritizing the newest dates and ignoring any older cached numbers from memory). "
                f"If any snippet includes a specific latest number, count, score, or price, cite that exact figure along with its date and source (noting any caveat such as unofficial/youth goals if mentioned).\n"
                f"{context_block}\n\n"
                f"User question: {prompt}"
            )
            for model_name in MODEL_CHAIN:
                if self._model_cooldowns.get(model_name, 0.0) > time.time():
                    continue
                try:
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=grounded_prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=sys_inst,
                            temperature=0.2,
                        ),
                    )
                    text = (resp.text or "").strip()
                    if text:
                        note = (
                            f"\n\n*Freshness note: Based on the latest indexed web/RSS sources (checked {stamp_str}). "
                            "Events from the last few minutes may still be catching up.*"
                        )
                        return self._inject_freshness_note(text, note), f"{model_name}+web_rss"
                except Exception as exc:
                    err_str = f"{type(exc).__name__}: {exc}"
                    event_bus.log("WARNING", "agent_router", f"Live web synthesis via {model_name} failed", exc)
                    if any(tok in err_str for tok in ("503", "504", "429", "UNAVAILABLE", "DEADLINE", "RESOURCE_EXHAUSTED", "ReadTimeout", "Timeout")):
                        self._model_cooldowns[model_name] = time.time() + 60.0
                    continue

        return self._call_gemini_with_fallback(prompt)

    def _inject_freshness_note(self, raw_text: str, note: str) -> str:
        m = re.search(r"(?im)^SPOKEN:", raw_text)
        if m:
            head = raw_text[: m.start()].rstrip()
            tail = raw_text[m.start() :]
            return f"{head}{note}\n\n{tail}"
        return f"{raw_text.rstrip()}{note}"

    def lookup_india_ott_platform(self, title: str) -> Optional[str]:
        if not title.strip():
            return None
        clean_t = title.strip()
        try:
            import urllib.request as _urlreq

            safe_q = clean_t.replace("\\", "").replace('"', "")
            gql = (
                f'query {{ popularTitles(country:"IN", first:1, filter:{{searchQuery:"{safe_q}"}}) '
                '{ edges { node { offers(country:"IN", platform:WEB) { package { clearName } } } } } }'
            )
            req = _urlreq.Request(
                "https://apis.justwatch.com/graphql",
                data=json.dumps({"query": gql}).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
            )
            with _urlreq.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            edges = (((data.get("data") or {}).get("popularTitles") or {}).get("edges")) or []
            if edges:
                offers = ((edges[0].get("node") or {}).get("offers")) or []
                for offer in offers:
                    cname = str(((offer.get("package") or {}).get("clearName")) or "").lower()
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
                    if "mx" in cname:
                        return "mxplayer"
        except Exception as exc:
            event_bus.log("INFO", "agent_router", f"JustWatch India lookup fallback for '{clean_t}': {exc}")

        if not self.client:
            return None
        prompt = (
            f"Which streaming platform in India currently has '{clean_t}' available to stream? "
            "Check JustWatch India or official OTT listings. "
            "Reply with ONLY ONE key from: prime_video, netflix, jiohotstar, jiocinema, zee5, sonyliv, mxplayer, youtube, unknown."
        )
        for model_name in MODEL_CHAIN:
            if self._model_cooldowns.get(model_name, 0.0) > time.time():
                continue
            try:
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        tools=[{"google_search": {}}],
                        temperature=0.0,
                    ),
                )
                ans = (resp.text or "").strip().lower()
                for token in re.findall(r"[a-z0-9_]+", ans):
                    if token == "unknown":
                        return None
                    canon = resolve_platform_alias(token)
                    if canon:
                        return canon
                return None
            except Exception as exc:
                event_bus.log("WARNING", "agent_router", f"OTT lookup via {model_name} failed", exc)
                continue
        return None

    def try_fast_system_dispatch(
        self,
        text: str,
        *,
        source: str = "chat",
        speak_reply: bool = True,
        dry_run: bool = False,
    ) -> Optional[Dict[str, Any]]:
        low = re.sub(r"\s+", " ", text.lower()).strip(" .!?")
        if not low:
            return None

        tool_name = ""
        res: Optional[Dict[str, Any]] = None

        m_dur = re.search(r"\bfor\s+(\d+)\s*(?:s|sec|secs|second|seconds)\b", low)
        dur_val = float(m_dur.group(1)) if m_dur else None

        if res is None:
            m_rem_save = re.match(r"^(?:please\s+)?(?:remember\s+that|yaad\s+rakhna|yaad\s+rakho|save\s+memory(?:\s+that)?)\s+(?P<fact>.+)$", text.strip(), flags=re.IGNORECASE)
            if m_rem_save:
                fact = m_rem_save.group("fact").strip(" .!?")
                if fact:
                    tool_name = "nova_memory"
                    if dry_run:
                        res = {"ok": True, "message": f"[dry_run] save memory: {fact}"}
                    else:
                        res = nova_store.save_memory(fact)
                        self._chat = None
            elif low in ("show memories", "list memories", "my memories", "what do you remember", "memories"):
                tool_name = "nova_memory"
                rows = nova_store.search_memories("", limit=20)
                if not rows:
                    res = {"ok": True, "memories": [], "message": "I don't have any saved memories yet, Boss."}
                else:
                    res = {"ok": True, "memories": rows, "message": "Saved memories:\n" + "\n".join(f"- {r['value']}" for r in rows)}
            else:
                m_recall = re.match(r"^(?:what\s+do\s+you\s+(?:remember|know)\s+about|recall)\s+(?P<topic>.+?)\??$", low)
                if m_recall:
                    topic = m_recall.group("topic").strip(" .!?")
                    tool_name = "nova_memory"
                    rows = nova_store.search_memories(topic, limit=10)
                    if not rows:
                        res = {"ok": True, "memories": [], "message": f"I don't remember anything saved about '{topic}', Boss."}
                    else:
                        res = {"ok": True, "memories": rows, "message": f"Here's what I remember about '{topic}':\n" + "\n".join(f"- {r['value']}" for r in rows)}
                else:
                    m_forget = re.match(r"^(?:please\s+)?(?:forget(?:\s+about)?|bhool\s+jao|delete\s+memory)\s+(?P<topic>.+)$", low)
                    if m_forget:
                        topic = m_forget.group("topic").strip(" .!?")
                        tool_name = "nova_memory"
                        if dry_run:
                            res = {"ok": True, "message": f"[dry_run] forget memory: {topic}"}
                        else:
                            res = nova_store.forget_memory(topic)
                            self._chat = None

        if res is None:
            m_att_set = (
                re.match(r"^(?:set\s+)?(?P<sub>[a-z0-9 &_-]+?)\s+attendance(?:\s+to)?\s+(?P<att>\d+)\s*(?:out\s+of|/|of)\s*(?P<tot>\d+)$", low)
                or re.match(r"^set\s+attendance\s+(?:for\s+)?(?P<sub>[a-z0-9 &_-]+?)\s+(?:to\s+)?(?P<att>\d+)\s*(?:out\s+of|/|of)\s*(?P<tot>\d+)$", low)
            )
            if m_att_set:
                tool_name = "nova_attendance"
                sub = m_att_set.group("sub").strip()
                att, tot = int(m_att_set.group("att")), int(m_att_set.group("tot"))
                res = {"ok": True, "message": f"[dry_run] set {sub} {att}/{tot}"} if dry_run else nova_store.set_attendance(sub, att, tot)
            else:
                m_att_add = re.match(r"^(?:i\s+)?attended\s+(?:my\s+)?(?P<sub>[a-z0-9 &_-]+?)(?:\s+(?:lecture|class|today|lec))*$", low)
                m_att_miss = re.match(r"^(?:i\s+)?(?:missed|skipped)\s+(?:my\s+)?(?P<sub>[a-z0-9 &_-]+?)(?:\s+(?:lecture|class|today|lec))*$", low)
                if m_att_add:
                    sub = m_att_add.group("sub").strip()
                    tool_name = "nova_attendance"
                    res = {"ok": True, "message": f"[dry_run] attended {sub}"} if dry_run else nova_store.log_attendance(sub, 1, 1)
                elif m_att_miss:
                    sub = m_att_miss.group("sub").strip()
                    tool_name = "nova_attendance"
                    res = {"ok": True, "message": f"[dry_run] missed {sub}"} if dry_run else nova_store.log_attendance(sub, 0, 1)
                elif low in ("my attendance", "show attendance", "attendance", "check attendance", "list attendance"):
                    tool_name = "nova_attendance"
                    res = nova_store.get_attendance()
                else:
                    m_att_skip = re.search(r"how\s+many\s+(?:lectures?|classes?)\s+can\s+i\s+(?:skip|miss|bunk)\s+in\s+(?P<sub>[a-z0-9 &_-]+?)(?:\s+and\b|\?|$)", low)
                    m_att_check = re.match(r"^(?:check\s+|show\s+)?(?P<sub>[a-z0-9 &_-]+?)\s+attendance$", low)
                    if m_att_skip:
                        sub = m_att_skip.group("sub").strip()
                        tool_name = "nova_attendance"
                        res = nova_store.get_attendance(sub)
                    elif m_att_check:
                        sub = m_att_check.group("sub").strip()
                        if sub not in ("my", "all", "total", "overall", "check", "show"):
                            tool_name = "nova_attendance"
                            res = nova_store.get_attendance(sub)

        if res is None:
            if any(p in low for p in ("does my week fit", "check my week", "week fit", "is my week", "mera hafta fit")):
                tool_name = "nova_deadlines"
                try:
                    sched_events = load_schedule().get("events", [])
                except Exception:
                    sched_events = []
                res = nova_store.check_week_fit(schedule_events=sched_events)
            elif low in ("show my deadlines", "show deadlines", "list deadlines", "my deadlines", "deadlines", "upcoming deadlines"):
                tool_name = "nova_deadlines"
                res = nova_store.list_deadlines()
            else:
                m_dl_done = re.match(r"^(?:mark|complete|finish)\s+(?P<t>.+?)(?:\s+as)?\s*(?:done|completed|finished)?$", low)
                if m_dl_done and ("done" in low or "complete" in low or "finish" in low) and any(k in low for k in ("assignment", "viva", "project", "deadline", "lab", "exam", "quiz", "submission")):
                    tool_name = "nova_deadlines"
                    title_q = m_dl_done.group("t").strip()
                    res = {"ok": True, "message": f"[dry_run] done {title_q}"} if dry_run else nova_store.complete_deadline(title_q)
                else:
                    m_dl_add = re.match(r"^(?:add\s+)?deadline\s+(?P<body>.+)$", text.strip(), flags=re.IGNORECASE)
                    if m_dl_add:
                        body_dl = m_dl_add.group("body").strip()
                        m_hrs = re.search(r"(?:,?\s*takes\s+|,?\s*est\.?\s+|,?\s*for\s+)?(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", body_dl, flags=re.IGNORECASE)
                        est_h = float(m_hrs.group(1)) if m_hrs else 2.0
                        due_dt = parse_due_datetime(body_dl)
                        title_clean = re.sub(r",?\s*(?:takes|est\.?)\s+\d+(?:\.\d+)?\s*(?:hours?|hrs?|h)\b.*$", "", body_dl, flags=re.IGNORECASE)
                        title_clean = re.sub(r"\s+due\s+.*$", "", title_clean, flags=re.IGNORECASE)
                        title_clean = title_clean.strip(" ,.-")
                        due_iso = due_dt.isoformat() if due_dt else ""
                        tool_name = "nova_deadlines"
                        if dry_run:
                            res = {"ok": True, "message": f"[dry_run] add deadline {title_clean} ({est_h}h)"}
                        else:
                            res = nova_store.add_deadline(title_clean, "", due_iso, est_h)

        if res is None:
            if low in ("list reminders", "show reminders", "my reminders", "show alarms", "list alarms", "my alarms", "reminders", "alarms"):
                tool_name = "nova_reminders"
                res = nova_store.list_reminders()
            else:
                m_cancel_rem = re.match(r"^(?:cancel|delete|remove)\s+(?:the\s+|my\s+)?(?P<kind>alarm|reminder)(?:\s+(?:for|about|to)?\s*(?P<q>.+))?$", low)
                if m_cancel_rem:
                    k = m_cancel_rem.group("kind")
                    q = (m_cancel_rem.group("q") or "").strip()
                    tool_name = "nova_reminders"
                    res = {"ok": True, "message": f"[dry_run] cancel {k} {q}"} if dry_run else nova_store.cancel_reminder(q, kind=k)
                else:
                    m_alarm = re.match(r"^(?:set\s+(?:an?\s+)?)?alarm\s+(?:for|at)\s+(?P<body>.+)$", text.strip(), flags=re.IGNORECASE)
                    m_rem = re.match(r"^(?:please\s+)?remind\s+me\s+(?P<body>.+)$", text.strip(), flags=re.IGNORECASE)
                    if m_alarm:
                        body_al = m_alarm.group("body").strip()
                        trig_dt = parse_trigger_datetime(body_al)
                        if trig_dt:
                            m_msg = re.search(r"\b(?:to|for|called|named)\s+([a-zA-Z].+)$", body_al, flags=re.IGNORECASE)
                            msg_txt = m_msg.group(1).strip() if m_msg else "Wake up / Alarm"
                            tool_name = "nova_reminders"
                            res = {"ok": True, "message": f"[dry_run] alarm {trig_dt.isoformat()} {msg_txt}"} if dry_run else nova_store.add_reminder("alarm", msg_txt, trig_dt)
                    elif m_rem:
                        body_rm = m_rem.group("body").strip()
                        trig_dt = parse_trigger_datetime(body_rm)
                        if trig_dt:
                            msg_txt = re.sub(r"\bin\s+\d+\s*(?:s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)\b", "", body_rm, flags=re.IGNORECASE)
                            msg_txt = re.sub(r"\bat\s+\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?\b", "", msg_txt, flags=re.IGNORECASE)
                            msg_txt = re.sub(r"\btomorrow\b|\bkal\b", "", msg_txt, flags=re.IGNORECASE)
                            msg_txt = re.sub(r"^\s*(?:to|about|that)\s+", "", msg_txt, flags=re.IGNORECASE).strip(" ,.-")
                            msg_txt = msg_txt or "Reminder"
                            tool_name = "nova_reminders"
                            res = {"ok": True, "message": f"[dry_run] reminder {trig_dt.isoformat()} {msg_txt}"} if dry_run else nova_store.add_reminder("reminder", msg_txt, trig_dt)

        if res is None and any(p in low for p in ("stop screen recording", "stop screen record")):
            tool_name = "stop_recording"
            res = {"ok": True, "message": "[dry_run] stop screen recording"} if dry_run else capture_controller.stop_recording("screen")
        elif any(p in low for p in ("stop video recording", "stop video record", "stop webcam recording")) or low == "stop video":
            tool_name = "stop_recording"
            res = {"ok": True, "message": "[dry_run] stop video recording"} if dry_run else capture_controller.stop_recording("video")
        elif any(p in low for p in ("stop voice recording", "stop audio recording", "stop voice record")):
            tool_name = "stop_recording"
            res = {"ok": True, "message": "[dry_run] stop voice recording"} if dry_run else capture_controller.stop_recording("voice")
        elif low in ("stop recording", "stop record", "recording band karo", "recording roko"):
            tool_name = "stop_recording"
            res = {"ok": True, "message": "[dry_run] stop all recordings"} if dry_run else capture_controller.stop_recording("all")
        elif any(p in low for p in ("meri photo kheecho", "photo kheecho", "take my photo", "take a photo", "click a picture", "click my photo", "capture photo", "photo lo", "photo click karo")):
            tool_name = "capture_photo"
            res = {"ok": True, "message": "[dry_run] capture photo"} if dry_run else capture_controller.capture_photo(open_preview=True)
        elif any(p in low for p in ("screen recording karo", "record my screen", "start screen recording", "screen record karo", "record screen")):
            tool_name = "record_screen"
            res = {"ok": True, "message": f"[dry_run] start screen recording ({dur_val or 'manual'}s)"} if dry_run else capture_controller.start_screen_recording(duration_s=dur_val)
        elif any(p in low for p in ("voice record karo", "record my voice", "start voice recording", "audio record karo", "record voice", "voice recording karo")):
            tool_name = "record_voice"
            res = {"ok": True, "message": f"[dry_run] start voice recording ({dur_val or 'manual'}s)"} if dry_run else capture_controller.start_voice_recording(duration_s=dur_val)
        elif any(p in low for p in ("meri video recording karo", "video recording karo", "record video", "start video recording", "record my video", "webcam recording karo")):
            tool_name = "record_webcam_video"
            res = {"ok": True, "message": f"[dry_run] start webcam video recording ({dur_val or 'manual'}s)"} if dry_run else capture_controller.start_video_recording(duration_s=dur_val)

        if res is None:
            if low in ("stop", "stop music", "stop song", "stop track", "pause", "pause music", "pause song", "pause track", "band karo", "music band karo", "gaana band karo", "music stop", "gaana roko", "music roko", "music pause"):
                tool_name = "music_control"
                res = {"ok": True, "message": "[dry_run] stop music"} if dry_run else music_engine.stop()
            elif low in ("resume", "resume music", "resume song", "continue music", "wapas chalao", "gaana chalu karo", "music resume", "music play"):
                tool_name = "music_control"
                res = {"ok": True, "message": "[dry_run] resume music"} if dry_run else music_engine.resume()
            elif low in ("next", "skip", "skip song", "skip track", "skip music", "next song", "next track", "agla gaana", "next gaana"):
                tool_name = "music_control"
                res = {"ok": True, "message": "[dry_run] skip track"} if dry_run else music_engine.skip()
            else:
                m_mvol = re.match(r"^(?:set\s+)?music\s+volume(?:\s+to)?\s+(?P<lvl>\d{1,3})\s*%?$", low)
                if m_mvol:
                    lvl = max(0, min(100, int(m_mvol.group("lvl"))))
                    tool_name = "music_control"
                    res = {"ok": True, "message": f"[dry_run] music volume -> {lvl}%", "volume": lvl} if dry_run else music_engine.set_volume(lvl)

        if res is None:
            m_wifi = re.match(r"^(?:please\s+)?(?P<act>toggle|turn\s+on|turn\s+off|enable|disable|check)\s+wi-?fi$", low)
            if m_wifi or low in ("wifi on", "wifi off", "wifi status", "toggle wifi"):
                raw_act = (m_wifi.group("act") if m_wifi else low.replace("wifi", "")).strip()
                act_map = {"turn on": "on", "enable": "on", "on": "on", "turn off": "off", "disable": "off", "off": "off", "check": "status", "status": "status", "toggle": "toggle"}
                act = act_map.get(raw_act, "toggle")
                tool_name = "pc_wifi"
                res = {"ok": True, "message": f"[dry_run] Wi-Fi -> {act}", "action": act} if dry_run else pc_controller.set_wifi(act)

        if res is None:
            m_fm = re.match(r"^(?:please\s+)?(?P<act>toggle|turn\s+on|turn\s+off|enable|disable)\s+(?:flight|airplane)\s+mode$", low)
            if m_fm or low in ("flight mode on", "flight mode off", "airplane mode on", "airplane mode off", "flight mode", "airplane mode"):
                raw_act = (m_fm.group("act") if m_fm else ("on" if " on" in low else "off" if " off" in low else "toggle")).strip()
                act_map = {"turn on": "on", "enable": "on", "on": "on", "turn off": "off", "disable": "off", "off": "off", "toggle": "toggle"}
                act = act_map.get(raw_act, "toggle")
                tool_name = "pc_flight_mode"
                res = {"ok": True, "message": f"[dry_run] Flight mode -> {act}", "action": act} if dry_run else pc_controller.set_flight_mode(act)

        if res is None:
            m_mute_src = re.search(r"\b(?P<act>unmute|mute)\b.*\b(?P<tgt>youtube|yt|prime\s+video|amazon\s+prime|prime|spotify)\b", low)
            if m_mute_src:
                act = m_mute_src.group("act")
                tgt = m_mute_src.group("tgt")
                tool_name = "pc_app_volume"
                res = {"ok": True, "message": f"[dry_run] {act} {tgt}", "target": tgt, "action": act} if dry_run else pc_controller.set_app_volume(tgt, action=act)

        if res is None:
            m_app_vol = (
                re.search(r"\b(?P<tgt>spotify|prime\s+video|amazon\s+prime|prime|youtube|yt)\s+volume(?:\s+to)?\s+(?P<lvl>\d{1,3})\b", low)
                or re.search(r"\bset\s+(?:the\s+)?(?P<tgt>spotify|prime\s+video|amazon\s+prime|prime|youtube|yt)\s+volume(?:\s+to)?\s+(?P<lvl>\d{1,3})\b", low)
            )
            if m_app_vol:
                tgt = m_app_vol.group("tgt")
                lvl = max(0, min(100, int(m_app_vol.group("lvl"))))
                tool_name = "pc_app_volume"
                res = {"ok": True, "message": f"[dry_run] {tgt} volume -> {lvl}%", "target": tgt, "level": lvl} if dry_run else pc_controller.set_app_volume(tgt, level=lvl, action="set")

        if res is None:
            if low in ("mute laptop", "mute pc", "mute system", "mute audio", "mute"):
                tool_name = "pc_volume"
                res = {"ok": True, "message": "[dry_run] mute master"} if dry_run else pc_controller.set_volume(action="mute")
            elif low in ("unmute laptop", "unmute pc", "unmute system", "unmute audio", "unmute"):
                tool_name = "pc_volume"
                res = {"ok": True, "message": "[dry_run] unmute master"} if dry_run else pc_controller.set_volume(action="unmute")
            else:
                m_vol = re.match(r"^(?:set\s+(?:the\s+)?)?(?:master\s+|system\s+|laptop\s+)?volume(?:\s+to)?\s+(?P<lvl>\d{1,3})\s*%?$", low)
                if m_vol:
                    lvl = max(0, min(100, int(m_vol.group("lvl"))))
                    tool_name = "pc_volume"
                    res = {"ok": True, "message": f"[dry_run] master volume -> {lvl}%", "level": lvl} if dry_run else pc_controller.set_volume(level=lvl, action="set")

        if res is None:
            m_close = (
                re.match(r"^(?:please\s+)?(?:close|kill|quit|exit|band\s+karo|band\s+kar)\s+(?:the\s+)?(?P<app>.+?)(?:\s+app)?$", low)
                or re.match(r"^(?P<app>.+?)\s+(?:band\s+karo|band\s+kar|close\s+karo|close\s+kar)$", low)
            )
            if m_close:
                app_target = m_close.group("app").strip()
                if app_target and app_target not in ("nova", "yourself", "this", "window", "tab"):
                    tool_name = "pc_close_app"
                    res = {"ok": True, "message": f"[dry_run] close {app_target}", "app": app_target} if dry_run else pc_controller.close_app(app_target)

        if res is None:
            m_folder = re.match(r"^(?:please\s+)?(?:open|find\s+and\s+open|find)\s+(?:the\s+)?(?P<q>.+?)\s+(?:folder|directory)$", low) or re.match(r"^(?:please\s+)?(?:open|find)\s+(?:the\s+)?(?:folder|directory)\s+(?:named\s+|called\s+)?(?P<q>.+)$", low)
            if m_folder:
                fq = m_folder.group("q").strip()
                tool_name = "pc_find_and_open_folder"
                res = {"ok": True, "message": f"[dry_run] find_and_open_folder {fq}", "query": fq} if dry_run else pc_controller.find_and_open_folder(fq)

        if res is None:
            m_file = (
                re.match(r"^(?:please\s+)?(?:open|find\s+and\s+open|find)\s+(?:the\s+|my\s+)?(?P<q>.+?)\s+(?P<ft>pdf|docx|doc|txt|text|xlsx|csv|pptx|ppt|file|document|spreadsheet|presentation|python|py|jpg|png|mp4|mp3|zip)$", low)
                or re.match(r"^(?:please\s+)?(?:open|find\s+and\s+open|find)\s+(?:the\s+|my\s+)?(?P<q>[^\s]+\.(?:pdf|docx|doc|txt|xlsx|csv|pptx|ppt|py|jpg|jpeg|png|mp4|mp3|zip))$", low)
            )
            if m_file:
                fq = m_file.group("q").strip()
                ft = (m_file.groupdict().get("ft") or "").strip()
                if ft in ("file", "document", "spreadsheet", "presentation"):
                    ft = ""
                tool_name = "pc_find_and_open_file"
                res = {"ok": True, "message": f"[dry_run] find_and_open_file {fq} ({ft or 'any'})", "query": fq, "file_type": ft} if dry_run else pc_controller.find_and_open_file(fq, file_type=ft or None)

        if res is None:
            m_site_browser = re.match(
                r"^(?:please\s+)?(?:open|launch|go\s+to|visit|start)\s+(?:the\s+)?(?P<site>.+?)\s+(?:on|in|using|via)\s+(?P<browser>google\s+chrome|chrome|microsoft\s+edge|msedge|edge|brave\s+browser|brave|mozilla\s+firefox|firefox)$",
                low,
            )
            if m_site_browser:
                site_target = m_site_browser.group("site").strip()
                browser_target = m_site_browser.group("browser").strip()
                if site_target in COMMON_SITES or re.match(r"^(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/.*)?$", site_target):
                    tool_name = "pc_open_site"
                    res = (
                        {"ok": True, "message": f"[dry_run] open {site_target} on {browser_target}", "site": site_target, "browser": browser_target}
                        if dry_run
                        else pc_controller.open_site(site_target, browser=browser_target)
                    )

        if res is None:
            m_site = re.match(
                r"^(?:please\s+)?(?:open|launch|go\s+to|visit|start)\s+(?:the\s+)?(?P<site>linkedin|youtube|yt|github|gmail|mail|chatgpt|google|instagram|insta|twitter|x|reddit|stackoverflow|stack\s+overflow|amazon|flipkart|whatsapp\s+web|wikipedia|notion|drive|google\s+drive|docs|google\s+docs|spotify\s+web|(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/.*)?)$",
                low,
            )
            if m_site:
                site_target = m_site.group("site").strip()
                tool_name = "pc_open_site"
                res = (
                    {"ok": True, "message": f"[dry_run] open {site_target}", "site": site_target}
                    if dry_run
                    else pc_controller.open_site(site_target)
                )

        if res is None:
            m_open_app = re.match(r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?(?P<app>spotify|chrome|google\s+chrome|edge|microsoft\s+edge|brave|firefox|discord|whatsapp|vscode|vs\s+code|obs|notepad|calculator|calc|vlc|telegram|slack|steam|paint|explorer|terminal|task\s+manager|settings|prime\s+video|amazon\s+prime|netflix|jiohotstar|hotstar|jiocinema)(?:\s+app)?$", low)
            if m_open_app:
                app_target = m_open_app.group("app").strip()
                tool_name = "pc_open_app"
                res = {"ok": True, "message": f"[dry_run] open {app_target}", "app": app_target} if dry_run else pc_controller.open_app(app_target)

        if res is None:
            return None

        reply = res.get("message") or res.get("error") or "Done, Boss."
        if res.get("others"):
            other_lines = "\n".join(f"- `{p}`" for p in res["others"])
            reply_full = f"{reply}\n\nOther close matches:\n{other_lines}"
        else:
            reply_full = reply
        status = "ok" if res.get("ok") else "warn"
        action_entry = {"name": tool_name, "status": status, "summary": reply[:160]}
        event_bus.emit_tool(tool_name, status, reply[:160])
        self._history_turns.append((text, reply))
        msg = event_bus.emit_message(
            "assistant",
            reply_full,
            spoken_text=reply,
            tools=[action_entry],
            suggestions=["Check system stats", "Set volume to 50"],
            model="pc_controller",
            source=source,
        )
        if speak_reply and self.speak_fn and not dry_run:
            self.speak_fn(reply, interrupt=True)
        else:
            event_bus.set_state("idle", "Standing by")

        return {
            "ok": bool(res.get("ok")),
            "exit": False,
            "spoken_summary": reply,
            "full_markdown": reply_full,
            "reply": reply_full,
            "model": "pc_controller",
            "tools": [action_entry],
            "actions": [action_entry],
            "result": res,
            "suggestions": ["Check system stats", "Set volume to 50"],
            "message": msg,
        }

    def try_fast_media_dispatch(
        self,
        text: str,
        *,
        source: str = "chat",
        speak_reply: bool = True,
        dry_run: bool = False,
    ) -> Optional[Dict[str, Any]]:
        clean_text = text.strip()
        req_browser: Optional[str] = None
        m_br = re.match(
            r"^(?P<head>.+?)\s+(?:on|in|using|via)\s+(?P<browser>google\s+chrome|chrome|microsoft\s+edge|msedge|edge|brave\s+browser|brave|mozilla\s+firefox|firefox)\s*[.!?]*$",
            clean_text,
            flags=re.IGNORECASE,
        )
        if m_br:
            clean_text = m_br.group("head").strip()
            req_browser = m_br.group("browser").strip()

        parsed = parse_media_request(clean_text)
        if not should_auto_dispatch_media(parsed):
            return None
        assert parsed is not None

        res = route_open_media(
            title=parsed.title,
            platform=parsed.platform,
            media_type=parsed.media_type,
            media_kind=parsed.media_kind,
            sort_by_date=parsed.sort_by_date,
            dry_run=dry_run,
            browser=req_browser,
            lookup_fn=None if dry_run else self.lookup_india_ott_platform,
        )
        plat_name = res.get("platform_name", "the platform")
        spoken_summary = res.get("announcement") or f"Opening that on {plat_name}."
        reply_base = res.get("message") or spoken_summary
        if res.get("launch_method") == "music_engine":
            q_preview = res.get("queue") or []
            if q_preview and len(q_preview) > 1:
                up_next = "\n".join(f"- {t.get('title', '')}" for t in q_preview[1:5])
                full_markdown = f"{reply_base}\n\nUp next:\n{up_next}"
            else:
                full_markdown = reply_base
            suggestions = ["Pause music", "Skip song", "Stop music"]
        elif res.get("installed") is False and res.get("browser_fallback_url"):
            full_markdown = (
                f"{reply_base}\n\n"
                f"Browser search opened: [Search {res.get('title') or parsed.title} on {plat_name}]({res['browser_fallback_url']})"
            )
            suggestions = [f"Open {res.get('title') or parsed.title} on {plat_name} in browser", f"Play {res.get('title') or parsed.title} trailer on YouTube"]
        else:
            full_markdown = f"{reply_base}\n\n[Open on {plat_name}]({res['url']})" if res.get("url") else reply_base
            if res.get("platform") == "youtube":
                suggestions = ["Pause media", "Turn volume up", "Summarize this topic"]
            elif res.get("platform") == "spotify":
                suggestions = ["Pause Spotify", "Skip to next track", "Turn volume down"]
            else:
                suggestions = ["Pause media", f"Search something else on {plat_name}", "Set a 2-hour movie timer"]

        steps = res.get("automation_steps") or []
        fb_tag = " [fallback]" if res.get("fallback_used") else ""
        if steps:
            event_bus.log(
                "INFO",
                "agent_router",
                f"Media execution steps ({plat_name}{fb_tag}): {' -> '.join(str(s) for s in steps)}",
            )

        action_entry = {
            "name": "open_media",
            "status": "ok" if res.get("ok") else "warn",
            "summary": f"{plat_name}: {res.get('title') or parsed.title or 'browse'} ({res.get('launch_method', res.get('reason', ''))}{fb_tag})",
        }
        event_bus.emit_tool(action_entry["name"], action_entry["status"], action_entry["summary"])
        self._history_turns.append((text, f"{spoken_summary} ({res.get('url', '')})"))
        msg = event_bus.emit_message(
            "assistant",
            full_markdown,
            spoken_text=spoken_summary,
            tools=[action_entry],
            suggestions=suggestions,
            model="media_router",
            source=source,
        )
        if speak_reply and self.speak_fn and not dry_run:
            self.speak_fn(spoken_summary, interrupt=True)
        else:
            event_bus.set_state("idle", "Standing by")

        return {
            "ok": bool(res.get("ok")),
            "exit": False,
            "spoken_summary": spoken_summary,
            "full_markdown": full_markdown,
            "reply": full_markdown,
            "spoken": spoken_summary,
            "model": "media_router",
            "tools": [action_entry],
            "actions": [action_entry],
            "suggestions": suggestions,
            "media": res,
            "message": msg,
        }

    def process_message(
        self,
        user_text: str,
        *,
        source: str = "chat",
        speak_reply: bool = True,
        dry_run_media: bool = False,
    ) -> Dict[str, Any]:
        text = user_text.strip()
        if not text:
            return {"ok": False, "error": "Empty message."}

        if is_exit_command(text):
            return {
                "ok": True,
                "exit": True,
                "spoken_summary": "Shutting down gracefully. Goodbye, Boss.",
                "full_markdown": "Shutting down gracefully. Goodbye, Boss.",
                "reply": "Shutting down gracefully. Goodbye, Boss.",
                "suggestions": [],
                "actions": [],
            }

        if match_sleep_phrase(text):
            event_bus.emit_audio_level("mic", 0.0)
            event_bus.set_state("idle", "Standing by")
            action_entry = {"name": "sleep_mode", "status": "ok", "summary": "Entered wake-word-only sleep mode"}
            event_bus.emit_tool("sleep_mode", "ok", action_entry["summary"])
            msg = event_bus.emit_message(
                "assistant",
                SLEEP_CONFIRMATION,
                spoken_text=SLEEP_CONFIRMATION,
                tools=[action_entry],
                suggestions=["Hey Nova"],
                model="sleep_router",
                source=source,
            )
            if speak_reply and self.speak_fn and not dry_run_media:
                self.speak_fn(SLEEP_CONFIRMATION, interrupt=True)
            event_bus.set_state("idle", "Standing by")
            return {
                "ok": True,
                "exit": False,
                "sleep": True,
                "spoken_summary": SLEEP_CONFIRMATION,
                "full_markdown": SLEEP_CONFIRMATION,
                "reply": SLEEP_CONFIRMATION,
                "model": "sleep_router",
                "tools": [action_entry],
                "actions": [action_entry],
                "suggestions": ["Hey Nova"],
                "message": msg,
            }

        event_bus.emit_message("user", text, source=source)

        with self._lock:
            self._current_turn_tools = []
            event_bus.set_state("thinking", "Analyzing command...")

            if skill_router.is_session_active():
                resp_text, _ = skill_router.process_turn(text)
                actions = [{"name": "interactive_skills", "status": "ok", "summary": "Active game turn"}]
                self._history_turns.append((text, resp_text))
                msg = event_bus.emit_message(
                    "assistant",
                    resp_text,
                    spoken_text=resp_text,
                    tools=actions,
                    model="local_skill",
                    source=source,
                )
                if speak_reply and self.speak_fn:
                    self.speak_fn(resp_text, interrupt=True)
                else:
                    event_bus.set_state("idle", "Standing by")
                return {
                    "ok": True,
                    "exit": False,
                    "spoken_summary": resp_text,
                    "full_markdown": resp_text,
                    "reply": resp_text,
                    "suggestions": ["Give me a hint", "Stop game"],
                    "actions": actions,
                    "tools": actions,
                    "message": msg,
                }

            bare_greeting = match_greeting_reply(text)
            if bare_greeting and len(re.sub(r"[^\w\s]", "", text).split()) <= 4:
                msg = event_bus.emit_message(
                    "assistant",
                    bare_greeting,
                    spoken_text=bare_greeting,
                    tools=[],
                    suggestions=["Give me my flash briefing", "Play Karan Aujla", "Check smart home status"],
                    model="greeting",
                    source=source,
                )
                if speak_reply and self.speak_fn:
                    self.speak_fn(bare_greeting, interrupt=True)
                else:
                    event_bus.set_state("idle", "Standing by")
                return {
                    "ok": True,
                    "exit": False,
                    "spoken_summary": bare_greeting,
                    "full_markdown": bare_greeting,
                    "reply": bare_greeting,
                    "model": "greeting",
                    "suggestions": ["Give me my flash briefing", "Play Karan Aujla", "Check smart home status"],
                    "actions": [],
                    "tools": [],
                    "message": msg,
                }

            lang_switch = detect_language_switch(text)
            if lang_switch is not None:
                lang_key, use_alt = lang_switch
                lang_state = self.set_language(lang_key, use_alt_voice=use_alt)
                confirmations = {
                    "english": f"Switched back to English and Hinglish using {lang_state['voice']}.",
                    "english_us": f"Switched to US English with {lang_state['voice']}.",
                    "hindi": f"Hindi voice active ho gaya hai, Boss ({lang_state['voice']}).",
                    "spanish": f"Listo, Boss. Ahora hablo en español con {lang_state['voice']}.",
                    "german": f"Verstanden, Boss. Ich spreche jetzt Deutsch mit {lang_state['voice']}.",
                    "japanese": f"了解です、Boss。これからは日本語で話します。",
                    "italian": f"Perfetto, Boss. Ora parlo in italiano con {lang_state['voice']}.",
                    "french": f"Parfait, Boss. Je parle maintenant en français avec {lang_state['voice']}.",
                }
                reply_txt = confirmations.get(lang_key, f"Switched language to {lang_state['label']}.")
                action = [{"name": "switch_language", "status": "ok", "summary": f"{lang_state['label']} ({lang_state['voice']})"}]
                event_bus.emit_tool("switch_language", "ok", f"{lang_state['label']} ({lang_state['voice']})")
                self._history_turns.append((text, reply_txt))
                msg = event_bus.emit_message(
                    "assistant",
                    reply_txt,
                    spoken_text=reply_txt,
                    tools=action,
                    suggestions=["Tell me about GTA 5", "Switch back to English"],
                    model="language_router",
                    source=source,
                )
                if speak_reply and self.speak_fn:
                    self.speak_fn(reply_txt, interrupt=True)
                else:
                    event_bus.set_state("idle", f"Language: {lang_state['label']}")
                return {
                    "ok": True,
                    "exit": False,
                    "spoken_summary": reply_txt,
                    "full_markdown": reply_txt,
                    "reply": reply_txt,
                    "language": lang_state,
                    "suggestions": ["Tell me about GTA 5", "Switch back to English"],
                    "actions": action,
                    "tools": action,
                    "message": msg,
                }

            fast_sys = self.try_fast_system_dispatch(
                text,
                source=source,
                speak_reply=speak_reply,
                dry_run=dry_run_media,
            )
            if fast_sys is not None:
                return fast_sys

            fast_media = self.try_fast_media_dispatch(
                text,
                source=source,
                speak_reply=speak_reply,
                dry_run=dry_run_media,
            )
            if fast_media is not None:
                return fast_media

            try:
                if self._needs_live_grounding(text):
                    raw_reply, used_model = self._call_gemini_grounded(text)
                else:
                    raw_reply, used_model = self._call_gemini_with_fallback(text)
                clean_reply, spoken_override, suggestions = extract_structured_tail(raw_reply)
                allow_native = bool(LANGUAGE_PROFILES.get(self.active_language, {}).get("native_script"))
                if not allow_native:
                    clean_reply = transliterate_devanagari_to_roman(clean_reply)
                    if spoken_override:
                        spoken_override = transliterate_devanagari_to_roman(spoken_override)
                if not suggestions:
                    suggestions = default_suggestions_for(text, clean_reply)
                spoken = spoken_override or build_spoken_summary(clean_reply)
                spoken = re.sub(r"\bN\.?\s*O\.?\s*V\.?\s*A\.?(?=\s|$|[,.!?;:])", "Nova", spoken, flags=re.IGNORECASE)
                tools_used = list(self._current_turn_tools)

                created_files = any(t["name"] in ("create_file", "patch_file", "read_workspace_file") for t in tools_used)
                if not created_files:
                    for block in extract_code_blocks(clean_reply):
                        event_bus.emit_code(
                            title=block["title"],
                            language=block["language"],
                            code=block["code"],
                            saved=False,
                        )

                self._history_turns.append((text, clean_reply))
                msg = event_bus.emit_message(
                    "assistant",
                    clean_reply,
                    spoken_text=spoken,
                    tools=tools_used,
                    suggestions=suggestions,
                    model=used_model,
                    source=source,
                )

                if speak_reply and self.speak_fn:
                    self.speak_fn(spoken, interrupt=True)
                else:
                    event_bus.set_state("idle", "Standing by")

                return {
                    "ok": True,
                    "exit": False,
                    "spoken_summary": spoken,
                    "full_markdown": clean_reply,
                    "reply": clean_reply,
                    "spoken": spoken,
                    "model": used_model,
                    "tools": tools_used,
                    "actions": tools_used,
                    "suggestions": suggestions,
                    "message": msg,
                }
            except Exception as exc:
                err_msg = f"Brain error: {type(exc).__name__}: {exc}"
                event_bus.log("ERROR", "agent_router", err_msg)
                event_bus.set_state("error", "AI Brain Error")
                friendly = (
                    f"Boss, Gemini API error aa gaya: {exc}. "
                    "Aap error log panel mein details dekh sakte hain ya retry kar sakte hain."
                )
                spoken_err = "Boss, Gemini API mein error aa gaya. Screen par details check kijiye."
                msg = event_bus.emit_message(
                    "assistant",
                    friendly,
                    spoken_text=spoken_err,
                    tools=list(self._current_turn_tools),
                    suggestions=["Retry last command", "Check system status"],
                    model="error",
                    source=source,
                )
                if speak_reply and self.speak_fn:
                    self.speak_fn(spoken_err, interrupt=True)
                return {
                    "ok": False,
                    "exit": False,
                    "error": err_msg,
                    "spoken_summary": spoken_err,
                    "full_markdown": friendly,
                    "reply": friendly,
                    "suggestions": ["Retry last command", "Check system status"],
                    "actions": list(self._current_turn_tools),
                    "message": msg,
                }

    def get_status(self) -> Dict[str, Any]:
        return {
            "api_key_configured": bool(self.api_key),
            "active_model": self._active_model,
            "active_language": self.active_language,
            "model_chain": MODEL_CHAIN,
            "workspace_root": str(BASE_DIR),
            "sandbox_dir": str(SANDBOX_DIR),
            "tools_count": len(self._tools),
        }

    def smoke_test(self) -> Dict[str, Any]:
        t0 = time.time()
        try:
            reply, used_model = self._call_gemini_with_fallback(
                "Call get_smart_home_status and respond in one short Hinglish sentence confirming you are online, Boss."
            )
            return {
                "ok": True,
                "model": used_model,
                "elapsed_s": round(time.time() - t0, 2),
                "tools_called": [t["name"] for t in self._current_turn_tools],
                "reply": reply,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc), "elapsed_s": round(time.time() - t0, 2)}

def _run_cli_tests(live_launch: bool = False) -> int:
    os.chdir(BASE_DIR)
    router = AgentRouter(speak_fn=None)
    failures = 0

    print("=== N.O.V.A. Agent Router Smoke Tests ===")

    q1 = "play video GTA 5 Lester assassination stocks guide"
    r1 = router.process_message(q1, speak_reply=False, dry_run_media=not live_launch)
    plat1 = (r1.get("media") or {}).get("platform")
    ok1 = bool(r1.get("ok")) and plat1 == "youtube" and bool(r1.get("suggestions"))
    print(f"\n[{'PASS' if ok1 else 'FAIL'}] {q1!r}")
    print(f"  platform={plat1} | spoken={r1.get('spoken_summary')} | suggestions={r1.get('suggestions')}")
    if not ok1:
        failures += 1

    q2 = "play Interstellar on prime"
    r2 = router.process_message(q2, speak_reply=False, dry_run_media=not live_launch)
    plat2 = (r2.get("media") or {}).get("platform")
    ok2 = bool(r2.get("ok")) and plat2 == "prime_video" and bool(r2.get("suggestions"))
    print(f"\n[{'PASS' if ok2 else 'FAIL'}] {q2!r}")
    print(f"  platform={plat2} | spoken={r2.get('spoken_summary')} | url={(r2.get('media') or {}).get('url')}")
    if not ok2:
        failures += 1

    q3 = "kis mission ke baad mujhe kaise stock mein invest karna chahiye GTA 5 mein"
    r3 = router.process_message(q3, speak_reply=False, dry_run_media=True)
    ok3 = (
        bool(r3.get("ok"))
        and r3.get("model") != "media_router"
        and bool(r3.get("spoken_summary"))
        and len(r3.get("full_markdown", "")) > 80
        and len(r3.get("suggestions", [])) >= 2
    )
    print(f"\n[{'PASS' if ok3 else 'FAIL'}] {q3!r}")
    print(f"  model={r3.get('model')} | spoken={r3.get('spoken_summary')}")
    print(f"  suggestions={r3.get('suggestions')}")
    print(f"  markdown_len={len(r3.get('full_markdown', ''))} | preview={r3.get('full_markdown', '')[:220]!r}")
    if not ok3:
        failures += 1

    q4 = "tell me about GTA 5"
    r4 = router.process_message(q4, speak_reply=False, dry_run_media=True)
    ok4 = (
        bool(r4.get("ok"))
        and r4.get("model") != "media_router"
        and bool(r4.get("spoken_summary"))
        and len(r4.get("full_markdown", "")) > 60
        and len(r4.get("suggestions", [])) >= 2
    )
    print(f"\n[{'PASS' if ok4 else 'FAIL'}] {q4!r}")
    print(f"  model={r4.get('model')} | spoken={r4.get('spoken_summary')}")
    print(f"  suggestions={r4.get('suggestions')}")
    print(f"  markdown_len={len(r4.get('full_markdown', ''))}")
    if not ok4:
        failures += 1

    print(f"\nResult: {'ALL PASSED' if failures == 0 else f'{failures} FAILED'}")
    return 0 if failures == 0 else 1

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="N.O.V.A. Jarvis Agent Router")
    parser.add_argument("--test", action="store_true", help="Run universal routing & proactive Jarvis smoke tests")
    parser.add_argument("--live-launch", action="store_true", help="Actually launch browser tabs during --test")
    args = parser.parse_args()
    if args.test:
        sys.exit(_run_cli_tests(live_launch=args.live_launch))
    print(json.dumps(AgentRouter(speak_fn=None).get_status(), indent=2))

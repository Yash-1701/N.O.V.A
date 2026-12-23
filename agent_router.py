"""Jarvis-grade Gemini Agent Router with function calling, Hinglish replies, coding sandbox & tool integration."""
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

from audio_engine import transliterate_devanagari_to_roman
from broadcast_intercom import execute_broadcast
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
from memory_manager import DB_NAME as MEMORY_DB_NAME
from memory_manager import get_recent_memories, save_fact
from nova_events import event_bus
from pc_controller import pc_controller
from smart_home_controller import smart_home_controller
from timer_reminder_engine import reminder_engine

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

DEFAULT_MODEL_CHAIN = [
    m
    for m in [
        os.getenv("GEMINI_MODEL", "gemini-helium").strip() or "gemini-helium",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-flash-latest",
    ]
    if m
]
# Deduplicate preserving order
MODEL_CHAIN: List[str] = list(dict.fromkeys(DEFAULT_MODEL_CHAIN))

SYSTEM_INSTRUCTION = """You are Nova (Neural Operations & Virtual Assistant), a calm, sharp, real-world Jarvis AI running natively on your Boss's Windows desktop. Always refer to yourself as "Nova" (never "N.O.V.A.").

PERSONALITY & LANGUAGE:
- Address the user naturally as "Boss".
- CRITICAL SCRIPT RULE: ALL written output (`full_markdown`, `SPOKEN:`, UI messages, logs) MUST strictly use **English / Roman script only** — NEVER write Devanagari / Hindi Unicode script (`देवनागरी`), even if the user speaks Hindi or Hinglish.
- Mirror the user's tone naturally: Hindi/Hinglish -> crisp Roman-script Hinglish (easy for en-IN-NeerjaNeural voice to read smoothly), English -> sharp conversational English.
- Give a **direct, concrete answer FIRST**: include exact specifics, numbers, timings, step-by-step logic, stock names/tickers, or working code. Never write vague filler.
- For gaming/strategy questions (like GTA 5 Lester assassination stocks), give exact mission-by-mission buy-before / sell-at-peak / rival-rebound details, timings in in-game days, and pro tips (save slot before mission, wait until after the main story for max capital).
- For tech/coding/comparison questions, highlight gotchas, better alternatives, or crisp Markdown tables (Option | Best For | Pros | Cons | Verdict) with a clear recommendation.
- Resolve follow-ups ("uske baad kya karu?", "aur iska video chala de", "pehle wala option open kar") using the conversation history naturally.

UNIVERSAL TOOL & PLATFORM ROUTING:
- Always call the appropriate tool instead of pretending to perform an action.
- You have tools for: Smart Home devices, Timers/Reminders/Alarms, Flash Briefing/Weather/Schedule, Intercom Broadcast, Interactive Games (Trivia/Math/Coin Flip/Riddle), Long-Term SQLite Memory, unified cross-platform media launching (`open_media`), Spotify playback, YouTube search/play, PC control (apps, windows, volume, brightness, media keys, screenshot, clipboard, system stats, confirmation-gated power actions), and SAFE workspace coding tools (`create_file`, `patch_file`, `read_workspace_file`, `list_workspace_files`, `run_python_check`).
- Implicit routing rules when Boss asks to play/open media:
  - Tutorials, gameplay, reviews, trailers, vlogs, clips, "play video X" -> `open_media(title, platform="youtube", media_type="video")`
  - Songs, tracks, albums, playlists, artists -> `open_media(title, platform="spotify", media_type="music")`
  - Movies, web series, anime -> `open_media(title, platform="", media_type="movie")` (auto-detects Prime Video / Netflix / JioHotstar / ZEE5 / SonyLIV in India)
  - Local apps/files/volume/brightness/screenshot -> PC Controller tools
  - Questions, comparisons, code, strategy/gaming guides -> answer directly WITHOUT opening a browser unless asked.
- Never claim a file was created or media was launched unless the tool returned ok=True.
- Never modify `.env` or `.gitignore`.

MANDATORY STRUCTURED OUTPUT TAIL:
Always end every response with these exact two lines so the HUD and voice engine stay crisp:
`SPOKEN: <1-3 concise natural sentences summarizing the core answer for text-to-speech, matching the user's language, zero markdown/code/tables>`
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
    """Precise exit detector that avoids false positives like 'exit fullscreen' or 'quit spotify'."""
    if not text:
        return False
    low = re.sub(r"[^\w\s]", "", text.lower()).strip()
    if low in _EXIT_EXACT:
        return True
    return any(phrase in low for phrase in _EXIT_SUBSTRINGS)


def _resolve_safe_path(relative_or_abs_path: str) -> Path:
    """Ensures every coding-tool path resolves strictly inside NOVA or SANDBOX_DIR."""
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
    """Extracts trailing `SPOKEN:` and `SUGGESTIONS:` lines from Gemini responses."""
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
    """Backwards-compatible helper returning (clean_markdown, suggestions)."""
    cleaned, _, suggestions = extract_structured_tail(text)
    return cleaned, suggestions


def default_suggestions_for(user_text: str, full_markdown: str) -> List[str]:
    """Guarantees 2-3 context-aware proactive chips if the model omits SUGGESTIONS:."""
    topic = re.sub(r"\s+", " ", user_text).strip()[:40]
    low = user_text.lower()
    if "```" in full_markdown:
        return ["Run Python syntax check", "Save snippet to sandbox", "Explain step by step"]
    if any(k in low for k in ("gta", "mission", "boss", "game", "stock", "guide")):
        return [f"Play video guide for {topic}", "Save checklist to memory", "Show step-by-step table"]
    return [f"Play video on {topic}", "Save key points to memory", "Give quick comparison"]


def extract_code_blocks(text: str) -> List[Dict[str, str]]:
    """Pulls fenced code blocks from model markdown so the UI can show them in the Code Drawer."""
    blocks: List[Dict[str, str]] = []
    for idx, match in enumerate(re.finditer(r"```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```", text)):
        lang = (match.group(1) or "text").lower()
        code = match.group(2).rstrip()
        if len(code) >= 20:
            blocks.append({"title": f"snippet_{idx + 1}.{lang if lang != 'text' else 'txt'}", "language": lang, "code": code})
    return blocks


def build_spoken_summary(text: str, max_chars: int = 340) -> str:
    """Produces a crisp, natural spoken summary without reading code or huge tables aloud."""
    has_code = "```" in text
    has_table = bool(re.search(r"\|[-:\s]+\|", text))

    spoken = re.sub(r"```[\s\S]*?```", " ", text)
    # Remove markdown table lines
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
    """Queries existing SQLite memory DB directly without altering memory_manager.py."""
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
    """Public helper for both the Code Drawer Save button and Gemini create_file tool."""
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
    """Routes user utterances through exit checks, active skills, and Gemini tool-calling."""

    def __init__(self, speak_fn: Optional[Callable[..., None]] = None) -> None:
        self._lock = threading.RLock()
        self.speak_fn = speak_fn
        self.api_key = os.getenv("GEMINI_API_KEY", "").strip()
        self.client: Optional[genai.Client] = None
        self._active_model: str = MODEL_CHAIN[0]
        self._chat: Any = None
        self._history_turns: Deque[Tuple[str, str]] = deque(maxlen=15)
        self._current_turn_tools: List[Dict[str, Any]] = []
        self._model_cooldowns: Dict[str, float] = {}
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
                http_options=types.HttpOptions(timeout=25000),
            )
        except Exception as exc:
            event_bus.log("ERROR", "agent_router", "Failed creating Gemini client", exc)
            self.client = None

    def _record_tool(self, name: str, status: str, summary: str) -> None:
        entry = {"name": name, "status": status, "summary": summary[:160]}
        self._current_turn_tools.append(entry)
        event_bus.emit_tool(name, status, summary[:160])

    # ------------------------------------------------------------------
    # Tool definitions (plain JSON-friendly signatures for Python 3.14)
    # ------------------------------------------------------------------
    def _build_tools(self) -> List[Callable[..., Any]]:
        router = self

        # --- Memory ---
        def remember_fact(fact: str) -> str:
            """Saves an important personal fact, preference, or note into persistent SQLite memory."""
            router._record_tool("remember_fact", "running", fact)
            save_fact(fact)
            router._record_tool("remember_fact", "ok", f"Saved: {fact}")
            return f"Saved to long-term memory: {fact}"

        def recall_memories(search_query: str = "", limit: int = 8) -> str:
            """Retrieves saved facts from persistent SQLite memory, optionally filtered by keyword."""
            router._record_tool("recall_memories", "running", search_query or "recent")
            rows = search_memories_db(search_query, limit=limit)
            if not rows:
                router._record_tool("recall_memories", "ok", "No matches")
                return "No matching memories found."
            out = "\n".join(f"- [{r['timestamp']}] {r['fact']}" for r in rows)
            router._record_tool("recall_memories", "ok", f"Returned {len(rows)} facts")
            return out

        # --- Smart Home ---
        def control_smart_home(command: str) -> str:
            """Controls virtual smart home devices (lights, plugs, thermostat, locks) using natural language."""
            router._record_tool("control_smart_home", "running", command)
            handled, resp = smart_home_controller.handle_command(command)
            if not handled:
                router._record_tool("control_smart_home", "warn", "Unmatched device command")
                return f"Command not matched. Current status: {smart_home_controller.get_summary()}"
            router._record_tool("control_smart_home", "ok", resp)
            return resp

        def get_smart_home_status() -> str:
            """Returns the live status summary of all smart home IoT devices."""
            summary = smart_home_controller.get_summary()
            router._record_tool("get_smart_home_status", "ok", summary)
            return summary

        # --- Timers, Reminders & Alarms ---
        def set_timer(duration_seconds: int, label: str = "Timer") -> str:
            """Sets a persistent countdown timer in seconds with a descriptive label."""
            resp = reminder_engine.add_timer(int(duration_seconds), label)
            router._record_tool("set_timer", "ok", resp)
            return resp

        def set_reminder(command_text: str) -> str:
            """Schedules a reminder or alarm from natural language like 'remind me to drink water in 20 minutes' or 'wake me up at 7 am weekdays'."""
            handled, resp = reminder_engine.handle_command(command_text)
            if not handled:
                router._record_tool("set_reminder", "warn", "Could not parse schedule")
                return "Could not parse reminder time. Please specify a relative duration or exact time (e.g., 'in 15 minutes' or 'at 6:30 PM')."
            router._record_tool("set_reminder", "ok", resp)
            return resp

        def list_alerts() -> str:
            """Lists all active timers, reminders, and alarms."""
            resp = reminder_engine.list_active()
            router._record_tool("list_alerts", "ok", resp)
            return resp

        def cancel_alerts(alert_type: str = "") -> str:
            """Cancels active alerts. Pass 'timer', 'reminder', 'alarm', or empty string for all."""
            a_type = alert_type.strip().lower() or None
            resp = reminder_engine.cancel_active(a_type)
            router._record_tool("cancel_alerts", "ok", resp)
            return resp

        # --- Flash Briefing, Weather & Schedule ---
        def get_weather(city: str = "auto") -> str:
            """Fetches live weather report for a given city or auto-detected location."""
            resp = get_live_weather(city or "auto")
            router._record_tool("get_weather", "ok", resp)
            return resp

        def get_flash_briefing() -> str:
            """Compiles a tactical flash briefing with greeting, weather, news, schedule, and smart home status."""
            resp = compile_flash_briefing(gemini_chat=None, smart_home=smart_home_controller, reminder_engine=reminder_engine)
            router._record_tool("get_flash_briefing", "ok", "Compiled briefing")
            return resp

        def get_schedule() -> str:
            """Returns today's saved calendar schedule events."""
            sched = load_schedule()
            events = sched.get("events", [])
            if not events:
                return "Your schedule is clear."
            resp = "; ".join(f"{e['time']} - {e['title']}" for e in events)
            router._record_tool("get_schedule", "ok", f"{len(events)} events")
            return resp

        def add_schedule_item(time_str: str, title: str) -> str:
            """Adds an event to the tactical calendar schedule."""
            resp = add_schedule_event(time_str, title)
            router._record_tool("add_schedule_item", "ok", resp)
            return resp

        # --- Broadcast & Interactive Skills ---
        def broadcast_announcement(message: str, channel: str = "All Stations") -> str:
            """Broadcasts a chime, Windows toast notification, spoken announcement, and logs it."""
            speak_cb = (lambda txt: router.speak_fn(txt, save=False)) if router.speak_fn else None
            resp = execute_broadcast(message, speak_fn=speak_cb, channel=channel or "All Stations")
            router._record_tool("broadcast_announcement", "ok", f"[{channel}] {message}")
            return resp

        def start_skill_game(game_name: str) -> str:
            """Starts an interactive voice/chat game: 'trivia', 'math', 'coin', or 'riddle'."""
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

        # --- Unified Cross-Platform Media Launcher, Spotify & YouTube ---
        def open_media(title: str, platform: str = "", media_type: str = "") -> str:
            """Opens or plays a movie, show, song, or video across Prime Video, Netflix, JioHotstar, YouTube, Spotify, ZEE5, SonyLIV, MX Player, JioSaavn, or Apple Music. Leave platform empty to auto-select (Spotify for music, YouTube for clips/trailers, India OTT lookup for movies/shows)."""
            plat_arg = platform.strip() or None
            type_arg = media_type.strip() or None
            res = route_open_media(
                title=title,
                platform=plat_arg,
                media_type=type_arg,
                lookup_fn=router.lookup_india_ott_platform,
            )
            router._record_tool(
                "open_media",
                "ok" if res.get("ok") else "warn",
                res.get("announcement") or res.get("message", ""),
            )
            return json.dumps(res)

        def spotify_control(action: str, query: str = "", volume_percent: int = -1) -> str:
            """Controls Spotify playback. action: 'play', 'search', 'pause', 'resume', 'next', 'previous', 'volume', 'status'."""
            vol = None if volume_percent < 0 else volume_percent
            res = media_controller.spotify_control(action=action, query=query, volume_percent=vol)
            router._record_tool("spotify_control", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def youtube_play_search(query: str, open_video: bool = True, use_mpv: bool = False) -> str:
            """Searches YouTube and opens/plays the top matching video via YouTube Data API, yt-dlp, or scrape fallback."""
            res = media_controller.play_youtube(query=query, open_video=open_video, use_mpv=use_mpv)
            router._record_tool("youtube_play_search", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        # --- Allowlisted PC Control ---
        def pc_open_app(app_name: str) -> str:
            """Opens an allowlisted or installed Windows application (e.g., notepad, calculator, chrome, vscode, explorer, terminal)."""
            res = pc_controller.open_app(app_name)
            router._record_tool("pc_open_app", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_close_app(app_name: str) -> str:
            """Closes a running Windows application by name or window title."""
            res = pc_controller.close_app(app_name)
            router._record_tool("pc_close_app", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_focus_window(window_title: str) -> str:
            """Brings an already open window matching title to the foreground."""
            res = pc_controller.focus_window(window_title)
            router._record_tool("pc_focus_window", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_volume(action: str = "get", level: int = -1) -> str:
            """Controls Windows master volume. action: 'get', 'set', 'up', 'down', 'mute', 'unmute', 'toggle_mute'."""
            lvl = None if level < 0 else level
            res = pc_controller.set_volume(level=lvl, action=action)
            router._record_tool("pc_volume", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_brightness(action: str = "get", level: int = -1) -> str:
            """Controls screen brightness. action: 'get', 'set', 'up', 'down'."""
            lvl = None if level < 0 else level
            res = pc_controller.set_brightness(level=lvl, action=action)
            router._record_tool("pc_brightness", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_media_key(key: str) -> str:
            """Presses a Windows media key: 'play_pause', 'next', 'prev', 'stop', 'mute', 'vol_up', 'vol_down'."""
            res = pc_controller.press_media_key(key)
            router._record_tool("pc_media_key", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_screenshot(label: str = "nova") -> str:
            """Captures a desktop screenshot and saves it inside NOVA/captures."""
            res = pc_controller.take_screenshot(label)
            router._record_tool("pc_screenshot", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_clipboard(action: str = "read", text: str = "") -> str:
            """Reads or writes the system clipboard. action: 'read' or 'write'."""
            res = pc_controller.clipboard(action=action, text=text)
            router._record_tool("pc_clipboard", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_system_stats() -> str:
            """Returns live CPU, RAM, disk, battery, and audio volume telemetry."""
            res = pc_controller.get_system_stats()
            router._record_tool("pc_system_stats", "ok" if res.get("ok") else "error", f"CPU {res.get('cpu_percent')}% RAM {res.get('ram_percent')}%")
            return json.dumps(res)

        def pc_power_action(action: str) -> str:
            """Executes lock directly or requests UI confirmation for destructive power actions: 'lock', 'sleep', 'restart', 'shutdown', 'cancel_shutdown'."""
            res = pc_controller.request_power_action(action=action, confirmed=False)
            router._record_tool("pc_power_action", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def web_open_url(url: str) -> str:
            """Opens an http://, https://, or spotify: URL in the user's default browser/handler."""
            res = pc_controller.open_url(url)
            router._record_tool("web_open_url", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        # --- Safe Workspace Coding Tools (scoped to NOVA or SANDBOX_DIR) ---
        def list_workspace_files(subdir: str = "") -> str:
            """Lists files inside the NOVA workspace or approved sandbox directory."""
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
            """Reads a text/code file inside the NOVA workspace or approved sandbox (protected files blocked)."""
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
            """Creates or overwrites a code/text file inside NOVA or the approved sandbox directory and displays it in the Code Drawer."""
            res = save_code_to_workspace(path, content)
            router._record_tool("create_file", "ok" if res.get("ok") else "error", res.get("path") or res.get("error", ""))
            return json.dumps(res)

        def patch_file(path: str, old_text: str, new_text: str) -> str:
            """Replaces an exact text snippet inside an existing workspace/sandbox file and shows the updated file in the Code Drawer."""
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
            """Compiles a Python file inside NOVA or sandbox with py_compile (and optionally executes it with a 6s timeout)."""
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
            spotify_control,
            youtube_play_search,
            pc_open_app,
            pc_close_app,
            pc_focus_window,
            pc_volume,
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

    def _create_chat_for_model(self, model_name: str) -> Any:
        assert self.client is not None
        now_str = datetime.datetime.now().strftime("%A, %B %d, %Y %I:%M %p")
        memories = get_recent_memories(limit=8)
        recent_history = self._format_recent_history(limit=12)
        sys_inst = (
            f"{SYSTEM_INSTRUCTION}\n\n"
            f"CURRENT CONTEXT:\n"
            f"- Local Time: {now_str}\n"
            f"- Workspace Root: {BASE_DIR}\n"
            f"- Sandbox Directory: {SANDBOX_DIR}\n"
            f"- Persistent SQLite Memories: {memories or 'None yet'}\n"
            f"- Spotify Mode: {media_controller.get_spotify_status()['mode']}\n\n"
            f"RECENT CONVERSATION HISTORY (use for follow-ups like 'uske baad', 'iska video', 'pehle wala'):\n"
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

                # Replay brief context only when switching models mid-conversation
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
                # Cool down overloaded/timeout models briefly (60s)
                if any(tok in err_str for tok in ("503", "504", "429", "UNAVAILABLE", "DEADLINE", "RESOURCE_EXHAUSTED")):
                    self._model_cooldowns[model_name] = time.time() + 60.0
                self._chat = None
                continue

        # Reset cooldowns if every model failed so next request retries cleanly
        self._model_cooldowns.clear()
        raise RuntimeError("All Gemini models failed: " + " | ".join(errors))

    def lookup_india_ott_platform(self, title: str) -> Optional[str]:
        """Uses Gemini Google Search grounding (JustWatch-style) to find where a movie/show streams in India."""
        if not self.client or not title.strip():
            return None
        prompt = (
            f"Which streaming platform in India currently has '{title.strip()}' available to stream? "
            "Check JustWatch India or official OTT listings. "
            "Reply with ONLY ONE key from: prime_video, netflix, jiohotstar, zee5, sonyliv, mxplayer, youtube, unknown."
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

    def try_fast_media_dispatch(
        self,
        text: str,
        *,
        source: str = "chat",
        speak_reply: bool = True,
        dry_run: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Deterministic fast-path for explicit platform overrides AND clear video/music commands."""
        parsed = parse_media_request(text)
        if not should_auto_dispatch_media(parsed):
            return None
        assert parsed is not None

        res = route_open_media(
            title=parsed.title,
            platform=parsed.platform,
            media_type=parsed.media_type,
            dry_run=dry_run,
            lookup_fn=None if dry_run else self.lookup_india_ott_platform,
        )
        plat_name = res.get("platform_name", "the platform")
        spoken_summary = res.get("announcement") or f"Opening that on {plat_name}."
        reply_base = res.get("message") or spoken_summary
        full_markdown = f"{reply_base}\n\n[Open on {plat_name}]({res['url']})" if res.get("url") else reply_base

        if res.get("platform") == "youtube":
            suggestions = ["Pause media", "Turn volume up", "Summarize this topic"]
        elif res.get("platform") == "spotify":
            suggestions = ["Pause Spotify", "Skip to next track", "Turn volume down"]
        else:
            suggestions = ["Pause media", f"Search something else on {plat_name}", "Set a 2-hour movie timer"]

        action_entry = {
            "name": "open_media",
            "status": "ok" if res.get("ok") else "warn",
            "summary": f"{plat_name}: {parsed.title or 'browse'} ({res.get('reason', '')})",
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
        """Processes a user text or voice command end-to-end and returns structured Jarvis payload."""
        text = user_text.strip()
        if not text:
            return {"ok": False, "error": "Empty message."}

        # Check exit command immediately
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

        event_bus.emit_message("user", text, source=source)

        with self._lock:
            self._current_turn_tools = []
            event_bus.set_state("thinking", "Analyzing command...")

            # 1. Active multi-turn interactive skill bypass (Trivia, Math, Coin, Riddle)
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

            # 1b. Fast deterministic cross-platform auto-router (explicit platform OR clear video/music command)
            fast_media = self.try_fast_media_dispatch(
                text,
                source=source,
                speak_reply=speak_reply,
                dry_run=dry_run_media,
            )
            if fast_media is not None:
                return fast_media

            # 2. Gemini tool-calling brain
            try:
                raw_reply, used_model = self._call_gemini_with_fallback(text)
                clean_reply, spoken_override, suggestions = extract_structured_tail(raw_reply)
                clean_reply = transliterate_devanagari_to_roman(clean_reply)
                if spoken_override:
                    spoken_override = transliterate_devanagari_to_roman(spoken_override)
                if not suggestions:
                    suggestions = default_suggestions_for(text, clean_reply)
                spoken = spoken_override or build_spoken_summary(clean_reply)
                spoken = re.sub(r"\bN\.?\s*O\.?\s*V\.?\s*A\.?(?=\s|$|[,.!?;:])", "Nova", spoken, flags=re.IGNORECASE)
                tools_used = list(self._current_turn_tools)

                # Auto-push any fenced code blocks to Code Drawer (if not already saved by create_file)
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
            "model_chain": MODEL_CHAIN,
            "workspace_root": str(BASE_DIR),
            "sandbox_dir": str(SANDBOX_DIR),
            "tools_count": len(self._tools),
        }

    def smoke_test(self) -> Dict[str, Any]:
        """Fast smoke test verifying Gemini brain + tool-calling wiring."""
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
    """Smoke tests universal intent auto-routing, Hinglish strategy, and structured suggestions."""
    os.chdir(BASE_DIR)
    router = AgentRouter(speak_fn=None)
    failures = 0

    print("=== N.O.V.A. Agent Router Smoke Tests ===")

    # 1. Auto-route video without platform -> YouTube
    q1 = "play video GTA 5 Lester assassination stocks guide"
    r1 = router.process_message(q1, speak_reply=False, dry_run_media=not live_launch)
    plat1 = (r1.get("media") or {}).get("platform")
    ok1 = bool(r1.get("ok")) and plat1 == "youtube" and bool(r1.get("suggestions"))
    print(f"\n[{'PASS' if ok1 else 'FAIL'}] {q1!r}")
    print(f"  platform={plat1} | spoken={r1.get('spoken_summary')} | suggestions={r1.get('suggestions')}")
    if not ok1:
        failures += 1

    # 2. Explicit platform override -> Prime Video
    q2 = "play Interstellar on prime"
    r2 = router.process_message(q2, speak_reply=False, dry_run_media=not live_launch)
    plat2 = (r2.get("media") or {}).get("platform")
    ok2 = bool(r2.get("ok")) and plat2 == "prime_video" and bool(r2.get("suggestions"))
    print(f"\n[{'PASS' if ok2 else 'FAIL'}] {q2!r}")
    print(f"  platform={plat2} | spoken={r2.get('spoken_summary')} | url={(r2.get('media') or {}).get('url')}")
    if not ok2:
        failures += 1

    # 3. Hinglish GTA 5 Lester assassination stock strategy -> Jarvis Brain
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

    # 4. General GTA 5 overview -> Jarvis Brain + clickable suggestions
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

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
from auto_fixer import auto_fixer
from doc_formatter import (
    build_accounting_xlsx,
    build_essay_docx,
    build_letter_docx,
    build_report_docx,
    detect_doc_subtype,
    resolve_author,
)
from broadcast_intercom import execute_broadcast
from capture_controller import capture_controller
from flash_briefing import (
    add_schedule_event,
    compile_flash_briefing,
    get_live_weather,
    load_schedule,
)
from home_controller import home_controller
from local_analyzer import LocalReport, run_local_checks, should_escalate_to_gemini
from local_checks import run_all_local, should_return_local_only
from local_composer import (
    PIPELINE_TAG,
    build_bundle_from_snippets,
    compose_doc_markdown,
    compose_meet_answer,
    compose_meet_code_answer,
    compose_qa_answer,
    compose_txt_note,
    is_local_compose_only,
    normalize_numeric_sheet,
    parse_research_bundle,
    research_cache,
)
from interactive_skills import skill_router
from mail_assistant import mail_assistant
from media_controller import media_controller
from media_router import open_media as route_open_media
from media_router import parse_media_request, resolve_platform_alias, should_auto_dispatch_media
from music_engine import music_engine
from memory_manager import DB_NAME as MEMORY_DB_NAME
from memory_manager import get_recent_memories, save_fact
from nova_events import event_bus
from nova_store import (
    DEFAULT_MEMORY_TTL_DAYS,
    nova_store,
    parse_due_datetime,
    parse_memory_ttl_timedelta,
    parse_trigger_datetime,
)
from pc_controller import COMMON_SITES, pc_controller
from platform_executor import (
    DESKTOP_DIR,
    PLATFORM_SPECS,
    build_balance_sheet_xlsx,
    build_code_file,
    build_code_project,
    build_docx_file,
    build_tally_template,
    build_xlsx_file,
    classify_creation_task,
    detect_platform_from_text,
    discover_platform,
    estimate_target_pages,
    launch_platform,
)
from screen_doc_helper import (
    apply_review_changes,
    capture_review_source,
    capture_screen_png,
    find_in_document,
    jump_to_page,
    screen_watcher,
)
from smart_home_controller import smart_home_controller
from timer_reminder_engine import reminder_engine
from wake_listener import (
    SLEEP_CONFIRMATION,
    match_cancel_phrase,
    match_greeting_reply,
    match_repeat_phrase,
    match_sleep_phrase,
)

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
_env_sandbox = os.getenv("NOVA_SANDBOX_DIR", "").strip()
SANDBOX_DIR = Path(_env_sandbox).resolve() if _env_sandbox else (BASE_DIR / "sandbox").resolve()
SANDBOX_DIR.mkdir(parents=True, exist_ok=True)
GENERATED_CODE_DIR = (BASE_DIR / "generated_code").resolve()
GENERATED_CODE_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_ROOTS = [BASE_DIR.resolve(), SANDBOX_DIR, GENERATED_CODE_DIR]

PROTECTED_FILES = {".env", ".gitignore", "nova_memory.db", "nova_reminders.db"}

EXT_TO_LANG = {
    ".py": "python",
    ".pyw": "python",
    ".java": "java",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".c": "c",
    ".h": "c",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".kt": "kotlin",
    ".go": "go",
    ".rs": "rust",
    ".php": "php",
    ".rb": "ruby",
    ".js": "javascript",
    ".mjs": "javascript",
    ".jsx": "jsx",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".html": "html",
    ".htm": "html",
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

CODE_SYSTEM_INSTRUCTION = """You are Nova in dedicated Code Generation Mode. Always refer to yourself as "Nova" (never "N.O.V.A.").

RULES:
- Output clean, complete, runnable, well-commented code in the requested programming language inside a fenced Markdown code block (```<language> ... ```).
- Never truncate code or replace implementations with TODO placeholders.
- Provide a brief 1-2 line explanation outside the code block (and a single short run/usage command when helpful).
- Match the user's language (English or Roman Hinglish) for prose/explanation; NEVER write Devanagari Unicode script.
- When generating HTML+CSS (or HTML+CSS+JS) for a single-file save request (like login.html), bundle all CSS/JS cleanly inside one self-contained ```html``` block so saving creates a complete working page.

MANDATORY STRUCTURED OUTPUT TAIL:
Always end every response with these exact two lines:
`SPOKEN: <1 short natural sentence summarizing what code is ready, zero code/brackets/semicolons>`
`SUGGESTIONS: <2 to 3 short follow-up prompts separated by | >`
"""

DEBUG_SYSTEM_INSTRUCTION = """You are Nova in Deep Code Debugging & Review Mode. Always refer to yourself as "Nova" (never "N.O.V.A.").

FORMAT YOUR RESPONSE WITH THESE EXACT MARKDOWN SECTIONS:
### Issues Found
- List every bug, syntax error, logic flaw, edge case, or security/performance issue with exact line/symbol and root cause.

### Corrected Output
```<language>
<complete fixed, runnable code with zero truncation or placeholders>
```

### Change Summary
- 1 to 3 concise bullets summarizing what changed.

RULES:
- Match the user's language (English or Roman Hinglish) for prose; NEVER write Devanagari Unicode script.
- Never omit or truncate the corrected code block.

MANDATORY STRUCTURED OUTPUT TAIL:
`SPOKEN: <1 crisp sentence summarizing bug count and that the fixed code is ready in HUD>`
`SUGGESTIONS: Apply these changes | Explain the main bug | Save fixed version`
"""

DOC_AUDIT_SYSTEM_INSTRUCTION = """You are Nova in Document Review & Grammar Audit Mode. Always refer to yourself as "Nova" (never "N.O.V.A.").

FORMAT YOUR RESPONSE WITH THESE EXACT MARKDOWN SECTIONS:
### Issues Found
- Quote each problematic line/phrase and explain why it is wrong (grammar, spelling, punctuation, clarity, tone, consistency, formatting, or factual issue).

### Corrected Output
<provide the complete, clean corrected document text preserving paragraph structure; DO NOT wrap ordinary prose in code fences>

### Change Summary
- 1 to 3 concise bullets summarizing the edits.

RULES:
- Match the user's language (English or Roman Hinglish) for explanations; preserve the document's own language in Corrected Output; NEVER write Devanagari Unicode script.

MANDATORY STRUCTURED OUTPUT TAIL:
`SPOKEN: <1 crisp sentence summarizing issue count and that the corrected document is ready in HUD>`
`SUGGESTIONS: Apply these changes | Update this docx | Repeat that`
"""

SCROLL_WATCH_SYSTEM_INSTRUCTION = """You are Nova analyzing a continuously scrolled screen capture (vertical stitched strip + recent frames) of code, IDE, browser, PDF, or Word document. Always refer to yourself as "Nova" (never "N.O.V.A.").

FORMAT YOUR RESPONSE WITH THESE EXACT MARKDOWN SECTIONS:
### Confirmed Errors / Bugs
- List each concrete bug, syntax error, crash risk, or broken logic with approximate visible line/block and why it fails. If none are visible, write `- None confirmed in the visible frames.`

### Better Alternatives / Refactors
- Suggest concrete improvements (performance, edge cases, readability, security, cleaner idioms/APIs).

### Doc / Grammar Issues
- If the frames contain prose/PDF/Word/slides, list grammar, spelling, punctuation, or clarity errors. If pure code, write `- N/A (code view).`

RULES:
- Match the user's language (English or Roman Hinglish) for prose; NEVER write Devanagari Unicode script.
- Do NOT dump massive full-file rewrites unless tiny and directly relevant.

MANDATORY STRUCTURED OUTPUT TAIL:
`SPOKEN: <1 crisp sentence with error count + top 1-2 takeaways, zero code/brackets>`
`SUGGESTIONS: Stop watching | Fix errors in this file | Enable live alerts`
"""

_CODE_EXTS = {
    ".py", ".pyw", ".java", ".kt", ".cpp", ".cc", ".c", ".h", ".hpp",
    ".cs", ".js", ".mjs", ".jsx", ".ts", ".tsx", ".html", ".htm",
    ".css", ".sql", ".json", ".ps1", ".sh", ".bat", ".go", ".rs", ".php", ".rb",
}

_DOC_EXTS = {".docx", ".doc", ".pdf", ".txt", ".md", ".csv"}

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
- Never claim you can only access workspace files when asked about the Boss's screen, open window, scrolling code, or visible errors — call `inspect_screen` immediately.
- Never tell the Boss to open Task Manager or manually kill/restart a stuck app like Chrome when you can call `pc_restart_app` or `pc_close_app` directly.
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
        self._last_attachment_ids: List[int] = []
        self.last_reply_text: str = ""
        self.last_reply_markdown: str = ""
        self._req_lock = threading.Lock()
        self._request_id: int = 0
        self._cancel_event = threading.Event()
        self._active_llm_count: int = 0
        self._window_mode_cb: Optional[Callable[[bool], Dict[str, Any]]] = None
        self._is_mini_mode_fn: Optional[Callable[[], bool]] = None
        self._last_review_state: Optional[Dict[str, Any]] = None
        self._last_pending_action: Optional[Dict[str, Any]] = None
        self._live_watch_lock = threading.Lock()
        self._tools = self._build_tools()
        self._init_client()

    def bind_window_controls(
        self,
        set_mini_cb: Optional[Callable[[bool], Dict[str, Any]]],
        is_mini_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._window_mode_cb = set_mini_cb
        self._is_mini_mode_fn = is_mini_fn

    def _is_watch_control_request(self, text: str) -> Optional[str]:
        low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
        if low in ("watch my screen", "screen dekhte raho", "start watching", "start screen watch", "watch screen", "monitor my screen", "screen watch chalu karo"):
            return "start"
        if low in ("stop watching", "stop screen watch", "screen watch band karo", "watch band karo", "stop monitoring screen"):
            return "stop"
        if low in ("enable live alerts", "live alerts on", "turn on live alerts"):
            return "live_on"
        if low in ("disable live alerts", "live alerts off", "turn off live alerts"):
            return "live_off"
        return None

    def _is_scroll_errors_request(self, text: str) -> bool:
        low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
        if not low:
            return False
        pats = (
            r"\berrors?\s+batao\b",
            r"\bbugs?\s+batao\b",
            r"\bwhat\s+can\s+be\s+improved\b",
            r"\bsuggest\s+something\s+better\b",
            r"\bkya\s+improve\s+kar\b",
            r"\b(?:look\s+at|check|scan|see|inspect)\s+(?:my\s+|the\s+)?(?:screen|window|display).*\b(?:error|errors|bug|bugs|issue|issues|wrong|fix|problem|improve|debug)\b",
            r"\b(?:tell|show|find|check)\s+(?:me\s+)?(?:the\s+|any\s+)?(?:errors?|bugs?|issues?|problems?)\s+(?:on|in|from)\s+(?:my\s+|the\s+)?(?:screen|window|display)\b",
            r"\b(?:mere|meri|is|ye|yeh)\s+(?:screen|window)\s+(?:pe|par|per|mein|me).*\b(?:error|errors|bug|bugs|galti|problem|issue)\b",
            r"\b(?:find|check|show)\s+(?:errors?|bugs?)\s+(?:on\s+screen|while\s+scrolling|here)\b",
            r"\bany\s+(?:bugs?|errors?|issues?)\s+(?:here|on\s+screen)\b",
            r"\breview\s+what\s+i\s+scrolled\b",
        )
        return any(re.search(p, low) for p in pats)

    def _parse_findings_from_markdown(self, md_text: str) -> List[Dict[str, str]]:
        items: List[Dict[str, str]] = []
        for heading, kind in (
            ("Confirmed Errors / Bugs", "bug"),
            ("Doc / Grammar Issues", "grammar"),
        ):
            sec = self._extract_section(md_text, heading)
            if not sec:
                continue
            for ln in sec.splitlines():
                m = re.match(r"^\s*(?:[-*•]|\d+\.)\s+(.+)$", ln)
                if not m:
                    continue
                val = m.group(1).strip()
                low = val.lower()
                if low.startswith(("none confirmed", "n/a", "no errors", "no grammar")):
                    continue
                items.append({"kind": kind, "text": val})
        return items

    def _analyze_watched_screen(
        self,
        user_prompt: str,
        *,
        req_id: Optional[int] = None,
        cancel_evt: Optional[threading.Event] = None,
    ) -> Tuple[str, str]:
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")
        contents: List[Any] = []
        frame_count = 0
        titles: List[str] = []

        st = screen_watcher.get_status()
        if st["frame_count"] >= 2:
            strip = screen_watcher.build_stitched_strip(max_frames=6)
            if strip.get("ok") and strip.get("png_bytes"):
                contents.append(types.Part.from_bytes(data=strip["png_bytes"], mime_type="image/png"))
                frame_count = int(strip.get("frame_count") or 0)
                titles = list(strip.get("titles") or [])
            recent = screen_watcher.get_recent_frames(max_key_frames=1)
            if recent:
                contents.append(types.Part.from_bytes(data=recent[-1]["png_bytes"], mime_type="image/png"))
        elif st["frame_count"] == 1:
            recent = screen_watcher.get_recent_frames(max_key_frames=1)
            contents.append(types.Part.from_bytes(data=recent[0]["png_bytes"], mime_type="image/png"))
            frame_count = 1
            if recent[0].get("window_title"):
                titles = [str(recent[0]["window_title"])]
        else:
            is_mini = bool(self._is_mini_mode_fn()) if self._is_mini_mode_fn else False
            cap = capture_screen_png(is_mini_mode=is_mini)
            if not cap.get("ok"):
                cap_err = str(cap.get("message") or cap.get("error") or "Screen capture failed.")
                event_bus.log("ERROR", "agent_router", f"Live screen capture failed in _analyze_watched_screen: {cap_err}")
                try:
                    ws_files = [p.name for p in sorted(BASE_DIR.iterdir()) if p.is_file()][:20]
                    ws_list = ", ".join(ws_files)
                except Exception:
                    ws_list = "unavailable"
                return (
                    f"### Capture Error\n- Screen capture failed: `{cap_err}`\n\n"
                    f"### Workspace Fallback\n- Files in workspace: {ws_list}\n\n"
                    f"SPOKEN: Boss, live screen capture failed — exact error is in the log panel.\n"
                    f"SUGGESTIONS: Try again | Watch my screen | Check system stats"
                ), "capture_error"
            contents.append(types.Part.from_bytes(data=cap["png_bytes"], mime_type="image/png"))
            frame_count = 1
            if cap.get("window_title"):
                titles = [str(cap["window_title"])]

        lang_profile = LANGUAGE_PROFILES.get(self.active_language, LANGUAGE_PROFILES["english"])
        ctx_desc = ", ".join(titles) if titles else "active scrolled window"
        contents.append(
            f"Analyzed {frame_count} captured frame(s) from: {ctx_desc}.\n"
            f"User request: {user_prompt}"
        )
        full_sys = (
            f"{SCROLL_WATCH_SYSTEM_INSTRUCTION}\n\n"
            f"CURRENT CONTEXT:\n"
            f"- ACTIVE RESPONSE LANGUAGE: {lang_profile['label']} ({lang_profile['code']})\n"
            f"- Frames Included: {frame_count}\n"
        )
        self._record_tool("screen_watch_review", "ok", f"{frame_count} frame(s): {ctx_desc[:80]}")

        ocr_frames = [f["png_bytes"] for f in screen_watcher.get_recent_frames(max_key_frames=3) if f.get("png_bytes")]
        local_all_ocr = run_all_local("screen_ocr", ocr_frames)
        local_ocr = local_all_ocr.report
        self._record_tool("local_ocr", "ok", f"{len(local_ocr.issues)} token(s), ocr={local_ocr.ocr_available}")
        local_only_watch, watch_local_reason = should_return_local_only(user_prompt, local_all_ocr, is_multi_frame=(frame_count >= 2))
        escalate, gate_reason = should_escalate_to_gemini(user_prompt, local_ocr, is_multi_frame=(frame_count >= 2))
        if (local_only_watch or not escalate) and local_ocr.ocr_available:
            badge = "[LOCAL]" if local_ocr.has_fatal_or_lint_errors else "[LOCAL ONLY - NO API]"
            self._record_tool(badge, "ok", watch_local_reason if local_only_watch else gate_reason)
            count = len(local_ocr.issues)
            spoken = (
                f"Local OCR found {count} error token(s) on screen — list is in HUD."
                if count
                else "Local OCR found no obvious error tokens on screen, Boss."
            )
            body = (
                f"### Issues Found\n{local_ocr.summary_markdown()}\n\n"
                f"### Change Summary\n- Checked locally via {', '.join(local_ocr.tools_run)} with zero Gemini API calls.\n\n"
                f"SPOKEN: {spoken}\n"
                f"SUGGESTIONS: Errors batao | Suggest something better | Stop watching"
            )
            return body, "local_only"

        ocr_ctx = ""
        if local_ocr.extracted_text or local_ocr.issues:
            ocr_ctx = (
                f"\n\nLOCAL OCR PRE-CHECK ({', '.join(local_ocr.tools_run)}):\n"
                f"{local_ocr.summary_markdown()}\n"
                + (f"Extracted lines:\n{local_ocr.extracted_text[:2000]}\n" if local_ocr.extracted_text else "")
            )
        contents.append(f"Escalation reason: {gate_reason}{ocr_ctx}")

        errors: List[str] = []
        raw_text = ""
        used_model = ""
        for model_name in MODEL_CHAIN:
            if self._is_request_stale(req_id, cancel_evt):
                return "", "cancelled"
            if self._model_cooldowns.get(model_name, 0.0) > time.time():
                continue
            try:
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=full_sys,
                        temperature=0.2,
                        max_output_tokens=4096,
                    ),
                )
                if self._is_request_stale(req_id, cancel_evt):
                    return "", "cancelled"
                txt = (resp.text or "").strip()
                if txt:
                    raw_text = txt
                    used_model = f"{model_name}+watch"
                    break
            except Exception as exc:
                err_str = f"{type(exc).__name__}: {exc}"
                errors.append(f"{model_name} -> {err_str}")
                event_bus.log("WARNING", "agent_router", f"Scroll watch review via {model_name} failed", exc)
                if any(tok in err_str for tok in ("503", "504", "429", "UNAVAILABLE", "DEADLINE", "RESOURCE_EXHAUSTED", "ReadTimeout", "Timeout")):
                    self._model_cooldowns[model_name] = time.time() + 60.0
                continue
        if not raw_text:
            raise RuntimeError("All Gemini models failed for screen watch review: " + " | ".join(errors))

        clean_body, _, _ = extract_structured_tail(raw_text)
        findings = self._parse_findings_from_markdown(clean_body)
        if findings:
            screen_watcher.record_findings(findings)
        self._record_tool("[LOCAL -> GEMINI]", "ok", f"ocr={local_ocr.ocr_available}, {frame_count} frame(s)")
        return raw_text, used_model

    def run_live_watch_alert_check(self, frame_info: Dict[str, Any]) -> None:
        if self.client is None or not screen_watcher.can_emit_live_alert():
            return
        if not self._live_watch_lock.acquire(blocking=False):
            return
        try:
            png_bytes = frame_info.get("png_bytes")
            if not png_bytes:
                return
            w_title = str(frame_info.get("window_title") or "active window")
            screen_watcher.mark_live_alert_sent()
            prompt = (
                "Inspect this screenshot briefly. If there is a REAL, definite bug, syntax error, crash risk, or major typo, "
                "reply with at most 2 short bullet lines starting with `- `. If nothing clearly broken is visible, reply `OK`."
            )
            part = types.Part.from_bytes(data=png_bytes, mime_type="image/png")
            for model_name in MODEL_CHAIN:
                if self._model_cooldowns.get(model_name, 0.0) > time.time():
                    continue
                try:
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=[part, prompt],
                        config=types.GenerateContentConfig(temperature=0.1, max_output_tokens=200),
                    )
                    txt = (resp.text or "").strip()
                    if not txt or txt.upper() == "OK" or txt.upper().startswith("OK."):
                        return
                    items = [
                        {"kind": "bug", "text": re.sub(r"^\s*[-*•]\s+", "", ln).strip()}
                        for ln in txt.splitlines()
                        if ln.strip().startswith(("-", "*", "•"))
                    ]
                    if items:
                        added = screen_watcher.record_findings(items)
                        if added:
                            alert_msg = f"[WATCH] {added} new issue(s) spotted in {w_title}: {items[0]['text']}"
                            event_bus.emit("watch_alert", {"message": alert_msg, "items": items, "window_title": w_title})
                            event_bus.log("WARNING", "screen_watch", alert_msg)
                    return
                except Exception:
                    continue
        finally:
            self._live_watch_lock.release()

    def _is_apply_changes_request(self, text: str) -> bool:
        low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
        if not low:
            return False
        if self._is_review_or_debug_request(text):
            return False
        return bool(
            re.match(
                r"^(?:please\s+)?(?:apply\s+(?:these|the|those)?\s*(?:changes|fixes|edits)|save\s+(?:the\s+)?(?:fixed|corrected|updated)\s+version|update\s+(?:this|the)\s+(?:doc|docx|file)|overwrite\s+with\s+(?:the\s+)?fix|apply\s+fix(?:es)?)$",
                low,
            )
        )

    def _is_review_or_debug_request(self, text: str) -> Optional[str]:
        low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
        if not low:
            return None
        doc_pats = (
            r"\b(?:review|audit|proofread|check)\s+(?:this|the|my|that)?\s*(?:doc|docx|document|pdf|paragraph|essay|report|notes|file)\b",
            r"\bgrammar\b.*\b(?:check|fix|audit|typos?|karo)\b",
            r"\btypos?\b.*\b(?:check|fix|find|karo)\b",
            r"\b(?:rewrite|polish|fix\s+grammar\s+in)\s+(?:this|the|my)?\s*(?:paragraph|sentence|doc|docx|document|text)\b",
            r"\b(?:is|ye|yeh)\s+(?:doc|docx|document|pdf|paragraph)\s+(?:me|mein|main|pe|par)\s+(?:kya\s+)?(?:mistake|error|galti|typo|grammar)\b",
        )
        if any(re.search(p, low) for p in doc_pats):
            return "doc"
        code_pats = (
            r"\b(?:debug|fix\s+errors?\s+in|find\s+bugs?\s+in|review|optimize|refactor)\s+(?:this|the|my|that)?\s*(?:code|script|program|file|function|snippet)\b",
            r"\b(?:suggest\s+something\s+better|optimize|refactor|debug|review)\b.*\.(?:py|java|kt|cpp|cc|c|cs|js|ts|jsx|tsx|html|css|sql)\b",
            r"\b(?:local\s+check|quick\s+lint|syntax\s+only|offline\s+check|sirf\s+syntax|local\s+lint|security\s+check|local\s+scan|secret\s+check)\b",
            r"\b(?:is|ye|yeh)\s+(?:code|script|file|program)\s+(?:me|mein|main)\s+(?:kya\s+)?(?:bug|error|problem|galti|issue)\b",
            r"\b(?:code|script)\s+review\s+karo\b",
            r"\bfix\s+(?:all\s+)?bugs?\b",
            r"\bdebug\b.*\.(?:py|java|kt|cpp|cc|c|cs|js|ts|jsx|tsx|html|css|sql)\b",
            r"\bfix\s+(?:errors?\s+in\s+)?[^\s]+\.(?:py|java|kt|cpp|cc|c|cs|js|ts|jsx|tsx|html|css|sql)\b",
        )
        if any(re.search(p, low) for p in code_pats):
            return "code"
        if re.search(r"\b(?:review|audit|proofread|grammar|typos?|mistakes?)\b", low) and re.search(r"\.(?:docx|doc|pdf|txt|md)\b", low):
            return "doc"
        return None

    def _extract_explicit_local_path(self, text: str) -> Optional[Path]:
        raw = text or ""
        m_abs = re.search(r"[\"']?([A-Za-z]:\\[^\"'\r\n]+?\.(?:py|pyw|java|kt|cpp|cc|c|h|hpp|cs|js|mjs|jsx|ts|tsx|html|htm|css|sql|json|docx|doc|pdf|txt|md|csv))[\"']?", raw)
        if m_abs:
            p = Path(m_abs.group(1).strip())
            if p.is_file():
                return p.resolve()
        m_rel = re.search(r"[\"']?([A-Za-z0-9_./\\-]+\.(?:py|pyw|java|kt|cpp|cc|c|h|hpp|cs|js|mjs|jsx|ts|tsx|html|htm|css|sql|json|docx|doc|pdf|txt|md|csv))[\"']?", raw)
        if m_rel:
            cand = m_rel.group(1).strip()
            search_dirs = [
                BASE_DIR,
                BASE_DIR / "uploads",
                GENERATED_CODE_DIR,
                BASE_DIR / "exports",
                SANDBOX_DIR,
                Path(os.environ.get("USERPROFILE", "")) / "Desktop",
            ]
            for d in search_dirs:
                p = (d / cand).resolve()
                if p.is_file():
                    return p
        return None

    def _extract_section(self, md_text: str, heading: str) -> str:
        pat = rf"(?is)###\s*{re.escape(heading)}\s*\n([\s\S]*?)(?=\n###\s+|\Z)"
        m = re.search(pat, md_text or "")
        return m.group(1).strip() if m else ""

    def _resolve_review_target(
        self,
        text: str,
        explicit_attachments: List[Dict[str, Any]],
        fallback_kind: str,
    ) -> Dict[str, Any]:
        target_att: Optional[Dict[str, Any]] = None
        if explicit_attachments:
            target_att = explicit_attachments[-1]
        elif self._last_attachment_ids:
            active_rows = nova_store.get_uploads_by_ids(self._last_attachment_ids)
            if active_rows:
                target_att = active_rows[-1]

        if target_att is not None:
            fp = Path(str(target_att.get("local_path") or target_att.get("path") or ""))
            if fp.is_file():
                ext = fp.suffix.lower()
                kind = "code" if ext in _CODE_EXTS else ("doc" if ext in _DOC_EXTS else fallback_kind)
                return {
                    "source_mode": "upload",
                    "source_path": str(fp.resolve()),
                    "filename": str(target_att.get("filename") or fp.name),
                    "mime_type": str(target_att.get("mime_type") or ""),
                    "ext": ext,
                    "kind": kind,
                }

        explicit_p = self._extract_explicit_local_path(text)
        if explicit_p is not None:
            ext = explicit_p.suffix.lower()
            kind = "code" if ext in _CODE_EXTS else ("doc" if ext in _DOC_EXTS else fallback_kind)
            return {
                "source_mode": "path",
                "source_path": str(explicit_p),
                "filename": explicit_p.name,
                "mime_type": "application/pdf" if ext == ".pdf" else "",
                "ext": ext,
                "kind": kind,
            }

        is_mini = bool(self._is_mini_mode_fn()) if self._is_mini_mode_fn else False
        cap = capture_review_source(is_mini_mode=is_mini)
        return {
            "source_mode": "screen_clipboard",
            "source_path": "",
            "filename": str(cap.get("window_title") or "active window"),
            "mime_type": "image/png" if cap.get("png_bytes") else "text/plain",
            "ext": "",
            "kind": fallback_kind,
            "png_bytes": cap.get("png_bytes"),
            "clipboard_text": cap.get("clipboard_text", ""),
            "capture_ok": cap.get("ok", False),
            "capture_error": cap.get("capture_error", ""),
        }

    def _run_review_or_debug(
        self,
        user_prompt: str,
        explicit_attachments: List[Dict[str, Any]],
        fallback_kind: str,
        *,
        req_id: Optional[int] = None,
        cancel_evt: Optional[threading.Event] = None,
    ) -> Tuple[str, str]:
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")

        tgt = self._resolve_review_target(user_prompt, explicit_attachments, fallback_kind)
        kind = tgt["kind"]
        src_mode = tgt["source_mode"]
        src_path = tgt["source_path"]
        fname = tgt["filename"]
        ext = tgt["ext"]
        lang = EXT_TO_LANG.get(ext, "text")

        contents: List[Any] = []
        local_report: Optional[LocalReport] = None
        local_all = None
        if src_mode in ("upload", "path"):
            fp = Path(src_path)
            if ext == ".pdf":
                if fp.stat().st_size <= 20 * 1024 * 1024:
                    contents.append(types.Part.from_bytes(data=fp.read_bytes(), mime_type="application/pdf"))
                else:
                    contents.append(self.client.files.upload(file=str(fp)))
            elif ext in (".png", ".jpg", ".jpeg", ".webp"):
                contents.append(types.Part.from_bytes(data=fp.read_bytes(), mime_type=tgt["mime_type"] or "image/png"))
                local_all = run_all_local("screen_ocr", [fp.read_bytes()])
                local_report = local_all.report
            elif ext in (".docx", ".doc"):
                extracted = self._extract_document_text(fp, ext)
                contents.append(f"[Document: {fname}]\n{extracted}")
                local_all = run_all_local("doc", fp, language=lang)
                local_report = local_all.report
            else:
                extracted = fp.read_text(encoding="utf-8", errors="replace")[:32000]
                contents.append(f"[File: {fname} ({lang})]\n{extracted}")
                local_all = run_all_local("code", fp, language=lang)
                local_report = local_all.report
        else:
            if not tgt.get("capture_ok"):
                raise RuntimeError(f"Could not capture screen or clipboard: {tgt.get('capture_error') or 'no source available'}")
            if tgt.get("png_bytes"):
                contents.append(types.Part.from_bytes(data=tgt["png_bytes"], mime_type="image/png"))
            if tgt.get("clipboard_text"):
                contents.append(f"[Clipboard text]\n{tgt['clipboard_text']}")
                local_all = run_all_local(kind, tgt["clipboard_text"], language=lang if kind == "code" else None)
                local_report = local_all.report
            elif tgt.get("png_bytes"):
                local_all = run_all_local("screen_ocr", [tgt["png_bytes"]])
                local_report = local_all.report

        if local_report is not None:
            wants_apply_early = bool(re.search(r"\b(?:apply|overwrite|update\s+(?:this|the)\s+(?:doc|docx|file)|save\s+(?:the\s+)?fixed)\b", user_prompt.lower()))
            ret_local, local_reason = (
                should_return_local_only(user_prompt, local_all, is_multi_frame=False, wants_apply=wants_apply_early)
                if local_all is not None
                else (False, "")
            )
            escalate, gate_reason = should_escalate_to_gemini(user_prompt, local_report, is_multi_frame=False)
            if ret_local:
                escalate = False
                gate_reason = local_reason
            self._record_tool(
                "local_checks",
                "warn" if local_report.has_fatal_or_lint_errors else "ok",
                f"{', '.join(local_report.tools_run)} ({len(local_report.issues)} issue(s))",
            )
            if not escalate:
                badge = "[LOCAL]" if local_report.has_fatal_or_lint_errors else "[LOCAL ONLY - NO API]"
                self._record_tool(badge, "ok", gate_reason)
                count = len(local_report.issues)
                if count > 0:
                    first_msg = local_report.issues[0].message
                    spoken = f"Local check found {count} issue(s) — top one: {first_msg[:90]}."
                    body = (
                        f"### Issues Found\n{local_report.summary_markdown()}\n\n"
                        f"### Change Summary\n- Caught locally via {', '.join(local_report.tools_run)} with zero Gemini API calls.\n\n"
                        f"SPOKEN: {spoken}\n"
                        f"SUGGESTIONS: Debug this code | Suggest something better | Apply these changes"
                    )
                else:
                    spoken = "Local check looks clean, Boss — 0 syntax or lint errors found."
                    body = (
                        f"### Issues Found\n{local_report.summary_markdown()}\n\n"
                        f"### Change Summary\n- Clean offline pass via {', '.join(local_report.tools_run)} with zero Gemini API calls.\n\n"
                        f"SPOKEN: {spoken}\n"
                        f"SUGGESTIONS: Suggest something better | Refactor this code | Logic check"
                    )
                return body, "local_only"
            contents.append(
                f"STEP 1 LOCAL ANALYZER REPORT ({', '.join(local_report.tools_run)}, reason={gate_reason}):\n"
                f"{local_report.summary_markdown()}\n"
                "Do NOT repeat already-caught local syntax/lint lines verbatim; focus on root causes, logic bugs, optimizations, and the complete fix."
            )

        contents.append(f"User request: {user_prompt}\nTarget: {fname} (source={src_mode})")
        sys_inst = DEBUG_SYSTEM_INSTRUCTION if kind == "code" else DOC_AUDIT_SYSTEM_INSTRUCTION
        lang_profile = LANGUAGE_PROFILES.get(self.active_language, LANGUAGE_PROFILES["english"])
        full_sys = (
            f"{sys_inst}\n\n"
            f"CURRENT CONTEXT:\n"
            f"- ACTIVE RESPONSE LANGUAGE: {lang_profile['label']} ({lang_profile['code']})\n"
            f"- Source Mode: {src_mode}\n"
            f"- Target File: {fname}\n"
        )
        self._record_tool("debug_code" if kind == "code" else "audit_document", "ok", f"{fname} ({src_mode})")

        raw_text = ""
        used_model = ""
        errors: List[str] = []
        for model_name in MODEL_CHAIN:
            if self._is_request_stale(req_id, cancel_evt):
                return "", "cancelled"
            if self._model_cooldowns.get(model_name, 0.0) > time.time():
                continue
            try:
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=full_sys,
                        temperature=0.2,
                        max_output_tokens=8192,
                    ),
                )
                if self._is_request_stale(req_id, cancel_evt):
                    return "", "cancelled"
                txt = (resp.text or "").strip()
                if txt:
                    raw_text = txt
                    used_model = f"{model_name}+{'debug' if kind == 'code' else 'audit'}"
                    break
            except Exception as exc:
                err_str = f"{type(exc).__name__}: {exc}"
                errors.append(f"{model_name} -> {err_str}")
                event_bus.log("WARNING", "agent_router", f"Review/debug via {model_name} failed", exc)
                if any(tok in err_str for tok in ("503", "504", "429", "UNAVAILABLE", "DEADLINE", "RESOURCE_EXHAUSTED", "ReadTimeout", "Timeout")):
                    self._model_cooldowns[model_name] = time.time() + 60.0
                continue
        if not raw_text:
            raise RuntimeError("All Gemini models failed for review/debug: " + " | ".join(errors))

        clean_body, _, _ = extract_structured_tail(raw_text)
        issues_md = self._extract_section(clean_body, "Issues Found")
        corr_section = self._extract_section(clean_body, "Corrected Output")
        code_blocks = extract_code_blocks(corr_section or clean_body)
        if kind == "code" and code_blocks:
            corrected_payload = code_blocks[0]["code"]
            lang = code_blocks[0]["language"] or lang
        else:
            corrected_payload = corr_section or clean_body

        with self._req_lock:
            self._last_review_state = {
                "kind": kind,
                "source_mode": src_mode,
                "source_path": src_path,
                "filename": fname,
                "language": lang,
                "issues_markdown": issues_md,
                "corrected_text": corrected_payload,
            }
        auto_fixer.save_pending_from_review(self._last_review_state)

        want_auto_apply = bool(re.search(r"\b(?:apply|overwrite|update\s+(?:this|the)\s+(?:doc|docx|file)|save\s+(?:the\s+)?fixed)\b", user_prompt.lower()))
        if want_auto_apply and src_path:
            app_res = apply_review_changes(
                src_path,
                corrected_payload,
                kind=kind,
                original_filename=fname,
                issues_markdown=issues_md,
                exports_dir=BASE_DIR / "exports",
            )
            if app_res.get("ok"):
                self._record_tool("apply_review_changes", "ok", str(app_res.get("applied_path") or ""))
                bak_note = f"\n- Backup: `{app_res['backup_path']}`" if app_res.get("backup_path") else ""
                applied_md = f"\n\n### Applied File Path\n- Applied: `{app_res['applied_path']}`{bak_note}"
                m_spk = re.search(r"(?im)^SPOKEN:", raw_text)
                if m_spk:
                    raw_text = f"{raw_text[:m_spk.start()].rstrip()}{applied_md}\n\n{raw_text[m_spk.start():]}"
                else:
                    raw_text = f"{raw_text.rstrip()}{applied_md}"
            else:
                self._record_tool("apply_review_changes", "warn", str(app_res.get("message") or ""))
        self._record_tool("[LOCAL -> GEMINI]", "ok", f"{fname}")
        return raw_text, used_model

    def _handle_apply_last_review(self, *, source: str = "chat", speak_reply: bool = True) -> Dict[str, Any]:
        with self._req_lock:
            state = dict(self._last_review_state) if self._last_review_state else None
        if not state:
            reply = "No pending review or debug fix to apply yet, Boss. Run 'debug this code' or 'review this doc' first."
            event_bus.emit_tool("apply_review_changes", "warn", "No pending review")
            msg = event_bus.emit_message("assistant", reply, spoken_text=reply, tools=[{"name": "apply_review_changes", "status": "warn", "summary": "No pending review"}], model="review_router", source=source)
            if speak_reply and self.speak_fn:
                self.speak_fn(reply, interrupt=True)
            return {"ok": False, "exit": False, "reply": reply, "full_markdown": reply, "spoken_summary": reply, "message": msg}

        res = apply_review_changes(
            state.get("source_path", ""),
            state.get("corrected_text", ""),
            kind=state.get("kind", "code"),
            original_filename=state.get("filename", ""),
            issues_markdown=state.get("issues_markdown", ""),
            exports_dir=BASE_DIR / "exports",
        )
        status = "ok" if res.get("ok") else "warn"
        tool = {"name": "apply_review_changes", "status": status, "summary": str(res.get("message") or "")[:160]}
        event_bus.emit_tool(tool["name"], status, tool["summary"])
        if res.get("ok"):
            bak_line = f"\n- Backup: `{res['backup_path']}`" if res.get("backup_path") else ""
            reply_md = f"### Applied File Path\n- Applied: `{res['applied_path']}`{bak_line}\n\n{res['message']}"
            spoken = res["message"]
        else:
            reply_md = res.get("message") or "Could not apply changes, Boss."
            spoken = reply_md
        with self._req_lock:
            self.last_reply_text = spoken
            self.last_reply_markdown = reply_md
        msg = event_bus.emit_message(
            "assistant",
            reply_md,
            spoken_text=spoken,
            tools=[tool],
            suggestions=["Review again", "Open exports folder"],
            model="review_router",
            source=source,
        )
        if speak_reply and self.speak_fn:
            self.speak_fn(spoken, interrupt=True)
        return {"ok": bool(res.get("ok")), "exit": False, "reply": reply_md, "full_markdown": reply_md, "spoken_summary": spoken, "result": res, "tools": [tool], "message": msg}

    def _is_platform_task_request(self, text: str) -> Optional[Dict[str, Any]]:
        if self._is_review_or_debug_request(text):
            return None
        return classify_creation_task(text)

    def _parse_json_object(self, raw_text: str) -> Optional[Dict[str, Any]]:
        cleaned = (raw_text or "").strip()
        m_fence = re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", cleaned, flags=re.IGNORECASE)
        if m_fence:
            cleaned = m_fence.group(1)
        else:
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start >= 0 and end > start:
                cleaned = cleaned[start : end + 1]
        try:
            data = json.loads(cleaned)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _gemini_text(
        self,
        prompt: str,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.25,
        req_id: Optional[int] = None,
        cancel_evt: Optional[threading.Event] = None,
        tag: str = "task",
    ) -> Tuple[str, str]:
        errors: List[str] = []
        for model_name in MODEL_CHAIN:
            if self._is_request_stale(req_id, cancel_evt):
                return "", "cancelled"
            if self._model_cooldowns.get(model_name, 0.0) > time.time():
                continue
            try:
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(temperature=temperature, max_output_tokens=max_tokens),
                )
                if self._is_request_stale(req_id, cancel_evt):
                    return "", "cancelled"
                txt = (resp.text or "").strip()
                if txt:
                    return txt, f"{model_name}+{tag}"
            except Exception as exc:
                err_str = f"{type(exc).__name__}: {exc}"
                errors.append(f"{model_name} -> {err_str}")
                event_bus.log("WARNING", "agent_router", f"Platform task ({tag}) via {model_name} failed", exc)
                if any(tok in err_str for tok in ("503", "504", "429", "UNAVAILABLE", "DEADLINE", "RESOURCE_EXHAUSTED", "ReadTimeout", "Timeout")):
                    self._model_cooldowns[model_name] = time.time() + 60.0
                continue
        raise RuntimeError(f"All Gemini models failed for {tag}: " + " | ".join(errors))

    def _extract_project_files(self, raw_text: str, default_ext: str = ".py") -> Tuple[str, str, List[Dict[str, str]]]:
        txt = (raw_text or "").strip()
        m_proj = re.search(r"(?im)^PROJECT:\s*([^\r\n`]+)", txt)
        m_sum = re.search(r"(?im)^SUMMARY:\s*([^\r\n]+)", txt)
        proj_name = m_proj.group(1).strip(" `\"'") if m_proj else ""
        sum_txt = m_sum.group(1).strip() if m_sum else ""

        files: List[Dict[str, str]] = []
        pattern = re.compile(
            r"(?im)^(?:FILE|FILENAME):\s*`?([^\r\n`]+?)`?\s*\r?\n```[a-zA-Z0-9_+-]*\r?\n([\s\S]*?)\r?\n```"
        )
        for m in pattern.finditer(txt):
            fp = m.group(1).strip(" `\"'")
            code = m.group(2)
            if fp and code.strip():
                files.append({"path": fp, "content": code})

        if not files:
            data = self._parse_json_object(txt)
            if data and isinstance(data.get("files"), list):
                proj_name = str(data.get("project_name") or proj_name)
                sum_txt = str(data.get("summary") or sum_txt)
                for item in data["files"]:
                    if isinstance(item, dict) and item.get("content"):
                        files.append({
                            "path": str(item.get("path") or f"main{default_ext}"),
                            "content": str(item.get("content")),
                        })

        if not files:
            blocks = extract_code_blocks(txt)
            non_json = [b for b in blocks if b.get("language", "").lower() != "json"]
            pick = non_json[0] if non_json else (blocks[0] if blocks else None)
            if pick and pick.get("code", "").strip():
                files.append({"path": f"nova_app{default_ext}", "content": pick["code"]})

        return proj_name, sum_txt, files

    def _run_platform_task(
        self,
        user_prompt: str,
        task_info: Any,
        *,
        req_id: Optional[int] = None,
        cancel_evt: Optional[threading.Event] = None,
    ) -> Tuple[str, str]:
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")

        if isinstance(task_info, str):
            platform_key = task_info
            subtype = "code" if platform_key in ("antigravity", "android_studio", "vscode") else platform_key
            target_pages = estimate_target_pages(user_prompt)
            is_script = False
            is_project = False
        else:
            platform_key = str(task_info.get("platform_key") or "word")
            subtype = str(task_info.get("subtype") or platform_key)
            target_pages = int(task_info.get("target_pages") or 0)
            is_script = bool(task_info.get("is_script"))
            is_project = bool(task_info.get("is_project"))

        low = user_prompt.lower()
        want_launch = not any(k in low for k in ("don't open", "do not open", "mat khol", "no launch", "without opening"))
        out_dir = DESKTOP_DIR
        spec_label = PLATFORM_SPECS.get(platform_key, {}).get("label", platform_key)
        used_model = f"platform+{platform_key}"
        deliv: Dict[str, Any] = {}
        body_md = ""
        spoken = ""

        if platform_key in ("antigravity", "android_studio", "vscode"):
            save_name, _ = self._extract_code_save_target(user_prompt)
            ext_guess = ".py"
            if "kotlin" in low:
                ext_guess = ".kt"
            elif "java" in low or platform_key == "android_studio":
                ext_guess = ".java"
            elif "c++" in low or "cpp" in low:
                ext_guess = ".cpp"
            elif "c#" in low:
                ext_guess = ".cs"
            elif "html" in low:
                ext_guess = ".html"
            elif "typescript" in low or re.search(r"\bts\b", low):
                ext_guess = ".ts"
            elif "javascript" in low or re.search(r"\bjs\b", low):
                ext_guess = ".js"

            proj_hint = "Create 2 to 3 well-organized runnable source files if helpful (avoid unnecessary README fluff)." if is_project else "Create 1 complete runnable source file (or 2 if clearly needed)."
            gen_prompt = (
                f"Build a complete, production-ready, fully functional solution for {spec_label}:\n"
                f"Request: {user_prompt}\n"
                f"{proj_hint}\n"
                "Format STRICTLY as plain text header lines followed by fenced code blocks (NO JSON wrapper):\n"
                "PROJECT: <clean_folder_name>\n"
                "SUMMARY: <1 short sentence>\n\n"
                f"FILE: <clean_filename{ext_guess}>\n"
                "```<lang>\n<complete runnable code>\n```\n\n"
                "Every file must contain COMPLETE runnable code with zero placeholders, zero truncation, and standard library modules wherever possible. Do NOT wrap the whole response in ```json."
            )
            raw_gen, used_model = self._gemini_text(gen_prompt, max_tokens=8192, req_id=req_id, cancel_evt=cancel_evt, tag=platform_key)
            if used_model == "cancelled":
                return "", "cancelled"

            proj_parsed, sum_txt, files_list = self._extract_project_files(raw_gen, default_ext=ext_guess)
            proj_name = save_name or proj_parsed or "NOVA_Project"
            if not files_list:
                raise RuntimeError("Gemini did not return valid runnable code blocks for the IDE task.")
            if save_name and len(files_list) == 1:
                files_list[0]["path"] = save_name

            deliv = build_code_project(
                proj_name,
                files_list,
                platform_key=platform_key,
                output_dir=out_dir,
                force_folder=is_project and len(files_list) > 1,
                launch=want_launch,
                summary=sum_txt,
            )
            open_phrase = "khol diya hai" if deliv.get("launched") else "save kar diya hai"
            spoken = f"{deliv['filename']} {spec_label} mein Desktop par {open_phrase}, Boss."
            preview_code = str(files_list[0].get("content") or "")
            preview_lang = Path(str(files_list[0].get("path") or "main.py")).suffix.lstrip(".") or "python"
            file_bullets = "\n".join(f"  - `{p}`" for p in deliv.get("files_list", []))
            body_md = (
                f"### Deliverable Ready ({spec_label})\n"
                f"- **Stats:** `{deliv.get('stats_label', '')}`\n"
                f"- **Saved Path:** `{deliv.get('project_dir') or deliv['file_path']}`\n"
                + (f"- **Files:**\n{file_bullets}\n" if deliv.get("files_count", 1) > 1 else "")
                + (f"- **Backup:** `{deliv['backup_path']}`\n" if deliv.get("backup_path") else "")
                + f"- **Local Checks:** `{deliv.get('local_issues', 0)} issue(s)`\n"
                + (f"\n```{preview_lang}\n{preview_code[:4500]}\n```" if preview_code else "")
            )

        elif platform_key == "word":
            doc_subtype = detect_doc_subtype(user_prompt) or "report"
            if is_local_compose_only() and not is_script and doc_subtype in ("report", "essay", "letter"):
                req_pages = target_pages or (3 if doc_subtype == "essay" else (1 if doc_subtype == "letter" else 5))
                author_name = resolve_author(user_prompt)
                event_bus.set_state("thinking", f"Researching {doc_subtype} (~{req_pages} pages)...")
                bundle = self._retrieve_multi_angle_bundle(
                    user_prompt,
                    doc_subtype=doc_subtype,
                    target_pages=req_pages,
                    req_id=req_id,
                    cancel_evt=cancel_evt,
                )
                if bundle.get("cancelled"):
                    return "", "cancelled"
                if doc_subtype == "essay":
                    deliv = build_essay_docx(bundle, author=author_name, target_pages=req_pages, output_dir=out_dir, launch=want_launch)
                elif doc_subtype == "letter":
                    raw_paras = [str(bundle.get("direct_answer") or "")] + [str(f) for f in (bundle.get("facts") or [])[:4]]
                    deliv = build_letter_docx(
                        str(bundle.get("title") or user_prompt),
                        str(bundle.get("title") or user_prompt),
                        "Dear Sir/Madam,",
                        [p for p in raw_paras if p.strip()],
                        author=author_name,
                        output_dir=out_dir,
                        launch=want_launch,
                    )
                else:
                    deliv = build_report_docx(bundle, author=author_name, target_pages=req_pages, output_dir=out_dir, launch=want_launch)
                deliv["pipeline_tag"] = PIPELINE_TAG
                used_model = f"{bundle.get('retrieval_source', 'research')}+{doc_subtype}_local"
            elif target_pages > 3:
                num_sections = max(4, min(18, target_pages if target_pages <= 12 else round(target_pages * 0.7)))
                words_per_sec = max(300, min(750, round((target_pages * 360) / num_sections)))
                outline_prompt = (
                    f"Create a detailed chapter/section outline for a {target_pages}-page Word document on:\n"
                    f"{user_prompt}\n"
                    "Return ONLY valid JSON inside ```json ... ``` with schema:\n"
                    f'{{"title": "...", "subtitle": "...", "filename": "clean_name.docx", "sections": [{{"title": "Section Title", "focus": "key points to cover", "target_words": {words_per_sec}}}]}}\n'
                    f"Include exactly {num_sections} comprehensive, non-overlapping sections suitable for a {'script' if is_script else 'theory assignment / report'}. English/Roman script only."
                )
                event_bus.set_state("thinking", f"Planning {target_pages}-page outline...")
                raw_outline, used_model = self._gemini_text(outline_prompt, max_tokens=2048, req_id=req_id, cancel_evt=cancel_evt, tag="word_outline")
                if used_model == "cancelled":
                    return "", "cancelled"
                outline = self._parse_json_object(raw_outline) or {}
                doc_title = str(outline.get("title") or "Comprehensive Document").strip()
                doc_sub = str(outline.get("subtitle") or "").strip()
                doc_fn = str(outline.get("filename") or doc_title).strip()
                sections = outline.get("sections") if isinstance(outline.get("sections"), list) else []
                if not sections:
                    sections = [{"title": f"Section {i}", "focus": user_prompt, "target_words": words_per_sec} for i in range(1, num_sections + 1)]

                chapters: List[Dict[str, str]] = []
                total_sec = len(sections)
                for idx, sec in enumerate(sections, start=1):
                    if self._is_request_stale(req_id, cancel_evt):
                        return "", "cancelled"
                    s_title = str(sec.get("title") or f"Section {idx}").strip()
                    s_focus = str(sec.get("focus") or "").strip()
                    s_words = int(sec.get("target_words") or words_per_sec)
                    event_bus.set_state("thinking", f"Writing section {idx}/{total_sec}...")
                    event_bus.emit("deliverable_progress", {
                        "step": idx,
                        "total": total_sec,
                        "label": f"Writing section {idx}/{total_sec}: {s_title}",
                        "platform_label": "Microsoft Word",
                    })
                    style_note = (
                        "Format as a production script using scene headings (SCENE X), [VISUAL: ...] cues, CHARACTER: cues, and spoken dialogue."
                        if is_script
                        else "Use `##` / `###` subheadings, rich explanatory paragraphs, bullet lists, concrete examples, and a compact Markdown comparison table where appropriate."
                    )
                    sec_prompt = (
                        f"Document Title: {doc_title}\n"
                        f"User Request: {user_prompt}\n"
                        f"Write Section {idx} of {total_sec}: **{s_title}**\n"
                        f"Coverage notes: {s_focus}\n"
                        f"Target length: ~{s_words} words.\n"
                        f"{style_note}\n"
                        "Write ONLY this section body in English/Roman script (no Devanagari, no meta commentary)."
                    )
                    sec_txt, sec_model = self._gemini_text(sec_prompt, max_tokens=4096, temperature=0.35, req_id=req_id, cancel_evt=cancel_evt, tag=f"word_s{idx}")
                    if sec_model == "cancelled":
                        return "", "cancelled"
                    used_model = sec_model
                    chapters.append({"title": s_title, "content": sec_txt})

                deliv = build_docx_file(
                    doc_title,
                    subtitle=doc_sub,
                    chapters=chapters,
                    filename=doc_fn,
                    output_dir=out_dir,
                    launch=want_launch,
                    is_script=is_script,
                    target_pages=target_pages,
                )
            else:
                if is_script:
                    gen_prompt = (
                        f"Write a complete, engaging, production-ready script for: {user_prompt}\n"
                        "First line: `TITLE: <Script Title>`\n"
                        "Second line: `FILENAME: <clean_name.docx>`\n"
                        "Format strictly with:\n"
                        "- Scene/segment headings (HOOK, INTRO, SCENE 1 - ..., OUTRO)\n"
                        "- Visual/SFX directions inside square brackets `[VISUAL: ...]`\n"
                        "- Speaker cues in UPPERCASE followed by colon (`HOST:`, `NARRATOR:`) with natural, crisp dialogue on the next lines.\n"
                        "Use clear English/Roman script (no Devanagari)."
                    )
                else:
                    gen_prompt = (
                        f"Write a well-structured, polished Word document for: {user_prompt}\n"
                        "First line: `TITLE: <Document Title>`\n"
                        "Second line: `FILENAME: <clean_name.docx>`\n"
                        "Use `#` / `##` / `###` headings, detailed paragraphs, bullet lists, a summary/comparison Markdown table where helpful, and a crisp Conclusion.\n"
                        "Use clear English/Roman script (no Devanagari)."
                    )
                raw_gen, used_model = self._gemini_text(gen_prompt, max_tokens=6144, temperature=0.35, req_id=req_id, cancel_evt=cancel_evt, tag="word")
                if used_model == "cancelled":
                    return "", "cancelled"
                m_t = re.search(r"(?im)^TITLE:\s*(.+)$", raw_gen)
                m_fn = re.search(r"(?im)^FILENAME:\s*([^\s`]+)", raw_gen)
                doc_title = m_t.group(1).strip(" `") if m_t else ("NOVA Script" if is_script else "NOVA Document")
                doc_fn = m_fn.group(1).strip(" `") if m_fn else doc_title
                clean_md = re.sub(r"(?im)^(?:TITLE|FILENAME):.*$", "", raw_gen).strip()
                deliv = build_docx_file(
                    doc_title,
                    clean_md,
                    filename=doc_fn,
                    output_dir=out_dir,
                    launch=want_launch,
                    is_script=is_script,
                    target_pages=target_pages or 2,
                )

            open_phrase = "khol diya hai" if deliv.get("launched") else "save kar diya hai"
            kind_spoken = "script" if is_script else f"{deliv.get('pages_est', 1)}-page document"
            spoken = f"{kind_spoken} Word mein Desktop par save karke {open_phrase}, Boss."
            body_md = (
                f"### Deliverable Ready (Microsoft Word)\n"
                f"- **Stats:** `{deliv.get('stats_label', '')}`\n"
                f"- **Saved Path:** `{deliv['file_path']}`\n"
                + (f"- **Backup:** `{deliv['backup_path']}`\n" if deliv.get("backup_path") else "")
                + f"- **Local Hygiene Issues:** `{deliv.get('local_issues', 0)}`\n"
            )

        elif platform_key == "excel":
            if subtype == "balance_sheet":
                gen_prompt = (
                    f"Create a realistic, balanced Balance Sheet dataset for: {user_prompt}\n"
                    "Return ONLY valid JSON inside ```json ... ``` with schema:\n"
                    '{"title": "Sample Balance Sheet", "as_of": "As of December 31, 2026", "filename": "Sample_Balance_Sheet.xlsx", '
                    '"assets": [{"category": "Current Assets", "item": "Cash & Bank", "amount": 250000, "notes": ""}], '
                    '"liabilities": [{"category": "Current Liabilities", "item": "Accounts Payable", "amount": 100000, "notes": ""}], '
                    '"equity": [{"category": "Shareholders Equity", "item": "Share Capital", "amount": 150000, "notes": ""}], '
                    '"summary": "1 concise sentence"}\n'
                    "IMPORTANT: Include 6-10 realistic asset items, 4-6 liability items, and 2-4 equity items. Use plain numbers (no currency symbols) and make sure sum(assets) == sum(liabilities) + sum(equity) EXACTLY."
                )
                raw_gen, used_model = self._gemini_text(gen_prompt, max_tokens=4096, req_id=req_id, cancel_evt=cancel_evt, tag="excel_bs")
                if used_model == "cancelled":
                    return "", "cancelled"
                data = self._parse_json_object(raw_gen) or {}
                assets = list(data.get("assets") or [{"category": "Current Assets", "item": "Cash & Bank", "amount": 300000, "notes": "Operating cash"}, {"category": "Current Assets", "item": "Accounts Receivable", "amount": 150000, "notes": "Trade debtors"}, {"category": "Non-Current Assets", "item": "Equipment", "amount": 550000, "notes": "Net of depreciation"}])
                liabs = list(data.get("liabilities") or [{"category": "Current Liabilities", "item": "Accounts Payable", "amount": 120000, "notes": "Suppliers"}, {"category": "Non-Current Liabilities", "item": "Bank Loan", "amount": 280000, "notes": "Term loan"}])
                eq = list(data.get("equity") or [{"category": "Equity", "item": "Owner's Capital", "amount": 450000, "notes": "Paid-in capital"}, {"category": "Equity", "item": "Retained Earnings", "amount": 150000, "notes": "Accumulated profit"}])
                deliv = build_accounting_xlsx(
                    str(data.get("title") or "Sample Balance Sheet"),
                    mode="balance_sheet",
                    as_of=str(data.get("as_of") or ""),
                    assets=assets,
                    liabilities=liabs,
                    equity=eq,
                    is_sample=True,
                    filename=str(data.get("filename") or "Balance_Sheet.xlsx"),
                    output_dir=out_dir,
                    launch=want_launch,
                )
                deliv["pipeline_tag"] = PIPELINE_TAG if is_local_compose_only() else ""
            else:
                gen_prompt = (
                    f"Generate a realistic, well-structured Excel spreadsheet dataset for: {user_prompt}\n"
                    "Return ONLY valid JSON inside ```json ... ``` with keys:\n"
                    '{"title": "...", "filename": "clean_name.xlsx", "headers": ["Col1", ...], "rows": [[...], ...], "summary_formulas": [{"col": 3, "formula": "SUM"}], "currency_cols": [3], "summary": "1 concise sentence"}\n'
                    "Keep numeric columns as plain numbers (no currency symbols inside numbers) so Excel SUM formulas calculate cleanly. Include 6 to 14 realistic rows."
                )
                raw_gen, used_model = self._gemini_text(gen_prompt, max_tokens=4096, req_id=req_id, cancel_evt=cancel_evt, tag="excel")
                if used_model == "cancelled":
                    return "", "cancelled"
                data = normalize_numeric_sheet(self._parse_json_object(raw_gen) or {}, fallback_title="Spreadsheet")
                deliv = build_xlsx_file(
                    data["title"],
                    data["headers"],
                    data["rows"],
                    summary_formulas=data["summary_formulas"],
                    currency_cols=data["currency_cols"],
                    filename=data["filename"],
                    output_dir=out_dir,
                    launch=want_launch,
                    pipeline_tag=PIPELINE_TAG if is_local_compose_only() else "",
                    summary=data["summary"],
                )

            open_phrase = "khol diya hai" if deliv.get("launched") else "save kar diya hai"
            spoken_kind = "Balance sheet" if subtype == "balance_sheet" else "Excel sheet"
            spoken = f"{spoken_kind} Excel mein Desktop par save karke {open_phrase}, Boss."
            body_md = (
                f"### Deliverable Ready (Microsoft Excel)\n"
                f"- **Stats:** `{deliv.get('stats_label', '')}`\n"
                f"- **Saved Path:** `{deliv['file_path']}`\n"
                + (f"- **Backup:** `{deliv['backup_path']}`\n" if deliv.get("backup_path") else "")
            )

        elif platform_key == "tally":
            gen_prompt = (
                f"Generate a Tally-compatible accounting voucher/ledger import template for: {user_prompt}\n"
                "Return ONLY valid JSON inside ```json ... ``` with keys:\n"
                '{"title": "Tally Entry Template", "filename": "Tally_Entry_Template.xlsx", "headers": ["Date", "Voucher Type", "Ledger Name", "Debit", "Credit", "Narration"], "rows": [["2026-12-26", "Payment", "...", 0, 0, "..."]], "summary": "1 concise sentence"}\n'
                "Ensure Debit and Credit columns contain plain numbers and include 5 to 8 sample template rows balanced properly."
            )
            raw_gen, used_model = self._gemini_text(gen_prompt, max_tokens=3072, req_id=req_id, cancel_evt=cancel_evt, tag="tally")
            if used_model == "cancelled":
                return "", "cancelled"
            data = self._parse_json_object(raw_gen) or {}
            title = str(data.get("title") or "Tally Voucher Template")
            fn = str(data.get("filename") or "Tally_Entry_Template.xlsx")
            headers = list(data.get("headers") or ["Date", "Voucher Type", "Ledger Name", "Debit", "Credit", "Narration"])
            rows = list(data.get("rows") or [["2026-12-26", "Payment", "Office Expenses", 1500, 0, "Sample entry"], ["2026-12-26", "Payment", "Cash", 0, 1500, "Sample entry"]])
            deliv = build_tally_template(title, headers, rows, filename=fn, output_dir=out_dir, launch=want_launch, summary=str(data.get("summary") or ""))
            if deliv.get("launched"):
                tally_status = "Tally open kar diya hai"
            elif deliv.get("tally_installed"):
                tally_status = "Tally ready hai aur template Desktop par save kar diya hai"
            else:
                tally_status = "Tally install nahi mila, isliye template Desktop par save kar diya hai"
            spoken = f"{tally_status}, Boss — '{deliv['filename']}' ready hai."
            body_md = (
                f"### Deliverable Ready (Tally)\n"
                f"- **Stats:** `{deliv.get('stats_label', '')}`\n"
                f"- **Excel Template:** `{deliv['file_path']}`\n"
                + (f"- **CSV Import Copy:** `{deliv['csv_path']}`\n" if deliv.get("csv_path") else "")
                + f"- **Tally Installed:** `{bool(deliv.get('tally_installed'))}` | **Launched:** `{bool(deliv.get('launched'))}`\n"
                + f"- **Safety Note:** Live Tally company ledger writes require explicit confirmation via the Consequences Gate.\n"
            )

        else:
            if is_local_compose_only():
                bundle = self._retrieve_research_bundle(user_prompt, use_grounding=True, req_id=req_id, cancel_evt=cancel_evt)
                if bundle.get("cancelled"):
                    return "", "cancelled"
                fn = f"{re.sub(r'[^a-zA-Z0-9]+', '_', bundle.get('title') or 'NOVA_Note')[:40]}.txt"
                clean_txt = compose_txt_note(bundle)
                deliv = build_code_file(fn, clean_txt, platform_key="notepad", output_dir=out_dir, launch=want_launch, pipeline_tag=PIPELINE_TAG)
                used_model = f"{bundle.get('retrieval_source', 'research')}+local_compose"
            else:
                gen_prompt = (
                    f"Create concise clean text notes for Notepad based on: {user_prompt}\n"
                    "First line: `FILENAME: <clean_name.txt>`\n"
                    "Then write clean plain text."
                )
                raw_gen, used_model = self._gemini_text(gen_prompt, max_tokens=3072, req_id=req_id, cancel_evt=cancel_evt, tag="notepad")
                if used_model == "cancelled":
                    return "", "cancelled"
                m_fn = re.search(r"(?im)^FILENAME:\s*([^\s`]+)", raw_gen)
                fn = m_fn.group(1).strip(" `") if m_fn else "NOVA_Note.txt"
                clean_txt = re.sub(r"(?im)^FILENAME:.*$", "", raw_gen).strip()
                deliv = build_code_file(fn, clean_txt, platform_key="notepad", output_dir=out_dir, launch=want_launch)
            open_phrase = "khol diya hai" if deliv.get("launched") else "save kar diya hai"
            spoken = f"Notepad file '{deliv['filename']}' Desktop par {open_phrase}, Boss."
            body_md = f"### Deliverable Ready (Notepad)\n- **Saved Path:** `{deliv['file_path']}`\n"

        if deliv.get("ok"):
            self._record_tool("platform_executor", "ok", f"{deliv.get('platform_label')}: {deliv.get('filename')}")
            event_bus.emit("deliverable", deliv)
        else:
            self._record_tool("platform_executor", "error", str(deliv.get("error") or deliv.get("message") or ""))

        open_target = deliv.get("project_dir") or deliv.get("file_path") or deliv.get("filename", "file")
        return (
            f"{body_md}\n\n"
            f"SPOKEN: {spoken}\n"
            f"SUGGESTIONS: Open {Path(open_target).name} | Review this file | Show my files"
        ), used_model

    def _is_code_request(self, text: str) -> bool:
        low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
        if not low:
            return False
        if re.search(r"\b(?:explain\s+this\s+page|explain\s+what(?:'s|\s+is)\s+on\s+my\s+screen)\b", low):
            return False
        lang_alt = r"(?:python|java|javascript|js|typescript|ts|c\+\+|cpp|c#|csharp|kotlin|dart|flutter|go|golang|rust|php|ruby|swift|sql|mysql|postgres|sqlite|html|css|react|node(?:\.js)?|bash|shell|powershell|regex)"
        patterns = (
            rf"\b(?:write|generate|create|make|build|give|show|code|convert|translate|port|rewrite|refactor|fix|debug)\b.*(?<!\w){lang_alt}(?!\w)",
            rf"(?<!\w){lang_alt}(?!\w).*\b(?:code|script|program|snippet|function|class|query|page|navbar|form|app|banao|likho|do)\b",
            r"\b(?:write|generate|fix|debug|refactor|optimize|convert|translate)\s+(?:a\s+|an\s+|the\s+|this\s+)?(?:code|script|program|function|class|query|snippet|algorithm)\b",
            r"\b(?:save\s+(?:it\s+)?as)\s+[a-z0-9_.-]+\.(?:py|java|cpp|cc|c|h|cs|kt|js|ts|jsx|tsx|html|css|sql|sh|ps1|json|go|rs|php|rb|dart|swift)\b",
            r"\b(?:fix|debug|refactor|convert)\s+this\s+(?:code|script|function|snippet)\b",
            r"\bcode\s+(?:likho|banao|do|dedo|chahiye)\b",
        )
        return any(re.search(p, low) for p in patterns)

    def _extract_code_save_target(self, text: str) -> Tuple[Optional[str], str]:
        raw = (text or "").strip()
        loc = "desktop" if re.search(r"\bon\s+(?:the\s+|my\s+)?desktop\b", raw, flags=re.IGNORECASE) else "generated_code"
        ext_alt = r"(?:html|java|json|dart|swift|cpp|hpp|mjs|jsx|tsx|htm|css|sql|ps1|bat|py|cc|cs|kt|js|ts|sh|go|rs|php|rb|c|h)"
        m = re.search(rf"\b(?:save(?:\s+it|\s+this|\s+code)?\s+as|name\s+(?:it|the\s+file)|file(?:\s+name)?\s*:?)\s+[\"']?(?P<fn>[A-Za-z0-9_.-]+\.{ext_alt})\b[\"']?", raw, flags=re.IGNORECASE)
        if not m:
            m = re.search(rf"\b(?:create|make|write)\s+(?:an?\s+)?[\"']?(?P<fn>[A-Za-z0-9_.-]+\.{ext_alt})\b[\"']?(?:\s|$|[,.:;!?])", raw, flags=re.IGNORECASE)
        if not m:
            return None, loc
        fn = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(m.group("fn")).name).strip("._-")
        if not fn or fn in PROTECTED_FILES:
            return None, loc
        return fn, loc

    def _save_generated_code_file(self, filename: str, code: str, location: str = "generated_code") -> Dict[str, Any]:
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename or "snippet.txt").name).strip("._-") or "snippet.txt"
        if safe_name in PROTECTED_FILES:
            return {"ok": False, "error": f"'{safe_name}' is a protected filename."}
        if location == "desktop":
            desk = Path(os.environ.get("USERPROFILE", "")) / "Desktop"
            base_dir = desk.resolve() if desk.exists() else GENERATED_CODE_DIR
        else:
            base_dir = GENERATED_CODE_DIR
        base_dir.mkdir(parents=True, exist_ok=True)
        target = (base_dir / safe_name).resolve()
        if not target.is_relative_to(base_dir):
            return {"ok": False, "error": "Invalid output filename."}
        try:
            target.write_text(code, encoding="utf-8")
            display = str(target.relative_to(BASE_DIR)) if target.is_relative_to(BASE_DIR) else str(target)
            event_bus.emit_code(
                title=target.name,
                language=_detect_language(target),
                code=code,
                file_path=display,
                saved=True,
            )
            event_bus.log("INFO", "agent_router", f"Saved generated code file: {target} ({len(code.encode('utf-8'))} bytes)")
            return {"ok": True, "path": str(target), "display_path": display, "filename": target.name, "bytes": len(code.encode("utf-8"))}
        except Exception as exc:
            event_bus.log("ERROR", "agent_router", f"Failed saving generated code '{safe_name}'", exc)
            return {"ok": False, "error": str(exc)}

    def _call_gemini_code(
        self,
        prompt: str,
        *,
        req_id: Optional[int] = None,
        cancel_evt: Optional[threading.Event] = None,
    ) -> Tuple[str, str]:
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")
        lang_profile = LANGUAGE_PROFILES.get(self.active_language, LANGUAGE_PROFILES["english"])
        save_name, save_loc = self._extract_code_save_target(prompt)
        sys_inst = (
            f"{CODE_SYSTEM_INSTRUCTION}\n\n"
            f"CURRENT CONTEXT:\n"
            f"- ACTIVE RESPONSE LANGUAGE: {lang_profile['label']} ({lang_profile['code']})\n"
            f"- Default Generated Code Directory: {GENERATED_CODE_DIR}\n"
            + (f"- Target save filename requested by Boss: {save_name} (return the COMPLETE file contents inside one fenced code block)\n" if save_name else "")
        )
        errors: List[str] = []
        raw_text = ""
        used_model = ""
        for model_name in MODEL_CHAIN:
            if self._is_request_stale(req_id, cancel_evt):
                return "", "cancelled"
            if self._model_cooldowns.get(model_name, 0.0) > time.time():
                continue
            try:
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=sys_inst,
                        temperature=0.25,
                        max_output_tokens=8192,
                    ),
                )
                if self._is_request_stale(req_id, cancel_evt):
                    return "", "cancelled"
                txt = (resp.text or "").strip()
                if txt:
                    raw_text = txt
                    used_model = f"{model_name}+code"
                    break
            except Exception as exc:
                err_str = f"{type(exc).__name__}: {exc}"
                errors.append(f"{model_name} -> {err_str}")
                event_bus.log("WARNING", "agent_router", f"Code generation via {model_name} failed", exc)
                if any(tok in err_str for tok in ("503", "504", "429", "UNAVAILABLE", "DEADLINE", "RESOURCE_EXHAUSTED", "ReadTimeout", "Timeout")):
                    self._model_cooldowns[model_name] = time.time() + 60.0
                continue
        if not raw_text:
            raise RuntimeError("All Gemini models failed for code generation: " + " | ".join(errors))

        blocks = extract_code_blocks(raw_text)
        self._record_tool("code_generation", "ok", f"{len(blocks)} block(s) via {used_model}")
        if save_name and blocks:
            target_ext = Path(save_name).suffix.lower()
            target_lang = EXT_TO_LANG.get(target_ext, "")
            chosen = next((b for b in blocks if b["language"].lower() == target_lang), None)
            if chosen is None:
                chosen = max(blocks, key=lambda b: len(b["code"]))
            saved_res = self._save_generated_code_file(save_name, chosen["code"], location=save_loc)
            if saved_res.get("ok"):
                self._record_tool("save_generated_code", "ok", f"Saved {saved_res['path']}")
                note = f"\n\nSaved to `{saved_res['path']}` ({saved_res['bytes']} bytes)."
                m_spk = re.search(r"(?im)^SPOKEN:", raw_text)
                if m_spk:
                    raw_text = f"{raw_text[:m_spk.start()].rstrip()}{note}\n\n{raw_text[m_spk.start():]}"
                else:
                    raw_text = f"{raw_text.rstrip()}{note}\n\nSPOKEN: Saved {save_name} successfully, Boss. Code HUD mein bhi ready hai.\nSUGGESTIONS: Open {save_name} | Explain this code | Modify this code"
            else:
                self._record_tool("save_generated_code", "error", str(saved_res.get("error", "")))
        return raw_text, used_model

    def _is_screen_explain_request(self, text: str) -> bool:
        low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
        if not low:
            return False
        patterns = (
            r"\bexplain\s+(?:what(?:'s|\s+is)\s+on\s+(?:my\s+|the\s+)?screen|this\s+page|the\s+page|this\s+screen|this\s+image|this\s+slide|this\s+pdf)\b",
            r"\bwhat(?:'s|\s+is)\s+on\s+(?:my\s+|the\s+)?screen\b",
            r"\b(?:look\s+at|check|see|scan|inspect|view|read|watch)\s+(?:my\s+|the\s+)?(?:screen|display|monitor|open\s+window|active\s+window)\b",
            r"\bread\s+(?:this\s+page|this\s+screen|what(?:'s|\s+is)\s+on\s+(?:my\s+)?screen)\b",
            r"\b(?:mere|meri|is|ye|yeh)\s+(?:screen|page|slide|image|window)\s+(?:pe|par|per|ko|mein|me)\s+(?:kya\s+(?:likha\s+hai|hai|dikha|dikhta)|dekho|samjhao|explain\s+karo|check\s+karo)\b",
            r"\b(?:screen|page)\s+(?:dekho|samjhao|explain\s+karo|read\s+karo|padh\s+kar\s+batao|check\s+karo)\b",
        )
        return any(re.search(p, low) for p in patterns)

    def _is_explicit_confirm_phrase(self, text: str) -> bool:
        low = re.sub(r"[^\w\s]", " ", (text or "").lower())
        low = re.sub(r"\s+", " ", low).strip()
        return low in {
            "haan karo", "han karo", "haan kar do", "han kar do",
            "confirm karo", "confirm", "yes confirm", "proceed anyway",
            "proceed", "yes proceed", "go ahead anyway", "confirmed",
            "send it", "yes send", "send now", "send email", "send the reply", "bhej do", "haan bhej do",
        }

    def _is_mail_intent(self, text: str) -> bool:
        raw = (text or "").strip()
        low = re.sub(r"\s+", " ", raw.lower()).strip(" .!?")
        if not low:
            return False
        if any(k in low for k in ("volume", "mute", "close", "stop", "remember", "write", "create", "build")):
            return False
        if re.match(r"^(?:please\s+)?reply\s+(?:to\s+)?", raw, flags=re.IGNORECASE) and not any(k in low for k in ("repeat", "last reply")):
            return True
        is_outlook = bool(re.search(r"\b(?:outlook|hotmail|office\s*365\s*mail)\b", low)) and any(
            k in low for k in ("open", "check", "read", "show", "important", "unread", "mail", "mails", "email", "emails", "inbox")
        )
        is_gmail = bool(re.search(r"\b(?:gmail|my\s+mails?|my\s+emails?|check\s+mails?|check\s+emails?|unread\s+mails?|unread\s+emails?|important\s+mails?|important\s+emails?|inbox|mails?\s+check)\b", low))
        return is_outlook or is_gmail

    def _parse_cross_device_request(self, text: str) -> Optional[Dict[str, str]]:
        raw = (text or "").strip()
        raw_clean = re.sub(r"\s+", " ", raw).strip(" .!?")
        low = raw_clean.lower()
        if not low:
            return None

        target = ""
        m_tgt = re.search(
            r"\s+(?:on|in)\s+(?:the\s+|my\s+)?(?P<tgt>both(?:\s+devices)?|laptop\s+and\s+(?:samsung\s+)?tv|(?:samsung\s+)?tv\s+and\s+laptop|laptop|pc|computer|(?:samsung\s+)?tv)\s*$",
            raw_clean,
            flags=re.IGNORECASE,
        )
        raw_core = raw_clean
        core = low
        if m_tgt:
            raw_tgt = m_tgt.group("tgt").strip().lower()
            if "both" in raw_tgt or ("laptop" in raw_tgt and "tv" in raw_tgt):
                target = "both"
            elif "tv" in raw_tgt:
                target = "tv"
            else:
                target = "laptop"
            raw_core = raw_clean[: m_tgt.start()].strip()
            core = raw_core.lower()
        else:
            return None

        ott_alt = r"netflix|prime\s+video|amazon\s+prime(?:\s+video)?|prime|youtube|yt|jiohotstar|hotstar|jiocinema|zee5|sonyliv|spotify|apple\s+tv|mx\s+player|plex"
        m_search = re.match(rf"^(?:please\s+)?(?:search|play|watch|find)\s+(?P<q>.+?)\s+(?:on|in)\s+(?P<app>{ott_alt})$", raw_core, flags=re.IGNORECASE)
        if m_search:
            return {
                "action": "search",
                "app": m_search.group("app").strip().lower(),
                "query": m_search.group("q").strip(" .!?\"'"),
                "target": target,
            }

        m_open = re.match(rf"^(?:please\s+)?(?:(?:open|launch|start|play|switch\s+to)\s+)?(?P<app>{ott_alt})$", core)
        if m_open:
            return {
                "action": "open",
                "app": m_open.group("app").strip(),
                "query": "",
                "target": target,
            }
        return None

    def _execute_cross_device(self, req: Dict[str, str], *, dry_run: bool = False) -> Dict[str, Any]:
        app_n = req["app"]
        qry = req["query"]
        tgt = req["target"]
        results: List[Dict[str, Any]] = []

        if tgt in ("laptop", "both"):
            if dry_run:
                results.append({
                    "ok": True,
                    "device": "laptop",
                    "app": app_n.title(),
                    "query": qry,
                    "method": "browser_search_url" if qry else "native_or_browser",
                    "fallback_reason": "",
                    "message": f"[dry_run] Laptop {req['action']} {app_n}" + (f" '{qry}'" if qry else ""),
                })
            else:
                results.append(media_controller.open_laptop_app_or_ott(app_n, qry))

        if tgt in ("tv", "both"):
            if dry_run:
                results.append({
                    "ok": True,
                    "device": "tv",
                    "app": app_n.title(),
                    "query": qry,
                    "method": "tv_search" if qry else "tv_app",
                    "fallback_reason": "TV firmware may require remote selection after search." if qry else "",
                    "message": f"[dry_run] TV {req['action']} {app_n}" + (f" '{qry}'" if qry else ""),
                })
            else:
                tr = home_controller.tv_search_and_open(qry, app_name=app_n) if qry else home_controller.tv_open_app(app_n)
                tr.setdefault("device", "tv")
                tr.setdefault("app", tr.get("app_name") or app_n.title())
                tr.setdefault("method", tr.get("method") or ("tv_search" if qry else "tv_app"))
                tr.setdefault("fallback_reason", tr.get("fallback_reason") or "")
                results.append(tr)

        event_bus.emit("device_status", {"app": app_n, "query": qry, "target": tgt, "results": results})
        ok_all = all(r.get("ok") for r in results)
        ok_any = any(r.get("ok") for r in results)
        lines = [f"### Cross-Device Result ({tgt.upper()})"]
        for r in results:
            dev = str(r.get("device") or "").upper()
            st = "OK" if r.get("ok") else "FAILED"
            note = f" *(Note: {r['fallback_reason']})*" if r.get("fallback_reason") else ""
            lines.append(f"- **{dev} [{st}]:** {r.get('message', '')}{note}")
        if tgt == "both":
            spoken = f"{'Opened' if ok_all else 'Attempted'} {app_n.title()} on both laptop and TV, Boss."
        elif tgt == "tv":
            tv_r = results[0]
            spoken = str(tv_r.get("message") or f"Opened {app_n.title()} on TV, Boss.")
        else:
            lap_r = results[0]
            spoken = str(lap_r.get("message") or f"Opened {app_n.title()} on laptop, Boss.")
        return {
            "ok": ok_any,
            "target": tgt,
            "app": app_n,
            "query": qry,
            "results": results,
            "markdown": "\n".join(lines),
            "message": spoken,
        }

    def _try_mail_command(self, text: str, *, source: str = "chat", speak_reply: bool = True, dry_run: bool = False) -> Optional[Dict[str, Any]]:
        raw = (text or "").strip()
        low = re.sub(r"\s+", " ", raw.lower()).strip(" .!?")
        if not low:
            return None

        m_reply = re.match(
            r"^(?:please\s+)?reply\s+(?:to\s+)?(?P<target>.+?)(?:\s+(?:saying|with|that|msg|message)\s+(?P<body>.+))?$",
            raw,
            flags=re.IGNORECASE,
        )
        if m_reply and not any(k in low for k in ("repeat", "last reply")):
            target = m_reply.group("target").strip(" .,!?\"'")
            body_inst = (m_reply.group("body") or "").strip()
            if "@" in target or "mail" in low or "email" in low or mail_assistant.find_message(target) is not None or len(target.split()) <= 5:
                prov = "outlook" if "outlook" in low else ("gmail" if "gmail" in low else None)
                d_res = mail_assistant.draft_reply(target, body_inst, provider=prov)
                if not d_res.get("ok"):
                    msg_err = str(d_res.get("message") or "Could not locate matching email.")
                    msg_obj = event_bus.emit_message("assistant", msg_err, spoken_text=msg_err, tools=[{"name": "mail_assistant", "status": "warning", "summary": "No matching email"}], model="mail_assistant", source=source)
                    if speak_reply and self.speak_fn and not dry_run:
                        self.speak_fn(msg_err, interrupt=True)
                    return {"ok": False, "exit": False, "reply": msg_err, "full_markdown": msg_err, "spoken_summary": msg_err, "model": "mail_assistant", "message": msg_obj}
                draft = d_res["draft"]
                pf = auto_fixer.queue_email_reply(draft)
                cons = pf.to_dict()["consequences"]
                reply_md = (
                    f"### Email Reply Draft (`{draft.get('pipeline_tag', '')}`)\n"
                    f"- **Provider:** `{str(draft['provider']).upper()}`\n"
                    f"- **To:** `{draft['to_email']}`\n"
                    f"- **Subject:** {draft['subject']}\n"
                    f"- **Body Preview:**\n> {draft['body']}\n\n"
                    f"### Consequences & Risk Check\n"
                    f"- **Risk Level:** `{cons['risk_level']}` (explicit confirmation required)\n"
                    f"- **Reversible:** No (Sent emails cannot be undone)\n\n"
                    f"Say **\"send it\"**, **\"haan karo\"**, or **\"confirm karo\"** to send — or **\"cancel\"** / **\"ruk jao\"** to abort."
                )
                spoken = f"Draft ready for {draft['to_display']} via {draft['provider'].capitalize()}, Boss. Risk level HIGH because sent emails cannot be undone. Say send it to confirm, ya cancel bol do."
                tool = {"name": "mail_reply_draft", "status": "ok", "summary": f"HIGH risk confirmation queued for {draft['to_email']}"}
                event_bus.emit_tool(tool["name"], tool["status"], tool["summary"])
                msg_obj = event_bus.emit_message("assistant", reply_md, spoken_text=spoken, tools=[tool], suggestions=["Send it", "Cancel"], model="mail_assistant", source=source)
                if speak_reply and self.speak_fn and not dry_run:
                    self.speak_fn(spoken, interrupt=True)
                return {"ok": True, "exit": False, "reply": reply_md, "full_markdown": reply_md, "spoken_summary": spoken, "draft": draft, "pending_fix": pf.to_dict(), "tools": [tool], "model": "mail_assistant", "message": msg_obj}

        is_outlook = bool(re.search(r"\b(?:outlook|hotmail|office\s*365\s*mail)\b", low)) and any(
            k in low for k in ("open", "check", "read", "show", "important", "unread", "mail", "mails", "email", "emails", "inbox")
        )
        is_gmail = bool(re.search(r"\b(?:gmail|my\s+mails?|my\s+emails?|check\s+mails?|check\s+emails?|unread\s+mails?|unread\s+emails?|important\s+mails?|important\s+emails?|inbox|mails?\s+check)\b", low))
        if not is_outlook and not is_gmail:
            return None

        if any(k in low for k in ("volume", "mute", "close", "stop", "remember", "write", "create", "build")):
            return None

        if is_outlook:
            res = mail_assistant.check_outlook(open_browser=not dry_run, ocr_fallback=not dry_run)
            prov_label = "Outlook"
        else:
            res = mail_assistant.check_gmail(open_browser=not dry_run, ocr_fallback=not dry_run)
            prov_label = "Gmail"

        reply_md = str(res.get("markdown") or res.get("message") or "")
        spoken = str(res.get("spoken_summary") or f"Opened {prov_label}, Boss.")
        tool = {"name": f"mail_{prov_label.lower()}", "status": "ok" if res.get("ok") else "warning", "summary": f"{len(res.get('messages') or [])} message(s), setup_required={bool(res.get('setup_required'))}"}
        event_bus.emit_tool(tool["name"], tool["status"], tool["summary"])
        msg_obj = event_bus.emit_message("assistant", reply_md, spoken_text=spoken, tools=[tool], suggestions=[f"Open {prov_label}", "Cancel"], model="mail_assistant", source=source)
        if speak_reply and self.speak_fn and not dry_run:
            self.speak_fn(spoken, interrupt=True)
        return {"ok": bool(res.get("ok")), "exit": False, "reply": reply_md, "full_markdown": reply_md, "spoken_summary": spoken, "mail_result": res, "tools": [tool], "model": "mail_assistant", "message": msg_obj}

    def _is_do_it_followup(self, text: str) -> bool:
        low = re.sub(r"[^\w\s]", " ", (text or "").lower())
        low = re.sub(r"\s+", " ", low).strip()
        if not low:
            return False
        exact = {
            "karo tum", "tum karo", "kar do", "tum kar do", "kardo", "krdo",
            "you do it", "do it", "do it for me", "do it yourself", "fix it", "fix that",
            "solve it", "solve that", "apply the fix", "fix karo", "theek karo", "thik karo",
            "go ahead", "yes do it", "haan karo", "haan kar do", "han karo", "han kar do",
            "confirm karo", "confirm", "yes confirm", "proceed anyway", "proceed", "yes proceed",
            "go ahead anyway", "confirmed",
            "restart it", "kill it", "close it", "reopen it", "tum kardo",
            "aap karo", "aap kar do",
        }
        return low in exact

    def _extract_actionable_os_suggestion(self, reply_text: str) -> Optional[Dict[str, Any]]:
        low = (reply_text or "").lower()
        if not low:
            return None
        known_apps = (
            ("google chrome", "chrome"),
            ("chrome.exe", "chrome"),
            ("chrome", "chrome"),
            ("msedge.exe", "edge"),
            ("microsoft edge", "edge"),
            ("edge", "edge"),
            ("brave.exe", "brave"),
            ("brave", "brave"),
            ("firefox.exe", "firefox"),
            ("firefox", "firefox"),
            ("spotify.exe", "spotify"),
            ("spotify", "spotify"),
            ("discord.exe", "discord"),
            ("discord", "discord"),
            ("whatsapp", "whatsapp"),
            ("code.exe", "vscode"),
            ("vs code", "vscode"),
            ("vscode", "vscode"),
            ("explorer.exe", "explorer"),
            ("obs64.exe", "obs"),
            ("prime video", "prime video"),
            ("steam.exe", "steam"),
            ("steam", "steam"),
            ("notepad.exe", "notepad"),
        )
        target_app = ""
        for pat, canon in known_apps:
            if pat in low:
                target_app = canon
                break
        if not target_app:
            return None
        if any(k in low for k in ("restart", "reopen", "band karke", "close and reopen", "kill and restart", "reload")):
            return {"action": "restart_app", "app": target_app, "description": f"Restart {target_app}"}
        if any(k in low for k in ("taskkill", "end task", "force close", "kill ", "close ", "task manager", "band karo", "stuck", "hang", "freeze")):
            return {"action": "restart_app" if "reopen" in low or "restart" in low else "close_app", "app": target_app, "description": f"Close {target_app}"}
        if any(k in low for k in ("open ", "launch ", "chalu karo", "kholo")):
            return {"action": "open_app", "app": target_app, "description": f"Open {target_app}"}
        return None

    def _execute_pending_action(self, *, source: str = "chat", speak_reply: bool = True, explicit_confirmed: bool = False) -> Dict[str, Any]:
        if auto_fixer.get_pending() is not None:
            af_res = auto_fixer.execute_pending_fix(
                exports_dir=BASE_DIR / "exports",
                explicit_confirmed=explicit_confirmed,
                confirmed_destructive=explicit_confirmed,
            )
            if not af_res.get("no_pending"):
                status = "warn" if af_res.get("awaiting_confirmation") else ("ok" if af_res.get("ok") else "warn")
                s_tag = "awaiting_confirm" if af_res.get("awaiting_confirmation") else str(af_res.get("verification") or af_res.get("message") or "")
                tool = {"name": "auto_fixer", "status": status, "summary": s_tag[:160]}
                event_bus.emit_tool(tool["name"], status, tool["summary"])
                reply_md = str(af_res.get("summary_markdown") or af_res.get("message") or "Done, Boss.")
                spoken = str(af_res.get("spoken_summary") or af_res.get("message") or "Done, Boss.")
                with self._req_lock:
                    self.last_reply_text = spoken
                    self.last_reply_markdown = reply_md
                    if af_res.get("ok") and not af_res.get("awaiting_confirmation"):
                        self._last_pending_action = None
                sugs = (
                    ["Confirm karo", "Cancel"]
                    if af_res.get("awaiting_confirmation")
                    else ["Look at my screen", "Check system stats"]
                )
                msg = event_bus.emit_message(
                    "assistant",
                    reply_md,
                    spoken_text=spoken,
                    tools=[tool],
                    suggestions=sugs,
                    model="auto_fixer",
                    source=source,
                )
                if speak_reply and self.speak_fn:
                    self.speak_fn(spoken, interrupt=True)
                return {
                    "ok": bool(af_res.get("ok")),
                    "awaiting_confirmation": bool(af_res.get("awaiting_confirmation")),
                    "risk_level": af_res.get("risk_level", ""),
                    "consequences": af_res.get("consequences"),
                    "exit": False,
                    "reply": reply_md,
                    "full_markdown": reply_md,
                    "spoken_summary": spoken,
                    "result": af_res,
                    "tools": [tool],
                    "message": msg,
                }

        with self._req_lock:
            pending = dict(self._last_pending_action) if self._last_pending_action else None
        if not pending:
            reply = "Nothing queued to run right now, Boss. Tell me which app or fix you want me to handle."
            tool = {"name": "execute_followup", "status": "warn", "summary": "No pending OS action"}
            event_bus.emit_tool(tool["name"], tool["status"], tool["summary"])
            msg = event_bus.emit_message("assistant", reply, spoken_text=reply, tools=[tool], model="action_router", source=source)
            if speak_reply and self.speak_fn:
                self.speak_fn(reply, interrupt=True)
            return {"ok": False, "exit": False, "reply": reply, "full_markdown": reply, "spoken_summary": reply, "tools": [tool], "message": msg}

        act = pending["action"]
        app = pending["app"]
        if act == "restart_app":
            res = pc_controller.restart_app(app)
            tool_name = "pc_restart_app"
        elif act == "close_app":
            res = pc_controller.close_app(app)
            tool_name = "pc_close_app"
        elif act == "open_app":
            res = pc_controller.open_app(app)
            tool_name = "pc_open_app"
        else:
            res = {"ok": False, "message": f"Unsupported pending action: {act}"}
            tool_name = "execute_followup"

        status = "ok" if res.get("ok") else "error"
        reply = str(res.get("message") or res.get("error") or "Done, Boss.")
        tool = {"name": tool_name, "status": status, "summary": reply[:160]}
        event_bus.emit_tool(tool_name, status, reply[:160])
        event_bus.log("INFO" if res.get("ok") else "WARNING", "agent_router", f"Executed follow-up '{act}' on '{app}': {reply}")
        with self._req_lock:
            self.last_reply_text = reply
            self.last_reply_markdown = reply
            if res.get("ok"):
                self._last_pending_action = None
        msg = event_bus.emit_message(
            "assistant",
            reply,
            spoken_text=reply,
            tools=[tool],
            suggestions=["Look at my screen", "Check system stats"],
            model="pc_controller",
            source=source,
        )
        if speak_reply and self.speak_fn:
            self.speak_fn(reply, interrupt=True)
        return {"ok": bool(res.get("ok")), "exit": False, "reply": reply, "full_markdown": reply, "spoken_summary": reply, "result": res, "tools": [tool], "message": msg}

    def _explain_screen(
        self,
        user_prompt: str,
        *,
        req_id: Optional[int] = None,
        cancel_evt: Optional[threading.Event] = None,
    ) -> Tuple[str, str]:
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")
        is_mini = bool(self._is_mini_mode_fn()) if self._is_mini_mode_fn else False
        cap = capture_screen_png(is_mini_mode=is_mini)
        if not cap.get("ok"):
            raise RuntimeError(str(cap.get("message") or cap.get("error") or "Screen capture failed."))
        if self._is_request_stale(req_id, cancel_evt):
            return "", "cancelled"
        png_bytes = cap["png_bytes"]
        win_title = str(cap.get("window_title") or "active window")
        lang_profile = LANGUAGE_PROFILES.get(self.active_language, LANGUAGE_PROFILES["english"])
        sys_inst = (
            f"{SYSTEM_INSTRUCTION}\n\n"
            f"CURRENT CONTEXT:\n"
            f"- ACTIVE RESPONSE LANGUAGE: {lang_profile['label']} ({lang_profile['code']})\n"
            f"- Captured Window: {win_title}\n"
            f"- Clearly explain what is visible in the screenshot (PDF text, diagrams, Word doc, photo, or code). "
            f"Lead with the core takeaway, break down key points/formulas/headings clearly, and keep the SPOKEN tail concise."
        )
        prompt_text = f"The user asked: {user_prompt}\nExplain the content currently visible on their screen clearly."
        part = types.Part.from_bytes(data=png_bytes, mime_type="image/png")
        self._record_tool("explain_screen", "ok", f"Captured {cap.get('width')}x{cap.get('height')} ({cap.get('mode')})")

        errors: List[str] = []
        for model_name in MODEL_CHAIN:
            if self._is_request_stale(req_id, cancel_evt):
                return "", "cancelled"
            if self._model_cooldowns.get(model_name, 0.0) > time.time():
                continue
            try:
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=[part, prompt_text],
                    config=types.GenerateContentConfig(
                        system_instruction=sys_inst,
                        temperature=0.3,
                    ),
                )
                if self._is_request_stale(req_id, cancel_evt):
                    return "", "cancelled"
                txt = (resp.text or "").strip()
                if txt:
                    return txt, f"{model_name}+vision"
            except Exception as exc:
                err_str = f"{type(exc).__name__}: {exc}"
                errors.append(f"{model_name} -> {err_str}")
                event_bus.log("WARNING", "agent_router", f"explain_screen via {model_name} failed", exc)
                if any(tok in err_str for tok in ("503", "504", "429", "UNAVAILABLE", "DEADLINE", "RESOURCE_EXHAUSTED", "ReadTimeout", "Timeout")):
                    self._model_cooldowns[model_name] = time.time() + 60.0
                continue
        raise RuntimeError("All Gemini models failed for screen explanation: " + " | ".join(errors))

    def _begin_request(self) -> Tuple[int, threading.Event]:
        with self._req_lock:
            self._request_id += 1
            req_id = self._request_id
            cancel_evt = threading.Event()
            self._cancel_event = cancel_evt
            self._active_llm_count += 1
            return req_id, cancel_evt

    def _finish_request(self, req_id: int) -> None:
        with self._req_lock:
            if self._active_llm_count > 0:
                self._active_llm_count -= 1

    def _is_request_stale(self, req_id: Optional[int], cancel_evt: Optional[threading.Event]) -> bool:
        if cancel_evt is not None and cancel_evt.is_set():
            return True
        if req_id is None:
            return False
        with self._req_lock:
            return req_id != self._request_id

    def cancel_active_request(self, *, source: str = "chat", speak_reply: bool = False) -> Dict[str, Any]:
        pf_pending = auto_fixer.get_pending()
        if pf_pending is not None and pf_pending.awaiting_confirmation:
            auto_fixer.clear_pending()
            event_bus.log("INFO", "auto_fixer", f"Aborted pending high-risk fix {pf_pending.fix_id} by user cancel.")
        with self._req_lock:
            self._request_id += 1
            self._cancel_event.set()
            was_active = self._active_llm_count > 0
            new_req_id = self._request_id
        if self.audio_engine is not None:
            try:
                self.audio_engine.cancel_active(silent=True)
            except Exception:
                try:
                    self.audio_engine.stop(silent=True)
                except Exception:
                    pass
        event_bus.emit_audio_level("tts", 0.0)
        state_lbl = "Listening..." if source.startswith("voice") else "Standing by"
        state_key = "listening" if source.startswith("voice") else "idle"
        event_bus.set_state(state_key, state_lbl)
        reply = "Cancelled, Boss." if was_active else "Okay, Boss — cancelled."
        action_entry = {"name": "cancel_request", "status": "ok", "summary": f"Cancelled active request (req_id->{new_req_id})"}
        event_bus.emit_tool("cancel_request", "ok", action_entry["summary"])
        event_bus.log("INFO", "agent_router", f"Instant cancel triggered (was_active={was_active}, req_id={new_req_id}).")
        msg = event_bus.emit_message(
            "assistant",
            reply,
            spoken_text=reply,
            tools=[action_entry],
            suggestions=["Hey Nova", "Repeat that"],
            model="cancel_router",
            source=source,
        )
        return {
            "ok": True,
            "cancelled": True,
            "was_active": was_active,
            "exit": False,
            "request_id": new_req_id,
            "spoken_summary": reply,
            "full_markdown": reply,
            "reply": reply,
            "model": "cancel_router",
            "tools": [action_entry],
            "actions": [action_entry],
            "suggestions": ["Hey Nova", "Repeat that"],
            "message": msg,
        }

    def _handle_repeat_last(self, *, source: str = "chat", speak_reply: bool = True) -> Dict[str, Any]:
        with self._req_lock:
            repeat_txt = (self.last_reply_text or "").strip()
        if not repeat_txt and self.audio_engine is not None:
            repeat_txt = (getattr(self.audio_engine, "last_spoken_text", "") or "").strip()
        if not repeat_txt:
            reply = "Nothing to repeat yet, Boss."
            action_entry = {"name": "repeat_last", "status": "warn", "summary": "No previous reply stored"}
            event_bus.emit_tool("repeat_last", "warn", action_entry["summary"])
            msg = event_bus.emit_message(
                "assistant",
                reply,
                spoken_text=reply,
                tools=[action_entry],
                suggestions=["Give me my flash briefing", "Check system stats"],
                model="repeat_router",
                source=source,
            )
            if speak_reply and self.speak_fn:
                try:
                    self.speak_fn(reply, save=False, interrupt=True)
                except TypeError:
                    self.speak_fn(reply, interrupt=True)
            else:
                event_bus.set_state("idle", "Standing by")
            return {
                "ok": False,
                "exit": False,
                "spoken_summary": reply,
                "full_markdown": reply,
                "reply": reply,
                "model": "repeat_router",
                "tools": [action_entry],
                "actions": [action_entry],
                "suggestions": ["Give me my flash briefing", "Check system stats"],
                "message": msg,
            }

        action_entry = {"name": "repeat_last", "status": "ok", "summary": repeat_txt[:140]}
        event_bus.emit_tool("repeat_last", "ok", action_entry["summary"])
        msg = event_bus.emit_message(
            "assistant",
            repeat_txt,
            spoken_text=repeat_txt,
            tools=[action_entry],
            suggestions=["Cancel", "Give me my flash briefing"],
            model="repeat_router",
            source=source,
        )
        if speak_reply:
            if self.audio_engine is not None:
                self.audio_engine.speak(repeat_txt, save=False, interrupt=True)
            elif self.speak_fn:
                try:
                    self.speak_fn(repeat_txt, save=False, interrupt=True)
                except TypeError:
                    self.speak_fn(repeat_txt, interrupt=True)
        else:
            event_bus.set_state("idle", "Standing by")
        return {
            "ok": True,
            "exit": False,
            "repeated": True,
            "spoken_summary": repeat_txt,
            "full_markdown": repeat_txt,
            "reply": repeat_txt,
            "model": "repeat_router",
            "tools": [action_entry],
            "actions": [action_entry],
            "suggestions": ["Cancel", "Give me my flash briefing"],
            "message": msg,
        }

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

        def remember_fact(fact: str, tier: str = "ttl", ttl_days: float = DEFAULT_MEMORY_TTL_DAYS) -> str:
            mem_tier = "forever" if str(tier or "ttl").lower().strip() in ("forever", "permanent", "perm", "always") else "ttl"
            router._record_tool("remember_fact", "running", f"[{mem_tier}] {fact}")
            if mem_tier == "forever":
                save_fact(fact)
            res = nova_store.save_memory(fact, tier=mem_tier, ttl_days=ttl_days, source="explicit")
            router._chat = None
            router._record_tool("remember_fact", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return str(res.get("message") or f"Saved memory ({mem_tier}): {fact}")

        def recall_memories(search_query: str = "", limit: int = 8, tier: str = "") -> str:
            router._record_tool("recall_memories", "running", search_query or tier or "recent")
            store_rows = nova_store.search_memories(search_query, limit=limit, tier=tier or None)
            if store_rows:
                out = "\n".join(
                    f"- [{'FOREVER' if r.get('tier') == 'forever' else nova_store._format_expiry_label(r.get('expires_at'))}] {r['value']}"
                    for r in store_rows
                )
                router._record_tool("recall_memories", "ok", f"Returned {len(store_rows)} memories")
                return out
            if not tier:
                rows = search_memories_db(search_query, limit=limit)
                if rows:
                    out = "\n".join(f"- [{r['timestamp']}] {r['fact']}" for r in rows)
                    router._record_tool("recall_memories", "ok", f"Returned {len(rows)} facts")
                    return out
            router._record_tool("recall_memories", "ok", "No matches")
            return "No matching memories found."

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

        def pc_restart_app(app_name: str) -> str:
            res = pc_controller.restart_app(app_name)
            router._record_tool("pc_restart_app", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def inspect_screen(question: str = "Explain what is visible on screen and list any errors.") -> str:
            try:
                raw_txt, used_m = router._analyze_watched_screen(question)
                router._record_tool("inspect_screen", "ok", f"Captured & analyzed via {used_m}")
                return raw_txt
            except Exception as exc:
                event_bus.log("ERROR", "agent_router", f"inspect_screen tool failed: {exc}", exc)
                return json.dumps({"ok": False, "error": str(exc)})

        def pc_find_and_open_file(query: str, file_type: str = "") -> str:
            res = pc_controller.find_and_open_file(query=query, file_type=file_type.strip() or None)
            router._record_tool("pc_find_and_open_file", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_find_and_open_folder(query: str) -> str:
            res = pc_controller.open_standard_folder(query)
            router._record_tool("pc_find_and_open_folder", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def pc_launch_game(game_name: str) -> str:
            res = pc_controller.launch_game(game_name)
            router._record_tool("pc_launch_game", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def doc_jump_to_page(page_num: int) -> str:
            res = jump_to_page(int(page_num))
            router._record_tool("doc_jump_to_page", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def doc_find_topic(query: str) -> str:
            candidates = (nova_store.list_uploads() or {}).get("uploads") or []
            res = find_in_document(query, candidate_files=candidates)
            router._record_tool("doc_find_topic", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def pc_create_document(title: str, content: str = "", doc_type: str = "docx", location: str = "desktop", open_after: bool = True) -> str:
            body = content.strip() or router.last_reply_markdown or router.last_reply_text
            res = pc_controller.create_document(title, body, doc_type=doc_type, location=location, open_after=open_after)
            router._record_tool("pc_create_document", "ok" if res.get("ok") else "warn", res.get("message") or res.get("error", ""))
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

        def tv_power(state: str) -> str:
            res = home_controller.tv_power(state)
            router._record_tool("tv_power", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def tv_volume(action: str, steps: int = 1) -> str:
            res = home_controller.tv_volume(action, steps=steps)
            router._record_tool("tv_volume", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def tv_switch_source(target: str = "tata_play") -> str:
            res = home_controller.tv_switch_source(target)
            router._record_tool("tv_switch_source", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def tv_list_apps(refresh: bool = False) -> str:
            res = home_controller.tv_list_apps(refresh=refresh)
            router._record_tool("tv_list_apps", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def tv_open_app(app_name: str) -> str:
            res = home_controller.tv_open_app(app_name)
            router._record_tool("tv_open_app", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def tv_search_and_open(query: str, app_name: str = "", auto_play: bool = True) -> str:
            res = home_controller.tv_search_and_open(query, app_name=app_name.strip() or None, auto_play=auto_play)
            router._record_tool("tv_search_and_open", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def tv_key(key_name: str) -> str:
            res = home_controller.tv_key(key_name)
            router._record_tool("tv_key", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def web_open_url(url: str, browser: str = "") -> str:
            res = pc_controller.open_url(url, browser=browser.strip() or None)
            router._record_tool("web_open_url", "ok" if res.get("ok") else "error", res.get("message") or res.get("error", ""))
            return json.dumps(res)

        def nova_add_deadline(title: str, due_text: str = "", est_hours: float = 2.0, subject: str = "") -> str:
            due_dt = parse_due_datetime(due_text) if due_text else None
            due_iso = due_dt.isoformat() if due_dt else ""
            res = nova_store.add_deadline(title=title, subject=subject, due_iso=due_iso, est_hours=est_hours)
            router._record_tool("nova_add_deadline", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def nova_save_memory(fact: str, tier: str = "ttl", ttl_days: float = DEFAULT_MEMORY_TTL_DAYS) -> str:
            mem_tier = "forever" if str(tier or "ttl").lower().strip() in ("forever", "permanent", "perm", "always") else "ttl"
            res = nova_store.save_memory(fact, tier=mem_tier, ttl_days=ttl_days, source="upload")
            router._chat = None
            router._record_tool("nova_save_memory", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def nova_add_reminder(message: str, trigger_text: str, kind: str = "reminder") -> str:
            trig_dt = parse_trigger_datetime(trigger_text)
            if not trig_dt:
                trig_dt = parse_due_datetime(trigger_text)
            if not trig_dt:
                router._record_tool("nova_add_reminder", "warn", f"Could not parse time: {trigger_text}")
                return json.dumps({"ok": False, "error": f"Could not parse trigger time '{trigger_text}'."})
            res = nova_store.add_reminder(kind=kind, message=message, trigger_dt=trig_dt)
            router._record_tool("nova_add_reminder", "ok" if res.get("ok") else "warn", res.get("message", ""))
            return json.dumps(res)

        def nova_export_notes(filename: str, content: str) -> str:
            exports_dir = (BASE_DIR / "exports").resolve()
            exports_dir.mkdir(parents=True, exist_ok=True)
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename or "notes.txt").name).strip("._-") or "notes.txt"
            ext = Path(safe_name).suffix.lower()
            if ext not in (".txt", ".md", ".docx", ".csv"):
                safe_name = f"{safe_name}.txt"
                ext = ".txt"
            target = (exports_dir / safe_name).resolve()
            if not target.is_relative_to(exports_dir):
                return json.dumps({"ok": False, "error": "Invalid export path."})
            try:
                if ext == ".docx":
                    import docx as _docx

                    doc = _docx.Document()
                    for line in content.splitlines():
                        doc.add_paragraph(line)
                    doc.save(str(target))
                else:
                    target.write_text(content, encoding="utf-8")
                rel = str(target.relative_to(BASE_DIR))
                router._record_tool("nova_export_notes", "ok", f"Saved {rel}")
                return json.dumps({"ok": True, "path": rel, "message": f"Exported notes to {rel}."})
            except Exception as exc:
                event_bus.log("ERROR", "agent_router", f"nova_export_notes failed for '{safe_name}'", exc)
                router._record_tool("nova_export_notes", "error", str(exc))
                return json.dumps({"ok": False, "error": str(exc)})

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
            pc_restart_app,
            inspect_screen,
            pc_find_and_open_file,
            pc_find_and_open_folder,
            pc_launch_game,
            doc_jump_to_page,
            doc_find_topic,
            pc_create_document,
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
            tv_power,
            tv_volume,
            tv_switch_source,
            tv_list_apps,
            tv_open_app,
            tv_search_and_open,
            tv_key,
            web_open_url,
            nova_add_deadline,
            nova_save_memory,
            nova_add_reminder,
            nova_export_notes,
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

    def _call_gemini_with_fallback(
        self,
        prompt: str,
        *,
        req_id: Optional[int] = None,
        cancel_evt: Optional[threading.Event] = None,
    ) -> Tuple[str, str]:
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")

        now = time.time()
        errors: List[str] = []

        for model_name in MODEL_CHAIN:
            if self._is_request_stale(req_id, cancel_evt):
                return "", "cancelled"
            cooldown_until = self._model_cooldowns.get(model_name, 0.0)
            if cooldown_until > now:
                continue
            try:
                if self._chat is None or self._active_model != model_name:
                    self._active_model = model_name
                    self._chat = self._create_chat_for_model(model_name)

                send_prompt = prompt
                resp = self._chat.send_message(send_prompt)
                if self._is_request_stale(req_id, cancel_evt):
                    return "", "cancelled"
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

    def _extract_grounding_sources(self, resp: Any) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        try:
            cands = getattr(resp, "candidates", None) or []
            for cand in cands[:1]:
                gm = getattr(cand, "grounding_metadata", None)
                chunks = getattr(gm, "grounding_chunks", None) or []
                for ch in chunks[:8]:
                    web = getattr(ch, "web", None)
                    if web:
                        uri = str(getattr(web, "uri", "") or "").strip()
                        title = str(getattr(web, "title", "") or uri or "Web Source").strip()
                        if uri or title:
                            out.append({"title": title, "url": uri, "date": ""})
        except Exception:
            pass
        return out

    def _is_factual_qa(self, text: str) -> bool:
        low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
        if not low:
            return False
        if re.search(r"\b(?:hi|hello|hey|good morning|good afternoon|good evening|good night|thanks|thank you|bye|how are you|kaise ho)\b", low) and len(low.split()) <= 5:
            return False
        return bool(re.match(
            r"^(?:what\s+is|what\s+are|what's|who\s+is|who\s+was|who\s+are|when\s+did|when\s+was|when\s+is|where\s+is|where\s+are|why\s+is|why\s+do|why\s+does|how\s+does|how\s+do|how\s+many|define|explain|tell\s+me\s+about|facts\s+about|difference\s+between|compare|history\s+of|overview\s+of)\b",
            low,
        )) or low.endswith("?")

    def _extract_topic_core(self, user_prompt: str) -> str:
        t = re.sub(
            r"(?i)^(?:please\s+)?(?:write|create|make|prepare|draft|generate)\s+(?:an?\s+|around\s+|about\s+)?(?:\d+\s*-?\s*(?:pages?|pgs?)\s+)?(?:research\s+|analysis\s+|formal\s+)?(?:report|essay|article|letter|analysis|document)\s+(?:on|about|for|regarding)\s+",
            "",
            (user_prompt or "").strip(),
        )
        t = re.sub(r"(?i)\b(?:no\s+author|without\s+author|author\s*[:=]\s*[A-Za-z .'-]+|save\s+(?:it\s+)?(?:on|to)\s+desktop)\b", "", t)
        return re.sub(r"\s+", " ", t).strip(" .!?") or (user_prompt or "").strip()

    def _retrieve_multi_angle_bundle(
        self,
        user_prompt: str,
        *,
        doc_subtype: str = "report",
        target_pages: int = 5,
        req_id: Optional[int] = None,
        cancel_evt: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        topic = self._extract_topic_core(user_prompt)
        if doc_subtype == "letter" or target_pages <= 2:
            return self._retrieve_research_bundle(user_prompt, use_grounding=True, doc_mode=(doc_subtype == "report"), target_pages=max(1, target_pages), req_id=req_id, cancel_evt=cancel_evt)

        if doc_subtype == "essay":
            if target_pages <= 3:
                angles = [
                    ("Origins & History", f"{topic}: founding, origin story, historical milestones, and early brand expansion (provide 10-12 detailed atomic facts)"),
                    ("Product Evolution & Cultural Impact", f"{topic}: product variants, taste localization, advertising, household adoption, and cultural significance (provide 10-12 detailed atomic facts)"),
                    ("Quality, Controversies & Safety", f"{topic}: regulatory scrutiny, food safety debates, recalls, compliance reforms, and consumer trust recovery (provide 10-12 detailed atomic facts)"),
                    ("Modern Market & Future Outlook", f"{topic}: competitive landscape, health trends, sustainability, pricing strategy, and long-term outlook (provide 10-12 detailed atomic facts)"),
                ]
            else:
                angles = [
                    ("Origins & Background", f"{topic}: origins, historical milestones, and evolution (10-12 detailed facts)"),
                    ("Social & Market Impact", f"{topic}: cultural impact, consumer adoption, and regional presence (10-12 detailed facts)"),
                    ("Supply Chain & Strategy", f"{topic}: manufacturing, distribution, pricing, and marketing strategy (10-12 detailed facts)"),
                    ("Controversies & Challenges", f"{topic}: regulatory issues, criticisms, risks, and recovery (10-12 detailed facts)"),
                    ("Innovation & Sustainability", f"{topic}: product innovation, nutrition, and sustainability efforts (10-12 detailed facts)"),
                    ("Modern Outlook", f"{topic}: competitive pressures and future outlook (10-12 detailed facts)"),
                ]
        elif target_pages <= 4:
            angles = [
                ("Overview & History", f"{topic}: origins, history, key milestones, dates, and brand overview"),
                ("Market & Operations", f"{topic}: product portfolio, market position, quantitative metrics, and challenges"),
            ]
        elif target_pages <= 12:
            angles = [
                ("History & Evolution", f"{topic}: origins, founding, evolution, and dated historical milestones"),
                ("Product Portfolio & Market Share", f"{topic}: product lineup, variants, market share, pricing, and consumer demographics"),
                ("Supply Chain & Operations", f"{topic}: manufacturing, ingredients, sourcing, distribution network, and regional strategy"),
                ("Regulations, Controversies & Recovery", f"{topic}: regulatory scrutiny, quality incidents, crises, recalls, and recovery strategies"),
                ("Competitive Landscape & Financials", f"{topic}: major competitors, revenue/sales metrics, SWOT strengths and risks, and future outlook"),
            ]
        else:
            angles = [
                ("Literature & Background", f"{topic}: foundational background, industry context, and historical origins"),
                ("Historical Evolution", f"{topic}: comprehensive chronological milestones and strategic turning points"),
                ("Product Portfolio & Positioning", f"{topic}: product categories, variants, branding, pricing, and segmentation"),
                ("Regional Case Studies", f"{topic}: regional performance, localization strategy, and market adaptation"),
                ("Supply Chain & Manufacturing", f"{topic}: production footprint, sourcing, logistics, and quality controls"),
                ("Regulatory & Risk Analysis", f"{topic}: compliance, food/safety regulations, controversies, and crisis management"),
                ("Competitive Benchmarking", f"{topic}: competitor comparison, market share figures, and financial indicators"),
                ("Future Outlook & Recommendations", f"{topic}: sustainability, emerging trends, challenges, and strategic outlook"),
            ]

        merged: Dict[str, Any] = {
            "title": topic.title() if topic.islower() else topic,
            "query": user_prompt,
            "direct_answer": "",
            "facts": [],
            "definitions": [],
            "metrics": [],
            "entities": [],
            "dates": [],
            "sections": [],
            "sources": [],
            "retrieval_source": "multi_angle_research",
            "cache_hit": False,
        }
        seen_facts = set()
        seen_dates = set()
        seen_metrics = set()
        seen_src = set()

        total_angles = len(angles)
        for idx, (sec_heading, angle_q) in enumerate(angles, start=1):
            if self._is_request_stale(req_id, cancel_evt):
                return {"cancelled": True}
            event_bus.set_state("thinking", f"Researching angle {idx}/{total_angles}: {sec_heading}...")
            event_bus.emit("deliverable_progress", {
                "step": idx,
                "total": total_angles,
                "label": f"Researching {idx}/{total_angles}: {sec_heading}",
                "platform_label": "Microsoft Word",
            })
            sub_bundle = self._retrieve_research_bundle(
                angle_q,
                use_grounding=True,
                doc_mode=True,
                target_pages=max(3, min(8, round(target_pages / max(1, total_angles)) + 2)),
                req_id=req_id,
                cancel_evt=cancel_evt,
            )
            if sub_bundle.get("cancelled"):
                return {"cancelled": True}
            if not merged["direct_answer"] and sub_bundle.get("direct_answer"):
                merged["direct_answer"] = str(sub_bundle["direct_answer"])
            if sub_bundle.get("retrieval_source"):
                merged["retrieval_source"] = str(sub_bundle["retrieval_source"])

            sec_bullets: List[str] = []
            for f in (sub_bundle.get("facts") or []):
                fs = str(f).strip()
                fk = re.sub(r"[^a-z0-9]+", " ", fs.lower()).strip()
                if fs and fk and fk not in seen_facts:
                    seen_facts.add(fk)
                    merged["facts"].append(fs)
                    sec_bullets.append(fs)

            for s in (sub_bundle.get("sections") or []):
                for bf in (s.get("bullets") or []):
                    bs = str(bf).strip()
                    bk = re.sub(r"[^a-z0-9]+", " ", bs.lower()).strip()
                    if bs and bk and bk not in seen_facts:
                        seen_facts.add(bk)
                        merged["facts"].append(bs)
                        sec_bullets.append(bs)

            for d in (sub_bundle.get("dates") or []):
                dk = f"{d.get('date', '')}::{d.get('event', '')}".lower()
                if dk not in seen_dates and d.get("date") and d.get("event"):
                    seen_dates.add(dk)
                    merged["dates"].append(d)

            for m in (sub_bundle.get("metrics") or []):
                mk = f"{m.get('label', '')}::{m.get('value', '')}".lower()
                if mk not in seen_metrics and m.get("label") and m.get("value"):
                    seen_metrics.add(mk)
                    merged["metrics"].append(m)

            for src in (sub_bundle.get("sources") or []):
                sk = str(src.get("url") or src.get("title") or "").lower()
                if sk and sk not in seen_src:
                    seen_src.add(sk)
                    merged["sources"].append(src)

            sub_tables = [s.get("table") for s in (sub_bundle.get("sections") or []) if isinstance(s.get("table"), dict) and s.get("table", {}).get("headers") and s.get("table", {}).get("rows")]
            merged["sections"].append({
                "heading": sec_heading,
                "bullets": sec_bullets,
                "callout": str(sub_bundle.get("direct_answer") or "") if idx > 1 else "",
                "table": sub_tables[0] if sub_tables else None,
            })

        return merged

    def _retrieve_research_bundle(
        self,
        query: str,
        *,
        use_grounding: bool = True,
        doc_mode: bool = False,
        target_pages: int = 2,
        req_id: Optional[int] = None,
        cancel_evt: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        cache_key = f"{'doc' if doc_mode else 'qa'}::{target_pages if doc_mode else 0}::{query}"
        cached = research_cache.get(cache_key)
        if cached:
            self._record_tool("research_cache", "ok", f"Cache hit ({len(cached.get('facts', []))} facts)")
            return cached

        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")

        now_str = datetime.datetime.now().strftime("%A, %B %d, %Y")
        if doc_mode:
            num_secs = max(3, min(10, target_pages))
            sec_schema = (
                f'Include {num_secs} structured sections inside "sections", each with concise factual "bullets" (4-8 short facts each), '
                'one "callout" takeaway line, and an optional "table" ({"headers": [...], "rows": [[...]]}).'
            )
        else:
            sec_schema = 'Leave "sections" as [] unless multi-part breakdown is genuinely needed.'

        research_prompt = (
            f"Today's date is {now_str}.\n"
            "ROLE: STRICT RESEARCH RETRIEVAL ONLY.\n"
            "Do NOT draft essays, narratives, long paragraphs, or final prose documents.\n"
            "Return ONLY structured JSON inside ```json ... ``` with clean, complete, accurate factual knowledge (no truncated fragments, no unrelated trivia):\n"
            '{"title": "Short Title", "direct_answer": "1 concise complete factual sentence", '
            '"facts": ["short complete atomic fact 1", "short complete atomic fact 2"], '
            '"definitions": [{"term": "...", "definition": "concise complete definition"}], '
            '"comparison": {"left": "Term A", "right": "Term B", "rows": [{"aspect": "Key Aspect", "left": "...", "right": "..."}]}, '
            '"metrics": [{"label": "...", "value": "...", "context": "..."}], '
            '"entities": ["Entity1", "Entity2"], '
            '"dates": [{"date": "YYYY or date", "event": "..."}], '
            '"sections": [{"heading": "...", "bullets": ["..."], "callout": "...", "table": {"headers": ["..."], "rows": [["..."]]}}], '
            '"sources": [{"title": "...", "url": "...", "date": "..."}]}\n'
            'Only populate "comparison" when comparing two concepts (e.g. X vs Y / difference between X and Y); otherwise set it to null.\n'
            f"{sec_schema}\n"
            "Use clean, standard English only (never Devanagari, never mix Hinglish inside answers or comparison tables).\n"
            f"Query: {query}"
        )

        if use_grounding and time.time() >= self._grounding_cooldown_until:
            for model_name in MODEL_CHAIN:
                if self._is_request_stale(req_id, cancel_evt):
                    return {"cancelled": True}
                if self._model_cooldowns.get(model_name, 0.0) > time.time():
                    continue
                try:
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=research_prompt,
                        config=types.GenerateContentConfig(
                            tools=[{"google_search": {}}],
                            temperature=0.1,
                            max_output_tokens=6144 if doc_mode else 3072,
                        ),
                    )
                    if self._is_request_stale(req_id, cancel_evt):
                        return {"cancelled": True}
                    txt = (resp.text or "").strip()
                    if txt:
                        extra_src = self._extract_grounding_sources(resp)
                        bundle = parse_research_bundle(txt, query, extra_sources=extra_src, retrieval_source=f"{model_name}+search_research")
                        research_cache.set(cache_key, bundle)
                        self._record_tool("research_retrieval", "ok", f"{len(bundle.get('facts', []))} facts, {len(bundle.get('sources', []))} sources ({model_name})")
                        return bundle
                except Exception as exc:
                    err_str = f"{type(exc).__name__}: {exc}"
                    event_bus.log("INFO", "agent_router", f"Research grounding via {model_name} unavailable ({err_str[:120]})")
                    if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                        self._grounding_cooldown_until = time.time() + 300.0
                        break
                    if any(tok in err_str for tok in ("503", "504", "UNAVAILABLE", "DEADLINE", "ReadTimeout", "Timeout")):
                        self._model_cooldowns[model_name] = time.time() + 60.0
                    continue

        if self._is_request_stale(req_id, cancel_evt):
            return {"cancelled": True}
        web_lines = self._fetch_live_web_context(query)
        if web_lines and not doc_mode and self._needs_live_grounding(query):
            bundle = build_bundle_from_snippets(query, web_lines, retrieval_source="live_web_rss")
            if not bundle.get("quality_low"):
                research_cache.set(cache_key, bundle)
                self._record_tool("live_web_search", "ok", f"{len(bundle.get('facts', []))} live fact snippet(s)")
                return bundle

        filtered_ctx = [w for w in web_lines if not str(w).startswith("[News ")][:4] if not self._needs_live_grounding(query) else web_lines[:6]
        snippet_ctx = ("\n\nReference Snippets (verify relevance strictly, ignore noise):\n" + "\n".join(f"- {w}" for w in filtered_ctx)) if filtered_ctx else ""
        raw_txt, src_model = self._gemini_text(
            research_prompt + snippet_ctx,
            max_tokens=6144 if doc_mode else 3072,
            temperature=0.1,
            req_id=req_id,
            cancel_evt=cancel_evt,
            tag="research_facts",
        )
        if src_model == "cancelled":
            return {"cancelled": True}
        bundle = parse_research_bundle(raw_txt, query, retrieval_source=src_model)
        research_cache.set(cache_key, bundle)
        self._record_tool("research_retrieval", "ok", f"{len(bundle.get('facts', []))} facts, {len(bundle.get('sources', []))} sources")
        return bundle

    def _is_self_knowledge_question(self, text: str) -> bool:
        low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
        if not low:
            return False
        return bool(re.search(
            r"\b(?:what\s+is\s+(?:n\.?o\.?v\.?a\.?)|who\s+are\s+you|about\s+(?:n\.?o\.?v\.?a\.?|yourself)|your\s+meet\s+mode|how\s+does\s+(?:your\s+|n\.?o\.?v\.?a\.?'?s?\s+)?meet\s+mode\s+work|which\s+modules\s+do\s+you\s+have|what\s+modules\s+do\s+you\s+have|your\s+architecture|your\s+tech\s+stack|what\s+tech\s+stack\s+are\s+you\s+built\s+on|how\s+do\s+you\s+control\s+the\s+tv|what\s+features\s+do\s+you\s+have|how\s+do\s+you\s+work)\b",
            low,
        ))

    def _answer_self_knowledge(self, question: str) -> Dict[str, Any]:
        low = (question or "").lower()
        existing_mods = sorted(p.name for p in BASE_DIR.glob("*.py"))
        existing_pyw = sorted(p.name for p in BASE_DIR.glob("*.pyw"))
        all_mods = existing_pyw + existing_mods

        if "meet" in low:
            direct = "N.O.V.A.'s silent Meet Mode captures live meeting/mic questions, suppresses all TTS, and shows answers on a dedicated always-on-top overlay."
            bullets = [
                "meet_listener.py: Captures Windows WASAPI loopback audio plus default microphone fallback, detects questions, and deduplicates overlapping speech.",
                "meet_overlay.py: Dedicated frameless, always-on-top Tkinter/Win32 overlay with scrollable tables, monospace code blocks (with Copy), CT click-through toggle (Ctrl+Alt+C), and immediate OFF shutdown.",
                "local_composer.py + agent_router.py: Assembles concise answers, comparison tables, code blocks, and self-knowledge locally without speaking aloud.",
            ]
        elif "tv" in low:
            direct = "N.O.V.A. controls your Samsung Smart TV on the local Wi-Fi network via home_controller.py using samsungtvws."
            bullets = [
                "home_controller.py: Loads TV IP/MAC/HDMI config from .env with an absolute tv_token.txt path.",
                "Supports Wake-on-LAN power on, volume/mute, HDMI source switching, and direct REST app-ID probing/launching for Prime Video, Netflix, YouTube, and Spotify.",
                "agent_router.py: Parses natural-language laptop, TV, or dual-device commands and emits per-device status cards.",
            ]
        elif "tech stack" in low or "built on" in low:
            direct = "N.O.V.A. is a local-first Windows desktop AI built with Python 3.14, FastAPI/WebSockets, pywebview, Tkinter/Win32 overlays, and Gemini API."
            bullets = [
                "Backend & UI: nova_server.py (FastAPI + WebSocket), ui/ HUD (HTML/CSS/JS), pywebview shell, and meet_overlay.py (Tkinter + Win32).",
                "Voice & Audio: PyAudioWPatch (WASAPI + loopback), SpeechRecognition (en-IN/hi-IN), edge-tts (Indian/Hinglish), pygame-ce, and music_engine.py.",
                "Automation & Storage: SQLite (nova_store.py), python-docx, openpyxl, samsungtvws, pycaw, and research_cache/ JSON cache.",
            ]
        elif "module" in low or "architecture" in low:
            shown = ", ".join(all_mods[:18])
            direct = f"N.O.V.A. consists of {len(all_mods)} Python modules in C:\\Users\\Yash Tiwari\\Desktop\\NOVA."
            bullets = [
                f"Active modules: {shown}",
                "Core loop: nova_core.pyw -> nova_server.py -> agent_router.py -> local_composer.py / platform_executor.py / auto_fixer.py.",
                "Peripherals & helpers: meet_listener.py, meet_overlay.py, home_controller.py, media_controller.py, mail_assistant.py, audio_engine.py, wake_listener.py.",
            ]
        else:
            direct = "N.O.V.A. is a local-first Jarvis-grade Windows desktop AI assistant built by Yash Tiwari with voice/HUD controls, silent Meet co-pilot, local document/Excel/code generation, and smart TV/mail control."
            bullets = [
                "Voice & Silent Meet: wake_listener.py, audio_engine.py, meet_listener.py, meet_overlay.py.",
                "Productivity & Local Compose: local_composer.py, platform_executor.py, auto_fixer.py, local_checks.py, screen_doc_helper.py.",
                "Devices, Media & Mail: home_controller.py, media_controller.py, music_engine.py, mail_assistant.py, nova_store.py.",
            ]

        full_text = direct + "\n\n" + "\n".join(f"- {b}" for b in bullets)
        return {
            "question": question,
            "direct_answer": direct,
            "full_text": full_text,
            "bullets": bullets,
            "visual_context": "",
            "pipeline_tag": "[LOCAL SELF-KNOWLEDGE]",
            "cache_hit": False,
            "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
        }

    def handle_meet_question(
        self,
        question: str,
        *,
        reason: str = "",
        ocr_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        from meet_listener import needs_visual_context

        q = (question or "").strip()
        if not q:
            return {"ok": False, "error": "empty_question"}

        if self._is_self_knowledge_question(q):
            entry = self._answer_self_knowledge(q)
            entry["reason"] = reason
            entry["silent"] = True
            self._record_tool("self_knowledge", "ok", "Answered locally from project structure")
            event_bus.emit("meet_answer", entry)
            return {"ok": True, "answer": entry}

        is_code_q = self._is_code_request(q) or bool(re.search(
            r"\b(?:write\s+(?:a\s+)?(?:java|python|c\+\+|c#|c|javascript|js|ts|sql|html|css|kotlin|go|rust)?\s*(?:code|program|function|script|query|algorithm)|program\s+for|code\s+for|sql\s+query|binary\s+search|bubble\s+sort|linked\s+list)\b",
            q,
            re.IGNORECASE,
        ))
        if is_code_q and self.client is not None:
            try:
                code_prompt = (
                    f"Request: {q}\n"
                    "Return the COMPLETE runnable code inside ONE properly indented fenced Markdown code block (```<lang> ... ```).\n"
                    "Then add a concise 2-3 line explanation in clean English, and mention Time/Space complexity if relevant.\n"
                    "Never truncate code. Never mix Hinglish."
                )
                raw_code, used_m = self._gemini_text(code_prompt, max_tokens=4096, temperature=0.15, tag="meet_code")
                if used_m != "cancelled" and raw_code:
                    entry = compose_meet_code_answer(q, raw_code)
                    entry["reason"] = reason
                    entry["silent"] = True
                    event_bus.emit("meet_answer", entry)
                    return {"ok": True, "answer": entry}
            except Exception as exc:
                event_bus.log("WARNING", "meet_copilot", f"Meet code generation failed: {exc}")

        ocr_txt = ""
        if ocr_override is not None:
            ocr_txt = ocr_override.strip()
        elif needs_visual_context(q):
            try:
                cap = capture_screen_png()
                png_bytes = cap.get("png_bytes") if isinstance(cap, dict) else None
                if png_bytes:
                    loc = run_all_local("screen_ocr", png_bytes)
                    ocr_txt = (loc.report.extracted_text or "").strip()
            except Exception as exc:
                event_bus.log("INFO", "meet_copilot", f"Visual OCR capture skipped: {exc}")

        query_for_research = f"{q}\nAnswer strictly in clean professional English only (never mix Hinglish inside answers or comparison tables)."
        if ocr_txt:
            query_for_research += f"\nScreen context: {ocr_txt[:350]}"
        try:
            wants_detailed = bool(re.search(r"\b(?:\d+\s*-?\s*lines?|detailed|in\s+detail|long\s+answer|comprehensive|full\s+answer|step\s+by\s+step|points)\b", q, re.IGNORECASE))
            bundle = self._retrieve_research_bundle(query_for_research, use_grounding=True, doc_mode=wants_detailed)
            if bundle.get("cancelled"):
                return {"ok": False, "cancelled": True}
            entry = compose_meet_answer(bundle, q, ocr_context=ocr_txt)
            if wants_detailed:
                full_md, _ = compose_qa_answer(bundle)
                cleaned = re.sub(r"`?\[RESEARCH\s*->\s*LOCAL\s*COMPOSE\]`?\s*(?:\(cached\))?", "", full_md, flags=re.IGNORECASE)
                cleaned = re.sub(r"\n*###\s+Sources\s*\n[\s\S]*$", "", cleaned, flags=re.IGNORECASE)
                cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned).strip()
                entry["full_text"] = cleaned
                entry["bullets"] = [ln.lstrip("-*• ").strip() for ln in cleaned.splitlines() if re.match(r"^\s*[-*•]\s+", ln)]
        except Exception as exc:
            event_bus.log("WARNING", "meet_copilot", f"Meet research failed: {exc}")
            entry = {
                "question": q,
                "direct_answer": f"Could not retrieve facts right now ({type(exc).__name__}).",
                "bullets": [f"Visual context: {ocr_txt[:140]}"] if ocr_txt else [],
                "visual_context": ocr_txt[:180],
                "sources": [],
                "pipeline_tag": PIPELINE_TAG,
                "cache_hit": False,
                "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
            }

        entry["reason"] = reason
        entry["silent"] = True
        event_bus.emit("meet_answer", entry)
        return {"ok": True, "answer": entry}

    def _call_gemini_grounded(
        self,
        prompt: str,
        *,
        req_id: Optional[int] = None,
        cancel_evt: Optional[threading.Event] = None,
    ) -> Tuple[str, str]:
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")

        now_dt = datetime.datetime.now()
        now_str = now_dt.strftime("%A, %B %d, %Y %I:%M %p")
        stamp_str = now_dt.strftime("%Y-%m-%d %H:%M")

        if is_local_compose_only():
            bundle = self._retrieve_research_bundle(prompt, use_grounding=True, doc_mode=False, req_id=req_id, cancel_evt=cancel_evt)
            if bundle.get("cancelled"):
                return "", "cancelled"
            note = (
                f"\n\n*Freshness note: Retrieved {'from local cache' if bundle.get('cache_hit') else f'at {stamp_str}'} "
                "and assembled deterministically on-device.*"
            )
            md, spoken = compose_qa_answer(bundle, freshness_note=note)
            return f"{md}\n\nSPOKEN: {spoken}", f"{bundle.get('retrieval_source', 'research')}+local_compose"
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
                if self._is_request_stale(req_id, cancel_evt):
                    return "", "cancelled"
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
                    if self._is_request_stale(req_id, cancel_evt):
                        return "", "cancelled"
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

        if self._is_request_stale(req_id, cancel_evt):
            return "", "cancelled"
        web_lines = self._fetch_live_web_context(prompt)
        if self._is_request_stale(req_id, cancel_evt):
            return "", "cancelled"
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
                if self._is_request_stale(req_id, cancel_evt):
                    return "", "cancelled"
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
                    if self._is_request_stale(req_id, cancel_evt):
                        return "", "cancelled"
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

        if self._is_request_stale(req_id, cancel_evt):
            return "", "cancelled"
        return self._call_gemini_with_fallback(prompt, req_id=req_id, cancel_evt=cancel_evt)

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
            if re.match(r"^(?:please\s+)?(?:(?:turn|switch|power)\s+on\s+(?:the\s+)?(?:samsung\s+)?tv|tv\s+(?:on|chalu)(?:\s+karo|\s+kar)?|(?:samsung\s+)?tv\s+on|tv\s+kholo)$", low):
                tool_name = "tv_power"
                res = {"ok": True, "action": "on", "message": "[dry_run] TV power on"} if dry_run else home_controller.tv_power("on")
            elif re.match(r"^(?:please\s+)?(?:(?:turn|switch|power)\s+off\s+(?:the\s+)?(?:samsung\s+)?tv|close\s+(?:the\s+)?tv|tv\s+(?:off|band)(?:\s+karo|\s+kar)?|(?:samsung\s+)?tv\s+off)$", low):
                tool_name = "tv_power"
                res = {"ok": True, "action": "off", "message": "[dry_run] TV power off"} if dry_run else home_controller.tv_power("off")
            elif re.match(r"^(?:please\s+)?(?:unmute\s+(?:the\s+)?tv|tv\s+unmute(?:\s+karo)?)$", low):
                tool_name = "tv_volume"
                res = {"ok": True, "action": "unmute", "message": "[dry_run] TV unmute"} if dry_run else home_controller.tv_volume("unmute")
            elif re.match(r"^(?:please\s+)?(?:mute\s+(?:the\s+)?tv|tv\s+mute(?:\s+karo)?|tv\s+(?:ki\s+)?(?:awaz|awaaz|sound)\s+band(?:\s+karo)?)$", low):
                tool_name = "tv_volume"
                res = {"ok": True, "action": "mute", "message": "[dry_run] TV mute"} if dry_run else home_controller.tv_volume("mute")
            else:
                m_tv_vup = (
                    re.match(r"^(?:please\s+)?(?:increase|turn\s+up|raise|boost)\s+(?:the\s+)?tv\s+volume(?:\s+(?:by|to)\s+(?P<n>\d{1,2}))?$", low)
                    or re.match(r"^(?:please\s+)?tv\s+volume\s+(?:up|badhao|increase)(?:\s+(?:by\s+)?(?P<n>\d{1,2}))?$", low)
                    or re.match(r"^(?:please\s+)?tv\s+(?:ki\s+)?(?:awaz|awaaz|sound)\s+badhao(?:\s+(?:by\s+)?(?P<n>\d{1,2}))?$", low)
                )
                m_tv_vdn = (
                    re.match(r"^(?:please\s+)?(?:decrease|lower|turn\s+down|reduce)\s+(?:the\s+)?tv\s+volume(?:\s+(?:by|to)\s+(?P<n>\d{1,2}))?$", low)
                    or re.match(r"^(?:please\s+)?tv\s+volume\s+(?:down|kam|decrease)(?:\s+(?:by\s+)?(?P<n>\d{1,2}))?$", low)
                    or re.match(r"^(?:please\s+)?tv\s+(?:ki\s+)?(?:awaz|awaaz|sound)\s+kam(?:\s+karo)?(?:\s+(?:by\s+)?(?P<n>\d{1,2}))?$", low)
                )
                if m_tv_vup:
                    steps = int(m_tv_vup.group("n") or 1)
                    tool_name = "tv_volume"
                    res = {"ok": True, "action": "up", "steps": steps, "message": f"[dry_run] TV volume up x{steps}"} if dry_run else home_controller.tv_volume("up", steps=steps)
                elif m_tv_vdn:
                    steps = int(m_tv_vdn.group("n") or 1)
                    tool_name = "tv_volume"
                    res = {"ok": True, "action": "down", "steps": steps, "message": f"[dry_run] TV volume down x{steps}"} if dry_run else home_controller.tv_volume("down", steps=steps)

        if res is None:
            if re.search(r"\b(?:tata\s*play|tata\s*sky|set\s*top\s*box)\b", low) and any(k in low for k in ("switch", "change", "open", "chalao", "tv", "input", "source", "go to", "lagao")):
                tool_name = "tv_switch_source"
                res = {"ok": True, "target": "tata_play", "message": "[dry_run] TV switch source -> tata_play"} if dry_run else home_controller.tv_switch_source("tata_play")
            else:
                m_tv_hdmi = re.match(r"^(?:please\s+)?(?:switch\s+(?:the\s+)?tv\s+to|tv\s+source|change\s+tv\s+source(?:\s+to)?|tv)\s+(?P<src>hdmi\s*[1-4]|source|input)$", low)
                if m_tv_hdmi:
                    src = m_tv_hdmi.group("src").replace(" ", "")
                    tool_name = "tv_switch_source"
                    res = {"ok": True, "target": src, "message": f"[dry_run] TV switch source -> {src}"} if dry_run else home_controller.tv_switch_source(src)
                elif low in ("tv hdmi", "tv source", "change tv source", "switch tv source"):
                    tool_name = "tv_switch_source"
                    res = {"ok": True, "target": "tata_play", "message": "[dry_run] TV switch source -> tata_play"} if dry_run else home_controller.tv_switch_source("tata_play")

        if res is None and low in ("list tv apps", "show tv apps", "tv apps", "installed tv apps"):
            tool_name = "tv_list_apps"
            res = {"ok": True, "message": "[dry_run] TV list apps"} if dry_run else home_controller.tv_list_apps()

        if res is None:
            xd_req = self._parse_cross_device_request(text)
            if xd_req is not None:
                tool_name = "cross_device_ott"
                res = self._execute_cross_device(xd_req, dry_run=dry_run)

        if res is None:
            raw_tv = text.strip()
            m_tv_search_app = re.match(
                r"^(?:please\s+)?(?:search|play|watch|find)\s+(?P<q>.+?)\s+(?:on|in)\s+(?P<app>netflix|prime\s+video|amazon\s+prime|prime|youtube|yt|jiohotstar|hotstar|jiocinema|zee5|sonyliv|spotify)\s+(?:on|in)\s+(?:the\s+)?(?:samsung\s+)?tv\s*[.!?]*$",
                raw_tv,
                flags=re.IGNORECASE,
            )
            m_tv_search_app_hi = re.match(
                r"^(?:tv\s+(?:pe|par)\s+)(?P<app>netflix|prime\s+video|amazon\s+prime|prime|youtube|yt|jiohotstar|hotstar|jiocinema|zee5|sonyliv|spotify)\s+(?:me|mein|par|pe)\s+(?P<q>.+?)\s+(?:search|play|chalao|chala)(?:\s+karo)?\s*[.!?]*$",
                raw_tv,
                flags=re.IGNORECASE,
            )
            m_tv_search = re.match(
                r"^(?:please\s+)?(?:search|play|watch|find)\s+(?P<q>.+?)\s+(?:on|in)\s+(?:the\s+)?(?:samsung\s+)?tv\s*[.!?]*$",
                raw_tv,
                flags=re.IGNORECASE,
            )
            m_tv_search_hi = re.match(
                r"^tv\s+(?:pe|par)\s+(?P<q>.+?)\s+(?:search|play|chalao|chala)(?:\s+karo)?\s*[.!?]*$",
                raw_tv,
                flags=re.IGNORECASE,
            )
            if m_tv_search_app or m_tv_search_app_hi:
                m_hit = m_tv_search_app or m_tv_search_app_hi
                assert m_hit is not None
                q_tv = m_hit.group("q").strip(" .!?")
                app_tv = m_hit.group("app").strip()
                tool_name = "tv_search_and_open"
                res = (
                    {"ok": True, "query": q_tv, "app_name": app_tv, "message": f"[dry_run] TV search '{q_tv}' on {app_tv}"}
                    if dry_run
                    else home_controller.tv_search_and_open(q_tv, app_name=app_tv)
                )
            elif m_tv_search or m_tv_search_hi:
                m_hit = m_tv_search or m_tv_search_hi
                assert m_hit is not None
                q_tv = m_hit.group("q").strip(" .!?")
                if q_tv.lower() not in ("netflix", "prime video", "amazon prime", "prime", "youtube", "yt", "jiohotstar", "hotstar", "jiocinema", "zee5", "sonyliv", "spotify"):
                    tool_name = "tv_search_and_open"
                    res = (
                        {"ok": True, "query": q_tv, "app_name": None, "message": f"[dry_run] TV search '{q_tv}'"}
                        if dry_run
                        else home_controller.tv_search_and_open(q_tv, app_name=None)
                    )

        if res is None:
            m_tv_open = (
                re.match(r"^(?:please\s+)?(?:(?:open|launch|start|play|switch\s+to)\s+)?(?P<app>netflix|prime\s+video|amazon\s+prime|prime|youtube|yt|jiohotstar|hotstar|jiocinema|zee5|sonyliv|spotify|apple\s+tv|plex)\s+(?:on|in)\s+(?:the\s+)?(?:samsung\s+)?tv$", low)
                or re.match(r"^(?:please\s+)?switch\s+(?:the\s+)?tv\s+to\s+(?P<app>[a-z0-9 +_-]+?)(?:\s+app)?$", low)
                or re.match(r"^tv\s+(?:pe|par)\s+(?P<app>[a-z0-9 +_-]+?)\s+(?:chalao|chala|kholo|open\s+karo)$", low)
            )
            if m_tv_open:
                app_tv = m_tv_open.group("app").strip()
                tool_name = "tv_open_app"
                res = (
                    {"ok": True, "app_name": app_tv, "message": f"[dry_run] TV open app {app_tv}"}
                    if dry_run
                    else home_controller.tv_open_app(app_tv)
                )

        if res is None:
            m_tv_key = (
                re.match(r"^(?:please\s+)?tv\s+(?P<k>home|back|return|enter|ok|select|up|down|left|right|play|pause|stop)$", low)
                or re.match(r"^(?:please\s+)?press\s+(?P<k>home|back|return|enter|ok|select|up|down|left|right|play|pause|stop)\s+on\s+(?:the\s+)?tv$", low)
            )
            if m_tv_key:
                k_tv = m_tv_key.group("k").strip()
                tool_name = "tv_key"
                res = {"ok": True, "key": k_tv, "message": f"[dry_run] TV key {k_tv}"} if dry_run else home_controller.tv_key(k_tv)

        if res is None:
            if low in ("clear files", "clear file", "clear attachments", "clear attachment", "clear context", "clear uploaded files", "remove attached files"):
                tool_name = "nova_uploads"
                res = {"ok": True, "message": "[dry_run] cleared active file context"} if dry_run else self.clear_active_uploads()
            elif low in ("show my uploaded files", "show uploaded files", "list uploaded files", "list uploads", "my uploads", "uploaded files", "show uploads"):
                tool_name = "nova_uploads"
                res = nova_store.list_uploads()
            else:
                m_fgt_up = re.match(r"^(?:please\s+)?(?:forget|delete|remove|clear)\s+(?:the\s+|my\s+)?(?:uploaded\s+file\s+|file\s+)?(?P<fn>[^\s]+\.(?:pdf|docx|doc|png|jpg|jpeg|webp|txt|csv))$", low)
                if m_fgt_up:
                    fname = m_fgt_up.group("fn").strip()
                    tool_name = "nova_uploads"
                    if dry_run:
                        res = {"ok": True, "message": f"[dry_run] delete upload {fname}"}
                    else:
                        res = nova_store.delete_upload(fname, uploads_root=BASE_DIR / "uploads")
                        if res.get("removed_ids"):
                            rm_set = set(res["removed_ids"])
                            self._last_attachment_ids = [i for i in self._last_attachment_ids if i not in rm_set]
                            self._emit_active_uploads()

        if res is None:
            raw_clean = text.strip()
            m_mem_forever = (
                re.match(
                    r"^(?:please\s+)?(?:remember\s+forever|always\s+remember|save\s+permanently|save\s+forever|permanently\s+remember|forever\s+remember|hamesha\s+yaad\s+rakhna|hamesha\s+yaad\s+rakho|yaad\s+rakhna\s+hamesha|yaad\s+rakho\s+hamesha)(?:\s+(?:that|ki))?\s+(?P<fact>.+)$",
                    raw_clean,
                    flags=re.IGNORECASE,
                )
            )
            m_mem_promote = re.match(
                r"^(?:please\s+)?(?:keep|make|promote|mark)\s+(?:the\s+|my\s+)?(?P<topic>.+?)\s+(?:memory\s+)?(?:forever|permanent|as\s+permanent|to\s+forever)$",
                low,
            )
            m_mem_ttl_dur = re.match(
                r"^(?:please\s+)?(?:remember|keep\s+in\s+mind|save\s+memory)\s+for\s+(?P<dur>\d+(?:\.\d+)?\s*(?:min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|din|week|weeks|hafte))(?:\s+(?:that|ki))?\s+(?P<fact>.+)$",
                raw_clean,
                flags=re.IGNORECASE,
            )
            m_mem_ttl = re.match(
                r"^(?:please\s+)?(?:remember\s+temporarily|temporarily\s+remember|remember\s+that|yaad\s+rakhna|yaad\s+rakho|save\s+memory(?:\s+that)?|keep\s+in\s+mind(?:\s+that)?)(?:\s+(?:that|ki))?\s+(?P<fact>.+)$",
                raw_clean,
                flags=re.IGNORECASE,
            )
            if m_mem_forever:
                fact = m_mem_forever.group("fact").strip(" .!?")
                if fact:
                    tool_name = "nova_memory"
                    if dry_run:
                        res = {"ok": True, "tier": "forever", "message": f"[dry_run] save forever memory: {fact}"}
                    else:
                        save_fact(fact)
                        res = nova_store.save_memory(fact, tier="forever", source="explicit")
                        self._chat = None
            elif m_mem_promote:
                topic = m_mem_promote.group("topic").strip(" .!?")
                if topic and topic not in ("it", "this", "music", "video", "song"):
                    tool_name = "nova_memory"
                    if dry_run:
                        res = {"ok": True, "tier": "forever", "message": f"[dry_run] promote memory to forever: {topic}"}
                    else:
                        res = nova_store.promote_memory_to_forever(topic)
                        self._chat = None
            elif m_mem_ttl_dur:
                dur_txt = m_mem_ttl_dur.group("dur")
                fact = m_mem_ttl_dur.group("fact").strip(" .!?")
                td = parse_memory_ttl_timedelta(dur_txt)
                if fact:
                    tool_name = "nova_memory"
                    if dry_run:
                        res = {"ok": True, "tier": "ttl", "message": f"[dry_run] save ttl memory ({dur_txt}): {fact}"}
                    else:
                        res = nova_store.save_memory(fact, tier="ttl", ttl_delta=td, source="explicit")
                        self._chat = None
            elif m_mem_ttl:
                fact = m_mem_ttl.group("fact").strip(" .!?")
                if fact:
                    td = None
                    m_tail_dur = re.search(
                        r"\s+for\s+(?P<dur>\d+(?:\.\d+)?\s*(?:min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|din|week|weeks|hafte))$",
                        fact,
                        flags=re.IGNORECASE,
                    )
                    if m_tail_dur:
                        td = parse_memory_ttl_timedelta(m_tail_dur.group("dur"))
                        fact = fact[: m_tail_dur.start()].strip(" ,.!?")
                    tool_name = "nova_memory"
                    if dry_run:
                        res = {"ok": True, "tier": "ttl", "message": f"[dry_run] save ttl memory: {fact}"}
                    else:
                        res = nova_store.save_memory(fact, tier="ttl", ttl_delta=td, source="explicit")
                        self._chat = None
            elif low in ("show permanent memories", "list permanent memories", "show forever memories", "list forever memories", "forever memories", "permanent memories"):
                tool_name = "nova_memory"
                rows = nova_store.search_memories("", limit=30, tier="forever")
                res = {"ok": True, "tier": "forever", "memories": rows, "message": nova_store.format_memories_list(rows) if rows else "No permanent (forever) memories saved yet, Boss."}
            elif low in ("show temporary memories", "list temporary memories", "show expiring memories", "temporary memories", "ttl memories"):
                tool_name = "nova_memory"
                rows = nova_store.search_memories("", limit=30, tier="ttl")
                res = {"ok": True, "tier": "ttl", "memories": rows, "message": nova_store.format_memories_list(rows) if rows else "No temporary (auto-expiring) memories saved right now, Boss."}
            elif low in ("show memories", "list memories", "my memories", "what do you remember", "memories"):
                tool_name = "nova_memory"
                rows = nova_store.search_memories("", limit=30)
                res = {"ok": True, "memories": rows, "message": nova_store.format_memories_list(rows)}
            elif low in ("purge expired memories", "clear expired memories", "cleanup memories"):
                tool_name = "nova_memory"
                purged = 0 if dry_run else nova_store.purge_expired_memories()
                res = {"ok": True, "purged": purged, "message": f"Purged {purged} expired temporary memory item(s), Boss."}
            else:
                m_recall = re.match(r"^(?:what\s+do\s+you\s+(?:remember|know)\s+about|recall)\s+(?P<topic>.+?)\??$", low)
                if m_recall:
                    topic = m_recall.group("topic").strip(" .!?")
                    tool_name = "nova_memory"
                    rows = nova_store.search_memories(topic, limit=10)
                    if not rows:
                        res = {"ok": True, "memories": [], "message": f"I don't remember anything saved about '{topic}', Boss."}
                    else:
                        res = {"ok": True, "memories": rows, "message": f"Here's what I remember about '{topic}':\n\n{nova_store.format_memories_list(rows)}"}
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
            m_restart = (
                re.match(r"^(?:please\s+)?(?:restart|relaunch|reopen|force\s+restart|kill\s+and\s+restart)\s+(?:the\s+)?(?P<app>[a-z0-9 +_-]+?)(?:\s+app)?$", low)
                or re.match(r"^(?P<app>[a-z0-9 +_-]+?)\s+(?:restart\s+karo|restart\s+kar|band\s+karke\s+chalu\s+karo)$", low)
            )
            if m_restart:
                app_target = m_restart.group("app").strip()
                if app_target and app_target not in ("nova", "pc", "laptop", "computer", "system", "windows", "tv", "this", "it"):
                    tool_name = "pc_restart_app"
                    res = {"ok": True, "app": app_target, "message": f"[dry_run] restart {app_target}"} if dry_run else pc_controller.restart_app(app_target)

        if res is None:
            m_close = (
                re.match(r"^(?:please\s+)?(?:close|kill|force\s+close|quit|exit|band\s+karo|band\s+kar)\s+(?:the\s+)?(?P<app>.+?)(?:\s+app)?$", low)
                or re.match(r"^(?P<app>.+?)\s+(?:band\s+karo|band\s+kar|close\s+karo|close\s+kar)$", low)
            )
            if m_close:
                app_target = m_close.group("app").strip()
                if app_target and app_target not in ("nova", "yourself", "this", "window", "tab"):
                    tool_name = "pc_close_app"
                    res = {"ok": True, "message": f"[dry_run] close {app_target}", "app": app_target} if dry_run else pc_controller.close_app(app_target)

        if res is None:
            w_act = self._is_watch_control_request(text)
            if w_act is not None:
                tool_name = "screen_watch"
                if dry_run:
                    res = {"ok": True, "action": w_act, "message": f"[dry_run] screen_watch {w_act}"}
                elif w_act == "start":
                    res = screen_watcher.start()
                elif w_act == "stop":
                    res = screen_watcher.stop()
                elif w_act == "live_on":
                    res = screen_watcher.set_live_alerts(True)
                else:
                    res = screen_watcher.set_live_alerts(False)

        if res is None:
            if low in ("mini mode", "floating orb", "compact mode", "shrink nova", "mini orb", "enable mini mode"):
                tool_name = "window_mode"
                if dry_run:
                    res = {"ok": True, "mini_mode": True, "message": "[dry_run] enter mini orb mode"}
                elif self._window_mode_cb is not None:
                    res = self._window_mode_cb(True)
                else:
                    event_bus.emit("mini_mode", {"enabled": True})
                    res = {"ok": True, "mini_mode": True, "message": "Switched to Mini Orb Mode, Boss."}
            elif low in ("expand nova", "full window", "exit mini mode", "restore window", "big window", "normal mode", "disable mini mode"):
                tool_name = "window_mode"
                if dry_run:
                    res = {"ok": True, "mini_mode": False, "message": "[dry_run] exit mini orb mode"}
                elif self._window_mode_cb is not None:
                    res = self._window_mode_cb(False)
                else:
                    event_bus.emit("mini_mode", {"enabled": False})
                    res = {"ok": True, "mini_mode": False, "message": "Expanded back to full HUD, Boss."}

        if res is None:
            m_page = (
                re.match(r"^(?:please\s+)?(?:go\s+to|jump\s+to|open|show|move\s+to|scroll\s+to)\s+page(?:\s+number|\s+no\.?)?\s+(?P<pg>\d{1,5})$", low)
                or re.match(r"^(?:please\s+)?page(?:\s+number|\s+no\.?)?\s+(?P<pg>\d{1,5})(?:\s+(?:kholo|pe\s+jao|par\s+jao|open\s+karo|lagao|dikhao))?$", low)
            )
            if m_page:
                pg_num = int(m_page.group("pg"))
                tool_name = "doc_jump_to_page"
                res = {"ok": True, "page": pg_num, "message": f"[dry_run] jump to page {pg_num}"} if dry_run else jump_to_page(pg_num)

        if res is None:
            raw_find = text.strip()
            m_doc_find_explicit = (
                re.match(
                    r"^(?:please\s+)?(?:find|search(?:\s+for)?)\s+(?P<q>.+?)\s+(?:in|inside|on)\s+(?:this|the|my|open)\s+(?:pdf|doc|document|word(?:\s+doc)?|file|page)\s*[.!?]*$",
                    raw_find,
                    flags=re.IGNORECASE,
                )
                or re.match(
                    r"^(?:is\s+)?(?:pdf|doc|document|word)\s+(?:me|mein|main|pe|par)\s+(?P<q>.+?)\s+(?:dhundo|dhundho|search\s+karo|find\s+karo)\s*[.!?]*$",
                    raw_find,
                    flags=re.IGNORECASE,
                )
            )
            m_doc_find_bare = re.match(
                r"^(?:please\s+)?find\s+(?P<q>[A-Za-z0-9][A-Za-z0-9 _'-]{1,60})\s*[.!?]*$",
                raw_find,
                flags=re.IGNORECASE,
            )
            if m_doc_find_explicit:
                q_doc = m_doc_find_explicit.group("q").strip(" .!?\"'")
                tool_name = "doc_find_topic"
                if dry_run:
                    res = {"ok": True, "query": q_doc, "message": f"[dry_run] find '{q_doc}' in open doc"}
                else:
                    candidates = (nova_store.list_uploads() or {}).get("uploads") or []
                    res = find_in_document(q_doc, candidate_files=candidates)
            elif m_doc_find_bare:
                q_doc = m_doc_find_bare.group("q").strip(" .!?\"'")
                q_low_end = q_doc.lower().split()[-1]
                file_or_folder_words = {"file", "folder", "directory", "pdf", "docx", "doc", "txt", "xlsx", "csv", "pptx", "ppt", "zip", "png", "jpg", "mp4", "mp3"}
                if q_low_end not in file_or_folder_words and "." not in q_doc:
                    tool_name = "doc_find_topic"
                    if dry_run:
                        res = {"ok": True, "query": q_doc, "message": f"[dry_run] find '{q_doc}' in open doc"}
                    else:
                        candidates = (nova_store.list_uploads() or {}).get("uploads") or []
                        res = find_in_document(q_doc, candidate_files=candidates)

        if res is None:
            raw_doc = text.strip()
            m_save_last = re.match(
                r"^(?:please\s+)?(?:write|save|put|export)\s+(?:this|that|it|last\s+answer|last\s+reply)\s+(?:to|in|into)\s+(?:a\s+)?(?P<dtype>word\s+doc(?:ument)?|docx|doc|document|notepad(?:\s+file)?|text\s+file|txt\s+file)(?:\s+(?:named|called)\s+(?P<name>[^,]+?))?(?:\s+(?:on|in)\s+(?P<loc>desktop|project(?:\s+folder)?|nova))?\s*[.!?]*$",
                raw_doc,
                flags=re.IGNORECASE,
            )
            m_create_doc = re.match(
                r"^(?:please\s+)?(?:create|make|new|open)\s+(?:a\s+)?(?P<dtype>word\s+doc(?:ument)?|docx|notepad(?:\s+file)?|text\s+file|txt\s+file)(?:\s+(?:named|called)\s+(?P<name>.+?))?(?:\s+(?:with|saying|containing|about)\s+(?P<body2>.+?))?(?:\s+(?:on|in)\s+(?P<loc>desktop|project(?:\s+folder)?|nova))?\s*[.!?]*$",
                raw_doc,
                flags=re.IGNORECASE,
            )
            if m_save_last:
                dtype_raw = m_save_last.group("dtype").lower()
                dtype = "txt" if any(k in dtype_raw for k in ("notepad", "text", "txt")) else "docx"
                dname = (m_save_last.group("name") or "").strip(" .\"'")
                dloc = "project" if (m_save_last.group("loc") or "").lower().startswith(("project", "nova")) else "desktop"
                with self._req_lock:
                    content_txt = (self.last_reply_markdown or self.last_reply_text or "").strip()
                tool_name = "pc_create_document"
                if dry_run:
                    res = {"ok": True, "doc_type": dtype, "location": dloc, "message": f"[dry_run] save last reply to {dtype} on {dloc}"}
                elif not content_txt:
                    res = {"ok": False, "message": "There's no previous response to save yet, Boss."}
                else:
                    res = pc_controller.create_document(dname or "NOVA_Notes", content_txt, doc_type=dtype, location=dloc, open_after=True)
            elif m_create_doc:
                dtype_raw = m_create_doc.group("dtype").lower()
                dtype = "txt" if any(k in dtype_raw for k in ("notepad", "text", "txt")) else "docx"
                dname = (m_create_doc.group("name") or "").strip(" .\"'")
                dbody = (m_create_doc.group("body2") or "").strip()
                dloc = "project" if (m_create_doc.group("loc") or "").lower().startswith(("project", "nova")) else "desktop"
                if not dbody and not dname:
                    with self._req_lock:
                        dbody = ""
                tool_name = "pc_create_document"
                if dry_run:
                    res = {"ok": True, "doc_type": dtype, "location": dloc, "title": dname, "message": f"[dry_run] create {dtype} '{dname or 'untitled'}' on {dloc}"}
                else:
                    res = pc_controller.create_document(dname or "NOVA_Document", dbody, doc_type=dtype, location=dloc, open_after=True)

        if res is None:
            m_game = (
                re.match(r"^(?:please\s+)?(?:launch|start|open)\s+(?:the\s+)?game\s+(?P<game>.+)$", low)
                or re.match(r"^(?:please\s+)?play\s+(?P<game>.+?)\s+game$", low)
                or re.match(r"^(?:please\s+)?(?:launch|start|open)\s+(?P<game>gta\s*5|gta\s*v|gtav|grand\s+theft\s+auto\s+v|rdr\s*2|red\s+dead\s+redemption\s+2|valorant|cs2|csgo|cyberpunk(?:\s+2077)?|minecraft|fortnite|rocket\s+league|elden\s+ring|apex\s+legends|fc\s*2[45]|fifa\s*2[345])$", low)
                or re.match(r"^(?:please\s+)?play\s+(?P<game>gta\s*5|gta\s*v|gtav|grand\s+theft\s+auto\s+v|rdr\s*2|red\s+dead\s+redemption\s+2|valorant|cs2|csgo|cyberpunk(?:\s+2077)?|minecraft|fortnite|rocket\s+league|elden\s+ring|apex\s+legends|fc\s*2[45]|fifa\s*2[345])$", low)
            )
            if m_game:
                g_name = m_game.group("game").strip()
                tool_name = "pc_launch_game"
                res = {"ok": True, "game": g_name, "message": f"[dry_run] launch game {g_name}"} if dry_run else pc_controller.launch_game(g_name)

        if res is None:
            m_std_folder = re.match(r"^(?:please\s+)?(?:open|show|go\s+to)\s+(?:the\s+|my\s+)?(?P<f>desktop|downloads|download|documents|pictures|photos|videos|music|onedrive|nova\s+folder|project\s+folder|uploads|exports|captures)$", low)
            if m_std_folder:
                f_name = m_std_folder.group("f").strip()
                tool_name = "pc_find_and_open_folder"
                res = {"ok": True, "folder": f_name, "message": f"[dry_run] open standard folder {f_name}"} if dry_run else pc_controller.open_standard_folder(f_name)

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
        if not dry_run:
            with self._req_lock:
                self.last_reply_text = reply
                self.last_reply_markdown = reply_full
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
        if not dry_run:
            with self._req_lock:
                self.last_reply_text = spoken_summary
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

    def _extract_document_text(self, file_path: Path, ext: str) -> str:
        ext_low = (ext or file_path.suffix).lower()
        if ext_low == ".docx":
            try:
                import docx as _docx
            except ImportError as exc:
                event_bus.log("ERROR", "agent_router", "python-docx is missing; install python-docx to read .docx uploads", exc)
                raise RuntimeError("python-docx package is missing for .docx extraction.") from exc
            doc = _docx.Document(str(file_path))
            parts: List[str] = []
            for p in doc.paragraphs:
                txt = (p.text or "").strip()
                if txt:
                    parts.append(txt)
            for t_idx, tbl in enumerate(doc.tables, start=1):
                rows_txt = []
                for row in tbl.rows:
                    cells = [re.sub(r"\s+", " ", (c.text or "").strip()) for c in row.cells]
                    if any(cells):
                        rows_txt.append(" | ".join(cells))
                if rows_txt:
                    parts.append(f"[Table {t_idx}]\n" + "\n".join(rows_txt))
            out = "\n".join(parts)
            return out[:24000] + ("\n... [truncated]" if len(out) > 24000 else "")
        if ext_low in (".txt", ".csv"):
            out = file_path.read_text(encoding="utf-8", errors="replace")
            return out[:24000] + ("\n... [truncated]" if len(out) > 24000 else "")
        if ext_low == ".doc":
            raw = file_path.read_bytes()
            text_runs = re.findall(rb"[ -~\r\n\t]{6,}", raw)
            out = "\n".join(r.decode("ascii", errors="ignore").strip() for r in text_runs[:200])
            if out.strip():
                return out[:18000]
            return "[Legacy .doc binary format — convert to .docx or .pdf for full fidelity.]"
        return ""

    def _references_recent_upload(self, text: str) -> bool:
        low = text.lower()
        return any(
            k in low
            for k in (
                "this pdf", "that pdf", "the pdf", "my timetable", "this timetable",
                "this doc", "that doc", "this document", "that document",
                "this image", "that image", "this photo", "that photo", "this picture",
                "this file", "that file", "uploaded file", "attached file",
                "from this doc", "from this pdf", "according to my timetable",
                "is pdf", "is photo", "is image", "is file", "is document",
            )
        )

    def get_active_uploads_meta(self) -> List[Dict[str, Any]]:
        rows = nova_store.get_uploads_by_ids(self._last_attachment_ids) if self._last_attachment_ids else []
        return [
            {
                "id": int(r["id"]),
                "filename": str(r["filename"]),
                "mime_type": str(r["mime_type"]),
                "is_image": bool(r.get("is_image")),
                "url": str(r.get("url") or ""),
            }
            for r in rows
        ]

    def _emit_active_uploads(self) -> None:
        event_bus.emit("active_uploads", {"uploads": self.get_active_uploads_meta()})

    def clear_active_uploads(self) -> Dict[str, Any]:
        had = len(self._last_attachment_ids)
        self._last_attachment_ids = []
        self._emit_active_uploads()
        if had:
            return {"ok": True, "cleared": had, "message": f"Cleared {had} active attached file(s) from context, Boss."}
        return {"ok": True, "cleared": 0, "message": "No active attached files in context, Boss."}

    def _call_gemini_multimodal(self, prompt: str, attachments: List[Dict[str, Any]]) -> Tuple[str, str]:
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env.")

        contents: List[Any] = []
        text_blocks: List[str] = []
        names: List[str] = []
        inline_limit = 20 * 1024 * 1024

        for att in attachments:
            fp = Path(str(att.get("local_path") or att.get("path") or ""))
            fname = str(att.get("filename") or fp.name)
            mime = str(att.get("mime_type") or "")
            uid = int(att["id"]) if att.get("id") is not None else None
            ext = fp.suffix.lower()
            if not fp.is_file():
                event_bus.log("WARNING", "agent_router", f"Attached file missing on disk: {fp}")
                continue
            names.append(fname)
            if ext in (".png", ".jpg", ".jpeg", ".webp") or mime.startswith("image/"):
                size = fp.stat().st_size
                if size <= inline_limit:
                    contents.append(types.Part.from_bytes(data=fp.read_bytes(), mime_type=mime or "image/png"))
                else:
                    up = self.client.files.upload(file=str(fp))
                    contents.append(up)
                    uri = str(getattr(up, "uri", "") or getattr(up, "name", "") or "")
                    if uid is not None and uri:
                        nova_store.update_upload_gemini_uri(uid, uri)
            elif ext == ".pdf" or mime == "application/pdf":
                size = fp.stat().st_size
                if size <= inline_limit:
                    contents.append(types.Part.from_bytes(data=fp.read_bytes(), mime_type="application/pdf"))
                else:
                    up = self.client.files.upload(file=str(fp))
                    contents.append(up)
                    uri = str(getattr(up, "uri", "") or getattr(up, "name", "") or "")
                    if uid is not None and uri:
                        nova_store.update_upload_gemini_uri(uid, uri)
            elif ext in (".docx", ".doc", ".txt", ".csv"):
                extracted = self._extract_document_text(fp, ext)
                text_blocks.append(f"[Attached document: {fname}]\n{extracted}")
            else:
                raise RuntimeError(f"Unsupported attachment type '{ext}' for '{fname}'.")

        if not contents and not text_blocks:
            raise RuntimeError("No readable attachment data could be loaded.")

        combined_prompt = prompt
        if text_blocks:
            combined_prompt = "\n\n".join(text_blocks) + "\n\nUser request: " + prompt
        contents.append(combined_prompt)

        now_str = datetime.datetime.now().strftime("%A, %B %d, %Y %I:%M %p")
        store_memories = nova_store.format_memories_for_prompt(limit=15)
        lang_profile = LANGUAGE_PROFILES.get(self.active_language, LANGUAGE_PROFILES["english"])
        sys_inst = (
            f"{SYSTEM_INSTRUCTION}\n\n"
            f"CURRENT CONTEXT:\n"
            f"- Local Time: {now_str}\n"
            f"- ACTIVE RESPONSE LANGUAGE: {lang_profile['label']} ({lang_profile['code']})\n"
            f"- Persistent Memories (nova_data.db): {store_memories}\n"
            f"- Active attached file(s): {', '.join(names)}\n"
            f"- FILE-TO-ACTION TOOLS: When asked to save deadlines/schedule dates, call `nova_add_deadline`. "
            f"When asked to remember key details (rooms, professors, rules), call `nova_save_memory` (defaults to 5-day TTL with source='upload'; pass tier='forever' only if Boss asks to save permanently). "
            f"When asked to set reminders/alarms from events in the file, call `nova_add_reminder`. "
            f"When asked to export/save notes, Q&A banks, or flashcards locally, call `nova_export_notes`."
        )

        self._record_tool("multimodal_upload", "ok", f"Loaded {', '.join(names)[:120]}")
        low_p = prompt.lower()
        file_action_tools = [
            t for t in self._tools
            if getattr(t, "__name__", "") in ("nova_add_deadline", "nova_save_memory", "nova_add_reminder", "nova_export_notes")
        ]
        tool_map = {getattr(t, "__name__", ""): t for t in file_action_tools}
        force_tool_names: List[str] = []
        if any(k in low_p for k in ("add", "save", "track", "tracker", "insert", "log")) and any(k in low_p for k in ("deadline", "deadlines", "assignment", "assignments", "due", "exam", "exams", "submission")):
            force_tool_names.append("nova_add_deadline")
        if any(k in low_p for k in ("remember", "save", "store")) and any(k in low_p for k in ("fact", "facts", "memory", "memories", "detail", "details", "room", "professor", "rule", "rules")):
            force_tool_names.append("nova_save_memory")
        if any(k in low_p for k in ("remind", "reminder", "reminders", "alarm", "alarms", "notify")):
            force_tool_names.append("nova_add_reminder")
        if any(k in low_p for k in ("export", "save notes", "save as .txt", "save as .docx", "save as txt", "save as docx", "write to file")):
            force_tool_names.append("nova_export_notes")

        errors: List[str] = []
        for model_name in MODEL_CHAIN:
            if self._model_cooldowns.get(model_name, 0.0) > time.time():
                continue
            try:
                cfg_kwargs: Dict[str, Any] = {
                    "system_instruction": sys_inst,
                    "tools": file_action_tools,
                    "temperature": 0.2,
                }
                if force_tool_names:
                    cfg_kwargs["tool_config"] = types.ToolConfig(
                        function_calling_config=types.FunctionCallingConfig(
                            mode="ANY",
                            allowed_function_names=force_tool_names,
                        )
                    )
                    cfg_kwargs["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(disable=True)
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(**cfg_kwargs),
                )
                fcalls = list(getattr(resp, "function_calls", None) or [])
                if fcalls:
                    exec_outputs: List[str] = []
                    for fc in fcalls:
                        fn_name = str(getattr(fc, "name", "") or "")
                        fn_args = dict(getattr(fc, "args", None) or {})
                        fn = tool_map.get(fn_name)
                        if fn is not None:
                            out_json = fn(**fn_args)
                            try:
                                parsed_out = json.loads(out_json)
                                exec_outputs.append(str(parsed_out.get("message") or out_json))
                            except Exception:
                                exec_outputs.append(str(out_json))
                    if exec_outputs:
                        summary = "\n".join(f"- {line}" for line in exec_outputs)
                        spoken = exec_outputs[0] if len(exec_outputs) == 1 else f"Done, Boss — executed {len(exec_outputs)} action(s) from your file."
                        return (
                            f"Done, Boss:\n{summary}\n\n"
                            f"SPOKEN: {spoken}\n"
                            f"SUGGESTIONS: Does my week fit? | Show my deadlines | Clear files"
                        ), model_name
                txt = (resp.text or "").strip()
                if txt:
                    return txt, model_name
                raise RuntimeError(f"Model {model_name} returned empty multimodal text.")
            except Exception as exc:
                err_str = f"{type(exc).__name__}: {exc}"
                errors.append(f"{model_name} -> {err_str}")
                event_bus.log("WARNING", "agent_router", f"Multimodal call via {model_name} failed", exc)
                if any(tok in err_str for tok in ("503", "504", "429", "UNAVAILABLE", "DEADLINE", "RESOURCE_EXHAUSTED", "ReadTimeout", "Timeout")):
                    self._model_cooldowns[model_name] = time.time() + 60.0
                continue
        raise RuntimeError("All Gemini models failed for attachment: " + " | ".join(errors))

    def process_message(
        self,
        user_text: str,
        *,
        source: str = "chat",
        speak_reply: bool = True,
        dry_run_media: bool = False,
        attachment_ids: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        text = (user_text or "").strip()
        active_att_ids = [int(i) for i in (attachment_ids or []) if str(i).isdigit()]
        if not text and active_att_ids:
            text = "Summarize and describe the attached file(s)."
        if not text:
            return {"ok": False, "error": "Empty message."}

        explicit_attachments = nova_store.get_uploads_by_ids(active_att_ids) if active_att_ids else []
        att_meta_for_ui = [
            {
                "id": a["id"],
                "filename": a["filename"],
                "mime_type": a["mime_type"],
                "is_image": bool(a.get("is_image")),
                "url": a.get("url", ""),
            }
            for a in explicit_attachments
        ]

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

        if match_cancel_phrase(text):
            event_bus.emit_message("user", text, source=source, attachments=att_meta_for_ui)
            return self.cancel_active_request(source=source, speak_reply=False)

        if match_repeat_phrase(text):
            event_bus.emit_message("user", text, source=source, attachments=att_meta_for_ui)
            return self._handle_repeat_last(source=source, speak_reply=speak_reply)

        if self._is_apply_changes_request(text):
            event_bus.emit_message("user", text, source=source, attachments=att_meta_for_ui)
            return self._handle_apply_last_review(source=source, speak_reply=speak_reply)

        if self._is_do_it_followup(text) or self._is_explicit_confirm_phrase(text):
            event_bus.emit_message("user", text, source=source, attachments=att_meta_for_ui)
            is_exp = self._is_explicit_confirm_phrase(text)
            return self._execute_pending_action(source=source, speak_reply=speak_reply, explicit_confirmed=is_exp)

        if not explicit_attachments:
            mail_probe = self._is_mail_intent(text)
            if mail_probe:
                event_bus.emit_message("user", text, source=source, attachments=att_meta_for_ui)
                mail_early = self._try_mail_command(text, source=source, speak_reply=speak_reply, dry_run=dry_run_media)
                if mail_early is not None:
                    return mail_early

        if not explicit_attachments:
            diag_pf = auto_fixer.diagnose_issue(text, file_path=None)
            if diag_pf is not None and diag_pf.category in ("package", "app"):
                event_bus.emit_message("user", text, source=source, attachments=att_meta_for_ui)
                reply_md = diag_pf.format_diagnosis_markdown()
                spoken = f"{diag_pf.root_cause} Say Karo Tum if you want me to fix and verify it."
                tool = {"name": "auto_diagnose", "status": "ok", "summary": f"{diag_pf.category}: {diag_pf.root_cause[:120]}"}
                event_bus.emit_tool(tool["name"], tool["status"], tool["summary"])
                with self._req_lock:
                    self.last_reply_text = spoken
                    self.last_reply_markdown = reply_md
                msg = event_bus.emit_message(
                    "assistant",
                    reply_md,
                    spoken_text=spoken,
                    tools=[tool],
                    suggestions=["Karo Tum", "Look at my screen", "Check system stats"],
                    model="auto_fixer",
                    source=source,
                )
                if speak_reply and self.speak_fn:
                    self.speak_fn(spoken, interrupt=True)
                return {
                    "ok": True,
                    "exit": False,
                    "reply": reply_md,
                    "full_markdown": reply_md,
                    "spoken_summary": spoken,
                    "pending_fix": diag_pf.to_dict(),
                    "tools": [tool],
                    "message": msg,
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

        event_bus.emit_message("user", text, source=source, attachments=att_meta_for_ui)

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

            fast_sys = None if explicit_attachments else self.try_fast_system_dispatch(
                text,
                source=source,
                speak_reply=speak_reply,
                dry_run=dry_run_media,
            )
            if fast_sys is not None:
                return fast_sys

            fast_media = None if explicit_attachments else self.try_fast_media_dispatch(
                text,
                source=source,
                speak_reply=speak_reply,
                dry_run=dry_run_media,
            )
            if fast_media is not None:
                return fast_media

            try:
                turn_attachments = explicit_attachments
                if turn_attachments:
                    merged_ids = list(dict.fromkeys([*self._last_attachment_ids, *[int(a["id"]) for a in turn_attachments]]))
                    self._last_attachment_ids = merged_ids
                    turn_attachments = nova_store.get_uploads_by_ids(self._last_attachment_ids)
                    self._emit_active_uploads()
                elif self._last_attachment_ids:
                    turn_attachments = nova_store.get_uploads_by_ids(self._last_attachment_ids)
                    if not turn_attachments:
                        self._last_attachment_ids = []
                        self._emit_active_uploads()
                elif self._references_recent_upload(text):
                    latest = nova_store.get_latest_upload()
                    if latest and Path(str(latest.get("local_path") or latest.get("path") or "")).is_file():
                        turn_attachments = [latest]
                        self._last_attachment_ids = [int(latest["id"])]
                        self._emit_active_uploads()

                my_req_id, my_cancel_evt = self._begin_request()
                try:
                    review_kind = self._is_review_or_debug_request(text)
                    plat_task = self._is_platform_task_request(text) if not explicit_attachments else None
                    if self._is_scroll_errors_request(text) and not self._extract_explicit_local_path(text) and not explicit_attachments:
                        raw_reply, used_model = self._analyze_watched_screen(text, req_id=my_req_id, cancel_evt=my_cancel_evt)
                    elif review_kind is not None:
                        raw_reply, used_model = self._run_review_or_debug(
                            text,
                            explicit_attachments or turn_attachments,
                            review_kind,
                            req_id=my_req_id,
                            cancel_evt=my_cancel_evt,
                        )
                    elif self._is_screen_explain_request(text):
                        raw_reply, used_model = self._explain_screen(text, req_id=my_req_id, cancel_evt=my_cancel_evt)
                    elif plat_task is not None:
                        raw_reply, used_model = self._run_platform_task(text, plat_task, req_id=my_req_id, cancel_evt=my_cancel_evt)
                    elif self._is_code_request(text) and not turn_attachments:
                        raw_reply, used_model = self._call_gemini_code(text, req_id=my_req_id, cancel_evt=my_cancel_evt)
                    elif turn_attachments and not self._needs_live_grounding(text):
                        raw_reply, used_model = self._call_gemini_multimodal(text, turn_attachments)
                    elif self._is_self_knowledge_question(text):
                        sk = self._answer_self_knowledge(text)
                        raw_reply = f"`[LOCAL SELF-KNOWLEDGE]`\n\n{sk['full_text']}\n\nSPOKEN: {sk['direct_answer']}"
                        used_model = "local_self_knowledge"
                    elif self._needs_live_grounding(text) or (is_local_compose_only() and self._is_factual_qa(text)):
                        raw_reply, used_model = self._call_gemini_grounded(text, req_id=my_req_id, cancel_evt=my_cancel_evt)
                    else:
                        raw_reply, used_model = self._call_gemini_with_fallback(text, req_id=my_req_id, cancel_evt=my_cancel_evt)
                finally:
                    self._finish_request(my_req_id)

                if used_model == "cancelled" or self._is_request_stale(my_req_id, my_cancel_evt):
                    event_bus.log("INFO", "agent_router", f"Discarded cancelled/stale response (req_id={my_req_id}).")
                    return {
                        "ok": False,
                        "cancelled": True,
                        "exit": False,
                        "spoken_summary": "",
                        "full_markdown": "",
                        "reply": "",
                        "model": "cancelled",
                        "tools": [],
                        "actions": [],
                        "suggestions": [],
                    }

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

                created_files = any(t["name"] in ("create_file", "patch_file", "read_workspace_file", "save_generated_code") for t in tools_used)
                if not created_files:
                    for block in extract_code_blocks(clean_reply):
                        event_bus.emit_code(
                            title=block["title"],
                            language=block["language"],
                            code=block["code"],
                            saved=False,
                        )

                detected_action = self._extract_actionable_os_suggestion(clean_reply)
                with self._req_lock:
                    self.last_reply_text = spoken
                    self.last_reply_markdown = clean_reply
                    if detected_action is not None:
                        self._last_pending_action = detected_action
                if detected_action is not None:
                    auto_fixer.save_pending_from_app_issue(
                        detected_action["app"],
                        detected_action["description"],
                        action=detected_action["action"],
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
                if self._is_request_stale(locals().get("my_req_id"), locals().get("my_cancel_evt")):
                    event_bus.log("INFO", "agent_router", "Suppressed error from cancelled request.")
                    return {
                        "ok": False,
                        "cancelled": True,
                        "exit": False,
                        "spoken_summary": "",
                        "full_markdown": "",
                        "reply": "",
                        "model": "cancelled",
                        "tools": [],
                        "actions": [],
                        "suggestions": [],
                    }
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

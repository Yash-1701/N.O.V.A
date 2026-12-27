from __future__ import annotations

import csv
import datetime
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from local_checks import run_all_local
from nova_events import event_bus
from pc_controller import find_start_app_id

try:
    import docx as _docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt, RGBColor
except Exception:
    _docx = None

try:
    import openpyxl as _openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
except Exception:
    _openpyxl = None

BASE_DIR = Path(__file__).resolve().parent
DESKTOP_DIR = Path(os.environ.get("USERPROFILE", "")) / "Desktop"
if not DESKTOP_DIR.exists():
    DESKTOP_DIR = BASE_DIR / "exports"
DESKTOP_DIR.mkdir(parents=True, exist_ok=True)

_SHORTCUT_CACHE: Dict[str, str] = {}

PLATFORM_SPECS: Dict[str, Dict[str, Any]] = {
    "antigravity": {
        "label": "Google Antigravity",
        "kind": "ide",
        "aliases": ("google antigravity", "antigravity", "agy"),
        "exes": ("antigravity.exe", "Antigravity.exe", "Antigravity IDE.exe", "antigravity"),
        "paths": (
            r"%LOCALAPPDATA%\Programs\Antigravity\Antigravity.exe",
            r"%ProgramFiles%\Antigravity\Antigravity.exe",
            r"%LOCALAPPDATA%\Google\Antigravity\Antigravity.exe",
        ),
        "lnk_terms": ("antigravity",),
    },
    "android_studio": {
        "label": "Android Studio",
        "kind": "ide",
        "aliases": ("android studio", "androidstudio"),
        "exes": ("studio64.exe", "studio.exe"),
        "paths": (
            r"%ProgramFiles%\Android\Android Studio\bin\studio64.exe",
            r"%ProgramFiles(x86)%\Android\Android Studio\bin\studio64.exe",
            r"%LOCALAPPDATA%\Programs\Android Studio\bin\studio64.exe",
        ),
        "lnk_terms": ("android studio",),
    },
    "vscode": {
        "label": "VS Code",
        "kind": "ide",
        "aliases": ("visual studio code", "vs code", "vscode"),
        "exes": ("code", "code.exe", "Code.exe"),
        "paths": (
            r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",
            r"%ProgramFiles%\Microsoft VS Code\Code.exe",
        ),
        "lnk_terms": ("visual studio code", "vs code"),
    },
    "word": {
        "label": "Microsoft Word",
        "kind": "office",
        "aliases": ("microsoft word", "ms word", "word", "docx"),
        "exes": ("WINWORD.EXE", "winword.exe"),
        "paths": (
            r"%ProgramFiles%\Microsoft Office\root\Office16\WINWORD.EXE",
            r"%ProgramFiles(x86)%\Microsoft Office\root\Office16\WINWORD.EXE",
            r"%ProgramFiles%\Microsoft Office\Office15\WINWORD.EXE",
        ),
        "lnk_terms": ("word",),
    },
    "excel": {
        "label": "Microsoft Excel",
        "kind": "office",
        "aliases": ("microsoft excel", "ms excel", "excel", "xlsx", "spreadsheet"),
        "exes": ("EXCEL.EXE", "excel.exe"),
        "paths": (
            r"%ProgramFiles%\Microsoft Office\root\Office16\EXCEL.EXE",
            r"%ProgramFiles(x86)%\Microsoft Office\root\Office16\EXCEL.EXE",
            r"%ProgramFiles%\Microsoft Office\Office15\EXCEL.EXE",
        ),
        "lnk_terms": ("excel",),
    },
    "notepad": {
        "label": "Notepad",
        "kind": "office",
        "aliases": ("notepad",),
        "exes": ("notepad.exe",),
        "paths": (r"C:\Windows\System32\notepad.exe",),
        "lnk_terms": ("notepad",),
    },
    "tally": {
        "label": "Tally",
        "kind": "accounting",
        "aliases": ("tallyprime", "tally prime", "tally erp", "tally.erp9", "tally"),
        "exes": ("tally.exe", "TallyPrime.exe"),
        "paths": (
            r"C:\Program Files\TallyPrime\tally.exe",
            r"C:\Program Files\Tally.ERP9\tally.exe",
            r"C:\TallyPrime\tally.exe",
            r"C:\Tally.ERP9\tally.exe",
            r"D:\TallyPrime\tally.exe",
        ),
        "lnk_terms": ("tally",),
    },
}

_PROG_LANG_RE = re.compile(
    r"(?<!\w)(?:python|java|javascript|js|typescript|ts|c\+\+|cpp|c#|csharp|kotlin|dart|flutter|go|golang|rust|php|ruby|swift|sql|mysql|postgres|sqlite|html|css|react|next\.js|node(?:\.js)?|bash|shell|powershell|flask|fastapi|django|streamlit|tkinter|pygame)(?!\w)",
    re.IGNORECASE,
)

_MEDIA_SCRIPT_RE = re.compile(
    r"\b(?:youtube|yt|movie|film|short\s*film|video|reel|shorts?|podcast|play|stage|drama|theatre|skit|commercial|ad\s+script|screenplay|monologue|dialogue|story\s+script)\b",
    re.IGNORECASE,
)

_WORD_DOC_RE = re.compile(
    r"\b(?:stories|story|paragraphs?|essays?|scripts?|screenplays?|resumes?|cv|cover\s+letters?|reports?|sop|sops|assignments?|theory|proposals?|thesis|dissertation|research\s+papers?|articles?|blogs?|chapters?|books?|handbooks?|manuals?|whitepapers?|letters?|speeches|case\s+stud(?:y|ies)|documentation|project\s+report)\b",
    re.IGNORECASE,
)

_EXCEL_DOC_RE = re.compile(
    r"\b(?:balance\s+sheets?|p\s*&\s*l|profit\s+(?:and|&)\s+loss|income\s+statements?|cash\s*flows?|budgets?|expenses?\s+(?:sheet|tracker|table|log|report)?|trackers?|schedules?|timetables?|invoices?|ledgers?|financial\s+statements?|spreadsheets?|sheets?|attendance\s+sheet|salary\s+sheet|payroll)\b",
    re.IGNORECASE,
)

_CREATE_VERB_RE = re.compile(
    r"\b(?:write|create|make|build|generate|draft|prepare|design|export|develop|code|compose|banao|bana\s+do|likh|likho|likh\s+do|likh\s+ke|ready\s+karo|tayyar\s+karo|taiyaar\s+karo|save\s+karo)\b",
    re.IGNORECASE,
)

def _sanitize_filename(raw_name: str, default_stem: str, ext: str) -> str:
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    base = Path(raw_name or default_stem).stem
    stem = re.sub(r'[<>:"/\\|?*]+', "_", base)
    stem = re.sub(r"\s+", "_", stem).strip(" ._") or default_stem
    return f"{stem[:68]}{clean_ext}"

def _sanitize_folder_name(raw_name: str, default_name: str = "NOVA_Project") -> str:
    stem = re.sub(r'[<>:"/\\|?*]+', "_", str(raw_name or default_name))
    stem = re.sub(r"\s+", "_", stem).strip(" ._") or default_name
    return stem[:64]

def _prepare_output_path(filename: str, default_stem: str, ext: str, output_dir: Optional[Path] = None) -> Tuple[Path, str]:
    target_dir = (output_dir or DESKTOP_DIR).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _sanitize_filename(filename, default_stem, ext)
    target = target_dir / safe_name
    backup_path = ""
    if target.is_file():
        bak = target.with_suffix(target.suffix + ".bak")
        shutil.copy2(str(target), str(bak))
        backup_path = str(bak)
    return target, backup_path

def _resolve_shortcut_target(lnk_path: str) -> str:
    if sys.platform != "win32" or not lnk_path.lower().endswith(".lnk"):
        return ""
    if lnk_path in _SHORTCUT_CACHE:
        return _SHORTCUT_CACHE[lnk_path]
    safe = lnk_path.replace("'", "''")
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{safe}'); Write-Output $s.TargetPath",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        out = (proc.stdout or "").strip()
        if out and Path(out).is_file():
            _SHORTCUT_CACHE[lnk_path] = out
            return out
    except Exception:
        pass
    _SHORTCUT_CACHE[lnk_path] = ""
    return ""

def discover_platform(platform_key: str) -> Dict[str, Any]:
    spec = PLATFORM_SPECS.get(platform_key)
    if not spec:
        return {"key": platform_key, "label": platform_key, "found": False, "path": "", "method": "unknown"}

    for tpl in spec.get("paths", ()):
        expanded = os.path.expandvars(tpl)
        if expanded and Path(expanded).is_file():
            return {"key": platform_key, "label": spec["label"], "found": True, "path": expanded, "method": "known_path"}

    for exe in spec.get("exes", ()):
        found = shutil.which(exe)
        if found:
            return {"key": platform_key, "label": spec["label"], "found": True, "path": found, "method": "path_which"}

    if sys.platform == "win32":
        shortcut_roots = [
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            DESKTOP_DIR,
        ]
        terms = tuple(t.lower() for t in spec.get("lnk_terms", (platform_key,)))
        for root in shortcut_roots:
            if not root.exists():
                continue
            try:
                for lnk in root.rglob("*.lnk"):
                    nm = lnk.stem.lower()
                    if any(t in nm for t in terms) and "uninstall" not in nm:
                        return {"key": platform_key, "label": spec["label"], "found": True, "path": str(lnk), "method": "shortcut"}
            except Exception:
                continue

        app_hit = find_start_app_id(spec["label"])
        if app_hit:
            hit_name = str(app_hit.get("name") or "").lower()
            hit_id = str(app_hit.get("app_id") or "").lower()
            if any(t in hit_name for t in terms) and "uninstall" not in hit_name and "uninstall" not in hit_id:
                return {
                    "key": platform_key,
                    "label": spec["label"],
                    "found": True,
                    "path": f"shell:AppsFolder\\{app_hit['app_id']}",
                    "method": "start_apps",
                }

    return {"key": platform_key, "label": spec["label"], "found": False, "path": "", "method": "not_found"}

def list_all_platforms_status() -> List[Dict[str, Any]]:
    return [discover_platform(k) for k in PLATFORM_SPECS]

def launch_platform(platform_key: str, target_path: Optional[Path] = None) -> Dict[str, Any]:
    info = discover_platform(platform_key)
    label = info["label"]
    if sys.platform != "win32":
        return {"ok": False, "launched": False, "platform": label, "message": "Desktop launch only supported on Windows."}

    if info["found"]:
        path_str = info["path"]
        try:
            exe_to_use = path_str
            if path_str.lower().endswith(".lnk") and target_path is not None and target_path.exists():
                resolved = _resolve_shortcut_target(path_str)
                if resolved:
                    exe_to_use = resolved
            if info["method"] == "start_apps":
                subprocess.Popen(["explorer.exe", path_str])
            elif target_path is not None and target_path.exists() and exe_to_use.lower().endswith((".exe", ".cmd", ".bat")):
                subprocess.Popen([exe_to_use, str(target_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif exe_to_use.lower().endswith(".lnk"):
                os.startfile(exe_to_use)
            else:
                subprocess.Popen([exe_to_use], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            event_bus.log("INFO", "platform_executor", f"Launched {label} ({info['method']}: {exe_to_use})")
            return {"ok": True, "launched": True, "platform": label, "path": exe_to_use, "method": info["method"], "message": f"Opened {label}."}
        except Exception as exc:
            event_bus.log("WARNING", "platform_executor", f"Failed launching {label} ({path_str}): {exc}")

    if target_path is not None and target_path.exists():
        try:
            os.startfile(str(target_path))
            return {"ok": True, "launched": True, "platform": label, "path": str(target_path), "method": "os_startfile", "message": f"Opened {target_path.name} with system default app."}
        except Exception as exc:
            return {"ok": False, "launched": False, "platform": label, "error": str(exc), "message": f"Couldn't open {target_path.name}: {exc}"}

    return {"ok": False, "launched": False, "platform": label, "error": "not_installed", "message": f"{label} is not installed or could not be found on this PC, Boss."}

def estimate_target_pages(text: str) -> int:
    low = (text or "").lower()
    m_range = re.search(r"\b(\d{1,2})\s*(?:-|to)\s*(\d{1,2})\s*(?:pages?|pgs?|panne|panna)\b", low)
    if m_range:
        return max(1, min(40, int(m_range.group(2))))
    m_pg = re.search(r"\b(\d{1,2})\s*-?\s*(?:pages?|pgs?|page\s+long|panne|panna)\b", low)
    if m_pg:
        return max(1, min(40, int(m_pg.group(1))))
    m_words = re.search(r"\b(\d{3,5})\s*-?\s*words?\b", low)
    if m_words:
        return max(1, min(40, round(int(m_words.group(1)) / 425)))
    return 0

def detect_platform_from_text(text: str) -> Optional[str]:
    low = (text or "").lower()
    for key in ("antigravity", "android_studio", "vscode", "word", "excel", "tally", "notepad"):
        for alias in PLATFORM_SPECS[key]["aliases"]:
            if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", low):
                return key
    if re.search(r"\b(?:assignment|essay|report|resume|sop|screenplay)\b", low) and "excel" not in low and "sheet" not in low:
        return "word"
    if re.search(r"\b(?:balance\s+sheet|p&l|profit\s+and\s+loss|sheet|table|budget|expenses?|tracker|invoice)\b", low):
        if not _PROG_LANG_RE.search(low):
            return "excel"
    return None

def classify_creation_task(text: str) -> Optional[Dict[str, Any]]:
    raw = (text or "").strip()
    low = re.sub(r"\s+", " ", raw.lower()).strip(" .!?")
    if not low:
        return None

    if low.startswith((
        "what is ", "what's ", "who is ", "when is ", "where is ", "why is ",
        "how many ", "how do ", "how does ", "explain ", "define ",
    )) and not _CREATE_VERB_RE.search(low):
        return None

    if low.startswith((
        "open ", "close ", "launch ", "restart ", "kill ", "play ", "watch ",
        "find ", "search ", "go to page", "jump to page", "turn on", "turn off",
        "toggle ", "volume ", "mute ", "unmute ", "stop ", "pause ", "resume ",
        "skip ", "next ", "cancel", "repeat",
        "debug ", "fix ", "review ", "audit ", "check ", "watch my screen",
    )):
        if not any(k in low for k in ("template", "sheet", "assignment", "save", "ready karo", "banao", "likh", "desktop", "balance sheet", "project")):
            return None

    has_create = bool(_CREATE_VERB_RE.search(low))
    if not has_create:
        if any(k in low for k in ("balance sheet", "assignment", "entry template", "excel sheet", "word doc", "notepad file")):
            has_create = True
        else:
            return None

    if re.search(r"\b(?:remember|remind|alarm|timer|playlist|song|gaana|movie|series|video)\b", low) and not _WORD_DOC_RE.search(low) and "script" not in low:
        return None

    explicit_plat: Optional[str] = None
    for key in ("antigravity", "android_studio", "vscode", "word", "excel", "tally", "notepad"):
        for alias in PLATFORM_SPECS[key]["aliases"]:
            if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", low):
                explicit_plat = key
                break
        if explicit_plat:
            break

    pages = estimate_target_pages(low)
    has_prog = bool(_PROG_LANG_RE.search(low))
    is_media_script = bool(_MEDIA_SCRIPT_RE.search(low)) and "script" in low
    if re.search(r"\b(?:script|screenplay)\b", low) and not has_prog and not any(k in low for k in ("automation", "scraper", "scraping", "bot", "shell", "bash")):
        is_media_script = True
    is_balance_sheet = bool(re.search(r"\bbalance\s+sheet\b", low))
    is_pl = bool(re.search(r"\b(?:p\s*&\s*l|profit\s+(?:and|&)\s+loss|income\s+statement)\b", low))
    is_project = bool(re.search(r"\b(?:multi[- ]?file|full[- ]?stack|project|fully\s+functional|complete\s+app|web\s+app|desktop\s+app|dashboard)\b", low))

    if explicit_plat == "notepad":
        return {"platform_key": "notepad", "subtype": "note", "target_pages": 1, "is_script": False, "is_balance_sheet": False, "is_project": False, "explicit": True}

    if explicit_plat == "tally":
        return {"platform_key": "tally", "subtype": "tally_template", "target_pages": 1, "is_script": False, "is_balance_sheet": False, "is_project": False, "explicit": True}

    if explicit_plat in ("antigravity", "android_studio", "vscode"):
        return {"platform_key": explicit_plat, "subtype": "code", "target_pages": 0, "is_script": False, "is_balance_sheet": False, "is_project": is_project, "explicit": True}

    if explicit_plat == "excel":
        return {"platform_key": "excel", "subtype": "balance_sheet" if is_balance_sheet else ("pnl" if is_pl else "sheet"), "target_pages": 0, "is_script": False, "is_balance_sheet": is_balance_sheet, "is_project": False, "explicit": True}

    if explicit_plat == "word":
        return {"platform_key": "word", "subtype": "script" if is_media_script else ("long_doc" if pages > 3 else "doc"), "target_pages": pages or (2 if not is_media_script else 3), "is_script": is_media_script, "is_balance_sheet": False, "is_project": False, "explicit": True}

    if is_media_script:
        return {"platform_key": "word", "subtype": "script", "target_pages": pages or 3, "is_script": True, "is_balance_sheet": False, "is_project": False, "explicit": False}

    if has_prog and re.search(r"\b(?:code|script|app|application|program|tool|tracker|calculator|bot|api|website|web\s+app|game|project|cli|server|dashboard|gui|script|function|class|module|system|converter|manager|scraper|parser|clone)\b", low):
        return {"platform_key": "antigravity", "subtype": "code", "target_pages": 0, "is_script": False, "is_balance_sheet": False, "is_project": is_project, "explicit": False}

    if is_balance_sheet or is_pl or _EXCEL_DOC_RE.search(low):
        return {"platform_key": "excel", "subtype": "balance_sheet" if is_balance_sheet else ("pnl" if is_pl else "sheet"), "target_pages": 0, "is_script": False, "is_balance_sheet": is_balance_sheet, "is_project": False, "explicit": False}

    if _WORD_DOC_RE.search(low) or pages >= 2:
        return {"platform_key": "word", "subtype": "long_doc" if pages > 3 else "doc", "target_pages": pages or 2, "is_script": False, "is_balance_sheet": False, "is_project": False, "explicit": False}

    return None

def _add_inline_runs(paragraph: Any, text: str) -> None:
    parts = re.split(r"(\*\*[^*]+\*\*)", text)
    for part in parts:
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            run = paragraph.add_run(part[2:-2])
            run.bold = True
        else:
            paragraph.add_run(part)

def _cleanup_new_pycache(parent_dir: Path, existed_before: bool) -> None:
    if existed_before:
        return
    pc = parent_dir / "__pycache__"
    if pc.is_dir():
        try:
            shutil.rmtree(str(pc), ignore_errors=True)
        except Exception:
            pass

def _render_markdown_into_doc(doc: Any, markdown_body: str, is_script: bool = False) -> None:
    lines = (markdown_body or "").splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        if not ln:
            i += 1
            continue
        if ln in ("---", "***", "___"):
            i += 1
            continue
        if ln.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            headers = [c.strip() for c in ln.strip("|").split("|")]
            rows: List[List[str]] = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
            tbl.style = "Table Grid"
            for c_idx, h in enumerate(headers):
                cell = tbl.rows[0].cells[c_idx]
                cell.text = h
                for run in cell.paragraphs[0].runs:
                    run.bold = True
            for r_idx, r_data in enumerate(rows, start=1):
                for c_idx in range(len(headers)):
                    val = r_data[c_idx] if c_idx < len(r_data) else ""
                    tbl.rows[r_idx].cells[c_idx].text = val
            spacer = doc.add_paragraph()
            spacer.paragraph_format.space_after = Pt(4)
            continue

        m_q = re.match(r"^>\s*(.+)$", ln)
        if m_q:
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.35)
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(6)
            p.paragraph_format.line_spacing = 1.15
            r_bar = p.add_run("▎ ")
            r_bar.bold = True
            r_bar.font.color.rgb = RGBColor(14, 116, 144)
            _add_inline_runs(p, m_q.group(1).strip())
            i += 1
            continue

        m_h = re.match(r"^(#{1,3})\s+(.+)$", ln)
        if m_h:
            lvl = min(3, len(m_h.group(1)))
            doc.add_heading(m_h.group(2).strip(), level=lvl)
            i += 1
            continue

        if is_script:
            if re.match(r"^(?:INT\.|EXT\.|SCENE\s+\d+|ACT\s+\d+|HOOK\b|INTRO\b|OUTRO\b|SEGMENT\s+\d+|CONCLUSION\b|CHAPTER\s+\d+)", ln, re.IGNORECASE):
                p = doc.add_paragraph()
                p.paragraph_format.space_before = Pt(10)
                p.paragraph_format.space_after = Pt(4)
                r = p.add_run(ln.strip("*# ").upper())
                r.bold = True
                r.font.size = Pt(12)
                r.font.color.rgb = RGBColor(14, 116, 144)
                i += 1
                continue
            if re.match(r"^\[[^\]]+\]$", ln) or re.match(r"^\([^\)]+\)$", ln):
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Inches(0.25)
                p.paragraph_format.space_after = Pt(4)
                r = p.add_run(ln)
                r.italic = True
                r.font.color.rgb = RGBColor(71, 85, 105)
                i += 1
                continue
            m_cue = re.match(r"^\*{0,2}([A-Z][A-Z0-9\s().'-]{1,28})\*{0,2}:\s*(.*)$", ln)
            if m_cue:
                cue_name = m_cue.group(1).strip()
                dialogue = m_cue.group(2).strip()
                p = doc.add_paragraph()
                p.paragraph_format.space_before = Pt(6)
                p.paragraph_format.space_after = Pt(2)
                p.paragraph_format.left_indent = Inches(0.4)
                r_name = p.add_run(cue_name)
                r_name.bold = True
                r_name.font.color.rgb = RGBColor(15, 23, 42)
                if dialogue:
                    p_d = doc.add_paragraph()
                    p_d.paragraph_format.left_indent = Inches(0.65)
                    p_d.paragraph_format.space_after = Pt(6)
                    p_d.paragraph_format.line_spacing = 1.15
                    _add_inline_runs(p_d, dialogue)
                i += 1
                continue

        m_b = re.match(r"^[-*•]\s+(.+)$", ln)
        if m_b:
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.line_spacing = 1.15
            _add_inline_runs(p, m_b.group(1).strip())
            i += 1
            continue

        m_n = re.match(r"^\d+\.\s+(.+)$", ln)
        if m_n:
            p = doc.add_paragraph(style="List Number")
            p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.line_spacing = 1.15
            _add_inline_runs(p, m_n.group(1).strip())
            i += 1
            continue

        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.line_spacing = 1.15
        _add_inline_runs(p, ln)
        i += 1

def build_code_file(
    filename: str,
    code: str,
    *,
    platform_key: str = "antigravity",
    output_dir: Optional[Path] = None,
    launch: bool = False,
    pipeline_tag: str = "",
    summary: str = "",
) -> Dict[str, Any]:
    return build_code_project(
        project_name=Path(filename or "nova_script").stem,
        files=[{"path": filename or "nova_script.py", "content": code}],
        platform_key=platform_key,
        output_dir=output_dir,
        force_folder=False,
        launch=launch,
        pipeline_tag=pipeline_tag,
        summary=summary,
    )

def build_code_project(
    project_name: str,
    files: List[Dict[str, str]],
    *,
    platform_key: str = "antigravity",
    output_dir: Optional[Path] = None,
    force_folder: bool = False,
    launch: bool = True,
    pipeline_tag: str = "",
    summary: str = "",
) -> Dict[str, Any]:
    if not files:
        return {"ok": False, "error": "no_files", "message": "No code files were generated, Boss."}
    base_dir = (output_dir or DESKTOP_DIR).resolve()
    base_dir.mkdir(parents=True, exist_ok=True)
    use_folder = force_folder or len(files) > 1
    if use_folder:
        proj_dir = base_dir / _sanitize_folder_name(project_name, "NOVA_Project")
        proj_dir.mkdir(parents=True, exist_ok=True)
    else:
        proj_dir = base_dir

    existed_pycache = (proj_dir / "__pycache__").exists()
    written_paths: List[Path] = []
    backups: List[str] = []
    total_issues = 0
    total_lines = 0
    tools_seen: List[str] = []

    for f_entry in files:
        raw_rel = str(f_entry.get("path") or "main.py").replace("\\", "/").lstrip("/")
        if use_folder:
            safe_parts = [re.sub(r'[<>:"|?*]+', "_", p).strip(" .") for p in raw_rel.split("/") if p and p not in (".", "..")]
            rel_path = Path(*safe_parts) if safe_parts else Path("main.py")
            target = (proj_dir / rel_path).resolve()
            if proj_dir.resolve() not in target.parents and target != proj_dir.resolve():
                target = proj_dir / _sanitize_filename(rel_path.name, "main", rel_path.suffix or ".py")
            target.parent.mkdir(parents=True, exist_ok=True)
            bak = ""
            if target.is_file():
                b_path = target.with_suffix(target.suffix + ".bak")
                shutil.copy2(str(target), str(b_path))
                bak = str(b_path)
        else:
            ext = Path(raw_rel).suffix or ".py"
            target, bak = _prepare_output_path(raw_rel, "nova_script", ext, output_dir=proj_dir)

        content = str(f_entry.get("content") or "").rstrip() + "\n"
        target.write_text(content, encoding="utf-8")
        written_paths.append(target)
        total_lines += len(content.splitlines())
        if bak:
            backups.append(bak)

        local_res = run_all_local("code", target)
        total_issues += len(local_res.report.issues)
        for t in local_res.report.tools_run:
            if t not in tools_seen:
                tools_seen.append(t)

    _cleanup_new_pycache(proj_dir, existed_pycache)

    primary = written_paths[0]
    launch_target = proj_dir if use_folder else primary
    p_label = PLATFORM_SPECS.get(platform_key, {}).get("label", platform_key)
    launch_res = launch_platform(platform_key, launch_target) if launch else {"launched": False, "platform": p_label}

    file_stat = f"{len(written_paths)} file{'s' if len(written_paths) != 1 else ''}"
    stats_label = f"{file_stat} • {total_lines} lines • {total_issues} local issue{'s' if total_issues != 1 else ''}"
    msg = summary or (
        f"Saved project '{proj_dir.name}' ({file_stat}) to {base_dir} for {p_label}."
        if use_folder
        else f"Saved '{primary.name}' to {base_dir} for {p_label}."
    )
    if launch and not launch_res.get("launched"):
        msg += f" ({launch_res.get('message')})"

    return {
        "ok": True,
        "platform_key": platform_key,
        "platform_label": p_label,
        "file_path": str(primary),
        "project_dir": str(proj_dir) if use_folder else "",
        "folder_path": str(proj_dir),
        "filename": proj_dir.name if use_folder else primary.name,
        "files_list": [str(p) for p in written_paths],
        "files_count": len(written_paths),
        "total_lines": total_lines,
        "backup_path": backups[0] if backups else "",
        "bytes": sum(p.stat().st_size for p in written_paths),
        "launched": bool(launch_res.get("launched")),
        "local_issues": total_issues,
        "local_tools": tools_seen,
        "pipeline_tag": pipeline_tag,
        "stats_label": stats_label,
        "summary": msg,
        "message": msg,
    }

def build_docx_file(
    title: str,
    markdown_body: str = "",
    *,
    chapters: Optional[List[Dict[str, str]]] = None,
    subtitle: str = "",
    filename: str = "",
    output_dir: Optional[Path] = None,
    launch: bool = False,
    is_script: bool = False,
    target_pages: int = 0,
    add_title_page: Optional[bool] = None,
    pipeline_tag: str = "",
    summary: str = "",
) -> Dict[str, Any]:
    if _docx is None:
        return {"ok": False, "error": "python-docx missing", "message": "python-docx package is required to build Word documents, Boss."}

    target, bak = _prepare_output_path(filename or title or "document", "NOVA_Document", ".docx", output_dir=output_dir)
    doc = _docx.Document()

    for section in doc.sections:
        section.top_margin = Inches(0.8)
        section.bottom_margin = Inches(0.8)
        section.left_margin = Inches(0.85)
        section.right_margin = Inches(0.85)

    try:
        normal_style = doc.styles["Normal"]
        normal_style.font.name = "Calibri"
        normal_style.font.size = Pt(11)
    except Exception:
        pass

    clean_title = (title or target.stem.replace("_", " ")).strip()
    has_chapters = bool(chapters and len(chapters) > 0)
    use_title_page = add_title_page if add_title_page is not None else (has_chapters or target_pages >= 3 or is_script)

    if use_title_page:
        for _ in range(5):
            doc.add_paragraph()
        tp = doc.add_paragraph()
        tp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_title = tp.add_run(clean_title)
        r_title.bold = True
        r_title.font.size = Pt(26)
        r_title.font.color.rgb = RGBColor(14, 116, 144)

        sub_txt = subtitle or ("Production Script" if is_script else "Comprehensive Document")
        sp = doc.add_paragraph()
        sp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        sp.paragraph_format.space_before = Pt(8)
        r_sub = sp.add_run(sub_txt)
        r_sub.font.size = Pt(14)
        r_sub.italic = True
        r_sub.font.color.rgb = RGBColor(71, 85, 105)

        mp = doc.add_paragraph()
        mp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        mp.paragraph_format.space_before = Pt(48)
        today_str = datetime.date.today().strftime("%B %d, %Y")
        r_meta = mp.add_run(f"Prepared by N.O.V.A.\n{today_str}")
        r_meta.font.size = Pt(11)
        r_meta.font.color.rgb = RGBColor(100, 116, 139)

        doc.add_page_break()
    elif clean_title:
        doc.add_heading(clean_title, level=0)

    total_words = 0
    chapters_count = 0

    if has_chapters and chapters:
        chapters_count = len(chapters)
        if chapters_count >= 2 and not is_script:
            doc.add_heading("Table of Contents", level=1)
            for idx, ch in enumerate(chapters, start=1):
                c_title = str(ch.get("title") or f"Section {idx}").strip()
                p_toc = doc.add_paragraph()
                p_toc.paragraph_format.space_after = Pt(4)
                r_num = p_toc.add_run(f"{idx}.  ")
                r_num.bold = True
                p_toc.add_run(c_title)
            doc.add_page_break()

        for idx, ch in enumerate(chapters, start=1):
            c_title = str(ch.get("title") or f"Section {idx}").strip()
            c_body = str(ch.get("content") or "").strip()
            if idx > 1 and not is_script:
                doc.add_page_break()
            if not re.match(rf"^#\s+{re.escape(c_title[:16])}", c_body, re.IGNORECASE):
                doc.add_heading(f"{idx}. {c_title}" if not is_script else c_title, level=1)
            _render_markdown_into_doc(doc, c_body, is_script=is_script)
            total_words += len((c_title + " " + c_body).split())
    else:
        _render_markdown_into_doc(doc, markdown_body, is_script=is_script)
        total_words += len((markdown_body or "").split())
        chapters_count = max(1, len(re.findall(r"(?m)^#{1,2}\s+", markdown_body or "")))

    doc.save(str(target))
    local_res = run_all_local("doc", target)
    launch_res = launch_platform("word", target) if launch else {"launched": False}
    pages_est = max(1, round(total_words / 400)) + (1 if use_title_page else 0)
    kind_lbl = "Script" if is_script else f"{pages_est} page{'s' if pages_est != 1 else ''}"
    stats_label = f"{kind_lbl} • ~{total_words:,} words • {chapters_count} section{'s' if chapters_count != 1 else ''}"
    msg = summary or f"Saved Word document '{target.name}' to {target.parent} ({stats_label})."
    return {
        "ok": True,
        "platform_key": "word",
        "platform_label": "Microsoft Word",
        "file_path": str(target),
        "folder_path": str(target.parent),
        "filename": target.name,
        "backup_path": bak,
        "bytes": target.stat().st_size,
        "words_count": total_words,
        "pages_est": pages_est,
        "chapters_count": chapters_count,
        "is_script": is_script,
        "launched": bool(launch_res.get("launched")),
        "local_issues": len(local_res.report.issues),
        "pipeline_tag": pipeline_tag,
        "stats_label": stats_label,
        "summary": msg,
        "message": msg,
    }

def build_xlsx_file(
    title: str,
    headers: List[str],
    rows: List[List[Any]],
    *,
    summary_formulas: Optional[List[Dict[str, Any]]] = None,
    currency_cols: Optional[List[int]] = None,
    filename: str = "",
    output_dir: Optional[Path] = None,
    launch: bool = False,
    platform_key: str = "excel",
    pipeline_tag: str = "",
    summary: str = "",
) -> Dict[str, Any]:
    if _openpyxl is None:
        return {"ok": False, "error": "openpyxl missing", "message": "openpyxl package is required to build Excel workbooks, Boss."}
    target, bak = _prepare_output_path(filename or title or "spreadsheet", "NOVA_Sheet", ".xlsx", output_dir=output_dir)
    wb = _openpyxl.Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\\/*?:\[\]]", " ", (title or "Sheet1")).strip()[:31] or "Sheet1"

    header_fill = PatternFill(start_color="0E7490", end_color="0E7490", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    total_fill = PatternFill(start_color="E0F2FE", end_color="E0F2FE", fill_type="solid")
    total_font = Font(bold=True, size=11)
    thin = Side(border_style="thin", color="94A3B8")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    cols = list(headers) if headers else ["Column 1"]
    curr_set = set(currency_cols or [])
    for c_idx, h in enumerate(cols, start=1):
        cell = ws.cell(row=1, column=c_idx, value=str(h))
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    data_end_row = 1
    for r_offset, row_vals in enumerate(rows, start=2):
        data_end_row = r_offset
        for c_idx in range(1, len(cols) + 1):
            val = row_vals[c_idx - 1] if (c_idx - 1) < len(row_vals) else ""
            if isinstance(val, str):
                num_clean = val.strip().replace(",", "").replace("₹", "").replace("$", "")
                if re.fullmatch(r"-?\d+(?:\.\d+)?", num_clean):
                    val = float(num_clean) if "." in num_clean else int(num_clean)
            cell = ws.cell(row=r_offset, column=c_idx, value=val)
            cell.border = border
            if isinstance(val, (int, float)):
                cell.number_format = '"₹"#,##0.00' if c_idx in curr_set else ("#,##0.00" if isinstance(val, float) else "#,##0")

    formula_count = 0
    if summary_formulas and data_end_row >= 2:
        t_row = data_end_row + 1
        ws.cell(row=t_row, column=1, value="TOTAL").font = total_font
        for c_idx in range(1, len(cols) + 1):
            c = ws.cell(row=t_row, column=c_idx)
            c.fill = total_fill
            c.border = border
        for f_spec in summary_formulas:
            col_num = int(f_spec.get("col") or 0)
            fn_name = str(f_spec.get("formula") or "SUM").upper()
            if 1 <= col_num <= len(cols) and fn_name in ("SUM", "AVERAGE", "MAX", "MIN", "COUNT"):
                col_ltr = get_column_letter(col_num)
                cell = ws.cell(row=t_row, column=col_num, value=f"={fn_name}({col_ltr}2:{col_ltr}{data_end_row})")
                cell.font = total_font
                cell.number_format = '"₹"#,##0.00' if col_num in curr_set else "#,##0.00"
                formula_count += 1

    for c_idx in range(1, len(cols) + 1):
        col_ltr = get_column_letter(c_idx)
        max_len = len(str(cols[c_idx - 1]))
        for r_idx in range(2, ws.max_row + 1):
            v = ws.cell(row=r_idx, column=c_idx).value
            if v is not None:
                max_len = max(max_len, len(str(v)))
        ws.column_dimensions[col_ltr].width = min(45, max(12, max_len + 4))

    ws.freeze_panes = "A2"
    wb.save(str(target))
    launch_res = launch_platform(platform_key, target) if launch else {"launched": False}
    p_label = PLATFORM_SPECS.get(platform_key, {}).get("label", "Microsoft Excel")
    stats_label = f"{len(rows)} row{'s' if len(rows) != 1 else ''} • {len(cols)} cols • {formula_count} formula{'s' if formula_count != 1 else ''}"
    msg = summary or f"Saved Excel workbook '{target.name}' to {target.parent} ({stats_label})."
    return {
        "ok": True,
        "platform_key": platform_key,
        "platform_label": p_label,
        "file_path": str(target),
        "folder_path": str(target.parent),
        "filename": target.name,
        "backup_path": bak,
        "bytes": target.stat().st_size,
        "rows_count": len(rows),
        "formula_count": formula_count,
        "launched": bool(launch_res.get("launched")),
        "pipeline_tag": pipeline_tag,
        "stats_label": stats_label,
        "summary": msg,
        "message": msg,
    }

def _to_number(val: Any) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    clean = str(val or "0").strip().replace(",", "").replace("₹", "").replace("$", "")
    try:
        return float(clean)
    except Exception:
        return 0.0

def build_balance_sheet_xlsx(
    title: str,
    as_of: str,
    assets: List[Dict[str, Any]],
    liabilities: List[Dict[str, Any]],
    equity: List[Dict[str, Any]],
    *,
    filename: str = "",
    output_dir: Optional[Path] = None,
    launch: bool = True,
    pipeline_tag: str = "",
    summary: str = "",
) -> Dict[str, Any]:
    if _openpyxl is None:
        return {"ok": False, "error": "openpyxl missing", "message": "openpyxl package is required to build Excel workbooks, Boss."}

    target, bak = _prepare_output_path(filename or title or "Balance_Sheet", "Balance_Sheet", ".xlsx", output_dir=output_dir)
    wb = _openpyxl.Workbook()
    ws = wb.active
    ws.title = "Balance Sheet"

    title_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    title_font = Font(color="FFFFFF", bold=True, size=14)
    sub_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    sec_fill = PatternFill(start_color="0E7490", end_color="0E7490", fill_type="solid")
    sec_font = Font(color="FFFFFF", bold=True, size=11)
    hdr_fill = PatternFill(start_color="CFFAFE", end_color="CFFAFE", fill_type="solid")
    hdr_font = Font(color="0F172A", bold=True, size=10)
    total_fill = PatternFill(start_color="E0F2FE", end_color="E0F2FE", fill_type="solid")
    total_font = Font(bold=True, size=11)
    check_fill = PatternFill(start_color="D1FAE5", end_color="D1FAE5", fill_type="solid")
    check_font = Font(color="065F46", bold=True, size=11)
    thin = Side(border_style="thin", color="94A3B8")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    curr_fmt = '"₹"#,##0.00'

    ws.merge_cells("A1:D1")
    c1 = ws["A1"]
    c1.value = (title or "Balance Sheet").strip()
    c1.fill = title_fill
    c1.font = title_font
    c1.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:D2")
    c2 = ws["A2"]
    c2.value = as_of or f"As of {datetime.date.today().strftime('%B %d, %Y')}"
    c2.fill = sub_fill
    c2.font = Font(italic=True, size=10, color="334155")
    c2.alignment = Alignment(horizontal="center", vertical="center")

    row_ptr = 4
    formula_count = 0
    item_count = 0

    def _write_section(sec_title: str, items: List[Dict[str, Any]], total_label: str) -> int:
        nonlocal row_ptr, formula_count, item_count
        ws.merge_cells(start_row=row_ptr, start_column=1, end_row=row_ptr, end_column=4)
        sc = ws.cell(row=row_ptr, column=1, value=sec_title)
        sc.fill = sec_fill
        sc.font = sec_font
        sc.alignment = Alignment(horizontal="left", vertical="center")
        for col in range(1, 5):
            ws.cell(row=row_ptr, column=col).border = border
        row_ptr += 1

        for col, h in enumerate(("Category", "Line Item", "Amount (₹)", "Notes"), start=1):
            hc = ws.cell(row=row_ptr, column=col, value=h)
            hc.fill = hdr_fill
            hc.font = hdr_font
            hc.border = border
        row_ptr += 1

        start_data = row_ptr
        safe_items = items or [{"category": sec_title, "item": "Sample Item", "amount": 0, "notes": ""}]
        for it in safe_items:
            ws.cell(row=row_ptr, column=1, value=str(it.get("category") or sec_title)).border = border
            ws.cell(row=row_ptr, column=2, value=str(it.get("item") or "Item")).border = border
            amt_cell = ws.cell(row=row_ptr, column=3, value=_to_number(it.get("amount")))
            amt_cell.number_format = curr_fmt
            amt_cell.border = border
            ws.cell(row=row_ptr, column=4, value=str(it.get("notes") or "")).border = border
            row_ptr += 1
            item_count += 1
        end_data = row_ptr - 1

        tot_row = row_ptr
        ws.cell(row=tot_row, column=1, value="").fill = total_fill
        lbl_cell = ws.cell(row=tot_row, column=2, value=total_label)
        lbl_cell.font = total_font
        lbl_cell.fill = total_fill
        sum_cell = ws.cell(row=tot_row, column=3, value=f"=SUM(C{start_data}:C{end_data})")
        sum_cell.font = total_font
        sum_cell.fill = total_fill
        sum_cell.number_format = curr_fmt
        ws.cell(row=tot_row, column=4, value="").fill = total_fill
        for col in range(1, 5):
            ws.cell(row=tot_row, column=col).border = border
        formula_count += 1
        row_ptr += 2
        return tot_row

    assets_tot_row = _write_section("ASSETS", assets, "Total Assets")
    liab_tot_row = _write_section("LIABILITIES", liabilities, "Total Liabilities")
    eq_tot_row = _write_section("EQUITY", equity, "Total Equity")

    tle_row = row_ptr
    ws.cell(row=tle_row, column=1, value="SUMMARY").fill = total_fill
    tl_lbl = ws.cell(row=tle_row, column=2, value="Total Liabilities & Equity")
    tl_lbl.font = total_font
    tl_lbl.fill = total_fill
    tl_val = ws.cell(row=tle_row, column=3, value=f"=C{liab_tot_row}+C{eq_tot_row}")
    tl_val.font = total_font
    tl_val.fill = total_fill
    tl_val.number_format = curr_fmt
    ws.cell(row=tle_row, column=4, value="Liabilities + Equity").fill = total_fill
    for col in range(1, 5):
        ws.cell(row=tle_row, column=col).border = border
    formula_count += 1
    row_ptr += 1

    chk_row = row_ptr
    ws.cell(row=chk_row, column=1, value="CHECK").fill = check_fill
    ck_lbl = ws.cell(row=chk_row, column=2, value="Balance Check (Assets - L&E)")
    ck_lbl.font = check_font
    ck_lbl.fill = check_fill
    ck_val = ws.cell(row=chk_row, column=3, value=f"=C{assets_tot_row}-C{tle_row}")
    ck_val.font = check_font
    ck_val.fill = check_fill
    ck_val.number_format = curr_fmt
    ck_note = ws.cell(row=chk_row, column=4, value=f'=IF(ROUND(C{chk_row},2)=0,"BALANCED","CHECK")')
    ck_note.font = check_font
    ck_note.fill = check_fill
    for col in range(1, 5):
        ws.cell(row=chk_row, column=col).border = border
    formula_count += 2

    widths = {1: 24, 2: 34, 3: 20, 4: 28}
    for col, w in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = w
    ws.freeze_panes = "A4"

    wb.save(str(target))
    launch_res = launch_platform("excel", target) if launch else {"launched": False}
    stats_label = f"Balance Sheet • {item_count} line items • {formula_count} formulas"
    msg = summary or f"Saved Balance Sheet '{target.name}' to {target.parent} ({stats_label})."
    return {
        "ok": True,
        "platform_key": "excel",
        "platform_label": "Microsoft Excel",
        "file_path": str(target),
        "folder_path": str(target.parent),
        "filename": target.name,
        "backup_path": bak,
        "bytes": target.stat().st_size,
        "rows_count": item_count,
        "formula_count": formula_count,
        "launched": bool(launch_res.get("launched")),
        "pipeline_tag": pipeline_tag,
        "stats_label": stats_label,
        "summary": msg,
        "message": msg,
    }

def build_tally_template(
    title: str,
    headers: List[str],
    rows: List[List[Any]],
    *,
    filename: str = "",
    output_dir: Optional[Path] = None,
    launch: bool = True,
    summary: str = "",
) -> Dict[str, Any]:
    cols = headers or ["Date", "Voucher Type", "Ledger Name", "Debit", "Credit", "Narration"]
    formulas = []
    curr_cols = []
    for idx, h in enumerate(cols, start=1):
        if h.lower() in ("debit", "credit", "amount"):
            formulas.append({"col": idx, "formula": "SUM"})
            curr_cols.append(idx)
    xlsx_res = build_xlsx_file(
        title or "Tally Voucher Template",
        cols,
        rows,
        summary_formulas=formulas,
        currency_cols=curr_cols,
        filename=filename or "Tally_Entry_Template",
        output_dir=output_dir,
        launch=False,
        platform_key="tally",
        summary=summary,
    )
    csv_path = ""
    if xlsx_res.get("ok"):
        csv_target, _ = _prepare_output_path(Path(xlsx_res["filename"]).stem, "Tally_Entry_Template", ".csv", output_dir=output_dir)
        with open(csv_target, "w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(cols)
            for r in rows:
                writer.writerow(r)
        csv_path = str(csv_target)
    launch_res = launch_platform("tally", None) if launch else {"launched": False, "message": ""}
    tally_installed = discover_platform("tally")["found"]
    tally_note = (
        " Tally launched."
        if launch_res.get("launched")
        else (f" ({launch_res.get('message')})" if launch else "")
    )
    msg = (summary or f"Tally-compatible voucher template saved as '{xlsx_res.get('filename')}' on Desktop.") + tally_note
    xlsx_res["csv_path"] = csv_path
    xlsx_res["launched"] = bool(launch_res.get("launched"))
    xlsx_res["tally_installed"] = tally_installed
    xlsx_res["stats_label"] = f"{len(rows)} rows • XLSX + CSV • {xlsx_res.get('formula_count', 0)} formulas"
    xlsx_res["summary"] = msg
    xlsx_res["message"] = msg
    return xlsx_res

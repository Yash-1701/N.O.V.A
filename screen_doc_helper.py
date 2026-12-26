from __future__ import annotations

import ctypes
import hashlib
import io
import os
import re
import shutil
import sys
import threading
import time
from collections import deque
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from nova_events import event_bus

try:
    import pyautogui
    pyautogui.FAILSAFE = False
except Exception:
    pyautogui = None

try:
    import pygetwindow as gw
except Exception:
    gw = None

try:
    import mss
except Exception:
    mss = None

try:
    from PIL import Image
except Exception:
    Image = None

try:
    import pymupdf as fitz
except Exception:
    fitz = None

try:
    import docx as _docx
except Exception:
    _docx = None

_DOC_TITLE_KEYWORDS = (
    ".pdf",
    "pdf",
    "acrobat",
    "foxit",
    "sumatra",
    "microsoft word",
    "word",
    ".docx",
    ".doc",
    "google docs",
    "microsoft edge",
    "google chrome",
    "brave",
    "firefox",
)

def _is_nova_title(title: str) -> bool:
    low = (title or "").lower()
    return "n.o.v.a." in low or "nova — tactical" in low or "nova local hud" in low

def _classify_doc_viewer(title: str) -> str:
    low = (title or "").lower()
    if "microsoft word" in low or re.search(r"\bword\b", low) or low.endswith((".docx", ".doc")):
        return "word"
    if "acrobat" in low or "adobe reader" in low or "adobe acrobat" in low:
        return "acrobat"
    if "foxit" in low:
        return "foxit"
    if "sumatra" in low:
        return "sumatra"
    if any(b in low for b in ("microsoft edge", "edge", "google chrome", "chrome", "brave", "firefox")):
        return "browser_pdf"
    if "pdf" in low:
        return "acrobat"
    return "unknown"

def _win32_focus_hwnd(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        fg_hwnd = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
        attached_fg = False
        attached_tgt = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if tgt_tid and tgt_tid != cur_tid:
                attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached_tgt:
                user32.AttachThreadInput(cur_tid, tgt_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        return True
    except Exception as exc:
        event_bus.log("WARNING", "screen_doc_helper", f"Win32 focus failed for hwnd={hwnd}: {exc}")
        return False

def _find_target_doc_window() -> Tuple[Optional[Any], str]:
    if gw is None:
        return None, ""
    try:
        active = gw.getActiveWindow()
        if active is not None:
            at = (active.title or "").strip()
            if at and not _is_nova_title(at):
                return active, at
    except Exception:
        pass
    try:
        all_wins = [w for w in gw.getAllWindows() if (w.title or "").strip() and not _is_nova_title(w.title or "")]
        scored: List[Tuple[int, Any, str]] = []
        for w in all_wins:
            title = (w.title or "").strip()
            low = title.lower()
            score = 0
            if ".pdf" in low:
                score += 60
            elif "acrobat" in low or "foxit" in low or "sumatra" in low:
                score += 55
            elif "microsoft word" in low or ".docx" in low or ".doc" in low:
                score += 50
            elif "pdf" in low:
                score += 40
            elif any(k in low for k in _DOC_TITLE_KEYWORDS):
                score += 20
            else:
                score += 1
            scored.append((score, w, title))
        if scored:
            scored.sort(key=lambda x: x[0], reverse=True)
            return scored[0][1], scored[0][2]
    except Exception as exc:
        event_bus.log("WARNING", "screen_doc_helper", f"Window enumeration failed: {exc}")
    return None, ""

def _focus_doc_window(win: Any) -> bool:
    if win is None:
        return False
    hwnd = getattr(win, "_hWnd", None)
    if hwnd and _win32_focus_hwnd(int(hwnd)):
        time.sleep(0.18)
        return True
    try:
        if getattr(win, "isMinimized", False):
            win.restore()
        win.activate()
        time.sleep(0.22)
        return True
    except Exception:
        return False

def jump_to_page(page_num: int) -> Dict[str, Any]:
    if page_num < 1:
        return {"ok": False, "error": "invalid_page", "message": "Page number must be 1 or greater, Boss."}
    if pyautogui is None:
        return {"ok": False, "error": "pyautogui_missing", "message": "PyAutoGUI is unavailable for document navigation, Boss."}

    win, title = _find_target_doc_window()
    if win is None:
        return {"ok": False, "error": "no_window", "message": "I couldn't find an open PDF or Word document window, Boss."}

    viewer = _classify_doc_viewer(title)
    _focus_doc_window(win)

    try:
        if viewer == "word":
            pyautogui.hotkey("ctrl", "g")
            time.sleep(0.35)
            pyautogui.write(str(page_num), interval=0.03)
            pyautogui.press("enter")
            time.sleep(0.22)
            pyautogui.press("escape")
        elif viewer == "browser_pdf":
            pyautogui.hotkey("ctrl", "alt", "g")
            time.sleep(0.32)
            pyautogui.hotkey("ctrl", "a")
            pyautogui.write(str(page_num), interval=0.03)
            pyautogui.press("enter")
        elif viewer == "sumatra":
            pyautogui.hotkey("ctrl", "g")
            time.sleep(0.3)
            pyautogui.write(str(page_num), interval=0.03)
            pyautogui.press("enter")
        elif viewer in ("acrobat", "foxit"):
            pyautogui.hotkey("ctrl", "shift", "n")
            time.sleep(0.35)
            pyautogui.write(str(page_num), interval=0.03)
            pyautogui.press("enter")
        else:
            pyautogui.hotkey("ctrl", "alt", "g")
            time.sleep(0.3)
            pyautogui.write(str(page_num), interval=0.03)
            pyautogui.press("enter")

        viewer_label = {
            "word": "Microsoft Word",
            "acrobat": "Adobe Acrobat",
            "foxit": "Foxit Reader",
            "sumatra": "SumatraPDF",
            "browser_pdf": "your PDF viewer",
        }.get(viewer, "the active document")
        msg = f"Jumping to page {page_num} in {viewer_label}, Boss."
        event_bus.log("INFO", "screen_doc_helper", f"Page jump -> {page_num} ({viewer}, '{title[:60]}').")
        return {"ok": True, "page": page_num, "viewer": viewer, "window_title": title, "message": msg}
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        event_bus.log("ERROR", "screen_doc_helper", f"jump_to_page({page_num}) failed: {err}", exc)
        return {"ok": False, "error": err, "message": f"Couldn't jump to page {page_num}: {exc}"}

def _extract_snippet_from_pdf(path: Path, query: str) -> Tuple[Optional[int], str]:
    if fitz is None:
        return None, ""
    q_low = query.lower().strip()
    if not q_low:
        return None, ""
    doc = fitz.open(str(path))
    try:
        for idx, page in enumerate(doc, start=1):
            text = page.get_text("text") or ""
            pos = text.lower().find(q_low)
            if pos >= 0:
                start = max(0, pos - 160)
                end = min(len(text), pos + len(q_low) + 280)
                snippet = re.sub(r"\s+", " ", text[start:end]).strip()
                return idx, snippet
    finally:
        doc.close()
    return None, ""

def _extract_snippet_from_docx(path: Path, query: str) -> Tuple[Optional[int], str]:
    if _docx is None:
        return None, ""
    q_low = query.lower().strip()
    doc = _docx.Document(str(path))
    for p_idx, p in enumerate(doc.paragraphs, start=1):
        txt = (p.text or "").strip()
        if q_low in txt.lower():
            return p_idx, re.sub(r"\s+", " ", txt)[:450]
    for tbl in doc.tables:
        for row in tbl.rows:
            line = " | ".join(re.sub(r"\s+", " ", (c.text or "").strip()) for c in row.cells)
            if q_low in line.lower():
                return None, line[:450]
    return None, ""

def _search_local_doc_snippet(query: str, window_title: str, candidates: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    files_to_check: List[Dict[str, Any]] = list(candidates or [])
    if not files_to_check:
        return {}
    title_low = (window_title or "").lower()
    ordered = sorted(
        files_to_check,
        key=lambda f: 0 if Path(str(f.get("filename") or "")).stem.lower() in title_low else 1,
    )
    for item in ordered:
        fp = Path(str(item.get("local_path") or item.get("path") or ""))
        if not fp.is_file():
            continue
        ext = fp.suffix.lower()
        try:
            if ext == ".pdf":
                pg, snip = _extract_snippet_from_pdf(fp, query)
            elif ext == ".docx":
                pg, snip = _extract_snippet_from_docx(fp, query)
            elif ext in (".txt", ".csv"):
                txt = fp.read_text(encoding="utf-8", errors="replace")
                pos = txt.lower().find(query.lower())
                if pos >= 0:
                    start = max(0, pos - 140)
                    end = min(len(txt), pos + len(query) + 260)
                    pg, snip = None, re.sub(r"\s+", " ", txt[start:end]).strip()
                else:
                    pg, snip = None, ""
            else:
                pg, snip = None, ""
            if snip:
                return {"matched_file": str(item.get("filename") or fp.name), "matched_page": pg, "snippet": snip}
        except Exception:
            continue
    return {}

def find_in_document(query: str, candidate_files: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    q = (query or "").strip(" .!?\"'")
    if not q:
        return {"ok": False, "error": "empty_query", "message": "Please tell me what topic to find, Boss."}
    if pyautogui is None:
        return {"ok": False, "error": "pyautogui_missing", "message": "PyAutoGUI is unavailable for document search, Boss."}

    win, title = _find_target_doc_window()
    if win is None:
        return {"ok": False, "error": "no_window", "message": "I couldn't find an open PDF or Word document window, Boss."}

    viewer = _classify_doc_viewer(title)
    _focus_doc_window(win)

    try:
        pyautogui.hotkey("ctrl", "f")
        time.sleep(0.28)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.write(q, interval=0.025)
        pyautogui.press("enter")

        local_hit = _search_local_doc_snippet(q, title, candidate_files)
        snip = str(local_hit.get("snippet") or "")
        m_file = str(local_hit.get("matched_file") or "")
        m_page = local_hit.get("matched_page")

        if snip:
            loc_str = f"{m_file} (page {m_page})" if m_page else m_file
            msg = f"Searching for '{q}' on screen, Boss. From {loc_str}: {snip}"
        else:
            msg = f"Searching for '{q}' in your open document, Boss."

        event_bus.log("INFO", "screen_doc_helper", f"Find '{q}' in '{title[:60]}' (viewer={viewer}, snippet={bool(snip)}).")
        return {
            "ok": True,
            "query": q,
            "viewer": viewer,
            "window_title": title,
            "matched_file": m_file,
            "matched_page": m_page,
            "snippet": snip,
            "message": msg,
        }
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        event_bus.log("ERROR", "screen_doc_helper", f"find_in_document('{q}') failed: {err}", exc)
        return {"ok": False, "error": err, "message": f"Couldn't search for '{q}': {exc}"}

def capture_screen_png(
    *,
    is_mini_mode: bool = False,
    hide_nova_cb: Optional[Callable[[], None]] = None,
    show_nova_cb: Optional[Callable[[], None]] = None,
    max_dim: int = 1920,
) -> Dict[str, Any]:
    if mss is None or Image is None:
        return {"ok": False, "error": "capture_deps_missing", "message": "mss or Pillow is missing for screen capture, Boss."}

    did_hide = False
    nova_hwnd = 0
    user32 = ctypes.windll.user32 if sys.platform == "win32" else None
    try:
        if not is_mini_mode:
            if hide_nova_cb is not None:
                hide_nova_cb()
                did_hide = True
                time.sleep(0.22)
            elif user32 is not None:
                nova_hwnd = int(user32.FindWindowW(None, "N.O.V.A. — Tactical Desktop AI") or 0)
                if nova_hwnd and user32.IsWindowVisible(nova_hwnd) and not user32.IsIconic(nova_hwnd):
                    user32.ShowWindow(nova_hwnd, 7)
                    did_hide = True
                    time.sleep(0.22)

        win, title = _find_target_doc_window()
        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            region = dict(mon)
            mode = "primary_monitor"
            if win is not None:
                try:
                    wl = int(win.left)
                    wt = int(win.top)
                    ww = int(win.width)
                    wh = int(win.height)
                    if ww >= 300 and wh >= 240:
                        ml, mt = int(mon["left"]), int(mon["top"])
                        mr, mb = ml + int(mon["width"]), mt + int(mon["height"])
                        cl = max(ml, wl)
                        ct = max(mt, wt)
                        cr = min(mr, wl + ww)
                        cb = min(mb, wt + wh)
                        if (cr - cl) >= 300 and (cb - ct) >= 240:
                            region = {"left": cl, "top": ct, "width": cr - cl, "height": cb - ct}
                            mode = "active_window"
                except Exception:
                    pass
            shot = sct.grab(region)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

        w, h = img.size
        if max(w, h) > max_dim:
            scale = max_dim / float(max(w, h))
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        png_bytes = buf.getvalue()
        event_bus.log("INFO", "screen_doc_helper", f"Captured screen ({mode}, {img.size[0]}x{img.size[1]}, {len(png_bytes)} bytes, title='{title[:50]}').")
        return {
            "ok": True,
            "png_bytes": png_bytes,
            "width": img.size[0],
            "height": img.size[1],
            "mode": mode,
            "window_title": title,
        }
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        event_bus.log("ERROR", "screen_doc_helper", f"capture_screen_png failed: {err}", exc)
        return {"ok": False, "error": err, "message": f"Failed to capture screen: {exc}"}
    finally:
        if did_hide:
            try:
                if show_nova_cb is not None:
                    show_nova_cb()
                elif user32 is not None and nova_hwnd:
                    user32.ShowWindow(nova_hwnd, 9)
            except Exception:
                pass

def read_clipboard_safe(max_chars: int = 16000) -> str:
    try:
        import pyperclip

        txt = str(pyperclip.paste() or "").strip()
        if not txt:
            return ""
        return txt[:max_chars]
    except Exception:
        return ""

def capture_review_source(
    *,
    is_mini_mode: bool = False,
    hide_nova_cb: Optional[Callable[[], None]] = None,
    show_nova_cb: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    clip_text = read_clipboard_safe()
    shot = capture_screen_png(
        is_mini_mode=is_mini_mode,
        hide_nova_cb=hide_nova_cb,
        show_nova_cb=show_nova_cb,
    )
    return {
        "ok": bool(shot.get("ok")) or bool(clip_text),
        "png_bytes": shot.get("png_bytes") if shot.get("ok") else None,
        "width": shot.get("width", 0),
        "height": shot.get("height", 0),
        "mode": shot.get("mode", "clipboard_only" if clip_text else "error"),
        "window_title": str(shot.get("window_title") or ""),
        "clipboard_text": clip_text,
        "capture_error": "" if shot.get("ok") else str(shot.get("error") or shot.get("message") or ""),
    }

def _make_backup(path: Path) -> Path:
    bak_path = path.with_suffix(path.suffix + ".bak")
    shutil.copy2(str(path), str(bak_path))
    return bak_path

def apply_review_changes(
    source_path: str,
    corrected_text: str,
    *,
    kind: str = "code",
    original_filename: str = "",
    issues_markdown: str = "",
    exports_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    body = (corrected_text or "").rstrip()
    if not body:
        return {"ok": False, "error": "empty_corrected_text", "message": "There is no corrected content to apply yet, Boss."}

    raw_src = (source_path or "").strip()
    if not raw_src:
        return {
            "ok": False,
            "needs_save_as": True,
            "error": "no_writable_source",
            "message": "This review came from a screen capture or clipboard with no writable file path. Use Copy or Save As on the corrected block in the HUD, Boss.",
        }

    p = Path(raw_src).resolve()
    if not p.is_file():
        return {"ok": False, "error": "file_missing", "message": f"Target file does not exist: {p}"}

    ext = p.suffix.lower()
    if ext == ".pdf":
        out_dir = (exports_dir or (Path(__file__).resolve().parent / "exports")).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", p.stem).strip("._-") or "document"
        if _docx is not None:
            out_path = out_dir / f"{stem}_reviewed.docx"
            doc = _docx.Document()
            doc.add_heading(f"Reviewed & Corrected: {original_filename or p.name}", level=1)
            if issues_markdown.strip():
                doc.add_heading("Issues Found", level=2)
                for line in issues_markdown.splitlines():
                    clean_ln = line.strip()
                    if clean_ln:
                        doc.add_paragraph(clean_ln)
            doc.add_heading("Corrected Output", level=2)
            for line in body.splitlines():
                doc.add_paragraph(line)
            doc.save(str(out_path))
        else:
            out_path = out_dir / f"{stem}_reviewed.txt"
            parts = [f"Reviewed & Corrected: {original_filename or p.name}"]
            if issues_markdown.strip():
                parts.append("\n=== ISSUES FOUND ===\n" + issues_markdown.strip())
            parts.append("\n=== CORRECTED OUTPUT ===\n" + body)
            out_path.write_text("\n".join(parts), encoding="utf-8")
        event_bus.log("INFO", "screen_doc_helper", f"PDF not mutated in-place; exported review to {out_path}")
        return {
            "ok": True,
            "mode": "pdf_export",
            "applied_path": str(out_path),
            "backup_path": "",
            "message": f"PDF files are preserved untouched. Exported annotated review & corrected version to {out_path}.",
        }

    if ext == ".docx":
        if _docx is None:
            return {"ok": False, "error": "docx_missing", "message": "python-docx is required to update Word documents, Boss."}
        try:
            bak_path = _make_backup(p)
            doc = _docx.Document(str(p))
            new_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
            non_empty_paras = [para for para in doc.paragraphs if (para.text or "").strip()]
            if non_empty_paras and len(non_empty_paras) == len(new_lines):
                for para, new_txt in zip(non_empty_paras, new_lines):
                    if para.runs:
                        para.runs[0].text = new_txt
                        for extra_run in para.runs[1:]:
                            extra_run.text = ""
                    else:
                        para.text = new_txt
            else:
                for para in list(doc.paragraphs):
                    el = para._element
                    if el.getparent() is not None:
                        el.getparent().remove(el)
                for ln in new_lines:
                    doc.add_paragraph(ln)
            doc.save(str(p))
            event_bus.log("INFO", "screen_doc_helper", f"Updated DOCX {p} (backup at {bak_path})")
            return {
                "ok": True,
                "mode": "in_place_docx",
                "applied_path": str(p),
                "backup_path": str(bak_path),
                "message": f"Updated '{p.name}' in place (backup saved as '{bak_path.name}').",
            }
        except Exception as exc:
            event_bus.log("ERROR", "screen_doc_helper", f"Failed updating DOCX '{p}': {exc}", exc)
            return {"ok": False, "error": str(exc), "message": f"Failed updating '{p.name}': {exc}"}

    try:
        bak_path = _make_backup(p)
        p.write_text(body + "\n", encoding="utf-8")
        event_bus.log("INFO", "screen_doc_helper", f"Applied fix to {p} (backup at {bak_path})")
        return {
            "ok": True,
            "mode": "in_place_file",
            "applied_path": str(p),
            "backup_path": str(bak_path),
            "message": f"Applied changes to '{p.name}' (backup saved as '{bak_path.name}').",
        }
    except Exception as exc:
        event_bus.log("ERROR", "screen_doc_helper", f"Failed writing '{p}': {exc}", exc)
        return {"ok": False, "error": str(exc), "message": f"Failed saving changes to '{p.name}': {exc}"}

def _parse_watch_interval() -> float:
    raw = os.getenv("NOVA_WATCH_INTERVAL_SEC", "1.5").strip()
    try:
        val = float(raw)
    except Exception:
        val = 1.5
    return max(0.5, min(10.0, val))

def _frame_fingerprint(png_bytes: bytes) -> Tuple[str, bytes]:
    if Image is None or not png_bytes:
        return hashlib.blake2b(png_bytes, digest_size=12).hexdigest(), b""
    try:
        with Image.open(io.BytesIO(png_bytes)) as im:
            small = im.convert("L").resize((128, 72), Image.Resampling.BILINEAR)
            raw = small.tobytes()
            return hashlib.blake2b(raw, digest_size=12).hexdigest(), raw
    except Exception:
        return hashlib.blake2b(png_bytes, digest_size=12).hexdigest(), b""

def _thumb_changed_ratio(a: bytes, b: bytes, pixel_delta: int = 4) -> float:
    if not a or not b or len(a) != len(b):
        return 1.0
    changed = sum(1 for x, y in zip(a, b) if abs(x - y) >= pixel_delta)
    return changed / float(len(a))

def _norm_finding_sig(text: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()
    return clean[:120]

class ScreenWatcher:

    def __init__(self, max_frames: int = 12, alert_cooldown_s: float = 12.0) -> None:
        self._lock = threading.RLock()
        self._max_frames = max(2, int(max_frames))
        self._frames: Deque[Dict[str, Any]] = deque(maxlen=self._max_frames)
        self._findings: List[Dict[str, Any]] = []
        self._finding_sigs: set = set()
        self._active = False
        self._live_alerts = False
        self._interval_s = _parse_watch_interval()
        self._alert_cooldown_s = float(alert_cooldown_s)
        self._last_alert_ts = 0.0
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._is_mini_mode_fn: Optional[Callable[[], bool]] = None
        self._on_status_cb: Optional[Callable[[Dict[str, Any]], None]] = None
        self._on_new_frame_cb: Optional[Callable[[Dict[str, Any]], None]] = None
        self._last_title = ""

    def bind(
        self,
        *,
        is_mini_mode_fn: Optional[Callable[[], bool]] = None,
        on_status_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_new_frame_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        with self._lock:
            if is_mini_mode_fn is not None:
                self._is_mini_mode_fn = is_mini_mode_fn
            if on_status_cb is not None:
                self._on_status_cb = on_status_cb
            if on_new_frame_cb is not None:
                self._on_new_frame_cb = on_new_frame_cb

    def _emit_status(self) -> None:
        st = self.get_status()
        event_bus.emit("watch_status", st)
        with self._lock:
            cb = self._on_status_cb
        if cb is not None:
            try:
                cb(st)
            except Exception:
                pass

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "live_alerts": self._live_alerts,
                "interval_s": self._interval_s,
                "frame_count": len(self._frames),
                "max_frames": self._max_frames,
                "findings_count": len(self._findings),
                "last_title": self._last_title,
                "findings": list(self._findings[-12:]),
            }

    def start(self, interval_s: Optional[float] = None, live_alerts: Optional[bool] = None) -> Dict[str, Any]:
        with self._lock:
            if interval_s is not None:
                self._interval_s = max(0.5, min(10.0, float(interval_s)))
            else:
                self._interval_s = _parse_watch_interval()
            if live_alerts is not None:
                self._live_alerts = bool(live_alerts)
            already = self._active
            self._active = True
            self._stop_evt.clear()
            if not already or self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._watch_loop,
                    daemon=True,
                    name="NOVA_ScreenWatcher",
                )
                self._thread.start()
        self._emit_status()
        event_bus.log("INFO", "screen_doc_helper", f"ScreenWatcher started (interval={self._interval_s:g}s, live_alerts={self._live_alerts}).")
        return {
            "ok": True,
            **self.get_status(),
            "message": f"Watching your screen every {self._interval_s:g}s, Boss. Scroll freely and ask 'errors batao' anytime.",
        }

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            was_active = self._active
            self._active = False
            f_count = len(self._frames)
            fi_count = len(self._findings)
        self._stop_evt.set()
        self._emit_status()
        event_bus.log("INFO", "screen_doc_helper", f"ScreenWatcher stopped (frames={f_count}, findings={fi_count}).")
        msg = (
            f"Stopped watching your screen, Boss ({f_count} frame(s) buffered, {fi_count} finding(s) tracked)."
            if was_active
            else "Screen watch is already stopped, Boss."
        )
        return {"ok": True, **self.get_status(), "message": msg}

    def set_live_alerts(self, enabled: bool) -> Dict[str, Any]:
        with self._lock:
            self._live_alerts = bool(enabled)
        self._emit_status()
        return {
            "ok": True,
            **self.get_status(),
            "message": f"Live watch alerts turned {'ON' if enabled else 'OFF'}, Boss.",
        }

    def can_emit_live_alert(self) -> bool:
        with self._lock:
            if not self._active or not self._live_alerts:
                return False
            return (time.monotonic() - self._last_alert_ts) >= self._alert_cooldown_s

    def mark_live_alert_sent(self) -> None:
        with self._lock:
            self._last_alert_ts = time.monotonic()

    def record_findings(self, items: List[Dict[str, str]]) -> int:
        added = 0
        with self._lock:
            for it in items:
                text = str(it.get("text") or "").strip()
                kind = str(it.get("kind") or "bug").strip()
                sig = _norm_finding_sig(text)
                if not sig or sig in self._finding_sigs:
                    continue
                self._finding_sigs.add(sig)
                self._findings.append({
                    "kind": kind,
                    "text": text[:280],
                    "ts": time.strftime("%H:%M:%S"),
                    "sig": sig,
                })
                added += 1
        if added:
            self._emit_status()
        return added

    def clear_findings(self) -> Dict[str, Any]:
        with self._lock:
            self._findings.clear()
            self._finding_sigs.clear()
        self._emit_status()
        return {"ok": True, **self.get_status(), "message": "Cleared screen watch findings, Boss."}

    def add_frame_bytes(self, png_bytes: bytes, window_title: str = "", width: int = 0, height: int = 0) -> bool:
        if not png_bytes:
            return False
        digest, thumb = _frame_fingerprint(png_bytes)
        with self._lock:
            if self._frames:
                last = self._frames[-1]
                if last.get("digest") == digest:
                    return False
                if thumb and last.get("thumb_bytes"):
                    if _thumb_changed_ratio(thumb, last["thumb_bytes"]) < 0.008:
                        return False
            entry = {
                "ts": time.time(),
                "png_bytes": png_bytes,
                "width": width,
                "height": height,
                "window_title": window_title,
                "digest": digest,
                "thumb_bytes": thumb,
            }
            self._frames.append(entry)
            self._last_title = window_title or self._last_title
        self._emit_status()
        return True

    def _watch_loop(self) -> None:
        while not self._stop_evt.is_set():
            with self._lock:
                interval = self._interval_s
                is_mini_fn = self._is_mini_mode_fn
                cb = self._on_new_frame_cb
                active = self._active
            if not active:
                break
            try:
                is_mini = bool(is_mini_fn()) if is_mini_fn else False
                cap = capture_screen_png(is_mini_mode=is_mini, hide_nova_cb=(lambda: None) if not is_mini else None, show_nova_cb=(lambda: None) if not is_mini else None, max_dim=1440)
                if cap.get("ok") and cap.get("png_bytes"):
                    w_title = str(cap.get("window_title") or "")
                    if not _is_nova_title(w_title):
                        added = self.add_frame_bytes(
                            cap["png_bytes"],
                            window_title=w_title,
                            width=int(cap.get("width") or 0),
                            height=int(cap.get("height") or 0),
                        )
                        if added and cb is not None and self.can_emit_live_alert():
                            try:
                                cb({"window_title": w_title, "png_bytes": cap["png_bytes"]})
                            except Exception:
                                pass
            except Exception as exc:
                event_bus.log("WARNING", "screen_doc_helper", f"ScreenWatcher capture error: {exc}")
            self._stop_evt.wait(timeout=interval)

    def get_recent_frames(self, max_key_frames: int = 2) -> List[Dict[str, Any]]:
        with self._lock:
            frames = list(self._frames)
        if not frames:
            return []
        return frames[-max(1, int(max_key_frames)):]

    def local_ocr_report(self, max_frames: int = 3) -> Dict[str, Any]:
        from local_checks import run_all_local

        recent = self.get_recent_frames(max_key_frames=max_frames)
        frame_bytes = [f["png_bytes"] for f in recent if f.get("png_bytes")]
        res = run_all_local("screen_ocr", frame_bytes)
        return res.to_dict()

    def build_stitched_strip(self, max_frames: int = 6, max_width: int = 1280, max_height: int = 3800) -> Dict[str, Any]:
        if Image is None:
            return {"ok": False, "error": "Pillow unavailable"}
        with self._lock:
            frames = list(self._frames)[-max(1, int(max_frames)):]
        if not frames:
            return {"ok": False, "error": "no_frames", "frame_count": 0}
        imgs = []
        titles: List[str] = []
        try:
            for fr in frames:
                im = Image.open(io.BytesIO(fr["png_bytes"])).convert("RGB")
                if im.width > max_width:
                    ratio = max_width / float(im.width)
                    im = im.resize((max_width, max(1, int(im.height * ratio))), Image.Resampling.LANCZOS)
                imgs.append(im)
                t = str(fr.get("window_title") or "").strip()
                if t and t not in titles:
                    titles.append(t)
            sep = 4
            target_w = max(im.width for im in imgs)
            total_h = sum(im.height for im in imgs) + sep * (len(imgs) - 1)
            canvas = Image.new("RGB", (target_w, total_h), (14, 116, 144))
            y = 0
            for im in imgs:
                canvas.paste(im, (0, y))
                y += im.height + sep
            if canvas.height > max_height:
                ratio = max_height / float(canvas.height)
                canvas = canvas.resize((max(1, int(canvas.width * ratio)), max_height), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            canvas.save(buf, format="PNG", optimize=True)
            return {
                "ok": True,
                "png_bytes": buf.getvalue(),
                "frame_count": len(imgs),
                "width": canvas.width,
                "height": canvas.height,
                "titles": titles,
            }
        finally:
            for im in imgs:
                try:
                    im.close()
                except Exception:
                    pass

    def shutdown(self) -> None:
        self._stop_evt.set()
        with self._lock:
            self._active = False
        th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=1.5)

screen_watcher = ScreenWatcher()

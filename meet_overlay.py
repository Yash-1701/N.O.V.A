from __future__ import annotations

import ctypes
import queue
import re
import sys
import threading
import time
from ctypes import wintypes
from typing import Any, Callable, Dict, List, Optional, Tuple

from nova_events import event_bus

try:
    import tkinter as tk
except Exception:
    tk = None

_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_HWND_TOPMOST = -1
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040
_SWP_FRAMECHANGED = 0x0020
_SPI_GETWORKAREA = 0x0030
_VK_CONTROL = 0x11
_VK_MENU = 0x12
_VK_C = 0x43
_VK_A = 0x41

def _get_primary_work_area() -> Tuple[int, int, int, int]:
    if sys.platform == "win32":
        try:
            wa = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(wa), 0)
            if wa.right > wa.left and wa.bottom > wa.top:
                return int(wa.left), int(wa.top), int(wa.right), int(wa.bottom)
        except Exception:
            pass
    return 0, 0, 1920, 1080

def _compute_overlay_rect(
    width: int = 390,
    height: int = 230,
    corner: str = "top-right",
    margin: int = 18,
) -> Tuple[int, int, int, int]:
    left, top, right, bottom = _get_primary_work_area()
    w = min(max(280, int(width)), max(280, right - left - 16))
    h = min(max(160, int(height)), max(160, bottom - top - 16))
    x = right - w - margin
    y = (bottom - h - margin) if corner == "bottom-right" else (top + margin)
    x = max(left + 8, min(x, right - w - 8))
    y = max(top + 8, min(y, bottom - h - 8))
    return int(x), int(y), int(w), int(h)

def _parse_prose_and_table_blocks(text: str) -> List[Dict[str, Any]]:
    blocks: List[Dict[str, Any]] = []
    lines = (text or "").splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            headers = [re.sub(r"\*\*([^*]+)\*\*", r"\1", c.strip()) for c in s.strip("|").split("|")]
            rows: List[List[str]] = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                r_raw = lines[i].strip()
                if not re.match(r"^\|[\s:|-]+\|$", r_raw):
                    cells = [re.sub(r"\*\*([^*]+)\*\*", r"\1", c.strip()) for c in r_raw.strip("|").split("|")]
                    rows.append([cells[c_idx] if c_idx < len(cells) else "" for c_idx in range(len(headers))])
                i += 1
            blocks.append({"type": "table", "headers": headers, "rows": rows})
            continue
        if re.match(r"^\|[\s:|-]+\|$", s):
            i += 1
            continue
        m_h = re.match(r"^#{1,3}\s+(.+)$", s)
        if m_h:
            blocks.append({"type": "heading", "text": re.sub(r"\*\*([^*]+)\*\*", r"\1", m_h.group(1).strip())})
            i += 1
            continue
        m_b = re.match(r"^[-*•]\s+(.+)$", s)
        if m_b:
            blocks.append({"type": "bullet", "marker": "•", "text": re.sub(r"\*\*([^*]+)\*\*", r"\1", m_b.group(1).strip())})
            i += 1
            continue
        m_n = re.match(r"^(\d+\.)\s+(.+)$", s)
        if m_n:
            blocks.append({"type": "bullet", "marker": m_n.group(1), "text": re.sub(r"\*\*([^*]+)\*\*", r"\1", m_n.group(2).strip())})
            i += 1
            continue
        if s.isupper() and 3 <= len(s) <= 44 and not s.endswith("."):
            blocks.append({"type": "heading", "text": s})
            i += 1
            continue
        if s.startswith("**") and s.endswith("**") and len(s) > 4:
            blocks.append({"type": "heading", "text": s[2:-2].strip()})
            i += 1
            continue
        blocks.append({"type": "para", "text": re.sub(r"\*\*([^*]+)\*\*", r"\1", s)})
        i += 1
    return blocks

def _parse_rich_blocks(text: str) -> List[Dict[str, Any]]:
    raw = text or ""
    blocks: List[Dict[str, Any]] = []
    fence_re = re.compile(r"```([a-zA-Z0-9_+#.-]*)[ \t]*\r?\n([\s\S]*?)```")
    pos = 0
    for m in fence_re.finditer(raw):
        if m.start() > pos:
            blocks.extend(_parse_prose_and_table_blocks(raw[pos : m.start()]))
        lang = (m.group(1) or "code").strip().lower()
        code = m.group(2).rstrip("\r\n")
        if code.strip():
            blocks.append({"type": "code", "lang": lang, "code": code})
        pos = m.end()
    if pos < len(raw):
        blocks.extend(_parse_prose_and_table_blocks(raw[pos:]))
    return blocks

class MeetOverlay:

    def __init__(
        self,
        *,
        on_exit: Optional[Callable[[], None]] = None,
        on_shutdown: Optional[Callable[[], None]] = None,
        on_answer_now: Optional[Callable[[], None]] = None,
        width: int = 440,
        height: int = 240,
        corner: str = "top-right",
    ) -> None:
        self._on_exit = on_exit
        self._on_shutdown = on_shutdown
        self._on_answer_now = on_answer_now
        self._base_width = width
        self._width = width
        self._height = height
        self._min_height = 200
        self._corner = corner
        self._lock = threading.RLock()
        self._cmd_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._ready = threading.Event()
        self._stopped = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._hwnd: int = 0
        self._visible: bool = False
        self._clickthrough: bool = False
        self._display_mode: str = "full"
        self._frozen: bool = False
        self._history: List[Dict[str, Any]] = []
        self._active_idx: int = -1
        self._last_ans_hotkey_ts: float = 0.0
        self._rect: Tuple[int, int, int, int] = _compute_overlay_rect(width, height, corner)
        self._last_question: str = "Listening silently for meeting questions..."
        self._last_direct: str = ""
        self._last_full_text: str = ""
        self._last_bullets: List[str] = []
        self._last_ctx: str = ""
        self._last_blocks: List[Dict[str, Any]] = []
        self._last_hotkey_ts: float = 0.0
        self._drag_off: Tuple[int, int] = (0, 0)
        self._root: Any = None
        self._q_var: Any = None
        self._canvas: Any = None
        self._content_frame: Any = None
        self._canvas_win: Any = None
        self._tabs_frame: Any = None
        self._c_var: Any = None
        self._ct_btn: Any = None
        self._mode_btn: Any = None
        self._freeze_btn: Any = None
        self._copy_all_btn: Any = None

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            x, y, w, h = self._rect
            return {
                "supported": tk is not None and sys.platform == "win32",
                "visible": self._visible,
                "hwnd": self._hwnd,
                "x": x,
                "y": y,
                "width": w,
                "height": h,
                "monitor_index": 0,
                "topmost": True,
                "layered": True,
                "clickthrough": self._clickthrough,
                "display_mode": self._display_mode,
                "frozen": self._frozen,
                "history_count": len(self._history),
                "active_tab": self._active_idx,
                "question": self._last_question,
                "direct_answer": self._last_direct,
            }

    def _emit_status(self, action: str) -> Dict[str, Any]:
        st = self.get_status()
        event_bus.log(
            "INFO",
            "meet_overlay",
            f"{action} (hwnd={st['hwnd']}, rect=({st['x']},{st['y']},{st['width']}x{st['height']}), mon={st['monitor_index']}, visible={st['visible']}, ct={st['clickthrough']})",
        )
        event_bus.emit("meet_overlay_status", {"action": action, **st})
        return st

    def _apply_win32_styles(self, hwnd: int, *, clickthrough: bool) -> bool:
        if sys.platform != "win32" or not hwnd:
            return False
        try:
            user32 = ctypes.windll.user32
            cur = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            new_style = cur | _WS_EX_TOPMOST | _WS_EX_LAYERED | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
            if clickthrough:
                new_style |= _WS_EX_TRANSPARENT
            else:
                new_style &= ~_WS_EX_TRANSPARENT
            user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, new_style)
            x, y, w, h = self._rect
            user32.SetWindowPos(
                hwnd,
                _HWND_TOPMOST,
                x,
                y,
                w,
                h,
                _SWP_NOACTIVATE | _SWP_FRAMECHANGED | (_SWP_SHOWWINDOW if self._visible else 0),
            )
            return True
        except Exception as exc:
            event_bus.log("WARNING", "meet_overlay", f"Win32 style apply failed: {exc}")
            return False

    def _ensure_thread(self) -> bool:
        if tk is None:
            event_bus.log("ERROR", "meet_overlay", "tkinter is unavailable; cannot open native Meet overlay.")
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._ready.clear()
            self._stopped.clear()
            self._thread = threading.Thread(target=self._run_tk, daemon=True, name="meet-overlay-ui")
            self._thread.start()
        return self._ready.wait(timeout=3.0)

    def _on_drag_start(self, event: Any) -> None:
        self._drag_off = (int(event.x), int(event.y))

    def _on_drag_motion(self, event: Any) -> None:
        if self._root is None or self._clickthrough:
            return
        dx = int(event.x) - self._drag_off[0]
        dy = int(event.y) - self._drag_off[1]
        nx = self._root.winfo_x() + dx
        ny = self._root.winfo_y() + dy
        left, top, right, bottom = _get_primary_work_area()
        nx = max(left + 4, min(nx, right - self._width - 4))
        ny = max(top + 4, min(ny, bottom - self._height - 4))
        self._root.geometry(f"{self._width}x{self._height}+{nx}+{ny}")
        with self._lock:
            self._rect = (nx, ny, self._width, self._height)

    def _toggle_ct_ui(self) -> None:
        self.set_clickthrough(not self._clickthrough)

    def _exit_ui(self) -> None:
        if self._on_exit is not None:
            threading.Thread(target=self._on_exit, daemon=True, name="meet-exit").start()
        else:
            self.hide()

    def _shutdown_ui(self) -> None:
        event_bus.log("INFO", "meet_overlay", "Immediate Shutdown triggered from Meet overlay.")
        if self._on_shutdown is not None:
            threading.Thread(target=self._on_shutdown, daemon=True, name="meet-shutdown").start()
        else:
            self.destroy()

    def _compose_body_string(self) -> str:
        if self._display_mode == "cues":
            cues: List[str] = []
            for b in self._last_bullets:
                clean_b = str(b or "").strip()
                if clean_b and clean_b not in cues:
                    cues.append(clean_b)
                if len(cues) >= 3:
                    break
            if not cues and self._last_direct:
                cues.append(self._last_direct.strip()[:160])
            if not cues and self._last_full_text:
                for ln in self._last_full_text.splitlines():
                    s = ln.strip()
                    if s and not s.startswith(("```", "|")):
                        cues.append(s[:160])
                    if len(cues) >= 3:
                        break
            return "\n".join(f"• {c}" for c in cues[:3]) if cues else "Waiting for a question..."

        full_txt = (self._last_full_text or "").strip()
        if full_txt:
            return full_txt
        parts: List[str] = []
        if self._last_direct:
            parts.append(self._last_direct)
        if self._last_bullets:
            if parts:
                parts.append("")
            for b in self._last_bullets:
                if b:
                    parts.append(b if b.lstrip().startswith(("•", "-", "*")) else f"• {b}")
        return "\n".join(parts).strip() or "Waiting for a question..."

    def _fit_geometry_for_blocks(self, blocks: List[Dict[str, Any]]) -> Tuple[int, int]:
        has_table = any(b.get("type") == "table" for b in blocks)
        has_code = any(b.get("type") == "code" for b in blocks)
        left, top, right, bottom = _get_primary_work_area()
        target_w = 580 if has_code else (560 if has_table else self._base_width)
        target_w = min(target_w, max(320, right - left - 16))
        max_h = max(260, int((bottom - top) * 0.7))

        est_h = 84
        for b in blocks:
            bt = b.get("type")
            if bt == "code":
                n_lines = max(3, len(str(b.get("code") or "").splitlines()))
                est_h += 38 + min(26, n_lines) * 14 + 18
            elif bt == "table":
                est_h += 34 + (len(b.get("rows") or []) * 34) + 10
            elif bt == "heading":
                est_h += 24
            elif bt == "bullet":
                t_len = len(str(b.get("text") or ""))
                est_h += max(20, ((t_len // 64) + 1) * 17 + 4)
            else:
                t_len = len(str(b.get("text") or ""))
                est_h += max(20, ((t_len // 68) + 1) * 17 + 6)
        desired_h = max(self._min_height, min(max_h, est_h))

        if self._root is not None:
            with self._lock:
                cur_x, cur_y, cur_w, cur_h = self._rect
            if abs(target_w - cur_w) >= 10 or abs(desired_h - cur_h) >= 12:
                nx = max(left + 8, min(right - target_w - 18, right - target_w - 8))
                ny = max(top + 8, min(cur_y, bottom - desired_h - 8))
                self._root.geometry(f"{target_w}x{desired_h}+{nx}+{ny}")
                with self._lock:
                    self._width = target_w
                    self._height = desired_h
                    self._rect = (nx, ny, target_w, desired_h)
        return target_w, desired_h

    def _render_blocks(self, blocks: List[Dict[str, Any]], content_w: int) -> None:
        if self._content_frame is None:
            return
        for child in self._content_frame.winfo_children():
            child.destroy()

        inner_w = max(260, content_w - 36)
        for b in blocks:
            bt = b.get("type")
            if bt == "heading":
                lbl = tk.Label(
                    self._content_frame,
                    text=str(b.get("text") or ""),
                    bg="#0b1021",
                    fg="#67e8f9",
                    font=("Segoe UI", 9, "bold"),
                    anchor="w",
                    justify="left",
                    wraplength=inner_w,
                )
                lbl.pack(fill="x", pady=(6, 2))
            elif bt == "bullet":
                row = tk.Frame(self._content_frame, bg="#0b1021")
                row.pack(fill="x", pady=(1, 2))
                mk = tk.Label(row, text=str(b.get("marker") or "•"), bg="#0b1021", fg="#c084fc", font=("Segoe UI", 8, "bold"), width=3, anchor="ne")
                mk.pack(side="left", anchor="n")
                tx = tk.Label(row, text=str(b.get("text") or ""), bg="#0b1021", fg="#e2e8f0", font=("Segoe UI", 8), anchor="w", justify="left", wraplength=inner_w - 28)
                tx.pack(side="left", fill="x", expand=True)
            elif bt == "code":
                lang = str(b.get("lang") or "code").upper()
                code_str = str(b.get("code") or "")
                code_box = tk.Frame(self._content_frame, bg="#020617", highlightbackground="#334155", highlightthickness=1)
                code_box.pack(fill="x", pady=(5, 6))

                c_head = tk.Frame(code_box, bg="#0f172a", padx=6, pady=3)
                c_head.pack(fill="x")
                tk.Label(c_head, text=lang, bg="#0f172a", fg="#67e8f9", font=("Consolas", 8, "bold")).pack(side="left")

                def _make_copy(val: str, btn_ref: Any) -> Callable[[], None]:
                    def _do_copy() -> None:
                        if self._root is not None:
                            try:
                                self._root.clipboard_clear()
                                self._root.clipboard_append(val)
                                self._root.update_idletasks()
                                btn_ref.configure(text="Copied!")
                                self._root.after(1200, lambda: btn_ref.configure(text="Copy") if btn_ref.winfo_exists() else None)
                            except Exception:
                                pass
                    return _do_copy

                copy_btn = tk.Button(
                    c_head,
                    text="Copy",
                    bg="#1e293b",
                    fg="#e2e8f0",
                    activebackground="#0284c7",
                    activeforeground="#ffffff",
                    relief="flat",
                    bd=0,
                    padx=7,
                    pady=1,
                    font=("Consolas", 7, "bold"),
                    cursor="hand2",
                )
                copy_btn.configure(command=_make_copy(code_str, copy_btn))
                copy_btn.pack(side="right")

                code_inner = tk.Frame(code_box, bg="#020617")
                code_inner.pack(fill="both", expand=True)
                n_lines = max(3, min(20, len(code_str.splitlines())))
                hsb = tk.Scrollbar(code_inner, orient="horizontal", bg="#1e293b", troughcolor="#020617", width=8)
                hsb.pack(side="bottom", fill="x")
                vsb = tk.Scrollbar(code_inner, orient="vertical", bg="#1e293b", troughcolor="#020617", width=8)
                vsb.pack(side="right", fill="y")
                c_text = tk.Text(
                    code_inner,
                    wrap="none",
                    height=n_lines,
                    bg="#020617",
                    fg="#e2e8f0",
                    font=("Cascadia Mono", 8),
                    relief="flat",
                    bd=0,
                    padx=6,
                    pady=5,
                    highlightthickness=0,
                    xscrollcommand=hsb.set,
                    yscrollcommand=vsb.set,
                )
                c_text.pack(side="left", fill="both", expand=True)
                hsb.configure(command=c_text.xview)
                vsb.configure(command=c_text.yview)
                c_text.insert("1.0", code_str)
                c_text.configure(state="disabled")
                if self._canvas is not None:
                    def _code_wheel(ev: Any, w_ref: Any = c_text) -> str:
                        if not self._clickthrough:
                            w_ref.yview_scroll(int(-1 * (ev.delta / 120)), "units")
                        return "break"
                    c_text.bind("<MouseWheel>", _code_wheel)
            elif bt == "table":
                headers = list(b.get("headers") or [])
                rows = list(b.get("rows") or [])
                if not headers:
                    continue
                n_cols = len(headers)
                tbl = tk.Frame(self._content_frame, bg="#334155")
                tbl.pack(fill="x", pady=(5, 6))
                if n_cols == 3:
                    col_ws = [int(inner_w * 0.24), int(inner_w * 0.38), int(inner_w * 0.38)]
                else:
                    each = max(70, int(inner_w / max(1, n_cols)))
                    col_ws = [each] * n_cols
                for c_idx in range(n_cols):
                    tbl.grid_columnconfigure(c_idx, weight=1 if c_idx > 0 or n_cols != 3 else 0)
                    h_lbl = tk.Label(
                        tbl,
                        text=headers[c_idx],
                        bg="#0e7490",
                        fg="#f8fafc",
                        font=("Segoe UI", 8, "bold"),
                        anchor="w",
                        justify="left",
                        padx=6,
                        pady=4,
                        wraplength=max(56, col_ws[c_idx] - 12),
                    )
                    h_lbl.grid(row=0, column=c_idx, sticky="nsew", padx=(1 if c_idx == 0 else 0, 1), pady=(1, 1))
                for r_idx, r_vals in enumerate(rows, start=1):
                    r_bg = "#0f172a" if r_idx % 2 == 1 else "#131d35"
                    for c_idx in range(n_cols):
                        val = r_vals[c_idx] if c_idx < len(r_vals) else ""
                        fg_col = "#bae6fd" if c_idx == 0 else "#f1f5f9"
                        font_spec = ("Segoe UI", 8, "bold") if c_idx == 0 else ("Segoe UI", 8)
                        c_lbl = tk.Label(
                            tbl,
                            text=val,
                            bg=r_bg,
                            fg=fg_col,
                            font=font_spec,
                            anchor="nw",
                            justify="left",
                            padx=6,
                            pady=4,
                            wraplength=max(56, col_ws[c_idx] - 12),
                        )
                        c_lbl.grid(row=r_idx, column=c_idx, sticky="nsew", padx=(1 if c_idx == 0 else 0, 1), pady=(0, 1))
            else:
                lbl = tk.Label(
                    self._content_frame,
                    text=str(b.get("text") or ""),
                    bg="#0b1021",
                    fg="#f8fafc",
                    font=("Segoe UI", 9),
                    anchor="w",
                    justify="left",
                    wraplength=inner_w,
                )
                lbl.pack(fill="x", pady=(2, 3))

        if self._canvas is not None:
            self._content_frame.update_idletasks()
            self._canvas.itemconfigure(self._canvas_win, width=max(260, content_w - 30))
            self._canvas.configure(scrollregion=self._canvas.bbox("all"))
            self._canvas.yview_moveto(0.0)

    def _toggle_mode_ui(self) -> None:
        self.set_display_mode("cues" if self._display_mode == "full" else "full")

    def _toggle_freeze_ui(self) -> None:
        self.set_frozen(not self._frozen)

    def _copy_active_ui(self) -> None:
        if self._root is None:
            return
        txt = self._compose_body_string()
        try:
            self._root.clipboard_clear()
            self._root.clipboard_append(txt)
            self._root.update_idletasks()
            if self._copy_all_btn is not None:
                self._copy_all_btn.configure(text="Copied!")
                self._root.after(1200, lambda: self._copy_all_btn.configure(text="Copy") if self._copy_all_btn and self._copy_all_btn.winfo_exists() else None)
        except Exception:
            pass

    def _select_tab_ui(self, idx: int) -> None:
        with self._lock:
            if 0 <= idx < len(self._history):
                self._active_idx = idx
                entry = self._history[idx]
                self._last_question = str(entry.get("question") or "")
                self._last_direct = str(entry.get("direct_answer") or "")
                self._last_full_text = str(entry.get("full_text") or "").strip()
                self._last_bullets = [str(b) for b in (entry.get("bullets") or [])]
                self._last_ctx = str(entry.get("visual_context") or "")
        self._cmd_queue.put(("update", "tab"))

    def _render_tabs(self) -> None:
        if self._tabs_frame is None:
            return
        for ch in self._tabs_frame.winfo_children():
            ch.destroy()
        with self._lock:
            hist = list(self._history)
            cur = self._active_idx
        if not hist:
            return
        for idx, entry in enumerate(hist):
            q_short = str(entry.get("question") or f"Q{idx + 1}").strip()[:12]
            lbl_txt = f"{idx + 1}:{q_short}"
            is_cur = idx == cur
            btn = tk.Button(
                self._tabs_frame,
                text=lbl_txt,
                command=lambda i=idx: self._select_tab_ui(i),
                bg="#4c1d95" if is_cur else "#1e293b",
                fg="#f5f3ff" if is_cur else "#94a3b8",
                relief="flat",
                bd=0,
                padx=5,
                pady=1,
                font=("Consolas", 7, "bold" if is_cur else "normal"),
                cursor="hand2",
            )
            btn.pack(side="left", padx=(0, 3))

    def _sync_labels(self) -> None:
        if self._root is None:
            return
        q_txt = self._last_question.replace("\n", " ").strip()
        if len(q_txt) > 96:
            q_txt = q_txt[:93] + "..."
        self._q_var.set(f"Q: {q_txt}" if q_txt else "Listening silently...")
        body_str = self._compose_body_string()
        blocks = _parse_rich_blocks(body_str)
        with self._lock:
            self._last_blocks = blocks
        tw, _ = self._fit_geometry_for_blocks(blocks)
        self._render_blocks(blocks, tw)
        self._render_tabs()
        self._c_var.set(f"Screen: {self._last_ctx[:110]}" if self._last_ctx else "")
        if self._ct_btn is not None:
            self._ct_btn.configure(
                bg="#0284c7" if self._clickthrough else "#1e1b4b",
                fg="#f8fafc" if self._clickthrough else "#c4b5fd",
                text="CT:ON" if self._clickthrough else "CT",
            )
        if self._mode_btn is not None:
            is_cues = self._display_mode == "cues"
            self._mode_btn.configure(
                bg="#0e7490" if is_cues else "#1e293b",
                fg="#f8fafc" if is_cues else "#bae6fd",
                text="Cues" if is_cues else "Full",
            )
        if self._freeze_btn is not None:
            self._freeze_btn.configure(
                bg="#b45309" if self._frozen else "#1e293b",
                fg="#fef3c7" if self._frozen else "#cbd5e1",
                text="Frz:ON" if self._frozen else "Freeze",
            )

    def _run_tk(self) -> None:
        try:
            root = tk.Tk()
            self._root = root
            root.title("N.O.V.A. Meet Overlay")
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            try:
                root.attributes("-alpha", 0.93)
            except Exception:
                pass
            root.configure(bg="#a855f7")

            x, y, w, h = _compute_overlay_rect(self._width, self._height, self._corner)
            with self._lock:
                self._rect = (x, y, w, h)
            root.geometry(f"{w}x{h}+{x}+{y}")

            inner = tk.Frame(root, bg="#0b1021", padx=10, pady=8)
            inner.pack(fill="both", expand=True, padx=1, pady=1)

            head = tk.Frame(inner, bg="#0b1021")
            head.pack(fill="x", pady=(0, 6))
            head.bind("<Button-1>", self._on_drag_start)
            head.bind("<B1-Motion>", self._on_drag_motion)

            title_lbl = tk.Label(
                head,
                text="● MEET • SILENT",
                bg="#0b1021",
                fg="#d8b4fe",
                font=("Consolas", 8, "bold"),
            )
            title_lbl.pack(side="left")
            title_lbl.bind("<Button-1>", self._on_drag_start)
            title_lbl.bind("<B1-Motion>", self._on_drag_motion)

            off_btn = tk.Button(
                head,
                text="OFF",
                command=self._shutdown_ui,
                bg="#991b1b",
                fg="#fecaca",
                activebackground="#dc2626",
                activeforeground="#ffffff",
                relief="flat",
                bd=0,
                padx=5,
                pady=1,
                font=("Consolas", 7, "bold"),
                cursor="hand2",
            )
            off_btn.pack(side="right", padx=(3, 0))

            exit_btn = tk.Button(
                head,
                text="×",
                command=self._exit_ui,
                bg="#3f1d2e",
                fg="#fca5a5",
                activebackground="#7f1d1d",
                relief="flat",
                bd=0,
                padx=5,
                pady=1,
                font=("Segoe UI", 8, "bold"),
                cursor="hand2",
            )
            exit_btn.pack(side="right", padx=(3, 0))

            ct_btn = tk.Button(
                head,
                text="CT",
                command=self._toggle_ct_ui,
                bg="#1e1b4b",
                fg="#c4b5fd",
                activebackground="#0284c7",
                relief="flat",
                bd=0,
                padx=5,
                pady=1,
                font=("Consolas", 7, "bold"),
                cursor="hand2",
            )
            ct_btn.pack(side="right", padx=(3, 0))
            self._ct_btn = ct_btn

            freeze_btn = tk.Button(
                head,
                text="Freeze",
                command=self._toggle_freeze_ui,
                bg="#1e293b",
                fg="#cbd5e1",
                activebackground="#b45309",
                relief="flat",
                bd=0,
                padx=5,
                pady=1,
                font=("Consolas", 7, "bold"),
                cursor="hand2",
            )
            freeze_btn.pack(side="right", padx=(3, 0))
            self._freeze_btn = freeze_btn

            copy_all_btn = tk.Button(
                head,
                text="Copy",
                command=self._copy_active_ui,
                bg="#1e293b",
                fg="#e2e8f0",
                activebackground="#0284c7",
                relief="flat",
                bd=0,
                padx=5,
                pady=1,
                font=("Consolas", 7, "bold"),
                cursor="hand2",
            )
            copy_all_btn.pack(side="right", padx=(3, 0))
            self._copy_all_btn = copy_all_btn

            mode_btn = tk.Button(
                head,
                text="Full",
                command=self._toggle_mode_ui,
                bg="#1e293b",
                fg="#bae6fd",
                activebackground="#0e7490",
                relief="flat",
                bd=0,
                padx=5,
                pady=1,
                font=("Consolas", 7, "bold"),
                cursor="hand2",
            )
            mode_btn.pack(side="right", padx=(3, 0))
            self._mode_btn = mode_btn

            tabs_frame = tk.Frame(inner, bg="#0b1021")
            tabs_frame.pack(fill="x", pady=(0, 3))
            self._tabs_frame = tabs_frame

            self._q_var = tk.StringVar(value="Q: Listening silently...")
            self._c_var = tk.StringVar(value="")

            q_lbl = tk.Label(
                inner,
                textvariable=self._q_var,
                bg="#0b1021",
                fg="#c4b5fd",
                font=("Segoe UI", 9, "bold"),
                anchor="w",
                justify="left",
                wraplength=w - 28,
            )
            q_lbl.pack(fill="x", pady=(0, 5))

            body_frame = tk.Frame(inner, bg="#0b1021")
            body_frame.pack(fill="both", expand=True, pady=(0, 3))

            sb = tk.Scrollbar(body_frame, orient="vertical", bg="#1e293b", troughcolor="#0b1021", width=10)
            sb.pack(side="right", fill="y")

            canvas = tk.Canvas(
                body_frame,
                bg="#0b1021",
                highlightthickness=0,
                bd=0,
                yscrollcommand=sb.set,
            )
            canvas.pack(side="left", fill="both", expand=True)
            sb.configure(command=canvas.yview)

            content_frame = tk.Frame(canvas, bg="#0b1021")
            canvas_win = canvas.create_window((0, 0), window=content_frame, anchor="nw", width=max(260, w - 32))

            def _on_wheel(ev: Any) -> str:
                if not self._clickthrough:
                    canvas.yview_scroll(int(-1 * (ev.delta / 120)), "units")
                return "break"

            content_frame.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
            root.bind("<MouseWheel>", _on_wheel)
            self._canvas = canvas
            self._content_frame = content_frame
            self._canvas_win = canvas_win
            self._render_blocks([{"type": "para", "text": "Waiting for a question..."}], w)

            c_lbl = tk.Label(
                inner,
                textvariable=self._c_var,
                bg="#0b1021",
                fg="#67e8f9",
                font=("Consolas", 7),
                anchor="w",
                justify="left",
                wraplength=w - 28,
            )
            c_lbl.pack(fill="x", side="bottom")

            root.update_idletasks()
            hwnd = 0
            if sys.platform == "win32":
                try:
                    parent = ctypes.windll.user32.GetParent(root.winfo_id())
                    hwnd = int(parent or root.winfo_id())
                except Exception:
                    hwnd = int(root.winfo_id())
            with self._lock:
                self._hwnd = hwnd
            self._apply_win32_styles(hwnd, clickthrough=False)
            root.withdraw()
            self._ready.set()

            def _drain() -> None:
                if self._stopped.is_set():
                    try:
                        root.destroy()
                    except Exception:
                        pass
                    return

                if self._visible and sys.platform == "win32":
                    try:
                        u32 = ctypes.windll.user32
                        ctrl_down = bool(u32.GetAsyncKeyState(_VK_CONTROL) & 0x8000)
                        alt_down = bool(u32.GetAsyncKeyState(_VK_MENU) & 0x8000)
                        if ctrl_down and alt_down and (u32.GetAsyncKeyState(_VK_C) & 0x8000):
                            now = time.time()
                            if now - self._last_hotkey_ts > 0.6:
                                self._last_hotkey_ts = now
                                self._clickthrough = not self._clickthrough
                                self._apply_win32_styles(self._hwnd, clickthrough=self._clickthrough)
                                self._sync_labels()
                                self._emit_status("meet_overlay_status")
                        if ctrl_down and alt_down and (u32.GetAsyncKeyState(_VK_A) & 0x8000):
                            now = time.time()
                            if now - self._last_ans_hotkey_ts > 1.2:
                                self._last_ans_hotkey_ts = now
                                event_bus.log("INFO", "meet_overlay", "Ctrl+Alt+A triggered: Answer Now / Re-read Screen")
                                if self._on_answer_now is not None:
                                    threading.Thread(target=self._on_answer_now, daemon=True, name="meet-answer-now").start()
                    except Exception:
                        pass

                while True:
                    try:
                        cmd, payload = self._cmd_queue.get_nowait()
                    except queue.Empty:
                        break
                    if cmd == "show":
                        x0, y0, w0, h0 = _compute_overlay_rect(self._width, self._height, self._corner)
                        with self._lock:
                            self._rect = (x0, y0, w0, h0)
                            self._visible = True
                        root.geometry(f"{w0}x{h0}+{x0}+{y0}")
                        self._sync_labels()
                        root.deiconify()
                        root.lift()
                        root.attributes("-topmost", True)
                        self._apply_win32_styles(self._hwnd, clickthrough=self._clickthrough)
                        if sys.platform == "win32" and self._hwnd:
                            try:
                                ctypes.windll.user32.SetWindowPos(self._hwnd, _HWND_TOPMOST, x0, y0, w0, h0, _SWP_NOACTIVATE | _SWP_SHOWWINDOW)
                            except Exception:
                                pass
                        self._emit_status("show_meet_overlay")
                    elif cmd == "hide":
                        with self._lock:
                            self._visible = False
                            self._clickthrough = False
                        self._apply_win32_styles(self._hwnd, clickthrough=False)
                        root.withdraw()
                        self._sync_labels()
                        self._emit_status("meet_overlay_status")
                    elif cmd == "update":
                        self._sync_labels()
                        if self._visible:
                            root.lift()
                            root.attributes("-topmost", True)
                        try:
                            root.update_idletasks()
                        except Exception:
                            pass
                        if payload == "answer":
                            event_bus.log("INFO", "meet_overlay", "Updated overlay with answer")
                    elif cmd == "ct":
                        val = bool(payload)
                        with self._lock:
                            self._clickthrough = val
                        self._apply_win32_styles(self._hwnd, clickthrough=val)
                        self._sync_labels()
                        self._emit_status("meet_overlay_status")
                    elif cmd == "destroy":
                        with self._lock:
                            self._visible = False
                            self._clickthrough = False
                        self._stopped.set()
                        try:
                            root.destroy()
                        except Exception:
                            pass
                        return

                root.after(60, _drain)

            root.after(60, _drain)
            root.mainloop()
        except Exception as exc:
            event_bus.log("ERROR", "meet_overlay", f"Meet overlay Tk loop error: {exc}", exc)
            self._ready.set()
        finally:
            self._q_var = None
            self._canvas = None
            self._content_frame = None
            self._canvas_win = None
            self._tabs_frame = None
            self._c_var = None
            self._ct_btn = None
            self._mode_btn = None
            self._freeze_btn = None
            self._copy_all_btn = None
            with self._lock:
                self._visible = False
                self._hwnd = 0
                self._root = None

    def show(self) -> Dict[str, Any]:
        if not self._ensure_thread():
            return {"ok": False, **self.get_status()}
        self._cmd_queue.put(("show", None))
        time.sleep(0.15)
        return {"ok": True, **self.get_status()}

    def hide(self) -> Dict[str, Any]:
        if self._thread is not None and self._thread.is_alive():
            self._cmd_queue.put(("hide", None))
            time.sleep(0.12)
        else:
            with self._lock:
                self._visible = False
                self._clickthrough = False
        return {"ok": True, **self.get_status()}

    def set_clickthrough(self, enabled: bool) -> Dict[str, Any]:
        want = bool(enabled)
        with self._lock:
            self._clickthrough = want
        if self._thread is not None and self._thread.is_alive():
            self._cmd_queue.put(("ct", want))
            time.sleep(0.1)
        return {"ok": True, "clickthrough": self._clickthrough, **self.get_status()}

    def set_display_mode(self, mode: str) -> Dict[str, Any]:
        norm = "cues" if str(mode or "").lower() == "cues" else "full"
        with self._lock:
            self._display_mode = norm
        if self._thread is not None and self._thread.is_alive():
            self._cmd_queue.put(("update", "mode"))
        return {"ok": True, "display_mode": norm}

    def set_frozen(self, frozen: bool) -> Dict[str, Any]:
        val = bool(frozen)
        with self._lock:
            self._frozen = val
        if self._thread is not None and self._thread.is_alive():
            self._cmd_queue.put(("update", "freeze"))
        return {"ok": True, "frozen": val}

    def get_active_copy_text(self) -> str:
        return self._compose_body_string()

    def update_question(self, question: str) -> None:
        with self._lock:
            if self._frozen:
                return
            self._last_question = (question or "").strip()
            self._last_direct = "Searching facts silently..."
            self._last_full_text = ""
            self._last_bullets = []
            self._last_ctx = ""
        if self._thread is not None and self._thread.is_alive():
            self._cmd_queue.put(("update", "question"))

    def update_answer(self, entry: Dict[str, Any]) -> None:
        with self._lock:
            self._history.append(dict(entry))
            if len(self._history) > 5:
                self._history = self._history[-5:]
            if self._frozen:
                if self._thread is not None and self._thread.is_alive():
                    self._cmd_queue.put(("update", "tab"))
                return
            self._active_idx = len(self._history) - 1
            self._last_question = str(entry.get("question") or self._last_question)
            self._last_direct = str(entry.get("direct_answer") or "")
            self._last_full_text = str(entry.get("full_text") or "").strip()
            self._last_bullets = [str(b) for b in (entry.get("bullets") or [])]
            self._last_ctx = str(entry.get("visual_context") or "")
        if self._thread is not None and self._thread.is_alive():
            self._cmd_queue.put(("update", "answer"))

    def destroy(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._cmd_queue.put(("destroy", None))
            self._thread.join(timeout=1.5)
        with self._lock:
            self._visible = False
            self._clickthrough = False
            self._hwnd = 0
            self._thread = None

from __future__ import annotations

import importlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil

from local_checks import run_all_local
from local_composer import PIPELINE_TAG, polish_text_locally
from nova_events import event_bus
from pc_controller import pc_controller
from screen_doc_helper import apply_review_changes

try:
    import docx as _docx
except Exception:
    _docx = None

_SAFE_PKG_RE = re.compile(r"^[A-Za-z0-9._-]+(?:\[[A-Za-z0-9,_-]+\])?$")

_MODULE_TO_PIP: Dict[str, str] = {
    "PIL": "pillow",
    "cv2": "opencv-python",
    "fitz": "pymupdf",
    "docx": "python-docx",
    "sklearn": "scikit-learn",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "dotenv": "python-dotenv",
}

_SAFE_CACHE_MARKERS = ("temp", "cache", "tmp", "lock")

@dataclass
class FixStep:
    kind: str
    target: str
    description: str
    payload: Dict[str, Any] = field(default_factory=dict)
    destructive: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

@dataclass
class ConsequenceReport:
    risk_level: str
    requires_explicit_confirm: bool
    what_will_happen: List[str]
    affected_targets: List[str]
    reversible: bool
    rollback_method: str
    top_risk_summary: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def format_markdown(self) -> str:
        effects = "\n".join(f"- {e}" for e in self.what_will_happen) or "- Minimal local change."
        targets = ", ".join(f"`{t}`" for t in self.affected_targets) if self.affected_targets else "None specified"
        rev_txt = f"Yes ({self.rollback_method})" if self.reversible else f"No ({self.rollback_method})"
        return (
            f"### Consequences & Risk Check\n"
            f"- **Risk Level:** `{self.risk_level}`"
            + (" (explicit confirmation required)" if self.requires_explicit_confirm else "")
            + "\n"
            f"- **Affected Targets:** {targets}\n"
            f"- **Reversible:** {rev_txt}\n"
            f"- **What Will Happen:**\n{effects}"
        )

_UNSAVED_STATE_APPS = {
    "chrome": "Closes all open tabs, active downloads, and unsaved form data.",
    "edge": "Closes all open tabs, active downloads, and unsaved form data.",
    "brave": "Closes all open tabs, active downloads, and unsaved form data.",
    "firefox": "Closes all open tabs, active downloads, and unsaved form data.",
    "explorer": "Briefly hides the taskbar, desktop icons, and all open File Explorer windows.",
    "vscode": "Closes open editor windows; unsaved buffer changes could be lost.",
    "whatsapp": "Closes active chat windows and interrupts any ongoing call.",
    "discord": "Closes active chats and disconnects voice/screen-share sessions.",
    "obs": "Stops any active recording or livestream immediately.",
    "notepad": "Closes open Notepad windows; unsaved text could be lost.",
    "word": "Closes open Word documents; unsaved edits could be lost.",
    "excel": "Closes open Excel workbooks; unsaved edits could be lost.",
    "powerpoint": "Closes open presentations; unsaved edits could be lost.",
}

_RISK_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}

def _bump_risk(cur: str, candidate: str) -> str:
    return candidate if _RISK_ORDER.get(candidate, 0) > _RISK_ORDER.get(cur, 0) else cur

def assess_consequences(pf: PendingFix) -> ConsequenceReport:
    risk = "LOW"
    effects: List[str] = []
    targets: List[str] = []
    reversible = True
    rollback_notes: List[str] = []

    if not pf.steps:
        return ConsequenceReport(
            risk_level="LOW",
            requires_explicit_confirm=False,
            what_will_happen=["No automatic file or process modification will occur; only HUD suggestions are shown."],
            affected_targets=[pf.source_path] if pf.source_path else ["HUD output only"],
            reversible=True,
            rollback_method="No changes applied",
            top_risk_summary="No automatic system changes queued.",
        )

    for st in pf.steps:
        if st.destructive:
            risk = _bump_risk(risk, "CRITICAL")
            reversible = False
            effects.append(f"Destructive action: {st.description}")
            rollback_notes.append("Not guaranteed reversible")
            targets.append(st.target)
            continue

        k = st.kind
        if k in ("restart_app", "close_app"):
            app_low = st.target.lower().strip()
            pids = _count_running_app(app_low)
            pid_tag = f"{st.target} (PIDs: {pids[:6]})" if pids else f"{st.target} (0 running)"
            targets.append(pid_tag)
            if app_low in _UNSAVED_STATE_APPS and pids:
                risk = _bump_risk(risk, "HIGH")
                effects.append(_UNSAVED_STATE_APPS[app_low])
                rollback_notes.append(f"Relaunch {st.target} (unsaved tabs/forms may not return)")
            elif pids:
                risk = _bump_risk(risk, "MEDIUM")
                effects.append(f"Force-closes running {st.target} process(es).")
                rollback_notes.append(f"Relaunch {st.target}")
            else:
                risk = _bump_risk(risk, "LOW")
                effects.append(f"{st.target} is not running; {'will launch fresh.' if k == 'restart_app' else 'no process to kill.'}")
                rollback_notes.append("Close launched app anytime")

        elif k == "open_app":
            risk = _bump_risk(risk, "LOW")
            targets.append(st.target)
            effects.append(f"Launches {st.target} on your desktop.")
            rollback_notes.append(f"Close {st.target}")

        elif k == "patch_file":
            p = Path(st.target)
            targets.append(str(p))
            low_name = p.name.lower()
            if low_name in (".env", ".gitignore", "nova_data.db", "nova_memory.db", "nova_reminders.db"):
                risk = _bump_risk(risk, "CRITICAL")
                effects.append(f"Modifies protected/config database file '{p.name}', which can break N.O.V.A. startup or data.")
            else:
                risk = _bump_risk(risk, "MEDIUM")
                effects.append(f"Overwrites '{p.name}' and alters runtime behavior (original saved to '{p.name}.bak').")
            rollback_notes.append(f"Restore '{p.name}.bak'")

        elif k == "update_docx":
            p = Path(st.target)
            risk = _bump_risk(risk, "MEDIUM")
            targets.append(str(p))
            effects.append(f"Updates paragraphs inside '{p.name}' in place (original saved to '{p.name}.bak').")
            rollback_notes.append(f"Restore '{p.name}.bak'")

        elif k == "pdf_export":
            risk = _bump_risk(risk, "LOW")
            targets.append(st.target)
            effects.append("Original PDF is preserved untouched; creates an annotated review copy in exports/.")
            rollback_notes.append("Delete exported file in exports/ if unwanted")

        elif k == "pip_install":
            risk = _bump_risk(risk, "MEDIUM")
            targets.append(f"pip:{st.target}")
            effects.append(f"Installs '{st.target}' into the active Python environment; may update transitive dependencies.")
            rollback_notes.append(f"Run pip uninstall {st.target}")

        elif k == "send_email":
            risk = _bump_risk(risk, "HIGH")
            reversible = False
            draft = st.payload or {}
            to_addr = str(draft.get("to_email") or st.target)
            subj = str(draft.get("subject") or "")
            prov = str(draft.get("provider") or "mail").upper()
            body_prev = str(draft.get("body") or "")[:180]
            targets.append(f"{prov}:{to_addr}")
            effects.append(f"Sends an email to '{to_addr}' with subject '{subj}'. Sent emails cannot be undone.")
            if body_prev:
                effects.append(f"Body preview: \"{body_prev}\"")
            rollback_notes.append("Sent emails cannot be undone")

        elif k == "switch_playback":
            payload = st.payload or {}
            tgt = str(payload.get("target") or "laptop")
            risk = _bump_risk(risk, "MEDIUM" if tgt in ("tv", "both") else "LOW")
            targets.append(f"{tgt}:{st.target}")
            effects.append(f"Interrupts any active playback or switches app/input on {tgt} to '{st.target}'.")
            rollback_notes.append("Switch back to the previous app/input anytime")

        elif k == "clear_cache":
            p = Path(st.target)
            targets.append(str(p))
            if _is_safe_cache_path(p):
                risk = _bump_risk(risk, "MEDIUM")
                effects.append(f"Deletes cache/lock file '{p.name}'; may log out sessions or force re-download.")
                rollback_notes.append("App recreates cache on next launch")
            else:
                risk = _bump_risk(risk, "CRITICAL")
                reversible = False
                effects.append(f"Deletes non-temp file '{p}' permanently.")
                rollback_notes.append("Not safely reversible")

    requires_confirm = risk in ("HIGH", "CRITICAL")
    top_risk = effects[0] if effects else f"{risk} risk operation."
    return ConsequenceReport(
        risk_level=risk,
        requires_explicit_confirm=requires_confirm,
        what_will_happen=effects,
        affected_targets=targets,
        reversible=reversible,
        rollback_method="; ".join(dict.fromkeys(rollback_notes)) or "Manual restore",
        top_risk_summary=top_risk,
    )

@dataclass
class PendingFix:
    fix_id: str
    category: str
    root_cause: str
    possible_problems: List[str]
    recommended_fixes: List[str]
    steps: List[FixStep]
    source_path: str = ""
    backup_path: str = ""
    awaiting_confirmation: bool = False
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        cons = assess_consequences(self)
        return {
            "fix_id": self.fix_id,
            "category": self.category,
            "root_cause": self.root_cause,
            "possible_problems": list(self.possible_problems),
            "recommended_fixes": list(self.recommended_fixes),
            "steps": [s.to_dict() for s in self.steps],
            "source_path": self.source_path,
            "backup_path": self.backup_path,
            "awaiting_confirmation": self.awaiting_confirmation,
            "consequences": cons.to_dict(),
            "created_at": self.created_at,
        }

    def format_diagnosis_markdown(self) -> str:
        cons = assess_consequences(self)
        probs = "\n".join(f"{i}. {p}" for i, p in enumerate(self.possible_problems, start=1)) or "1. Unable to isolate a single cause."
        fixes = "\n".join(f"{i}. {f}" for i, f in enumerate(self.recommended_fixes, start=1)) or "1. Inspect logs and retry."
        prompt_line = (
            "Say **\"Karo Tum\"** to review before running (explicit confirmation required due to risk), or **\"confirm karo\"** to proceed directly."
            if cons.requires_explicit_confirm
            else "Say **\"Karo Tum\"** or **\"fix it\"** and I'll execute the safe fix and verify it automatically."
        )
        return (
            f"### Possible Problems\n{probs}\n\n"
            f"### Recommended Fixes\n{fixes}\n\n"
            f"{cons.format_markdown()}\n\n"
            f"{prompt_line}"
        )

def _is_safe_cache_path(p: Path) -> bool:
    try:
        resolved = p.resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
        if resolved.is_relative_to(temp_root):
            return True
        low = str(resolved).lower()
        return any(m in low for m in _SAFE_CACHE_MARKERS) and resolved.name.lower().endswith((".lock", ".tmp", ".cache"))
    except Exception:
        return False

def _count_running_app(app_name: str) -> List[int]:
    meta = pc_controller._resolve_app_meta(app_name)
    procs = pc_controller._find_matching_processes(meta, app_name.lower().strip())
    return [int(p.pid) for p in procs]

class AutoFixer:

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pending: Dict[str, PendingFix] = {}

    def get_pending(self, session_id: str = "default") -> Optional[PendingFix]:
        with self._lock:
            return self._pending.get(session_id)

    def clear_pending(self, session_id: str = "default") -> None:
        with self._lock:
            self._pending.pop(session_id, None)

    def _store_pending(self, pf: PendingFix, session_id: str = "default") -> PendingFix:
        with self._lock:
            self._pending[session_id] = pf
        event_bus.emit("autofix_pending", pf.to_dict())
        return pf

    def save_pending_from_review(self, review_state: Dict[str, Any], *, session_id: str = "default") -> Optional[PendingFix]:
        src = str(review_state.get("source_path") or "").strip()
        corr = str(review_state.get("corrected_text") or "").strip()
        kind = str(review_state.get("kind") or "code")
        fname = str(review_state.get("filename") or (Path(src).name if src else "snippet"))
        issues_md = str(review_state.get("issues_markdown") or "")
        if not corr:
            return None

        if src:
            ext = Path(src).suffix.lower()
            if ext == ".pdf":
                step_kind = "pdf_export"
                desc = f"Export reviewed & corrected copy of {fname} (original PDF preserved)"
            elif ext == ".docx":
                step_kind = "update_docx"
                desc = f"Backup {fname} to .bak and apply corrected document text"
            else:
                step_kind = "patch_file"
                desc = f"Backup {fname} to .bak and apply corrected code/text"
            steps = [
                FixStep(
                    kind=step_kind,
                    target=src,
                    description=desc,
                    payload={"kind": kind, "corrected_text": corr, "filename": fname, "issues_markdown": issues_md},
                )
            ]
        else:
            steps = []

        first_issue = ""
        for ln in issues_md.splitlines():
            clean = re.sub(r"^\s*(?:[-*•]|\d+\.)\s+", "", ln).strip()
            if clean:
                first_issue = clean[:180]
                break

        pf = PendingFix(
            fix_id=f"fix_{uuid.uuid4().hex[:8]}",
            category=kind,
            root_cause=first_issue or f"Issues found in {fname}",
            possible_problems=[first_issue] if first_issue else [f"Detected errors in {fname}"],
            recommended_fixes=[steps[0].description] if steps else ["Use Copy or Save As on the corrected block in HUD"],
            steps=steps,
            source_path=src,
        )
        return self._store_pending(pf, session_id=session_id)

    def save_pending_from_app_issue(
        self,
        app_name: str,
        root_cause: str,
        action: str = "restart_app",
        *,
        extra_problems: Optional[List[str]] = None,
        session_id: str = "default",
    ) -> PendingFix:
        act = action if action in ("restart_app", "close_app", "open_app") else "restart_app"
        label = pc_controller._resolve_app_meta(app_name).get("label", app_name.title())
        pids = _count_running_app(app_name)
        problems = list(extra_problems or [])
        if not problems:
            if pids:
                problems.append(f"{label} currently has {len(pids)} active process(es) (possibly hung/stale)")
            else:
                problems.append(f"{label} is not currently running or failed to start")
            problems.append("Stale window handle, GPU/renderer hang, or locked cache state")

        desc_map = {
            "restart_app": f"Force-close hung {label} processes, verify exit, and relaunch cleanly",
            "close_app": f"Terminate {label} processes and verify clean exit",
            "open_app": f"Launch {label} and verify active process",
        }
        pf = PendingFix(
            fix_id=f"fix_{uuid.uuid4().hex[:8]}",
            category="app",
            root_cause=root_cause or f"{label} issue detected",
            possible_problems=problems,
            recommended_fixes=[desc_map[act]],
            steps=[FixStep(kind=act, target=app_name, description=desc_map[act])],
        )
        return self._store_pending(pf, session_id=session_id)

    def diagnose_issue(
        self,
        text: str,
        *,
        file_path: Optional[Path] = None,
        session_id: str = "default",
    ) -> Optional[PendingFix]:
        raw = (text or "").strip()
        low = raw.lower()

        m_mod = re.search(r"No module named ['\"]([A-Za-z0-9_.-]+)['\"]", raw)
        if m_mod:
            mod_name = m_mod.group(1).split(".")[0]
            pip_name = _MODULE_TO_PIP.get(mod_name, mod_name)
            pf = PendingFix(
                fix_id=f"fix_{uuid.uuid4().hex[:8]}",
                category="package",
                root_cause=f"Missing Python dependency '{mod_name}' (pip package '{pip_name}')",
                possible_problems=[
                    f"Package '{pip_name}' is not installed in the active Python interpreter ({sys.executable})",
                    "Virtual environment mismatch or incomplete setup",
                ],
                recommended_fixes=[
                    f"Install '{pip_name}' via pip and verify it imports cleanly",
                ],
                steps=[
                    FixStep(
                        kind="pip_install",
                        target=pip_name,
                        description=f"Install Python package '{pip_name}' and verify import of '{mod_name}'",
                        payload={"module_name": mod_name},
                    )
                ],
            )
            return self._store_pending(pf, session_id=session_id)

        if file_path is not None and file_path.is_file():
            ext = file_path.suffix.lower()
            t_type = "doc" if ext in (".docx", ".doc", ".txt", ".md", ".csv") else "code"
            local_res = run_all_local(t_type, file_path)
            probs = [f"{('Line ' + str(it.line) + ': ') if it.line else ''}{it.message}" for it in local_res.report.issues[:6]]
            if not probs:
                probs = [f"No deterministic local syntax errors in {file_path.name}; deeper logic/runtime check recommended."]
            pf = PendingFix(
                fix_id=f"fix_{uuid.uuid4().hex[:8]}",
                category=t_type,
                root_cause=probs[0],
                possible_problems=probs,
                recommended_fixes=[f"Generate corrected patch for {file_path.name}, save .bak backup, apply, and re-verify"],
                steps=[],
                source_path=str(file_path.resolve()),
            )
            return self._store_pending(pf, session_id=session_id)

        app_keywords = (
            ("chrome", "chrome"),
            ("google chrome", "chrome"),
            ("edge", "edge"),
            ("brave", "brave"),
            ("firefox", "firefox"),
            ("spotify", "spotify"),
            ("discord", "discord"),
            ("whatsapp", "whatsapp"),
            ("vscode", "vscode"),
            ("vs code", "vscode"),
            ("explorer", "explorer"),
            ("steam", "steam"),
            ("obs", "obs"),
            ("prime video", "prime video"),
            ("notepad", "notepad"),
        )
        matched_app = ""
        for kw, canon in app_keywords:
            if kw in low:
                matched_app = canon
                break
        if matched_app and any(
            sig in low
            for sig in ("not opening", "won't open", "stuck", "hang", "freeze", "frozen", "crash", "not responding", "nahi khul", "nahi chal", "band ho", "error", "slow", "glitch")
        ):
            label = pc_controller._resolve_app_meta(matched_app).get("label", matched_app.title())
            pids = _count_running_app(matched_app)
            if pids:
                rc = f"{label} has {len(pids)} running background process(es) that may be hung or blocking relaunch."
                act = "restart_app"
            else:
                rc = f"{label} is not currently running; launch failure or stale lock file is likely."
                act = "open_app"
            probs = [rc, "Stale cache/lock file or unresponsive renderer/GPU subprocess", "Temporary OS window-focus conflict"]
            return self.save_pending_from_app_issue(matched_app, rc, action=act, extra_problems=probs, session_id=session_id)

        return None

    def queue_email_reply(self, draft: Dict[str, Any], *, session_id: str = "default") -> PendingFix:
        to_email = str(draft.get("to_email") or "").strip()
        subj = str(draft.get("subject") or "Re: Message").strip()
        prov = str(draft.get("provider") or "gmail").lower()
        pf = PendingFix(
            fix_id=f"mail_{uuid.uuid4().hex[:8]}",
            category="email",
            root_cause=f"Ready to send {prov.upper()} reply to {to_email} ({subj})",
            possible_problems=[f"Sending an external email to {to_email} cannot be undone once dispatched."],
            recommended_fixes=[f"Verify recipient, subject, and reply body, then say 'send it' / 'confirm karo' to send or 'cancel' to abort."],
            steps=[
                FixStep(
                    kind="send_email",
                    target=to_email,
                    description=f"Send {prov.upper()} reply to {to_email} — Subject: {subj}",
                    payload=dict(draft),
                    destructive=False,
                )
            ],
            awaiting_confirmation=True,
        )
        return self._store_pending(pf, session_id=session_id)

    def queue_cross_device_action(self, app_name: str, query: str, target: str, *, session_id: str = "default") -> PendingFix:
        desc = f"Switch {target} to {app_name}" + (f" and search '{query}'" if query else "")
        pf = PendingFix(
            fix_id=f"dev_{uuid.uuid4().hex[:8]}",
            category="playback",
            root_cause=desc,
            possible_problems=[f"Active stream or current TV input on {target} will be interrupted."],
            recommended_fixes=[f"Say 'Karo Tum' to proceed ({desc})."],
            steps=[
                FixStep(
                    kind="switch_playback",
                    target=app_name,
                    description=desc,
                    payload={"app": app_name, "query": query, "target": target},
                )
            ],
        )
        return self._store_pending(pf, session_id=session_id)

    def _run_step(self, step: FixStep, *, confirmed_destructive: bool, exports_dir: Path) -> Tuple[bool, str, str]:
        if step.destructive and not confirmed_destructive:
            return False, f"Blocked destructive step pending explicit confirmation: {step.description}", ""

        k = step.kind
        if k in ("patch_file", "update_docx", "pdf_export"):
            res = apply_review_changes(
                step.target,
                str(step.payload.get("corrected_text") or ""),
                kind=str(step.payload.get("kind") or "code"),
                original_filename=str(step.payload.get("filename") or ""),
                issues_markdown=str(step.payload.get("issues_markdown") or ""),
                exports_dir=exports_dir,
            )
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), str(res.get("backup_path") or "")

        if k == "restart_app":
            res = pc_controller.restart_app(step.target)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), ""

        if k == "close_app":
            res = pc_controller.close_app(step.target)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), ""

        if k == "open_app":
            res = pc_controller.open_app(step.target)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), ""

        if k == "clear_cache":
            p = Path(step.target)
            if not _is_safe_cache_path(p):
                return False, f"Blocked deleting non-cache path for safety: {p}", ""
            if p.is_file():
                p.unlink(missing_ok=True)
                return True, f"Removed stale lock/cache file: {p.name}", ""
            return True, f"No stale lock/cache file present at {p.name}", ""

        if k == "pip_install":
            pkg = step.target.strip()
            if not _SAFE_PKG_RE.match(pkg):
                return False, f"Refused unsafe package specifier: {pkg}", ""
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "pip", "install", pkg, "--quiet"],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    creationflags=flags,
                )
                out_tail = (proc.stderr or proc.stdout or "").strip()[:300]
                if proc.returncode == 0:
                    event_bus.log("INFO", "auto_fixer", f"pip install {pkg} succeeded.")
                    return True, f"Installed Python package '{pkg}'.", ""
                event_bus.log("ERROR", "auto_fixer", f"pip install {pkg} failed: {out_tail}")
                return False, f"pip install '{pkg}' failed: {out_tail}", ""
            except Exception as exc:
                event_bus.log("ERROR", "auto_fixer", f"pip install {pkg} exception: {exc}", exc)
                return False, f"pip install '{pkg}' error: {exc}", ""

        if k == "send_email":
            from mail_assistant import mail_assistant

            s_res = mail_assistant.send_reply(step.payload or {})
            if s_res.get("ok"):
                return True, str(s_res.get("message") or f"Sent email to {step.target}."), ""
            return False, str(s_res.get("message") or s_res.get("error") or "Email send failed."), ""

        if k == "switch_playback":
            from home_controller import home_controller
            from media_controller import media_controller

            p = step.payload or {}
            app_n = str(p.get("app") or step.target)
            qry = str(p.get("query") or "")
            tgt = str(p.get("target") or "laptop")
            notes: List[str] = []
            ok_any = False
            if tgt in ("laptop", "both"):
                lr = media_controller.open_laptop_app_or_ott(app_n, qry)
                ok_any = ok_any or bool(lr.get("ok"))
                notes.append(f"Laptop: {lr.get('message', '')}")
            if tgt in ("tv", "both"):
                tr = home_controller.tv_search_and_open(qry, app_name=app_n) if qry else home_controller.tv_open_app(app_n)
                ok_any = ok_any or bool(tr.get("ok"))
                notes.append(f"TV: {tr.get('message', '')}")
            return ok_any, " | ".join(notes), ""

        return False, f"Unknown fix step kind: {k}", ""

    def _verify_after_fix(self, pf: PendingFix) -> Tuple[bool, str]:
        if not pf.steps:
            return False, "No executable steps ran."
        notes: List[str] = []
        all_ok = True
        for st in pf.steps:
            if st.kind == "patch_file":
                p = Path(st.target)
                if not p.is_file():
                    all_ok = False
                    notes.append(f"FAIL: {p.name} missing after patch")
                    continue
                check = run_all_local("code", p)
                err_items = [it for it in check.report.issues if it.severity == "error"]
                if err_items:
                    all_ok = False
                    notes.append(f"WARN: {p.name} still has {len(err_items)} error(s): {err_items[0].message}")
                else:
                    notes.append(f"PASS: {p.name} passed local checks ({', '.join(check.report.tools_run)})")
            elif st.kind == "update_docx":
                p = Path(st.target)
                try:
                    if _docx is not None:
                        d = _docx.Document(str(p))
                        para_cnt = sum(1 for para in d.paragraphs if (para.text or "").strip())
                        notes.append(f"PASS: {p.name} reopened cleanly ({para_cnt} paragraph(s))")
                    else:
                        notes.append(f"PASS: {p.name} exists ({p.stat().st_size} bytes)")
                except Exception as exc:
                    all_ok = False
                    notes.append(f"FAIL: {p.name} unreadable: {exc}")
            elif st.kind in ("restart_app", "open_app"):
                time.sleep(0.4)
                pids = _count_running_app(st.target)
                if pids:
                    notes.append(f"PASS: {st.target} running (PID(s): {pids[:4]})")
                else:
                    all_ok = False
                    notes.append(f"WARN: {st.target} process not detected yet after launch")
            elif st.kind == "close_app":
                pids = _count_running_app(st.target)
                if not pids:
                    notes.append(f"PASS: {st.target} fully closed (0 running processes)")
                else:
                    all_ok = False
                    notes.append(f"WARN: {st.target} still has PID(s): {pids[:4]}")
            elif st.kind == "pip_install":
                mod_name = str(st.payload.get("module_name") or st.target.split("[")[0])
                importlib.invalidate_caches()
                spec = importlib.util.find_spec(mod_name)
                if spec is not None:
                    notes.append(f"PASS: Python module '{mod_name}' is now importable")
                else:
                    all_ok = False
                    notes.append(f"WARN: module '{mod_name}' still not found via find_spec")
            elif st.kind == "pdf_export":
                notes.append("PASS: Annotated review copy exported; original PDF preserved untouched")
            elif st.kind == "send_email":
                notes.append(f"PASS: Reply dispatched to {st.target}")
            elif st.kind == "switch_playback":
                notes.append(f"PASS: Switched playback target to {st.target}")
        return all_ok, "; ".join(notes)

    def execute_pending_fix(
        self,
        session_id: str = "default",
        *,
        confirmed_destructive: bool = False,
        explicit_confirmed: bool = False,
        exports_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            pf = self._pending.get(session_id)
        if pf is None:
            return {
                "ok": False,
                "no_pending": True,
                "message": "No pending fix queued yet, Boss. Describe the issue or run 'debug'/'review' first.",
            }
        if not pf.steps:
            return {
                "ok": False,
                "needs_manual_save": True,
                "message": "This issue has no writable file target to patch automatically. Use Copy or Save As in the HUD, Boss.",
            }

        cons = assess_consequences(pf)
        if cons.requires_explicit_confirm and not explicit_confirmed:
            with self._lock:
                pf.awaiting_confirmation = True
            event_bus.emit("autofix_pending", pf.to_dict())
            confirm_md = (
                f"{cons.format_markdown()}\n\n"
                f"Execution paused for safety, Boss. Say **\"haan karo\"**, **\"confirm karo\"**, or **\"proceed anyway\"** to continue — or **\"cancel\"** / **\"ruk jao\"** to abort."
            )
            spoken = f"Warning Boss, risk level {cons.risk_level}. {cons.top_risk_summary} Say confirm karo to proceed, ya cancel bol do."
            event_bus.log("WARNING", "auto_fixer", f"Paused {pf.fix_id} pending explicit confirmation (risk={cons.risk_level}).")
            return {
                "ok": True,
                "awaiting_confirmation": True,
                "risk_level": cons.risk_level,
                "consequences": cons.to_dict(),
                "fix_id": pf.fix_id,
                "summary_markdown": confirm_md,
                "spoken_summary": spoken,
                "message": spoken,
            }

        out_exports = exports_dir or (Path(__file__).resolve().parent / "exports")
        actions_taken: List[str] = []
        backup_paths: List[str] = []
        step_ok_all = True
        for st in pf.steps:
            ok, msg, bak = self._run_step(st, confirmed_destructive=confirmed_destructive, exports_dir=out_exports)
            actions_taken.append(msg)
            if bak:
                backup_paths.append(bak)
            if not ok:
                step_ok_all = False
                break

        verify_ok, verify_note = self._verify_after_fix(pf) if step_ok_all else (False, "Verification skipped because a fix step failed.")
        overall_ok = step_ok_all and verify_ok

        if backup_paths:
            pf.backup_path = backup_paths[0]
        with self._lock:
            pf.awaiting_confirmation = False
        if overall_ok:
            self.clear_pending(session_id)

        bak_md = "\n".join(f"- `{bp}`" for bp in backup_paths) if backup_paths else "- None needed"
        actions_md = "\n".join(f"- {ln}" for ln in actions_taken)
        badge = "PASS" if verify_ok else "WARN"
        summary_md = (
            f"{cons.format_markdown()}\n\n"
            f"### Root Cause\n- {pf.root_cause}\n\n"
            f"### Actions Taken\n{actions_md}\n\n"
            f"### Verification Result\n- **{badge}:** {verify_note}\n\n"
            f"### Backup Path\n{bak_md}"
        )
        spoken = (
            f"Issue fix kar diya hai, Boss — verification pass ho gaya."
            if overall_ok
            else f"Fix step run kiya, lekin verification mein issue hai: {verify_note[:90]}."
        )
        event_bus.log("INFO" if overall_ok else "WARNING", "auto_fixer", f"Auto-fix {pf.fix_id} ({'PASS' if overall_ok else 'WARN'}, risk={cons.risk_level}): {verify_note}")
        return {
            "ok": overall_ok,
            "verified": verify_ok,
            "risk_level": cons.risk_level,
            "consequences": cons.to_dict(),
            "fix_id": pf.fix_id,
            "root_cause": pf.root_cause,
            "actions_taken": actions_taken,
            "verification": verify_note,
            "backup_path": backup_paths[0] if backup_paths else "",
            "summary_markdown": summary_md,
            "spoken_summary": spoken,
            "message": spoken,
        }

    def polish_doc_file(self, file_path: Path, *, apply_changes: bool = True) -> Dict[str, Any]:
        target = Path(file_path).resolve()
        if not target.is_file():
            return {"ok": False, "error": "file_not_found", "message": f"File not found: {target}"}
        ext = target.suffix.lower()
        if ext not in (".txt", ".md"):
            local_res = run_all_local("doc", target)
            return {
                "ok": True,
                "changed": False,
                "tag": PIPELINE_TAG,
                "remaining_issues": len(local_res.report.issues),
                "changes": [],
                "message": f"Local hygiene scan completed on {target.name} ({len(local_res.report.issues)} issue(s)).",
            }
        raw_text = target.read_text(encoding="utf-8", errors="replace")
        res = polish_text_locally(raw_text)
        backup_path = ""
        if apply_changes and res.get("changed"):
            bak = target.with_suffix(target.suffix + ".bak")
            shutil.copy2(str(target), str(bak))
            backup_path = str(bak)
            target.write_text(res["polished"], encoding="utf-8")
        return {
            "ok": True,
            "file_path": str(target),
            "backup_path": backup_path,
            "changed": bool(res.get("changed")),
            "changes": res.get("changes", []),
            "diff": res.get("diff", ""),
            "remaining_issues": int(res.get("remaining_issues", 0)),
            "tag": PIPELINE_TAG,
        }

auto_fixer = AutoFixer()

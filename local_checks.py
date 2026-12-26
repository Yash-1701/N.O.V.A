from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from local_analyzer import LocalIssue, LocalReport, needs_deep_reasoning, run_local_checks

_SECURITY_RULES: Tuple[Tuple[str, str, str, re.Pattern[str]], ...] = (
    (
        "hardcoded_secret",
        "error",
        "Possible hardcoded secret/API key detected; move it to .env",
        re.compile(
            r"(?:api[_-]?key|secret|password|passwd|token|auth[_-]?key)\s*[:=]\s*[\"'][A-Za-z0-9_\-./+=]{12,}[\"']",
            re.IGNORECASE,
        ),
    ),
    (
        "provider_key_prefix",
        "error",
        "Possible live provider key literal detected (sk-/AIza/ghp_/AKIA)",
        re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"),
    ),
    (
        "unsafe_eval_exec",
        "error",
        "Use of eval()/exec() can execute untrusted code",
        re.compile(r"\b(?:eval|exec)\s*\("),
    ),
    (
        "subprocess_shell_true",
        "warning",
        "subprocess called with shell=True (command injection risk)",
        re.compile(r"\bshell\s*=\s*True\b"),
    ),
    (
        "sql_string_concat",
        "error",
        "Possible SQL query built via string concatenation/formatting (SQL injection risk)",
        re.compile(
            r"(?:SELECT|INSERT|UPDATE|DELETE)\b[^\n]{0,120}(?:\+\s*[A-Za-z_]|f[\"']|%\s*\(|\.format\s*\()",
            re.IGNORECASE,
        ),
    ),
    (
        "unsafe_deserialization",
        "error",
        "Unsafe deserialization detected (pickle/marshal/yaml.load without SafeLoader)",
        re.compile(r"\b(?:pickle\.loads?|marshal\.loads?|cPickle\.loads?)\s*\(|\byaml\.load\s*\((?![^)]*SafeLoader)"),
    ),
    (
        "weak_hash",
        "warning",
        "Weak cryptographic hash (MD5/SHA1) detected; prefer SHA-256 or stronger",
        re.compile(r"\b(?:hashlib\.(?:md5|sha1)|MessageDigest\.getInstance\s*\(\s*[\"'](?:MD5|SHA-?1)[\"']\s*\)|crypto\.createHash\s*\(\s*[\"'](?:md5|sha1)[\"']\s*\))", re.IGNORECASE),
    ),
)

_DOC_SLIP_PATTERNS: Tuple[Tuple[str, str, str, re.Pattern[str]], ...] = (
    (
        "lower_i_pronoun",
        "info",
        "Standalone lowercase pronoun 'i' (should usually be 'I')",
        re.compile(r"(?:^|\s)i(?=\s|'m|'ve|'ll|'d|[.,!?])"),
    ),
    (
        "missing_space_after_punct",
        "info",
        "Missing space after sentence punctuation",
        re.compile(r"[.!?][A-Z][a-z]{1,}"),
    ),
    (
        "unbalanced_parens",
        "warning",
        "Unbalanced parentheses detected in line",
        re.compile(r"\([^)]*$|^[^(]*\)"),
    ),
)

def scan_security_issues(text: str) -> List[LocalIssue]:
    issues: List[LocalIssue] = []
    if not text:
        return issues
    for line_no, raw_ln in enumerate(text.splitlines(), start=1):
        stripped = raw_ln.strip()
        if not stripped or stripped.startswith(("#", "//")):
            continue
        for rule_id, severity, message, pat in _SECURITY_RULES:
            if pat.search(raw_ln):
                issues.append(LocalIssue(line_no, rule_id, severity, message, "local_security"))
    return issues[:25]

def scan_extra_doc_hygiene(text: str) -> List[LocalIssue]:
    issues: List[LocalIssue] = []
    if not text:
        return issues
    for line_no, raw_ln in enumerate(text.splitlines(), start=1):
        if not raw_ln.strip() or raw_ln.strip().startswith(("```", "http://", "https://")):
            continue
        for rule_id, severity, message, pat in _DOC_SLIP_PATTERNS:
            if rule_id == "unbalanced_parens":
                if raw_ln.count("(") != raw_ln.count(")"):
                    issues.append(LocalIssue(line_no, rule_id, severity, message, "doc_hygiene"))
            elif rule_id == "missing_space_after_punct":
                if re.search(r"https?://|[A-Za-z0-9_]\.(?:py|js|ts|html|css|docx|doc|pdf|txt|csv|json|java|kt|cpp|md|png|jpg|exe)\b", raw_ln):
                    continue
                if pat.search(raw_ln):
                    issues.append(LocalIssue(line_no, rule_id, severity, message, "doc_hygiene"))
            else:
                if pat.search(raw_ln):
                    issues.append(LocalIssue(line_no, rule_id, severity, message, "doc_hygiene"))
    return issues[:20]

@dataclass
class AllLocalResult:
    report: LocalReport
    security_issues: List[LocalIssue] = field(default_factory=list)
    extra_doc_issues: List[LocalIssue] = field(default_factory=list)
    has_deterministic_errors: bool = False
    tag: str = "[LOCAL]"

    def to_dict(self) -> Dict[str, Any]:
        d = self.report.to_dict()
        d["security_count"] = len(self.security_issues)
        d["extra_doc_count"] = len(self.extra_doc_issues)
        d["has_deterministic_errors"] = self.has_deterministic_errors
        d["tag"] = self.tag
        return d

    def summary_markdown(self) -> str:
        return self.report.summary_markdown()

def run_all_local(
    target_type: str,
    content_or_path: Union[str, Path, bytes, List[bytes]],
    language: Optional[str] = None,
) -> AllLocalResult:
    base = run_local_checks(target_type, content_or_path, language=language)
    sec_issues: List[LocalIssue] = []
    extra_doc: List[LocalIssue] = []

    if base.target_type == "code":
        sec_issues = scan_security_issues(base.extracted_text)
        if sec_issues:
            base.issues.extend(sec_issues)
            if "local_security" not in base.tools_run:
                base.tools_run.append("local_security")
            base.has_fatal_or_lint_errors = True
    elif base.target_type == "doc":
        extra_doc = scan_extra_doc_hygiene(base.extracted_text)
        if extra_doc:
            base.issues.extend(extra_doc)
            if "doc_hygiene_extra" not in base.tools_run:
                base.tools_run.append("doc_hygiene_extra")
            if any(it.severity in ("error", "warning") for it in extra_doc):
                base.has_fatal_or_lint_errors = True
    elif base.target_type == "screen_ocr" and base.extracted_text:
        sec_issues = scan_security_issues(base.extracted_text)
        if sec_issues:
            base.issues.extend(sec_issues)
            if "local_security" not in base.tools_run:
                base.tools_run.append("local_security")
            base.has_fatal_or_lint_errors = True

    has_det = any(
        it.severity == "error" or it.source in ("ast", "py_compile", "node", "g++", "tsc", "compiler_log")
        for it in base.issues
    )
    return AllLocalResult(
        report=base,
        security_issues=sec_issues,
        extra_doc_issues=extra_doc,
        has_deterministic_errors=has_det,
        tag="[LOCAL]",
    )

def is_security_or_quick_check(text: str) -> bool:
    low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
    return any(
        tok in low
        for tok in (
            "security check",
            "local check",
            "quick lint",
            "syntax only",
            "offline check",
            "sirf syntax",
            "local lint",
            "only lint",
            "local scan",
            "secret check",
        )
    )

def should_return_local_only(
    user_prompt: str,
    result: AllLocalResult,
    *,
    is_multi_frame: bool = False,
    wants_apply: bool = False,
) -> Tuple[bool, str]:
    if wants_apply:
        return False, "wants_apply"
    if is_multi_frame:
        return False, "multi_frame_context"
    if is_security_or_quick_check(user_prompt):
        return True, "explicit_local_or_security_check"
    if needs_deep_reasoning(user_prompt):
        return False, "deep_reasoning_requested"
    if result.has_deterministic_errors and result.report.target_type == "code":
        return True, "deterministic_errors_caught_locally"
    return False, "escalate_for_deeper_reasoning"

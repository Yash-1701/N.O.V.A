from __future__ import annotations

import ast
import io
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    import docx as _docx
except Exception:
    _docx = None

try:
    from rapidocr_onnxruntime import RapidOCR as _RapidOCR
except Exception:
    _RapidOCR = None

try:
    import pytesseract as _pytesseract
except Exception:
    _pytesseract = None

try:
    from PIL import Image as _PILImage
except Exception:
    _PILImage = None

try:
    import language_tool_python as _lt_mod
except Exception:
    _lt_mod = None

_COMMON_TYPOS: Dict[str, str] = {
    "teh": "the",
    "recieve": "receive",
    "seperate": "separate",
    "occured": "occurred",
    "definately": "definitely",
    "documnt": "document",
    "goverment": "government",
    "enviroment": "environment",
    "langauge": "language",
    "functoin": "function",
    "retrun": "return",
    "widht": "width",
    "heigth": "height",
    "tehre": "there",
    "untill": "until",
    "wich": "which",
    "becuase": "because",
    "adress": "address",
    "begining": "beginning",
    "beleive": "believe",
    "calender": "calendar",
    "commitee": "committee",
    "existance": "existence",
    "independant": "independent",
    "necesary": "necessary",
    "neccessary": "necessary",
    "ocassion": "occasion",
    "sucess": "success",
    "tommorow": "tomorrow",
    "truely": "truly",
}

_OCR_ERROR_TOKEN_RE = re.compile(
    r"\b(?:Traceback|SyntaxError|IndentationError|TypeError|NameError|ValueError|KeyError|IndexError|ZeroDivisionError|AttributeError|ImportError|NullPointerException|ArrayIndexOutOfBoundsException|ClassCastException|Segmentation fault|undefined reference|cannot find symbol|error:|FAILED)\b",
    re.IGNORECASE,
)

_COMPILER_ERR_RE = re.compile(
    r"(?:(?P<file>[^\s:]+\.(?:java|kt|c|cpp|cc|h|hpp|js|ts|py)):(?P<line>\d+)(?::\d+)?\s*:\s*(?P<sev>error|warning)\s*:\s*(?P<msg>.+))",
    re.IGNORECASE,
)

@dataclass
class LocalIssue:
    line: int
    rule: str
    severity: str
    message: str
    source: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

@dataclass
class LocalReport:
    source_badge: str = "LOCAL"
    language: str = ""
    target_type: str = "code"
    issues: List[LocalIssue] = field(default_factory=list)
    has_fatal_or_lint_errors: bool = False
    tools_run: List[str] = field(default_factory=list)
    extracted_text: str = ""
    ocr_available: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_badge": self.source_badge,
            "language": self.language,
            "target_type": self.target_type,
            "issues": [it.to_dict() for it in self.issues],
            "has_fatal_or_lint_errors": self.has_fatal_or_lint_errors,
            "tools_run": list(self.tools_run),
            "extracted_text": self.extracted_text[:4000],
            "ocr_available": self.ocr_available,
        }

    def summary_markdown(self) -> str:
        if not self.issues:
            tools_txt = ", ".join(self.tools_run) if self.tools_run else "local checks"
            return f"No local syntax/lint errors found ({tools_txt})."
        lines: List[str] = []
        for it in self.issues[:25]:
            loc = f"Line {it.line}" if it.line > 0 else "General"
            lines.append(f"- [{it.severity.upper()} | {it.source}:{it.rule}] {loc}: {it.message}")
        return "\n".join(lines)

def _run_cmd(cmd: List[str], timeout_s: float = 5.0) -> Tuple[int, str, str]:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            creationflags=flags,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return -1, "", f"timeout after {timeout_s:g}s"
    except Exception as exc:
        return -1, "", str(exc)

def _infer_lang(path_obj: Optional[Path], language: Optional[str]) -> str:
    if language and language.strip():
        return language.strip().lower()
    if path_obj is not None:
        ext_map = {
            ".py": "python", ".pyw": "python",
            ".java": "java", ".kt": "kotlin",
            ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp",
            ".js": "javascript", ".mjs": "javascript", ".jsx": "javascript",
            ".ts": "typescript", ".tsx": "typescript",
            ".html": "html", ".htm": "html", ".css": "css",
            ".docx": "docx", ".doc": "doc", ".txt": "text", ".md": "markdown", ".csv": "csv",
        }
        return ext_map.get(path_obj.suffix.lower(), "text")
    return "text"

def _check_balanced_braces(text: str, source_name: str = "brace_check") -> List[LocalIssue]:
    issues: List[LocalIssue] = []
    pairs = {"{": "}", "(": ")", "[": "]"}
    closing = {"}": "{", ")": "(", "]": "["}
    stack: List[Tuple[str, int]] = []
    in_str: Optional[str] = None
    in_block_cmt = False
    for line_no, raw_ln in enumerate(text.splitlines(), start=1):
        i = 0
        n = len(raw_ln)
        while i < n:
            ch = raw_ln[i]
            nxt = raw_ln[i + 1] if i + 1 < n else ""
            if in_block_cmt:
                if ch == "*" and nxt == "/":
                    in_block_cmt = False
                    i += 2
                    continue
                i += 1
                continue
            if in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
                i += 1
                continue
            if ch == "/" and nxt == "/":
                break
            if ch == "/" and nxt == "*":
                in_block_cmt = True
                i += 2
                continue
            if ch in ('"', "'"):
                in_str = ch
                i += 1
                continue
            if ch in pairs:
                stack.append((ch, line_no))
            elif ch in closing:
                if not stack or stack[-1][0] != closing[ch]:
                    issues.append(LocalIssue(line_no, "unmatched_closer", "error", f"Unmatched closing '{ch}'", source_name))
                else:
                    stack.pop()
            i += 1
    for opener, ln in stack[:5]:
        issues.append(LocalIssue(ln, "unclosed_opener", "error", f"Unclosed '{opener}'", source_name))
    return issues

def _parse_compiler_lines(text: str) -> List[LocalIssue]:
    issues: List[LocalIssue] = []
    for m in _COMPILER_ERR_RE.finditer(text or ""):
        issues.append(
            LocalIssue(
                line=int(m.group("line")),
                rule="compiler",
                severity=m.group("sev").lower(),
                message=f"{Path(m.group('file')).name}: {m.group('msg').strip()}",
                source="compiler_log",
            )
        )
    return issues

def _check_python(code_text: str, file_path: Optional[Path]) -> Tuple[List[LocalIssue], List[str]]:
    issues: List[LocalIssue] = []
    tools: List[str] = ["ast.parse"]
    try:
        ast.parse(code_text, filename=str(file_path) if file_path else "<snippet>")
    except SyntaxError as exc:
        issues.append(
            LocalIssue(
                line=int(exc.lineno or 0),
                rule="SyntaxError",
                severity="error",
                message=str(exc.msg or exc),
                source="ast",
            )
        )

    if file_path and file_path.is_file():
        tools.append("py_compile")
        try:
            py_compile.compile(str(file_path), doraise=True)
        except py_compile.PyCompileError as comp_err:
            if not any(it.source == "ast" for it in issues):
                issues.append(LocalIssue(0, "PyCompileError", "error", str(comp_err)[:220], "py_compile"))

    target_arg = str(file_path) if (file_path and file_path.is_file()) else ""
    tmp_path: Optional[Path] = None
    try:
        if not target_arg and (shutil.which("ruff") or shutil.which("flake8") or shutil.which("mypy")):
            fd, tmp_name = tempfile.mkstemp(suffix=".py")
            os.close(fd)
            tmp_path = Path(tmp_name)
            tmp_path.write_text(code_text, encoding="utf-8")
            target_arg = str(tmp_path)

        if target_arg and shutil.which("ruff"):
            tools.append("ruff")
            rc, out, _ = _run_cmd(["ruff", "check", "--output-format", "concise", target_arg], timeout_s=5.0)
            if rc != 0 and out:
                for ln in out.splitlines()[:15]:
                    m = re.match(r"^.+?:(\d+):\d+:\s*([A-Z]\d+)\s+(.*)$", ln.strip())
                    if m:
                        issues.append(LocalIssue(int(m.group(1)), m.group(2), "warning", m.group(3).strip(), "ruff"))
        elif target_arg and shutil.which("flake8"):
            tools.append("flake8")
            rc, out, _ = _run_cmd(["flake8", target_arg], timeout_s=5.0)
            if rc != 0 and out:
                for ln in out.splitlines()[:15]:
                    m = re.match(r"^.+?:(\d+):\d+:\s*([A-Z]\d+)\s+(.*)$", ln.strip())
                    if m:
                        issues.append(LocalIssue(int(m.group(1)), m.group(2), "warning", m.group(3).strip(), "flake8"))

        if target_arg and shutil.which("mypy") and not any(it.severity == "error" for it in issues):
            tools.append("mypy")
            rc, out, _ = _run_cmd(["mypy", "--no-error-summary", target_arg], timeout_s=5.0)
            if rc != 0 and out:
                for ln in out.splitlines()[:12]:
                    m = re.match(r"^.+?:(\d+):\s*(error|warning):\s*(.+)$", ln.strip(), re.I)
                    if m:
                        issues.append(LocalIssue(int(m.group(1)), "type", m.group(2).lower(), m.group(3).strip(), "mypy"))
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return issues, tools

def _check_js_ts_web(code_text: str, file_path: Optional[Path], lang: str) -> Tuple[List[LocalIssue], List[str]]:
    issues: List[LocalIssue] = []
    tools: List[str] = []
    tmp_path: Optional[Path] = None
    try:
        if lang in ("javascript", "js"):
            node_bin = shutil.which("node")
            if node_bin:
                tools.append("node --check")
                if file_path and file_path.is_file():
                    tgt = str(file_path)
                else:
                    fd, tmp_name = tempfile.mkstemp(suffix=".js")
                    os.close(fd)
                    tmp_path = Path(tmp_name)
                    tmp_path.write_text(code_text, encoding="utf-8")
                    tgt = str(tmp_path)
                rc, _, err = _run_cmd([node_bin, "--check", tgt], timeout_s=5.0)
                if rc != 0 and err:
                    m_ln = re.search(r":(\d+)", err)
                    line_no = int(m_ln.group(1)) if m_ln else 0
                    first_err = next((ln.strip() for ln in err.splitlines() if "Error" in ln), err.splitlines()[0] if err.splitlines() else err)
                    issues.append(LocalIssue(line_no, "SyntaxError", "error", first_err[:220], "node"))
            else:
                tools.append("brace_check")
                issues.extend(_check_balanced_braces(code_text))
        elif lang in ("typescript", "ts"):
            tsc_bin = shutil.which("tsc")
            if tsc_bin and file_path and file_path.is_file():
                tools.append("tsc")
                rc, out, err = _run_cmd([tsc_bin, "--noEmit", str(file_path)], timeout_s=5.0)
                if rc != 0:
                    for ln in (out + "\n" + err).splitlines()[:15]:
                        m = re.search(r"\((\d+),\d+\):\s*(error|warning)\s+(TS\d+):\s*(.+)", ln)
                        if m:
                            issues.append(LocalIssue(int(m.group(1)), m.group(3), m.group(2).lower(), m.group(4).strip(), "tsc"))
            else:
                tools.append("brace_check")
                issues.extend(_check_balanced_braces(code_text))
        elif lang == "css":
            tools.append("brace_check")
            issues.extend(_check_balanced_braces(code_text))
        elif lang == "html":
            tools.append("html_check")
            low = code_text.lower()
            if "<html" in low and "</html>" not in low:
                issues.append(LocalIssue(1, "unclosed_html", "error", "Missing closing </html> tag", "html_check"))
            if "<script" in low and "</script>" not in low:
                issues.append(LocalIssue(1, "unclosed_script", "error", "Missing closing </script> tag", "html_check"))
            if "<style" in low and "</style>" not in low:
                issues.append(LocalIssue(1, "unclosed_style", "error", "Missing closing </style> tag", "html_check"))
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return issues, tools

def _check_c_cpp(code_text: str, file_path: Optional[Path]) -> Tuple[List[LocalIssue], List[str]]:
    issues: List[LocalIssue] = []
    tools: List[str] = []
    gpp = shutil.which("g++")
    if gpp and file_path and file_path.is_file():
        tools.append("g++ -fsyntax-only")
        rc, _, err = _run_cmd([gpp, "-fsyntax-only", str(file_path)], timeout_s=5.0)
        if rc != 0 and err:
            issues.extend(_parse_compiler_lines(err))
            if not issues:
                issues.append(LocalIssue(0, "g++", "error", err.splitlines()[0][:220], "g++"))
    else:
        tools.append("brace_check")
        issues.extend(_check_balanced_braces(code_text))
        issues.extend(_parse_compiler_lines(code_text))
    return issues, tools

def _check_java_kotlin(code_text: str) -> Tuple[List[LocalIssue], List[str]]:
    tools = ["compiler_log", "brace_check"]
    issues = _parse_compiler_lines(code_text)
    issues.extend(_check_balanced_braces(code_text))
    return issues, tools

def _check_document_text(text: str, lang: str) -> Tuple[List[LocalIssue], List[str]]:
    issues: List[LocalIssue] = []
    tools = ["doc_hygiene"]
    lines = text.splitlines()
    for idx, ln in enumerate(lines, start=1):
        if re.search(r"\b([A-Za-z]{2,})\s+\1\b", ln, flags=re.IGNORECASE):
            m = re.search(r"\b([A-Za-z]{2,})\s+\1\b", ln, flags=re.IGNORECASE)
            if m:
                issues.append(LocalIssue(idx, "repeated_word", "warning", f"Repeated word '{m.group(0)}'", "doc_hygiene"))
        if re.search(r"\S  +\S", ln) and not ln.strip().startswith(("|", "```")):
            issues.append(LocalIssue(idx, "double_space", "info", "Multiple consecutive spaces", "doc_hygiene"))
        for word in re.findall(r"[A-Za-z]+", ln):
            corr = _COMMON_TYPOS.get(word.lower())
            if corr:
                issues.append(LocalIssue(idx, "typo", "warning", f"Possible typo '{word}' -> '{corr}'", "doc_hygiene"))
        if lang == "markdown" and re.search(r"\[[^\]]+\]\(\s*\)", ln):
            issues.append(LocalIssue(idx, "broken_link", "warning", "Empty markdown link target", "doc_hygiene"))
    if lang == "markdown" and len(lines) >= 6 and not any(ln.strip().startswith("#") for ln in lines):
        issues.append(LocalIssue(1, "missing_heading", "info", "Long markdown document has no heading", "doc_hygiene"))

    if _lt_mod is not None and text.strip():
        try:
            tools.append("language_tool")
            tool = _lt_mod.LanguageTool("en-US")
            matches = tool.check(text[:4000])
            for m in matches[:12]:
                issues.append(LocalIssue(0, str(getattr(m, "ruleId", "grammar")), "warning", str(getattr(m, "message", "")), "language_tool"))
            tool.close()
        except Exception:
            pass
    return issues[:30], tools

def _run_ocr_on_frames(frames: List[bytes]) -> Tuple[str, List[LocalIssue], List[str], bool]:
    extracted_parts: List[str] = []
    issues: List[LocalIssue] = []
    tools: List[str] = []
    if not frames:
        return "", issues, ["ocr_no_frames"], False

    if _RapidOCR is not None:
        tools.append("rapidocr")
        try:
            ocr = _RapidOCR()
            for idx, b in enumerate(frames[-3:], start=1):
                res, _ = ocr(b)
                if res:
                    chunk = "\n".join(str(row[1]) for row in res if len(row) >= 2 and row[1])
                    if chunk:
                        extracted_parts.append(f"[Frame {idx}]\n{chunk}")
            joined = "\n\n".join(extracted_parts)
            issues.extend(_parse_compiler_lines(joined))
            for ln_no, ln in enumerate(joined.splitlines(), start=1):
                if _OCR_ERROR_TOKEN_RE.search(ln):
                    issues.append(LocalIssue(ln_no, "ocr_error_token", "warning", ln.strip()[:180], "rapidocr"))
            return joined, issues[:20], tools, True
        except Exception:
            pass

    if _pytesseract is not None and _PILImage is not None:
        tools.append("pytesseract")
        try:
            for idx, b in enumerate(frames[-3:], start=1):
                with _PILImage.open(io.BytesIO(b)) as im:
                    txt = str(_pytesseract.image_to_string(im) or "").strip()
                if txt:
                    extracted_parts.append(f"[Frame {idx}]\n{txt}")
            joined = "\n\n".join(extracted_parts)
            issues.extend(_parse_compiler_lines(joined))
            for ln_no, ln in enumerate(joined.splitlines(), start=1):
                if _OCR_ERROR_TOKEN_RE.search(ln):
                    issues.append(LocalIssue(ln_no, "ocr_error_token", "warning", ln.strip()[:180], "pytesseract"))
            return joined, issues[:20], tools, True
        except Exception:
            pass

    return "", issues, ["ocr_unavailable"], False

def run_local_checks(
    target_type: str,
    content_or_path: Union[str, Path, bytes, List[bytes]],
    language: Optional[str] = None,
) -> LocalReport:
    t_type = (target_type or "code").lower().strip()
    if t_type == "screen_ocr":
        frame_list: List[bytes] = []
        if isinstance(content_or_path, bytes):
            frame_list = [content_or_path]
        elif isinstance(content_or_path, list):
            frame_list = [b for b in content_or_path if isinstance(b, (bytes, bytearray))]
        ext_txt, issues, tools, ocr_ok = _run_ocr_on_frames(frame_list)
        has_err = any(it.severity in ("error", "warning") for it in issues)
        return LocalReport(
            source_badge="LOCAL",
            language="ocr",
            target_type="screen_ocr",
            issues=issues,
            has_fatal_or_lint_errors=has_err,
            tools_run=tools,
            extracted_text=ext_txt,
            ocr_available=ocr_ok,
        )

    file_path: Optional[Path] = None
    text = ""
    if isinstance(content_or_path, Path) or (isinstance(content_or_path, str) and len(content_or_path) < 400 and "\n" not in content_or_path and Path(content_or_path).is_file()):
        file_path = Path(str(content_or_path)).resolve()
        if file_path.suffix.lower() == ".docx" and _docx is not None:
            doc = _docx.Document(str(file_path))
            text = "\n".join(p.text for p in doc.paragraphs if p.text is not None)
        else:
            text = file_path.read_text(encoding="utf-8", errors="replace")
    else:
        text = str(content_or_path or "")

    lang = _infer_lang(file_path, language)
    if t_type == "doc" or lang in ("docx", "doc", "text", "markdown", "csv"):
        issues, tools = _check_document_text(text, lang)
        has_err = any(it.severity in ("error", "warning") for it in issues)
        return LocalReport(
            source_badge="LOCAL",
            language=lang,
            target_type="doc",
            issues=issues,
            has_fatal_or_lint_errors=has_err,
            tools_run=tools,
            extracted_text=text[:4000],
        )

    if lang == "python":
        issues, tools = _check_python(text, file_path)
    elif lang in ("java", "kotlin"):
        issues, tools = _check_java_kotlin(text)
    elif lang in ("c", "cpp"):
        issues, tools = _check_c_cpp(text, file_path)
    elif lang in ("javascript", "js", "typescript", "ts", "html", "css"):
        issues, tools = _check_js_ts_web(text, file_path, lang)
    else:
        issues, tools = _check_balanced_braces(text), ["brace_check"]

    has_err = any(it.severity in ("error", "warning") for it in issues)
    return LocalReport(
        source_badge="LOCAL",
        language=lang,
        target_type="code",
        issues=issues,
        has_fatal_or_lint_errors=has_err,
        tools_run=tools,
        extracted_text=text[:4000],
    )

def is_local_only_prompt(text: str) -> bool:
    low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
    return any(
        tok in low
        for tok in (
            "local check",
            "quick lint",
            "syntax only",
            "offline check",
            "sirf syntax",
            "local lint",
            "only lint",
        )
    )

def needs_deep_reasoning(text: str) -> bool:
    low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
    return any(
        tok in low
        for tok in (
            "logic check",
            "suggest something better",
            "refactor",
            "optimize",
            "optimise",
            "explain",
            "rewrite",
            "tone",
            "improve",
            "what can be improved",
            "better alternative",
            "grammar",
            "review",
            "audit",
            "errors batao",
            "bugs batao",
        )
    )

def should_escalate_to_gemini(
    user_prompt: str,
    report: LocalReport,
    *,
    is_multi_frame: bool = False,
) -> Tuple[bool, str]:
    local_only = is_local_only_prompt(user_prompt)
    deep = needs_deep_reasoning(user_prompt)

    if local_only and report.has_fatal_or_lint_errors:
        return False, "local_errors_found"
    if local_only and not deep:
        return False, "local_clean_no_api"
    if is_multi_frame:
        return True, "multi_frame_context"
    if deep:
        return True, "deep_reasoning"
    if not report.has_fatal_or_lint_errors:
        return True, "local_clean_check_logic"
    return True, "escalate_with_local_context"

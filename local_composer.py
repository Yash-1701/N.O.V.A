from __future__ import annotations

import datetime
import difflib
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from local_checks import run_all_local

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "research_cache"
CACHE_FILE = CACHE_DIR / "cache.json"
PIPELINE_TAG = "[RESEARCH -> LOCAL COMPOSE]"
DEFAULT_CACHE_TTL_SEC = 86400

def is_local_compose_only() -> bool:
    raw = str(os.environ.get("NOVA_LOCAL_COMPOSE_ONLY", "true")).strip().lower()
    return raw in ("1", "true", "yes", "on")

def _normalize_key(query: str) -> str:
    cleaned = re.sub(r"\s+", " ", re.sub(r"[^a-zA-Z0-9\s]", " ", (query or "").lower())).strip()
    digest = hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:16]
    return f"{cleaned[:48]}::{digest}"

class ResearchCache:
    def __init__(self, path: Path = CACHE_FILE, ttl_sec: int = DEFAULT_CACHE_TTL_SEC) -> None:
        self._path = path
        self._ttl_sec = ttl_sec
        self._lock = threading.RLock()
        self._data: Dict[str, Dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self._path.is_file():
                self._data = {}
                return
            try:
                loaded = json.loads(self._path.read_text(encoding="utf-8"))
                self._data = loaded if isinstance(loaded, dict) else {}
            except Exception:
                self._data = {}

    def _save(self) -> None:
        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
                tmp.replace(self._path)
            except Exception:
                pass

    def get(self, query: str) -> Optional[Dict[str, Any]]:
        key = _normalize_key(query)
        now = time.time()
        with self._lock:
            entry = self._data.get(key)
            if not entry:
                return None
            if now - float(entry.get("ts") or 0) > self._ttl_sec:
                self._data.pop(key, None)
                self._save()
                return None
            bundle = dict(entry.get("bundle") or {})
            bundle["cache_hit"] = True
            bundle["cached_at"] = entry.get("fetched_at", "")
            return bundle

    def set(self, query: str, bundle: Dict[str, Any]) -> None:
        key = _normalize_key(query)
        now_iso = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        clean_bundle = dict(bundle or {})
        clean_bundle.pop("cache_hit", None)
        clean_bundle["fetched_at"] = clean_bundle.get("fetched_at") or now_iso
        with self._lock:
            self._data[key] = {
                "query": (query or "").strip()[:240],
                "ts": time.time(),
                "fetched_at": now_iso,
                "bundle": clean_bundle,
            }
            if len(self._data) > 200:
                oldest = sorted(self._data.items(), key=lambda kv: float(kv[1].get("ts") or 0))[:-200]
                for old_k, _ in oldest:
                    self._data.pop(old_k, None)
            self._save()

    def clear(self) -> int:
        with self._lock:
            count = len(self._data)
            self._data = {}
            self._save()
            return count

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            active = sum(1 for v in self._data.values() if now - float(v.get("ts") or 0) <= self._ttl_sec)
            return {
                "entries": active,
                "total_stored": len(self._data),
                "cache_file": str(self._path),
                "ttl_sec": self._ttl_sec,
            }

research_cache = ResearchCache()

def _dedupe_strings(items: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for raw in items:
        s = re.sub(r"\s+", " ", str(raw or "")).strip(" -*•\t")
        if not s:
            continue
        norm = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(s)
    return out

def _dedupe_sources(sources: List[Dict[str, str]]) -> List[Dict[str, str]]:
    seen = set()
    out: List[Dict[str, str]] = []
    for src in sources:
        if not isinstance(src, dict):
            continue
        url = str(src.get("url") or "").strip()
        title = str(src.get("title") or url or "Source").strip()
        date_s = str(src.get("date") or "").strip()
        key = (url or title).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"title": title[:160], "url": url, "date": date_s})
    return out

def _extract_json_dict(raw_text: str) -> Optional[Dict[str, Any]]:
    cleaned = (raw_text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", cleaned, flags=re.IGNORECASE)
    if m:
        cleaned = m.group(1)
    else:
        s_idx = cleaned.find("{")
        e_idx = cleaned.rfind("}")
        if s_idx >= 0 and e_idx > s_idx:
            cleaned = cleaned[s_idx : e_idx + 1]
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None

def parse_research_bundle(
    raw_text: str,
    query: str,
    *,
    extra_sources: Optional[List[Dict[str, str]]] = None,
    retrieval_source: str = "gemini_research",
) -> Dict[str, Any]:
    now_iso = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    parsed = _extract_json_dict(raw_text)
    sources: List[Dict[str, str]] = list(extra_sources or [])

    if parsed:
        raw_sources = parsed.get("sources") if isinstance(parsed.get("sources"), list) else []
        for s in raw_sources:
            if isinstance(s, str):
                sources.append({"title": s, "url": s if s.startswith("http") else "", "date": ""})
            elif isinstance(s, dict):
                sources.append({
                    "title": str(s.get("title") or s.get("name") or s.get("url") or "Source"),
                    "url": str(s.get("url") or s.get("link") or ""),
                    "date": str(s.get("date") or ""),
                })

        facts = _dedupe_strings(list(parsed.get("facts") or []))
        entities = _dedupe_strings(list(parsed.get("entities") or []))

        defs_out: List[Dict[str, str]] = []
        for d in (parsed.get("definitions") or []):
            if isinstance(d, dict):
                term = str(d.get("term") or "").strip()
                desc = str(d.get("definition") or d.get("meaning") or "").strip()
                if term and desc:
                    defs_out.append({"term": term, "definition": desc})
            elif isinstance(d, str) and ":" in d:
                term, desc = d.split(":", 1)
                defs_out.append({"term": term.strip(), "definition": desc.strip()})

        metrics_out: List[Dict[str, str]] = []
        for m in (parsed.get("metrics") or []):
            if isinstance(m, dict):
                lbl = str(m.get("label") or m.get("name") or "").strip()
                val = str(m.get("value") or "").strip()
                ctx = str(m.get("context") or m.get("unit") or "").strip()
                if lbl and val:
                    metrics_out.append({"label": lbl, "value": val, "context": ctx})
            elif isinstance(m, str) and m.strip():
                metrics_out.append({"label": "Metric", "value": m.strip(), "context": ""})

        dates_out: List[Dict[str, str]] = []
        for dt in (parsed.get("dates") or []):
            if isinstance(dt, dict):
                d_val = str(dt.get("date") or "").strip()
                ev = str(dt.get("event") or dt.get("description") or "").strip()
                if d_val and ev:
                    dates_out.append({"date": d_val, "event": ev})
            elif isinstance(dt, str) and dt.strip():
                dates_out.append({"date": "Note", "event": dt.strip()})

        sections_out: List[Dict[str, Any]] = []
        for sec in (parsed.get("sections") or []):
            if not isinstance(sec, dict):
                continue
            heading = str(sec.get("heading") or sec.get("title") or "").strip()
            bullets = _dedupe_strings(list(sec.get("bullets") or sec.get("facts") or []))
            callout = str(sec.get("callout") or "").strip()
            table = sec.get("table") if isinstance(sec.get("table"), dict) else None
            if heading or bullets:
                sections_out.append({
                    "heading": heading or "Section",
                    "bullets": bullets,
                    "callout": callout,
                    "table": table,
                })

        direct = str(parsed.get("direct_answer") or "").strip()
        if not direct and facts:
            direct = facts[0]
        title = str(parsed.get("title") or query).strip()
        return {
            "title": title[:140],
            "query": query,
            "direct_answer": direct,
            "facts": facts,
            "definitions": defs_out,
            "metrics": metrics_out,
            "entities": entities,
            "dates": dates_out,
            "sections": sections_out,
            "sources": _dedupe_sources(sources),
            "retrieval_source": retrieval_source,
            "fetched_at": now_iso,
            "cache_hit": False,
        }

    raw_bullets = []
    for ln in (raw_text or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        m_url = re.search(r"(https?://[^\s\)\]>]+)", s)
        if m_url:
            sources.append({"title": s[:80], "url": m_url.group(1), "date": ""})
        raw_bullets.append(re.sub(r"^[-*•\d.]+\s*", "", s))

    facts = _dedupe_strings(raw_bullets)[:12]
    return {
        "title": query[:140],
        "query": query,
        "direct_answer": facts[0] if facts else "No structured facts returned for this query.",
        "facts": facts,
        "definitions": [],
        "metrics": [],
        "entities": [],
        "dates": [],
        "sections": [],
        "sources": _dedupe_sources(sources),
        "retrieval_source": retrieval_source,
        "fetched_at": now_iso,
        "cache_hit": False,
    }

def build_bundle_from_snippets(query: str, snippets: List[str], retrieval_source: str = "live_web_rss") -> Dict[str, Any]:
    facts: List[str] = []
    sources: List[Dict[str, str]] = []
    for sn in snippets:
        s = str(sn or "").strip()
        if not s:
            continue
        m_url = re.search(r"(https?://[^\s\)\]>]+)", s)
        if m_url:
            sources.append({"title": re.sub(r"https?://\S+", "", s).strip(" -—|")[:100] or "Web Source", "url": m_url.group(1), "date": ""})
            s_clean = re.sub(r"\(?https?://[^\s\)\]>]+\)?", "", s).strip(" -—|")
        else:
            s_clean = s
        if s_clean:
            facts.append(s_clean)
    wiki_facts = [f for f in _dedupe_strings(facts) if f.startswith("[Wikipedia")]
    other_facts = [f for f in _dedupe_strings(facts) if not f.startswith("[Wikipedia")]
    deduped = wiki_facts + other_facts
    direct = re.sub(r"^\[Wikipedia[^\]]*\]\s*", "", deduped[0]).strip() if deduped else "No live facts retrieved."
    return {
        "title": query[:140],
        "query": query,
        "direct_answer": direct,
        "facts": deduped,
        "definitions": [],
        "metrics": [],
        "entities": [],
        "dates": [],
        "sections": [],
        "sources": _dedupe_sources(sources),
        "retrieval_source": retrieval_source,
        "fetched_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "cache_hit": False,
    }

def polish_text_locally(text: str) -> Dict[str, Any]:
    original = text or ""
    lines_out: List[str] = []
    changes: List[str] = []

    for ln_idx, raw_ln in enumerate(original.splitlines(), start=1):
        ln = raw_ln
        m_lead = re.match(r"^(\s*)(.*)$", ln)
        lead = m_lead.group(1) if m_lead else ""
        body = m_lead.group(2) if m_lead else ln

        if body and not body.lstrip().startswith(("```", "|", "http://", "https://")):
            new_body = re.sub(r"  +", " ", body)
            if new_body != body:
                changes.append(f"Line {ln_idx}: collapsed extra spaces")
                body = new_body

            def _fix_punct(m: re.Match[str]) -> str:
                seg = m.group(0)
                return f"{seg[0]} {seg[1:]}"

            if not re.search(r"https?://|[A-Za-z0-9_]\.(?:py|js|ts|html|css|docx|doc|pdf|txt|csv|json|java|kt|cpp|md|png|jpg|exe)\b", body):
                new_body = re.sub(r"([.!?])([A-Z][a-z]+)", _fix_punct, body)
                if new_body != body:
                    changes.append(f"Line {ln_idx}: inserted missing space after punctuation")
                    body = new_body

            new_body = re.sub(r"(^|\s)i(?=\s|'m|'ve|'ll|'d|[.,!?])", r"\1I", body)
            if new_body != body:
                changes.append(f"Line {ln_idx}: capitalized standalone 'I'")
                body = new_body

            new_body = re.sub(r"\b([A-Za-z]{2,})\s+\1\b", r"\1", body, flags=re.IGNORECASE)
            if new_body != body:
                changes.append(f"Line {ln_idx}: removed duplicate adjacent word")
                body = new_body

        lines_out.append(lead + body)

    polished = "\n".join(lines_out)
    collapsed = re.sub(r"\n{3,}", "\n\n", polished)
    if collapsed != polished:
        changes.append("Document: normalized excessive blank lines")
        polished = collapsed

    diff_lines = list(
        difflib.unified_diff(
            original.splitlines(),
            polished.splitlines(),
            fromfile="before",
            tofile="after",
            lineterm="",
        )
    )
    local_res = run_all_local("doc", polished)
    return {
        "original": original,
        "polished": polished,
        "changed": polished != original,
        "changes": changes[:30],
        "diff": "\n".join(diff_lines[:80]),
        "remaining_issues": len(local_res.report.issues),
        "tag": PIPELINE_TAG,
    }

def compose_qa_answer(bundle: Dict[str, Any], freshness_note: str = "") -> Tuple[str, str]:
    cache_tag = " (cached)" if bundle.get("cache_hit") else ""
    badge = f"`{PIPELINE_TAG}`{cache_tag}"
    direct = str(bundle.get("direct_answer") or "").strip()
    facts = _dedupe_strings(list(bundle.get("facts") or []))
    definitions = list(bundle.get("definitions") or [])
    metrics = list(bundle.get("metrics") or [])
    dates = list(bundle.get("dates") or [])
    entities = _dedupe_strings(list(bundle.get("entities") or []))
    sources = _dedupe_sources(list(bundle.get("sources") or []))

    if not direct and facts:
        direct = facts[0]
    polished_direct = polish_text_locally(direct)["polished"] if direct else "No verified facts were returned."

    parts: List[str] = [badge, "", f"**Direct Answer:** {polished_direct}"]

    extra_facts = [f for f in facts if f.lower() != direct.lower()][:8]
    if extra_facts:
        parts.append("")
        parts.append("### Key Points")
        for f in extra_facts:
            parts.append(f"- {polish_text_locally(f)['polished']}")

    if definitions:
        parts.append("")
        parts.append("### Definitions")
        for d in definitions[:6]:
            parts.append(f"- **{d['term']}:** {polish_text_locally(d['definition'])['polished']}")

    if metrics:
        parts.append("")
        parts.append("### Metrics & Figures")
        parts.append("| Metric | Value | Context |")
        parts.append("| --- | --- | --- |")
        for m in metrics[:8]:
            parts.append(f"| {m['label']} | {m['value']} | {m.get('context', '')} |")

    if dates:
        parts.append("")
        parts.append("### Key Dates")
        for dt in dates[:6]:
            parts.append(f"- **{dt['date']}:** {dt['event']}")

    if entities:
        parts.append("")
        parts.append(f"**Entities:** {', '.join(entities[:12])}")

    if sources:
        parts.append("")
        parts.append("### Sources")
        for s in sources[:6]:
            dt_part = f" ({s['date']})" if s.get("date") else ""
            if s.get("url"):
                parts.append(f"- [{s['title']}]({s['url']}){dt_part}")
            else:
                parts.append(f"- {s['title']}{dt_part}")

    if freshness_note:
        parts.append(freshness_note)

    md = "\n".join(parts).strip()
    spoken = polished_direct[:240]
    if len(spoken) >= 238 and "." in spoken:
        spoken = spoken.rsplit(".", 1)[0] + "."
    return md, spoken

def _build_section_markdown(sec: Dict[str, Any], bundle: Dict[str, Any]) -> str:
    lines: List[str] = []
    bullets = _dedupe_strings(list(sec.get("bullets") or []))
    callout = str(sec.get("callout") or "").strip()
    table = sec.get("table") if isinstance(sec.get("table"), dict) else None

    if callout:
        lines.append(f"> **Key Takeaway:** {callout}")
        lines.append("")

    if bullets:
        lines.append("## Key Facts & Analysis")
        for b in bullets:
            lines.append(f"- {b}")
        lines.append("")

    if table and isinstance(table.get("headers"), list) and isinstance(table.get("rows"), list) and table["headers"]:
        hdrs = [str(h).strip() for h in table["headers"]]
        lines.append("## Summary Table")
        lines.append("| " + " | ".join(hdrs) + " |")
        lines.append("| " + " | ".join("---" for _ in hdrs) + " |")
        for row in table["rows"][:15]:
            if isinstance(row, list):
                vals = [str(row[i]) if i < len(row) else "" for i in range(len(hdrs))]
                lines.append("| " + " | ".join(vals) + " |")
        lines.append("")

    body = "\n".join(lines).strip()
    return polish_text_locally(body)["polished"]

def compose_doc_markdown(
    bundle: Dict[str, Any],
    *,
    target_pages: int = 2,
) -> Tuple[str, str, List[Dict[str, str]]]:
    title = str(bundle.get("title") or bundle.get("query") or "NOVA Report").strip()
    direct = str(bundle.get("direct_answer") or "").strip()
    facts = _dedupe_strings(list(bundle.get("facts") or []))
    definitions = list(bundle.get("definitions") or [])
    metrics = list(bundle.get("metrics") or [])
    dates = list(bundle.get("dates") or [])
    entities = _dedupe_strings(list(bundle.get("entities") or []))
    sections = list(bundle.get("sections") or [])
    sources = _dedupe_sources(list(bundle.get("sources") or []))

    chapters: List[Dict[str, str]] = []

    if sections:
        ov_lines: List[str] = []
        if direct:
            ov_lines.append(f"> **Executive Summary:** {direct}")
            ov_lines.append("")
        if facts:
            ov_lines.append("## Core Findings")
            for f in facts[:10]:
                ov_lines.append(f"- {f}")
            ov_lines.append("")
        if definitions:
            ov_lines.append("## Key Definitions")
            for d in definitions[:8]:
                ov_lines.append(f"- **{d['term']}:** {d['definition']}")
            ov_lines.append("")
        if ov_lines:
            chapters.append({"title": "Executive Overview", "content": polish_text_locally("\n".join(ov_lines))["polished"]})

        for sec in sections:
            sec_title = str(sec.get("heading") or "Section").strip()
            sec_body = _build_section_markdown(sec, bundle)
            if sec_body:
                chapters.append({"title": sec_title, "content": sec_body})

        if metrics or dates:
            data_lines: List[str] = []
            if metrics:
                data_lines.append("## Key Metrics")
                data_lines.append("| Metric | Value | Context |")
                data_lines.append("| --- | --- | --- |")
                for m in metrics:
                    data_lines.append(f"| {m['label']} | {m['value']} | {m.get('context', '')} |")
                data_lines.append("")
            if dates:
                data_lines.append("## Timeline & Dates")
                for dt in dates:
                    data_lines.append(f"- **{dt['date']}:** {dt['event']}")
                data_lines.append("")
            chapters.append({"title": "Metrics & Timeline", "content": polish_text_locally("\n".join(data_lines))["polished"]})

        if sources:
            ref_lines = ["## Retrieved Sources"]
            for idx, s in enumerate(sources, start=1):
                dt_part = f" ({s['date']})" if s.get("date") else ""
                url_part = f" — {s['url']}" if s.get("url") else ""
                ref_lines.append(f"{idx}. **{s['title']}**{dt_part}{url_part}")
            chapters.append({"title": "Sources & Citations", "content": "\n".join(ref_lines)})

        combined_md = "\n\n".join(f"# {ch['title']}\n\n{ch['content']}" for ch in chapters)
        return title, combined_md, chapters

    md_lines: List[str] = []
    if direct:
        md_lines.append(f"> **Overview:** {direct}")
        md_lines.append("")
    if facts:
        md_lines.append("## Key Facts")
        for f in facts:
            md_lines.append(f"- {f}")
        md_lines.append("")
    if definitions:
        md_lines.append("## Definitions")
        for d in definitions:
            md_lines.append(f"- **{d['term']}:** {d['definition']}")
        md_lines.append("")
    if metrics:
        md_lines.append("## Metrics & Data")
        md_lines.append("| Metric | Value | Context |")
        md_lines.append("| --- | --- | --- |")
        for m in metrics:
            md_lines.append(f"| {m['label']} | {m['value']} | {m.get('context', '')} |")
        md_lines.append("")
    if dates:
        md_lines.append("## Key Dates")
        for dt in dates:
            md_lines.append(f"- **{dt['date']}:** {dt['event']}")
        md_lines.append("")
    if entities:
        md_lines.append(f"## Key Entities\n{', '.join(entities)}")
        md_lines.append("")
    if sources:
        md_lines.append("## Sources")
        for idx, s in enumerate(sources, start=1):
            url_part = f" — {s['url']}" if s.get("url") else ""
            md_lines.append(f"{idx}. **{s['title']}**{url_part}")

    assembled = polish_text_locally("\n".join(md_lines))["polished"]
    return title, assembled, []

def compose_txt_note(bundle: Dict[str, Any]) -> str:
    title = str(bundle.get("title") or bundle.get("query") or "NOVA Note").strip()
    lines = [
        title.upper(),
        "=" * min(60, len(title)),
        f"Pipeline: {PIPELINE_TAG}",
        "",
    ]
    if bundle.get("direct_answer"):
        lines.append(f"Summary: {bundle['direct_answer']}")
        lines.append("")
    facts = _dedupe_strings(list(bundle.get("facts") or []))
    if facts:
        lines.append("KEY POINTS:")
        for f in facts:
            lines.append(f"  - {f}")
        lines.append("")
    sources = _dedupe_sources(list(bundle.get("sources") or []))
    if sources:
        lines.append("SOURCES:")
        for s in sources:
            lines.append(f"  - {s['title']}" + (f" ({s['url']})" if s.get("url") else ""))
    return polish_text_locally("\n".join(lines))["polished"]

def normalize_numeric_sheet(data: Dict[str, Any], fallback_title: str = "Spreadsheet") -> Dict[str, Any]:
    title = str(data.get("title") or fallback_title).strip()
    fn = str(data.get("filename") or title).strip()
    headers = [str(h).strip() for h in (data.get("headers") or ["Date", "Category", "Description", "Amount"])]
    raw_rows = list(data.get("rows") or [])
    clean_rows: List[List[Any]] = []
    numeric_cols: set[int] = set()

    for r in raw_rows:
        if not isinstance(r, list):
            continue
        out_r: List[Any] = []
        for idx in range(len(headers)):
            v = r[idx] if idx < len(r) else ""
            if isinstance(v, (int, float)):
                numeric_cols.add(idx + 1)
                out_r.append(v)
            elif isinstance(v, str):
                stripped = v.strip().replace(",", "").replace("₹", "").replace("$", "")
                if re.fullmatch(r"-?\d+(?:\.\d+)?", stripped):
                    numeric_cols.add(idx + 1)
                    out_r.append(float(stripped) if "." in stripped else int(stripped))
                else:
                    out_r.append(v.strip())
            else:
                out_r.append(v)
        clean_rows.append(out_r)

    formulas = list(data.get("summary_formulas") or [])
    curr_cols = list(data.get("currency_cols") or [])
    if not formulas:
        for idx, h in enumerate(headers, start=1):
            low_h = h.lower()
            if idx in numeric_cols and any(k in low_h for k in ("amount", "cost", "price", "total", "debit", "credit", "expense", "revenue", "profit", "salary", "value")):
                formulas.append({"col": idx, "formula": "SUM"})
                if idx not in curr_cols:
                    curr_cols.append(idx)

    return {
        "title": title,
        "filename": fn,
        "headers": headers,
        "rows": clean_rows or [["", "No numeric data", "", 0]],
        "summary_formulas": formulas,
        "currency_cols": curr_cols,
        "summary": str(data.get("summary") or f"Structured workbook '{title}' assembled locally via openpyxl.").strip(),
    }

def compose_meet_answer(
    bundle: Dict[str, Any],
    question: str,
    *,
    ocr_context: str = "",
) -> Dict[str, Any]:
    direct = str(bundle.get("direct_answer") or "").strip()
    facts = _dedupe_strings(list(bundle.get("facts") or []))
    definitions = list(bundle.get("definitions") or [])
    if not direct and facts:
        direct = re.sub(r"^\[Wikipedia[^\]]*\]\s*", "", facts[0]).strip()
    direct_clean = polish_text_locally(direct or "No quick verified answer found.")["polished"]

    bullets: List[str] = []
    for f in facts:
        f_clean = re.sub(r"^\[(?:Wikipedia|News)[^\]]*\]\s*", "", f).strip()
        if not f_clean or f_clean.lower() == direct.lower():
            continue
        bullets.append(polish_text_locally(f_clean[:180])["polished"])
        if len(bullets) >= 4:
            break
    if len(bullets) < 2 and definitions:
        for d in definitions:
            bullets.append(f"{d['term']}: {d['definition']}"[:180])
            if len(bullets) >= 4:
                break

    ctx_snippet = ""
    if ocr_context and ocr_context.strip():
        ctx_lines = [ln.strip() for ln in ocr_context.splitlines() if len(ln.strip()) >= 6]
        ctx_snippet = " | ".join(ctx_lines[:2])[:180]

    sources = _dedupe_sources(list(bundle.get("sources") or []))[:3]
    return {
        "question": (question or "").strip(),
        "direct_answer": direct_clean[:260],
        "bullets": bullets[:4],
        "visual_context": ctx_snippet,
        "sources": sources,
        "pipeline_tag": PIPELINE_TAG,
        "cache_hit": bool(bundle.get("cache_hit")),
        "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
    }

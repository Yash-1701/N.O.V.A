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

_NOISE_PATTERNS = re.compile(
    r"\b(?:top\s+\d+\s+videos?|best\s+(?:phones?|laptops?|deals?)|buy\s+now|price\s+in\s+india|unboxing|review\s*[-–|]|coupon|subscribe|click\s+here|sponsored|read\s+more|cookie\s+policy|sign\s+in|log\s+in|pw\s*-\s*pw|medium\s*$)\b",
    re.IGNORECASE,
)

_STOPWORDS = {
    "what", "is", "are", "was", "were", "the", "a", "an", "and", "or", "of", "in", "on", "to", "for",
    "with", "from", "by", "about", "into", "that", "this", "these", "those", "how", "why", "when",
    "where", "who", "which", "does", "do", "did", "can", "could", "should", "would", "difference",
    "between", "compare", "vs", "versus", "explain", "define", "tell", "me", "please", "give", "brief",
}

def _query_keywords(query: str) -> List[str]:
    tokens = re.findall(r"[a-zA-Z0-9+#]{2,}", (query or "").lower())
    return list(dict.fromkeys(t for t in tokens if t not in _STOPWORDS))

def _extract_comparison_pair(query: str) -> Optional[Tuple[str, str]]:
    low = re.sub(r"\s+", " ", (query or "").strip()).strip(" .!?")
    m = re.search(r"\bdifference\s+between\s+(.+?)\s+and\s+(.+?)(?:\s+in\s+.+)?$", low, re.IGNORECASE)
    if m:
        return m.group(1).strip(" ?."), m.group(2).strip(" ?.")
    m = re.search(r"\bcompare\s+(.+?)\s+(?:and|with|to|vs\.?|versus)\s+(.+?)$", low, re.IGNORECASE)
    if m:
        return m.group(1).strip(" ?."), m.group(2).strip(" ?.")
    m = re.search(r"^(.+?)\s+(?:vs\.?|versus)\s+(.+?)$", low, re.IGNORECASE)
    if m:
        return m.group(1).strip(" ?."), m.group(2).strip(" ?.")
    return None

def _clean_snippet_text(raw: str) -> str:
    s = str(raw or "").strip()
    s = re.sub(r"^\[(?:Wikipedia|News)[^\]]*\]\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\(?https?://[^\s\)\]>]+\)?", "", s)
    s = re.sub(r"\s+[-–|]\s+(?:Medium|YouTube|Reddit|Quora|PW|NDTV|Forbes|India Today)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip(" -*•|")
    return s

def _looks_truncated_or_noisy(text: str, query: str) -> bool:
    if not text or len(text) < 20:
        return True
    if _NOISE_PATTERNS.search(text):
        return True
    if re.search(r"\b(?:apple\s+iigs|cd-rom|dvd-rom|blu-ray|floppy\s+disk|smartphone\s+review)\b", text.lower()):
        if not re.search(r"\b(?:apple|iigs|cd-rom|dvd|blu-ray|floppy|phone|review)\b", (query or "").lower()):
            return True
    words = text.split()
    if words and words[-1].lower().strip(",;:") in ("is", "are", "was", "were", "also", "and", "or", "the", "a", "an", "to", "of", "in", "for", "with", "that", "which", "as", "by"):
        return True
    if re.match(r"^[a-z]", text) and not re.match(r"^(?:e\.g\.|i\.e\.|macOS|iOS|iPhone|eBPF|n8n)", text):
        if len(words) < 8:
            return True
    return False

def _relevance_score(text: str, keywords: List[str]) -> float:
    if not keywords:
        return 1.0
    low = text.lower()
    hits = sum(1 for kw in keywords if re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", low))
    return hits / len(keywords)

def _filter_quality_facts(raw_facts: List[str], query: str, *, min_score: float = 0.25) -> List[str]:
    keywords = _query_keywords(query)
    scored: List[Tuple[float, str]] = []
    for rf in _dedupe_strings(raw_facts):
        cleaned = _clean_snippet_text(rf)
        if _looks_truncated_or_noisy(cleaned, query):
            continue
        score = _relevance_score(cleaned, keywords)
        if keywords and score < min_score:
            continue
        scored.append((score, cleaned))
    scored.sort(key=lambda pair: (-pair[0], len(pair[1])))
    return [txt for _, txt in scored]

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
        comp_raw = parsed.get("comparison") if isinstance(parsed.get("comparison"), dict) else None
        comp_clean = None
        if comp_raw and isinstance(comp_raw.get("rows"), list) and comp_raw.get("rows"):
            comp_clean = {
                "left": str(comp_raw.get("left") or "Option A").strip(),
                "right": str(comp_raw.get("right") or "Option B").strip(),
                "rows": [
                    {
                        "aspect": str(r.get("aspect") or "").strip(),
                        "left": str(r.get("left") or "").strip(),
                        "right": str(r.get("right") or "").strip(),
                    }
                    for r in comp_raw["rows"][:8]
                    if isinstance(r, dict) and (r.get("aspect") or r.get("left") or r.get("right"))
                ],
            }
        return {
            "title": title[:140],
            "query": query,
            "direct_answer": direct,
            "facts": facts,
            "definitions": defs_out,
            "comparison": comp_clean,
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
    filtered_wiki = _filter_quality_facts(wiki_facts, query, min_score=0.45)
    filtered_other = _filter_quality_facts(other_facts, query, min_score=0.45)
    deduped = filtered_wiki + filtered_other
    direct = deduped[0] if deduped else ""
    return {
        "title": query[:140],
        "query": query,
        "direct_answer": direct,
        "facts": deduped,
        "quality_low": len(deduped) == 0,
        "definitions": [],
        "comparison": None,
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
    query = str(bundle.get("query") or bundle.get("title") or "").strip()
    cache_tag = " (cached)" if bundle.get("cache_hit") else ""
    badge = f"`{PIPELINE_TAG}`{cache_tag}"
    direct_raw = _clean_snippet_text(str(bundle.get("direct_answer") or ""))
    raw_facts = list(bundle.get("facts") or [])
    facts = _filter_quality_facts(raw_facts, query, min_score=0.2) if raw_facts else []
    definitions = list(bundle.get("definitions") or [])
    comparison = bundle.get("comparison") if isinstance(bundle.get("comparison"), dict) else None
    metrics = list(bundle.get("metrics") or [])
    dates = list(bundle.get("dates") or [])
    entities = _dedupe_strings(list(bundle.get("entities") or []))
    sources = _dedupe_sources(list(bundle.get("sources") or []))

    if _looks_truncated_or_noisy(direct_raw, query):
        direct_raw = facts[0] if facts else ""

    if not direct_raw and not facts and not definitions and not (comparison and comparison.get("rows")):
        unverified = (
            f"I couldn't verify clean, reliable facts for **\"{query}\"** from the retrieved snippets without risking inaccurate or unrelated details."
        )
        return f"{badge}\n\n{unverified}", f"I couldn't verify reliable facts for {query} right now, Boss."

    polished_direct = polish_text_locally(direct_raw or (facts[0] if facts else ""))["polished"]
    parts: List[str] = [badge, "", f"**Direct Answer:** {polished_direct}"]

    if comparison and comparison.get("rows"):
        left_h = comparison.get("left") or "Option A"
        right_h = comparison.get("right") or "Option B"
        parts.append("")
        parts.append(f"### {left_h} vs {right_h}")
        parts.append(f"| Aspect | {left_h} | {right_h} |")
        parts.append("| --- | --- | --- |")
        for row in comparison["rows"][:6]:
            parts.append(f"| {row.get('aspect', '')} | {row.get('left', '')} | {row.get('right', '')} |")
    elif definitions and _extract_comparison_pair(query) and len(definitions) >= 2:
        d1, d2 = definitions[0], definitions[1]
        parts.append("")
        parts.append(f"### {d1['term']} vs {d2['term']}")
        parts.append(f"| Term | Key Definition |")
        parts.append("| --- | --- |")
        parts.append(f"| **{d1['term']}** | {polish_text_locally(d1['definition'])['polished']} |")
        parts.append(f"| **{d2['term']}** | {polish_text_locally(d2['definition'])['polished']} |")

    extra_facts = [f for f in facts if f.lower() != direct_raw.lower()][: (3 if comparison else 6)]
    if extra_facts:
        parts.append("")
        parts.append("### Key Points")
        for f in extra_facts:
            parts.append(f"- {polish_text_locally(f)['polished']}")

    if definitions and not (comparison and comparison.get("rows")):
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
        parts.append(f"**Entities:** {', '.join(entities[:10])}")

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
        clean_co = re.sub(r"^(?:Key\s+Takeaway|Executive\s+Summary)\s*:\s*", "", callout, flags=re.IGNORECASE).strip()
        if clean_co:
            lines.append(clean_co)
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
            ov_lines.append(direct)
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
        md_lines.append(direct)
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
    direct_raw = _clean_snippet_text(str(bundle.get("direct_answer") or ""))
    facts = _filter_quality_facts(list(bundle.get("facts") or []), question, min_score=0.2)
    definitions = list(bundle.get("definitions") or [])
    comparison = bundle.get("comparison") if isinstance(bundle.get("comparison"), dict) else None

    if _looks_truncated_or_noisy(direct_raw, question):
        direct_raw = facts[0] if facts else ""
    if not direct_raw and definitions:
        direct_raw = f"{definitions[0]['term']}: {definitions[0]['definition']}"
    direct_clean = polish_text_locally(direct_raw or f"Could not verify clean facts for '{question}'.")["polished"]

    bullets: List[str] = []
    if comparison and comparison.get("rows"):
        for r in comparison["rows"][:3]:
            bullets.append(f"{r.get('aspect', 'Point')}: {r.get('left', '')} vs {r.get('right', '')}"[:160])
    if len(bullets) < 3:
        for f in facts:
            if f.lower() == direct_raw.lower():
                continue
            bullets.append(polish_text_locally(f[:160])["polished"])
            if len(bullets) >= 3:
                break
    if len(bullets) < 3 and definitions:
        for d in definitions:
            line = f"{d['term']}: {d['definition']}"[:160]
            if line not in bullets:
                bullets.append(line)
            if len(bullets) >= 3:
                break

    ctx_snippet = ""
    if ocr_context and ocr_context.strip():
        ctx_lines = [ln.strip() for ln in ocr_context.splitlines() if len(ln.strip()) >= 6]
        ctx_snippet = " | ".join(ctx_lines[:2])[:150]

    if comparison and comparison.get("rows"):
        tbl_lines = [
            f"| Feature | {comparison.get('left') or 'Option A'} | {comparison.get('right') or 'Option B'} |",
            "| --- | --- | --- |",
        ]
        for r in comparison["rows"][:8]:
            tbl_lines.append(f"| {r.get('aspect', 'Feature')} | {r.get('left', '')} | {r.get('right', '')} |")
        full_parts = [direct_clean] + [""] + tbl_lines
        if bullets:
            full_parts.extend(["", *[f"- {b}" for b in bullets[:3]]])
        full_text_str = "\n".join(full_parts)
    else:
        full_text_str = "\n".join([direct_clean] + ([""] + [f"- {b}" for b in bullets[:3]] if bullets else []))

    return {
        "question": (question or "").strip(),
        "direct_answer": direct_clean[:220],
        "full_text": full_text_str,
        "bullets": bullets[:3],
        "visual_context": ctx_snippet,
        "pipeline_tag": PIPELINE_TAG,
        "cache_hit": bool(bundle.get("cache_hit")),
        "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
    }

def compose_meet_code_answer(question: str, raw_response: str) -> Dict[str, Any]:
    raw = (raw_response or "").strip()
    fence_re = re.compile(r"```([a-zA-Z0-9_+#.-]*)[ \t]*\r?\n([\s\S]*?)```")
    blocks: List[Tuple[str, str]] = []
    prose_parts: List[str] = []
    pos = 0
    for m in fence_re.finditer(raw):
        before = raw[pos : m.start()].strip()
        if before:
            prose_parts.append(before)
        lang = (m.group(1) or "code").strip().lower()
        code = m.group(2).rstrip("\r\n")
        if code.strip():
            blocks.append((lang, code))
        pos = m.end()
    tail = raw[pos:].strip()
    if tail:
        prose_parts.append(tail)

    explanation_lines: List[str] = []
    for seg in prose_parts:
        for ln in seg.splitlines():
            clean_ln = re.sub(r"\*\*([^*]+)\*\*", r"\1", ln.strip())
            if clean_ln and not clean_ln.upper().startswith(("SPOKEN:", "SUGGESTIONS:")):
                explanation_lines.append(clean_ln)

    parts: List[str] = []
    for lang, code in blocks:
        parts.append(f"```{lang}\n{code}\n```")
    if explanation_lines:
        if parts:
            parts.append("")
        parts.extend(explanation_lines[:6])
    full_text = "\n".join(parts).strip() or raw
    direct = explanation_lines[0] if explanation_lines else (f"Complete {blocks[0][0].upper()} code ready." if blocks else "Code response ready.")
    return {
        "question": (question or "").strip(),
        "direct_answer": direct[:220],
        "full_text": full_text,
        "bullets": [l.lstrip("-*• ").strip() for l in explanation_lines if l.lstrip().startswith(("-", "*", "•"))],
        "visual_context": "",
        "code_blocks": [{"lang": l, "code": c} for l, c in blocks],
        "pipeline_tag": PIPELINE_TAG,
        "cache_hit": False,
        "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
    }

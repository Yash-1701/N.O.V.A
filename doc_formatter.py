from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

from local_checks import run_all_local
from platform_executor import DESKTOP_DIR, _prepare_output_path, launch_platform

try:
    import docx as _docx
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement, parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Inches, Pt, RGBColor
except Exception:
    _docx = None

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as _plt
except Exception:
    _plt = None

try:
    import openpyxl as _openpyxl
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
except Exception:
    _openpyxl = None

BASE_DIR = Path(__file__).resolve().parent
_NAVY = "0F172A"
_CHARCOAL = "1E293B"
_SLATE = "475569"
_TEAL = "0E7490"
_ZEBRA = "F1F5F9"
_BORDER = "CBD5E1"
_AMBER_BG = "FEF3C7"
_AMBER_FG = "92400E"
_MINT_BG = "D1FAE5"
_MINT_FG = "065F46"

def resolve_author(user_prompt: str = "", author_override: Optional[str] = None) -> str:
    if author_override is not None:
        return author_override.strip()
    low = (user_prompt or "").lower()
    if re.search(r"\b(?:no\s+author|without\s+author|blank\s+author|anonymous)\b", low):
        return ""
    m_auth = re.search(r"(?:author\s*(?:name)?\s*[:=]\s*|written\s+by\s+)([A-Z][A-Za-z .'-]{1,40})", user_prompt or "")
    if m_auth:
        cand = m_auth.group(1).strip(" .,-")
        if cand.lower() not in ("nova", "ai", "assistant"):
            return cand
    load_dotenv(BASE_DIR / ".env", override=True)
    return os.getenv("AUTHOR_NAME", "Yash Tiwari").strip()

def detect_doc_subtype(text: str) -> Optional[str]:
    low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
    if not low:
        return None
    if re.search(r"\b(?:email\s+draft|mail\s+draft|draft\s+(?:an?\s+)?(?:email|mail)|write\s+(?:an?\s+)?(?:email|mail)|compose\s+(?:an?\s+)?(?:email|mail))\b", low):
        return "email"
    if re.search(r"\b(?:cover\s+letter|formal\s+letter|resignation\s+letter|leave\s+application|job\s+application|letter|application)\b", low):
        return "letter"
    if re.search(r"\b(?:essay|article)\b", low):
        return "essay"
    if re.search(r"\bbalance\s+sheet\b", low):
        return "balance_sheet"
    if re.search(r"\b(?:tally|trial\s+balance|ledger|journal\s+entry)\b", low):
        return "tally"
    if re.search(r"\b(?:profit\s+(?:and|&)\s+loss|p\s*&\s*l|income\s+statement)\b", low):
        return "pnl"
    if re.search(r"\b(?:excel|spreadsheet|budget|expense\s+sheet|invoice|payroll|tracker)\b", low):
        return "excel"
    if re.search(r"\b(?:research\s+report|analysis\s+report|report|analysis|case\s+study|whitepaper)\b", low):
        return "report"
    return None

def _strip_branding(text: str) -> str:
    s = str(text or "")
    s = re.sub(r"`?\[RESEARCH\s*->\s*LOCAL\s*COMPOSE\]`?\s*(?:\(cached\))?", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\bPrepared\s+by\s+N\.?O\.?V\.?A\.?(?:\s+Desktop\s+Intelligence)?\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\bN\.?O\.?V\.?A\.?\s+Desktop\s+Intelligence\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\bN\.?O\.?V\.?A\.?\s+Research\s+Report\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\bN\.?O\.?V\.?A\.?\s+Report\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\bN\.?O\.?V\.?A\.?\b", "", s)
    return re.sub(r"\s{2,}", " ", s).strip()

SOURCE_LOG_DIR = BASE_DIR / "research_cache" / "source_logs"

def detect_cover_preset(text: str) -> str:
    low = (text or "").lower()
    if re.search(r"\b(?:college\s+lab|lab\s+report|practical|experiment|lab\s+manual|assignment|homework|submission)\b", low):
        return "college_lab"
    if re.search(r"\b(?:business\s+brief|executive\s+brief|executive\s+summary|proposal|memo|brief)\b", low):
        return "business_brief"
    if re.search(r"\b(?:letter|application|cover\s+letter)\b", low):
        return "formal_letter"
    return "research_report"

def _save_source_log(doc_stem: str, sources: List[Dict[str, Any]], query: str) -> str:
    if not sources:
        return ""
    try:
        SOURCE_LOG_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", doc_stem).strip("_")[:56] or "document"
        out_p = SOURCE_LOG_DIR / f"{safe}_sources.json"
        payload = {
            "query": query,
            "saved_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "sources": sources,
        }
        out_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return str(out_p)
    except Exception:
        return ""

def _post_polish_docx(doc: Any, author_name: str) -> Dict[str, Any]:
    fixes = 0
    banned_re = re.compile(
        r"(?:`?\[RESEARCH\s*->\s*LOCAL\s*COMPOSE\]`?(?:\s*\(cached\))?|\bN\.?O\.?V\.?A\.?\b|\bas\s+an\s+ai(?:\s+language\s+model)?\b|Key\s+Takeaway:\s*)",
        re.IGNORECASE,
    )
    for p in doc.paragraphs:
        orig = p.text
        cleaned = banned_re.sub("", orig)
        cleaned = re.sub(r"  +", " ", cleaned)
        if cleaned != orig:
            for r in p.runs:
                r_new = banned_re.sub("", r.text)
                r_new = re.sub(r"  +", " ", r_new)
                if r_new != r.text:
                    r.text = r_new
                    fixes += 1
    bad_tables = 0
    for tbl in doc.tables:
        if tbl.rows:
            expected = len(tbl.rows[0].cells)
            if any(len(row.cells) != expected for row in tbl.rows):
                bad_tables += 1
    try:
        doc.core_properties.author = author_name
        doc.core_properties.last_modified_by = author_name
        doc.core_properties.comments = ""
    except Exception:
        pass
    return {"polish_fixes": fixes, "table_mismatches": bad_tables, "author_verified": str(doc.core_properties.author or "")}

def _clean_sentence(raw: str) -> str:
    s = _strip_branding(raw)
    s = re.sub(r"^\[(?:Wikipedia|News)[^\]]*\]\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*\[\d+(?:\s*,\s*\d+)*\]", "", s)
    s = re.sub(r"^[▎>*•\-\s]+", "", s)
    s = re.sub(r"^(?:Key\s+Takeaway|Executive\s+Summary)\s*:\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s and s[-1] not in ".!?":
        s += "."
    return s

def _facts_to_varied_paragraphs(
    facts: List[str],
    *,
    lead_sentence: str = "",
) -> List[str]:
    cleaned: List[str] = []
    seen = set()
    for f in facts:
        cs = _clean_sentence(f)
        if not cs or len(cs) < 18:
            continue
        k = re.sub(r"[^a-z0-9]+", " ", cs.lower()).strip()
        if not k or k in seen:
            continue
        seen.add(k)
        cleaned.append(cs)
    if lead_sentence:
        ls = _clean_sentence(lead_sentence)
        lk = re.sub(r"[^a-z0-9]+", " ", ls.lower()).strip()
        if ls and lk not in seen:
            cleaned.insert(0, ls)
            seen.add(lk)
    if not cleaned:
        return []

    pattern = (3, 4, 2, 4, 3, 5)
    paras: List[str] = []
    idx = 0
    step = 0
    while idx < len(cleaned):
        take = pattern[step % len(pattern)]
        chunk = cleaned[idx : idx + take]
        paras.append(" ".join(chunk))
        idx += take
        step += 1
    return paras

def _estimate_docx_pages(
    words: int,
    *,
    n_tables: int = 0,
    n_charts: int = 0,
    has_cover: bool = False,
    has_toc: bool = False,
    words_per_page: int = 330,
) -> int:
    body_pages = words / max(200, words_per_page)
    table_pages = n_tables * 0.28
    chart_pages = n_charts * 0.42
    chrome = (1 if has_cover else 0) + (1 if has_toc else 0)
    return max(1, round(chrome + body_pages + table_pages + chart_pages))

def _apply_core_properties(doc: Any, title: str, author: str) -> None:
    try:
        props = doc.core_properties
        props.title = _strip_branding(title)
        props.author = author
        props.last_modified_by = author
        props.comments = ""
        props.subject = ""
        props.keywords = ""
    except Exception:
        pass

def _set_cell_shading(cell: Any, fill_hex: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    for child in list(tcPr):
        if child.tag == qn("w:shd"):
            tcPr.remove(child)
    tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>'))

def _set_cell_margins(cell: Any, top: int = 85, bottom: int = 85, left: int = 120, right: int = 120) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for m_name, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{m_name}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)

def _set_table_borders(table: Any, color_hex: str = _BORDER) -> None:
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{_NAVY}"/>'
        f'<w:bottom w:val="single" w:sz="8" w:space="0" w:color="{_NAVY}"/>'
        f'<w:left w:val="none"/>'
        f'<w:right w:val="none"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideV w:val="none"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(borders)

def _add_p_bottom_border(paragraph: Any, color_hex: str = _TEAL, sz: str = "10") -> None:
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'<w:bottom w:val="single" w:sz="{sz}" w:space="4" w:color="{color_hex}"/>'
        f'</w:pBdr>'
    )
    pPr.append(pBdr)

def _add_p_top_border(paragraph: Any, color_hex: str = _NAVY, sz: str = "24") -> None:
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="{sz}" w:space="8" w:color="{color_hex}"/>'
        f'</w:pBdr>'
    )
    pPr.append(pBdr)

def _add_xml_field(paragraph: Any, field_name: str, font_name: str = "Georgia", font_size: int = 9, color_hex: str = "64748B") -> None:
    run = paragraph.add_run()
    run.font.name = font_name
    run.font.size = Pt(font_size)
    run.font.color.rgb = RGBColor.from_string(color_hex)
    run._r.append(parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="begin"/>'))
    run._r.append(parse_xml(f'<w:instrText {nsdecls("w")} xml:space="preserve"> {field_name} </w:instrText>'))
    run._r.append(parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="separate"/>'))
    run._r.append(parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="end"/>'))

def _add_styled_table(doc: Any, headers: List[str], rows: List[List[Any]], font_name: str = "Georgia") -> None:
    if not headers or not rows:
        return
    tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(tbl)
    for c_idx, h in enumerate(headers):
        cell = tbl.rows[0].cells[c_idx]
        _set_cell_shading(cell, _NAVY)
        _set_cell_margins(cell, top=95, bottom=95, left=125, right=125)
        p = cell.paragraphs[0]
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(_strip_branding(str(h)))
        r.font.name = font_name
        r.bold = True
        r.font.size = Pt(9.5)
        r.font.color.rgb = RGBColor(255, 255, 255)
    for r_idx, r_vals in enumerate(rows, start=1):
        bg = _ZEBRA if r_idx % 2 == 0 else "FFFFFF"
        for c_idx in range(len(headers)):
            cell = tbl.rows[r_idx].cells[c_idx]
            _set_cell_shading(cell, bg)
            _set_cell_margins(cell, top=70, bottom=70, left=125, right=125)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            val = _strip_branding(str(r_vals[c_idx])) if c_idx < len(r_vals) else ""
            r = p.add_run(val)
            r.font.name = font_name
            r.font.size = Pt(9)
            r.font.color.rgb = RGBColor.from_string(_CHARCOAL)
            if c_idx == 0:
                r.bold = True
    sp = doc.add_paragraph()
    sp.paragraph_format.space_after = Pt(6)

def _extract_numeric_value(raw: str) -> Optional[float]:
    s = str(raw or "").strip().replace(",", "")
    m = re.search(r"(-?\d+(?:\.\d+)?)", s)
    if not m:
        return None
    val = float(m.group(1))
    low = s.lower()
    if "trillion" in low:
        val *= 1e6
    elif "billion" in low:
        val *= 1e3
    return val

def _render_timeline_chart(dates: List[Dict[str, str]], title: str, out_png: Path) -> Tuple[Optional[Path], str]:
    if _plt is None or not dates:
        return None, ""
    parsed: List[Tuple[int, str, str]] = []
    seen_years = set()
    for idx, d in enumerate(dates[:10]):
        d_raw = _strip_branding(str(d.get("date") or "")).strip()
        ev_raw = _clean_sentence(str(d.get("event") or ""))
        if not d_raw or not ev_raw:
            continue
        m_yr = re.search(r"(1[89]\d{2}|20\d{2})", d_raw)
        if not m_yr:
            continue
        yr = int(m_yr.group(1))
        if yr in seen_years:
            continue
        seen_years.add(yr)
        short_ev = ev_raw[:48] + ("..." if len(ev_raw) > 48 else "")
        parsed.append((yr, str(yr), short_ev))
    if len(parsed) < 3:
        return None, ""
    parsed.sort(key=lambda t: t[0])
    yr_span = f"{parsed[0][0]}–{parsed[-1][0]}"

    fig, ax = _plt.subplots(figsize=(8.4, 3.4), dpi=300)
    fig.patch.set_facecolor("#FFFFFF")
    ax.set_facecolor("#FFFFFF")
    ax.axhline(0, color="#0F172A", linewidth=2.0, zorder=1)
    for i, (_, lbl, ev) in enumerate(parsed):
        level = 1.0 if i % 2 == 0 else -1.0
        stagger = 0.62 if (i // 2) % 2 == 0 else 0.92
        ax.plot([i, i], [0, level * stagger], color="#0E7490", linewidth=1.2, zorder=2)
        ax.scatter([i], [0], s=60, color="#0E7490", edgecolor="#FFFFFF", linewidth=1.4, zorder=3)
        ax.text(i, level * (stagger + 0.08), lbl, ha="center", va="bottom" if level > 0 else "top", fontsize=8.5, fontweight="bold", color="#0F172A")
        ax.text(i, level * (stagger + 0.30), ev, ha="center", va="bottom" if level > 0 else "top", fontsize=6.4, color="#334155")
    ax.set_ylim(-1.85, 1.85)
    ax.set_xlim(-0.7, len(parsed) - 0.3)
    ax.axis("off")
    ax.set_title(f"Historical Timeline of {title} ({yr_span})", fontsize=11, fontweight="bold", color="#0F172A", pad=10)
    fig.tight_layout()
    fig.savefig(str(out_png), dpi=300, bbox_inches="tight", facecolor="#FFFFFF")
    _plt.close(fig)
    return (out_png if out_png.is_file() else None), f"Historical Timeline of {title} ({yr_span})"

def _render_metrics_chart(metrics: List[Dict[str, str]], title: str, out_png: Path) -> Tuple[Optional[Path], str]:
    if _plt is None or not metrics:
        return None, ""
    items: List[Tuple[str, float, str]] = []
    seen = set()
    for m in metrics[:10]:
        lbl = _strip_branding(str(m.get("label") or "")).strip()
        val_raw = _strip_branding(str(m.get("value") or "")).strip()
        num = _extract_numeric_value(val_raw)
        if lbl and num is not None and num > 0 and lbl.lower() not in seen:
            seen.add(lbl.lower())
            items.append((lbl[:30], num, val_raw[:18]))
    if len(items) < 3:
        return None, ""
    labels = [it[0] for it in items][::-1]
    vals = [it[1] for it in items][::-1]
    raw_lbls = [it[2] for it in items][::-1]

    fig, ax = _plt.subplots(figsize=(7.6, max(2.9, len(items) * 0.52)), dpi=300)
    fig.patch.set_facecolor("#FFFFFF")
    ax.set_facecolor("#FFFFFF")
    colors = ["#0E7490" if i % 2 == 0 else "#1E3A5F" for i in range(len(items))]
    bars = ax.barh(labels, vals, color=colors, height=0.58)
    for bar, txt in zip(bars, raw_lbls):
        ax.text(bar.get_width() * 1.02, bar.get_y() + bar.get_height() / 2, txt, va="center", fontsize=8, fontweight="bold", color="#0F172A")
    ax.set_xlim(0, max(vals) * 1.26)
    ax.set_title(f"Key Quantitative Indicators: {title}", fontsize=11, fontweight="bold", color="#0F172A", pad=10)
    ax.tick_params(axis="both", labelsize=8, colors="#334155")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#CBD5E1")
    ax.spines["bottom"].set_color("#CBD5E1")
    ax.grid(axis="x", linestyle="--", alpha=0.35, color="#94A3B8")
    ax.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(str(out_png), dpi=300, bbox_inches="tight", facecolor="#FFFFFF")
    _plt.close(fig)
    return (out_png if out_png.is_file() else None), f"Key Quantitative Indicators for {title}"

def _setup_clean_chrome(doc: Any, title: str, *, font_name: str = "Georgia", cover_page: bool = True, show_header: bool = True) -> None:
    sec = doc.sections[0]
    sec.top_margin = Inches(1.0)
    sec.bottom_margin = Inches(1.0)
    sec.left_margin = Inches(1.0)
    sec.right_margin = Inches(1.0)
    sec.different_first_page_header_footer = cover_page

    if show_header:
        hdr = sec.header.paragraphs[0]
        hdr.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hr = hdr.add_run(_strip_branding(title)[:60])
        hr.font.name = font_name
        hr.font.size = Pt(8.5)
        hr.italic = True
        hr.font.color.rgb = RGBColor(100, 116, 139)

    ftr = sec.footer.paragraphs[0]
    ftr.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if cover_page:
        fr1 = ftr.add_run("Page ")
        fr1.font.name = font_name
        fr1.font.size = Pt(9)
        fr1.font.color.rgb = RGBColor(100, 116, 139)
        _add_xml_field(ftr, "PAGE", font_name, 9)
        fr2 = ftr.add_run(" of ")
        fr2.font.name = font_name
        fr2.font.size = Pt(9)
        fr2.font.color.rgb = RGBColor(100, 116, 139)
        _add_xml_field(ftr, "NUMPAGES", font_name, 9)
    else:
        _add_xml_field(ftr, "PAGE", font_name, 9.5)

def build_report_docx(
    bundle: Dict[str, Any],
    *,
    author: Optional[str] = None,
    target_pages: int = 0,
    cover_preset: Optional[str] = None,
    omit_references: Optional[bool] = None,
    filename: str = "",
    output_dir: Optional[Path] = None,
    launch: bool = True,
) -> Dict[str, Any]:
    if _docx is None:
        return {"ok": False, "error": "python-docx missing", "message": "python-docx is required."}

    query_str = str(bundle.get("query") or "")
    author_name = resolve_author(query_str, author_override=author)
    preset = cover_preset or detect_cover_preset(query_str)
    hide_refs = bool(omit_references) if omit_references is not None else bool(re.search(r"\b(?:no\s+references?|omit\s+references?|citation[- ]?free|without\s+citations?)\b", query_str.lower()))
    title = _strip_branding(str(bundle.get("title") or query_str or "Report")).strip()
    target, bak = _prepare_output_path(filename or f"{title}_Report", "Report", ".docx", output_dir=output_dir)

    doc = _docx.Document()
    _apply_core_properties(doc, title, author_name)
    _setup_clean_chrome(doc, title, font_name="Georgia", cover_page=True, show_header=True)

    normal = doc.styles["Normal"]
    normal.font.name = "Georgia"
    normal.font.size = Pt(11)
    normal.font.color.rgb = RGBColor.from_string(_CHARCOAL)

    for _ in range(3 if preset == "business_brief" else 4):
        doc.add_paragraph()

    top_rule = doc.add_paragraph()
    _add_p_top_border(top_rule, _TEAL if preset == "business_brief" else _NAVY, "30")

    if preset == "college_lab":
        lab_lbl = doc.add_paragraph()
        lr = lab_lbl.add_run("Course Practical / Lab Submission")
        lr.font.name = "Georgia"
        lr.font.size = Pt(11)
        lr.italic = True
        lr.font.color.rgb = RGBColor.from_string(_TEAL)

    tp = doc.add_paragraph()
    tp.paragraph_format.space_before = Pt(14)
    tp.paragraph_format.space_after = Pt(12)
    t_run = tp.add_run(title)
    t_run.font.name = "Georgia"
    t_run.font.size = Pt(28 if preset != "business_brief" else 24)
    t_run.bold = True
    t_run.font.color.rgb = RGBColor.from_string(_NAVY)

    sub_txt = _clean_sentence(str(bundle.get("direct_answer") or ""))
    if sub_txt:
        sp = doc.add_paragraph()
        sp.paragraph_format.space_after = Pt(18)
        sr = sp.add_run(sub_txt)
        sr.font.name = "Georgia"
        sr.font.size = Pt(12)
        sr.italic = True
        sr.font.color.rgb = RGBColor.from_string(_SLATE)

    bot_rule = doc.add_paragraph()
    _add_p_bottom_border(bot_rule, _TEAL, "14")

    for _ in range(6 if preset == "college_lab" else 8):
        doc.add_paragraph()

    today_str = datetime.date.today().strftime("%B %d, %Y")
    if preset == "college_lab":
        _add_styled_table(
            doc,
            ["Submission Field", "Details"],
            [
                ["Submitted By", author_name or "[Student Name]"],
                ["Roll / ID", "[Roll Number]"],
                ["Subject / Course", title[:45]],
                ["Date", today_str],
            ],
            font_name="Georgia",
        )
    else:
        if author_name:
            ap = doc.add_paragraph()
            ap.paragraph_format.space_after = Pt(4)
            ar = ap.add_run(author_name)
            ar.font.name = "Georgia"
            ar.font.size = Pt(12)
            ar.bold = True
            ar.font.color.rgb = RGBColor.from_string(_NAVY)
        dp = doc.add_paragraph()
        dr = dp.add_run(today_str)
        dr.font.name = "Georgia"
        dr.font.size = Pt(11)
        dr.font.color.rgb = RGBColor.from_string(_SLATE)

    doc.add_page_break()

    sections_raw = list(bundle.get("sections") or [])
    facts_raw = list(bundle.get("facts") or [])
    metrics_raw = list(bundle.get("metrics") or [])
    dates_raw = list(bundle.get("dates") or [])
    sources_raw = list(bundle.get("sources") or [])

    tmp_dir = Path(tempfile.mkdtemp(prefix="rpt_charts_"))
    chart_paths: List[Tuple[Path, str]] = []
    try:
        tl_png, tl_cap = _render_timeline_chart(dates_raw, title, tmp_dir / "timeline.png")
        if tl_png:
            chart_paths.append((tl_png, f"Figure {len(chart_paths) + 1}: {tl_cap}"))
        mt_png, mt_cap = _render_metrics_chart(metrics_raw, title, tmp_dir / "metrics.png")
        if mt_png:
            chart_paths.append((mt_png, f"Figure {len(chart_paths) + 1}: {mt_cap}"))

        toc_entries = ["Introduction & Overview"]
        for sec in sections_raw:
            h = _strip_branding(str(sec.get("heading") or "")).strip()
            if h:
                toc_entries.append(h)
        if not sections_raw:
            toc_entries.append("Background & Analysis")
        if chart_paths:
            toc_entries.append("Visual Summary")
        if metrics_raw or dates_raw:
            toc_entries.append("Data & Milestones")
        toc_entries.append("Conclusion")
        if sources_raw and not hide_refs:
            toc_entries.append("Appendix: References")

        toc_h = doc.add_heading("Contents", level=1)
        for r in toc_h.runs:
            r.font.name = "Georgia"
            r.font.color.rgb = RGBColor.from_string(_NAVY)
        _add_p_bottom_border(toc_h, _TEAL, "10")
        for idx, item in enumerate(toc_entries, start=1):
            p_toc = doc.add_paragraph()
            p_toc.paragraph_format.space_after = Pt(5)
            rn = p_toc.add_run(f"{idx}.  ")
            rn.font.name = "Georgia"
            rn.bold = True
            rn.font.color.rgb = RGBColor.from_string(_TEAL)
            rt = p_toc.add_run(item)
            rt.font.name = "Georgia"
        doc.add_page_break()

        total_words = 0
        n_tables = 0
        sec_num = 1
        use_chapter_breaks = target_pages >= 6

        def _chapter_heading(text_val: str, page_break_before: bool = False) -> None:
            nonlocal sec_num
            if page_break_before and sec_num > 1:
                doc.add_page_break()
            h = doc.add_heading(f"{sec_num}. {_strip_branding(text_val)}", level=1)
            for r in h.runs:
                r.font.name = "Georgia"
                r.font.size = Pt(14)
                r.font.color.rgb = RGBColor.from_string(_NAVY)
            _add_p_bottom_border(h, _NAVY, "8")
            sec_num += 1

        def _add_body_para(pr_text: str) -> None:
            nonlocal total_words
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.line_spacing = 1.35 if target_pages >= 4 else 1.25
            p.paragraph_format.space_after = Pt(6)
            r = p.add_run(pr_text)
            r.font.name = "Georgia"
            r.font.size = Pt(11)
            r.font.color.rgb = RGBColor.from_string(_CHARCOAL)
            total_words += len(pr_text.split())

        _chapter_heading("Introduction & Overview")
        for pr in _facts_to_varied_paragraphs(facts_raw[:6], lead_sentence=str(bundle.get("direct_answer") or "")):
            _add_body_para(pr)

        if sections_raw:
            for s_idx, sec in enumerate(sections_raw):
                h_txt = _strip_branding(str(sec.get("heading") or "Analysis")).strip()
                _chapter_heading(h_txt, page_break_before=(use_chapter_breaks and s_idx % 2 == 1))
                sec_facts = list(sec.get("bullets") or [])
                callout = str(sec.get("callout") or "").strip()
                for pr in _facts_to_varied_paragraphs(sec_facts, lead_sentence=callout):
                    _add_body_para(pr)
                for sub_sec in (sec.get("subsections") or []):
                    if isinstance(sub_sec, dict) and sub_sec.get("heading"):
                        sh = doc.add_heading(_strip_branding(str(sub_sec["heading"])), level=2)
                        for r in sh.runs:
                            r.font.name = "Georgia"
                            r.font.size = Pt(11.5)
                            r.font.color.rgb = RGBColor.from_string(_SLATE)
                        for pr in _facts_to_varied_paragraphs(list(sub_sec.get("bullets") or [])):
                            _add_body_para(pr)
                tbl_data = sec.get("table")
                if isinstance(tbl_data, dict) and tbl_data.get("headers") and tbl_data.get("rows"):
                    _add_styled_table(doc, list(tbl_data["headers"]), list(tbl_data["rows"]), font_name="Georgia")
                    n_tables += 1
        else:
            _chapter_heading("Background & Analysis")
            for pr in _facts_to_varied_paragraphs(facts_raw[2:] or facts_raw):
                _add_body_para(pr)

        if chart_paths:
            _chapter_heading("Visual Summary")
            for c_path, caption in chart_paths:
                cp = doc.add_paragraph()
                cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
                cp.add_run().add_picture(str(c_path), width=Inches(6.1))
                cap_p = doc.add_paragraph()
                cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                cap_p.paragraph_format.space_after = Pt(12)
                cr = cap_p.add_run(caption)
                cr.font.name = "Georgia"
                cr.italic = True
                cr.font.size = Pt(9)
                cr.font.color.rgb = RGBColor.from_string(_SLATE)

        if metrics_raw or dates_raw:
            _chapter_heading("Data & Milestones")
            if metrics_raw:
                _add_styled_table(
                    doc,
                    ["Metric", "Value", "Context"],
                    [[str(m.get("label") or ""), str(m.get("value") or ""), str(m.get("context") or "")] for m in metrics_raw[:15]],
                    font_name="Georgia",
                )
                n_tables += 1
            if dates_raw:
                _add_styled_table(
                    doc,
                    ["Date", "Milestone"],
                    [[str(d.get("date") or ""), _clean_sentence(str(d.get("event") or ""))] for d in dates_raw[:15]],
                    font_name="Georgia",
                )
                n_tables += 1

        _chapter_heading("Conclusion")
        conc_facts = [
            f"The developments examined across this report illustrate how {title} evolved through operational resilience, shifting consumer demand, and changing market realities.",
            "Continued monitoring of competitive pressures, regulatory expectations, and verified financial disclosures remains essential for evaluating long-term trajectory.",
        ]
        if bundle.get("conclusion"):
            conc_facts.insert(0, str(bundle["conclusion"]))
        for pr in _facts_to_varied_paragraphs(conc_facts):
            _add_body_para(pr)

        src_log_path = _save_source_log(target.stem, sources_raw, query_str)
        if sources_raw and not hide_refs:
            _chapter_heading("Appendix: References", page_break_before=True)
            for idx, s in enumerate(sources_raw[:15], start=1):
                rp = doc.add_paragraph()
                rp.paragraph_format.left_indent = Inches(0.25)
                rp.paragraph_format.space_after = Pt(4)
                st = _strip_branding(str(s.get("title") or "Source")).strip()
                url = str(s.get("url") or "").strip()
                dt_s = f" ({s['date']})" if s.get("date") else ""
                r_num = rp.add_run(f"[{idx}] ")
                r_num.font.name = "Georgia"
                r_num.bold = True
                rt = rp.add_run(f"{st}{dt_s}" + (f" — {url}" if url else ""))
                rt.font.name = "Georgia"
                rt.font.size = Pt(9.5)

        polish_info = _post_polish_docx(doc, author_name)
        doc.save(str(target))
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)

    est_pages = _estimate_docx_pages(
        total_words,
        n_tables=n_tables,
        n_charts=len(chart_paths),
        has_cover=True,
        has_toc=True,
        words_per_page=310 if target_pages >= 4 else 330,
    )
    local_res = run_all_local("doc", target)
    launch_res = launch_platform("word", target) if launch else {"launched": False}
    stats = f"Report • ~{est_pages} pages • {total_words} words • {len(chart_paths)} chart{'s' if len(chart_paths) != 1 else ''}"
    return {
        "ok": True,
        "platform_key": "word",
        "platform_label": "Microsoft Word",
        "doc_type": "report",
        "cover_preset": preset,
        "source_log": src_log_path,
        "polish": polish_info,
        "author": author_name,
        "file_path": str(target),
        "folder_path": str(target.parent),
        "filename": target.name,
        "backup_path": bak,
        "bytes": target.stat().st_size,
        "words_count": total_words,
        "pages_est": est_pages,
        "target_pages": target_pages,
        "charts_count": len(chart_paths),
        "tables_count": n_tables,
        "launched": bool(launch_res.get("launched")),
        "local_issues": len(local_res.report.issues),
        "stats_label": stats,
        "summary": f"Saved '{target.name}' to Desktop ({stats}).",
        "message": f"Saved report '{target.name}' (~{est_pages} pages) to Desktop.",
    }

def build_essay_docx(
    bundle: Dict[str, Any],
    *,
    author: Optional[str] = None,
    target_pages: int = 0,
    filename: str = "",
    output_dir: Optional[Path] = None,
    launch: bool = True,
) -> Dict[str, Any]:
    if _docx is None:
        return {"ok": False, "error": "python-docx missing", "message": "python-docx is required."}

    author_name = resolve_author(str(bundle.get("query") or ""), author_override=author)
    title = _strip_branding(str(bundle.get("title") or bundle.get("query") or "Essay")).strip()
    target, bak = _prepare_output_path(filename or f"{title}_Essay", "Essay", ".docx", output_dir=output_dir)

    doc = _docx.Document()
    _apply_core_properties(doc, title, author_name)
    _setup_clean_chrome(doc, title, font_name="Times New Roman", cover_page=False, show_header=False)

    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(12)
    normal.font.color.rgb = RGBColor.from_string(_CHARCOAL)

    t_p = doc.add_paragraph()
    t_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    t_p.paragraph_format.space_after = Pt(4)
    tr = t_p.add_run(title)
    tr.font.name = "Times New Roman"
    tr.font.size = Pt(16)
    tr.bold = True
    tr.font.color.rgb = RGBColor.from_string(_NAVY)

    meta_parts = [p for p in (author_name, datetime.date.today().strftime("%B %d, %Y")) if p]
    if meta_parts:
        meta_p = doc.add_paragraph()
        meta_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        meta_p.paragraph_format.space_after = Pt(18)
        mr = meta_p.add_run("  |  ".join(meta_parts))
        mr.font.name = "Times New Roman"
        mr.font.size = Pt(11)
        mr.italic = True
        mr.font.color.rgb = RGBColor.from_string(_SLATE)

    all_facts: List[str] = []
    if bundle.get("facts"):
        all_facts.extend(list(bundle["facts"]))
    for s in (bundle.get("sections") or []):
        all_facts.extend(list(s.get("bullets") or []))
        if s.get("callout"):
            all_facts.append(str(s["callout"]))
    for d in (bundle.get("definitions") or []):
        term = _strip_branding(str(d.get("term") or "")).strip()
        df_txt = _strip_branding(str(d.get("definition") or "")).strip()
        if term and df_txt:
            all_facts.append(f"{term} refers to {df_txt.rstrip('.')}.")

    lead = _clean_sentence(str(bundle.get("direct_answer") or ""))
    paras = _facts_to_varied_paragraphs(all_facts, lead_sentence=lead)

    desired_max_paras = max(8, target_pages * 5) if target_pages > 0 else 8
    if len(paras) > desired_max_paras:
        paras = paras[:desired_max_paras]

    total_words = 0
    for idx, pr_text in enumerate(paras):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.line_spacing = 1.5
        p.paragraph_format.space_after = Pt(8)
        if idx > 0:
            p.paragraph_format.first_line_indent = Inches(0.35)
        run = p.add_run(pr_text)
        run.font.name = "Times New Roman"
        run.font.size = Pt(12)
        run.font.color.rgb = RGBColor.from_string(_CHARCOAL)
        total_words += len(pr_text.split())

    src_log_path = _save_source_log(target.stem, list(bundle.get("sources") or []), str(bundle.get("query") or ""))
    polish_info = _post_polish_docx(doc, author_name)
    doc.save(str(target))
    est_pages = _estimate_docx_pages(total_words, words_per_page=310)
    local_res = run_all_local("doc", target)
    launch_res = launch_platform("word", target) if launch else {"launched": False}
    stats = f"Essay • ~{est_pages} pages • {len(paras)} paragraphs • {total_words} words"
    return {
        "ok": True,
        "platform_key": "word",
        "platform_label": "Microsoft Word",
        "doc_type": "essay",
        "source_log": src_log_path,
        "polish": polish_info,
        "author": author_name,
        "file_path": str(target),
        "folder_path": str(target.parent),
        "filename": target.name,
        "backup_path": bak,
        "bytes": target.stat().st_size,
        "words_count": total_words,
        "pages_est": est_pages,
        "target_pages": target_pages,
        "paragraphs_count": len(paras),
        "launched": bool(launch_res.get("launched")),
        "local_issues": len(local_res.report.issues),
        "stats_label": stats,
        "summary": f"Saved '{target.name}' to Desktop ({stats}).",
        "message": f"Saved essay '{target.name}' (~{est_pages} pages) to Desktop.",
    }

def build_letter_docx(
    title: str,
    subject: str,
    salutation: str,
    body_paragraphs: List[str],
    *,
    author: Optional[str] = None,
    sender_lines: Optional[List[str]] = None,
    recipient_lines: Optional[List[str]] = None,
    closing: str = "Sincerely,",
    filename: str = "",
    output_dir: Optional[Path] = None,
    launch: bool = True,
) -> Dict[str, Any]:
    if _docx is None:
        return {"ok": False, "error": "python-docx missing", "message": "python-docx is required."}

    author_name = resolve_author(title, author_override=author)
    clean_title = _strip_branding(title)
    target, bak = _prepare_output_path(filename or f"{clean_title}_Letter", "Formal_Letter", ".docx", output_dir=output_dir)

    doc = _docx.Document()
    _apply_core_properties(doc, clean_title, author_name)
    sec = doc.sections[0]
    sec.top_margin = Inches(1.0)
    sec.bottom_margin = Inches(1.0)
    sec.left_margin = Inches(1.0)
    sec.right_margin = Inches(1.0)

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)

    sender = sender_lines or [author_name or "[Your Full Name]", "[Your Address]", "[City, State, PIN]", "[Email / Phone]"]
    for ln in sender:
        p = doc.add_paragraph(ln)
        p.paragraph_format.space_after = Pt(1)

    dp = doc.add_paragraph(datetime.date.today().strftime("%B %d, %Y"))
    dp.paragraph_format.space_before = Pt(14)
    dp.paragraph_format.space_after = Pt(14)

    recip = recipient_lines or ["[Recipient Name / Title]", "[Organization Name]", "[Recipient Address]"]
    for ln in recip:
        p = doc.add_paragraph(ln)
        p.paragraph_format.space_after = Pt(1)

    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(14)
    sp.paragraph_format.space_after = Pt(12)
    sr = sp.add_run(f"Subject: {_strip_branding(subject or clean_title)}")
    sr.bold = True

    sal_p = doc.add_paragraph(salutation or "Dear Sir/Madam,")
    sal_p.paragraph_format.space_after = Pt(10)

    total_words = 0
    for bp_txt in body_paragraphs:
        clean_bp = _clean_sentence(bp_txt)
        if not clean_bp:
            continue
        p = doc.add_paragraph(clean_bp)
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.line_spacing = 1.15
        p.paragraph_format.space_after = Pt(8)
        total_words += len(clean_bp.split())

    cp = doc.add_paragraph(closing)
    cp.paragraph_format.space_before = Pt(14)
    cp.paragraph_format.space_after = Pt(28)

    sig_p = doc.add_paragraph(sender[0])
    sig_p.runs[0].bold = True

    doc.save(str(target))
    launch_res = launch_platform("word", target) if launch else {"launched": False}
    stats = f"Formal Letter • {len(body_paragraphs)} paragraphs • {total_words} words"
    return {
        "ok": True,
        "platform_key": "word",
        "platform_label": "Microsoft Word",
        "doc_type": "letter",
        "author": author_name,
        "file_path": str(target),
        "folder_path": str(target.parent),
        "filename": target.name,
        "backup_path": bak,
        "bytes": target.stat().st_size,
        "launched": bool(launch_res.get("launched")),
        "stats_label": stats,
        "summary": f"Saved formal letter '{target.name}' to Desktop.",
        "message": f"Saved formal letter '{target.name}' to Desktop.",
    }

def _to_num(val: Any) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    clean = str(val or "0").strip().replace(",", "").replace("₹", "").replace("$", "")
    try:
        return float(clean)
    except Exception:
        return 0.0

def build_accounting_xlsx(
    title: str,
    *,
    author: Optional[str] = None,
    mode: str = "balance_sheet",
    as_of: str = "",
    assets: Optional[List[Dict[str, Any]]] = None,
    liabilities: Optional[List[Dict[str, Any]]] = None,
    equity: Optional[List[Dict[str, Any]]] = None,
    headers: Optional[List[str]] = None,
    rows: Optional[List[List[Any]]] = None,
    is_sample: bool = True,
    currency_symbol: str = "₹",
    filename: str = "",
    output_dir: Optional[Path] = None,
    launch: bool = True,
) -> Dict[str, Any]:
    if _openpyxl is None:
        return {"ok": False, "error": "openpyxl missing", "message": "openpyxl is required."}

    author_name = resolve_author(title, author_override=author)
    clean_title = _strip_branding(title or "Balance Sheet")
    default_stem = "Balance_Sheet" if mode == "balance_sheet" else ("Tally_Ledger" if mode == "tally" else "Financial_Statement")
    target, bak = _prepare_output_path(filename or clean_title or default_stem, default_stem, ".xlsx", output_dir=output_dir)

    wb = _openpyxl.Workbook()
    wb.properties.creator = author_name
    wb.properties.lastModifiedBy = author_name
    wb.properties.title = clean_title
    wb.properties.description = ""

    ws = wb.active
    ws.title = "Balance Sheet" if mode == "balance_sheet" else ("Tally Ledger" if mode == "tally" else "Statement")

    navy_fill = PatternFill(start_color=_NAVY, end_color=_NAVY, fill_type="solid")
    teal_fill = PatternFill(start_color=_TEAL, end_color=_TEAL, fill_type="solid")
    sub_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    amber_fill = PatternFill(start_color=_AMBER_BG, end_color=_AMBER_BG, fill_type="solid")
    zebra_fill = PatternFill(start_color=_ZEBRA, end_color=_ZEBRA, fill_type="solid")
    total_fill = PatternFill(start_color="E0F2FE", end_color="E0F2FE", fill_type="solid")
    check_fill = PatternFill(start_color=_MINT_BG, end_color=_MINT_BG, fill_type="solid")

    thin = Side(border_style="thin", color="94A3B8")
    dark_thin = Side(border_style="thin", color=_NAVY)
    double_b = Side(border_style="double", color=_NAVY)
    cell_border = Border(left=thin, right=thin, top=thin, bottom=thin)
    acct_total_border = Border(top=dark_thin, bottom=double_b, left=thin, right=thin)
    curr_fmt = f'"{currency_symbol}"#,##0.00'

    period_txt = as_of or f"As of {datetime.date.today().strftime('%B %d, %Y')}"
    formula_count = 0

    if mode == "balance_sheet":
        a_list = assets or [
            {"category": "Current Assets", "item": "Cash & Bank Balances", "amount": 250000},
            {"category": "Current Assets", "item": "Accounts Receivable", "amount": 180000},
            {"category": "Current Assets", "item": "Inventory", "amount": 120000},
            {"category": "Non-Current Assets", "item": "Property & Equipment (Net)", "amount": 450000},
        ]
        l_list = liabilities or [
            {"category": "Current Liabilities", "item": "Accounts Payable", "amount": 140000},
            {"category": "Current Liabilities", "item": "Accrued Expenses", "amount": 60000},
            {"category": "Non-Current Liabilities", "item": "Long-Term Bank Loan", "amount": 250000},
        ]
        e_list = equity or [
            {"category": "Equity", "item": "Share / Owner Capital", "amount": 400000},
            {"category": "Equity", "item": "Retained Earnings", "amount": 150000},
        ]

        ws.merge_cells("A1:G1")
        ws["A1"] = clean_title
        ws["A1"].fill = navy_fill
        ws["A1"].font = Font(color="FFFFFF", bold=True, size=15)
        ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[1].height = 30

        ws.merge_cells("A2:G2")
        ws["A2"] = period_txt
        ws["A2"].fill = sub_fill
        ws["A2"].font = Font(italic=True, size=10, color=_SLATE)
        ws["A2"].alignment = Alignment(horizontal="center", vertical="center")

        top_row = 4
        if is_sample:
            ws.merge_cells("A3:G3")
            ws["A3"] = "Sample / To Be Updated — Replace placeholder amounts with your actual audited figures."
            ws["A3"].fill = amber_fill
            ws["A3"].font = Font(bold=True, size=9.5, color=_AMBER_FG)
            ws["A3"].alignment = Alignment(horizontal="center", vertical="center")

        ws.merge_cells(f"A{top_row}:C{top_row}")
        ws[f"A{top_row}"] = "ASSETS"
        ws[f"A{top_row}"].fill = teal_fill
        ws[f"A{top_row}"].font = Font(color="FFFFFF", bold=True, size=11)
        ws[f"A{top_row}"].alignment = Alignment(horizontal="center", vertical="center")

        ws.merge_cells(f"E{top_row}:G{top_row}")
        ws[f"E{top_row}"] = "LIABILITIES & EQUITY"
        ws[f"E{top_row}"].fill = teal_fill
        ws[f"E{top_row}"].font = Font(color="FFFFFF", bold=True, size=11)
        ws[f"E{top_row}"].alignment = Alignment(horizontal="center", vertical="center")

        hdr_row = top_row + 1
        for col, h in ((1, "Category"), (2, "Line Item"), (3, f"Amount ({currency_symbol})"), (5, "Category"), (6, "Line Item"), (7, f"Amount ({currency_symbol})")):
            c = ws.cell(row=hdr_row, column=col, value=h)
            c.fill = navy_fill
            c.font = Font(color="FFFFFF", bold=True, size=10)
            c.border = cell_border
            c.alignment = Alignment(horizontal="center" if col in (3, 7) else "left", vertical="center")

        data_start = hdr_row + 1
        for idx, it in enumerate(a_list):
            r = data_start + idx
            ws.cell(row=r, column=1, value=str(it.get("category") or "Assets")).border = cell_border
            ws.cell(row=r, column=2, value=str(it.get("item") or "Asset")).border = cell_border
            ac = ws.cell(row=r, column=3, value=_to_num(it.get("amount")))
            ac.number_format = curr_fmt
            ac.border = cell_border
            if idx % 2 == 1:
                for col in (1, 2, 3):
                    ws.cell(row=r, column=col).fill = zebra_fill
        a_end = data_start + len(a_list) - 1

        right_entries: List[Tuple[str, str, float]] = []
        for it in l_list:
            right_entries.append((str(it.get("category") or "Liabilities"), str(it.get("item") or "Liability"), _to_num(it.get("amount"))))
        l_count = len(right_entries)
        for it in e_list:
            right_entries.append((str(it.get("category") or "Equity"), str(it.get("item") or "Equity"), _to_num(it.get("amount"))))

        for idx, (cat, item_n, amt) in enumerate(right_entries):
            r = data_start + idx
            ws.cell(row=r, column=5, value=cat).border = cell_border
            ws.cell(row=r, column=6, value=item_n).border = cell_border
            rc = ws.cell(row=r, column=7, value=amt)
            rc.number_format = curr_fmt
            rc.border = cell_border
            if idx % 2 == 1:
                for col in (5, 6, 7):
                    ws.cell(row=r, column=col).fill = zebra_fill
        l_end = data_start + max(1, l_count) - 1
        e_start = data_start + l_count
        e_end = data_start + len(right_entries) - 1

        tot_row = max(a_end, e_end) + 2
        ws.cell(row=tot_row, column=1, value="").fill = total_fill
        ws.cell(row=tot_row, column=2, value="TOTAL ASSETS").font = Font(bold=True, size=11)
        ws.cell(row=tot_row, column=2).fill = total_fill
        a_tot = ws.cell(row=tot_row, column=3, value=f"=SUM(C{data_start}:C{a_end})")
        a_tot.font = Font(bold=True, size=11)
        a_tot.fill = total_fill
        a_tot.number_format = curr_fmt
        for col in (1, 2, 3):
            ws.cell(row=tot_row, column=col).border = acct_total_border
        formula_count += 1

        ws.cell(row=tot_row, column=5, value="").fill = total_fill
        ws.cell(row=tot_row, column=6, value="TOTAL LIABILITIES & EQUITY").font = Font(bold=True, size=11)
        ws.cell(row=tot_row, column=6).fill = total_fill
        le_tot = ws.cell(row=tot_row, column=7, value=f"=SUM(G{data_start}:G{e_end})")
        le_tot.font = Font(bold=True, size=11)
        le_tot.fill = total_fill
        le_tot.number_format = curr_fmt
        for col in (5, 6, 7):
            ws.cell(row=tot_row, column=col).border = acct_total_border
        formula_count += 1

        chk_row = tot_row + 2
        ws.cell(row=chk_row, column=1, value="CHECK").fill = check_fill
        ws.cell(row=chk_row, column=1).font = Font(bold=True, color=_MINT_FG)
        ws.cell(row=chk_row, column=2, value="Variance (Assets - L&E)").fill = check_fill
        ws.cell(row=chk_row, column=2).font = Font(bold=True, color=_MINT_FG)
        v_cell = ws.cell(row=chk_row, column=3, value=f"=C{tot_row}-G{tot_row}")
        v_cell.fill = check_fill
        v_cell.font = Font(bold=True, color=_MINT_FG)
        v_cell.number_format = curr_fmt
        st_cell = ws.cell(row=chk_row, column=5, value=f'=IF(ROUND(C{chk_row},2)=0,"BALANCED","OUT OF BALANCE")')
        st_cell.fill = check_fill
        st_cell.font = Font(bold=True, color=_MINT_FG)
        ws.merge_cells(f"E{chk_row}:G{chk_row}")
        for col in (1, 2, 3, 5, 6, 7):
            ws.cell(row=chk_row, column=col).border = cell_border
        formula_count += 2

        summary_row_start = chk_row + 2
        ws.cell(row=summary_row_start, column=1, value="Component").font = Font(bold=True)
        ws.cell(row=summary_row_start, column=2, value="Amount").font = Font(bold=True)
        ws.cell(row=summary_row_start + 1, column=1, value="Total Assets")
        ws.cell(row=summary_row_start + 1, column=2, value=f"=C{tot_row}").number_format = curr_fmt
        ws.cell(row=summary_row_start + 2, column=1, value="Total Liabilities")
        ws.cell(row=summary_row_start + 2, column=2, value=f"=SUM(G{data_start}:G{l_end})").number_format = curr_fmt
        ws.cell(row=summary_row_start + 3, column=1, value="Total Equity")
        ws.cell(row=summary_row_start + 3, column=2, value=f"=SUM(G{e_start}:G{e_end})").number_format = curr_fmt
        formula_count += 3

        chart = BarChart()
        chart.type = "col"
        chart.title = "Balance Sheet Overview"
        chart.y_axis.title = f"Amount ({currency_symbol})"
        data_ref = Reference(ws, min_col=2, min_row=summary_row_start, max_row=summary_row_start + 3)
        cats_ref = Reference(ws, min_col=1, min_row=summary_row_start + 1, max_row=summary_row_start + 3)
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(cats_ref)
        chart.legend = None
        chart.width = 16
        chart.height = 8.5
        ws.add_chart(chart, f"E{summary_row_start}")

        widths = {1: 22, 2: 28, 3: 18, 4: 4, 5: 22, 6: 28, 7: 18}
        for col, w in widths.items():
            ws.column_dimensions[get_column_letter(col)].width = w
        ws.freeze_panes = f"A{data_start}"

        notes = wb.create_sheet("Notes & Reconciliation")
        notes["A1"] = "Balance Sheet Notes & Reconciliation"
        notes["A1"].font = Font(bold=True, size=13, color=_NAVY)
        notes["A3"] = "Status:"
        notes["B3"] = "Sample / To Be Updated" if is_sample else "Based on provided inputs"
        notes["A4"] = "Total Assets (linked):"
        notes["B4"] = f"='Balance Sheet'!C{tot_row}"
        notes["B4"].number_format = curr_fmt
        notes["A5"] = "Total Liabilities & Equity (linked):"
        notes["B5"] = f"='Balance Sheet'!G{tot_row}"
        notes["B5"].number_format = curr_fmt
        notes["A6"] = "Absolute Balance Variance:"
        notes["B6"] = "=ABS(B4-B5)"
        notes["B6"].number_format = curr_fmt
        notes["A8"] = "Note:"
        notes["B8"] = "Update numeric values in columns C and G on the 'Balance Sheet' tab with actual records before final filing."
        notes.column_dimensions["A"].width = 34
        notes.column_dimensions["B"].width = 62

        dash = wb.create_sheet("Summary", 0)
        dash.merge_cells("A1:D1")
        dash["A1"] = f"{clean_title} — Executive Summary"
        dash["A1"].fill = navy_fill
        dash["A1"].font = Font(color="FFFFFF", bold=True, size=14)
        dash["A1"].alignment = Alignment(horizontal="center", vertical="center")
        dash.row_dimensions[1].height = 28
        dash["A3"] = "Key Metric"
        dash["B3"] = "Value"
        dash["C3"] = "Check / Formula"
        for col in (1, 2, 3):
            c = dash.cell(row=3, column=col)
            c.fill = teal_fill
            c.font = Font(color="FFFFFF", bold=True)
            c.border = cell_border
        kpis = [
            ("Total Assets", f"='Balance Sheet'!C{tot_row}", "Linked from Balance Sheet"),
            ("Total Liabilities", f"='Balance Sheet'!B{summary_row_start + 2}", "SUM of liabilities"),
            ("Total Equity", f"='Balance Sheet'!B{summary_row_start + 3}", "SUM of equity"),
            ("Total Liabilities & Equity", f"='Balance Sheet'!G{tot_row}", "Liabilities + Equity"),
            ("Balance Check (ABS)", f"=ABS('Balance Sheet'!C{tot_row}-'Balance Sheet'!G{tot_row})", '=IF(ROUND(B8,2)=0,"BALANCED","OUT OF BALANCE")'),
        ]
        for r_off, (lbl, fml, chk_txt) in enumerate(kpis, start=4):
            dash.cell(row=r_off, column=1, value=lbl).border = cell_border
            vc = dash.cell(row=r_off, column=2, value=fml)
            vc.number_format = curr_fmt
            vc.border = cell_border
            vc.font = Font(bold=True)
            cc = dash.cell(row=r_off, column=3, value=chk_txt)
            cc.border = cell_border
            formula_count += 1
        dash.column_dimensions["A"].width = 28
        dash.column_dimensions["B"].width = 22
        dash.column_dimensions["C"].width = 26
        item_count = len(a_list) + len(right_entries)
    else:
        cols = headers or ["Date", "Voucher Type", "Ledger Name", f"Debit ({currency_symbol})", f"Credit ({currency_symbol})", "Narration"]
        r_data = rows or [
            [datetime.date.today().isoformat(), "Capital", "Cash Account", 100000, 0, "Opening balance (Sample)"],
            [datetime.date.today().isoformat(), "Capital", "Owner Capital", 0, 100000, "Opening capital (Sample)"],
            [datetime.date.today().isoformat(), "Payment", "Office Rent", 15000, 0, "Monthly rent (Sample)"],
            [datetime.date.today().isoformat(), "Payment", "Cash Account", 0, 15000, "Rent paid (Sample)"],
        ]
        end_col_ltr = get_column_letter(len(cols))
        ws.merge_cells(f"A1:{end_col_ltr}1")
        ws["A1"] = clean_title
        ws["A1"].fill = navy_fill
        ws["A1"].font = Font(color="FFFFFF", bold=True, size=14)
        ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ws.merge_cells(f"A2:{end_col_ltr}2")
        ws["A2"] = period_txt + ("   |   Sample / To Be Updated" if is_sample else "")
        ws["A2"].fill = amber_fill if is_sample else sub_fill
        ws["A2"].font = Font(bold=is_sample, size=9.5, color=_AMBER_FG if is_sample else _SLATE)
        ws["A2"].alignment = Alignment(horizontal="center", vertical="center")

        for c_idx, h in enumerate(cols, start=1):
            c = ws.cell(row=4, column=c_idx, value=str(h))
            c.fill = navy_fill
            c.font = Font(color="FFFFFF", bold=True, size=10)
            c.border = cell_border
        sum_cols = [idx for idx, h in enumerate(cols, start=1) if any(k in str(h).lower() for k in ("debit", "credit", "amount", "total", "balance"))]
        for r_off, rv in enumerate(r_data, start=5):
            for c_idx in range(1, len(cols) + 1):
                raw_v = rv[c_idx - 1] if (c_idx - 1) < len(rv) else ""
                val = _to_num(raw_v) if c_idx in sum_cols else raw_v
                cell = ws.cell(row=r_off, column=c_idx, value=val)
                cell.border = cell_border
                if c_idx in sum_cols:
                    cell.number_format = curr_fmt
                if r_off % 2 == 0:
                    cell.fill = zebra_fill
        end_row = 4 + len(r_data)
        tot_r = end_row + 1
        ws.cell(row=tot_r, column=1, value="TOTAL").font = Font(bold=True)
        for c_idx in range(1, len(cols) + 1):
            c = ws.cell(row=tot_r, column=c_idx)
            c.fill = total_fill
            c.border = acct_total_border
        for sc in sum_cols:
            ltr = get_column_letter(sc)
            c = ws.cell(row=tot_r, column=sc, value=f"=SUM({ltr}5:{ltr}{end_row})")
            c.font = Font(bold=True)
            c.number_format = curr_fmt
            formula_count += 1
        if len(sum_cols) >= 2:
            chk_r = tot_r + 1
            ws.cell(row=chk_r, column=1, value="VARIANCE").fill = check_fill
            ws.cell(row=chk_r, column=1).font = Font(bold=True, color=_MINT_FG)
            l1, l2 = get_column_letter(sum_cols[0]), get_column_letter(sum_cols[1])
            vc = ws.cell(row=chk_r, column=sum_cols[0], value=f"={l1}{tot_r}-{l2}{tot_r}")
            vc.number_format = curr_fmt
            vc.fill = check_fill
            vc.font = Font(bold=True, color=_MINT_FG)
            formula_count += 1

        for c_idx in range(1, len(cols) + 1):
            ws.column_dimensions[get_column_letter(c_idx)].width = max(14, min(38, len(str(cols[c_idx - 1])) + 12))
        ws.freeze_panes = "A5"
        notes = wb.create_sheet("Trial Balance Notes")
        notes["A1"] = "Trial Balance & Ledger Notes"
        notes["A1"].font = Font(bold=True, size=13, color=_NAVY)
        notes["A3"] = "Sample / To Be Updated:" if is_sample else "Source:"
        notes["B3"] = "Replace sample entries with verified company vouchers before importing into Tally."
        notes.column_dimensions["A"].width = 28
        notes.column_dimensions["B"].width = 64

        dash = wb.create_sheet("Summary", 0)
        dash.merge_cells("A1:D1")
        dash["A1"] = f"{clean_title} — Executive Summary"
        dash["A1"].fill = navy_fill
        dash["A1"].font = Font(color="FFFFFF", bold=True, size=14)
        dash["A1"].alignment = Alignment(horizontal="center", vertical="center")
        dash.row_dimensions[1].height = 28
        dash["A3"] = "Key Metric"
        dash["B3"] = "Value"
        dash["C3"] = "Check / Formula"
        for col in (1, 2, 3):
            c = dash.cell(row=3, column=col)
            c.fill = teal_fill
            c.font = Font(color="FFFFFF", bold=True)
            c.border = cell_border
        r_cursor = 4
        for sc in sum_cols[:2]:
            ltr = get_column_letter(sc)
            dash.cell(row=r_cursor, column=1, value=f"Total {cols[sc - 1]}").border = cell_border
            vc = dash.cell(row=r_cursor, column=2, value=f"='{ws.title}'!{ltr}{tot_r}")
            vc.number_format = curr_fmt
            vc.border = cell_border
            vc.font = Font(bold=True)
            dash.cell(row=r_cursor, column=3, value=f"Linked from {ws.title}").border = cell_border
            formula_count += 1
            r_cursor += 1
        if len(sum_cols) >= 2:
            l1, l2 = get_column_letter(sum_cols[0]), get_column_letter(sum_cols[1])
            dash.cell(row=r_cursor, column=1, value="Balance Check (ABS)").border = cell_border
            vc = dash.cell(row=r_cursor, column=2, value=f"=ABS('{ws.title}'!{l1}{tot_r}-'{ws.title}'!{l2}{tot_r})")
            vc.number_format = curr_fmt
            vc.border = cell_border
            vc.font = Font(bold=True)
            cc = dash.cell(row=r_cursor, column=3, value=f'=IF(ROUND(B{r_cursor},2)=0,"BALANCED","OUT OF BALANCE")')
            cc.border = cell_border
            formula_count += 2
        dash.column_dimensions["A"].width = 28
        dash.column_dimensions["B"].width = 22
        dash.column_dimensions["C"].width = 28
        item_count = len(r_data)

    for _ws in wb.worksheets:
        _ws.page_setup.orientation = _ws.ORIENTATION_LANDSCAPE
        _ws.sheet_properties.pageSetUpPr.fitToPage = True
        _ws.page_setup.fitToWidth = 1
        _ws.page_setup.fitToHeight = 0

    wb.save(str(target))
    launch_res = launch_platform("excel", target) if launch else {"launched": False}
    stats = f"{mode.replace('_', ' ').title()} • {item_count} entries • {formula_count} formulas"
    return {
        "ok": True,
        "platform_key": "excel",
        "platform_label": "Microsoft Excel",
        "doc_type": mode,
        "author": author_name,
        "file_path": str(target),
        "folder_path": str(target.parent),
        "filename": target.name,
        "backup_path": bak,
        "bytes": target.stat().st_size,
        "formula_count": formula_count,
        "rows_count": item_count,
        "launched": bool(launch_res.get("launched")),
        "stats_label": stats,
        "summary": f"Saved '{target.name}' to Desktop ({stats}).",
        "message": f"Saved accounting workbook '{target.name}' to Desktop.",
    }

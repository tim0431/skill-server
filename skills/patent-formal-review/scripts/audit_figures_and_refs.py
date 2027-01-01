#!/usr/bin/env python3
"""Deterministic figure & reference-numeral reconciliation for Chinese patent specs.

Zero external dependencies (pure Python stdlib, including built-in .docx XML reader).
Designed for the `patent-formal-review` skill to replace manual LLM counting in:
  - Step 4c: D11 (undefined/unused numerals), D12 (same part -> diff numerals),
             D13 (same numeral -> diff parts), D14 (format/case inconsistency)
  - Step 5 / Step 6: E5 & F7 (figure list vs body figure references & sequence gaps)
  - Appendix B: Bidirectional reference-numeral mapping tables (Template 2)

Usage:
  python3 scripts/audit_figures_and_refs.py <input1> [input2 ...] \
      [--drawings <drawings_file>] \
      [-o out/figure_ref_audit.json] \
      [--md out/figure_ref_audit.md]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from xml.etree import ElementTree as ET


# ---------------------------------------------------------------------------
# Normalization & Text Utilities
# ---------------------------------------------------------------------------

_FW_TRANS = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ－—–～",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz---~",
)


def to_halfwidth(s: str) -> str:
    return s.translate(_FW_TRANS)


def has_fullwidth_alnum(s: str) -> bool:
    return any(
        ("\uff10" <= ch <= "\uff19")
        or ("\uff21" <= ch <= "\uff3a")
        or ("\uff41" <= ch <= "\uff5a")
        for ch in s
    )


def compact_snippet(text: str, pos: int, radius: int = 24) -> str:
    start = max(0, pos - radius)
    end = min(len(text), pos + radius)
    snip = text[start:end].replace("\n", " ").strip()
    if start > 0:
        snip = "…" + snip
    if end < len(text):
        snip = snip + "…"
    return snip


# ---------------------------------------------------------------------------
# File Readers (Zero External Dependencies)
# ---------------------------------------------------------------------------

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _read_docx_paragraphs(path: Path) -> List[str]:
    """Read paragraphs and table rows from a .docx file using pure stdlib."""
    paras: List[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return paras
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    body = root.find(f"{_W_NS}body")
    if body is None:
        return paras

    def _extract_p(p_elem: ET.Element) -> str:
        chunks: List[str] = []
        for node in p_elem.iter():
            tag = node.tag
            if tag == f"{_W_NS}t" and node.text:
                chunks.append(node.text)
            elif tag == f"{_W_NS}tab":
                chunks.append("\t")
            elif tag in (f"{_W_NS}br", f"{_W_NS}cr"):
                chunks.append("\n")
        return "".join(chunks).strip()

    for child in body:
        if child.tag == f"{_W_NS}p":
            txt = _extract_p(child)
            if txt:
                # Split embedded soft line breaks (<w:br/>) so headings and sign-list
                # entries separated by soft returns parse cleanly
                for sub in txt.splitlines():
                    sub = sub.strip()
                    if sub:
                        paras.append(sub)
        elif child.tag == f"{_W_NS}tbl":
            for tr in child.findall(f".//{_W_NS}tr"):
                cells = []
                for tc in tr.findall(f".//{_W_NS}tc"):
                    cell_parts = [_extract_p(p) for p in tc.findall(f".//{_W_NS}p")]
                    cell_txt = " ".join(x for x in cell_parts if x).strip()
                    if cell_txt:
                        cells.append(cell_txt)
                if cells:
                    paras.append("\t".join(cells))
    return paras


def _read_parsed_json(path: Path) -> List[str]:
    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    paras: List[str] = []
    if isinstance(data, dict):
        if isinstance(data.get("paragraphs"), list):
            for item in data["paragraphs"]:
                if isinstance(item, str) and item.strip():
                    paras.extend(ln.strip() for ln in item.splitlines() if ln.strip())
                elif isinstance(item, dict):
                    txt = str(item.get("text") or item.get("content") or "").strip()
                    if txt:
                        paras.extend(ln.strip() for ln in txt.splitlines() if ln.strip())
        elif isinstance(data.get("text"), str):
            paras = [ln.strip() for ln in data["text"].splitlines() if ln.strip()]
        elif isinstance(data.get("pages"), list):
            for pg in data["pages"]:
                if isinstance(pg, str) and pg.strip():
                    paras.extend(ln.strip() for ln in pg.splitlines() if ln.strip())
                elif isinstance(pg, dict) and pg.get("text"):
                    paras.extend(ln.strip() for ln in str(pg["text"]).splitlines() if ln.strip())
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, str) and item.strip():
                paras.extend(ln.strip() for ln in item.splitlines() if ln.strip())
            elif isinstance(item, dict):
                txt = str(item.get("text") or item.get("content") or "").strip()
                if txt:
                    paras.extend(ln.strip() for ln in txt.splitlines() if ln.strip())
    return paras


def _read_pdf_paragraphs(path: Path) -> Tuple[List[str], bool]:
    """Best-effort PDF text extraction. Returns (paragraphs, text_layer_ok)."""
    try:
        res = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", str(path), "-"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if res.returncode == 0 and len(res.stdout.strip()) >= 20:
            lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            return lines, True
    except Exception:
        pass
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(path))
        lines: List[str] = []
        for pg in doc:
            txt = pg.get_text("text") or ""
            lines.extend(ln.strip() for ln in txt.splitlines() if ln.strip())
        if sum(len(x) for x in lines) >= 20:
            return lines, True
    except Exception:
        pass
    return [], False


def read_input_file(path: Path) -> Tuple[List[str], Dict[str, Any]]:
    ext = path.suffix.lower()
    meta: Dict[str, Any] = {"file": str(path), "ext": ext, "ok": True}
    if ext == ".docx":
        paras = _read_docx_paragraphs(path)
        meta["paragraphs"] = len(paras)
        return paras, meta
    if ext == ".json":
        paras = _read_parsed_json(path)
        meta["paragraphs"] = len(paras)
        return paras, meta
    if ext == ".pdf":
        paras, ok = _read_pdf_paragraphs(path)
        meta["paragraphs"] = len(paras)
        meta["pdf_text_layer"] = ok
        if not ok:
            meta["note"] = "PDF无可提取文字层（可能为扫描/位图），无法提取文本"
        return paras, meta
    raw = path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")
    paras = [ln.strip() for ln in text.splitlines() if ln.strip()]
    meta["paragraphs"] = len(paras)
    return paras, meta


# ---------------------------------------------------------------------------
# Section Splitting
# ---------------------------------------------------------------------------

_SECTION_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("sign_list", re.compile(
        r"^(?:附[图标]?标记说明|附图标记(?:列表|一览)?|附图标号说明|符号说明|标号说明|主要元件符号说明|元件符号说明|符号の説明|主要符号说明|附图标记汇总)[:：]?$"
    )),
    ("fig_desc", re.compile(
        r"^(?:附图说明|附图的简单说明|附图的简要说明|图面简单说明|图面的简单说明|附图简述|図面の簡単な説明)[:：]?$"
    )),
    ("embodiment", re.compile(
        r"^(?:具体实施方式|发明的具体实施方式|实用新型的具体实施方式|实施方式|优选实施方式|实施例|具体实施例|发明的实施方式|发明的详细说明|详细的说明|详细说明|用于实施发明的方式|实施发明的最佳方式|発明を実施するための形態)[:：]?$"
    )),
    ("summary", re.compile(
        r"^(?:发明内容|实用新型内容|技术方案|发明要解决的技术问题|用于解决问题的手段|发明的有益效果|有益效果|発明の概要)[:：]?$"
    )),
    ("background", re.compile(
        r"^(?:背景技术|现有技术|技术背景|背景技術)[:：]?$"
    )),
    ("tech_field", re.compile(
        r"^(?:技术领域|技術分野)[:：]?$"
    )),
    ("claims", re.compile(
        r"^(?:权利要求书|权利要求|专利要求书|特許請求の範囲)[:：]?$"
    )),
    ("abstract", re.compile(
        r"^(?:说明书摘要|摘要|概要|发明摘要|实用新型摘要|要約書?|摘要附图)[:：]?$"
    )),
    ("other_end", re.compile(
        r"^(?:工业实用性|产业上的可利用性|序列表|引用文献|现有技术文献|专利文献|非专利文献|说明书附图|附图|图面|図面)[:：]?$"
    )),
]

_PARA_NUM_RE = re.compile(r"^\s*(?:【|\[)\s*([0-9０-９]{3,5})\s*(?:】|\])\s*")


def _clean_heading_candidate(line: str) -> str:
    s = line.strip()
    s = _PARA_NUM_RE.sub("", s).strip()
    # Strip "[文件名]" / "【文件名】" prefixes common in JP-CN translation docs
    s = re.sub(r"^(?:【|\[)\s*文件名\s*(?:】|\])\s*", "", s).strip()
    # Strip markdown heading / bold / leading numbering
    s = re.sub(r"^#{1,6}\s*", "", s)
    s = re.sub(r"^\*{1,2}(.+?)\*{1,2}$", r"\1", s).strip()
    # Strip trailing bilingual English heading (e.g. "[具体实施方式]DETAILED DESCRIPTION")
    s = re.sub(r"[\s/｜|]*[A-Za-z][A-Za-z\s\-/()]*$", "", s).strip()
    s = re.sub(r"^[【\[《〈（(]\s*(.+?)\s*[】\]》〉）)]$", r"\1", s).strip()
    s = re.sub(r"^(?:[一二三四五六七八九十]+|[0-9０-９]+)[、.．\s]+", "", s).strip()
    s = re.sub(r"\s+", "", s)
    return s


def detect_section_heading(line: str) -> Optional[str]:
    if len(line.strip()) > 60:
        return None
    cand = _clean_heading_candidate(line)
    if not cand or len(cand) > 20:
        return None
    for sec_name, pat in _SECTION_PATTERNS:
        if pat.match(cand):
            return sec_name
    return None


def parse_paragraphs_into_sections(raw_paras: List[str]) -> List[Dict[str, Any]]:
    """Annotate each paragraph with section name, locator, and clean body text."""
    records: List[Dict[str, Any]] = []
    cur_sec = "preamble"
    sec_counters: Counter = Counter()
    sign_list_prose_streak = 0

    for idx, raw in enumerate(raw_paras, 1):
        heading = detect_section_heading(raw)
        if heading:
            cur_sec = heading
            sign_list_prose_streak = 0
            continue

        # Also handle inline sign-list heading like "【附图标记说明】10：底座；20：顶盖"
        m_inline_sign = re.match(
            r"^\s*(?:【|\[)?(?:附图标记说明|符号说明|标号说明|附图标号说明|附图标记)(?:】|\])?\s*[:：]\s*(.+)$",
            raw,
        )
        if m_inline_sign:
            cur_sec = "sign_list"
            sign_list_prose_streak = 0
            raw = m_inline_sign.group(1).strip()

        # Guard against sign_list bleeding into subsequent unmarked claims/prose
        if cur_sec == "sign_list":
            stripped = _PARA_NUM_RE.sub("", raw).strip()
            if re.match(r"^(?:权利要求|請求項)\s*[1１]", stripped) or re.match(
                r"^[1１][、.．]\s*一种", stripped
            ):
                cur_sec = "claims"
                sign_list_prose_streak = 0
            elif len(stripped) > 120 and not re.search(
                r"[0-9０-９]{1,4}\s*[:：\-—…・･、\t\u3000]", stripped[:40]
            ):
                sign_list_prose_streak += 1
                if sign_list_prose_streak >= 2:
                    cur_sec = "post_sign_prose"
            else:
                sign_list_prose_streak = 0

        sec_counters[cur_sec] += 1
        m_pnum = _PARA_NUM_RE.match(raw)
        if m_pnum:
            pnum = to_halfwidth(m_pnum.group(1))
            locator = f"【{pnum}】"
            text = raw[m_pnum.end():].strip()
        else:
            sec_label_map = {
                "preamble": "文首",
                "tech_field": "技术领域",
                "background": "背景技术",
                "summary": "发明内容",
                "fig_desc": "附图说明",
                "embodiment": "具体实施方式",
                "sign_list": "附图标记说明",
                "claims": "权利要求书",
                "abstract": "摘要",
                "post_sign_prose": "文末",
                "other_end": "附录",
            }
            locator = f"{sec_label_map.get(cur_sec, cur_sec)}#P{sec_counters[cur_sec]}"
            text = raw.strip()

        if not text:
            continue
        records.append(
            {
                "idx": idx,
                "section": cur_sec,
                "locator": locator,
                "text": text,
                "raw": raw,
            }
        )
    return records


# ---------------------------------------------------------------------------
# Module B: Figure Number Extraction & Reconciliation (E5 / F7)
# ---------------------------------------------------------------------------

_FIG_TOKEN = r"[0-9０-９]{1,3}(?:[-－][0-9０-９]{1,2})?(?:[A-Za-zａ-ｚＡ-Ｚ])?(?:[（(][A-Za-z0-9ａ-ｚＡ-Ｚ０-９]{1,2}[)）])?"
_NON_FIG_PREFIX_CHARS = set("试企蓝版地拼构草")

_FIG_SPAN_V2_RE = re.compile(
    rf"图\s*({_FIG_TOKEN})"
    rf"((?:\s*(?:[～~至到]|以及|和|与|及|或|、|,|，)\s*(?:图\s*)?(?:{_FIG_TOKEN}|[（(][A-Za-z0-9ａ-ｚＡ-Ｚ０-９]{{1,2}}[)）]))*)"
)
_FIG_SUB_ITEM_RE = re.compile(
    rf"(?:([～~至到])|(?:以及|和|与|及|或|、|,|，))\s*(?:图\s*)?(?:({_FIG_TOKEN})|([（(][A-Za-z0-9ａ-ｚＡ-Ｚ０-９]{{1,2}}[)）]))"
)


def _canon_fig_id(raw_tok: str) -> Tuple[str, str]:
    """Return (canonical_fig_id, raw_normalized_case) e.g. ('图3A', '图3a')."""
    s = re.sub(r"\s+", "", raw_tok)
    s_hw = to_halfwidth(s)
    s_hw = s_hw.replace("（", "(").replace("）", ")")
    m_par = re.match(r"^(\d+(?:-\d+)?)\(([A-Za-z0-9]+)\)$", s_hw)
    if m_par:
        canon = f"图{m_par.group(1)}({m_par.group(2).lower()})"
    else:
        canon = "图" + s_hw.upper()
    raw_disp = "图" + s_hw
    return canon, raw_disp


def _fig_base_num(canon_fig: str) -> Optional[int]:
    m = re.match(r"^图(\d+)", canon_fig)
    return int(m.group(1)) if m else None


def _is_sub_figure(canon_fig: str) -> bool:
    return not re.match(r"^图\d+$", canon_fig)


def _expand_fig_range(start_tok: str, end_tok: str) -> List[Tuple[str, str]]:
    """Expand '1'..'3' or '3A'..'3C' or '1-1'..'1-3' into figure IDs."""
    s = to_halfwidth(re.sub(r"\s+", "", start_tok)).replace("（", "(").replace("）", ")")
    e = to_halfwidth(re.sub(r"\s+", "", end_tok)).replace("（", "(").replace("）", ")")
    out: List[Tuple[str, str]] = []
    if s.isdigit() and e.isdigit():
        a, b = int(s), int(e)
        if a < b and (b - a) <= 30:
            for k in range(a + 1, b + 1):
                out.append(_canon_fig_id(str(k)))
            return out
    ms = re.match(r"^(\d+)([A-Za-z])$", s)
    me = re.match(r"^(\d+)([A-Za-z])$", e)
    if ms and me and ms.group(1) == me.group(1):
        c1, c2 = ord(ms.group(2).upper()), ord(me.group(2).upper())
        if c1 < c2 and (c2 - c1) <= 15:
            is_lower = ms.group(2).islower()
            for code in range(c1 + 1, c2 + 1):
                ch = chr(code).lower() if is_lower else chr(code)
                out.append(_canon_fig_id(f"{ms.group(1)}{ch}"))
            return out
    ms2 = re.match(r"^(\d+)-(\d+)$", s)
    me2 = re.match(r"^(\d+)-(\d+)$", e)
    if ms2 and me2 and ms2.group(1) == me2.group(1):
        a, b = int(ms2.group(2)), int(me2.group(2))
        if a < b and (b - a) <= 20:
            for k in range(a + 1, b + 1):
                out.append(_canon_fig_id(f"{ms2.group(1)}-{k}"))
            return out
    ms3 = re.match(r"^(\d+)\(([A-Za-z])\)$", s)
    me3 = re.match(r"^(\d+)\(([A-Za-z])\)$", e)
    if ms3 and me3 and ms3.group(1) == me3.group(1):
        c1, c2 = ord(ms3.group(2).lower()), ord(me3.group(2).lower())
        if c1 < c2 and (c2 - c1) <= 15:
            for code in range(c1 + 1, c2 + 1):
                out.append(_canon_fig_id(f"{ms3.group(1)}({chr(code)})"))
            return out
    out.append(_canon_fig_id(end_tok))
    return out


def extract_figures_from_text(text: str) -> List[Tuple[str, str, int]]:
    """Return list of (canon_fig, raw_disp, char_pos)."""
    hits: List[Tuple[str, str, int]] = []
    for m in _FIG_SPAN_V2_RE.finditer(text):
        pos = m.start()
        if pos > 0 and text[pos - 1] in _NON_FIG_PREFIX_CHARS:
            continue
        first_tok = m.group(1)
        after_first = text[m.end(1): m.end(1) + 2]
        if after_first and after_first[0] in "%％℃°":
            continue
        base_m = re.match(r"^([0-9０-９]+)", first_tok)
        if base_m and int(to_halfwidth(base_m.group(1))) > 300:
            continue
        c0, r0 = _canon_fig_id(first_tok)
        hits.append((c0, r0, pos))
        prev_tok = first_tok
        prev_base = base_m.group(1) if base_m else ""
        tail = m.group(2) or ""
        if tail:
            for sm in _FIG_SUB_ITEM_RE.finditer(tail):
                is_range = bool(sm.group(1))
                tok = sm.group(2)
                paren_only = sm.group(3)
                if paren_only and prev_base:
                    tok = f"{prev_base}{paren_only}"
                if not tok:
                    continue
                b_m = re.match(r"^([0-9０-９]+)", tok)
                if b_m and int(to_halfwidth(b_m.group(1))) > 300:
                    continue
                if is_range:
                    for cx, rx in _expand_fig_range(prev_tok, tok):
                        hits.append((cx, rx, pos))
                else:
                    cx, rx = _canon_fig_id(tok)
                    hits.append((cx, rx, pos))
                prev_tok = tok
                if b_m:
                    prev_base = b_m.group(1)
    return hits


def reconcile_figures(
    records: List[Dict[str, Any]],
    drawings_paras: Optional[List[str]] = None,
) -> Dict[str, Any]:
    fig_desc_map: Dict[str, List[str]] = defaultdict(list)
    body_map: Dict[str, List[str]] = defaultdict(list)
    raw_forms: Dict[str, Set[str]] = defaultdict(set)

    body_sections = {"embodiment", "summary", "background", "abstract", "preamble", "post_sign_prose"}

    for rec in records:
        sec = rec["section"]
        if sec == "claims" or sec == "sign_list":
            continue
        figs = extract_figures_from_text(rec["text"])
        for canon, raw_disp, _ in figs:
            raw_forms[canon].add(raw_disp)
            if sec == "fig_desc":
                fig_desc_map[canon].append(rec["locator"])
            elif sec in body_sections:
                body_map[canon].append(rec["locator"])

    desc_set = set(fig_desc_map.keys())
    body_set = set(body_map.keys())

    desc_by_base: Dict[int, Set[str]] = defaultdict(set)
    for f in desc_set:
        b = _fig_base_num(f)
        if b is not None:
            desc_by_base[b].add(f)
    body_by_base: Dict[int, Set[str]] = defaultdict(set)
    for f in body_set:
        b = _fig_base_num(f)
        if b is not None:
            body_by_base[b].add(f)

    body_only: List[Dict[str, Any]] = []
    list_only: List[Dict[str, Any]] = []
    subfig_notes: List[Dict[str, Any]] = []

    if desc_set:
        for f in sorted(body_set - desc_set, key=lambda x: (_fig_base_num(x) or 0, x)):
            b = _fig_base_num(f)
            if b is not None and not _is_sub_figure(f) and desc_by_base.get(b):
                subfig_notes.append(
                    {
                        "kind": "body_uses_parent_of_listed_subfigs",
                        "figure": f,
                        "related": sorted(desc_by_base[b]),
                        "locators": sorted(set(body_map[f]))[:8],
                        "count": len(body_map[f]),
                    }
                )
            elif b is not None and _is_sub_figure(f) and f"图{b}" in desc_set:
                subfig_notes.append(
                    {
                        "kind": "body_uses_subfig_of_listed_parent",
                        "figure": f,
                        "related": [f"图{b}"],
                        "locators": sorted(set(body_map[f]))[:8],
                        "count": len(body_map[f]),
                    }
                )
            else:
                body_only.append(
                    {
                        "figure": f,
                        "count": len(body_map[f]),
                        "locators": sorted(set(body_map[f]))[:10],
                    }
                )

        for f in sorted(desc_set - body_set, key=lambda x: (_fig_base_num(x) or 0, x)):
            b = _fig_base_num(f)
            if b is not None and _is_sub_figure(f) and f"图{b}" in body_set:
                continue
            if b is not None and not _is_sub_figure(f) and body_by_base.get(b):
                continue
            list_only.append(
                {
                    "figure": f,
                    "locators": sorted(set(fig_desc_map[f]))[:5],
                }
            )

    all_bases = sorted(set(desc_by_base.keys()) | set(body_by_base.keys()))
    sequence_gaps: List[int] = []
    if all_bases:
        max_b = max(all_bases)
        if max_b <= 150:
            present = set(all_bases)
            for k in range(1, max_b + 1):
                if k not in present:
                    sequence_gaps.append(k)

    case_mismatches = []
    for canon, forms in sorted(raw_forms.items()):
        if len(forms) > 1:
            case_mismatches.append({"figure": canon, "variants": sorted(forms)})

    drawings_audit: Optional[Dict[str, Any]] = None
    if drawings_paras is not None:
        drw_set: Set[str] = set()
        for ln in drawings_paras:
            for canon, _, _ in extract_figures_from_text(ln):
                drw_set.add(canon)
        drawings_audit = {
            "drawings_figures": sorted(drw_set, key=lambda x: (_fig_base_num(x) or 0, x)),
            "in_desc_not_in_drawings": sorted(desc_set - drw_set, key=lambda x: (_fig_base_num(x) or 0, x)),
            "in_drawings_not_in_desc": sorted(drw_set - desc_set, key=lambda x: (_fig_base_num(x) or 0, x)),
        }

    return {
        "has_fig_desc_section": bool(desc_set),
        "fig_desc_figures": sorted(desc_set, key=lambda x: (_fig_base_num(x) or 0, x)),
        "body_figures": sorted(body_set, key=lambda x: (_fig_base_num(x) or 0, x)),
        "body_only_figures": body_only,
        "list_only_figures": list_only,
        "sequence_gaps": [f"图{k}" for k in sequence_gaps],
        "subfig_parent_notes": subfig_notes,
        "figure_case_mismatches": case_mismatches,
        "drawings_audit": drawings_audit,
    }


# ---------------------------------------------------------------------------
# Module C: Reference Numeral Extraction & Bidirectional Audit (D11-D14)
# ---------------------------------------------------------------------------

# Supports: 10, 10a, 2A1, 10-1, 10_1, 10a-1, 10', Q1, S10, 120D
_REF_NUM_CORE = r"[0-9０-９]{1,4}(?:[-－_][0-9０-９A-Za-z]{1,3})?(?:[A-Za-zａ-ｚＡ-Ｚ]{1,2}[0-9０-９]{0,2})?(?:['′])?"
_SIGN_NUM_TOKEN = rf"(?:{_REF_NUM_CORE}|[A-Z]{{1,2}}[0-9０-９]{{1,3}}[A-Za-z]?)"
_SIGN_DELIM = r"[:：\-—–…・･\.．\t\u3000]+"
_SIGN_NUM_LIST = rf"(?:{_SIGN_NUM_TOKEN})(?:\s*[、,，/～~至]\s*(?:[-－]?{_SIGN_NUM_TOKEN}))*"

_SIGN_PAIR_RE = re.compile(
    rf"(?P<nums>{_SIGN_NUM_LIST})"
    rf"\s*(?:{_SIGN_DELIM}|[、\s]+)"
    rf"(?P<name>[\u4e00-\u9fffA-Za-z0-9（()）/\-·]+?)"
    rf"(?=\s*(?:[;；。\n]|(?:[,，、]\s*{_SIGN_NUM_LIST}\s*{_SIGN_DELIM})|$))"
)

_BARE_NUM_LIST_RE = re.compile(rf"^\s*({_SIGN_NUM_LIST})\s*$")


def _canon_ref_num(raw_num: str) -> Tuple[str, str]:
    s = raw_num.strip()
    hw = to_halfwidth(s).replace("′", "'")
    canon = hw.lower()
    return canon, hw


def _expand_num_list(nums_raw: str) -> List[Tuple[str, str]]:
    """Expand '10、20' or '10a～10c' or 'Q1~Q4' in sign list."""
    out: List[Tuple[str, str]] = []
    m_rng = re.match(
        r"^\s*([A-Za-z]*)([0-9０-９]+)([A-Za-zａ-ｚＡ-Ｚ]?)\s*[～~至]\s*([A-Za-z]*)([0-9０-９]+)([A-Za-zａ-ｚＡ-Ｚ]?)\s*$",
        nums_raw,
    )
    if m_rng and m_rng.group(1).upper() == m_rng.group(4).upper():
        pfx = m_rng.group(1)
        n1, l1 = to_halfwidth(m_rng.group(2)), to_halfwidth(m_rng.group(3))
        n2, l2 = to_halfwidth(m_rng.group(5)), to_halfwidth(m_rng.group(6))
        if n1 == n2 and l1 and l2 and ord(l1.lower()) < ord(l2.lower()) <= ord(l1.lower()) + 15:
            for c in range(ord(l1), ord(l2) + 1):
                out.append(_canon_ref_num(f"{pfx}{n1}{chr(c)}"))
            return out
        if not l1 and not l2 and int(n1) < int(n2) <= int(n1) + 20:
            for k in range(int(n1), int(n2) + 1):
                out.append(_canon_ref_num(f"{pfx}{k}"))
            return out
    for part in re.split(r"[、,，/]+", nums_raw):
        p = part.strip()
        if p and re.fullmatch(_SIGN_NUM_TOKEN, p):
            out.append(_canon_ref_num(p))
    return out


def _clean_sign_name(name: str) -> str:
    n = name.strip(" 、，,;；。:：-—–…・･")
    n = re.sub(r"^[0-9０-９]{1,2}(?=[一-鿿])", "", n)
    # Strip trailing parenthetical examples like "（第一切换部、第二切换部的一例）"
    n_stripped = re.sub(r"[（(][^（）()]{2,30}(?:的一例|的示例|一例|示例|例如[^（）()]*)[)）]$", "", n).strip()
    return n_stripped or n


def parse_sign_list(records: List[Dict[str, Any]]) -> Tuple[Dict[str, List[Dict[str, str]]], Dict[str, Set[str]]]:
    """Parse 附图标记说明 / 符号说明 into {canon_num: [{name, locator, raw_num}]}."""
    sign_defs: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    raw_forms: Dict[str, Set[str]] = defaultdict(set)

    sign_recs = [r for r in records if r["section"] == "sign_list"]
    pending_nums: Optional[Tuple[str, str]] = None  # (nums_raw, locator) for shifted bare-numeral lines

    for rec in sign_recs:
        txt = rec["text"].strip()
        if not txt:
            continue

        # Handle shifted Word layout where line i is bare "10" and line i+1 is "座椅11" or "LED170"
        if pending_nums is not None:
            _shifted_num_list = rf"(?:{_REF_NUM_CORE})(?:\s*[、,，/～~至]\s*(?:{_REF_NUM_CORE}))*"
            m_shifted = re.match(
                rf"^([\u4e00-\u9fffA-Za-z（()）/\-·]{{1,28}}?)\s*({_shifted_num_list})$",
                txt.strip(" ，,。;；"),
            )
            if m_shifted and re.search(r"[\u4e00-\u9fffA-Z]", m_shifted.group(1)):
                p_nums, p_loc = pending_nums
                part_nm = _clean_sign_name(m_shifted.group(1))
                for canon, hw in _expand_num_list(p_nums):
                    raw_forms[canon].add(hw)
                    sign_defs[canon].append({"name": part_nm, "locator": p_loc, "raw_num": hw})
                pending_nums = (m_shifted.group(2).strip(), rec["locator"])
                continue
            elif not _BARE_NUM_LIST_RE.match(txt) and len(txt) <= 30 and re.search(r"[\u4e00-\u9fffA-Z]", txt) and not re.search(r"[0-9０-９]", txt):
                p_nums, p_loc = pending_nums
                part_nm = _clean_sign_name(txt)
                for canon, hw in _expand_num_list(p_nums):
                    raw_forms[canon].add(hw)
                    sign_defs[canon].append({"name": part_nm, "locator": p_loc, "raw_num": hw})
                pending_nums = None
                continue
            else:
                pending_nums = None

        # Detect bare numeral line (e.g. "10" or "120、120A") that expects part name on next line
        m_bare = _BARE_NUM_LIST_RE.match(txt)
        if m_bare:
            pending_nums = (m_bare.group(1).strip(), rec["locator"])
            continue

        chunks = re.split(r"[;；\n]+", txt)
        for ch in chunks:
            ch = ch.strip()
            if not ch:
                continue
            matched_any = False
            for m in _SIGN_PAIR_RE.finditer(ch):
                nums_raw = m.group("nums").strip()
                name = _clean_sign_name(m.group("name"))
                if not name or len(name) > 28 or not re.search(r"[\u4e00-\u9fffA-Z]", name):
                    continue
                if re.search(r"[。！？]", name):
                    continue
                expanded = _expand_num_list(nums_raw)
                if not expanded:
                    continue
                matched_any = True
                for canon, hw in expanded:
                    raw_forms[canon].add(hw)
                    if has_fullwidth_alnum(nums_raw):
                        raw_forms[canon].add(nums_raw.strip())
                    sign_defs[canon].append(
                        {"name": name, "locator": rec["locator"], "raw_num": hw}
                    )
            if not matched_any:
                # Reverse form inside sign_list: "基板10" / "基板：10"
                m_rev = re.match(
                    rf"^([\u4e00-\u9fffA-Za-z（()）/\-·]{{2,24}})\s*[:：\-—…・･\s]*({_SIGN_NUM_TOKEN})$",
                    ch.strip(" ，,。"),
                )
                if m_rev and re.search(r"[\u4e00-\u9fff]", m_rev.group(1)):
                    name = _clean_sign_name(m_rev.group(1))
                    canon, hw = _canon_ref_num(m_rev.group(2))
                    raw_forms[canon].add(hw)
                    sign_defs[canon].append(
                        {"name": name, "locator": rec["locator"], "raw_num": hw}
                    )
    return sign_defs, raw_forms


# Non-reference prefix words (immediately before a digit)
_NON_REF_PREFIX_WORDS = (
    "专利文献", "非专利文献", "参考文献", "对比文件", "引用文献", "现有技术文献", "文献",
    "独立权利要求", "从属权利要求", "权利要求", "权项",
    "实施例方式", "具体实施例", "实施例", "比较例", "试验例", "实验例", "参考例",
    "测试例", "制备例", "合成例", "应用例", "变形例", "变更例", "修改例",
    "实施方式", "实施方案", "实施形态", "形态", "方式", "方案", "模式", "例子", "例",
    "技术方案", "附记", "特征", "条款", "条件", "方面", "步骤", "工序", "阶段",
    "周期", "轮次", "附图", "图", "表格", "表", "数学式", "化学式", "反应式", "公式", "式",
    "段落", "段", "章节", "节", "页", "行", "列", "项", "条", "款", "目", "版", "代",
    "型号", "系列", "编号", "序号", "号", "第",
    "阈值", "范围", "性质", "状态", "场景", "区间", "层级", "级别", "等级", "条件", "标准",
    "约", "大约", "至少", "至多", "超过", "大于", "小于", "等于", "不大于", "不小于",
    "不少于", "不超过", "高于", "低于", "达到", "增至", "降至", "相差", "间隔", "间距",
    "距离", "长度", "宽度", "高度", "厚度", "直径", "半径", "角度", "温度", "压力",
    "时间", "频率", "电压", "电流", "功率", "浓度", "比例", "比率", "含量", "重量",
    "质量", "体积", "面积", "数量", "数目", "个数", "次数", "层数", "速度", "速率",
    "粘度", "黏度", "密度", "硬度", "强度", "电阻", "电容", "电感", "波长", "折射率",
    "发生次数加", "次数加", "加", "减", "乘", "除",
    "为", "是", "有", "含", "占", "达", "取", "设", "成", "呈", "比", "较", "距", "离",
    "从", "自", "由", "至", "到", "在", "于", "每", "共", "各", "均", "仅", "只",
    "和", "与", "或", "及", "将", "把", "被", "以", "按", "经", "用", "使", "令", "对",
    "向", "往", "沿", "绕", "如", "即", "则", "而", "且", "并", "又", "再", "也", "还",
    "的", "地", "得", "了", "着", "过",
)
_NON_REF_PREFIX_RE = re.compile(
    "(?:" + "|".join(sorted(_NON_REF_PREFIX_WORDS, key=len, reverse=True)) + ")$"
)

# Immediate suffix units/counters (means the number is a measurement/quantity, not a ref numeral)
_UNIT_SUFFIX_RE = re.compile(
    r"^(?:\s*)(?:"
    r"[%％℃℉°Ωμ]|°C|K\b|Pa\b|kPa|MPa|GPa|bar\b|atm\b|"
    r"mm\b|cm\b|dm\b|km\b|μm|um\b|nm\b|pm\b|Å|mil\b|m/s|km/h|g/cm|kg/m|"
    r"mg\b|kg\b|mol\b|mmol|mL\b|ml\b|μL|uL\b|ppm\b|ppb\b|wt%|vol%|mass%|mol%|"
    r"Hz|kHz|MHz|GHz|mV\b|kV\b|mA\b|μA|uA\b|mW\b|kW\b|MW\b|kΩ|MΩ|"
    r"mF\b|μF|nF\b|pF\b|mH\b|μH|kJ\b|eV\b|keV|MeV|kN\b|Nm\b|rpm\b|bps|kbps|Mbps|Gbps|"
    r"KB\b|MB\b|GB\b|TB\b|bit\b|px\b|dpi\b|ms\b|μs|us\b|ns\b|ps\b|min\b|hr\b|hrs\b|dB\b|lm\b|lx\b|cP\b|"
    r"年|月|日|天|周|小时|分钟|毫秒|微秒|纳秒|秒|分|时|"
    r"个|只|台|套|件|块|片|张|根|条|支|段|节|层|级|倍|次|遍|轮|批|组|对|双|排|列|行|页|卷|册|章|篇|"
    r"项|款|目|种|类|型|号|位|比特|字节|像素|帧|相|极|轴|维|元|步|道|处|名|人|家|份|"
    r"重量份|质量份|体积份|摩尔|当量|微米|纳米|毫米|厘米|分米|千米|公里|米|毫克|千克|公斤|克|吨|毫升|升|"
    r"度|弧度|赫兹|伏特|伏|安培|安|瓦特|瓦|欧姆|欧|焦耳|焦|牛顿|牛|兆帕|千帕|帕|巴|摄氏度|开尔文"
    r")"
)

# Boundary stop-words that split a preceding clause from the component noun phrase
_CLAUSE_BREAK_WORDS = (
    "如图", "如图所示", "图所示", "所示的", "所示", "示出的", "示出", "表示的", "表示",
    "所述的", "所述", "上述的", "上述", "前述的", "前述", "下述的", "下述", "后述的", "后述",
    "其他的", "其他", "其它的", "其它", "另一个", "另一", "各个", "每个", "多个", "至少一个",
    "一个", "两个", "三个", "四个", "五个", "若干", "其中", "并且", "而且", "或者", "以及",
    "同时", "然后", "接着", "进而", "从而", "以便", "用于", "用以", "用来", "能够", "可以",
    "需要", "应当", "应该", "必须", "通过", "经过", "经由", "利用", "采用", "使用", "借助",
    "基于", "根据", "按照", "包括", "包含", "具有", "设有", "形成有", "形成", "配置有", "配置",
    "设置有", "设置", "安装有", "安装", "连接到", "连接于", "连接至", "连接", "固定到", "固定于",
    "固定", "位于", "置于", "处于", "属于", "作为", "称为", "对应于", "对应的", "对应",
    "朝向", "面向", "沿着", "围绕", "覆盖", "接触", "驱动", "控制", "检测", "接收", "发送",
    "输出", "输入", "存储", "计算", "判断", "确定", "获取", "取得", "生成", "产生", "提供",
    "形成为", "构成为", "构成", "组装", "装配", "嵌合", "接合", "耦合", "配合", "支撑", "支承",
    "保持", "容纳", "收容", "包围", "穿插", "穿过", "贯通", "延伸", "移动", "转动", "旋转",
    "滑动", "摆动", "振动", "发光", "受光", "加热", "冷却", "供给", "排出", "导入", "导出",
    "输送", "传送", "传递", "施加", "加载", "照射", "反射", "透射", "折射", "吸收",
    "代替", "取代", "替代", "选定", "选择", "设定", "注意", "参照", "参考", "说明", "解释",
    "满足", "超过", "达到", "提高", "降低", "增加", "减少", "设想", "准备", "工序中", "步骤中",
    "过程中", "状态中", "情况中", "条件下", "例如", "诸如", "比如", "即",
    "为", "是", "有", "在", "于", "将", "把", "被", "使", "令", "若", "当", "若",
    "只要", "进行", "未进行", "一根", "对", "向", "从", "自", "由", "至", "到", "与", "和", "及", "或", "经", "用", "以",
    "该", "本", "各", "其", "此", "这", "那", "的", "地", "得", "了", "着", "并", "且", "而",
    "则", "均", "都", "也", "还", "再", "又", "仅", "只", "可", "会", "能", "已", "未", "不", "无",
    "来", "去", "下",
)
_CLAUSE_BREAK_RE = re.compile(
    "(?:" + "|".join(sorted(_CLAUSE_BREAK_WORDS, key=len, reverse=True)) + ")"
)

_MODIFIER_VERBS = {
    "控制", "检测", "接收", "发送", "输出", "输入", "存储", "计算", "判断", "确定",
    "获取", "取得", "生成", "产生", "驱动", "固定", "连接", "支撑", "支承", "保持",
    "容纳", "收容", "加热", "冷却", "供给", "排出", "导入", "导出", "输送", "传送",
    "发光", "受光", "反射", "透射", "折射", "吸收", "密封", "散热", "导热", "导电",
    "绝缘", "缓冲", "阻挡", "保护", "粘接", "封装", "定位", "导向", "限位", "调节",
    "传动", "过滤", "分离", "混合", "搅拌", "压缩", "膨胀", "显示", "处理", "传输",
    "转换", "放大", "隔离", "耦合", "分配", "合成", "调制", "解调", "编码", "解码",
    "设定", "选择", "选定", "移动", "转动", "旋转", "滑动", "摆动", "振动",
}
_HEAD_NOUN_RE = re.compile(
    r"^(?:[\u4e00-\u9fff]{0,4})(?:部|器|机|装置|机构|单元|模块|组件|部件|元件|构件|结构|系统|电路|回路|"
    r"芯片|基板|板|片|层|膜|壳体?|盒|箱|架|座|台|盘|轮|轴|杆|柱|管|孔|槽|腔|室|通道|口|端|面|壁|"
    r"线|带|链|网|阀|泵|缸|塞|盖|门|窗|镜|灯|源|头|嘴|针|轨|臂|爪|夹|扣|销|栓|垫|圈|环|球|块|体|件|"
    r"芯|极|区|域|段|框|屏|键|钮|开关|传感器|电机|电池|线圈|弹簧|轴承|齿轮|支架|接头|接口|端口|端子|"
    r"引脚|焊盘|导线|电缆|天线|透镜|棱镜|光栅|波导|晶体管|二极管|电阻|电容|电感|载体|基体|涂层|镀层|信息|物|品|剂)"
)

_GENERIC_PART_NAMES = {
    "装置", "部件", "元件", "构件", "结构", "机构", "组件", "单元", "模块", "系统", "部分",
    "主体", "本体", "外壳", "壳体", "基板", "基材", "基体", "载体", "材料", "物体", "对象",
    "区域", "空间", "位置", "方向", "表面", "侧面", "顶面", "底面", "端面", "内面", "外面",
    "内壁", "外壁", "侧壁", "底部", "顶部", "端部", "一端", "另一端", "一侧", "另一侧",
    "内部", "外部", "中间", "中心", "通道", "开口", "开口部", "孔", "槽", "腔", "室", "层", "膜",
    "板", "片", "壁", "壁部", "面", "端", "侧", "部", "器", "件", "体", "管", "杆", "轴", "线",
    "区", "段", "口", "头", "座", "架", "壳", "盖", "盘", "轮", "齿", "阀", "泵", "极",
    "凸部", "凹部", "凸缘部", "筒状部", "延伸部", "板状部", "基部", "工作部", "中央部",
    "电路", "回路", "信号", "数据", "信息", "图像", "电源", "连接", "接头", "接口", "端口", "端子",
    "金属", "树脂", "气体", "液体", "流体", "溶液", "颗粒", "粉末", "纤维", "涂层", "镀层",
    "方式", "方法", "步骤", "过程", "阶段", "状态", "结果", "内容", "范围", "条件", "参数",
    "第一", "第二", "第三", "第四", "第五", "电极", "晶体管", "开关", "传感器", "电阻", "电容",
    "继电器", "加热器", "输出端子", "乘法器", "加法器", "评价电路", "生成电路",
}

# Candidate numeral regex in body text (digits-first, optionally parenthesized)
# Lookahead ensures we NEVER truncate 2A1 into 2A or 2d1 into 2d!
_BODY_NUM_RE = re.compile(
    rf"(?P<open>[（(]?)"
    rf"(?P<num>{_REF_NUM_CORE})(?![0-9０-９A-Za-zａ-ｚＡ-Ｚ])"
    rf"(?P<close>[)）]?)"
)


def _extract_part_name_before(
    text: str,
    num_start: int,
    known_names_sorted: List[str],
) -> Optional[str]:
    """Extract the Chinese component name immediately preceding text[num_start]."""
    prefix = text[:num_start]
    prefix_r = re.sub(r"[ \t\u3000]{1,2}$", "", prefix)
    if not prefix_r:
        return None
    last_ch = prefix_r[-1]
    if last_ch in "，。；：、！？,.!?;:+-=×÷/^_~～<>≤≥±/\\|【】[]（）()《》“”\"'‘’":
        return None
    if last_ch.isdigit() or ("\uff10" <= last_ch <= "\uff19"):
        return None

    # 1. Exact snap to a known sign-list component name FIRST (longest first)
    for kn in known_names_sorted:
        if prefix_r.endswith(kn):
            return kn

    # Reject non-ref prefix words right before the numeral
    if _NON_REF_PREFIX_RE.search(prefix_r):
        return None
    # Reject chemical formula / ASCII-letter glue like "SiO2", "CO2", "H2O", "C6", "SUS304"
    if re.search(r"[A-Za-z]$", prefix_r):
        return None

    # 2. Extract contiguous noun-phrase tail (up to 18 chars after punctuation)
    m_seg = re.search(r"([\u4e00-\u9fffA-Za-z0-9·]{1,18})$", prefix_r)
    if not m_seg:
        return None
    seg = m_seg.group(1)

    cut = 0
    for bm in _CLAUSE_BREAK_RE.finditer(seg):
        w = bm.group(0)
        rem = seg[bm.end():]
        if w in _MODIFIER_VERBS and _HEAD_NOUN_RE.match(rem):
            continue
        cut = bm.end()
    cand = seg[cut:].strip()

    cand = re.sub(r"^[0-9０-９]+(?=[\u4e00-\u9fff])", "", cand)
    if not cand or len(cand) < 2 or len(cand) > 14:
        return None
    if not re.search(r"[\u4e00-\u9fff]", cand):
        return None
    if _NON_REF_PREFIX_RE.fullmatch(cand):
        return None
    return cand


def _is_benign_abbreviation(name_a: str, name_b: str) -> bool:
    """Return True if one name is a strict substring/suffix abbreviation of the other."""
    a = name_a.strip()
    b = name_b.strip()
    if a == b:
        return True
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    if short in long_:
        return True
    num_map = str.maketrans("一二三四五六七八九", "123456789")
    a2 = a.translate(num_map)
    b2 = b.translate(num_map)
    if a2 == b2:
        return True
    short2, long2 = (a2, b2) if len(a2) < len(b2) else (b2, a2)
    if short2 in long2:
        return True
    return False


def _base_num_family(canon_num: str) -> str:
    m = re.match(r"^(\d+)", canon_num)
    return m.group(1) if m else canon_num


def _are_same_num_family(nums: Sequence[str]) -> bool:
    bases = {_base_num_family(n) for n in nums}
    return len(bases) == 1


def _is_multi_embodiment_shift(nums: Sequence[str]) -> bool:
    ints = []
    for n in nums:
        b = _base_num_family(n)
        if not b.isdigit():
            return False
        ints.append(int(b))
    if len(set(ints)) < 2:
        return False
    mods = {x % 100 for x in ints}
    return len(mods) == 1 and min(ints) < 100 and max(ints) >= 100


def audit_reference_numerals(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    sign_defs, raw_forms = parse_sign_list(records)
    known_names_set: Set[str] = set()
    for defs in sign_defs.values():
        for d in defs:
            known_names_set.add(d["name"])
    known_names_sorted = sorted(known_names_set, key=len, reverse=True)

    letter_sign_codes = {k for k in sign_defs.keys() if re.match(r"^[a-z]", k)}

    num_to_names: Dict[str, Dict[str, List[Dict[str, str]]]] = defaultdict(lambda: defaultdict(list))
    name_to_nums: Dict[str, Dict[str, List[Dict[str, str]]]] = defaultdict(lambda: defaultdict(list))
    bare_num_hits: Dict[str, Set[str]] = defaultdict(set)
    fullwidth_hits: Dict[str, List[Dict[str, str]]] = defaultdict(list)

    for canon, defs in sign_defs.items():
        for d in defs:
            rec_obj = {
                "locator": d["locator"],
                "section": "sign_list",
                "snippet": f"{d['raw_num']}：{d['name']}",
            }
            num_to_names[canon][d["name"]].append(rec_obj)
            name_to_nums[d["name"]][canon].append(rec_obj)

    scan_sections = {"fig_desc", "embodiment", "summary", "abstract", "preamble", "post_sign_prose"}
    for rec in records:
        sec = rec["section"]
        if sec not in scan_sections and sec != "claims":
            continue
        text = rec["text"]

        masked = list(text)
        for fm in _FIG_SPAN_V2_RE.finditer(text):
            if fm.start() > 0 and text[fm.start() - 1] in _NON_FIG_PREFIX_CHARS:
                continue
            for p in range(fm.start(), fm.end()):
                masked[p] = " "
        for pm in re.finditer(r"(?:CN|JP|US|WO|EP|KR|GB/T|ISO|IEC|JIS|ASTM)\s*[0-9A-Za-z\-./]+", text):
            for p in range(pm.start(), pm.end()):
                masked[p] = " "
        scan_text = "".join(masked)

        for m in _BODY_NUM_RE.finditer(scan_text):
            op, raw_num, cl = m.group("open"), m.group("num"), m.group("close")
            if bool(op) != bool(cl):
                num_start = m.start("num")
                num_end = m.end("num")
                is_paren = False
            else:
                num_start = m.start()
                num_end = m.end()
                is_paren = bool(op and cl)

            if sec == "claims" and not is_paren:
                continue

            canon, hw = _canon_ref_num(raw_num)
            base_digits = _base_num_family(canon)
            if not base_digits.isdigit():
                continue
            base_val = int(base_digits)

            if canon not in sign_defs:
                if base_val == 0 or (len(base_digits) > 1 and base_digits.startswith("0")):
                    continue
                if 1900 <= base_val <= 2099 and len(base_digits) == 4:
                    continue
                # Reject standalone SI-unit-like tokens (1u, 10u, 100u, 1m, 5s, 2h) unless defined in sign_list
                if re.fullmatch(r"\d+[umshgklv]", canon) and not is_paren:
                    # Only reject if followed by punctuation/Chinese verb rather than another ref numeral
                    # Actually in Chinese patents, lowercase 1u/10u/100u/1m are almost always units unless in sign_list
                    if re.fullmatch(r"(?:1|10|100|1000)[um]|(?:\d+)(?:ms|us|ns|mm|cm|nm|kg|mg|ml|hz|kv|mv|ma|mw)", canon):
                        continue

            after = scan_text[num_end: num_end + 12]
            if after:
                if re.match(r"^\.[0-9０-９]", after):
                    continue
                if re.match(r"^[:：/×÷^][0-9０-９]", after):
                    continue
                if _UNIT_SUFFIX_RE.match(after):
                    continue
            before_ch = scan_text[num_start - 1] if num_start > 0 else ""
            if before_ch in ".+-=×÷/^_<>≤≥±:":
                continue

            m_rng_after = re.match(r"^\s*[～~至到\-－]\s*[0-9０-９]+(?:\.[0-9０-９]+)?", after)
            if m_rng_after:
                after_rng = scan_text[num_end + m_rng_after.end(): num_end + m_rng_after.end() + 12]
                if _UNIT_SUFFIX_RE.match(after_rng):
                    continue

            if canon in sign_defs:
                bare_num_hits[canon].add(rec["locator"])

            part_name = _extract_part_name_before(scan_text, num_start, known_names_sorted)
            if not part_name:
                continue

            raw_forms[canon].add(hw)
            if has_fullwidth_alnum(raw_num):
                raw_forms[canon].add(raw_num)
                fullwidth_hits[canon].append(
                    {"locator": rec["locator"], "raw": raw_num, "snippet": compact_snippet(text, m.start())}
                )
            bare_num_hits[canon].add(rec["locator"])
            hit_obj = {
                "locator": rec["locator"],
                "section": sec,
                "snippet": compact_snippet(text, m.start()),
            }
            num_to_names[canon][part_name].append(hit_obj)
            name_to_nums[part_name][canon].append(hit_obj)

        if letter_sign_codes:
            for code in letter_sign_codes:
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(code)}(?![A-Za-z0-9])", scan_text, re.IGNORECASE):
                    bare_num_hits[code].add(rec["locator"])

    # -----------------------------------------------------------------------
    # Compute D13: Same numeral -> 2+ genuinely different part names
    # -----------------------------------------------------------------------
    d13_conflicts: List[Dict[str, Any]] = []
    for canon, names_dict in sorted(num_to_names.items(), key=lambda kv: (int(_base_num_family(kv[0])) if _base_num_family(kv[0]).isdigit() else 999999, kv[0])):
        names = list(names_dict.keys())
        if len(names) < 2:
            continue

        defined_names = [d["name"] for d in sign_defs.get(canon, [])]
        names_sorted = sorted(
            names,
            key=lambda n: (n in defined_names, len(names_dict[n]), len(n)),
            reverse=True,
        )
        clusters: List[List[str]] = []
        for nm in names_sorted:
            placed = False
            for cl in clusters:
                if any(_is_benign_abbreviation(nm, member) for member in cl):
                    cl.append(nm)
                    placed = True
                    break
            if not placed:
                clusters.append([nm])

        if len(clusters) >= 2:
            cluster_details = []
            for cl in clusters:
                rep = cl[0]
                hits = []
                for nm in cl:
                    hits.extend(names_dict[nm])
                body_hits = [h for h in hits if h["section"] != "sign_list"]
                in_sign = any(h["section"] == "sign_list" for h in hits)
                cluster_details.append(
                    {
                        "name": rep,
                        "aliases": cl[1:],
                        "in_sign_list": in_sign,
                        "count": len(body_hits) + (1 if in_sign else 0),
                        "body_count": len(body_hits),
                        "locators": sorted({h["locator"] for h in hits})[:8],
                        "sample": hits[0]["snippet"] if hits else "",
                    }
                )
            d13_conflicts.append(
                {
                    "numeral": canon,
                    "defined_in_sign_list": defined_names,
                    "distinct_parts": cluster_details,
                }
            )

    # -----------------------------------------------------------------------
    # Compute D12: Same part name -> 2+ distinct numerals
    # -----------------------------------------------------------------------
    d12_conflicts: List[Dict[str, Any]] = []
    d12_multi_embodiment_notes: List[Dict[str, Any]] = []

    for pname, nums_dict in sorted(name_to_nums.items()):
        if len(nums_dict) < 2:
            continue
        if pname in _GENERIC_PART_NAMES and pname not in known_names_set:
            continue
        num_keys = list(nums_dict.keys())
        if _are_same_num_family(num_keys):
            continue

        # If ALL numerals for this part name are explicitly defined in sign_list with THIS exact same part name
        # (e.g., "111、112 继电器" or "201, 202, 203 第一外观信息"), it is an INTENTIONAL multi-instance definition!
        if sign_defs and all(
            any(_is_benign_abbreviation(pname, d["name"]) for d in sign_defs.get(n, []))
            for n in num_keys
        ):
            continue

        num_details = []
        for n, hits in sorted(nums_dict.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            body_hits = [h for h in hits if h["section"] != "sign_list"]
            in_sign = any(h["section"] == "sign_list" for h in hits)
            num_details.append(
                {
                    "numeral": n,
                    "in_sign_list": in_sign,
                    "sign_list_def": [d["name"] for d in sign_defs.get(n, [])],
                    "count": len(body_hits) + (1 if in_sign else 0),
                    "body_count": len(body_hits),
                    "locators": sorted({h["locator"] for h in hits})[:8],
                    "sample": hits[0]["snippet"] if hits else "",
                }
            )

        counts = [d["count"] for d in num_details]
        is_island_typo = (max(counts) >= 3 and min(counts) == 1) or (
            any(d["in_sign_list"] for d in num_details)
            and any(not d["in_sign_list"] for d in num_details)
        )
        entry = {
            "part_name": pname,
            "is_island_typo_suspect": is_island_typo,
            "numerals": num_details,
        }
        if _is_multi_embodiment_shift(num_keys) and not is_island_typo:
            d12_multi_embodiment_notes.append(entry)
        else:
            d12_conflicts.append(entry)

    d12_conflicts.sort(
        key=lambda x: (x["is_island_typo_suspect"], sum(d["count"] for d in x["numerals"])),
        reverse=True,
    )

    # -----------------------------------------------------------------------
    # Compute D11: Sign list vs Body completeness (when sign_list exists)
    # -----------------------------------------------------------------------
    d11_undef_in_sign_list: List[Dict[str, Any]] = []
    d11_unused_from_sign_list: List[Dict[str, Any]] = []
    if sign_defs:
        sign_bases = {_base_num_family(k) for k in sign_defs.keys()}
        body_numerals = {
            k for k, nd in num_to_names.items()
            if any(h["section"] != "sign_list" for hits in nd.values() for h in hits)
        }
        body_bases = {_base_num_family(k) for k in bare_num_hits.keys()}

        for k in sorted(body_numerals - set(sign_defs.keys()), key=lambda x: (int(_base_num_family(x)) if _base_num_family(x).isdigit() else 999999, x)):
            if _base_num_family(k) in sign_bases:
                continue
            names_counts = {
                nm: len([h for h in hits if h["section"] != "sign_list"])
                for nm, hits in num_to_names[k].items()
            }
            total_body = sum(names_counts.values())
            if _base_num_family(k).isdigit() and int(_base_num_family(k)) < 10 and total_body < 2:
                continue
            locs = sorted({h["locator"] for hits in num_to_names[k].values() for h in hits if h["section"] != "sign_list"})
            d11_undef_in_sign_list.append(
                {
                    "numeral": k,
                    "names": names_counts,
                    "count": total_body,
                    "locators": locs[:8],
                }
            )

        for k in sorted(set(sign_defs.keys()) - set(bare_num_hits.keys()), key=lambda x: (int(_base_num_family(x)) if _base_num_family(x).isdigit() else 999999, x)):
            if _base_num_family(k) in body_bases:
                continue
            d11_unused_from_sign_list.append(
                {
                    "numeral": k,
                    "defined_name": sign_defs[k][0]["name"],
                    "locator": sign_defs[k][0]["locator"],
                }
            )

    # -----------------------------------------------------------------------
    # Compute D14: Case / fullwidth format inconsistencies
    # -----------------------------------------------------------------------
    d14_issues: List[Dict[str, Any]] = []
    for canon, forms in sorted(raw_forms.items()):
        if len(forms) > 1:
            d14_issues.append(
                {
                    "numeral": canon,
                    "kind": "mixed_case_or_width",
                    "variants": sorted(forms),
                }
            )
    for canon, hits in sorted(fullwidth_hits.items()):
        if not any(x["numeral"] == canon for x in d14_issues):
            d14_issues.append(
                {
                    "numeral": canon,
                    "kind": "fullwidth_digits",
                    "variants": sorted({h["raw"] for h in hits}),
                    "locators": sorted({h["locator"] for h in hits})[:6],
                }
            )

    # -----------------------------------------------------------------------
    # Build clean Forward & Reverse Inventory for Appendix B
    # -----------------------------------------------------------------------
    d13_num_set = {x["numeral"] for x in d13_conflicts}
    d12_name_set = {x["part_name"] for x in d12_conflicts}

    forward_map: List[Dict[str, Any]] = []
    for canon, nd in sorted(num_to_names.items(), key=lambda kv: (int(_base_num_family(kv[0])) if _base_num_family(kv[0]).isdigit() else 999999, kv[0])):
        names_list = sorted(nd.keys(), key=lambda n: -len(nd[n]))
        forward_map.append(
            {
                "numeral": canon,
                "names": names_list,
                "defined_in_sign_list": [d["name"] for d in sign_defs.get(canon, [])],
                "has_d13_conflict": canon in d13_num_set,
                "total_occurrences": sum(len(v) for v in nd.values()),
            }
        )

    reverse_map: List[Dict[str, Any]] = []
    for pname, nd in sorted(name_to_nums.items()):
        nums_list = sorted(nd.keys(), key=lambda k: (int(_base_num_family(k)) if _base_num_family(k).isdigit() else 999999, k))
        reverse_map.append(
            {
                "part_name": pname,
                "numerals": nums_list,
                "has_d12_conflict": pname in d12_name_set,
                "total_occurrences": sum(len(v) for v in nd.values()),
            }
        )

    return {
        "has_sign_list": bool(sign_defs),
        "sign_list_count": len(sign_defs),
        "unique_numerals_total": len(num_to_names),
        "d13_same_num_diff_names": d13_conflicts,
        "d12_same_name_diff_nums": d12_conflicts,
        "d12_multi_embodiment_notes": d12_multi_embodiment_notes,
        "d11_undef_in_sign_list": d11_undef_in_sign_list,
        "d11_unused_from_sign_list": d11_unused_from_sign_list,
        "d14_format_inconsistencies": d14_issues,
        "forward_map": forward_map,
        "reverse_map": reverse_map,
    }


# ---------------------------------------------------------------------------
# Markdown Report Generator (Aligned with references/output-templates.md Template 2)
# ---------------------------------------------------------------------------

def render_markdown(report: Dict[str, Any]) -> str:
    fig = report["figures"]
    ref = report["references"]
    lines: List[str] = []

    lines.append("# 附图与附图标记自动对账结果")
    lines.append("")
    lines.append("## 汇总统计")
    lines.append(f"- 附图说明列出图号：{len(fig['fig_desc_figures'])} 个；正文引用图号：{len(fig['body_figures'])} 个")
    lines.append(
        f"- 图号异常（E5/F7）：正文引用但附图说明未列 **{len(fig['body_only_figures'])}** 个，"
        f"附图说明列出但正文未引用 **{len(fig['list_only_figures'])}** 个，"
        f"图号跳号 **{len(fig['sequence_gaps'])}** 个"
    )
    lines.append(
        f"- 附图标记总数：**{ref['unique_numerals_total']}** 个"
        + (f"（附图标记说明定义 {ref['sign_list_count']} 个）" if ref["has_sign_list"] else "（未检测到独立「附图标记说明」章节）")
    )
    lines.append(
        f"- 标记异常候选：D13 同号异名 **{len(ref['d13_same_num_diff_names'])}** 处，"
        f"D12 同名异号 **{len(ref['d12_same_name_diff_nums'])}** 处，"
        f"D11 定义/使用不一致 **{len(ref['d11_undef_in_sign_list']) + len(ref['d11_unused_from_sign_list'])}** 处，"
        f"D14 格式/大小写不一致 **{len(ref['d14_format_inconsistencies'])}** 处"
    )
    lines.append("")

    lines.append("## 一、图号双向对账（E5 / F7）")
    if not fig["has_fig_desc_section"]:
        lines.append("- 未检测到独立的「附图说明」章节，仅统计正文引用图号：" + ("、".join(fig["body_figures"]) or "无"))
    else:
        if fig["body_only_figures"]:
            lines.append("### ❌ 正文引用但「附图说明」未列出")
            for item in fig["body_only_figures"]:
                lines.append(f"- **{item['figure']}**（正文出现 {item['count']} 次，位置：{', '.join(item['locators'])}）")
        if fig["list_only_figures"]:
            lines.append("### ⚠️ 「附图说明」列出但正文未引用")
            for item in fig["list_only_figures"]:
                lines.append(f"- **{item['figure']}**（位置：{', '.join(item['locators'])}）")
        if fig["sequence_gaps"]:
            lines.append("### ⚠️ 图号序列跳号")
            lines.append("- 缺失图号：" + "、".join(fig["sequence_gaps"]))
        if fig["figure_case_mismatches"]:
            lines.append("### ⚠️ 图号大小写/格式不统一")
            for item in fig["figure_case_mismatches"]:
                lines.append(f"- **{item['figure']}**：混用 {' / '.join(item['variants'])}")
        if fig["subfig_parent_notes"]:
            lines.append("### ℹ️ 子图与总图泛称说明（通常非错误，仅供复核）")
            for note in fig["subfig_parent_notes"]:
                lines.append(
                    f"- 正文写 **{note['figure']}**（{note['count']}次），附图说明对应 {', '.join(note['related'])}"
                )
        if not (fig["body_only_figures"] or fig["list_only_figures"] or fig["sequence_gaps"] or fig["figure_case_mismatches"]):
            lines.append("- ✅ 附图说明与正文图号完全对应，无漏列、无跳号。")
    if fig.get("drawings_audit"):
        da = fig["drawings_audit"]
        if da["in_desc_not_in_drawings"] or da["in_drawings_not_in_desc"]:
            lines.append("### 附图文件比对（E5 / F7）")
            if da["in_desc_not_in_drawings"]:
                lines.append("- 附图说明有但附图文件未检出：" + "、".join(da["in_desc_not_in_drawings"]))
            if da["in_drawings_not_in_desc"]:
                lines.append("- 附图文件有但附图说明未列：" + "、".join(da["in_drawings_not_in_desc"]))
    lines.append("")

    lines.append("## 二、附图标记异常候选清单（请逐条复核后写入正文与附录B）")

    lines.append("### 1. D13 候选：同一标记指代不同部件")
    if not ref["d13_same_num_diff_names"]:
        lines.append("- ✅ 未发现 D13 冲突。")
    else:
        for item in ref["d13_same_num_diff_names"]:
            parts_desc = " vs ".join(
                f"「{p['name']}」({p['count']}次, {', '.join(p['locators'][:3])})"
                for p in item["distinct_parts"]
            )
            lines.append(f"- ❌ 标记 **{item['numeral']}**：{parts_desc}")
            for p in item["distinct_parts"]:
                if p.get("sample"):
                    lines.append(f"  - `{p['name']}` 示例：{p['sample']}")

    lines.append("")
    lines.append("### 2. D12 候选：同一部件使用不同标记")
    if not ref["d12_same_name_diff_nums"]:
        lines.append("- ✅ 未发现 D12 冲突。")
    else:
        for item in ref["d12_same_name_diff_nums"]:
            tag = "【疑似孤岛笔误】" if item["is_island_typo_suspect"] else ""
            nums_desc = " vs ".join(
                f"**{n['numeral']}**({n['count']}次, {', '.join(n['locators'][:3])})"
                for n in item["numerals"]
            )
            lines.append(f"- ❌ {tag}部件「**{item['part_name']}**」：{nums_desc}")
    if ref["d12_multi_embodiment_notes"]:
        lines.append("")
        lines.append("#### ℹ️ 疑似跨实施例 +100 顺延编号（仅供复核）")
        for item in ref["d12_multi_embodiment_notes"][:15]:
            nums_desc = " / ".join(f"{n['numeral']}({n['count']}次)" for n in item["numerals"])
            lines.append(f"- 「{item['part_name']}」：{nums_desc}")

    lines.append("")
    lines.append("### 3. D11 候选：附图标记说明与正文对应缺口")
    if not ref["has_sign_list"]:
        lines.append("- ℹ️ 未检测到独立的「附图标记说明」章节，跳过 D11 对照。")
    elif not (ref["d11_undef_in_sign_list"] or ref["d11_unused_from_sign_list"]):
        lines.append("- ✅ 附图标记说明与正文标记完全对应。")
    else:
        if ref["d11_undef_in_sign_list"]:
            lines.append("- **正文出现但「附图标记说明」未定义**：")
            for item in ref["d11_undef_in_sign_list"][:30]:
                nms = "、".join(f"{k}({v}次)" for k, v in item["names"].items())
                lines.append(f"  - **{item['numeral']}**：{nms}（位置：{', '.join(item['locators'][:4])}）")
        if ref["d11_unused_from_sign_list"]:
            lines.append("- **「附图标记说明」已定义但正文未提及**：")
            for item in ref["d11_unused_from_sign_list"][:30]:
                lines.append(f"  - **{item['numeral']}**（{item['defined_name']}，{item['locator']}）")

    lines.append("")
    lines.append("### 4. D14 候选：标记大小写或全半角格式不一致")
    if not ref["d14_format_inconsistencies"]:
        lines.append("- ✅ 未发现格式/大小写不一致。")
    else:
        for item in ref["d14_format_inconsistencies"]:
            lines.append(f"- ⚠️ 标记 **{item['numeral']}**：混用 {' / '.join(item['variants'])}")

    lines.append("")
    lines.append("## 三、附录B底稿：附图标记双向映射表")
    lines.append("")
    lines.append("#### 正向映射：标记 → 部件名称集合")
    lines.append("")
    lines.append("| 标记 | 部件名称集合 | 是否存在冲突（D13） |")
    lines.append("|------|-------------|-------------------|")
    if not ref["forward_map"]:
        lines.append("| — | （未检出附图标记） | — |")
    else:
        for row in ref["forward_map"]:
            names_str = "{" + ", ".join(row["names"]) + "}"
            status = "❌ **待核冲突**" if row["has_d13_conflict"] else "✅ 无冲突"
            lines.append(f"| {row['numeral']} | {names_str} | {status} |")

    lines.append("")
    lines.append("#### 反向映射：部件名称 → 标记集合")
    lines.append("")
    lines.append("| 部件名称 | 标记集合 | 是否存在冲突（D12） |")
    lines.append("|----------|---------|-------------------|")
    if not ref["reverse_map"]:
        lines.append("| — | （未检出附图标记） | — |")
    else:
        for row in ref["reverse_map"]:
            nums_str = "{" + ", ".join(row["numerals"]) + "}"
            status = "❌ **待核冲突**" if row["has_d12_conflict"] else "✅ 无冲突"
            lines.append(f"| {row['part_name']} | {nums_str} | {status} |")

    if ref["has_sign_list"]:
        lines.append("")
        lines.append("#### 附图标记说明中的定义对照")
        lines.append("")
        lines.append("| 标记 | 附图标记说明中的定义 | 正文使用状态 |")
        lines.append("|------|--------------------|------------|")
        unused_set = {x["numeral"] for x in ref["d11_unused_from_sign_list"]}
        for row in ref["forward_map"]:
            if not row["defined_in_sign_list"]:
                continue
            defs_str = " / ".join(dict.fromkeys(row["defined_in_sign_list"]))
            if row["numeral"] in unused_set:
                st = "⚠️ 正文未提及（D11）"
            elif row["has_d13_conflict"]:
                st = "❌ 存在异名冲突（D13）"
            else:
                st = "✅ 正常使用"
            lines.append(f"| {row['numeral']} | {defs_str} | {st} |")

    lines.append("")
    lines.append(
        f"**检查结论**：自动扫描发现 {len(ref['d12_same_name_diff_nums'])} 处 D12 候选、"
        f"{len(ref['d13_same_num_diff_names'])} 处 D13 候选、"
        f"{len(fig['body_only_figures']) + len(fig['list_only_figures'])} 处图号对账异常（供 AI 结合原文语境复核确认）。"
    )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Main Entrypoint
# ---------------------------------------------------------------------------

def audit_files(
    input_paths: Sequence[Path],
    drawings_path: Optional[Path] = None,
) -> Dict[str, Any]:
    all_paras: List[str] = []
    files_meta: List[Dict[str, Any]] = []
    for p in input_paths:
        paras, meta = read_input_file(p)
        all_paras.extend(paras)
        files_meta.append(meta)

    drawings_paras: Optional[List[str]] = None
    drawings_meta: Optional[Dict[str, Any]] = None
    if drawings_path is not None:
        drawings_paras, drawings_meta = read_input_file(drawings_path)
        if drawings_meta.get("ext") == ".pdf" and not drawings_meta.get("pdf_text_layer"):
            drawings_paras = None

    records = parse_paragraphs_into_sections(all_paras)
    section_counts = Counter(r["section"] for r in records)

    fig_res = reconcile_figures(records, drawings_paras=drawings_paras)
    ref_res = audit_reference_numerals(records)

    return {
        "inputs": files_meta,
        "drawings_input": drawings_meta,
        "sections_detected": dict(section_counts),
        "figures": fig_res,
        "references": ref_res,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic figure & reference-numeral audit for Chinese patent specifications."
    )
    parser.add_argument(
        "inputs",
        nargs="+",
        help="Input patent file(s) (.docx, .txt, .md, .json, .pdf).",
    )
    parser.add_argument(
        "--drawings",
        default=None,
        help="Optional drawings file (.pdf/.txt/.docx) to cross-check figure numbers.",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output JSON path (e.g. out/figure_ref_audit.json).",
    )
    parser.add_argument(
        "--md",
        default=None,
        help="Output Markdown summary + Appendix B path (e.g. out/figure_ref_audit.md).",
    )
    args = parser.parse_args(argv)

    input_paths = [Path(p) for p in args.inputs]
    for p in input_paths:
        if not p.exists():
            print(f"ERROR: input file not found: {p}", file=sys.stderr)
            return 2

    drawings_path = Path(args.drawings) if args.drawings else None
    if drawings_path and not drawings_path.exists():
        print(f"ERROR: drawings file not found: {drawings_path}", file=sys.stderr)
        return 2

    report = audit_files(input_paths, drawings_path=drawings_path)
    md_text = render_markdown(report)

    if args.output:
        out_p = Path(args.output)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.md:
        md_p = Path(args.md)
        md_p.parent.mkdir(parents=True, exist_ok=True)
        md_p.write_text(md_text, encoding="utf-8")

    fig = report["figures"]
    ref = report["references"]
    print(
        f"[audit_figures_and_refs] figs(desc={len(fig['fig_desc_figures'])}, body={len(fig['body_figures'])}, "
        f"body_only={len(fig['body_only_figures'])}, list_only={len(fig['list_only_figures'])}, gaps={len(fig['sequence_gaps'])}) | "
        f"refs(total={ref['unique_numerals_total']}, sign_list={ref['sign_list_count']}, "
        f"D13={len(ref['d13_same_num_diff_names'])}, D12={len(ref['d12_same_name_diff_nums'])}, "
        f"D11_undef={len(ref['d11_undef_in_sign_list'])}, D11_unused={len(ref['d11_unused_from_sign_list'])}, "
        f"D14={len(ref['d14_format_inconsistencies'])})"
    )
    if not args.md and not args.output:
        print()
        print(md_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

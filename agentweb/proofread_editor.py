#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Proofreading report Edit Mode backend: state persistence, run-preserving DOCX
patching, deterministic `patent-new-application-template` export, and automatic
personal/case terminology & memory precipitation.
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET


W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_W = f"{{{W_NS}}}"

# Register common OOXML prefixes so ET serializes clean Word XML
for _pfx, _uri in (
    ("w", W_NS),
    ("r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships"),
    ("wp", "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"),
    ("a", "http://schemas.openxmlformats.org/drawingml/2006/main"),
    ("pic", "http://schemas.openxmlformats.org/drawingml/2006/picture"),
    ("mc", "http://schemas.openxmlformats.org/markup-compatibility/2006"),
    ("wps", "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"),
    ("w14", "http://schemas.microsoft.com/office/word/2010/wordml"),
    ("w15", "http://schemas.microsoft.com/office/word/2012/wordml"),
    ("v", "urn:schemas-microsoft-com:vml"),
    ("o", "urn:schemas-microsoft-com:office:office"),
    ("m", "http://schemas.openxmlformats.org/officeDocument/2006/math"),
):
    ET.register_namespace(_pfx, _uri)


# Exact sub/sup maps used by patent-proofreading/scripts/docx_to_text_subsup.py
_FW_SUBSUP = str.maketrans(
    "０１２３４５６７８９＋－＝（）"
    "ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ",
    "0123456789+-=()"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz",
)
_SUB_CHARS = "0123456789+-=()aehijklmnoprstuvx"
_SUB_UNI = "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ"
_SUP_CHARS = "0123456789+-=()abcdefghijklmnoprstuvwxyz"
_SUP_UNI = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ"

_SUB_MAP = dict(zip(_SUB_CHARS, _SUB_UNI))
_SUP_MAP = dict(zip(_SUP_CHARS, _SUP_UNI))
_UNI_TO_PLAIN = {u: (c, "subscript") for c, u in zip(_SUB_CHARS, _SUB_UNI)}
_UNI_TO_PLAIN.update({u: (c, "superscript") for c, u in zip(_SUP_CHARS, _SUP_UNI)})

_FW_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


# ---------------------------------------------------------------------------
# Helpers: Load REVIEW_DATA & Compute Deterministic Paragraph Edits
# ---------------------------------------------------------------------------

def _atomic_write_json(path: pathlib.Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _sanitize_str_list(val: Any, max_items: int = 8) -> List[str]:
    if isinstance(val, str):
        s = val[:200]
        return [s] if s else []
    if isinstance(val, list):
        out = []
        for x in val[:max_items]:
            if isinstance(x, str) and x:
                s = x[:200]
                if s not in out:
                    out.append(s)
        return out
    return []


def _sanitize_global_replaces(raw_list: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_list, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw_list[:200]:
        if not isinstance(item, dict):
            continue
        src_terms = _sanitize_str_list(item.get("src_terms") if "src_terms" in item else item.get("src"))
        trg_terms = _sanitize_str_list(item.get("trg_terms") if "trg_terms" in item else item.get("find"))
        if not trg_terms:
            continue
        mode = str(item.get("mode") or "replace")
        if mode not in ("replace", "prepend", "append", "delete"):
            mode = "replace"
        r_str = "" if mode == "delete" else str(item.get("replace") or "")[:200]
        sc = str(item.get("scope") or "all")
        if sc not in ("all", "claim", "spec"):
            sc = "all"
        if mode in ("prepend", "append") and not r_str:
            continue
        if mode == "replace" and len(trg_terms) == 1 and trg_terms[0] == r_str:
            continue
        out.append({
            "src_terms": src_terms,
            "trg_terms": trg_terms,
            "mode": mode,
            "replace": r_str,
            "scope": sc,
        })
    return out


def _apply_one_rule_to_str(text: str, rule: Dict[str, Any]) -> str:
    mode = rule.get("mode") or "replace"
    rep = rule.get("replace") or ""
    cur = text
    for t in (rule.get("trg_terms") or []):
        if not t or t not in cur:
            continue
        if mode == "delete":
            cur = cur.replace(t, "")
        elif mode == "prepend":
            cur = cur.replace(t, rep + t)
        elif mode == "append":
            cur = cur.replace(t, t + rep)
        else:
            if t != rep:
                cur = cur.replace(t, rep)
    return cur


def _apply_global_replaces_text(
    text: str,
    kind: str,
    rules: Sequence[Dict[str, Any]],
    orig_src: str = "",
) -> str:
    if not text or not rules:
        return text
    cur = text
    for r in rules:
        sc = r.get("scope") or "all"
        if sc != "all" and sc != kind:
            continue
        src_terms = r.get("src_terms") or []
        if src_terms and not any(st in orig_src for st in src_terms):
            continue
        cur = _apply_one_rule_to_str(cur, r)
    return cur


def load_edit_state(work_dir: pathlib.Path) -> Dict[str, Any]:
    sp = work_dir / "state" / "edit_state.json"
    default = {
        "decisions": {},         # issue_key -> "adopted" | "dismissed"
        "custom_texts": {},      # issue_key -> custom replacement string (for issue.trans_text)
        "para_overrides": {},    # loc_key ("spec:24" | "claim:6") -> full edited translation text
        "global_replaces": [],   # [{"find": str, "replace": str, "scope": "all"|"claim"|"spec"}]
        "updated_at": "",
    }
    if not sp.exists():
        return default
    try:
        raw = json.loads(sp.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default
        for k in ("decisions", "custom_texts", "para_overrides"):
            if not isinstance(raw.get(k), dict):
                raw[k] = {}
        return {
            "decisions": {str(k): str(v) for k, v in raw["decisions"].items() if v in ("adopted", "dismissed")},
            "custom_texts": {str(k): str(v) for k, v in raw["custom_texts"].items() if isinstance(v, str)},
            "para_overrides": {str(k): str(v) for k, v in raw["para_overrides"].items() if isinstance(v, str)},
            "global_replaces": _sanitize_global_replaces(raw.get("global_replaces")),
            "updated_at": str(raw.get("updated_at") or ""),
            "last_export": raw.get("last_export"),
        }
    except Exception:
        return default


def save_edit_state(work_dir: pathlib.Path, payload: Dict[str, Any]) -> Dict[str, Any]:
    cur = load_edit_state(work_dir)
    if isinstance(payload.get("decisions"), dict):
        cur["decisions"] = {
            str(k)[:240]: str(v)
            for k, v in payload["decisions"].items()
            if v in ("adopted", "dismissed")
        }
    if isinstance(payload.get("custom_texts"), dict):
        cur["custom_texts"] = {
            str(k)[:240]: str(v)[:20000]
            for k, v in payload["custom_texts"].items()
            if isinstance(v, str)
        }
    if isinstance(payload.get("para_overrides"), dict):
        cur["para_overrides"] = {
            str(k)[:80]: str(v)[:50000]
            for k, v in payload["para_overrides"].items()
            if isinstance(v, str)
        }
    if "global_replaces" in payload:
        cur["global_replaces"] = _sanitize_global_replaces(payload.get("global_replaces"))
    cur["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _atomic_write_json(work_dir / "state" / "edit_state.json", cur)
    return cur


def extract_review_data_from_task(work_dir: pathlib.Path) -> Tuple[Optional[Dict[str, Any]], Optional[pathlib.Path]]:
    """Find the HTML proofreading report in work_dir/out and parse REVIEW_DATA."""
    out_dir = work_dir / "out"
    if not out_dir.exists():
        return None, None
    # Prefer *-revisions.html, then any *.html excluding template audit reports
    html_files = sorted(
        [
            p for p in out_dir.glob("*.html")
            if p.is_file() and not p.name.startswith("_") and "套模板" not in p.name and "切分核对" not in p.name
        ],
        key=lambda p: (not p.name.endswith("-revisions.html"), -p.stat().st_mtime),
    )
    for hp in html_files:
        txt = hp.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"const\s+REVIEW_DATA\s*=\s*(\{.*?\});\s*\n", txt, re.S)
        if not m:
            m = re.search(r"REVIEW_DATA\s*=\s*(\{.*?\});\s*\n\s*(?:const|let|var|//)", txt, re.S)
        if m:
            try:
                data = json.loads(m.group(1))
                if isinstance(data, dict) and isinstance(data.get("sections"), list):
                    return data, hp
            except Exception:
                continue
    return None, None


# ---------------------------------------------------------------------------
# Issue Key & Suggestion Reconstruction (Mirrors report_template.html rvNewText)
# ---------------------------------------------------------------------------

_FIX_PAIR_RE = re.compile(
    r"[「『]([^」』]{1,90})[」』]\s*"
    r"(?:(?:应|需|可|宜|必须|分别|统一|逐处|逐一|全部|均|各自|一一)\s*){0,3}"
    r"(?:直接)?(?:改为|改作|应为|改成|更正为|替换为|统一为|→)\s*"
    r"(?:[「『]([^」』]{1,300})[」』]|([^」』；;。\n]{1,90}))"
)


def issue_key(issue: Dict[str, Any], loc_str: str = "", idx: int = 0) -> str:
    """Stable issue key shared between frontend Edit Mode and backend exporter."""
    iid = issue.get("issue_id") or issue.get("id")
    if iid is not None and str(iid).strip() != "":
        return f"id:{str(iid).strip()}"
    src = str(issue.get("src_text") or issue.get("src") or "")
    trg = str(issue.get("trans_text") or issue.get("trg") or "")
    sug = str(issue.get("suggestion") or "")
    typ = str(issue.get("type") or "")
    return f"{loc_str}|{typ}|s{len(src)}:{src[:16]}|t{len(trg)}:{trg[:24]}:{trg[-16:]}|g{len(sug)}:{sug[:20]}:{sug[-16:]}"


def _is_unify_elsewhere(issue: Dict[str, Any]) -> bool:
    if not issue or issue.get("source") == "original":
        return False
    raw = str(issue.get("suggestion") or "")
    if not raw:
        return False
    cno = issue.get("claim_no")
    pno = issue.get("para_no")
    has_c = cno is not None and str(cno) != ""
    has_p = pno is not None and str(pno) != ""
    try:
        anchor = int(cno) if has_c else (int(pno) if has_p else -1)
    except (TypeError, ValueError):
        return False
    if anchor < 0:
        return False
    pat = (
        re.compile(r"权\s*(\d+)\s*(?:改为|改作|改成|应为|统一为|同步|亦同|同样|一并|也改)")
        if has_c
        else re.compile(r"(?:【\s*(\d{3,4})\s*】|段\s*(\d+))\s*(?:改为|改作|改成|应为|统一为|同步|亦同|同样|一并|也改)")
    )
    found = False
    has_anchor = False
    for m in pat.finditer(raw):
        n = int(m.group(1) or m.group(2))
        found = True
        if n == anchor:
            has_anchor = True
    return found and not has_anchor


def compute_issue_new_frag(issue: Dict[str, Any]) -> str:
    """Mirror report_template.html's rvNewText(issue) -> replacement for issue['trans_text']."""
    trans = str(issue.get("trans_text") or "")
    tier = str(issue.get("bucket_title") or "")
    if not trans or issue.get("source") == "original" or tier == "已被否定":
        return ""
    if _is_unify_elsewhere(issue):
        return ""

    # 1. Method B structured replacements
    reps = issue.get("replacements")
    if isinstance(reps, list) and reps:
        cur = trans
        ok = True
        for r in reps:
            if not isinstance(r, dict):
                ok = False
                break
            o = str(r.get("old") or "")
            n = str(r.get("new") or "")
            if not o:
                ok = False
                break
            if o not in cur and ("\n" in o or "\r" in o):
                o2 = re.sub(r"\r?\n+", "", o)
                n2 = re.sub(r"\r?\n+", "", n)
                if o2 and o2 in cur:
                    o, n = o2, n2
            if (
                o not in cur
                and len(o) >= 4
                and len(n) >= 4
                and o[-1] == n[-1]
                and o[-1] in "，。；,.;"
            ):
                o3, n3 = o[:-1], n[:-1]
                if o3 in cur:
                    o, n = o3, n3
            if cur.find(o) < 0 or cur.find(o) != cur.rfind(o):
                ok = False
                break
            cur = cur.replace(o, n, 1)
        if ok and cur != trans:
            return cur

    # 2. Method B after_text
    af = str(issue.get("after_text") or "").strip()
    if af and af != trans and "……" not in af:
        ptrans = str(issue.get("_ptrans") or "")
        is_sub_frag = bool(ptrans and trans != ptrans and trans in ptrans)
        is_para_mismatch = issue.get("revision_mode") == "replacements" and is_sub_frag
        max_len = max(len(trans) * 1.6, len(trans) + 60)
        tr_lines = len(re.split(r"\r?\n+", trans))
        af_lines = len(re.split(r"\r?\n+", af))
        if not is_para_mismatch and len(af) >= len(trans) * 0.5 and len(af) <= max_len and af_lines <= tr_lines + 1:
            return af

    # 3. Suggestion word pairs: 「A」改为「B」
    raw_sug = str(issue.get("suggestion") or "").strip()
    if raw_sug:
        cur = trans
        hit = False
        for pm in _FIX_PAIR_RE.finditer(raw_sug):
            old_w = pm.group(1)
            rep_w = (pm.group(2) if pm.group(2) is not None else (pm.group(3) or "")).strip()
            if old_w and old_w != rep_w and old_w in cur:
                cur = cur.replace(old_w, rep_w)
                hit = True
        if hit and cur != trans:
            return cur

        # 4. Full quoted sentence rewrite if high overlap with trans
        for qm in re.finditer(r"[「『“]([^」』”]{6,})[」』”]", raw_sug):
            cand = qm.group(1).strip()
            if cand.startswith("…"):
                continue
            cand = cand.strip("… \t")
            if len(cand) < 6 or len(cand) < len(trans) * 0.6:
                continue
            cp = 0
            while cp < len(cand) and cp < len(trans) and cand[cp] == trans[cp]:
                cp += 1
            sm = difflib.SequenceMatcher(None, trans, cand)
            lcs = sum(b.size for b in sm.get_matching_blocks())
            if cp >= 6 or lcs >= max(8, int(len(trans) * 0.5)):
                if cand != trans:
                    return cand

    return ""


def _locate_frag_in_para(para_text: str, frag: str) -> Optional[Tuple[int, int]]:
    if not frag or not para_text:
        return None
    idx = para_text.find(frag)
    if idx >= 0:
        return (idx, idx + len(frag))
    if len(frag) <= 400:
        pat = r"\s*".join(re.escape(ch) for ch in frag)
        m = re.search(pat, para_text)
        if m:
            return (m.start(), m.end())
    stripped = re.sub(r"^\s*[【\[]\s*[0-9０-９]{3,4}\s*[】\]]\s*", "", frag)
    if stripped and stripped != frag:
        return _locate_frag_in_para(para_text, stripped)
    return None


def apply_decisions_to_review_data(
    review_data: Dict[str, Any],
    state: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Compute final edited paragraphs and list of applied issue records.

    Returns:
      (modified_blocks, adopted_issue_records)
      where each item in modified_blocks is:
        {
          "loc_key": "spec:24" | "claim:6" | "sec:<id>:<idx>",
          "kind": "spec" | "claim" | "other",
          "num": 24 | 6 | None,
          "orig_trans": str,
          "final_trans": str,
        }
    """
    decisions: Dict[str, str] = state.get("decisions") or {}
    custom_texts: Dict[str, str] = state.get("custom_texts") or {}
    para_overrides: Dict[str, str] = state.get("para_overrides") or {}
    global_replaces: List[Dict[str, str]] = _sanitize_global_replaces(state.get("global_replaces"))

    modified_blocks: List[Dict[str, Any]] = []
    adopted_records: List[Dict[str, Any]] = []
    global_idx = 0

    for sec in review_data.get("sections") or []:
        sid = str(sec.get("id") or "")
        # 1. Specification / Abstract paragraphs
        if isinstance(sec.get("paragraphs"), list):
            for p_idx, p in enumerate(sec["paragraphs"]):
                pno = p.get("para_no")
                loc_str = (
                    f"【{int(pno):04d}】"
                    if isinstance(pno, int) or (isinstance(pno, str) and pno.isdigit())
                    else str(pno or "")
                )
                loc_key = f"spec:{pno}" if pno is not None and str(pno) != "" else f"sec:{sid}:{p_idx}"
                orig_src = str(p.get("original") or "")
                orig_trans = str(p.get("translation") or "")
                cur_trans = orig_trans

                for iss in p.get("issues") or []:
                    iss_copy = dict(iss)
                    iss_copy["para_no"] = pno
                    iss_copy["_ptrans"] = orig_trans
                    ik = issue_key(iss_copy, loc_str, global_idx)
                    global_idx += 1
                    if decisions.get(ik) != "adopted":
                        continue
                    frag = str(iss.get("trans_text") or "")
                    new_frag = custom_texts.get(ik)
                    if new_frag is None:
                        new_frag = compute_issue_new_frag(iss_copy)
                    if not new_frag:
                        continue
                    if not orig_trans:
                        cur_trans = new_frag
                        adopted_records.append({"issue_key": ik, "loc": loc_str, "issue": iss_copy, "old_frag": frag, "new_frag": new_frag})
                        continue
                    if frag:
                        sp = _locate_frag_in_para(cur_trans, frag)
                        if sp is not None:
                            # Strip leading paragraph mark in new_frag if sp didn't include paragraph mark
                            nf = new_frag
                            if not re.match(r"^\s*[【\[]\s*[0-9０-９]{3,4}\s*[】\]]", cur_trans[sp[0]:sp[1]]):
                                nf = re.sub(r"^\s*[【\[]\s*[0-9０-９]{3,4}\s*[】\]]\s*", "", nf)
                            cur_trans = cur_trans[:sp[0]] + nf + cur_trans[sp[1]:]
                            adopted_records.append({"issue_key": ik, "loc": loc_str, "issue": iss_copy, "old_frag": frag, "new_frag": nf})
                    elif isinstance(iss.get("replacements"), list):
                        ok_any = False
                        for r in iss["replacements"]:
                            o, n = str(r.get("old") or ""), str(r.get("new") or "")
                            if o and o in cur_trans:
                                cur_trans = cur_trans.replace(o, n, 1)
                                ok_any = True
                        if ok_any:
                            adopted_records.append({"issue_key": ik, "loc": loc_str, "issue": iss_copy, "old_frag": "", "new_frag": new_frag})

                # Layer 2: Global Find & Replace rules (supports optional 原文 src_terms filter!)
                if global_replaces:
                    cur_trans = _apply_global_replaces_text(cur_trans, "spec", global_replaces, orig_src=orig_src)

                # Layer 3: Direct manual paragraph override wins as final polish on top
                if loc_key in para_overrides and para_overrides[loc_key] != orig_trans:
                    cur_trans = para_overrides[loc_key]

                if cur_trans != orig_trans:
                    modified_blocks.append(
                        {
                            "loc_key": loc_key,
                            "kind": "spec",
                            "num": pno,
                            "orig_trans": orig_trans,
                            "final_trans": cur_trans,
                        }
                    )

        # 2. Claims
        if isinstance(sec.get("claims"), list):
            for c_idx, c in enumerate(sec["claims"]):
                cno = c.get("claim_no")
                loc_str = f"权{cno}" if cno is not None and str(cno) != "" else ""
                loc_key = f"claim:{cno}" if cno is not None and str(cno) != "" else f"claim_idx:{c_idx}"
                orig_trans = str(c.get("translation") or "")
                cur_trans = orig_trans

                for iss in c.get("issues") or []:
                    iss_copy = dict(iss)
                    iss_copy["claim_no"] = cno
                    iss_copy["_ptrans"] = orig_trans
                    ik = issue_key(iss_copy, loc_str, global_idx)
                    global_idx += 1
                    if decisions.get(ik) != "adopted":
                        continue
                    frag = str(iss.get("trans_text") or "")
                    new_frag = custom_texts.get(ik)
                    if new_frag is None:
                        new_frag = compute_issue_new_frag(iss_copy)
                    if not new_frag:
                        continue
                    if not orig_trans:
                        cur_trans = new_frag
                        adopted_records.append({"issue_key": ik, "loc": loc_str, "issue": iss_copy, "old_frag": frag, "new_frag": new_frag})
                        continue
                    if frag:
                        sp = _locate_frag_in_para(cur_trans, frag)
                        if sp is not None:
                            cur_trans = cur_trans[:sp[0]] + new_frag + cur_trans[sp[1]:]
                            adopted_records.append({"issue_key": ik, "loc": loc_str, "issue": iss_copy, "old_frag": frag, "new_frag": new_frag})

                c_orig_src = str(c.get("text") or "")
                if global_replaces:
                    cur_trans = _apply_global_replaces_text(cur_trans, "claim", global_replaces, orig_src=c_orig_src)

                if loc_key in para_overrides and para_overrides[loc_key] != orig_trans:
                    cur_trans = para_overrides[loc_key]

                if cur_trans != orig_trans:
                    modified_blocks.append(
                        {
                            "loc_key": loc_key,
                            "kind": "claim",
                            "num": cno,
                            "orig_trans": orig_trans,
                            "final_trans": cur_trans,
                        }
                    )

    return modified_blocks, adopted_records


# ---------------------------------------------------------------------------
# Surgical Run-Preserving DOCX Patcher (Preserves sub/sup, tables, images)
# ---------------------------------------------------------------------------

def _run_vert_align(r_elem: ET.Element) -> Optional[str]:
    rpr = r_elem.find(f"{_W}rPr")
    if rpr is None:
        return None
    va = rpr.find(f"{_W}vertAlign")
    if va is None:
        return None
    val = va.get(f"{_W}val") or va.get("val")
    if val in ("subscript", "superscript"):
        return val
    return None


def _build_p_views(p_elem: ET.Element) -> Tuple[str, List[Tuple[Optional[ET.Element], int]], str, List[Tuple[Optional[ET.Element], int]]]:
    """Build two synchronized character maps for a <w:p> element:
      1) plain_text: raw <w:t> text + '\\n' for <w:br/>
      2) subsup_text: docx_to_text_subsup style (Unicode ₂ / ^{x})
    Each char maps to (t_elem_or_None_for_br_or_marker, char_index_in_t).
    """
    plain_chars: List[str] = []
    plain_locs: List[Tuple[Optional[ET.Element], int]] = []
    sub_chars: List[str] = []
    sub_locs: List[Tuple[Optional[ET.Element], int]] = []

    for r in p_elem.iter(f"{_W}r"):
        va = _run_vert_align(r)
        for child in r:
            if child.tag == f"{_W}t" and child.text:
                txt = child.text
                for idx, ch in enumerate(txt):
                    plain_chars.append(ch)
                    plain_locs.append((child, idx))
                    if va == "subscript":
                        hw = ch.translate(_FW_SUBSUP)
                        if hw in _SUB_MAP:
                            sub_chars.append(_SUB_MAP[hw])
                            sub_locs.append((child, idx))
                        else:
                            for m_ch in f"_{{{hw}}}":
                                sub_chars.append(m_ch)
                                sub_locs.append((child, idx))
                    elif va == "superscript":
                        hw = ch.translate(_FW_SUBSUP)
                        if hw in _SUP_MAP:
                            sub_chars.append(_SUP_MAP[hw])
                            sub_locs.append((child, idx))
                        else:
                            for m_ch in f"^{{{hw}}}":
                                sub_chars.append(m_ch)
                                sub_locs.append((child, idx))
                    else:
                        sub_chars.append(ch)
                        sub_locs.append((child, idx))
            elif child.tag in (f"{_W}br", f"{_W}cr"):
                plain_chars.append("\n")
                plain_locs.append((None, -1))
                sub_chars.append("\n")
                sub_locs.append((None, -1))
            elif child.tag == f"{_W}tab":
                plain_chars.append("\t")
                plain_locs.append((None, -1))
                sub_chars.append("\t")
                sub_locs.append((None, -1))

    return "".join(plain_chars), plain_locs, "".join(sub_chars), sub_locs


def _extract_edit_hunks(orig: str, final: str, ctx: int = 8) -> List[Tuple[str, str]]:
    """Decompose (orig -> final) into context-anchored (old_span, new_span) pairs.
    Expanding surrounding unchanged context makes insertions, deletions, and short
    word edits uniquely locatable inside individual Word paragraphs.
    """
    if orig == final:
        return []
    sm = difflib.SequenceMatcher(None, orig, final, autojunk=False)
    raw_ops = [op for op in sm.get_opcodes() if op[0] != "equal"]
    if not raw_ops:
        return []

    # Merge hunks that are within <= 6 chars of each other so adjacent edits apply cleanly
    merged: List[List[int]] = []
    for tag, i1, i2, j1, j2 in raw_ops:
        if merged and (i1 - merged[-1][1]) <= 6:
            merged[-1][1] = i2
            merged[-1][3] = j2
        else:
            merged.append([i1, i2, j1, j2])

    hunks: List[Tuple[str, str]] = []
    for idx, (i1, i2, j1, j2) in enumerate(merged):
        next_i1 = merged[idx + 1][0] if idx + 1 < len(merged) else len(orig)

        # Because hunks apply sequentially left-to-right on the live <w:p>, text to the
        # left of the current hunk has ALREADY been transformed to `final[:j1]`!
        # Take left context from `final[:j1]` and right context from `orig[i2:next_i1]`.
        left_bound_j = max(0, j1 - ctx)
        while left_bound_j < j1 and "\n" in final[left_bound_j:j1]:
            left_bound_j = final.rfind("\n", left_bound_j, j1) + 1
        m_pno = re.match(r"^\s*[【\[]\s*[0-9０-９]{3,5}\s*[】\]]\s*", final[:j1])
        if m_pno and left_bound_j < m_pno.end() <= j1:
            left_bound_j = m_pno.end()

        right_bound = min(next_i1, i2 + ctx)
        nl_pos = orig.find("\n", i2, right_bound)
        if nl_pos >= 0:
            right_bound = nl_pos

        left_ctx = final[left_bound_j:j1]
        right_ctx = orig[i2:right_bound]
        old_span = left_ctx + orig[i1:i2] + right_ctx
        new_span = left_ctx + final[j1:j2] + right_ctx
        if old_span != new_span:
            hunks.append((old_span, new_span))
    return hunks


def _normalize_new_text_for_plain_run(new_span: str) -> str:
    """Convert _{x} / ^{x} or Unicode ₂/³ to clean text when writing into a normal run.
    (Note: Unicode ₂/³ renders natively in Word Times New Roman / SimSun, while _{2}
    is internal proofreading markup that should become ₂ or 2.)
    """
    def _sub_repl(m: re.Match) -> str:
        inner = m.group(1)
        return "".join(_SUB_MAP.get(c, c) for c in inner)

    def _sup_repl(m: re.Match) -> str:
        inner = m.group(1)
        return "".join(_SUP_MAP.get(c, c) for c in inner)

    s = re.sub(r"_\{([^{}]{1,12})\}", _sub_repl, new_span)
    s = re.sub(r"\^\{([^{}]{1,12})\}", _sup_repl, s)
    return s


def _apply_span_to_p(p_elem: ET.Element, old_span: str, new_span: str) -> bool:
    """Try to replace old_span -> new_span inside p_elem while preserving all other runs."""
    if not old_span:
        return False
    plain_txt, plain_locs, sub_txt, sub_locs = _build_p_views(p_elem)

    # Try matching on subsup view first (exact match with REVIEW_DATA), then plain view
    locs = None
    pos = sub_txt.find(old_span)
    if pos >= 0:
        locs = sub_locs[pos: pos + len(old_span)]
    else:
        # Also try stripping Unicode sub/sup to plain digits for plain_txt matching
        old_plain = "".join(_UNI_TO_PLAIN[c][0] if c in _UNI_TO_PLAIN else c for c in old_span)
        old_plain = re.sub(r"[_^]\{([^{}]+)\}", r"\1", old_plain)
        pos2 = plain_txt.find(old_plain)
        if pos2 >= 0:
            locs = plain_locs[pos2: pos2 + len(old_plain)]

    if not locs:
        return False

    # Filter to real <w:t> positions
    t_positions = [(t, idx) for (t, idx) in locs if t is not None]
    if not t_positions:
        return False

    first_t, first_idx = t_positions[0]
    last_t, last_idx = t_positions[-1]

    # Collect distinct <w:t> elements touched in document order
    seen_ids = set()
    touched_ts: List[ET.Element] = []
    for t, _ in t_positions:
        if id(t) not in seen_ids:
            seen_ids.add(id(t))
            touched_ts.append(t)

    clean_new = _normalize_new_text_for_plain_run(new_span)

    if len(touched_ts) == 1:
        orig_t_text = first_t.text or ""
        first_t.text = orig_t_text[:first_idx] + clean_new + orig_t_text[last_idx + 1:]
        first_t.set(XML_SPACE, "preserve")
    else:
        first_orig = first_t.text or ""
        last_orig = last_t.text or ""
        first_t.text = first_orig[:first_idx] + clean_new
        first_t.set(XML_SPACE, "preserve")
        for mid_t in touched_ts[1:-1]:
            mid_t.text = ""
        last_t.text = last_orig[last_idx + 1:]
        if last_t.text:
            last_t.set(XML_SPACE, "preserve")

    return True


_DOCX_PARA_NO_RE = re.compile(r"^\s*(?:【|\[)\s*([0-9０-９]{3,5})\s*(?:】|\])\s*(.*)$", re.S)
_DOCX_CLAIM_TAG_RE = re.compile(r"^\s*(?:【|\[)\s*(?:权利要求|技术方案)\s*([0-9０-９]{1,3})\s*(?:】|\])\s*(.*)$", re.S)
_DOCX_CLAIM_NUM_RE = re.compile(r"^\s*([0-9０-９]{1,3})\s*[、.．]\s*(\S.*)$", re.S)
_CLAIMS_HEAD_RE = re.compile(r"^\s*(?:【|\[)?(?:文件名\s*[】\]])?\s*(?:权利要求书|权利要求|专利要求书)\s*(?:】|\])?\s*$")
_SPEC_OR_ABS_HEAD_RE = re.compile(r"^\s*(?:【|\[)?(?:文件名\s*[】\]])?\s*(?:说明书|说明书摘要|摘要|摘要书)\s*(?:】|\])?\s*$")


def patch_docx_preserving_runs(
    src_docx: pathlib.Path,
    dst_docx: pathlib.Path,
    modified_blocks: Sequence[Dict[str, Any]],
    global_replaces: Optional[Sequence[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Patch modified_blocks (and any global_replaces) into src_docx -> dst_docx without losing runs/images/tables."""
    clean_gr = _sanitize_global_replaces(list(global_replaces or []))
    if not modified_blocks and not clean_gr:
        shutil.copy2(src_docx, dst_docx)
        return {"applied_hunks": 0, "total_hunks": 0, "unmatched": []}

    with zipfile.ZipFile(src_docx, "r") as zin:
        xml_bytes = zin.read("word/document.xml")
        other_entries = [(info, zin.read(info.filename)) for info in zin.infolist() if info.filename != "word/document.xml"]

    root = ET.fromstring(xml_bytes)
    all_ps: List[ET.Element] = list(root.iter(f"{_W}p"))

    # Index paragraphs into buckets: spec:<int>, claim:<int>, and abstract list
    spec_buckets: Dict[int, List[ET.Element]] = {}
    claim_buckets: Dict[int, List[ET.Element]] = {}
    abstract_ps: List[ET.Element] = []
    p_zone_map: Dict[int, str] = {}
    zone = "spec"
    cur_pno: Optional[int] = None
    cur_cno: Optional[int] = None

    for p_el in all_ps:
        plain_txt, _, _, _ = _build_p_views(p_el)
        s = plain_txt.strip()
        if not s:
            continue
        if _CLAIMS_HEAD_RE.match(s):
            zone = "claims"
            cur_pno = None
            cur_cno = None
            continue
        if _SPEC_OR_ABS_HEAD_RE.match(s):
            zone = "spec" if "摘要" not in s else "abstract"
            cur_pno = None
            cur_cno = None
            continue

        p_zone_map[id(p_el)] = "claim" if zone == "claims" else "spec"
        if zone == "abstract":
            abstract_ps.append(p_el)

        m_ctag = _DOCX_CLAIM_TAG_RE.match(s)
        if m_ctag:
            zone = "claims"
            p_zone_map[id(p_el)] = "claim"
            cur_cno = int(m_ctag.group(1).translate(_FW_DIGITS))
            claim_buckets.setdefault(cur_cno, []).append(p_el)
            continue

        if zone == "claims":
            m_cnum = _DOCX_CLAIM_NUM_RE.match(s)
            if m_cnum:
                cur_cno = int(m_cnum.group(1).translate(_FW_DIGITS))
            if cur_cno is not None:
                claim_buckets.setdefault(cur_cno, []).append(p_el)
            continue

        m_pno = _DOCX_PARA_NO_RE.match(s)
        if m_pno:
            cur_pno = int(m_pno.group(1).translate(_FW_DIGITS))
            spec_buckets.setdefault(cur_pno, []).append(p_el)
        elif cur_pno is not None:
            spec_buckets.setdefault(cur_pno, []).append(p_el)

    def _try_multiline_across_ps(ps_pool: Sequence[ET.Element], old_s: str, new_s: str) -> bool:
        """Handle hunks where '\\n' separates consecutive <w:p> elements in Word."""
        if "\n" not in old_s or len(ps_pool) < 2:
            return False
        old_lines = [ln for ln in old_s.split("\n") if ln]
        if len(old_lines) < 2:
            return False
        new_lines = new_s.split("\n")
        # Pad or merge new_lines to match len(old_lines)
        if len(new_lines) < len(old_lines):
            new_lines = new_lines + [""] * (len(old_lines) - len(new_lines))
        elif len(new_lines) > len(old_lines):
            new_lines = new_lines[: len(old_lines) - 1] + ["\n".join(new_lines[len(old_lines) - 1 :])]

        for start_i in range(len(ps_pool) - len(old_lines) + 1):
            window = ps_pool[start_i : start_i + len(old_lines)]
            if all(ol in _build_p_views(wp)[2] for ol, wp in zip(old_lines, window)):
                for ol, nl, wp in zip(old_lines, new_lines, window):
                    if ol != nl:
                        _apply_span_to_p(wp, ol, nl)
                return True
        return False

    applied_hunks = 0
    total_hunks = 0
    unmatched: List[Dict[str, str]] = []
    max_spec_pno = max(spec_buckets.keys()) if spec_buckets else 0

    for blk in modified_blocks:
        orig_t = blk["orig_trans"]
        final_t = blk["final_trans"]
        kind = blk["kind"]
        num = blk.get("num")

        cand_ps: List[ET.Element] = []
        try:
            num_int = int(num) if num is not None and str(num).isdigit() else None
        except (TypeError, ValueError):
            num_int = None

        if kind == "claim" and num_int is not None and num_int in claim_buckets:
            cand_ps = claim_buckets[num_int]
        elif kind == "spec" and num_int is not None:
            if num_int in spec_buckets:
                cand_ps = spec_buckets[num_int]
            elif num_int > max_spec_pno and abstract_ps:
                # Auto-numbered paragraphs past the last 【NNNN】 belong to Abstract!
                cand_ps = abstract_ps

        if not orig_t.strip() and final_t.strip() and cand_ps:
            target_p = cand_ps[-1]
            r_el = ET.SubElement(target_p, f"{_W}r")
            t_el = ET.SubElement(r_el, f"{_W}t")
            t_el.set(XML_SPACE, "preserve")
            t_el.text = _normalize_new_text_for_plain_run(final_t)
            total_hunks += 1
            applied_hunks += 1
            continue

        hunks = _extract_edit_hunks(orig_t, final_t, ctx=8)
        for old_span, new_span in hunks:
            total_hunks += 1
            matched = False
            # 1) Try scoped bucket paragraphs (single <w:p> or across consecutive <w:p>s)
            for p_el in cand_ps:
                if _apply_span_to_p(p_el, old_span, new_span):
                    matched = True
                    break
            if not matched and cand_ps and _try_multiline_across_ps(cand_ps, old_span, new_span):
                matched = True
            # 2) Fallback: search across all paragraphs (using full orig_t similarity to disambiguate duplicates!)
            if not matched and len(old_span.strip()) >= 4:
                hits_p = []
                for p_el in all_ps:
                    _, _, sub_txt, _ = _build_p_views(p_el)
                    if old_span in sub_txt:
                        hits_p.append((p_el, sub_txt))
                if len(hits_p) == 1 and _apply_span_to_p(hits_p[0][0], old_span, new_span):
                    matched = True
                elif len(hits_p) > 1:
                    best_p = max(
                        hits_p,
                        key=lambda item: difflib.SequenceMatcher(None, orig_t, item[1]).ratio(),
                    )[0]
                    if _apply_span_to_p(best_p, old_span, new_span):
                        matched = True
            if not matched and "\n" in old_span and _try_multiline_across_ps(all_ps, old_span, new_span):
                matched = True
            # 3) Fallback with shorter context (ctx=2) inside scoped bucket
            if not matched and cand_ps:
                for s_old, s_new in _extract_edit_hunks(orig_t, final_t, ctx=2):
                    if s_old and any(_apply_span_to_p(p_el, s_old, s_new) for p_el in cand_ps):
                        matched = True
                if matched:
                    applied_hunks += 1
                    break

            if matched:
                applied_hunks += 1
            else:
                unmatched.append({"loc_key": blk["loc_key"], "old": old_span[:60], "new": new_span[:60]})

    # Direct DOCX sweep ONLY for unconditional global_replaces (no src_terms filter):
    # catches [发明名称], abstract, tables, and headings outside REVIEW_DATA, while
    # rules filtered by 原文 (src_terms) strictly apply only to their matched paragraphs!
    if clean_gr:
        for gr in clean_gr:
            if gr.get("src_terms"):
                continue
            mode = gr.get("mode") or "replace"
            rep_val = gr.get("replace") or ""
            sc = gr.get("scope") or "all"
            for f_str in (gr.get("trg_terms") or []):
                if not f_str:
                    continue
                r_str = (
                    "" if mode == "delete"
                    else (rep_val + f_str if mode == "prepend" else (f_str + rep_val if mode == "append" else rep_val))
                )
                if f_str == r_str:
                    continue
                for p_el in all_ps:
                    pz = p_zone_map.get(id(p_el), "spec")
                    if sc != "all" and pz != sc:
                        continue
                    if f_str in r_str:
                        _, _, sub_txt, _ = _build_p_views(p_el)
                        if f_str in sub_txt:
                            sentinel = "\ue000\ue001"
                            guard = 0
                            while guard < 200 and _apply_span_to_p(p_el, f_str, sentinel):
                                guard += 1
                            while guard > 0 and _apply_span_to_p(p_el, sentinel, r_str):
                                guard -= 1
                                applied_hunks += 1
                    else:
                        guard = 0
                        while guard < 200 and _apply_span_to_p(p_el, f_str, r_str):
                            guard += 1
                            applied_hunks += 1

    new_xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    dst_docx.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dst_docx, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info, data in other_entries:
            zout.writestr(info, data)
        zout.writestr("word/document.xml", new_xml)

    return {
        "applied_hunks": applied_hunks,
        "total_hunks": total_hunks,
        "unmatched": unmatched,
    }


def synthesize_docx_from_review_data(
    review_data: Dict[str, Any],
    state: Dict[str, Any],
    dst_docx: pathlib.Path,
    python_bin: pathlib.Path,
) -> None:
    """Fallback for AAT tasks (in/file1.json) where no base file2.docx was uploaded:
    build a clean source .docx from REVIEW_DATA + applied decisions so fill_template.py can format it.
    """
    mod_blocks, _ = apply_decisions_to_review_data(review_data, state)
    override_map = {b["loc_key"]: b["final_trans"] for b in mod_blocks}

    lines_payload: List[str] = []
    spec_lines: List[str] = []
    claim_lines: List[str] = []
    abs_lines: List[str] = []

    for sec in review_data.get("sections") or []:
        sid = str(sec.get("id") or "")
        stitle = str(sec.get("title") or "")
        if isinstance(sec.get("claims"), list) and sec["claims"]:
            for idx, c in enumerate(sec["claims"]):
                cno = c.get("claim_no")
                lk = f"claim:{cno}" if cno is not None and str(cno) != "" else f"claim_idx:{idx}"
                txt = override_map.get(lk, str(c.get("translation") or "")).strip()
                if not txt:
                    continue
                if cno is not None and str(cno) != "" and not re.match(r"^\s*(?:\[权利要求|\d+\s*[、.．])", txt):
                    claim_lines.append(f"[权利要求{cno}]")
                for sub_ln in txt.splitlines():
                    if sub_ln.strip():
                        claim_lines.append(sub_ln.strip())
        if isinstance(sec.get("paragraphs"), list) and sec["paragraphs"]:
            is_abs = "摘要" in stitle or "abstract" in sid.lower()
            target_arr = abs_lines if is_abs else spec_lines
            for idx, p in enumerate(sec["paragraphs"]):
                pno = p.get("para_no")
                lk = f"spec:{pno}" if pno is not None and str(pno) != "" else f"sec:{sid}:{idx}"
                txt = override_map.get(lk, str(p.get("translation") or "")).strip()
                if not txt:
                    continue
                for sub_ln in txt.splitlines():
                    if sub_ln.strip():
                        target_arr.append(sub_ln.strip())

    if spec_lines:
        lines_payload.append("[文件名]说明书")
        lines_payload.extend(spec_lines)
    if claim_lines:
        lines_payload.append("[文件名]权利要求书")
        lines_payload.extend(claim_lines)
    if abs_lines:
        lines_payload.append("[文件名]摘要")
        lines_payload.extend(abs_lines)

    # Create clean .docx via minimal OOXML zip (zero external process needed!)
    dst_docx.parent.mkdir(parents=True, exist_ok=True)
    p_xmls = []
    for ln in lines_payload:
        clean_ln = _normalize_new_text_for_plain_run(ln)
        esc_ln = (
            clean_ln.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        p_xmls.append(f'<w:p><w:r><w:t xml:space="preserve">{esc_ln}</w:t></w:r></w:p>')

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W_NS}"><w:body>'
        + "".join(p_xmls)
        + "<w:sectPr/></w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(dst_docx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", rels_xml.encode("utf-8"))
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))


# ---------------------------------------------------------------------------
# Run `patent-new-application-template` & Memory Precipitation
# ---------------------------------------------------------------------------

def _safe_filename_stem(raw: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (raw or "").strip())
    s = re.sub(r"\s+", "_", s).strip("._ ")
    return s[:80] or "定稿"


def find_base_translation_docx(work_dir: pathlib.Path, task_row: Dict[str, Any]) -> Optional[pathlib.Path]:
    in_dir = work_dir / "in"
    if not in_dir.exists():
        return None
    # Check task params attachments for slot file2 first
    try:
        params = json.loads(task_row.get("params") or "{}")
        for att in params.get("attachments") or []:
            if att.get("slot") == "file2":
                fn = att.get("file") or ""
                cand = in_dir / fn
                if cand.suffix.lower() == ".docx" and cand.is_file():
                    return cand
    except Exception:
        pass
    if (in_dir / "file2.docx").is_file():
        return in_dir / "file2.docx"
    # Single-file monolingual Chinese proofreading where file1.docx is the Chinese spec
    if (in_dir / "file1.docx").is_file() and not (in_dir / "file2.pdf").exists():
        try:
            params = json.loads(task_row.get("params") or "{}")
            atts = params.get("attachments") or []
            if len(atts) == 1:
                return in_dir / "file1.docx"
        except Exception:
            pass
    return None


def extract_memory_items_from_adopted(
    adopted_records: Sequence[Dict[str, Any]],
    modified_blocks: Sequence[Dict[str, Any]],
    has_case: bool,
    feedback_mod: Any,
    global_replaces: Optional[Sequence[Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """Extract high-confidence personal/case terminology pairs and preferences
    from adopted proofreading issues + manual edits (0 LLM cost).
    """
    items: List[Dict[str, Any]] = []
    seen_terms = set()
    seen_rules = set()

    for rec in adopted_records:
        iss = rec["issue"]
        typ = str(iss.get("type") or "")
        # Extract clean replacements (either structured replacements or single-word pair)
        pairs: List[Tuple[str, str]] = []
        if isinstance(iss.get("replacements"), list):
            for r in iss["replacements"]:
                if isinstance(r, dict) and r.get("old") and r.get("new"):
                    pairs.append((str(r["old"]).strip(), str(r["new"]).strip()))
        if not pairs:
            for pm in _FIX_PAIR_RE.finditer(str(iss.get("suggestion") or "")):
                ow = pm.group(1).strip()
                nw = (pm.group(2) if pm.group(2) is not None else (pm.group(3) or "")).strip()
                if ow and nw:
                    pairs.append((ow, nw))

        # Source term candidates from src_hl or "原文「X」"
        src_cands: List[str] = []
        for sh in iss.get("src_hl") or []:
            sh_s = str(sh).strip()
            if 1 <= len(sh_s) <= 24 and not re.search(r"[。！？\n]", sh_s):
                src_cands.append(sh_s)
        for qm in re.finditer(r"原文[「『]([^」』\n]{1,24})[」』]", str(iss.get("text") or "")):
            src_cands.append(qm.group(1).strip())

        is_term_type = any(k in typ for k in ("术语", "译法", "错译", "词义", "不一致", "漂移"))

        if len(src_cands) == 1 and len(pairs) == 1:
            src_t = src_cands[0]
            old_t, new_t = pairs[0]
            if (
                1 <= len(new_t) <= 18
                and old_t != new_t
                and not re.search(r"[，。；：！？,.;:!?\n]", new_t)
                and (is_term_type or len(src_t) <= 12)
            ):
                for sc in (("user", "case") if has_case else ("user",)):
                    key = (sc, src_t, new_t)
                    if key not in seen_terms:
                        seen_terms.add(key)
                        items.append({"kind": "term", "scope": sc, "source": src_t, "target": new_t})

        # Also record concise confirmed case/user preference for clean short phrase replacements
        for old_t, new_t in pairs[:2]:
            if (
                2 <= len(old_t) <= 14
                and 2 <= len(new_t) <= 14
                and old_t != new_t
                and not re.search(r"[，。；：！？,.;:!?\n]", old_t + new_t)
                and is_term_type
            ):
                rule_txt = f"术语统一：「{old_t}」改为「{new_t}」" + (f"（原文「{src_cands[0]}」）" if len(src_cands) == 1 else "")
                sc = "case" if has_case else "user"
                if (sc, rule_txt) not in seen_rules:
                    seen_rules.add((sc, rule_txt))
                    items.append({"kind": "rule", "scope": sc, "text": rule_txt})

    # Explicit user global Find & Replace rules -> confirmed terminology / wording preference
    for gr in _sanitize_global_replaces(list(global_replaces or [])):
        if (gr.get("mode") or "replace") != "replace":
            continue
        af = str(gr.get("replace") or "").strip()
        src_ts = gr.get("src_terms") or []
        trg_ts = gr.get("trg_terms") or []
        if len(src_ts) == 1 and 1 <= len(src_ts[0]) <= 18 and 1 <= len(af) <= 18 and not re.search(r"[，。；：！？\n]", src_ts[0] + af):
            for sc in (("user", "case") if has_case else ("user",)):
                key = (sc, src_ts[0], af)
                if key not in seen_terms:
                    seen_terms.add(key)
                    items.append({"kind": "term", "scope": sc, "source": src_ts[0], "target": af})
        for bf in trg_ts[:3]:
            bf = bf.strip()
            if 2 <= len(bf) <= 18 and 1 <= len(af) <= 24 and bf != af and not re.search(r"[，。；：！？\n]", bf + af):
                src_note = f"（原文「{src_ts[0]}」）" if len(src_ts) == 1 else ""
                rule_txt = f"定稿偏好：「{bf}」统一改为「{af}」{src_note}"
                sc = "case" if has_case else "user"
                if (sc, rule_txt) not in seen_rules:
                    seen_rules.add((sc, rule_txt))
                    items.append({"kind": "rule", "scope": sc, "text": rule_txt})

    # Capture repeated manual inline word replacements via feedback.diff + term_candidates
    if feedback_mod is not None and modified_blocks:
        try:
            orig_paras = [b["orig_trans"] for b in modified_blocks]
            final_paras = [b["final_trans"] for b in modified_blocks]
            changes = feedback_mod.diff(orig_paras, final_paras)
            for tc in feedback_mod.term_candidates(changes, top=10):
                if tc.get("count", 0) >= 2:
                    bf, af = str(tc.get("before") or "").strip(), str(tc.get("after") or "").strip()
                    if 2 <= len(bf) <= 12 and 2 <= len(af) <= 12 and not re.search(r"[，。；：！？\n]", bf + af):
                        rule_txt = f"定稿偏好：「{bf}」统一改为「{af}」"
                        sc = "case" if has_case else "user"
                        if (sc, rule_txt) not in seen_rules:
                            seen_rules.add((sc, rule_txt))
                            items.append({"kind": "rule", "scope": sc, "text": rule_txt})
        except Exception:
            pass

    return items[:40]


def export_edited_template_docx(
    *,
    tid: str,
    task_row: Dict[str, Any],
    work_dir: pathlib.Path,
    state_payload: Optional[Dict[str, Any]],
    template_skill_dir: pathlib.Path,
    python_bin: pathlib.Path,
    db_mod: Any,
    fb_env: Any = None,
    feedback_mod: Any = None,
    no_bg: bool = False,
) -> Dict[str, Any]:
    """End-to-end export:
      1) Save latest edit state
      2) Compute modified paragraphs from REVIEW_DATA + edit state
      3) Patch base translation .docx preserving runs/subscripts/tables/images (or synthesize for AAT)
      4) Run `patent-new-application-template` (split_apps + fill_template) in isolated temp dir
      5) Copy ONLY template-formatted .docx into work_dir/out & register in tasks.result.files
      6) Auto-precipitate adopted terms/preferences into user & case memory (idempotent)
    """
    if state_payload is not None:
        state = save_edit_state(work_dir, state_payload)
    else:
        state = load_edit_state(work_dir)

    review_data, report_path = extract_review_data_from_task(work_dir)
    if not review_data:
        raise ValueError("未找到校对报告数据，无法生成定稿文档")

    modified_blocks, adopted_records = apply_decisions_to_review_data(review_data, state)

    fill_script = template_skill_dir / "fill_template.py"
    split_script = template_skill_dir / "split_apps.py"
    tpl_docx = template_skill_dir / "【模版】新申请.docx"
    for req_p, lbl in ((fill_script, "套模板脚本"), (tpl_docx, "新申请模板")):
        if not req_p.is_file():
            raise ValueError(f"{lbl}未安装，请联系管理员")

    tpl_stage = work_dir / "state" / "_tpl_export"
    if tpl_stage.exists():
        shutil.rmtree(tpl_stage)
    tpl_stage.mkdir(parents=True, exist_ok=True)

    base_docx = find_base_translation_docx(work_dir, task_row)
    edited_src = tpl_stage / "edited_source.docx"
    if base_docx is not None:
        patch_stats = patch_docx_preserving_runs(
            base_docx,
            edited_src,
            modified_blocks,
            global_replaces=state.get("global_replaces"),
        )
    else:
        synthesize_docx_from_review_data(review_data, state, edited_src, python_bin)
        patch_stats = {"applied_hunks": len(modified_blocks), "total_hunks": len(modified_blocks), "unmatched": [], "synthesized": True}

    # Check multi-application split via split_apps.py if available
    source_items: List[pathlib.Path] = [edited_src]
    if split_script.is_file():
        split_dir = tpl_stage / "_split"
        split_dir.mkdir(exist_ok=True)
        sp_proc = subprocess.run(
            [str(python_bin), "-B", str(split_script), str(edited_src), str(split_dir)],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(tpl_stage),
        )
        split_outputs = sorted(split_dir.glob("*.docx"))
        if sp_proc.returncode == 0 and len(split_outputs) > 1:
            source_items = split_outputs

    _row_params = {}
    try:
        _row_params = json.loads(task_row.get("params") or "{}") if isinstance(task_row.get("params"), str) else (task_row.get("params") or {})
    except Exception:
        pass
    case_no = str(task_row.get("case_no") or _row_params.get("case_no") or review_data.get("case_no") or "").strip()
    skill_id_eff = str(task_row.get("skill_id") or _row_params.get("skill_id") or "patent-proofreading")
    stem_base = _safe_filename_stem(case_no or (report_path.stem.replace("-revisions", "") if report_path else tid[:8]))

    generated_files: List[Dict[str, Any]] = []
    out_dir = work_dir / "out"
    out_dir.mkdir(exist_ok=True)

    # Remove old auto-exported template docx files from previous export clicks so deliverables stay clean
    prev_exported_names = set()
    mem_state_path = work_dir / "state" / "edit_export_meta.json"
    if mem_state_path.exists():
        try:
            prev_meta = json.loads(mem_state_path.read_text(encoding="utf-8"))
            for fn in prev_meta.get("exported_files") or []:
                prev_exported_names.add(str(fn))
        except Exception:
            pass

    new_exported_names: List[str] = []
    for idx, item_src in enumerate(source_items, 1):
        staged_out = tpl_stage / f"out_{idx}.docx"
        cmd = [str(python_bin), "-B", str(fill_script), str(item_src), str(tpl_docx), str(staged_out)]
        if no_bg:
            cmd.append("--no-bg")
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=90,
            cwd=str(tpl_stage),
        )
        stdout_txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode != 0 or not staged_out.is_file():
            shutil.rmtree(tpl_stage, ignore_errors=True)
            raise ValueError("套用新申请模板失败：当前文稿可能不是标准新申请说明书/权利要求书结构")

        # Guard against completely empty parse (e.g., OA translation with 0 spec blocks and 0 claims)
        m_claims = re.search(r"权利要求:\s*(\d+)\s*块", stdout_txt)
        m_secs = [int(x) for x in re.findall(r"(?:技术领域|背景技术|发明内容|附图说明|具体实施方式):\s*(\d+)\s*块", stdout_txt)]
        if (m_claims and int(m_claims.group(1)) == 0) and sum(m_secs) == 0:
            shutil.rmtree(tpl_stage, ignore_errors=True)
            raise ValueError("当前文稿未识别到说明书或权利要求书章节（如审查意见/信函），无法套用新申请模板")

        if len(source_items) == 1:
            final_name = f"{stem_base}_新申请定稿.docx"
        else:
            item_title = _safe_filename_stem(re.sub(r"^\d+_", "", item_src.stem))
            final_name = f"{stem_base}_{idx:02d}_{item_title}_新申请定稿.docx"

        dest_p = out_dir / final_name
        shutil.move(str(staged_out), str(dest_p))
        os.chmod(dest_p, 0o644)
        new_exported_names.append(final_name)
        generated_files.append({"name": final_name, "size": dest_p.stat().st_size})

    # Clean up stale previous export files if filename changed
    for old_fn in prev_exported_names - set(new_exported_names):
        old_p = out_dir / old_fn
        if old_p.is_file() and not old_p.is_symlink():
            try:
                old_p.unlink()
            except OSError:
                pass

    shutil.rmtree(tpl_stage, ignore_errors=True)

    # Register ONLY the template docx alongside existing task deliverables in tasks.result.files
    try:
        res_obj = json.loads(task_row.get("result") or "{}")
    except Exception:
        res_obj = {}
    if not isinstance(res_obj, dict):
        res_obj = {}
    existing_files = [
        f for f in (res_obj.get("files") or [])
        if isinstance(f, dict)
        and f.get("name") not in prev_exported_names
        and f.get("name") not in set(new_exported_names)
    ]
    res_obj["files"] = existing_files + generated_files
    if db_mod is not None:
        db_mod.task_update(tid, result=json.dumps(res_obj, ensure_ascii=False))

    # Step 6: Automatic Personal & Case Terminology / Memory Precipitation (#3)
    written_mem: List[Dict[str, Any]] = []
    username = str(task_row.get("username") or "").strip()
    skill_id = skill_id_eff
    fid = ("ed" + hashlib.sha1(f"{tid}:{username}".encode("utf-8")).hexdigest())[:16]

    if fb_env is not None and feedback_mod is not None and username:
        roots = fb_env.roots(username, case_no)
        # Undo previous auto-precipitated items from this task so re-export is cleanly idempotent
        if mem_state_path.exists():
            try:
                prev_meta = json.loads(mem_state_path.read_text(encoding="utf-8"))
                prev_written = prev_meta.get("written_memory") or []
                if prev_written:
                    feedback_mod.undo_memory(prev_written, roots, prev_meta.get("fid") or fid)
            except Exception:
                pass

        mem_items = extract_memory_items_from_adopted(
            adopted_records,
            modified_blocks,
            has_case=bool(roots.get("case")),
            feedback_mod=feedback_mod,
            global_replaces=state.get("global_replaces"),
        )
        if mem_items:
            written_mem = feedback_mod.apply_memory(mem_items, roots, fid, tid, skill_id)
            fb_env.changed(username, case_no)

    export_summary = {
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "exported_files": new_exported_names,
        "files": generated_files,
        "adopted_count": len(adopted_records),
        "modified_paragraphs": len(modified_blocks),
        "patch_stats": patch_stats,
        "fid": fid,
        "written_memory": written_mem,
        "memory_count": len(written_mem),
    }
    _atomic_write_json(mem_state_path, export_summary)

    # Record last_export summary in edit_state.json as well
    state["last_export"] = {
        "exported_at": export_summary["exported_at"],
        "files": generated_files,
        "adopted_count": len(adopted_records),
        "memory_count": len(written_mem),
    }
    _atomic_write_json(work_dir / "state" / "edit_state.json", state)

    return {
        "ok": True,
        "files": generated_files,
        "all_task_files": res_obj["files"],
        "adopted_count": len(adopted_records),
        "modified_paragraphs": len(modified_blocks),
        "memory_count": len(written_mem),
        "memory_labels": [w.get("label") for w in written_mem if w.get("label")][:10],
        "unmatched_count": len(patch_stats.get("unmatched") or []),
    }

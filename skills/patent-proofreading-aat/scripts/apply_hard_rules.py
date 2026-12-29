#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply_hard_rules.py —— 100% 客观硬错直通闭环器（零 token、幂等）

将预扫描脚本（_deterministic_checks_*.csv 与 _jp_chars_*.csv）查出的
高确定性客观硬错白名单直接闭环到 _final_issues_reviewed.json 的主表：
  1. fullwidth_alnum   — 译文正文残留全角英文字母/数字（Ａ-Ｚａ-ｚ０-９）
  2. jp_math_symbol    — 日文双横线不等号残留（≧/≦ → ≥/≤）
  3. jp_char_residual  — 明确日文专用汉字残留（渉/値/実/検 等，已排除（日文：...）注释）
  4. jp_kana_residual  — 正文日文平假名残留（已排除「・」「ー」与（日文：...）注释）
  5. pair_symbol       — 译文括号未闭合/全半角类型不匹配（仅 severity!=C，即排除原文同段亦不闭合的公式提取残缺）
  6. dup_punct         — 译文标点重复/叠用（、、/，，/。。等）

去重与救回策略：
  - 同 (scope, location) 已有主表活跃条目覆盖同一硬错 → 仅打 hard_rule_direct 锁，不重复注入；
  - 同 (scope, location) 仅有被复核误拒（archive）的对应条目 → 自动升回主表并打锁；
  - 同 (scope, location) 无人覆盖 → 直接生成带精确 replacements / after_text 的硬规则主表条目。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))


_ZH_ONLY_RULES = frozenset({
    "fullwidth_alnum",
    "jp_math_symbol",
    "jp_char_residual",
    "jp_kana_residual",
    "halfwidth_cjk_punct",
})


def _is_zh_target(text: str) -> bool:
    sample = (text or "")[:20000]
    if not sample.strip():
        return True
    kana = len(re.findall(r"[\u3040-\u30ff]", sample))
    han = len(re.findall(r"[\u4e00-\u9fff]", sample))
    ascii_a = len(re.findall(r"[A-Za-z]", sample))
    cjk = kana + han
    if kana >= 8 and cjk >= 20 and (kana / cjk) >= 0.20:
        return False
    tot = cjk + ascii_a
    if ascii_a >= 80 and (ascii_a / tot) >= 0.80 and han < 10:
        return False
    return True


AUTO_CLOSE_TYPES = (
    "fullwidth_alnum",
    "jp_math_symbol",
    "jp_char_residual",
    "jp_kana_residual",
    "pair_symbol",
    "dup_punct",
    "halfwidth_cjk_punct",
)

TYPE_META = {
    "fullwidth_alnum": {
        "code": "FW",
        "type": "全半角规范",
        "match_re": re.compile(r"全角|半角|全半角"),
    },
    "jp_math_symbol": {
        "code": "JM",
        "type": "日文符号残留",
        "match_re": re.compile(r"≧|≦|双横线|不等号"),
    },
    "jp_char_residual": {
        "code": "JC",
        "type": "日文汉字残留",
        "match_re": re.compile(r"日文汉字|日文字形|新字体|日文残留"),
    },
    "jp_kana_residual": {
        "code": "JK",
        "type": "日文假名残留",
        "match_re": re.compile(r"假名|日文残留|未译|[\u3041-\u3096]"),
    },
    "pair_symbol": {
        "code": "PS",
        "type": "括号未闭合",
        "match_re": re.compile(r"括号|未闭合|配对|括弧"),
    },
    "dup_punct": {
        "code": "DP",
        "type": "重复标点",
        "match_re": re.compile(r"重复标点|标点重复|叠用|多余标点|、、|，，|。。|；；"),
    },
    "halfwidth_cjk_punct": {
        "code": "HP",
        "type": "标点规范",
        "match_re": re.compile(r"半角标点|半角分号|半角逗号|全半角|;.*；|,.*，"),
    },
}

_FW_ALNUM_RUN = re.compile(r"[Ａ-Ｚａ-ｚ０-９]+")
_JP_MATH_MAP = {"≧": "≥", "≦": "≤"}
_JP_GLOSS_RE = re.compile(r"[（(]\s*(?:日文|日语|原文)\s*[:：][^）)]{0,80}[）)]")
_HIRA_RE = re.compile(r"[\u3041-\u3096]+")
_DUP_PUNCT_RE = re.compile(r"([，。、；：！？])\1+")
_HW_CJK_PUNCT_RE = re.compile(r"(?<=[\u4e00-\u9fff])([;,?!])|([;,?!])(?=[\u4e00-\u9fff])")
_HW_TO_FW_PUNCT = {";": "；", ",": "，", "?": "？", "!": "！"}
_MISMATCH_PAREN_RE = re.compile(r"\(([^（）()]{1,80})）|（([^（）()]{1,80})\)")
_LEADING_MARK_RE = re.compile(r"^\s*(?:[【\[［]\s*-?\s*[0-9０-９]{1,4}\s*[】\]］]\s*)+")
_LEADING_CLAIM_RE = re.compile(r"^\s*(?:【(?:請求項|权利要求|请求项)\s*[0-9０-９]+】|[0-9０-９]+\s*[、．.）)])\s*")


def _strip_body(text: str, scope: str) -> str:
    s = _LEADING_MARK_RE.sub("", str(text or ""))
    if scope == "claims":
        s = _LEADING_CLAIM_RE.sub("", s)
    return s.strip()


def _ignored_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _JP_GLOSS_RE.finditer(text)]


def _in_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= pos < b for a, b in spans)


def _clause_around(text: str, pos: int, radius: int = 32) -> str:
    if not text:
        return ""
    lo = max(0, pos - radius)
    hi = min(len(text), pos + radius)
    # 尽量向句界对齐，避免半截词
    for i in range(pos, lo, -1):
        if text[i - 1] in "。；！？\n":
            lo = i
            break
    for j in range(pos, hi):
        if text[j] in "。；！？\n":
            hi = j + 1
            break
    return text[lo:hi].strip()


def _load_unit_maps(ws: Path) -> tuple[dict[str, dict[int, str]], dict[str, dict[int, str]]]:
    """加载译文/原文的 {scope: {loc_int: body}}。"""
    import claim_mark
    import para_mark

    trans_maps: dict[str, dict[int, str]] = {"spec": {}, "claims": {}}
    src_maps: dict[str, dict[int, str]] = {"spec": {}, "claims": {}}

    def _read(name: str) -> str:
        p = ws / name
        if p.is_file():
            try:
                return p.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                return ""
        return ""

    t_spec = _read("译文_spec.txt") or _read("译文_full.txt")
    if t_spec:
        trans_maps["spec"] = {
            int(n): _strip_body(b, "spec")
            for n, b in para_mark.parse(t_spec, autonumber=True).bodies
        }
    t_claims = _read("译文_claims.txt")
    if t_claims:
        trans_maps["claims"] = {
            int(n): _strip_body(b, "claims")
            for n, b in claim_mark.split_claims(t_claims).items()
        }

    s_spec = _read("原文_spec.txt") or _read("原文_full.txt")
    if s_spec:
        src_maps["spec"] = {
            int(n): _strip_body(b, "spec")
            for n, b in para_mark.parse(s_spec, autonumber=True).bodies
        }
    s_claims = _read("原文_claims.txt")
    if s_claims:
        src_maps["claims"] = {
            int(n): _strip_body(b, "claims")
            for n, b in claim_mark.split_claims(s_claims).items()
        }
    return trans_maps, src_maps


def _load_hard_candidates(ws: Path) -> dict[tuple[str, int, str], list[dict]]:
    """从 _deterministic_checks*.csv 与 _jp_chars*.csv 收集可直通的客观硬错。"""
    grouped: dict[tuple[str, int, str], list[dict]] = {}
    csv_files = sorted(ws.glob("_deterministic_checks*.csv")) + sorted(ws.glob("_jp_chars*.csv"))
    for cf in csv_files:
        if "_claim." in cf.name and cf.with_name(cf.name.replace("_claim.", "_claims.")).exists():
            continue
        scope = "claims" if re.search(r"_claims?(?:[._~]|$)", cf.name) else "spec"
        try:
            with cf.open(encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    ctype = str(row.get("check_type") or "").strip()
                    if ctype not in AUTO_CLOSE_TYPES:
                        continue
                    sev = str(row.get("severity") or "B").strip().upper()
                    if sev == "C":
                        continue
                    loc_raw = str(row.get("location") or "").strip()
                    m = re.search(r"\d+", loc_raw)
                    if not m:
                        continue
                    loc = int(m.group(0))
                    grouped.setdefault((scope, loc, ctype), []).append(row)
        except Exception:
            continue
    return grouped


def _issue_loc(x: dict) -> tuple[str, int | None]:
    sc = "claims" if str(x.get("scope") or "").startswith("claim") else "spec"
    v = x.get("claim_no") if sc == "claims" else x.get("paragraph")
    if v in (None, "", "None"):
        v = x.get("para_no") if sc == "spec" else None
    if v in (None, "", "None"):
        v = x.get("location")
    m = re.search(r"\d+", str(v or ""))
    return sc, (int(m.group(0)) if m else None)


def _is_active(x: dict) -> bool:
    if str(x.get("display") or "main") == "archive":
        return False
    if str(x.get("verdict") or "") == "驳回" or str(x.get("b_verdict") or "") == "驳回":
        return False
    if "撤销" in str(x.get("review_verdict") or "") or "不成立" in str(x.get("tier") or ""):
        return False
    return True


def _matches_existing(issue: dict, ctype: str, rows: list[dict]) -> bool:
    blob = " ".join(
        str(issue.get(k) or "")
        for k in ("type", "type_agent", "description", "suggestion")
    )
    if TYPE_META[ctype]["match_re"].search(blob):
        return True
    if ctype == "jp_char_residual":
        for r in rows:
            m = re.search(r"「(.)」", str(r.get("detail") or ""))
            if m and m.group(1) in blob:
                return True
    return False


def _build_revision_fields(ctype: str, body: str, rows: list[dict]) -> tuple[str, str, str, list[dict], str, str]:
    """返回 (trans_text, description, suggestion, replacements, after_text, revision_mode)。"""
    details = [str(r.get("detail") or "").strip() for r in rows if r.get("detail")]
    snips = [str(r.get("trans_snippet") or "").strip() for r in rows if r.get("trans_snippet")]
    fallback_snip = snips[0] if snips else body[:80]

    replacements: list[dict] = []
    after_text = ""
    revision_mode = ""
    trans_text = fallback_snip
    description = "；".join(dict.fromkeys(details))[:240]
    suggestion = ""

    if ctype == "fullwidth_alnum" and body:
        matches = list(_FW_ALNUM_RUN.finditer(body))
        if matches:
            trans_text = _clause_around(body, matches[0].start())
            after_text = _FW_ALNUM_RUN.sub(lambda m: unicodedata.normalize("NFKC", m.group(0)), body)
            uniq = list(dict.fromkeys(m.group(0) for m in matches))
            pairs_preview = "、".join(f"「{u}」→「{unicodedata.normalize('NFKC', u)}」" for u in uniq[:5])
            suggestion = f"将全角字母/数字统一改为半角（如 {pairs_preview}）"
            for u in uniq:
                replacements.append({"old": u, "new": unicodedata.normalize("NFKC", u)})
    elif ctype == "jp_math_symbol" and body:
        m0 = re.search(r"[≧≦]", body)
        if m0:
            trans_text = _clause_around(body, m0.start())
            after_text = body.replace("≧", "≥").replace("≦", "≤")
            for k, v in _JP_MATH_MAP.items():
                if k in body:
                    replacements.append({"old": k, "new": v})
            suggestion = "将日文双横线不等号改为中文专利规范单横线（" + "、".join(f"「{r['old']}」→「{r['new']}」" for r in replacements) + "）"
    elif ctype == "jp_char_residual" and body:
        import detect_jp_chars as _djp
        spans = _ignored_spans(body)
        hits = []
        new_chars = list(body)
        first_idx = None
        for idx, ch in enumerate(body):
            if ch in _djp.JP2CN and not _in_spans(idx, spans):
                zh = _djp.JP2CN[ch]
                if first_idx is None:
                    first_idx = idx
                hits.append((ch, zh))
                if zh is not None:
                    new_chars[idx] = zh
        if hits:
            trans_text = _clause_around(body, first_idx or 0)
            cand_after = "".join(new_chars)
            uniq_pairs = list(dict.fromkeys(hits))
            if cand_after != body:
                after_text = cand_after
                for ch, zh in uniq_pairs:
                    if zh is not None:
                        replacements.append({"old": ch, "new": zh})
            suggestion = "修改日文专用汉字残留：" + "、".join(
                (f"将「{ch}」改为「{zh}」" if zh else f"删改日文独有字「{ch}」") for ch, zh in uniq_pairs[:6]
            )
    elif ctype == "jp_kana_residual" and body:
        spans = _ignored_spans(body)
        runs = [m for m in _HIRA_RE.finditer(body) if not _in_spans(m.start(), spans)]
        if runs:
            trans_text = _clause_around(body, runs[0].start())
            uniq = list(dict.fromkeys(m.group(0) for m in runs))
            suggestion = f"将残留的日文平假名「{'」「'.join(uniq[:5])}」翻译为规范中文或删除"
    elif ctype == "pair_symbol" and body:
        mm = list(_MISMATCH_PAREN_RE.finditer(body))
        if mm:
            trans_text = _clause_around(body, mm[0].start())
            after_text = _MISMATCH_PAREN_RE.sub(
                lambda m: f"（{m.group(1) if m.group(1) is not None else m.group(2)}）",
                body,
            )
            for m in mm[:6]:
                inner = m.group(1) if m.group(1) is not None else m.group(2)
                replacements.append({"old": m.group(0), "new": f"（{inner}）"})
            suggestion = "将混用的半角/全角括号统一为成对全角括号「（…）」"
        else:
            pos_m = re.search(r"位置\s*(\d+)", description)
            pos = int(pos_m.group(1)) if pos_m else 0
            trans_text = _clause_around(body, min(pos, max(0, len(body) - 1))) if body else fallback_snip
            suggestion = "核对原文补齐或修正未闭合/多余的括号"
    elif ctype == "dup_punct" and body:
        m0 = _DUP_PUNCT_RE.search(body)
        if m0:
            trans_text = _clause_around(body, m0.start())
            after_text = _DUP_PUNCT_RE.sub(r"\1", body)
            for m in list(_DUP_PUNCT_RE.finditer(body))[:6]:
                replacements.append({"old": m.group(0), "new": m.group(1)})
            suggestion = "删除重复叠用的标点（" + "、".join(f"「{r['old']}」→「{r['new']}」" for r in replacements[:4]) + "）"
        else:
            suggestion = "修正相邻冲突或叠用的标点符号"
    elif ctype == "halfwidth_cjk_punct" and body:
        m_all = list(_HW_CJK_PUNCT_RE.finditer(body))
        if m_all:
            trans_text = _clause_around(body, m_all[0].start())
            after_text = _HW_CJK_PUNCT_RE.sub(lambda m: _HW_TO_FW_PUNCT[m.group(1) or m.group(2)], body)
            seen_ctx = set()
            for m in m_all[:8]:
                ch = m.group(1) or m.group(2)
                fw = _HW_TO_FW_PUNCT[ch]
                lo = max(0, m.start() - 2)
                hi = min(len(body), m.end() + 2)
                old_seg = body[lo:hi]
                rel = m.start() - lo
                new_seg = old_seg[:rel] + fw + old_seg[rel + 1:]
                if old_seg not in seen_ctx and body.count(old_seg) == 1:
                    replacements.append({"old": old_seg, "new": new_seg})
                    seen_ctx.add(old_seg)
            uniq_p = list(dict.fromkeys((m.group(1) or m.group(2)) for m in m_all))
            suggestion = "将中文紧邻的半角标点改为全角（" + "、".join(f"「{p}」→「{_HW_TO_FW_PUNCT[p]}」" for p in uniq_p) + "）"

    if not suggestion:
        suggestion = description

    # 用 fill_revisions.resolve_revision 校验，确保与 build_review_data Method B 完全一致
    if body and (replacements or after_text):
        try:
            import fill_revisions as _fr
            rv = _fr.resolve_revision(body, replacements=replacements, after_text=after_text, suggestion=suggestion)
            if rv:
                replacements = rv.get("replacements") or []
                after_text = rv.get("after_text") or ""
                revision_mode = rv.get("revision_mode") or "replace"
            else:
                replacements, after_text, revision_mode = [], "", ""
        except Exception:
            pass

    return trans_text, description, suggestion, replacements, after_text, revision_mode


def apply_to_issues(ws: Path, issues: list[dict]) -> dict:
    """将 ws 中预扫描 CSV 的高确定性硬错直接闭环进 issues（幂等，原地修改）。"""
    if os.environ.get("PP_HARD_RULE_DIRECT", "1") == "0":
        return {"hard_rule_enabled": False, "hard_rule_injected": 0, "hard_rule_promoted": 0, "hard_rule_locked": 0}

    ws = Path(ws)
    cands = _load_hard_candidates(ws)
    if not cands:
        return {"hard_rule_enabled": True, "hard_rule_injected": 0, "hard_rule_promoted": 0, "hard_rule_locked": 0}

    trans_maps, src_maps = _load_unit_maps(ws)
    injected = promoted = locked = skipped_stale = 0

    _full_trans_sample = "\n".join(
        "\n".join(list(pm.values())[:40]) for pm in trans_maps.values() if pm
    )
    _zh_trg = _is_zh_target(_full_trans_sample)
    for (scope, loc, ctype), rows in sorted(cands.items()):
        if not _zh_trg and ctype in _ZH_ONLY_RULES:
            continue
        key = f"{scope}:{loc}:{ctype}"
        meta = TYPE_META[ctype]

        # 1) 幂等检查：已有同 key 的硬规则直通条目 → 确保激活锁定
        existing_keyed = [x for x in issues if isinstance(x, dict) and x.get("hard_rule_key") == key]
        if existing_keyed:
            for x in existing_keyed:
                x["hard_rule_direct"] = True
                x["display"] = "main"
                x["verdict"] = "成立"
                x["b_verdict"] = "成立"
                x["review_verdict"] = "维持"
            locked += 1
            continue

        # 2) 先查同 (scope, loc) 是否已有现有条目覆盖同一硬错
        same_loc = [
            x for x in issues
            if isinstance(x, dict)
            and not x.get("dup_of")
            and not (x.get("hard_rule_key") and x.get("hard_rule_key") != key)
            and str(x.get("source") or "translation") != "original"
            and _issue_loc(x) == (scope, loc)
            and _matches_existing(x, ctype, rows)
        ]
        active_hits = [x for x in same_loc if _is_active(x)]
        if not active_hits:
            # 无段号稿件可能存在 ±1~2 段偏移：若同 scope 邻近段已有活跃主表条目命中同一硬错且引文高度重合，不重复注入
            snips_norm = [
                re.sub(r"\s+", "", str(r.get("trans_snippet") or ""))
                for r in rows if len(re.sub(r"\s+", "", str(r.get("trans_snippet") or ""))) >= 8
            ]
            if snips_norm:
                for x in issues:
                    if (not isinstance(x, dict) or x.get("dup_of") or not _is_active(x)
                            or str(x.get("source") or "translation") == "original"
                            or (x.get("hard_rule_key") and x.get("hard_rule_key") != key)):
                        continue
                    x_sc, x_loc = _issue_loc(x)
                    if x_sc != scope or (x_loc is not None and abs(x_loc - loc) > 2):
                        continue
                    if not _matches_existing(x, ctype, rows):
                        continue
                    x_blob = re.sub(r"\s+", "", f"{x.get('trans_text') or ''} {x.get('description') or ''} {x.get('suggestion') or ''}")
                    if any(sn[:12] in x_blob or sn[-12:] in x_blob for sn in snips_norm):
                        active_hits.append(x)
        if active_hits:
            for x in active_hits:
                x["hard_rule_direct"] = True
                x["hard_rule_key"] = key
            locked += 1
            continue

        archived_hits = [x for x in same_loc if not _is_active(x)]
        if archived_hits:
            for x in archived_hits:
                if x.get("b_reason"):
                    x.setdefault("b_reason_orig", x["b_reason"])
                x["display"] = "main"
                x["verdict"] = "成立"
                x["b_verdict"] = "成立"
                x["review_verdict"] = "维持"
                x["tier"] = "硬规则直通"
                x["hard_rule_direct"] = True
                x["hard_rule_key"] = key
                x["b_reason"] = "硬规则直通确认（100% 客观硬错，自动纠正复核误拒）"
                dbs = x.get("discovered_by")
                if isinstance(dbs, str):
                    dbs = [dbs] if dbs else []
                elif not isinstance(dbs, list):
                    dbs = []
                if "DET" not in dbs:
                    dbs = list(dbs) + ["DET"]
                x["discovered_by"] = dbs
            promoted += len(archived_hits)
            continue

        # 3) 无人覆盖 → 自验证正文后直接注入主表
        body = (trans_maps.get(scope) or {}).get(loc, "")
        src_body = (src_maps.get(scope) or {}).get(loc, "")
        # 若能拿到正文，二次确认硬错仍在正文中，防止陈旧 CSV 注入
        if body:
            if ctype == "fullwidth_alnum" and not _FW_ALNUM_RUN.search(body):
                skipped_stale += 1
                continue
            if ctype == "jp_math_symbol" and not re.search(r"[≧≦]", body):
                skipped_stale += 1
                continue
            if ctype == "jp_kana_residual":
                sp = _ignored_spans(body)
                if not any(not _in_spans(m.start(), sp) for m in _HIRA_RE.finditer(body)):
                    skipped_stale += 1
                    continue
            if ctype == "halfwidth_cjk_punct" and not _HW_CJK_PUNCT_RE.search(body):
                skipped_stale += 1
                continue

        trans_text, description, suggestion, replacements, after_text, revision_mode = _build_revision_fields(
            ctype, body, rows
        )
        sc_tag = "CL" if scope == "claims" else "SP"
        item = {
            "id": f"HR-{sc_tag}-{loc}-{meta['code']}",
            "scope": scope,
            "location": str(loc),
            "type": meta["type"],
            "level": "A",
            "source": "translation",
            "discovered_by": ["DET"],
            "display": "main",
            "verdict": "成立",
            "b_verdict": "成立",
            "review_verdict": "维持",
            "tier": "硬规则直通",
            "hard_rule_direct": True,
            "hard_rule_key": key,
            "check_type": ctype,
            "src_text": src_body[:120] if src_body else "",
            "trans_text": trans_text,
            "description": description,
            "suggestion": suggestion,
            "b_reason": "硬规则确定性检出（100% 客观硬错，直通主表）",
        }
        if scope == "claims":
            item["claim_no"] = loc
        else:
            item["paragraph"] = loc
        if replacements:
            item["replacements"] = replacements
        if after_text:
            item["after_text"] = after_text
        if revision_mode:
            item["revision_mode"] = revision_mode
        issues.append(item)
        injected += 1

    return {
        "hard_rule_enabled": True,
        "hard_rule_injected": injected,
        "hard_rule_promoted": promoted,
        "hard_rule_locked": locked,
        "hard_rule_skipped_stale": skipped_stale,
    }


def apply_to_file(reviewed_path: Path, ws: Path | None = None) -> dict:
    p = Path(reviewed_path)
    doc = json.loads(p.read_text(encoding="utf-8"))
    issues = doc.get("issues") if isinstance(doc, dict) else doc
    if not isinstance(issues, list):
        return {"ok": False, "error": "issues 格式无效"}
    res = apply_to_issues(ws or p.parent, issues)
    if res.get("hard_rule_injected") or res.get("hard_rule_promoted") or res.get("hard_rule_locked"):
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, **res}


def main() -> int:
    ap = argparse.ArgumentParser(description="100% 客观硬错直通闭环器（零 token）")
    ap.add_argument("--issues", required=True, help="_final_issues_reviewed.json 路径")
    ap.add_argument("-w", "--workspace", default=None, help="工作目录（默认取 issues 所在目录）")
    args = ap.parse_args()
    res = apply_to_file(Path(args.issues), Path(args.workspace) if args.workspace else None)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

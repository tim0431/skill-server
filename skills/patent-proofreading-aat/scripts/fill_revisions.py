#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fill_revisions.py —— 结构化「改后」修订（Method B：replacements 优先 + after_text 兜底 + 确定性校验）。

为什么存在：
- 旧版由前端 JS 用正则从自然语言 suggestion 硬猜「改后」，实测 43f7845c917f4c46：
  26 条可改问题里 15 条落入「需人工改写」，已拼出的 11 条还有 3 条算错（重复拼接/截断丢句）。
- 纯让大模型直接输出整句在长段/权项中易顺手漏词（如漏掉 CP）。
- Method B（实测 24/26，0 错误）：优先输出结构化词对 replacements: [{old, new}]，
  仅整句句式重组才输出 after_text，并经本模块确定性校验后才写入最终报告数据。
"""
import json
import re
import urllib.request

SYS_PROMPT = (
    "你是专利译文修订助手。对每条问题，根据 trg（完整现译）和 sug（修改建议），生成结构化修订：\n"
    "1. 优先用 replacements: [{\"old\":\"trg中的精确原片段\",\"new\":\"替换后片段\"}]（术语、附图标记、标点、虚词、短语替换；不要改无关文字，确保 old 在 trg 中唯一存在）。\n"
    "2. 只有当涉及整句句式重组/语序大改、不便拆成局部词对时，才用 after_text（完整改后句，禁含省略号、禁偷改无关字、保留所有无关数字与字母代号）。\n"
    "3. 若建议要求保持现状、现译已符合目标，或必须由客户先确认才能决定，两项都填 null。\n"
    "严格输出 JSON 数组：[{\"idx\":1, \"replacements\":[{\"old\":\"...\",\"new\":\"...\"}], \"after_text\":null}]。"
)

_ALLOW_NUM_DIFF_KEYS = ("标记", "编号", "漏译", "补", "数字", "数值", "附图", "单位")
_LEAD_UNIT_MARK_RE = re.compile(r"^\s*(?:[【\[［]\s*[0-9０-９]{1,4}\s*[】\]］]\s*)+")


def _nums(s: str) -> list:
    return sorted(re.findall(r"\d+(?:\.\d+)?", s or ""))


def apply_replacements(trg: str, reps) -> tuple:
    """按顺序把 replacements 原位替换到 trg。任一 old 不存在或不唯一则整体拒绝。"""
    if not trg or not isinstance(reps, list) or not reps:
        return None, ["no_reps"]
    cur = trg
    cleaned = []
    errs = []
    for r in reps:
        if not isinstance(r, dict):
            errs.append("bad_item")
            continue
        o = str(r.get("old") if r.get("old") is not None else "")
        n = str(r.get("new") if r.get("new") is not None else "")
        if not o:
            errs.append("empty_old")
            continue
        # c9e5：old 不带段号前缀时，剥离 new 开头误带回的 【N】/【00XX】 单元号，防渲染叠出【1】 【1】
        if not _LEAD_UNIT_MARK_RE.match(o) and _LEAD_UNIT_MARK_RE.match(n):
            n = _LEAD_UNIT_MARK_RE.sub("", n)
        # v4.8.4 (d307fcc2 SP063/SP097)：禁止用极短片段（如 2 字「番号」）替换成整段长句，防句中硬塞乱句
        if len(o) <= 3 and len(n) >= max(20, len(o) * 8) and trg.strip() != o.strip():
            errs.append(f"tiny_old_huge_new:{o[:8]}")
            continue
        cnt = cur.count(o)
        if cnt == 0:
            errs.append(f"miss:{o[:16]}")
        elif cnt > 1:
            errs.append(f"ambig:{o[:16]}x{cnt}")
        else:
            cur = cur.replace(o, n, 1)
            cleaned.append({"old": o, "new": n})
    if errs or not cleaned or cur == trg:
        return None, errs or ["unchanged"]
    # v4.8.4：校验替换后未新引入连续重复子串（任意 6~40 字叠句）
    for _dm in re.finditer(r"(.{6,40})\1", cur):
        if _dm.group(0) not in trg:
            return None, [f"dup_intro:{_dm.group(1)[:16]}"]
    return cur, cleaned


def validate_after_text(trg: str, after: str, suggestion: str = "") -> list:
    """校验整句改写 after_text，返回风险标记列表（空列表表示通过）。"""
    flags = []
    if not trg or not isinstance(after, str) or not after.strip():
        return ["empty"]
    a = after.strip()
    if "……" in a or ("..." in a and "..." not in trg):
        flags.append("ellipsis")
    if len(a) < len(trg) * 0.5:
        flags.append("too_short")
    if a == trg.strip():
        flags.append("unchanged")
    if _nums(trg) != _nums(a) and not any(k in (suggestion or "") for k in _ALLOW_NUM_DIFF_KEYS):
        flags.append("num_diff")
    for L in (8, 6):
        found = False
        for k in range(len(a) - L * 2 + 1):
            seg = a[k:k + L]
            if a[k + L:k + L * 2] == seg and (seg + seg) not in trg:
                flags.append(f"dup:{seg}")
                found = True
                break
        if found:
            break
    return flags


def resolve_revision(trg: str, replacements=None, after_text=None, suggestion: str = "") -> dict:
    """返回经过校验的结构化修订字段：
    {'replacements': [...], 'after_text': '...', 'revision_mode': 'replacements'|'after_text'} 或 {}。
    """
    if not trg:
        return {}
    applied, res = apply_replacements(trg, replacements)
    if applied is not None:
        return {
            "replacements": res,
            "after_text": applied,
            "revision_mode": "replacements",
        }
    if isinstance(after_text, str) and after_text.strip():
        a = after_text.strip()
        if not _LEAD_UNIT_MARK_RE.match(trg) and _LEAD_UNIT_MARK_RE.match(a):
            a = _LEAD_UNIT_MARK_RE.sub("", a).strip()
        if not validate_after_text(trg, a, suggestion):
            return {
                "replacements": [],
                "after_text": a,
                "revision_mode": "after_text",
            }
    return {}


def _extract_json_array(raw: str) -> list:
    s = (raw or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.S).strip()
    m = re.search(r"\[.*\]", s, flags=re.S)
    data = json.loads(m.group(0) if m else s)
    return data if isinstance(data, list) else []


def fill_batch(items: list, chat_fn) -> dict:
    """items: [{'idx':int, 'trg':str, 'sug':str, 'desc':str, 'type':str, 'para':any}]
    chat_fn(sys_prompt, user_prompt) -> (content_str, usage_dict)
    返回 {idx: resolve_revision(...) dict}。
    """
    if not items:
        return {}
    payload = json.dumps([
        {
            "idx": x["idx"],
            "para": x.get("para"),
            "type": x.get("type") or "",
            "trg": x.get("trg") or "",
            "sug": x.get("sug") or "",
            "issue": (x.get("desc") or "")[:140],
        }
        for x in items
    ], ensure_ascii=False)
    raw, _usage = chat_fn(SYS_PROMPT, payload)
    arr = _extract_json_array(raw)
    by_idx = {x["idx"]: x for x in items}
    out = {}
    for r in arr:
        if not isinstance(r, dict):
            continue
        idx = r.get("idx")
        x = by_idx.get(idx)
        if not x:
            continue
        rev = resolve_revision(
            x.get("trg") or "",
            replacements=r.get("replacements"),
            after_text=r.get("after_text"),
            suggestion=x.get("sug") or "",
        )
        if rev:
            out[idx] = rev
    return out


def fill_issues(issues: list, trans_maps: dict, chat_fn, batch_size: int = 25, log=None) -> dict:
    """为成立且非原文缺陷的 issue 原地补齐 replacements/after_text/revision_mode。
    trans_maps: {'spec': {int: str}, 'claims': {int: str}}。
    """
    targets = []
    for k, it in enumerate(issues):
        if it.get("source") == "original" or it.get("b_verdict") == "驳回" or it.get("verdict") == "驳回":
            continue
        sc = it.get("scope") or "spec"
        loc = it.get("paragraph") if sc == "spec" else it.get("claim_no")
        if loc is None:
            loc = it.get("location")
        try:
            loc_i = int(loc)
        except (TypeError, ValueError):
            loc_i = None
        full_trg = (trans_maps.get(sc) or {}).get(loc_i) or it.get("trans_text") or ""
        full_trg = re.sub(r"^\s*[【\[]\s*[0-9０-９]{1,4}\s*[】\]]\s*", "", str(full_trg)).strip()
        sug_txt = (it.get("suggestion") or "").strip()
        if not sug_txt and it.get("scorer_v2_action") == "rescued":
            sug_txt = (it.get("description") or "").strip()
        if not full_trg or not sug_txt:
            continue
        targets.append({
            "idx": len(targets) + 1,
            "_pos": k,
            "para": loc,
            "type": it.get("type") or "",
            "trg": full_trg,
            "sug": sug_txt,
            "desc": it.get("description") or "",
        })
    stats = {"candidates": len(targets), "filled": 0, "replacements": 0, "after_text": 0, "batches": 0, "errors": 0}
    for s in range(0, len(targets), max(1, batch_size)):
        chunk = targets[s:s + max(1, batch_size)]
        stats["batches"] += 1
        try:
            res = fill_batch(chunk, chat_fn)
        except Exception as exc:
            stats["errors"] += 1
            if log:
                log(f"fill_revisions batch {stats['batches']} err: {type(exc).__name__}: {exc}")
            continue
        for x in chunk:
            rev = res.get(x["idx"])
            if not rev:
                continue
            tgt = issues[x["_pos"]]
            tgt["replacements"] = rev["replacements"]
            tgt["after_text"] = rev["after_text"]
            tgt["revision_mode"] = rev["revision_mode"]
            stats["filled"] += 1
            stats[rev["revision_mode"]] += 1
    if log:
        log(f"fill_revisions: {stats}")
    return stats

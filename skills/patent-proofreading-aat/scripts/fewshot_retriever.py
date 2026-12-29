#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fewshot_retriever.py —— B 复核动态贴例检索器（Dynamic Few-Shot Retrieval，零额外依赖）

从常驻人工判例库加载明确标注样本（must_fix / no_fix），按待复核条目/批次的
类型大类、细类、范围、发现路径与字符 2-gram Jaccard 轻量检索 Top-3 正例 + Top-3 反例，
拼装到 B 复核的 user 消息开头（不改 system 提示词，保住 DeepSeek Prefix Cache 命中率）。
严格按案号排除同案样本（Leave-One-Case-Out），防止评测同案泄漏。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_POOL_PATHS = (
    Path("/opt/skill-server/experiments/fewshot-v1/my_150_labels.json"),
    HERE.parent / "references" / "b_fewshot_pool.json",
)

_POOL_CACHE: dict[str, tuple[int, list[dict]]] = {}

_TYPE_GROUP_RULES = (
    ("术语", re.compile(r"术语")),
    ("平行句/句型", re.compile(r"平行句|句型")),
    ("错译/语义", re.compile(r"错译|误译|语义")),
    ("漏译/多译", re.compile(r"漏译|多译|缺译")),
    ("病句/语法", re.compile(r"病句|语法|句子")),
    ("标点/格式", re.compile(r"标点|格式|括号|全半角")),
    ("语体/表达", re.compile(r"语体|表达")),
    ("标记/指代", re.compile(r"指代|附图标记|标记")),
)

_CASE_NUM_RE = re.compile(r"(?<!\d)(\d{5,8})(?!\d)")


def type_group_of(t: str) -> str:
    s = str(t or "").strip()
    for grp, pat in _TYPE_GROUP_RULES:
        if pat.search(s):
            return grp
    return "其他"


def normalize_case_id(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    m = _CASE_NUM_RE.search(s)
    return m.group(1) if m else s


def bigrams(s: str) -> set[str]:
    cleaned = re.sub(r"\s+", "", str(s or ""))
    if len(cleaned) < 2:
        return set(cleaned)
    return {cleaned[i:i + 2] for i in range(len(cleaned) - 1)}


def resolve_pool_path(pool_path: str | Path | None = None) -> Path | None:
    if pool_path:
        p = Path(pool_path)
        return p if p.is_file() else None
    env_p = os.environ.get("PP_B_FEWSHOT_POOL", "").strip()
    if env_p:
        p = Path(env_p)
        if p.is_file():
            return p
    for cand in DEFAULT_POOL_PATHS:
        if cand.is_file():
            return cand
    return None


def pool_hash(pool_path: str | Path | None = None) -> str:
    p = resolve_pool_path(pool_path)
    if not p:
        return "none"
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    except OSError:
        return "err"


def _prep_entry(x: dict) -> dict:
    tp = str(x.get("type") or "").strip()
    tg = str(x.get("type_group") or "").strip() or type_group_of(tp)
    by_raw = (x.get("_meta") or {}).get("discovered_by") or x.get("discovered_by") or []
    if isinstance(by_raw, str):
        by_set = {by_raw} if by_raw else set()
    else:
        by_set = {str(v) for v in by_raw if v}
    text_sig = f"{tp} {x.get('suggestion') or ''} {str(x.get('description') or '')[:80]}"
    return {
        "uid": str(x.get("uid") or x.get("id") or ""),
        "case": str(x.get("case") or ""),
        "case_norm": normalize_case_id(x.get("case") or ""),
        "scope": "claims" if str(x.get("scope") or "").startswith("claim") else "spec",
        "type": tp,
        "type_group": tg,
        "by_set": by_set,
        "bigrams": bigrams(text_sig),
        "human_label": str(x.get("human_label") or ""),
        "src_text": str(x.get("src_text") or ""),
        "trans_text": str(x.get("trans_text") or ""),
        "suggestion": str(x.get("suggestion") or ""),
        "description": str(x.get("description") or ""),
    }


def load_pool(pool_path: str | Path | None = None) -> list[dict]:
    p = resolve_pool_path(pool_path)
    if not p:
        return []
    key = str(p.resolve())
    try:
        mtime = p.stat().st_mtime_ns
    except OSError:
        return []
    cached = _POOL_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else (raw.get("items") or raw.get("labels") or [])
        pool = [
            _prep_entry(x)
            for x in items
            if isinstance(x, dict) and x.get("human_label") in ("must_fix", "no_fix")
        ]
    except Exception:
        pool = []
    _POOL_CACHE[key] = (mtime, pool)
    return pool


def _prep_target(item: dict, default_scope: str = "spec") -> dict:
    raw = item.get("raw") if isinstance(item.get("raw"), dict) else item
    tp = str(raw.get("type") or "").strip()
    sc = str(raw.get("scope") or item.get("scope") or default_scope)
    sc = "claims" if sc.startswith("claim") else "spec"
    dbs = raw.get("discovered_by") or ([item["by"]] if item.get("by") else [])
    if isinstance(dbs, str):
        by_set = {dbs} if dbs else set()
    else:
        by_set = {str(v) for v in dbs if v}
    text_sig = f"{tp} {raw.get('suggestion') or ''} {str(raw.get('description') or '')[:80]}"
    return {
        "scope": sc,
        "type": tp,
        "type_group": type_group_of(tp),
        "by_set": by_set,
        "bigrams": bigrams(text_sig),
    }


def sim_score(target: dict, cand: dict) -> float:
    score = 0.0
    if target["type_group"] == cand["type_group"]:
        score += 2.0
    if target["type"] and target["type"] == cand["type"]:
        score += 1.5
    if target["scope"] == cand["scope"]:
        score += 0.3
    if target["by_set"] and cand["by_set"] and (target["by_set"] & cand["by_set"]):
        score += 1.0
    ga, gb = target["bigrams"], cand["bigrams"]
    if ga and gb:
        score += 4.0 * (len(ga & gb) / len(ga | gb))
    return score


def retrieve_for_batch(
    batch_items: list[dict],
    pool: list[dict],
    *,
    scope: str = "spec",
    exclude_case: str = "",
    k_pos: int = 3,
    k_neg: int = 3,
) -> tuple[list[dict], list[dict]]:
    if not batch_items or not pool:
        return [], []
    ex_raw = str(exclude_case or "").strip()
    ex_norm = normalize_case_id(ex_raw)
    eligible = [
        c for c in pool
        if not (
            (ex_raw and c["case"] == ex_raw)
            or (ex_norm and c["case_norm"] and c["case_norm"] == ex_norm)
        )
    ]
    if not eligible:
        return [], []
    targets = [_prep_target(it, default_scope=scope) for it in batch_items]

    def _batch_key(c: dict) -> tuple[float, float, str]:
        scores = [sim_score(t, c) for t in targets]
        return (max(scores), sum(scores) / len(scores), c["uid"])

    pos_cands = [c for c in eligible if c["human_label"] == "must_fix"]
    neg_cands = [c for c in eligible if c["human_label"] == "no_fix"]
    pos_cands.sort(key=lambda c: (-_batch_key(c)[0], -_batch_key(c)[1], c["uid"]))
    neg_cands.sort(key=lambda c: (-_batch_key(c)[0], -_batch_key(c)[1], c["uid"]))

    def _dedup_take(cands: list[dict], k: int) -> list[dict]:
        out, seen = [], set()
        for c in cands:
            u = c["uid"] or f"{c['case']}:{c['trans_text'][:20]}"
            if u in seen:
                continue
            seen.add(u)
            out.append(c)
            if len(out) >= k:
                break
        return out

    return _dedup_take(pos_cands, k_pos), _dedup_take(neg_cands, k_neg)


def fmt_example(x: dict, verdict_zh: str) -> str:
    return (
        f"- 类型：{x.get('type', '')}｜"
        f"原文：{(x.get('src_text') or '')[:70]}｜"
        f"初译：{(x.get('trans_text') or '')[:70]}｜"
        f"建议：{(x.get('suggestion') or '')[:80]} → 终审：{verdict_zh}"
    )


def format_fewshot_block(pos: list[dict], neg: list[dict]) -> str:
    if not pos and not neg:
        return ""
    parts = ["【本所资深二校真实判例参考（不同案件的历史定案，用于对齐判定尺度，请结合当前原文独立判断）】"]
    if pos:
        parts.append("以下情形二校判「成立（必改）」：")
        for x in pos:
            parts.append(fmt_example(x, "成立"))
    if neg:
        parts.append("以下情形二校判「驳回（不改）」：")
        for x in neg:
            parts.append(fmt_example(x, "驳回"))
    return "\n".join(parts)

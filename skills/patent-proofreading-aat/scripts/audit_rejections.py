#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit_rejections.py —— 驳回记录审计与归一（v4.2.3）

## 为什么要有这个脚本

2026-11-22 对 13 个真实案卷做全量回测（71 条记录 / 65 条有效驳回）时暴露两件事：

1. **格式混乱**：同样一件事，有的写 `rejected`、有的 `rejected_log`、有的 `dismissed`；
   有的是 dict（带 `reason`/`detail`），有的是纯字符串。
2. **驳回不可审计**：约三成记录只有一句结论（「无明确依据（预扫描误报）」），
   没有位置、没有引文、没有依据类型 —— 想核也核不了。

而 B 的驳回**是终审**：被驳条目不会进独立复核、也不在 C 的抽样池里（C 只抽
「没有任何 agent 报过」的段落）。所以一条驳回写不清楚，就等于一条问题**无声消失**。

## 判定规则（三要素齐备才算「完成」）

| 要素 | 接受形式 |
|---|---|
| 位置 | `paragraph`/`claim_no`/`location`/`locations`，或理由文本中的「权N」「権N」「【00NN】」 |
| 依据 | `src_quote`/`trans_quote`/`quote` 字段，或理由中 ≥6 字的「…」/『…』引文，或含假名的原文片段 |
| 类型 | `kind`/`type`/`category`，或按关键词推断（引文不实/越界/重复/无依据/合理差异/评级裁定/其他） |

缺任一项 → `complete: false`，`missing: [...]`，且**不得删除对应条目**：
`--rewrite` 时回流为 `issues[*].status="待确认"`（`reject_incomplete=true`）。

## 用法

    python3 scripts/audit_rejections.py --merged workspace/{案号}/merged_issues.json
    python3 scripts/audit_rejections.py --merged ... --rewrite      # 归一写入 merged_issues.json
    python3 scripts/audit_rejections.py --merged ... --strict       # 有未完成驳回则 exit 3
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

LEGACY_KEYS = ("rejected", "rejections", "rejected_log", "rejected_by_bc",
               "dismissed", "rejected_findings", "rejected_issues")

# 依据类型关键词（顺序有意义：先具体后笼统）
KIND_PATTERNS = (
    ("引文不实", ("虚构", "相似度", "定位不到", "找不到", "拼接", "逐字引用")),
    ("M越界", ("越界", "无原文可证", "monolingual", "单语通读报")),
    ("重复", ("重复", "已被发现", "已由", "合并为")),
    ("无依据", ("无明确依据", "无依据", "预扫描误报", "统计噪音", "统计噪声")),
    ("合理差异", ("合理差异", "原文自身", "原文固有", "体例", "既有文本", "中文基准", "忠实")),
    ("评级裁定", ("评级", "降级", "定级", "改为 C", "改判", "建议方向")),
)

KANJI_QUOTE = re.compile(r"[「『]([^」』]{3,80})[」』]")
LEAD_LABEL = re.compile(r"^【([^】]{2,24})】")
NUM_SET = re.compile(r"【\d{3,4}】[^。；]{0,40}\d")
KANA = re.compile(r"[\u3041-\u309f\u30a0-\u30ff]")


def _text_of(rec) -> str:
    if isinstance(rec, str):
        return rec.strip()
    if not isinstance(rec, dict):
        return ""
    # "text" 是本脚本归一后的字段：重复收集（--rewrite 之后再跑）必须能读回，
    # 否则二次审计会得到 0 条，看起来像「没有驳回」。
    parts = [str(rec.get(k) or "") for k in
             ("reason", "reject_reason", "detail", "note", "description", "summary", "text")]
    return " ".join(p for p in parts if p).strip()


def _kind_of(rec, text: str) -> str:
    if isinstance(rec, dict):
        for k in ("kind", "type", "category", "reject_kind"):
            v = rec.get(k)
            if v:
                return str(v).strip()
    # 「【不列入】」「【M 的「锥形状为生造词」部分驳回】」这类前置标签本身就是类型
    m = LEAD_LABEL.match(text)
    if m:
        label = m.group(1).strip()
        for kind, kws in KIND_PATTERNS:
            if any(k in label for k in kws):
                return kind
        return label[:20]
    for kind, kws in KIND_PATTERNS:
        if any(k in text for k in kws):
            return kind
    return ""


def _loc_of(rec, text: str) -> str:
    if isinstance(rec, dict):
        for k in ("paragraph", "claim_no", "location", "locations", "loc"):
            v = rec.get(k)
            if v not in (None, "", []):
                return str(v)
    m = re.search(r"(?:权|権|权利要求)\s*(\d{1,3})", text)
    if m:
        return f"权{m.group(1)}"
    m = re.search(r"【(\d{3,4})】", text)
    if m:
        return f"【{int(m.group(1)):04d}】"
    return ""


def _evidence_of(rec, text: str) -> str:
    if isinstance(rec, dict):
        for k in ("src_quote", "trans_quote", "quote", "evidence", "src_text", "trans_text"):
            v = rec.get(k)
            if v:
                return str(v).strip()[:200]
    m = KANJI_QUOTE.search(text)
    if m and len(m.group(1)) >= 3:
        return m.group(1)
    # 「【0011】['2','1']」这类编号清单也是可核验的依据（位置+具体缺失项）
    m = NUM_SET.search(text)
    if m:
        return m.group(0).strip()
    # 未加引号但含假名的原文片段（≥6 字）
    m = re.search(r"[^\s，。、；：（）()]{6,}[\u3041-\u309f\u30a0-\u30ff][^\s，。、；：（）()]*", text)
    if m and KANA.search(m.group(0)):
        return m.group(0)[:200]
    return ""


def normalize(rec, source_key=None, idx=None) -> dict:
    text = _text_of(rec)
    loc, kind, ev = _loc_of(rec, text), _kind_of(rec, text), _evidence_of(rec, text)
    missing = [n for n, v in (("位置", loc), ("依据", ev), ("类型", kind)) if not v]
    rid = ""
    if isinstance(rec, dict):
        rid = str(rec.get("id") or rec.get("issue_id") or "")
    return {
        "id": rid,
        "scope": (rec.get("scope") if isinstance(rec, dict) else None),
        "loc": loc,
        "kind": kind,
        "evidence": ev,
        "text": text[:500],
        "complete": not missing,
        "missing": missing,
        "source_key": source_key,
        "source_index": idx,
    }


def collect(merged: dict) -> list[dict]:
    """从 merged_issues.json 收集全部驳回记录（兼容六种历史键名 + 纯字符串），并去重。"""
    out = []
    seen = set()
    for key in LEGACY_KEYS:
        v = merged.get(key)
        if not isinstance(v, list):
            continue
        for idx, rec in enumerate(v):
            text = _text_of(rec)
            # 排除「本阶段无驳回」类说明
            if not text or len(text) < 4:
                continue
            if re.search(r"(无驳回|均为空|无需驳回|0 违规|全部校验通过)", text) and \
                    not re.search(r"(驳回|撤销|不列入)", text.replace("无驳回", "", 1)):
                continue
            norm_rec = normalize(rec, key, idx)
            sig = (str(norm_rec.get("scope") or ""),
                   str(norm_rec.get("loc") or "").strip(),
                   str(norm_rec.get("kind") or "").strip(),
                   re.sub(r"\s+", "", str(norm_rec.get("text") or "")[:120]))
            if sig in seen:
                continue
            seen.add(sig)
            out.append(norm_rec)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="驳回记录审计与归一（v4.2.3）")
    ap.add_argument("--merged", required=True, help="merged_issues.json")
    ap.add_argument("-o", "--output", default=None,
                    help="审计报告路径（默认 <merged 同目录>/_rejection_audit.json）")
    ap.add_argument("--rewrite", action="store_true",
                    help="把归一结果写回 merged_issues.json（补 rejected_log；未完成者回流 issues 待确认）")
    ap.add_argument("--strict", action="store_true", help="存在未完成驳回时 exit 3")
    args = ap.parse_args()

    p = Path(args.merged)
    data = json.loads(p.read_text(encoding="utf-8"))
    recs = collect(data)

    bad = [r for r in recs if not r["complete"]]
    by_kind = {}
    for r in recs:
        by_kind[r["kind"] or "（未分类）"] = by_kind.get(r["kind"] or "（未分类）", 0) + 1

    report = {
        "total": len(recs),
        "complete": len(recs) - len(bad),
        "incomplete": len(bad),
        "by_kind": by_kind,
        "incomplete_detail": [
            {"loc": r["loc"] or "（缺位置）", "kind": r["kind"] or "（缺类型）",
             "missing": r["missing"], "text": r["text"][:160]}
            for r in bad
        ],
        "rejections": recs,
    }

    out = Path(args.output) if args.output else p.with_name("_rejection_audit.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"驳回记录：{len(recs)} 条 | 三要素齐备 {report['complete']} | 未完成 {report['incomplete']}")
    if by_kind:
        print("  依据类型：" + "，".join(f"{k} {v}" for k, v in sorted(by_kind.items())))
    for r in bad[:8]:
        print(f"  ⚠️ 缺 {','.join(r['missing'])}：{r['text'][:70]}")
    if len(bad) > 8:
        print(f"  … 另有 {len(bad) - 8} 条（详见 {out.name}）")

    if args.rewrite:
        # 顺序要紧：先把历史键收进 *_deprecated，再写规范的 rejected_log，
        # 否则 rejected_log 自己也在 LEGACY_KEYS 里，会被刚写就被改名（首版实测）。
        for key in LEGACY_KEYS:
            if key in data and key != "rejected_log":
                data[f"_{key}_deprecated"] = data.pop(key)
        data["rejected_log"] = [
            {k: r[k] for k in ("id", "scope", "loc", "kind", "evidence", "text", "complete")}
            for r in recs
        ]
        # 未完成的驳回不得静默消失：回流为「待确认」条目
        issues = data.setdefault("issues", [])
        existing = {(str(i.get("paragraph") or i.get("claim_no")), str(i.get("type") or ""))
                    for i in issues}
        added = 0
        for r in bad:
            key = (r["loc"], r["kind"])
            if key in existing:
                continue
            issues.append({
                "id": r["id"] or f"REJ-{r['source_key']}-{r['source_index']}",
                "scope": r["scope"] or "spec",
                "paragraph": None, "claim_no": None,
                "type": r["kind"] or "驳回依据不明",
                "level": "C",
                "source": "translation",
                "description": f"【驳回未完成·待确认】原驳回理由：{r['text'][:200]}",
                "status": "待确认",
                "reject_incomplete": True,
                "discovered_by": ["B-reject"],
            })
            added += 1
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[rewrite] 已归一 {len(recs)} 条 → rejected_log；回流待确认 {added} 条")

    if args.strict and bad:
        print(f"[FAIL] {len(bad)} 条驳回缺要素（位置/依据/类型），不得作为终审删除条目", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())

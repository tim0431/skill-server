#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rank_issues.py —— 按「确信度 × 影响」重排校对结果（v4.3.0）

## 为什么不用 A/B/C

`level` 同时被三样东西改写：类型严重度、证据强度、复核降级结论。实测 233078 的 74 条里
**10 条**级别与类型明显不符（`type=错译` 却是 C 级），同一 type 出现多种级别的有 7 类。
拿它当排序权重，等于把三个不准的量相乘。

## 两个维度（都不读 level / type 的严重度推断）

**轴 1 确信度 = 通过的流程数之和**

| 流程 | 计入条件 | 权重 | 理由 |
|---|---|:--:|---|
| A1 | discovered_by 含 A1 | 1.0 | 全文盲审独立发现 |
| A2 | 含 A2 | 1.0 | briefing 聚焦独立发现 |
| C 抽样 | 含 C | 0.75 | 独立，但只覆盖抽样段；命中强、未命中非否定 |
| M | 含 M | 0.5 | 只读译文的异质视角，不核原文 |
| B 回原文核证 | `_b2_verified.json` 判 `source_original` | 1.5 | 唯一「独立 + 看过原文」的流程 |
| 逐字原文闸门 | `src_text` 逐字命中原文 | 0.5 | 只证引文真实，不证判断正确 |
| 复核维持 | `review_verdict=维持` | 1.0 | 独立复核员重判后保留 |

**轴 2 影响 = 是否与原文不一致**

- 高：错译/漏译/多译/结构/修饰关系/引用基础/编号附图/术语不一致/所述一致性/五类关系偏差/原文缺陷
- 低：中文语体/句式欧化/指代不明/标点/格式/冗余表述/用词语序搭配

> 「任何一种与原文不一致的影响均为高」——术语不一致也算高，因为它本质是
> 「同一原文词给了不同译法」，仍属与原文的对应关系出了问题。

## 分栏（交付形态，v4.3.10 现状）

```
① 高影响 · 高确信  （≥3.0）      直接改
② 高影响 · 中确信  （2.0–3.0）   建议改
③ 高影响 · 低确信  （<2.0）      回原文核
④ 低影响                        顺手改（中文表达，不涉及与原文一致性）
⑤ 已否定（不成立）               复核撤销/留档、B 判译文无误 → 留档备查，不动
⑥ 原文待确认                    原文疑似有误 → 联系客户，不由译者径改
```

> **不再有「降级」**：复核只回答「成立／不成立」，不评级别；真实性问题由
> B 阶段0 引文核验、B2 回原文核证、C 抽样复现负责。A/B/C 不参与排序。
> `display=archive`（留档）的条目进第 ⑤ 栏，只有 `hidden` 才出列。

## 用法

    python3 scripts/rank_issues.py --issues ws/_final_issues_reviewed.json \\
        --b2 ws/_b2_verified.json \\
        --src-spec ws/原文_spec.txt --src-claims ws/原文_claims.txt -o ws
"""
from __future__ import annotations
import textnorm
import pattern_merge  # v4.6.4：病句定级下限 + 同型病句合并

import argparse
import json
import re
import sys
from pathlib import Path

FW = textnorm.FW_DIGITS

# 影响 = 高：与原文的一致性关系出了偏差
HIGH_IMPACT = (
    "错译", "漏译", "多译", "新增", "结构", "修饰", "引用基础", "编号", "附图标记",
    "引用", "术语不一致", "术语一致性", "所述一致", "限定强度", "集合性质",
    "管辖", "量化", "义项", "语义偏差", "原文缺陷", "原文笔误", "原文矛盾",
)
LOW_IMPACT = (
    "中文语体", "句式欧化", "指代不明", "标点", "格式", "冗余", "欧化",
    "表述", "用词", "语序", "搭配", "其他",
)

W = {"A1": 1.0, "A2": 1.0, "C": 0.75, "M": 0.5}


def verdict_kind(rv) -> str:
    """复核结论归一：数据里同时存在「维持」「成立」「降级」「撤销」「撤销→降级留档」。

    v4.3.3：早期只认 `rv == "维持"`，而「成立」是驳回恢复路径（apply v4.2.3）写的同义结论，
    实测全部案卷里有 29 条用「成立」——它们因不匹配而拿不到复核分，被压进待核
    （233078 因此多出 15 条待核）。词表必须一处定义、多处共用。
    """
    s = str(rv or "")
    if not s:
        return ""
    if "留档" in s or "撤销→降级" in s:
        # 关系类「撤销→降级留档」是刻意保留可见的（v4.0.6：这类错误中文常比原文更通顺，
        # 撤销门槛低，不许整条消失）→ 归「已被否定」栏，而不是直接出列。
        return "denied"
    if "撤销" in s or "不成立" in s:
        return "withdrawn"
    # v4.3.6：复核只回答「问题是否真实/成立」。「降级」的前提本身就是**成立**
    # （原判只是级别偏高），而级别已不参与排序——故一律按「成立」计全额。
    # 真实性问题由 B 阶段0 引文核验 + B2 回原文核证 + C 抽样复现负责，不由复核员拍级别。
    if "维持" in s or "成立" in s or "降级" in s:
        return "kept"
    return ""
W_B_SOURCE, W_VERBATIM, W_REVIEW = 1.5, 0.5, 1.0
STRONG, MID = 3.0, 2.0


def norm(s) -> str:
    return re.sub(r"\s+", "", str(s or "").translate(FW))


def routes_of(issue) -> list[str]:
    """归一 discovered_by：**字符串必须整体当一个值**。

    实测数据里出现过 `"C-audit"` 这类字符串；若直接迭代会拆成 C/-/a/u/d/i/t 七个
    「路」，路数统计彻底失真（2026-11-23 我的临时脚本踩过这个坑）。
    """
    d = issue.get("discovered_by")
    if isinstance(d, str):
        d = re.split(r"[、,，/／\s]+", d)
    if not isinstance(d, list):
        return []
    out = []
    for x in d:
        s = str(x).strip()
        if not s or s in ("-", "—"):
            continue
        out.append(s)
    return out


# 历史角色 → 现行流程。S（逐句语义校对）在 v4.1.0 并入 A1，其五维判据成为 A1 的判据 B；
# 若不给它计路，S 遗留条目会因「0 路」被误判成待核——实测 233078 的 4 条待核全部是 ['S']，
# 内容却是限定强度/集合性质/量化框架这类核心问题（2026-11-23 发现）。
# G（通用逐段，v2026-12）同为逐段对照原文，按 A1 计。
ROUTE_ALIASES = {"S": "A1", "G": "A1"}


def route_flags(routes) -> dict:
    routes = [ROUTE_ALIASES.get(r.upper(), r) for r in routes]

    def has(prefix):
        return any(r.upper().startswith(prefix) for r in routes)
    return {
        "A1": has("A1"),
        "A2": has("A2"),
        "C": has("C"),
        "M": has("M"),
    }


def impact_of(issue) -> str:
    # v4.6.5：B 拟撤销、脚本按「前后译法不一致」留存的条目，只作低影响提示
    if issue.get("consistency_overridden"):
        return "低"
    if issue.get("grammar_floor"):
        return "高"
    t = str(issue.get("type") or "")
    if any(k in t for k in HIGH_IMPACT):
        return "高"
    if any(k in t for k in LOW_IMPACT):
        return "低"
    # type 认不出：有原文引证 → 视为在主张「与原文不一致」
    return "高" if norm(issue.get("src_text")) else "低"


def load_src(paths) -> str:
    buf = []
    for p in paths:
        if p and Path(p).exists():
            buf.append(Path(p).read_text(encoding="utf-8-sig"))
    return norm("".join(buf))


def load_b2(path):
    """B 回原文核证结论 → {'by_id': {issue_id: verdict}, 'by_loc': {(scope, 位置): verdict}}。"""
    out = {"by_id": {}, "by_loc": {}}
    if not path or not Path(path).exists():
        return out
    d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    for key in ("passed", "source_corrections"):
        for it in (d.get(key) or []):
            if not isinstance(it, dict):
                continue
            verdict = str(it.get("verdict") or "").strip()
            if not verdict:
                continue
            iid = str(it.get("issue_id") or it.get("id") or "").strip()
            if iid:
                out["by_id"][iid] = verdict
            loc = it.get("location", it.get("paragraph", it.get("claim_no")))
            try:
                loc = int(str(loc).strip("【】[] "))
            except (TypeError, ValueError):
                continue
            scope = "claims" if str(it.get("scope") or "").startswith("claim") else "spec"
            out["by_loc"][(scope, loc)] = verdict
    return out


def loc_of(issue):
    for k in ("claim_no", "paragraph", "para_no"):
        v = issue.get(k)
        if v not in (None, ""):
            try:
                return int(str(v).strip("【】[] "))
            except (TypeError, ValueError):
                continue
    m = re.search(r"(\d+)", str(issue.get("location") or ""))
    return int(m.group(1)) if m else None


def score_issue(issue, src_norm, b2) -> dict:
    routes = routes_of(issue)
    flags = route_flags(routes)
    proc, total = [], 0.0
    for k, w in W.items():
        if flags[k]:
            proc.append(k)
            total += w
    if issue.get("hard_rule_direct") or any(str(r).upper() == "DET" for r in routes):
        proc.append("硬规则直通")
        total += STRONG
    verbatim = bool(norm(issue.get("src_text"))) and norm(issue.get("src_text")) in src_norm
    if verbatim:
        proc.append("逐字原文")
        total += W_VERBATIM
    rv = str(issue.get("review_verdict") or "")
    vk = verdict_kind(rv)
    reviewed_keep = vk == "kept"
    if reviewed_keep:
        proc.append("复核维持")
        total += W_REVIEW

    # B 核证：优先按 issue_id 精确关联，缺 issue_id 时回退 (scope, loc)
    scope = "claims" if str(issue.get("scope") or "").startswith("claim") else "spec"
    iid = str(issue.get("id") or issue.get("issue_id") or "").strip()
    if isinstance(b2, dict) and ("by_id" in b2 or "by_loc" in b2):
        verdict = (b2.get("by_id") or {}).get(iid) if iid else None
        if not verdict:
            verdict = (b2.get("by_loc") or {}).get((scope, loc_of(issue)))
    else:
        verdict = (b2 or {}).get((scope, loc_of(issue)))
    b_source_ok = verdict == "source_original"
    b_denied = verdict == "translation_confirmed"
    # v4.3.5：B 的两种结论对「原文类」与「译文类」方向相反，不能一刀切。
    #   source_original     ：原文确有问题 → 原文类「支持」；译文类「改判为原文问题」（也支持，只是栏位应在原文）
    #   translation_confirmed：译文忠实 → **原文类：支持**（问题确实在原文）；
    #                        译文类：否定（译文没毛病）
    _is_orig = is_original(issue)
    if b_source_ok:
        proc.append("B核证(原文有误)")
        total += W_B_SOURCE
    elif b_denied and _is_orig:
        proc.append("B核证(译文忠实→原文问题成立)")
        total += W_B_SOURCE
        b_denied = False          # 对原文类而言这是支持，不是否定
    return {
        "score": round(total, 2),
        "processes": proc,
        "impact": impact_of(issue),
        "verbatim": verbatim,
        "review_verdict": rv,
        "b_verdict": verdict or "",
        "b_denied": b_denied,
        "downgraded": False,   # v4.3.6：不再有「降级」这一概念
        "review_denied": vk == "denied",
        "archived": (issue.get("display") == "archive"),
        "original": is_original(issue),
    }


def bucket_of(rec) -> str:
    # v4.3.5：只有「B 读原文后确认译文无误」是否定成立性，进已否定栏；
    # 复核降级只是减轻，仍留正文（按打分归位）。
    if rec.get("archived") or rec["b_denied"] or rec.get("review_denied"):
        return "已被否定（B 判译文无误）"
    if rec.get("original"):
        return "原文待确认"
    if (rec.get("issue") or {}).get("hard_rule_direct"):
        return "高影响·强"
    if rec["impact"] == "低":
        return "低影响"
    # B 两票不一（首轮驳回、复核成立或降级）：不进高、中确信栏
    if str((rec.get("issue") or {}).get("b_vote") or "").startswith("驳回/") and (rec.get("issue") or {}).get("b_vote") != "驳回/驳回":
        return "高影响·待核"
    if rec["score"] >= STRONG:
        return "高影响·强"
    if rec["score"] >= MID:
        return "高影响·中"
    if (rec.get("issue") or {}).get("grammar_floor"):
        return "高影响·中"
    return "高影响·待核"


# 原文类：动作是「向客户确认原文」，不是「改译文」，必须单列（用户 2026-11-23 指示）
ORIG_TYPES = ("原文缺陷", "原文笔误", "原文矛盾", "原文结构缺陷", "引用基础尚存疑")

# 顺序按用户 2026-11-23 指示：原文类不进「必改」序列，排在最末
COLUMNS = ["高影响·强", "高影响·中", "高影响·待核", "低影响",
           "已被否定（B 判译文无误）", "原文待确认"]

# 交付件上显示完整名称：读者不看代码，标题必须自解释「这一栏是什么、该做什么」
BUCKET_TITLES = {
    "高影响·强": "高影响 · 高确信",
    "高影响·中": "高影响 · 中确信",
    "高影响·待核": "高影响 · 低确信",
    "低影响": "低影响",
    "已被否定（B 判译文无误）": "已否定（不成立）",
    "原文待确认": "原文待确认",
}


def is_original(issue) -> bool:
    if str(issue.get("source") or "").lower() == "original":
        return True
    t = str(issue.get("type") or "")
    return any(k in t for k in ORIG_TYPES)


def main() -> int:
    ap = argparse.ArgumentParser(description="按「确信度 × 影响」重排校对结果（不读 A/B/C）")
    ap.add_argument("--issues", required=True, help="_final_issues_reviewed.json")
    ap.add_argument("--b2", default=None, help="_b2_verified.json（B 回原文核证结论）")
    ap.add_argument("--src-spec", default=None)
    ap.add_argument("--src-claims", default=None)
    ap.add_argument("--no-dedup", action="store_true",
                    help="不做同位置/同型条目折叠（供 AAT 保留全部重复条目）")
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()

    data = json.loads(Path(args.issues).read_text(encoding="utf-8-sig"))
    issues = data.get("issues") or []
    issues = pattern_merge.apply(issues, ws=Path(args.issues).resolve().parent, no_dedup=args.no_dedup)
    src = load_src([args.src_spec, args.src_claims])
    b2 = load_b2(args.b2)
    if not src:
        print("[WARN] 未提供可读的原文（--src-spec/--src-claims）："
              "「逐字原文」闸门对全部条目计 0 分，确信度会整体偏低。"
              "请确认路径；若本就需要单语模式，可忽略。", file=sys.stderr)
    if args.b2 and not (b2.get("by_id") or b2.get("by_loc")):
        print(f"[WARN] {args.b2} 未解析出任何核证结论：B 回原文核证这一路（1.5 分）未计入。",
              file=sys.stderr)

    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    # v4.3.5：B 核证是按 (scope, 位置) 记录的，一处多条时会错配——
    # 实测 233078 位置 55 有「专业义项(格子点)」与「原文缺陷(Al/Zn)」两条，
    # B 的 translation_confirmed 只针对后者，却把前者也标成了「已被否定」。
    # 故：位置歧义（>1 条）时一律不套用 B 结论，宁可少用一个信号，也不误否条目。
    _loc_count = {}
    _no_loc = 0
    for i in issues:
        _loc = loc_of(i)
        if _loc is None:
            _no_loc += 1
            continue          # 无位置：既无法匹配 B 结论，也不该把其他条目判成「歧义」
        k = ("claims" if str(i.get("scope") or "").startswith("claim") else "spec", _loc)
        _loc_count[k] = _loc_count.get(k, 0) + 1
    if _no_loc:
        print(f"[WARN] {_no_loc} 条缺少位置（paragraph/claim_no/location），"
              f"无法套用 B 回原文核证结论。", file=sys.stderr)

    rows = []
    skipped = 0
    for i in issues:
        # v4.3.10：`archive` 是「留档备查」，正对应「已否定」栏的语义，不该直接丢掉；
        # 只有 `hidden`（真正隐藏）才出列。此前 archive 被并进 skipped，导致
        # 「已否定」恒为 0 条、而实际每案有 2–7 条留档条目（233853 有 7 条）。
        if i.get("display") == "hidden":
            skipped += 1
            continue
        # 撤销但标记 archive 的，是「留档备查」——要出现在「已否定」栏，不能当作隐藏项清掉。
        if verdict_kind(i.get("review_verdict")) == "withdrawn" and i.get("display") != "archive":
            skipped += 1
            continue
        _k = ("claims" if str(i.get("scope") or "").startswith("claim") else "spec", loc_of(i))
        _iid = str(i.get("id") or i.get("issue_id") or "").strip()
        _has_id_b2 = bool(_iid and _iid in (b2.get("by_id") or {}))
        _ambig = (_loc_count.get(_k, 0) > 1) and (not _has_id_b2)
        _b2 = {"by_id": b2.get("by_id") or {}, "by_loc": {} if _loc_count.get(_k, 0) > 1 else (b2.get("by_loc") or {})}
        rec = score_issue(i, src, _b2)
        rec["b2_ambiguous"] = _ambig
        rec["issue"] = i
        rec["bucket"] = bucket_of(rec)
        rows.append(rec)

    order = {c: k for k, c in enumerate(COLUMNS)}
    rows.sort(key=lambda r: (order[r["bucket"]], -r["score"],
                             str(r["issue"].get("location") or r["issue"].get("paragraph"))))

    summary = {c: sum(1 for r in rows if r["bucket"] == c) for c in COLUMNS}
    (out / "_ranking.json").write_text(json.dumps({
        "version": "4.3.0",
        "weights": {**W, "B_source": W_B_SOURCE, "verbatim": W_VERBATIM, "review_keep": W_REVIEW},
        "thresholds": {"strong": STRONG, "mid": MID},
        "excluded": skipped,
        "summary": summary,
        "items": [{k: v for k, v in r.items() if k != "issue"} |
                  {"id": r["issue"].get("id") or r["issue"].get("issue_id") or "",
                   "location": r["issue"].get("location") or r["issue"].get("paragraph"),
                   "type": r["issue"].get("type"),
                   "description": r["issue"].get("description")}
                  for r in rows],
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    # 人类可读版：一栏一节，条目按确信度降序
    md = [f"# 校对结果排序（确信度 × 影响）\n\n",
          f"> 确信度 = 通过流程数之和（A1/A2 各 1.0、C 0.75、M 0.5、B核证 1.5、逐字原文 0.5、复核成立 1.0）\n",
          f"> 复核只判「成立／不成立」，不评级别；真实性由 B 阶段0 引文核验、B2 回原文核证、C 抽样复现负责。\n",
          f"> 分档：强 ≥{STRONG}、中 {MID}–{STRONG}、待核 <{MID}；**不读取 A/B/C 级别**\n"]
    for c in COLUMNS:
        items = [r for r in rows if r["bucket"] == c]
        md.append(f"\n## {BUCKET_TITLES.get(c, c)}（{len(items)} 条）\n")
        if not items:
            md.append("（无）\n")
            continue
        for k, r in enumerate(items, 1):
            i = r["issue"]
            loc = i.get("location") or i.get("paragraph") or "—"
            md.append(f"### {k}. {r['score']:.2f} ｜ {loc} ｜ {i.get('type')}\n")
            md.append(f"- 流程：{' + '.join(r['processes']) or '（无）'}")
            if r["b_verdict"]:
                md.append(f"　B 核证：{r['b_verdict']}")
            if r["review_verdict"]:
                md.append(f"　复核：{r['review_verdict']}")
            md.append("\n")
            _desc = re.sub(r'\s+', ' ', str(i.get('description') or ''))
            md.append(f"- 问题：{_desc}\n")
            if i.get("suggestion"):
                _sugg = re.sub(r'\s+', ' ', str(i['suggestion']))
                md.append(f"- 建议：{_sugg}\n")
    (out / "ranking.md").write_text("".join(md), encoding="utf-8")

    # v4.6.9（C1）：单行 JSON
    print(json.dumps({'ok': True, 'buckets': {c: summary[c] for c in COLUMNS},
                      'skipped': skipped, 'out': str(out / 'ranking.md')}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_queries.py — 检索式确定性组装器（patent-prior-art-search S3 的脚本落地）

LLM 只产出结构化输入（主题/特征块/词表/分类号/截止日），检索式拼接由本脚本完成：
- 关键词一律 TACD_ALL（禁止 TACD）
- OR 组加括号、跨块 AND、邻近算符按规格插入
- cutoff_date 非空且非 FTO → 每条可执行式自动追加 PBD:[19000101 TO <cutoff>]
- 输出 SKILL.md S3 schema（strategies + blocked_search），可直接喂 run_strategies.py

输入 JSON（--input 或 stdin）：
{
  "scenario": "novelty|invalidity|fto|landscape|due_diligence",
  "cutoff_date": "20220624" | null,
  "blocks": [
    {"id":"B1","role":"topic","ipc":["A61B34/20"],"cpc":[],
     "terms":{"zh":["髋关节"],"ja":["股関節"],"en":["hip joint"]}},
    {"id":"B2","role":"feature","terms":{"zh":["定位","对准"],"ja":["位置決め"],"en":["align"]}}
  ],
  "proximity": [{"left":"假体","right":"定位","op":"$PRE4","scope_terms":["髋关节","股骨"]}],
  "assignees": ["Stryker"], "inventors": [], "seeds": ["CN115842053A"],
  "semantic_text": "一段技术描述文本（可选，建议>=200字，用于 P008 语义检索路 sem_1）",
  "include_npl": false
}
"""
import argparse
import json
import sys
from pathlib import Path

DATE_FLOOR = "19000101"


def or_group(field, terms):
    terms = [t for t in dict.fromkeys(terms) if t]
    if not terms:
        return ""
    if len(terms) == 1:
        return f"{field}:({terms[0]})"
    return f"{field}:(" + " OR ".join(terms) + ")"


def block_terms(b, langs=("zh", "ja", "en")):
    t = b.get("terms") or {}
    out = []
    for lg in langs:
        out += t.get(lg) or []
    return [x for x in dict.fromkeys(out) if x]


def block_query(b):
    """单个块的检索式：分类号 OR 组 AND TACD_ALL 词 OR 组。"""
    parts = []
    cls = []
    if b.get("ipc"):
        cls.append(or_group("IPC", b["ipc"]))
    if b.get("cpc"):
        cls.append(or_group("CPC", b["cpc"]))
    cls = [c for c in cls if c]
    if len(cls) > 1:
        parts.append("(" + " OR ".join(cls) + ")")
    elif cls:
        parts.append(cls[0])
    tq = or_group("TACD_ALL", block_terms(b))
    if tq:
        parts.append(tq)
    return " AND ".join(parts)


def with_date(q, cutoff, scenario):
    if cutoff and scenario != "fto" and q:
        c = cutoff.replace("-", "")
        return f"({q}) AND PBD:[{DATE_FLOOR} TO {c}]"
    return q


def main():
    ap = argparse.ArgumentParser(description="检索式确定性组装器（S3）")
    ap.add_argument("--input", help="输入 JSON 文件（缺省读 stdin）")
    ap.add_argument("--out", help="输出 JSON 文件（缺省 stdout）")
    args = ap.parse_args()

    raw = Path(args.input).read_text(encoding="utf-8") if args.input else sys.stdin.read()
    spec = json.loads(raw)
    scenario = spec.get("scenario", "novelty")
    cutoff = spec.get("cutoff_date")
    blocks = spec.get("blocks") or []
    if not blocks:
        print("错误: blocks 为空", file=sys.stderr)
        sys.exit(1)

    topic = next((b for b in blocks if b.get("role") == "topic"), blocks[0])
    feats = [b for b in blocks if b is not topic]
    topic_terms = block_terms(topic)
    feat1_terms = block_terms(feats[0]) if feats else []
    topic_zh = (topic.get("terms") or {}).get("zh") or topic_terms[:1]
    topic_ja = (topic.get("terms") or {}).get("ja") or []

    strategies = []

    def add(id_, route, type_, q, scope="full", status=None):
        s = {"id": id_, "route": route, "type": type_, "query": q, "scope": scope}
        if status:
            s["status"] = status
        strategies.append(s)

    # 路1 关键词（四档，全部 TACD_ALL）
    if topic_terms and feat1_terms:
        add("kw_1", 1, "keyword",
            with_date(f"{or_group('TACD_ALL', topic_terms)} AND {or_group('TACD_ALL', feat1_terms)}",
                      cutoff, scenario))
    if topic_zh and feat1_terms:
        add("kw_2", 1, "keyword_balance",
            with_date(f"TACD_ALL:{topic_zh[0]} AND TACD_ALL:{feat1_terms[0]}", cutoff, scenario))
    for i, px in enumerate(spec.get("proximity") or [], 1):
        left, right, op = px["left"], px["right"], px.get("op", "$PRE4")
        q = f"TACD_ALL:({left} {op} {right})"
        scope_terms = px.get("scope_terms") or []
        if scope_terms:
            q += f" AND {or_group('TACD_ALL', scope_terms)}"
        add(f"kw_prox{'' if i == 1 else i}", 1, "keyword_proximity", with_date(q, cutoff, scenario))
    feat_ja = (feats[0].get("terms") or {}).get("ja") if feats else []
    if topic_ja and feat_ja:
        add("kw_ja", 1, "keyword_ja",
            with_date(f"{or_group('TACD_ALL', topic_ja)} AND {or_group('TACD_ALL', feat_ja)}",
                      cutoff, scenario))

    # 路2 分类号
    if topic.get("ipc"):
        add("cls_1", 2, "classification",
            with_date(f"{or_group('IPC', topic['ipc'])} AND TACD_ALL:{topic_zh[0]}", cutoff, scenario))
    if topic.get("cpc"):
        add("cls_cpc", 2, "classification_cpc", with_date(or_group("CPC", topic["cpc"]), cutoff, scenario))
    if topic.get("fi") or topic.get("fterm"):
        q = " OR ".join([or_group("FI", topic.get("fi") or []), or_group("FT", topic.get("fterm") or [])]).strip(" OR")
        add("cls_jp", 2, "classification_jp", with_date(q, cutoff, scenario))

    # 路3 引文（当前套餐 degraded，占位防误跑）
    add("cit_1", 3, "citation",
        "后向引文：verify_docs 输出每件 cited_patents（著录 reference_cited），取前 5 件候选的后向引文去重后再 verify_docs；前向引文（被引）当前套餐不可用",
        scope="citation", status="required")

    # 路4 申请人/发明人
    for a in (spec.get("assignees") or []):
        add("asn_1", 4, "assignee",
            with_date(f"{or_group('AN', spec['assignees'])} AND TACD_ALL:{topic_zh[0]}", cutoff, scenario))
        break
    if spec.get("inventors"):
        add("inv_1", 4, "inventor", with_date(or_group("IN", spec["inventors"]), cutoff, scenario))

    # 路5 语义（P008 已开通，2026-09-07 实测）：query = spec["semantic_text"]（技术描述段，建议>=200字）
    sem_text = (spec.get("semantic_text") or "").strip()
    if sem_text:
        add("sem_1", 5, "semantic", sem_text, scope="semantic")
    else:
        add("sem_1", 5, "semantic",
            "缺 semantic_text：需在输入 JSON 提供技术描述段（建议>=200字，如独权或交底书核心段）",
            scope="semantic", status="degraded")

    # 路6 同族反查（required，由 family_expand.py 执行）
    add("fam_1", 6, "same_family",
        "对 seed/高相关文献用 P014 family 取同族→成员公开号反查（执行：family_expand.py）",
        scope="family", status="required")

    # 路7 NPL 可选
    if spec.get("include_npl"):
        add("npl_1", 7, "npl", "非专利文献：期刊/万方/超星/百度学术/Google Scholar",
            scope="npl", status="optional")

    # 块检索 schema（§5.0）：逐块式 + 渐进组合
    bq = {b["id"]: block_query(b) for b in blocks}
    progressive, acc = [], []
    for b in blocks:
        acc.append(b["id"])
        if len(acc) >= 2:
            progressive.append(" AND ".join(f"({bq[x]})" for x in acc if bq[x]))
    blocked_search = {
        "blocks": [{"id": b["id"], "role": b.get("role", "feature"), "query": bq[b["id"]]}
                   for b in blocks],
        "progressive_queries": progressive,
    }
    if cutoff and scenario != "fto":
        c = cutoff.replace("-", "")
        for bl in blocked_search["blocks"]:
            bl["query"] = with_date(bl["query"], cutoff, scenario)
        blocked_search["progressive_queries"] = [
            with_date(q, cutoff, scenario) for q in progressive]

    ipc_cal = []
    for g in (topic.get("ipc") or []):
        ipc_cal.append({"ipc": g, "query": with_date(
            f"IPC:({g}) AND {or_group('TACD_ALL', topic_zh)}" if topic_zh else f"IPC:({g})", cutoff, scenario)})
    out = {
        "scenario": scenario,
        "cutoff_date": cutoff,
        "seeds": spec.get("seeds") or [],
        "strategies": strategies,
        "blocked_search": blocked_search,
        "ipc_calibration": ipc_cal,
        "_builder": "build_queries.py v1.1.0（检索式由脚本组装，禁止手改；改输入重跑）",
    }
    payload = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
        print(f"已写入 {args.out}：{len(strategies)} 条策略 + {len(blocks)} 块", file=sys.stderr)
    else:
        print(payload)


if __name__ == "__main__":
    main()

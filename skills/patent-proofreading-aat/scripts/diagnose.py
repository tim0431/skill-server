#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""diagnose.py —— 校对过程的常用诊断（替代模型自写的 _chk*.py / _mk*.py 临时脚本）

为什么：实测 190077 复测，模型自建了 24 个临时脚本（_chk2..6、_mkM、mkterms、fixcov…），
每个都要「写脚本 → 跑 → 看输出 → 改脚本」若干轮，每轮重发全部历史。常见需求其实只有四类，
本脚本一次覆盖：

  status   产物齐备情况（哪一步的产物已有、多少行）      —— 替代「ls + 数文件」
  fields   某个 JSON 的结构与条数                        —— 替代「内联 python 读 json」
  counts   按 agent / 类型 / 级别统计条目数              —— 替代「内联 python 统计」
  gaps     覆盖缺口（批对缺判 + 句级未销号 + 核销违规）  —— 替代「拼多个文件对比」

用法：
  python3 diagnose.py status -w out
  python3 diagnose.py fields out/agentA1_spec_issues.json
  python3 diagnose.py counts -w out --by agent
  python3 diagnose.py gaps -w out

输出：单行 JSON（stdout），字段固定，便于直接判断；详细清单落 _diagnose_*.json。
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

# 已知产物 → 所属步骤（用于 status 的就绪判断）
EXPECTED = [
    ("原文_spec.txt", "Step 0.5 拆分"), ("译文_spec.txt", "Step 0.5 拆分"),
    ("_pre_scan_spec.csv", "Step 1.5 预扫描"), ("_pre_scan_claims.csv", "Step 1.5 预扫描"),
    ("_deterministic_checks_spec.csv", "Step 1.5 确定性检查"),
    ("_briefing_spec.md", "Step 1.8 briefing"),
    ("_pair_batch_index_spec.json", "Step 1.95 切批"),
    ("agentA1_spec_issues.json", "Step 2 A1"), ("agentA2_spec_issues.json", "Step 2 A2"),
    ("agentM_spec_issues.json", "Step 3 M"), ("agentT_spec_issues.json", "Step 3 T"),
    ("_coverage_verify.json", "Step 3a.5 核销校验"),
    ("_b2_source_check_spec.json", "Step 3a.7 B 核证"),
    ("_final_issues_reviewed.json", "Step 3 B 仲裁"),
    ("agentC_spec_issues.json", "Step 3 C 抽样"),
    ("_cross_consistency.json", "Step 4 交叉一致性"),
    ("_ranking.json", "Step 5 排序"),
    ("_review_data.json", "Step 5 报告数据"),
]


def cmd_status(ws: Path, _args):
    rows, ready, missing = [], 0, []
    for name, step in EXPECTED:
        p = ws / name
        if p.exists():
            n = len(p.read_text(encoding="utf-8", errors="replace").splitlines())
            rows.append({"file": name, "step": step, "lines": n, "kb": round(p.stat().st_size / 1024, 1)})
            ready += 1
        else:
            missing.append(name)
    print(json.dumps({"ok": True, "ready": ready, "total": len(EXPECTED),
                      "missing": missing, "detail": rows}, ensure_ascii=False))
    return 0


def cmd_fields(path: Path, args):
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "issues" in data:
        issues = data["issues"] or []
        keys = list(issues[0]) if issues else []
        print(json.dumps({"ok": True, "kind": "issues", "role": data.get("agent_role"),
                          "scope": data.get("scope"), "count": len(issues),
                          "keys": keys,
                          "sample": {k: str(issues[0].get(k))[:80] for k in keys[:8]} if issues else {}},
                         ensure_ascii=False))
        return 0
    if isinstance(data, dict):
        print(json.dumps({"ok": True, "kind": "dict", "keys": list(data)[:20],
                          "sizes": {k: (len(v) if isinstance(v, (list, dict)) else None)
                                    for k, v in list(data.items())[:10]}}, ensure_ascii=False))
    else:
        print(json.dumps({"ok": True, "kind": "list", "count": len(data),
                          "keys": list(data[0])[:12] if data and isinstance(data[0], dict) else []},
                         ensure_ascii=False))
    return 0


def cmd_counts(ws: Path, args):
    by_agent, by_type, by_level, total = Counter(), Counter(), Counter(), 0
    per_file = {}
    for p in sorted(ws.glob("agent*_issues.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        issues = data.get("issues") if isinstance(data, dict) else data
        issues = issues or []
        role = (data.get("agent_role") if isinstance(data, dict) else None) or p.name.split("_")[0].replace("agent", "")
        per_file[p.name] = len(issues)
        total += len(issues)
        for it in issues:
            by_agent[role] += 1
            by_type[str(it.get("type") or "?")] += 1
            by_level[str(it.get("level") or "?")] += 1
    dim = {"agent": by_agent, "type": by_type, "level": by_level}[args.by]
    print(json.dumps({"ok": True, "total": total, "per_file": per_file,
                      "by": args.by, "top": dim.most_common(15)}, ensure_ascii=False))
    return 0


def cmd_gaps(ws: Path, _args):
    out = {"ok": True, "pair_missing": {}, "sentence_unreviewed": None, "violations": []}
    for p in ws.glob("_pair_coverage_*.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        out["pair_missing"][p.stem.replace("_pair_coverage_", "")] = {
            "total": d.get("pairs_total"), "reviewed": d.get("pairs_reviewed"),
            "missing": d.get("missing_count")}
    cv = ws / "_coverage_verify.json"
    if cv.exists():
        d = json.loads(cv.read_text(encoding="utf-8"))
        out["violations"] = d.get("violations") or []
        summary = d.get("summary") or {}
        sc_chk = summary.get("sentence_check") or {}
        if isinstance(sc_chk, dict) and "unreviewed_pairs" in sc_chk:
            out["sentence_unreviewed"] = sc_chk.get("unreviewed_pairs")
        else:
            sent = ((d.get("agents") or {}).get("sentence") or {})
            if isinstance(sent, dict):
                out["sentence_unreviewed"] = sent.get("unreviewed")
        det_chk = summary.get("det_check") or {}
        if isinstance(det_chk, dict) and "undisposed" in det_chk:
            out["det_undisposed"] = det_chk.get("undisposed")
    pending = ws.glob("_pair_verdicts/*.json")
    out["verdict_files"] = len(list(pending))
    print(json.dumps(out, ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser(description="校对过程诊断（替代临时脚本）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status", help="产物齐备情况")
    s.add_argument("-w", "--workspace", required=True)

    f = sub.add_parser("fields", help="JSON 结构与条数")
    f.add_argument("path")

    c = sub.add_parser("counts", help="按维度统计条目数")
    c.add_argument("-w", "--workspace", required=True)
    c.add_argument("--by", default="agent", choices=["agent", "type", "level"])

    g = sub.add_parser("gaps", help="覆盖缺口")
    g.add_argument("-w", "--workspace", required=True)

    args = ap.parse_args()
    ws = Path(getattr(args, "workspace", "."))
    if args.cmd == "status":
        return cmd_status(ws, args)
    if args.cmd == "fields":
        return cmd_fields(Path(args.path), args)
    if args.cmd == "counts":
        return cmd_counts(ws, args)
    return cmd_gaps(ws, args)


if __name__ == "__main__":
    raise SystemExit(main())

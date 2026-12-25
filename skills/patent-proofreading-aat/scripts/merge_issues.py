#!/usr/bin/env python3
"""
merge_issues.py — B 前置确定性预处理 (v3.2.19 新增)

在 B agent 之前运行，把多路 agent 输出的 issues 做**纯确定性**的预处理，
减轻 B 的去重与 M 越界过滤负担。只做两件 100% 可脚本化、零语义判断的事：

  1. M 越界过滤：M 路（monolingual，只看译文）报 type 含「漏译/错译/误译」的
     issue → 无原文可证，直接驳回（SKILL.md Round 2 阶段0 的既有规则，此处脚本化，
     不再消耗 B 的裁决）。
  2. 跨 agent 去重：同一 scope + 同一位置（claim_no/paragraph）+ 译文引用片段
     高度相似（difflib.SequenceMatcher.ratio ≥ 0.9）的 issue 归并为一组，标记全部
     发现者，供 B 只做「评级统一 + 假阳性判定」。

明确不做（留给 B/LLM）：评级统一、语义假阳性判定、suggestion 合并、challenges 撰写。

用法：
  python3 merge_issues.py -w workspace/{案号}/ -o workspace/{案号}/_dedup_issues.json
  # 可选 --threshold 覆盖相似度阈值（默认 0.9）
"""

import argparse
import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

# M 越界关键词：M 没有原文，报这些 type 即无证据（SKILL.md 第 1051 行「M 报漏译/错译即越界」）
_MONO_OUT_OF_BOUND = ("漏译", "错译", "误译")


def is_monolingual(data) -> bool:
    """识别 M 路：顶层 monolingual=true，或 agent_role 以 M 开头。"""
    if data.get("monolingual") is True:
        return True
    role = data.get("agent_role") or ""
    return bool(re.match(r"^M", role))


def issue_location(issue) -> object:
    """issue 的位置键：优先 claim_no，退回 paragraph／para_no（v4.0.8）。

    旧写法只看 claim_no 与 paragraph 两个键，agent 输出 `{"claim_no": null,
    "paragraph": null, "para_no": 5}` 时返回 None，同类条目会被误判为「同一位置」
    而跨段合并。
    """
    for k in ("claim_no", "paragraph", "para_no", "claim"):
        v = issue.get(k)
        if v is None or v == "":
            continue
        try:
            return int(v)
        except (TypeError, ValueError):
            return v
    return None


def issue_text(issue) -> str:
    """issue 用于相似度比较的引用文本：优先 trans_text，退回 src_text。"""
    return issue.get("trans_text") or issue.get("src_text") or ""


def same_quote(a, b) -> bool:
    """v4.6.4 E5：同位置、同类型、原文引文相同（归一后 ≥4 字）即同一问题——A1/A2 各报一次，
    trans_text 截取范围不同导致相似度 <0.9 时旧版不归并（96acae79 同权项同类型重复 21 处）。"""
    n = lambda s: re.sub(r"[\s　、，。,.「」『』（）()]", "", str(s or ""))
    qa, qb = n(a.get("src_text")), n(b.get("src_text"))
    return len(qa) >= 4 and qa == qb and str(a.get("type") or "") == str(b.get("type") or "")


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def load_agents(workspace: Path):
    """读 workspace 内所有 agent*_issues.json，返回 [(文件名, 顶层数据, 该文件 scope)]。"""
    agents = []
    for f in sorted(workspace.glob("agent*_issues.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            print(f"[WARN] 无法解析 {f.name}: {e}", file=sys.stderr)
            continue
        agents.append((f.name, data))
    return agents


def dedup(issues, threshold):
    """贪心聚类：位置相同 + 引用文本相似度 ≥ 阈值 的 issue 归入同一组。"""
    groups = []
    for issue in issues:
        loc = issue_location(issue)
        txt = issue_text(issue)
        placed = False
        for g in groups:
            for rep in g["reports"]:
                if issue_location(rep) == loc and (similarity(txt, issue_text(rep)) >= threshold
                                                   or same_quote(issue, rep)):
                    g["reports"].append(issue)
                    placed = True
                    break
            if placed:
                break
        if not placed:
            groups.append({"location": loc, "reports": [issue]})
    return groups


def main():
    ap = argparse.ArgumentParser(description="B 前置确定性预处理：M 越界过滤 + 跨 agent 去重 (v3.2.19)")
    ap.add_argument("-w", "--workspace", required=True, help="workspace/{案号}/ 目录")
    ap.add_argument("-o", "--output", required=True, help="输出 _dedup_issues.json 路径")
    ap.add_argument("--threshold", type=float, default=0.9,
                    help="跨 agent 去重的 trans_text 相似度阈值（默认 0.9）")
    args = ap.parse_args()

    ws = Path(args.workspace)
    agents = load_agents(ws)
    if not agents:
        print("[WARN] 未发现 agent*_issues.json，无输入", file=sys.stderr)
        Path(args.output).write_text(json.dumps(
            {"m_rejected": [], "groups": [], "stats": {}}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        return 0

    m_rejected = []
    scope_groups = {}   # scope -> 该 scope 的全部 issue（已过越界过滤）
    a_total = m_total = 0

    for fname, data in agents:
        # v4.2.0 修：缺 scope 时原默认值是 "claims"，会把说明书条目静默并进权利要求组
        # （下游按 scope 分节出报告，错位后「说明书 0 条、权利要求 N 条」）。
        # 改为按条目形状推断，并明确告警——不猜静默值。
        scope = data.get("scope")
        if not scope:
            issues_probe = data.get("issues") or []
            has_claim = any(i.get("claim_no") not in (None, "") for i in issues_probe)
            has_para = any(i.get("paragraph") not in (None, "") for i in issues_probe)
            scope = "claims" if (has_claim and not has_para) else "spec"
            print(f"[WARN] {fname} 缺 scope，按条目形状推断为 {scope}", file=sys.stderr)
        mono = is_monolingual(data)
        for issue in data.get("issues", []):
            if mono:
                m_total += 1
                itype = issue.get("type") or ""
                if any(k in itype for k in _MONO_OUT_OF_BOUND):
                    m_rejected.append({
                        "agent": fname, "scope": scope,
                        "location": issue_location(issue),
                        "type": itype, "trans_text": issue.get("trans_text", ""),
                        "reason": "M 单语通读报漏译/错译/误译，无原文可证，越界驳回",
                    })
                    continue
            else:
                a_total += 1
            # 非越界 issue 进入去重池
            scope_groups.setdefault(scope, []).append({**issue, "_agent": fname})

    result_groups = {}
    for scope, issues in scope_groups.items():
        # AAT 版：不做跨 agent 去重——重复内容不合并，各自成组（每组单条）。普通版仍走 dedup。
        result_groups[scope] = [{"location": issue_location(i), "reports": [i]} for i in issues]

    # 统计去重省掉的条数
    total_before = sum(len(i) for i in scope_groups.values())
    total_after = sum(len(g) for g in result_groups.values())
    dedup_saved = total_before - total_after

    out = {
        "stats": {
            "a_issues_total": a_total,
            "m_issues_total": m_total,
            "m_rejected": len(m_rejected),
            "groups": total_after,
            "dedup_saved": dedup_saved,
        },
        "m_rejected": m_rejected,
        "groups": result_groups,
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=" * 60)
    print("  merge_issues 完成（M 越界过滤 + 跨 agent 去重）")
    print("=" * 60)
    print(f"  A 路 issue 总数: {a_total}")
    print(f"  M 路 issue 总数: {m_total}（越界驳回 {len(m_rejected)} 条）")
    print(f"  去重后问题组: {total_after}（省掉重复 {dedup_saved} 条）")
    print(f"[INFO] 输出已保存: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""route_weight.py — 六路 agent 的路权重计算与展示门槛标注（v3.4.3 新增）

治的问题
--------
六路（A1/A2 × 说明书/权利要求 + M × 说明书/权利要求，加 C 抽样审计）在报告里被当成**等权**，
于是一路 M 单语通读发现的「中文语体偏好」会和三路互证的实质误译平铺在同一张表里。
2026-09-27 案号 233378 实测：A1/A2 参与时条目达 A/B 级的比例约 55%，M 只有 26%；
且**四类单独发现（M 18 / A1 3 / A2 2 / C 2）最终全部落在 C 级**——即「≥2 路确认」才是 A/B 级的必要条件。

本脚本做三件事（**只算与标，不改级别、不删条目**）
-----------------------------------------------
1. 按 `discovered_by` 算每路的「参与数 / 其中 A/B 级数 / 命中率」——**用本案例实测值**，不套用他案经验值；
2. 给每条 issue 打 `route_class` 与 `weight`：
     main         A1/A2 参与（证据级 2.0）或 C 单独发现（校验级 1.5）→ 进正文
     mono_hint    仅 M 一路发现（提示级 1.0）                         → 降为附录「单语提示」
     mono_dropped 仅 M 一路发现 且 独立复核判「撤销/建议不改」        → 不展示，仅计数
3. 输出统计表与标注后的 issues JSON，供报告生成器直接消费。

用法
----
python3 scripts/route_weight.py \\
    --issues workspace/{案号}/_final_issues_all.json \\
    [--verify workspace/{案号}/_verify_final.json] \\
    -o workspace/{案号}

产出
----
- stdout：markdown 统计表（可直接粘进报告「执行摘要」）
- `_route_weight.json`：per-route 统计 + route_class 分布 + 门槛清单
- `_final_issues_weighted.json`：带 `route_class` / `weight` 的 issues，报告生成器读这份

注意
----
- `discovered_by` 兼容 list / 字符串 / 缺失三种形态；
- 「仅 M 一路发现」判的是**有没有 A1/A2/C**，不是 n_src 的数值——M 单独出现时 n_src 也是 1；
- 权重只是**展示门槛**，不是质量结论：M 是唯一覆盖中文可读性的路，**不得据此删除条目**。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections import Counter

# 路权重：证据级 / 校验级 / 提示级
ROUTE_WEIGHT = {"A1": 2.0, "A2": 2.0, "G": 2.0, "C": 1.5, "M": 1.0}
# 证据级与校验级的路（参与即进正文）
MAIN_ROUTES = {"A1", "A2", "G", "C"}  # G：通用逐段（对照原文），与 A1 同级
# 提示级的路（单独出现则降为附录）
HINT_ROUTES = {"M"}
# 复核判「不成立」的结论词
DROP_VERDICTS = {"撤销", "建议不改", "不改"}
# v4.6.3：只读中文即可确证的病句（缺「中」、句式杂糅）不降为附录（用户要求）
GRAMMAR_RE = re.compile(r"语法|病句|成分残缺|杂糅|不成句|句子不成立|搭配不当|主干断裂")


def routes(issue) -> list[str]:
    """取 issue 的发现路列表。兼容 list / JSON 字符串 / Python 字面量字符串 / 缺失。"""
    v = issue.get("discovered_by")
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return []
        try:
            got = ast.literal_eval(s)
        except (ValueError, SyntaxError):
            return [s]
        if isinstance(got, (list, tuple)):
            return [str(x) for x in got]
        return [str(got)]
    return []


def base_route(name: str) -> str:
    """把 'C-术语注记' / 'C-audit' / 'A1_spec' 归到 'C' / 'A1'。"""
    return str(name).split("-")[0].split("_")[0].strip()


def route_class(issue) -> str:
    """main / mono_hint / mono_dropped。"""
    base = {base_route(x) for x in routes(issue)}
    if base & MAIN_ROUTES:
        return "main"
    if base & HINT_ROUTES and base <= HINT_ROUTES:  # 仅 M 一路；M + 其他任一路 = 有旁证，按正文
        verify = issue.get("verify") or {}
        verdict = str(verify.get("verdict", "")).strip()
        if verdict in DROP_VERDICTS:
            return "mono_dropped"
        if GRAMMAR_RE.search(str(issue.get("type") or "")):
            return "main"
        return "mono_hint"
    return "main"  # 无法识别来源的条目按正文处理，宁可多展示不可漏


def weight(issue) -> float:
    return round(sum(ROUTE_WEIGHT.get(base_route(x), 1.0) for x in routes(issue)), 1)


def route_stats(issues: list[dict]) -> dict:
    """per-route 参与数 / A/B 数 / 命中率 + route_class 分布。"""
    per = {}
    for name in ("A1", "A2", "C", "M"):
        part = [i for i in issues if any(base_route(x) == name for x in routes(i))]
        hi = [i for i in part if str(i.get("level")) in ("A", "B")]
        per[name] = {
            "role": {"A1": "证据级", "A2": "证据级", "C": "校验级", "M": "提示级"}[name],
            "weight": ROUTE_WEIGHT[name],
            "participated": len(part),
            "high_level": len(hi),
            "hit_rate": round(100 * len(hi) / len(part)) if part else None,
        }
    solo = [i for i in issues if len({base_route(x) for x in routes(i)}) == 1]
    solo_stats = {}
    for name in ("A1", "A2", "C", "M"):
        s = [i for i in solo if {base_route(x) for x in routes(i)} == {name}]
        if s:
            solo_stats[name] = {
                "count": len(s),
                "levels": dict(Counter(str(i.get("level")) for i in s)),
            }
    cls = Counter(route_class(i) for i in issues)
    return {
        "total": len(issues),
        "per_route": per,
        "solo_only": solo_stats,
        "route_class": dict(cls),
        "gate": {
            "main": cls.get("main", 0),
            "mono_hint": cls.get("mono_hint", 0),
            "mono_dropped": cls.get("mono_dropped", 0),
        },
    }


def render_md(stats: dict) -> str:
    lines = [
        "| 路 | 角色 | 权重 | 参与 | 其中 A/B | 命中率 | 展示处置 |",
        "|----|------|:--:|:--:|:--:|:--:|------|",
    ]
    disp = {"A1": "参与即进正文", "A2": "参与即进正文", "C": "单独发现进正文",
            "M": "**仅 M 单独发现 → 降为附录**"}
    for name in ("A1", "A2", "C", "M"):
        r = stats["per_route"][name]
        rate = f"{r['hit_rate']}%" if r["hit_rate"] is not None else "—"
        lines.append(f"| {name} | {r['role']} | {r['weight']} | {r['participated']} | "
                     f"{r['high_level']} | {rate} | {disp[name]} |")
    lines.append("")
    lines.append("| 路 | 单独发现的条数 | 最终级别分布 |")
    lines.append("|----|:--:|------|")
    for name in ("M", "A1", "A2", "C"):
        s = stats["solo_only"].get(name)
        if s:
            lv = "、".join(f"{k} {v}" for k, v in sorted(s["levels"].items()))
            lines.append(f"| {name} | {s['count']} | {lv} |")
    g = stats["gate"]
    lines.append("")
    lines.append(f"**展示门槛**：共报 {stats['total']} 条 → 正文 {g['main']} / "
                 f"附录单语提示 {g['mono_hint']} / 不展示 {g['mono_dropped']}")
    return "\n".join(lines)


def load_issues(path: str) -> tuple[list[dict], dict]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return data, {}
    return data.get("issues", []), data


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="六路 agent 路权重计算与展示门槛标注")
    ap.add_argument("--issues", required=True, help="issues JSON（含 discovered_by / level）")
    ap.add_argument("--verify", default=None,
                    help="独立复核结论 JSON（issue_id → {verdict}）；用于区分 mono_hint / mono_dropped")
    ap.add_argument("-o", "--output", default=None, help="输出目录")
    args = ap.parse_args(argv)

    issues, wrapper = load_issues(args.issues)

    if args.verify and os.path.exists(args.verify):
        with open(args.verify, encoding="utf-8") as f:
            verify = json.load(f)
        for it in issues:
            if not it.get("verify"):
                it["verify"] = verify.get(it.get("issue_id"))

    for it in issues:
        it["route_class"] = route_class(it)
        it["weight"] = weight(it)

    stats = route_stats(issues)
    print(render_md(stats))
    missing = [i.get("issue_id") for i in issues if not routes(i)]
    if missing:
        print(f"\n⚠️  {len(missing)} 条缺 discovered_by（已按正文处理）：{missing[:10]}", file=sys.stderr)

    if args.output:
        os.makedirs(args.output, exist_ok=True)
        with open(os.path.join(args.output, "_route_weight.json"), "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=1)
        out = dict(wrapper) if wrapper else {}
        out["issues"] = issues
        out["route_weight"] = stats
        with open(os.path.join(args.output, "_final_issues_weighted.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print(f"\n已写出：_route_weight.json / _final_issues_weighted.json → {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

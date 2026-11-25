#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
专利现有技术检索 · 召回率自测脚本（patent-prior-art-search v1.0.1，自测脚本初版随 v0.2.0 引入）

用途：给定测试集（seed 强对比文件 + 对应检索式），逐条跑 PatSnap 检索，
     检查 seed 是否进入 top N，输出召回率 / 种子命中率 / 各策略命中明细。

依赖：patsnap-search 的 scripts/patsnap.py（通过 subprocess 调用，不重复实现 API 逻辑）。

用法：
  python recall_test.py --tests test-prompts.json [--top 30] [--timeout 120]

测试集格式（JSON）：
{
  "cases": [
    {
      "case_id": "OA-192402",
      "seed_pn": "JP5989172B2",          // 已知强对比文件公开号
      "strategies": [
        {"id": "kw_1",  "query": "(TACD:(髋关节 OR 股骨)) AND (TACD:(定位 OR 对准))"},
        {"id": "cls_1", "query": "IPC:A61B34/20 AND TACD:导航"}
      ]
    }
  ]
}

说明：
- 精确率（top N 中真正强相关的占比）无法自动判定，需 S5 人工精读标注，本脚本不输出。
- seed 匹配采用「归一化对比」（去掉非字母数字字符、统一大写），兼容 PatSnap 返回的
  公开号空格/连字符格式差异（如 "JP 5989172 B2" vs "JP5989172B2"）。
- 单条检索失败（余额不足/超时等）不中断整体，记录错误并继续。
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

PATENT_PY = Path.home() / ".workbuddy" / "skills" / "patsnap-search" / "scripts" / "patsnap.py"
PYTHON = "/Users/work/.workbuddy/binaries/python/envs/default/bin/python"


def normalize(s: str) -> str:
    """归一化公开号：去非字母数字、统一大写。"""
    return "".join(ch for ch in str(s).upper() if ch.isalnum())


def run_search(query: str, top: int, timeout: int):
    """调用 patsnap.py search --json，返回 (公开号列表, 命中总数) 或 (None, 错误信息)。"""
    if not PATENT_PY.exists():
        return None, f"patsnap.py 不存在: {PATENT_PY}"
    cmd = [PYTHON, str(PATENT_PY), "search", query, "--limit", str(top), "--json"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f"超时（>{timeout}s）"
    if r.returncode != 0:
        return None, (r.stderr or r.stdout).strip()[:300]
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError:
        return None, "JSON 解析失败"
    results = data.get("data", {}).get("results", [])
    pns = [normalize(p.get("pn", "")) for p in results]
    total = data.get("data", {}).get("total_search_result_count", 0)
    return (pns, total), None


def load_tests(path: str):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    cases = data.get("cases", [])
    if not cases:
        print("⚠️ 测试集为空：无 cases", file=sys.stderr)
    return cases


def main():
    ap = argparse.ArgumentParser(description="专利现有技术检索召回率自测")
    ap.add_argument("--tests", required=True, help="测试集 JSON 路径")
    ap.add_argument("--top", type=int, default=30, help="检查 seed 是否进 top N（默认30）")
    ap.add_argument("--timeout", type=int, default=120, help="单条检索超时秒数（默认120）")
    args = ap.parse_args()

    cases = load_tests(args.tests)
    seed_norm = normalize  # 别名

    print("=" * 70)
    print(f"召回率自测 | 用例 {len(cases)} 个 | 检查 top {args.top}")
    print("=" * 70)

    case_hit = 0          # seed 命中（至少1条策略命中）的用例数
    strategy_total = 0    # 总策略数
    strategy_hit = 0      # 命中的策略数
    errors = []

    for ci, case in enumerate(cases, 1):
        case_id = case.get("case_id", f"case_{ci}")
        seed = case.get("seed_pn", "")
        seed_key = seed_norm(seed)
        strategies = case.get("strategies", [])
        hit_strategies = []

        for st in strategies:
            sid = st.get("id", "?")
            query = st.get("query", "")
            strategy_total += 1
            (pns, total), err = run_search(query, args.top, args.timeout)
            if err:
                errors.append(f"[{case_id}/{sid}] {err}")
                print(f"\n[{ci}] {case_id} | seed={seed}")
                print(f"    ✗ {sid}: 检索失败 ({err})")
                continue
            hit = seed_key in (pns or [])
            if hit:
                strategy_hit += 1
                hit_strategies.append(sid)
            mark = "✓ 命中" if hit else "✗ 未命中"
            print(f"\n[{ci}] {case_id} | seed={seed}")
            print(f"    {mark}  {sid}  (命中总数={total}, top{args.top}内{'含' if hit else '不含'}seed)")
            print(f"         query: {query[:80]}{'...' if len(query) > 80 else ''}")

        if hit_strategies:
            case_hit += 1
            print(f"    → seed 命中策略: {', '.join(hit_strategies)}")
        else:
            print(f"    → ⚠️ seed 未命中任何策略（需反向拆解补策略）")

    print("\n" + "=" * 70)
    print("汇总报表")
    print("=" * 70)
    recall = case_hit / len(cases) if cases else 0.0
    seed_hit_rate = strategy_hit / strategy_total if strategy_total else 0.0
    print(f"用例数        : {len(cases)}")
    print(f"召回率(案)    : {case_hit}/{len(cases)} = {recall:.1%}   （目标 ≥ 80%）")
    print(f"种子命中率(策): {strategy_hit}/{strategy_total} = {seed_hit_rate:.1%}")
    if errors:
        print(f"\n⚠️ 失败检索 {len(errors)} 条：")
        for e in errors:
            print(f"   - {e}")
    print("\n注：精确率需 S5 人工精读标注，本脚本不输出。")

    # 退出码：召回率低于阈值时返回 1，便于接入 CI
    sys.exit(0 if recall >= 0.8 else 1)


if __name__ == "__main__":
    main()

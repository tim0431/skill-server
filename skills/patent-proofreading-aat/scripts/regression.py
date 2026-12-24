#!/usr/bin/env python3
"""
regression.py — 金标回归自动化 (v3.2.20 新增)

遍历 references/gold-fixtures/fixtures/*.json，对 layer_missed=script 的 fixture
跑对应确定性检测，确认 expected_issue 仍能被检出（防 skill 升级后的 recall 退化）。
这是反幻觉方法论「种子锚定」的 recall 版：verify_src_text 管 precision，金标集管 recall。

支持两类可片段化检测（直接 import 现有脚本的确定性函数，零语义）：
  - num_parity（数字对账）→ deterministic_checks.extract_numbers / extract_cn_numbers
  - jp_chars（日文残留）→ detect_jp_chars.JP2CN 字形映射表

明确不做（需 LLM，本脚本只统计、不判定）：
  - layer_missed ∈ {A, B, briefing} → 需 A agent 审片段，标为「需 LLM 回归」
  - antecedent（引用基础）→ 依赖完整权项 + 引用图，片段无法判定，标为「需完整上下文」

用法：
  python3 regression.py --fixtures references/gold-fixtures/fixtures \
      --log references/gold-fixtures/_regression_log.md
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

# 确定性脚本与 regression.py 同目录，直接 import 其纯函数
sys.path.insert(0, str(Path(__file__).resolve().parent))
from deterministic_checks import extract_numbers, extract_cn_numbers  # noqa: E402
from detect_jp_chars import JP2CN  # noqa: E402


def check_num_parity(src: str, trans: str) -> dict:
    """数字对账：返回 src 有、trans 无的数字多重集（空 = 未命中「漏数字」）。"""
    src_nums = extract_numbers(src) + extract_cn_numbers(src)
    trans_nums = extract_numbers(trans) + extract_cn_numbers(trans)
    return dict(src_nums - trans_nums)


def check_jp_chars(trans: str) -> list:
    """日文残留：返回 trans 中命中的日文专用字形（空 = 未命中）。"""
    return sorted({ch for ch in trans if ch in JP2CN})


def load_fixtures(fixtures_dir: Path) -> list:
    out = []
    if not fixtures_dir.exists():
        return out
    for f in sorted(fixtures_dir.glob("*.json")):
        try:
            out.append((f.name, json.loads(f.read_text(encoding="utf-8"))))
        except (json.JSONDecodeError, OSError) as e:
            print(f"[WARN] 无法解析 {f.name}: {e}", file=sys.stderr)
    return out


def run_script_check(fx: dict):
    """对 layer_missed=script 的 fixture 跑确定性检测，返回 (pass, detail)。

    映射（100% 确定）：
      - 漏译/编号错误/上下标 → num_parity 数字对账
      - 误译/其他            → jp_chars 日文残留
      - 术语不一致/结构错误/引用一致性 → 无片段化检测器，标「需完整上下文」
    """
    etype = (fx.get("expected_issue") or {}).get("type", "")
    src = fx.get("src_text", "")
    trans = fx.get("trans_text", "")

    if etype in ("漏译", "编号错误", "上下标"):
        missing = check_num_parity(src, trans)
        return bool(missing), f"num_parity missing={missing}"
    if etype in ("误译", "其他"):
        hits = check_jp_chars(trans)
        return bool(hits), f"jp_chars hits={hits}"
    return None, f"type={etype} 无片段化检测器（需完整上下文）"


def main():
    ap = argparse.ArgumentParser(description="金标回归自动化 (v3.2.20)")
    ap.add_argument("--fixtures", required=True, help="gold-fixtures/fixtures 目录")
    ap.add_argument("--log", required=True, help="_regression_log.md 路径")
    ap.add_argument("--version", default="", help="当前 skill 版本（写入日志）")
    args = ap.parse_args()

    fx_dir = Path(args.fixtures)
    fixtures = load_fixtures(fx_dir)
    # v4.2.7：金标集是 recall 的唯一证据。「目录不存在」与「目录为空」都报 0 时，
    # 归档/改名/软链失效都会让 CI 绿，检测器退化永远发现不了。0 覆盖不等于通过。
    if not fixtures:
        why = "目录不存在" if not fx_dir.exists() else "目录为空"
        print(f"[FAIL] 金标集{why}: {fx_dir}（0 覆盖不等于通过）", file=sys.stderr)
        return 2

    passed = failed = need_llm = need_ctx = 0
    lines = []
    for name, fx in fixtures:
        layer = fx.get("layer_missed", "")
        if layer == "script":
            result, detail = run_script_check(fx)
            if result is None:
                need_ctx += 1
                lines.append(f"  [需上下文] {name}: {detail}")
            elif result:
                passed += 1
                lines.append(f"  [通过] {name}: {detail}")
            else:
                failed += 1
                lines.append(f"  [失败] {name}: {detail}")
        else:
            need_llm += 1
            lines.append(f"  [需LLM回归] {name}: layer_missed={layer}")

    # 追加回归日志（README 约定：日期/版本/通过数/失败数）
    log_path = Path(args.log)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(f"\n| {date.today()} | {args.version or '-'} | 通过 {passed} | 失败 {failed} | 需LLM {need_llm} | 需上下文 {need_ctx} |\n")
        for line in lines:
            f.write(line + "\n")

    print("=" * 60)
    print("  金标回归完成")
    print("=" * 60)
    print(f"  通过: {passed} | 失败: {failed} | 需LLM回归: {need_llm} | 需完整上下文: {need_ctx}")
    if passed == 0:
        print("  [FAIL] script 层 0 条通过：金标集未覆盖任何可机检项", file=sys.stderr)
    if failed:
        print("  🔴 存在 recall 退化，须修复后再合入")
    else:
        print("  ✅ 无 script 层退化")
    print(f"[INFO] 回归日志已追加: {log_path}")
    return 0 if (failed == 0 and passed > 0) else (1 if failed else 2)


if __name__ == "__main__":
    sys.exit(main())

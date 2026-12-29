#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""合并交付前自检：一次运行引证核验、陈述审计、标点检查与修改防呆，输出统一硬伤清单。

用法：
  python3 run_delivery_checks.py --draft <草稿.md> [--sources <原文目录>] [--claims <修改后权要.md>] [--oa <oa文本.md>] [--outdir <报告目录>]

退出码：0 全部无硬伤；1 存在硬伤（需集中修改 1 轮后复检，最多 2 轮封顶）。
"""
import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _run(label: str, cmd: list[str]) -> tuple[str, int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        out = (p.stdout or "").strip()
        err = (p.stderr or "").strip()
        combined = "\n".join(x for x in (out, err) if x)
        return label, p.returncode, combined
    except Exception as exc:
        return label, 1, f"执行异常: {exc}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="一次运行全部交付前自检脚本")
    ap.add_argument("--draft", required=True, help="待检意见陈述书/草稿文件路径")
    ap.add_argument("--sources", default="", help="原文目录（用于引证核验与陈述审计）")
    ap.add_argument("--claims", default="", help="拟修改权利要求文件路径（可选）")
    ap.add_argument("--oa", default="", help="OA 文本路径（配合 --claims 使用，可选）")
    ap.add_argument("--outdir", default="", help="各分项报告输出目录（可选）")
    args = ap.parse_args(argv)

    draft = Path(args.draft)
    if not draft.is_file():
        print(f"错误：草稿文件不存在：{draft}", file=sys.stderr)
        return 1

    outdir = Path(args.outdir) if args.outdir else draft.parent
    outdir.mkdir(parents=True, exist_ok=True)
    py = sys.executable

    checks: list[tuple[str, list[str]]] = []
    # 1. 标点检查
    punct_script = HERE / "check_punctuation.py"
    if punct_script.is_file():
        checks.append(("标点检查", [py, str(punct_script), str(draft)]))

    # 2. 引证核验 & 陈述审计（需 sources 目录）
    if args.sources and Path(args.sources).is_dir():
        vc = HERE / "verify_citations.py"
        if vc.is_file():
            checks.append(("引证核验", [py, str(vc), "--scan", str(draft), "--src-dir", args.sources]))
        aus = HERE / "audit_statements.py"
        if aus.is_file():
            checks.append(("陈述审计", [py, str(aus), str(draft), "--sources", args.sources]))

    # 3. 权利要求修改防呆
    if args.claims and Path(args.claims).is_file():
        ca = HERE / "check_amendments.py"
        if ca.is_file():
            cmd = [py, str(ca), args.claims]
            if args.oa and Path(args.oa).is_file():
                cmd += ["--oa", args.oa]
            checks.append(("修改防呆", cmd))

    any_fail = False
    summary_lines = ["# 交付前合并自检总报告\n"]
    for label, cmd in checks:
        _, rc, text = _run(label, cmd)
        status = "通过" if rc == 0 else f"发现问题(退出码={rc})"
        if rc != 0:
            any_fail = True
        summary_lines.append(f"## {label}：{status}")
        # Keep output concise so it does not bloat context
        lines = text.splitlines()
        if len(lines) > 60:
            text = "\n".join(lines[:50] + [f"…（省略中间 {len(lines)-55} 行）…"] + lines[-5:])
        summary_lines.append(text or "（无输出）")
        summary_lines.append("")

    report = "\n".join(summary_lines)
    (outdir / "delivery_checks_report.md").write_text(report, encoding="utf-8")
    print(report)
    return 1 if any_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())

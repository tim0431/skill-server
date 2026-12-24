#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_prescan.py —— 六个预扫描脚本一次跑完（替代逐条 run_shell）

为什么：原先 Step 1.5 的六个脚本是六次独立 shell 调用，每次都要一轮模型往返
（每轮重发全部历史，平均 95k tokens）。它们互不依赖、参数高度重合，合并后一次调用即可。

用法：
  python3 run_prescan.py --src 原文_spec.txt --trans 译文_spec.txt \
         --terminology 术语.md --scope spec -o out [--pair ja>zh] [--no-align]

产物（与单独调用各脚本时同名，保持一致）：
  _pre_scan_{scope}.csv / _structure_risks_{scope}.csv / _deterministic_checks_{scope}.csv
  _jp_chars_{scope}.csv / _antecedent_{scope}.csv / _alignment_gaps_{scope}.csv
  _sentence_index_{scope}.csv（align_sentences 的第二产物）
  _prescan_summary.json（本脚本的汇总：每步耗时/退出码/产物是否存在）

约定：
  · 单步失败不中断其它步，最终以「有任一非零退出」为 exit 2（有发现/有失败），全绿 exit 0
  · 默认只输出一行 JSON；加 --verbose 才逐条打印各脚本摘要
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(name, cmd, verbose, timeout=300):
    t0 = time.monotonic()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        rc, out, err = p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        rc, out, err = 124, "", "timeout"
    dt = round(time.monotonic() - t0, 2)
    if verbose or rc not in (0, 2):
        tail = (out or err or "").strip().splitlines()[-2:]
        print("[%s] rc=%d %.2fs %s" % (name, rc, dt, " | ".join(tail)), file=sys.stderr)
    return {"step": name, "rc": rc, "seconds": dt}


def main():
    ap = argparse.ArgumentParser(description="六个预扫描脚本一次跑完")
    ap.add_argument("--src", required=True, help="带【NNNN】段号的原文 txt")
    ap.add_argument("--trans", required=True, help="带【NNNN】段号的译文 txt")
    ap.add_argument("--terminology", default=None, help="内部术语表 .md（缺省时跳过术语相关步骤）")
    ap.add_argument("--scope", default="spec", choices=["spec", "claim", "claims", "full"])
    ap.add_argument("--pair", default="ja>zh")
    ap.add_argument("-o", "--out-dir", required=True)
    ap.add_argument("--no-align", action="store_true", help="跳过句级对齐（OA 模式或不需要句索引时）")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    # v4.8.0：译文段号与原文不是同一套时先重挂（幂等；门户 build_terminology 已跑过则跳过）
    if Path(args.src).name == '原文_spec.txt':
        try:
            sys.path.insert(0, str(HERE))
            import realign_spec_numbering
            realign_spec_numbering.run(Path(args.src).resolve().parent)
        except Exception as exc:
            print('[realign] skipped: %s' % type(exc).__name__, file=sys.stderr)
    sc = "claim" if args.scope == "claims" else args.scope
    _t_start = time.time()
    py = sys.executable
    steps, products = [], {}

    def add(step, files):
        steps.append(step)
        for key, p in files.items():
            products[key] = str(p) if Path(p).exists() else None

    # 1) 句式与冗余
    f = out / ("_pre_scan_%s.csv" % sc)
    steps.append(run("pre_scan", [py, str(HERE / "pre_scan.py"), "--src", args.src,
                                  "--trans", args.trans, "--scope", sc, "-o", str(f),
                                  "--pair", args.pair], args.verbose))
    products["pre_scan"] = str(f) if f.exists() else None

    # 2) 术语审计（译法一致性 + 频次对账，输出到目录）
    if args.terminology:
        try:
            from align_terminology import verify as _verify_terms
            _err = _verify_terms(args.terminology)
        except ImportError:
            _err = None
        if _err:
            sys.exit(_err)
        steps.append(run("check_terms", [py, str(HERE / "check_terms.py"), "--src", args.src,
                                         "--trans", args.trans, "--terminology", args.terminology,
                                         "--scope", sc, "-o", str(out), "--pair", args.pair],
                         args.verbose))
    # 3) 结构风险
    f = out / ("_structure_risks_%s.csv" % sc)
    steps.append(run("structure_risks", [py, str(HERE / "detect_structure_risks.py"),
                                         "--src", args.src, "--scope", sc, "-o", str(f),
                                         "--pair", args.pair], args.verbose))
    products["structure_risks"] = str(f) if f.exists() else None

    # 4) 数字/编号确定性检查
    f = out / ("_deterministic_checks_%s.csv" % sc)
    steps.append(run("deterministic_checks", [py, str(HERE / "deterministic_checks.py"),
                                              "--src", args.src, "--trans", args.trans,
                                              "--scope", sc, "-o", str(f)], args.verbose))
    products["deterministic_checks"] = str(f) if f.exists() else None

    # 5) 日文汉字残留（只看译文）
    f = out / ("_jp_chars_%s.csv" % sc)
    steps.append(run("jp_chars", [py, str(HERE / "detect_jp_chars.py"), "--trans", args.trans,
                                  "--scope", sc, "-o", str(f), "--pair", args.pair], args.verbose))
    products["jp_chars"] = str(f) if f.exists() else None

    # 6) 所述引用基础（只看译文）
    f = out / ("_antecedent_%s.csv" % sc)
    steps.append(run("antecedent", [py, str(HERE / "check_antecedent.py"), "--trans", args.trans,
                                    "--scope", sc, "-o", str(f), "--pair", args.pair], args.verbose))
    products["antecedent"] = str(f) if f.exists() else None

    # 7) 句级对齐 + 句索引
    if not args.no_align:
        f = out / ("_alignment_gaps_%s.csv" % sc)
        idx = out / ("_sentence_index_%s.csv" % sc)
        cmd = [py, str(HERE / "align_sentences.py"), "--src", args.src, "--trans", args.trans,
               "--scope", sc, "-o", str(f), "--index-out", str(idx)]
        if args.terminology:
            cmd += ["--terminology", args.terminology]
        steps.append(run("align_sentences", cmd, args.verbose))
        products["alignment_gaps"] = str(f) if f.exists() else None
        products["sentence_index"] = str(idx) if idx.exists() else None

    # 下游（generate_briefing / diagnose / SKILL.md）读 *_claims.*，子脚本产 *_claim.*：两份都留，免手工改名
    if sc == "claim":
        import shutil
        for _p in list(out.glob("*_claim.*")):
            try:
                if _p.stat().st_mtime >= _t_start - 1:
                    shutil.copyfile(_p, _p.with_name(_p.name.replace("_claim.", "_claims.")))
            except OSError:
                pass
    failed = [s["step"] for s in steps if s["rc"] not in (0, 2)]
    found = [s["step"] for s in steps if s["rc"] == 2]
    summary = {"ok": not failed, "scope": sc, "steps": steps,
               "failed": failed, "with_findings": found,
               "products": products, "seconds": round(sum(s["seconds"] for s in steps), 2)}
    (out / "_prescan_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ok": not failed, "steps": len(steps), "failed": failed,
                      "with_findings": found, "seconds": summary["seconds"],
                      "summary": str(out / "_prescan_summary.json")}, ensure_ascii=False))
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())

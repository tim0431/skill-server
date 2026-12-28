#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_prescan.py —— 预扫描脚本并行一次跑完（替代逐条 run_shell）"""
import argparse
import concurrent.futures as cf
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
    tail = (err or out or "").strip().splitlines()[-2:]
    if verbose or rc not in (0, 2):
        print("[%s] rc=%d %.2fs %s" % (name, rc, dt, " | ".join(tail)), file=sys.stderr)
    res = {"step": name, "rc": rc, "seconds": dt}
    if rc != 0 and tail:
        res["err"] = " | ".join(tail)[:240]
    return res


def main():
    ap = argparse.ArgumentParser(description="预扫描脚本并行一次跑完")
    ap.add_argument("--src", required=True, help="带【NNNN】段号的原文 txt")
    ap.add_argument("--trans", required=True, help="带【NNNN】段号的译文 txt")
    ap.add_argument("--terminology", default=None, help="内部术语表 .md（缺省时跳过术语相关步骤）")
    ap.add_argument("--multi", default=None, help="多译文对照.csv（默认自动查找 references/多译文对照.csv）")
    ap.add_argument("--scope", default="spec", choices=["spec", "claim", "claims", "full"])
    ap.add_argument("--pair", default="ja>zh")
    ap.add_argument("-o", "--out-dir", required=True)
    ap.add_argument("--no-align", action="store_true", help="跳过句级对齐（OA 模式或不需要句索引时）")
    ap.add_argument("--workers", type=int, default=6, help="并行子进程数（默认 6）")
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

    sc = "claims" if args.scope in ("claim", "claims") else args.scope
    py = sys.executable
    multi_path = Path(args.multi) if args.multi else (HERE.parent / "references" / "多译文对照.csv")
    multi_arg = str(multi_path) if multi_path.is_file() else None

    if args.terminology:
        try:
            sys.path.insert(0, str(HERE))
            from align_terminology import verify as _verify_terms
            _err = _verify_terms(args.terminology)
        except ImportError:
            _err = None
        if _err:
            sys.exit(_err)

    jobs, not_applicable = [], []

    # 1) 句式与冗余
    f_pre = out / f"_pre_scan_{sc}.csv"
    jobs.append(("pre_scan", [py, str(HERE / "pre_scan.py"), "--src", args.src,
                              "--trans", args.trans, "--scope", sc, "-o", str(f_pre),
                              "--pair", args.pair], {"pre_scan": f_pre}))

    # 2) 术语审计（译法一致性 + 频次对账，按 scope 后缀落盘不互覆）
    if args.terminology:
        cmd_ct = [py, str(HERE / "check_terms.py"), "--src", args.src,
                  "--trans", args.trans, "--terminology", args.terminology,
                  "--scope", sc, "--suffix", sc, "-o", str(out), "--pair", args.pair]
        if multi_arg:
            cmd_ct += ["--multi", multi_arg]
        jobs.append(("check_terms", cmd_ct, {
            "term_consistency": out / f"_term_consistency_{sc}.csv",
            "term_count_mismatch": out / f"_term_count_mismatch_{sc}.csv",
        }))

    # 3) 结构风险
    f_str = out / f"_structure_risks_{sc}.csv"
    jobs.append(("structure_risks", [py, str(HERE / "detect_structure_risks.py"),
                                     "--src", args.src, "--scope", sc, "-o", str(f_str),
                                     "--pair", args.pair], {"structure_risks": f_str}))

    # 4) 数字/编号确定性检查
    f_det = out / f"_deterministic_checks_{sc}.csv"
    jobs.append(("deterministic_checks", [py, str(HERE / "deterministic_checks.py"),
                                          "--src", args.src, "--trans", args.trans,
                                          "--scope", sc, "-o", str(f_det)],
                 {"deterministic_checks": f_det}))

    # 5) 日文汉字残留
    f_jp = out / f"_jp_chars_{sc}.csv"
    jobs.append(("jp_chars", [py, str(HERE / "detect_jp_chars.py"), "--trans", args.trans,
                              "--scope", sc, "-o", str(f_jp), "--pair", args.pair],
                 {"jp_chars": f_jp}))

    # 6) 所述引用基础（仅 claims/full 适用）
    if sc == "spec":
        not_applicable.append("antecedent")
    else:
        f_ant = out / f"_antecedent_{sc}.csv"
        jobs.append(("antecedent", [py, str(HERE / "check_antecedent.py"), "--trans", args.trans,
                                    "--scope", sc, "-o", str(f_ant), "--pair", args.pair],
                     {"antecedent": f_ant}))

    # 7) 句级对齐 + 句索引
    if not args.no_align:
        f_gap = out / f"_alignment_gaps_{sc}.csv"
        f_idx = out / f"_sentence_index_{sc}.csv"
        cmd_al = [py, str(HERE / "align_sentences.py"), "--src", args.src, "--trans", args.trans,
                  "--scope", sc, "-o", str(f_gap), "--index-out", str(f_idx)]
        if args.terminology:
            cmd_al += ["--terminology", args.terminology]
        jobs.append(("align_sentences", cmd_al, {
            "alignment_gaps": f_gap,
            "sentence_index": f_idx,
        }))

    # 8) 风险段筛选
    f_risk = out / f"_risk_segments_{sc}.json"
    cmd_risk = [py, str(HERE / "risk_segment_selector.py"), "--src", args.src,
                "--trans", args.trans, "--scope", sc, "-o", str(f_risk)]
    if args.terminology:
        cmd_risk += ["--terminology", args.terminology]
    jobs.append(("risk_segments", cmd_risk, {"risk_segments": f_risk}))

    t_wall = time.monotonic()
    max_w = max(1, min(args.workers, len(jobs)))
    steps, products = [], {"antecedent": None} if sc == "spec" else {}
    missing_prod_steps = set()
    with cf.ThreadPoolExecutor(max_workers=max_w) as ex:
        futs = [(ex.submit(run, name, cmd, args.verbose), prods) for name, cmd, prods in jobs]
        for fut, prods in futs:
            res = fut.result()
            steps.append(res)
            any_exists = False
            for k, p in prods.items():
                if p.exists():
                    products[k] = str(p)
                    any_exists = True
                else:
                    products[k] = None
            if prods and not any_exists and res["rc"] != 0:
                missing_prod_steps.add(res["step"])

    failed = [s["step"] for s in steps if s["rc"] not in (0, 2) or s["step"] in missing_prod_steps]
    found = [s["step"] for s in steps if s["rc"] == 2 and s["step"] not in missing_prod_steps]
    summary = {
        "ok": not failed,
        "scope": sc,
        "steps": steps,
        "failed": failed,
        "with_findings": found,
        "not_applicable": not_applicable,
        "products": products,
        "seconds": round(time.monotonic() - t_wall, 2),
        "cpu_seconds": round(sum(s["seconds"] for s in steps), 2),
    }
    sum_scoped = out / f"_prescan_summary_{sc}.json"
    sum_scoped.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "_prescan_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ok": not failed, "scope": sc, "steps": len(steps), "failed": failed,
                      "with_findings": found, "seconds": summary["seconds"],
                      "summary": str(sum_scoped)}, ensure_ascii=False))
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())

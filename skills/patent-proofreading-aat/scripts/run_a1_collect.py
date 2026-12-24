#!/usr/bin/env python3
"""run_a1_collect.py —— A1 回收一条命令（v4.6.4 S3）

批次裁决写完后，主代理只需跑这一条，不要手写脚本拼 agentA1_{scope}_issues.json
（235440 曾用 46 轮手写脚本拼结果）。对每个有 _pair_batch_index_{scope}.json 的 scope：
调用 merge_pair_verdicts.py --require-full；若已有 _cross_para_{scope}.json 则带 --cross 并入。

用法：python3 scripts/run_a1_collect.py -w .   [--scope spec|claims|all]
退出码：任一 scope 缺判（merge_pair_verdicts exit 2）→ 2；其余错误 → 1。
"""
import argparse, json, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-w", "--workspace", default=".")
    ap.add_argument("--scope", default="all", choices=["all", "spec", "claims"])
    ap.add_argument("--verdicts", default="_pair_verdicts")
    a = ap.parse_args()
    ws = Path(a.workspace).resolve()
    scopes = ["spec", "claims"] if a.scope == "all" else [a.scope]
    res, rc = {}, 0
    for sc in scopes:
        idx = ws / f"_pair_batch_index_{sc}.json"
        if not idx.exists():
            res[sc] = "无批次索引，跳过"
            continue
        cmd = [sys.executable, str(HERE / "merge_pair_verdicts.py"), "--index", str(idx),
               "--verdicts", str(ws / a.verdicts), "--src", str(ws / f"原文_{sc}.txt"),
               "--trans", str(ws / f"译文_{sc}.txt"), "--scope", sc, "--require-full", "-o", str(ws)]
        cross = ws / f"_cross_para_{sc}.json"
        if cross.exists():
            cmd += ["--cross", str(cross)]
        p = subprocess.run(cmd, capture_output=True, text=True)
        out = ws / f"agentA1_{sc}_issues.json"
        n = None
        if out.exists():
            try:
                n = len(json.loads(out.read_text(encoding="utf-8")).get("issues") or [])
            except Exception:
                pass
        res[sc] = {"exit": p.returncode, "cross": cross.exists(), "issues": n,
                   "tail": (p.stdout + p.stderr).strip().splitlines()[-4:]}
        if p.returncode:
            rc = max(rc, 2 if p.returncode == 2 else 1)
    print(json.dumps({"ok": rc == 0, "scopes": res}, ensure_ascii=False, indent=1))
    sys.exit(rc)


if __name__ == "__main__":
    main()

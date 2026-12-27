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


def _merge_cross(ws, sc, a1f, cpf):
    """把 _cross_para_{sc}.json 的条目并入门户写出的 agentA1（引文须在所属段落逐字找到，规则同 merge_pair_verdicts --cross）。"""
    import importlib.util as ilu
    sp = ilu.spec_from_file_location("_mpv", str(HERE / "merge_pair_verdicts.py"))
    mpv = ilu.module_from_spec(sp); sp.loader.exec_module(mpv)
    a1 = json.loads(a1f.read_text(encoding="utf-8"))
    if not isinstance(a1, dict) or not isinstance(a1.get("issues"), list):
        return {"ok": False, "error": "agentA1 文件格式不对"}
    units = lambda n: dict(mpv.load_units(ws / n, sc)) if (ws / n).is_file() else {}
    sm, tm = units(f"原文_{sc}.txt"), units(f"译文_{sc}.txt")
    cd = json.loads(cpf.read_text(encoding="utf-8"))
    items = cd.get("issues") if isinstance(cd, dict) else cd
    add, drop = [], 0
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        pno = mpv.as_int(it.get("paragraph") if it.get("paragraph") not in (None, "") else it.get("claim_no"))
        sq, tq = mpv.norm(it.get("src_text")), mpv.norm(it.get("trans_text"))
        ok_s = (not sq) or (len(sq) >= mpv.MIN_QUOTE and sq in mpv.norm(sm.get(pno, "")))
        ok_t = (not tq) or (len(tq) >= mpv.MIN_QUOTE and tq in mpv.norm(tm.get(pno, "")))
        if tq and len(tq) >= mpv.MIN_QUOTE and not ok_t:
            # 两侧段号不同（自动编号/译者并拆段）：译文引文在全文唯一命中即归到该段
            hit = [n for n, t in tm.items() if tq in mpv.norm(t)]
            if len(hit) == 1:
                pno, ok_t = hit[0], True
        if sq and len(sq) >= mpv.MIN_QUOTE and not ok_s:
            ok_s = sq in mpv.norm("".join(sm.values()))
        if pno is None or not (ok_s and ok_t):
            drop += 1
            continue
        typ = str(it.get("type") or "其他").strip()
        rec = {"id": "X%s-%d" % (pno, len(add) + 1), "type": typ,
               "source": it.get("source") or ("original" if "原文" in typ else "translation"),
               "description": str(it.get("description") or it.get("reason") or "").strip(),
               "src_text": it.get("src_text") or "", "trans_text": it.get("trans_text") or "",
               "suggestion": str(it.get("suggestion") or it.get("suggest") or "").strip(),
               "discovered_by": "A1-cross", "scope": sc, "location": pno}
        if it.get("level"):
            rec["level"] = it.get("level")
        rec["claim_no" if sc == "claims" else "paragraph"] = pno
        add.append(rec)
    a1["issues"].extend(add)
    a1["cross_merged"] = {"merged": len(add), "dropped": drop, "file": cpf.name}
    a1f.write_text(json.dumps(a1, ensure_ascii=False, indent=1), encoding="utf-8")
    return dict(a1["cross_merged"], ok=True)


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
        a1f = ws / f"agentA1_{sc}_issues.json"
        vd = ws / a.verdicts
        if a1f.exists() and not any(vd.glob(f"{sc}_p*.json")):
            # 门户 review_paths 直接写 agentA1（不落 _pair_verdicts），跨段条目由 review_cross() 并入
            try:
                merged = json.loads(a1f.read_text(encoding="utf-8")).get("cross_merged")
            except Exception:
                merged = None
            cross = ws / f"_cross_para_{sc}.json"
            if not merged and cross.exists():
                try:
                    merged = _merge_cross(ws, sc, a1f, cross)
                except Exception as e:
                    merged = {"ok": False, "error": str(e)[:200]}
            res[sc] = {"exit": 0, "skipped": "agentA1 已由门户 review_paths 写出，无需回收",
                       "cross_merged": merged or "无 _cross_para_%s.json，没有跨段条目可并入" % sc}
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

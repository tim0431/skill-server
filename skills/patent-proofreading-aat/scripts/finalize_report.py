#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""finalize_report.py（AAT 独立分支版）—— 收尾一次成型：校验 → 复核(--no-dedup) → 排序(--no-dedup) → 报告数据(--no-dedup + aat_segment_map) → HTML → 口径断言

为什么：收尾环节原先由主代理逐步调用，实测 190077 出现两个问题——
  ① `build_review_data.py` 一次任务被调 12 次（改一处重跑一遍，每次 3~8 秒 + 一轮模型往返）
  ② 报告里同时存在 5 个数字（六路共报 / 去重后 / 正文 / 需改 / 单语提示），互相对不上，
     实测曾把「高影响·低确信 2 条」误读成「低影响 2 条」
本脚本把五步串成一条命令，并且**强制核对数字**：对不上就非零退出，不许出报告。

用法：
  python3 finalize_report.py -w workspace/{案号}/ --case-no 190077
  python3 finalize_report.py -w ... --case-no 190077 --allow-violations   # 覆盖率校验失败也继续
  python3 finalize_report.py -w ... --case-no 190077 --skip-coverage      # 跳过覆盖率校验

步骤（任一失败即停止，退出码 2）：
  1 verify_coverage.py -w <ws>           覆盖率校验（--skip-coverage 可跳）
  2 rank_issues.py                        六栏排序 → ranking.md / _ranking.json
  3 build_review_data.py                  → _review_data.json
  4 generate_html_report.py               → <case>-revisions.html
  5 口径断言                              五组数字必须自洽

输出：单行 JSON（含每步耗时、耗时合计、断言结果）。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(name, cmd, timeout=600):
    t0 = time.monotonic()
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    dt = round(time.monotonic() - t0, 1)
    tail = (p.stdout or p.stderr or "").strip().splitlines()
    return {"step": name, "rc": p.returncode, "seconds": dt,
            "out": tail[-1][:300] if tail else "", "err": (p.stderr or "").strip()[-300:]}


def find_one(ws, *names):
    for n in names:
        p = ws / n
        if p.is_file():
            return p
    return None


def count_agent_issues(ws):
    """各路 agent 原始条目数（glob 口径与 verify_coverage 一致）"""
    total, per = 0, {}
    for p in sorted(ws.glob("agent*_issues.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        n = len(d.get("issues") or [])
        per[p.name] = n
        total += n
    return total, per


def main():
    ap = argparse.ArgumentParser(description="收尾一次成型（校验→排序→报告→HTML→断言）")
    ap.add_argument("-w", "--workspace", required=True)
    ap.add_argument("--case-no", required=True)
    ap.add_argument("--skip-coverage", action="store_true")
    ap.add_argument("--allow-violations", action="store_true",
                    help="覆盖率校验不通过也继续出报告（报告中会标注）")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--note", default="", help="报告头部口径说明，原样传给 generate_html_report.py --note")
    args = ap.parse_args()

    ws = Path(args.workspace)
    if not ws.is_dir():
        sys.exit("错误：workspace 不存在 %s" % ws)
    py = sys.executable
    steps, failed = [], []

    # ── 1 覆盖率校验（显式传 -s/-c，避免 totals 为空跳过段覆盖校验）
    if not args.skip_coverage:
        cov_cmd = [py, str(HERE / "verify_coverage.py"), "-w", str(ws)]
        _cs = find_one(ws, "原文_spec.txt", "原文_oa_numbered.txt", "原文_full.txt")
        _cc = find_one(ws, "原文_claims.txt")
        if _cs:
            cov_cmd += ["-s", str(_cs)]
        if _cc:
            cov_cmd += ["-c", str(_cc)]
        r = run("verify_coverage", cov_cmd)
        steps.append(r)
        if r["rc"] != 0 and not args.allow_violations:
            failed.append("verify_coverage")
    # ── 1.5 v4.6.4 B：按标准参数重新回填单源复核结论，重建 _final_issues_reviewed.json。
    # 实测（234572 测试件 909d788b）主代理手写脚本改写了该文件，B 仲裁成立的 55 条只剩 9 条进报告；
    # 标准件（8e3b4f17）重跑结果与原文件一致，故收口时一律以脚本重建的为准。
    _all, _idx = find_one(ws, "_final_issues_all.json"), find_one(ws, "_verify_index.json")
    if _all and _idx:
        cmd = [py, str(HERE / "apply_single_source_review.py"), "--issues", str(_all), "--index", str(_idx)]
        # review_b（门户统一复核）只写 _review_all.json，索引键为 bundle_all
        for k in ("A", "B", "C", "claims", "original", "all"):
            p = ws / f"_review_{k}.json"
            if p.is_file():
                cmd += ["--review", f"{k}={p}"]
        if (ws / "_post_review_patch.json").is_file():
            cmd += ["--patch", str(ws / "_post_review_patch.json")]
        old = ws / "_final_issues_reviewed.json"
        if old.is_file():
            try:
                (ws / "_final_issues_reviewed.agent.json").write_bytes(old.read_bytes())
            except OSError:
                pass
        r = run("reapply_review", cmd + ["-o", str(ws)])
        steps.append(r)
        if r["rc"] != 0:
            failed.append("reapply_review")
        # ── 1.6 打分器 v2 后置二值分栏 + 回填已生成的结构化修订
        _sv2 = HERE / "apply_scorer_v2.py"
        _sv2_m = HERE / "scorer_v2_model.json"
        _rev_p = ws / "_final_issues_reviewed.json"
        if _sv2.is_file() and _rev_p.is_file():
            _sv2_srcs = []
            for _sf in ("原文_spec.txt", "原文_full.txt", "原文_claims.txt"):
                _sp = find_one(ws, _sf)
                if _sp:
                    _sv2_srcs += ["--src", str(_sp)]
            if os.environ.get("PP_SCORER_V2", "0") != "0" and _sv2_m.is_file():
                r_sv2 = run("apply_scorer_v2", [py, str(_sv2), "--issues", str(_rev_p)] + _sv2_srcs)
                steps.append(r_sv2)
                if r_sv2["rc"] != 0:
                    failed.append("apply_scorer_v2")
            else:
                r_ct = run("post_review_guards", [py, str(_sv2), "--issues", str(_rev_p), "--contradictions-only"] + _sv2_srcs)
                steps.append(r_ct)
        _ag_p = ws / "_final_issues_reviewed.agent.json"
        if _rev_p.is_file() and _ag_p.is_file():
            try:
                _ag_doc = json.loads(_ag_p.read_text(encoding="utf-8"))
                _ag_by_id = {
                    str(x.get("id")): x
                    for x in (_ag_doc.get("issues") or [])
                    if isinstance(x, dict) and x.get("id") and x.get("after_text")
                }
                if _ag_by_id:
                    _rv_doc = json.loads(_rev_p.read_text(encoding="utf-8"))
                    _copied = 0
                    for _x in (_rv_doc.get("issues") or []):
                        if not isinstance(_x, dict) or _x.get("after_text"):
                            continue
                        _prev = _ag_by_id.get(str(_x.get("id") or ""))
                        if _prev:
                            for _fk in ("replacements", "after_text", "revision_mode"):
                                if _fk in _prev:
                                    _x[_fk] = _prev[_fk]
                            _copied += 1
                    if _copied:
                        if _sv2.is_file():
                            if str(HERE) not in sys.path:
                                sys.path.insert(0, str(HERE))
                            import apply_scorer_v2 as _sv2_mod
                            _sv2_mod.resolve_contradictions(_rv_doc.get("issues") or [], full_zh=_sv2_mod._load_full_trans(ws))
                            _sv2_mod.dedup_same_revision(_rv_doc.get("issues") or [])
                        _rev_p.write_text(json.dumps(_rv_doc, ensure_ascii=False, indent=1), encoding="utf-8")
            except Exception:
                pass
    # ── 2 排序
    reviewed = None
    for cand in ("_final_issues_reviewed.json", "_final_issues_weighted.json"):
        reviewed = find_one(ws, cand)
        if reviewed:
            break
    if not reviewed:
        sys.exit("错误：找不到 _final_issues_reviewed.json（B 仲裁产物），无法收尾")
    rank_cmd = [py, str(HERE / "rank_issues.py"), "--issues", str(reviewed), "--no-dedup", "-o", str(ws)]
    _rs = find_one(ws, "原文_spec.txt", "原文_full.txt")
    _rc = find_one(ws, "原文_claims.txt")
    if _rs:
        rank_cmd += ["--src-spec", str(_rs)]
    if _rc:
        rank_cmd += ["--src-claims", str(_rc)]
    _b2f = find_one(ws, "_b2_verified.json")
    if _b2f:
        rank_cmd += ["--b2", str(_b2f)]
    r = run("rank_issues", rank_cmd)
    steps.append(r)
    if r["rc"] != 0:
        failed.append("rank_issues")

    # ── 3 报告数据
    # v4.6.14：报告数据必须只含「B 仲裁后」的条目。
    # 原先传的是 agent*_issues.json（各路原始输出，含 B 已驳回的），实测 190077：
    # 各路合计 78 条、B 采纳 72 条，报告却展示了 78 条 —— 等于把驳回的又塞回报告里。
    # 改为把 _final_issues_reviewed.json 按 scope 拆成两份临时文件再交给 build_review_data。
    _all = []
    try:
        _all = json.loads(reviewed.read_text(encoding="utf-8")).get("issues") or []
    except Exception:
        pass
    _by = {"spec": [], "claims": []}
    for it in _all:
        sc = str(it.get("scope") or "spec")
        _by["claims" if sc.startswith("claim") else "spec"].append(it)
    spec_issues, claim_issues = [], []
    for _sc, _lst in _by.items():
        if not _lst:
            continue
        _f = ws / ("_final_%s_for_report.json" % _sc)
        _f.write_text(json.dumps({"agent_role": "final", "scope": _sc, "issues": _lst},
                                 ensure_ascii=False, indent=1), encoding="utf-8")
        (spec_issues if _sc == "spec" else claim_issues).append(str(_f))
    src = find_one(ws, "原文_spec.txt", "原文_full.txt")
    trans = find_one(ws, "译文_spec.txt", "译文_full.txt")
    if not (src and trans):
        # 纯权项案没有说明书：直接用权项文本（build_review_data 的 --src/--trans 必填）
        src, trans = find_one(ws, "原文_claims.txt"), find_one(ws, "译文_claims.txt")
    rd = ws / "_review_data.json"
    cmd = [py, str(HERE / "build_review_data.py"), "--case-no", args.case_no,
           "--no-dedup", "-o", str(rd)]
    if src and trans:
        cmd += ["--src", str(src), "--trans", str(trans)]
    if spec_issues:
        cmd += ["--spec-issues"] + spec_issues
    if claim_issues:
        cmd += ["--claim-issues"] + claim_issues
    for opt, name in (("--cross-consistency", "_cross_consistency.json"),
                      ("--ranking", "_ranking.json"),
                      ("--terminology", "internal_terminology.md")):
        p = find_one(ws, name)
        if p:
            cmd += [opt, str(p)]
    r = run("build_review_data", cmd)
    steps.append(r)
    if r["rc"] != 0 or not rd.is_file():
        failed.append("build_review_data")

    # ── 3.5 AAT 句段映射嵌入报告数据。
    # 门户 _serve_artifact 只放行已登记交付件，aat_segment_map.json 是 .json（非成品扩展名）
    # 会被 404「产物未登记」，插件单独拉不到。把映射嵌进 REVIEW_DATA（报告 HTML 本就交付），
    # 插件解析报告即得 segId 映射，按 para_no/claim_no 直接定位，免文字匹配。
    if rd.is_file():
        mapf = ws / "aat_segment_map.json"
        if mapf.is_file():
            try:
                data = json.loads(rd.read_text(encoding="utf-8"))
                data["aat_segment_map"] = json.loads(mapf.read_text(encoding="utf-8"))
                rd.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            except Exception:
                pass

    # ── 4 HTML（前置校验/构建失败时不写出 HTML 交付件，但继续汇总 undisposed_det 供排障）
    html = ws / ("%s-revisions.html" % args.case_no)
    if rd.is_file() and not failed:
        r = run("generate_html_report", [py, str(HERE / "generate_html_report.py"),
                                         str(rd), "--case-no", args.case_no,
                                         "--output", str(html)]
                    + (["--note", args.note] if args.note else []))
        steps.append(r)
        if r["rc"] != 0:
            failed.append("generate_html_report")

    # ── 5 口径断言：五组数字必须自洽
    agent_total, per_agent = count_agent_issues(ws)
    reviewed_n, platform_only = 0, 0
    try:
        _rv = json.loads(reviewed.read_text(encoding="utf-8")).get("issues") or []
        reviewed_n = len(_rv)
        # review_b 自产的平行句（P）条目不在任何 agent*_issues.json 里，比较「去重后不应变多」时扣掉
        for _it in _rv:
            _d = _it.get("discovered_by")
            _d = [_d] if isinstance(_d, str) else (_d or [])
            if _d and all(str(x).startswith("P") or str(x).upper() == "DET" for x in _d):
                platform_only += 1
    except Exception:
        pass
    rank_n, bucket_sum = None, {}
    rk = find_one(ws, "_ranking.json")
    if rk:
        try:
            d = json.loads(rk.read_text(encoding="utf-8"))
            bucket_sum = d.get("summary") or {}
            rank_n = sum(int(v) for v in bucket_sum.values()) if bucket_sum else None
        except Exception:
            pass
    shown = 0
    if rd.is_file():
        try:
            data = json.loads(rd.read_text(encoding="utf-8"))
            for sec in data.get("sections") or []:
                for key in ("paragraphs", "claims"):
                    for item in sec.get(key) or []:
                        shown += len(item.get("issues") or [])
        except Exception:
            pass

    # 断言：排序总数 ≤ 采纳总数；报告展示数 ≤ 采纳总数；二者与 agent 原始数不要求相等（有去重）
    problems = []
    if rank_n is not None and reviewed_n and rank_n > reviewed_n:
        problems.append("排序总数 %d > 采纳总数 %d" % (rank_n, reviewed_n))
    if shown and reviewed_n and shown > reviewed_n:
        problems.append("报告展示 %d > 采纳总数 %d" % (shown, reviewed_n))
    if agent_total and reviewed_n and reviewed_n - platform_only > agent_total:
        problems.append("采纳 %d（不含平行句 %d）> 各路输出合计 %d（去重后不应变多）"
                        % (reviewed_n - platform_only, platform_only, agent_total))

    undisposed_det = []
    if "verify_coverage" in failed:
        cov_p = ws / "_coverage_verify.json"
        try:
            cov_d = json.loads(cov_p.read_text(encoding="utf-8")) if cov_p.is_file() else {}
        except Exception:
            cov_d = {}
        if any(v.get("violation") == "det_candidates_undisposed" for v in (cov_d.get("violations") or [])):
            import csv as _csv
            recs = set()
            dp = ws / "_det_dispositions.json"
            if dp.is_file():
                try:
                    dd = json.loads(dp.read_text(encoding="utf-8"))
                    for r in (dd if isinstance(dd, list) else dd.get("dispositions") or []):
                        recs.add((str(r.get("scope") or "spec"), str(r.get("location") or ""), str(r.get("check_type") or "")))
                except Exception:
                    pass
            for cf in sorted(ws.glob("_deterministic_checks*.csv")):
                if "_claim." in cf.name and cf.with_name(cf.name.replace("_claim.", "_claims.")).exists():
                    continue
                sc_det = "claims" if re.search(r"_claims?(?:[._~]|$)", cf.name) else "spec"
                try:
                    with open(cf, encoding="utf-8-sig", newline="") as fh:
                        for r in _csv.DictReader(fh):
                            ct = str(r.get("check_type") or "").strip()
                            loc = str(r.get("location") or "").strip()
                            sev_det = str(r.get("severity") or "B").strip().upper()
                            if (ct == "table_gap"
                                    or (ct in ("fullwidth_alnum", "jp_math_symbol", "jp_char_residual",
                                               "jp_kana_residual", "halfwidth_cjk_punct", "pair_symbol", "dup_punct") and sev_det != "C")
                                    or (sc_det, loc, ct) in recs):
                                continue
                            undisposed_det.append({
                                "scope": sc_det, "location": loc, "check_type": ct,
                                "verdict": "驳回", "reason": "",
                                "detail": str(r.get("detail") or r.get("description") or "")[:120],
                            })
                except Exception:
                    pass
    summary = {
        "ok": not failed and not problems,
        "steps": steps,
        "seconds": round(sum(s["seconds"] for s in steps), 1),
        "numbers": {"agent_raw": agent_total, "reviewed": reviewed_n, "parallel_only": platform_only,
                    "ranking": rank_n, "shown_in_report": shown,
                    "buckets": bucket_sum},
        "failed_steps": failed,
        "assert_problems": problems,
        "html": str(html) if html.is_file() else None,
    }
    if undisposed_det:
        summary["undisposed_det_candidates"] = undisposed_det
        summary["det_dispositions_hint"] = "请将上述确定性候选写入 _det_dispositions.json（或成立的写入对应 agent issues）后重跑 finalize_report"
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

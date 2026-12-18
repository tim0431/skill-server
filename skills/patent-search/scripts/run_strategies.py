#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_strategies.py — 试检 + 召回探针执行器（patent-prior-art-search S4 的脚本落地）

对 build_queries.py 产出的策略集机械执行：
1. 逐策略 count（limit=1 取命中总数，不读全文）→ 按 20–200 判定 too_few/ideal/too_many
2. 召回探针：PN:(seed1 OR seed2 ...) AND (<策略式>) → 哪些 seed 被该策略命中
3. 块检索渐进：逐块 count + 渐进组合 count（§5.0）
4. --fetch：对 ideal 策略拉取 top N 题录，供 S5 精读（hits_shown 计入审计）
5. 全部调用计入审计三计数（queries_sent / hits_shown），带速率纪律与失败熔断

用法：
  python run_strategies.py --input strategies.json [--seeds CN115842053A,JP5989172B2]
                           [--fetch] [--top 30] [--audit audit.json] [--results results.json]
"""
import argparse
import json
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from patsnap_common import ApiError, bibliography_batch, call_count, extract_dates, normalize_pubno, search, semantic_search

EXECUTABLE_TYPES = {"keyword", "keyword_balance", "keyword_proximity", "keyword_ja",
                    "classification", "classification_cpc", "classification_jp",
                    "assignee", "inventor", "semantic"}
IDEAL_LO, IDEAL_HI = 20, 200
MAX_PROGRESSIVE_RUNS = 12  # 块组合 count 上限，防积分浪费
RETRY_WAITS = (10, 30)  # v1.2.3：单条检索偶发失败（如供应商非严格成功）自动重试


def search_r(*a, **k):
    last = None
    for w in (0,) + RETRY_WAITS:
        if w:
            time.sleep(w)
        try:
            return search(*a, **k)
        except Exception as e:  # 受控通道抛出的异常类型不固定
            last = e
            print(f"  ⚠️ 检索失败（第 {((0,) + RETRY_WAITS).index(w) + 1} 次）: {e}", file=sys.stderr)
    raise ApiError(str(last))


def verdict(n):
    if n < IDEAL_LO:
        return "too_few"
    if n > IDEAL_HI:
        return "too_many"
    return "ideal"


def main():
    ap = argparse.ArgumentParser(description="试检 + 召回探针执行器（S4）")
    ap.add_argument("--input", required=True, help="build_queries.py 产出的 strategies JSON")
    ap.add_argument("--seeds", default="", help="seed 公开号，逗号分隔")
    ap.add_argument("--fetch", action="store_true", help="对 ideal 策略拉取 top N 题录")
    ap.add_argument("--top", type=int, default=30, help="--fetch 每策略拉取条数")
    ap.add_argument("--audit", help="审计日志输出 JSON")
    ap.add_argument("--results", help="--fetch 题录输出 JSON")
    args = ap.parse_args()

    spec = json.loads(Path(args.input).read_text(encoding="utf-8"))
    seeds = [normalize_pubno(s) for s in (args.seeds or "").split(",") if s.strip()]
    seeds += [normalize_pubno(s) for s in spec.get("seeds", [])]
    seeds = list(dict.fromkeys(seeds))

    # v1.1.2 seed 预检：截止日之后公开的 seed（典型：同族成员）探针必败，
    # 先批量取公开日剔除并显式警告——同族不是现有技术，应走路6 family_expand 而非召回探针
    seeds_post_cutoff = []
    cutoff = (spec.get("cutoff_date") or "").strip()
    if seeds and cutoff:
        cfmt = f"{cutoff[:4]}-{cutoff[4:6]}-{cutoff[6:]}" if len(cutoff) == 8 else cutoff
        try:
            for pn, bd in bibliography_batch(seeds).items():
                pub = extract_dates(bd, pn).get("publication")
                if pub and pub > cfmt:
                    seeds_post_cutoff.append((pn, pub))
        except ApiError:
            pass  # 预检失败不阻断主流程
        if seeds_post_cutoff:
            skip_set = {p for p, _ in seeds_post_cutoff}
            seeds = [s for s in seeds if s not in skip_set]

    audit = {
        "scenario": spec.get("scenario"),
        "cutoff_date": spec.get("cutoff_date"),
        "timestamp": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "strategies": [],
        "blocked_search": {"blocks": [], "progressive": []},
        "seed_probe": {"seeds": seeds, "seed_hit": {}, "missed_seeds": [],
                       "seeds_post_cutoff": [{"pn": p, "pbd": d} for p, d in seeds_post_cutoff]},
        "skipped": [],
        "api_calls": 0, "hits_shown": 0,
    }
    fetched = {}

    try:
        for st in spec.get("strategies", []):
            sid, stype, q = st.get("id"), st.get("type"), st.get("query", "")
            if stype not in EXECUTABLE_TYPES or st.get("status") == "degraded":
                audit["skipped"].append({"id": sid, "reason": st.get("status", "非可执行类型")})
                continue
            if stype == "semantic":
                # P008 语义检索：query 即技术描述文本；不支持布尔组合 → 不做 seed 探针，
                # 以返回条数为 count，无效检索用 cutoff_date 注入 pbd_to 硬约束
                rows = semantic_search(q, limit=args.top,
                                       pbd_to=spec.get("cutoff_date") or None)
                rec = {"id": sid, "route": st.get("route"), "type": stype,
                       "count": len(rows), "verdict": "semantic",
                       "note": "语义检索按相似度降序返回，不做命中数判定与 seed 探针"}
                audit["strategies"].append(rec)
                # 语义路结果本身即精读候选，始终落盘
                fetched[sid] = [{"pn": normalize_pubno(r.get("pn")), "title": r.get("title"),
                                 "relevancy": r.get("relevancy"),
                                 "pbdt": r.get("pbdt"), "apdt": r.get("apdt"),
                                 "assignee": r.get("current_assignee"),
                                 "patent_id": r.get("patent_id")} for r in rows]
                audit["hits_shown"] += len(rows)
                continue
            total, _ = search_r(q, limit=1)
            rec = {"id": sid, "route": st.get("route"), "type": stype,
                   "query": q, "count": total, "verdict": verdict(total)}
            # 召回探针
            if seeds:
                probe_q = f"PN:({' OR '.join(seeds)}) AND ({q})"
                _, hits = search_r(probe_q, limit=50)
                hit_pns = [normalize_pubno(h.get("pn")) for h in hits]
                rec["seeds_hit"] = [s for s in seeds if s in hit_pns]
                for s in rec["seeds_hit"]:
                    audit["seed_probe"]["seed_hit"].setdefault(s, []).append(sid)
            audit["strategies"].append(rec)
            # --fetch：拉取题录供 S5
            if args.fetch and rec["verdict"] in ("ideal", "too_many"):
                _, rows = search_r(q, limit=args.top)
                fetched[sid] = [{"pn": normalize_pubno(r.get("pn")), "title": r.get("title"),
                                 "pbdt": r.get("pbdt"), "apdt": r.get("apdt"),
                                 "assignee": r.get("current_assignee"),
                                 "patent_id": r.get("patent_id")} for r in rows]
                audit["hits_shown"] += len(rows)

        # 块检索渐进（§5.0）：逐块 count + 组合 count
        bs = spec.get("blocked_search") or {}
        runs = 0
        for bl in bs.get("blocks", []):
            if not bl.get("query") or runs >= MAX_PROGRESSIVE_RUNS:
                continue
            runs += 1
            try:
                total, _ = search_r(bl["query"], limit=1)
                audit["blocked_search"]["blocks"].append(
                    {"id": bl["id"], "role": bl.get("role"), "count": total, "query": bl["query"]})
            except Exception as e:
                audit["blocked_search"]["blocks"].append(
                    {"id": bl["id"], "role": bl.get("role"), "count": None,
                     "query": bl["query"], "error": str(e)})
        for q in bs.get("progressive_queries", []):
            if runs >= MAX_PROGRESSIVE_RUNS:
                break
            runs += 1
            try:
                total, _ = search_r(q, limit=1)
                audit["blocked_search"]["progressive"].append(
                    {"query": q, "count": total, "verdict": verdict(total)})
            except Exception as e:
                audit["blocked_search"]["progressive"].append(
                    {"query": q, "count": None, "verdict": "error", "error": str(e)})
        # IPC 反向校准（S1，v1.2.3）：每个初判分类组 AND 主题词取 top20 题录，供 LLM 判定吻合与否
        for cal in spec.get("ipc_calibration", []) or []:
            try:
                total, rows = search_r(cal["query"], limit=20)
                audit.setdefault("ipc_calibration", []).append(
                    {"ipc": cal.get("ipc"), "query": cal["query"], "count": total,
                     "top_titles": [{"pn": normalize_pubno(r.get("pn")), "title": r.get("title")}
                                    for r in (rows or [])]})
                audit["hits_shown"] += len(rows or [])
            except Exception as e:
                audit.setdefault("ipc_calibration", []).append(
                    {"ipc": cal.get("ipc"), "query": cal["query"], "error": str(e)})
    except ApiError as e:
        print(f"中止（按 §4.2 纪律）: {e}", file=sys.stderr)
        audit["aborted"] = str(e)

    audit["api_calls"] = call_count()
    hit_seeds = set(audit["seed_probe"]["seed_hit"].keys())
    audit["seed_probe"]["missed_seeds"] = [s for s in seeds if s not in hit_seeds]

    payload = json.dumps(audit, ensure_ascii=False, indent=2)
    if args.audit:
        Path(args.audit).write_text(payload, encoding="utf-8")
    else:
        print(payload)
    if fetched:
        rp = json.dumps(fetched, ensure_ascii=False, indent=2)
        if args.results:
            Path(args.results).write_text(rp, encoding="utf-8")
        else:
            print(rp)

    # 人读摘要 → stderr
    print(f"\n=== 试检摘要 ===", file=sys.stderr)
    for r in audit["strategies"]:
        print(f"  {r['id']:<10} count={r['count']:<8} {r['verdict']:<9} seeds_hit={r.get('seeds_hit', [])}",
              file=sys.stderr)
    print(f"  跳过 {len(audit['skipped'])} 条（degraded/非可执行）；API 调用 {audit['api_calls']} 次；"
          f"hits_shown {audit['hits_shown']}", file=sys.stderr)
    if seeds_post_cutoff:
        print(f"  ⚠️ seed 预检剔除（公开日晚于截止日，探针必败；同族应走路6 family_expand）: "
              f"{[p for p, _ in seeds_post_cutoff]}", file=sys.stderr)
    if audit["seed_probe"]["missed_seeds"] and any(
            r["type"] != "semantic" for r in audit["strategies"]):
        print(f"  ⚠️ 未命中 seed: {audit['seed_probe']['missed_seeds']} → 须反向拆解补策略（S4 召回探针）",
              file=sys.stderr)


if __name__ == "__main__":
    main()

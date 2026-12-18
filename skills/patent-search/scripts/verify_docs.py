#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_docs.py — 反幻觉文献核实器（patent-prior-art-search，原则 #9 + §5.1 的脚本落地）

职责：把 LLM 打算写进对比文件清单的公开号，机械核实「真实存在 + 四日期」，
产出 verified 清单与 [VERIFY] 清单。LLM 不得绕过本脚本手写公开号/日期。

用法：
  python verify_docs.py CN206012680U CN999999999X [--cutoff 20220624] [--out verified.json] [--json]
  python verify_docs.py --file candidates.txt   # 每行一个公开号

输出 JSON：
{
  "verified":      [{"pubno","title","patent_id","assignee","dates"{四日期},"cutoff_check"}],
  "verify_failed": [{"pubno","reason"}],          # → SKILL.md 的 [VERIFY] 单列
  "stats": {"input","verified","failed","api_calls"}
}
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from patsnap_common import (ApiError, api_request, bibliography_batch, call_count,
                            extract_dates, norm_date, normalize_pubno, search)

CHUNK = 40  # PN OR 每批数量


def batch_existence(pubnos):
    """PN:(a OR b ...) 批量存在性核实。返回 {pn: result_row}。"""
    found = {}
    for i in range(0, len(pubnos), CHUNK):
        chunk = pubnos[i:i + CHUNK]
        q = "PN:(" + " OR ".join(chunk) + ")"
        _, results = search(q, limit=CHUNK)
        for r in results:
            pn = normalize_pubno(r.get("pn"))
            if pn:
                found[pn] = r
    return found


def cutoff_check(dates, cutoff):
    """按 §5.1 判定与截止日关系。cutoff: 'YYYY-MM-DD'。"""
    if not cutoff:
        return None
    pub, fil = dates.get("publication"), dates.get("filing")
    if pub and pub <= cutoff:
        return "prior_art"            # 公开日在截止前 → 现有技术
    if fil and fil <= cutoff and (not pub or pub > cutoff):
        return "E_suspect"            # 申请在先公开在后 → E 类抵触申请嫌疑，需人工核
    return "after_cutoff"             # 晚于截止 → 不构成现有技术


def main():
    ap = argparse.ArgumentParser(description="反幻觉文献核实器：存在性 + 四日期 + 截止日判定")
    ap.add_argument("pubnos", nargs="*", help="公开号列表")
    ap.add_argument("--file", help="公开号清单文件（每行一个，# 开头为注释）")
    ap.add_argument("--cutoff", help="现有技术截止日 YYYYMMDD 或 YYYY-MM-DD（无效=目标专利优先权日）")
    ap.add_argument("--out", help="结果写入 JSON 文件")
    ap.add_argument("--json", action="store_true", help="仅输出 JSON 到 stdout")
    args = ap.parse_args()

    pubnos = [normalize_pubno(p) for p in args.pubnos if p.strip()]
    if args.file:
        for ln in Path(args.file).read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#"):
                pubnos.append(normalize_pubno(ln.split()[0]))
    pubnos = list(dict.fromkeys(pubnos))
    if not pubnos:
        print("错误: 未提供公开号", file=sys.stderr)
        sys.exit(1)
    cutoff = norm_date(args.cutoff) if args.cutoff else None

    try:
        # 1) 存在性（PN OR 批量）
        found = batch_existence(pubnos)
        # 2) 四日期（bibliography 批量，仅对存在的）
        biblio = bibliography_batch(list(found.keys()))
    except ApiError as e:
        print(f"中止: {e}", file=sys.stderr)
        sys.exit(2)

    verified, failed = [], []
    for pn in pubnos:
        row = found.get(pn)
        if not row:
            failed.append({"pubno": pn, "reason": "检索库查无此号（疑似幻觉/拼写错误）"})
            continue
        bd = biblio.get(pn, {})
        dates = extract_dates(bd, pn)
        dates.pop("_kind", None)
        title = row.get("title") or ""
        if bd.get("invention_title"):
            for t in bd["invention_title"]:
                if t.get("lang", "").upper() in ("CN", "ZH", "EN"):
                    title = t.get("text") or title
                    break
        verified.append({
            "pubno": pn,
            "title": title,
            "patent_id": row.get("patent_id") or "",
            "assignee": row.get("current_assignee") or "",
            "dates": dates,
            "cutoff_check": cutoff_check(dates, cutoff),
            "cited_patents": [
                f"{c.get('country', '')}{c.get('doc_number', '')}{'' if c.get('kind') in (None, '', '-') else c.get('kind')}"
                for c in ((bd.get("reference_cited") or {}).get("cited_patents") or [])
                if c.get("doc_number")][:50],
        })

    result = {
        "verified": verified,
        "verify_failed": failed,
        "stats": {"input": len(pubnos), "verified": len(verified),
                  "failed": len(failed), "api_calls": call_count()},
    }
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
    if args.json or not args.out:
        print(payload)
    if not args.json:
        print(f"\n核实 {len(verified)}/{len(pubnos)} 件存在；"
              f"[VERIFY] {len(failed)} 件（不计入正式清单）；API 调用 {call_count()} 次",
              file=sys.stderr)
        for f in failed:
            print(f"  [VERIFY] {f['pubno']}: {f['reason']}", file=sys.stderr)


if __name__ == "__main__":
    main()

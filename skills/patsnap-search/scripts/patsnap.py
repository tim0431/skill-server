#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
智慧芽开放平台专利检索/获取工具
支持：检索、著录项、权利要求、说明书、PDF全文、同族

用法示例:
  python patsnap.py search "TACD: virtual reality" [--offset 0] [--json]
  python patsnap.py search "AN: (Sony OR Panasonic)" --offset 20
  python patsnap.py bibliography <patent_id>
  python patsnap.py claims <patent_id>
  python patsnap.py description <patent_id>
  python patsnap.py pdf <patent_id> [--outdir DIR]
  python patsnap.py family <patent_id>
"""
import argparse
import json
import sys
import time
from pathlib import Path

import requests

SCRIPT_DIR = Path(__file__).parent.absolute()
SKILL_DIR = SCRIPT_DIR.parent
CONFIG_FILE = SKILL_DIR / "config.json"

API_BASE = "https://connect.zhihuiya.com"


def load_config():
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    return cfg.get("api_key"), cfg.get("base_url", API_BASE)


def api_key():
    key, _ = load_config()
    if not key:
        print("错误: config.json 中未配置 api_key", file=sys.stderr)
        sys.exit(1)
    return key


def headers():
    return {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"}


def request(method, url, **kwargs):
    r = requests.request(method, url, headers=headers(), timeout=60, **kwargs)
    try:
        data = r.json()
    except Exception:
        print(f"非JSON响应 HTTP {r.status_code}: {r.text[:500]}", file=sys.stderr)
        sys.exit(1)
    if not data.get("status", False):
        print(f"API错误 error_code={data.get('error_code')}: {data.get('error_msg', '未知错误')}", file=sys.stderr)
        sys.exit(1)
    return data


def cmd_search(args):
    body = {"query_text": args.query_text, "offset": args.offset}
    if args.limit:
        body["limit"] = args.limit
    if args.sort:
        body["sort"] = args.sort
    if args.collapse_type:
        body["collapse_type"] = args.collapse_type
    if args.collapse_by:
        body["collapse_by"] = args.collapse_by
    if args.collapse_order:
        body["collapse_order"] = args.collapse_order
    if args.stemming:
        body["stemming"] = args.stemming
    data = request("POST", f"{API_BASE}/search/patent/query-search-patent/v2", json=body)
    results = data.get("data", {}).get("results", [])
    total = data.get("data", {}).get("total_search_result_count", 0)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(f"命中总数: {total} | 返回 {len(results)} 条")
    for i, p in enumerate(results, 1):
        print(f"\n[{i}] {p.get('pn','')} | {p.get('title','')}")
        print(f"    patent_id: {p.get('patent_id','')}")
        print(f"    申请号: {p.get('apno','')} | 申请日: {p.get('apdt','')} | 公开日: {p.get('pbdt','')}")
        print(f"    申请人: {p.get('current_assignee','')}")
        print(f"    发明人: {p.get('inventor','')}")


def cmd_semantic(args):
    """P008 语义检索相似专利（v2）。2026-09-07 实测已开通。

    参数为一段技术描述文本（建议 >=200 字，如权利要求/交底书段落），
    按相似度降序返回，最多 1000 条。
    """
    body = {"text": args.text, "offset": args.offset, "limit": args.limit or 20}
    if args.relevancy:
        body["relevancy"] = args.relevancy
    if args.apd_from:
        body["apd_from"] = args.apd_from
    if args.apd_to:
        body["apd_to"] = args.apd_to
    if args.pbd_from:
        body["pbd_from"] = args.pbd_from
    if args.pbd_to:
        body["pbd_to"] = args.pbd_to
    if args.country:
        body["country"] = [c.strip() for c in args.country.split(",") if c.strip()]
    if args.field:
        body["field"] = args.field
        body["order"] = args.order
    data = request("POST", f"{API_BASE}/search/patent/semantic-search-patent/v2", json=body)
    results = data.get("data", {}).get("results", [])
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(f"语义检索返回 {len(results)} 条（按相似度降序）")
    for i, p in enumerate(results, 1):
        print(f"\n[{i}] {p.get('pn','')} | {p.get('title','')} | 相关度: {p.get('relevancy','')}")
        print(f"    patent_id: {p.get('patent_id','')}")
        print(f"    申请日: {p.get('apdt','')} | 公开日: {p.get('pbdt','')}")
        print(f"    申请人: {p.get('current_assignee','')}")


def resolve_apno(args):
    """若提供申请号(--apno)，自动用 APN: 检索转成 patent_id。

    规则：取数接口(bibliography/claims/description 等)只认 patent_id / patent_number(公开号)，
    不认申请号。因此传入 --apno 时，先用 APN:(申请号) 检索，命中后用第一条的 patent_id 继续取数。
    """
    apno = getattr(args, "apno", "") or ""
    apno = apno.strip()
    if not apno:
        return
    body = {"query_text": f"APN:({apno})", "offset": 0, "limit": 1}
    data = request("POST", f"{API_BASE}/search/patent/query-search-patent/v2", json=body)
    results = data.get("data", {}).get("results", [])
    if not results:
        print(f"错误: 申请号 {apno} 未检索到任何专利", file=sys.stderr)
        sys.exit(1)
    args.patent_id = results[0].get("patent_id", "")
    print(f"[申请号 {apno}] → 公开号 {results[0].get('pn','')} (patent_id={args.patent_id})")


def _get_patent(args, endpoint, label, post=False, extra_params=None, key="data"):
    """支持 patent_id / patent_number（可逗号分隔批量），GET 或 POST"""
    resolve_apno(args)
    params = {}
    if args.patent_id:
        params["patent_id"] = args.patent_id
    if getattr(args, "patent_number", None):
        params["patent_number"] = args.patent_number
    if extra_params:
        params.update(extra_params)
    if post:
        data = request("POST", f"{API_BASE}/{endpoint}", json=params)
    else:
        data = request("GET", f"{API_BASE}/{endpoint}", params=params)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    payload = json.dumps(data.get(key, []), ensure_ascii=False, indent=2)
    MAX_SHOW = 8000
    print(f"{label}: {args.patent_id or args.patent_number}")
    if len(payload) > MAX_SHOW and not args.full:
        print(payload[:MAX_SHOW])
        print(f"\n⚠️ 输出已截断（共 {len(payload)} 字符，仅显示前 {MAX_SHOW}）")
        print("   用 --full 查看完整内容，或 --json 输出原始 JSON")
    else:
        print(payload)


def cmd_bibliography(args):
    _get_patent(args, "basic-patent-data/bibliography", "著录项 (P012)")


def cmd_claims(args):
    extra = {"replace_by_related": args.replace_by_related} if args.replace_by_related else None
    _get_patent(args, "basic-patent-data/claim-data", "权利要求 (P018)", extra_params=extra)


def cmd_description(args):
    extra = {"replace_by_related": args.replace_by_related} if args.replace_by_related else None
    _get_patent(args, "basic-patent-data/description-data", "说明书全文 (P019)", extra_params=extra)


def cmd_family(args):
    _get_patent(args, "basic-patent-data/patent-family", "同族信息 (P014)")


def cmd_legal_status(args):
    _get_patent(args, "basic-patent-data/legal-status", "法律状态 (P013)")


def cmd_reexamination(args):
    _get_patent(args, "advanced-patent-data/re-examination-and-invalidation", "复审无效 (P027)")


def cmd_fulltext_image(args):
    resolve_apno(args)
    params = {}
    if args.patent_id:
        params["patent_id"] = args.patent_id
    if getattr(args, "patent_number", None):
        params["patent_number"] = args.patent_number
    if args.limit:
        params["limit"] = args.limit
    if args.offset:
        params["offset"] = args.offset
    data = request("POST", f"{API_BASE}/basic-patent-data/fulltext-image", json=params)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(f"全文附图 (P042): {params.get('patent_id') or params.get('patent_number')}")
    payload = json.dumps(data.get("data", {}), ensure_ascii=False, indent=2)
    if len(payload) > 8000 and not args.full:
        print(payload[:8000])
        print(f"\n⚠️ 输出已截断（共 {len(payload)} 字符），用 --full 或 --json 查看完整内容")
    else:
        print(payload)


def cmd_overseas_docs(args):
    resolve_apno(args)
    params = {}
    if args.patent_id:
        params["patent_id"] = args.patent_id
    if getattr(args, "patent_number", None):
        params["patent_number"] = args.patent_number
    # P048 限制：limit 最大 10，超过报 68300004；需要更多时用 offset 自动翻页合并
    wanted = args.limit if args.limit else 10
    page_size = min(wanted, 10)
    offset = args.offset or 0
    merged, meta = [], {}
    while len(merged) < wanted:
        page = dict(params)
        page["limit"] = min(page_size, wanted - len(merged))
        page["offset"] = offset
        data = request("POST", f"{API_BASE}/advanced-patent-data/overseas-patent-documents", json=page)
        d = data.get("data") or {}
        meta = {k: d.get(k) for k in ("apno", "patent_id", "patent_number", "doc_count")}
        batch = d.get("doc_detail") or []
        merged.extend(batch)
        total = d.get("doc_count") or 0
        offset += len(batch)
        if not batch or offset >= total:
            break
        if len(merged) < wanted:
            print(f"⚠️ 翻页拉取中（每页 1 次 P048 调用，按次计费）...", file=sys.stderr)
    data = {"status": True, "error_code": 0,
            "data": {**meta, "doc_detail_count": len(merged), "doc_detail": merged}}
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(f"海外审查文件 (P048): {params.get('patent_id') or params.get('patent_number')}")
    payload = json.dumps(data.get("data", {}), ensure_ascii=False, indent=2)
    if len(payload) > 8000 and not args.full:
        print(payload[:8000])
        print(f"\n⚠️ 输出已截断（共 {len(payload)} 字符），用 --full 或 --json 查看完整内容")
    else:
        print(payload)


def cmd_pdf(args):
    resolve_apno(args)
    params = {}
    if args.patent_id:
        params["patent_id"] = args.patent_id
    if getattr(args, "patent_number", None):
        params["patent_number"] = args.patent_number
    if getattr(args, "replace_by_related", None):
        params["replace_by_related"] = args.replace_by_related
    data = request("GET", f"{API_BASE}/basic-patent-data/pdf-data", params=params)
    entries = data.get("data", [])
    if not entries or "pdf" not in entries[0]:
        print("无PDF数据", file=sys.stderr)
        sys.exit(1)
    pdf_url = entries[0]["pdf"]["path"]
    outdir = Path(args.outdir) if args.outdir else SKILL_DIR / "output"
    outdir.mkdir(parents=True, exist_ok=True)
    fname = args.patent_id or args.patent_number or "patent"
    outfile = outdir / f"{fname}.pdf"
    print(f"下载PDF: {pdf_url[:120]}...")
    r = requests.get(pdf_url, timeout=120)
    r.raise_for_status()
    outfile.write_bytes(r.content)
    print(f"已保存: {outfile} ({len(r.content)} bytes)")


def main():
    parser = argparse.ArgumentParser(description="智慧芽专利 API 工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_search = sub.add_parser("search", help="专利检索 (v2)")
    p_search.add_argument("query_text", help="PatSnap 检索式，如 TACD: virtual reality")
    p_search.add_argument("--offset", type=int, default=0, help="偏移量 (limit+offset<=20000)")
    p_search.add_argument("--limit", type=int, default=0, help="返回条数 (<=1000, 默认20)")
    p_search.add_argument("--sort", action="append", help='排序, 如 {"field":"PBDT_YEARMONTHDAY","order":"desc"}')
    p_search.add_argument("--collapse-type", default="", help="去重: ALL/APNO/DOCDB/INPADOC/EXTEND")
    p_search.add_argument("--collapse-by", default="", help="去重排序字段: APD/PBD/AUTHORITY/SCORE")
    p_search.add_argument("--collapse-order", default="", help="去重排序规则: OLDEST/LATEST")
    p_search.add_argument("--stemming", type=int, choices=[0, 1], help="截词: 1开 0关")
    p_search.add_argument("--json", action="store_true", help="输出原始 JSON")
    p_search.set_defaults(func=cmd_search)

    for name, fn in [
        ("bibliography", cmd_bibliography),
        ("claims", cmd_claims),
        ("description", cmd_description),
        ("family", cmd_family),
        ("legal-status", cmd_legal_status),
        ("reexamination", cmd_reexamination),
        ("fulltext-image", cmd_fulltext_image),
        ("overseas-docs", cmd_overseas_docs),
    ]:
        p = sub.add_parser(name, help=f"获取{name}")
        p.add_argument("patent_id", nargs="?", default="", help="专利id（可逗号分隔批量）")
        p.add_argument("--number", dest="patent_number", default="", help="公开号，如 CN103368229A")
        p.add_argument("--apno", dest="apno", default="", help="申请号，自动检索转 patent_id 后取数")
        if name in ("claims", "description"):
            p.add_argument("--replace-by-related", type=int, choices=[0, 1],
                           help="原文缺失时用同族替代: 1开 0关")
        if name in ("fulltext-image", "overseas-docs"):
            p.add_argument("--limit", type=int, default=0, help="返回条数")
            p.add_argument("--offset", type=int, default=0, help="偏移量")
        p.add_argument("--full", action="store_true", help="输出完整内容（不截断）")
        p.add_argument("--json", action="store_true")
        p.set_defaults(func=fn)

    p_sem = sub.add_parser("semantic", help="P008 语义检索相似专利 (v2)")
    p_sem.add_argument("text", help="技术描述文本（建议 >=200 字）")
    p_sem.add_argument("--offset", type=int, default=0)
    p_sem.add_argument("--limit", type=int, default=20, help="返回条数 (<=1000)")
    p_sem.add_argument("--relevancy", default="", help="相关度阈值，如 50%%")
    p_sem.add_argument("--apd-from", default="", help="申请日起 YYYYMMDD")
    p_sem.add_argument("--apd-to", default="", help="申请日止 YYYYMMDD")
    p_sem.add_argument("--pbd-from", default="", help="公开日起 YYYYMMDD")
    p_sem.add_argument("--pbd-to", default="", help="公开日止 YYYYMMDD（无效检索截止约束）")
    p_sem.add_argument("--country", default="", help="国别种类逗号分隔，如 CNA,CNB,USA")
    p_sem.add_argument("--field", default="", choices=["", "RELEVANCY", "APD", "PBD"], help="排序字段")
    p_sem.add_argument("--order", default="desc", choices=["desc", "asc"])
    p_sem.add_argument("--json", action="store_true")
    p_sem.set_defaults(func=cmd_semantic)

    p_pdf = sub.add_parser("pdf", help="下载PDF全文")
    p_pdf.add_argument("patent_id", nargs="?", default="", help="专利id")
    p_pdf.add_argument("--number", dest="patent_number", default="", help="公开号，如 CN103368229A")
    p_pdf.add_argument("--apno", dest="apno", default="", help="申请号，自动检索转 patent_id 后取数")
    p_pdf.add_argument("--replace-by-related", type=int, choices=[0, 1], help="原文缺失时用同族替代")
    p_pdf.add_argument("--outdir", default="")
    p_pdf.set_defaults(func=cmd_pdf)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

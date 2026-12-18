#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patsnap_fallback.py — 智慧芽 API 兜底路径（J-PlatPat OPD 失败时使用）

功能：
  1. P002 检索：公开号/申请号 → patent_id
  2. P014 同族：列出同族成员（替代 OPD 的 familyInfoTableArea）
  3. P048 海外审查文件：分页拉取文档清单并下载 PDF

实测覆盖率（2026-08-17，13个案例样本）：
  US 100% (3/3) | EP 83% (5/6) | JP 60% (6/10，2022+ 新申请基本为空)

API 坑（已内置处理）：
  - limit 最大 10，超过报 68300004 → 本脚本固定 10 + offset 翻页
  - patent_id 必须是字符串（数组报 20000）
  - 文件下载链接免鉴权，直接 GET
  - P048 不含中国专利

计费（按次）：P002 0.2元 | P014 0.05元 | P048 1元 | 下载免费
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

try:
    import requests
except ImportError:
    sys.exit("缺少 requests：pip install requests")

API_BASE = "https://connect.zhihuiya.com"

# 检索字段语法（2026-09-23 实测）：
#   请求体字段名是 `query_text`（不是 `q`），字段码要带括号。
#   正确：{"query_text": "PN:(CN116825833A)", "offset": 0, "limit": 1}
#   错误：{"q": "PN: CN116825833A"}  → 68300004 请求参数异常
SEARCH_PATH = "/search/patent/query-search-patent/v2"

# API Key 配置：优先本 skill 的 config.json，其次 patsnap-search skill 的
CONFIG_CANDIDATES = [
    Path(__file__).resolve().parent.parent / "config.json",
    Path.home() / ".workbuddy/skills/patsnap-search/config.json",
]

# ---------------------------------------------------------------- 筛选规则
# 默认只下载关键审查文件（通知书+答复+审判），最终处分只报告不下载
KEY_DOC_PATTERNS = {
    "US": [
        r"Non-Final Rejection", r"Final Rejection", r"Restriction Requirement",
        r"Advisory Action", r"Ex Parte Quayle",
        r"Amendment", r"Response After Final", r"Applicant Arguments",
        r"Appeal Brief", r"Examiner's Answer", r"Request for Continued Examination",
    ],
    "JP": [
        r"Notice of Reasons for Refusal", r"Written Opinion", r"Decision of Refusal",
        r"Trial/Appeal", r"Reconsideration Report",
        r"拒絶理由通知書", r"意見書", r"補正書", r"拒絶査定", r"審判請求書", r"審決", r"上申書",
    ],
    "EP": [
        r"European search report", r"European search opinion",
        r"Supplementary European search report", r"Decision to refuse",
        r"Amended claims", r"Amended description", r"Notice of appeal", r"Grounds of appeal",
        r"Invitation to declare maintenance", r"Communication.*examination",
    ],
    "WO": [r"International search report", r"Written opinion", r"preliminary report"],
}
# 最终审查结果（只报告，不下载）
FINAL_OUTCOME_PATTERNS = [
    (r"Notice of Allowance|Issue Notification|eGrant|Patent Issued", "granted"),
    (r"Decision to grant|Intention to grant|intended to grant", "granted"),
    (r"特許査定", "granted"),
    (r"拒絶査定|Decision of Refusal|Decision to refuse|Final Rejection", "rejected"),
    (r"Trial/Appeal Decision|審決", "trial-decision"),
]
# 默认跳过的低价值文件（--all 时也会下载）
SKIP_PATTERNS = [
    r"Acknowledgment Receipt", r"\(Electronic\) Receipt", r"Fee Worksheet",
    r"Information Disclosure Statement", r"Filing Receipt", r"Welcome Letter",
    r"Notice of Publication", r"Bibliographic data", r"Index of Claims",
    r"^Claims$", r"Scope of Claims", r"search strategy", r"Search Strategy",
    r"List of [Rr]eferences", r"Attached document", r"Letter accompanying",
    r"translation of", r"Text intended for grant", r"Placeholder",
    r"Amendments received before examination", r"Information on Search",
]


def load_api_key() -> str:
    # 门户任务：父进程把凭据放在任务级 PATSNAP_CONFIG 文件与 PATSNAP_API_KEY 环境变量里
    key = os.environ.get("PATSNAP_API_KEY", "").strip()
    if key:
        return key
    candidates = list(CONFIG_CANDIDATES)
    if os.environ.get("PATSNAP_CONFIG"):
        candidates.insert(0, Path(os.environ["PATSNAP_CONFIG"]))
    for p in candidates:
        if p.exists():
            try:
                key = json.loads(p.read_text(encoding="utf-8")).get("api_key", "").strip()
                if key:
                    return key
            except Exception:
                continue
    sys.exit("未找到 API Key：请在 patsnap-search skill 的 config.json 中配置 api_key")


class PatsnapClient:
    def __init__(self, api_key: str):
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        })
        self.cost_calls = {"P002": 0, "P014": 0, "P048": 0}

    def _post(self, path: str, payload: dict, tag: str) -> dict:
        resp = self.session.post(f"{API_BASE}{path}", json=payload, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        self.cost_calls[tag] = self.cost_calls.get(tag, 0) + 1
        if not data.get("status"):
            code = data.get("error_code")
            msg = data.get("error_msg", "")
            raise RuntimeError(f"API错误 error_code={code}: {msg}")
        return data.get("data") or {}

    def _search(self, query_text: str, limit: int = 5) -> list:
        data = self._post(SEARCH_PATH,
                          {"query_text": query_text, "offset": 0, "limit": limit}, "P002")
        return data.get("results") or []

    def resolve_patent(self, number: str) -> dict:
        """公开号 → {patent_id, pn, apno, title, authority}"""
        results = self._search(f"PN:({number})", 1)
        if not results:
            raise RuntimeError(f"智慧芽未检索到 {number}")
        return results[0]

    def resolve_by_apno(self, apno: str, limit: int = 10) -> list:
        """申请号 → 候选公开号列表 [{patent_id, pn, apno, authority, title, apdt, pbdt}]

        注意：一个申请号可能对应多个公开号（公开文本 + 授权文本），
        例如 US17/903823 → US20230031686A1 与 US12550347B2，故返回列表由调用方挑选。
        """
        return self._search(f"APN:({apno})", limit)

    def family(self, number: str) -> list:
        """P014 同族成员 [{country, doc_number, kind}]"""
        data = self._post("/basic-patent-data/patent-family",
                          {"patent_number": number}, "P014")

        members = []

        def walk(o):
            if isinstance(o, dict):
                if "country" in o and "doc_number" in o:
                    members.append({
                        "country": o["country"],
                        "doc_number": o["doc_number"],
                        "kind": o.get("kind", ""),
                    })
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(data)
        seen, uniq = set(), []
        for m in members:
            k = (m["country"], m["doc_number"], m["kind"])
            if k not in seen:
                seen.add(k)
                uniq.append(m)
        return uniq

    def overseas_docs(self, patent_id: str) -> tuple:
        """P048 分页拉取全部审查文件。返回 (meta, docs)"""
        docs, meta = [], {}
        offset = 0
        while True:
            data = self._post("/advanced-patent-data/overseas-patent-documents",
                              {"patent_id": patent_id, "limit": 10, "offset": offset}, "P048")
            meta = {k: data.get(k) for k in ("apno", "patent_number", "doc_count")}
            batch = data.get("doc_detail") or []
            docs.extend(batch)
            total = data.get("doc_count") or 0
            offset += len(batch)
            if not batch or offset >= total:
                break
            time.sleep(0.5)
        return meta, docs


def detect_country(number: str) -> str:
    m = re.match(r"^([A-Z]{2})", number.strip().upper())
    return m.group(1) if m else ""


def is_key_doc(description: str, country: str) -> bool:
    patterns = KEY_DOC_PATTERNS.get(country, [])
    # 未列出的国别：匹配所有国别的关键词
    if not patterns:
        patterns = [p for ps in KEY_DOC_PATTERNS.values() for p in ps]
    return any(re.search(p, description, re.IGNORECASE) for p in patterns)


def should_skip(description: str) -> bool:
    return any(re.search(p, description, re.IGNORECASE) for p in SKIP_PATTERNS)


def detect_final_outcome(description: str):
    for pat, status in FINAL_OUTCOME_PATTERNS:
        if re.search(pat, description, re.IGNORECASE):
            return status
    return None


def safe_filename(country: str, date, description: str) -> str:
    desc = re.sub(r"[\\/:*?\"<>|]", "", description).strip()
    desc = re.sub(r"\s+", "_", desc)[:80]
    return f"{country}_{date}_{desc}.pdf" if country else f"{date}_{desc}.pdf"


def download_file(url: str, dest: Path, retries: int = 2) -> bool:
    for attempt in range(retries + 1):
        try:
            with requests.get(url, stream=True, timeout=120) as r:
                r.raise_for_status()
                dest.write_bytes(r.content)
            return True
        except Exception:
            if attempt < retries:
                time.sleep(2)
    return False


def main():
    ap = argparse.ArgumentParser(
        description="智慧芽 API 兜底路径：OPD 失败时查询/下载海外审查文件")
    ap.add_argument("--number", default="",
                    help="公开号（带国别前缀，如 US20240176972A1 / JP2018522564A5）")
    ap.add_argument("--apno", default="",
                    help="申请号（如 CN202280035896A / US17903823）：走 P002 APN 检索换公开号")
    ap.add_argument("--resolve-only", action="store_true",
                    help="只做申请号→公开号解析，输出候选列表 JSON（不下载）")
    ap.add_argument("--output", required=True, help="输出目录")
    ap.add_argument("--family", action="store_true",
                    help="同时输出 P014 同族成员列表")
    ap.add_argument("--all", action="store_true",
                    help="下载全部文件（默认只下载关键审查文件）")
    ap.add_argument("--list-only", action="store_true",
                    help="只列出文档清单，不下载（dry-run）")
    ap.add_argument("--json", action="store_true", help="输出原始 JSON")
    args = ap.parse_args()
    if not args.number and not args.apno:
        ap.error("--number 或 --apno 至少给一个")

    # 申请号 → 公开号（v2.4.3）：CN 申请号在 OPD 无法直接照会时先换公开号
    if args.apno or args.resolve_only:
        apno = (args.apno or args.number).strip().upper().replace(" ", "")
        client = PatsnapClient(load_api_key())
        cands = client.resolve_by_apno(apno, 10)
        out = [{
            "apno": c.get("apno") or apno,
            "pn": c.get("pn") or "",
            "authority": c.get("authority") or "",
            "title": (c.get("title") or "")[:80],
            "apdt": c.get("apdt") or "",
            "pbdt": c.get("pbdt") or "",
        } for c in cands]
        payload = {"ok": bool(out), "query": apno, "count": len(out), "candidates": out}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if args.output:
            outdir = Path(args.output)
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "patsnap_resolve.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        if not out:
            sys.exit(1)
        return

    number = args.number.strip().upper().replace(" ", "").replace("-", "")
    country = detect_country(number)
    if country == "CN":
        sys.exit("P048 不支持中国专利，请改用 CNIPA 或其他渠道")
    outdir = Path(args.output)
    outdir.mkdir(parents=True, exist_ok=True)

    client = PatsnapClient(load_api_key())

    # Step 1: 解析 patent_id
    print(f"[1/4] 检索 {number} ...", file=sys.stderr)
    info = client.resolve_patent(number)
    patent_id = info["patent_id"]
    print(f"      patent_id={patent_id} | {info.get('pn')} | {info.get('title', '')[:40]}",
          file=sys.stderr)

    # Step 2: 同族（可选）
    family_members = []
    if args.family:
        print("[2/4] 查询同族 ...", file=sys.stderr)
        family_members = client.family(number)
        by_country = {}
        for m in family_members:
            by_country.setdefault(m["country"], []).append(f"{m['doc_number']}{m['kind']}")
        for c, nums in sorted(by_country.items()):
            print(f"      {c}: {', '.join(nums)}", file=sys.stderr)
    else:
        print("[2/4] 跳过同族查询（--family 开启）", file=sys.stderr)

    # Step 3: 拉取审查文件清单
    print("[3/4] 拉取海外审查文件清单 ...", file=sys.stderr)
    meta, docs = client.overseas_docs(patent_id)
    total = meta.get("doc_count") or len(docs)
    print(f"      共 {total} 件文档", file=sys.stderr)

    if not docs:
        print(f"\n{number} 在智慧芽 P048 中无审查文件数据。")
        print("提示：JP 2022 年以后的新申请覆盖较差，建议回落 J-PlatPat OPD。")
        report = {"number": number, "patent_id": patent_id, "doc_count": 0,
                  "family": family_members, "downloaded": [], "finalOutcomes": {},
                  "cost_calls": client.cost_calls}
        (outdir / "download_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return

    # 筛选
    final_outcomes = {}
    to_download, skipped = [], []
    for d in docs:
        desc = d.get("description", "")
        date = d.get("date", "")
        outcome = detect_final_outcome(desc)
        if outcome:
            # 拒絶査定/Final Rejection 既是关键文件也是结果 → 下载且记录
            final_outcomes[country] = {"status": outcome, "label": desc, "date": date}
        if args.all:
            to_download.append(d)
        elif is_key_doc(desc, country) and not should_skip(desc):
            to_download.append(d)
        else:
            skipped.append(d)

    print(f"      筛选后下载 {len(to_download)} 件，跳过 {len(skipped)} 件", file=sys.stderr)

    # 文档清单
    list_lines = [f"{d.get('date', '')}  {d.get('description', '')}" for d in docs]
    (outdir / "document_list.txt").write_text("\n".join(list_lines), encoding="utf-8")

    if args.json:
        print(json.dumps({"meta": meta, "docs": docs}, ensure_ascii=False, indent=2))

    # Step 4: 下载
    downloaded, failed = [], []
    if args.list_only:
        print("[4/4] --list-only，跳过下载", file=sys.stderr)
    else:
        print(f"[4/4] 下载 {len(to_download)} 件 ...", file=sys.stderr)
        for i, d in enumerate(to_download, 1):
            fname = safe_filename(country, d.get("date", ""), d.get("description", ""))
            dest = outdir / fname
            ok = download_file(d.get("path", ""), dest)
            (downloaded if ok else failed).append(fname)
            print(f"      [{i}/{len(to_download)}] {'OK' if ok else 'FAIL'} {fname}",
                  file=sys.stderr)
            time.sleep(0.5)

    # 报告
    report = {
        "number": number,
        "patent_id": patent_id,
        "apno": meta.get("apno", ""),
        "source": "patsnap P048 (fallback)",
        "doc_count": total,
        "filtered_count": len(to_download),
        "downloaded": downloaded,
        "failed": failed,
        "family": family_members,
        "finalOutcomes": final_outcomes,
        "cost_calls": client.cost_calls,
    }
    (outdir / "download_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n完成：{len(downloaded)} 件已下载到 {outdir}"
          + (f"，{len(failed)} 件失败" if failed else ""))
    if final_outcomes:
        for c, o in final_outcomes.items():
            print(f"最终处分 [{c}]: {o['label']} ({o['date']}) → {o['status']}")
    if not args.all and len(downloaded) <= 3 and total >= len(downloaded) * 3:
        print(f"\n⚠️ 提示：该案共 {total} 件文档，按默认规则只筛出 {len(to_download)} 件。"
              f"如需完整审查经过，请加 --all 重新下载。")


if __name__ == "__main__":
    main()

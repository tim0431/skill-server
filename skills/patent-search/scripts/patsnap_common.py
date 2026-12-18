#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patent-prior-art-search 脚本共用层：API 调用 + 速率纪律 + 日期工具。

纪律（与 SKILL.md §4.2 一致）：
- 同一数据源请求间隔 >= 1 秒（API_CALL_INTERVAL）
- 单次失败等 3 秒重试一次；连续 3 次失败抛异常中止（禁止静默继续）
- 每次调用计入 call_count（供审计三计数）
"""
import json
import sys
import time
from pathlib import Path

import requests

CONFIG_FILE = Path.home() / ".workbuddy/skills/patsnap-search/config.json"
API_BASE = "https://connect.zhihuiya.com"
API_CALL_INTERVAL = 1.0
RETRY_WAIT = 3.0
MAX_CONSECUTIVE_FAILURES = 3

_call_count = 0
_consecutive_failures = 0
_last_call_ts = 0.0


class ApiError(Exception):
    pass


def call_count():
    return _call_count


def _load_key():
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"错误: 无法读取 {CONFIG_FILE}: {e}", file=sys.stderr)
        sys.exit(1)
    key = cfg.get("api_key")
    if not key:
        print("错误: config.json 中未配置 api_key", file=sys.stderr)
        sys.exit(1)
    return key


def _headers():
    return {"Authorization": f"Bearer {_load_key()}", "Content-Type": "application/json"}


def api_request(method, path, **kwargs):
    """带速率纪律与失败熔断的 API 调用。返回 data 字段（已校验 status=True）。"""
    global _call_count, _consecutive_failures, _last_call_ts
    url = f"{API_BASE}/{path}"
    for attempt in (1, 2):
        # 速率：距上次调用至少 API_CALL_INTERVAL 秒
        wait = API_CALL_INTERVAL - (time.time() - _last_call_ts)
        if wait > 0:
            time.sleep(wait)
        _last_call_ts = time.time()
        _call_count += 1
        try:
            r = requests.request(method, url, headers=_headers(), timeout=60, **kwargs)
            data = r.json()
        except Exception as e:
            if attempt == 1:
                time.sleep(RETRY_WAIT)
                continue
            _register_failure(f"请求失败 {path}: {e}")
        if data.get("status", False):
            _consecutive_failures = 0
            return data.get("data")
        err = f"error_code={data.get('error_code')}: {data.get('error_msg', '未知错误')}"
        if attempt == 1:
            time.sleep(RETRY_WAIT)
            continue
        _register_failure(f"API错误 {path} {err}")
    return None  # 不会到达


def _register_failure(msg):
    global _consecutive_failures
    _consecutive_failures += 1
    if _consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
        print(f"连续 {MAX_CONSECUTIVE_FAILURES} 次失败，停止执行。最后错误: {msg}", file=sys.stderr)
        raise ApiError(msg)
    print(f"⚠️ 调用失败（{_consecutive_failures}/{MAX_CONSECUTIVE_FAILURES}）: {msg}", file=sys.stderr)
    raise ApiError(msg)


def search(query_text, limit=1, offset=0, stemming=None):
    """检索，返回 (total_count, results_list)。"""
    body = {"query_text": query_text, "offset": offset, "limit": limit}
    if stemming is not None:
        body["stemming"] = stemming
    data = api_request("POST", "search/patent/query-search-patent/v2", json=body) or {}
    return data.get("total_search_result_count", 0), data.get("results", [])


def semantic_search(text, limit=20, offset=0, pbd_from=None, pbd_to=None,
                    apd_from=None, apd_to=None, relevancy=None):
    """P008 语义检索相似专利（v2，2026-09-07 实测已开通）。

    返回 results 列表，每条含 pn/title/relevancy/patent_id/apdt/pbdt 等，
    按相似度降序，最多 1000 条。无效检索用 pbd_to 注入优先权日截止约束。
    """
    body = {"text": text, "offset": offset, "limit": limit}
    if pbd_from:
        body["pbd_from"] = pbd_from
    if pbd_to:
        body["pbd_to"] = pbd_to
    if apd_from:
        body["apd_from"] = apd_from
    if apd_to:
        body["apd_to"] = apd_to
    if relevancy:
        body["relevancy"] = relevancy
    data = api_request("POST", "search/patent/semantic-search-patent/v2", json=body) or {}
    return data.get("results", [])


def bibliography_batch(pubnos):
    """批量著录项（逗号分隔，每批建议 <=20）。返回 {pn: bibliographic_data}。"""
    if not pubnos:
        return {}
    data = api_request("GET", "basic-patent-data/bibliography",
                       params={"patent_number": ",".join(pubnos)}) or []
    out = {}
    for entry in data:
        pn = (entry.get("pn") or "").upper()
        if pn:
            out[pn] = entry.get("bibliographic_data") or {}
    return out


def family(seed_pn):
    """同族，返回 [{country, doc_number, kind, sequence}]（simple_family）。"""
    data = api_request("GET", "basic-patent-data/patent-family",
                       params={"patent_number": seed_pn}) or []
    if not data:
        return []
    pf = (data[0] or {}).get("patent_family") or {}
    return pf.get("simple_family") or []


def legal_status(pubno):
    data = api_request("GET", "basic-patent-data/legal-status",
                       params={"patent_number": pubno}) or []
    return data


# ---------- 日期工具 ----------

def norm_date(v):
    """20230324 / '2023-03-24' / None → 'YYYY-MM-DD' 或 None。"""
    if v in (None, "", 0):
        return None
    s = str(v).strip()
    if "-" in s:
        return s[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s


def extract_dates(bd, pn=""):
    """从 bibliographic_data 提取四日期。grant 按文献种类推断（授权/实用新型种类→公开日即授权日）。"""
    pub_ref = bd.get("publication_reference") or {}
    app_ref = bd.get("application_reference") or {}
    prios = bd.get("priority_claims") or []
    prio_dates = [norm_date(p.get("date")) for p in prios if p.get("date")]
    kind = (pub_ref.get("kind") or "").upper()
    pub_date = norm_date(pub_ref.get("date"))
    grant_kinds = {"B", "B1", "B2", "B8", "B9", "C", "U", "Y", "G", "S"}
    grant = pub_date if kind in grant_kinds else None
    return {
        "priority": min(prio_dates) if prio_dates else None,
        "filing": norm_date(app_ref.get("date")),
        "publication": pub_date,
        "grant": grant,
        "_kind": kind,
    }


def compose_pn(country, doc_number, kind):
    """country+doc_number+kind → 公开号。
    美国申请公开（2001 年起，A1/A2/A9）是「年 4 位 + 序列 7 位」共 11 位，接口有时给成年+6 位，在年份后补 0；
    2001 年前的美国授权专利种类代码也是 A，但号码就是 7 位（如 US4980239A），不能补零。"""
    c = (country or "").upper()
    n = str(doc_number or "").strip()
    k = (kind or "").upper()
    if c == "US" and k[:1] == "A" and n.isdigit() and len(n) == 10 and n[:2] in ("20", "19"):
        n = n[:4] + "0" + n[4:]
    return f"{c}{n}{k}"


def normalize_pubno(p):
    return "".join(str(p or "").upper().split())

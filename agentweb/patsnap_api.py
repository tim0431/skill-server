"""固定智慧芽 API 核心；仅由持有密钥的父进程 broker 调用。

broker 必须先 validate_request(sid, request)，绑定 fingerprint 与用户确认，
再对同一份规范请求 execute；本模块不加载密钥、不落盘、不记录网络响应。
pdf_bytes 是仅供父进程消费的二进制字段，不得放入 JSON 元数据或技能消息。
"""

import datetime
import hashlib
import json
import math
import re
import urllib.parse

import cited_worker as transport

__all__ = ["validate_request", "fingerprint", "question", "execute"]

_MAX_JSON = 2 * 1024 * 1024
_MAX_PDF = 25 * 1024 * 1024
_FULL_SKILLS = frozenset({"patsnap-search", "patent-search",
                             "patent-wo-fulltext-export",  # 2026-11-27：WO 全文导出需按号 search + claims/description
                             "patent-office-action"})  # 2026-12-15：OA 需按申请号查公开号、补检对比文件
_DETAIL_SKILLS = frozenset({
    "patent-family-search",
    "patent-family-claim-translation", "patent-cited-docs-patsnap",
})
# 2026-11-28：同族检索输入申请号时须先换成公开号，只放行 APN:(申请号) 检索。
_APN_SEARCH_SKILLS = frozenset({"patent-family-search"})
_APN_ONLY = re.compile(r"APN:\([0-9A-Za-z]+\)")
_ENDPOINTS = {
    "search": ("POST", "/search/patent/query-search-patent/v2"),
    "semantic": ("POST", "/search/patent/semantic-search-patent/v2"),
    "simple_bibliography": ("GET", "/basic-patent-data/simple-bibliography"),
    "bibliography": ("GET", "/basic-patent-data/bibliography"),
    "claims": ("GET", "/basic-patent-data/claim-data"),
    "description": ("GET", "/basic-patent-data/description-data"),
    "family": ("GET", "/basic-patent-data/patent-family"),
    "pdf": ("GET", "/basic-patent-data/pdf-data"),
    "legal_status": ("GET", "/basic-patent-data/legal-status"),
}
_LABELS = {
    "search": "专利表达式检索", "semantic": "专利语义检索",
    "simple_bibliography": "简要著录信息", "bibliography": "完整著录信息",
    "claims": "权利要求", "description": "说明书", "family": "同族信息",
    "pdf": "专利 PDF", "legal_status": "法律状态",
}
_ERRORS = {
    "SKILL": "技能无权使用此智慧芽操作",
    "REQUEST": "智慧芽请求结构或参数无效",
    "PN": "公开号无效；详情接口只接受带种类代码的公开号，申请号请先用 search 的 APN:(申请号) 查出公开号",
    "KEY": "父进程智慧芽密钥缺失或格式无效",
    "TRANSPORT": "智慧芽网络调用失败，地址、响应正文和凭据已隐藏",
    "JSON": "智慧芽响应不是有效的限长 JSON",
    "PROVIDER": "智慧芽接口未返回严格成功状态，请核查套餐、权限或服务状态",
    "DATA": "智慧芽响应数据结构无效，未交付未经核验的数据",
    "IDENTITY": "智慧芽返回公开号错配或替代文献，已拒绝交付",
    "EXACT": "精确公开号检索返回非空数据，但没有同号结果，已拒绝交付",
    "PDF_PATH": "同号 PDF 响应缺少唯一安全下载地址，已拒绝下载",
    "PDF": "下载内容不是符合大小及文件头要求的 PDF",
    "EXECUTION": "智慧芽执行失败，未经核验的数据未交付",
}
_COLLAPSE = frozenset({"ALL", "APNO", "DOCDB", "INPADOC", "EXTEND"})
_DATES = frozenset({"pbd_to", "apd_to", "apd_from", "pbd_from"})
_RELATED_OPS = frozenset({"claims", "description", "pdf"})
# 申请号检索（2026-11-22）：智慧芽 AP 字段支持申请号，此前只放行公开号是门户自己的限制。
# 只识别明确的申请号写法，避免把「不带种类代码的公开号」误当申请号。
_APN_PATTERNS = (
    re.compile(r"^\s*AP(?:NO|N)?\s*[:=]\s*(.+?)\s*$", re.I),
    re.compile(r"^\s*([0-9]{8,12})\s*\.\s*[0-9Xx]\s*$"),
    re.compile(r"^\s*([A-Za-z]{2})\s*([0-9]{4})\s*-?\s*([0-9]{6})\s*$"),
    re.compile(r"^\s*([0-9]{4})\s*-\s*([0-9]{6})\s*$"),
    # 2026-11-25 补：纯数字申请号（10~13 位）与「国别码+纯数字」。
    # 原先 12 位纯数字（如 202310946638）四个模式全不匹配 → 被当成公开号去查 PN，
    # 必然 0 条；用户以为「纯数字就能查到」，实际根本没走申请号字段。
    re.compile(r"^\s*([0-9]{10,13})\s*$"),
    re.compile(r"^\s*([A-Za-z]{2})\s*([0-9]{10,13})\s*(?:\.\s*[0-9Xx])?\s*$"),
)


def _ap_query(text):
    """把申请号写法归一成 APN:(...) 检索表达式；不是申请号则返回 None。"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    raw = re.sub(r"^\s*特願\s*", "JP", raw)
    m = _APN_PATTERNS[0].match(raw)
    if m:
        body = re.sub(r"[^0-9A-Za-z]", "", m.group(1))
        return "APN:(" + body + ")" if body else None
    m = _APN_PATTERNS[1].match(raw)
    if m:
        return "APN:(" + m.group(1) + ")"
    # 70b3：WO2026079183 这类 WO 号是公开号（PCT 申请号写作 PCT/JP2023/012345），不按申请号检索
    if re.match(r"^\s*WO\s*[0-9]", raw, re.I):
        return None
    m = _APN_PATTERNS[2].match(raw)
    if m:
        return "APN:(" + (m.group(1) + m.group(2) + m.group(3)).upper() + ")"
    m = _APN_PATTERNS[3].match(raw)
    if m:
        return "APN:(" + m.group(1) + m.group(2) + ")"
    m = _APN_PATTERNS[4].match(raw)          # 纯 10~13 位数字
    if m:
        return "APN:(" + m.group(1) + ")"
    m = _APN_PATTERNS[5].match(raw)          # 国别码 + 10~13 位数字
    if m:
        # 中国申请号在智慧芽里用纯数字检索命中率最高（带 CN 前缀常返回 0 条）；
        # 其他国家仍需国别前缀（JP/US 的申请号在库里不带前缀会撞号）。
        cc, body = m.group(1).upper(), m.group(2)
        if cc == "US" and len(body) == 11 and body.startswith("20"):
            return None                      # US20200105539：美国公开号写法
        return "APN:(" + (body if cc == "CN" else cc + body) + ")"
    return None


_PN_QUERY = re.compile(
    r"PN:\s*((?:JPWO|[A-Z]{2})[ \t]*[0-9][0-9 \t\-/,\.，、]*[A-Z][0-9]?)",
    re.IGNORECASE,
)
_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
_URL = re.compile(r"(?:[a-z][a-z0-9+.-]*://|\bwww\.)[^\s<>\"']+", re.IGNORECASE)
_BEARER = re.compile(r"\bbearer\b(?:\s+[^\s,;<>\"']+)?", re.IGNORECASE)
_DROP_PARTS = ("url", "uri", "path", "token", "authorization", "signature",
               "secret", "password", "credential", "apikey", "accesskey",
               "privatekey", "cookie", "bearer")
_DROP_KEYS = frozenset({"auth", "authentication", "headers", "sign", "errormsg", "errormessage"})


def _fail(code):
    raise transport.SafeError(_ERRORS[code]) from None


def _pn(value, code="PN"):
    try:
        return transport.canonical_pn(value)
    except Exception:
        _fail(code)


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        _fail("REQUEST")
    return value


def _text(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 12000 or not value.strip():
        _fail("REQUEST")
    try:
        value.encode("utf-8")
    except UnicodeError:
        _fail("REQUEST")
    return value.strip()


def _exact_target(params):
    match = _PN_QUERY.fullmatch(params["query_text"])
    return _pn(match.group(1)) if match else None


def _normalize(request):
    if not isinstance(request, dict) or set(request) != {"operation", "params"}:
        _fail("REQUEST")
    operation, params = request["operation"], request["params"]
    if not isinstance(operation, str) or operation not in _ENDPOINTS or not isinstance(params, dict):
        _fail("REQUEST")
    fields = set(params)
    if operation == "search":
        # offset 是翻页起点，不写即从第 0 条起；工具文档也没把它列为必填
        required = {"query_text", "limit"}
        if not required <= fields or fields - required - {"offset", "stemming", "collapse_type"}:
            _fail("REQUEST")
        out = {
            "query_text": _text(params["query_text"]),
            "offset": _integer(params.get("offset", 0), 0, 19980),
            "limit": _integer(params["limit"], 1, 100),
        }
        if out["offset"] + out["limit"] > 20000:
            _fail("REQUEST")
        if "stemming" in params:
            out["stemming"] = _integer(params["stemming"], 0, 1)
        if "collapse_type" in params:
            collapse = params["collapse_type"]
            if not isinstance(collapse, str) or collapse not in _COLLAPSE:
                _fail("REQUEST")
            out["collapse_type"] = collapse
        ap = _ap_query(out["query_text"])
        if ap is not None:
            out["query_text"] = ap
        target = _exact_target(out)
        if target is not None:
            out["query_text"] = "PN: " + target
    elif operation == "semantic":
        required = {"text", "limit"}
        if not required <= fields or fields - required - {"offset"} - _DATES:
            _fail("REQUEST")
        out = {
            "text": _text(params["text"]),
            "offset": _integer(params.get("offset", 0), 0, 980),
            "limit": _integer(params["limit"], 1, 1000),
        }
        if out["offset"] + out["limit"] > 1000:
            _fail("REQUEST")
        for name in sorted(_DATES & fields):
            value = params[name]
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}", value):
                _fail("REQUEST")
            try:
                datetime.date(int(value[:4]), int(value[4:6]), int(value[6:]))
            except ValueError:
                _fail("REQUEST")
            out[name] = value
    else:
        allowed = {"patent_number"}
        if operation in _RELATED_OPS:
            allowed.add("replace_by_related")
        if "patent_number" not in fields or fields - allowed:
            _fail("REQUEST")
        out = {"patent_number": _pn(params["patent_number"])}
        if operation in _RELATED_OPS:
            if "replace_by_related" in params:
                _integer(params["replace_by_related"], 0, 0)
            out["replace_by_related"] = 0
    return {"operation": operation, "params": out}


def validate_request(sid, request):
    """校验技能权限及完整参数，返回独立的规范请求；不访问网络。"""
    if not isinstance(sid, str) or sid not in _FULL_SKILLS | _DETAIL_SKILLS:
        _fail("SKILL")
    normalized = _normalize(request)
    if sid in _DETAIL_SKILLS and normalized["operation"] in {"search", "semantic"}:
        apn_only = (sid in _APN_SEARCH_SKILLS and normalized["operation"] == "search"
                    and _APN_ONLY.fullmatch(normalized["params"]["query_text"]))
        if not apn_only:
            _fail("SKILL")
    return normalized


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def fingerprint(request):
    """规范请求的 SHA-256；broker 另行绑定 sid、用户、确认及执行次数。"""
    return hashlib.sha256(_json_bytes(_normalize(request))).hexdigest()


def validate_request_list(sid, requests):
    """批量授权：校验一组请求且无重复指纹，返回规范化列表。仅增量接口。"""
    if not isinstance(requests, list) or not 1 <= len(requests) <= 12:
        _fail("REQUEST")
    out = [validate_request(sid, r) for r in requests]
    prints = [fingerprint(r) for r in out]
    if len(set(prints)) != len(prints):
        _fail("REQUEST")  # 同一清单内不允许重复请求
    return out


def fingerprint_list(requests):
    """按请求顺序生成指纹列表；与 validate_request_list 的输出一一对应。"""
    if not isinstance(requests, list):
        _fail("REQUEST")
    return [fingerprint(r) for r in requests]


def question_batch(requests):
    """批量确认文案：逐项列全参数，明示总调用次数，不加载或展示密钥。"""
    normalized = [_normalize(r) for r in requests]
    lines = []
    for i, r in enumerate(normalized, 1):
        params = json.dumps(r["params"], ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False)
        lines.append(str(i) + ". " + _LABELS[r["operation"]] + "（" + r["operation"] + "）完整参数 " + params)
    return (
        "请确认使用共享智慧芽套餐执行本次一组共 " + str(len(normalized)) + " 项计费调用；"
        "逐项如下：" + "；".join(lines) + "。确认后，以上全部公开号及参数将上传至智慧芽开放平台，"
        "可能包含您的检索意图或技术信息。本次共" + str(len(normalized)) + "次 API 请求，"
        "每项各执行一次、不重复、不自动翻页或重试，可能消耗共享套餐额度并产生费用，"
        "实际计费以智慧芽套餐及账单为准，本程序不提供未经核实的价格。"
        "仅执行本清单内的请求，不执行清单外的任何请求；无结果不代表数据库未收录或检索覆盖完整。"
        "是否确认执行本组调用？"
    )


def question(request):
    """完整展示本次上传的参数及费用边界；不加载或展示密钥。"""
    normalized = _normalize(request)
    operation = normalized["operation"]
    params = json.dumps(normalized["params"], ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"), allow_nan=False)
    return (
        "请确认使用共享智慧芽套餐执行本次" + _LABELS[operation] + "（" + operation + "）。"
        "完整参数为 " + params + "。确认后，以上检索表达式、语义检索全文或公开号及全部参数"
        "将上传至智慧芽开放平台；这些内容可能包含您的检索意图或技术信息。"
        "本次调用可能消耗共享套餐额度并产生费用，实际计费以智慧芽套餐及账单为准，"
        "本程序不提供未经核实的价格。仅执行本次一个 API 请求"
        + ("，同号 PDF 地址核验通过后另执行一次下载" if operation == "pdf" else "")
        + "；不自动翻页、不重试、不通过专利 ID 或申请号隐式匹配第一条结果，"
        "也不接受不同公开号的替代文献。无结果仅表示本次请求没有返回数据，"
        "不代表数据库没有收录、检索覆盖完整或不存在相关专利。是否确认执行？"
    )


def _object(pairs):
    value = {}
    for name, item in pairs:
        if name in value:
            _fail("JSON")
        value[name] = item
    return value


def _constant(value):
    _fail("JSON")


def _response(raw):
    if not isinstance(raw, bytes) or len(raw) > _MAX_JSON:
        _fail("JSON")
    try:
        response = json.loads(raw.decode("utf-8"), object_pairs_hook=_object,
                              parse_constant=_constant)
    except (ValueError, UnicodeError, RecursionError):
        _fail("JSON")
    if not isinstance(response, dict):
        _fail("JSON")
    if response.get("status") is not True or type(response.get("error_code")) is not int or response["error_code"] != 0:
        _fail("PROVIDER")
    if "data" not in response:
        _fail("DATA")
    return response["data"]


def _sanitize(value, key, depth=0):
    if depth > 100:
        _fail("DATA")
    if isinstance(value, dict):
        out = {}
        for name, item in value.items():
            compact = re.sub(r"[^a-z0-9]", "", name.lower())
            if (key in name or _URL.search(name) or _BEARER.search(name)
                    or compact in _DROP_KEYS or any(part in compact for part in _DROP_PARTS)):
                continue
            out[name] = _sanitize(item, key, depth + 1)
        return out
    if isinstance(value, list):
        return [_sanitize(item, key, depth + 1) for item in value]
    if isinstance(value, str):
        value = value.replace(key, "[凭据已隐藏]")
        value = _URL.sub("[地址已隐藏]", value)
        return _BEARER.sub("[凭据已隐藏]", value)
    if type(value) is float and not math.isfinite(value):
        _fail("DATA")
    if value is None or type(value) in (bool, int, float):
        return value
    _fail("DATA")


def _search_data(data, operation, params):
    if data is None:
        data = []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict) and isinstance(data.get("results"), list):
        rows = data["results"]
    elif isinstance(data, dict) and data and set(data) <= {"result_count", "total_search_result_count"}:
        # 零命中时供应商只回计数、不带 results（2026-11-22 seed 探针实测）。
        rows = []
    elif data == {}:
        rows = []
    else:
        _fail("DATA")
    target = _exact_target(params) if operation == "search" else None
    strict = target is not None
    verified, raw_only = [], []
    for item in rows:
        if not isinstance(item, dict):
            _fail("DATA")
        identifiers = [item[name] for name in ("patent_id", "id") if name in item]
        ids_ok = bool(identifiers) and all(isinstance(x, str) and _ID.fullmatch(x) for x in identifiers)
        if not ids_ok and strict:
            _fail("DATA")
        # 精确公开号查询必须条条可追（id、公开号都要对得上）；表达式/语义检索的结果集
        # 里常有个别记录缺 patent_id 或公开号写法特殊，逐条标注后交付，不整份拒收。
        try:
            pn = _pn(item.get("pn"), "IDENTITY")
        except transport.SafeError:
            if strict:
                raise
            raw_only.append(str(item.get("pn"))[:40])
            verified.append(dict(item, pn_verified=False, id_verified=ids_ok))
            continue
        if target is None or pn == target:
            checked = dict(item, pn=pn, pn_verified=True, id_verified=ids_ok)
            if target is not None:
                checked["exact"] = True
            verified.append(checked)
    if target is not None and rows and not verified:
        _fail("EXACT")
    if isinstance(data, dict):
        data = dict(data, results=verified)
    else:
        data = verified
    extra = {"data_empty": not verified}
    if raw_only:
        extra.update(pn_unverified_count=len(raw_only), pn_unverified_samples=raw_only[:5])
    if target is not None:
        extra.update(exact=bool(verified), exact_requested=target)
    if not verified:
        extra["message"] = "本次请求无结果；不能据此判断数据库覆盖、未收录或不存在相关专利。"
    elif target is not None:
        extra["message"] = "仅交付本次响应中的同公开号结果；供应商计数不代表回筛后的条数或检索覆盖。"
    elif raw_only:
        extra["message"] = "其中 %d 条公开号未通过规范校验，已原样保留并标注 pn_verified=false；不得直接作为可引用公开号，须先核实。" % len(raw_only)
    return data, extra


def _detail_data(data, operation, target):
    if data is None or data == [] or data == {}:
        return [], {"data_empty": True, "message": "本次请求未返回该公开号的数据；不代表未收录或不存在该专利。"}
    if not isinstance(data, list):
        _fail("DATA")
    verified = []
    for item in data:
        if not isinstance(item, dict) or _pn(item.get("pn"), "IDENTITY") != target:
            _fail("IDENTITY")
        related = item.get("pn_related")
        if related is not None and related != "" and _pn(related, "IDENTITY") != target:
            _fail("IDENTITY")
        if operation == "claims" and not isinstance(item.get("claims"), list):
            _fail("DATA")
        verified.append(dict(item, pn=target))
    return verified, {"data_empty": False}


def _pdf_path(rows, key):
    paths = set()
    for item in rows:
        pdf = item.get("pdf")
        path = pdf.get("path") if isinstance(pdf, dict) else None
        if not isinstance(path, str) or not path or len(path) > 8192 or key in path:
            _fail("PDF_PATH")
        try:
            parsed = urllib.parse.urlsplit(path)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                    or parsed.password is not None or parsed.port not in (None, 443)
                    or parsed.fragment or any(ord(char) <= 32 or ord(char) == 127 for char in path)):
                _fail("PDF_PATH")
        except ValueError:
            _fail("PDF_PATH")
        paths.add(path)
    if len(paths) != 1:
        _fail("PDF_PATH")
    return paths.pop()


def _fetch(url, **kwargs):
    try:
        return transport.fetch(url, **kwargs)
    except Exception:
        _fail("TRANSPORT")


def execute(key, request):
    """执行一次已确认请求；技能授权与确认状态由父 broker 强制执行。"""
    try:
        if (not isinstance(key, str) or not key or len(key) > 8192
                or any(ord(char) <= 32 or ord(char) >= 127 for char in key)):
            _fail("KEY")
        normalized = _normalize(request)
        operation, params = normalized["operation"], normalized["params"]
        encoded = _json_bytes(params)
        if key in encoded.decode("utf-8"):
            _fail("REQUEST")
        method, endpoint = _ENDPOINTS[operation]
        url = "https://" + transport.API_HOST + endpoint
        body = encoded if method == "POST" else None
        if method == "GET":
            url += "?" + urllib.parse.urlencode(params)
        data = _response(_fetch(url, method=method, body=body, key=key, limit=_MAX_JSON))
        if operation in {"search", "semantic"}:
            data, extra = _search_data(data, operation, params)
        else:
            data, extra = _detail_data(data, operation, params["patent_number"])
        result = {"ok": True, "data": _sanitize(data, key), **_sanitize(extra, key)}
        if operation == "pdf" and not extra["data_empty"]:
            path = _pdf_path(data, key)
            pdf = _fetch(path, limit=_MAX_PDF)
            if (not isinstance(pdf, bytes) or not 20 <= len(pdf) <= _MAX_PDF
                    or not pdf.startswith(b"%PDF-") or key.encode("ascii") in pdf):
                _fail("PDF")
            result["pdf_bytes"] = pdf
        return result
    except transport.SafeError:
        raise
    except Exception:
        _fail("EXECUTION")

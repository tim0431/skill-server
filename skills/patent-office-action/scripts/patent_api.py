#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""智慧芽 Connect API 共用访问层（供 fetch_fulltext_md / fetch_family_fulltext 使用）。

本模块集中承载所有对外请求与安全约束，两个 fetch 脚本不再各自实现：

- API Key 优先从环境变量 PATSNAP_API_KEY 读取，未设置/空白时读取本skill根 config.json。
- API 基址固定为 https://connect.zhihuiya.com；忽略配置中的 base_url，
  不回退其他skill或历史目录。两种来源都无有效密钥时，不发起任何请求。
- requests 延迟导入；缺失时给出明确的依赖提示，而不是 ImportError 堆栈。
- 拒绝重定向（allow_redirects=False），避免凭据被转发到其他主机。
- 不回显 Authorization / API Key / 服务器完整响应体；错误信息仅保留 error_code
  与截断后的 error_msg。
- 网络类失败（超时、连接错误、429、5xx）标记为「可重试」，由调用方提示用户重跑，
  本模块不自动重试。
- 检索命中多条不同专利时拒绝自动取第一条；只有唯一 id 相同的结果才归一。
- 输出默认不覆盖：同字节内容复用，内容不同则报错；写盘前先做全部路径冲突预检，
  避免只写一半。
- 文件名与输出路径做安全处理与目录包含校验，防止路径穿越。
"""

import os
import json
import re
import html as html_lib
from pathlib import Path

API_BASE = "https://connect.zhihuiya.com"
ENV_KEY = "PATSNAP_API_KEY"
LOCAL_CONFIG = Path(__file__).resolve().parent.parent / "config.json"
DEFAULT_TIMEOUT = 60

MAX_FAMILY_DEFAULT = 5
MAX_FAMILY_LIMIT = 20

# 同族国别白名单（WIPO ST.3 常用代码子集）。不在白名单内直接拒绝，避免拼出无意义号码。
FAMILY_COUNTRY_WHITELIST = frozenset({
    "AP", "AR", "AT", "AU", "BE", "BG", "BR", "CA", "CH", "CL", "CN", "CO",
    "CZ", "DE", "DK", "EA", "EE", "EG", "EP", "ES", "FI", "FR", "GB", "GC",
    "GR", "HK", "HR", "HU", "ID", "IE", "IL", "IN", "IS", "IT", "JP", "KE",
    "KR", "LT", "LU", "LV", "MA", "MC", "MX", "MY", "NG", "NL", "NO", "NZ",
    "OA", "PH", "PL", "PT", "RO", "RS", "RU", "SA", "SE", "SG", "SI", "SK",
    "TH", "TR", "TW", "UA", "US", "VN", "WO", "ZA",
})

# 各置信度阈值（map_paragraphs 复用同一套语义）
MIN_SHARED_ANCHORS = 2
JACCARD_HIGH = 0.3


class PatentApiError(Exception):
    """本模块所有可预期错误的基类。"""


class ConfigError(PatentApiError):
    """环境/依赖配置问题（缺 Key、缺 requests）。"""


class InputError(PatentApiError):
    """调用方传入参数不合法。"""


class ApiError(PatentApiError):
    """远端返回错误或响应结构异常（不可重试）。"""


class RetryableApiError(ApiError):
    """暂时性失败，可由用户重新运行。"""


class OutputConflictError(PatentApiError):
    """输出文件已存在且内容不同，拒绝覆盖。"""


# --------------------------------------------------------------------------- #
# 配置与依赖
# --------------------------------------------------------------------------- #

def get_api_key():
    """环境变量优先，本skill根config.json备用；不搜索其他目录、不回显密钥。"""
    key = (os.environ.get(ENV_KEY) or "").strip()
    if key:
        return key
    try:
        raw = LOCAL_CONFIG.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(
            f"未设置环境变量 {ENV_KEY}，且本skill根目录缺少 config.json"
        ) from None
    except (OSError, UnicodeError):
        raise ConfigError("无法读取本skill的 config.json，请检查权限及UTF-8编码") from None
    try:
        config = json.loads(raw)
    except (ValueError, TypeError):
        raise ConfigError("config.json 不是有效JSON，内容已隐藏") from None
    if not isinstance(config, dict):
        raise ConfigError("config.json 顶层必须为对象")
    key = config.get("api_key")
    if not isinstance(key, str) or not key.strip():
        raise ConfigError("config.json 缺少非空字符串 api_key")
    return key.strip()


def _import_requests():
    """延迟导入 requests，缺失时给出明确依赖提示。"""
    try:
        import requests  # noqa: F401  局部导入是有意为之
    except ImportError:
        raise ConfigError(
            "缺少依赖 requests，无法访问远端接口；请先安装（例如 pip install requests）"
        ) from None
    return requests


# --------------------------------------------------------------------------- #
# HTTP 层
# --------------------------------------------------------------------------- #

def _scrub(msg, key):
    """确保错误信息不回显 API Key。"""
    text = str(msg)
    if key and key in text:
        text = text.replace(key, "***")
    return text[:200]


def _request(method, endpoint, params=None, json_body=None, timeout=DEFAULT_TIMEOUT):
    """发起一次 API 请求并返回已校验的 JSON dict。

    所有失败路径都抛 PatentApiError 子类，调用方无需处理 requests 异常。
    """
    key = get_api_key()  # 空 Key 在此抛错，不会走到网络，也不依赖 requests
    requests = _import_requests()
    url = f"{API_BASE}{endpoint}"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    try:
        resp = requests.request(
            method, url, headers=headers, params=params, json=json_body,
            timeout=timeout, allow_redirects=False,
        )
    except Exception as exc:  # requests.RequestException 及底层网络异常
        raise RetryableApiError(
            f"网络请求失败（可重试，请稍后重新运行）：{type(exc).__name__}: "
            f"{_scrub(exc, key)}"
        ) from None

    code = resp.status_code
    if 300 <= code < 400:
        raise ApiError(
            f"服务器返回重定向（HTTP {code}），已拒绝跟随以避免凭据泄露；"
            f"请人工核对 API 基址"
        )
    if code in (401, 403):
        raise ApiError(f"认证失败（HTTP {code}），请检查环境变量 {ENV_KEY}")
    if code == 429 or code >= 500:
        raise RetryableApiError(
            f"服务端暂时不可用（HTTP {code}），可重试，请稍后重新运行本脚本"
        )
    if code >= 400:
        raise ApiError(f"请求失败（HTTP {code}）")

    try:
        data = resp.json()
    except ValueError:
        raise ApiError("响应不是合法 JSON（已隐藏服务器响应体）") from None
    if not isinstance(data, dict):
        raise ApiError("响应 schema 异常：顶层不是对象")

    if data.get("status") is not True:
        err_code = _scrub(data.get("error_code"), key)
        err_msg = _scrub(data.get("error_msg") or "", key)
        raise ApiError(f"API 返回错误 error_code={err_code}: {err_msg}")

    return data


# --------------------------------------------------------------------------- #
# 输入校验
# --------------------------------------------------------------------------- #

_PN_SHAPE_RE = re.compile(r'^[A-Z]{2}[A-Z0-9]{3,}$')
_PN_PARTS_RE = re.compile(r'^([A-Z]{2})([A-Z]*)(\d+)([A-Z]\d?)$')
_APN_RE = re.compile(r'^\d{6,16}(?:\.(?:\d{1,2}|[Xx]))?$')


def validate_publication_number(pn):
    """校验公开号：非空、纯字母数字、含数字、长度受限。返回大写规范写法。"""
    if not isinstance(pn, str) or not pn.strip():
        raise InputError("公开号不能为空")
    raw = pn.strip()
    if len(raw) > 32:
        raise InputError("公开号过长（超过 32 字符）")
    if not re.fullmatch(r'[A-Za-z0-9]+', raw):
        raise InputError(f"公开号含非法字符：{raw!r}（仅允许字母与数字）")
    canon = raw.upper()
    if not _PN_SHAPE_RE.match(canon):
        raise InputError(f"公开号格式不合法：{raw!r}（示例 CN114678770A）")
    if not any(ch.isdigit() for ch in canon):
        raise InputError(f"公开号不含数字：{raw!r}")
    return canon


def validate_application_number(apn):
    """校验申请号：数字，可选 .校验位（数字或 X）。返回原样字符串。"""
    if not isinstance(apn, str) or not apn.strip():
        raise InputError("申请号不能为空")
    raw = apn.strip()
    if len(raw) > 24:
        raise InputError("申请号过长（超过 24 字符）")
    if not _APN_RE.match(raw):
        raise InputError(f"申请号格式不合法：{raw!r}（示例 202111428627.3 或 2021114286273）")
    return raw


def canonical_pn(pn):
    """公开号规范形：仅保留字母数字并大写。"""
    return re.sub(r'[^A-Za-z0-9]', '', str(pn)).upper()


def _pad_us_publication(canon):
    """美国 A 类公开号补前导 0 至「年 4 位 + 序列号 7 位」，与远端返回比对用。"""
    m = _PN_PARTS_RE.match(canon)
    if not m:
        return canon
    country, mid, digits, kind = m.groups()
    if country == "US" and kind.startswith("A") and len(digits) < 11:
        digits = digits[:4] + digits[4:].zfill(7)
    return f"{country}{mid}{digits}{kind}"


def pn_equivalent(a, b):
    """判断两个公开号是否指向同一件（容忍补零与分隔符差异，但不放宽国别/种类码）。"""
    ca, cb = canonical_pn(a), canonical_pn(b)
    if not ca or not cb:
        return False
    if ca == cb:
        return True
    if _pad_us_publication(ca) == _pad_us_publication(cb):
        return True
    ma, mb = _PN_PARTS_RE.match(ca), _PN_PARTS_RE.match(cb)
    if not (ma and mb):
        return False
    if ma.group(1) != mb.group(1) or ma.group(2) != mb.group(2) or ma.group(4) != mb.group(4):
        return False
    try:
        return int(ma.group(3)) == int(mb.group(3))
    except ValueError:
        return False


def parse_countries(spec, default=("JP",)):
    """解析 --countries：白名单校验 + 保序去重。"""
    if spec is None or str(spec).strip() == "":
        raw = list(default)
    else:
        raw = [c.strip() for c in str(spec).split(",")]

    out, seen = [], set()
    for item in raw:
        if not item:
            continue
        code = item.upper()
        if not re.fullmatch(r'[A-Z]{2}', code):
            raise InputError(f"国别代码不合法：{item!r}（应为 2 位字母，如 JP/US/EP）")
        if code not in FAMILY_COUNTRY_WHITELIST:
            raise InputError(f"国别代码不在白名单内：{code}")
        if code in seen:
            continue
        seen.add(code)
        out.append(code)

    if not out:
        raise InputError("未指定有效的同族国别")
    return out


def validate_max_family(value):
    """--max-family 校验：1..20。"""
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise InputError(f"--max-family 需为整数：{value!r}") from None
    if num < 1:
        raise InputError("--max-family 至少为 1")
    if num > MAX_FAMILY_LIMIT:
        raise InputError(f"--max-family 不得超过 {MAX_FAMILY_LIMIT}")
    return num


def validate_ref(ref_arg):
    """--ref 兼容参数：仅校验文件存在，不作为输出目录，返回 Path 或 None。"""
    if not ref_arg:
        return None
    path = Path(ref_arg)
    if not path.is_file():
        raise InputError(f"--ref 不是可读文件：{path}")
    return path


# --------------------------------------------------------------------------- #
# 输出路径安全
# --------------------------------------------------------------------------- #

def safe_filename_component(name, max_len=120):
    """把任意字符串压成安全文件名片段（仅字母数字点横线下划线）。"""
    cleaned = re.sub(r'[^A-Za-z0-9._-]', '_', str(name))
    cleaned = re.sub(r'\.{2,}', '_', cleaned)  # 折叠连续点，杜绝 ..
    cleaned = cleaned.strip('._') or 'output'
    return cleaned[:max_len]


def contained_path(outdir, filename):
    """拼出输出路径并确保其仍位于 outdir 内，防路径穿越。"""
    base = Path(outdir).resolve()
    candidate = (base / filename).resolve()
    if candidate != base and base not in candidate.parents:
        raise InputError(f"输出路径越界，拒绝写出输出目录之外：{filename}")
    return candidate


def resolve_outdir(outdir_arg, cwd, subdir):
    """输出目录：显式 --outdir 优先，否则落到 工作目录/outputs/<subdir>。"""
    if outdir_arg:
        return Path(outdir_arg)
    return Path(cwd) / "outputs" / subdir


def write_outputs(outdir, items):
    """先对所有输出做冲突预检，再统一写盘。

    items: [(filename, text), ...]
    返回 [(kind, filename), ...]，kind 为 "write" 或 "reuse"。
    任一文件已存在且内容不同 => 抛 OutputConflictError，且不写任何文件。
    """
    plans = []
    for filename, text in items:
        path = contained_path(outdir, filename)
        payload = text.encode("utf-8")
        if path.exists():
            if path.read_bytes() == payload:
                plans.append(("reuse", path, payload))
            else:
                raise OutputConflictError(
                    f"输出文件已存在且内容不同，拒绝覆盖：{path}"
                )
        else:
            plans.append(("write", path, payload))

    outdir_path = Path(outdir)
    outdir_path.mkdir(parents=True, exist_ok=True)
    result = []
    for kind, path, payload in plans:
        if kind == "write":
            path.write_bytes(payload)
        result.append((kind, path.name))
    return result


# --------------------------------------------------------------------------- #
# 检索：PN / APN -> patent_id
# --------------------------------------------------------------------------- #

def _select_single(results):
    """从检索结果中选出唯一一件；命中多件不同专利时拒绝自动取第一条。"""
    keys = []
    for item in results:
        if not isinstance(item, dict) or not item.get("patent_id") or not item.get("pn"):
            raise ApiError("检索结果条目缺少有效 patent_id / pn")
        key = (item.get("patent_id"), item.get("pn"))
        if key and key not in keys:
            keys.append(key)
    if not keys:
        raise ApiError("检索结果缺少可用的 patent_id / 公开号字段")
    if len(keys) > 1:
        raise InputError(
            f"检索命中 {len(keys)} 件不同专利，拒绝自动选择第一条；"
            f"请改用更精确的公开号（或直接给出公开号）后重试"
        )
    return results[0]


def search_patent(query_text, limit=10):
    """执行检索，返回 results 列表（已做 schema 校验）。"""
    data = _request(
        "POST", "/search/patent/query-search-patent/v2",
        json_body={"query_text": query_text, "offset": 0, "limit": limit},
    )
    payload = data.get("data")
    if not isinstance(payload, dict):
        raise ApiError("检索响应 schema 异常：data 不是对象")
    results = payload.get("results")
    if results is None:
        raise ApiError("检索响应 schema 异常：缺少 results 字段")
    if not isinstance(results, list):
        raise ApiError("检索响应 schema 异常：results 不是数组")
    return results


def _resolve(query_text, label):
    results = search_patent(query_text)
    if not results:
        raise ApiError(f"{label} 检索无结果")
    picked = _select_single(results)
    pn = picked.get("pn")
    pid = picked.get("patent_id")
    if not pn:
        raise ApiError(f"{label} 检索结果缺少公开号字段")
    pn = validate_publication_number(pn)
    if not pid:
        raise ApiError(f"{label} 检索结果缺少 patent_id")
    return {"pn": pn, "patent_id": pid, "title": picked.get("title") or ""}


def resolve_pn(pn):
    """公开号 -> patent_id。远端返回的公开号必须与请求一致，否则拒绝。

    注意：description-data / claim-data 仅支持 patent_id，因此公开号必须先解析出
    patent_id；解析失败即报错，绝不回退到不受支持的 patent_number 参数。
    """
    requested = validate_publication_number(pn)
    info = _resolve(f"PN:{requested}", "PN")
    if not pn_equivalent(requested, info["pn"]):
        hint = _legacy_jp_hint(requested, info["pn"])
        raise ApiError(
            f"PN 检索返回的公开号与请求不一致：请求 {requested} / 返回 {info['pn']}"
            + (f"｜{hint}" if hint else "")
        )
    return info


def _legacy_jp_hint(requested, returned):
    """JPH/JPS 紧凑老编号的年/号位数歧义提示（真实案例：JPH1137421A 被
    数据库解析为 JP1999037421A=H11-37421，实际正确为 H11-137421=JP1999137421A）。
    不自动改写号码，只提示核对路径。"""
    m = re.match(r'^(JPS|JPH)(\d+)(?:[A-Z]\d?)?$', requested)
    if not m:
        return ""
    era = {"JPH": "平成", "JPS": "昭和"}[m.group(1)]
    digits = m.group(2)
    return (
        f"疑似日本{era}老编号 {requested}，其紧凑形式存在年份/号码位数歧义"
        f"（如 {requested} 可读作 {era}{digits[:2]}-{digits[2:]} 或其他切分，"
        f"数据库当前按 {returned} 解析）。请人工回 OA 原文的日文书写格式"
        f"（如「{m.group(1)} 特开{era} {digits[:2]}-{digits[2:]}A」）确认 年-号 分隔，"
        f"再用标准形式 JP{{公元年}}{{号码}}A 重试（转换须人工确认，不自动改写）"
    )


def resolve_apn(apn):
    """申请号 -> 公开号 + patent_id。命中多件时拒绝凭算法猜选刊本。"""
    requested = validate_application_number(apn)
    return _resolve(f"APN:{requested}", "APN")


# --------------------------------------------------------------------------- #
# 全文与同族
# --------------------------------------------------------------------------- #

# 段号只在「行首或句读之后」才断行：正文中的交叉引用（「参见[0023]段」
# 「as described in paragraph [0005]」）不产生段落，否则会把所在段截断、
# 甚至造出重号，使 verify_citations 整轮 exit 2。
_PARA_BREAK_RE = re.compile(
    r'(^|[\n。．.；;！？：:])[ \t]*(\[\d{4}\]|【\d{4}】)', re.M)


def strip_html(text):
    """去 HTML 标签，保留段落号 [NNNN] / 【NNNN】 并整理成可读 Markdown。"""
    if not text:
        return ""
    text = re.sub(r'</(?:div|p|tr)>', '\n', text)
    text = re.sub(r'<br\s*/?>', '\n', text)
    text = re.sub(r'<[^>]+>', '', text)
    text = html_lib.unescape(text)
    text = _PARA_BREAK_RE.sub(r'\1\n\2 ', text)
    text = re.sub(r'[ \t]+\n', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def _get_doc(endpoint, pid, field, subfield):
    """按 patent_id 取一段全文，返回 (text, language)。

    language 仅当远端明确给出时返回，否则为 None——不按国别猜测语言。
    """
    if not pid:
        raise InputError("缺少 patent_id，无法调取全文")
    data = _request("GET", endpoint, params={"patent_id": pid})
    entries = data.get("data")
    if entries is None:
        raise ApiError(f"全文响应 schema 异常：缺少 data（{endpoint}）")
    if not isinstance(entries, list):
        raise ApiError(f"全文响应 schema 异常：data 不是数组（{endpoint}）")
    if not entries:
        return "", None
    if len(entries) != 1:
        raise ApiError("全文返回多个条目，需明确目标文档，拒绝静默截取")
    first = entries[0]
    if not isinstance(first, dict):
        raise ApiError(f"全文响应 schema 异常：条目不是对象（{endpoint}）")
    language = first.get("language") or first.get("lang")
    arr = first.get(field)
    if not arr:
        return "", language
    if not isinstance(arr, list):
        raise ApiError(f"全文响应 schema 异常：{field} 不是数组（{endpoint}）")
    if len(arr) != 1:
        raise ApiError("全文包含多个语言或分块，需明确选择/合并规则，拒绝静默截取")
    item = arr[0]
    if not isinstance(item, dict):
        raise ApiError(f"全文响应 schema 异常：{field}[0] 不是对象（{endpoint}）")
    text = item.get(subfield) or ""
    if not isinstance(text, str):
        raise ApiError("全文文本字段不是字符串")
    return strip_html(text), item.get("language") or item.get("lang") or language


def fetch_description(pid):
    """取说明书，返回 (text, language)。"""
    return _get_doc("/basic-patent-data/description-data", pid, "description", "text")


def fetch_claims(pid):
    """取权利要求，返回 (text, language)。"""
    return _get_doc("/basic-patent-data/claim-data", pid, "claims", "claim_text")


def fetch_family_members(pid):
    """取同族成员列表 [{country, doc_number, kind}, ...]。

    空列表只表示「响应明确给出空同族」；schema 变更、多条目、字段类型错误
    一律抛 ApiError，不得降级成「该申请无同族」这一结论——下游会据此判定
    「无需比对日本同族」。
    """
    if not pid:
        raise InputError("缺少 patent_id，无法查询同族")
    data = _request("GET", "/basic-patent-data/patent-family", params={"patent_id": pid})
    entries = data.get("data")
    if entries is None:
        raise ApiError("同族响应 schema 异常：缺少 data")
    if not isinstance(entries, list):
        raise ApiError("同族响应 schema 异常：data 不是数组")
    if not entries:
        return []
    if len(entries) != 1:
        raise ApiError(f"同族返回多个条目（{len(entries)}），需明确目标，拒绝静默截取首条")
    first = entries[0]
    if not isinstance(first, dict):
        raise ApiError("同族响应 schema 异常：条目不是对象")
    fam = first.get("patent_family")
    if not isinstance(fam, dict):
        raise ApiError("同族响应 schema 异常：patent_family 缺失或不是对象")
    found_empty = False
    for key in ("simple_family", "patsnap_family", "inpadoc_family"):
        if key not in fam:
            continue
        members = fam[key]
        if not isinstance(members, list):
            raise ApiError(f"同族响应 schema 异常：{key} 不是数组")
        if members:
            return members
        found_empty = True
    if found_empty:
        return []
    raise ApiError("同族响应 schema 异常：未包含 simple_family / patsnap_family / "
                   "inpadoc_family 任一字段，无法判定同族范围")


def family_publication_numbers(members):
    """同族成员 -> {国别: [公开号, ...]}（保序去重，公开号=国别+号+种类码）。"""
    result = {}
    for member in members:
        if not isinstance(member, dict):
            continue
        country = (member.get("country") or "").upper()
        number = member.get("doc_number") or ""
        kind = member.get("kind") or ""
        if not country or not number:
            continue
        pn = f"{country}{number}{kind}"
        bucket = result.setdefault(country, [])
        if pn not in bucket:
            bucket.append(pn)
    return result


def pick_target_member(candidates):
    """在候选公开号中确定性地选一个：优先 A 类公开号，否则取第一个。"""
    for pn in candidates:
        if re.search(r'A\d?$', pn):
            return pn
    return candidates[0] if candidates else ""

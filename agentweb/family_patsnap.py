"""Deterministic PatSnap fallback for family analysis when J-PlatPat is down.

Pure logic only: builds the two confirmed provider requests (P014 family,
P012 bibliography), reconciles both responses under a fail-closed contract,
and shapes a family_analysis view for the existing family task page.

No key, no network, no case body is stored. Every returned member must be
traceable to the exact publication number that was confirmed by the user.
"""
import re

# 孪生接口的固定操作名（与 patsnap_api._ENDPOINTS 对齐）。
OP_FAMILY = "family"          # P014 同族
OP_BIBLIO = "bibliography"    # P012 完整著录
AUTH_SID = "patent-family-search"   # 位于 _DETAIL_SKILLS，允许 family/bibliography

SOURCE_LABEL = "智慧芽开放平台"
CROSSCHECK_NOTE = (
    "同族与著录来自同一数据供应商的智慧芽 P014 同族接口与 P012 著录接口，"
    "仅做同源互核，并非独立第三方交叉核对；未经独立第三方核对。"
)

_APNO_KEYS = ("apno", "application_number", "applicationNumber", "app_no", "applno")
_TITLE_KEYS = ("title", "title_cn", "invention_title", "inventionTitle")


def _canonical(value):
    if not isinstance(value, str):
        return ""
    return re.sub(r"[^A-Za-z0-9]", "", value).upper()


def requests_for(country, number):
    """构造两个待确认请求。公开号在进入本模块前已由门户校验。"""
    pn = _canonical(number)
    if not pn or len(pn) > 60:
        raise ValueError("公开号无效")
    if country and _canonical(country) and not pn.startswith(_canonical(country)):
        pn = _canonical(country) + pn
    if not re.fullmatch(r"[A-Z]{2}[0-9]{6,}[A-Z][A-Z0-9]{0,3}", pn):
        raise ValueError("公开号格式不支持智慧芽兜底，请填写完整公开号（含文献种类代码）")
    req = {"patent_number": pn}
    return {"operation": OP_FAMILY, "params": dict(req)}, {"operation": OP_BIBLIO, "params": dict(req)}


def _rows(payload, op):
    """读取 broker 产物；仅接受 patsnap_api 契约下的 {ok, data:[...]}。"""
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise ValueError("智慧芽" + ("同族" if op == OP_FAMILY else "著录") + "接口未成功返回，未交付")
    if payload.get("operation") and payload["operation"] != op:
        raise ValueError("智慧芽返回的操作与确认不符，未交付")
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        raise ValueError("智慧芽" + ("同族" if op == OP_FAMILY else "著录") + "接口未返回该公开号的数据，未交付")
    for row in data:
        if not isinstance(row, dict):
            raise ValueError("智慧芽返回结构异常，未交付")
    return data


def _identifiers(row):
    out = set()
    for key in ("pn", "patent_number", "publication_number", "doc_number", "pn_related"):
        value = row.get(key)
        if isinstance(value, str) and value:
            out.add(_canonical(value))
    country = row.get("country")
    doc = row.get("doc_number")
    if isinstance(country, str) and isinstance(doc, str) and re.fullmatch(r"[A-Za-z]{2}", country):
        out.add(_canonical(country + doc + str(row.get("kind") or "")))
        out.add(_canonical(country + doc))
    return out


def _apno(row):
    for key in _APNO_KEYS:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return _canonical(value)
    return ""


def _title(row):
    for key in _TITLE_KEYS:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return re.sub(r"\s+", "", value).lower()
    return ""


def reconcile(family_payload, biblio_payload, country, number):
    """同源互核：两接口都必须命中同一公开号，申请号不得冲突。失败即拒绝交付。"""
    pn = _canonical(number)
    if country and not pn.startswith(_canonical(country)):
        pn = _canonical(country) + pn
    family_rows = _rows(family_payload, OP_FAMILY)
    biblio_rows = _rows(biblio_payload, OP_BIBLIO)

    def hit(rows):
        return [r for r in rows if pn in _identifiers(r)]

    f_hit, b_hit = hit(family_rows), hit(biblio_rows)
    if not f_hit:
        raise ValueError("智慧芽 P014 同族结果不含所查公开号，未交付")
    if not b_hit:
        raise ValueError("智慧芽 P012 著录结果不含所查公开号，未交付")

    f_apno = {x for r in f_hit if (x := _apno(r))}
    b_apno = {x for r in b_hit if (x := _apno(r))}
    if f_apno and b_apno and not (f_apno & b_apno):
        raise ValueError("智慧芽 P014 与 P012 的申请号不一致，未交付")
    f_title = {x for r in f_hit if (x := _title(r))}
    b_title = {x for r in b_hit if (x := _title(r))}
    if f_title and b_title and not (f_title & b_title):
        raise ValueError("智慧芽 P014 与 P012 的发明名称不一致，未交付")
    return family_rows, biblio_rows, pn


def _members_from_family(family_rows, pn):
    """从 P014 结果抽取同族成员；每项须可核验为公开号。"""
    from family_portal import REGIONS
    members, seen = [], set()
    for row in family_rows:
        ids = sorted(x for x in _identifiers(row) if re.fullmatch(r"[A-Z]{2}[0-9]{6,}[A-Z][A-Z0-9]{0,3}", x))
        if not ids:
            continue
        primary = next((x for x in ids if x == pn), ids[0])
        code = primary[:2]
        if code in seen:
            continue
        seen.add(code)
        members.append({
            "code": code, "region": REGIONS.get(code, "其他地区（" + code + "）"),
            "app_no": next((str(row[k]) for k in _APNO_KEYS if isinstance(row.get(k), str) and row[k]), ""),
            "app_date": str(row.get("app_date") or row.get("apdt") or "")[:32],
            "pub_no": primary, "reg_no": "", "other_publications": [x for x in ids if x != primary][:25],
        })
    if not members:
        raise ValueError("智慧芽 P014 未返回可核验的同族公开号，未交付")
    return members


def shape(family_payload, biblio_payload, country, number):
    """产出与 family_portal.shape 相同结构的 family_analysis。"""
    from family_portal import summaries as build_summaries
    family_rows, _biblio, pn = reconcile(family_payload, biblio_payload, country, number)
    members = _members_from_family(family_rows, pn)
    # 日语按技能模板；中/英/德为日语小结的逐句对照。兜底拿不到 OPD 最终处分数据，
    # 状态一律标未判定，不猜。
    summaries = build_summaries(members, {}, docs_known=False)
    return {
        "members": members,
        "documents": {},
        "eligible": {},
        "truncated": False,
        "summaries": summaries,
        "summary_note": SOURCE_LABEL + "。" + CROSSCHECK_NOTE,
        "source": SOURCE_LABEL,
        "crosscheck": "patsnap-p014-p012-same-source",
        "third_party_verified": False,
        "documents_note": "智慧芽兜底仅提供同族书目与著录互核结果，未提供可下载的审查文书清单。",
    }

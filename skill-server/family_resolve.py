"""申请号 → 公开号 解析（智慧芽开放平台）。

为什么需要它
------------
J-PlatPat OPD 的照会条件是「公開・登録番号」，不认申请号。而实际工作中手上
常常只有申请号，所以先用智慧芽把申请号解析成公开号，再拿公开号去 OPD 照会。

一个申请号可能对应多个公开号
----------------------------
同一申请会先公开、后授权，因此申请号可能命中 2 条以上，例如
    APN:(202217903823) → US20230031686A1（公开） + US12550347B2（授权）
故这里返回候选列表，由前端让用户挑选，而不是擅自取第一条。

密钥存放
--------
放在 /etc/ntd-skill-server/patsnap.json（0600）。
**刻意不放 skill 目录**：`/api/skills` 会对外分发 skill 整包，
密钥放进去会随分发包泄漏出去。

接口形状（2026-09-23 实测）
---------------------------
    POST /search/patent/query-search-patent/v2
    {"query_text": "APN:(202210811220)", "offset": 0, "limit": 10}
字段名是 `query_text`，字段码必须带括号；写成 {"q": "PN: xxx"} 会得到
68300004 请求参数异常。
"""

import importlib.util
import json
import re
import sys
from pathlib import Path

KEY_FILE = Path("/etc/ntd-skill-server/patsnap.json")
FALLBACK_KEY_FILES = (
    Path("/opt/skill-server/.patsnap.json"),
)

_CACHE = {}


def load_api_key():
    """读取智慧芽密钥。找不到返回空字符串（不抛异常，便于前端给出可读提示）。"""
    for p in (KEY_FILE,) + FALLBACK_KEY_FILES:
        try:
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                key = (data.get("api_key") or "").strip()
                if key:
                    return key
        except Exception:
            continue
    return ""


def _load_skill_client(skill_dir):
    """复用 skill 自带的智慧芽客户端，避免第二套实现分叉。"""
    if "client" in _CACHE:
        return _CACHE["client"]
    path = Path(skill_dir) / "scripts" / "patsnap_fallback.py"
    mod = None
    if path.is_file():
        try:
            spec = importlib.util.spec_from_file_location("patsnap_fallback", str(path))
            mod = importlib.util.module_from_spec(spec)
            previous_flag = sys.dont_write_bytecode
            sys.dont_write_bytecode = True
            try:
                spec.loader.exec_module(mod)
            finally:
                sys.dont_write_bytecode = previous_flag
        except SystemExit:
            # patsnap_fallback 在缺 requests 时会 sys.exit，别让它带走整个服务进程
            mod = None
        except Exception:
            mod = None
    _CACHE["client"] = mod
    return mod


def normalize_apno(raw):
    """把各种写法的申请号归一到「候选查询串」列表，按可信度从高到低。

    CN202210811220 / 2022-10811220 / 202210811220.7  →  2022108112207, 202210811220
    US16/813,103                                     →  16813103
    EP22186675.5                                     →  221866755, 22186675

    去尾一位是为了兼容 CN/EP 申请号的校验位（例：202210811220.7 的 `.7`），
    先试全数字，命中不了再试去掉末位。
    """
    s = (raw or "").strip()
    if not s:
        return []
    digits = re.sub(r"\D", "", s)
    if not digits:
        return []
    out = [digits]
    if len(digits) >= 8:
        out.append(digits[:-1])
    seen, uniq = set(), []
    for d in out:
        if d and d not in seen:
            seen.add(d)
            uniq.append(d)
    return uniq


def _kind_rank(pn):
    """公开文本（A）排在授权文本（B）前面，便于用户默认选到公开号。"""
    m = re.search(r"([A-Z]\d?)$", pn or "")
    kind = m.group(1) if m else ""
    return (0 if kind.startswith("A") else 1 if kind.startswith("B") else 2), pn


def resolve(raw, country_hint="", skill_dir="", limit=10):
    """申请号 → 公开号候选。

    返回 dict：
      {ok, input, apno_tried, candidates:[{pn, apno, authority, title, patent_id, apdt, pbdt}], error}
    """
    tried = normalize_apno(raw)
    result = {
        "ok": False,
        "input": (raw or "").strip(),
        "apno_tried": tried,
        "candidates": [],
        "error": "",
    }
    if not tried:
        result["error"] = "申请号为空或格式无法识别。"
        return result

    key = load_api_key()
    if not key:
        result["error"] = ("未配置智慧芽 API Key（应在服务器 %s 中以 "
                           '{"api_key": "..."} 形式配置）。' % KEY_FILE)
        return result

    mod = _load_skill_client(skill_dir)
    if mod is None or not hasattr(mod, "PatsnapClient"):
        result["error"] = "无法加载智慧芽客户端（skill 脚本缺失或依赖不完整）。"
        return result

    client = mod.PatsnapClient(key)
    hit = []
    last_err = ""
    used = ""
    for apno in tried:
        try:
            hit = client.resolve_by_apno(apno, limit=limit)
        except Exception as e:
            last_err = str(e)
            hit = []
        if hit:
            used = apno
            break

    if not hit:
        result["error"] = last_err or ("智慧芽未检索到申请号 %s。" % result["input"])
        return result

    hint = (country_hint or "").strip().upper()

    def authority_of(x):
        a = (x.get("authority") or "").upper()
        if a:
            return a
        m = re.match(r"^([A-Z]{2})", (x.get("pn") or "").upper())
        return m.group(1) if m else ""

    cands = []
    for x in hit:
        pn = x.get("pn") or ""
        if not pn:
            continue
        cands.append({
            "pn": pn,
            "apno": x.get("apno") or "",
            "authority": authority_of(x),
            "title": x.get("title") or "",
            "patent_id": x.get("patent_id") or "",
            "apdt": x.get("apdt") or "",
            "pbdt": x.get("pbdt") or "",
        })

    # 排序：先给「与用户所选国别一致」的，再按 公开文本(A) 先于 授权文本(B)
    cands.sort(key=lambda c: (0 if (hint and c["authority"] == hint) else 1,) + _kind_rank(c["pn"]))

    result["ok"] = True
    result["candidates"] = cands
    result["matched_apno"] = used
    return result


def resolve_publication(raw, country_hint="", skill_dir=""):
    """JP A/A1 公开号精确解析为 JP 申请号，供 OPD 查询使用。

    只接受明确的日本公开文本号；查询必须以智慧芽返回的公开号精确回显，
    并且申请号必须是 10 位数字。任何缺失或歧义都失败关闭。
    """
    text = re.sub(r"[\s,./-]", "", (raw or "").strip().upper())
    if not text.startswith("JP") and (country_hint or "").strip().upper() == "JP":
        text = "JP" + text
    result = {"ok": False, "input": (raw or "").strip(), "pn": "", "apno": "",
              "opd_number": "", "title": "", "error": ""}
    if (country_hint or "").strip().upper() not in ("", "JP"):
        result["error"] = "该解析器仅用于 JP 公开号。"
        return result
    if not re.fullmatch(r"JP\d{10}A1?", text):
        result["error"] = "仅支持格式为 JP + 10 位数字 + A/A1 的日本公开号。"
        return result

    key = load_api_key()
    if not key:
        result["error"] = "未配置智慧芽 API Key，无法安全解析日本公开号。"
        return result
    mod = _load_skill_client(skill_dir)
    if mod is None or not hasattr(mod, "PatsnapClient"):
        result["error"] = "无法加载智慧芽客户端，已拒绝按纯数字继续查询。"
        return result

    try:
        info = mod.PatsnapClient(key).resolve_patent(text)
    except Exception as e:  # noqa: BLE001
        result["error"] = "智慧芽精确公开号解析失败：%s" % str(e)[:240]
        return result

    pn = str((info or {}).get("pn") or "").strip().upper()
    canonical_pn = re.sub(r"[\s,./-]", "", pn)
    if canonical_pn != text:
        result["error"] = "智慧芽返回公开号与提交号码不一致，已拒绝继续查询。"
        return result
    authority = str((info or {}).get("authority") or "").strip().upper()
    if authority and authority != "JP":
        result["error"] = "智慧芽返回的专利国家与提交号码不一致，已拒绝继续查询。"
        return result
    apno = str((info or {}).get("apno") or "").strip().upper()
    if apno.startswith("JP"):
        apno = apno[2:]
    opd_number = re.sub(r"\D", "", apno)
    if len(opd_number) != 10:
        result["error"] = "智慧芽未返回有效的 10 位日本申请号，已拒绝继续查询。"
        return result

    result.update({"ok": True, "pn": pn, "apno": apno, "opd_number": opd_number,
                   "title": str((info or {}).get("title") or ""), "error": ""})
    return result


def main():
    """命令行自测：python3 family_resolve.py <申请号> [国别] [skill_dir]"""
    raw = sys.argv[1] if len(sys.argv) > 1 else ""
    hint = sys.argv[2] if len(sys.argv) > 2 else ""
    sdir = sys.argv[3] if len(sys.argv) > 3 else "/opt/skill-server/skills/patent-family-search"
    print(json.dumps(resolve(raw, hint, sdir), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

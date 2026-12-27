#!/usr/bin/env python3
"""pattern_merge.py —— 病句定级下限 + 同型病句合并（v4.6.4）

为什么：234989（v4.6.3 测试 8e3b4f17）缺「中」5 处全部检出，但
  ① A1 把 type 写成「其他」→ rank_issues 判低影响、build_review_data 判 C；
  ② 同一缺陷被 A1/A2/M 各报一次、5 个位置各成一条，报告里散成 7 条，
     只有【0020】进了高影响，其余落在低影响。
本模块在 rank_issues / build_review_data / generate_md_report 读入条目后统一调用
（确定性、幂等，三处结果一致）：
  1 病句识别：description 写明「缺「中/的/在…」」或「杂糅 / 主干断裂 / 介词结构悬空 /
    成分残缺 / 句子不成立」且 type 是泛类（其他/语体…）或病句类 → type 改「病句」、
    打 grammar_floor（rank 至少「高影响·中」，报告级别至少 B）；原 type 存 type_original。
  2 同型合并：同 scope、同缺陷键（如「缺中」），且位置相同或描述里互相点名对方位置
    （【0031】/权3）→ 合并为一条：发现路取并集，列全部位置，级别取最高。
复核撤销 / hidden 的条目不动。
"""
import re
from pathlib import Path

try:
    import route_weight as _rw
except Exception:
    _rw = None


def _recompute_route_class(issue):
    """并条导致 discovered_by 扩充后重算 route_class，避免原主条为 M 时把 A2/A1 条目继续标成 mono_hint。"""
    if not isinstance(issue, dict) or not issue.get("route_class"):
        return
    if _rw is not None:
        issue["route_class"] = _rw.route_class(issue)
        return
    rs = {str(x).split("-")[0].split("_")[0].strip().upper() for x in _routes(issue) if str(x).strip()}
    if not rs:
        return
    if rs - {"M"}:
        issue["route_class"] = "main"

GENERIC_TYPES = {"", "其他", "语体", "中文语体", "表述", "表述不一致", "句式", "语法",
                 "病句", "句子不成立", "成分残缺", "句式杂糅", "搭配", "语序"}
GRAMMAR_TYPE_RE = re.compile(r"语法|病句|成分残缺|杂糅|不成句|句子不成立|搭配不当|主干断裂")
MISSING_RE = re.compile(r"缺(?:少|失|了)?(?:方位词|介词|助词|结构助词)?「([中的在于时上内])」")
STRUCT_RE = re.compile(r"杂糅|主干断裂|介词结构(?:悬空|不成立|不完整|残缺)|不成句|成分残缺|"
                       r"句子不成立|句子结构不完整|缺(?:少)?(?:主语|谓语|宾语|方位词)")
CONTENT_TYPE_RE = re.compile(r"漏译|错译|误译|多译|原文")
LOC_RE = re.compile(r"[【\[［]\s*0*(\d{1,4})\s*[】\]］]|权(?:利要求)?\s*(\d{1,3})")
LEVEL_RANK = {"A": 3, "B": 2, "C": 1}


def _scope(i):
    return "claims" if str(i.get("scope") or "").startswith("claim") else "spec"


def _loc(i):
    for k in ("claim_no", "paragraph", "para_no", "location"):
        v = i.get(k)
        if v in (None, ""):
            continue
        m = re.search(r"\d+", str(v))
        if m:
            return int(m.group())
    return None


def _alive(i):
    rv = str(i.get("review_verdict") or "")
    return i.get("display") != "hidden" and not ("撤销" in rv or "不成立" in rv or "留档" in rv)


def _routes(i):
    d = i.get("discovered_by")
    if isinstance(d, str):
        d = [x for x in re.split(r"[、,，/／\s\[\]'\"]+", d) if x]
    return [str(x) for x in d] if isinstance(d, list) else []


def defect_key(i):
    m = MISSING_RE.search(str(i.get("description") or ""))
    return "缺" + m.group(1) if m else None


def is_grammar(i):
    if str(i.get("source") or "") == "original":
        return False
    t, d = str(i.get("type") or "").strip(), str(i.get("description") or "")
    if CONTENT_TYPE_RE.search(t):
        return False
    if MISSING_RE.search(d):
        return True
    return bool(STRUCT_RE.search(d)) and (t in GENERIC_TYPES or bool(GRAMMAR_TYPE_RE.search(t)))


def _mentions(i):
    out = set()
    for a, b in LOC_RE.findall(str(i.get("description") or "")):
        out.add(int(a or b))
    return out


def _fmt(scope, n):
    return ("权%d" % n) if scope == "claims" else ("【%04d】" % n)


def _floor(i):
    i.setdefault("type_original", i.get("type"))
    i["type"] = "病句"
    i["grammar_floor"] = True
    if LEVEL_RANK.get(str(i.get("level") or "C"), 1) < 2:
        i.setdefault("level_before_floor", i.get("level"))
        i["level"] = "B"
    if str(i.get("tier_html") or "") == "C":
        i["tier_html"] = "B"


SIG_RE = re.compile(r"在([^，。；中在]{2,40})，")
SRC_SIG_RE = re.compile(r"(では|においては|において|における)、")
_UNITS = {}


def _extra_locs(members, scope, ws):
    """缺「中」：按已报条目的「在X，」句式（X 尾 4 字）+ 原文「では、/において、」在全文找同型句，补出漏报位置
    （234989【0060】：A1 跨段遍把它判进体例组 SP16，没有报病句）。"""
    tails = set()
    for i in members:
        for m in SIG_RE.finditer(str(i.get("trans_text") or "") + " " + str(i.get("description") or "")):
            tails.add(m.group(1)[-4:])
    if not tails or not ws:
        return set()
    key = str(Path(ws).resolve())
    if key not in _UNITS:
        try:
            import detect_parallel_variants as dpv
            _UNITS[key] = dpv.load_units(Path(ws))
        except Exception:
            _UNITS[key] = []
    out = set()
    for u in _UNITS[key]:
        if u.get("scope") != scope or not SRC_SIG_RE.search(u.get("src") or ""):
            continue
        if any(m.group(1)[-4:] in tails for m in SIG_RE.finditer(u.get("trans") or "")):
            n = re.search(r"\d+", str(u.get("loc")))
            if n:
                out.add(int(n.group()))
    return out


def _vk(i):
    rv = str(i.get("review_verdict") or "")
    if "撤销" in rv or "不成立" in rv:
        return 0
    return 1 if "降级" in rv else 2


def fold_dups(issues):
    """重复登记（apply_single_source_review 打的 dup_of）并回主条（v4.6.4 E5）：
    旧版 dup 条目各自留在列表里，复核撤销后逐条进「已被否定」栏，看起来像重复报告
    （96acae79：40 条 dup_of，已被否定 33 条）；且 A1/A2 同报被拆成两条「单源」。
    现：同组取复核结论最好的一条为代表（维持 > 降级 > 撤销，再比发现路数），发现路取并集，
    其余并掉；dup_of 指向不存在或不同位置的主条视为错挂，摘掉标记、作为独立条目保留。"""
    by_id = {str(i.get("id")): i for i in issues if isinstance(i, dict) and i.get("id")}
    groups = {}
    for i in issues:
        if not isinstance(i, dict) or not i.get("dup_of"):
            continue
        p = by_id.get(str(i["dup_of"]))
        if p is None or p is i or _scope(p) != _scope(i) or _loc(p) != _loc(i):
            i["dup_of_invalid"] = i.pop("dup_of")
            continue
        groups.setdefault(id(p), [p]).append(i)
    drop = set()
    for mem in groups.values():
        rep = max(mem, key=lambda x: (_vk(x), len(_routes(x)), len(str(x.get("description") or ""))))
        routes = []
        for x in mem:
            for r in _routes(x):
                if r not in routes:
                    routes.append(r)
        rep["discovered_by"] = routes
        _recompute_route_class(rep)
        _recompute_route_class(rep)
        rep.pop("dup_of", None)
        rep["folded_ids"] = [x.get("id") for x in mem if x is not rep]
        drop.update(id(x) for x in mem if x is not rep)
    return [i for i in issues if id(i) not in drop]


def _listed_claims(desc):
    """「合并立案…权2–16、18、19 共17项」类描述里列出的权项号（区间与顿号列表可混写）。"""
    out = set()
    for seg in re.findall(r"权\s*(\d+(?:\s*[–\-~～至到、，,]\s*(?:权\s*)?\d+)*)", desc)[:1]:  # 只取首个列表，后文「权17另见…」不算
        for a, b in re.findall(r"(\d+)\s*[–\-~～至到]\s*(?:权\s*)?(\d+)", seg):
            if int(b) >= int(a) and int(b) - int(a) < 100:
                out |= set(range(int(a), int(b) + 1))
        out |= {int(x) for x in re.findall(r"\d+", seg)}
    return out


def _grams(i):
    t = re.sub(r"\[[^\]]*\]|【[^】]*】", "", str(i.get("description") or ""))
    t = "".join(re.findall(r"[\u4e00-\u9fff]", t))
    return {t[k:k + 4] for k in range(len(t) - 3)}


def _ref_missing(i):
    d = str(i.get("description") or "")
    return bool(re.search(r"引用|請求項|权利要求\s*\d", d)) and bool(re.search(r"未译|漏译|缺失|丢失|未翻译", d))


_REF_TYPES = ("漏译", "引用基础缺失", "引用关系", "引用部分漏译", "错译")


def _same_root(rep, i):
    """逐项条目与合并条描述须共享 4 字片段（如「引用部分」），防止把同位置的另一处漏译误并；
    引用部分未译这一根因各路写法不一（「引用尾句」「請求項9に記載の…未译」），两边都是引用缺失也算同根。"""
    return bool(_grams(rep) & _grams(i)) or (_ref_missing(rep) and _ref_missing(i))


def _same_type(rep, i):
    a, b = str(rep.get("type") or ""), str(i.get("type") or "")
    return a == b or (_ref_missing(rep) and _ref_missing(i)
                      and any(a.startswith(t) for t in _REF_TYPES) and any(b.startswith(t) for t in _REF_TYPES))


def fold_listed(issues):
    """v4.6.4：A 路已「合并立案」（描述里写明同一根因覆盖权2–16…）时，
    同 scope、同类型、位置落在所列权项里的逐项条目并回该条（A-claims 实测：1 条合并 + 14 条逐项重复）。"""
    reps = [i for i in issues if isinstance(i, dict) and _alive(i)
            and re.search(r"合并立案|同一根因|共\s*\d+\s*项", str(i.get("description") or ""))]
    drop = set()
    for rep in reps:
        cl = _listed_claims(str(rep.get("description") or ""))
        if len(cl) < 2:
            continue
        for i in issues:
            if i is rep or id(i) in drop or not isinstance(i, dict) or not _alive(i):
                continue
            if _scope(i) != _scope(rep) or not _same_type(rep, i):
                continue
            try:
                n = int(re.search(r"\d+", str(_loc(i))).group())
            except (AttributeError, TypeError):
                continue
            if n in cl and _same_root(rep, i):
                for r in _routes(i):
                    if r not in _routes(rep):
                        rep.setdefault("discovered_by", [])
                        if isinstance(rep["discovered_by"], list):
                            rep["discovered_by"].append(r)
                _recompute_route_class(rep)
                rep.setdefault("folded_ids", []).append(i.get("id"))
                drop.add(id(i))
    return [i for i in issues if id(i) not in drop]


def unhide_confirmed(issues):
    """v4.6.4 A：复核判「成立/维持/降级」的条目不得隐藏（234989 实测：主代理手写脚本把
    7 条复核成立的条目——含【0047】【0020】——标成 hidden，报告正文从 41 条掉到 11 条）。
    只有「撤销/不成立/建议不改」才允许不进正文。"""
    for i in issues:
        if not isinstance(i, dict) or i.get("display") != "hidden":
            continue
        rv = str(i.get("review_verdict") or "") + str(i.get("review_status") or "")
        if any(k in rv for k in ("撤销", "不成立", "建议不改", "留档")):
            continue
        if any(k in rv for k in ("成立", "维持", "降级")) or str(i.get("tier") or "").startswith("单源·复核维持"):
            i["display"] = "main"
            i["display_restored"] = "复核成立，不得隐藏"
    return issues


def apply(issues, ws=None, no_dedup=False):
    items = unhide_confirmed(list(issues or []))
    if not no_dedup:
        items = fold_listed(fold_dups(items))
    issues = items
    for i in issues:
        if isinstance(i, dict) and _alive(i) and not i.get("grammar_floor") and is_grammar(i):
            _floor(i)
    if no_dedup:
        return issues
    cand = [k for k, i in enumerate(issues) if isinstance(i, dict) and _alive(i)
            and i.get("grammar_floor") and not i.get("pattern_merged")
            and defect_key(i) and _loc(i) is not None]
    parent = {k: k for k in cand}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a_i, a in enumerate(cand):
        ia = issues[a]
        for b in cand[a_i + 1:]:
            ib = issues[b]
            if _scope(ia) != _scope(ib) or defect_key(ia) != defect_key(ib):
                continue
            la, lb = _loc(ia), _loc(ib)
            if la == lb or lb in _mentions(ia) or la in _mentions(ib):
                parent[find(a)] = find(b)
    groups = {}
    for k in cand:
        groups.setdefault(find(k), []).append(k)
    drop, reps = set(), {}
    for mem in groups.values():
        sc0 = _scope(issues[mem[0]])
        extra = (_extra_locs([issues[k] for k in mem], sc0, ws) if defect_key(issues[mem[0]]) == "缺中" else set())
        extra -= {_loc(issues[k]) for k in mem}
        if len(mem) < 2 and not extra:
            continue
        def rank(k):
            i = issues[k]
            rs = [r.upper() for r in _routes(i)]
            has_a = any(r.startswith("A1") or r.startswith("A2") or r == "G" for r in rs)
            return (1 if i.get("dup_of") else 0, 0 if has_a else 1,
                    0 if str(i.get("src_text") or "").strip() else 1, _loc(i))
        mem.sort(key=rank)
        rep = dict(issues[mem[0]])
        sc = _scope(rep)
        locs = sorted({_loc(issues[k]) for k in mem} | extra)
        routes = []
        for k in mem:
            for r in _routes(issues[k]):
                if r not in routes:
                    routes.append(r)
        rep["discovered_by"] = routes
        best = max((str(issues[k].get("level") or "C") for k in mem), key=lambda x: LEVEL_RANK.get(x, 0))
        if LEVEL_RANK.get(best, 0) > LEVEL_RANK.get(str(rep.get("level") or "C"), 0):
            rep["level"] = best
        tiers = [str(issues[k].get("tier_html") or "") for k in mem if issues[k].get("tier_html") in ("A", "B")]
        if extra:
            rep["pattern_script_added"] = [_fmt(sc, n) for n in sorted(extra)]
        if tiers:
            rep["tier_html"] = max(tiers, key=lambda x: LEVEL_RANK[x])
        rep.pop("dup_of", None)  # 合并后的代表条不能再挂「重复登记」（234989【0020】被误挂 spec-26，md 报告整条消失）
        rep["pattern_merged"] = True
        rep["pattern_locations"] = [_fmt(sc, n) for n in locs]
        rep["merged_ids"] = [issues[k].get("id") or issues[k].get("issue_id") for k in mem]
        n_loc = len(locs)
        head = (f"【同型 {n_loc} 处：{'、'.join(rep['pattern_locations'])}；{len(mem)} 条合并】"
                if n_loc > 1 else f"【{len(mem)} 路同报合并】")
        if extra:
            head = head[:-1] + f"；其中 {'、'.join(rep['pattern_script_added'])} 由脚本按同型句式补出】"
        rep["description"] = head + str(rep.get("description") or "")
        reps[mem[0]] = rep
        drop.update(mem[1:])
    return [reps.get(k, i) for k, i in enumerate(issues) if k not in drop]

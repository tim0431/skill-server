#!/usr/bin/env python3
"""apply_scorer_v2.py —— 零依赖纯 Python 打分器 v2（GBT2）复核后置二值分栏器。

原则：
- 严格二值输出：只留「需要改」与「复核排除」，绝不引入「待核验 / 可选润色」等中间态；
- 硬护栏保护：永不动 source=original、dup_of 重复项；永不捞回硬驳回条目（引文不存在、固定套语、权利要求拆句、白名单虚词、改前改后相同、复核明言无需修改/不属缺陷）；
- 零外部依赖（纯 Python 标准库，无 numpy），单案耗时 < 10 ms、0 token。
"""
from __future__ import annotations

import argparse
import bisect
import difflib
import json
import math
import os
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_MODEL = HERE / "scorer_v2_model.json"

ROUTES = ["A1", "A2", "M", "T", "G", "P", "C", "L", "D"]
TYPE_RULES = [
    ("漏译", r"漏译|漏句|缺译"),
    ("多译", r"多译|增译"),
    ("数字编号", r"数字|数值|编号|附图标记|符号|单位|上下标"),
    ("错译", r"错译|误译|译错"),
    ("术语", r"术语"),
    ("平行句型", r"平行句|句型|表述不统一|一致性"),
    ("语体", r"语体|句式|欧化|措辞|表达"),
    ("语病", r"病句|语法|句子不成立|残缺|杂糅|搭配"),
    ("关系", r"施受|修饰|关系|限定|情态|范围|管辖|量化|保护范围"),
    ("标点格式", r"标点|格式|括号|全半角"),
]
KW = {
    "kw_语病": r"语病|成分残缺|读不通|句式杂糅|搭配不当|不成立",
    "kw_漏译": r"漏译|未译|缺译",
    "kw_错译": r"错译|误译|意思不同|含义不同|理解错",
    "kw_关系": r"施受|修饰|管辖|限定|情态|被动|主动",
    "kw_措辞": r"仅措辞|措辞|更顺|润色|偏好|更地道|更自然|风格",
    "kw_无需": r"无需|无须|不必|保留现译|无误|正确",
    "kw_同档": r"同档|同义|均可|皆可",
    "kw_套语": r"固定句式|套语|栏目|标题",
    "kw_统一": r"统一|一致|不一致|前后",
    "kw_原文即": r"原文即|原文本身|忠实原文|照译",
    "kw_数字": r"数字|数值|编号|单位|范围",
    "kw_术语表": r"术语表|客户",
    "kw_依据": r"依据：|原文「",
}
FUNC_CHARS = set("的地得了在中于和与及以等之其所而或并且对把被将从向为是也都就")
HARD_REJECT_RE = re.compile(
    r"不存在|无引用|反向修改冲突|反向冲突|多数派保留|已是多数|多数译法|主流译法|向少数译法|固定套语|句中加句号|写法相同|白名单|无需修改|无须修改|不属缺陷|译文正确|改前改后一致|脚本预驳回"
)


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def _routes_of(x: dict) -> set[str]:
    rs: set[str] = set()
    dbs = x.get("discovered_by") or []
    if isinstance(dbs, str):
        dbs = [dbs]
    for t in dbs:
        u = str(t).upper()
        if "EXPAND" in u:
            rs.add("EXPAND")
            continue
        if "DET_AUDIT" in u:
            rs.add("DET")
            continue
        m = re.search(r"(A1|A2)", u)
        if m:
            rs.add(m.group(1))
            continue
        m = (
            re.match(r"(?:AGENT)?([MTGPCLD])\b", u)
            or re.match(r"(?:AGENT)?([MTGPCLD])[-_]", u)
            or re.fullmatch(r"(?:AGENT)?([MTGPCLD])", u)
        )
        if m:
            rs.add(m.group(1))
    return rs


def _type_class(x: dict) -> str:
    t = f"{x.get('type') or ''} {x.get('type_agent') or ''}"
    for name, pat in TYPE_RULES:
        if re.search(pat, t):
            return name
    return "其他"


def _parse_change(x: dict) -> dict | None:
    olds, news = [], []
    for r in x.get("replacements") or []:
        if isinstance(r, dict):
            olds.append(str(r.get("old") or ""))
            news.append(str(r.get("new") or ""))
    if not olds:
        m = re.search(r"将「([\s\S]*?)」改为「([\s\S]*?)」", str(x.get("suggestion") or ""))
        if m:
            olds, news = [m.group(1)], [m.group(2)]
    o, n = "".join(olds), "".join(news)
    if not o and not n:
        return None
    sm = difflib.SequenceMatcher(None, o, n)
    changed = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            changed.append(o[i1:i2] + n[j1:j2])
    ch = "".join(changed)
    return {
        "len_old": len(o),
        "len_new": len(n),
        "edit_chars": len(ch),
        "ratio": sm.ratio() if (o or n) else 1.0,
        "func_only": bool(ch) and all(c in FUNC_CHARS or not c.strip() or re.match(r"[，,。、；;：:]", c) for c in ch),
    }


def _diff_parts(x: dict) -> tuple[str, str]:
    olds, news = [], []
    for r in x.get("replacements") or []:
        if isinstance(r, dict):
            olds.append(str(r.get("old") or ""))
            news.append(str(r.get("new") or ""))
    if not olds:
        m = re.search(r"将「([\s\S]*?)」改为「([\s\S]*?)」", str(x.get("suggestion") or ""))
        if m:
            olds, news = [m.group(1)], [m.group(2)]
    o, n = "".join(olds), "".join(news)
    dels, ins = [], []
    if o or n:
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, n, autojunk=False).get_opcodes():
            if tag != "equal":
                dels.append(o[i1:i2])
                ins.append(n[j1:j2])
    return "".join(dels), "".join(ins)


def _unit_of(x: dict) -> tuple[str, int | None]:
    sc = "claims" if str(x.get("scope") or "").startswith("claim") else "spec"
    v = x.get("claim_no") if sc == "claims" else x.get("paragraph")
    if v in (None, "", "None"):
        v = x.get("location")
    m = re.search(r"\d+", str(v or ""))
    return sc, (int(m.group(0)) if m else None)


def _sigmoid(z: float) -> float:
    if z >= 30.0:
        return 1.0
    if z <= -30.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-z))


class ScorerV2:
    def __init__(self, model_path: Path | None = None):
        p = Path(model_path) if model_path else DEFAULT_MODEL
        self.cfg = json.loads(p.read_text(encoding="utf-8"))
        self.fn: list[str] = self.cfg["feat_names"]
        self.prior: float = float(self.cfg["prior"])
        self.a: float = float(self.cfg["te_smooth"])
        self.te_pat: dict = self.cfg["te_pat"]
        self.te_sig: dict = self.cfg["te_sig"]
        self.base: float = float(self.cfg["base"])
        self.lr: float = float(self.cfg["lr"])
        self.edges: list[list[float]] = self.cfg["edges"]
        self.trees: list = self.cfg["trees"]
        self.default_threshold: float = float(self.cfg.get("default_threshold", 0.175))

    def _build_vec(self, x: dict, unit_cands: int, n_pool: int, src_verbatim: bool) -> list[float]:
        f: dict[str, float] = {}
        rs = _routes_of(x)
        core = rs & set(ROUTES)
        for r in ROUTES + ["EXPAND", "DET"]:
            f[f"route_{r}"] = 1.0 if r in rs else 0.0
        f["n_routes"] = float(len(core))
        f["multi_route"] = 1.0 if len(core) >= 2 else 0.0
        f["only_P"] = 1.0 if core == {"P"} else 0.0
        f["only_M"] = 1.0 if core == {"M"} else 0.0
        tc = _type_class(x)
        for name, _ in TYPE_RULES + [("其他", "")]:
            f[f"type_{name}"] = 1.0 if tc == name else 0.0
        lv = str(x.get("level") or "B").upper()[:1]
        for v in "ABC":
            f[f"level_{v}"] = 1.0 if lv == v else 0.0
        br = str(x.get("b_review") or "")
        for v in ("成立", "降级", "驳回"):
            f[f"b_{v}"] = 1.0 if br == v else 0.0
        bv = str(x.get("b_vote") or "")
        f["vote_flip_keep"] = 1.0 if bv.startswith("驳回/") and not bv.endswith("驳回") else 0.0
        f["vote_double_rej"] = 1.0 if bv == "驳回/驳回" else 0.0
        rv = str(x.get("review_verdict") or "")
        f["rv_keep"] = 1.0 if rv.startswith("维持") else 0.0
        f["rv_withdraw"] = 1.0 if rv.startswith("撤销") else 0.0
        f["qc_yes"] = 1.0 if str(x.get("review_quote_check") or "").startswith("是") else 0.0
        sck = str(x.get("review_src_check") or "")
        f["src_support"] = 1.0 if sck.startswith("支持") else 0.0
        f["src_nosupport"] = 1.0 if sck.startswith("不支持") else 0.0
        tier = str(x.get("tier") or "")
        for key, pat in (
            ("tier_建议改", r"^建议改"),
            ("tier_单源维持", r"复核维持"),
            ("tier_建议不改", r"建议不改"),
            ("tier_撤销", r"撤销|不成立"),
            ("tier_C级", r"C级"),
            ("tier_单语", r"单语"),
            ("tier_不展示", r"不展示"),
        ):
            f[key] = 1.0 if re.search(pat, tier) else 0.0
        f["mono_hint"] = 1.0 if x.get("route_class") == "mono_hint" else 0.0
        n_m = x.get("n_merged")
        if n_m is None:
            n_m = len(x.get("merged_ids") or [])
        f["n_merged"] = float(min(int(n_m or 0), 5))
        f["has_src"] = 1.0 if str(x.get("src_text") or "").strip() else 0.0
        f["src_verbatim"] = 1.0 if src_verbatim else 0.0
        f["scope_claims"] = 1.0 if str(x.get("scope") or "").startswith("claim") else 0.0
        chg = _parse_change(x)
        f["has_fix"] = 1.0 if chg else 0.0
        f["edit_chars_log"] = math.log1p(chg["edit_chars"]) if chg else 0.0
        f["fix_ratio"] = chg["ratio"] if chg else 1.0
        f["func_only"] = 1.0 if (chg and chg["func_only"]) else 0.0
        f["trans_len_log"] = math.log1p(len(str(x.get("trans_text") or "")))
        txt = f"{x.get('b_reason') or ''} {x.get('description') or ''}"
        for k, pat in KW.items():
            f[k] = 1.0 if re.search(pat, txt) else 0.0
        f["unit_cands_log"] = math.log1p(unit_cands)
        f["pool_log"] = math.log1p(n_pool)
        d, n = _diff_parts(x)
        f["chg_del_only"] = 1.0 if d and not n else 0.0
        f["chg_ins_only"] = 1.0 if n and not d else 0.0
        f["chg_sub"] = 1.0 if d and n else 0.0

        vec = [f.get(k, 0.0) for k in self.fn]
        k_pat = f"{d[:6]}→{n[:6]}" if (d or n) else ""
        k_sig = f"{tc}|{'+'.join(sorted(core))}|{br}"
        for k, tbl in ((k_pat, self.te_pat), (k_sig, self.te_sig)):
            if not k or k not in tbl:
                vec.extend([self.prior, 0.0])
            else:
                s_val, n_val = tbl[k]
                vec.extend([(s_val + self.a * self.prior) / (n_val + self.a), math.log1p(max(n_val, 0.0))])
        return vec

    def predict_vec(self, vec: list[float]) -> float:
        bins = [bisect.bisect_right(self.edges[j], vec[j]) for j in range(len(vec))]
        score = self.base
        lr = self.lr
        for node in self.trees:
            while isinstance(node, list):
                node = node[2] if bins[node[0]] <= node[1] else node[3]
            score += lr * node
        return _sigmoid(score)

    def score_issue(self, x: dict, unit_cands: int, n_pool: int, src_verbatim: bool) -> float:
        return self.predict_vec(self._build_vec(x, unit_cands, n_pool, src_verbatim))


def _is_hard_blocked(x: dict) -> bool:
    if str(x.get("b_vote") or "") == "script":
        return True
    if str(x.get("review_quote_check") or "").strip().startswith("否"):
        return True
    if x.get("m_nosrc_archived"):
        return True
    rsn = f"{x.get('b_reason') or ''} {x.get('review_reason') or ''}"
    return bool(HARD_REJECT_RE.search(rsn))


def _is_active(x: dict) -> bool:
    disp = str(x.get("display") or "")
    if disp in ("hidden", "archive"):
        return False
    tier = str(x.get("tier") or "")
    if any(k in tier for k in ("不展示", "不成立", "建议不改", "原文待确认", "重复")):
        return False
    rv = str(x.get("review_verdict") or "")
    if rv.startswith("撤销") or rv.startswith("驳回"):
        return False
    return True


def apply_to_issues(
    issues: list[dict],
    src_norm: str = "",
    threshold: float | None = None,
    model_path: Path | None = None,
    allow_rescue: bool | None = None,
) -> dict:
    """原地对 _final_issues_reviewed.json 的 issues 列表执行打分器 v2 二值分栏（需要改 / 复核排除）。"""
    scorer = ScorerV2(model_path)
    th = scorer.default_threshold if threshold is None else float(threshold)
    eligible = [
        x for x in issues
        if isinstance(x, dict)
        and str(x.get("source") or "translation") != "original"
        and not x.get("dup_of")
        and not x.get("hard_rule_direct")
        and "重复" not in str(x.get("tier") or "")
    ]
    n_pool = len(eligible)
    unit_cnt = Counter(_unit_of(x) for x in eligible)

    stats = {
        "model_version": scorer.cfg.get("version", "scorer-v2"),
        "threshold": th,
        "eligible": n_pool,
        "kept_active": 0,
        "demoted_to_excluded": 0,
        "rescued_to_active": 0,
        "hard_blocked_skipped": 0,
        "rescued_ids": [],
        "demoted_ids": [],
    }
    _do_rescue = (os.environ.get("PP_SCORER_V2_RESCUE", "0") == "1") if allow_rescue is None else bool(allow_rescue)
    for x in eligible:
        sq = _norm_ws(x.get("src_text") or "")
        src_v = bool(sq and src_norm and sq in src_norm) if "src_verbatim" not in x else bool(x["src_verbatim"])
        p = scorer.score_issue(x, unit_cnt[_unit_of(x)], n_pool, src_v)
        x["scorer_v2_prob"] = round(p, 4)
        was_active = _is_active(x)
        if was_active:
            if p < th:
                if x.get("b_reason"):
                    x["b_reason_orig"] = x["b_reason"]
                x["display"] = "archive"
                x["verdict"] = "驳回"
                x["b_verdict"] = "驳回"
                x["review_verdict"] = "撤销"
                x["tier"] = "不成立（复核撤销）"
                x["review_reason"] = f"打分器 v2 复核排除（分值 {p:.2f} < {th:.3f}）"
                x["b_reason"] = x["review_reason"]
                x["scorer_v2_action"] = "demoted"
                stats["demoted_to_excluded"] += 1
                if x.get("id"):
                    stats["demoted_ids"].append(x["id"])
            else:
                x["scorer_v2_action"] = "kept"
                stats["kept_active"] += 1
        else:
            if _do_rescue and p >= th:
                if _is_hard_blocked(x) or not str(x.get("trans_text") or "").strip():
                    x["scorer_v2_action"] = "hard_blocked"
                    stats["hard_blocked_skipped"] += 1
                else:
                    if x.get("b_reason"):
                        x["b_reason_orig"] = x["b_reason"]
                    x["display"] = "main"
                    x["verdict"] = "成立"
                    x["b_verdict"] = "成立"
                    x["review_verdict"] = "维持"
                    x["tier"] = "单源·复核维持"
                    x["review_reason"] = f"打分器 v2 复核维持（分值 {p:.2f} ≥ {th:.3f}）"
                    x["b_reason"] = x["review_reason"]
                    x["scorer_v2_action"] = "rescued"
                    stats["rescued_to_active"] += 1
                    if x.get("id"):
                        stats["rescued_ids"].append(x["id"])
            else:
                x["scorer_v2_action"] = "stayed_excluded"
    return stats


_CONTRADICT_SUG_RE = re.compile(
    r'[「"“]([^」"”]{1,50})[」"”]\s*(?:改为|统一为|修改为|替换为|改译为|改作|→)\s*[「"“]([^」"”]{1,50})[」"”]'
)
_CONTRADICT_DESC_RE = re.compile(
    r'现译为[「「"“]([^」」"”]{1,50})[」」"”][，,\s]*应为[「「"“]([^」」"”]{1,50})[」」"”]'
)
_CONTRADICT_CONSIST_RE = re.compile(r'术语|一致|漂移|统一|平行句|格式|语体|写法')
_CONTRADICT_GLOSSARY_RE = re.compile(r'客户术语表|术语对照|个人术语库|术语库')
_CONTRADICT_STOP = frozenset({
    '可以', '能够', '所述', '上述', '前述', '以下', '以上', '进行', '具有',
    '包括', '包含', '其中', '并且', '以及', '或者', '通过', '利用', '关于',
    '对于', '作为', '成为', '形成', '方式', '方法', '结构', '状态', '部分',
})


def _core_diff_pair(o: str, n: str) -> tuple[str, str]:
    i = 0
    while i < len(o) and i < len(n) and o[i] == n[i]:
        i += 1
    j = 0
    while j < len(o) - i and j < len(n) - i and o[len(o) - 1 - j] == n[len(n) - 1 - j]:
        j += 1
    co = o[i:len(o) - j] if j else o[i:]
    cn = n[i:len(n) - j] if j else n[i:]
    return co.strip(), cn.strip()


def _extract_edit_pairs(x: dict) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    exact: set[tuple[str, str]] = set()
    for r in (x.get('replacements') or []):
        if isinstance(r, dict):
            o = str(r.get('old') or '').strip()
            n = str(r.get('new') or '').strip()
            if o and n and o != n and len(o) <= 50 and len(n) <= 50:
                exact.add((o, n))
    for pat, fld in ((_CONTRADICT_SUG_RE, 'suggestion'), (_CONTRADICT_DESC_RE, 'description')):
        for m in pat.finditer(str(x.get(fld) or '')):
            o, n = m.group(1).strip(), m.group(2).strip()
            if o and n and o != n:
                exact.add((o, n))
    core: set[tuple[str, str]] = set()
    for o, n in exact:
        co, cn = _core_diff_pair(o, n)
        if len(co) >= 2 and len(cn) >= 2 and co != cn and co not in _CONTRADICT_STOP and cn not in _CONTRADICT_STOP:
            core.add((co, cn))
    return exact, core


def _share_src_bigram(items_a: list[dict], items_b: list[dict]) -> bool:
    toks_a: set[str] = set()
    for x in items_a:
        s = str(x.get('src_text') or '')
        for m in re.findall(r'[\u3040-\u30ff\u4e00-\u9fffA-Za-z0-9]{2,}', s):
            for k in range(len(m) - 1):
                toks_a.add(m[k:k + 2])
    if not toks_a:
        return False
    for x in items_b:
        s = str(x.get('src_text') or '')
        for m in re.findall(r'[\u3040-\u30ff\u4e00-\u9fffA-Za-z0-9]{2,}', s):
            for k in range(len(m) - 1):
                if m[k:k + 2] in toks_a:
                    return True
    return False


def _pick_contradiction_winner(
    a: str, b: str, items_ab: list[dict], items_ba: list[dict], full_zh: str
) -> tuple[str, str, int, int, str]:
    """返回 (win_dir, basis, count_a, count_b, count_term_pair)，win_dir 为 ab 或 ba。"""
    gl_ab = any(_CONTRADICT_GLOSSARY_RE.search(f"{x.get('description') or ''} {x.get('b_reason') or ''}") for x in items_ab)
    gl_ba = any(_CONTRADICT_GLOSSARY_RE.search(f"{x.get('description') or ''} {x.get('b_reason') or ''}") for x in items_ba)
    ca_term, cb_term = _core_diff_pair(a, b)
    if len(ca_term) >= 2 and len(cb_term) >= 2 and ca_term not in _CONTRADICT_STOP and cb_term not in _CONTRADICT_STOP:
        qa, qb = ca_term, cb_term
    else:
        qa, qb = a, b
    cnt_a = full_zh.count(qa) if full_zh else 0
    cnt_b = full_zh.count(qb) if full_zh else 0
    term_lbl = f'「{qa}」({cnt_a}次) vs 「{qb}」({cnt_b}次)'
    if gl_ab and not gl_ba:
        return 'ab', '术语表优先', cnt_a, cnt_b, term_lbl
    if gl_ba and not gl_ab:
        return 'ba', '术语表优先', cnt_a, cnt_b, term_lbl
    if cnt_b > cnt_a:
        return 'ab', '全文多数派', cnt_a, cnt_b, term_lbl
    if cnt_a > cnt_b:
        return 'ba', '全文多数派', cnt_a, cnt_b, term_lbl
    def _rank_side(items):
        multi = sum(1 for x in items if len(set(x.get('discovered_by') or [])) >= 2)
        prob = sum(float(x.get('scorer_v2_prob') or 0.0) for x in items) / max(1, len(items))
        first_loc = min((int(x.get('location')) if str(x.get('location') or '').isdigit() else 99999) for x in items)
        return (len(items), multi, round(prob, 4), -first_loc)
    return ('ab' if _rank_side(items_ab) >= _rank_side(items_ba) else 'ba'), '支持度优先', cnt_a, cnt_b, term_lbl


def resolve_contradictions(issues: list[dict], full_zh: str = '') -> dict:
    """拦截同份报告中反向互改冲突（A→B 与 B→A 同时处于有效态），按术语表/全文多数派只保留一方，另一方移入复核排除。"""
    def _eligible_active(x: dict) -> bool:
        if not isinstance(x, dict):
            return False
        if str(x.get('source') or 'translation') == 'original' or x.get('dup_of') or x.get('hard_rule_direct'):
            return False
        if '重复' in str(x.get('tier') or ''):
            return False
        return _is_active(x)

    exact_map: dict[tuple[str, str], list[dict]] = {}
    core_map: dict[tuple[str, str], list[dict]] = {}
    for x in issues:
        if not _eligible_active(x):
            continue
        ex, cr = _extract_edit_pairs(x)
        for p in ex:
            exact_map.setdefault(p, []).append(x)
        for p in cr:
            core_map.setdefault(p, []).append(x)

    excluded_ids: list[str] = []
    conflicts: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()

    def _demote_side(losers: list[dict], keep_a: str, keep_b: str, basis: str, term_lbl: str):
        rsn = f'反向修改冲突排除（{basis}，{term_lbl}，统一保留「{keep_a}→{keep_b}」）'
        for x in losers:
            if not _eligible_active(x):
                continue
            if x.get('b_reason'):
                x.setdefault('b_reason_orig', x['b_reason'])
            x['display'] = 'archive'
            x['verdict'] = '驳回'
            x['b_verdict'] = '驳回'
            x['review_verdict'] = '撤销'
            x['tier'] = '不成立（复核撤销）'
            x['review_reason'] = rsn
            x['b_reason'] = rsn
            x['contradiction_excluded'] = True
            if x.get('id'):
                excluded_ids.append(str(x['id']))

    for kind, mp in (('core', core_map), ('exact', exact_map)):
        for (a, b), ia in list(mp.items()):
            if (b, a) not in mp or (a, b) in seen_pairs or (b, a) in seen_pairs:
                continue
            if kind == 'exact' and (len(a) < 2 or len(b) < 2):
                continue
            act_ab = [x for x in ia if _eligible_active(x)]
            act_ba = [x for x in mp[(b, a)] if _eligible_active(x)]
            if not act_ab or not act_ba:
                continue
            ids_ab = {id(x) for x in act_ab}
            ids_ba = {id(x) for x in act_ba}
            if ids_ab & ids_ba:
                continue
            if kind == 'core':
                both_cons = all(_CONTRADICT_CONSIST_RE.search(str(x.get('type') or '')) for x in act_ab + act_ba)
                if not (both_cons or _share_src_bigram(act_ab, act_ba)):
                    continue
            seen_pairs.add((a, b))
            win, basis, ca, cb, term_lbl = _pick_contradiction_winner(a, b, act_ab, act_ba, full_zh)
            if win == 'ab':
                _demote_side(act_ba, a, b, basis, term_lbl)
                conflicts.append({'kind': kind, 'keep': f'{a}→{b}', 'drop': f'{b}→{a}', 'basis': basis,
                                  'counts': {a: ca, b: cb}, 'dropped_ids': [x.get('id') for x in act_ba]})
            else:
                _demote_side(act_ab, b, a, basis, term_lbl)
                conflicts.append({'kind': kind, 'keep': f'{b}→{a}', 'drop': f'{a}→{b}', 'basis': basis,
                                  'counts': {a: ca, b: cb}, 'dropped_ids': [x.get('id') for x in act_ab]})

    return {'contradiction_pairs': len(conflicts), 'contradiction_excluded': len(excluded_ids),
            'excluded_ids': excluded_ids, 'conflicts': conflicts}


_FAITHFUL_ORDINAL_SRC_RE = re.compile(
    r"(?:第[0-9０-９一二三四五六七八九十]+の前記|[0-9０-９一二三四五六七八九十]+以上の前記|複数の前記)"
)
_FAITHFUL_ORDINAL_CHG_RE = re.compile(
    r"(?:第[0-9０-９一二三四五六七八九十]+所述|所述第[0-9０-９一二三四五六七八九十]+|"
    r"[0-9０-９一二三四五六七八九十]+个?以上的?所述|多个的?所述)"
)


def guard_faithful_ordinal_said(issues: list[dict], src_norm: str = "") -> dict:
    """后置确定性护栏：原文明确作「第Xの前記N／N以上の前記N／複数の前記N」时，
    译文按原语序直译为「第一所述N／2个以上所述N／多个所述N」与原文完全一致，
    若某条仅建议调换「第X所述↔所述第X」或插「的」，自动归入复核排除。"""
    excluded = 0
    for x in issues:
        if not isinstance(x, dict) or not _is_active(x):
            continue
        if str(x.get("source") or "translation") == "original" or x.get("dup_of") or x.get("hard_rule_direct"):
            continue
        # 检查修改对或建议是否属于「第X所述 ↔ 所述第X」或「N个以上所述 ↔ N个以上的所述」
        dels, ins = _diff_parts(x)
        sug = str(x.get("suggestion") or "")
        desc = str(x.get("description") or "")
        reps = x.get("replacements") or []
        is_ord_swap = False
        if reps and all(isinstance(r, dict) for r in reps):
            # 每条替换都只是「第X所述 ↔ 所述第X」或「N个以上所述 ↔ N个以上的所述」
            all_ord = True
            for r in reps:
                o, n = _norm_ws(r.get("old")), _norm_ws(r.get("new"))
                if not o or not n:
                    all_ord = False; break
                o_s = re.sub(r"所述|的", "", o)
                n_s = re.sub(r"所述|的", "", n)
                if not (_FAITHFUL_ORDINAL_CHG_RE.search(o) and _FAITHFUL_ORDINAL_CHG_RE.search(n) and o_s == n_s):
                    all_ord = False; break
            if all_ord:
                is_ord_swap = True
        if not is_ord_swap and _FAITHFUL_ORDINAL_CHG_RE.search(sug + " " + desc):
            # 无结构化 replacements 时，检查 diff 是否仅涉及「所述/的/第X」换位
            if (dels or ins) and re.fullmatch(r"[所述的第0-9０-９一二三四五六七八九十个以上多]+", dels + ins):
                is_ord_swap = True
        if not is_ord_swap:
            continue
        # 必须核实原文中确实存在「第Xの前記 / N以上の前記 / 複数の前記」
        s_local = _norm_ws(x.get("src_text"))
        has_src = bool(_FAITHFUL_ORDINAL_SRC_RE.search(s_local)) or (
            not s_local and bool(_FAITHFUL_ORDINAL_SRC_RE.search(src_norm))
        )
        if not has_src:
            continue
        if x.get("b_reason"):
            x.setdefault("b_reason_orig", x["b_reason"])
        rsn = "与原文「第Xの前記／N以上の前記」语序一致，直译不破坏引用基础，无需修改"
        x["display"] = "archive"
        x["verdict"] = "驳回"
        x["b_verdict"] = "驳回"
        x["review_verdict"] = "撤销"
        x["tier"] = "不成立（复核撤销）"
        x["review_reason"] = rsn
        x["b_reason"] = rsn
        x["faithful_order_excluded"] = True
        excluded += 1
    return {"faithful_order_excluded": excluded}



_OA_DOC_HEADER_RE = re.compile(r"(?:审查意见通知书|驳回决定|补正通知书|检索报告)")
_OA_DOC_META_RE = re.compile(r"(?:申请号|发文序号|国家知识产权局|审查员姓名|审查部门)")
_OA_LAYOUT_TYPE_RE = re.compile(r"(?:分段错位|段落错位|段界|段落/字段错位|段对齐)")
_OA_LAYOUT_DEMAND_RE = re.compile(
    r"(?:"
    r"译者并段|译者移段|译者拆段|段对齐核验"
    r"|独立成段|分两段|为两段|分设二段|移至【\d{3,4}】|分列【|并入【\d{3,4}】|移入【\d{3,4}】|归【\d{3,4}】|放回【\d{3,4}】"
    r"|同段连排|标注【\d{3,4}】|日期回【\d{3,4}】|日期另起【\d{3,4}】|另起【\d{3,4}】"
    r"|并入了译文相邻段|与上段合并|与下段合并|并为一行|分为两行|分两行书写|分两段书写|另起一段"
    r")"
)
_OA_CNIPA_BOILER_RE = re.compile(
    r"(?:"
    r"纸件申请[，,]?\s*回函请寄"
    r"|电子申请[，,]?\s*应当通过"
    r"|除另有规定外[，,]?\s*以纸件等其他形式提交的文件视为未提交"
    r"|北京市海淀区蓟门桥西土城路"
    r"|专利局复审和无效审理部收"
    r"|专利业务办理系统"
    r"|电子专利申请系统"
    r"|本通知书正文部分共有\s*\d+\s*页"
    r")"
)


def detect_oa_workspace(parent: Path, src_norm: str = "") -> bool:
    parent = Path(parent)
    if (parent / "原文_oa.txt").is_file() or (parent / "原文_oa_numbered.txt").is_file():
        return True
    head = (src_norm or "")[:3500]
    if not head:
        for fn in ("原文_spec.txt", "原文_oa_numbered.txt", "原文_oa.txt"):
            fp = parent / fn
            if fp.is_file():
                head = fp.read_text(encoding="utf-8", errors="replace")[:3500]
                break
    return bool(_OA_DOC_HEADER_RE.search(head) and _OA_DOC_META_RE.search(head))


def guard_oa_layout_and_boilerplate(issues: list[dict], is_oa: bool = False) -> dict:
    """v4.8.4 OA 专项护栏（仅在 OA 审查意见/检索报告模式下触发，不影响普通专利说明书/权项）：
    1) 拦截纯 PDF/Word 排版分段差异（分段错位 / 译者并段 / 移段 / 要求拆两段或加临时【00XX】段号）；
    2) 拦截国知局红头与邮寄/电子申请格式页脚被误报为「漏译」。
    """
    if not is_oa:
        return {"oa_guard_layout_demoted": 0, "oa_guard_boilerplate_demoted": 0}
    layout_demoted = 0
    boiler_demoted = 0
    for x in issues:
        if x.get("dup_of") or x.get("hard_rule_direct"):
            continue
        if (x.get("source") or "translation") == "original":
            continue
        if not _is_active(x):
            continue
        tp = str(x.get("type") or "") + " " + str(x.get("type_agent") or "")
        # 仅看复核定稿后的 description（不混入合并前的 description_agent，避免误杀与 L 合并的真漏译/真格式错）
        desc = str(x.get("description") or "")
        sugg = str(x.get("suggestion") or "") + " " + str(x.get("review_min_fix") or "")
        src = str(x.get("src_text") or "")
        blob = desc + " " + sugg

        # 1) 国知局红头 / 邮寄地址 / 电子申请格式页脚漏译
        is_miss = any(k in tp for k in ("漏译", "缺译")) or ("L" in (x.get("discovered_by") or []) and "漏译" in blob)
        src_compact = re.sub(r"\s+", "", src)
        if is_miss and (
            _OA_CNIPA_BOILER_RE.search(src + " " + desc)
            or src_compact in ("国家知识产权局", "中华人民共和国国家知识产权局", "国家知识产权局专利局")
        ):
            x["review_verdict"] = "撤销"
            x["b_verdict"] = "驳回"
            x["verdict"] = "驳回"
            x["review_status"] = "建议不改"
            x["tier"] = "单源·建议不改"
            x["tier_tag"] = "[单源·复核撤销]"
            x["tier_html"] = ""
            x["display"] = "archive"
            x["review_reason"] = "国知局通知书红头或邮寄/电子申请格式页脚，涉外译文惯例不译，不作漏译。"
            x["oa_guard_filtered"] = "cnipa_boilerplate"
            boiler_demoted += 1
            continue

        # 2) OA 纯分段/并段/移段/假段号排版差异
        is_layout_type = bool(_OA_LAYOUT_TYPE_RE.search(tp))
        is_layout_demand = bool(_OA_LAYOUT_DEMAND_RE.search(blob)) and (
            any(k in tp for k in ("格式", "多译", "增译", "分段", "排版", "错位"))
            or ("L" in (x.get("discovered_by") or []) and "漏译" not in tp and "漏译" not in desc)
        )
        # 若只是把某句移入邻段/分两段（无实质错译/漏译），直接归档
        if is_layout_type or is_layout_demand:
            # 严禁误杀真漏译（含 L+A1 合并后 type 仍标「格式」但正文写明「无对应译文/漏译」的条目）
            if not is_layout_type and ("漏译" in tp or "漏译" in desc or "现无对应译文" in desc):
                continue
            x["review_verdict"] = "撤销"
            x["b_verdict"] = "驳回"
            x["verdict"] = "驳回"
            x["review_status"] = "建议不改"
            x["tier"] = "单源·建议不改"
            x["tier_tag"] = "[单源·复核撤销]"
            x["tier_html"] = ""
            x["display"] = "archive"
            x["review_reason"] = "OA 无原生段落号，PDF 与 Word 排版分段/并段差异不作翻译错误，无需拆段或加临时段号。"
            x["oa_guard_filtered"] = "oa_layout_align"
            layout_demoted += 1
    return {
        "oa_guard_layout_demoted": layout_demoted,
        "oa_guard_boilerplate_demoted": boiler_demoted,
    }


_IMG_TBL_OMIT_RE = re.compile(
    r"(?:"
    r"表\s*[0-9０-９一二三四五六七八九十]+(?:[-－—~～][0-9０-９]+)?(?:[^。]{0,16}(?:表注|表头|表格|未译|漏译|缺失|整表|补入|表内数据))"
    r"|(?:六张|多张|全部|整张)?表格(?:及表内数据)?(?:整体)?(?:未译|漏译|缺失)"
    r"|(?:表注|表头|表内数据)(?:[^。]{0,20}(?:未译|漏译|缺失))"
    r"|\[表\s*[0-9０-９]+(?:[-－—][0-9０-９]+)?\]"
    r"|印は.{0,16}(?:行っていない|存在しない|有さない|示す)"
    r")"
)


def detect_embedded_image_trans(parent: Path) -> bool:
    """检查译文 DOCX 是否含未做 OCR 的嵌入图片/对象（常见于图片形式贴入的表格/公式）。"""
    parent = Path(parent)
    for cand in (parent / "file2-parsed.json", parent.parent / "out" / "file2-parsed.json"):
        if cand.is_file():
            try:
                doc = json.loads(cand.read_text(encoding="utf-8", errors="replace"))
                warns = " ".join(str(w) for w in (doc.get("warnings") or []))
                if "嵌入图片/对象" in warns and ("OCR 未实现" in warns or "未做图像文本提取" in warns):
                    return True
            except Exception:
                pass
    for fn in ("译文_spec.txt", "译文_full.txt"):
        fp = parent / fn
        if fp.is_file():
            try:
                if "[嵌入图片/对象" in fp.read_text(encoding="utf-8", errors="replace"):
                    return True
            except Exception:
                pass
    return False


def guard_embedded_image_table_omission(issues: list[dict], has_images: bool = False) -> dict:
    """v4.8.5 (3f404e40)：译文 Word 含未做 OCR 的嵌入图片/对象时，
    拦截针对「整张表格 / 表头 / 表内数据 / 表注未译入」的漏译误报，不伤正文漏译。
    """
    if not has_images:
        return {"img_table_guard_demoted": 0}
    demoted = 0
    for x in issues:
        if x.get("dup_of") or x.get("hard_rule_direct"):
            continue
        if (x.get("source") or "translation") == "original":
            continue
        if not _is_active(x):
            continue
        tp = str(x.get("type") or "") + " " + str(x.get("type_agent") or "")
        if not any(k in tp for k in ("漏译", "缺译", "遗漏")):
            continue
        blob = " ".join(str(x.get(k) or "") for k in ("src_text", "description", "suggestion"))
        if _IMG_TBL_OMIT_RE.search(blob):
            x["review_verdict"] = "撤销"
            x["b_verdict"] = "驳回"
            x["verdict"] = "驳回"
            x["review_status"] = "建议不改"
            x["tier"] = "单源·建议不改"
            x["tier_tag"] = "[单源·复核撤销]"
            x["tier_html"] = ""
            x["display"] = "archive"
            x["review_reason"] = "译文 Word 含未做图像文字识别的嵌入图片/对象（表格多以图片贴入），程序无法读取图内文字，不判为表格或表注漏译，请人工核对原件图片表。"
            x["img_table_guard_filtered"] = True
            demoted += 1
    return {"img_table_guard_demoted": demoted}

def dedup_same_revision(issues: list[dict]) -> dict:
    """同段/同权项内完全相同的改后结果去重合并（如 A1 报「施受与主语」+ G 报「漏译」产出同一 after_text）。"""
    def _rev_sig(x: dict) -> str:
        at = _norm_ws(x.get("after_text"))
        if len(at) >= 8:
            return "AT:" + at
        reps = [
            (_norm_ws(r.get("old")), _norm_ws(r.get("new")))
            for r in (x.get("replacements") or [])
            if isinstance(r, dict) and (r.get("old") or r.get("new"))
        ]
        if reps:
            return "RP:" + "|".join(f"{o}->{n}" for o, n in reps)
        sq = _norm_ws(x.get("src_text"))
        sg = _norm_ws(x.get("suggestion"))
        if len(sq) >= 4 and len(sg) >= 6:
            return f"SS:{sq}|{sg}"
        return ""

    seen: dict[tuple, dict] = {}
    merged = 0
    for x in issues:
        if not isinstance(x, dict) or not _is_active(x):
            continue
        if x.get("dup_of") or str(x.get("source") or "translation") == "original":
            continue
        sc, loc = _unit_of(x)
        if loc is None:
            continue
        sig = _rev_sig(x)
        if not sig:
            continue
        key = (sc, loc, sig)
        prev = seen.get(key)
        if prev is None:
            seen[key] = x
            continue
        # 优先保留硬规则直通、多路或说明更完整者，合并 discovered_by
        def _rank(it: dict):
            dbs = it.get("discovered_by") or []
            n_db = len(set(dbs if isinstance(dbs, list) else [dbs]))
            return (1 if it.get("hard_rule_direct") else 0, n_db, len(str(it.get("description") or "")))
        winner, loser = (x, prev) if _rank(x) > _rank(prev) else (prev, x)
        seen[key] = winner
        w_dbs = winner.get("discovered_by")
        w_dbs = [w_dbs] if isinstance(w_dbs, str) else list(w_dbs or [])
        l_dbs = loser.get("discovered_by")
        l_dbs = [l_dbs] if isinstance(l_dbs, str) else list(l_dbs or [])
        for r in l_dbs:
            if r and r not in w_dbs:
                w_dbs.append(r)
        winner["discovered_by"] = w_dbs
        loser["dup_of"] = str(winner.get("id") or "merged")
        loser["display"] = "hidden"
        loser["tier"] = "重复（已合并）"
        merged += 1
    return {"same_revision_merged": merged}


def _load_full_trans(parent: Path, trans_paths: list[Path] | None = None) -> str:
    if trans_paths:
        return '\n'.join(Path(tp).read_text(encoding='utf-8', errors='replace') for tp in trans_paths if Path(tp).is_file())
    parts = []
    for fn in ('译文_spec.txt', '译文_claims.txt'):
        fp = parent / fn
        if fp.is_file():
            parts.append(fp.read_text(encoding='utf-8', errors='replace'))
    if not parts and (parent / '译文_full.txt').is_file():
        parts.append((parent / '译文_full.txt').read_text(encoding='utf-8', errors='replace'))
    return '\n'.join(parts)


def apply_to_file(
    reviewed_path: Path,
    src_paths: list[Path] | None = None,
    threshold: float | None = None,
    model_path: Path | None = None,
    trans_paths: list[Path] | None = None,
    contradictions_only: bool = False,
) -> dict:
    p = Path(reviewed_path)
    doc = json.loads(p.read_text(encoding="utf-8"))
    issues = doc.get("issues") if isinstance(doc, dict) else doc
    if not isinstance(issues, list):
        return {"ok": False, "error": "issues 格式无效"}
    src_norm = ""
    _src_list = list(src_paths or [])
    if not _src_list:
        for _sf in ("原文_spec.txt", "原文_claims.txt", "原文_full.txt"):
            if (p.parent / _sf).is_file():
                _src_list.append(p.parent / _sf)
    for sp in _src_list:
        sp = Path(sp)
        if sp.is_file():
            src_norm += _norm_ws(sp.read_text(encoding="utf-8", errors="replace"))
    if contradictions_only:
        stats = {'mode': 'post_rules_only'}
    else:
        stats = apply_to_issues(issues, src_norm=src_norm, threshold=threshold, model_path=model_path)
    stats.update(guard_faithful_ordinal_said(issues, src_norm=src_norm))
    stats.update(guard_oa_layout_and_boilerplate(issues, is_oa=detect_oa_workspace(p.parent, src_norm=src_norm)))
    stats.update(guard_embedded_image_table_omission(issues, has_images=detect_embedded_image_trans(p.parent)))
    full_zh = _load_full_trans(p.parent, trans_paths)
    c_stats = resolve_contradictions(issues, full_zh=full_zh)
    stats.update(c_stats)
    stats.update(dedup_same_revision(issues))
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import apply_hard_rules as _ahr
        stats.update(_ahr.apply_to_issues(p.parent, issues))
    except Exception as _ahre:
        stats["hard_rule_error"] = f"{type(_ahre).__name__}: {_ahre}"
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    if not contradictions_only:
        (p.parent / "_scorer_v2_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, **stats}


def main() -> int:
    ap = argparse.ArgumentParser(description="打分器 v2 后置二值分栏器（零依赖纯 Python）")
    ap.add_argument("--issues", required=True, help="_final_issues_reviewed.json 路径")
    ap.add_argument("--src", action="append", default=[], help="原文 txt 路径（可多次传入）")
    ap.add_argument("--threshold", type=float, default=None, help="判定阈值（默认取模型内置 0.175）")
    ap.add_argument("--model", default=None, help="scorer_v2_model.json 路径")
    ap.add_argument("--trans", action="append", default=[], help="译文 txt 路径（用于反向冲突多数派统计）")
    ap.add_argument("--contradictions-only", action="store_true", help="仅运行反向修改冲突拦截，不跑打分器")
    args = ap.parse_args()
    res = apply_to_file(
        Path(args.issues),
        [Path(s) for s in args.src],
        args.threshold,
        Path(args.model) if args.model else None,
        trans_paths=[Path(t) for t in args.trans] if args.trans else None,
        contradictions_only=args.contradictions_only,
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

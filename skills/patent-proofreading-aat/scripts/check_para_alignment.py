#!/usr/bin/env python3
"""段对齐核验（v4.8.1）：原文/译文_spec.txt 挂到同一套段号后，逐段找可疑配对。

可疑 = 译文该段为空（原文该段不是表/图占位），或相邻译文段比本段更像该原文段（段界错开）。
产出 _align_check_spec.json 与 _align_check_spec.md（可疑段及前后各一段，供主代理逐条判定）。
realign_spec_numbering.run 每次都会调用本脚本；也可单独跑：python3 scripts/check_para_alignment.py -w {工作目录}
"""
import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import para_mark  # noqa: E402

_PLACE = re.compile(r"^[\s〔【\[(（]*(?:(?:表|図|图|化|数|式|画像|Table|Fig)[^。．.]{0,12}|嵌入图片/对象[^。．.]{0,30})$")


def _placeholder(t):
    t = t.strip()
    return (not t or len(re.sub(r"[\s〔〕【】\[\]（）()・]", "", t)) <= 6
            or all(_PLACE.match(x.strip()) for x in t.splitlines() if x.strip()))


DOC_MISMATCH = 0.18


def doc_sim(src_text, trans_text, cap=200):
    """整篇是否同一文献：每个译文单元在原文里找最像的段，取中位数。历史正常稿件 ≥0.28，传错文献的 ≤0.10。"""
    # 只有一侧带段号时两侧都按行切：一侧的长段对另一侧的单行，相似度会被段长压低（2a81/419a 同一文献误判 0.146）
    by_para = para_mark.parse(src_text).numbered and para_mark.parse(trans_text).numbered

    def units(x):
        u = [b for _, b in para_mark.parse(x).bodies] if by_para else x.splitlines()
        u = [re.sub(r"\s+", " ", a).strip() for a in u]
        u = [a for a in u if len(re.sub(r"\W", "", a)) >= 15]
        return [u[int(i * len(u) / cap)] for i in range(cap)] if len(u) > cap else u
    S, T = units(src_text), units(trans_text)
    if len(S) < 5 or len(T) < 5:
        return {"median": None, "units": min(len(S), len(T))}
    m = sorted(max(para_mark._pair_sim(a, b) for a in S) for b in T)
    n = len(m)
    return {"median": round((m[(n - 1) // 2] + m[n // 2]) / 2, 3), "units": n,
            "evident": round(sum(x >= para_mark.SIM_EVIDENT for x in m) / n, 2)}


def check(src_text, trans_text, limit_ratio=0.03):
    S = para_mark.parse(src_text)
    T = para_mark.parse(trans_text)
    if not (S.numbered and T.numbered):
        return {"status": "skipped", "reason": "两侧未都带段号"}
    SP, TP = dict(S.bodies), dict(T.bodies)
    ks = sorted(SP)

    def sim(k, x):
        return para_mark._pair_sim(SP[k], x) if x else 0.0

    sus = []
    for i, k in enumerate(ks):
        t = TP.get(k, "")
        pk = ks[i - 1] if i else None
        nk = ks[i + 1] if i + 1 < len(ks) else None
        if _placeholder(SP[k]):
            continue
        if not t.strip():
            kind, a, nb = "empty", 0.0, 0.0
        else:
            a = sim(k, t)
            nb = max([sim(k, TP.get(j, "")) for j in (pk, nk) if j is not None] or [0.0])
            if nb <= a + 0.02:
                continue
            kind = "shifted"
        far = {}
        if kind == "empty":
            bj = max((j for j in TP if j not in (pk, nk, k) and TP[j].strip()),
                     key=lambda j: sim(k, TP[j]), default=None)
            if bj is not None and sim(k, TP[bj]) >= para_mark.SIM_EVIDENT:
                far = {"elsewhere_no": bj, "elsewhere": TP[bj]}
        sus.append(far | {"no": k, "kind": kind, "sim": round(a, 3), "neighbor_sim": round(nb, 3), "verdict": "",
                    "src_prev": SP.get(pk, ""), "src": SP[k], "src_next": SP.get(nk, ""),
                    "trans_prev": TP.get(pk, ""), "trans": t, "trans_next": TP.get(nk, "")})
    lim = max(3, int(limit_ratio * len(ks)))
    status = "review" if len(sus) > lim else ("minor" if sus else "ok")
    return {"status": status, "paras": len(ks), "suspects_n": len(sus), "limit": lim,
            "trans_only": sorted(set(TP) - set(SP)), "suspects": sus}


VERDICTS = ("译者并段", "译者拆段", "译者移段", "漏译", "我方错配", "正常")


def _key(x):
    return (x["no"], x["kind"], x["src"][:80], (x["trans"] or "")[:80])


def _md(r):
    cut = lambda x: (x or "（空）").replace("\n", " ")[:300]
    out = [f"# 段对齐核验：{r['paras']} 段，可疑 {r['suspects_n']} 段（阈值 {r['limit']}，状态 {r['status']}）", ""]
    if r.get("conclusion"):
        out += [f"结论：{r['conclusion']}", ""]
    out += ["逐条判定写入 _align_check_spec.json 对应条目的 verdict：" + " / ".join(VERDICTS), ""]
    for x in r.get("repairs", []):
        out += [f"- 重配【{x['nos'][0]:04d}】～【{x['nos'][-1]:04d}】：" + ("已按原文顺序重切段界（相似度合计 %s → %s）" % (x.get("sim_before"), x.get("sim_after")) if x.get("ok") else "未通过：" + str(x.get("why")))]
    if r.get("repairs"):
        out += [""]
    for x in r.get("suspects", []):
        v = f"　→ **{x['verdict']}**：{x.get('reason', '')}" if x.get("verdict") else ""
        out += [f"## 【{x['no']:04d}】 {'译文为空' if x['kind'] == 'empty' else '段界疑似错开'}"
                f"（本段 {x['sim']} / 相邻 {x['neighbor_sim']}）{v}",
                f"- 原文上段：{cut(x['src_prev'])}", f"- **原文本段**：{cut(x['src'])}", f"- 原文下段：{cut(x['src_next'])}",
                f"- 译文上段：{cut(x['trans_prev'])}", f"- **译文本段**：{cut(x['trans'])}", f"- 译文下段：{cut(x['trans_next'])}"]
        if x.get("elsewhere_no"):
            out += [f"- 译文别处最像的段【{x['elsewhere_no']:04d}】：{cut(x['elsewhere'])}"]
        out += [""]
    return "\n".join(out)


def _conclude(r):
    if r.get("status") == "doc_mismatch":
        return ("原文与译文整篇对不上（逐段最佳匹配中位数 %s，正常稿件在 0.28 以上），疑似传错了文件，不是同一份文献的原文和译文"
                % (r.get("doc_sim") or {}).get("median"))
    if r.get("status") == "unnumbered":
        return "译文没有【NNNN】段号，自动按内容补段号没有通过核验（见 _realign_spec.json），原文与译文的段落配对无法确认"
    sus = r.get("suspects", [])
    if not sus:
        return f"{r['paras']} 段，无可疑段"
    by = {}
    for x in sus:
        by.setdefault(x.get("verdict") or "未判定", []).append("%04d" % x["no"])
    return f"{r['paras']} 段，{len(sus)} 段可疑：" + "；".join(
        f"{v} {len(n)} 段（{'、'.join(n[:8])}{'…' if len(n) > 8 else ''}）" for v, n in by.items())


def _summary(r):
    sus = r.get("suspects", [])
    return {k: r.get(k) for k in ("status", "paras", "suspects_n", "limit", "reason", "conclusion", "ai_review")} | {
        "nos": [x["no"] for x in sus][:30],
        "ours_wrong": [x["no"] for x in sus if x.get("verdict") == "我方错配"],
        "unreviewed": sum(1 for x in sus if not x.get("verdict"))}


_CARD = {"译者并段": "格式", "译者拆段": "格式", "译者移段": "格式", "漏译": "漏译"}


def _near(x, v):
    """问题卡的「现译」：在本段/邻段/别处译文里，取和原文本段最像的那一句（并段时就是被并进邻段的那句）。"""
    if v == "漏译" and not (x.get("trans") or "").strip():
        return ""
    pool = [x.get(k) or "" for k in (("elsewhere",) if v == "译者移段" else ()) + ("trans", "trans_prev", "trans_next")]
    sents = [t for p in pool for t in re.split(r"(?<=[。；])(?![）)])", p) if t.strip()]
    return max(sents, key=lambda t: para_mark._pair_sim(x["src"], t), default="").strip()



_OA_HEADER_RE = re.compile(r"(?:审查意见通知书|驳回决定|补正通知书|检索报告)")
_OA_META_RE = re.compile(r"(?:申请号|发文序号|国家知识产权局|审查员姓名|审查部门)")
_CNIPA_BOILERPLATE_RE = re.compile(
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


def is_oa_mode(base: Path, src_text: str = "") -> bool:
    """判定是否为无原生段号的 OA 审查意见/检索报告模式。"""
    base = Path(base)
    if (base / "原文_oa.txt").is_file() or (base / "原文_oa_numbered.txt").is_file():
        return True
    if not src_text:
        for fn in ("原文_spec.txt", "原文_oa_numbered.txt", "原文_oa.txt"):
            fp = base / fn
            if fp.is_file():
                src_text = fp.read_text(encoding="utf-8", errors="replace")[:3500]
                break
    head = (src_text or "")[:3500]
    return bool(_OA_HEADER_RE.search(head) and _OA_META_RE.search(head))


def is_cnipa_boilerplate(text: str) -> bool:
    """国知局通知书固定红头与页脚邮寄/电子申请说明（涉外译文惯例不译）。"""
    t = re.sub(r"\s+", "", text or "")
    if not t:
        return False
    if t in ("国家知识产权局", "中华人民共和国国家知识产权局", "国家知识产权局专利局"):
        return True
    return bool(_CNIPA_BOILERPLATE_RE.search(text or ""))

def _cards(base, scope, r):
    """判为译者并段/拆段/移段/漏译的段，各出一条问题卡（agentL_{scope}_issues.json，送 B 复核），其余各路不必重复报。
    v4.8.4：OA 模式无原生段号，跳过纯排版并段/拆段/移段卡，且豁免国知局红头/邮寄/电子申请格式页脚。"""
    f = base / f"agentL_{scope}_issues.json"
    oa = is_oa_mode(base)
    out = []
    for x in r.get("suspects", []):
        v = x.get("verdict")
        if v not in _CARD:
            continue
        if oa:
            if v != "漏译":
                continue
            if is_cnipa_boilerplate(x.get("src", "")):
                continue
        where = {"译者并段": "并入了译文相邻段", "译者拆段": "被拆成多段", "漏译": "在译文中找不到",
                 "译者移段": f"被移到了译文【{x.get('elsewhere_no') or 0:04d}】"}[v]
        out.append({"id": f"L-{scope}-{len(out) + 1:02d}", "scope": scope, "para_no": x["no"], "paragraph": x["no"],
                    "claim_no": None, "location": x["no"], "source": "translation", "type": _CARD[v],
                    "description": f"段对齐核验：原文【{x['no']:04d}】的内容{where}（{v}）。{x.get('reason', '')}",
                    "suggestion": ("补译该段内容" if oa else "按原文分段补译") if v == "漏译" else f"按原文分段，把该内容放回【{x['no']:04d}】独立成段",
                    "src_text": x["src"][:200], "trans_text": _near(x, v)[:200],
                    "discovered_by": ["L"]})
    if out:
        f.write_text(json.dumps({"agent_role": "L", "scope": scope,
                                 "coverage": {"total": r.get("paras"), "checked": "段对齐可疑段",
                                              "items_executed": ["段对齐核验"], "skipped": []},
                                 "issues": out}, ensure_ascii=False, indent=1), encoding="utf-8")
    elif f.is_file():
        f.unlink()


def _save(base, scope, r):
    _cards(base, scope, r)
    r["conclusion"] = _conclude(r)
    (base / f"_align_check_{scope}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    (base / f"_align_check_{scope}.md").write_text(_md(r), encoding="utf-8")


def run(base, scope="spec"):
    base = Path(base)
    src, trans = base / f"原文_{scope}.txt", base / f"译文_{scope}.txt"
    if not (src.is_file() and trans.is_file()):
        return {"status": "skipped", "reason": "no files"}
    st, tt = src.read_text(encoding="utf-8"), trans.read_text(encoding="utf-8")
    ds = doc_sim(st, tt)
    if ds["median"] is not None and ds["median"] < DOC_MISMATCH:
        r = {"status": "doc_mismatch", "paras": ds["units"], "suspects_n": 0, "limit": 0, "suspects": [], "doc_sim": ds}
        _save(base, scope, r)
        return _summary(r)
    r = check(st, tt)
    if r["status"] == "skipped" and para_mark.parse(st).numbered and not para_mark.parse(tt).numbered:
        # 原文带段号、译文没有，自动补段号也没采用：没有任何配对依据，不能当作「核验通过」进审阅
        r = {"status": "unnumbered", "paras": len(para_mark.parse(st).bodies), "suspects_n": 0, "limit": 0,
             "suspects": [], "doc_sim": ds}
        _save(base, scope, r)
        return _summary(r)
    if r["status"] == "skipped":
        return _summary(r)
    r["doc_sim"] = ds
    old = base / f"_align_check_{scope}.json"
    try:
        prev = json.loads(old.read_text(encoding="utf-8")) if old.is_file() else {}
    except ValueError:
        prev = {}
    done = {_key(x): x for x in prev.get("suspects", []) if x.get("verdict")}
    for x in r["suspects"]:
        if _key(x) in done:
            x["verdict"], x["reason"] = done[_key(x)]["verdict"], done[_key(x)].get("reason", "")
    if prev.get("ai_review") and all(x.get("verdict") for x in r["suspects"]):
        r["ai_review"] = prev["ai_review"]
    if prev.get("repairs"):
        r["repairs"] = prev["repairs"]
    _save(base, scope, r)
    return _summary(r)


_SYS = """你是日中专利翻译的段落对齐核验员。原文与译文已按段号挂在一起，脚本挑出了可疑段（译文为空，或相邻译文段比本段更像该原文段）。
对每条可疑段，比较原文上/本/下段与译文上/本/下段，只选一个结论：
- 译者并段：原文本段的内容被译者并进了译文的上一段或下一段（内容在，段界不同）
- 译者拆段：原文本段被译者拆成多段，部分内容落在邻段
- 译者移段：原文本段的内容整段出现在译文较远的别处（见「译文别处最像的段」）
- 漏译：原文本段的实质内容在译文本段、邻段和别处都找不到
- 我方错配：译文内容齐全且段落一一对应，只是段号挂错（如本段译文其实对应原文邻段、整体错开一位）
- 正常：本段译文就是原文本段的翻译（相似度低只因表格、公式、符号说明、意译等）
只输出 JSON：{"items":[{"no":段号整数,"verdict":"六选一","reason":"不超过40字的依据"}]}"""


def ai_review(base, chat, scope="spec", batch=10, cap=40):
    """可疑段交模型判定。chat(system, user) -> (text, {"in": 输入词元, "out": 输出词元})。已判过的不再判。"""
    base = Path(base)
    f = base / f"_align_check_{scope}.json"
    if not f.is_file():
        return {"status": "skipped", "reason": "no check file"}
    r = json.loads(f.read_text(encoding="utf-8"))
    todo = [x for x in r.get("suspects", []) if not x.get("verdict")][:cap]
    if not todo:
        return _summary(r)
    cut = lambda x: (x or "（空）").replace("\n", " ")[:400]
    meta = dict(r.get("ai_review") or {})
    meta.setdefault("calls", 0); meta.setdefault("tokens_in", 0); meta.setdefault("tokens_out", 0); meta.setdefault("elapsed", 0.0)
    t0 = time.time()
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        user = "\n\n".join(
            f"### 段号 {x['no']}（{'译文为空' if x['kind'] == 'empty' else '段界疑似错开'}）\n"
            f"原文上段：{cut(x['src_prev'])}\n原文本段：{cut(x['src'])}\n原文下段：{cut(x['src_next'])}\n"
            f"译文上段：{cut(x['trans_prev'])}\n译文本段：{cut(x['trans'])}\n译文下段：{cut(x['trans_next'])}"
            + (f"\n译文别处最像的段（段号 {x['elsewhere_no']}）：{cut(x['elsewhere'])}" if x.get("elsewhere_no") else "")
            for x in part)
        try:
            text, use = chat(_SYS, user)
        except Exception as exc:
            meta["error"] = type(exc).__name__
            break
        meta["calls"] += 1
        meta["tokens_in"] += int(use.get("in") or 0); meta["tokens_out"] += int(use.get("out") or 0)
        m = re.search(r"\{[\s\S]*\}", text or "")
        try:
            items = json.loads(m.group(0)).get("items", []) if m else []
        except ValueError:
            items = []
        got = {int(it.get("no")): it for it in items if str(it.get("no", "")).isdigit() and it.get("verdict") in VERDICTS}
        for x in part:
            fx = (got.get(x["no"]) or {}).get("fix")
            if isinstance(fx, dict) and str(fx.get("start") or "").strip() and str(fx.get("end") or "").strip():
                x["fix"] = {"start": str(fx["start"]).strip(), "end": str(fx["end"]).strip()}
        for x in part:
            if x["no"] in got:
                x["verdict"], x["reason"] = got[x["no"]]["verdict"], str(got[x["no"]].get("reason", ""))[:80]
    meta["elapsed"] = round(meta["elapsed"] + time.time() - t0, 1)
    r["ai_review"] = meta
    _save(base, scope, r)
    return _summary(r)


def _sim(a, b):
    return round(para_mark._pair_sim(a, b), 3) if a and b else 0.0


_CUT = re.compile(r"(?<=[。；！？!?])(?![）)」』”])|\n")


def _nsent(t):
    return max(1, len([x for x in _CUT.split(t or "") if x.strip()]))


def _segment(srcs, full, ratio=1.0):
    """把一段连续译文按原文顺序切给 srcs（每段一截、可为空、不改字不改序）。每段得分 = 锚点相似度
    − 句数差 × 0.1 − 长度比偏离 × 0.15 − 段首不在译文换行处 0.3（日→中一句通常对一句，篇幅比按全文估；
    我方错配多是整行挂错，优先在译文原有换行处切），取总分最大的切法。"""
    import math
    cuts = [0]
    for c in sorted({m.end() for m in _CUT.finditer(full)} | {len(full)}):
        if full[cuts[-1]:c].strip():
            cuts.append(c)
    cuts[-1] = len(full)
    m, p = len(cuts) - 1, len(srcs)
    nl = [bool(re.search(r"\n", re.search(r"\s*$", full[:c]).group() + re.match(r"\s*", full[c:]).group())) for c in cuts]
    sl = [max(1, len(re.sub(r"\s+", "", x))) * ratio for x in srcs]
    sn = [_nsent(x) for x in srcs]
    memo = {}

    def sc(j, a, b):
        if a == b:
            return -0.1 * sn[j] - 0.5
        if (j, a, b) not in memo:
            t = full[cuts[a]:cuts[b]]
            n = max(1, len(re.sub(r"\s+", "", t)))
            memo[(j, a, b)] = (para_mark._pair_sim(srcs[j], t) - 0.1 * abs(_nsent(t) - sn[j])
                               - 0.15 * abs(math.log(n / sl[j]))
                               - (0 if a == 0 or nl[a] else 0.3))
        return memo[(j, a, b)]
    best = [[None] * (m + 1) for _ in range(p + 1)]
    back = [[0] * (m + 1) for _ in range(p + 1)]
    best[0][0] = 0.0
    for j in range(1, p + 1):
        for b in range(m + 1):
            for a in range(b + 1):
                if best[j - 1][a] is None:
                    continue
                v = best[j - 1][a] + sc(j - 1, a, b)
                if best[j][b] is None or v > best[j][b] + 1e-9:
                    best[j][b], back[j][b] = v, a
    bd, b = [m], m
    for j in range(p, 0, -1):
        b = back[j][b]
        bd.append(b)
    bd = bd[::-1]
    out = [full[cuts[bd[j]]:cuts[bd[j + 1]]].strip() for j in range(p)]
    # 把任一段界前后挪 1～2 句，总分最少掉多少：掉得少说明这处段界切哪都差不多，重配不可靠
    margin = 9.0
    for k in range(1, p):
        for d in (-2, -1, 1, 2):
            x = bd[k] + d
            if bd[k - 1] <= x <= bd[k + 1]:
                margin = min(margin, sc(k - 1, bd[k - 1], bd[k]) + sc(k, bd[k], bd[k + 1])
                             - sc(k - 1, bd[k - 1], x) - sc(k, x, bd[k + 1]))
    _segment.margin = margin
    _segment.units = [full[cuts[i]:cuts[i + 1]] for i in range(m)]
    _segment.assign = [j for j in range(p) for _i in range(bd[j], bd[j + 1])]
    return out, sum(_sim(x, y) for x, y in zip(srcs, out))


_SEG_SYS = """你是日中专利译文的段落对齐员。给你原文连续几段（带段号）和同一范围的译文，译文已按原顺序切成编号小单元。
判断每个译文单元翻译的是哪一段原文。只看内容对应关系，不评价译文质量。
规则：单元顺序不能变，所以段号必须从前到后不减；原文某段在译文里确实没有对应内容时可以不出现；每个单元都要归段。
只输出 JSON：{"assign":[每个单元对应的原文段号，按单元顺序]}"""


def _ai_assign(chat, nos, srcs, units, meta):
    """让模型把译文单元归到原文段号。只接受长度对、段号在范围内、不减的结果，否则返回 None。"""
    user = "## 原文\n" + "\n".join(f"【{n:04d}】{t}" for n, t in zip(nos, srcs))
    user += "\n\n## 译文单元\n" + "\n".join(f"<{i + 1}> {u.strip()}" for i, u in enumerate(units))
    t0 = time.time()
    try:
        text, use = chat(_SEG_SYS, user)
    except Exception as exc:
        meta["error"] = type(exc).__name__
        return None
    finally:
        meta["elapsed"] = round(meta.get("elapsed", 0) + time.time() - t0, 1)
    meta["calls"] = meta.get("calls", 0) + 1
    meta["tokens_in"] = meta.get("tokens_in", 0) + int(use.get("in") or 0)
    meta["tokens_out"] = meta.get("tokens_out", 0) + int(use.get("out") or 0)
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        a = [int(x) for x in json.loads(m.group())["assign"]]
    except Exception:
        return None
    if len(a) != len(units) or any(x not in nos for x in a) or any(x > y for x, y in zip(a, a[1:])):
        return None
    return [nos.index(x) for x in a]


def repair(base, scope="spec", chat=None, meta=None):
    """判为我方错配的段：取它所在的那串连续可疑段（前后各多带一段），把这串段的译文连起来，按原文顺序重新切段界
    （只挪段界，不改字、不改语序）；各段相似度之和明显提高才采用。改写前备份 译文_{scope}.prefix.txt。返回处理记录。"""
    base = Path(base)
    f, tf, sf = base / f"_align_check_{scope}.json", base / f"译文_{scope}.txt", base / f"原文_{scope}.txt"
    r = json.loads(f.read_text(encoding="utf-8"))
    sus = {x["no"]: x for x in r.get("suspects", [])}
    wrong = sorted(n for n, x in sus.items() if x.get("verdict") == "我方错配")
    if not wrong:
        return []
    SP = dict(para_mark.parse(sf.read_text(encoding="utf-8")).bodies)
    text0 = tf.read_text(encoding="utf-8")
    T = para_mark.parse(text0)
    nos = [n for n, _b in T.bodies]
    TP = dict(T.bodies)
    pos = {n: i for i, n in enumerate(nos)}
    nz = lambda t: re.sub(r"\s+", "", t or "")
    spans = []
    for n in wrong:
        if n not in pos:
            continue
        a = b = pos[n]
        while a > 0 and nos[a - 1] in sus and sus[nos[a - 1]].get("verdict") != "正常":
            a -= 1
        while b + 1 < len(nos) and nos[b + 1] in sus and sus[nos[b + 1]].get("verdict") != "正常":
            b += 1
        a, b = max(0, a - 1), min(len(nos) - 1, b + 1)
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    log = []
    for a, b in spans:
        rng = [n for n in nos[a:b + 1] if n in SP]
        res = {"nos": rng, "ok": False}
        log.append(res)
        if len(rng) != b - a + 1:
            res["why"] = "段号不在两侧"; continue
        full = "\n".join(TP[n] for n in rng)
        if len(_CUT.findall(full)) > 150:
            res["why"] = "范围过大"; continue
        L = lambda d: sum(len(re.sub(r"\s+", "", v)) for v in d.values())
        new, tot = _segment([SP[n] for n in rng], full, ratio=max(0.3, min(3.0, L(TP) / max(1, L(SP)))))
        units, dp = _segment.units, _segment.assign
        res["units"] = len(units)
        if chat is not None:
            # 脚本按锚点切、模型按语义切，两边切法完全一致才采用；不一致就不改，留给用户确认
            ai = _ai_assign(chat, rng, [SP[n] for n in rng], units, meta if meta is not None else {})
            res["ai_agree"] = ai == dp
            if ai is None:
                res["why"] = "模型没有给出可用的切法"; continue
            if ai != dp:
                res["why"] = "模型与脚本的切法不一致"
                res["diff_units"] = [i + 1 for i, (x, y) in enumerate(zip(ai, dp)) if x != y][:20]
                continue
        elif _segment.margin < 0.4:
            res["why"] = "脚本切法不确定（段界挪一两句分差很小）"; continue
        old = sum(_sim(SP[n], TP[n]) for n in rng)
        res["sim_before"], res["sim_after"], res["margin"] = round(old, 3), round(tot, 3), round(_segment.margin, 3)
        if any(not nz(t) and nz(SP[n]) for n, t in zip(rng, new)):
            # 重配范围里原文有内容、译文切成空段：多半是段界没找准（真漏译整段在错配范围里极少见），不自动定，交用户确认
            res["why"] = "重切后仍有空段：" + "、".join(f"{n:04d}" for n, t in zip(rng, new) if not nz(t) and nz(SP[n])); continue
        if nz("".join(new)) != nz(full):
            res["why"] = "重切后字数不守恒"; continue
        chg = {n for n, t in zip(rng, new) if nz(t) != nz(TP[n])}
        if any(dp[i - 1] != dp[i] and {rng[dp[i - 1]], rng[dp[i]]} <= chg
               and max(len(nz(units[i - 1])), len(nz(units[i]))) < 15 for i in range(1, len(units))):
            # 挪动的段界两侧是很短的行（标题、评价基准 A/B/C 这类分级说明）：内容上分不清归哪段，脚本和模型可能一起切错
            res["why"] = "挪动的段界两侧是很短的行，内容上分不清归属"; continue
        if tot < old + 0.05:
            res["why"] = "重切后相似度没有明显提高"; continue
        res["moved"] = {n: len(t) - len(TP[n]) for n, t in zip(rng, new) if len(t) != len(TP[n])}
        TP.update(zip(rng, new))
        res["ok"] = True
    if any(x["ok"] for x in log):
        bak = base / f"译文_{scope}.prefix.txt"
        if not bak.exists():
            bak.write_text(text0, encoding="utf-8")
        out = para_mark.render_numbered([(n, TP[n]) for n in nos], preamble=T.preamble)
        tf.write_text(out, encoding="utf-8")
        rp = base / f"_realign_{scope}.json"
        if rp.is_file():  # 重挂脚本按指纹判断译文是否被外部改写；这里是自己改的，更新指纹，免得被重挂覆盖
            try:
                d = json.loads(rp.read_text(encoding="utf-8"))
                d["trans_sha"] = hashlib.sha256(out.encode("utf-8")).hexdigest()
                d["repaired_by_align_check"] = [n for x in log if x["ok"] for n in x["nos"]]
                rp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            except ValueError:
                pass
    return log


def gate(base, chat, scope="spec", rounds=2):
    """切批前的段对齐关：可疑段全部交模型判定（失败重试一次）；我方错配自动重配后再核验、再判定。
    返回摘要，blocked 为仍没判完或没配上的段——非空时调用方须暂停任务请用户确认。"""
    base = Path(base)
    if not (base / f"_align_check_{scope}.json").is_file():
        return {"status": "skipped", "reason": "no check file", "blocked": []}
    s = ai_review(base, chat, scope)
    if s.get("unreviewed"):
        s = ai_review(base, chat, scope)
    log, rmeta = [], {}
    for _ in range(rounds):
        if not s.get("ours_wrong"):
            break
        got = repair(base, scope, chat, rmeta)
        log += got
        if not any(x["ok"] for x in got):
            break
        run(base, scope)
        s = ai_review(base, chat, scope)
        if s.get("unreviewed"):
            s = ai_review(base, chat, scope)
    f = base / f"_align_check_{scope}.json"
    r = json.loads(f.read_text(encoding="utf-8"))
    if log:
        r["repairs"] = r.get("repairs", []) + log
        r["repair_ai"] = rmeta
    r["blocked"] = [x["no"] for x in r.get("suspects", []) if x.get("verdict") in ("", None, "我方错配")]
    if r.get("status") == "doc_mismatch":
        r["blocked"] = ["全文（原文与译文疑似不是同一文献）"]
    if r.get("status") == "unnumbered":
        r["blocked"] = ["全文（译文没有段号，自动补段号未通过核验）"]
    _save(base, scope, r)
    return _summary(r) | {"repairs": r.get("repairs", []), "blocked": r["blocked"]}


def main():
    ap = argparse.ArgumentParser(description="段对齐核验")
    ap.add_argument("-w", "--workspace", required=True)
    ap.add_argument("--scope", default="spec")
    a = ap.parse_args()
    print(json.dumps(run(Path(a.workspace), a.scope), ensure_ascii=False))


if __name__ == "__main__":
    main()

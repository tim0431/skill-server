#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 回原文核证的两半：① 按需取原文上下文  ② 校验 B 的引用是否真实（v3.3.10 新增）。

━━ 为什么有这个脚本 ━━
B 是唯一的合并出口，职责里明写两条**必须看原文才能做**的判断：
  · 【source 校验】某 agent 把「原文问题」误标为 translation → B 必须改成 original；
  · 驳回「实际为合理差异（不同上下文的译法差异是原文要求）」的挑战。
但 B 的结构是**不读原文/译文全文**（只读 agent 输出 + 脚本产物 + briefing）。
于是这两条只能靠逻辑推，遇到「原文自身就不一致」时会把原文问题判成译文问题 ——
实测 232766 案：段35（原文同一副词在平行语境用 `通常`／`一般的に` 两种写法）、
段46（原文同一表述用 `上述`／`上記`／`示す`／`示す` 多种）被判成译文术语不统一，
按术语清单改反而**背离原文**。这不是 B 不努力，是它手上没有证据。

━━ 设计（两趟，只多 1 次往返）━━
  趟 1  B 照常仲裁，但对「结论取决于原文」的条目**不下结论**，列进 `need_source_check`：
        [{scope, paragraph|claim_no, question}]  ← 只给位置和疑问，不许猜答案
  补齐  本脚本按位置把**原文段落 + 译文段落**整段取出来（`--requests` 模式）
  趟 2  B 拿到被点名的段落对，逐条给结论（`source_original` / `translation_confirmed`）
  校验  本脚本再核对趟 2 每一句 `src_quote` 是否**逐字存在于原文**（`--check-quotes` 模式）

两步都在本文件里，**用的是同一个定位实现**（直接 `from verify_src_text import
verify_src_text`）—— 本 skill 的历史教训是「同一份数据、多个消费方、各拼各的」，
所以这里的引用校验不另写一份。

⚠️ `--check-quotes` 是**防幻觉闸门**：B 趟 2 说「原文即如此」时必须逐字引原文。
引用核对不过的结论**一律作废**（`quote_verified=false`，且不下发修正），
理由与 `verify_src_text` 驳回虚构 src_text 完全一致 —— 结论可以引申，证据不能编。

用法：
  # ① 取上下文
  python3 scripts/fill_source_context.py -w workspace/{案号} \
      -s workspace/{案号}/原文_spec.txt -c workspace/{案号}/原文_claims.txt \
      -S workspace/{案号}/译文_spec.txt -T workspace/{案号}/译文_claims.txt \
      --requests workspace/{案号}/_b_source_requests.json \
      -o workspace/{案号}/_src_context.json

  # ② 校验 B 趟 2 的引用（-s/-c 用原文）
  python3 scripts/fill_source_context.py -s workspace/{案号}/原文_spec.txt \
      -c workspace/{案号}/原文_claims.txt \
      --check-quotes workspace/{案号}/agentB2_issues.json \
      -o workspace/{案号}/_b2_verified.json

退出码：0 正常 / 1 输入错误 / 2 有请求取不到原文（不阻断，但须在报告里显性告知）
"""

import argparse
import json
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import claim_mark  # 权项标记唯一实现  # noqa: E402
import para_mark   # 段号标记唯一实现    # noqa: E402
from verify_src_text import verify_src_text as _locate  # 引用定位唯一实现  # noqa: E402

# 单侧上下文长度上限：B 只需要判断「原文用的是哪个词／有没有这个结构」，
# 整段通常远小于此值；截断时加显式标记，绝不静默切掉。
CONTEXT_CAP = 2000

# 引用短于该长度时，「找到了」不足以下结论（四个字碰巧出现太容易），
# 须回报为「引用过短」。这是防幻觉闸门的灵敏度下限，不是性能开关。
MIN_QUOTE = 6


# ────────────────────────── 位置解析 ──────────────────────────

def _spec_paras_from(text):
    """从**文本**解析说明书段落（自测与内存调用用，避免为一段文字落盘）。"""
    return para_mark.as_dict(para_mark.parse(text or "", autonumber=True), body=True)


def _claims_from(text):
    """从**文本**解析权利要求（对偶于 `_spec_paras_from`）。"""
    return claim_mark.split_claims(text or "")


def _spec_paras(path):
    if not path:
        return {}
    p = Path(path)
    if not p.exists():
        return {}
    return _spec_paras_from(p.read_text(encoding="utf-8"))


def _claim_paras(path):
    if not path:
        return {}
    p = Path(path)
    if not p.exists():
        return {}
    return _claims_from(p.read_text(encoding="utf-8"))


def _cap(text: str, cap: int = CONTEXT_CAP) -> str:
    text = (text or "").strip()
    if len(text) <= cap:
        return text
    return text[:cap] + f"…［已截断，原长 {len(text)} 字符］"


def _loc_key(req: dict) -> tuple:
    """把请求归一成 (scope, loc)。scope 缺省按有没有 claim_no 推。"""
    scope = str(req.get("scope") or "").strip().lower()
    if not scope:
        scope = "claims" if req.get("claim_no") is not None else "spec"
    if scope in ("claim", "claims"):
        scope = "claims"
        loc = req.get("claim_no", req.get("paragraph"))
    else:
        scope = "spec"
        loc = req.get("paragraph", req.get("para_no", req.get("claim_no")))
    try:
        loc = int(loc)
    except (TypeError, ValueError):
        loc = None
    return scope, loc


def _raw_of(req: dict) -> object:
    """取「B 写下的位置原始值」，用于出问题时对账。

    ⚠️ 为什么必须留原始值：`bad_location` 若只留 `loc=None`，事后就再也说不清
    B 到底写的是「第35段」、`"35,58"`（字符串）、还是干脆没写。2026-09-25 线上实测
    踩到过：核证趟 `resolved=0`，报告只写「位置不存在」，三种成因（超范围／解析不出／
    没给位置）混成一句，**故障不可诊断**，也就无从决定该改提示词还是改解析。
    """
    if req.get("claim_no") is not None:
        return req.get("claim_no")
    for k in ("paragraph", "para_no"):
        if req.get(k) is not None:
            return req.get(k)
    return req.get("locations")


def _req_locations(req: dict) -> list:
    """把一个请求归一成 **三元组** `[(scope, loc, raw), ...]`。

    支持三种写法（真实用途多为第二种）：
      · 单位置   `{"scope":"spec","paragraph":35,"question":"..."}`
      · 多位置   `{"scope":"spec","locations":[35,58],"question":"这两处的原文用词一致吗？"}`
      · 混合     `{"locations":[{"scope":"spec","paragraph":35},{"scope":"claims","claim_no":2}]}`

    多位置是必需的：实测的「原文自身不一致」几乎都是**跨段比较**
    （段35/58 的 通常 vs 一般的に、段31/37/41/46 的 上述 vs 上記），
    只看一段答不出「原文一致吗」。

    第三项 `raw` 只在 `loc is None` 时被消费（落进 bad_location 供对账）；位置正常解析
    出来时它是冗余的，保留是为了让产物自带「B 当时怎么写的」这一层证据。
    """
    raw = req.get("locations")
    if isinstance(raw, list) and raw:
        out = []
        for x in raw:
            if isinstance(x, dict):
                scope, loc = _loc_key(x)
                out.append((scope, loc, _raw_of(x)))
            else:
                base = {"scope": req.get("scope"), "paragraph": x}
                if str(req.get("scope") or "").lower() in ("claim", "claims"):
                    base = {"scope": "claims", "claim_no": x}
                scope, loc = _loc_key(base)
                out.append((scope, loc, x))
        return out
    scope, loc = _loc_key(req)
    return [(scope, loc, _raw_of(req))]


def build_context(requests, src_spec, src_claims, trans_spec, trans_claims):
    """按 (scope, loc) 取原文段落 + 译文段落；同一位置只取一次（缓存去重）。"""
    idx = {
        ("spec", "src"): src_spec, ("spec", "trans"): trans_spec,
        ("claims", "src"): src_claims, ("claims", "trans"): trans_claims,
    }
    cache = {}
    # 记账口径：**实计两个（locations / resolved），其余由差导出**。
    # 2026-09-25 线上实测踩坑：早先只累加 resolved 与 location_missing，而
    # partially_resolved 两边都不计 —— 实测 resolved 6 + unresolved 1 vs locations 9，
    # 注释里那句「不变量」是假的，统计反而无法自证。改为：分类**穷尽**记，
    # 且 `unresolved = locations - resolved` 由构造保证等式恒成立。
    stat = {"requested": 0, "locations": 0, "resolved": 0, "unresolved": 0,
            "partially_resolved": 0, "location_missing": 0, "bad_location": 0,
            "other": 0, "cached_hits": 0, "bad_loc": 0, "truncated": 0,
            "unresolved_raw": []}

    def _get(scope, loc):
        key = (scope, loc)
        if key in cache:
            stat["cached_hits"] += 1
            return cache[key]
        s = idx[(scope, "src")].get(loc, "")
        t = idx[(scope, "trans")].get(loc, "")
        rec = {"scope": scope,
               "paragraph": loc if scope == "spec" else None,
               "claim_no": loc if scope == "claims" else None,
               "src_text": _cap(s), "trans_text": _cap(t),
               "src_chars": len((s or "").strip()),
               "trans_chars": len((t or "").strip())}
        if len((s or "").strip()) > CONTEXT_CAP or len((t or "").strip()) > CONTEXT_CAP:
            stat["truncated"] += 1
        _unit = "段" if scope == "spec" else "权项"
        if not s and not t:
            rec["status"] = "location_missing"
            rec["note"] = (f"{_unit}{loc} 在原文与译文中都不存在"
                           f"（本次送审范围内：原文 {len(idx[(scope, 'src')])} 个位置 / "
                           f"译文 {len(idx[(scope, 'trans')])} 个位置；可能是编号缺失／并项／"
                           "编号错位）—— 不得据此判定「原文为空」")
        else:
            rec["status"] = "resolved"
            miss = [n for n, v in (("原文", s), ("译文", t)) if not v]
            if miss:
                rec["status"] = "partially_resolved"
                _other = "译文" if miss == ["译文"] else "原文"
                # ⚠️ 这里**必须中性**：两侧段数不同既可能是分段口径差异，也可能是
                #    **整段漏译**，而脚本凭段号**区分不出来**。2026-09-25 实测踩到：
                #    线上 B 问的正是段6/28（`unresolved_raw=[6,28]`，partial=2），
                #    而这两个段在本案是**真·整段漏译**（由长度比检查抓到、报告盲区也写明）；
                #    初版 note 却照抄 preflight 的「两侧分段口径不同所致，**不是漏译**」，
                #    等于用一句假安慰把这案最要紧的结论压下去 —— 比不说更坏。
                rec["note"] = (f"仅取到对照一侧，缺失：{'、'.join(miss)}"
                               f" —— {_unit}{loc} 在{_other}侧没有对应段落。"
                               "⚠️ **两种成因凭段号区分不出来**："
                               f"① 两侧分段口径不同（{_other}侧按别的边界分段，**不是漏译**）；"
                               f"② 该段在{_other}侧**整段缺失**（可能是真漏译 —— 实测 232766 的"
                               "段6/段28 即属此类，最后由长度比检查抓到）。"
                               "**既不得据此判定「不是漏译」，也不得判定「就是漏译」**，"
                               "必须回两侧核对实情；同样不得据此判定「原文为空」。")
        cache[key] = rec
        return rec

    out = []
    for req in requests:
        stat["requested"] += 1
        question = str(req.get("question") or req.get("q") or "").strip()
        locs = _req_locations(req)
        items = []
        for scope, loc, raw in locs:
            stat["locations"] += 1
            if loc is None:
                items.append({"scope": scope, "paragraph": None, "claim_no": None,
                              "raw": raw, "status": "bad_location",
                              "note": (f"请求未给**可解析**的段号/权项号（B 写的是 {raw!r}）"
                                       " —— 这是提问方的输出形状问题，**不是「位置不存在」**"),
                              "src_text": "", "trans_text": ""})
                continue
            # 复制一份再挂 raw：`_get` 的返回值是带缓存的共享 dict，
            # 就地改它会让后一个请求的 raw 覆盖前一个（同一位置被两条请求引用时）。
            it = dict(_get(scope, loc))
            it["raw"] = raw
            items.append(it)
        # 逐位置记账：分类穷尽 + unresolved 由差导出 → 不变量恒成立，统计能自证。
        for it in items:
            _s = it.get("status")
            if _s == "resolved":
                stat["resolved"] += 1
            elif _s in ("partially_resolved", "location_missing", "bad_location"):
                stat[_s] += 1
            else:
                stat["other"] += 1
        n_ok = sum(1 for i in items if i.get("status") == "resolved")
        n_miss = sum(1 for i in items if i.get("status") == "location_missing")
        n_bad = sum(1 for i in items if i.get("status") == "bad_location")
        n_part = sum(1 for i in items if i.get("status") == "partially_resolved")
        # 每请求状态 = 该请求内位置的**最差档**；多档并存记 partially_resolved（混合）。
        # 早先写法（`bad_location if (n_bad and not n_ok)` 再依次降级）会把并存的
        # partially_resolved 静默吞掉 —— 位置级的真相不丢，但请求级会误报成单一成因。
        _kinds = [k for k, n in (("bad_location", n_bad), ("location_missing", n_miss),
                                 ("partially_resolved", n_part)) if n]
        rec_status = ("resolved" if not _kinds
                      else _kinds[0] if len(_kinds) == 1 and n_ok == 0
                      else "partially_resolved")
        rec = {"question": question, "locations": items, "status": rec_status}
        # 单位置请求另给顶层 src_text/trans_text，省得消费方再剥一层
        if len(items) == 1:
            rec["scope"] = items[0].get("scope")
            rec["paragraph"] = items[0].get("paragraph")
            rec["claim_no"] = items[0].get("claim_no")
            rec["src_text"] = items[0].get("src_text", "")
            rec["trans_text"] = items[0].get("trans_text", "")
            rec["note"] = items[0].get("note", "")
        out.append(rec)
    stat["contexts"] = len(out)
    stat["bad_loc"] = stat["bad_location"]          # 旧键名，保留兼容
    stat["unresolved"] = stat["locations"] - stat["resolved"]
    # 对账用：把「没取到」的位置连同 **B 写下的原始值** 一起留档，否则故障不可诊断
    stat["unresolved_raw"] = [i.get("raw") for c in out
                              for i in (c.get("locations") or [])
                              if i.get("status") != "resolved"]
    return out, stat


# ────────────────────────── 引用校验 ──────────────────────────

def _ctx_allowed(ctx_doc):
    """从 `_src_context.json` 取出「本次真正送给 B 看过的原文范围」。

    返回 {(scope, loc): src_text}。这是引用校验的**允许范围** —— 判据不是
    「原文里有没有这句话」（那样 B 可以引任何它没看过的段落），而是
    「**你有没有看过这句话**」。后者才是防幻觉真正要拦的东西。
    """
    allowed = {}
    for c in (ctx_doc or {}).get("contexts") or []:
        for it in c.get("locations") or []:
            if it.get("status") == "location_missing":
                continue
            s = it.get("src_text") or ""
            if not s:
                continue
            key = (it.get("scope"), it.get("paragraph") if it.get("scope") == "spec"
                   else it.get("claim_no"))
            allowed[key] = s
    return allowed


def _loc_label(scope, loc):
    return f"{'段' if scope == 'spec' else '权项'}{loc}"


def check_quotes(b2_doc, src_spec, src_claims, ctx_doc=None):
    """逐条核对 B 趟 2 的 src_quote 是否**逐字存在于本次送审的原文段落里**。

    只认 `status == "source_original"` 的条目需要引用（它主张「原文如此」）；
    `translation_confirmed` 是「维持原判」，不需要引用原文来支撑。

    ⚠️ 允许范围是**本次取给 B 看过的段落**（`ctx_doc`），不是「整篇原文」：
      · 跨段比较（本案主用途）下，B 为证明「原文自身不一致」会引**对照那一处**的
        原话（如为段35 的结论去引段58 的 `一般的には`）。若只认「该条自己所在段落」，
        这种引用会被误判为虚构 —— 这是实测踩到的假阴性，也是本函数改成并集判定的原因。
      · 但范围只放到「送审过的段落」为止，**不放开到整篇**：B 收到过明确约束
        「你只看给出的段落对」，放开到整篇等于奖励它引用没看过的地方。
      · 引文在整篇里存在、却不在送审范围内时，判定为**不通过**，并给出可区分的理由
        ——「真实但不在范围内」与「疑似虚构」是两回事，报告上必须分得开。
    """
    corr = list(b2_doc.get("source_corrections") or [])
    allowed = _ctx_allowed(ctx_doc)
    # 未给上下文（旧调用方式）时退回「按声明位置校验」，行为与 v3.3.10 初版一致
    fallback = {("spec", k): v for k, v in src_spec.items()}
    fallback.update({("claims", k): v for k, v in src_claims.items()})
    pool = allowed or fallback
    whole = "\n".join(list(src_spec.values()) + list(src_claims.values()))

    stat = {"total": len(corr), "need_quote": 0, "verified": 0, "failed": 0,
            "too_short": 0, "no_quote": 0, "out_of_scope": 0,
            "scope_basis": "送审段落" if allowed else "全文（未提供送审上下文）"}
    out = []
    for item in corr:
        rec = dict(item)
        status = str(item.get("verdict") or item.get("status") or "").strip()
        rec["quote_verified"] = None
        rec["quote_loc"] = None
        if status not in ("source_original", "original", "source"):
            rec["quote_reason"] = "非「原文如此」结论，不要求引用原文"
            out.append(rec)
            continue
        stat["need_quote"] += 1
        quote = str(item.get("src_quote") or "").strip()
        if not quote:
            stat["no_quote"] += 1
            rec["quote_verified"] = False
            rec["quote_reason"] = "结论主张「原文如此」但未给 src_quote —— 证据缺失，作废"
            out.append(rec)
            continue
        if len(quote.replace(" ", "")) < MIN_QUOTE:
            stat["too_short"] += 1
            rec["quote_verified"] = False
            rec["quote_reason"] = (f"src_quote 仅 {len(quote)} 字符，短于下限 {MIN_QUOTE} "
                                   "—— 偶然命中概率过高，不足以支撑结论")
            out.append(rec)
            continue

        # ①② 查找顺序：先该条声明的位置，再并集里的其它送审位置。
        #     固定成「声明位置优先 + 其余按 (scope, loc) 排序」，保证同一份输入
        #     每次跑出的匹配位置一致 —— 否则同名条目会在两次运行之间「换位置」。
        scope, loc = _loc_key(item)
        own = (scope, loc)
        order = ([own] if own in pool else []) + [k for k in sorted(pool) if k != own]

        hit = None
        for k in order:
            body = pool.get(k) or ""
            if body and quote in body:
                hit = (k, "精确匹配")
                break
        if hit is None:                        # 空白归一后再找一轮
            q = re.sub(r"\s+", "", quote)
            for k in order:
                if q and q in re.sub(r"\s+", "", pool.get(k) or ""):
                    hit = (k, "去空白后匹配（跨行引用）")
                    break

        if hit is not None:
            k, how = hit
            rec["quote_verified"] = True
            rec["quote_loc"] = _loc_label(k[0], k[1])
            cross = ""
            if loc is not None and k != (scope, loc):
                cross = (f"（引用取自{_loc_label(k[0], k[1])}，非本条所在的 "
                         f"{_loc_label(scope, loc)} —— 跨段比对本属正常）")
            rec["quote_reason"] = f"{how}；校验范围：本次送审段落{cross}"
            stat["verified"] += 1
            out.append(rec)
            continue

        # ③ 送审范围里没有 → 再看是否「真实但不在范围内」（两种失败必须能分开）
        q = re.sub(r"\s+", "", quote)
        in_whole = (q and q in re.sub(r"\s+", "", whole))
        rec["quote_verified"] = False
        if in_whole and allowed:
            stat["out_of_scope"] += 1
            stat["failed"] += 1
            rec["quote_reason"] = ("引用在整篇原文中真实存在，但**不在本次送审的段落范围内**"
                                   " —— 不足以支撑对本条的改判（不得引用没看过的段落）")
        else:
            stat["failed"] += 1
            found, reason = _locate(quote, whole, "src_quote")
            rec["quote_reason"] = (f"{reason}（校验范围：本次送审段落）" if not found
                                   else f"未在送审范围内匹配（{reason}）")
        out.append(rec)
    return out, stat


# ────────────────────────── main ──────────────────────────

def _load_requests(path):
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(doc, list):
        return doc
    for key in ("requests", "need_source_check", "source_requests"):
        if isinstance(doc.get(key), list):
            return doc[key]
    return []


def main():
    ap = argparse.ArgumentParser(
        description="B 回原文核证：按需取原文上下文 / 校验 B 的原文引用")
    ap.add_argument("-w", "--workspace", default=None,
                    help="工作目录（用于自动探测 原文_spec/claims、译文_spec/claims）")
    ap.add_argument("-s", "--src-spec", default=None, help="原文（说明书）txt")
    ap.add_argument("-c", "--src-claims", default=None, help="原文（权利要求书）txt")
    ap.add_argument("-S", "--trans-spec", default=None, help="译文（说明书）txt")
    ap.add_argument("-T", "--trans-claims", default=None, help="译文（权利要求书）txt")
    ap.add_argument("--requests", default=None,
                    help="B 趟 1 的 need_source_check JSON（或其所在文件）")
    ap.add_argument("--check-quotes", dest="check_quotes", default=None,
                    help="B 趟 2 的输出 JSON；改走引用校验模式")
    ap.add_argument("--context", default=None,
                    help="[--check-quotes 配套] 本次送审的 _src_context.json；"
                         "引用只承认在送审段落范围内出现过（跨段比对按并集判）")
    ap.add_argument("-o", "--output", required=True, help="输出 JSON 路径")
    args = ap.parse_args()

    # 自动探测：工作目录里常见命名变体
    if args.workspace and not (args.src_spec and args.src_claims):
        w = Path(args.workspace)
        def _pick(*names):
            for n in names:
                for p in sorted(w.glob(n)):
                    return str(p)
            return None
        args.src_spec = args.src_spec or _pick("原文_spec*.txt", "原文_full*.txt")
        args.src_claims = args.src_claims or _pick("原文_claims*.txt", "原文_claim*.txt")
        args.trans_spec = args.trans_spec or _pick("译文_spec*.txt", "译文_full*.txt")
        args.trans_claims = args.trans_claims or _pick("译文_claims*.txt",
                                                       "译文_claim*.txt")

    src_spec, src_claims = _spec_paras(args.src_spec), _claim_paras(args.src_claims)

    if args.check_quotes:
        doc = json.loads(Path(args.check_quotes).read_text(encoding="utf-8"))
        ctx_doc = None
        if args.context and Path(args.context).exists():
            ctx_doc = json.loads(Path(args.context).read_text(encoding="utf-8"))
        items, stat = check_quotes(doc, src_spec, src_claims, ctx_doc)
        payload = {
            "mode": "check_quotes",
            "stats": stat,
            "source_corrections": items,
            # `passed` 是下游唯一该看的开关：只有引用核对通过的修正才可下发
            "passed": [i for i in items if i.get("quote_verified") is True],
        }
        Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
        print("[INFO] 引用校验完成：" + json.dumps(stat, ensure_ascii=False))
        if stat["no_quote"] or stat["failed"] or stat["too_short"]:
            msg = (f"{stat['no_quote']} 条缺引用 / {stat['failed']} 条引用不实 / "
                   f"{stat['too_short']} 条引用过短")
            if stat.get("out_of_scope"):
                msg += f"（其中 {stat['out_of_scope']} 条「真实但不在送审范围内」）"
            print(f"[WARN] {msg} —— 这些修正已作废，不下发")
            return 2
        return 0

    if not args.requests:
        print("[ERROR] 需 --requests（取上下文）或 --check-quotes（校验引用）",
              file=sys.stderr)
        return 1

    try:
        requests = _load_requests(args.requests)
    except (OSError, json.JSONDecodeError) as e:
        print(f"[ERROR] 无法读取请求文件：{e}", file=sys.stderr)
        return 1
    if not requests:
        # 空请求是**正常结局**（B 认为无需回原文），不是错误。
        # 但要显式落盘统计，否则「没跑」与「跑出 0 条」在报告上分不出来。
        payload = {"mode": "context", "stats": {"requested": 0, "resolved": 0,
                                                "unresolved": 0, "deduped": 0,
                                                "bad_loc": 0, "contexts": 0,
                                                "note": "B 未提出回原文核证请求"},
                   "contexts": []}
        Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
        print("[INFO] B 未提出回原文核证请求（0 条）—— 正常结局，非错误")
        return 0

    contexts, stat = build_context(requests, src_spec, src_claims,
                                   _spec_paras(args.trans_spec),
                                   _claim_paras(args.trans_claims))
    stat["src_spec_paras"] = len(src_spec)
    stat["src_claims"] = len(src_claims)
    payload = {"mode": "context", "stats": stat, "contexts": contexts}
    Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    print(f"[INFO] 回原文上下文：" + json.dumps(
        {k: v for k, v in stat.items() if k != "note"}, ensure_ascii=False))
    print(f"[INFO] 记账自证：locations {stat['locations']} = resolved {stat['resolved']} "
          f"+ unresolved {stat['unresolved']}（其中 仅单侧 {stat['partially_resolved']} / "
          f"超范围 {stat['location_missing']} / 段号不可解析 {stat['bad_location']} / "
          f"其他 {stat['other']}）")
    if stat["unresolved"]:
        # ⚠️ 「取不到」有三种完全不同的成因，必须分开说 —— 否则读报告的人只会看到
        #    「位置不存在」，无从决定该改提示词、改解析、还是放宽范围（2026-09-25 实测）。
        _why = []
        if stat["location_missing"]:
            _why.append(f"{stat['location_missing']} 处**超出送审范围**（段号在原/译文两侧都找不到）")
        if stat["bad_location"]:
            _why.append(f"{stat['bad_location']} 处**段号不可解析**（B 写的是 "
                        f"{stat['unresolved_raw'][:6]!r} 之类，非纯数字）")
        if stat["partially_resolved"]:
            # ⚠️ 同样**不得中性缺失**：单侧缺段既可能是分段口径差异、也可能是**真·整段漏译**
            #    （2026-09-25 实测：B 问的段6/28 正是本案真漏译）。这里若写成
            #    「该侧分段口径不同，不是漏译」，就等于在**控制台**再散一次假安慰。
            _why.append(f"{stat['partially_resolved']} 处**仅取到单侧**"
                        "（**成因未定**：可能两侧分段口径不同，也可能是该段整段缺失／"
                        "真漏译 —— 须回两侧核对，两种结论都不许下）")
        if stat["other"]:
            _why.append(f"{stat['other']} 处状态未知")
        print(f"[WARN] {stat['unresolved']} 处位置未取到：{'；'.join(_why)}")
        print("       不阻断，但须在报告中显性告知；**不得当作「原文为空」**"
              "，也不得据此判定「译文漏译」")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

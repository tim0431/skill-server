#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fill_source_context.py 自测：取原文上下文 + 防幻觉引用闸门（v3.3.10 新增）。

为什么值得固化：这个脚本的两半都不产生「可读的错」，只产生**语义上错的结果**——
  · 取上下文取错段落 → B 拿着别的段去核证，结论看着有依据其实错的；
  · 引用闸门放宽到整篇 → B 可以引用它**从没被展示过**的段落，防幻觉形同虚设；
  · 闸门收紧到「只认声明位置」→ 跨段比对（本案主用途）的真引用被误判为虚构。
三种都不会报错、不会返回非零码，只会静默给出错误结论 —— 故固化为可执行用例。

设计红线（写进用例）：**判据是「你有没有看过这句话」，不是「原文里有没有这句话」。**
引文真实但不在本次送审范围内 → 不通过，且理由必须与「疑似虚构」区分得开。

用法：
  python3 scripts/test_fill_source_context.py          # 纯合成，无需外部文件
  python3 scripts/test_fill_source_context.py 原文.txt 译文.txt   # 追加一套真实数据冒烟
退出码：0 全过 / 1 有失败。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import fill_source_context as F  # noqa: E402

PASS = FAIL = 0


def eq(got, want, label):
    global PASS, FAIL
    if got == want:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}\n       got ={got!r}\n       want={want!r}")


# ── 合成语料：模拟「原文自身用词不一致」这一真实情形 ──
SRC_SPEC = "\n".join([
    "【0001】本発明の第1の実施形態は、記憶装置に関する。",
    "【0002】前記記憶装置は、複数の記憶素子を備える。",
    "【0031】上述したように、電圧ＶＴＡが変化する。",
    "【0035】通常は、セレクタ４０のオン状態とオフ状態とが交互に繰り返される。",
    "【0037】上述したように、セレクタ４０が断続的にオン状態となる。",
    "【0046】以上のように、本実施形態では、ワード線の電圧を変化させる。",
    "【0058】第１の実施形態と同様に、一般的には、セレクタ４０がオン状態となる。",
])
TRANS_SPEC = "\n".join([
    "【0001】本发明的第一实施方式涉及存储装置。",
    "【0002】所述存储装置具备多个存储元件。",
    "【0031】如上述，电压VTA变化。",
    "【0035】通常，选择器40的接通状态与断开状态交替重复。",
    "【0037】如上述，选择器40断续地成为接通状态。",
    "【0046】如上所述，在本实施方式中，使字线的电压变化。",
    "【0058】与第一实施方式同样地，一般而言，选择器40成为接通状态。",
])
# 这两句是「整篇原文里有、但不在下面送审范围内」的（送审只给 35/58）
Q_37 = "上述したように、セレクタ４０が断続的にオン状態となる。"
Q_35 = "通常は、セレクタ４０のオン状態とオフ状態とが交互に繰り返される。"
Q_58 = "第１の実施形態と同様に、一般的には、セレクタ４０がオン状態となる。"
Q_FAKE = "本発明は上記の課題を解決するためになされたものである。"


def ctx_doc_from(requests):
    """构建一份「送审上下文」产物（与 --requests 模式同构）。"""
    return {"mode": "context",
            "stats": {"requested": len(requests)},
            "contexts": [
                {"question": r.get("question", ""),
                 "locations": [{"scope": r["scope"], "paragraph": L,
                                "claim_no": None, "status": "resolved",
                                "src_text": F._spec_paras_from(SRC_SPEC).get(L, ""),
                                "trans_text": F._spec_paras_from(TRANS_SPEC).get(L, "")}
                               for L in r["locations"]]}
                for r in requests]}


# ════════════════════════════════════════════════════════════
# 1. 位置解析 / 上下文提取
# ════════════════════════════════════════════════════════════

def t_context():
    print("[1] 上下文提取：位置解析 / 多位置 / 去重 / 取不到")
    tmp = tempfile.mkdtemp(prefix="tfc_ctx_")
    try:
        sp, tp = os.path.join(tmp, "s.txt"), os.path.join(tmp, "t.txt")
        with open(sp, "w", encoding="utf-8", newline="") as f:
            f.write(SRC_SPEC)
        with open(tp, "w", encoding="utf-8", newline="") as f:
            f.write(TRANS_SPEC)
        src = F._spec_paras(sp)
        eq(len(src), 7, "按段号切出 7 段")

        reqs = [
            {"scope": "spec", "locations": [35, 58],
             "question": "原文这两处的副词用词一致吗？"},
            {"scope": "spec", "locations": [31, 37, 37, 46],
             "question": "原文这几处分别用什么词？（37 写了两遍，应去重取一次）"},
            {"scope": "spec", "paragraph": 999, "question": "不存在的段"},
            {"scope": "spec", "question": "没给位置"},
        ]
        out, stat = F.build_context(reqs, src, {}, F._spec_paras(tp), {})
        eq(stat["requested"], 4, "受理 4 条请求")
        eq(stat["locations"], 8, "展开出 8 个位置（2 + 4 + 1 + 1）")
        eq(stat["resolved"], 6, "取到 6 处（35,58 / 31,37,37,46，重复位置也计）")
        eq(stat["unresolved"], 2, "取不到 2 处（段999 + 未给位置）")
        eq(stat["resolved"] + stat["unresolved"] == stat["locations"], True,
           "**不变量**：resolved + unresolved == locations（统计能自证不自相矛盾）")
        eq(stat["bad_loc"], 1, "「未给位置」单列 bad_loc = 1")
        eq(stat["cached_hits"], 1, "重复位置命中缓存 1 次")
        eq(out[1]["status"], "resolved", "第二条（多位置）状态 resolved")
        eq(len(out[1]["locations"]), 4, "多位置请求保留 4 个位置")
        eq(out[2]["status"], "location_missing", "段999 → location_missing")
        eq("不得据此判定「原文为空」" in out[2]["locations"][0]["note"], True,
           "取不到时 note 明写「不得当成原文为空」")
        eq(out[3]["status"], "bad_location", "未给位置 → bad_location")
        # 取回的正文必须是**该段**的正文，不能串段
        seg = {i["paragraph"]: i for i in out[0]["locations"]}
        eq("通常は、" in seg[35]["src_text"], True, "段35 取到的是段35 的原文")
        eq("一般的には" in seg[58]["src_text"], True, "段58 取到的是段58 的原文")
        eq("通常は、" in seg[58]["src_text"], False, "段58 不含段35 的文字（不串段）")
        eq(seg[35]["trans_chars"] > 0 and seg[35]["src_chars"] > 0, True,
           "两侧字符数都记下来（能自证不是空字符串）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def t_accounting():
    """记账自证 + 失败可诊断（2026-09-25 线上实测驱动的两条修复）。

    两个坑都是**只在特定形状下才暴露**，所以必须专门造出那个形状：
      · ① 只累加 resolved / location_missing 时，partially_resolved 两边都不计 →
           resolved(6) + unresolved(1) ≠ locations(9)，注释里那句不变量是假的。
           旧夹具**恰好没有 partially_resolved**，于是断言恒真、形同虚设。
      · ② bad_location 只留 loc=None，事后说不清 B 到底写了什么 →
           线上核证趟 resolved=0，报告只写「位置不存在」，无法定位成因。
    """
    print("[1b] 记账自证 + 失败可诊断")
    tmp = tempfile.mkdtemp(prefix="fsc_acct_")
    try:
        sp, tp = os.path.join(tmp, "s.txt"), os.path.join(tmp, "t.txt")
        with open(sp, "w", encoding="utf-8") as f:
            f.write(SRC_SPEC)
        # 译文夹具刻意**缺【0035】**：使段35 变成「仅取到原文侧」= partially_resolved
        with open(tp, "w", encoding="utf-8") as f:
            f.write("\n".join([ln for ln in TRANS_SPEC.split("\n")
                               if "【0035】" not in ln]))
        src = F._spec_paras(sp)
        reqs = [
            {"scope": "spec", "locations": [35, 58], "question": "跨段比较"},
            {"scope": "spec", "paragraph": 999, "question": "超范围"},
            {"scope": "spec", "locations": ["第３１段"], "question": "段号写成中文"},
            {"scope": "spec", "question": "压根没给位置"},
        ]
        out, stat = F.build_context(reqs, src, {}, F._spec_paras(tp), {})

        # ── ① 不变量必须**由构造成立**，而不是靠夹具恰好不触发 ──
        eq(stat["locations"], 5, "展开出 5 个位置（2 + 1 + 1 + 1）")
        eq(stat["resolved"], 1, "只段58 完全取到（段35 译文侧缺）")
        eq(stat["partially_resolved"], 1, "段35 → 仅取到单侧，单列 1 处")
        eq(stat["location_missing"], 1, "段999 → 超范围，单列 1 处")
        eq(stat["bad_location"], 2,
           "「第３１段」（给了但非数字）与「未给位置」都归 bad_location —— "
           "两者同属「提问方的输出形状问题」，靠 raw 值区分（\"第３１段\" vs None）")
        eq(stat["unresolved"], 4, "unresolved 由差导出 = 5 - 1")
        eq(stat["resolved"] + stat["unresolved"] == stat["locations"], True,
           "**不变量**：resolved + unresolved == locations（含 partially_resolved 时也成立）")
        eq(stat["partially_resolved"] + stat["location_missing"]
           + stat["bad_location"] + stat["other"] == stat["unresolved"], True,
           "**分类穷尽**：四种未取到成因之和 == unresolved（没有「谁都不计」的漏网项）")

        # ── ② 失败要说得出「B 当时写的是什么」──
        eq(stat["unresolved_raw"], [35, 999, "第３１段", None],
           "未取到的位置连同**B 写下的原始值**一起留档（顺序＝出现顺序）")
        _bad = [i for c in out for i in c["locations"] if i["status"] == "bad_location"]
        eq(_bad[0]["raw"], "第３１段", "bad_location 保留原始值，不再只留 None")
        eq("不是「位置不存在」" in _bad[0]["note"], True,
           "bad_location 的 note 明写「这是提问方的输出形状问题，不是位置不存在」")

        # ── ③ 单侧缺失必须**中性**：既不能说是漏译、也不能说不是漏译 ──
        #    实测教训：初版照抄 preflight 的「两侧分段口径不同所致，不是漏译」，
        #    而线上该形状对应的段6/28 恰是**真·整段漏译** —— 一句假安慰把本案最要紧的
        #    结论压了下去，比不说更坏。
        _part = [i for c in out for i in c["locations"]
                 if i["status"] == "partially_resolved"][0]
        eq("既不得据此判定「不是漏译」，也不得判定「就是漏译」" in _part["note"], True,
           "仅取到单侧时 note 明写**两种结论都不许下**（成因凭段号区分不出）")
        eq("整段缺失" in _part["note"], True, "note 列出「整段缺失／真漏译」这一可能成因")
        eq("分段口径" in _part["note"], True, "note 同时列出「分段口径不同」这一可能成因")
        eq("不得据此判定「原文为空」" in _part["note"], True,
           "同一句 note 也挡住「原文为空」的误读")

        # ── ④ 请求级状态不得把并存的成因静默吞掉 ──
        eq(out[0]["status"], "partially_resolved",
           "一条请求内 partially_resolved 与 resolved 并存 → 记 partially_resolved")
        eq(out[1]["status"], "location_missing", "全为超范围 → 记 location_missing")
        eq(out[2]["status"], "bad_location", "全为不可解析 → 记 bad_location")
        eq(out[3]["status"], "bad_location", "未给位置 → 记 bad_location")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ════════════════════════════════════════════════════════════
# 2. 引用闸门
# ════════════════════════════════════════════════════════════

def _corr(idx, para, verdict, quote=None, reason="r"):
    c = {"issue_idx": idx, "scope": "spec", "paragraph": para,
         "verdict": verdict, "reason": reason}
    if quote is not None:
        c["src_quote"] = quote
    return c


def t_quotes():
    print("[2] 引用闸门：范围是「送审过的段落」，不是「整篇原文」")
    src = F._spec_paras_from(SRC_SPEC)
    # 送审范围：只有段35 与段58
    ctx = {"contexts": [{"question": "q",
                         "locations": [
                             {"scope": "spec", "paragraph": 35, "claim_no": None,
                              "status": "resolved", "src_text": src[35],
                              "trans_text": ""},
                             {"scope": "spec", "paragraph": 58, "claim_no": None,
                              "status": "resolved", "src_text": src[58],
                              "trans_text": ""}]}]}

    items, stat = F.check_quotes({"source_corrections": [
        _corr(0, 35, "source_original", Q_35, "本段自己的原文"),
        _corr(1, 35, "source_original", Q_58, "为证明不一致去引对照段58 —— 应通过"),
        _corr(2, 46, "source_original", Q_37, "引了没看过的段37 —— 应不通过"),
        _corr(3, 31, "source_original", Q_FAKE, "编造 —— 应不通过"),
        _corr(4, 35, "source_original", "端子", "过短 —— 应不通过"),
        _corr(5, 35, "source_original", None, "没给引用 —— 应不通过"),
        _corr(6, 35, "translation_confirmed", None, "维持原判，不需引用"),
        _corr(7, 35, "unresolved", None, "判不了，不需引用"),
    ]}, src, {}, ctx)
    v = {i["issue_idx"]: i for i in items}
    eq(stat["total"], 8, "共 8 条结论")
    eq(stat["need_quote"], 6, "6 条主张「原文如此」，需要引用")
    eq(stat["verified"], 2, "2 条通过（本段自己的 + 对照段的）")
    eq(stat["out_of_scope"], 1, "1 条「真实但不在送审范围内」单列")
    eq(stat["failed"], 2, "2 条不通过（不在范围 + 编造）")
    eq(stat["too_short"], 1, "1 条引用过短")
    eq(stat["no_quote"], 1, "1 条未给引用")
    eq(stat["scope_basis"], "送审段落", "校验范围标注为「送审段落」")

    eq(v[0]["quote_verified"], True, "idx0 本段原文 → 通过")
    eq(v[0]["quote_loc"], "段35", "idx0 匹配位置 段35")
    eq(v[1]["quote_verified"], True, "idx1 引对照段 → **通过**（跨段比对，不是虚构）")
    eq(v[1]["quote_loc"], "段58", "idx1 匹配位置 段58")
    eq("跨段比对" in v[1]["quote_reason"], True, "idx1 理由写明「跨段比对，属正常」")
    eq(v[2]["quote_verified"], False, "idx2 送审范围外 → 不通过")
    eq("真实存在" in v[2]["quote_reason"]
       and "不在本次送审的段落范围内" in v[2]["quote_reason"], True,
       "idx2 理由与「疑似虚构」区分得开")
    eq("未找到" in v[3]["quote_reason"], True, "idx3 编造 → 理由为「未找到」")
    eq("短于下限" in v[4]["quote_reason"], True, "idx4 过短 → 理由为「短于下限」")
    eq("未给 src_quote" in v[5]["quote_reason"], True, "idx5 缺引用 → 理由为「未给」")
    eq(v[6]["quote_verified"], None, "idx6 非「原文如此」→ 不要求引用（None）")
    eq(v[7]["quote_verified"], None, "idx7 unresolved → 不要求引用（None）")

    # 不给上下文时退回「按声明位置校验」，且范围标注要跟着变
    items2, stat2 = F.check_quotes({"source_corrections": [
        _corr(0, 35, "source_original", Q_35)]}, src, {}, None)
    eq(items2[0]["quote_verified"], True, "无送审上下文时按声明位置校验")
    eq(stat2["scope_basis"], "全文（未提供送审上下文）", "范围标注相应改变")


# ════════════════════════════════════════════════════════════
# 3. CLI 端到端（含 rc 语义与空请求）
# ════════════════════════════════════════════════════════════

def t_cli():
    print("[3] CLI：rc 语义 / 空请求 / 输出结构")
    tmp = tempfile.mkdtemp(prefix="tfc_cli_")
    try:
        sp, tp = os.path.join(tmp, "原文_spec.txt"), os.path.join(tmp, "译文_spec.txt")
        for p, txt in ((sp, SRC_SPEC), (tp, TRANS_SPEC)):
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(txt)
        script = os.path.join(_HERE, "fill_source_context.py")

        def run(args):
            return subprocess.run([sys.executable, script] + args,
                                  capture_output=True, text=True)

        # ① 正常：全部位置取到 → rc 0
        req = os.path.join(tmp, "req.json")
        with open(req, "w", encoding="utf-8") as f:
            json.dump({"requests": [{"scope": "spec", "locations": [35, 58],
                                     "question": "用词一致吗"}]}, f)
        out = os.path.join(tmp, "ctx.json")
        p = run(["-w", tmp, "--requests", req, "-o", out])
        eq(p.returncode, 0, "全部取到 → rc 0")
        doc = json.loads(open(out, encoding="utf-8").read())
        eq(doc["stats"]["resolved"], 2, "产物 stats.resolved = 2")
        eq(len(doc["contexts"]), 1, "产物 contexts = 1 条")
        eq(doc["contexts"][0]["locations"][0]["paragraph"], 35, "首位置为段35")

        # ② 有位置取不到 → rc 2（「有发现」，不是执行失败）
        with open(req, "w", encoding="utf-8") as f:
            json.dump({"requests": [{"scope": "spec", "paragraph": 999,
                                     "question": "x"}]}, f)
        p = run(["-w", tmp, "--requests", req, "-o", out])
        eq(p.returncode, 2, "有位置取不到 → rc 2（有发现，非失败）")
        eq(os.path.exists(out), True, "rc=2 时产物照样落盘")

        # ③ 空请求 → rc 0，且产物记录 requested=0（与「没跑」可区分）
        with open(req, "w", encoding="utf-8") as f:
            json.dump({"requests": []}, f)
        p = run(["-w", tmp, "--requests", req, "-o", out])
        eq(p.returncode, 0, "空请求 → rc 0（正常结局）")
        doc = json.loads(open(out, encoding="utf-8").read())
        eq(doc["stats"]["requested"], 0, "产物记录 requested=0")
        eq(doc["contexts"], [], "contexts 为空数组而非缺键")
        eq("note" in doc["stats"], True, "stats 里带 note 说明是「未提出请求」")

        # ④ 引用校验：有作废 → rc 2，passed 只含通过的
        b2 = os.path.join(tmp, "b2.json")
        with open(b2, "w", encoding="utf-8") as f:
            json.dump({"agent_role": "B2", "source_corrections": [
                _corr(0, 35, "source_original", Q_35),
                _corr(1, 35, "source_original", Q_FAKE)]}, f)
        ver = os.path.join(tmp, "ver.json")
        with open(req, "w", encoding="utf-8") as f:
            json.dump({"requests": [{"scope": "spec", "locations": [35, 58]}]}, f)
        run(["-w", tmp, "--requests", req, "-o", out])          # 先产出送审上下文
        p = run(["-s", sp, "--context", out, "--check-quotes", b2, "-o", ver])
        eq(p.returncode, 2, "有作废 → rc 2")
        vd = json.loads(open(ver, encoding="utf-8").read())
        eq(len(vd["source_corrections"]), 2, "逐条保留（含未通过的，便于追溯）")
        eq([i["issue_idx"] for i in vd["passed"]], [0], "passed 只含引用核对通过的")

        # ⑤ 两种模式都不给 → rc 1
        p = run(["-s", sp, "-o", out])
        eq(p.returncode, 1, "既无 --requests 也无 --check-quotes → rc 1")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ════════════════════════════════════════════════════════════
# 4. 真实数据冒烟（可选）
# ════════════════════════════════════════════════════════════

def t_real(src_path, trans_path):
    print("[4] 真实数据冒烟")
    req = {"scope": "spec", "locations": [35, 58],
           "question": "原文这两处的副词用词一致吗？"}
    out, stat = F.build_context([req], F._spec_paras(src_path), {},
                                F._spec_paras(trans_path), {})
    eq(stat["resolved"], 2, "真实案卷：段35/58 均取到")
    seg = {i["paragraph"]: i for i in out[0]["locations"]}
    eq(bool(seg[35]["src_text"]) and bool(seg[58]["src_text"]), True,
       "两侧原文正文非空")
    # 真值断言：本案原文这两处本来就用了不同的词 —— 这正是「回原文核证」要回答的问题
    eq("通常" in seg[35]["src_text"], True, "段35 原文用「通常」")
    eq("一般的" in seg[58]["src_text"], True, "段58 原文用「一般的に」")
    items, st = F.check_quotes({"source_corrections": [
        _corr(0, 35, "source_original", seg[35]["src_text"][:40])]},
        F._spec_paras(src_path), {}, {"contexts": out})
    eq(items[0]["quote_verified"], True, "真实案卷：段35 的原话能通过引用核对")


def main():
    t_context()
    print()
    t_accounting()
    print()
    t_quotes()
    print()
    t_cli()
    if len(sys.argv) >= 3:
        print()
        t_real(sys.argv[1], sys.argv[2])
    print()
    print("=" * 60)
    _total = PASS + FAIL
    if _total < 72:
        print(f"[FAIL] 用例数 {_total} < 72：用例被删除或未注册")
        sys.exit(1)
    print(f"通过 {PASS} / 失败 {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

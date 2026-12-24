#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 回原文核证（v3.3.10 新增 / v3.4.0 补 [S3b][S3c]）的**网页层编排**端到端测试。

⚠️ 这是**网页层**（`runner.py` + `agents.py`）的测试，不是 skill 脚本的测试 ——
   它必须 import 到网页层的 `runner` / `agents`，故本文件落在 skill 包的
   `scripts/_web_layer/`（与 `check_skill_doc.py` 白名单里的 runner.py / agents.py 同一层），
   而**网页层源码放在外面**，由环境变量指路：

     PF_HARNESS  网页层目录（含 runner.py / agents.py / scripts/ / assets/）
     PF_SRV      夹具目录（含 原文_spec.txt / 译文_spec.txt）

   PF_HARNESS 不设时按候选表自动找（服务器 `/opt/skill-server/proofread`、
   本机 `~/.workbuddy/skill-server/proofread`）；PF_SRV 不设时用本文件同级的
   `fixtures/`。

   ⚠️ **夹具为合成件（v3.4.1 起）**：原先是 232766 的真实案卷快照（一度放在
   服务器 `/root/pf_cmp`）—— 既把客户案卷正文留在服务器 home，又让本测试每次
   运行时把案卷**复制进网页层工作目录 9 份**且跑完不删。现改为自造合成夹具 +
   临时工作目录（`tempfile`），跑完即删，服务器上不留案卷。
   合成夹具仍保留本测试硬编码的那 3 句引文（它们本来就写在**本文件里**，
   移进 `fixtures/` 不增加任何暴露面），其余正文均为自造。

   之所以把文件**落在 skill 包里**而不是留在 /tmp：
   v3.3.7 曾把 `probe_align.py` 当作「回归闸门」写进文档，而文件只存在于临时目录、
   事后丢失，等于只有描述没有可执行的闸门 —— 同一个坑不踩第二次。

⚠️ **需要 Python ≥ 3.10**：网页层 `agents.py` 用了 `X | None` 注解，3.9 会在 import
   时报 `TypeError`。skill 脚本本身仍是 3.9+，这条限制只属于本测试（服务器跑 3.12）。

覆盖：

  S1 正常路径 —— 2 条跨段核证请求 → 取到原文 → 趟 2 改判 2 条为 source=original
  S2 防幻觉 —— 趟 2 编造引用 / 引用过短 / 未给引用 → 一律作废、不下发
  S3 位置取不到 —— 请求不存在的段号 → 不阻断、显性记账、不当成「原文为空」
  S4 索引制 —— issue_idx 越界 → 丢弃并计数，不得串行改错条目
  S5 B 未提问 —— 0 条请求是**正常结局**，不是「没跑」
  S6 修正落地 —— apply_source_corrections 只改对应 idx，其它条目分毫不动
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError
import json
import shutil
import sys
import tempfile
from pathlib import Path

import os

_HERE = Path(__file__).resolve().parent
DEFAULT_FIXTURES = _HERE / "fixtures"
# 网页层目录候选（按序取第一个同时含 runner.py 与 agents.py 的）
HARNESS_CANDIDATES = (
    "/opt/skill-server/proofread",
    str(Path.home() / ".workbuddy" / "skill-server" / "proofread"),
)


def _pick_harness():
    env = os.environ.get("PF_HARNESS")
    if env:
        return Path(env).resolve()
    for cand in HARNESS_CANDIDATES:
        p = Path(cand)
        if (p / "runner.py").is_file() and (p / "agents.py").is_file():
            return p
    raise SystemExit("找不到网页层（需含 runner.py + agents.py）。请设 PF_HARNESS=<网页层目录>。\n"
                     "  试过：" + "".join("\n    " + c for c in HARNESS_CANDIDATES))


H = _pick_harness()
SRVDIR = Path(os.environ.get("PF_SRV", str(DEFAULT_FIXTURES))).resolve()
sys.path.insert(0, str(H))
import agents  # noqa: E402
import runner  # noqa: E402

SRC = SRVDIR / "原文_spec.txt"
TRANS = SRVDIR / "译文_spec.txt"
PASS = FAIL = 0
_TMP = None


def eq(got, want, label):
    global PASS, FAIL
    if got == want:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}\n       got ={got!r}\n       want={want!r}")


def mkwork(name):
    """每个用例一个**临时**工作目录 —— 绝不写进网页层目录。

    原先写 `H/ws/<name>`：每次跑闸门都把夹具（当时是真实案卷正文）复制 9 份
    留在网页层工作目录里，跑完还不删 —— 闸门自己成了泄漏面。
    """
    global _TMP
    if _TMP is None:
        _TMP = Path(tempfile.mkdtemp(prefix="pf_srccheck_"))
    w = _TMP / name
    if w.exists():
        shutil.rmtree(w)
    w.mkdir(parents=True)
    shutil.copy(SRC, w / "原文_spec.txt")
    shutil.copy(TRANS, w / "译文_spec.txt")
    return w


def split_of(w):
    return {"src_spec": w / "原文_spec.txt", "trans_spec": w / "译文_spec.txt"}


# 6 条 issue（前 4 条对应实测里被误判的「原文自身不一致」型）
ISSUES = [
    {"scope": "spec", "paragraph": 35, "level": "B", "source": "translation",
     "type": "术语中文统一",
     "description": "「通常」与「一般而言」两种译法并存", "src_text": "通常は、",
     "trans_text": "通常，", "discovered_by": "A2_spec"},
    {"scope": "spec", "paragraph": 46, "level": "C", "source": "translation",
     "type": "术语中文统一",
     "description": "「如上述」与「如上所述」不统一", "src_text": "以上のように、",
     "trans_text": "如上所述，", "discovered_by": "A2_spec"},
    {"scope": "spec", "paragraph": 24, "level": "B", "source": "translation",
     "type": "句式欧化", "description": "并列成分被吊在句末",
     "src_text": "ｘ", "trans_text": "ｙ", "discovered_by": "A2_spec"},
    {"scope": "spec", "paragraph": 45, "level": "B", "source": "translation",
     "type": "中文语体", "description": "比较对象不齐",
     "src_text": "ｘ", "trans_text": "ｙ", "discovered_by": "A2_spec"},
    {"scope": "spec", "paragraph": 39, "level": "C", "source": "translation",
     "type": "中文语体", "description": "直译腔",
     "src_text": "ｘ", "trans_text": "ｙ", "discovered_by": "A2_spec"},
    {"scope": "spec", "paragraph": 25, "level": "B", "source": "translation",
     "type": "中文语体", "description": "端子堆叠",
     "src_text": "ｘ", "trans_text": "ｙ", "discovered_by": "A2_spec"},
]

REQ_CROSS = {"scope": "spec", "locations": [35, 58],
             "question": "原文段35 与段58 的副词用词一致吗？"}
REQ_ABOVE = {"scope": "spec", "locations": [31, 37, 41, 46],
             "question": "原文这几处分别用的是哪个词？"}


def stub_b2(b2_doc, write=True):
    """把趟 2 换成桩：写 _b2_source_check.json 并返回 ok。"""
    def _stub(ctx, b_result, text, on_stage=None):
        if write:
            (ctx.work / agents.ROLE_FILES["B2"]).write_text(
                json.dumps(b2_doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"result": {"ok": True, "raw": b2_doc, "issues": []}, "usage": {}}
    return _stub


def mkb2(corrections, rejections=None):
    return {"agent_role": "B2", "source_corrections": corrections,
            "extra_rejections": rejections or [], "notes": ""}


def s1():
    print("[S1] 正常路径：2 条跨段请求 → 原文取回 → 改判 2 条")
    w = mkwork("s1")
    b_out = {"ok": True, "raw": {"issues": ISSUES,
                                 "need_source_check": [REQ_CROSS, REQ_ABOVE]}}
    doc = mkb2([
        {"issue_idx": 0, "scope": "spec", "paragraph": 35, "from_agent": "A2_spec",
         "topic": "通常/一般而言", "verdict": "source_original",
         "src_quote": "通常は、セレクタ４０のオン状態とオフ状態とが交互に繰り返される。",
         "reason": "原文段35 用「通常」、段58 用「一般的には」，原文自身不一致"},
        {"issue_idx": 1, "scope": "spec", "paragraph": 46, "from_agent": "A2_spec",
         "topic": "如上述/如上所述", "verdict": "source_original",
         "src_quote": "以上のように、本実施形態では、時点ｔ１から時点ｔ２までの第１の期間で",
         "reason": "原文段46 用「以上のように」、段31/37/41 用「上述したように」"},
        {"issue_idx": 3, "scope": "spec", "paragraph": 45, "from_agent": "A2_spec",
         "topic": "比较对象不齐", "verdict": "translation_confirmed",
         "reason": "原文比较对象齐整，译文自身错位，维持原判"},
    ])
    old = runner.agents.run_b2
    runner.agents.run_b2 = stub_b2(doc)
    try:
        ctx = agents.Ctx(w, split=split_of(w), mode="full")
        sc = runner.source_check(w, split_of(w), b_out, ctx, None)
    finally:
        runner.agents.run_b2 = old
    r = sc["report"]
    eq(r["asked"], 2, "受理 2 条核证请求")
    eq(r["locations"], 6, "共 6 个位置（35,58 / 31,37,41,46）")
    eq(r["resolved"], 6, "6 个位置全部取到原文")
    eq(r["unresolved"], 0, "无取不到的位置")
    eq(r["stage"], "ok", "阶段正常结束")
    eq(r["corrections"], 3, "趟 2 给出 3 条结论")
    eq(r["passed"], 2, "2 条通过引用核对（第 3 条是 translation_confirmed，不需引用）")
    eq(r["voided"], 0, "无作废")
    eq(len(sc["passed"]), 2, "passed 下发 2 条")
    # 上下文里必须真的带着原文
    ctxdoc = json.loads((w / "_src_context.json").read_text(encoding="utf-8"))
    p35 = [c for c in ctxdoc["contexts"] if c.get("question", "").startswith("原文段35")]
    eq(bool(p35), True, "取上下文产物里有「段35/58」那条")
    lens = [it["src_chars"] for it in p35[0]["locations"]]
    eq(all(n > 50 for n in lens), True, f"段35/58 原文均非空（字符数 {lens}）")


def s2():
    print("[S2] 防幻觉：编造引用 / 引用过短 / 未给引用 → 一律作废")
    w = mkwork("s2")
    b_out = {"ok": True, "raw": {"issues": ISSUES,
                                 "need_source_check": [REQ_CROSS]}}
    doc = mkb2([
        {"issue_idx": 0, "scope": "spec", "paragraph": 35, "verdict": "source_original",
         "src_quote": "本発明は上記の課題を解決するためになされたものである。",
         "reason": "编造的引用"},
        {"issue_idx": 1, "scope": "spec", "paragraph": 46, "verdict": "source_original",
         "src_quote": "端子", "reason": "引用过短"},
        {"issue_idx": 2, "scope": "spec", "paragraph": 24, "verdict": "source_original",
         "reason": "没给引用"},
        {"issue_idx": 4, "scope": "spec", "paragraph": 39, "verdict": "source_original",
         "src_quote": "通常は、セレクタ４０のオン状態とオフ状態とが交互に繰り返される。",
         "reason": "这条引用是真的，应通过"},
    ])
    old = runner.agents.run_b2
    runner.agents.run_b2 = stub_b2(doc)
    try:
        ctx = agents.Ctx(w, split=split_of(w), mode="full")
        sc = runner.source_check(w, split_of(w), b_out, ctx, None)
    finally:
        runner.agents.run_b2 = old
    r = sc["report"]
    eq(r["corrections"], 4, "趟 2 给出 4 条结论")
    eq(r["passed"], 1, "只有引用真实的那 1 条通过")
    eq(r["voided"], 3, "3 条作废（编造/过短/缺失）")
    eq([c["issue_idx"] for c in sc["passed"]], [4], "通过的正是 idx=4")
    eq("已作废" in (r.get("note") or ""), True, "报告文本显性写明「已作废」")
    # 逐条校验理由可追溯
    v = json.loads((w / "_b2_verified.json").read_text(encoding="utf-8"))
    reasons = {i.get("issue_idx"): i.get("quote_reason", "") for i in v["source_corrections"]}
    eq(reasons[0].find("未找到") >= 0, True, "idx=0 理由：引用在送审范围内未找到")
    eq("短于下限" in reasons[1], True, "idx=1 理由：引用过短")
    eq("未给 src_quote" in reasons[2], True, "idx=2 理由：未给引用")
    eq("跨段比对" in reasons.get(4, ""), True,
       "idx=4 通过核对，且理由写明「引用取自其它送审位置、跨段比对属正常」"
       "（这是本案主用途：为段35 的结论去引段58 的原话）")


def s2b():
    print("[S2b] 送审范围：引用真实但不在送审段落内 → 不通过（可区分理由）")
    w = mkwork("s2b")
    # 只请核证段35 → 送审范围只有段35/58 之外不含段46
    b_out = {"ok": True, "raw": {"issues": ISSUES, "need_source_check": [REQ_CROSS]}}
    doc = mkb2([
        {"issue_idx": 1, "scope": "spec", "paragraph": 46, "verdict": "source_original",
         # 这句话在整篇原文里真实存在（段37），但段37 不在本次送审范围内
         "src_quote": "上述したように、第１の期間では、セレクタ４０が断続的にオン状態となる。",
         "reason": "引用了没看过的那一段"},
    ])
    old = runner.agents.run_b2
    runner.agents.run_b2 = stub_b2(doc)
    try:
        ctx = agents.Ctx(w, split=split_of(w), mode="full")
        sc = runner.source_check(w, split_of(w), b_out, ctx, None)
    finally:
        runner.agents.run_b2 = old
    r = sc["report"]
    eq(r["passed"], 0, "不通过：不得引用没被展示过的段落")
    eq(r["voided"], 1, "计入作废")
    v = json.loads((w / "_b2_verified.json").read_text(encoding="utf-8"))
    reason = v["source_corrections"][0]["quote_reason"]
    eq("真实存在" in reason and "不在本次送审的段落范围内" in reason, True,
       "理由明确区分「真实但不在范围内」与「疑似虚构」")
    eq(v["stats"]["out_of_scope"], 1, "统计单列 out_of_scope")


def s3():
    print("[S3] 位置取不到：不阻断、显性记账、不当成「原文为空」")
    w = mkwork("s3")
    b_out = {"ok": True, "raw": {
        "issues": ISSUES,
        "need_source_check": [REQ_CROSS, {"scope": "spec", "paragraph": 999,
                                          "question": "不存在的段"}]}}
    doc = mkb2([{"issue_idx": 0, "scope": "spec", "paragraph": 35,
                 "verdict": "source_original",
                 "src_quote": "通常は、セレクタ４０のオン状態とオフ状態とが交互に繰り返される。",
                 "reason": "原文自身不一致"}])
    old = runner.agents.run_b2
    runner.agents.run_b2 = stub_b2(doc)
    try:
        ctx = agents.Ctx(w, split=split_of(w), mode="full")
        sc = runner.source_check(w, split_of(w), b_out, ctx, None)
    finally:
        runner.agents.run_b2 = old
    r = sc["report"]
    eq(r["stage"], "ok", "仍有可用上下文 → 照常走趟 2（不因一条取不到而整趟跳过）")
    eq(r["unresolved"], 1, "1 个位置取不到并记账")
    eq(r["resolved"], 2, "其余 2 个位置照常取到")
    ctxdoc = json.loads((w / "_src_context.json").read_text(encoding="utf-8"))
    bad = [c for c in ctxdoc["contexts"] if c.get("status") == "location_missing"]
    eq(len(bad), 1, "取不到的那条状态为 location_missing")
    eq("不得据此判定「原文为空」" in bad[0]["locations"][0]["note"], True,
       "note 明写「不得当成原文为空」")


def s3b():
    """全部位置都没取到 → 报告必须**说得出成因**，否则下一次也查不出来。

    2026-09-25 线上实测：核证趟 resolved=0，报告只有一句「位置不存在」，而
    「超出范围 / 段号不可解析 / 压根没给位置」该修的东西完全不同 —— 等于故障不可诊断。
    """
    print("[S3b] 全线取不到：报告须给出成因细分 + B 写下的原始值")
    w = mkwork("s3b")
    b_out = {"ok": True, "raw": {
        "issues": ISSUES,
        "need_source_check": [
            {"scope": "spec", "locations": [998, 999], "question": "两个不存在的段"},
            {"scope": "spec", "locations": ["第35段"], "question": "段号写成了中文"},
        ]}}
    old = runner.agents.run_b2
    runner.agents.run_b2 = stub_b2([])      # 不该被调用
    try:
        ctx = agents.Ctx(w, split=split_of(w), mode="full")
        sc = runner.source_check(w, split_of(w), b_out, ctx, None)
    finally:
        runner.agents.run_b2 = old
    r = sc["report"]
    eq(r["stage"], "no_context", "一处都没取到 → no_context")
    eq(r["resolved"], 0, "resolved = 0")
    eq(r["asked"], 2, "2 条请求")
    eq(r["locations"], 3, "共 3 个位置")
    eq(r["missing"], 2, "2 处超范围单列")
    eq(r["bad_loc"], 1, "1 处段号不可解析单列")
    eq(r["b2_ran"], False, "没上下文就不该跑趟 2（省一次往返）")
    eq("超出送审范围" in r["note"], True, "note 说出「超范围」这一成因")
    eq("段号不可解析" in r["note"], True, "note 说出「段号不可解析」这一成因")
    eq("第35段" in r["note"], True, "note 带上 B 写下的原始值，可据此改提示词")
    eq("不等于「原文为空」" in r["note"], True, "仍挡住「原文为空」的误读")
    eq("不等于「译文漏译」" in r["note"], True, "也挡住「译文漏译」的误读")
    eq(r["unresolved_raw"], [998, 999, "第35段"], "未取到的原始值按序留档")


def s3c():
    """「仅取到单侧」时 runner 的那句 note 必须**中性**。

    这个分支原先**没有任何测试覆盖** —— 正因为如此，初版那句
    「两侧分段口径不同所致，**不是漏译**」才活了下来，直到线上实测才被发现：
    它对应的段6/段28 恰恰是**真·整段漏译**，一句假安慰会把本案最要紧的结论压下去。

    ⚠️ 形状要**用夹具自带的**，不许人为改夹具：本夹具（232766 实况快照）本身就是
    原文 67 段 / 译文 65 段（= 1..67 去掉 6、28）。早先版本靠「把译文末段删掉」造形状，
    结果连带把覆盖率核销打坏、脚本 rc 非 0，runner 走到 verify_failed 才报错 ——
    测出来的是夹具被改坏，不是被测行为。
    """
    print("[S3c] 仅取到单侧：runner 的 note 不得断言「不是漏译」")
    w = mkwork("s3c")
    import para_mark
    _sd = para_mark.as_dict(para_mark.parse((w / "原文_spec.txt").read_text(encoding="utf-8"),
                                           autonumber=True), body=True)
    _td = para_mark.as_dict(para_mark.parse((w / "译文_spec.txt").read_text(encoding="utf-8"),
                                           autonumber=True), body=True)
    one_sided = sorted(set(_sd) - set(_td))
    eq(one_sided, [6, 28], "夹具自带「原文有 / 译文无」的段号（232766 实况，无需人为制造）")
    b_out = {"ok": True, "raw": {"issues": ISSUES, "need_source_check": [
        {"scope": "spec", "locations": one_sided + [9998],
         "question": "这几段译文对不上，回原文看看"}]}}
    old = runner.agents.run_b2
    runner.agents.run_b2 = stub_b2([])
    try:
        ctx = agents.Ctx(w, split=split_of(w), mode="full")
        sc = runner.source_check(w, split_of(w), b_out, ctx, None)
    finally:
        runner.agents.run_b2 = old
    r = sc["report"]
    eq(r["stage"], "no_context", "仅单侧 + 超范围、无一处完全取到 → no_context")
    eq(r["asked"], 1, "1 条请求")
    eq(r["locations"], 3, "共 3 个位置")
    eq(r["partial"], 2, "段6/段28 记为仅取到单侧")
    eq(r["missing"], 1, "9998 超范围单列")
    eq(r["resolved"], 0, "resolved = 0")
    eq(r["unresolved"], 3, "未取到 3 处（2 单侧 + 1 超范围），由差导出")
    eq(r["unresolved_raw"], [6, 28, 9998], "原始值按序留档（含仅单侧的那两个段号）")
    eq("不是漏译" in r["note"], False,
       "**不得断言「不是漏译」** —— 该形状也可能（本案就是）真·整段漏译")
    eq("成因未定" in r["note"], True, "须写「成因未定」，把两种可能都摆出来")
    eq("整段缺失" in r["note"], True, "须明确列出「整段缺失」这一可能")
    eq("真漏译" in r["note"], True, "须点名「真漏译」，不能含糊成「口径不同」")
    eq("须回两侧核对" in r["note"], True, "须给出下一步动作，而不是给结论")


def s4():
    print("[S4] 索引制：issue_idx 越界 → 丢弃并计数，不串行改错")
    w = mkwork("s4")
    b_out = {"ok": True, "raw": {"issues": ISSUES, "need_source_check": [REQ_CROSS]}}
    doc = mkb2([
        {"issue_idx": 0, "scope": "spec", "paragraph": 35, "verdict": "source_original",
         "src_quote": "通常は、セレクタ４０のオン状態とオフ状態とが交互に繰り返される。",
         "reason": "真"},
        {"issue_idx": 99, "scope": "spec", "paragraph": 35, "verdict": "source_original",
         "src_quote": "通常は、セレクタ４０のオン状態とオフ状態とが交互に繰り返される。",
         "reason": "引用真实、但 issue_idx 越界"},
    ])
    old = runner.agents.run_b2
    runner.agents.run_b2 = stub_b2(doc)
    try:
        ctx = agents.Ctx(w, split=split_of(w), mode="full")
        sc = runner.source_check(w, split_of(w), b_out, ctx, None)
    finally:
        runner.agents.run_b2 = old
    merged = {"issues": [dict(i) for i in ISSUES], "rejected_log": []}
    ap = runner.apply_source_corrections(merged, sc["passed"], [])
    eq(ap["source_corrected"], 1, "只改判 1 条")
    eq(ap["idx_missing"], 1, "越界 1 条被计数丢弃")
    eq(merged["issues"][0]["source"], "original", "idx=0 被改判")
    eq(merged["issues"][1]["source"], "translation", "idx=1 分毫未动（不串行改错）")


def s5():
    print("[S5] B 未提问：0 条是正常结局，不是「没跑」")
    w = mkwork("s5")
    b_out = {"ok": True, "raw": {"issues": ISSUES}}          # 无 need_source_check
    ctx = agents.Ctx(w, split=split_of(w), mode="full")
    sc = runner.source_check(w, split_of(w), b_out, ctx, None)
    r = sc["report"]
    eq(r["stage"], "no_request", "stage = no_request")
    eq(r["asked"], 0, "0 条请求")
    eq(sc["passed"], [], "无修正下发")
    eq(sc["errors"], [], "不产生 errors（不是失败）")
    eq("无需回原文" in r["note"], True, "note 说明「无需回原文」")

    # 没有 requests 文件时脚本也应 rc=0 正常收尾
    req = w / "_b_source_requests.json"
    req.write_text(json.dumps({"requests": []}, ensure_ascii=False), encoding="utf-8")
    rc, tail = runner._run_extra("fill_source_context",
                                 ["-w", str(w), "--requests", str(req),
                                  "-o", str(w / "_src_context.json")], w, 120)
    eq(rc, True, "空请求时脚本退出码为 0（不是 2/1）")
    d = json.loads((w / "_src_context.json").read_text(encoding="utf-8"))
    eq(d["stats"]["requested"], 0, "产物记录 requested=0（与「没跑」可区分）")


def s6():
    print("[S6] 追加驳回 + 修正落地")
    w = mkwork("s6")
    b_out = {"ok": True, "raw": {"issues": ISSUES, "need_source_check": [REQ_CROSS]}}
    doc = mkb2(
        [{"issue_idx": 0, "scope": "spec", "paragraph": 35, "verdict": "source_original",
          "src_quote": "通常は、セレクタ４０のオン状態とオフ状態とが交互に繰り返される。",
          "reason": "原文自身不一致"}],
        [{"issue_idx": 2, "target": "并列成分被吊在句末", "from": "A2_spec",
          "reason": "原文该句亦为同一结构，属原文问题", "category": "原文自身不一致"}])
    old = runner.agents.run_b2
    runner.agents.run_b2 = stub_b2(doc)
    try:
        ctx = agents.Ctx(w, split=split_of(w), mode="full")
        sc = runner.source_check(w, split_of(w), b_out, ctx, None)
    finally:
        runner.agents.run_b2 = old
    merged = {"issues": [dict(i) for i in ISSUES], "rejected_log": []}
    ap = runner.apply_source_corrections(merged, sc["passed"], sc["extra_rejections"])
    eq(ap["source_corrected"], 1, "改判 1 条")
    eq(ap["rejected"], 1, "追加驳回 1 条")
    eq(len(merged["issues"]), 5, "issues 由 6 条变 5 条")
    eq(any(i.get("paragraph") == 24 for i in merged["issues"]), False,
       "被驳回的段24 已摘出")
    eq(len(merged["rejected_log"]), 1, "驳回日志 +1")
    eq(merged["rejected_log"][0]["category"], "原文自身不一致", "驳回日志带分类")
    d = merged["issues"][0]["description"]
    eq("【回原文核证】" in d, True, "改判条的 description 带上核证证据行")
    eq("通常は、" in d, True, "证据行含逐字原文引用")
    eq(merged["issues"][1]["description"].find("【回原文核证】"), -1,
       "未改判的条目不得被附加证据行")


def main():
    try:
        for fn in (s1, s2, s2b, s3, s3b, s3c, s4, s5, s6):
            fn()
            print()
    finally:
        # 临时工作目录随跑随删（含夹具副本），失败退出也要删
        if _TMP is not None:
            shutil.rmtree(_TMP, ignore_errors=True)
    print("=" * 60)
    print(f"通过 {PASS} / 失败 {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

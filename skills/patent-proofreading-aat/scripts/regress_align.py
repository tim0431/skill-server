#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""align_sentences.py 回归闸门（v3.3.9 起固化）。

⚠️ 为什么要有这个文件：v3.3.5/v3.3.6 两条版本历史曾引用过 `_probe/probe_align.py`
作为「回归闸门」，但那个文件**从未落盘**（只存在于临时目录，已丢失）——等于闸门
只有描述、没有可执行文件，谁也复跑不了。本文件把 v3.3.9 的实测标定固化成可执行断言。

四层（默认全部跑，L4 需 --case）：
  L1 锚点层   —— 序数写法必须归一（`第1` / `第１` / `第一` → 同一锚点 `N:1`），
                 且不得把「三つの」「二重」这类量词误收成序数锚点。
  L2 判定层   —— `needs_review` 只看「正面证据」：`conflict` 与「仅原文侧有锚点」强制，
                 `no_anchor` 与「仅译文侧有锚点」不强制。
  L3 端到端   —— 走 split_paragraphs → align_dp → sentence_statuses → 句索引全链路，
                 断言**不变量**：术语表变丰富时「待判定句数」只许不变或减少，
                 不许增加（旧行为的病征正是「术语表越小越吵」，使该指标不可比）。
  L4 真实案卷（--case）—— 三档归因对照：旧锚点+旧规则 / 新锚点+旧规则 / 新锚点+新规则，
                 用于回答「哪一处修改贡献了什么」，避免把两处改动混记成一笔。

用法：
  python3 scripts/regress_align.py
  python3 scripts/regress_align.py --case 原文_spec.txt 译文_spec.txt _term_ai.md
  python3 scripts/regress_align.py --case 原文.txt 译文.txt --scope claim

退出码：0 = 全部通过；1 = 有断言失败。
"""
import argparse
import csv
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import align_sentences as A  # noqa: E402

PASS = 0
FAIL = 0


def eq(got, want, label):
    global PASS, FAIL
    if got == want:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}\n       got ={got!r}\n       want={want!r}")


# ══════════════════════════════════════════════════════════════════
# 合成样本（自包含，无需外部文件）
# ══════════════════════════════════════════════════════════════════

# 序数形态：日文写阿拉伯数字、中文写汉字数字
P_ORD_SRC = "【0001】本発明の第1の実施形態は、装置に関する。"
P_ORD_TRANS = "【0001】本发明的第一实施方式涉及一种装置。"
# 序数 + 全角数字（split_sentences 的 _FW_DIGITS 会先归一，此处验证两段链路都通）
P_ORD_FW_SRC = "【0001】第１の実施形態において、本体を備える。"
P_ORD_FW_TRANS = "【0001】在第一实施方式中，具备本体。"
# conflict：双侧都有锚点、零交集
P_CONF_SRC = "【0001】第1の装置を備える。"
P_CONF_TRANS = "【0001】具备第二装置。"
# one_side，原文侧有锚点（疑漏译/截断）
P_ONE_SRC = "【0001】第1の装置を備える。"
P_ONE_TRANS = "【0001】具备一种装置。"
# one_side，仅译文侧有锚点（原文术语词形未匹配 → 证据缺失）
P_TSIDE_SRC = "【0001】本体は範囲に含まれる。"
P_TSIDE_TRANS = "【0001】本体包括于范围内。"
P_TSIDE_TERM = {"含む": "包括"}          # 原文用活用语尾「含まれる」，匹配不到键「含む」
# no_anchor：双侧都无锚点
P_NONE_SRC = "【0001】本体は装置に設けられる。"
P_NONE_TRANS = "【0001】本体设置于装置。"

# 多段样本：验证整卷不变量与句索引证据列
MULTI_SRC = "\n".join([
    "【0001】本発明の第1の実施形態は、装置に関する。",
    "【0002】前記装置は第2の実施形態において、本体を含む。",
    "【0003】前記本体は第3の実施形態に記載の方向に延伸する。",
])
MULTI_TRANS = "\n".join([
    "【0001】本发明的第一实施方式涉及一种装置。",
    "【0002】所述装置在第二实施方式中包括本体。",
    "【0003】所述本体沿第三实施方式所述的方向延伸。",
])


def _run(src, trans, term=None, ordinal=True, rule=True):
    """跑一遍全链路，返回 (lowconf 对数, needs_review 配对数, 句索引行)。

    ⚠️ 必须**逐条对齐 CLI 的循环口径**，否则闸门量的是另一个东西：
      · **整段缺失的原文段要跳过**（CLI 里 `trans_para is None` 就 `continue`，
        理由写在代码注释里——整段缺失由 `deterministic_checks.num_parity` 负责）。
        本闸门早先版本用 `q.get(no, "")` 喂空译文，结果给这些段造出一堆
        `gap_strong`，`needs_review` 凭空 +1。**闸门自己算错，比没有闸门更坏。**
      · 文件读取编码也用 `utf-8`（不吞 BOM），与 CLI 的 `Path(...).read_text` 一致。
    """
    orig_ord, orig_low = A._ordinal_anchors, A._lowconf_needs_review
    if not ordinal:
        A._ordinal_anchors = lambda sent: set()
    if not rule:
        A._lowconf_needs_review = lambda kind, a_anc, b_anc: kind != "no_anchor"
    try:
        p = A.split_paragraphs(src)
        q = A.split_paragraphs(trans)
        term = term or {}
        idx_rows = []
        lowconf_n = 0
        need_n = 0
        for no in sorted(p):
            if no not in q:
                continue                      # 与 CLI 一致：整段缺失另有人管
            ss = A.split_sentences(p[no])
            ts = A.split_sentences(q[no])
            _pairs, su, tu, lc = A.align_dp(ss, ts, term)
            lowconf_n += len(lc)
            (sst, tst, sn, tn, sp, tp, sev, tev) = A.sentence_statuses(
                no, ss, ts, su, tu, lc, term)
            need_n += len({x for x, n in zip(sp + tp, sn + tn) if n})
            A.append_index_rows(idx_rows, no, ss, ts, sst, tst, sn, tn,
                                sp, tp, term, sev, tev)
        return lowconf_n, need_n, idx_rows
    finally:
        A._ordinal_anchors, A._lowconf_needs_review = orig_ord, orig_low


# ══════════════════════════════════════════════════════════════════
# L1 锚点层
# ══════════════════════════════════════════════════════════════════

def l1_anchors():
    print("[L1] 序数锚点归一 —— 只认「第 + 数字」，不得把量词误收")
    eq(A._ordinal_anchors("第1の実施形態"), {"N:1"}, "日文 第1")
    eq(A._ordinal_anchors("第１の実施形態"), {"N:1"}, "日文全角 第１")
    eq(A._ordinal_anchors("第一实施方式"), {"N:1"}, "中文 第一")
    eq(A._ordinal_anchors("第10の実施形態"), {"N:10"}, "两位序数 第10")
    eq(A._ordinal_anchors("第十一実施形態"), {"N:11"}, "漢数字序数 第十一")
    eq(A._ordinal_anchors("第百実施形態"), set(), "未收录漢数字「百」→ 不产锚点（宁可漏不误）")
    # 核心不变量：两侧写法不同，锚点必须相同
    a = A.anchors_of("本発明の第1の実施形態", {})
    b = A.anchors_of("本发明的第一实施方式", {})
    eq(bool(a & b), True, "「第1」与「第一」有共享锚点（本次修复的核心）")
    # 不得反向制造假锚点
    eq(A._ordinal_anchors("三つの本体"), set(), "「三つ」不是序数（量词）")
    eq(A._ordinal_anchors("二重構造"), set(), "「二重」不是序数（量词）")
    eq(A._ordinal_anchors("複数の装置"), set(), "「複数」不含数字")
    eq(A._ordinal_anchors("第１及び第２の方向"), {"N:1", "N:2"}, "同句两个序数都收")
    # 与既有数字锚点共存，不冲突
    eq(A.anchors_of("図1の第2の実施形態", {}), {"N:1", "N:2"}, "数字锚点 + 序数锚点并存")


# ══════════════════════════════════════════════════════════════════
# L2 判定层（四种低置信形态）
# ══════════════════════════════════════════════════════════════════

def l2_rules():
    print("[L2] needs_review 只看「正面证据」")
    eq(A._lowconf_needs_review("conflict", {"N:1"}, {"N:2"}), True,
       "conflict（双侧有锚点零交集）→ 强制")
    eq(A._lowconf_needs_review("one_side", {"N:1"}, set()), True,
       "one_side + 原文侧有锚点 → 强制（疑漏译/截断）")
    eq(A._lowconf_needs_review("one_side", set(), {"T:含む"}), False,
       "one_side + 仅译文侧有锚点 → 不强制（原文词形未匹配，属证据缺失）")
    eq(A._lowconf_needs_review("no_anchor", set(), set()), False,
       "no_anchor → 不强制（原有行为）")
    eq(A._lowconf_needs_review("one_side", set(), set()), False,
       "one_side 但两侧皆空 → 不强制（防御性）")


# ══════════════════════════════════════════════════════════════════
# L3 端到端（合成样本 + 整卷不变量）
# ══════════════════════════════════════════════════════════════════

def l3_e2e():
    print("[L3] 端到端：全链路 + 证据列 + 整卷不变量")

    # ① 序数形态：修后必须 0 待办（旧行为为 1）
    lc, need, rows = _run(P_ORD_SRC, P_ORD_TRANS)
    eq(lc, 0, "序数形态：lowconf = 0（配对升级为高置信）")
    eq(need, 0, "序数形态：needs_review = 0")
    _lc_old, need_old, _ = _run(P_ORD_SRC, P_ORD_TRANS, ordinal=False)
    eq(need_old, 1, "序数形态：**旧锚点下应为 1**（回归对照，证明本断言有区分度）")

    # 全角写法同样必须归零
    lc_fw, need_fw, _ = _run(P_ORD_FW_SRC, P_ORD_FW_TRANS)
    eq((lc_fw, need_fw), (0, 0), "全角 第１ / 中文 第一：lowconf 与 needs_review 均为 0")

    # ② conflict → 强制
    _lc, need, _ = _run(P_CONF_SRC, P_CONF_TRANS)
    eq(need, 1, "conflict 形态：needs_review = 1（强制裁决）")

    # ③ one_side + 原文侧有锚点 → 强制
    _lc, need, _ = _run(P_ONE_SRC, P_ONE_TRANS)
    eq(need, 1, "one_side（原文侧有锚点）形态：needs_review = 1（强制裁决）")

    # ④ one_side + 仅译文侧有锚点 → 不强制
    lc, need, _ = _run(P_TSIDE_SRC, P_TSIDE_TRANS, P_TSIDE_TERM)
    eq(lc, 1, "one_side（仅译文侧有锚点）形态：仍记为 lowconf（不隐藏信息）")
    eq(need, 0, "one_side（仅译文侧有锚点）形态：needs_review = 0（不强制）")

    # ⑤ no_anchor → 不强制
    lc, need, _ = _run(P_NONE_SRC, P_NONE_TRANS)
    eq(lc, 1, "no_anchor 形态：仍记为 lowconf")
    eq(need, 0, "no_anchor 形态：needs_review = 0")

    # ⑥ 多段序数样本：整卷 0 待办，且 evidence 列必须逐行有值
    lc, need, rows = _run(MULTI_SRC, MULTI_TRANS)
    eq((lc, need), (0, 0), "3 段序数样本：lowconf 0 / needs_review 0")
    eq(len(rows), 6, "句索引行数 = 原文句 3 + 译文句 3")
    eq(all(str(r.get("evidence", "")).strip() for r in rows), True,
       "evidence 列逐行有值（「0 待复核」必须能自证成因）")
    eq({r["needs_review"] for r in rows}, {0}, "句索引 needs_review 全 0，与计数一致")
    eq(sorted({r["sentence_id"] for r in rows}),
       ["1#1", "2#1", "3#1"], "sentence_id 逐句唯一（同段两侧共享 id，靠 side 区分）")

    # ⑦ 整卷不变量：术语表变丰富，待判定句数只许不变或减少
    eq(_termbase_invariant(), True,
       "不变量：术语表变大不得使 needs_review 增加（治「术语表越小越吵」）")

    # ⑧ 完整不变量：把三处机制逐档打开，待办数必须单调不增
    seq = []
    for ordinal, rule in ((False, False), (True, False), (True, True)):
        seq.append(_run(MULTI_SRC, MULTI_TRANS, ordinal=ordinal, rule=rule)[1])
    eq(seq, sorted(seq, reverse=True),
       f"机制逐档打开待办单调不增（旧 {seq[0]} → 加序数归一 {seq[1]} → 加规则收紧 {seq[2]}）")


def _termbase_invariant():
    """同一对文本，术语表从小到大，needs_review 不得增加。"""
    small = {}
    rich = {
        "実施形態": "实施方式", "装置": "装置", "本体": "本体",
        "方向": "方向", "延伸する": "延伸", "含む": "包括",
        "前記": "所述", "本発明": "本发明",
    }
    base = _run(MULTI_SRC, MULTI_TRANS, small)[1]
    rich_n = _run(MULTI_SRC, MULTI_TRANS, rich)[1]
    print(f"       术语表 0 条 → needs_review {base}；8 条 → {rich_n}")
    return rich_n <= base


# ══════════════════════════════════════════════════════════════════
# L4 真实案卷三档归因（可选）
# ══════════════════════════════════════════════════════════════════

def _cli_needs_review(src_path, trans_path, term_path, scope):
    """跑**真实 CLI**，用其产出的句索引数 `needs_review=1`，用于与 `_run()` 对账。

    这是本闸门最重要的自检：`_run()` 是模块内复刻的循环，一旦它与 CLI 的循环口径
    漂移（早先版本正是漏掉了「整段缺失要跳过」），闸门就会稳定地量错东西却全绿。
    以 CLI 自己的产物为准做交叉校验，把这类漂移变成红灯。
    返回 (needs_review 数, 错误信息)。
    """
    tmp = tempfile.mkdtemp(prefix="regress_align_")
    try:
        out = os.path.join(tmp, "_alignment_gaps_%s.csv" % scope)
        cmd = [sys.executable, os.path.abspath(A.__file__),
               "--src", src_path, "--trans", trans_path,
               "--scope", scope, "-o", out]
        if term_path:
            cmd += ["--terminology", term_path]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            return None, "CLI 退出码 %d：%s" % (
                proc.returncode, (proc.stderr or proc.stdout or "")[-300:])
        idx = A._derive_index_path(Path(out))
        if not idx.exists():
            return None, "CLI 未产出句索引 %s" % idx.name
        with open(idx, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            return None, "句索引为空"
        missing = [r for r in rows if "evidence" not in r]
        if missing:
            return None, "句索引缺 evidence 列（v3.3.9 新列未落盘）"
        return sum(1 for r in rows if str(r.get("needs_review")) == "1"), None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def l4_case(src_path, trans_path, term_path=None, scope="spec"):
    print(f"[L4] 真实案卷三档归因（scope={scope}）")
    for p in (src_path, trans_path):
        if not os.path.exists(p):
            print(f"  FAIL 文件不存在：{p}")
            globals()["FAIL"] += 1
            return
    term = A.load_terminology(term_path) if term_path else {}
    # 编码与 CLI 一致（utf-8，不吞 BOM）
    with open(src_path, encoding="utf-8") as f:
        src = f.read()
    with open(trans_path, encoding="utf-8") as f:
        trans = f.read()
    print(f"       术语表 {len(term)} 条 | 原文 {len(src)} 字符 | 译文 {len(trans)} 字符")
    seen = {}
    for label, ordinal, rule in (("旧：旧锚点+旧规则", False, False),
                                 ("中：新锚点+旧规则", True, False),
                                 ("新：新锚点+新规则", True, True)):
        lc, need, rows = _run(src, trans, term, ordinal=ordinal, rule=rule)
        seen[label] = (lc, need)
        print(f"       {label:<18} lowconf {lc:3d}  needs_review {need:3d}")
    mid, new = seen["中：新锚点+旧规则"], seen["新：新锚点+新规则"]
    eq(new[1] <= mid[1], True, "新规则不得相对「新锚点+旧规则」引入额外待办")
    eq(new[0], mid[0], "lowconf 对数不因规则切换而变（锚点与规则解耦）")
    old = seen["旧：旧锚点+旧规则"]
    print(f"       → 序数归一贡献 {old[1] - mid[1]} 条，规则收紧贡献 {mid[1] - new[1]} 条")

    # ── 与真实 CLI 对账（防止闸门与 CLI 口径漂移）──
    cli_need, err = _cli_needs_review(src_path, trans_path, term_path, scope)
    if err:
        eq(False, True, f"CLI 对账失败：{err}")
    else:
        eq(cli_need, new[1],
           f"CLI 实测 needs_review（{cli_need}）== 闸门复刻值（{new[1]}）"
           "；且 CLI 产出的句索引带 evidence 列")


def main():
    ap = argparse.ArgumentParser(
        description="align_sentences 回归闸门（L1 锚点 / L2 判定 / L3 端到端 / L4 真实案卷）")
    ap.add_argument("--case", nargs="+", metavar="FILE",
                    help="真实案卷：原文 译文 [术语表]")
    ap.add_argument("--scope", default="spec", choices=["spec", "claim"],
                    help="L4 用；仅影响提示文案，不影响判定")
    args = ap.parse_args()

    print(f"align_sentences 回归闸门  |  python {sys.version.split()[0]}  |  "
          f"脚本 {os.path.basename(A.__file__)}")
    print("=" * 64)
    l1_anchors()
    print()
    l2_rules()
    print()
    l3_e2e()
    if args.case:
        print()
        if len(args.case) == 2:
            l4_case(args.case[0], args.case[1], None, args.scope)
        elif len(args.case) == 3:
            l4_case(args.case[0], args.case[1], args.case[2], args.scope)
        else:
            print("  FAIL --case 需 2~3 个参数（原文 译文 [术语表]）")
            globals()["FAIL"] += 1
    print()
    print("=" * 64)
    print(f"通过 {PASS} / 失败 {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

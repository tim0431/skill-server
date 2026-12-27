#!/usr/bin/env python3
"""
align_sentences.py — 句级对齐与漏译缺口检测 (v3.3.9)

原理（异常驱动，对齐表 = 结构性核销）：
  1. 段落级对齐后（复用【段落号】/权利要求编号），把每段原文/译文切句（。？！；）
  2. 每句提取锚点：数字（含全角归一）、拉丁字母 token、术语表词对（--terminology 可选）
  3. 段内做单调 DP 对齐（Needleman-Wunsch），容忍 1:1 / 1:N / N:1（拆句/合句）
  4. 异常驱动输出——只有可疑的才进 CSV，交 AI 判定：
     - alignment_gap_strong（B）：原文句的锚点在段内译文中完全未出现 → 疑似漏译
     - alignment_gap_weak（C）：原文句未匹配，但锚点在段内译文出现过 → 可能合并翻译/语序调整
     - alignment_extra（C）：译文句锚点未见于原文段 → 多译/改写候选
     - alignment_pair_lowconf（C，v3.2.14 新增）：**配对成功但锚点依据薄弱** → 疑似错配/错位
       · conflict   双方均有锚点但零交集
       · one_side   仅单侧有锚点（另一侧锚点丢失）
       · no_anchor  双方均无锚点（仅凭长度比配对）—— 默认不输出（标题行噪音），
                    `--include-noanchor` 打开
  有共享锚点的成功配对脚本自动核销 ✅，AI 不看——成本与问题量成正比。

⚠️ v3.2.14 为什么要补 alignment_pair_lowconf（实测驱动，非推演）：
  match_score() 在锚点零交集时返回 0.0，而 DP 里「双方各跳过一句」的代价是
  SKIP_PENALTY×2 = -1.2 —— 0.0 > -1.2，因此**锚点完全不同的句子对也会被判为
  「对齐成功」并静默核销，AI 永远看不到**。5 个真实案件实测（合计 1376 对配对）：
  有共享锚点 1295（94.1%）、低置信 81（5.9%），且分布极不均——232640 为 0.0%，
  231960-HAA 达 12.9%（术语表覆盖差异所致）。232925-HYU 段74 为实证错配：原文句1
  「本発明の実施形態は、以下の特徴を含む。」被配到译文句2「拍摄装置，对所述工具的
  作业的对象物进行拍摄；」；该段恰为特征清单（（特徴1）被改写成权利要求式表述），
  结构差异大 → DP 路径偏移。原设计的 strong/weak gap 只覆盖「未配对的句」，
  「配上了但配得可疑的句」此前无任何机制暴露，故补此一类。

  同时产出**全量句索引**（`--index-out`，未指定时由 `-o` 自动派生
  `_sentence_index_{scope}.csv`）——这是句级核销的**客观分母**：逐句记录
  status 与 needs_review，供 verify_coverage.py 校验 A 是否对全部
  needs_review 句给出了结论（分母来自脚本、销号来自 A、校验来自脚本）。
  `--no-index` 可关闭；句索引不增加 AI 上下文成本（不进 briefing、不由 A 全量读取）。

注意：整段缺失（原文段落号无译文对应）由 deterministic_checks.py 的 num_parity 负责，
本脚本聚焦**段内句子级**缺口（段落对齐良好但少译一句 = omission blindness 高危区）。

⚠️ v3.3.9 两处修正（2026-09-25，232766 案实测驱动）：
  ① **序数锚点归一**：日文写「第1の実施形態」、中文写「第一实施方式」，汉字数字与
     阿拉伯数字写法不一致 → 原锚点是两个互不相干的 token，配对变成低置信假阳性。
     `_ordinal_anchors()` 把 `第1` / `第１` / `第一` 统一映射到同一锚点 `N:1`。
  ② **强制裁决只看正面证据**：`needs_review` 是句级核销的**客观分母**，分母里混假阳性
     等于把 AI 的裁决预算烧在非问题上，还会诱导 A 为凑核销率编造 reviewed。
     收紧后「配对成立但锚点弱」不再一律强制 —— 只有 conflict（双侧有锚点却零交集）
     与「仅原文侧有锚点」（疑漏译/截断）强制，no_anchor 与「仅译文侧有锚点」
     （原文术语词形没被匹配上）不强制。详见 `_lowconf_needs_review()` 的实测标定。
     同案实测：旧规则 5 对强制裁决 **全是假阳性**，收紧后 0 对，与 262 条术语表的
     skill 侧一致 —— **待判定句数不再随术语表规模漂移**。
  ③ 句索引新增 `evidence` 列（`shared=N/M` 或 lowconf 明细）：让「0 条待复核」能自证是
     「查了没问题」而不是「探针根本没跑」（v3.3.7 就是这么被误读的）。

用法：
  python3 align_sentences.py \
      --src workspace/{案号}/原文_spec_split.txt \
      --trans workspace/{案号}/译文_spec_split.txt \
      --scope spec \
      [--terminology internal_terminology.md] \
      -o workspace/{案号}/_alignment_gaps_spec.csv
      # 句索引自动落到 workspace/{案号}/_sentence_index_spec.csv
  权利要求：--scope claim；OA 模式：--scope spec（numbered 版文本）
"""

import textnorm
import argparse
import csv
import re
import sys
from pathlib import Path
import claim_mark  # 权项标记的唯一实现（与 runner.py 共用）
import para_mark  # 段号标记的唯一实现（与 runner.py 共用）

_FW_DIGITS = textnorm.FW_DIGITS

# 序数写法归一（v3.3.9）：日文原稿写「第1の配線」，中文译文写「第一布线」——
# 同一序数在两侧产生了两个互不相干的锚点（`N:1` 只出现在原文侧），于是
# 「原文侧有锚点、译文侧一个都没有」被误判为低置信配对。实测 232766 案
# 说明书 173 对配对里，旧规则强制 AI 裁决 5 对，其中 4 对全是这个原因。
_KANJI_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_ORD_ARABIC = re.compile(r"第\s*([0-9]+)")
_ORD_KANJI = re.compile(r"第\s*([一二三四五六七八九十]+)")


def _kanji_num(s: str):
    """漢数字 → 整数，支持 一〜九十九（`十一`=11、`二十三`=23）。不识别「百」及以上。

    10 以下那张表单独用就够，但**「第十一」是真实写法**（中文专利的
    「第十一实施方式」「第十一步骤」），不补复合数就会在第 11 项上重现本次修掉的
    那个假阳性——日文写 `第11`、中文写 `第十一`，两侧又变成两个互不相干的锚点。
    超出 99 的（`第一百`）刻意返回 None：**宁可漏，不误**。
    """
    if not s:
        return None
    if "十" in s:
        head, _, tail = s.partition("十")
        if head and head not in _KANJI_NUM:
            return None
        if tail and tail not in _KANJI_NUM:
            return None
        if _KANJI_NUM.get(head) == 10:       # 「十十」类畸形写法不认
            return None
        return (_KANJI_NUM[head] if head else 1) * 10 + (_KANJI_NUM[tail] if tail else 0)
    return _KANJI_NUM.get(s)


def _ordinal_anchors(sent: str) -> set:
    """序数锚点：`第1` / `第１` / `第一` / `第十一` 都归一到同一个 `N:<阿拉伯数字>`。

    ⚠️ 只认「第 + 数字」这一形态。**不**对全文汉字数字做阿拉伯化 —— 那样
    「三つの」「二重」也会变成 `N:3`/`N:2`，反而制造假锚点。

    全角数字在此自行归一（与模块顶部的 `_FW_DIGITS` 同口径）：正常调用路径上
    `split_sentences` 已归一过，但本函数也被单测/独立调用，就地归一可避免
    「同一个函数在两个调用路径下行为不同」。
    """
    sent = sent.translate(_FW_DIGITS)
    out = set()
    for n in _ORD_ARABIC.findall(sent):
        out.add(f"N:{int(n)}")
    for k in _ORD_KANJI.findall(sent):
        v = _kanji_num(k)
        if v is not None:
            out.add(f"N:{v}")
    return out


_SENT_SPLIT_RE = re.compile(r"(?<=[。！？；!?;])")

SKIP_PENALTY = -0.6          # DP 跳过罚分（原文跳过=疑似漏译，译文跳过=疑似多译）
NO_ANCHOR_MATCH = 0.4        # 双方都无锚点时的弱匹配分（长度比兼容才给）
SHARED_BASE = 1.0            # 有共享锚点的基础分
LENGTH_BONUS = 0.3           # 长度比在 [0.5, 2.0] 的加分


# ---------- 文档结构 ----------

def split_paragraphs(text: str) -> dict:
    """按段号切段，返回 {段号: 段正文}。统一走 scripts/para_mark.py。

    原先本文件自带一份「无段号则按空行分块 1..N」的**静默回退**——实测它把
    184 段并成 15 块，产出与对侧完全不对齐的假数据却全流程绿灯。现统一到
    唯一实现（para_mark），段号口径与 runner / 其它脚本天然一致。
    """
    return para_mark.as_dict(para_mark.parse(text, autonumber=True), body=True)



def split_claims(text: str) -> dict:
    """按权利要求起始行切分，返回 {权项号: 权项正文}。

    标记识别统一走 scripts/claim_mark.py——runner 与各脚本共用一份口径。
    原先每个脚本各写一份正则且互不一致，实测 runner 侧只认【权利要求N】，
    中文译稿（主流写法「1、」）被切成 0 项，脚本按权项号产出的候选在报告里
    找不到对应权项文本，AI 只能判「未提供译文」。
    """
    return claim_mark.split_claims(text)


def split_sentences(para: str) -> list:
    """切句：v4.4.10 起统一走 textnorm.split_sentences。

    保留「归一后切、原文切片」语义：写进报告的片段必须与原文逐字一致，
    否则下游按片段回原文 grep 会失败。
    """
    return textnorm.split_sentences(para)


# ---------- 锚点 ----------

def load_terminology(path: str) -> dict:
    """解析内部术语表 md（| 原文 | 译文 | ...），返回 原文→译文 映射。"""
    if not path or not Path(path).exists():
        return {}
    mapping = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line.startswith("|") or set(line) <= {"|", "-", " ", ":"}:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) >= 2 and cells[0] and cells[1]:
            if not re.search(r"[\u4e00-\u9fff\u3040-\u30ff]", cells[0]):
                continue  # 跳过表头行
            mapping[cells[0]] = cells[1]
    return mapping


def anchors_of(sent: str, term_map: dict) -> set:
    """提取句锚点：数字、拉丁 token、术语表词对，外加序数归一锚点（v3.3.9）。"""
    a = set()
    # 全角数字先归一：句子文本已保留原字形（见 split_sentences），
    # 但锚点必须跨字形匹配，否则「第１」与「第1」被当成不同锚点。
    for n in re.findall(r"\d+", sent.translate(_FW_DIGITS)):
        a.add(f"N:{n}")
    for t in re.findall(r"[A-Za-z]{2,}", sent):
        a.add(f"L:{t.upper()}")
    for orig, trans in term_map.items():
        if orig in sent:
            a.add(f"T:{orig}")
        if trans in sent:
            a.add(f"T:{orig}")  # 译文侧出现译文名也记同一锚点 id
    # 序数：日文「第1」与中文「第一」必须落到同一个锚点，否则两侧永远无交集
    a |= _ordinal_anchors(sent)
    return a


# ---------- 单调 DP 对齐（Needleman-Wunsch 变体，最大化） ----------

def match_score(a_anc, b_anc, a_len, b_len):
    if a_anc or b_anc:
        shared = a_anc & b_anc
        if not shared:
            return 0.0
        denom = max(len(a_anc), len(b_anc))
        score = SHARED_BASE + 2.0 * len(shared) / denom
        ratio = (b_len / a_len) if a_len else 999.0
        if 0.5 <= ratio <= 2.0:
            score += LENGTH_BONUS
        return score
    # 双方无锚点：按长度比给弱分（保持顺序对齐）
    ratio = (b_len / a_len) if a_len else 999.0
    return NO_ANCHOR_MATCH if 0.5 <= ratio <= 2.0 else 0.0


def align_dp(src_sents, trans_sents, term_map):
    """返回 (pairs, src_unmatched_idx, trans_unmatched_idx, lowconf_pairs)。

    pairs = [(i, j), ...] 单调。允许跳过（容忍拆句/合句导致的 1:N 由多个 1:1 近似）。
    lowconf_pairs = [(i, j, kind), ...]，kind ∈ {conflict, one_side, no_anchor}：
    配对成功但锚点依据薄弱者（v3.2.14）。判据是 match_score() 的返回值——
      · 任一共享锚点 → 高置信，不进 lowconf
      · 双方有锚点但零交集 → conflict（score 0.0，却因 0.0 > 2×SKIP_PENALTY 被配对）
      · 仅单侧有锚点       → one_side（score 0.0，同上）
      · 双方均无锚点       → no_anchor（score = NO_ANCHOR_MATCH 或 0.0）
    """
    m, n = len(src_sents), len(trans_sents)
    if m == 0 or n == 0:
        return [], list(range(m)), list(range(n)), []

    A = [anchors_of(s, term_map) for s in src_sents]
    B = [anchors_of(t, term_map) for t in trans_sents]
    LA = [len(s) for s in src_sents]
    LB = [len(t) for t in trans_sents]

    NEG = float("-inf")
    dp = [[NEG] * (n + 1) for _ in range(m + 1)]
    dp[0][0] = 0.0
    for i in range(m + 1):
        for j in range(n + 1):
            if dp[i][j] == NEG:
                continue
            if i < m and j < n:
                s = dp[i][j] + match_score(A[i], B[j], LA[i], LB[j])
                if s > dp[i + 1][j + 1]:
                    dp[i + 1][j + 1] = s
            if i < m:  # 跳过原文句（疑似漏译）
                s = dp[i][j] + SKIP_PENALTY
                if s > dp[i + 1][j]:
                    dp[i + 1][j] = s
            if j < n:  # 跳过译文句（疑似多译/拆句）
                s = dp[i][j] + SKIP_PENALTY
                if s > dp[i][j + 1]:
                    dp[i][j + 1] = s

    # 回溯
    pairs, su, tu, lowconf = [], [], [], []
    i, j = m, n
    while i > 0 or j > 0:
        cur = dp[i][j]
        if (i > 0 and j > 0
                and abs(cur - (dp[i - 1][j - 1]
                               + match_score(A[i - 1], B[j - 1],
                                             LA[i - 1], LB[j - 1]))) < 1e-9):
            li, lj = i - 1, j - 1
            pairs.append((li, lj))
            shared = A[li] & B[lj]
            if not shared:  # v3.2.14：配对成立但锚点依据薄弱
                if A[li] and B[lj]:
                    kind = "conflict"
                elif A[li] or B[lj]:
                    kind = "one_side"
                else:
                    kind = "no_anchor"
                lowconf.append((li, lj, kind))
            i, j = li, lj
        elif i > 0 and abs(cur - (dp[i - 1][j] + SKIP_PENALTY)) < 1e-9:
            su.append(i - 1)
            i -= 1
        elif j > 0 and abs(cur - (dp[i][j - 1] + SKIP_PENALTY)) < 1e-9:
            tu.append(j - 1)
            j -= 1
        else:  # 数值误差兜底（不应到达）
            if i > 0:
                su.append(i - 1)
                i -= 1
            elif j > 0:
                tu.append(j - 1)
                j -= 1
    pairs.reverse()
    su.reverse()
    tu.reverse()
    lowconf.reverse()
    return pairs, su, tu, lowconf


_LOWCONF_DESC = {
    "conflict": "双方均有锚点但零交集（疑似错配：原文句与译文句内容不对应）",
    "one_side": "仅单侧有锚点（另一侧锚点丢失，疑似漏译/省略/改写）",
    "no_anchor": "双方均无锚点（仅凭长度比配对，置信度最低）",
}


def _hard_anchors(anc):
    """只取可硬核对的锚点（数字/拉丁），术语锚点受术语表覆盖度影响、噪音较大。"""
    return sorted(a for a in anc if a.startswith(("N:", "L:")))[:5]


def _anchor_brief(anc):
    """锚点摘要供 detail 展示：硬锚点优先，无硬锚点时回退术语锚点并标注。

    若只显示硬锚点，conflict 类会出现「判为双方均有锚点、却显示（无）」的自相矛盾
    ——conflict 的锚点常全部来自术语类（T:），故此处必须回退展示。
    """
    hard = _hard_anchors(anc)
    if hard:
        return str(hard)
    soft = sorted(a for a in anc if a.startswith("T:"))[:5]
    return f"术语锚点 {soft}" if soft else "（无）"


def classify_lowconf(scope, no, src_sents, trans_sents, lowconf,
                     term_map, rows, include_noanchor=False):
    """把低置信配对写成 C 级候选（v3.2.14）。默认跳过 no_anchor（标题行噪音）。"""
    for i, j, kind in lowconf:
        if kind == "no_anchor" and not include_noanchor:
            continue
        s, t = src_sents[i], trans_sents[j]
        sa, ta = anchors_of(s, term_map), anchors_of(t, term_map)
        rows.append({
            "check_type": "alignment_pair_lowconf", "scope": scope,
            "location": str(no), "severity": "C",
            "detail": (f"低置信配对[{kind}]：{_LOWCONF_DESC[kind]}。"
                       f"原文句第{i + 1}/{len(src_sents)}句 ↔ 译文句第{j + 1}/{len(trans_sents)}句；"
                       f"原文锚点 {_anchor_brief(sa)}；"
                       f"译文锚点 {_anchor_brief(ta)}。"
                       f"须核实该配对是否成立：配对不成立（错配/错位）→ 按两侧实际内容"
                       f"判定漏译/误译并记 issue；配对成立 → 在 coverage 中驳回并给理由"),
            "src_snippet": s[:60].replace("\n", " "),
            "trans_snippet": t[:60].replace("\n", " "),
        })


def _lowconf_needs_review(kind: str, a_anc: set, b_anc: set) -> bool:
    """低置信配对是否**强制** AI 给结论（v3.3.9 收紧）。

    原则：**只有「正面证据」才强制裁决，「证据缺失」不强制。**
    理由：`needs_review` 是句级核销的**客观分母**（`verify_coverage.py` 据此要求
    A 逐条销号）。分母里混进假阳性，等于把裁决预算烧在非问题上，还会让 A 为了
    凑核销率而编造「reviewed」——与提示词自己写的「宁可少而准」相悖。

      · `conflict`           双侧都有锚点却零交集 → **正面证据**（错配/错位）→ 强制
      · `one_side` 原文侧有  译文侧一个锚点都没有 → 可能是译文截断/漏译 → 强制
      · `one_side` 译文侧有  只有译文侧有锚点 → 说明**原文那句的术语表词形没被匹配上**
                             （活用语尾，如 含む vs 含まれる），属证据缺失 → 不强制
      · `no_anchor`          双侧都无锚点，纯按长度比配对 → 不强制（原有行为）

    实测标定（2026-09-25，232766 案说明书 173 对配对）：
      旧规则强制裁决 **5 对，5 对全是假阳性** ——
        4 对是「日文 第1 ／ 中文 第一」的序数写法差异（已由 `_ordinal_anchors` 修掉），
        1 对是「原文 含まれる ／ 译文 包括」的活用语尾差异（即本函数排除的
        「仅译文侧有锚点」型）。
      收紧后本案 **0 对**，与 262 条术语表的 skill 侧一致 —— 即「待判定句数」
      不再随术语表规模漂移（旧行为：70 条表 → 5 对，262 条表 → 0 对）。
    """
    if kind == "conflict":
        return True
    if kind == "one_side":
        return bool(a_anc)
    return False


def sentence_statuses(no, src_sents, trans_sents, su, tu, lowconf, term_map):
    """逐句状态（v3.2.14 句索引用，v3.3.9 加证据列）。

    返回 (src_status, trans_status, src_need, trans_need,
          src_pid, trans_pid, src_ev, trans_ev)。
    status ∈ {auto_cleared, auto_cleared_lowconf, gap_strong, gap_weak, extra}
    needs_review=1 的只有三类——脚本无法独立核销、必须 AI 给结论的：
      · gap_strong                 原文句疑漏译
      · conflict 型低置信配对      双侧有锚点却零交集（正面证据）
      · one_side 型「原文侧有锚点」者（v3.3.9 收紧后的第二类）
    pair_id 是**配对级**唯一 ID：低置信配对两侧共享 `{段号}@{原句序}-{译句序}`
    （A 一条销号即覆盖两侧，不必销两遍）；strong gap 为单侧 `{段号}#{句序}`。
    `src_ev` / `trans_ev` 是**判定依据**（如 `shared=3/4`），落进索引的 evidence 列
    —— 让「0 条待复核」能自证是「查了没问题」，而不是「探针根本没跑」。
    """
    trans_all = set()
    for t in trans_sents:
        trans_all |= anchors_of(t, term_map)
    src_all = set()
    for s in src_sents:
        src_all |= anchors_of(s, term_map)

    src_st = ["auto_cleared"] * len(src_sents)
    trans_st = ["auto_cleared"] * len(trans_sents)
    src_need = [0] * len(src_sents)
    trans_need = [0] * len(trans_sents)
    src_pid = [""] * len(src_sents)
    trans_pid = [""] * len(trans_sents)
    src_ev = [""] * len(src_sents)
    trans_ev = [""] * len(trans_sents)

    for i, j, kind in lowconf:
        pid = f"{no}@{i + 1}-{j + 1}"
        a_anc = anchors_of(src_sents[i], term_map)
        b_anc = anchors_of(trans_sents[j], term_map)
        src_st[i], trans_st[j] = "auto_cleared_lowconf", "auto_cleared_lowconf"
        src_pid[i], trans_pid[j] = pid, pid
        src_ev[i] = trans_ev[j] = (
            f"lowconf:{kind} shared={len(a_anc & b_anc)}/{len(a_anc | b_anc)}"
            f" src_anc={len(a_anc)} trans_anc={len(b_anc)}")
        if _lowconf_needs_review(kind, a_anc, b_anc):
            src_need[i] = trans_need[j] = 1

    for i in su:
        anc = anchors_of(src_sents[i], term_map)
        if anc and not (anc & trans_all):
            src_st[i], src_need[i], src_pid[i] = "gap_strong", 1, f"{no}#{i + 1}"
            src_ev[i] = f"gap_strong 锚点 {len(anc)} 个，本段译文全未出现"
        else:
            src_st[i] = "gap_weak"
            src_ev[i] = (f"gap_weak 锚点 {len(anc)} 个，其中 "
                         f"{len(anc & trans_all)} 个见于本段译文")
    for j in tu:
        trans_st[j] = "extra"
        trans_ev[j] = "extra 本段原句均未与之配对（多译/拆句候选）"

    return (src_st, trans_st, src_need, trans_need, src_pid, trans_pid,
            src_ev, trans_ev)


def append_index_rows(idx_rows, no, src_sents, trans_sents, src_st, trans_st,
                      src_need, trans_need, src_pid, trans_pid, term_map,
                      src_ev=None, trans_ev=None):
    """把一段的全部句子追加到句索引行（v3.2.14；v3.3.9 加 evidence 列）。

    ⚠️ evidence 列的意义：`needs_review=0` 有两种完全不同的成因 ——
    「脚本比过了、锚点对得上」和「脚本压根没比」。不写依据，报告上分不出来
    （v3.3.7 的「探针全哑」就是这么被误读的）。
    """
    src_ev = src_ev or [""] * len(src_sents)
    trans_ev = trans_ev or [""] * len(trans_sents)

    src_all = set()
    for s in src_sents:
        src_all |= anchors_of(s, term_map)
    trans_all = set()
    for t in trans_sents:
        trans_all |= anchors_of(t, term_map)

    def _auto(anc, other):
        if not anc:
            return "auto_cleared 无锚点（仅按长度比配对）"
        return f"auto_cleared shared={len(anc & other)}/{len(anc | other)}"

    for k, s in enumerate(src_sents):
        anc = anchors_of(s, term_map)
        idx_rows.append({
            "sentence_id": f"{no}#{k + 1}", "location": str(no), "side": "src",
            "sent_no": k + 1, "status": src_st[k], "needs_review": src_need[k],
            "pair_id": src_pid[k],
            "anchors": ",".join(_hard_anchors(anc)),
            "evidence": src_ev[k] or _auto(anc, trans_all),
            "text": s.replace("\n", " "),  # v4.6.4 E2：存全文（旧版截 80 字，下游无法据此判句）
        })
    for k, t in enumerate(trans_sents):
        anc = anchors_of(t, term_map)
        idx_rows.append({
            "sentence_id": f"{no}#{k + 1}", "location": str(no), "side": "trans",
            "sent_no": k + 1, "status": trans_st[k], "needs_review": trans_need[k],
            "pair_id": trans_pid[k],
            "anchors": ",".join(_hard_anchors(anc)),
            "evidence": trans_ev[k] or _auto(anc, src_all),
            "text": t.replace("\n", " "),
        })


def classify_and_report(scope, no, src_sents, trans_sents,
                        pairs, su, tu, term_map, rows):
    """对未匹配句分级：锚点是否在对方全段文本中出现过。"""
    trans_all_anchors = set()
    for t in trans_sents:
        trans_all_anchors |= anchors_of(t, term_map)
    src_all_anchors = set()
    for s in src_sents:
        src_all_anchors |= anchors_of(s, term_map)

    for i in su:
        s = src_sents[i]
        anc = anchors_of(s, term_map)
        ctx = (f"（第{i + 1}/{len(src_sents)}句）"
               f" {s[:50]}{'…' if len(s) > 50 else ''}")
        if anc and not (anc & trans_all_anchors):
            rows.append({
                "check_type": "alignment_gap_strong", "scope": scope,
                "location": str(no), "severity": "B",
                "detail": f"原文句疑似漏译：该句锚点 {sorted(a for a in anc if a.startswith(('N:', 'T:')))[:5]} "
                          f"未出现在段内译文的任何位置。须 A2 判定：确认漏译（A级 issue）或给出驳回理由",
                "src_snippet": s[:60].replace("\n", " "),
                "trans_snippet": trans_sents[0][:60].replace("\n", " ")
                                 if trans_sents else "（本段译文为空）",
            })
        else:
            rows.append({
                "check_type": "alignment_gap_weak", "scope": scope,
                "location": str(no), "severity": "C",
                "detail": "原文句未匹配到译文句，但锚点在段内译文出现过（可能为合并翻译/语序调整/承前省略）"
                          + ("" if anc else "（该句无锚点，置信度低）") + ctx,
                "src_snippet": s[:60].replace("\n", " "),
                "trans_snippet": trans_sents[0][:60].replace("\n", " ")
                                 if trans_sents else "（本段译文为空）",
            })

    for j in tu:
        t = trans_sents[j]
        anc = anchors_of(t, term_map)
        if anc and not (anc & src_all_anchors):
            rows.append({
                "check_type": "alignment_extra", "scope": scope,
                "location": str(no), "severity": "C",
                "detail": f"译文句锚点未见于原文段（多译/改写候选）：{t[:50]}…",
                "src_snippet": src_sents[0][:60].replace("\n", " ")
                                if src_sents else "（本段原文为空）",
                "trans_snippet": t[:60].replace("\n", " "),
            })


def _derive_index_path(gap_path: Path) -> Path:
    """由 gap CSV 路径派生句索引路径：_alignment_gaps_spec.csv → _sentence_index_spec.csv。"""
    name = gap_path.name
    if "_alignment_gaps" in name:
        name = name.replace("_alignment_gaps", "_sentence_index")
    else:
        name = f"{gap_path.stem}_sentence_index{gap_path.suffix}"
    return gap_path.with_name(name)


def main():
    parser = argparse.ArgumentParser(
        description="句级对齐与漏译缺口检测 (v3.3.9，异常驱动)")
    parser.add_argument("--src", required=True, help="原文 txt")
    parser.add_argument("--trans", required=True, help="译文 txt")
    parser.add_argument("--scope", choices=["spec", "claim", "claims", "full", "oa"],
                        default="spec", help="spec=说明书, claim/claims=权利要求, oa=OA编号文本")
    parser.add_argument("--terminology", default=None,
                        help="内部术语表 md（| 原文 | 译文 | 格式），启用术语锚点")
    parser.add_argument("-o", "--output", required=True, help="输出 gap CSV 路径")
    parser.add_argument("--index-out", dest="index_out", default=None,
                        help="句索引输出路径（默认由 -o 派生 _sentence_index_{scope}.csv）")
    parser.add_argument("--no-index", dest="no_index", action="store_true",
                        help="不产出句索引 CSV（句级核销将失去客观分母）")
    parser.add_argument("--include-noanchor", dest="include_noanchor", action="store_true",
                        help="低置信候选中一并输出 no_anchor 类（双方均无锚点，"
                             "标题行噪音较多，默认关闭）")
    args = parser.parse_args()

    src_text = Path(args.src).read_text(encoding="utf-8-sig")
    trans_text = Path(args.trans).read_text(encoding="utf-8-sig")
    term_map = load_terminology(args.terminology)

    is_claims = args.scope in ("claim", "claims")
    if is_claims:
        src_paras, trans_paras = split_claims(src_text), split_claims(trans_text)
    else:
        src_paras, trans_paras = split_paragraphs(src_text), split_paragraphs(trans_text)

    rows = []
    idx_rows = []
    stats = {"paragraphs": 0, "src_sentences": 0, "trans_sentences": 0,
             "matched_pairs": 0, "highconf_pairs": 0, "strong": 0, "weak": 0,
             "extra": 0, "lowconf_conflict": 0, "lowconf_one_side": 0,
             "lowconf_no_anchor": 0, "needs_review": 0,
             "needs_review_by": {},
             "paragraphs_missing_trans": 0}

    for no, src_para in src_paras.items():
        trans_para = trans_paras.get(no)
        if trans_para is None:
            stats["paragraphs_missing_trans"] += 1  # 整段缺失由 deterministic num_parity 管
            continue
        stats["paragraphs"] += 1
        src_sents = split_sentences(src_para)
        trans_sents = split_sentences(trans_para)
        stats["src_sentences"] += len(src_sents)
        stats["trans_sentences"] += len(trans_sents)
        pairs, su, tu, lowconf = align_dp(src_sents, trans_sents, term_map)
        stats["matched_pairs"] += len(pairs)
        stats["highconf_pairs"] += len(pairs) - len(lowconf)  # v3.2.14：真正可静默核销者
        for kind in ("conflict", "one_side", "no_anchor"):
            stats[f"lowconf_{kind}"] += sum(1 for _, _, k in lowconf if k == kind)

        before = len(rows)
        classify_and_report(args.scope, no, src_sents, trans_sents,
                            pairs, su, tu, term_map, rows)
        classify_lowconf(args.scope, no, src_sents, trans_sents, lowconf,
                         term_map, rows,
                         include_noanchor=args.include_noanchor)
        for r in rows[before:]:
            if r["check_type"] == "alignment_gap_strong":
                stats["strong"] += 1
            elif r["check_type"] == "alignment_gap_weak":
                stats["weak"] += 1
            elif r["check_type"] == "alignment_extra":
                stats["extra"] += 1

        if not args.no_index:
            (src_st, trans_st, src_need, trans_need,
             src_pid, trans_pid, src_ev, trans_ev) = sentence_statuses(
                no, src_sents, trans_sents, su, tu, lowconf, term_map)
            # 待办按配对级 pair_id 去重：一对低置信配对两侧共享同一 ID，只销一次号
            stats["needs_review"] += len(
                {pid for pid, need in zip(src_pid + trans_pid,
                                          src_need + trans_need) if need})
            # v3.3.9：按成因拆解，供控制台自证（0 条时不能读成「探针没跑」）。
            # 只扫 src 侧：gap_strong 天然单侧，低置信配对两侧共享同一 pid，
            # 故 src 侧计数 == pair 级去重计数。
            for _i, _need in enumerate(src_need):
                if not _need:
                    continue
                if src_st[_i] == "gap_strong":
                    _k = "gap_strong"
                else:
                    _m = re.search(r"lowconf:(\w+)", src_ev[_i])
                    _k = f"lowconf_{_m.group(1)}" if _m else "lowconf"
                stats["needs_review_by"][_k] = stats["needs_review_by"].get(_k, 0) + 1
            append_index_rows(idx_rows, no, src_sents, trans_sents, src_st, trans_st,
                              src_need, trans_need, src_pid, trans_pid, term_map,
                              src_ev, trans_ev)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["check_type", "scope", "location", "severity",
                           "detail", "src_snippet", "trans_snippet"])
        writer.writeheader()
        writer.writerows(rows)

    idx_path = None
    if not args.no_index:
        idx_path = Path(args.index_out) if args.index_out else _derive_index_path(out_path)
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        with idx_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(
                f, fieldnames=["sentence_id", "location", "side", "sent_no",
                               "status", "needs_review", "pair_id", "anchors",
                               "evidence", "text"])
            writer.writeheader()
            writer.writerows(idx_rows)

    total_sents = max(1, stats["src_sentences"])
    lowconf_shown = stats["lowconf_conflict"] + stats["lowconf_one_side"] \
        + (stats["lowconf_no_anchor"] if args.include_noanchor else 0)
    print(f"{'='*60}")
    print(f"  align_sentences 完成（scope={args.scope}）")
    print(f"{'='*60}")
    print(f"  段落: {stats['paragraphs']}（另 {stats['paragraphs_missing_trans']} 段无译文对应，"
          f"由 deterministic_checks 负责）")
    print(f"  原文句: {stats['src_sentences']} | 译文句: {stats['trans_sentences']}")
    print(f"  ✅ 高置信配对（有共享锚点，脚本自动核销）: {stats['highconf_pairs']} 对"
          f"（{stats['highconf_pairs'] / total_sents:.0%}）")
    print(f"  ⚠️  lowconf 配对（配对成立但锚点依据薄弱，v3.2.14）: {lowconf_shown}"
          f"（conflict {stats['lowconf_conflict']} / one_side {stats['lowconf_one_side']}"
          f" / no_anchor {stats['lowconf_no_anchor']}"
          f"{'' if args.include_noanchor else ' 已隐藏'}）")
    print(f"  ⚠️  strong gap（疑似漏译，须 AI 判定）: {stats['strong']}")
    print(f"  ℹ️  weak gap（合并/语序调整候选）: {stats['weak']}")
    print(f"  ℹ️  extra（多译候选）: {stats['extra']}")
    if stats["paragraphs_missing_trans"]:
        print(f"  ⚠️  {stats['paragraphs_missing_trans']} 个原文段落号在译文中无对应（见 deterministic num_parity）")
    print(f"[INFO] gap 清单已保存: {out_path}")
    print(f"[INFO] strong gap = B 级候选须 A2 逐条判定；weak/extra/lowconf = C 级参考，"
          f"A2 快速过（lowconf 须核实配对是否成立）")
    if idx_path is not None:
        print(f"[INFO] 句索引已保存: {idx_path}")
        if stats["needs_review"]:
            _by = " / ".join(f"{k} {v}"
                             for k, v in sorted(stats["needs_review_by"].items()))
            print(f"[INFO] 句索引待判定句（needs_review=1）: {stats['needs_review']} 条"
                  f"（构成：{_by}）"
                  f" —— 分母来自脚本，销号由 A 申报，verify_coverage.py 机械校验")
        else:
            print("[INFO] 句索引待判定句（needs_review=1）: 0 条"
                  " —— **不等于探针没跑**：逐句比过锚点后无强制裁决项"
                  f"（已配对 {stats['highconf_pairs']} 对高置信 + "
                  f"lowconf no_anchor {stats['lowconf_no_anchor']} 对不强制）。"
                  "逐句依据见句索引 evidence 列")
    else:
        print("[INFO] --no-index：未产出句索引，句级核销无客观分母")
    return 0


if __name__ == "__main__":
    sys.exit(main())
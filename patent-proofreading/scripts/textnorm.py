#!/usr/bin/env python3
r"""文本归一化与数字提取的唯一实现（v4.4.9）

背景：全角数字归一 `str.maketrans('０１２３４５６７８９','0123456789')` 此前在 10+ 个脚本里
各写一遍，数字提取也有 set / Counter 两套实现。改一处口径要改十几处，极易漂移。

本模块提供：
  · FW_DIGITS   —— 全角数字 → 半角数字的映射表
  · to_half(s)  —— 按 FW_DIGITS 归一
  · NUM_RE      —— 数字/附图标记 提取正则（1~3 位，可带 -－ 连字符）
  · numbers(t)  —— 返回 Counter（保留次数），用于多重集对账
  · number_set(t)—— 返回 set（只判有无），用于粗筛
"""
from __future__ import annotations

import re
from collections import Counter

FW_DIGITS = str.maketrans('０１２３４５６７８９', '0123456789')
NUM_RE = re.compile(r'[0-9０-９]{1,3}(?:[-－][0-9０-９]{1,3})?')


def to_half(text: str) -> str:
    return (text or '').translate(FW_DIGITS).replace('－', '-')


MARK_RE = re.compile(r'[0-9０-９]{1,3}(?:[-－][0-9０-９]{1,3})?')
_DEC_RE = re.compile(r'\d+(?:[.．]\d+)?')  # v4.5.1：小数算一个数，避免「5.0」被拆成 5 和 0


def numbers(text: str, mark: bool = False) -> Counter:
    r"""数字多重集（全角已归一）。

    mark=False（默认）→ \d+ 纯数字串，用于 num_parity 的数值集合对账；
    mark=True        → `MARK_RE`：带连字符的附图标记（1-2、１０－２０），用于 risk_selector 的粗筛。
    """
    pat = MARK_RE if mark else re.compile(r'\d+')
    return Counter(n.translate(FW_DIGITS).replace('－', '-') for n in pat.findall(text or ''))


def number_set(text: str, mark: bool = False) -> set:
    return set(numbers(text, mark))

_SENT_END = re.compile(r'(?<=[。！？!?])')  # v4.5.0：分号只分隔分句，不切句
_SENT_END_DOT = re.compile(r'(?<=[.?!])(?=\s)')


def split_sentences(text: str, ascii_dot: bool = False, keep_original: bool = True) -> list:
    """统一切句（v4.4.10）。

    · 只按句末标点（。！？!?）切——**不切分号、不切小数点**（分号分隔分句，属同一句）：旧版 count_term_occurrence
      用 `[。．.！!？?]` 会把「2.0」切成「2」「0」，实测 233078 原文 633 句→945、译文 644→1373，
      句级对账几乎必然不等，只能回退段级（频次表 216 条噪声）。
    · keep_original=True（默认）：在**归一后的副本**上切分，再按段长回到**原文切片**，
      避免把「第１」改写成「第1」写进报告（下游要按片段回原文 grep）。
      归一映射是逐字符 1:1，长度不变，故可回切。
    · ascii_dot=True：额外按「英文句点+空白」切，用于含英文句子的稿件。
    """
    text = (text or '').replace('\n', ' ')
    norm = to_half(text)
    pats = [_SENT_END] + ([_SENT_END_DOT] if ascii_dot else [])
    parts = [norm]
    for pat in pats:
        nxt = []
        for part in parts:
            nxt.extend(pat.split(part))
        parts = nxt
    if not keep_original:
        return [x.strip() for x in parts if x.strip()]
    out, pos = [], 0
    for part in parts:
        seg = text[pos:pos + len(part)]
        pos += len(part)
        if seg.strip():
            out.append(seg.strip())
    return out or ([text.strip()] if text.strip() else [])

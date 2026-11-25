#!/usr/bin/env python3
"""句式规则唯一实现（v4.4.7）

背景：`pre_scan.py` 的 PATTERN_RULES 与 `risk_segment_selector.py` 的 PATTERNS 曾各存一份，
规则内容重复但演化不同步——`であって` 在 pre_scan 里已收紧为「名词 + であって」并带 expected 判定，
risk_selector 仍是旧的「含『是』即报」，同一段被两处各判一次，且误报口径不一致。

本模块提供：
  · RULES          —— 规则表（ja / expected / bad / note / priority）
  · is_risk()      —— 统一判定：命中 ja → 译文命中 expected 为合规；命中 bad 为偏离
  · repeated_fragment() —— 译文重复片段检测（两脚本共用同一个正则）

两侧都 import 本模块，规则只改一处。
"""
from __future__ import annotations

import re

RULES = [
    {
        'name': 'であって_位置限定',
        'ja': r'であって(?!よ|も)',
        'expected_zh': r'位于|处于|设在|安装在|置于',
        'bad_zh': r'是|为',
        'note': 'であって 表示位置限定，建议译为"位于/在"',
        'priority': 'high',
        # 只有「名词（面/上/内/側/端/部/間/中）+ であって」才是位置限定；
        # 「断面模式図であって、…を示す図」「Aであって、B」是并列/限定型，不适用。
        'require_src': r'(面|上|内|側|侧|端|部|間|间|中)であって',
    },
    {
        'name': 'に当接する',
        'ja': r'に当接',
        'expected_zh': r'抵接于',
        'bad_zh': r'抵接[、，。；\s]|抵接$|抵接[^于]',
        'note': 'に当接する 建议译为"抵接于"',
        'priority': 'low',
    },
    {
        'name': 'を囲むように',
        'ja': r'を囲むように',
        'expected_zh': r'以包围.*的方式|包围.*地',
        'bad_zh': r'围住|围绕',
        'note': 'を囲むように 建议译为"以包围...的方式"',
        'priority': 'medium',
    },
    {
        'name': 'ことが可能である',
        'ja': r'ことが可能である|が可能であり',
        'expected_zh': r'能够|可以',
        'bad_zh': r'可能|也许',
        'note': 'ことが可能である 建议译为"能够"',
        'priority': 'medium',
    },
    {
        'name': 'ように構成されている',
        'ja': r'ように構成さ',
        'expected_zh': r'构成为',
        'bad_zh': r'构成(?!为)',
        'note': 'ように構成されている 建议译为"构成为"',
        'priority': 'medium',
    },
]

REPEAT_RE = re.compile(r'(\S{4,})(\s*\1)+')
_NUM_ONLY = re.compile(r'^[0-9\-－、，\.]+$')


def applicable(rule: dict, src_text: str) -> bool:
    """原文是否真的触发该规则（含 require_src 的附加限定）。"""
    if not rule.get('ja'):
        return True
    if not re.search(rule['ja'], src_text):
        return False
    need = rule.get('require_src')
    return bool(re.search(need, src_text)) if need else True


def verdict(rule: dict, src_text: str, trans_text: str) -> str:
    """返回 'ok' / 'risk' / ''（不适用或未命中）。

    统一判定顺序：命中 expected → ok；否则命中 bad → risk；都不命中 → ''（第三种表达，不判）。
    """
    if not applicable(rule, src_text):
        return ''
    if rule.get('expected_zh') and re.search(rule['expected_zh'], trans_text):
        return 'ok'
    if re.search(rule['bad_zh'], trans_text):
        return 'risk'
    return ''


def repeated_fragment(trans_text: str, min_len: int = 4, min_cjk: int = 0) -> str:
    """译文重复片段：返回首个重复片段，无则返回 ''。

    min_len / min_cjk 由调用方决定：
      · pre_scan：min_len=4, min_cjk=2（正式产物；只含 1 个汉字的重复如「Mg-Zn相」属噪声）
      · risk_segment_selector：min_len=2, min_cjk=0（粗筛，宁可多报，交给 A2 过滤）
    """
    pat = re.compile(r'(\S{%d,})(\s*\1)+' % max(2, int(min_len)))
    for m in pat.finditer(trans_text or ''):
        frag = m.group(1)
        if _NUM_ONLY.match(frag):
            continue
        if min_cjk:
            cjk = len(re.sub(r'[^\u4e00-\u9fff]', '', frag))
            if cjk < min_cjk:
                continue
        return frag
    return ''

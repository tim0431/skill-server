#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""langpairs.py —— 语言对注册表 + 每个检查项在该对下「可用 / 降级 / 不适用」

## 为什么要有这张表

本 skill 的绝大多数脚本是**按「日文→中文」写死**的：`pre_scan` 的模式是日文句式、
`detect_structure_risks` 的 13 类是日汉语序差异、`detect_jp_chars` 查的是日文新字体
残留、`check_antecedent` 查的是中文「所述」。把它们直接拿去跑 英→中 / 中→德，
结果是**零命中且 exit 0**——报告全绿，读的人以为「查过了，没问题」。

2026-09-24 已经踩过一次同类事故（中→日 的材料跑日→中 链路，报告「看似正常但一半噪声」）。
故本表把「哪一项在哪个语言对下有意义」写成**可执行的事实**，脚本按它决定：
跑、降级跑、还是**明确拒绝并说明原因**。三者的区别必须在输出里看得见。

## 支持的语言对（v4.2.0）

| 代号 | 方向 | 说明 |
|------|------|------|
| `ja>zh` | 日→中 | 完整能力（全部检查项） |
| `zh>ja` | 中→日 | 反向：日文结构清单改为「中文→日文」的对应方向 |
| `en>zh` | 英→中 | 部分能力：无日文专用检查，术语走 LLM 提取 |
| `zh>en` | 中→英 | 部分能力 |
| `zh>de` | 中→德 | 部分能力 |
| `en>de` | 英→德 | 部分能力 |

未登记的对一律**不支持**：`plan()` 抛错，调用方必须停下来问用户，不得硬跑。

用法：
    python3 scripts/langpairs.py --pair en>zh        # 打印该对的检查矩阵
    python3 scripts/langpairs.py --pair en>zh --json # 机器读
    python3 scripts/langpairs.py --list              # 列出所有支持的对
"""

import argparse
import json
import sys

# 检查项 → 各项在语言对下的状态
#   full   : 正常跑
#   basic  : 跑，但只覆盖语言无关部分（长度/数字/编号/引文真实性/对齐）
#   skip   : 不适用，脚本须打印原因并跳过（不得静默产出空表）
CHECKS = {
    'align_paragraphs':   '段落内容对齐（数字/拉丁/汉字二元组锚点 + 单调 DP）',
    'align_sentences':    '句级对齐缺口检测（漏译探针）',
    'deterministic':      '确定性检查（数字/编号/引用/上下标/括号对）',
    'risk_select':        '风险段预选（长度比/编号缺失/重复片段/句式模式）',
    'pre_scan':           '预扫描（日语高频句式与术语译法映射）',
    'structure_risks':    '日→中 13 类结构错误预筛',
    'jp_chars':           '日文汉字残留检测',
    'antecedent':         '「所述」引用基础检查',
    'term_extract':       '术语候选提取（正则；无正则时走 LLM）',
    'term_confirm':       '术语语义确认与落表',
    'semantic_5dim':      '逐对语义五维（限定强度/集合/管辖/量化/专业义项）',
    'src_verify':         'src_text / trans_text 真实性核验',
    'coverage':           '段级/句级核销校验',
    'oa_mode':            'OA 通知书译文校对模式',
}

# 每个语言对的矩阵。未列出的检查默认 'basic'。
PAIRS = {
    'ja>zh': {
        'label': '日文→中文', 'src': 'ja', 'tgt': 'zh', 'capability': 'full',
        'overrides': {},                       # 全部 full
    },
    'zh>ja': {
        'label': '中文→日文', 'src': 'zh', 'tgt': 'ja', 'capability': 'full',
        'overrides': {
            # 13 类清单是「日文原文的结构歧义在中文里被误译」，反向语义不同，需另一份清单
            'structure_risks': 'basic',
            'jp_chars': 'skip',                # 日文汉字残留只对「日→中」有意义
        },
    },
    'en>zh': {
        'label': '英文→中文', 'src': 'en', 'tgt': 'zh', 'capability': 'partial',
        'overrides': {
            'pre_scan': 'skip',                # 日文句式，英文不适用
            'structure_risks': 'skip',         # 日汉语序差异
            'jp_chars': 'skip',
            'term_extract': 'basic',           # 有 en 正则提取器，但术语表口径需重建
            'oa_mode': 'basic',
        },
    },
    'zh>en': {
        'label': '中文→英文', 'src': 'zh', 'tgt': 'en', 'capability': 'partial',
        'overrides': {
            'pre_scan': 'skip',
            'structure_risks': 'skip',
            'jp_chars': 'skip',
            'antecedent': 'skip',              # 「所述」是中文侧现象，英文译文无此形态
            'term_extract': 'basic',
            'oa_mode': 'basic',
        },
    },
    'zh>de': {
        'label': '中文→德文', 'src': 'zh', 'tgt': 'de', 'capability': 'partial',
        'overrides': {
            'pre_scan': 'skip',
            'structure_risks': 'skip',
            'jp_chars': 'skip',
            'antecedent': 'skip',
            'term_extract': 'basic',           # 无德文正则提取器 → 必须走 LLM（--src-lang de）
            'oa_mode': 'basic',
        },
    },
    'en>de': {
        'label': '英文→德文', 'src': 'en', 'tgt': 'de', 'capability': 'partial',
        'overrides': {
            'pre_scan': 'skip',
            'structure_risks': 'skip',
            'jp_chars': 'skip',
            'antecedent': 'skip',
            'term_extract': 'basic',
            'oa_mode': 'skip',
        },
    },
}

# 中文侧专有检查：目标语言不是中文时一律不适用
_ZH_TARGET_ONLY = ('antecedent',)


def supported_pairs():
    return sorted(PAIRS)


def parse_pair(s):
    """'en>zh' / 'en-zh' / 'en_zh' → 'en>zh'"""
    s = (s or '').strip().lower().replace('-', '>').replace('_', '>')
    if s.count('>') != 1:
        raise ValueError(f'语言对写法应为 src>tgt（如 en>zh），收到：{s!r}')
    return s


def plan(pair):
    """返回该语言对的检查矩阵：{check: {'status':…, 'label':…}}。"""
    pair = parse_pair(pair)
    if pair not in PAIRS:
        raise KeyError(
            f'不支持的语言对：{pair}。当前支持：{"、".join(supported_pairs())}。'
            f'新增方向需先登记 PAIRS 并补对应资产，不得直接硬跑。')
    conf = PAIRS[pair]
    out = {}
    for cid, desc in CHECKS.items():
        st = conf['overrides'].get(cid, 'full')
        if cid in _ZH_TARGET_ONLY and conf['tgt'] != 'zh':
            st = 'skip'
        out[cid] = {'status': st, 'label': desc}
    return out


def skipped(pair):
    return [c for c, v in plan(pair).items() if v['status'] == 'skip']


def main():
    ap = argparse.ArgumentParser(description='语言对注册表与检查矩阵')
    ap.add_argument('--pair', help='如 ja>zh / en>zh / zh>de / en>de')
    ap.add_argument('--list', action='store_true', help='列出所有支持的语言对')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()

    if args.list or not args.pair:
        if args.json:
            print(json.dumps({k: {'label': v['label'], 'capability': v['capability']}
                              for k, v in PAIRS.items()}, ensure_ascii=False, indent=1))
        else:
            print('支持的语言对：')
            for k in supported_pairs():
                print(f'  {k:6s} {PAIRS[k]["label"]:8s} ({PAIRS[k]["capability"]})')
        return 0

    try:
        m = plan(args.pair)
    except (KeyError, ValueError) as e:
        print(f'错误：{e}', file=sys.stderr)
        return 2

    pair = parse_pair(args.pair)
    conf = PAIRS[pair]
    if args.json:
        print(json.dumps({'pair': pair, 'capability': conf['capability'],
                          'checks': m}, ensure_ascii=False, indent=1))
        return 0

    print(f'{pair}（{conf["label"]}）能力：{conf["capability"]}')
    mark = {'full': '✓ 正常跑', 'basic': '△ 降级跑', 'skip': '✗ 不适用（须跳过并说明）'}
    for cid in CHECKS:
        st = m[cid]['status']
        print(f'  {mark[st]:22s} {cid:16s} {CHECKS[cid]}')
    sk = skipped(pair)
    if sk:
        print(f'\n⚠️ 本对必须跳过 {len(sk)} 项：{"、".join(sk)}')
        print('   跳过时脚本须打印「不适用于 <pair>」并**不得产出空表冒充已检查**。')
    return 0


if __name__ == '__main__':
    sys.exit(main())

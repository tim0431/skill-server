#!/usr/bin/env python3
"""
Step 1.5b 日→中结构错误候选句预筛（脚本化）

目的：对「日→中机器翻译结构错误高发清单」13 类中「可规则化」的 6 类做召回式预筛，
在 AI 校对前产出候选风险句，让 A2 agent 聚焦检查对应类型，而非全文盲扫。

覆盖类型（召回式，宁多勿漏，误报由 A2 agent 过滤）：
  1   格助词管辖范围误判（に + を 同句）
  4/9 被动/使役语态（され/られ/させ）
  6   否定范围误判（句含 ない/ません）
  7   による修饰方向（による/によって/により）
  10  限定词作用范围（のみ/だけ/しか/ばかり）
  13  上下标/附图标记（字母+数字 / 式 / 図）

未覆盖类型（需语义判断，仍由 A agent 全文检查）：
  2 长定语、3 并列断句、5 从句嵌套、8 多重并列、11 同格、12 平行句型

用法（与 pre_scan.py 对齐，读完整原文 + --scope 自行分割）：
  python3 detect_structure_risks.py \
      --src 原文.txt \
      --scope spec|claim|full \
      -o workspace/{案号}/_structure_risks.csv

输出 CSV 字段：
  scope, unit_no, type_no, type_name, sentence
  scope=spec 时 unit_no 为段落号；scope=claim 时 unit_no 为权利要求编号
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError
import textnorm

import argparse
import csv
import re
import sys
from collections import Counter
from pathlib import Path

import claim_mark  # 权项标记的唯一实现（与 runner.py 共用）
import para_mark  # 段号标记的唯一实现（与 runner.py 共用）


# ── 说明书/权利要求分割（与 pre_scan.py 对齐）──────────────────


def split_spec_claims(text: str) -> tuple[str, str]:
    """按标题行分割说明书和权利要求，返回 (说明书, 权利要求书)。

    权项段截断到下一份文件标题（如「说明书」），避免把说明书正文里的编号
    列表当成权项。找不到权项标题时第二项返回 ""（调用方自行兜底）。
    """
    return claim_mark.split_spec_claims(text)


def split_paragraphs(text: str) -> list[tuple[int, str]]:
    """按段号切段，返回 [(段号, 含段号的段全文)]。统一走 scripts/para_mark.py。

    原先本文件自带一份**无回退**实现：输入不带【NNNN】段号时静默返回空，
    候选/覆盖核销因此整块消失且不报警。现统一到唯一实现（含自动补号）。
    """
    return para_mark.parse(text, autonumber=True).units



def split_claims(text: str) -> list[tuple[int, str]]:
    """按权项编号拆分，返回 [(权项号, 含编号标记的权项全文)]。

    标记识别统一走 scripts/claim_mark.py。原实现用「行首数字 + 空格/逗号/
    顿号就算权项」的松口径，会把正文里的编号列表也切进来，且不认
    [权利要求N] /（附记N）等写法。
    """
    return claim_mark.split_claims_list(text, keep_mark=True)


# ── 召回式规则 ─────────────────────────────────────────────────

# Unicode 上下标字符范围（v2.20.2：主流程用 docx_to_text_subsup.py 输出 Unicode 角标，
# 类型13 须匹配这些字符，否则「字母+数字」正则 [A-Za-z]\d 会漏掉 mm²/CO₂ 等）
# 含：¹²³(U+00B2/B3/B9)、⁰-⁹ ⁺⁻⁼⁽⁾ ⁿ ⁱ(U+2070-207F)、₀-₉ ₊₋₌₍₎ ₐₑₒₓ…(U+2080-209F)、
#     上标字母 ᵃᵇᶜ…(U+02B0-02FF / 1D2C-1D6A / 1D9C-1DBF)、下标 j ⱼ(U+2C7C)
_SUBSUP_RE = re.compile(r'[\u00B2\u00B3\u00B9\u02B0-\u02FF\u1D2C-\u1D6A\u1D9C-\u1DBF\u2070-\u209F\u2C7C]')

STRUCTURE_RULES = [
    # v4.5.2：原判据「句内有 に 且有 を」几乎命中所有技术句（233078 实测 212/583，占 36%）
    # 真正的歧义形态是「名词 + に +（6~60 字修饰）+ を + 动词」：に 到 を 之间有内容且无标点
    # 打断，才可能管辖范围误判。短句与「に…を」紧邻的固定搭配不算。
    (1, '格助词管辖范围', lambda s: bool(
        len(s) >= 40 and re.search(r'[\u4e00-\u9fffァ-ヶー]{2,}に[^、。；,;]{6,60}を', s)
    )),
    (4, '被动使役语态', lambda s: bool(re.search(r'され|られ|させ', s))),
    (6, '否定范围', lambda s: bool(re.search(r'ない|ません', s))),
    (7, 'による修饰方向', lambda s: bool(re.search(r'による|によって|により', s))),
    (10, '限定词作用范围', lambda s: bool(re.search(r'のみ|だけ|しか|ばかり', s))),
    (13, '上下标附图标记', lambda s: bool(_SUBSUP_RE.search(s) or re.search(r'[A-Za-z]\d|[式図]', s))),
]

SENT_SPLIT = textnorm._SENT_END  # 统一走 textnorm


def detect(text: str, mode: str, scope: str) -> list:
    units = split_paragraphs(text) if mode == 'spec' else split_claims(text)
    rows = []
    for no, content in units:
        body_lines = [
            l for l in content.splitlines()
            if not (l.strip().startswith('【') and l.strip().endswith('】'))
        ]
        body = '\n'.join(body_lines)
        for sent in SENT_SPLIT.split(body):
            sent = sent.strip()
            if not sent:
                continue
            for type_no, type_name, pred in STRUCTURE_RULES:
                if pred(sent):
                    rows.append({
                        'scope': scope,
                        'unit_no': no,
                        'type_no': type_no,
                        'type_name': type_name,
                        'sentence': sent,
                    })
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', required=True, help='日文原文（完整原文，脚本自行分割）')
    ap.add_argument('--scope', choices=['spec', 'claim', 'claims', 'full'], type=lambda s: ('claims' if s == 'claim' else s), default='full')
    ap.add_argument('-o', '--output', default=None, help='输出 CSV 路径（默认 stdout）')
    ap.add_argument('--pair', default='ja>zh',
                    help='语言对（ja>zh / en>zh / zh>de / en>de 等）；'
                         '不适用时本脚本明确跳过，不产出空表')
    args = ap.parse_args()
    # v4.2.0：本脚本是「structure_risks」，只在部分语言对下有意义。不适用时必须**明确拒跑**，
    # 不得产出空表——空表 + exit 0 会被读成「查过了，没问题」（2026-09-24 已踩过同类事故）。
    try:
        import langpairs
        if 'structure_risks' in langpairs.skipped(args.pair):
            _lbl = langpairs.PAIRS[langpairs.parse_pair(args.pair)]['label']
            print(f'[N/A] 日→中 13 类结构错误预筛 不适用于 {args.pair}（{_lbl}）——本项跳过，'
                  f'须在报告的「本对未做的检查」中声明', file=sys.stderr)
            sys.exit(0)
    except ImportError:
        # 脚本被当模块导入（sys.path 不含 scripts/）时 langpairs 可能不可见：
        # 按默认 ja>zh 继续，不得因为拿不到矩阵就崩
        pass
    except KeyError as e:
        print(f'错误：{e}', file=sys.stderr)
        sys.exit(2)

    text = Path(args.src).read_text(encoding='utf-8-sig')
    spec_text, claims_text = split_spec_claims(text)
    if args.scope == 'claims' and not claims_text.strip() and text.strip():
        claims_text = text

    # ── 防静默空跑 ──
    # 2026-09-24 起 split_paragraphs 统一走 para_mark（无段号输入会自动补号），
    # 故「传不带段号的原文」这条常见原因已不再成立；本守卫退化为最后一道兜底。
    # 原实现无守卫：若 --src 传入不带【NNNN】段号的原始正文，split_paragraphs 返回空，
    # detect() 一条都不扫，结果写出「只有表头」的 CSV 并退出码 0——看起来像「无结构风险」。
    # 实测 232923-SUZ：--src 原文.txt → exit 0 / 0 行 / 零提示。
    parsed = 0
    if args.scope in ('spec', 'full'):
        parsed += len(split_paragraphs(spec_text))
    if args.scope in ('claims', 'full'):
        parsed += len(split_claims(claims_text))
    if parsed == 0:
        print('错误：未能从 --src 解析出任何段落/权利要求单元，本次结构风险扫描实际未执行。',
              file=sys.stderr)
        print(f'  scope={args.scope}；spec 需要【NNNN】段号，claim 需要【請求項N】或「N、」编号。',
              file=sys.stderr)
        print('  常见原因：传入了不带标记的原始正文（如 原文.txt）——'
              '请改用带段号的版本（如 原文_spec.txt / 原文_full_numbered.txt）。', file=sys.stderr)
        sys.exit(2)

    rows = []
    if args.scope in ('spec', 'full'):
        rows += detect(spec_text, 'spec', 'spec')
    if args.scope in ('claims', 'full'):
        rows += detect(claims_text, 'claim', 'claim')

    fields = ['scope', 'unit_no', 'type_no', 'type_name', 'sentence']
    if args.output:
        with open(args.output, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
        print(f'[detect_structure_risks] {len(rows)} 候选风险句 → {args.output}', file=sys.stderr)
    else:
        w = csv.DictWriter(sys.stdout, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    c = Counter(r['type_no'] for r in rows)
    for tno, name, _ in STRUCTURE_RULES:
        print(f'  类型{tno} {name}: {c.get(tno, 0)} 句', file=sys.stderr)


if __name__ == '__main__':
    main()
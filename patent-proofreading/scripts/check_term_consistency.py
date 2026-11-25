# [已合并] v4.4.6 起本脚本作为 check_terms.py 的实现模块保留（不再单独调用）。
# 统一入口: python3 check_terms.py --src … --trans … --terminology … -o <目录>

#!/usr/bin/env python3
"""术语译法一致性检查（v4.4.5 —— 从 pre_scan.py 拆出的独立脚本）

目的：只做一件事——确认「同一个日文术语，全文是否只有一种中文译法」。
与 count_term_occurrence.py 分工：
  · 本脚本：译法是否统一（同一术语出现 A、B 两种中文）
  · count_term_occurrence.py：出现次数是否对得上（原文 3 次、译文 2 次 → 漏译）

判定优先级：
  1. 有 --multi（多译文对照.csv，含「首选」）→ 出现非首选译法即 risk（偏离首选）
  2. 无首选但有 ≥2 种译法 → risk（多译法）
  3. 只有 1 种译法但有段落未命中任何规定译法 → risk（未匹配，疑似改译或沿用日文）
  4. 只有 1 种且全文命中、出现 ≥2 次 → ok

输出 CSV（一行 = 一个术语 × 一种写法）：
  term_ja, std_zh, variant, count, locations, issue_type, severity, note

用法：
  python3 check_term_consistency.py \
      --src 原文_spec.txt --trans 译文_spec.txt \
      --terminology internal_terminology.md \
      [--multi 多译文对照.csv] --scope spec \
      -o workspace/{案号}/_term_consistency.csv
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import defaultdict
from pathlib import Path

import claim_mark
import para_mark

UNMATCHED = '[未匹配]'


def load_terminology(path: str) -> dict:
    """读取术语表 md 表格，返回 {日文: 中文（可能含 | 分隔的多译法）}。"""
    terms = {}
    if not path:
        return terms
    p = Path(path)
    if not p.exists():
        return terms
    text = p.read_text(encoding='utf-8-sig')
    in_table = False
    header = None
    for line in text.splitlines():
        if '|' in line and ('原文' in line or '日文' in line):
            in_table = True
            header = [c.strip() for c in line.split('|') if c.strip()]
            continue
        if in_table and line.strip().startswith('|'):
            cells = [c.strip() for c in line.split('|')]
            cells = [c for c in cells if c]
            if not cells or all(set(c) <= set('-:') for c in cells):
                continue
            if header and len(cells) >= 2:
                ja, zh = cells[0], cells[1]
                if ja and ja not in ('原文', '日文'):
                    terms[ja] = zh
    return terms


def load_multi(path: str) -> dict:
    """读取多译文对照.csv（6 列），返回 {日文: {'preferred':…, 'variants':[…]}}。"""
    multi = {}
    if not path:
        return multi
    if not Path(path).exists():
        return multi
    with open(path, encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            ja = (row.get('原文(日语)') or '').strip()
            variants = [t.strip() for t in (row.get('译文(用|分隔)') or '').split('|') if t.strip()]
            pref = (row.get('首选') or '').strip()
            if ja and variants:
                multi[ja] = {'preferred': pref, 'variants': variants}
    return multi


def scan(units: list, trans_units: list, terminology: dict, multi: dict) -> list[dict]:
    src_map = {no: text for no, text in units}
    trans_map = {no: text for no, text in trans_units}
    all_nos = sorted(set(src_map) & set(trans_map))
    rows: list[dict] = []

    for term in terminology.keys():
        mapping = defaultdict(list)
        if multi and term in multi:
            alts, pref = multi[term]['variants'], multi[term]['preferred']
        else:
            std = terminology.get(term, '')
            alts = [z.strip() for z in re.split(r'[|｜/]', std) if z.strip()]
            pref = ''
        if not alts:
            continue

        for no in all_nos:
            src_text, trans_text = src_map[no], trans_map[no]
            if term not in src_text:
                continue
            # v4.6.6（P0-3）：原来用 next() 只取第一个命中的变体，同一段里「基板/衬底」并存
            # 时只记一种，`len(variants) > 1` 永远不成立 → 同段译法漂移抓不到。
            # 改为遍历全部变体，按长度降序 + 区间占位，避免「基板」与「基板部」重叠双记。
            _spans, _hits = [], []
            for _alt in sorted([a for a in alts if a], key=len, reverse=True):
                for _m in re.finditer(re.escape(_alt), trans_text):
                    if any(_s < _m.end() and _m.start() < _e for _s, _e in _spans):
                        continue
                    _spans.append((_m.start(), _m.end()))
                    _hits.append(_alt)
            hit = _hits[0] if _hits else None
            if _hits:
                for _h in dict.fromkeys(_hits):
                    if str(no) not in mapping[_h]:
                        mapping[_h].append(str(no))
            else:
                mapping[UNMATCHED].append(str(no))

        if not mapping:
            continue

        real = {k: v for k, v in mapping.items() if not k.startswith(UNMATCHED)}
        unmatched_loc = mapping.get(UNMATCHED, [])
        std_zh = pref or (alts[0] if alts else '')

        if pref and real:
            for variant, locs in real.items():
                if variant == pref:
                    continue
                rows.append({'term_ja': term, 'std_zh': pref, 'variant': variant,
                             'count': len(locs), 'locations': ','.join(locs[:8]),
                             'issue_type': '偏离首选', 'severity': 'risk',
                             'note': f'术语表首选「{pref}」，本写作「{variant}」'})

        if len(real) > 1 and not (pref and any(v != pref for v in real)):
            for variant, locs in real.items():
                rows.append({'term_ja': term, 'std_zh': std_zh, 'variant': variant,
                             'count': len(locs), 'locations': ','.join(locs[:8]),
                             'issue_type': '多译法', 'severity': 'risk',
                             'note': '全文存在 %d 种译法：%s' % (len(real), '、'.join(list(real)[:4]))})

        if unmatched_loc:
            rows.append({'term_ja': term, 'std_zh': std_zh, 'variant': '', 'count': len(unmatched_loc),
                         'locations': ','.join(unmatched_loc[:8]), 'issue_type': '未匹配',
                         'severity': 'risk',
                         'note': '%d 处未匹配到规定译法「%s」（疑似改译或沿用日文）'
                                 % (len(unmatched_loc), std_zh or '—')})

        if not rows or all(r['term_ja'] != term for r in rows):
            if len(real) == 1 and len(list(real.values())[0]) >= 2:
                variant, locs = next(iter(real.items()))
                rows.append({'term_ja': term, 'std_zh': std_zh, 'variant': variant,
                             'count': len(locs), 'locations': ','.join(locs[:8]),
                             'issue_type': '一致', 'severity': 'ok',
                             'note': '共出现 %d 次，译法一致' % len(locs)})
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description='术语译法一致性检查')
    ap.add_argument('--src', required=True, help='日文原文 .txt（带段号/权项号）')
    ap.add_argument('--trans', required=True, help='中文译文 .txt')
    ap.add_argument('--terminology', required=True, help='内部术语表 .md')
    ap.add_argument('--multi', default=None, help='多译文对照.csv（含首选），可选')
    ap.add_argument('--scope', default='full', choices=['spec', 'claim', 'claims', 'full'], type=lambda s: ('claims' if s == 'claim' else s))
    ap.add_argument('-o', '--output', required=True, help='输出 CSV 路径')
    ap.add_argument('--pair', default='ja>zh', help='语言对；不适用时本脚本明确跳过')
    ap.add_argument('--allow-degraded', action='store_true',
                    help='段号体系不一致 / 未匹配率>80%% 时仍继续（默认判失败，避免静默空转）')
    args = ap.parse_args()

    try:
        import langpairs
        if 'pre_scan' in langpairs.skipped(args.pair):
            print('[N/A] 术语一致性 不适用于 %s ——本项跳过，须在报告「本对未做的检查」中声明'
                  % args.pair, file=sys.stderr)
            return 0
    except ImportError:
        pass

    src_path, trans_path = Path(args.src), Path(args.trans)
    if not src_path.exists() or not trans_path.exists():
        print('错误：原文或译文文件不存在', file=sys.stderr)
        return 1
    terminology = load_terminology(args.terminology)
    if not terminology:
        print('错误：术语表为空或无法解析（%s）——本脚本不做无术语表的猜测' % args.terminology,
              file=sys.stderr)
        return 2
    multi = load_multi(args.multi)

    src_text = src_path.read_text(encoding='utf-8-sig')
    trans_text = trans_path.read_text(encoding='utf-8-sig')
    src_spec, src_claims = claim_mark.split_spec_claims(src_text)
    trans_spec, trans_claims = claim_mark.split_spec_claims(trans_text)

    rows: list[dict] = []
    units = 0
    if args.scope in ('spec', 'full'):
        # v4.6.7：段号体系必须两边一致。para_mark 的 autonumber 只会给「没段号的一侧」
        # 从 1 重新编号；若原文无【NNNN】而译文有，两侧编号就不是同一套，
        # 按编号取译文会整篇错位 —— 实测 190077：原文 0 个段号 / 译文 266 个，
        # 结果 82 个术语全部「未匹配」，却输出 79 行 risk，看起来像查过了，实则空转。
        _s_has = bool(re.search(r'【\s*\d{3,4}\s*】', src_spec))
        _t_has = bool(re.search(r'【\s*\d{3,4}\s*】', trans_spec))
        if _s_has != _t_has:
            msg = ('原文段号 %s / 译文段号 %s —— 两侧段号体系不一致，按段号比对会整篇错位。\n'
                   '处置：先用 para_mark 把两侧统一编号（生成 原文_spec.txt / 译文_spec.txt 的带号版本）再跑本检查。'
                   % ('有【NNNN】' if _s_has else '无【NNNN】', '有【NNNN】' if _t_has else '无【NNNN】'))
            if not args.allow_degraded:
                print('错误：' + msg, file=sys.stderr)
                return 2
            print('警告：' + msg, file=sys.stderr)
        s = para_mark.parse(src_spec, autonumber=True).units
        t = para_mark.parse(trans_spec, autonumber=True).units
        units += len(s)
        rows += scan(s, t, terminology, multi)
    if args.scope in ('claims', 'full'):
        s = claim_mark.split_claims_list(src_claims, keep_mark=True)
        t = claim_mark.split_claims_list(trans_claims, keep_mark=True)
        units += len(s)
        rows += scan(s, t, terminology, multi)

    if units == 0:
        print('错误：未能解析出任何段落/权利单元（需【NNNN】段号或权项编号），本次检查未执行',
              file=sys.stderr)
        return 2

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=['term_ja', 'std_zh', 'variant', 'count',
                                          'locations', 'issue_type', 'severity', 'note'])
        w.writeheader()
        w.writerows(rows)

    # v4.6.7：未匹配率过高说明段号错位或术语表与译文根本不符，此时「risk」不代表发现，
    # 必须让调用方看到「本次结果不可信」而不是一堆看似有用的行。
    _unm = sum(1 for r in rows if r.get('issue_type') == '未匹配')
    if rows and _unm / len(rows) > 0.8:
        _ratio = 100.0 * _unm / len(rows)
        _msg = ('%.0f%% 的术语判定为「未匹配」（%d/%d）——通常意味着段号错位、或术语表与译文不是同一份。'
                '本结果不可作为「无术语问题」的依据。' % (_ratio, _unm, len(rows)))
        if not args.allow_degraded:
            print('错误：' + _msg, file=sys.stderr)
            return 2
        print('警告：' + _msg, file=sys.stderr)

    risk = sum(1 for r in rows if r['severity'] == 'risk')
    print('✓ 术语一致性检查完成: %s' % out)
    print('  术语 %d 个，单元格 %d 个，输出 %d 行（risk %d / ok %d）'
          % (len(terminology), units, len(rows), risk, len(rows) - risk))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

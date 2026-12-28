#!/usr/bin/env python3
"""术语审计统一入口（v4.4.6 —— 合并三个术语检查）

合并前是三个各算一遍的实现：
  · pre_scan 里的术语映射       → 已并入
  · check_term_consistency.py   → 译法是否统一
  · count_term_occurrence.py    → 次数是否对得上
  · risk_segment_selector 的 terminology_check（表定 vs 命中对照）→ 已并入

现在一次切分、一次扫描，同时产出两张表（口径统一）：
  _term_consistency_{scope}.csv    一行 = 一个术语 × 一种写法（译法维度）
  _term_count_mismatch_{scope}.csv 一行 = 一处在句/段内的次数不等（频次维度）

用法：
  python3 check_terms.py \
      --src 原文_spec.txt --trans 译文_spec.txt \
      --terminology internal_terminology.md [--multi 多译文对照.csv] \
      --scope spec -o workspace/{案号}          # -o 为输出目录
"""
from __future__ import annotations

import argparse
import csv
import re
import json
import sys
from pathlib import Path

import claim_mark
import para_mark

import check_term_consistency as ctc
import count_term_occurrence as cto

CLAIM_OFFSET = 100000


def build_units(src_text: str, trans_text: str, scope: str):
    """一次切分，返回 (src_units, trans_units)。权项号加偏移，避免与段号冲突。"""
    src_spec, src_claims = claim_mark.split_spec_claims(src_text)
    trans_spec, trans_claims = claim_mark.split_spec_claims(trans_text)
    if scope == 'claims':
        if not src_claims.strip() and src_text.strip():
            src_claims = src_text
        if not trans_claims.strip() and trans_text.strip():
            trans_claims = trans_text
    s, t = [], []
    if scope in ('spec', 'full'):
        s += para_mark.parse(src_spec, autonumber=True).units
        t += para_mark.parse(trans_spec, autonumber=True).units
    if scope in ('claims', 'full'):
        s += [(no + CLAIM_OFFSET, txt) for no, txt in claim_mark.split_claims_list(src_claims, keep_mark=True)]
        t += [(no + CLAIM_OFFSET, txt) for no, txt in claim_mark.split_claims_list(trans_claims, keep_mark=True)]
    return s, t


def label(no) -> str:
    """权项的偏移号还原成真实项号，避免表里出现 100003。"""
    try:
        n = int(no)
    except (TypeError, ValueError):
        return str(no)
    return str(n - CLAIM_OFFSET) if n >= CLAIM_OFFSET else str(n)


def normalize_locations(rows):
    for r in rows:
        loc = r.get('locations') or ''
        if loc:
            r['locations'] = ','.join(label(x) for x in loc.split(',') if x)


def count_rows(src_units, trans_units, terminology):
    """频次对账：复用 count_term_occurrence 的实现，口径与合并前完全一致。"""
    src_map = dict(src_units)
    trans_map = dict(trans_units)
    compound_map = cto.build_compound_map(terminology)
    out = []
    for ja_term, zh_variants_raw in terminology.items():
        zh_variants = [z.strip() for z in re.split(r'[|｜/／]', zh_variants_raw) if z.strip()]
        if not zh_variants:
            continue
        if not any(ja_term in src_map.get(no, '') for no in src_map):
            continue
        for no in sorted(set(src_map) & set(trans_map)):
            if ja_term not in src_map[no]:
                continue
            ss = cto.split_sentences(src_map[no])
            ts = cto.split_sentences(trans_map[no])
            if len(ss) == len(ts):
                ja_c = cto.count_term_occurrences(ss, ja_term, compound_map.get(ja_term))
                zh_c = cto.count_zh_variants_occurrences(ts, zh_variants)
                for i, (a, b) in enumerate(zip(ja_c, zh_c)):
                    if a == b:
                        continue
                    out.append({'term_ja': ja_term, 'term_zh': ' | '.join(zh_variants),
                                'paragraph': label(no), 'sentence_idx': i + 1,
                                'ja_count': a, 'zh_count': b,
                                'diff_type': '原文>译文（可能漏译）' if a > b else '原文<译文（可能多译/误加）',
                                'src_sentence': ss[i][:150], 'trans_sentence': ts[i][:150],
                                'status': 'risk',
                                'note': '句内频次不一致：原文 %d 次 / 译文 %d 次' % (a, b)})
            else:
                a = sum(cto.count_term_occurrences(ss, ja_term, compound_map.get(ja_term)))
                b = sum(cto.count_zh_variants_occurrences(ts, zh_variants))
                if a == b:
                    continue
                out.append({'term_ja': ja_term, 'term_zh': ' | '.join(zh_variants),
                            'paragraph': label(no), 'sentence_idx': 0,
                            'ja_count': a, 'zh_count': b,
                            'diff_type': '原文>译文（可能漏译）' if a > b else '原文<译文（可能多译/误加）',
                            'src_sentence': '[段落级] 句子数不匹配(原文%d句/译文%d句)' % (len(ss), len(ts)),
                            'trans_sentence': '[段落级] 原文共 %d 次 / 译文共 %d 次' % (a, b),
                            'status': 'risk',
                            'note': '段落级频次不一致（句子数不匹配：原文%d句 vs 译文%d句）' % (len(ss), len(ts))})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description='术语审计（译法一致性 + 频次对账）')
    ap.add_argument('--src', required=True)
    ap.add_argument('--trans', required=True)
    ap.add_argument('--terminology', required=True)
    ap.add_argument('--multi', default=None, help='多译文对照.csv（含首选）')
    ap.add_argument('--scope', default='full', choices=['spec', 'claim', 'claims', 'full'], type=lambda s: ('claims' if s == 'claim' else s))
    ap.add_argument('-o', '--out-dir', required=True, help='输出目录（写两张 CSV）')
    ap.add_argument('--suffix', default='', help='可选文件名后缀（如 spec / claims），避免双 scope 互覆')
    ap.add_argument('--pair', default='ja>zh')
    args = ap.parse_args()

    for p in (args.src, args.trans):
        if not Path(p).exists():
            print('错误：文件不存在 %s' % p, file=sys.stderr)
            return 1
    terminology = ctc.load_terminology(args.terminology)
    if not terminology:
        print('错误：术语表为空或无法解析（%s）——不做无术语表的猜测' % args.terminology, file=sys.stderr)
        return 2
    multi = ctc.load_multi(args.multi)

    src_units, trans_units = build_units(
        Path(args.src).read_text(encoding='utf-8-sig'),
        Path(args.trans).read_text(encoding='utf-8-sig'), args.scope)
    if not (set(dict(src_units)) & set(dict(trans_units))):
        print('错误：未能解析出可对齐的单元（需【NNNN】段号或权项编号），本次未执行', file=sys.stderr)
        return 2

    cons = ctc.scan(src_units, trans_units, terminology, multi)
    normalize_locations(cons)
    cnt = count_rows(src_units, trans_units, terminology)

    outdir = Path(args.out_dir)
    outdir.mkdir(parents=True, exist_ok=True)
    # spec / claims 分别落盘，避免两次 scope 运行互相覆盖（generate_briefing 按 *_spec / *_claims 读取）
    sfx = ('_' + args.suffix.lstrip('_')) if args.suffix else ('' if args.scope == 'full' else '_' + args.scope)
    f1, f2 = outdir / ('_term_consistency%s.csv' % sfx), outdir / ('_term_count_mismatch%s.csv' % sfx)
    with open(f1, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=['term_ja', 'std_zh', 'variant', 'count', 'locations',
                                          'issue_type', 'severity', 'note'])
        w.writeheader()
        w.writerows(cons)
    with open(f2, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=['term_ja', 'term_zh', 'paragraph', 'sentence_idx',
                                          'ja_count', 'zh_count', 'diff_type',
                                          'src_sentence', 'trans_sentence', 'status', 'note'])
        w.writeheader()
        w.writerows(cnt)

    r1 = sum(1 for r in cons if r['severity'] == 'risk')
    # v4.6.9（C1）：单行 JSON（原 3~4 行中文每次调用都随上下文重发）
    print(json.dumps({'ok': True, 'consistency': {'file': f1.name, 'rows': len(cons), 'risk': r1},
                      'frequency': {'file': f2.name, 'mismatch': len(cnt)}}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

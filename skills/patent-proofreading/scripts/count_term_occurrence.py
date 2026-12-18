# [已合并] v4.4.6 起本脚本作为 check_terms.py 的实现模块保留（不再单独调用）。
# 统一入口: python3 check_terms.py --src … --trans … --terminology … -o <目录>

#!/usr/bin/env python3
"""
Step 1.7 术语出现频次对齐检查（v2.13.0 新增）

目的：确认术语表后，逐句扫描原文和译文中每个术语的出现次数。
如果同一句中原文术语出现 N 次、译文只出现 M 次（N ≠ M），标记为高风险。

原理：
  - 以句号（。．.）为单位分割原文和译文
  - 段落对齐 → 句内位置对齐（1→1, 2→2, ...）
  - 当句子数不匹配时，回退到段落级计数
  - 中文术语支持多译法变体（| 分隔），任一变体出现都计数

用法：
  python3 count_term_occurrence.py \
      --src 原文.txt \
      --trans 译文.txt \
      --terminology internal_terminology.md \
      --scope spec|claim|full \
      -o workspace/{案号}/_term_count_mismatch.csv

输出 CSV 字段：
  term_ja, term_zh, paragraph, sentence_idx, ja_count, zh_count,
  diff_type, src_sentence, trans_sentence, status, note
"""

# v3.2.13：本文件注解用了 PEP 604 的 `list[str] | None`（要求 Python 3.10+），
# 而注解在函数定义时即被求值——用系统自带 python3（macOS 为 3.9.6）运行会在
# import 阶段直接 TypeError。加 future import 让注解延迟为字符串，恢复 3.9 兼容。
from __future__ import annotations
import textnorm

import argparse
import csv
import re
import sys
from collections import defaultdict
from pathlib import Path

import claim_mark  # 权项标记的唯一实现（与 runner.py 共用）
import para_mark  # 段号标记的唯一实现（与 runner.py 共用）


# ── 句子分割符 ────────────────────────────────────────────────────

# 日文/中文句号（含半角句号），保留分隔符后面的空句会被 strip 过滤
SENTENCE_SPLIT_RE = textnorm._SENT_END  # 统一走 textnorm（不再把小数点当句末）


# ── 工具函数 ────────────────────────────────────────────────────

# v4.1.0：术语表里「没有译法」的条目（自动提取后未经确认，译法栏为 —/待补充）不得当作
# 「标准译法」参与判定。否则凡含这些词的段落都会被标成「译文未使用标准译法」——
# 233853 实测：627 条里 365 条（58%）无译法，导致 170 段中 153 段被误列为 low 风险。
_PLACEHOLDER_ZH = {'', '—', '–', '－', '-', '‐', '…', '...', '⋯', '?', '？',
                   '待补充', '待确认', '待定', 'n/a', 'N/A', 'NA'}


def usable_zh(zh: str) -> bool:
    """译法是否可用（非空、非占位符）。"""
    z = (zh or '').strip()
    z = z.strip('（）()[]【】「」')
    return z not in _PLACEHOLDER_ZH and not z.startswith('待')


def load_terminology(path: str) -> dict:
    """
    加载内部术语表。
    返回 {日文: [中文变体列表]}
    中文变体由 | ／ / 分隔，拆分后去空白。
    """
    terms = {}
    if not path:
        return terms
    p = Path(path)
    if not p.exists():
        print(f'警告：术语表文件不存在: {path}', file=sys.stderr)
        return terms

    text = p.read_text(encoding='utf-8-sig')
    in_table = False
    _dropped: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith('|'):
            continue
        if '原文' in stripped or '日文' in stripped:
            in_table = True
            continue
        if not in_table:
            continue
        cells = [c.strip() for c in stripped.split('|')]
        cells = [c for c in cells if c]
        if not cells or all(set(c) <= set('-: ') for c in cells):
            continue
        if len(cells) >= 2:
            ja = cells[0]
            zh_raw = cells[1]
            if ja and ja not in ('原文', '日文'):
                zh_variants = [z.strip() for z in re.split(r'[\|｜/／]', zh_raw)
                               if z.strip() and usable_zh(z)]
                if not zh_variants:
                    _dropped.append(ja)   # 无可用译法 → 频次比对无意义，整条跳过
                    continue
                terms[ja] = zh_variants
    if _dropped:
        print(f'[INFO] 术语表 {len(_dropped)} 条无译法（—/待补充），已排除出频次比对：'
              f'{_dropped[:3]}…', file=sys.stderr)
    return terms


def split_paragraphs(text: str) -> list[tuple[int, str]]:
    """按段号切段，返回 [(段号, 含段号的段全文)]。统一走 scripts/para_mark.py。

    原先本文件自带一份**无回退**实现：输入不带【NNNN】段号时静默返回空，
    候选/覆盖核销因此整块消失且不报警。现统一到唯一实现（含自动补号）。
    """
    return para_mark.parse(text, autonumber=True).units



def split_spec_claims(text: str) -> tuple[str, str]:
    """按标题行分割说明书和权利要求，返回 (说明书, 权利要求书)。

    权项段截断到下一份文件标题（如「说明书」），避免把说明书正文里的编号
    列表当成权项。找不到权项标题时第二项返回 ""（调用方自行兜底）。
    """
    return claim_mark.split_spec_claims(text)


def split_claims(text: str) -> list[tuple[int, str]]:
    """按权项编号拆分，返回 [(权项号, 含编号标记的权项全文)]。

    标记识别统一走 scripts/claim_mark.py。原实现用「行首数字 + 空格/逗号/
    顿号就算权项」的松口径，会把正文里的编号列表也切进来，且不认
    [权利要求N] /（附记N）等写法。
    """
    return claim_mark.split_claims_list(text, keep_mark=True)


def split_sentences(para_text: str) -> list[str]:
    """
    按句号分割段落为句子列表。
    先去掉段落内部的换行（专利文本中换行不影响句意），再按句尾标点分割。
    过滤空串。
    """
    # 合并续行：日文专利常见一行一句，但译文可能折行
    flat = para_text.replace('\n', ' ').replace('\r', ' ')
    # 按句号/感叹号/问号分割
    raw = SENTENCE_SPLIT_RE.split(flat)
    sentences = [s.strip() for s in raw if s.strip()]
    return sentences


def build_compound_map(terminology: dict) -> dict:
    """
    构建复合词映射：{短术语: [包含它的更长术语列表]}

    复合词排除规则（同时满足以下三个条件才排除）：
      (1) 短术语是复合词的前缀（position=0）
      (2) 复合词也在术语表中（说明是两个独立术语）
      (3) 复合词的译文中不包含短术语的译文（说明语义不同）
    
    示例：
      - 上面 in 上面視: 上表面 ⊄ 俯视 → 排除 ✅
      - インサート in インサート成形: 嵌入 ⊄ 嵌件成型 → 排除 ✅
      - 中央 in 中央部: 中央 ⊂ 中央部 → 保留 ✅
      - 中央 in 中央固定接点: 不在术语表 → 保留 ✅
      - 形状 in 正方形状: pos≠0 → 保留 ✅
    """
    compound_map = defaultdict(list)
    terms = sorted(terminology.keys(), key=lambda t: -len(t))

    for short_term in terms:
        short_zh_variants = terminology[short_term]
        for longer_term in terms:
            if short_term == longer_term:
                continue
            pos = longer_term.find(short_term)
            if pos != 0:
                # 条件(1): 短术语不是复合词前缀 → 不排除
                continue
            if longer_term not in terminology:
                # 条件(2): 复合词不在术语表中 → 不排除（安全回退）
                continue
            # 条件(3): 复合词译文是否包含短术语译文
            longer_zh_variants = terminology[longer_term]
            contains_short = any(
                sz in lz
                for sz in short_zh_variants
                for lz in longer_zh_variants
            )
            if not contains_short:
                # 译文不同 → 排除短术语在复合词中的匹配
                compound_map[short_term].append(longer_term)

    return dict(compound_map)


def count_term_occurrences(
    sentences: list[str],
    target: str,
    compound_terms: list[str] | None = None,
) -> list[int]:
    """
    统计 target 在每个句子中的出现次数。
    使用逐字符扫描，处理重叠情况（如「制御」在「制御制御部」中计2次）。
    当提供 compound_terms 时，排除嵌在复合词内部的匹配（如「上面」在「上面視」中不计）。
    """
    counts = []
    for s in sentences:
        if not compound_terms:
            # 快速路径：无复合词需要排除
            cnt = 0
            pos = 0
            while True:
                pos = s.find(target, pos)
                if pos == -1:
                    break
                cnt += 1
                pos += 1
            counts.append(cnt)
        else:
            # 慢速路径：先标记复合词占用的字符位置，再计数时排除
            compound_spans: set[int] = set()
            for longer in compound_terms:
                p = 0
                while True:
                    p = s.find(longer, p)
                    if p == -1:
                        break
                    for i in range(p, p + len(longer)):
                        compound_spans.add(i)
                    p += 1

            cnt = 0
            pos = 0
            while True:
                pos = s.find(target, pos)
                if pos == -1:
                    break
                # 检查此匹配是否完全落在复合词内部
                match_positions = set(range(pos, pos + len(target)))
                if not match_positions & compound_spans:
                    cnt += 1
                pos += 1
            counts.append(cnt)
    return counts


def count_zh_variants_occurrences(sentences: list[str], zh_variants: list[str]) -> list[int]:
    """
    统计中文变体在每个句子中的总出现次数。
    任一变体匹配都计数，不同变体不重复计算同一位置。
    """
    counts = [0] * len(sentences)
    for variant in zh_variants:
        if not variant:
            continue
        for i, s in enumerate(sentences):
            pos = 0
            while True:
                pos = s.find(variant, pos)
                if pos == -1:
                    break
                counts[i] += 1
                pos += 1
    return counts


# ── 主逻辑 ──────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description='Step 1.7 术语出现频次对齐检查'
    )
    parser.add_argument('--src', required=True, help='日文原文 .txt')
    parser.add_argument('--trans', required=True, help='中文译文 .txt')
    parser.add_argument('--terminology', required=True, help='内部术语表 .md')
    parser.add_argument('--scope', default='full', choices=['spec', 'claim', 'claims', 'full'], type=lambda s: ('claims' if s == 'claim' else s))
    parser.add_argument('-o', '--output', required=True, help='输出 CSV 路径')
    args = parser.parse_args()

    src_path = Path(args.src)
    trans_path = Path(args.trans)
    if not src_path.exists() or not trans_path.exists():
        print('错误：原文或译文文件不存在', file=sys.stderr)
        sys.exit(1)

    src_text = src_path.read_text(encoding='utf-8-sig')
    trans_text = trans_path.read_text(encoding='utf-8-sig')
    terminology = load_terminology(args.terminology)
    compound_map = build_compound_map(terminology)

    if not terminology:
        print('警告：术语表为空或无法解析，无数据可检查', file=sys.stderr)

    # v2.21.0 修复：根据 scope 分别处理说明书（段落号）与权利要求（编号），
    # 修复原实现忽略 --scope 导致权利要求术语频次检查缺失的问题。
    src_spec, src_claims = split_spec_claims(src_text)
    trans_spec, trans_claims = split_spec_claims(trans_text)

    src_units = []
    trans_units = []
    if args.scope in ('spec', 'full'):
        src_units.extend(split_paragraphs(src_spec))
        trans_units.extend(split_paragraphs(trans_spec))
    if args.scope in ('claims', 'full'):
        # 权利要求编号加偏移 100000，避免与说明书段落号（1~N）冲突
        src_units.extend((no + 100000, text) for no, text in split_claims(src_claims))
        trans_units.extend((no + 100000, text) for no, text in split_claims(trans_claims))

    src_map = {no: text for no, text in src_units}
    trans_map = {no: text for no, text in trans_units}

    # ── 防静默空跑 ──
    # 2026-09-24 起 split_paragraphs 统一走 para_mark（无段号输入会自动补号），
    # 故「传不带段号的原文」这条常见原因已不再成立；本守卫退化为**最后一道**
    # 兜底，只在输入真的解析不出任何单元（空文件 / 全无正文）时才触发。
    # 原实现无任何守卫：若 --src/--trans 传入的是未加段号的原始文件（如 原文.txt），
    # split_paragraphs 返回空 → 下面按 set(src_map) & set(trans_map) 的循环一次都不进，
    # 结果写出「只有表头」的 CSV，并打印「✓ 完成 / 发现不匹配: 0 处」、退出码 0。
    # 实测 232923-SUZ：--src 原文.txt 得 0 行且无任何提示，极易被误读为「无问题」。
    if not (set(src_map) & set(trans_map)):
        print('错误：未能解析出任何可对齐的单元，本次术语频次检查实际未执行。', file=sys.stderr)
        print(f'  原文解析到 {len(src_map)} 个单元，译文解析到 {len(trans_map)} 个单元。',
              file=sys.stderr)
        print('  常见原因：--src/--trans 传入了不带段号的原始正文（如 原文.txt / 译文.txt）。',
              file=sys.stderr)
        print('  本脚本要求带标记的输入：scope=spec 需要【NNNN】段号'
              '（如 原文_spec.txt / 原文_full_numbered.txt）；'
              'scope=claim 需要【請求項N】或「N、」编号。', file=sys.stderr)
        print('  若确实想在无段号文本上检查，请先用 preprocess.py / oa_numbering.py 加段号。',
              file=sys.stderr)
        sys.exit(2)

    results = []
    stats = {
        'total_terms': len(terminology),
        'mismatches': 0,
        'terms_with_mismatches': set(),
        'sentence_aligned': 0,
        'paragraph_fallback': 0,
    }

    for ja_term, zh_variants in terminology.items():
        term_appears_in_text = any(ja_term in src_map.get(no, '') for no in src_map)
        if not term_appears_in_text:
            continue

        for para_no in sorted(set(src_map.keys()) & set(trans_map.keys())):
            src_para = src_map[para_no]
            trans_para = trans_map[para_no]

            if ja_term not in src_para:
                continue

            src_sentences = split_sentences(src_para)
            trans_sentences = split_sentences(trans_para)

            # ── 句子数匹配 → 逐句对齐 ──
            if len(src_sentences) == len(trans_sentences):
                stats['sentence_aligned'] += 1
                ja_counts = count_term_occurrences(src_sentences, ja_term, compound_map.get(ja_term))
                zh_counts = count_zh_variants_occurrences(trans_sentences, zh_variants)

                for i in range(len(src_sentences)):
                    ja_cnt = ja_counts[i]
                    zh_cnt = zh_counts[i]
                    if ja_cnt == zh_cnt:
                        continue

                    stats['mismatches'] += 1
                    stats['terms_with_mismatches'].add(ja_term)

                    if ja_cnt > zh_cnt:
                        diff_type = '原文>译文（可能漏译）'
                    else:
                        diff_type = '原文<译文（可能多译/误加）'

                    results.append({
                        'term_ja': ja_term,
                        'term_zh': ' | '.join(zh_variants),
                        'paragraph': para_no,
                        'sentence_idx': i + 1,
                        'ja_count': ja_cnt,
                        'zh_count': zh_cnt,
                        'diff_type': diff_type,
                        'src_sentence': src_sentences[i][:150],
                        'trans_sentence': trans_sentences[i][:150],
                        'status': 'risk',
                        'note': f'句内频次不一致：原文 {ja_cnt} 次 / 译文 {zh_cnt} 次',
                    })

            # ── 句子数不匹配 → 回退到段落级 ──
            else:
                stats['paragraph_fallback'] += 1
                ja_total = sum(count_term_occurrences(src_sentences, ja_term, compound_map.get(ja_term)))
                zh_total = sum(count_zh_variants_occurrences(trans_sentences, zh_variants))

                if ja_total == zh_total:
                    continue

                stats['mismatches'] += 1
                stats['terms_with_mismatches'].add(ja_term)

                if ja_total > zh_total:
                    diff_type = '原文>译文（可能漏译）'
                else:
                    diff_type = '原文<译文（可能多译/误加）'

                results.append({
                    'term_ja': ja_term,
                    'term_zh': ' | '.join(zh_variants),
                    'paragraph': para_no,
                    'sentence_idx': 0,  # 0 表示段落级（句子数不匹配）
                    'ja_count': ja_total,
                    'zh_count': zh_total,
                    'diff_type': diff_type,
                    'src_sentence': f'[段落级] 句子数不匹配(原文{len(src_sentences)}句/译文{len(trans_sentences)}句)',
                    'trans_sentence': f'[段落级] 原文共 {ja_total} 次 / 译文共 {zh_total} 次',
                    'status': 'risk',
                    'note': f'段落级频次不一致（句子数不匹配：原文{len(src_sentences)}句 vs 译文{len(trans_sentences)}句）',
                })

    # ── 写出 CSV ──
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    fieldnames = [
        'term_ja', 'term_zh', 'paragraph', 'sentence_idx',
        'ja_count', 'zh_count', 'diff_type',
        'src_sentence', 'trans_sentence', 'status', 'note'
    ]

    with open(out_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)

    # ── 统计摘要 ──
    checked_units = len(set(src_map) & set(trans_map))
    print(f'✓ 术语频次对齐检查完成: {args.output}')
    print(f'  术语表术语数: {stats["total_terms"]}')
    print(f'  实际检查单元数: {checked_units}（原文 {len(src_map)}／译文 {len(trans_map)}）')
    print(f'  逐句对齐段落: {stats["sentence_aligned"]}')
    if stats['paragraph_fallback'] > 0:
        print(f'  回退段落级: {stats["paragraph_fallback"]}（句子数不匹配）')
    print(f'  发现不匹配: {stats["mismatches"]} 处')
    print(f'  涉及术语: {len(stats["terms_with_mismatches"])} 个')

    if stats['terms_with_mismatches']:
        mismatch_terms = sorted(stats['terms_with_mismatches'])[:20]
        print(f'  不匹配术语: {", ".join(mismatch_terms)}')
        if len(stats['terms_with_mismatches']) > 20:
            print(f'  ... 等共 {len(stats["terms_with_mismatches"])} 个术语')


if __name__ == '__main__':
    main()
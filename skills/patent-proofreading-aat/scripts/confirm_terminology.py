#!/usr/bin/env python3
"""
术语候选AI语义确认工具
对 extract_candidates_ja.py 输出的候选列表进行：
1. 参考术语库.csv 补充标准译文
2. 过滤假阳性（LOW置信度汉字词、非技术术语）
3. 识别术语冲突（同原文多译法）
4. 标注需要人工确认的条目
输出 confirmed_terminology.csv，供合并到术语表
"""

import argparse
import csv
import re
import sys
from pathlib import Path
from typing import Optional

# ── 参考数据加载 ────────────────────────────────────────────────

def load_termbase(csv_path: str) -> dict:
    """加载 术语库.csv，key=日文原文，value=标准中文"""
    termbase = {}
    path = Path(csv_path)
    if not path.exists():
        return termbase
    with open(path, encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            ja = row.get('原文', '').strip()
            zh = row.get('译文', '').strip()
            if ja and zh:
                termbase[ja] = zh
    return termbase


def load_conflict_table(csv_path: str) -> dict:
    """加载 多译文对照.csv（6列概念导向），key=日文原文，
    value={'variants': [候选译文列表], 'preferred': 首选译法}"""
    conflict = {}
    path = Path(csv_path)
    if not path.exists():
        return conflict
    with open(path, encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            ja = row.get('原文(日语)', '').strip()
            translations = row.get('译文(用|分隔)', '').strip()
            preferred = row.get('首选', '').strip()
            if ja and translations:
                variants = [t.strip() for t in translations.split('|') if t.strip()]
                conflict[ja] = {'variants': variants, 'preferred': preferred}
    return conflict


# ── 过滤规则 ─────────────────────────────────────────────────────

# 片假名词：常见非技术词（外来语日常词）
EXCLUDE_KATAKANA = {
    'カラー', 'ホワイト', 'ブラック', 'ブルー', 'グリーン',
    'レッド', 'グレー', 'ピンク', 'オレンジ', 'イエロー',
    'タイプ', 'スタイル', 'モード', 'クラス', 'グループ',
    'プラス', 'マイナス', 'ゼロ', 'ワン', 'ツー', 'スリー',
    'エラー', 'スタート', 'ストップ', 'クリア', 'リセット',
    'コピー', 'ページ', 'カウント', 'タイム', 'コスト',
    'デザイン', 'カバー', 'ユーザー', 'システム', 'パーセント',
    'メートル', 'グラム', 'ミニ', 'マックス', 'スーパー',
}

# 汉字词：单字符 + 明确非技术词
EXCLUDE_KANJI_PATTERNS = [
    re.compile(r'^[一二三四五六七八九十百千万]+$'),  # 数字
    re.compile(r'^[上加下左前后左右内外中]方?$'),      # 方位（单独使用时）
    re.compile(r'^[大小高低长短远近新旧]$'),            # 属性单字
    re.compile(r'^以上$|^以下$|^以内$|^のみ$'),         # 限定词
]


def is_false_positive(candidate: dict, conflict: dict) -> Optional[str]:
    """
    判断是否为假阳性。
    v2.5.0 调整：减少过度过滤，保留更多底层词和子串术语，由 AI 在语义确认阶段做最终判断。
    返回 None = 不是假阳性，继续处理
    返回 str = 是假阳性，str 为排除原因
    """
    original = candidate.get('original', '')
    confidence = candidate.get('confidence', '')
    category = candidate.get('category', '')
    parent = candidate.get('parent', '')

    # 规则1: 法律用语类别 → 全部保留（专利必需）
    if '法律' in category:
        return None

    # 规则2: 符号说明/附图标记 → 全部保留
    if candidate.get('source', '').startswith('rule:symbol'):
        return None

    # 规则3: 有父词的子串（如「貫通」之于「貫通孔」）→ 保留，作为底层词一致性检查用
    # 用户明确：底层词也应作为术语保留
    if parent:
        return None

    # 规则4: 数值参数 + 单位组合（如 1×10¹⁷ cm⁻³）→ 标注但不排除
    if re.search(r'[\d×·]\s*[cmμnano]\s*[⁻⁰¹²³⁴⁵⁶⁷⁸⁹]', original):
        return None

    # 规则5: 明确排除词（纯数字、方位单字、属性单字、限定词）
    for p in EXCLUDE_KANJI_PATTERNS:
        if p.match(original):
            return '属于常见通用词，不作为技术术语收录'

    # 规则6: 片假名单词（< 3字）且为日常词 → 排除
    if len(original) < 3 and original in EXCLUDE_KATAKANA:
        return '片假名单词日常词，非技术术语'

    # 规则7: LOW 置信度汉字词 → v2.5.0 不再直接排除，保留供 AI 判断
    # 仅当不在任何技术上下文中时才排除，例如纯数字或限定词已在规则5处理
    return None


def infer_translation(original: str, termbase: dict) -> str:
    """从术语库查找标准译文"""
    if original in termbase:
        return termbase[original]
    return ''


# ── 主流程 ────────────────────────────────────────────────────────

def process_candidates(input_path: str, output_path: str,
                      ref_dir: str):
    """处理候选列表，输出确认后术语"""
    # 加载参考数据
    ref_path = Path(ref_dir)
    termbase = load_termbase(str(ref_path / '术语库.csv'))
    conflict_table = load_conflict_table(str(ref_path / '多译文对照.csv'))

    # 读取候选
    input_file = Path(input_path)
    if not input_file.exists():
        print(f'错误：找不到文件 {input_path}', file=sys.stderr)
        sys.exit(1)

    with open(input_file, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        candidates = list(reader)

    results = []
    skipped = []
    conflict_records = []

    for c in candidates:
        original = c.get('original', '').strip()
        confidence = c.get('confidence', '').strip()
        category = c.get('category', '').strip()
        zh_hint = c.get('zh_hint', '').strip()

        # Step 1: 过滤假阳性
        reason = is_false_positive(c, conflict_table)
        if reason:
            skipped.append({**c, 'skip_reason': reason, 'final_status': '排除'})
            continue

        # v3.2.20: 「[译文线索]…」是提取失败时的定位线索（非标准译法，多为不连续字符串），
        # 不当作「译文」写进译文列（否则污染预扫描，v3.2.15 建表纪律的根源之一），
        # 转存到 zh_clue 供「待补充」条目后续参考；译文列回退术语库查表。
        zh_clue = ""
        if zh_hint.startswith("[译文线索]"):
            zh_clue = zh_hint
            zh_hint = ""

        # Step 2: 补充/推断译文
        if zh_hint:
            final_zh = zh_hint
        else:
            final_zh = infer_translation(original, termbase)

        # Step 3: 识别冲突
        has_conflict = False
        conflict_note = ''
        if original in conflict_table:
            info = conflict_table[original]
            all_translations = info['variants']
            preferred = info.get('preferred', '')
            if zh_hint and zh_hint not in all_translations:
                has_conflict = True
                conflict_note = f'术语表有多个译法：{"|".join(all_translations)}'
            elif not zh_hint and len(all_translations) > 1:
                has_conflict = True
                conflict_note = f'建议从以下选择：{"|".join(all_translations)}'
                final_zh = preferred or all_translations[0]  # 首选优先，回退列表第一个

        # Step 4: 判定最终状态
        if has_conflict:
            final_status = '待确认'
        elif not final_zh:
            final_status = '待补充'
        else:
            final_status = '确定'

        record = {
            'original': original,
            'zh_translation': final_zh,
            'category': category,
            'confidence': confidence,
            'source': c.get('source', ''),
            'parent': c.get('parent', ''),
            'is_new': c.get('is_new', 'YES'),
            'final_status': final_status,
            'conflict_note': conflict_note,
            'zh_clue': zh_clue,
        }
        results.append(record)

        if has_conflict:
            conflict_records.append(record)

    # 输出确认后文件（CSV 或 Markdown 表格）
    out_path = Path(output_path)
    fmt = out_path.suffix.lower()
    if fmt == '.md':
        # Markdown 表格格式（供 pre_scan.py / count_term_occurrence.py / risk_segment_selector.py 使用）
        # 字段：原文 | 译文 | 状态 | 备注
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write('| 原文 | 译文 | 状态 | 备注 |\n')
            f.write('|------|------|------|------|\n')
            for r in results:
                note = r.get('conflict_note', '') or r.get('zh_clue', '') or r.get('category', '')
                zh = r['zh_translation'] if r['zh_translation'] else '—'
                f.write(f"| {r['original']} | {zh} | {r['final_status']} | {note} |\n")
    else:
        # 默认 CSV 格式
        with open(out_path, 'w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=[
                'original', 'zh_translation', 'category', 'confidence',
                'source', 'parent', 'is_new', 'final_status', 'conflict_note', 'zh_clue'
            ])
            writer.writeheader()
            writer.writerows(results)

    # 打印摘要
    total = len(candidates)
    passed = len(results)
    excluded = len(skipped)
    determined = sum(1 for r in results if r['final_status'] == '确定')
    pending = sum(1 for r in results if r['final_status'] in ('待确认', '待补充'))

    print(f'\n── 语义确认完成 ──')
    print(f'候选总数：{total}')
    print(f'  ✓ 保留（待合并）：{passed} 条')
    print(f'    其中 确定：{determined} | 待确认/待补充：{pending}')
    print(f'  ✗ 排除（假阳性）：{excluded} 条')
    if skipped:
        for s in skipped[:5]:
            print(f'    - {s["original"]} → {s["skip_reason"]}')
        if len(skipped) > 5:
            print(f'    ... 还有 {len(skipped) - 5} 条')
    if conflict_records:
        print(f'\n⚠️  术语冲突（{len(conflict_records)} 条），请人工确认：')
        for r in conflict_records[:5]:
            print(f'  {r["original"]} → {r["zh_translation"]}  [{r["conflict_note"]}]')
    # v4.2.0：无译法条目必须显式报警 —— 它们会污染下游三处（都是实测过的）：
    #   · risk_segment_selector 曾把它们当「标准译法」，170 段判出 165 段风险（v4.1.1 已加守卫）
    #   · count_term_occurrence 会对「—」做频次比对，3885 行候选里大半是这类噪声
    #   · 术语偏离检查对它们完全无意义（既无基准也无判定）
    # 脚本层已能跳过，所以这里不是阻断，而是让建表的人知道「你的表有多少条其实没有译法」。
    if pending:
        print(f'\n⚠️  {pending} / {passed} 条（{pending / max(passed, 1):.0%}）没有可用译法'
              f'（状态为「待确认/待补充」）')
        print('   这些条目会被下游预扫描跳过（不参与风险判定与频次比对），')
        print('   但在你补齐之前，术语一致性检查对它们是**空转**的。')
        print('   建议：① 用既有中文文本/术语库补齐；② 确认无用的直接删行，别留在表里。')
        if pending / max(passed, 1) >= 0.3:
            print('   🔴 无译法比例 ≥30%：此时「术语一致性」这一维度基本没被检查，'
                  '报告里应据实声明（不得写成「术语已核对」）。')

    print(f'\n✓ 已输出: {output_path}')


def main():
    parser = argparse.ArgumentParser(
        description='术语候选AI语义确认工具'
    )
    parser.add_argument('input', help='extract_candidates_ja.py 输出的候选 CSV')
    parser.add_argument('-o', '--output', default=None,
                        help='确认后输出路径（默认：{input stem}-confirmed.csv）')
    parser.add_argument('-r', '--ref-dir', default=None,
                        help='references/ 目录路径（默认：脚本所在目录的 ../references）')
    args = parser.parse_args()

    if args.ref_dir:
        ref_dir = args.ref_dir
    else:
        # 默认：脚本所在目录的 ../references
        ref_dir = str(Path(__file__).parent.parent / 'references')

    output_path = args.output
    if not output_path:
        input_path = Path(args.input)
        output_path = str(input_path.parent / f'{input_path.stem}-confirmed.csv')

    process_candidates(args.input, output_path, ref_dir)


if __name__ == '__main__':
    main()

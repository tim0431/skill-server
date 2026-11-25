#!/usr/bin/env python3
"""
专利术语一致性检查工具
对译文的术语一致性进行双向检查：
- 正向：术语表 → 译文，检查标准译法是否被正确使用
- 逆向：译文 → 术语表，检查是否有漏收的技术术语
"""

import argparse
import csv
import re
import sys
from pathlib import Path
from typing import Optional


def load_terminology_table(md_path: str) -> list[dict]:
    """加载 Markdown 术语表，返回术语记录列表"""
    path = Path(md_path)
    if not path.exists():
        print(f'错误：找不到文件 {md_path}', file=sys.stderr)
        sys.exit(1)

    text = path.read_text(encoding='utf-8')
    lines = text.splitlines()

    records = []
    header = None

    for line in lines:
        cells = _parse_table_row(line)
        if cells is None:
            continue

        if header is None:
            if '原文' in cells:
                header = cells
            continue

        def get(col_names):
            for name in col_names:
                for i, h in enumerate(header):
                    if name in h and i < len(cells):
                        return cells[i].strip()
            return ''

        original = get(['原文'])
        translation = get(['译文'])
        category = get(['类别'])
        note = get(['备注', '备注/状态'])

        if not original or original == '原文':
            continue

        # 解析状态
        status = '确定'
        if any(m in (note or '') for m in ['待确认', '⚠️', '?']):
            status = '待确认'
        elif '冲突' in (note or ''):
            status = '冲突'

        records.append({
            'original': original,
            'translation': translation,
            'category': category,
            'status': status,
            'note': note,
        })

    return records


def _parse_table_row(line: str) -> Optional[list]:
    line = line.strip()
    if not line.startswith('|'):
        return None
    cells = [c.strip() for c in line.split('|')]
    cells = [c for c in cells if c != '']
    if not cells:
        return None
    if all(re.match(r'^-+$', c) for c in cells):
        return None
    return cells


def load_translation(text_path: str) -> str:
    """加载译文文件"""
    path = Path(text_path)
    if not path.exists():
        print(f'错误：找不到文件 {text_path}', file=sys.stderr)
        sys.exit(1)
    return path.read_text(encoding='utf-8')


def check_forward(records: list[dict], translation_text: str,
                  case_no: str) -> list[dict]:
    """
    正向检查：术语表 → 译文
    对每个术语，检查标准译文是否在译文中被使用
    """
    issues = []
    for r in records:
        if r['status'] == '冲突':
            continue  # 待确认的跳过
        std_zh = r['translation']
        ja_term = r['original']

        if not std_zh:
            continue

        # 检查：标准译法是否出现
        if std_zh in translation_text:
            status = 'OK'
            actual_found = std_zh
        else:
            status = 'MISSING'
            actual_found = ''

        # 检查：是否有误用（出现其他译法）
        wrong_usage = []
        # 简单检测：如果有同义词误用倾向
        if '电平移位器' in std_zh:
            if '电平转换器' in translation_text and ja_term in translation_text:
                wrong_usage.append('电平转换器')

        # 找出现位置（上下文）
        positions = _find_context_positions(
            translation_text, [std_zh] + wrong_usage, max_positions=3
        )

        issues.append({
            'check_type': '正向',
            'term': ja_term,
            'standard': std_zh,
            'actual': actual_found,
            'status': status,
            'wrong_usage': ' | '.join(wrong_usage) if wrong_usage else '',
            'positions': positions,
        })

    return issues


def check_reverse(records: list[dict], translation_text: str,
                  case_no: str) -> list[dict]:
    """
    逆向检查：译文 → 术语表
    对译文中的技术词，检查是否已收录
    """
    # 构建已收录集合
    existing_ja = {r['original'] for r in records if r['original']}
    existing_zh = {r['translation'] for r in records if r['translation']}

    # 提取译文中的汉字技术词候选
    kanji_terms = set(re.findall(r'[\u4e00-\u9fff]{3,10}', translation_text))

    # 过滤通用词
    common_words = {
        '本发明', '本实用新型', '实施方式', '具体实施方式', '说明书',
        '权利要求', '权利要求书', '技术领域', '背景技术', '发明内容',
        '附图说明', '具体实施方式', '技术方案', '优选实施方式',
    }

    missed = []
    for term in kanji_terms:
        if term in common_words:
            continue
        if term in existing_ja or term in existing_zh:
            continue
        if len(term) < 3:
            continue
        # 检查上下文（是否是技术描述）
        context = _get_context_snippet(translation_text, term, window=20)
        missed.append({
            'term': term,
            'context': context,
            'suggested_category': _guess_category(term),
        })

    return missed


def _find_context_positions(text: str, terms: list[str], max_positions=3) -> str:
    """找到术语在文本中的位置（周围15字上下文）"""
    positions = []
    for term in terms:
        for m in re.finditer(re.escape(term), text):
            start = max(0, m.start() - 15)
            end = min(len(text), m.end() + 15)
            snippet = text[start:end].replace('\n', ' ').strip()
            positions.append(f'...{snippet}...')
            if len(positions) >= max_positions:
                break
    return '\n'.join(positions[:max_positions])


def _get_context_snippet(text: str, term: str, window=20) -> str:
    m = re.search(re.escape(term), text)
    if not m:
        return ''
    start = max(0, m.start() - window)
    end = min(len(text), m.end() + window)
    return text[start:end].replace('\n', ' ').strip()


def _guess_category(term: str) -> str:
    """根据词根猜测类别"""
    suffixes = {
        '技术主体': ['装置', '回路', '素子', 'システム', '部'],
        '部件结构': ['端子', '电极', '电阻', '容量', '开关'],
        '动作操作': ['控制', '检测', '驱动', '连接', '切换'],
        '参数属性': ['电压', '电流', '频率', '阻抗', '电阻值'],
    }
    for cat, roots in suffixes.items():
        for root in roots:
            if root in term:
                return cat
    return '部件结构'


def generate_report(forward_issues: list[dict], reverse_missed: list[dict],
                    case_no: str, terminology_path: str) -> str:
    """生成一致性检查报告"""
    lines = [
        f'# 术语一致性检查报告',
        f'',
        f'案号：{case_no}',
        f'术语表：{terminology_path}',
        f'',
    ]

    # 正向检查结果
    lines.append('## 正向检查：术语表 → 译文')
    lines.append('')
    total = len(forward_issues)
    ok = sum(1 for i in forward_issues if i['status'] == 'OK')
    missing = [i for i in forward_issues if i['status'] == 'MISSING']
    wrong = [i for i in forward_issues if i['wrong_usage']]

    lines.append(f'总计 {total} 条，其中正确使用 {ok} 条')
    lines.append('')

    if missing:
        lines.append(f'### ⚠️ 未找到标准译法（{len(missing)} 条）')
        lines.append('')
        lines.append('| 术语 | 标准译法 | 备注 |')
        lines.append('|------|---------|------|')
        for i in missing:
            lines.append(f'| {i["term"]} | {i["standard"]} | 未在译文中出现 |')
        lines.append('')

    if wrong:
        lines.append(f'### ⚠️ 疑似误用译法（{len(wrong)} 条）')
        lines.append('')
        lines.append('| 术语 | 标准译法 | 误用译法 |')
        lines.append('|------|---------|---------|')
        for i in wrong:
            lines.append(f'| {i["term"]} | {i["standard"]} | {i["wrong_usage"]} |')
        lines.append('')

    if not missing and not wrong:
        lines.append('✅ 所有术语译法使用正确')
        lines.append('')

    # 逆向检查结果
    lines.append('## 逆向检查：译文 → 术语表')
    lines.append('')
    if reverse_missed:
        lines.append(f'### 📝 建议补充术语（{len(reverse_missed)} 条）')
        lines.append('')
        lines.append('| 术语 | 建议类别 | 上下文示例 |')
        lines.append('|------|---------|---------|')
        for m in reverse_missed[:20]:
            context = m['context'][:50] + '...' if len(m['context']) > 50 else m['context']
            lines.append(f'| {m["term"]} | {m["suggested_category"]} | {context} |')
        lines.append('')
    else:
        lines.append('✅ 未发现漏收术语')
        lines.append('')

    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description='专利术语一致性检查工具')
    parser.add_argument('translation', help='译文文件路径（.txt 或 .docx提取文本）')
    parser.add_argument('-t', '--terminology', required=True,
                        help='术语表 Markdown 文件路径')
    parser.add_argument('-o', '--output', default=None,
                        help='输出报告路径（默认：{translation stem}-consistency-report.md）')
    parser.add_argument('-c', '--case-no', default='',
                        help='案号（用于报告标题）')
    args = parser.parse_args()

    # 加载数据
    records = load_terminology_table(args.terminology)
    translation_text = load_translation(args.translation)

    case_no = args.case_no or Path(args.terminology).stem.replace('-terminology', '')

    # 执行检查
    forward_issues = check_forward(records, translation_text, case_no)
    reverse_missed = check_reverse(records, translation_text, case_no)

    # 生成报告
    report = generate_report(forward_issues, reverse_missed, case_no, args.terminology)

    output_path = args.output
    if not output_path:
        output_path = str(Path(args.translation).parent / f'{case_no}-consistency-report.md')

    Path(output_path).write_text(report, encoding='utf-8')
    print(f'✓ 一致性检查报告已生成: {output_path}')
    print(f'\n摘要：')
    print(f'  正向检查：{len(forward_issues)} 条术语，'
          f'正确 {sum(1 for i in forward_issues if i["status"]=="OK")} 条，'
          f'问题 {sum(1 for i in forward_issues if i["status"]=="MISSING" or i["wrong_usage"])} 条')
    print(f'  逆向检查：建议补充 {len(reverse_missed)} 条')


if __name__ == '__main__':
    main()

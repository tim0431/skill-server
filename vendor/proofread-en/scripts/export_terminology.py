#!/usr/bin/env python3
"""
术语表导出工具
将 Markdown 格式的术语表导出为干净的 CSV（去除占位行、示例行、待确认标记）
支持按类别筛选、按案号过滤
"""

import argparse
import csv
import re
import sys
from pathlib import Path
from typing import Optional, List


# 需要跳过的行特征
SKIP_PATTERNS = [
    r'示例行',
    r'请删除',
    r'\[.*?\]',       # [占位符]
    r'^-+$',          # 分隔线
    r'^\s*$',         # 空行
]

SKIP_RE = re.compile('|'.join(SKIP_PATTERNS))

# 状态标记识别
STATUS_MAP = {
    '✓': '确定',
    '⚠️': '待确认',
    '❌': '冲突',
    '?': '待确认',
}


def parse_table_row(line: str) -> Optional[List[str]]:
    """解析 Markdown 表格行，返回单元格列表；非表格行返回 None"""
    line = line.strip()
    if not line.startswith('|'):
        return None
    cells = [c.strip() for c in line.split('|')]
    # 去掉首尾空字符串
    cells = [c for c in cells if c != '']
    if not cells:
        return None
    # 跳过分隔行（---|---）
    if all(re.match(r'^-+$', c) for c in cells):
        return None
    return cells


def parse_terminology_md(filepath: str) -> list[dict]:
    """解析术语表 Markdown，返回术语记录列表"""
    path = Path(filepath)
    if not path.exists():
        print(f'错误：找不到文件 {filepath}', file=sys.stderr)
        sys.exit(1)

    text = path.read_text(encoding='utf-8')
    lines = text.splitlines()

    records = []
    current_section = ''
    header = None

    for line in lines:
        # 记录当前章节（用于推断类别）
        h_match = re.match(r'^#{1,3}\s+(.+)', line)
        if h_match:
            current_section = h_match.group(1).strip()
            header = None
            continue

        cells = parse_table_row(line)
        if cells is None:
            continue

        # 表头行
        if '原文' in cells:
            header = cells
            continue

        if header is None:
            continue

        # 跳过占位/示例行
        row_text = '|'.join(cells)
        if SKIP_RE.search(row_text):
            continue

        # 构建记录
        def get(col_names):
            for name in col_names:
                for i, h in enumerate(header):
                    if name in h and i < len(cells):
                        return cells[i]
            return ''

        original = get(['原文'])
        translation = get(['译文'])
        category = get(['类别']) or _infer_category(current_section)
        first_occurrence = get(['首次出现', '首次'])
        note = get(['备注', '问题说明', '备注/状态'])
        status = get(['状态'])

        if not original or original == '原文':
            continue

        # 解析状态标记
        display_status = '确定'
        for mark, label in STATUS_MAP.items():
            if mark in (status + note):
                display_status = label
                break

        records.append({
            'original': original,
            'translation': translation,
            'category': category,
            'first_occurrence': first_occurrence,
            'status': display_status,
            'note': note,
            'section': current_section,
        })

    return records


def _infer_category(section: str) -> str:
    """从章节名推断类别"""
    mapping = {
        '技术主体': '技术主体',
        '部件结构': '部件结构',
        '动作操作': '动作操作',
        '参数属性': '参数属性',
        '法律用语': '法律用语',
        '待确认': '待确认',
    }
    for key, val in mapping.items():
        if key in section:
            return val
    return ''


def write_csv(records: list, output_path: str,
              category_filter: Optional[str], status_filter: Optional[str]):
    """写出 CSV"""
    filtered = records
    if category_filter:
        filtered = [r for r in filtered if category_filter in r['category']]
    if status_filter:
        filtered = [r for r in filtered if r['status'] == status_filter]

    with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=[
            'original', 'translation', 'category',
            'first_occurrence', 'status', 'note'
        ])
        writer.writeheader()
        for r in filtered:
            writer.writerow({k: r[k] for k in writer.fieldnames})

    print(f'✓ 已导出: {output_path}（共 {len(filtered)} 条）')
    if category_filter:
        print(f'  筛选类别: {category_filter}')
    if status_filter:
        print(f'  筛选状态: {status_filter}')


def print_summary(records: list[dict]):
    """打印统计摘要"""
    from collections import Counter
    cat_count = Counter(r['category'] for r in records)
    status_count = Counter(r['status'] for r in records)
    print(f'\n── 术语表摘要 ──')
    print(f'总计：{len(records)} 条')
    print('按类别：')
    for cat, n in sorted(cat_count.items()):
        print(f'  {cat}: {n}')
    print('按状态：')
    for st, n in sorted(status_count.items()):
        print(f'  {st}: {n}')
    pending = [r for r in records if r['status'] == '待确认']
    if pending:
        print(f'\n⚠️  待确认术语（{len(pending)} 条）：')
        for r in pending:
            print(f'  {r["original"]} → {r["translation"] or "（无译文）"}  {r["note"]}')


def main():
    parser = argparse.ArgumentParser(description='术语表导出工具')
    parser.add_argument('input', help='术语表 Markdown 文件路径')
    parser.add_argument('-o', '--output', default=None,
                        help='输出 CSV 路径（默认：{input stem}-export.csv）')
    parser.add_argument('-c', '--category', default=None,
                        help='按类别筛选（技术主体/部件结构/动作操作/参数属性/法律用语）')
    parser.add_argument('-s', '--status', default=None,
                        help='按状态筛选（确定/待确认/冲突）')
    parser.add_argument('--summary', action='store_true',
                        help='打印统计摘要')
    args = parser.parse_args()

    records = parse_terminology_md(args.input)
    input_path = Path(args.input)
    output_path = args.output or str(input_path.parent / f'{input_path.stem}-export.csv')

    write_csv(records, output_path, args.category, args.status)

    if args.summary or not args.output:
        print_summary(records)


if __name__ == '__main__':
    main()

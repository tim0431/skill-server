#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
用户术语表合并工具（patent-proofreading 版）

根据用户提供的术语表（Excel 或 CSV），去重筛选后合并到校对 skill 的现有术语库。

输入文件格式（支持 .xlsx / .xls / .csv）：
  - 至少包含「原文」和「译文」两列
  - 可选列如「来源」等会被忽略
  - 示例：
      来源, 原文, 译文
      xxx.docx, ユニット, 单元

处理流程：
  1. 读取输入文件
  2. 按「原文」内部去重（保留第一条）
  3. 与现有术语库比对
     - 原文相同、译文相同 → 无需处理
     - 原文相同、译文不同 → 加入多译文对照
     - 原文不存在 → 追加到术语库
  4. 自动备份后写入，并输出统计报告

用法：
  python3 update_terminology.py /path/to/new_terms.xlsx
  python3 update_terminology.py /path/to/new_terms.csv --dry-run
  python3 update_terminology.py /path/to/new_terms.xlsx --confirm
"""

import argparse
import os
import shutil
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Set, Tuple

try:
    import pandas as pd
except ModuleNotFoundError:
    # v4.1.0：默认解释器（WorkBuddy 自带 python3.13）没有 pandas，裸 traceback 会让人以为脚本坏了。
    # 实测机器上 /usr/bin/python3（3.9.6）带 pandas 2.3.3，故直接给可执行的替代命令。
    print("错误：缺少 pandas（本脚本用 pandas 读 xlsx）", file=sys.stderr)
    print("  方案①：用系统 Python 跑（实测带 pandas 2.3.3）", file=sys.stderr)
    print("    /usr/bin/python3 scripts/update_terminology.py <术语表.xlsx|.csv> --dry-run", file=sys.stderr)
    print("  方案②：pip install pandas 后重跑", file=sys.stderr)
    sys.exit(3)


# v4.2.1：默认路径优先取「脚本所在 skill 的 references/」，而不是写死用户目录。
# 写死时若 skill 装在别处（项目级安装、改名），load_db 会因文件不存在返回空表 →
# 全部输入被当成「全新术语」→ 再把结果写到 ~/.workbuddy 那个路径，与真正的术语库分家。
_SKILL_REF = Path(__file__).resolve().parent.parent / "references"
_USER_REF = Path(os.path.expanduser("~/.workbuddy/skills/patent-proofreading/references"))
_REF = _SKILL_REF if _SKILL_REF.is_dir() else _USER_REF
DEFAULT_DB = str(_REF / "术语库.csv")
DEFAULT_MULTI = str(_REF / "多译文对照.csv")
BACKUP_DIR = str(_REF / "backups")


def load_db(path: str) -> pd.DataFrame:
    """加载术语库 CSV"""
    if not Path(path).exists():
        return pd.DataFrame(columns=['原文', '译文'])
    df = pd.read_csv(path, dtype=str).fillna('')
    return df


def load_multi_db(path: str) -> pd.DataFrame:
    """加载多译文对照 CSV（6列概念导向），自动补全缺失列"""
    cols = ['原文(日语)', '译文(用|分隔)', '首选', '领域', '禁用/慎用', '备注']
    if not Path(path).exists():
        return pd.DataFrame(columns=cols)
    df = pd.read_csv(path, dtype=str).fillna('')
    for c in cols:
        if c not in df.columns:
            df[c] = ''
    return df


def read_input(path: str) -> pd.DataFrame:
    """读取输入文件，返回标准格式 DataFrame（原文、译文）"""
    ext = Path(path).suffix.lower()
    if ext in ('.xlsx', '.xls'):
        df = pd.read_excel(path, dtype=str)
    elif ext == '.csv':
        df = pd.read_csv(path, dtype=str)
    else:
        raise ValueError(f'不支持的文件格式: {ext}（仅支持 .xlsx/.xls/.csv）')

    df = df.fillna('')

    # 列名标准化：允许 original/translation 或 原文/译文
    column_map = {
        'original': '原文',
        'translation': '译文',
        'zh': '译文',
        'zh_hint': '译文',
    }
    for old, new in column_map.items():
        if old in df.columns and new not in df.columns:
            df = df.rename(columns={old: new})

    if '原文' not in df.columns or '译文' not in df.columns:
        raise ValueError(
            '输入文件必须包含「原文」和「译文」列（或 original/translation）'
        )

    return df[['原文', '译文']].copy()


def deduplicate_input(df: pd.DataFrame) -> pd.DataFrame:
    """按原文去重，保留第一条，并清理空白"""
    df = df.copy()
    df['原文'] = df['原文'].astype(str).str.strip()
    df['译文'] = df['译文'].astype(str).str.strip()
    df = df[df['原文'] != '']
    df = df[df['译文'] != '']
    return df.drop_duplicates(subset=['原文'], keep='first').reset_index(drop=True)


def analyze_conflicts(
    new_df: pd.DataFrame, db: pd.DataFrame
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, List[Dict[str, str]]]:
    """
    返回：
      - truly_new: 全新术语
      - exact_match: 原文译文均一致
      - conflicts: 原文一致但译文不同
      - conflict_details: 冲突明细（含现有译文和上传译文）
    """
    merged = new_df.merge(db, on='原文', suffixes=('_新', '_现'), how='left', indicator=True)

    exact_match = merged[(merged['_merge'] == 'both') & (merged['译文_新'] == merged['译文_现'])].copy()
    conflicts = merged[(merged['_merge'] == 'both') & (merged['译文_新'] != merged['译文_现'])].copy()
    truly_new = merged[merged['_merge'] == 'left_only'].copy()

    truly_new = truly_new[['原文', '译文_新']].rename(columns={'译文_新': '译文'})
    exact_match = exact_match[['原文', '译文_新']].rename(columns={'译文_新': '译文'})
    conflicts = conflicts[['原文', '译文_新', '译文_现']].copy()

    conflict_details = []
    for _, row in conflicts.iterrows():
        conflict_details.append({
            '原文': row['原文'],
            '现有译文': row['译文_现'],
            '上传译文': row['译文_新'],
        })

    return truly_new, exact_match, conflicts, conflict_details


def backup_file(path: str) -> str:
    """备份文件到 backups 目录，文件名附加时间戳"""
    Path(BACKUP_DIR).mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = Path(path).name
    backup_path = Path(BACKUP_DIR) / f'{filename}.{timestamp}.bak'
    shutil.copy2(path, backup_path)
    return str(backup_path)


def parse_existing_translations(existing_all: str) -> Set[str]:
    """从多译文对照表的 '译文(用|分隔)' 字段解析所有译文"""
    if pd.isna(existing_all) or not str(existing_all).strip():
        return set()
    return {z.strip() for z in str(existing_all).split('|') if z.strip()}


def update_multi_table(multi: pd.DataFrame, conflicts: pd.DataFrame) -> Tuple[pd.DataFrame, int, int]:
    """根据冲突更新多译文对照表（6列概念导向）。返回 (new_multi, 新增行数, 更新行数)

    现有条目的首选/领域/禁用/备注字段保持不变；新冲突条目的首选留空待人工判定。
    """
    if conflicts.empty:
        return multi, 0, 0

    multi = multi.copy()
    multi_records = {}
    for _, row in multi.iterrows():
        orig = str(row['原文(日语)']).strip()
        if orig:
            multi_records[orig] = {
                '译文(用|分隔)': row['译文(用|分隔)'],
                '首选': row['首选'],
                '领域': row['领域'],
                '禁用/慎用': row['禁用/慎用'],
                '备注': row['备注'],
            }

    # 按原文分组，合并所有上传译文
    conflict_groups = defaultdict(set)
    for _, row in conflicts.iterrows():
        orig = row['原文']
        new_zh = row['译文_新']
        existing_zh = row['译文_现']
        conflict_groups[orig].add(new_zh)
        conflict_groups[orig].add(existing_zh)

    added_count = 0
    updated_count = 0

    for orig, new_translations in conflict_groups.items():
        if orig in multi_records:
            existing_all = multi_records[orig]['译文(用|分隔)']
            all_set_before = parse_existing_translations(existing_all)
            all_set = all_set_before.copy()
            all_set.update(new_translations)
            if all_set != all_set_before:
                updated_count += 1
            multi_records[orig]['译文(用|分隔)'] = ' | '.join(sorted(all_set))
            # 首选/领域/禁用/备注保持不变
        else:
            all_set = new_translations
            multi_records[orig] = {
                '译文(用|分隔)': ' | '.join(sorted(all_set)),
                '首选': '',  # 新冲突条目首选留空，待人工判定
                '领域': '',
                '禁用/慎用': '',
                '备注': '',
            }
            added_count += 1

    # 转回 DataFrame
    new_multi = pd.DataFrame.from_dict(multi_records, orient='index')
    new_multi = new_multi.reset_index().rename(columns={'index': '原文(日语)'})
    new_multi = new_multi[['原文(日语)', '译文(用|分隔)', '首选', '领域', '禁用/慎用', '备注']]

    # 按原文排序
    new_multi = new_multi.sort_values(
        by='原文(日语)', key=lambda x: x.str.encode('utf-8')
    ).reset_index(drop=True)
    return new_multi, added_count, updated_count


def merge_terminology(
    input_path: str,
    db_path: str = DEFAULT_DB,
    multi_path: str = DEFAULT_MULTI,
    dry_run: bool = True,
) -> Dict:
    """
    执行合并主流程。

    返回统计字典：{
        'input_total': 输入总行数,
        'input_dedup': 去重后行数,
        'existing': 现有术语库条数,
        'existing_multi': 现有多译文对照条数,
        'exact_match': 完全匹配数,
        'conflicts': 译文冲突数,
        'added': 新增术语数,
        'multi_added': 多译文对照新增行数,
        'multi_updated': 多译文对照更新行数,
        'final_db': 最终术语库条数,
        'final_multi': 最终多译文对照条数,
        'conflict_details': 冲突明细列表,
        'backup_db': 术语库备份路径,
        'backup_multi': 多译文对照备份路径,
    }
    """
    # 读取数据
    input_df = read_input(input_path)
    input_dedup = deduplicate_input(input_df)
    db = load_db(db_path)
    multi = load_multi_db(multi_path)

    truly_new, exact_match, conflicts, conflict_details = analyze_conflicts(input_dedup, db)

    # 合并新术语到术语库
    merged_db = pd.concat([db, truly_new], ignore_index=True)
    merged_db = merged_db.drop_duplicates(subset=['原文'], keep='first')
    merged_db = merged_db.sort_values(
        by='原文', key=lambda x: x.str.encode('utf-8')
    ).reset_index(drop=True)

    # 更新多译文对照
    updated_multi, multi_added, multi_updated = update_multi_table(multi, conflicts)

    stats = {
        'input_total': len(input_df),
        'input_dedup': len(input_dedup),
        'existing': len(db),
        'existing_multi': len(multi),
        'exact_match': len(exact_match),
        'conflicts': len(conflicts),
        'added': len(truly_new),
        'multi_added': multi_added,
        'multi_updated': multi_updated,
        'final_db': len(merged_db),
        'final_multi': len(updated_multi),
        'conflict_details': conflict_details,
        'backup_db': None,
        'backup_multi': None,
    }

    if not dry_run:
        stats['backup_db'] = backup_file(db_path)
        stats['backup_multi'] = backup_file(multi_path)
        # v4.2.1：改 utf-8-sig —— 其他 CSV（候选/频次/台账）都是带 BOM 的，
        # 只有这里写纯 utf-8，Excel 直接打开中文会乱码，口径不一致。
        merged_db.to_csv(db_path, index=False, encoding='utf-8-sig')
        updated_multi.to_csv(multi_path, index=False, encoding='utf-8-sig')

    return stats


def print_report(stats: Dict, dry_run: bool = True):
    """打印统计报告"""
    mode = '【模拟运行】' if dry_run else '【已执行】'
    print(f'\n{mode} 术语库批量更新报告')
    print('=' * 50)
    print(f'输入文件总行数:      {stats["input_total"]}')
    print(f'输入去重后:          {stats["input_dedup"]} (按原文保留第一条)')
    print(f'现有术语库:          {stats["existing"]}')
    print(f'现有多译文对照:      {stats["existing_multi"]}')
    print(f'  ├─ 完全匹配:        {stats["exact_match"]} (无需处理)')
    print(f'  ├─ 译文冲突:        {stats["conflicts"]} (追加/更新多译文对照)')
    print(f'  │   ├─ 多译表新增:   {stats["multi_added"]} 条')
    print(f'  │   └─ 多译表更新:   {stats["multi_updated"]} 条')
    print(f'  └─ 全新术语:        {stats["added"]} (追加到术语库)')
    print(f'合并后术语库:        {stats["final_db"]} (+{stats["added"]})')
    print(f'合并后多译文对照:    {stats["final_multi"]} (+{stats["multi_added"]}, 更新 {stats["multi_updated"]})')
    if stats.get('backup_db'):
        print(f'术语库备份:          {stats["backup_db"]}')
    if stats.get('backup_multi'):
        print(f'多译文对照备份:      {stats["backup_multi"]}')
    print('=' * 50)

    if stats['conflict_details']:
        print('\n⚠️ 译文冲突明细（前20条，若超过20条）：')
        for i, detail in enumerate(stats['conflict_details'][:20], 1):
            print(f'  {i}. {detail["原文"]}')
            print(f'     现有: {detail["现有译文"]}')
            print(f'     上传: {detail["上传译文"]}')
        if len(stats['conflict_details']) > 20:
            print(f'  ... 共 {len(stats["conflict_details"])} 条冲突')


def main():
    parser = argparse.ArgumentParser(
        description='用户术语表合并工具：将用户提供的术语表合并到校对 skill 的术语库'
    )
    parser.add_argument('input', help='用户提供的术语表文件路径（.xlsx/.xls/.csv）')
    parser.add_argument('--db', default=DEFAULT_DB, help='术语库 CSV 路径')
    parser.add_argument('--multi', default=DEFAULT_MULTI, help='多译文对照表 CSV 路径')
    parser.add_argument('--dry-run', action='store_true', help='模拟运行，不写入文件')
    parser.add_argument('--confirm', action='store_true', help='确认后直接执行，不询问')
    args = parser.parse_args()

    if not Path(args.input).exists():
        print(f'错误：找不到文件 {args.input}', file=sys.stderr)
        sys.exit(1)

    try:
        stats = merge_terminology(args.input, args.db, args.multi, dry_run=True)
    except Exception as e:
        print(f'处理失败：{e}', file=sys.stderr)
        sys.exit(1)

    print_report(stats, dry_run=True)

    if args.dry_run:
        print('\n[模拟运行] 未实际写入文件。如需执行，请去掉 --dry-run 参数。')
        return

    if not args.confirm:
        # v4.2.1：非 TTY（被 agent/管道调用）时 input() 会直接 EOFError 崩掉，
        # 或者更糟——挂住等一个永远不来的回车。改为要求显式 --confirm。
        if not sys.stdin.isatty():
            print('[FAIL] 非交互环境：写入术语库必须加 --confirm（或先 --dry-run 看统计）',
                  file=sys.stderr)
            sys.exit(2)
        answer = input('是否继续合并并写入术语库? [y/N] ').strip().lower()
        if answer not in ('y', 'yes'):
            print('已取消。')
            return

    try:
        stats = merge_terminology(args.input, args.db, args.multi, dry_run=False)
    except Exception as e:
        print(f'写入失败：{e}', file=sys.stderr)
        sys.exit(1)

    print_report(stats, dry_run=False)
    print('\n✓ 合并完成。')


if __name__ == '__main__':
    main()

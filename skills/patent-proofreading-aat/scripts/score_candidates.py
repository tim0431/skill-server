#!/usr/bin/env python3
"""
术语候选 DC-value 评分工具

对 extract_candidates_ja.py / extract_candidates_zh.py / extract_candidates_en.py
输出的候选列表，基于 DC-value（Domain C-value）算法计算术语的"术语性"评分，
用于排序和后续过滤。

DC-value 公式：
  DC-value(t) = log₂|t| × f(t) × (1 - Σ_{t' ⊃ t} f(t') / c(t))
  
  其中：
  - log₂|t|：术语长度惩罚（短词天然更多）
  - f(t)：术语在文档中的出现频率
  - Σ f(t')/c(t)：嵌套惩罚——当 t 作为子串出现在更长术语 t' 中时，
    将 t' 的频率按比例从 t 的独立出现次数中扣除

这个算法解决了术语嵌套的经典问题：
  "通信制御部" ⊃ "制御部" → "制御部"被扣分，因为"通信制御部"才是真正独立术语

v4.0.0：新增 --lang zh。嵌套检测本身与语言无关（纯子串判断），但中文无空格，
从句残片会把术语包成子串，故中文默认改用 nesting_mode=nearest（只计最短包含词）。

使用方式：
  python3 score_candidates.py candidates.csv 原文.txt -o candidates_scored.csv
  python3 score_candidates.py 中文候选.csv 中文原文.txt --lang zh -o scored.csv
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError

import argparse
import csv
import math
import sys
from pathlib import Path
from collections import defaultdict


# ── 日文分词（简易）─────────────────────────────────────────────

# 简化分词：按字符类型边界切分
# 用于 DC-value 计算中的术语出现频率统计
def simple_tokenize(text: str) -> list[str]:
    """简易日文分词器，按字符类型边界切分"""
    tokens = []
    current = ''
    current_type = None
    
    for ch in text:
        if '\u4e00' <= ch <= '\u9fff':
            ctype = 'kanji'
        elif '\u3040' <= ch <= '\u309f':
            ctype = 'hiragana'
        elif '\u30a0' <= ch <= '\u30ff':
            ctype = 'katakana'
        elif ch.isdigit() or '\uff10' <= ch <= '\uff19':
            ctype = 'digit'
        elif ch.isalpha() and ch.isascii():
            ctype = 'alpha'
        else:
            ctype = 'other'
        
        if ctype != current_type and current:
            tokens.append(current)
            current = ''
        current_type = ctype
        current += ch
    
    if current:
        tokens.append(current)
    
    return tokens


def count_term_frequency(term: str, text: str) -> int:
    """统计术语在文本中的出现次数（**不重叠**）。

    v4.2.1 修：原实现 `pos = idx + 1` 从下一个字符继续找，与注释「不重叠」相反——
    「支持支持」里的「支持」会被数成 2 次（重叠），f(t) 虚高、DC-value 偏大。
    改为 `pos = idx + len(term)`，与 `filter_by_llr.count_term_frequency`
    （用 `str.count`，天然不重叠）口径一致。
    """
    if not term:
        return 0
    return text.count(term)


def compute_dcvalue(candidates: list[dict], text: str,
                    nesting_mode: str = 'all') -> list[dict]:
    """
    计算每个候选术语的 DC-value 评分。
    
    DC-value(t) = log₂(|t|) × f(t) × (1 - nesting_penalty)
    
    嵌套惩罚：
      对每个包含 t 的更长术语 t'（嵌套父词），
      嵌套惩罚 += f(t') / f(t)
      限制在 [0, 0.8] 避免过度惩罚

    nesting_mode：
      all     —— 计所有包含 t 的候选为父词（日文默认；日语有假名隔断，
                 长串多为真复合词，全量计入较准）
      nearest —— 只计「最短的包含词」为父词（中文推荐）。
                 中文无空格，任何从句残片都会把术语包成子串
                 （如「发射磁场」被 32 个从句片段包含），全量计入会让
                 惩罚项失真；只取最近的父词可还原 C-value 的本来语义。
    """
    # Step 1: 统计所有候选术语的频率
    freq = {}
    for c in candidates:
        term = c['original']
        if term not in freq:
            freq[term] = count_term_frequency(term, text)
    
    # Step 2: 按长度降序排列，用于嵌套检测
    sorted_terms = sorted(freq.keys(), key=lambda t: -len(t))
    
    # Step 3: 为每个术语构建嵌套父词映射
    # child -> [parent1, parent2, ...]
    raw_parents = defaultdict(list)
    for i, parent in enumerate(sorted_terms):
        for child in sorted_terms[i + 1:]:
            if child in parent and child != parent and len(parent) > len(child):
                raw_parents[child].append(parent)
    
    if nesting_mode == 'nearest':
        # 只取「最短的、且比子词至少长 2 字」的包含词。
        # 为什么要求 +2：中文候选池里必然混有「术语+后面一个字」的截断残片
        # （如 发射磁场 → 除发射磁场/正发射磁场），它们只长 1 字，不是真父词。
        # 若不排除，每个术语的父词都会是这种残片，惩罚项退化为 ≈1。
        nesting_parents = {}
        for child, ps in raw_parents.items():
            cands = [p for p in ps if len(p) >= len(child) + 2]
            if cands:
                nesting_parents[child] = [min(cands, key=len)]
    else:
        nesting_parents = raw_parents
    
    # Step 4: 计算 DC-value
    results = []
    for c in candidates:
        term = c['original']
        f_t = freq.get(term, 1)
        
        if f_t == 0:
            f_t = 1  # 至少出现1次（因为被提取了）
        
        # 术语长度评分（以字符为单位）
        length_score = max(math.log2(len(term)), 1.0)
        
        # 嵌套惩罚
        nesting_penalty = 0.0
        if term in nesting_parents:
            # 找出所有嵌套父词
            parents = nesting_parents[term]
            # 累加每个父词的频率/该术语出现次数
            total_parent_freq = sum(freq.get(p, 0) for p in parents)
            nesting_penalty = min(total_parent_freq / max(f_t * len(parents), 1), 0.8)
        
        # DC-value
        dc_value = length_score * f_t * (1.0 - nesting_penalty)
        
        # 归一化到 0-1 区间（使用对数缩放避免极端值）
        normalized_score = min(1.0 / (1.0 + math.exp(-dc_value / 10)), 1.0) if dc_value > 0 else 0.0
        
        new_record = dict(c)
        new_record['frequency'] = f_t
        new_record['dc_value'] = round(dc_value, 4)
        new_record['normalized_score'] = round(normalized_score, 4)
        new_record['nesting_parents'] = ', '.join(nesting_parents.get(term, []))
        new_record['nesting_penalty'] = round(nesting_penalty, 4)
        results.append(new_record)
    
    # 按 normalized_score 降序排列
    results.sort(key=lambda r: -r['normalized_score'])
    
    return results


def load_candidates(csv_path: str) -> list[dict]:
    """加载候选 CSV"""
    path = Path(csv_path)
    if not path.exists():
        print(f'错误：找不到文件 {csv_path}', file=sys.stderr)
        sys.exit(1)
    
    with open(path, encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def write_scored(candidates: list[dict], output_path: str):
    """写出带评分的候选 CSV"""
    # 合并原有字段和新增字段
    fieldnames = list(candidates[0].keys()) if candidates else []
    
    with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(candidates)
    
    print(f'✓ 已评分候选列表: {output_path}（共 {len(candidates)} 条）')
    
    # 统计摘要
    high_score = sum(1 for c in candidates if c.get('normalized_score', 0) >= 0.7)
    mid_score = sum(1 for c in candidates if 0.3 <= c.get('normalized_score', 0) < 0.7)
    low_score = sum(1 for c in candidates if c.get('normalized_score', 0) < 0.3)
    nesting = sum(1 for c in candidates if c.get('nesting_parents', ''))
    
    print(f'  DC-value 分布：HIGH(≥0.7)={high_score}  MID(0.3~0.7)={mid_score}  LOW(<0.3)={low_score}')
    print(f'  嵌套术语（有父词）：{nesting} 条')
    
    # 展示 Top 10
    print(f'\n  Top 10 术语：')
    for c in candidates[:10]:
        orig = c.get('original', '')
        dc_val = c.get('dc_value', 0)
        norm = c.get('normalized_score', 0)
        freq = c.get('frequency', 0)
        nesting = c.get('nesting_parents', '')
        print(f'    {orig:<20s}  DC={dc_val:>8.2f}  norm={norm:.4f}  freq={freq}  nesting=[{nesting}]')


def main():
    parser = argparse.ArgumentParser(
        description='术语候选 DC-value 评分工具',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  # 对候选列表进行 DC-value 评分
  python3 score_candidates.py candidates.csv 原文.txt -o candidates_scored.csv
  
  # 同时输出频率低的罕见术语（便于人工判读）
  python3 score_candidates.py candidates.csv 原文.txt -o candidates_scored.csv --show-low 10
"""
    )
    parser.add_argument('candidates_csv', help='extract_candidates_*.py 输出的候选 CSV')
    parser.add_argument('source_text', help='专利原文文件路径（.txt 或 .md）')
    parser.add_argument('--lang', default='ja', choices=['ja', 'zh', 'en'],
                        help='原文语种：ja 日文（默认，嵌套父词取全量）/ '
                             'zh 中文（嵌套父词只取最近一个，见 compute_dcvalue 说明）/ en 英文')
    parser.add_argument('--nesting-mode', default=None, choices=['all', 'nearest'],
                        help='覆盖 --lang 的默认嵌套口径：all=计所有包含词；'
                             'nearest=只计最短包含词（中文推荐）')
    parser.add_argument('-o', '--output', default=None,
                        help='输出 CSV 路径（默认：{candidates_csv stem}-scored.csv）')
    parser.add_argument('--show-low', type=int, default=0,
                        help='额外展示得分最低的 N 条术语')
    args = parser.parse_args()
    
    # 读取原文
    src_path = Path(args.source_text)
    if not src_path.exists():
        print(f'错误：找不到原文文件 {args.source_text}', file=sys.stderr)
        sys.exit(1)
    
    text = src_path.read_text(encoding='utf-8')
    
    # 读取候选列表
    candidates = load_candidates(args.candidates_csv)
    print(f'读取 {len(candidates)} 条候选术语')
    
    # 中文默认『最近父词』口径
    nesting_mode = args.nesting_mode or ('nearest' if args.lang == 'zh' else 'all')
    print(f'嵌套口径: nesting_mode={nesting_mode}（lang={args.lang}）')
    
    # 计算 DC-value
    scored = compute_dcvalue(candidates, text, nesting_mode)
    
    # 输出
    output_path = args.output
    if not output_path:
        input_path = Path(args.candidates_csv)
        output_path = str(input_path.parent / f'{input_path.stem}-scored.csv')
    
    write_scored(scored, output_path)
    
    # 展示低分术语
    if args.show_low > 0:
        print(f'\n  得分最低 {args.show_low} 条：')
        for c in scored[-args.show_low:]:
            print(f'    {c["original"]:<20s}  norm={c["normalized_score"]:.4f}  freq={c["frequency"]}  nesting=[{c.get("nesting_parents", "")}]')


if __name__ == '__main__':
    main()

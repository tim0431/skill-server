#!/usr/bin/env python3
"""
术语候选对数似然比（LLR）领域过滤工具

使用对数似然比（Log-Likelihood Ratio）比较候选术语在专利语料库和
通用语料库中的频率分布，自动识别并过滤通用词假阳性。

v4.0.0：新增 --lang zh（中文原文）。
日语版的内置词频表、假名计数式词数估计对中文无效（中文无假名，估计器退化成
「汉字数/1.5」仍可用，但词频表必须换成中文常用词）。中文方向下改查
BUILTIN_GENERAL_FREQ_ZH。

LLR 公式（2x2 列联表）：
  
  LLR = 2 × Σ O_ij × ln(O_ij / E_ij)
  
  其中 O_ij 是观测频率，E_ij 是在"术语是通用词"的零假设下的期望频率。

高 LLR 值 → 术语在专利文本中的出现显著多于通用文本 → 保留
低 LLR 值 → 术语在两端分布均匀 → 可能是通用词 → 标记/过滤

使用方式：
  # 仅评分
  python3 filter_by_llr.py candidates.csv 原文.txt -o filtered.csv
  
  # 自动过滤低 LLR 术语
  python3 filter_by_llr.py candidates.csv 原文.txt --auto-filter --min-llr 10.83 -o filtered.csv
  
  # 中文原文
  python3 filter_by_llr.py candidates.csv 中文原文.txt --lang zh -o filtered.csv
  
  # 使用自定义背景语料库
  python3 filter_by_llr.py candidates.csv 原文.txt --background general_ja.txt -o filtered.csv
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError

import argparse
import csv
import math
import re
import sys
from pathlib import Path


# ── 内置通用日语词频参考 ──────────────────────────────────────

# 基于日语常用词表的近似频率（每百万词）
# 用于在无外部背景语料库时进行粗粒度 LLR 计算
BUILTIN_GENERAL_FREQ = {
    # 功能词/极高频
    'する': 35000, 'いる': 28000, 'ある': 25000, 'なる': 15000,
    'いう': 12000, 'できる': 8000, 'この': 7000, 'その': 6000,
    'ため': 5000, 'より': 4500, 'また': 4000, 'これ': 3500,
    'それ': 3000, 'まで': 3000, 'でも': 2800, 'もう': 2500,
    # v4.2.6 删除重复键：'ため': 5000, 'ない': 5000, 'れる': 4500, 'られる': 3500,
    
    # 常见名词
    '場合': 2000, '方法': 1800, '部分': 1500, '状態': 1200,
    '構成': 1000, '使用': 1000, '可能': 900, '必要': 850,
    '対応': 800, '関係': 750, '情報': 700, '機能': 650,
    'データ': 600, 'システム': 550, 'ユーザー': 500,
    '処理': 500, '制御': 480, '動作': 450, '位置': 400,
    '方向': 350, '時間': 330, '温度': 300, '信号': 280,
    '電圧': 250, '電流': 220, '装置': 200, '手段': 180,
    '前記': 170, '上記': 160, '当該': 150, '所定': 140,
    '以上': 130, '以下': 120, 'それぞれ': 110,
    
    # 通用科学/工程词
    '基板': 180, 'パネル': 160, '部材': 140, 'ユニット': 130,
    'スイッチ': 120, 'センサ': 110, 'モータ': 100, '部品': 95,
    '出力': 90, '入力': 85, '接続': 80, '検出': 75,
    '表示': 70, '記憶': 68, '通信': 65, '算出': 60,
    '判定': 55, '選択': 50, '設定': 48, '取得': 45,
    '供給': 42, '駆動': 40, '変換': 38, '生成': 35,
}

# ── 内置通用中文词频参考（v4.0.0 新增）──────────────────────
# 基于中文常用词表的近似频率（每百万词）。
# 中文方向下「所述/上述/包括/进行/能够」这类法律套语出现极密，
# 若不收录会被误判为高领域特异词，故一并放入本表。
BUILTIN_GENERAL_FREQ_ZH = {
    # 功能词/极高频
    '的': 42000, '是': 12000, '在': 11000, '了': 10000, '和': 9000,
    '有': 8500, '不': 7500, '这': 7000, '个': 6500, '中': 6000,
    '为': 5200, '上': 5000, '以': 4600, '与': 4200, '对': 4000,
    '于': 3800, '可': 3600, '其': 3400, '将': 3300, '也': 3000,
    '能': 3000, '该': 2800, '就': 2800, '或': 2600, '要': 2600,
    '被': 2400, '会': 2400, '使': 2200, '由': 2100, '及': 2000,

    # 常见通用名词
    '方法': 2400, '部分': 1800, '其中': 1600, '情况': 1600, '方式': 1500,
    '可以': 1500, '以上': 1400, '使用': 1300, '以下': 1300, '状态': 1200,
    '进行': 1200, '例如': 1200, '所述': 1100, '以及': 1100, '因此': 1100,
    '结构': 1100, '包括': 1000, '可能': 1000, '需要': 950, '上述': 900,
    '数据': 900, '作为': 900, '系统': 850, '对应': 850, '处理': 800,
    '关系': 800, '能够': 800, '从而': 800, '对于': 800, '信息': 750,
    '功能': 700, '包含': 700, '分别': 700, '位置': 640, '控制': 620,
    '关于': 600, '方向': 560, '时间': 520, '动作': 500, '设定': 480,
    '取得': 450, '供给': 420, '驱动': 400, '转换': 380, '信号': 340,
    '温度': 300, '装置': 260, '电压': 240, '电流': 210, '手段': 200,

    # 通用科学/工程词
    # v4.2.6 删除重复键：'基板': 160, '面板': 140, '部件': 130, '单元': 120, '开关': 110,
    '传感器': 100, '模块': 95, '电机': 90, '输出': 90, '输入': 85,
    '连接': 80, '检测': 75, '显示': 70, '存储': 68, '通信': 65,
    '计算': 60, '判定': 55, '选择': 50, '生成': 35,
}

# 语种 → 内置词频表
BUILTIN_FREQ_BY_LANG = {
    'ja': BUILTIN_GENERAL_FREQ,
    'zh': BUILTIN_GENERAL_FREQ_ZH,
}

# 默认：未知词的估测频率
DEFAULT_UNKNOWN_FREQ = 5  # 每百万词


def count_term_frequency(term: str, text: str) -> int:
    """统计术语在文本中的出现次数"""
    return text.count(term)


def estimate_general_frequency(term: str, lang: str = 'ja') -> int:
    """
    估计术语在通用语料中的出现频率（每百万词）。
    
    对复合词，取组成词中最高频率的一半（复合词通常比组成词低频）。
    对片假名/中文双字词，按对应语种的内置表查找；未知词使用低估计值。
    """
    table = BUILTIN_FREQ_BY_LANG.get(lang, BUILTIN_GENERAL_FREQ)
    if term in table:
        return table[term]
    
    # 复合词启发式：拆分为 2-4 字片段
    if len(term) >= 3:
        max_sub_freq = DEFAULT_UNKNOWN_FREQ
        for sub_len in [2, 3]:
            for i in range(len(term) - sub_len + 1):
                sub = term[i:i + sub_len]
                if sub in table:
                    max_sub_freq = max(max_sub_freq, table[sub])
        # 复合词频率 ≈ 最高组成词频率的一半
        est = max_sub_freq // 2
        return max(est, DEFAULT_UNKNOWN_FREQ)
    
    return DEFAULT_UNKNOWN_FREQ


def compute_llr(a: int, b: int, total_patent: int, total_general: int) -> float:
    """
    计算对数似然比（2x2 列联表）。
    
    参数：
      a: 术语在专利文本中出现次数
      b: 术语在通用文本中出现次数（估计）
      total_patent: 专利文本总词数
      total_general: 通用文本总词数（基准，默认 1,000,000）
    
    返回：LLR 值（越高表示越领域特异）
    """
    # 2x2 列联表
    # v4.2.1：total_patent 是估测值（len(text)//3），术语出现次数 a 可能超过它
    # （长复合词被重复计数、或文本极短），此时 c 为负 → 该格在下面的 o>0/e>0 检查里
    # 被静默跳过，LLR 偏低估且不报警。夹到 0 并保持四格齐全。
    c = max(total_patent - a, 0)   # 专利中不出现该术语的词数
    d = max(total_general - b, 0)  # 通用中不出现该术语的词数
    n = total_patent + total_general
    
    # 期望频率（零假设：分布相同）
    row1 = a + b
    row2 = c + d
    col1 = a + c
    col2 = b + d
    
    e1 = (row1 * col1) / n if n > 0 else 0
    e2 = (row1 * col2) / n if n > 0 else 0
    e3 = (row2 * col1) / n if n > 0 else 0
    e4 = (row2 * col2) / n if n > 0 else 0
    
    # 计算 LLR = 2 × Σ O × ln(O/E)
    llr = 0.0
    for o, e in [(a, e1), (b, e2), (c, e3), (d, e4)]:
        if o > 0 and e > 0:
            llr += o * math.log(o / e)
    
    return 2.0 * llr


def compute_llr_with_background(term: str, patent_text: str, 
                                 background_text: str = '',
                                 patent_total: int = 0,
                                 bg_total: int = 0,
                                 lang: str = 'ja') -> float:
    """
    使用背景语料库计算 LLR。
    
    如果有背景语料库文本，直接统计频率。
    否则使用内置通用词频估计（按 lang 选表）。
    """
    a = count_term_frequency(term, patent_text)
    
    if background_text and bg_total > 0:
        b = count_term_frequency(term, background_text)
        total_general = bg_total
    else:
        b = estimate_general_frequency(term, lang)
        total_general = 1_000_000  # 每百万词基准
    
    total_patent = patent_total if patent_total > 0 else len(patent_text) // 3
    
    return compute_llr(a, b, total_patent, total_general)


def estimate_word_count(text: str, lang: str = 'ja') -> int:
    """
    估计文本的总词数（不调用分词器，只用字符分布粗估）。

    日文：汉字/片假名约 1.5 字/词，假名约 3 字/词。
    中文：无假名，实词平均约 1.7 字/词（含标点与虚词后更低），故用 1.7。
    """
    if lang == 'zh':
        cjk = len(re.findall(r'[\u4e00-\u9fff]', text))
        other = len(re.findall(r'[A-Za-z0-9]', text))
        return int((cjk + other) / 1.7)

    # 统计汉字/片假名和假名的比例
    kanji_kata = len(re.findall(r'[\u4e00-\u9fff\u30a0-\u30ff]', text))
    hira = len(re.findall(r'[\u3040-\u309f]', text))
    other = len(re.findall(r'[^\u4e00-\u9fff\u30a0-\u30ff\u3040-\u309f\s]', text))
    
    # 汉字/片假名字符数 / 1.5（平均每词约 1.5 个内容字符）
    content_chars = kanji_kata + other
    # 假名按 3 字符/词
    hira_words = hira / 3
    
    return int(content_chars / 1.5 + hira_words)


def score_candidates(candidates: list[dict], patent_text: str,
                     background_text: str = '', lang: str = 'ja') -> list[dict]:
    """为候选列表添加 LLR 评分"""
    patent_words = estimate_word_count(patent_text, lang)
    bg_words = estimate_word_count(background_text, lang) if background_text else 0
    
    print(f'专利文本估测词数: {patent_words:,}（{lang}）')
    if background_text:
        print(f'背景文本估测词数: {bg_words:,}')
    
    results = []
    for c in candidates:
        term = c.get('original', '')
        if not term:
            continue
        
        # 跳过法律用语和符号说明（无需过滤）
        if '法律' in c.get('category', '') or c.get('source', '').startswith('rule:symbol'):
            llr = 999.0  # 人工标记高 LLR
            domain_specificity = 1.0
        else:
            llr = compute_llr_with_background(
                term, patent_text, background_text, patent_words, bg_words, lang
            )
            # 将 LLR 映射到 0-1 的领域特异度
            domain_specificity = min(1.0, llr / 20.0)
        
        new_record = dict(c)
        new_record['llr'] = round(llr, 4)
        new_record['domain_specificity'] = round(domain_specificity, 4)
        new_record['patent_tokens'] = patent_words
        results.append(new_record)
    
    # 按 LLR 降序
    results.sort(key=lambda r: -r['llr'])
    
    return results


def auto_filter(candidates: list[dict], min_llr: float) -> tuple[list[dict], list[dict]]:
    """
    自动过滤低 LLR 术语。
    
    返回：(保留列表, 排除列表)
    """
    kept = []
    excluded = []
    
    for c in candidates:
        llr = c.get('llr', 0)
        if llr >= min_llr or '法律' in c.get('category', '') or \
           c.get('source', '').startswith('rule:symbol'):
            kept.append(c)
        else:
            excluded.append(c)
    
    return kept, excluded


def load_candidates(csv_path: str) -> list[dict]:
    """加载候选 CSV"""
    path = Path(csv_path)
    if not path.exists():
        print(f'错误：找不到文件 {csv_path}', file=sys.stderr)
        sys.exit(1)
    
    with open(path, encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def write_results(kept: list[dict], excluded: list[dict], output_path: str,
                  exclude_output: str = None):
    """写出评分和过滤结果"""
    if not kept and not excluded:
        print('警告：没有可输出的结果', file=sys.stderr)
        return
    
    # 写出保留的术语
    all_candidates = kept + excluded
    if all_candidates:
        fieldnames = list(all_candidates[0].keys())
    else:
        fieldnames = ['original', 'llr', 'domain_specificity']
    
    with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        # 先写保留的，再写排除的
        writer.writerows(kept)
        writer.writerows(excluded)
    
    # 统计
    high = sum(1 for c in kept if c.get('domain_specificity', 0) >= 0.7)
    mid = sum(1 for c in kept if 0.3 <= c.get('domain_specificity', 0) < 0.7)
    low = sum(1 for c in kept if c.get('domain_specificity', 0) < 0.3)
    
    print(f'✓ LLR 评分结果: {output_path}')
    print(f'  保留: {len(kept)} 条（高特异 {high} / 中特异 {mid} / 低特异 {low}）')
    if excluded:
        print(f'  排除: {len(excluded)} 条（LLR < 阈值）')
    
    # 展示排除的术语
    if excluded:
        print(f'\n  排除的术语（疑似通用词）：')
        for c in excluded[:10]:
            print(f'    {c["original"]:<25s}  LLR={c.get("llr", 0):.2f}  spec={c.get("domain_specificity", 0):.4f}')
        if len(excluded) > 10:
            print(f'    ... 还有 {len(excluded) - 10} 条')
    
    # 如果指定了排除输出路径
    if exclude_output and excluded:
        with open(exclude_output, 'w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=['original', 'llr', 'domain_specificity', 
                                                    'confidence', 'category'])
            writer.writeheader()
            for c in excluded:
                writer.writerow({
                    'original': c.get('original', ''),
                    'llr': c.get('llr', 0),
                    'domain_specificity': c.get('domain_specificity', 0),
                    'confidence': c.get('confidence', ''),
                    'category': c.get('category', ''),
                })
        print(f'  排除列表已单独保存: {exclude_output}')


def main():
    parser = argparse.ArgumentParser(
        description='术语候选对数似然比（LLR）领域过滤',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
LLR 阈值参考：
  3.84  → p < 0.05（宽松，适合初筛）
  6.63  → p < 0.01（标准）
  10.83 → p < 0.001（严格，只保留高度领域特异的术语）
  15.13 → p < 0.0001（极严，仅核心术语）

示例：
  # 仅评分
  python3 filter_by_llr.py candidates.csv 原文.txt -o scored.csv
  
  # 自动过滤（p < 0.01）
  python3 filter_by_llr.py candidates.csv 原文.txt --auto-filter --min-llr 6.63 -o filtered.csv
  
  # 中文原文（查内置中文常用词频表）
  python3 filter_by_llr.py candidates.csv 中文原文.txt --lang zh -o filtered.csv
  
  # 使用背景语料库 + 排除列表
  python3 filter_by_llr.py candidates.csv 原文.txt --background general_ja_corpus.txt \\
      --auto-filter -o filtered.csv --excluded-out excluded.csv
"""
    )
    parser.add_argument('candidates_csv', help='候选术语 CSV')
    parser.add_argument('source_text', help='专利原文（专利文本）')
    parser.add_argument('-o', '--output', default=None,
                        help='输出 CSV（默认：{input}-llr.csv）')
    parser.add_argument('--lang', default='ja', choices=['ja', 'zh'],
                        help='原文语种：ja 日文（默认）/ zh 中文。决定内置通用词频表与词数估计口径')
    parser.add_argument('--background', default=None,
                        help='背景语料库文件（通用文本），不提供则使用内置词频估计')
    parser.add_argument('--auto-filter', action='store_true',
                        help='自动过滤低 LLR 术语')
    parser.add_argument('--min-llr', type=float, default=6.63,
                        help='自动过滤的 LLR 阈值（默认 6.63 = p < 0.01）')
    parser.add_argument('--excluded-out', default=None,
                        help='排除的术语单独输出到此文件')
    parser.add_argument('--show-low', type=int, default=0,
                        help='展示 LLR 最低的 N 条术语')
    args = parser.parse_args()
    
    # 读取专利原文
    src_path = Path(args.source_text)
    if not src_path.exists():
        print(f'错误：找不到原文文件 {args.source_text}', file=sys.stderr)
        sys.exit(1)
    
    patent_text = src_path.read_text(encoding='utf-8')
    print(f'专利文本: {len(patent_text):,} 字符（{args.lang}）')
    
    # 读取背景语料库
    bg_text = ''
    if args.background:
        bg_path = Path(args.background)
        if bg_path.exists():
            bg_text = bg_path.read_text(encoding='utf-8')
            print(f'背景语料: {len(bg_text):,} 字符')
        else:
            print(f'警告：找不到背景语料库 {args.background}，将使用内置通用词频估计', file=sys.stderr)
    
    # 读取候选列表
    candidates = load_candidates(args.candidates_csv)
    print(f'读取 {len(candidates)} 条候选术语')
    
    # 计算 LLR
    scored = score_candidates(candidates, patent_text, bg_text, args.lang)
    
    # 自动过滤
    excluded = []
    kept = scored
    if args.auto_filter:
        kept, excluded = auto_filter(scored, args.min_llr)
        print(f'\n自动过滤（LLR ≥ {args.min_llr}）：')
        print(f'  保留 {len(kept)} 条 / 排除 {len(excluded)} 条')
    
    # 输出
    output = args.output
    if not output:
        p = Path(args.candidates_csv)
        output = str(p.parent / f'{p.stem}-llr.csv')
    
    write_results(kept, excluded, output, args.excluded_out)
    
    # 展示低 LLR
    if args.show_low > 0:
        print(f'\n  LLR 最低 {args.show_low} 条：')
        for c in reversed(scored[-args.show_low:]):
            print(f'    {c["original"]:<25s}  LLR={c.get("llr", 0):.2f}  spec={c.get("domain_specificity", 0):.4f}')


if __name__ == '__main__':
    main()

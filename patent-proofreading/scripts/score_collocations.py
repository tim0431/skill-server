#!/usr/bin/env python3
"""
专利文本固定搭配识别工具（基于 PMI）

基于互信息（Pointwise Mutual Information）自动发现专利文本中的高频固定搭配，
用于校对时的一致性检查。

v4.0.0：新增 --lang zh（中文原文）。
中文无空格、无假名边界，日语版的「按字符类型切分 + 助词单独切出」对中文失效
（整句汉字会并成一个 token）。中文走**滑窗双字切分**：把连续汉字串切成相邻的
双字 token（发射/射磁/磁场/场强…），再在双字对之间算 PMI —— 这正是传统
「双字共现发现四字复合词」的做法，能挖出「发射磁场」「相控阵线圈」这类复合术语。

PMI 公式：
  PMI(x, y) = log₂( P(x,y) / (P(x) × P(y)) )
  
  其中 P(x,y) 是 x 和 y 在窗口内共现的概率，P(x) 是 x 单独出现的概率。
  高 PMI 值表示两个词的搭配强度高，很可能是一个固定搭配。

输出三类搭配：
  A. 名词+动词 搭配（日：電源を投入する／中：电源供给）
  B. 名词+名词 复合（日：通信制御部／中：发射磁场）
  C. 修饰语+名词 搭配（日：所定の温度／中：预扫描图像）

使用方式：
  python3 score_collocations.py 原文.txt -o collocations.csv
  python3 score_collocations.py 原文.txt --min-pmi 3.0 --min-freq 3 -o collocations.csv
  python3 score_collocations.py 中文原文.txt --lang zh -o collocations.csv
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError

import argparse
import csv
import math
import re
import sys
from pathlib import Path
from collections import Counter


# ── 日文分词 ────────────────────────────────────────────────

MEASURE_PARTICLE = re.compile(r'[のはがをにとでやもへからよりまで]')


# ── 中文分词（滑窗双字）───────────────────────────────────────

# 中文虚词：出现即切断，不进入 token（与 extract_candidates_zh.py 的口径保持一致）
ZH_FUNC_CHARS = set('的了吗着是也都就与及或从向在为由对于将把使被以而且并则若如等至来去此其仅却故乃亦又')

# 中文常见动作/处理动词尾（用于搭配分类）
ZH_VERB_HINTS = (
    '处理', '检测', '控制', '生成', '取得', '输出', '输入', '驱动', '转换', '校正',
    '推定', '判定', '选择', '决定', '计算', '显示', '存储', '读取', '写入', '供给',
    '连接', '切换', '分离', '放大', '遮断', '导通', '充电', '放电', '操作', '按压',
    '旋转', '移动', '定位', '固定', '开闭', '嵌合', '抵接', '贯通', '设置', '配置',
    '保持', '覆盖', '包围', '感测', '获取', '算出', '测量', '确定', '执行', '施加',
    '调整', '变更', '重建', '采集', '提取', '抑制', '施加', '施加', '测量',
)


def tokenize_zh_sentence(sentence: str) -> list[str]:
    """
    中文分词（非重叠双字切分）。

    1. 连续汉字串按虚词切断 → 得到若干「实词串」
    2. 每个实词串按**步长 2** 切成双字 token（发射磁场 → 发射 / 磁场）；
       奇数长度时末尾再补一个双字 token，避免尾字丢失（序列控制部 → 序列/控制/制部）
    3. 拉丁/数字串整体作为一个 token

    为什么用非重叠而不用滑窗：滑窗双字下，相邻两个 token 由构造必然共现
    （翻转/转角 永远同时出现），PMI 最高的全是这种伪搭配，真正的复合词反被淹没。
    非重叠步长把「共现」还原成「相隔一个双字单位的搭配」，PMI 才有区分度。
    """
    tokens = []
    i = 0
    n = len(sentence)
    buf = ''

    def flush_run(run: str):
        L = len(run)
        if L < 2:
            return
        for k in range(0, L - 1, 2):
            tokens.append(run[k:k + 2])
        if L >= 3 and L % 2 == 1:
            # v4.2.6：旧写法 run[-2:] 与前一 token 共享一个字符（abcde → ab/cd/de），
            # 重叠 token 在同一窗口必然共现，制造人为高频搭配。改为只取末位单字。
            tokens.append(run[-1])   # 末尾补一个双字，避免尾字被丢

    while i < n:
        ch = sentence[i]
        if '\u4e00' <= ch <= '\u9fff':
            if ch in ZH_FUNC_CHARS:
                flush_run(buf)
                buf = ''
            else:
                buf += ch
            i += 1
            continue
        flush_run(buf)
        buf = ''
        if ch.isascii() and ch.isalnum():
            j = i
            while j < n and sentence[j].isascii() and sentence[j].isalnum():
                j += 1
            tokens.append(sentence[i:j])
            i = j
            continue
        i += 1

    flush_run(buf)
    return tokens


def load_zh_lexicon(csv_path: str, max_len: int = 10) -> set:
    """从候选 CSV（extract_candidates_zh.py 输出）加载中文词典，用于最长匹配分词"""
    terms = set()
    path = Path(csv_path)
    if not path.exists():
        return terms
    with open(path, encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            t = (row.get('original') or '').strip()
            if 2 <= len(t) <= max_len and re.fullmatch(r'[\u4e00-\u9fff]+', t):
                terms.add(t)
    return terms


def make_zh_tokenizer(lexicon=None, max_len: int = 10):
    """
    构造中文分词函数。

    有词典（推荐）：**最长匹配**切分。中文双字对齐本身不可靠
    ——「可编程逻辑器件」按固定步长会切成「可编/程逻/辑器」，与词界完全错开。
    用 extract_candidates_zh.py 的候选表当词典做最长匹配，才能切在真词界上。

    无词典：退化为非重叠双字切分，并在调用处提示质量受限。
    """
    def _tokenize(sentence: str) -> list[str]:
        if not lexicon:
            return tokenize_zh_sentence(sentence)
        tokens = []
        i = 0
        n = len(sentence)
        while i < n:
            hit = None
            hi = min(max_len, n - i)
            for L in range(hi, 1, -1):
                cand = sentence[i:i + L]
                if cand in lexicon:
                    hit = cand
                    break
            if hit:
                tokens.append(hit)
                i += len(hit)
                continue
            ch = sentence[i]
            if ch.isascii() and ch.isalnum():
                j = i
                while j < n and sentence[j].isascii() and sentence[j].isalnum():
                    j += 1
                tokens.append(sentence[i:j])
                i = j
            else:
                i += 1
        return tokens
    return _tokenize


def tokenize_sentence(sentence: str) -> list[str]:
    """
    简易日文分词器。
    
    切分规则：
    - 按字符类型边界：汉字/片假名/平假名/数字/英文
    - 助词单独切出（を、が、に、で 等）
    - 连续同类型字符合并为一个 token
    """
    tokens = []
    buf = ''
    
    for ch in sentence:
        if '\u4e00' <= ch <= '\u9fff':
            ctype = 'kanji'
        elif '\u30a0' <= ch <= '\u30ff':
            ctype = 'katakana'
        elif '\u3040' <= ch <= '\u309f':
            ctype = 'hiragana'
        elif ch.isdigit() or '\uff10' <= ch <= '\uff19':
            ctype = 'digit'
        elif ch.isalpha() and ch.isascii():
            ctype = 'alpha'
        elif ch in '、。，．,.':
            ctype = 'punct'
        else:
            ctype = 'other'
        
        if ctype == 'punct':
            if buf:
                tokens.append(buf)
                buf = ''
            continue
        
        if ctype != 'hiragana' and buf and all('\u3040' <= c <= '\u309f' for c in buf):
            # 当前缓冲区全是平假名，当前字符不是平假名 → 切分
            clean = MEASURE_PARTICLE.sub('', buf)
            if clean:
                tokens.append(buf)  # 保留完整平假名串（含助词）
            buf = ''
        elif ctype == 'hiragana' and buf and not all('\u3040' <= c <= '\u309f' for c in buf):
            # 当前缓冲区非平假名，当前字符是平假名 → 切分
            tokens.append(buf)
            buf = ''
        
        buf += ch
    
    if buf:
        tokens.append(buf)
    
    return [t for t in tokens if t.strip() and not t.isspace()]


def extract_collocations(text: str, window_size: int = 3, 
                         min_token_len: int = 2,
                         tokenizer=None) -> list[tuple[str, str, int, float]]:
    """
    从文本中提取高频固定搭配（基于 PMI）。
    
    参数：
      window_size: 共现窗口大小（以 token 为单位）
      min_token_len: 最小 token 长度（跳过过短的 token）
      tokenizer: 分词函数（默认日语；中文传 tokenize_zh_sentence）
    
    返回：[(token_a, token_b, 共现次数, PMI值), ...]
    """
    tokenize = tokenizer or tokenize_sentence
    # 按句子分割
    sentences = re.split(r'[。、．\n]', text)
    sentences = [s.strip() for s in sentences if s.strip()]
    
    # 统计单独出现频率和共现频率
    single_count = Counter()
    pair_count = Counter()
    
    for sentence in sentences:
        tokens = tokenize(sentence)
        # 过滤过短的 token
        tokens = [t for t in tokens if len(t) >= min_token_len]
        
        if len(tokens) < 2:
            continue
        
        # 统计单独频率
        for t in tokens:
            single_count[t] += 1
        
        # 滑动窗口统计共现
        for i in range(len(tokens)):
            for j in range(i + 1, min(i + window_size + 1, len(tokens))):
                a, b = tokens[i], tokens[j]
                # 规范化顺序：短者在左（或字典序）
                if len(a) > len(b):
                    a, b = b, a
                elif len(a) == len(b) and a > b:
                    a, b = b, a
                pair_count[(a, b)] += 1
    
    total_pairs = sum(pair_count.values())
    total_singles = sum(single_count.values())
    
    if total_pairs == 0 or total_singles == 0:
        return []
    
    # 计算 PMI
    results = []
    for (a, b), pair_freq in pair_count.items():
        p_ab = pair_freq / total_pairs
        p_a = single_count.get(a, 1) / total_singles
        p_b = single_count.get(b, 1) / total_singles
        
        if p_a == 0 or p_b == 0:
            continue
        
        pmi = math.log2(p_ab / (p_a * p_b))
        
        results.append((a, b, pair_freq, round(pmi, 4)))
    
    # 按 PMI 降序排列
    results.sort(key=lambda x: -x[3])
    
    return results


def classify_collocation(a: str, b: str, lang: str = 'ja') -> str:
    """对搭配进行分类（lang='zh' 时走中文口径）"""
    if lang == 'zh':
        # 双字对：任一侧含动作动词 → 名词+动词；否则视为名词复合
        if any(h in a for h in ZH_VERB_HINTS) or any(h in b for h in ZH_VERB_HINTS):
            return '名词+动词'
        if len(a) == 2 and len(b) == 2:
            return '名词+名词'
        return '修饰语+名词'

    # 判断 a 和 b 的字符类型
    def _char_types(s: str) -> set:
        types = set()
        for ch in s:
            if '\u4e00' <= ch <= '\u9fff':
                types.add('kanji')
            elif '\u30a0' <= ch <= '\u30ff':
                types.add('katakana')
            elif '\u3040' <= ch <= '\u309f':
                types.add('hiragana')
        return types
    
    ta = _char_types(a)
    tb = _char_types(b)
    
    # 动词搭配：一方是汉字/片假名，另一方是平假名（通常含を等助词）
    if ('hiragana' in ta and 'hiragana' not in tb) or \
       ('hiragana' in tb and 'hiragana' not in ta):
        return '名词+动词'
    
    # 名词复合：两方都是汉字/片假名
    if ('kanji' in ta or 'katakana' in ta) and ('kanji' in tb or 'katakana' in tb):
        return '名词+名词'
    
    # 修饰搭配：平假名+名词等
    return '修饰语+名词'


def load_existing_collocations(csv_path: str) -> set:
    """加载已有的搭配库"""
    existing = set()
    path = Path(csv_path)
    if not path.exists():
        return existing
    
    with open(path, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            a = row.get('token_a', '').strip()
            b = row.get('token_b', '').strip()
            if a and b:
                existing.add((a, b))
    
    return existing


def write_collocations(collocations: list[tuple], output_path: str, 
                       existing: set, min_pmi: float, min_freq: int,
                       lang: str = 'ja'):
    """写出搭配 CSV"""
    filtered = [(a, b, freq, pmi) for a, b, freq, pmi in collocations
                if pmi >= min_pmi and freq >= min_freq]
    
    with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=[
            'token_a', 'token_b', 'collocation', 'category',
            'cooccurrence', 'pmi', 'is_new'
        ])
        writer.writeheader()
        
        for a, b, freq, pmi in filtered:
            colloc = f'{a}{b}'
            category = classify_collocation(a, b, lang)
            is_new = (a, b) not in existing
            
            writer.writerow({
                'token_a': a,
                'token_b': b,
                'collocation': colloc,
                'category': category,
                'cooccurrence': freq,
                'pmi': pmi,
                'is_new': 'YES' if is_new else 'NO',
            })
    
    # 统计
    noun_verb = sum(1 for a, b, _, _ in filtered 
                    if classify_collocation(a, b, lang) == '名词+动词')
    noun_noun = sum(1 for a, b, _, _ in filtered 
                    if classify_collocation(a, b, lang) == '名词+名词')
    adj_noun = sum(1 for a, b, _, _ in filtered 
                   if classify_collocation(a, b, lang) == '修饰语+名词')
    new_count = sum(1 for t in filtered if (t[0], t[1]) not in existing)
    
    print(f'✓ 搭配列表: {output_path}')
    print(f'  名词+动词: {noun_verb}  名词+名词: {noun_noun}  修饰语+名词: {adj_noun}')
    print(f'  总计: {len(filtered)}（新增 {new_count}）')
    
    # 展示 Top 10 搭配（按 PMI）——v4.2.1：此前直接取 filtered[:10]（原序），与标题不符
    print(f'\n  Top 10 固定搭配（按 PMI）：')
    for a, b, freq, pmi in sorted(filtered, key=lambda x: -x[3])[:10]:
        category = classify_collocation(a, b, lang)
        print(f'    {a:<12s} + {b:<12s}  →  {a}{b:<30s}  [{category}]  PMI={pmi:.2f}  freq={freq}')


def main():
    parser = argparse.ArgumentParser(
        description='专利固定搭配提取工具（PMI；支持日文/中文）',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  # 提取高频固定搭配（日文，默认）
  python3 score_collocations.py 原文.txt -o collocations.csv
  
  # 只保留高 PMI 搭配
  python3 score_collocations.py 原文.txt --min-pmi 3.0 --min-freq 3 -o collocations.csv
  
  # 中文原文（滑窗双字切分）
  python3 score_collocations.py 中文原文.txt --lang zh -o collocations.csv
  
  # 与已有搭配库对比，标注新增
  python3 score_collocations.py 原文.txt --existing collocations.db.csv -o collocations.csv
"""
    )
    parser.add_argument('source', help='专利原文文件路径')
    parser.add_argument('-o', '--output', default='collocations.csv',
                        help='输出 CSV 路径')
    parser.add_argument('--lang', default='ja', choices=['ja', 'zh'],
                        help='原文语种：ja 日文（默认）/ zh 中文')
    parser.add_argument('--window-size', type=int, default=3,
                        help='共现窗口大小（token 数，默认 3）')
    parser.add_argument('--min-pmi', type=float, default=1.5,
                        help='最小 PMI 阈值（默认 1.5）')
    parser.add_argument('--min-freq', type=int, default=2,
                        help='最小共现频率（默认 2）')
    parser.add_argument('--lexicon', default=None,
                        help='中文词典 CSV（extract_candidates_zh.py 输出的候选表）。'
                             '--lang zh 时强烈建议提供，走最长匹配分词；不提供则退化为'
                             '双字切分，词界错位会明显拉低搭配质量')
    parser.add_argument('--existing', default=None,
                        help='已有搭配库 CSV，用于标注新增')
    parser.add_argument('--show-all', action='store_true',
                        help='显示全部搭配（不过滤 PMI/频率）')
    args = parser.parse_args()
    
    # 读取原文
    src_path = Path(args.source)
    if not src_path.exists():
        print(f'错误：找不到文件 {args.source}', file=sys.stderr)
        sys.exit(1)
    
    text = src_path.read_text(encoding='utf-8')
    print(f'读取原文: {len(text)} 字符（{args.lang}）')
    
    # 提取搭配
    if args.lang == 'zh':
        lexicon = load_zh_lexicon(args.lexicon) if args.lexicon else set()
        if lexicon:
            print(f'中文词典: {len(lexicon)} 条（最长匹配分词）')
        else:
            print('警告：未提供 --lexicon，中文退化为双字切分，词界错位会拉低搭配质量；'
                  '建议传入 extract_candidates_zh.py 的候选表', file=sys.stderr)
        tokenizer = make_zh_tokenizer(lexicon)
    else:
        tokenizer = tokenize_sentence
    collocations = extract_collocations(text, args.window_size, tokenizer=tokenizer)
    print(f'发现候选搭配: {len(collocations)} 对')
    
    # 加载已有库
    existing = set()
    if args.existing:
        existing = load_existing_collocations(args.existing)
        print(f'已有搭配库: {len(existing)} 条')
    
    # 输出
    min_pmi = -999 if args.show_all else args.min_pmi
    min_freq = 0 if args.show_all else args.min_freq
    
    write_collocations(collocations, args.output, existing, min_pmi, min_freq,
                       args.lang)


if __name__ == '__main__':
    main()

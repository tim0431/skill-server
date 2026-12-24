#!/usr/bin/env python3
"""
英文专利术语候选提取器
从英文原文中提取术语候选，输出带置信度标注的候选列表
供 AI 进行语义判断和补充
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError

import argparse
import csv
import re
import sys
from pathlib import Path


# ── 规则定义 ──────────────────────────────────────────────────

# 权利要求法律用语（固定收录，置信度 HIGH）
LEGAL_TERMS_EN = [
    ('comprising', '包含/包括（开放式）'),
    ('consisting of', '由...组成（封闭式）'),
    ('consisting essentially of', '基本由...组成'),
    ('wherein', '其中'),
    ('whereby', '由此'),
    ('thereby', '由此'),
    ('a plurality of', '多个'),
    ('at least one', '至少一个'),
    ('at least one of', '至少一个'),
    ('one or more', '一个或多个'),
    ('configured to', '被配置为/用于'),
    ('adapted to', '适于'),
    ('operably connected', '可操作地连接'),
    ('electrically connected', '电连接'),
    ('in communication with', '与...通信连接'),
    ('coupled to', '耦合至'),
    ('coupled with', '与...耦合'),
    ('as claimed in claim', '根据权利要求...所述的'),
    ('characterized in that', '其特征在于'),
    ('the method of claim', '权利要求...的方法'),
]

# 技术名词后缀（大幅提升置信度）
TECH_NOUN_SUFFIXES = [
    'circuit', 'device', 'apparatus', 'system', 'unit', 'module',
    'electrode', 'terminal', 'switch', 'transistor', 'capacitor',
    'resistor', 'amplifier', 'converter', 'controller', 'detector',
    'generator', 'processor', 'memory', 'interface', 'layer',
    'substrate', 'signal', 'voltage', 'current', 'frequency',
    'component', 'element', 'structure', 'mechanism', 'assembly',
    'region', 'portion', 'section', 'area', 'surface',
    'method', 'process', 'step', 'operation', 'function',
]

# 技术动词（HIGH 置信度）
TECH_VERBS = [
    'supply', 'connect', 'switch', 'detect', 'control', 'convert',
    'amplify', 'drive', 'output', 'input', 'transmit', 'receive',
    'generate', 'store', 'process', 'calculate', 'measure', 'determine',
    'activate', 'deactivate', 'enable', 'disable', 'configure',
]

# 排除词：常见非术语英文词（小写）
EXCLUDE_WORDS = {
    'the', 'a', 'an', 'in', 'on', 'at', 'of', 'to', 'for', 'with',
    'and', 'or', 'not', 'but', 'if', 'is', 'are', 'was', 'were',
    'be', 'been', 'have', 'has', 'had', 'do', 'does', 'did',
    'this', 'that', 'these', 'those', 'which', 'who', 'what',
    'said', 'each', 'such', 'any', 'all', 'both', 'first', 'second',
    'third', 'one', 'two', 'three', 'plurality', 'least', 'more',
}

# 多词技术短语（优先匹配，置信度 HIGH）
# 格式：(pattern, category)
PHRASE_PATTERNS = [
    (r'\b(?:field[- ]effect transistor|FET)\b', '技术主体'),
    (r'\b(?:metal[- ]oxide[- ]semiconductor|MOS)\b', '技术主体'),
    (r'\b(?:complementary metal[- ]oxide[- ]semiconductor|CMOS)\b', '技术主体'),
    (r'\b(?:integrated circuit|IC)\b', '技术主体'),
    (r'\b(?:printed circuit board|PCB)\b', '技术主体'),
    (r'\b(?:direct current|DC)\b', '参数属性'),
    (r'\b(?:alternating current|AC)\b', '参数属性'),
    (r'\b(?:signal processing)\b', '动作操作'),
    (r'\b(?:power supply)\b', '部件结构'),
    (r'\b(?:control signal)\b', '参数属性'),
    (r'\b(?:output terminal|input terminal)\b', '部件结构'),
    (r'\b(?:gate electrode|drain electrode|source electrode)\b', '部件结构'),
    (r'\b(?:semiconductor substrate|silicon substrate)\b', '部件结构'),
]

# 大写缩略词（2-6字母，置信度 MED~HIGH）
RE_ACRONYM = re.compile(r'\b[A-Z]{2,6}\b')

# 多词技术名词：形容词/名词组合（如 "high-frequency switch"）
RE_COMPOUND_NOUN = re.compile(
    r'\b(?:[a-z]+[- ]){0,3}(?:' + '|'.join(TECH_NOUN_SUFFIXES) + r')\b',
    re.IGNORECASE
)

# 单个技术名词
RE_SINGLE_TECH = re.compile(
    r'\b(?:' + '|'.join(TECH_NOUN_SUFFIXES + TECH_VERBS) + r')\b',
    re.IGNORECASE
)


def extract_from_english(text: str) -> list[dict]:
    """从英文文本中提取术语候选"""
    candidates = []
    seen = set()

    def add(term, zh_hint, category, confidence, source):
        key = term.lower().strip()
        if key in seen or len(key) < 2:
            return
        seen.add(key)
        candidates.append({
            'original': term.strip(),
            'zh_hint': zh_hint,
            'category': category,
            'confidence': confidence,
            'source': source,
        })

    # 1. 法律用语（固定收录）
    text_lower = text.lower()
    for en, zh_hint in LEGAL_TERMS_EN:
        if en.lower() in text_lower:
            add(en, zh_hint, '法律用语', 'HIGH', 'rule:legal')

    # 2. 多词技术短语（优先）
    for pattern, cat in PHRASE_PATTERNS:
        for m in re.finditer(pattern, text, re.IGNORECASE):
            term = m.group().strip()
            add(term, '', cat, 'HIGH', 'rule:phrase')

    # 3. 复合技术名词（如 "high-frequency switch circuit"）
    for m in RE_COMPOUND_NOUN.finditer(text):
        term = m.group().strip()
        words = re.split(r'[\s-]+', term.lower())
        if any(w in EXCLUDE_WORDS for w in words) and len(words) == 1:
            continue
        # 判断类别
        last = words[-1]
        if last in ['circuit', 'system', 'device', 'apparatus', 'module', 'unit']:
            cat = '技术主体'
        elif last in ['method', 'process', 'step', 'operation']:
            cat = '动作操作'
        elif last in ['signal', 'voltage', 'current', 'frequency']:
            cat = '参数属性'
        else:
            cat = '部件结构'
        conf = 'HIGH' if len(words) >= 2 else 'MED'
        add(term, '', cat, conf, 'rule:compound')

    # 4. 大写缩略词
    for m in RE_ACRONYM.finditer(text):
        term = m.group()
        if term in {'YES', 'NO', 'HIGH', 'MED', 'LOW', 'AND', 'OR', 'NOT'}:
            continue
        add(term, '', '技术主体', 'MED', 'rule:acronym')

    return candidates


def load_existing_terminology(terminology_path: str) -> set:
    """读取现有术语表，返回已收录的原文集合（不区分大小写）"""
    existing = set()
    path = Path(terminology_path)
    if not path.exists():
        return existing
    with open(path, encoding='utf-8') as f:
        for line in f:
            m = re.match(r'\|\s*([^|]+?)\s*\|', line)
            if m:
                term = m.group(1).strip()
                if term and term != '原文' and not term.startswith('-'):
                    existing.add(term.lower())
    return existing


def write_csv(candidates: list[dict], output_path: str, new_only: bool,
              existing: set):
    """写出候选列表 CSV"""
    filtered = []
    for c in candidates:
        is_new = c['original'].lower() not in existing
        if new_only and not is_new:
            continue
        filtered.append({**c, 'is_new': 'YES' if is_new else 'NO'})

    with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=[
            'original', 'zh_hint', 'category', 'confidence', 'is_new', 'source'
        ])
        writer.writeheader()
        writer.writerows(filtered)

    print(f'✓ 候选列表已写出: {output_path}（共 {len(filtered)} 条）')


def main():
    parser = argparse.ArgumentParser(description='英文专利术语候选提取器')
    parser.add_argument('input', help='英文原文文件路径（.txt 或 .md）')
    parser.add_argument('-t', '--terminology', default=None,
                        help='现有术语表路径（.md），用于标注 is_new')
    parser.add_argument('-o', '--output', default=None,
                        help='输出 CSV 路径（默认：{input stem}-en-candidates.csv）')
    parser.add_argument('--new-only', action='store_true',
                        help='只输出术语表中没有的新候选')
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(f'错误：找不到文件 {args.input}', file=sys.stderr)
        sys.exit(1)

    text = input_path.read_text(encoding='utf-8')
    candidates = extract_from_english(text)

    # 按置信度排序
    order = {'HIGH': 0, 'MED': 1, 'LOW': 2}
    candidates.sort(key=lambda c: order.get(c['confidence'], 3))

    existing = set()
    if args.terminology:
        existing = load_existing_terminology(args.terminology)

    output_path = args.output or str(input_path.parent / f'{input_path.stem}-en-candidates.csv')
    write_csv(candidates, output_path, args.new_only, existing)

    high = sum(1 for c in candidates if c['confidence'] == 'HIGH')
    med = sum(1 for c in candidates if c['confidence'] == 'MED')
    low = sum(1 for c in candidates if c['confidence'] == 'LOW')
    new = sum(1 for c in candidates if c['original'].lower() not in existing)
    print(f'  HIGH={high}  MED={med}  LOW={low}  新增={new}')
    print('→ 请用 AI 对候选列表进行语义确认，补充译文后合并到术语表')


if __name__ == '__main__':
    main()

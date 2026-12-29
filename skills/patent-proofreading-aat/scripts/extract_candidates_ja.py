#!/usr/bin/env python3
"""
日文专利术语候选提取器（增强版）
从日文原文中提取术语候选，支持：
  - 法律用语固定收录
  - 符号说明区域专门提取（附图标记+术语绑定）
  - 片假名、汉字、混合词（汉字+片假名/片假名+汉字）
  - 英文/数字标记（LED、CPU、図1、式2）
  - 前缀剥离（前記/当該/上記）保留原词同时补主词
  - 可选中文译文对照，用于辅助补充 zh_hint
输出带置信度标注的候选列表，供 AI 进行语义判断。
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError
import textnorm

import argparse
import csv
import re
import sys
from pathlib import Path


# ── 正则规则 ──────────────────────────────────────────────────

# 片假名串（2字以上）
RE_KATAKANA = re.compile(r'[ァ-ヶー]{2,}')

# 汉字技术词（2-10字）
RE_KANJI_TECH = re.compile(r'[\u4e00-\u9fff]{2,10}')

# 混合词：片假名 + 汉字（如 パネル部材、ガラス部材）
RE_MIX_KATAKANA_KANJI = re.compile(r'[ァ-ヶー]{2,}[\u4e00-\u9fff]{1,8}')

# 混合词：汉字 + 片假名（如 操作パネル、前面パネル、開閉部）
RE_MIX_KANJI_KATAKANA = re.compile(r'[\u4e00-\u9fff]{1,8}[ァ-ヶー]{2,}')

# 字母前缀复合词（如 X線診断装置、X線管、LED素子、CT画像）
RE_ALPHA_CJK = re.compile(r'(?<![A-Za-z0-9Ａ-Ｚａ-ｚ０-９])[A-Za-zＡ-Ｚａ-ｚ]{1,6}[\u4e00-\u9fffァ-ヶー]{1,8}')

# 英文/数字标记：连续大写英文（2+）、或 "図/式/数" + 数字、或数字+字母附图标记
# 注意：纯数字（如 15、523）不应作为独立术语
RE_ALPHANUM = re.compile(
    r'[A-Z]{2,}|(?:図|図面|式|数|符号)[0-9０-９]{1,3}|[0-9０-９]{1,3}[a-zA-Zａ-ｚＡ-Ｚ]'
)

# 符号说明段落标记
RE_SYMBOL_SECTION = re.compile(r'【[^】]*符号[^】]*】|【図面の簡単な説明】|【発明の詳細な説明】')

# 符号说明条目：全角/半角数字 + 空格 + 术语（如 ５９ ボタンブラケット）
RE_SYMBOL_DEF = re.compile(
    r'^[ \t]*([0-9０-９]{1,3}|[0-9]{1,3})[ \t]+(.+?)$',
    re.MULTILINE
)

# 常见前缀（剥离后保留主词）
PREFIXES = ['前記', '当該', '上記', '上述', '本発明の', '本実施形態の', '本実施の形態の',
            '本願の', '本実施例の', '本発明に係る', '本実施形態に係る']

# 技术后缀（提升置信度）
TECH_SUFFIXES = ['回路', '装置', '素子', '電極', '端子', '信号', '電圧', '電流',
                 '抵抗', '容量', 'スイッチ', '制御', '検出', '変換', '増幅',
                 '出力', '入力', '接続', '駆動', '動作', '状態', '特性',
                 '部材', '部品', '部', 'ユニット', '機構', '手段', '部品', 'パネル',
                 '基板', '基台', '部材', '部品', '要素', '部', '面', '孔', '穴', '部']

# 法律用语（固定收录，置信度 HIGH）
LEGAL_TERMS_JA = [
    ('請求項', '权利要求'),
    ('特許請求の範囲', '权利要求书'),
    ('発明の詳細な説明', '发明的详细说明'),
    ('前記', '前述/所述'),
    ('当該', '该/相应的'),
    ('上記', '上述'),
    ('ことを特徴とする', '其特征在于'),
    ('に記載の', '所述的/记载的'),
    ('を備える', '包括/具备'),
    ('を有する', '具有'),
    ('からなる', '由...构成'),
    ('により', '通过/根据'),
    ('によって', '通过/根据'),
    ('に対して', '相对于/针对'),
    ('によって生じる', '由...产生'),
]

# 常见动作动词（提升汉字词置信度）
ACTION_VERBS = ['供給', '接続', '切替', '分離', '検出', '制御', '変換',
                '増幅', '駆動', '出力', '入力', '遮断', '導通', '充電', '放電',
                '操作', '押動', '回転', '昇降', '移動', '位置決め', '固定',
                '開閉', '嵌合', '当接', '貫通', '設置', '配置', '配設',
                '挿入', '装着', '取付', '支持', '保持', '覆う', '囲む',
                '感知', '検知', '検出', '取得', '算出', '決定', '判定', '選択']

# 排除词：常见非术语汉字词（但仍允许作为子串出现）
EXCLUDE_KANJI = {'以上', '以下', '以内', '場合', '方法', '部分',
                 '全体', '各々', 'それぞれ', '一方', '他方', '前者', '後者',
                 '第一', '第二', '第三', '複数', '単一', '所定', '適切',
                 '対応', '関係', '構成', '実施', '形態', '実現'}

# 符号说明区域之前的术语不应被视为符号条目
SYMBOL_SECTION_TITLES = ['符号説明', '符号の説明', '図面の簡単な説明', '発明の詳細な説明']


# ── 工具函数 ──────────────────────────────────────────────────

def normalize_symbol_number(num_str: str) -> str:
    """将全角/半角数字统一为半角数字"""
    trans = textnorm.FW_DIGITS
    return num_str.translate(trans)


def score_katakana(term: str) -> str:
    """
    片假名术语优先级评分。
    v2.5.0: 优先级仅用于排序/提示，不影响是否进入候选池。
    """
    if len(term) >= 4:
        return 'HIGH'
    if any(s in term for s in ['スイッチ', 'トランジスタ', 'コンデンサ', 'レジスタ', 'アンプ']):
        return 'HIGH'
    return 'MED'


def score_kanji(term: str) -> str:
    """
    汉字技术词优先级评分。
    v2.5.0: 优先级仅用于排序/提示，不影响是否进入候选池。
    返回 None 表示明确非术语通用词，直接排除。
    """
    if term in EXCLUDE_KANJI:
        return None
    if any(term.endswith(s) for s in TECH_SUFFIXES):
        return 'HIGH'
    if term in ACTION_VERBS or any(term.endswith(s) for s in ACTION_VERBS):
        return 'HIGH'
    if len(term) >= 4:
        return 'MED'
    if len(term) == 2:
        return 'LOW'
    return 'MED'


def score_mixed(term: str) -> str:
    """
    混合词优先级评分。
    v2.5.0: 优先级仅用于排序/提示，不影响是否进入候选池。
    """
    if len(term) >= 5:
        return 'HIGH'
    if any(term.endswith(s) for s in ['パネル', '部材', '部', 'ユニット', '装置', 'スイッチ']):
        return 'HIGH'
    return 'MED'


def score_alphanum(term: str) -> str:
    """
    英文/数字标记优先级评分。
    v2.5.0: 优先级仅用于排序/提示，不影响是否进入候选池。
    """
    if re.match(r'^[A-Z]{2,}$', term):
        return 'HIGH'
    if re.match(r'^(?:図|式|数|符号)[0-9０-９]', term):
        return 'HIGH'
    return 'MED'


def categorize_kanji(term: str) -> str:
    """判断汉字词类别"""
    if any(term.endswith(s) for s in ['回路', '装置', '素子', 'システム']):
        return '技术主体'
    if term in ACTION_VERBS or any(term.endswith(s) for s in ACTION_VERBS):
        return '动作操作'
    if any(term.endswith(s) for s in ['電圧', '電流', '抵抗', '容量', '特性', '温度', '時間', '速度', '圧力']):
        return '参数属性'
    return '部件结构'


def strip_prefix(term: str) -> str:
    """尝试剥离前缀，返回主词；若无前缀则返回原词"""
    for prefix in sorted(PREFIXES, key=lambda x: -len(x)):
        if term.startswith(prefix):
            return term[len(prefix):]
    return term


def has_prefix(term: str) -> bool:
    """判断术语是否以常见前缀开头"""
    return any(term.startswith(prefix) for prefix in PREFIXES)


def find_symbol_section(text: str) -> str:
    """提取符号说明/图面说明区域文本"""
    # 优先找到 【符号説明】 或 【符号の説明】 或 【図面の簡単な説明】
    # 如果找不到，退而求其次找 "発明の詳細な説明" 之后的段落（符号说明通常在最后）
    m = re.search(r'【[^】]*(?:符号|図面の簡単な説明)[^】]*】', text)
    if m:
        start = m.start()
        # 取到下一个【】或文件结尾
        rest = text[start:]
        next_title = re.search(r'【', rest[1:])
        if next_title:
            return rest[:next_title.start() + 1]
        return rest

    # 退而求其次：找 "【符号の説明】" 或段落中纯符号列表
    # 如果整个文本没有标题，尝试从末尾向上匹配 "数字+空格+术语" 模式
    return ''


def extract_symbol_definitions(text: str) -> list[dict]:
    """从符号说明区域或全文中提取附图标记+术语绑定"""
    results = []
    seen_keys = set()

    def add_symbol(num: str, term: str, source_note: str) -> None:
        # 清理术语：去掉括号、空格、尾注等
        term = re.split(r'[\s\u3000（\(｜\[〔【]', term)[0]
        if not term or len(term) < 2:
            return
        # 过滤数字本身和权利要求编号
        if re.match(r'^(?:請求項|特許請求|項|式|数|図|符号)', term):
            return
        key = f'{num}_{term}'
        if key in seen_keys:
            return
        seen_keys.add(key)
        results.append({
            'original': term,
            'zh_hint': '',
            'category': '符号说明',
            'confidence': 'HIGH',
            'source': f'rule:symbol[{num}]',
            'symbol_number': num,
            'parent': '',
        })

    # 1. 优先从符号说明区域提取
    section = find_symbol_section(text)
    if section:
        for line in section.splitlines():
            line = line.strip()
            if not line:
                continue
            # 去除行首段落号如 【0067】
            line = re.sub(r'^【\d+】\s*', '', line)
            # 匹配：数字 + 空格/全角空格 + 术语
            m = re.match(r'^([0-9０-９]{1,3})(?:\s+|\u3000+)(.+?)$', line)
            if m:
                add_symbol(normalize_symbol_number(m.group(1)), m.group(2), 'section')

    # 2. 如果符号说明区域没有或不全，从全文中提取 "术语+数字" 绑定
    # 模式：术语后紧跟全角/半角数字，如 ボタンホルダ５７、フレーム５１、貫通孔５２－３
    # 注意：数字后可能有 "－数字" 如 ５２－３，需要把主数字和子数字一起捕获
    pattern_joint = re.compile(
        r'((?:[A-Za-zＡ-Ｚａ-ｚ]{1,6})?[\u4e00-\u9fffァ-ヶー]{2,}|[A-Za-zＡ-Ｚａ-ｚ]{1,4}[\u4e00-\u9fffァ-ヶー]{1,})'  # 术语（含 X線管 等字母前缀复合词）
        r'([0-9０-９]{1,3})'               # 主数字
        r'(?:[-－]\s*[0-9０-９]{1,3})?'   # 可选的子数字（如 52-3）
    )
    for m in pattern_joint.finditer(text):
        term = m.group(1)
        num = normalize_symbol_number(m.group(2))
        # 过滤明显不是术语的片段（如 "請求項１"）
        if re.match(r'^(?:請求項|特許請求|項|式|数|図|符号)', term):
            continue
        # 过滤末尾的助词/助动词（理论上不应出现，但保险起见）
        term = re.sub(r'[のはがをにとでやも]$', '', term)
        add_symbol(num, term, 'joint')

    # 3. 从全文中提取 "数字 + 术语" 绑定（较少见，如符号说明格式）
    # 模式：数字 + 空格/全角空格 + 术语，但不在段落号上下文中
    pattern_split = re.compile(
        r'(?<![\u4e00-\u9fffァ-ヶー])'  # 前面不是日文
        r'([0-9０-９]{1,3})'             # 数字
        r'(?:\s+|\u3000+)'              # 空格
        r'([\u4e00-\u9fffァ-ヶー]{2,})'  # 术语
    )
    for m in pattern_split.finditer(text):
        num = normalize_symbol_number(m.group(1))
        term = m.group(2)
        if re.match(r'^(?:請求項|特許請求|項|式|数|図|符号)', term):
            continue
        add_symbol(num, term, 'split')

    return results


def add_candidate(candidates: list, seen: dict, term: str, zh_hint: str, category: str,
                  confidence: str, source: str, parent: str = '') -> None:
    """
    添加候选，维护父词关系。
    seen: {term: candidate_dict} 用于去重和子串标记。
    """
    if term in seen:
        # 已存在，若当前更具体（source=symbol），保留更权威的
        existing = seen[term]
        if source.startswith('rule:symbol') and not existing['source'].startswith('rule:symbol'):
            existing['source'] = source
            existing['confidence'] = confidence
            existing['category'] = category
        return
    cand = {
        'original': term,
        'zh_hint': zh_hint,
        'category': category,
        'confidence': confidence,
        'source': source,
        'parent': parent,
    }
    seen[term] = cand
    candidates.append(cand)


def build_parent_relationships(candidates: list) -> list:
    """标记子串-父词关系。不删除子串（用户要求保留底层词）。"""
    terms = [c['original'] for c in candidates]
    # 按长度降序，长词优先作为父词
    sorted_terms = sorted(terms, key=lambda x: -len(x))
    parent_map = {}
    for i, parent in enumerate(sorted_terms):
        for child in sorted_terms[i+1:]:
            if child in parent and child != parent:
                # 如果 child 还没有父词，或新父词更短（更精确），更新
                if child not in parent_map or len(parent) < len(parent_map[child]):
                    parent_map[child] = parent
    for c in candidates:
        if c['original'] in parent_map and not c['parent']:
            c['parent'] = parent_map[c['original']]
    return candidates


# ── 主提取流程 ─────────────────────────────────────────────────

def extract_from_japanese(text: str, translation_text: str = '') -> list[dict]:
    """从日文文本中提取术语候选"""
    candidates = []
    seen = {}

    # 1. 法律用语（固定收录）
    for ja, zh_hint in LEGAL_TERMS_JA:
        if ja in text:
            add_candidate(candidates, seen, ja, zh_hint, '法律用语', 'HIGH', 'rule:legal')

    # 2. 符号说明区域专门提取（附图标记+术语）
    for sym in extract_symbol_definitions(text):
        add_candidate(candidates, seen, sym['original'], sym['zh_hint'], sym['category'],
                      sym['confidence'], sym['source'])

    # 3. 混合词：片假名 + 汉字（如 パネル部材、ガラス部材）
    for m in RE_MIX_KATAKANA_KANJI.finditer(text):
        term = m.group()
        add_candidate(candidates, seen, term, '', '部件结构', score_mixed(term), 'rule:mixed_kk')

    # 4. 混合词：汉字 + 片假名（如 操作パネル、前面パネル、開閉部）
    for m in RE_MIX_KANJI_KATAKANA.finditer(text):
        term = m.group()
        # 避免与片假名+汉字重复（如 パネル部材 也是混合，但方向不同）
        if term not in seen:
            add_candidate(candidates, seen, term, '', '部件结构', score_mixed(term), 'rule:mixed_kk')

    # 5. 片假名串（2字以上）
    for m in RE_KATAKANA.finditer(text):
        term = m.group()
        if term not in seen:
            add_candidate(candidates, seen, term, '', '部件结构/技术主体',
                          score_katakana(term), 'rule:katakana')

    # 5.5 字母前缀复合技术词（如 X線診断装置、X線管、LED素子）
    for m in RE_ALPHA_CJK.finditer(text):
        term = m.group()
        if term not in seen and len(term) >= 2:
            add_candidate(candidates, seen, term, '', '部件结构/技术主体', 'HIGH', 'rule:alpha_cjk')

    # 6. 汉字技术词（2-10字）
    for m in RE_KANJI_TECH.finditer(text):
        # 紧接在字母前缀后的残片（如 X線診断装置 中的 線診断装置）不单独收录
        if m.start() > 0 and re.match(r'[A-Za-zＡ-Ｚａ-ｚ]', text[m.start() - 1]):
            continue
        term = m.group()
        if term in seen:
            continue
        conf = score_kanji(term)
        if conf is None:
            continue
        cat = categorize_kanji(term)
        add_candidate(candidates, seen, term, '', cat, conf, 'rule:kanji')

    # 7. 英文/数字标记（LED、図1、式2）
    for m in RE_ALPHANUM.finditer(text):
        term = m.group()
        if term not in seen:
            # 过滤过于宽泛的纯数字
            if re.match(r'^[0-9０-９]+$', term):
                continue
            add_candidate(candidates, seen, term, '', '标记/编号', score_alphanum(term), 'rule:alphanum')

    # 8. 前缀剥离：对带前缀的术语，补充其主词（同时保留原词）
    # 使用副本遍历，避免迭代过程中修改列表
    for c in list(candidates):
        term = c['original']
        if has_prefix(term):
            base = strip_prefix(term)
            if base and base != term and len(base) >= 2 and base not in seen:
                # 主词置信度：如果原词是HIGH，主词也HIGH；否则按 score_kanji
                if c['confidence'] == 'HIGH':
                    base_conf = 'HIGH'
                else:
                    base_conf = score_kanji(base) or score_mixed(base) or 'MED'
                base_cat = categorize_kanji(base) if re.match(r'^[\u4e00-\u9fff]+$', base) else '部件结构'
                add_candidate(candidates, seen, base, '', base_cat, base_conf, 'rule:prefixed', parent=term)

    # 9. 建立子串-父词关系（不删除子串）
    candidates = build_parent_relationships(candidates)

    # 10. 可选：从中文译文中提取 zh_hint
    # 简单策略：对每个候选词，在译文中搜索包含其常见中文译法的片段
    # 这里先不实现复杂对齐，留待 confirm_terminology.py 或 AI 处理
    if translation_text:
        candidates = attach_translation_hints(candidates, text, translation_text)

    return candidates


def attach_translation_hints(candidates: list, source_text: str, translation_text: str) -> list:
    """
    简单辅助：对每个候选词，尝试在日文原文中找到出现位置，
    再截取对应位置附近的中文译文片段，作为 zh_hint 的候选素材。
    注意：这里不做精确对齐，只是给 AI 提供线索。
    """
    # v4.2.1：优先按【段号】对齐，而不是「原文第 k 行 ↔ 译文第 k 行」。
    # 旧实现假设两侧行号一一对应，但日文稿常见「一句一行」、中文稿按空行分段，
    # 行数根本不同（实测 170 段对 167 段），第 k 行往往不是同一段 →
    # 术语表里的「[译文线索]」大面积指错段，后续人工核对全被误导。
    # 有段号时走 para_mark；无段号时退回行号并给出提示。
    import para_mark as _pm
    _src_units = _pm.as_dict(_pm.parse(source_text), body=True)
    _trs_units = _pm.as_dict(_pm.parse(translation_text), body=True)
    use_para = bool(_src_units) and bool(_trs_units) and _pm.parse(source_text).numbered

    src_lines = [l.strip() for l in source_text.splitlines() if l.strip()]
    trans_lines = [l.strip() for l in translation_text.splitlines() if l.strip()]
    if not use_para:
        print('[WARN] 原文/译文无段号，译文线索按行号对齐（可能错段，建议先加段号）',
              file=sys.stderr)

    # 为每个候选词，找到第一次出现的原文行/段
    term_line_map = {}
    for idx, line in enumerate(src_lines):
        for c in candidates:
            term = c['original']
            if term in line and term not in term_line_map:
                term_line_map[term] = idx
    term_para_map = {}
    if use_para:
        for no in sorted(_src_units):
            body = _src_units[no]
            for c in candidates:
                term = c['original']
                if term in body and term not in term_para_map:
                    term_para_map[term] = no

    # 如果译文行数足够，取对应行作为 hint
    for c in candidates:
        term = c['original']
        if term in term_para_map and term_para_map[term] in _trs_units:
            hint = _trs_units[term_para_map[term]].strip()
            if hint:
                if len(hint) > 60:
                    hint = hint[:60] + '...'
                if not c['zh_hint']:
                    c['zh_hint'] = f'[译文线索] {hint}'
                continue
        if term in term_line_map:
            line_idx = term_line_map[term]
            if line_idx < len(trans_lines):
                hint = trans_lines[line_idx]
                # 截断过长的片段
                if len(hint) > 60:
                    hint = hint[:60] + '...'
                if not c['zh_hint']:
                    c['zh_hint'] = f'[译文线索] {hint}'
    return candidates


# ── 输入输出 ───────────────────────────────────────────────────

def load_existing_terminology(terminology_path: str) -> set:
    """读取现有术语表，返回已收录的原文集合"""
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
                    existing.add(term)
    return existing


def write_csv(candidates: list[dict], output_path: str, new_only: bool, existing: set):
    """写出候选列表 CSV"""
    with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=[
            'original', 'zh_hint', 'category', 'confidence', 'is_new', 'source', 'parent'
        ])
        writer.writeheader()
        written = 0
        for c in candidates:
            is_new = c['original'] not in existing
            if new_only and not is_new:
                continue
            writer.writerow({**c, 'is_new': 'YES' if is_new else 'NO'})
            written += 1
    print(f'✓ 候选列表已写出: {output_path}（共 {written} 条）')


def sort_candidates(candidates: list) -> list:
    """
    排序：按来源优先级（符号说明 > 法律用语 > 混合词 > 其他）和置信度排序。
    v2.5.0: confidence 仅为排序提示，所有候选均进入候选池。
    """
    source_order = {
        'rule:symbol': 0,
        'rule:legal': 1,
        'rule:mixed_kk': 2,
        'rule:katakana': 3,
        'rule:kanji': 4,
        'rule:alphanum': 5,
        'rule:prefixed': 6,
    }
    conf_order = {'HIGH': 0, 'MED': 1, 'LOW': 2}
    candidates.sort(key=lambda c: (
        source_order.get(c['source'].split('[')[0], 99),
        conf_order.get(c['confidence'], 3),
        -len(c['original'])
    ))
    return candidates


def main():
    parser = argparse.ArgumentParser(description='日文专利术语候选提取器（增强版）')
    parser.add_argument('input', help='日文原文文件路径（.txt 或 .md）')
    parser.add_argument('-t', '--terminology', default=None,
                        help='现有术语表路径（.md），用于标注 is_new')
    parser.add_argument('-o', '--output', default=None,
                        help='输出 CSV 路径（默认：{input stem}-ja-candidates.csv）')
    parser.add_argument('--translation', default=None,
                        help='可选：中文译文文件路径，用于辅助补充 zh_hint')
    parser.add_argument('--new-only', action='store_true',
                        help='只输出术语表中没有的新候选')
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(f'错误：找不到文件 {args.input}', file=sys.stderr)
        sys.exit(1)

    text = input_path.read_text(encoding='utf-8')
    translation_text = ''
    if args.translation:
        trans_path = Path(args.translation)
        if trans_path.exists():
            translation_text = trans_path.read_text(encoding='utf-8')
        else:
            print(f'警告：找不到译文文件 {args.translation}，将忽略', file=sys.stderr)

    candidates = extract_from_japanese(text, translation_text)
    candidates = sort_candidates(candidates)

    existing = set()
    if args.terminology:
        existing = load_existing_terminology(args.terminology)

    output_path = args.output or str(input_path.parent / f'{input_path.stem}-ja-candidates.csv')
    write_csv(candidates, output_path, args.new_only, existing)

    # 统计摘要
    high = sum(1 for c in candidates if c['confidence'] == 'HIGH')
    med = sum(1 for c in candidates if c['confidence'] == 'MED')
    low = sum(1 for c in candidates if c['confidence'] == 'LOW')
    symbol = sum(1 for c in candidates if c['source'].startswith('rule:symbol'))
    mixed = sum(1 for c in candidates if c['source'].startswith('rule:mixed'))
    prefixed = sum(1 for c in candidates if c['source'].startswith('rule:prefixed'))
    new = sum(1 for c in candidates if c['original'] not in existing)
    print(f'  HIGH={high}  MED={med}  LOW={low}  符号说明={symbol}  混合词={mixed}  前缀主词={prefixed}  新增={new}')
    print('→ 请用 AI 对候选列表进行语义确认，补充译文后合并到术语表')


if __name__ == '__main__':
    main()

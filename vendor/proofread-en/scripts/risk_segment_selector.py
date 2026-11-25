#!/usr/bin/env python3
"""
风险段落预选器（Token 优化组件）

目的：在双 A 独立校对之前，先用轻量规则扫描原文/译文，
标记出最可能存在问题的高风险段落/权利要求，让 A2 agent 优先聚焦这些位置，
避免两个 agent 都完整读一遍全文。

用法：
  python3 risk_segment_selector.py \
      --src 原文.txt \
      --trans 译文.txt \
      --terminology internal_terminology.md \
      --scope spec|claim|full \
      -o workspace/{案号}/_risk_segments.json

输出 JSON：
{
  "spec_risk_paragraphs": [3, 7, 35, ...],
  "claim_risk_items": [2, 4, ...],
  "claim_required_items": [1, 2, 3, 4, 5],
  "priority": {"3": "high", "35": "medium", ...},
  "reasons": {"3": ["长度比异常", "术语译法可能偏移"], ...},
  "sampled_normal_paragraphs": [10, 20, 30, ...],
  "stats": {"total_paragraphs": 67, "risk_count": 12, ...}
}
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Optional

import claim_mark  # 权项标记的唯一实现（与 runner.py 共用）
import para_mark  # 段号标记的唯一实现（与 runner.py 共用）


# ── 常量 ────────────────────────────────────────────────────────

# 高频日文句式 / 中文错误模式
PATTERNS = {'EN01': {'ja': '(?ai:(?<!\\w)(?:comprising|consisting\\s+(?:essentially\\s+)?of)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：开放/封闭列举；comprising 开放式；consisting of 封闭式；essentially 的例外边界不可丢。', 'priority': 'medium'}, 'EN02': {'ja': '(?ai:(?<!\\w)at\\s+least(?:\\s+one)?(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：最低数量；at least one/至少一个，不是仅一个；保留数量下限。', 'priority': 'medium'}, 'EN03': {'ja': '(?ai:(?<!\\w)(?:one\\s+or\\s+more|a\\s+plurality\\s+of)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：单复数选择；one or more 可为一个或多个，plurality 不可误成单个。', 'priority': 'medium'}, 'EN04': {'ja': '(?ai:(?<!\\w)(?:not|without|neither|nor|no)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：否定范围；not/without 的否定对象及与并列的作用域须回原文判断。', 'priority': 'medium'}, 'EN05': {'ja': '(?ai:(?<!\\w)(?:unless|except|if|only\\s+if|provided\\s+that)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：条件例外；unless/except 是条件或例外，不能无条件化；if 与 only if 方向不同。', 'priority': 'medium'}, 'EN06': {'ja': '(?ai:(?<!\\w)(?:wherein|whereby|which|that)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：限定从句；wherein/which/that 的修饰对象、限定性与结果关系不可移位。', 'priority': 'medium'}, 'EN07': {'ja': '(?ai:(?<!\\w)(?:said|the\\s+aforementioned|aforementioned)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：明确回指；said/the aforementioned 回溯实际引入对象；不得预设添加所述。', 'priority': 'medium'}, 'EN08': {'ja': '(?ai:(?<!\\w)the(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：定冠词；the 是定冠词：按上下文区分泛指、已知对象和回指，不能一律译为所述。', 'priority': 'medium'}, 'EN09': {'ja': '(?ai:(?<!\\w)(?:each|every|respectively)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：逐一分配；each/every 的分配范围和 respectively 的一一对应不可遗漏。', 'priority': 'medium'}, 'EN10': {'ja': '(?ai:(?<!\\w)(?:any|either|both)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：任意范围；any/either/both 的任意、任选或二者含义依上下文，不可偷换量词。', 'priority': 'medium'}, 'EN11': {'ja': '(?ai:(?<!\\w)(?:and/or|or|and)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：逻辑并列；and/or/and/or of lists 检查集合、任选与并存关系；不机械判排他。', 'priority': 'medium'}, 'EN12': {'ja': '(?ai:(?<!\\w)(?:of|with|by|between|from|to|adjacent\\s+to)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：前后置修饰；of/with/by、分词和介词链核查最近名词、主干及多个候选修饰对象。', 'priority': 'medium'}, 'EN13': {'ja': '(?ai:(?<!\\w)(?:configured\\s+to|adapted\\s+to|capable\\s+of|substantially|about|before|after|while)(?!\\w))', 'bad_zh': '[\\s\\S]', 'reason': '候选仅提示非结论：功能程度时序；configured to 的功能限定、about/substantially 的程度、before/after/while 的时序不可强化弱化。', 'priority': 'medium'}, '重复片段': {'ja': '', 'bad_zh': '(\\S{2,})\\s*\\1', 'reason': '译文存在明显重复片段；候选仅提示', 'priority': 'high'}}

# 数字/附图标记模式
RE_NUMBER_MARK = re.compile(r'[0-9０-９]{1,3}(?:[-－][0-9０-９]{1,3})?')
RE_PARAGRAPH = re.compile(r'【(\d+)】')


# ── 工具函数 ────────────────────────────────────────────────────

def load_terminology(path: Optional[str]) -> dict:
    """加载内部术语表，返回 {日文: 中文}"""
    terms = {}
    if not path:
        return terms
    p = Path(path)
    if not p.exists():
        return terms

    text = p.read_text(encoding='utf-8')
    in_table = False
    header = None
    for line in text.splitlines():
        if '|' in line and ('原文' in line or '日文' in line):
            in_table = True
            header = [c.strip() for c in line.split('|') if c.strip()]
            continue
        if in_table and line.strip().startswith('|'):
            cells = [c.strip() for c in line.split('|')]
            cells = [c for c in cells if c]
            if not cells or all(c in '-:' for c in cells[0]):
                continue
            if header and len(cells) >= 2:
                ja = cells[0]
                zh = cells[1] if len(cells) > 1 else ''
                if ja and ja not in ('原文', '日文'):
                    terms[ja] = zh
    return terms


def split_paragraphs(text: str) -> list[tuple[int, str]]:
    """按段号切段，返回 [(段号, 含段号的段全文)]。统一走 scripts/para_mark.py。

    原实现会把「第一个段号之前的内容」也当成段号 0 的一段；现按唯一实现处理，
    标题/前言区归 preamble，不再混进风险段（标题不是风险段，混进来只是噪声）。
    """
    return para_mark.parse(text, autonumber=True).units



def extract_numbers(text: str) -> set[str]:
    """提取文本中的数字/附图标记，并归一化为半角"""
    nums = set(RE_NUMBER_MARK.findall(text))
    normalized = set()
    for n in nums:
        # 全角数字和全角连字符归一化
        trans = str.maketrans('０１２３４５６７８９', '0123456789')
        n = n.translate(trans)
        n = n.replace('－', '-')
        normalized.add(n)
    return normalized


def length_ratio(src: str, trans: str) -> float:
    """计算译文/原文长度比"""
    src_len = len(src.strip())
    trans_len = len(trans.strip())
    if src_len == 0:
        return 999.0
    return trans_len / src_len


def check_repeated_fragment(text: str, min_len: int = 4) -> list[str]:
    """检测相邻重复片段，如 '水密地抵接水密地抵接'"""
    found = []
    # 匹配 4 字以上连续重复，且排除纯数字/编号类重复
    pattern = re.compile(r'(\S{' + str(min_len) + r',})(\s*\1)+')
    for m in pattern.finditer(text):
        frag = m.group(1)
        # 排除纯数字、编号、短标点片段
        if re.match(r'^[0-9\-－、，\.]+$', frag):
            continue
        # 排除只包含 1-2 个汉字的短重复
        if len(re.sub(r'[^\u4e00-\u9fff]', '', frag)) <= 1:
            continue
        if frag not in found:
            found.append(frag)
    return found


def detect_risk_paragraphs(src_paras: list, trans_paras: list, terminology: dict) -> dict:
    """检测说明书风险段落"""
    risks = {}  # para_no -> set(reasons)
    priorities = {}

    # 建立段落号 -> 内容映射
    src_map = {no: text for no, text in src_paras}
    trans_map = {no: text for no, text in trans_paras}
    all_nos = sorted(set(src_map.keys()) | set(trans_map.keys()))

    for no in all_nos:
        src_text = src_map.get(no, '')
        trans_text = trans_map.get(no, '')
        reasons = []
        priority = 'low'

        # 1. 长度异常
        ratio = length_ratio(src_text, trans_text)
        if ratio < 0.5 or ratio > 2.0:
            reasons.append(f'段落长度比异常（{ratio:.2f}）')
            priority = 'high'
        elif ratio < 0.7 or ratio > 1.5:
            reasons.append(f'段落长度比可疑（{ratio:.2f}）')
            priority = max_priority(priority, 'medium')

        # 2. 数字标记差异
        src_nums = extract_numbers(src_text)
        trans_nums = extract_numbers(trans_text)
        # 忽略全角半角差异后比较
        src_nums_norm = {n.translate(str.maketrans('０１２３４５６７８９', '0123456789')) for n in src_nums}
        trans_nums_norm = {n.translate(str.maketrans('０１２３４５６７８９', '0123456789')) for n in trans_nums}
        missing = src_nums_norm - trans_nums_norm
        if missing and len(src_nums_norm) > 0:
            # 只报缺失较多的情况，避免噪声
            if len(missing) >= max(1, len(src_nums_norm) * 0.3):
                reasons.append(f'附图标记/编号可能缺失：{list(missing)[:3]}')
                priority = max_priority(priority, 'high')

        # 3. 重复片段
        repeats = check_repeated_fragment(trans_text)
        if repeats:
            reasons.append(f'译文疑似重复：{repeats[0]}...')
            priority = 'high'

        # 4. 术语译法冲突（简单匹配）
        # 仅当术语在术语表中有明确标准译法且译文明显未使用任何候选译法时才标记
        for ja, zh in terminology.items():
            if ja in src_text:
                zh_alternatives = [z.strip() for z in re.split(r'[/｜/]', zh) if z.strip()]
                # 只要出现任一候选译法，就不报
                if zh_alternatives and not any(z in trans_text for z in zh_alternatives):
                    # 过滤：如果术语在原文只是作为更长词的一部分（如「貫通」在「貫通孔」中），
                    # 且译文也有对应长词，则可能是子串误报，跳过
                    if len(ja) <= 2 and not re.search(rf'(?<!\w){re.escape(ja)}(?!\w)', src_text):
                        continue
                    reasons.append(f'术语「{ja}」译文未出现标准译法「{zh}」')
                    priority = max_priority(priority, 'low')

        # 5. 高频句式错误模式
        for rule_name, rule in PATTERNS.items():
            if rule['ja'] and re.search(rule['ja'], src_text):
                if re.search(rule['bad_zh'], trans_text):
                    reasons.append(rule['reason'])
                    priority = max_priority(priority, rule['priority'])
            elif not rule['ja'] and re.search(rule['bad_zh'], trans_text):
                reasons.append(rule['reason'])
                priority = max_priority(priority, rule['priority'])

        if reasons:
            risks[no] = reasons
            priorities[no] = priority

    return risks, priorities


def max_priority(a: str, b: str) -> str:
    order = {'high': 3, 'medium': 2, 'low': 1}
    return a if order.get(a, 0) >= order.get(b, 0) else b


def sample_normal_paragraphs(all_paras: list, risk_nos: set, sample_ratio: float = 0.15, min_count: int = 5) -> list:
    """从非风险段落中抽样，确保 A agent 仍能覆盖全文"""
    non_risk = [no for no, _ in all_paras if no not in risk_nos and no > 0]
    if not non_risk:
        return []
    count = max(min_count, int(len(non_risk) * sample_ratio))
    # 均匀抽样
    step = max(1, len(non_risk) // count)
    sampled = []
    for i in range(0, len(non_risk), step):
        sampled.append(non_risk[i])
        if len(sampled) >= count:
            break
    return sampled


def detect_claim_risks(src_claims: str, trans_claims: str) -> tuple[dict, dict, list[int]]:
    """检测权利要求风险项，同时返回全部权利要求编号"""
    # 简单按行或按权利要求编号拆分
    risks = {}
    priorities = {}

    # 尝试识别权利要求编号：
    # 日文：【請求項１】【請求項1】
    # 中文：【权利要求1】、1.、1．、1 、1、
    def split_claims(text: str) -> list[tuple[int, str]]:
        """标记识别统一走 scripts/claim_mark.py（与 runner 及各脚本共用一份口径）。

        原先此处自带一份正则，且用「行首数字 + 空格/逗号就算权项」的松口径，
        与 runner 侧不一致——脚本按权项号产出的候选在报告里找不到对应权项文本。
        """
        return claim_mark.split_claims_list(text, keep_mark=True)

    src_items = split_claims(src_claims)
    trans_items = split_claims(trans_claims)
    src_map = {no: text for no, text in src_items}
    trans_map = {no: text for no, text in trans_items}
    all_nos = sorted(set(src_map.keys()) | set(trans_map.keys()))
    all_claim_numbers = list(all_nos)

    for no in all_nos:
        src_text = src_map.get(no, '')
        trans_text = trans_map.get(no, '')
        reasons = []
        priority = 'low'

        ratio = length_ratio(src_text, trans_text)
        if ratio < 0.5 or ratio > 2.0:
            reasons.append(f'权利要求长度比异常（{ratio:.2f}）')
            priority = 'high'

        # 权利要求中的「及び/または」对应「及/或」是常见错误点
        # 仅当日文是并列关系（及び）且译文只译为"或"时才标记；
        # 若日文本身是选择关系（または/又は），则允许译文用"或"
        if re.search(r'(?ai:(?<!\w)and(?!\w))', src_text) and not re.search(r'(?ai:(?<!\w)or(?!\w))', src_text):
            if '或' in trans_text and '及' not in trans_text:
                reasons.append('英文并列 and 在译文中可能仅作或；候选仅提示，需回原文确认并列范围')
                priority = max_priority(priority, 'high')

        # 保护范围词检查
        if re.search(r'(?ai:(?<!\w)(?:at\s+least|at\s+most|not\s+less\s+than|not\s+more\s+than|within)(?!\w))', src_text):
            if not re.search(r'至少|以上|以下|以内', trans_text):
                reasons.append('数量限定词可能漏译')
                priority = max_priority(priority, 'high')

        # 数字标记差异
        src_nums = extract_numbers(src_text)
        trans_nums = extract_numbers(trans_text)
        src_nums_norm = {n.translate(str.maketrans('０１２３４５６７８９', '0123456789')) for n in src_nums}
        trans_nums_norm = {n.translate(str.maketrans('０１２３４５６７８９', '0123456789')) for n in trans_nums}
        missing = src_nums_norm - trans_nums_norm
        if missing:
            reasons.append(f'附图标记/编号可能缺失：{list(missing)[:3]}')
            priority = max_priority(priority, 'high')

        if reasons:
            risks[no] = reasons
            priorities[no] = priority

    return risks, priorities, all_claim_numbers


def main():
    parser = argparse.ArgumentParser(description='风险段落预选器')
    parser.add_argument('--src', required=True, help='日文原文 .txt')
    parser.add_argument('--trans', required=True, help='中文译文 .txt')
    parser.add_argument('--terminology', default=None, help='内部术语表 .md')
    parser.add_argument('--scope', default='full', choices=['spec', 'claim', 'full'])
    parser.add_argument('--sample-ratio', type=float, default=0.15,
                        help='非风险段落抽样比例（默认 0.15）')
    parser.add_argument('--min-samples', type=int, default=5,
                        help='非风险段落最小抽样数')
    parser.add_argument('-o', '--output', required=True, help='输出 JSON 路径')
    args = parser.parse_args()

    src_path = Path(args.src)
    trans_path = Path(args.trans)
    if not src_path.exists() or not trans_path.exists():
        print('错误：原文或译文文件不存在', file=sys.stderr)
        sys.exit(1)

    src_text = src_path.read_text(encoding='utf-8')
    trans_text = trans_path.read_text(encoding='utf-8')
    terminology = load_terminology(args.terminology)

    result = {
        'spec_risk_paragraphs': [],
        'claim_risk_items': [],
        'claim_required_items': [],   # 权利要求必须全文审阅的项（全部权利要求编号）
        'priority': {},
        'reasons': {},
        'sampled_normal_paragraphs': [],
        'stats': {},
    }

    # 分割说明书和权利要求（标题行识别统一走 claim_mark）
    def split_spec_claims(text: str) -> tuple[str, str]:
        return claim_mark.split_spec_claims(text)

    src_spec, src_claims = split_spec_claims(src_text)
    trans_spec, trans_claims = split_spec_claims(trans_text)

    # 说明书风险
    if args.scope in ('spec', 'full'):
        src_paras = split_paragraphs(src_spec)
        trans_paras = split_paragraphs(trans_spec)
        spec_risks, spec_priorities = detect_risk_paragraphs(src_paras, trans_paras, terminology)
        risk_nos = set(spec_risks.keys())
        sampled = sample_normal_paragraphs(src_paras, risk_nos, args.sample_ratio, args.min_samples)

        result['spec_risk_paragraphs'] = sorted(risk_nos)
        result['sampled_normal_paragraphs'] = sampled
        for no, reasons in spec_risks.items():
            result['reasons'][str(no)] = reasons
            result['priority'][str(no)] = spec_priorities.get(no, 'medium')

    # 权利要求风险
    # 权利要求书必须全文审阅：claim_required_items 包含全部权利要求编号，
    # A2 agent 必须完整读取，不得抽样跳过。
    if args.scope in ('claim', 'full'):
        claim_risks, claim_priorities, all_claim_numbers = detect_claim_risks(src_claims, trans_claims)
        result['claim_risk_items'] = sorted(claim_risks.keys())
        result['claim_required_items'] = sorted(all_claim_numbers)
        for no, reasons in claim_risks.items():
            key = f'claim_{no}'
            result['reasons'][key] = reasons
            result['priority'][key] = claim_priorities.get(no, 'medium')

    result['stats'] = {
        'total_src_chars': len(src_text),
        'total_trans_chars': len(trans_text),
        'spec_risk_count': len(result['spec_risk_paragraphs']),
        'claim_risk_count': len(result['claim_risk_items']),
        'claim_required_count': len(result['claim_required_items']),
        'sampled_normal_count': len(result['sampled_normal_paragraphs']),
    }

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f'✓ 风险段落预选完成: {args.output}')
    print(f'  说明书风险段落: {result["stats"]["spec_risk_count"]}')
    print(f'  权利要求风险项: {result["stats"]["claim_risk_count"]}')
    print(f'  权利要求强制全文项: {result["stats"]["claim_required_count"]}')
    print(f'  抽样正常段落: {result["stats"]["sampled_normal_count"]}')


if __name__ == '__main__':
    main()
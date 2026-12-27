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
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError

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
import pattern_rules
import textnorm

PATTERNS = {r['name']: r for r in pattern_rules.RULES}

# 数字/附图标记模式
RE_NUMBER_MARK = re.compile(r'[0-9０-９]{1,3}(?:[-－][0-9０-９]{1,3})?')
RE_PARAGRAPH = re.compile(r'【(\d+)】')


# ── 工具函数 ────────────────────────────────────────────────────

# v4.1.0：术语表里「没有译法」的条目（自动提取后未经确认，译法栏为 —/待补充）不得当作
# 「标准译法」参与判定。否则凡含这些词的段落都会被标成「译文未使用标准译法」——
# 233853 实测：627 条里 365 条（58%）无译法，导致 170 段中 153 段被误列为 low 风险。
_PLACEHOLDER_ZH = {'', '—', '–', '－', '-', '‐', '…', '...', '⋯', '?', '？',
                   '待补充', '待确认', '待定', 'n/a', 'N/A', 'NA'}


def usable_zh(zh: str) -> bool:
    """译法是否可用（非空、非占位符）。"""
    z = (zh or '').strip()
    z = z.strip('（）()[]【】「」')
    return z not in _PLACEHOLDER_ZH and not z.startswith('待')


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
    _dropped: list[str] = []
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
                if ja and ja not in ('原文', '日文') and usable_zh(zh):
                    terms[ja] = zh
                elif ja and not usable_zh(zh):
                    _dropped.append(ja)
    if _dropped:
        print(f'[INFO] 术语表 {len(_dropped)} 条无译法（—/待补充），已排除出风险判定：'
              f'{_dropped[:3]}…', file=sys.stderr)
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
        trans = textnorm.FW_DIGITS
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
    """检测说明书风险段落（内容级信号）

    v4.1.1 变更：**术语译法不再参与风险判定**。理由（233853 实测，逐条核过实际译法）：
    原第 ④ 条把「译文未出现表定译法」当作风险，170 段里 153 段因此入选；但把 7 组术语
    的实际用法数出来后发现——译文自身**高度统一**，与表不符的是**表**：

        ブロック矢印 33 处 → 译文全作「块箭头」（表定「块状箭头」）
        軸方向 19 处 → 全作「轴方向」（表定「轴向」）
        断面図 26 处 → 全作「剖视图」（表定「剖面图」）
        固定子  4 处 → 全作「固定件」（表定「定子」）

    而这张表是自动提取、58% 连译法都没有的候选表，没有资格当基准。故第 ④ 条
    整体改判为「不判对错」：只产出 `terminology_check` 对照表，把表定译法、原文出现
    次数、表定译法在译文中的命中次数、首次出现段落与该段译文片段并列出来，供人/A2 判断。
    """
    risks = {}  # para_no -> set(reasons)
    priorities = {}

    src_map = {no: text for no, text in src_paras}
    trans_map = {no: text for no, text in trans_paras}
    all_nos = sorted(set(src_map) | set(trans_map))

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

        # 2. 数字标记差异（**粗筛**：集合差 + 30% 阈值，只用来选段）
        #    权威判定在 deterministic_checks.num_parity（多重集对账，含次数）；
        #    v4.4.8 试过直接调它，171 段全被标红——判定级检查不能当筛选器用，故保留本处粗筛并注明分工。
        src_nums = textnorm.number_set(src_text, mark=True)
        trans_nums = textnorm.number_set(trans_text, mark=True)
        missing = src_nums - trans_nums
        if missing and len(src_nums) > 0 and len(missing) >= max(1, len(src_nums) * 0.3):
            reasons.append(f'附图标记/编号可能缺失：{sorted(missing)[:3]}')
            priority = max_priority(priority, 'high')

        # 3. 重复片段
        repeats = check_repeated_fragment(trans_text)
        if repeats:
            reasons.append(f'译文疑似重复：{repeats[0]}...')
            priority = 'high'

        # 4. 术语译法：v4.4.6 起完全不参与本脚本（已由 check_terms.py 统一处理）。
        #    原第 ④ 条只把命中情况塞进 _miss_hit 供 terminology_check 用，不生成 reasons；
        #    terminology_check 删除后该循环成为纯开销（O(术语数 × 段落数)），一并删除。

        # 5. 句式风险：与 pre_scan 共用 pattern_rules，只保留 risk（偏离）这一档
        for rule in PATTERNS.values():
            if pattern_rules.verdict(rule, src_text, trans_text) == 'risk':
                reasons.append(rule['note'])
                priority = max_priority(priority, rule['priority'])
        # 5b. 译文重复片段（原先在 PATTERNS 里单列，规则描述缺失 ja；改走共享实现）
        _rep = pattern_rules.repeated_fragment(trans_text, min_len=2)
        if _rep:
            reasons.append(f'译文疑似重复：{_rep[:12]}...')
            priority = max_priority(priority, 'high')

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


def build_terminology_check(terminology: dict, src_text: str, trans_text: str,
                            src_map: dict, trans_map: dict, cap: int = 80) -> dict:
    """术语口径对照表（v4.1.1）——**只列事实，不判对错**。

    每行：术语 / 表定译法 / 原文出现次数 / 表定译法在译文中命中次数 /
          首次出现段号 / 该段译文片段（供人看实际怎么写）。

    为什么要这张表而不是「术语偏离风险」：233853 实测证明，自动提取的候选表与
    实际译文不符是常态（表定「块状箭头」、译文 33 处全作「块箭头」；表定「轴向」、
    译文 19 处全作「轴方向」）。译文自身统一，错的是表 —— 这种差异不能判成译文缺陷，
    但也确实是「口径待统一」的信息，故保留为人工/A2 可查的对照表。
    """
    rows = []
    for ja, zh in terminology.items():
        n_src = src_text.count(ja)
        if n_src <= 0:
            continue
        variants = [z.strip() for z in re.split(r'[|｜/／]', zh) if z.strip()]
        hits = {z: trans_text.count(z) for z in variants}
        # 首次出现要在**原文**里找（译文是中文，当然不含日文术语），再取同段译文做片段
        first = next((no for no, t in sorted(src_map.items()) if ja in t), None)
        snippet = (trans_map.get(first, '') or '').strip().replace('\n', ' ')[:70] if first else ''
        rows.append({
            'term_ja': ja,
            'zh_table': zh,
            'src_count': n_src,
            'table_hit': sum(hits.values()),
            'hit_detail': {k: v for k, v in hits.items() if v},
            'first_para': first,
            'trans_snippet': snippet,
            'status': '表定译法未命中' if sum(hits.values()) == 0 else '命中',
        })
    rows.sort(key=lambda r: (-r['src_count'], r['term_ja']))
    miss = [r for r in rows if r['status'] == '表定译法未命中']
    hit = [r for r in rows if r['status'] != '表定译法未命中']
    # 截断时先保「未命中」——那才是需要看的；命中的只作背景
    shown = (miss + hit)[:cap]
    return {
        'note': '术语口径对照：只列「表定译法 vs 译文实际命中」，不判对错。'
                '表定译法未命中时，请读 trans_snippet 看译文实际写法，再决定是改译文还是改表。',
        'terms_checked': len(rows),
        'table_miss': len(miss),
        'truncated': max(0, len(rows) - len(shown)),
        'rows': shown,
    }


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
        if re.search(r'及び', src_text) and not re.search(r'または|又は', src_text):
            if '或' in trans_text and '及' not in trans_text:
                reasons.append('日文并列关系「及び」在译文中可能仅译为"或"，需确认是否为选择关系')
                priority = max_priority(priority, 'high')

        # 保护范围词检查
        if re.search(r'少なくとも|以上|以下|以内', src_text):
            if not re.search(r'至少|以上|以下|以内', trans_text):
                reasons.append('数量限定词可能漏译')
                priority = max_priority(priority, 'high')

        # 数字标记差异
        src_nums = extract_numbers(src_text)
        trans_nums = extract_numbers(trans_text)
        src_nums_norm = {n.translate(textnorm.FW_DIGITS) for n in src_nums}
        trans_nums_norm = {n.translate(textnorm.FW_DIGITS) for n in trans_nums}
        missing = src_nums_norm - trans_nums_norm
        if missing:
            reasons.append(f'附图标记/编号可能缺失：{sorted(missing)[:3]}')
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
    parser.add_argument('--scope', default='full', choices=['spec', 'claim', 'claims', 'full'], type=lambda s: ('claims' if s == 'claim' else s))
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
    # 纯权项文件（无「特許請求の範囲」标题行）：整份即权利要求
    if args.scope == 'claims' and not src_claims.strip():
        src_claims = src_text
    if args.scope == 'claims' and not trans_claims.strip():
        trans_claims = trans_text

    # 说明书风险
    if args.scope in ('spec', 'full'):
        src_paras = split_paragraphs(src_spec)
        trans_paras = split_paragraphs(trans_spec)
        spec_risks, spec_priorities = detect_risk_paragraphs(
            src_paras, trans_paras, terminology)
        risk_nos = set(spec_risks.keys())
        sampled = sample_normal_paragraphs(src_paras, risk_nos, args.sample_ratio, args.min_samples)

        result['spec_risk_paragraphs'] = sorted(risk_nos)
        result['sampled_normal_paragraphs'] = sampled
        for no, reasons in spec_risks.items():
            result['reasons'][str(no)] = reasons
            result['priority'][str(no)] = spec_priorities.get(no, 'medium')
        # v4.4.6：术语口径对照已并入 check_terms.py（本脚本不再产出 terminology_check）

    # 权利要求风险
    # 权利要求书必须全文审阅：claim_required_items 包含全部权利要求编号，
    # A2 agent 必须完整读取，不得抽样跳过。
    if args.scope in ('claims', 'full'):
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
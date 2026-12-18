#!/usr/bin/env python3
"""
generate_briefing.py — 将预扫描结果压缩为精简 briefing 文件，供 A2/B agent 使用。

输入：_pre_scan.csv + _term_count_mismatch.csv + _risk_segments.json + 原文/译文文本
输出：_briefing_spec.md + _briefing_claims.md

Briefing 结构（说明书）：
  ① 统计概览
  ② 术语频次不匹配汇总（术语、次数、段落号，无完整句子）
  ③ 预扫描风险项（按段落分组）
  ④ 风险段落列表（段落号 + priority + 原因，无文本）
  ⑤ 涉及段落原文/译文对照（②③④ 的并集，每段只出现一次）
"""

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path


def parse_paragraphs(text: str) -> dict[int, str]:
    """从文本中提取 【NNNN】 段落，返回 {0indexed_para_no: content}"""
    paragraphs = {}
    # Match 【NNNN】 at start of line or after whitespace
    pattern = re.compile(r'【(\d{4})】\s*(.*?)(?=【\d{4}】|\Z)', re.DOTALL)
    for m in pattern.finditer(text):
        para_num = int(m.group(1))  # 1-based
        content = m.group(0).strip()
        paragraphs[para_num - 1] = content  # store as 0-indexed
    return paragraphs


def auto_number_paragraphs(text: str, expected_count: int) -> dict[int, str]:
    """当译文无【NNNN】段号标记时，自动分割并分配段号。

    策略（按优先级）：
    1. 换页符 \\x0c 拆分（.doc 文件经 textutil 转换后常见）
    2. 连续空行拆分
    3. 按字符数比例均分 + 句边界调整

    返回 {0_indexed_para_no: content}，与 parse_paragraphs() 接口兼容。
    """
    if expected_count <= 0:
        return {}

    # 预处理：去除 .doc textutil 转换产生的 CJK 字符间空格
    text = re.sub(r'(?<=[\u4e00-\u9fff])\s(?=[\u4e00-\u9fff])', '', text)
    text = re.sub(r'(?<=[\u3000-\u303f])\s(?=[\u4e00-\u9fff])', '', text)

    def _assign(parts: list[str], n: int) -> dict[int, str]:
        """将 parts 映射到 n 个段落槽位。parts 多于 n 时合并尾部，少于 n 时后续留空。"""
        result = {}
        if len(parts) >= n:
            for i in range(n - 1):
                result[i] = parts[i].strip()
            result[n - 1] = ' '.join(p.strip() for p in parts[n - 1:])
        else:
            for i, part in enumerate(parts):
                result[i] = part.strip()
        return result

    # Strategy 1: 换页符拆分
    parts = [p.strip() for p in text.split('\x0c') if p.strip()]
    if len(parts) >= 2:
        return _assign(parts, expected_count)

    # Strategy 2: 连续空行拆分（至少达到预期段落数的 40% 才使用，章节级太粗）
    parts = [p.strip() for p in re.split(r'\n\s*\n', text) if p.strip()]
    if len(parts) >= max(10, expected_count * 0.4):
        return _assign(parts, expected_count)

    # Strategy 3: 按字符比例均分 + 句边界调整
    total = len(text)
    paragraphs = {}
    for i in range(expected_count):
        start = int(i * total / expected_count)
        end = int((i + 1) * total / expected_count) if i < expected_count - 1 else total

        # 向前收缩到最近的句边界（回溯最多 40 字符）
        if i > 0 and start > 0:
            for j in range(min(40, start)):
                if text[start - 1 - j] in '。！？\n':
                    start = start - j
                    break

        chunk = text[start:end].strip()
        if chunk:
            paragraphs[i] = chunk
    return paragraphs


def parse_claims(text: str) -> dict[int, str]:
    """从权利要求文本中提取各条，返回 {claim_no: content}"""
    claims = {}
    # Match 【請求項N】/【権利要求N】/【权利要求N】/【N】 或 N、 pattern（支持日文纯数字方括号权项号）
    # 兼容半角方括号 [請求項N]/[权利要求N]/[技术方案N]/[技術方案N] 等译文变体
    label = r'(?:請求項|権利要求|权利要求|權利要求|技术方案|技術方案)?'
    open_b = r'(?:【|\[)'
    close_b = r'(?:】|\])'
    pattern = re.compile(
        rf'{open_b}{label}([0-9０-９]+){close_b}\s*(.*?)(?={open_b}{label}[0-9０-９]+{close_b}|\Z)',
        re.DOTALL,
    )
    for m in pattern.finditer(text):
        claim_no = int(m.group(1).translate(str.maketrans('０１２３４５６７８９', '0123456789')))
        claims[claim_no] = m.group(0).strip()
    return claims


def auto_number_claims(text: str, expected_count: int) -> dict[int, str]:
    """当译文权利要求无【請求項N】标记时，按 N、 或 N. 模式分割。

    支持格式：
    - 1、xxx 2、xxx ...
    - 1. xxx 2. xxx ...
    - 1) xxx 2) xxx ...

    返回 {claim_no: content}，与 parse_claims() 接口兼容。
    """
    if expected_count <= 0:
        return {}

    # 预处理 CJK 空格
    text = re.sub(r'(?<=[\u4e00-\u9fff])\s(?=[\u4e00-\u9fff])', '', text)

    claims = {}

    # 匹配 1、 或 1. 或 1） 开头（支持最多 3 位数字）
    pattern = re.compile(
        r'(?:^|\n)\s*(\d{1,3})\s*[、.．)）]\s*(.*?)(?=\n\s*\d{1,3}\s*[、.．)）]|\Z)',
        re.DOTALL,
    )
    for m in pattern.finditer(text):
        claim_no = int(m.group(1))
        claims[claim_no] = m.group(2).strip()

    return claims


def load_pre_scan(path: str) -> list[dict]:
    with open(path, encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def load_term_count(path: str) -> list[dict]:
    with open(path, encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def load_risk_segments(path: str) -> dict:
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def merge_term_mismatches(rows: list[dict], scope: str = 'spec') -> list[dict]:
    """按 (term_ja, term_zh, diff_type) 合并术语频次不匹配项。
    返回合并后的列表，每项包含：term_ja, term_zh, diff_type, count, paragraphs, sample_note
    """
    groups = defaultdict(lambda: {'count': 0, 'paragraphs': set(), 'notes': set()})

    for r in rows:
        if r.get('status') != 'risk':
            continue
        key = (r['term_ja'], r['term_zh'], r['diff_type'])
        g = groups[key]
        g['count'] += 1
        para = r.get('paragraph', '')
        if para:
            g['paragraphs'].add(para)
        note = r.get('note', '')
        if note:
            g['notes'].add(note)

    merged = []
    for (ja, zh, diff), g in sorted(groups.items(), key=lambda x: -x[1]['count']):
        paras = sorted(g['paragraphs'], key=lambda x: int(x) if x.isdigit() else 0)
        merged.append({
            'term_ja': ja,
            'term_zh': zh,
            'diff_type': diff,
            'count': g['count'],
            'paragraphs': paras,
            'note': '; '.join(sorted(g['notes']))[:200],
        })
    return merged


def group_prescan_by_paragraph(rows: list[dict]) -> dict[str, list[dict]]:
    """按段落号分组预扫描风险项"""
    by_para = defaultdict(list)
    for r in rows:
        if r.get('status') != 'risk':
            continue
        loc = r.get('location', 'unknown')
        # Extract paragraph number from location
        para_match = re.search(r'【(\d{4})】', loc)
        if para_match:
            para_key = f"【{para_match.group(1)}】"
        elif loc.isdigit():
            para_key = f"【{int(loc):04d}】"
        else:
            para_key = loc[:30]
        by_para[para_key].append({
            'type': r.get('type', ''),
            'ja_pattern': r.get('ja_pattern', ''),
            'note': r.get('note', '')[:150],
        })
    return dict(by_para)


def format_term_mismatch_table(merged: list[dict]) -> str:
    """生成术语频次不匹配汇总表。保留全部条目，不截断。
    每条只保留：术语、译法、差异类型、次数、段落号。不嵌入完整句子。
    """
    if not merged:
        return "（无术语频次不匹配项）\n"
    lines = [
        "| 术语(日) | 译法 | 差异类型 | 次数 | 涉及段落 |",
        "|---------|------|---------|------|---------|",
    ]
    for m in merged:
        paras = ' '.join(m['paragraphs'][:8])
        if len(m['paragraphs']) > 8:
            paras += f" ...共{len(m['paragraphs'])}段"
        zh = m['term_zh'][:50] + ('...' if len(m['term_zh']) > 50 else '')
        lines.append(f"| {m['term_ja']} | {zh} | {m['diff_type']} | {m['count']} | {paras} |")
    return '\n'.join(lines) + '\n'


def format_prescan_table(by_para: dict[str, list[dict]]) -> str:
    """生成预扫描风险项按段落汇总表"""
    if not by_para:
        return "（无预扫描风险项）\n"
    lines = [
        "| 段落 | 类型 | 术语/句式 | 说明 |",
        "|------|------|----------|------|",
    ]
    for para in sorted(by_para.keys()):
        items = by_para[para]
        # Merge multiple items in same paragraph
        terms = '; '.join(f"{i['ja_pattern'][:20]}" for i in items[:5])
        if len(items) > 5:
            terms += f" ...共{len(items)}项"
        types = ','.join(sorted(set(i['type'] for i in items)))
        notes = '; '.join(i['note'][:40] for i in items[:3])
        if len(items) > 3:
            notes += '...'
        lines.append(f"| {para} | {types} | {terms} | {notes} |")
    return '\n'.join(lines) + '\n'


def format_risk_paragraph_list(
    risk_paras: list[int],
    priority: dict[str, str],
    reasons: dict[str, list[str]],
) -> str:
    """生成风险段落列表（仅段落号 + priority + 原因，不嵌入文本）。"""
    if not risk_paras:
        return "（无风险段落）\n"

    def sort_key(p):
        pri = priority.get(str(p), 'low')
        return {'high': 0, 'medium': 1, 'low': 2}.get(pri, 3)

    lines = [
        "| 段落 | 优先级 | 触发原因 |",
        "|------|--------|---------|",
    ]
    for p in sorted(risk_paras, key=sort_key):
        pri = priority.get(str(p), 'low')
        para_label = f"【{p:04d}】"   # v3.2.6 移植: risk_paras 为 1-based 真实段落号，不再 +1
        r = reasons.get(str(p), [])
        # Deduplicate and compact reasons
        # Multiple "术语「X」译文未出现标准译法" → merge into one line
        term_reasons = [x for x in r if x.startswith('术语「')]
        other_reasons = [x for x in r if not x.startswith('术语「')]
        compact = other_reasons[:2]  # Keep top 2 non-term reasons
        if term_reasons:
            compact.append(f'术语译法冲突×{len(term_reasons)}项')
        reason_str = '; '.join(compact)
        if len(reason_str) > 120:
            reason_str = reason_str[:120] + '...'
        lines.append(f"| {para_label} | {pri} | {reason_str} |")

    return '\n'.join(lines) + '\n'


def format_paragraph_texts(
    para_set: set[int],
    priority: dict[str, str],
    src_paragraphs: dict[int, str],
    trans_paragraphs: dict[int, str],
) -> str:
    """生成涉及段落的原文/译文对照。每段只出现一次，按段落号排序。"""
    if not para_set:
        return "（无涉及段落）\n"

    lines = []
    for p in sorted(para_set):
        pri = priority.get(str(p), '')
        para_label = f"【{p+1:04d}】"
        pri_tag = f" (priority: {pri})" if pri else ""
        src = src_paragraphs.get(p, '（原文缺失）')
        trans = trans_paragraphs.get(p, '（译文缺失）')
        if len(src) > 500:
            src = src[:500] + '...'
        if len(trans) > 500:
            trans = trans[:500] + '...'
        lines.append(f"#### {para_label}{pri_tag}")
        lines.append(f"**原文**: {src}\n")
        lines.append(f"**译文**: {trans}\n")

    return '\n'.join(lines) + '\n'


def generate_spec_briefing(
    pre_scan_rows: list[dict],
    term_count_rows: list[dict],
    risk_data: dict,
    src_text: str,
    trans_text: str,
) -> str:
    """生成说明书 briefing。①-④ 纯索引，⑤ 统一存放涉及段落的原文/译文。"""
    src_paragraphs = parse_paragraphs(src_text)
    trans_paragraphs = parse_paragraphs(trans_text)

    # Bug 2 fix: 译文无段号时自动分配（.doc 经 textutil 转换后丢失 【00XX】 标记）
    if not trans_paragraphs and src_paragraphs:
        trans_paragraphs = auto_number_paragraphs(trans_text, len(src_paragraphs))

    # ② 术语频次不匹配汇总
    merged_terms = merge_term_mismatches(term_count_rows, 'spec')

    # ③ 预扫描风险项按段落分组
    prescan_by_para = group_prescan_by_paragraph(pre_scan_rows)

    # ④ 风险段落列表
    risk_paras = risk_data.get('spec_risk_paragraphs', [])
    priority = risk_data.get('priority', {})
    reasons = risk_data.get('reasons', {})

    # ⑤ 收集②③④涉及的所有段落号（0-indexed），取并集
    involved_paras = set()

    # From ② term mismatches (paragraphs are 1-based strings in CSV)
    for m in merged_terms:
        for p_str in m['paragraphs']:
            if p_str.isdigit():
                involved_paras.add(int(p_str) - 1)  # 1-based → 0-indexed

    # From ③ pre_scan (keys are 【NNNN】 format)
    for para_key in prescan_by_para:
        m = re.match(r'【(\d{4})】', para_key)
        if m:
            involved_paras.add(int(m.group(1)) - 1)  # 1-based → 0-indexed

    # From ④ risk paragraphs (1-based → 0-indexed)
    involved_paras.update(p - 1 for p in risk_paras)

    # Stats
    stats = risk_data.get('stats', {})

    briefing = f"""# 说明书 Briefing（A2/B agent 专用）

> 本文件由 generate_briefing.py 自动生成，包含预扫描压缩结果。
> A1 agent 不使用本文件（A1 读全文）。

## ① 统计概览

| 指标 | 数值 |
|------|------|
| 说明书总段落数 | {len(src_paragraphs)} |
| 风险段落数 | {len(risk_paras)} |
| 预扫描风险项 | {sum(1 for r in pre_scan_rows if r.get('status')=='risk')} |
| 术语频次不匹配（合并后） | {len(merged_terms)} 组 |
| 涉及段落总数（②③④并集） | {len(involved_paras)} |

## ② 术语频次不匹配汇总

{format_term_mismatch_table(merged_terms)}

## ③ 预扫描风险项（按段落分组）

{format_prescan_table(prescan_by_para)}

## ④ 风险段落列表

{format_risk_paragraph_list(risk_paras, priority, reasons)}

## ⑤ 涉及段落原文/译文对照

{format_paragraph_texts(involved_paras, priority, src_paragraphs, trans_paragraphs)}
"""
    return briefing


def generate_claims_briefing(
    pre_scan_rows: list[dict],
    term_count_rows: list[dict],
    risk_data: dict,
    src_text: str,
    trans_text: str,
    spec_briefing_name=None,
) -> str:
    """生成权利要求 briefing。权利要求文本短，全部嵌入。

    spec_briefing_name: 本次运行中 spec briefing 的实际文件名（含默认名），
        None 表示 claims-only 运行、磁盘上不存在 spec briefing。
        v3.2.13 新增：原先无条件写「术语频次不匹配数据见 _briefing_spec.md」，
        claims-only 运行时该指针悬空（指向不存在的文件）。
    """
    src_claims = parse_claims(src_text)
    trans_claims = parse_claims(trans_text)

    # 无【請求項N】/【权利要求N】标记时按 N、/ N. / N． / N) 自动编号
    # （v3.2.3：原文/译文两侧均回退。原先仅在 src 有【N】标记时才回退 trans，
    #   导致原文与译文都用「1.」「1．」编号时 briefing 完全为空）
    if not src_claims:
        src_claims = auto_number_claims(src_text, 1)
    if not trans_claims:
        trans_claims = auto_number_claims(trans_text, len(src_claims) or 1)

    # Risk items
    claim_risk_items = risk_data.get('claim_risk_items', [])
    claim_required = risk_data.get('claim_required_items', [])

    # Full claims text (claims are short, include everything)
    claims_section = []
    for claim_no in sorted(src_claims.keys()):
        src = src_claims.get(claim_no, '（原文缺失）')
        trans = trans_claims.get(claim_no, '（译文缺失）')
        claims_section.append(f"#### 权利要求 {claim_no}")
        claims_section.append(f"**原文**: {src}\n")
        claims_section.append(f"**译文**: {trans}\n")

    if spec_briefing_name:
        freq_pointer = (f"> 术语频次不匹配数据见 {spec_briefing_name}"
                        f"（两 scope 共享同一份脚本输出）。")
    else:
        freq_pointer = ("> 本次为 claims-only 运行（无 spec briefing）：术语频次不匹配数据"
                        "见预扫描产物 `_term_count_mismatch_claims.csv`"
                        "（实测存在单/复数两种命名，按实际文件匹配）。")

    briefing = f"""# 权利要求 Briefing（A2/B agent 专用）

> 本文件由 generate_briefing.py 自动生成。
> A1 agent 不使用本文件（A1 读全文）。
{freq_pointer}

## 统计概览

| 指标 | 数值 |
|------|------|
| 权利要求总数 | {len(src_claims)} |
| 风险项 | {len(claim_risk_items)} |
| 强制审阅项 | {len(claim_required)} |

## 全部权利要求原文/译文对照

{chr(10).join(claims_section)}
"""
    return briefing


def main():
    parser = argparse.ArgumentParser(description='Generate agent briefing files from pre-scan results')
    parser.add_argument('--pre-scan', required=True, help='_pre_scan.csv path')
    parser.add_argument('--term-count', required=True, help='_term_count_mismatch.csv path')
    parser.add_argument('--risk-segments', required=True, help='_risk_segments.json path')
    parser.add_argument('--src-spec', help='原文说明书.txt path')
    parser.add_argument('--trans-spec', help='译文说明书.txt path')
    parser.add_argument('--src-claims', help='原文权利要求.txt path')
    parser.add_argument('--trans-claims', help='译文权利要求.txt path')
    parser.add_argument('-o', '--output-dir', required=True, help='Output directory')
    parser.add_argument('--output-name', help='Override output filename (e.g. _briefing_spec.md, _briefing_claims.md). '
                        'Only effective when exactly one briefing type (spec or claims) is generated. '
                        'Useful when calling the script separately for spec and claims with different pre-scan data.')

    args = parser.parse_args()
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Load script outputs
    pre_scan_rows = load_pre_scan(args.pre_scan)
    term_count_rows = load_term_count(args.term_count)
    risk_data = load_risk_segments(args.risk_segments)

    generated = []
    has_spec = bool(args.src_spec and args.trans_spec)
    has_claims = bool(args.src_claims and args.trans_claims)

    # --output-name validation: only effective when exactly one output is generated
    if args.output_name and has_spec and has_claims:
        print("Warning: --output-name is set but both spec and claims will be generated. "
              "--output-name will be ignored. Use separate invocations for each scope.",
              file=sys.stderr)

    # v3.2.13: 合并调用会静默产出错误的统计——--pre-scan / --term-count / --risk-segments
    # 各只有一个，却要同时喂给 spec 与 claims 两个 scope。实测案例 232923-SUZ：
    # _risk_segments_spec.json 的 claim_risk_items=0，而 _risk_segments_claims.json=4；
    # 合并调用会让权利要求 briefing 的「风险项/强制审阅项」双双静默归零。
    # SKILL.md Step 1.8 已要求两次独立调用，此处补一条 stderr 提示（不阻断执行）。
    if has_spec and has_claims:
        print("Warning: both scopes generated in one call. --pre-scan/--term-count/"
              "--risk-segments serve a single scope, so one side's statistics will be "
              "silently wrong (claims risk counts typically become 0). "
              "SKILL.md Step 1.8 requires two separate invocations with --output-name.",
              file=sys.stderr)

    # Spec briefing
    if has_spec:
        src_spec = Path(args.src_spec).read_text(encoding='utf-8')
        trans_spec = Path(args.trans_spec).read_text(encoding='utf-8')
        spec_briefing = generate_spec_briefing(
            pre_scan_rows, term_count_rows, risk_data, src_spec, trans_spec
        )
        # Use --output-name if set and only one output, otherwise use default
        if args.output_name and not has_claims:
            spec_path = out_dir / args.output_name
        else:
            spec_path = out_dir / '_briefing_spec.md'
        spec_path.write_text(spec_briefing, encoding='utf-8')
        size_kb = len(spec_briefing.encode('utf-8')) / 1024
        generated.append(f"{spec_path.name} ({size_kb:.1f}KB)")

    # Claims briefing
    if has_claims:
        # v3.2.13: 指针目标必须真实存在——同进程刚写出的 spec briefing，或
        # 两次独立调用（--output-name）时磁盘上已有的 _briefing_spec.md。
        # claims-only 运行时两者皆无 → 退回 CSV 指针，不再悬空引用。
        spec_name_on_disk = ('_briefing_spec.md'
                             if (out_dir / '_briefing_spec.md').exists() else None)
        src_claims = Path(args.src_claims).read_text(encoding='utf-8')
        trans_claims = Path(args.trans_claims).read_text(encoding='utf-8')
        claims_briefing = generate_claims_briefing(
            pre_scan_rows, term_count_rows, risk_data, src_claims, trans_claims,
            spec_name_on_disk,
        )
        # Use --output-name if set and only one output, otherwise use default
        if args.output_name and not has_spec:
            claims_path = out_dir / args.output_name
        else:
            claims_path = out_dir / '_briefing_claims.md'
        claims_path.write_text(claims_briefing, encoding='utf-8')
        size_kb = len(claims_briefing.encode('utf-8')) / 1024
        generated.append(f"{claims_path.name} ({size_kb:.1f}KB)")

    if generated:
        print(f"Briefing generated: {', '.join(generated)}")
    else:
        print("No briefing generated (missing input files)", file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()

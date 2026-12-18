#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 OA 通知书 Markdown 中提取本申请号与对比文件号，做双重验证 + 号码标准化。

提取逻辑：
  1. 本申请号：匹配「申请号：XXX」字段（CN 申请号 12-13 位 + 可选 .校验位）。
     输出三个明确字段，互不冒充：
       - raw                 原样（含小数点与校验位）
       - with_check_digit    去小数点、保留校验位
       - without_check_digit 去校验位；仅当校验位明确（带小数点）时给出，否则为 None
     normalized 保留为兼容字段，取值等同 with_check_digit，绝不用去校验位的结果冒充。
  2. 对比文件号 - 表格来源：截取「引用下列对比文件 … 审查的结论性意见」之间的对比文件表格区域
  3. 对比文件号 - 正文来源：匹配「对比文件X（号码）」括号引用模式；
     号码支持紧凑式（JP2015173787A）与日文书写式（「JP 特开 2015-173787A」
     「JPH 特开平 11-137421A」「JPS 特开昭 54-123456A」），后者按纪年规则
     （平成=1988+年、昭和=1925+年）转为标准紧凑号，转换记录输出于
     jp_written_normalized 字段供人工核对；「特愿」是日本申请号，不提取；
     新式 JP 年份非 4 位时不确定、不转换。
  4. 双重验证：必须表格来源与正文来源**都非空**且号码集合一致，才算 cross_verified。
     锚点命中但区域内未提取到任何号码，不算验证通过，单列标记需人工核对。
  5. 标准化：美国公开号（A 类）补前导 0 至 11 位（年 4 位 + 序列号 7 位）

用法:
  python3 extract_numbers.py <通知书.md>
  python3 extract_numbers.py <通知书.md> --json

退出码：0 正常；1 输入文件不可读。
"""

import re
import json
import argparse
import sys
from pathlib import Path

# 对比文件号模式（用户给定）：国别代码 + 数字 + 种类码
PN_PAT = r'(?:US|CN|EP|JP|WO|KR)\d{6,13}[A-Z]\d?'
PN_RE = re.compile(PN_PAT)

# 连字符书写式（OA 表格与正文常见）：JP2015-173787A / US 2019-0372306 A1。
# 紧邻字符不得是字母数字，避免把已匹配的紧凑式再切一半。
# 种类码缺省时仅 JP 补 A（特开/特表默认公开文本），其余不猜。
PN_HYPHEN_RE = re.compile(
    r'(?<![A-Za-z0-9])(US|CN|EP|JP|WO|KR)[ \t]*(\d{2,4})[ \t]*[-－—][ \t]*'
    r'(\d{2,8})[ \t]*([A-Z]\d?)?(?![A-Za-z0-9])')

# 日文书写格式（CNIPA OA 中日文文献的常见引用形式）：
#   JP 特开 2015-173787A / JP特开2015-173787A（新式，年4位直取）
#   JPH 特开平 11-137421A（平成，1988+年）
#   JPS 特开昭 54-12345A（昭和，1925+年）
# 「特愿」是日本申请号（特願2000-123456），不是公开号，不匹配。
# 连字符兼容半角-、全角－、全角—。种类码缺省时补 A（特开/特表公开文本默认种类码 A）。
JP_WRITTEN_RE = re.compile(
    r'\b(JPH|JPS|JP)\s*特[开表][平昭]?\s*(\d{1,4})\s*[-－—]\s*(\d{1,7})\s*([A-Z]\d?)?\b'
)

_ERA_YEAR_BASE = {'JPH': 1988, 'JPS': 1925}  # 平成/昭和纪年换算


def normalize_jp_written_form(m):
    """日文书写格式匹配对象 -> 标准紧凑公开号；无法确定时返回 None。"""
    country, year, num, kind = m.group(1), m.group(2), m.group(3), m.group(4)
    kind = kind or 'A'
    if country == 'JP':
        # 新式：年直接使用（2000-2026 均 4 位）；1-2 位年视为异常，不猜
        if len(year) != 4:
            return None
        return f'JP{year}{num}{kind}'
    base = _ERA_YEAR_BASE[country]
    y = int(year) + base
    if not (1900 <= y <= 2100):
        return None
    return f'JP{y}{num}{kind}'


def extract_pns_from_text(s):
    """从一段文本提取全部公开号：紧凑式原样 + 书写式（日文特开式/连字符式）转标准紧凑式。

    返回 (pns, written)，written 为 [(原文形式, 标准号)] 列表，
    供报告与人工核对（转换是确定性规则，但文献身份仍需人工核对）。
    """
    pns = list(PN_RE.findall(s))
    written = []
    for m in JP_WRITTEN_RE.finditer(s):
        std = normalize_jp_written_form(m)
        if std:
            pns.append(std)
            written.append((m.group(0), std))
    for m in PN_HYPHEN_RE.finditer(s):
        country, year, num, kind = m.group(1), m.group(2), m.group(3), m.group(4)
        kind = kind or ('A' if country == 'JP' else '')
        if not kind:
            continue  # 种类码不明，不猜
        std = f'{country}{year}{num}{kind}'
        pns.append(std)
        written.append((m.group(0), std))
    return pns, written


def dedupe(lst):
    """去重保序"""
    seen, out = set(), []
    for x in lst:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def extract_application_number(text):
    """本申请号：匹配「申请号：XXX」字段（原样返回，含小数点与校验位）"""
    m = re.search(r'申请号\s*[：:]\s*(\d{12,13}(?:\.(?:\d{1,2}|[Xx]))?)', text)
    return m.group(1) if m else None


def split_application_number(raw):
    """拆分申请号，返回 (base, check_digit, with_check_digit)。

    - 带小数点：base = 点前，check = 点后，with_check = base + check
    - 不带小数点：无法确定校验位，check 为 None，不得自动截掉末位冒充规范号
    """
    if not raw:
        return None, None, None
    if '.' in raw:
        base, check = raw.split('.', 1)
        return base, check, base + check
    return raw, None, raw


def extract_table_refs(text):
    """对比文件号 - 表格来源：
    优先：截取「引用下列对比文件 … 审查的结论性意见」分段
    兜底：匹配「编号列为纯数字」的表格行（对比文件表格编号是 1/2/3，检索报告类型列是 X/Y/A 字母，可区分）
    绝不全文本匹配——避免误识别检索报告里的 A 类文献。
    返回 (refs, anchor_hit, anchor_empty, jp_written)：
      anchor_hit=False 表示锚点未命中，走了兜底，需人工核对；
      anchor_empty=True 表示锚点命中但区域内未提取到任何号码，同样需人工核对。
    """
    jp_written = []
    m = re.search(r'引用下列对比文件(.+?)审查的结论性意见', text, re.S)
    if m:
        refs, jp_written = extract_pns_from_text(m.group(1))
        refs = dedupe(refs)
        return refs, True, not refs, jp_written
    # 兜底：编号列为纯数字的表格行
    refs = []
    for line in text.split('\n'):
        lm = re.search(r'\|\s*(\d+)\s*\|(.*)', line)
        if lm:
            pns, jw = extract_pns_from_text(lm.group(2))
            refs.extend(pns)
            jp_written.extend(jw)
    refs = dedupe(refs)
    return refs, False, not refs, jp_written


def extract_body_refs(text):
    """对比文件号 - 正文来源：匹配「对比文件X（号码）」括号引用（紧凑式+日文书写式）。
    返回 (refs, jp_written)。"""
    refs, jp_written = [], []
    for m in re.finditer(r'对比文件\s*\d+\s*[（(]([^（()）]+)[)）]', text):
        pns, jw = extract_pns_from_text(m.group(1))
        refs.extend(pns)
        jp_written.extend(jw)
    return dedupe(refs), jp_written


def normalize_patent_number(pn):
    """标准化：美国公开号（A 类）补前导 0 至 11 位（年 4 位 + 序列号 7 位）"""
    m = re.match(r'(US|CN|EP|JP|WO|KR)(\d+)([A-Z]\d?)', pn)
    if not m:
        return pn
    country, num, kind = m.group(1), m.group(2), m.group(3)
    if country == 'US' and kind.startswith('A') and len(num) < 11:
        num = num[:4] + num[4:].zfill(7)
    return f"{country}{num}{kind}"


def analyze(text):
    """纯函数：返回结构化结果（便于测试复用）"""
    app_raw = extract_application_number(text)
    app_base, app_check, app_with_check = split_application_number(app_raw)

    table_refs, table_anchor_hit, table_anchor_empty, jp_written_t = extract_table_refs(text)
    body_refs, jp_written_b = extract_body_refs(text)
    # 日文书写式转换记录（表格+正文合并去重），供人工核对
    jp_written = dedupe([f"{raw} -> {std}" for raw, std in (jp_written_t + jp_written_b)])

    # 双重验证必须两侧都非空且集合一致；锚点命中但无号码不算验证通过。
    # 比较前两侧一律标准化——同一件文献表格写 US2019372306A1、正文写
    # US20190372306A1 时，工具自己算得出同号，不应判为不一致。
    table_set = {normalize_patent_number(x) for x in table_refs}
    body_set = {normalize_patent_number(x) for x in body_refs}
    only_table = [x for x in table_refs if normalize_patent_number(x) not in body_set]
    only_body = [x for x in body_refs if normalize_patent_number(x) not in table_set]
    cross_verified = bool(table_refs) and bool(body_refs) and (table_set == body_set)

    normalized = [normalize_patent_number(x) for x in table_refs]

    return {
        'application_number': {
            'raw': app_raw,
            # 兼容原字段：去小数点、保留校验位
            'normalized': app_with_check,
            'with_check_digit': app_with_check,
            # 仅当校验位明确（带小数点）时给出，否则 None，绝不自动截位
            'without_check_digit': app_base if app_check else None,
            'check_digit': app_check,
            'check_digit_explicit': app_check is not None,
        },
        'references': {
            'from_table': table_refs,
            'from_body': body_refs,
            'only_in_table': only_table,
            'only_in_body': only_body,
            'cross_verified': cross_verified,
            'table_anchor_hit': table_anchor_hit,
            'table_anchor_matched_but_empty': table_anchor_empty,
            # 日文书写式→标准号转换记录；规则确定但文献身份仍需人工核对
            'jp_written_normalized': jp_written,
        },
        'normalized': normalized,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='从 OA 通知书提取本申请号与对比文件号并双重验证')
    parser.add_argument('md_file', help='通知书 Markdown 文件路径')
    parser.add_argument('--json', action='store_true', help='输出 JSON')
    args = parser.parse_args(argv)

    path = Path(args.md_file)
    if not path.exists():
        print(f"错误：输入文件不存在：{path}", file=sys.stderr)
        return 1
    text = path.read_text(encoding='utf-8-sig')

    result = analyze(text)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    app = result['application_number']
    refs = result['references']

    # 文本输出
    if app['raw']:
        if app['check_digit_explicit']:
            print(f"本申请号: {app['raw']} → 去点保留校验位 {app['with_check_digit']}；"
                  f"去校验位 {app['without_check_digit']}")
        else:
            print(f"本申请号: {app['raw']} → 去点保留校验位 {app['with_check_digit']}"
                  f"（未识别到明确校验位，不自动去位）")
    else:
        print("本申请号: (未找到)")

    if refs['table_anchor_hit'] and refs['table_anchor_matched_but_empty']:
        table_note = " （锚点命中但未提取到号码，请人工核对）"
    elif not refs['table_anchor_hit']:
        table_note = " （锚点未命中，已用表格行兜底，请人工核对）"
    else:
        table_note = ""
    print(f"对比文件号（表格来源）: "
          f"{', '.join(refs['from_table']) if refs['from_table'] else '(未找到)'}{table_note}")
    print(f"对比文件号（正文来源）: "
          f"{', '.join(refs['from_body']) if refs['from_body'] else '(未找到)'}")

    if refs['cross_verified']:
        print("双重验证: 一致（表格 ↔ 正文）")
    else:
        print("双重验证: 不一致")
        if refs['only_in_table']:
            print(f"  仅表格有: {', '.join(refs['only_in_table'])}")
        if refs['only_in_body']:
            print(f"  仅正文有: {', '.join(refs['only_in_body'])}")
        if not refs['from_body'] and refs['from_table']:
            print("  （正文未用「对比文件X（号码）」括号形式，无法交叉验证）")
        if not refs['from_table'] and refs['from_body']:
            print("  （表格来源未提取到号码，无法交叉验证）")
    jp_written = refs.get('jp_written_normalized') or []
    if jp_written:
        print(f"日文书写式转换: {'；'.join(jp_written)}"
              f"（规则转换，文献身份请人工核对）")
    print(f"标准化后: {', '.join(result['normalized']) if result['normalized'] else '(无)'}")
    return 0


if __name__ == '__main__':
    sys.exit(main())

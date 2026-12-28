#!/usr/bin/env python3
"""
Step 1.5 全域句式一致性与译文冗余预扫描（脚本化，v4.4.5）

v4.4.5：术语译法一致性已拆出为独立脚本 check_term_consistency.py
（原来本脚本同时做句式/术语/冗余三类，术语类占了 106/116 行，混在一张表里不便下游消费）。
本脚本现在只输出 pattern（句式偏离）与 redundancy（译文重复）。

目的：在 AI 校对前，用规则扫描全文，输出精简的预扫描结果 CSV，
避免 AI 反复读取全文做 grep/对比。

用法：
  python3 pre_scan.py \
      --src 原文.txt \
      --trans 译文.txt \
      --terminology internal_terminology.md \
      --scope spec|claim|full \
      -o workspace/{案号}/_pre_scan.csv

输出 CSV 字段：
  type, ja_pattern, location, src_snippet, trans_snippet, status, note
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError

import argparse
import csv
import re
import sys
from pathlib import Path
from collections import defaultdict

import claim_mark  # 权项标记的唯一实现（与 runner.py 共用）
import para_mark  # 段号标记的唯一实现（与 runner.py 共用）


# ── 高频句式规则 ────────────────────────────────────────────────

# 每个规则：日文匹配模式、需要检查的中文模式/预期译法、风险等级
import pattern_rules

PATTERN_RULES = pattern_rules.RULES


# ── 工具函数 ────────────────────────────────────────────────────

def load_terminology(path: str) -> dict:
    """加载内部术语表，返回 {日文: 中文}（简单解析）"""
    terms = {}
    if not path:
        return terms
    p = Path(path)
    if not p.exists():
        return terms

    text = p.read_text(encoding='utf-8-sig')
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
            if not cells or all(set(c) <= set('-:') for c in cells):
                continue
            if header and len(cells) >= 2:
                ja = cells[0]
                zh = cells[1] if len(cells) > 1 else ''
                if ja and ja not in ('原文', '日文'):
                    terms[ja] = zh
    return terms


def split_paragraphs(text: str) -> list[tuple[int, str]]:
    """按段号切段，返回 [(段号, 含段号的段全文)]。统一走 scripts/para_mark.py。

    原先本文件自带一份**无回退**实现：输入不带【NNNN】段号时静默返回空，
    候选/覆盖核销因此整块消失且不报警。现统一到唯一实现（含自动补号）。
    """
    return para_mark.parse(text, autonumber=True).units



def split_claims(text: str) -> list[tuple[int, str]]:
    """按权项编号拆分，返回 [(权项号, 含编号标记的权项全文)]。

    标记识别统一走 scripts/claim_mark.py。原实现用「行首数字 + 空格/逗号/
    顿号就算权项」的松口径，会把正文里的编号列表也切进来，且不认
    [权利要求N] /（附记N）等写法。
    """
    return claim_mark.split_claims_list(text, keep_mark=True)


def split_spec_claims(text: str) -> tuple[str, str]:
    """按标题行分割说明书和权利要求，返回 (说明书, 权利要求书)。

    权项段截断到下一份文件标题（如「说明书」），避免把说明书正文里的编号
    列表当成权项。找不到权项标题时第二项返回 ""（调用方自行兜底）。
    """
    return claim_mark.split_spec_claims(text)


def extract_chinese_term(src_text: str, trans_text: str, ja_term: str, window: int = 30) -> str:
    """
    简单策略：在译文中找到与原文术语位置对应的片段。
    由于中日文大致按段落/行对齐，这里直接在译文中搜索包含该术语常见译法的窗口。
    返回找到的中文片段或空字符串。
    """
    # 如果术语表有标准译法，优先搜索
    # 否则返回空，交给 AI 判断
    return ''


def scan_patterns(src_paras: list, trans_paras: list) -> list[dict]:
    """扫描高频句式"""
    results = []
    src_map = {no: text for no, text in src_paras}
    trans_map = {no: text for no, text in trans_paras}

    for rule in PATTERN_RULES:
        locations_ok = []
        locations_risk = []
        risk_snippets = []

        for no in sorted(set(src_map.keys()) & set(trans_map.keys())):
            src_text = src_map[no]
            trans_text = trans_map[no]
            # v4.4.7：判定统一走 pattern_rules.verdict（expected 优先、bad 次之、
            # 第三种表达不判），并与 risk_segment_selector 共用同一份规则表。
            _v = pattern_rules.verdict(rule, src_text, trans_text)
            if _v == 'ok':
                locations_ok.append(f'【{no}】')
            elif _v == 'risk':
                locations_risk.append(f'【{no}】')
                # 截取译文片段
                for m in re.finditer(rule['bad_zh'], trans_text):
                    start = max(0, m.start() - 15)
                    end = min(len(trans_text), m.end() + 15)
                    snippet = trans_text[start:end].replace('\n', ' ').strip()
                    risk_snippets.append(snippet)

        if locations_risk:
            results.append({
                'type': 'pattern',
                'ja_pattern': rule['name'],
                'location': ''.join(locations_risk[:5]),
                'src_snippet': '',
                'trans_snippet': ' / '.join(risk_snippets[:3]),
                'status': 'risk',
                'note': rule['note'],
            })
        elif locations_ok:
            results.append({
                'type': 'pattern',
                'ja_pattern': rule['name'],
                'location': ''.join(locations_ok[:3]),
                'src_snippet': '',
                'trans_snippet': '',
                'status': 'ok',
                'note': rule['note'],
            })

    return results


def load_multi(path: str) -> dict:
    """加载 多译文对照.csv（6列），返回 {日文原文: {'preferred':首选, 'variants':[完整译法]}}"""
    multi = {}
    if not path:
        return multi
    p = Path(path)
    if not p.exists():
        return multi
    with open(path, encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            ja = row.get('原文(日语)', '').strip()
            variants = [t.strip() for t in row.get('译文(用|分隔)', '').split('|') if t.strip()]
            pref = row.get('首选', '').strip()
            if ja and variants:
                multi[ja] = {'preferred': pref, 'variants': variants}
    return multi


def scan_term_translations(src_paras: list, trans_paras: list, terminology: dict, multi: dict = None) -> list[dict]:
    """扫描术语/高频词的全域译法映射。

    multi 为 6 列多译文对照（含完整译法列表 + 首选）；提供时：
    - 用多译文对照的完整译法列表匹配（能识别非首选译法）
    - 术语偏离首选译法才报「偏离首选」，否则回退「存在 N 种译法」
    """
    results = []
    src_map = {no: text for no, text in src_paras}
    trans_map = {no: text for no, text in trans_paras}
    all_nos = sorted(set(src_map.keys()) & set(trans_map.keys()))

    # 只扫描术语表中的术语；无术语表时不扫描底层词，避免噪声
    all_terms = list(terminology.keys())

    for term in all_terms:
        mapping = defaultdict(list)  # zh -> [locations]
        # 确定译法列表 + 首选：优先用多译文对照的完整列表，回退术语表
        if multi and term in multi:
            alts = multi[term]['variants']
            pref = multi[term]['preferred']
        else:
            zh_std = terminology.get(term, '')
            alts = [z.strip() for z in re.split(r'[\|｜/]', zh_std) if z.strip()]
            pref = ''
        for no in all_nos:
            src_text = src_map[no]
            trans_text = trans_map[no]
            if term not in src_text:
                continue
            matched = False
            # v4.6.6（P0-3）：原来命中第一个变体就 break，同一段里「基板/衬底」并存时
            # 只记一种，`len(zh_variants) > 1` 永远不成立。改为遍历全部变体；
            # 按长度降序匹配并用区间占位，避免「基板」与「基板部」这类前缀重叠被记两次。
            _spans = []
            for alt in sorted([a for a in alts if a], key=len, reverse=True):
                for _m in re.finditer(re.escape(alt), trans_text):
                    if any(_s < _m.end() and _m.start() < _e for _s, _e in _spans):
                        continue
                    _spans.append((_m.start(), _m.end()))
                    if str(no) not in mapping[alt]:
                        mapping[alt].append(str(no))
                    matched = True
            if not matched:
                # 记录前 40 字译文片段作为线索
                snippet = trans_text.strip()[:40]
                mapping[f'[未匹配] {snippet}...'].append(str(no))

        if not mapping:
            continue

        zh_variants = list(mapping.keys())
        real_variants = [v for v in zh_variants
                         if not v.startswith('[未匹配]') and not v.startswith('[待确认]')]

        # 首选判断：术语有首选且出现非首选译法 → 报「偏离首选」
        if pref and real_variants:
            non_pref = [v for v in real_variants if v != pref]
            if non_pref:
                location_str = '; '.join(
                    f'{zh}(@{",".join(locs[:3])})' for zh, locs in mapping.items()
                )
                results.append({
                    'type': 'term',
                    'ja_pattern': term,
                    'location': location_str[:200],
                    'src_snippet': '',
                    'trans_snippet': '',
                    'status': 'risk',
                    'note': f'偏离首选「{pref}」：出现非首选译法 {non_pref}',
                })
                continue

        if len(zh_variants) > 1:
            location_str = '; '.join(
                f'{zh}(@{",".join(locs[:3])})' for zh, locs in mapping.items()
            )
            unmatched = [v for v in zh_variants if v.startswith('[未匹配]')]
            if len(real_variants) > 1:
                note = f'全文存在 {len(real_variants)} 种译法：' + '、'.join(real_variants[:4])
            else:
                # v4.4.4：real=1 时旧文案写成「存在 1 种译法」，自相矛盾且不可行动。
                n_loc = sum(len(mapping[v]) for v in unmatched)
                note = f'{n_loc} 处未匹配到规定译法「{real_variants[0] if real_variants else "—"}」（疑似改译或沿用日文）'
            results.append({
                'type': 'term',
                'ja_pattern': term,
                'location': location_str[:200],
                'src_snippet': '',
                'trans_snippet': '',
                'status': 'risk',
                'note': note,
            })
        elif len(zh_variants) == 1:
            zh, locs = zh_variants[0], mapping[zh_variants[0]]
            # 只报告出现次数较多的术语，避免噪声
            # v4.2.5：原条件末尾 `or term in terminology` 恒真（all_terms 就是表键），
            # 「只报出现次数较多」的噪声过滤从未生效，每个只出现 1 次的术语都产一行。
            if len(locs) >= 2:
                if zh.startswith('[未匹配]'):
                    results.append({
                        'type': 'term',
                        'ja_pattern': term,
                        'location': ','.join(locs[:5]),
                        'src_snippet': '',
                        'trans_snippet': zh,
                        'status': 'risk',
                        'note': '术语表规定译法未在译文中出现，可能沿用了日文汉字',
                    })
                else:
                    results.append({
                        'type': 'term',
                        'ja_pattern': term,
                        'location': ','.join(locs[:5]),
                        'src_snippet': '',
                        'trans_snippet': zh,
                        'status': 'ok',
                        'note': f'共出现 {len(locs)} 次，译法一致',
                    })

    return results


def scan_redundancy(trans_paras: list, min_len: int = 4) -> list[dict]:
    """扫描译文中的句子级冗余/重复片段"""
    results = []
    # v4.4.8：重复片段检测统一走 pattern_rules.repeated_fragment（与 risk_segment_selector 同源）
    for no, text in trans_paras:
        _frag = pattern_rules.repeated_fragment(text, min_len=min_len, min_cjk=2)
        if not _frag:
            continue
        results.append({'type': 'redundancy', 'ja_pattern': '', 'location': f'【{no}】',
                        'src_snippet': '', 'trans_snippet': _frag[:40],
                        'status': 'risk', 'note': '译文存在重复片段'})
        continue
    return results


def main():
    parser = argparse.ArgumentParser(description='Step 1.5 全域预扫描')
    parser.add_argument('--src', required=True, help='日文原文 .txt')
    parser.add_argument('--trans', required=True, help='中文译文 .txt')
    parser.add_argument('--terminology', default=None,
                        help='（已拆分）术语表参数保留兼容，不再使用；术语一致性请用 check_term_consistency.py')
    parser.add_argument('--multi', default=None,
                        help='（已拆分）多译文对照参数保留兼容，不再使用')
    parser.add_argument('--scope', default='full', choices=['spec', 'claim', 'claims', 'full'], type=lambda s: ('claims' if s == 'claim' else s))
    parser.add_argument('-o', '--output', required=True, help='输出 CSV 路径')
    parser.add_argument('--pair', default='ja>zh',
                        help='语言对（ja>zh / en>zh / zh>de / en>de 等）；'
                             '不适用时本脚本明确跳过，不产出空表')
    args = parser.parse_args()
    # v4.2.0：本脚本是「pre_scan」，只在部分语言对下有意义。不适用时必须**明确拒跑**，
    # 不得产出空表——空表 + exit 0 会被读成「查过了，没问题」（2026-09-24 已踩过同类事故）。
    try:
        import langpairs
        if 'pre_scan' in langpairs.skipped(args.pair):
            _lbl = langpairs.PAIRS[langpairs.parse_pair(args.pair)]['label']
            print(f'[N/A] 预扫描（日文句式与术语译法映射） 不适用于 {args.pair}（{_lbl}）——本项跳过，'
                  f'须在报告的「本对未做的检查」中声明', file=sys.stderr)
            sys.exit(0)
    except ImportError:
        # 脚本被当模块导入（sys.path 不含 scripts/）时 langpairs 可能不可见：
        # 按默认 ja>zh 继续，不得因为拿不到矩阵就崩
        pass
    except KeyError as e:
        print(f'错误：{e}', file=sys.stderr)
        sys.exit(2)

    src_path = Path(args.src)
    trans_path = Path(args.trans)
    if not src_path.exists() or not trans_path.exists():
        print('错误：原文或译文文件不存在', file=sys.stderr)
        sys.exit(1)

    src_text = src_path.read_text(encoding='utf-8-sig')
    trans_text = trans_path.read_text(encoding='utf-8-sig')
    if args.terminology or args.multi:
        print('[提示] 术语一致性已拆分为 check_term_consistency.py，本次只跑句式与冗余', file=sys.stderr)

    src_spec, src_claims = split_spec_claims(src_text)
    trans_spec, trans_claims = split_spec_claims(trans_text)
    # 9708：已拆出的独立 *_claims.txt 不带「权利要求」分节标题时，scope=claims 直接把整篇按权项编号切分
    if args.scope == 'claims':
        if not src_claims.strip() and src_text.strip():
            src_claims = src_text
        if not trans_claims.strip() and trans_text.strip():
            trans_claims = trans_text

    # ── v3.2.13 防静默空跑 ──
    # 本脚本是整条预扫描链路的起点（briefing ③④、A2 的聚焦审阅都依赖它），
    # 原实现无守卫：输入不带【NNNN】段号时 split_paragraphs 返回空，
    # 2026-09-24 起 split_paragraphs 统一走 para_mark（无段号输入会自动补号），
    # 故「传不带段号的原文」这条常见原因已不再成立；本守卫退化为最后一道兜底。
    # 三个扫描函数各循环 0 次，最终写出「只有表头」的 CSV 并退出码 0——
    # 表现为「预扫描无任何风险项」，而实际上什么都没查。
    # 实测 232923-SUZ：--src 原文.txt（无段号）→ exit 0 / 0 行 / 零提示。
    parsed_units = 0
    if args.scope in ('spec', 'full'):
        parsed_units += len(split_paragraphs(src_spec)) + len(split_paragraphs(trans_spec))
    if args.scope in ('claims', 'full'):
        parsed_units += len(split_claims(src_claims)) + len(split_claims(trans_claims))
    if parsed_units == 0:
        print('错误：未能从输入解析出任何段落/权利要求单元，本次预扫描实际未执行。', file=sys.stderr)
        print(f'  scope={args.scope}；spec 需要【NNNN】段号，claim 需要【請求項N】或「N、」编号。',
              file=sys.stderr)
        print('  常见原因：传入不带标记的原始正文（如 原文.txt）——'
              '请改用带段号的版本（如 原文_spec.txt / 原文_full_numbered.txt）。', file=sys.stderr)
        sys.exit(2)

    rows = []

    if args.scope in ('spec', 'full'):
        src_paras = split_paragraphs(src_spec)
        trans_paras = split_paragraphs(trans_spec)
        rows.extend(scan_patterns(src_paras, trans_paras))
        rows.extend(scan_redundancy(trans_paras))

    if args.scope in ('claims', 'full'):
        src_items = split_claims(src_claims)
        trans_items = split_claims(trans_claims)
        rows.extend(scan_patterns(src_items, trans_items))
        rows.extend(scan_redundancy(trans_items))

    # 写出 CSV
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=[
            'type', 'ja_pattern', 'location', 'src_snippet', 'trans_snippet', 'status', 'note'
        ])
        writer.writeheader()
        writer.writerows(rows)

    risk_count = sum(1 for r in rows if r['status'] == 'risk')
    ok_count = sum(1 for r in rows if r['status'] == 'ok')
    print(f'✓ 预扫描完成: {args.output}')
    print(f'  risk 项: {risk_count}')
    print(f'  ok 项: {ok_count}')


if __name__ == '__main__':
    main()
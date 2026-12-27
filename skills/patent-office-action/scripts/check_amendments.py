#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_amendments.py — 权利要求修改防呆与审漏从权扫描器。

只做确定性规则核查，不做法律创造性或法33实质判断：
  A1 (hard)  违法「多项从属引多项从属」或非择一引用（专利法实施细则第25条第2款）
  A2_BAD_REF (hard)  引用不存在或非在先权利要求
  A2_ANTECEDENT (warn)  「所述X」引用基础疑点（本权项前文及所引在先权项均未见）
  A3_TERM_DRIFT (warn)  跨权项长化学名/长术语单字微差（编辑距离为1）
  A4_UNSYNCED_AMEND (hard/warn)  文不对题：意见陈述声称新增/并入的特征未见于修改后权要
  U1_UNREVIEWED (info)  审漏从权：当前权项中未被审查意见通知书提及/评述的从权

用法：
  python3 check_amendments.py claims.md [--oa oa.md] [--statement draft.md] [--json] [--out report.md]

退出码：0=无硬伤，1=发现硬伤，2=输入错误。
"""
import argparse
import json
import re
import sys
from pathlib import Path

EXIT_OK = 0
EXIT_DEFECT = 1
EXIT_INPUT = 2

_CHEM_MARKERS = (
    '酸', '酯', '醇', '酮', '醛', '醚', '胺', '酰胺', '苯', '吡', '噻', '哌', '唑',
    '烃', '烯', '烷', '硅', '膦', '磺', '酰', '酚', '腈', '氯', '氟', '溴', '碘',
    '化合物', '聚合物', '共聚物', '树脂', '分散体', '复合物', '盐',
)

# 常见泛称不作所述引用基础告警
_SKIP_ANTECEDENTS = {
    '方案', '技术方案', '权利要求', '权项', '步骤', '内容', '方法', '装置',
    '系统', '特征', '条件', '情形', '情况', '范围', '值', '结果', '过程',
    '方式', '结构', '上述', '前文', '本申请', '本发明', '实施方式', '实施例',
}


def _norm_ws(text: str) -> str:
    return re.sub(r'[\s\u3000]+', '', text or '')


def _norm_cmp(text: str) -> str:
    return re.sub(r'[\s\u3000，。、；：！？（）()「」“”"\'\-—–～~·,.;:!?]+', '', text or '')


def parse_claim_nums(expr: str) -> list[int]:
    """解析如 "1-3、5、7至9" / "1或2" / "1，3-4" 为有序去重整数列表。"""
    s = expr.translate(str.maketrans('０１２３４５６７８９－～—–', '0123456789----'))
    nums = []
    for m in re.finditer(r'(\d+)\s*(?:-|至|到)\s*(\d+)', s):
        a, b = int(m.group(1)), int(m.group(2))
        if 0 < a <= b and b - a <= 200:
            nums.extend(range(a, b + 1))
    rem = re.sub(r'\d+\s*(?:-|至|到)\s*(\d+)', ' ', s)
    for m in re.finditer(r'\d+', rem):
        v = int(m.group(0))
        if 0 < v <= 500:
            nums.append(v)
    seen = set()
    out = []
    for n in nums:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def split_claims_basic(text: str) -> dict[int, str]:
    """按权项号切分权利要求文本，兼容 `1.`、`1、`、`权利要求1：` 等常见格式。"""
    lines = (text or '').splitlines()
    claims: dict[int, list[str]] = {}
    cur = None
    pat_head = re.compile(
        r'^\s*(?:\*{1,2})?(?:权利要求\s*(\d+)|(\d+))\s*[.、．:：]\s*(?:\*{1,2})?(.*)$'
    )
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if re.match(r'^#+\s*权利要求', s):
            continue
        m = pat_head.match(line)
        if m:
            num = int(m.group(1) or m.group(2))
            rest = m.group(3)
            if cur is None or num > cur or (num not in claims and num <= 200):
                cur = num
                claims[cur] = [rest] if rest else []
                continue
        if cur is not None:
            claims[cur].append(s)
    return {k: '\n'.join(v).strip() for k, v in sorted(claims.items())}


def extract_claim_refs(claim_text: str) -> tuple[list[int], bool, bool, list[str]]:
    """提取某权项对在先权利要求的引用。
    返回 (引用号列表, 是否为多项从属, 是否非择一引用, 原始引用片段列表)。
    """
    refs: list[int] = []
    raw_spans: list[str] = []
    head = re.split(r'[。；\n]', claim_text, maxsplit=1)[0]
    pat_ref = re.compile(
        r'(?:根据|如)\s*(?:权利要求|权项)\s*'
        r'([\d０-９\s、，,和及与或至到\-－～—–]+?)'
        r'(?:\s*(?:中|之)?\s*(?:任意一项|任一项|之一|所述|所述的|所述之))?'
        r'(?=\s*(?:所述的|所述之|所述|中|之|，|,|。|$))'
    )
    non_alt = False
    for m in pat_ref.finditer(head):
        expr = m.group(1)
        nums = parse_claim_nums(expr)
        if nums:
            raw_spans.append(m.group(0).strip())
            for n in nums:
                if n not in refs:
                    refs.append(n)
            if len(nums) >= 2 and re.search(r'[和及与]', expr) and not re.search(r'或|任一项|任意一项|之一', m.group(0)):
                non_alt = True
    if not refs:
        m = re.search(
            r'^\s*(?:权利要求)\s*([\d０-９\s、，,和及与或至到\-－～—–]+?)'
            r'\s*(?:中|之)?\s*(?:任意一项|任一项|之一|所述)',
            head,
        )
        if m:
            expr = m.group(1)
            nums = parse_claim_nums(expr)
            if nums:
                raw_spans.append(m.group(0).strip())
                refs = nums
                if len(nums) >= 2 and re.search(r'[和及与]', expr) and not re.search(r'或|任一项|任意一项|之一', m.group(0)):
                    non_alt = True
    return refs, len(refs) >= 2, non_alt, raw_spans


def _ancestors(num: int, ref_map: dict[int, list[int]], visited=None) -> set[int]:
    if visited is None:
        visited = set()
    for r in ref_map.get(num, []):
        if r not in visited:
            visited.add(r)
            _ancestors(r, ref_map, visited)
    return visited


def _levenshtein_is_one(a: str, b: str) -> bool:
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    la, lb = len(a), len(b)
    if la == lb:
        return sum(x != y for x, y in zip(a, b)) == 1
    if la > lb:
        a, b = b, a
        la, lb = lb, la
    i = j = diff = 0
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            diff += 1
            if diff > 1:
                return False
            j += 1
    return True


def check_multi_and_refs(claims: dict[int, str]) -> tuple[list[dict], dict[int, list[int]]]:
    findings = []
    ref_map: dict[int, list[int]] = {}
    is_multi: dict[int, bool] = {}
    raw_map: dict[int, list[str]] = {}
    for num, body in claims.items():
        refs, multi, non_alt, spans = extract_claim_refs(body)
        ref_map[num] = refs
        is_multi[num] = multi
        raw_map[num] = spans
        if non_alt:
            findings.append({
                'rule': 'A1', 'level': 'hard', 'name': '非择一引用',
                'claim': num,
                'snippet': '；'.join(spans),
                'detail': f'权利要求{num}引用多项在先权项时使用并列连词（和/及/与），未以择一方式引用',
                'fix': '改为“权利要求X或Y”或“权利要求X至Y中任一项”',
                'basis': '专利法实施细则第25条第2款',
            })
        bad = [r for r in refs if r >= num or r not in claims]
        if bad:
            findings.append({
                'rule': 'A2_BAD_REF', 'level': 'hard', 'name': '失效或非在先引用',
                'claim': num,
                'snippet': '；'.join(spans),
                'detail': f'权利要求{num}引用了不存在或非在先的权项：{bad}',
                'fix': '核对删除/顺延后的权项编号并修正引用关系',
                'basis': '专利法实施细则第25条第1款',
            })

    for num in claims:
        if is_multi.get(num):
            cited_multi = [r for r in ref_map[num] if is_multi.get(r)]
            if cited_multi:
                findings.append({
                    'rule': 'A1', 'level': 'hard', 'name': '违法多项从属引多项从属',
                    'claim': num,
                    'snippet': '；'.join(raw_map[num]),
                    'detail': f'多项从属权利要求{num}直接引用了多项从属权利要求{cited_multi}',
                    'fix': '改引单项从属权利要求或独立权利要求，拆分引用关系',
                    'basis': '专利法实施细则第25条第2款',
                })
    return findings, ref_map


def check_antecedents(claims: dict[int, str], ref_map: dict[int, list[int]]) -> list[dict]:
    findings = []
    pat_suo = re.compile(
        r'所述([\u4e00-\u9fff]{2,8}?)'
        r'(?=的|包括|为|是|具有|设|位于|连接|与|和|或|通过|用于|能够|被|在|至|到|中|上|下|内|外|处|端|面|，|。|；|、|$)'
    )
    for num, body in claims.items():
        anc_text = '\n'.join(claims[a] for a in _ancestors(num, ref_map) if a in claims)
        seen = set()
        for m in pat_suo.finditer(body):
            term = m.group(1).strip()
            if not term or term in seen or term in _SKIP_ANTECEDENTS:
                continue
            prefix = body[max(0, m.start() - 6):m.start()]
            if re.search(r'(?:权项|一项|之一)$', prefix):
                continue
            if re.match(r'^所述(?:方法|装置|系统|产品|化合物|组合物|设备|构件|结构)', m.group(0)):
                continue
            seen.add(term)
            prior_self = body[:m.start()]
            pool = _norm_ws(prior_self + '\n' + anc_text)
            t_norm = _norm_ws(term)
            if t_norm in pool:
                continue
            if 3 <= len(t_norm) <= 4 and t_norm[-2:] in pool:
                continue
            if len(t_norm) >= 5 and any(t_norm[i:i + 3] in pool for i in range(len(t_norm) - 2)):
                continue
            findings.append({
                'rule': 'A2_ANTECEDENT', 'level': 'warn', 'name': '引用基础疑点',
                'claim': num,
                'snippet': m.group(0),
                'detail': f'权利要求{num}中的“{m.group(0)}”在本项前文及所引在先权项中未见对应表述',
                'fix': '核查是否因跳级引用/删减特征导致缺乏引用基础；首次出现请改用不带“所述”的表述',
                'basis': '专利法实施细则第23条第3款',
            })
    return findings


def check_term_drift(claims: dict[int, str]) -> list[dict]:
    """检测跨权项长化学名或重复长术语的单字微差（编辑距离为1）。"""
    findings = []
    pat_chem = re.compile(r'[\u4e00-\u9fff]{6,24}')
    term_locs: dict[str, set[int]] = {}
    for num, body in claims.items():
        for m in pat_chem.finditer(body):
            tok = m.group(0)
            if not any(mk in tok for mk in _CHEM_MARKERS):
                continue
            tok = re.sub(r'^(?:以及|或者|并且|其中|所述|包括|包含|选用|采用|选自|制备|得到|形成|含有|具有|作为|一种|至少)+', '', tok)
            tok = re.sub(r'(?:中的|以及|或者|并且|作为|用于|所示|所述|制备|得到|反应|溶液|体系|物质|组分|占|为|是)+$', '', tok)
            if len(tok) >= 6 and any(mk in tok for mk in _CHEM_MARKERS):
                term_locs.setdefault(tok, set()).add(num)

    terms = sorted(term_locs.keys())
    reported = set()
    for i in range(len(terms)):
        a = terms[i]
        for j in range(i + 1, len(terms)):
            b = terms[j]
            if _levenshtein_is_one(a, b):
                if term_locs[a] == term_locs[b] and len(term_locs[a]) == 1:
                    continue
                pair = (a, b)
                if pair in reported:
                    continue
                reported.add(pair)
                findings.append({
                    'rule': 'A3_TERM_DRIFT', 'level': 'warn', 'name': '长化学名/术语单字微差',
                    'claim': min(term_locs[a] | term_locs[b]),
                    'snippet': f'{a}（权{sorted(term_locs[a])}） vs {b}（权{sorted(term_locs[b])}）',
                    'detail': f'跨权项出现仅差 1 字的长术语：“{a}” 与 “{b}”',
                    'fix': '人工核对是否为漏字、错字或异名混用，必要时统一表述',
                    'basis': '专利法第26条第4款',
                })
    return findings


def check_statement_sync(claims: dict[int, str], statement_text: str) -> list[dict]:
    """检测文不对题：意见陈述书声称某权项新增/并入了特征「X」，但修改后权要正文未见。"""
    findings = []
    sents = re.split(r'[。\n]+', statement_text or '')
    pat_amend = re.compile(r'(?:新增|新增加|加入|并入|补入|引入|增加了|添加了|补充了|写入)')
    pat_quote = re.compile(r'[「“]([^」”]{2,120})[」”]')
    pat_cnum = re.compile(r'(?:权利要求|权)\s*(\d+)')
    all_claims_norm = _norm_cmp('\n'.join(claims.values()))
    seen = set()

    for sent in sents:
        s = sent.strip()
        if not s or not pat_amend.search(s):
            continue
        if re.search(r'(?:未新增|未并入|未修改|不新增|不修改|无需新增|并未加入|没有加入|没有新增)', s):
            continue
        quotes = pat_quote.findall(s)
        if not quotes:
            continue
        cnums = [int(x) for x in pat_cnum.findall(s) if int(x) in claims]
        for q in quotes:
            qn = _norm_cmp(q)
            if len(qn) < 2:
                continue
            key = (tuple(cnums), qn)
            if key in seen:
                continue
            if cnums:
                target_norm = _norm_cmp('\n'.join(claims[n] for n in cnums))
                if qn not in target_norm:
                    seen.add(key)
                    findings.append({
                        'rule': 'A4_UNSYNCED_AMEND', 'level': 'hard', 'name': '文不对题',
                        'claim': cnums[0],
                        'snippet': f'「{q}」← {s[:60]}',
                        'detail': f'意见陈述书声称在权利要求{cnums}新增/并入“{q}”，但修改后对应权项正文未见该特征',
                        'fix': '确认修改后权利要求正文是否漏合入，或修正意见陈述书中的表述',
                        'basis': '修改文本与意见陈述书一致性',
                    })
            else:
                if qn not in all_claims_norm:
                    seen.add(key)
                    findings.append({
                        'rule': 'A4_UNSYNCED_AMEND', 'level': 'warn', 'name': '疑似文不对题',
                        'claim': 0,
                        'snippet': f'「{q}」← {s[:60]}',
                        'detail': f'意见陈述书声称新增/并入“{q}”（未点明权项号），但修改后全部权利要求中均未见该特征',
                        'fix': '核对修改后权利要求正文与意见陈述书是否一致',
                        'basis': '修改文本与意见陈述书一致性',
                    })
    return findings


def check_unreviewed_claims(claims: dict[int, str], oa_text: str) -> tuple[list[int], list[dict]]:
    """扫描当前权利要求中未被 OA 通知书评述/提及的从属权项。"""
    reviewed: set[int] = set()
    s = (oa_text or '').translate(str.maketrans('０１２３４５６７８９－～—–', '0123456789----'))
    pat = re.compile(r'权利要求\s*([\d\s、，,和及与或至到\-]+)')
    for m in pat.finditer(s):
        for n in parse_claim_nums(m.group(1)):
            if n in claims:
                reviewed.add(n)
    unreviewed = [n for n in sorted(claims.keys()) if n not in reviewed]
    findings = []
    if reviewed and unreviewed:
        findings.append({
            'rule': 'U1_UNREVIEWED', 'level': 'info', 'name': '审漏从权提示',
            'claim': unreviewed[0],
            'snippet': f'已评述/提及：{sorted(reviewed)}；未提及：{unreviewed}',
            'detail': f'当前共 {len(claims)} 项权利要求，通知书未提及权利要求 {unreviewed}（请核实是否未被否定，可作保底退路）',
            'fix': '人工回查通知书全文确认这些权项是否未被评述或已被认可具备创造性',
            'basis': '审查意见覆盖核对',
        })
    return unreviewed, findings


def run_checks(claims_text: str, oa_text: str | None = None, statement_text: str | None = None) -> dict:
    claims = split_claims_basic(claims_text)
    if not claims:
        raise ValueError('未能从权利要求文件中解析出任何权项（支持 1. / 1、 / 权利要求1： 格式）')
    findings: list[dict] = []
    f_multi, ref_map = check_multi_and_refs(claims)
    findings.extend(f_multi)
    findings.extend(check_antecedents(claims, ref_map))
    findings.extend(check_term_drift(claims))
    if statement_text is not None:
        findings.extend(check_statement_sync(claims, statement_text))
    unreviewed: list[int] = []
    if oa_text is not None:
        unreviewed, f_unrev = check_unreviewed_claims(claims, oa_text)
        findings.extend(f_unrev)
    hard = [f for f in findings if f['level'] == 'hard']
    warn = [f for f in findings if f['level'] == 'warn']
    info = [f for f in findings if f['level'] == 'info']
    return {
        'claims_count': len(claims),
        'claims_nums': sorted(claims.keys()),
        'unreviewed_claims': unreviewed,
        'summary': {'hard': len(hard), 'warn': len(warn), 'info': len(info)},
        'findings': findings,
    }


def format_markdown(name: str, report: dict) -> str:
    sm = report['summary']
    rows = [
        '# 权利要求修改防呆与审漏检查报告', '',
        f'- 文件：{name}（解析出 {report["claims_count"]} 项权项：{report["claims_nums"]}）',
        f'- 硬伤 {sm["hard"]} 项｜提示 {sm["warn"]} 项｜信息 {sm["info"]} 项',
        '',
    ]
    found = report['findings']
    if found:
        rows += ['| # | 级别 | 规则 | 权项 | 片段 | 说明 | 建议 | 依据 |',
                 '|---|---|---|---|---|---|---|---|']
        esc = lambda t: str(t).replace('|', r'\|').replace('\n', ' ')
        for i, f in enumerate(found, 1):
            c = f'权{f["claim"]}' if f['claim'] else '全文'
            rows.append(
                f"| {i} | {f['level']} | {f['rule']} {f['name']} | {c} | "
                f"{esc(f['snippet'])} | {esc(f['detail'])} | {esc(f['fix'])} | {esc(f['basis'])} |"
            )
        rows.append('')
    else:
        rows += ['未发现多引多、引用失效、术语微差、文不对题或审漏从权问题。', '']
    return '\n'.join(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description='权利要求修改防呆与审漏从权检查器')
    ap.add_argument('claims', help='修改后（或当前有效）权利要求文件 (.md/.txt)')
    ap.add_argument('--oa', help='审查意见通知书文本（可选，用于审漏从权扫描）')
    ap.add_argument('--statement', help='意见陈述书草稿（可选，用于文不对题核查）')
    ap.add_argument('--json', action='store_true', help='以 JSON 格式输出')
    ap.add_argument('--out', help='输出报告路径（拒绝覆盖输入文件）')
    args = ap.parse_args()

    cpath = Path(args.claims)
    if not cpath.is_file():
        print(f'错误: 找不到权利要求文件: {cpath}', file=sys.stderr)
        return EXIT_INPUT
    in_paths = {cpath.resolve()}
    oa_text = None
    if args.oa:
        op = Path(args.oa)
        if not op.is_file():
            print(f'错误: 找不到通知书文件: {op}', file=sys.stderr)
            return EXIT_INPUT
        in_paths.add(op.resolve())
        oa_text = op.read_text(encoding='utf-8')
    stmt_text = None
    if args.statement:
        sp = Path(args.statement)
        if not sp.is_file():
            print(f'错误: 找不到意见陈述书文件: {sp}', file=sys.stderr)
            return EXIT_INPUT
        in_paths.add(sp.resolve())
        stmt_text = sp.read_text(encoding='utf-8')

    try:
        report = run_checks(cpath.read_text(encoding='utf-8'), oa_text, stmt_text)
    except ValueError as exc:
        print(f'错误: {exc}', file=sys.stderr)
        return EXIT_INPUT

    out = json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_markdown(cpath.name, report)
    if args.out:
        outp = Path(args.out)
        if outp.resolve() in in_paths:
            print('错误: 输出路径与输入文件相同，拒绝覆盖', file=sys.stderr)
            return EXIT_INPUT
        outp.parent.mkdir(parents=True, exist_ok=True)
        outp.write_text(out, encoding='utf-8')
        sm = report['summary']
        print(f'硬伤 {sm["hard"]}｜提示 {sm["warn"]}｜信息 {sm["info"]}｜报告: {outp}')
    else:
        print(out)
    return EXIT_DEFECT if report['summary']['hard'] > 0 else EXIT_OK


if __name__ == '__main__':
    sys.exit(main())

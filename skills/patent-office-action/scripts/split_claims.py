#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""split_claims.py — 权利要求机械切分 + 严格 JSON 核销

职责：把权利要求书按顶层分号/句号机械切分为特征清单，供特征对比表逐条核销。

切分是**机械的**（只按分隔符和括号深度），因此：
  - 不删除任何正文符号（| > * 等原样保留，避免把「大于」的 > 或公式里的 * 吃掉）；
  - 机械切分不等于切分正确：特征边界是否符合权利要求的语义结构，须人工确认；
  - 本工具不做语义认定，也不宣称「零幻觉」。

规则：
  1. 权项识别：行首「N.」「N、」「N．」或「权利要求N」（可带 md 标题/段号前缀）。
  2. 特征切分：仅在括号（（）【】[]「」）深度为 0 处按 ；;。． 切分。
  3. 独/从权：只依据**明确引用关系**（如「根据权利要求1所述」「如权利要求1-3任一项所述」）。
     不再使用「其特征在于」判定；未见明确引用关系且非首项 → unknown，交人工确认。
  4. 结构异常 → 退出 2：重号、倒序、括号失衡、引用自身、引用编号大于自身、引用不存在的权项。
  5. --check 只接受严格 JSON 数组核销（旧的前 12 字文本匹配已废除）：
       [{"id": "C1-F1", "status": "mapped", "reason": "...", "location": "..."}]
     - mapped 必须同时给 location + reason；
     - excluded 只表示「已记录例外」，**不自动免除比较**，仍需人工/法律确认；
     - 空/重复/未知 id、缺 reason、非法 status、mapped 缺 location → 退出 2；
     - 存在未被 mapped 的特征（含 excluded）→ 退出 1。
     注意：结构覆盖（每条特征都有记录）不能证明实质论证充分性。

用法：
  python split_claims.py CN115842053A_权利要求.md --outdir <目录>
  python split_claims.py CN115842053A_权利要求.md --check <coverage.json> --outdir <目录>

输出：
  {stem}_features.json — 特征清单（claim/role/role_basis/refs/features）
  {stem}_ledger.md     — 核销表（--check 时附核销结果列）
退出码：0 全部 mapped；1 存在未核销/仅记录例外；2 输入或结构错误。
"""
import argparse
import json
import re
import sys
from pathlib import Path

EXIT_OK, EXIT_DEFECT, EXIT_INPUT = 0, 1, 2

_D = r'0-9０-９'
CLAIM_HEAD_RE = re.compile(
    r'^[ \t]*(?:#{1,6}[ \t]*)?'
    r'(?:[［\[【]\s*[%s]{3,5}\s*[］\]】][ \t]*)?'
    r'(?:权利要求[ \t]*(?P<w>[%s]{1,3})|(?P<n>[%s]{1,3}))'
    r'[ \t]*[.、．](?:[ \t]+|(?=[^%s]))' % (_D, _D, _D, _D))
LEAD_PARA_RE = re.compile(r'^[ \t]*[［\[【]\s*[%s]{3,5}\s*[］\]】][ \t]*' % _D)

OPEN_BR = '（([【「'
CLOSE_BR = '）)]】」'
SPLIT_CHARS = '；;。．'

# 区间符（连续范围）与列举符（逐项罗列）语义不同，必须分开解析：
#   「权利要求1-3」= 1,2,3；「权利要求1、3」= 1,3；「权利要求1、2或3」= 1,2,3。
# 混用会把「1、3」展开成 1,2,3（凭空多出权项），也会把「1、2或3」截成 1,2（丢权项）。
_REF_SEQ = r'[0-9０-９]{1,3}'
REF_RANGE_RE = re.compile(
    rf'权利要求[ \t]*({_REF_SEQ})[ \t]*[-~～至到][ \t]*({_REF_SEQ})')
REF_LIST_RE = re.compile(
    rf'权利要求[ \t]*{_REF_SEQ}(?:[ \t]*[、,，或和][ \t]*{_REF_SEQ})+')
_REF_SEQ_RE = re.compile(_REF_SEQ)
REF_NUM_RE = re.compile(r'权利要求[ \t]*([0-9０-９]{1,3})')
GENERIC_REF_RE = re.compile(
    r'(?:前述|上述|前面)[ \t]*(?:任一项?|任意一项)?[ \t]*权利要求'
    r'|任一[ \t]*权利要求')

LEDGER_NOTE = ('> 说明：切分为机械切分，特征边界是否成立须人工确认；'
               '结构覆盖（每条特征都有记录）不等于实质论证充分。'
               'excluded 仅表示已记录例外，不自动免除比较。')


class InputError(Exception):
    """输入/用法错误 → 退出码 2。"""


class ClaimStructureError(InputError):
    """权利要求结构异常 → 退出码 2。"""

    def __init__(self, issues):
        super().__init__('权利要求结构异常: ' + '; '.join(issues))
        self.issues = issues


def read_text(path: Path) -> str:
    # utf-8-sig：Windows/Word 导出的稿件常带 BOM，BOM 会让首行「1.」「权利要求1」匹配不上
    try:
        return path.read_text(encoding='utf-8-sig', errors='replace')
    except OSError as exc:
        raise InputError(f'无法读取文件 {path}: {exc}') from exc


def _to_int(s: str) -> int:
    return int(s)


def bracket_issues(text: str):
    """括号配对检查（正文符号一律不删，只做配对判定）。"""
    depth = 0
    for ch in text:
        if ch in OPEN_BR:
            depth += 1
        elif ch in CLOSE_BR:
            if depth == 0:
                return [f'存在未配对的右括号「{ch}」']
            depth -= 1
    if depth:
        return [f'存在 {depth} 个未闭合的左括号']
    return []


def parse_claims_ex(text: str):
    """严格解析权利要求书。返回 (claims, issues)。

    claims: [(权项号, 权项文本)]，保持文件出现顺序（不排序，以便发现倒序）
    issues: 结构异常列表（重号/倒序/括号失衡/无可解析权项）
    """
    claims, issues = [], []
    cur_no, cur_lines, seen = None, [], []
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        m = CLAIM_HEAD_RE.match(line)
        if m:
            if cur_no is not None:
                claims.append((cur_no, '\n'.join(cur_lines).strip()))
            no = _to_int(m.group('w') or m.group('n'))
            if no in seen:
                issues.append(f'权项号 {no} 重复出现')
            elif seen and no <= seen[-1]:
                issues.append(f'权项顺序倒序/非递增: {seen[-1]} → {no}')
            seen.append(no)
            cur_no, cur_lines = no, [line[m.end():]]
        elif cur_no is not None:
            # 段号标记属结构元数据，仅在行首剥离；其余正文符号原样保留
            cur_lines.append(LEAD_PARA_RE.sub('', line))
    if cur_no is not None:
        claims.append((cur_no, '\n'.join(cur_lines).strip()))
    claims = [(n, t) for n, t in claims if t]
    if not claims:
        issues.append('未解析到任何权利要求（需行首「N.」或「权利要求N」）')
    for no, txt in claims:
        for it in bracket_issues(txt):
            issues.append(f'权项 {no} {it}')
    return claims, issues


def parse_claims(text: str):
    """严格解析；存在结构异常时抛 ClaimStructureError。"""
    claims, issues = parse_claims_ex(text)
    if issues:
        raise ClaimStructureError(issues)
    return claims


def split_features(claim_text: str):
    """顶层（括号深度 0）按 ；;。． 切分，正文符号原样保留。"""
    feats, buf, depth = [], [], 0
    for ch in claim_text:
        if ch in OPEN_BR:
            depth += 1
        elif ch in CLOSE_BR:
            depth = max(0, depth - 1)
        if ch in SPLIT_CHARS and depth == 0:
            f = ''.join(buf).strip()
            if f:
                feats.append(f)
            buf = []
        else:
            buf.append(ch)
    tail = ''.join(buf).strip()
    if tail:
        feats.append(tail)
    return feats


def extract_refs(text: str):
    """提取明确引用关系。返回 (refs 排序列表, 是否有无编号的概括引用)。"""
    refs, consumed = set(), []
    for m in REF_RANGE_RE.finditer(text):
        consumed.append(m.span())
        a, b = _to_int(m.group(1)), _to_int(m.group(2))
        if a <= b and b - a <= 50:
            refs.update(range(a, b + 1))
        else:
            refs.update({a, b})
    # 列举式（「1、3」「1、2或3」）只取列出的号码，不展开成区间
    for m in REF_LIST_RE.finditer(text):
        if any(s <= m.start() < e for s, e in consumed):
            continue
        consumed.append(m.span())
        refs.update(_to_int(x) for x in _REF_SEQ_RE.findall(m.group(0)))
    for m in REF_NUM_RE.finditer(text):
        if any(s <= m.start() < e for s, e in consumed):
            continue
        refs.add(_to_int(m.group(1)))
    return sorted(refs), bool(GENERIC_REF_RE.search(text))


def build(claims):
    """构建特征清单。role 只由引用关系机械判定，不做语义认定。"""
    nums = [n for n, _ in claims]
    first = nums[0] if nums else None
    out = []
    for no, text in claims:
        refs, generic = extract_refs(text)
        issues = []
        if no in refs:
            issues.append(f'权项 {no} 引用自身')
        higher = [r for r in refs if r > no]
        if higher:
            issues.append(f'权项 {no} 引用了编号大于自身的权项 {higher}')
        missing = [r for r in refs if r not in nums]
        if missing:
            issues.append(f'权项 {no} 引用了不存在的权项 {missing}')
        if refs or generic:
            role = 'dependent'
            basis = ('明确引用关系：' + ('权利要求' + '、'.join(str(r) for r in refs)
                                        if refs else '前述权利要求（未给编号）'))
        elif no == first:
            role = 'independent'
            basis = '首项且未见明确引用关系（机械判定，非语义认定）'
        else:
            role = 'unknown'
            basis = '未见明确引用关系，独/从权须人工确认'
        out.append({
            'claim': no,
            'role': role,
            'role_basis': basis,
            'refs': refs,
            'issues': issues,
            'features': [{'id': f'C{no}-F{i}', 'text': f, 'claim': no, 'index': i}
                         for i, f in enumerate(split_features(text), 1)],
        })
    return out


def load_check(path: Path, valid_ids):
    """加载严格核销 JSON。返回 (mapped, excluded)。非法结构 → InputError。"""
    raw = read_text(path)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InputError(
            f'--check 只接受严格 JSON 数组（纯文本/纯段号不再作为核销依据）: {path} ({exc})') from exc
    if not isinstance(data, list):
        raise InputError('--check JSON 必须是数组')
    mapped, excluded, seen = {}, {}, set()
    for i, it in enumerate(data, 1):
        if not isinstance(it, dict):
            raise InputError(f'--check 第 {i} 项不是对象')
        fid = str(it.get('id') or '').strip()
        status = str(it.get('status') or '').strip()
        reason = str(it.get('reason') or '').strip()
        location = str(it.get('location') or '').strip()
        if not fid:
            raise InputError(f'--check 第 {i} 项缺 id')
        if fid in seen:
            raise InputError(f'--check id 重复: {fid}')
        seen.add(fid)
        if fid not in valid_ids:
            raise InputError(f'--check 含未知特征 id: {fid}')
        if status not in ('mapped', 'excluded'):
            raise InputError(f'--check id {fid} 的 status 非法: {status or "(空)"}'
                             '（只允许 mapped / excluded）')
        if not reason:
            raise InputError(f'--check id {fid} 缺 reason（理由必填）')
        if status == 'mapped':
            if not location:
                raise InputError(f'--check id {fid} status=mapped 但缺 location（定位必填）')
            mapped[fid] = {'reason': reason, 'location': location}
        else:
            excluded[fid] = {'reason': reason, 'location': location}
    return mapped, excluded


def _check_out_paths(paths, inputs):
    for out in paths:
        for i in inputs:
            if out.resolve() == Path(i).resolve():
                raise InputError(f'输出路径与输入文件相同，拒绝覆盖输入: {out}')


def _main() -> int:
    ap = argparse.ArgumentParser(description='权利要求特征机械切分 + 严格 JSON 核销')
    ap.add_argument('claims_file', help='权利要求书文件（md/txt）')
    ap.add_argument('--check', help='核销 JSON 数组（id/status/reason/location）')
    ap.add_argument('--outdir', help='输出目录（默认与输入文件同目录）')
    args = ap.parse_args()

    src = Path(args.claims_file)
    if not src.is_file():
        raise InputError(f'文件不存在 {src}')
    claims, issues = parse_claims_ex(read_text(src))
    if issues:
        raise ClaimStructureError(issues)

    claim_features = build(claims)
    struct_issues = [f'{c["claim"]}: {i}' for c in claim_features for i in c['issues']]
    if struct_issues:
        raise ClaimStructureError(struct_issues)

    stem = src.stem
    outdir = Path(args.outdir) if args.outdir else src.parent
    outdir.mkdir(parents=True, exist_ok=True)
    json_path = outdir / f'{stem}_features.json'
    ledger_path = outdir / f'{stem}_ledger.md'
    inputs = [src] + ([args.check] if args.check else [])
    _check_out_paths([json_path, ledger_path], inputs)

    n_feats = sum(len(c['features']) for c in claim_features)
    n_ind = sum(1 for c in claim_features if c['role'] == 'independent')
    n_unk = sum(1 for c in claim_features if c['role'] == 'unknown')
    json_path.write_text(json.dumps(claim_features, ensure_ascii=False, indent=2), encoding='utf-8')

    mapped, excluded = {}, {}
    if args.check:
        chk = Path(args.check)
        if not chk.is_file():
            raise InputError(f'--check 文件不存在 {chk}')
        valid_ids = {f['id'] for c in claim_features for f in c['features']}
        mapped, excluded = load_check(chk, valid_ids)

    lines = [f'# 特征核销 ledger — {stem}', '',
             f'权利要求 {len(claim_features)} 项（机械判定独权 {n_ind}、待确认 {n_unk}）'
             f'｜特征 {n_feats} 条｜切分规则：顶层分号/句号（机械切分，非语义切分）', '',
             LEDGER_NOTE, '',
             '| 特征# | 权项 | 类型 | 判定依据 | 核销 | 定位 | 理由 | 特征内容 |',
             '|---|---|---|---|---|---|---|---|']
    uncovered = []
    for c in claim_features:
        for f in c['features']:
            if args.check:
                if f['id'] in mapped:
                    mark, loc, rsn = '[OK]', mapped[f['id']]['location'], mapped[f['id']]['reason']
                elif f['id'] in excluded:
                    mark, loc, rsn = '[EXCLUDED]', excluded[f['id']]['location'], excluded[f['id']]['reason']
                    uncovered.append(f)
                else:
                    mark, loc, rsn = '[MISSING]', '', ''
                    uncovered.append(f)
            else:
                mark, loc, rsn = '[ ]', '', ''
            role = {'independent': '独(机械)', 'dependent': '从(引用)',
                    'unknown': '待确认'}[c['role']]
            # 表格单元格：折叠换行并转义竖线，否则权利要求折行会撑破表体、多切列
            cell = re.sub(r'\s+', ' ', f['text']).replace('|', r'\|')
            lines.append(f"| {f['id']} | {c['claim']} | {role} | {c['role_basis']} "
                         f"| {mark} | {loc} | {rsn} "
                         f"| {cell[:60]}{'…' if len(cell) > 60 else ''} |")
    ledger_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    print(f'claims={len(claim_features)} (independent={n_ind} unknown={n_unk}) features={n_feats}')
    print(f'特征清单: {json_path}')
    print(f'核销表:   {ledger_path}')
    if not args.check:
        return EXIT_OK

    print(f'核销: mapped={len(mapped)} excluded={len(excluded)} 未核销={len(uncovered)}')
    for f in uncovered:
        why = '仅记录为例外，未自动免除比较' if f['id'] in excluded else '无核销记录'
        print(f'  [UNCOVERED] {f["id"]}（{why}）| {f["text"][:50]}')
    if uncovered:
        print('→ 未 mapped 的特征须在 <分析>① 特征对比表中补齐，或明确记录例外并由人工/法律确认；'
              '禁止静默遗漏。结构覆盖不等于论证充分。')
        return EXIT_DEFECT
    return EXIT_OK


def main() -> int:
    try:
        return _main()
    except InputError as exc:
        print(f'错误: {exc}', file=sys.stderr)
        return EXIT_INPUT
    except SystemExit:
        raise
    except Exception as exc:
        print(f'错误: 内部异常 {type(exc).__name__}: {exc}', file=sys.stderr)
        return EXIT_INPUT


if __name__ == '__main__':
    sys.exit(main())

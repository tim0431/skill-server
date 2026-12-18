#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_citations.py — 引用核验器（严格模式）

职责：核验「文档 + 段号 + 摘录」三元组，防止虚构引文、背号不背文。

核验规则（默认且唯一：严格）：
  1. 摘录必须**完整**出现在「指定文档的指定段落」内（NFKC 归一化 + 去空白后子串包含）。
     不再接受「取前 60/40/25 字命中即通过」的前缀回退——前缀命中不等于该段有这句话。
  2. 段号只在真实行首识别（可带 md 标题 / 引用 / 列表前缀；支持 【0023】 [0023] ［0023］）；
     正文中的交叉引用（如「参见[0023]」）不产生段落。段号在源文档内重复 → 结构异常，拒绝核验。
  3. doc 必须精确等于源文件名或文件 stem，不做包含/模糊匹配；匹配到多个 → 歧义，拒绝。
  4. 空摘录 / 缺段号 / 段号不存在 / 摘录不在该段 / 跨文档 → 一律非 0 退出。
  5. --src-dir 只收公开号样式源（可 D1_ 前缀，说明书/权利要求/description/claims 后缀）；
     更推荐用 --src 显式白名单。
  6. --scan 为辅助模式：先解析引用所属文档标识，再在该文档内核验。可识别的标识形态：
     D1/D2、公开号、中文正文的「对比文件1」「引例1」（规范化为 D1）、
     「原说明书」「本申请说明书」（规范化为 本申请说明书）、以及源文件名/stem 的字面出现。
     中文意见陈述书惯例写「对比文件1」而非「D1」，故用 --alias D1=<公开号前缀>
     把编号映射到实际落盘文件；同一公开号下并存「说明书/权利要求」时，用该引用的
     段号在场性自动消歧。解析不到标识且源不唯一 → 拒绝，绝不「到任意文档里找同一句」；
     确需兜底时显式传 --default-doc，使用情况记入报告 default_doc_used_for。

重要声明：文本匹配通过只表示「该字符串在该段落中出现过」，不代表该引用在法律上支持
待证事实。法律支持性、关联性判断必须由人工完成。

用法：
  # 模式A：显式引用清单 JSON（推荐）
  python verify_citations.py citations.json --src-dir <落盘目录>
  python verify_citations.py citations.json --src D1_说明书.md --src 本申请_说明书.md

  # 模式B（辅助）：扫描 <分析>/意见陈述 md，自动提取 [00XX]"引用指纹" 并核验
  #   中文正文写法用 --alias 把「对比文件1/2」映射到落盘公开号：
  python verify_citations.py --scan <分析或意见陈述.md> --src-dir <落盘目录> \
      --alias D1=CN1466709A --alias D2=CN110455799A --default-doc CN117098987A_说明书

citations.json 格式（doc 必须为精确文件名或 stem）：
  [{"doc": "CN115842053A_说明书", "para": "0023", "quote": "……"},
   {"doc": "D1_US20230090527A1_说明书", "para": "0054", "quote": "……"}]

退出码：
  0 = 全部引用通过；
  1 = 存在未通过的引用或未解析引用诊断（缺陷）；
  2 = 输入/用法错误（文件缺失、JSON 非法、无合规源、源文档段号重号、输出覆盖输入等）。
"""
import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

EXIT_OK, EXIT_DEFECT, EXIT_INPUT = 0, 1, 2

_D = r'0-9０-９'
MARK = r'[［\[【]\s*[%s]{3,5}\s*[］\]】]' % _D
MARK_CAP = r'[［\[【]\s*([%s]{3,5})\s*[］\]】]' % _D
PARA_INLINE_RE = re.compile(MARK)
# 真实行首段号：行首空白 + 可选 md 标题/引用/列表前缀 + 段号
# 行首空白含全角空格 U+3000 与 NBSP：Word/OCR 导出的中文 md 大量使用全角缩进，
# 只认半角空格/Tab 会把缩进段并入上一段（造成「背号不背文」仍判通过）。
SP = r'[ \t\u3000\u00a0]'
LINE_PARA_RE = re.compile(
    r'^' + SP + r'*(?:#{1,6}' + SP + r'*|[>+\-*]' + SP + r'*)*' + MARK_CAP)

# --src-dir 白名单样式：可 D1_ 前缀 + 公开号 + 可 说明书/权利要求/description/claims 后缀
PUB_STEM_RE = re.compile(
    r'^(?:'
    r'(?:D\d+_)?[A-Z]{2}\d{4,}[A-Z0-9]*(?:_(?:说明书|权利要求|description|claims))?'
    r'|'
    r'D\d+(?:_(?:说明书|权利要求|description|claims))?'
    r')$', re.IGNORECASE)

DOC_TOKEN_RE = re.compile(
    r'(?<![A-Za-z0-9])D\d+(?![A-Za-z0-9])'
    r'|(?<![A-Za-z0-9])[A-Z]{2}\d{4,}[A-Z0-9]*(?![A-Za-z0-9])')

# 中文正文里的文档标识。中文意见陈述书惯例写「对比文件1」而非「D1」，
# 不识别这一形态会导致 --scan 整篇报 DOC_UNKNOWN（--alias 因此无处可施）。
DOC_TOKEN_CJK_RE = re.compile(
    r'(?:对比文件|对比文献|引例|引证文件)\s*([0-9０-９]{1,2})'
    r'|(?:原始?说明书|本申请说明书|本案说明书|本申请原文)')

QUOTE_OPEN = '“"「『\'‘'
QUOTE_CLOSE = '”"」』\''
CONNECTOR_RE = re.compile(r'^[\s段落中内所是为记载公开描述说明教导披露揭示指出的了：:，,、]*$')
CITE_RE = re.compile(
    r'第?\s*' + MARK_CAP +
    r'\s*(?:段(?:落)?)?'
    r'(?:[（(][^（()）\n]{0,40}[)）])?'
    r'(?:中|内|所)?'
    r'(?:记载|载|公开|描述|说明|教导|披露|揭示|指出)?'
    r'(?:了|的|的是)?'
    r'\s*[:：]?\s*'
    r'[“"「『\'‘]'
    r'([^“”"「」『』\'\n]{1,400})'
    r'[”"」』\']')

DERIVED_SUFFIXES = ('_ledger.md', '_relevant_paras.md', '_check_report.json')
DISCLAIMER = ('文本匹配（子串命中）只说明该字符串出现在所核验的段落内，'
              '不代表该引用在法律上支持待证事实；法律支持性、关联性须人工判断。')


class InputError(Exception):
    """输入/用法错误 → 退出码 2。"""


def norm(s: str) -> str:
    """NFKC 归一化并去空白；保留正文中的交叉引用标记。"""
    s = unicodedata.normalize('NFKC', s)
    s = re.sub(r'\s+', '', s)
    return s


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8-sig', errors='replace')
    except OSError as exc:
        raise InputError(f'无法读取文件 {path}: {exc}') from exc


# 智慧芽等全文抓取常把若干段并成一行：「…available as BYK ™[0262]T410 is…」。
# 行内段号满足以下全部条件才视为段首并在此断行：文档本身有行首段号、该号未作为行首段号出现、
# 前面不是「paragraph / 段 / 参照 / and / ~ / 、」这类交叉引用语境。
_XREF_BEFORE = re.compile(
    r'(?i)(?:paragraphs?|paras?\.?|段落?|参见|参照|如|见|見|see|in|and|or|to|至|和|及|与|或|[~～\-–、,，])' + SP + r'*$')


def _split_inline_heads(lines):
    heads = set()
    for line in lines:
        m = LINE_PARA_RE.match(line)
        if m:
            heads.add(int(m.group(1)))
    if not heads:
        return lines
    out = []
    for line in lines:
        lead = LINE_PARA_RE.match(line)
        start = lead.end() if lead else 0
        cuts = []
        for m in re.finditer(MARK_CAP, line):
            if m.start() < start:
                continue
            n = int(m.group(1))
            if n in heads or _XREF_BEFORE.search(line[:m.start()]):
                continue
            heads.add(n)
            cuts.append(m.start())
        prev = 0
        for c in cuts:
            out.append(line[prev:c])
            prev = c
        out.append(line[prev:])
    return out


def parse_source(raw: str):
    """按真实行首段号切分。返回 (paras, duplicates)。

    paras: {int 段号: {'raw': 段文本, 'norm': 归一化段文本}}
    duplicates: 重复出现的段号列表（非空表示源文档结构异常）
    """
    lines = _split_inline_heads(raw.splitlines())
    entries = []
    for i, line in enumerate(lines):
        m = LINE_PARA_RE.match(line)
        if m:
            entries.append((i, m.group(1)))
    paras, dups = {}, []
    for idx, (lineno, num) in enumerate(entries):
        end = entries[idx + 1][0] if idx + 1 < len(entries) else len(lines)
        first_line = LINE_PARA_RE.sub('', lines[lineno], count=1)
        text = '\n'.join([first_line] + lines[lineno + 1:end])
        key = int(num)
        if key in paras:
            if key not in dups:
                dups.append(key)
            continue
        paras[key] = {'raw': text, 'norm': norm(text)}
    return paras, dups


def quote_in_para(quote: str, para: dict) -> bool:
    """严格判定：完整摘录（归一化后）是该段归一化文本的子串。"""
    q = norm(quote)
    if not q:
        return False
    return q in para['norm']


def resolve_exact(token: str, src_files):
    """精确匹配文件名或 stem。返回 (path, hits)。hits 长度 >1 表示歧义。"""
    t = norm(token)
    if not t:
        return None, []
    hits = [p for p in src_files if norm(p.name) == t or norm(p.stem) == t]
    if len(hits) == 1:
        return hits[0], hits
    return None, hits


def _stem_core(p: Path) -> str:
    s = norm(p.stem).upper()
    return re.sub(r'^D\d+_', '', s)


def canonical_token(m) -> str:
    """把中文正文里的文档标识规范化为可解析 token（对比文件1 → D1）。

    无编号的形态（原说明书 / 本申请说明书）统一为「本申请说明书」。
    """
    d = m.group(1)
    if d:
        return 'D' + str(int(unicodedata.normalize('NFKC', d)))
    return '本申请说明书'


def _pick_by_para(cands, para, cache):
    """同一公开号下并存「说明书」与「权利要求」时，用段号在场性消歧。

    段号只在源文档真实行首识别，权利要求书的权项编号不是段号，
    因此四位数段号通常只能落在一份文件里。无法收窄则原样返回（上层报歧义）。
    """
    if para is None or cache is None or len(cands) < 2:
        return cands
    digits = re.sub(r'\D', '', str(para))
    if not digits:
        return cands
    key = int(digits)
    present = []
    for p in cands:
        try:
            if key in _doc_cache_get(cache, p):
                present.append(p)
        except InputError:
            continue
    return present or cands


def resolve_token(token: str, src_files, para=None, cache=None, alias_map=None):
    """把文档标识解析为唯一源文件。返回 (path, hits, reason)。

    支持：精确文件名/stem、--alias 别名（如 D1=CN1466709A）、D1/D2 前缀、
    公开号（去掉 D1_ 前缀后前缀匹配）。同族同名时用 para 的段号在场性消歧。
    reason: '' | '歧义' | '未匹配'
    """
    path, hits = resolve_exact(token, src_files)
    if len(hits) == 1:
        return path, hits, ''
    if len(hits) > 1:
        return None, hits, '歧义'
    tok = norm(token or '')

    def finish(cands, narrow=False):
        # narrow 仅对 --alias 分支开放：别名是用户的显式声明，可在此范围内用
        # 段号在场性收窄同族的「说明书/权利要求」；正文里裸写的公开号仍按原契约
        # 判歧义拒绝（见 tests/test_evidence.py::test_scan_ambiguous_public_number_fails）。
        if narrow:
            cands = _pick_by_para(cands, para, cache)
        if len(cands) == 1:
            return cands[0], cands, ''
        return None, cands, ('歧义' if cands else '未匹配')

    amap = {norm(k): v for k, v in (alias_map or {}).items()}
    prefix = amap.get(tok)
    if prefix:
        up = norm(prefix).upper()
        return finish([p for p in src_files if _stem_core(p).startswith(up)],
                      narrow=True)

    m = re.fullmatch(r'[Dd](\d+)', tok)
    if m:
        prefix = f'D{m.group(1)}_'.upper()
        return finish([p for p in src_files
                       if norm(p.stem).upper().startswith(prefix)])
    if re.fullmatch(r'[A-Za-z]{2}\d{4,}[A-Za-z0-9]*', tok):
        pat = re.compile(r'^' + re.escape(tok.upper()) + r'(?![0-9A-Z])')
        return finish([p for p in src_files if pat.match(_stem_core(p))])
    return None, [], '未匹配'


def _quoted_spans(seg: str):
    """返回 seg 内成对引号覆盖的区间列表（未闭合时延到末尾）。

    只统计中文/西文双引号与直角引号，不统计单引号——英文撇号会被误当引号。
    """
    open_q, close_q = '“"「『', '”"」』'
    spans, start = [], -1
    for i, ch in enumerate(seg):
        if start < 0 and ch in open_q:
            start = i
        elif start >= 0 and ch in close_q:
            spans.append((start, i))
            start = -1
    if start >= 0:
        spans.append((start, len(seg)))
    return spans


def infer_doc_token(text: str, pos: int, src_files, window: int = 300,
                    alias_map=None):
    """从引用前的上下文中取「最近的一个」文档标识。找不到返回 None。

    识别：D1/D2、公开号、对比文件N/引例N（→D<N>）、原说明书/本申请说明书
    （→本申请说明书）、--alias 别名、源文件名/stem 的字面出现。
    取位置最靠后的一个——中文正文常写「对比文件1……本申请……第[00XX]段」，
    最近者才是该引用的归属。

    窗口起点须排除上一处引文的正文：引文里出现「本申请」「D2」是常态
    （如 D1 引文中含「本申请说明书中所称的装置」），若把引文正文当作上下文，
    会把本次引用错误归属到「本申请」。引号内的文字整体不参与归属判断，
    引号外的「对比文件1」仍可被后续引用继承。
    """
    start = max(0, pos - window)
    ctx = text[start:pos]
    quoted = _quoted_spans(ctx)
    best_pos, best_tok = -1, None

    def consider(idx, tok):
        nonlocal best_pos, best_tok
        if idx < 0:
            return
        if any(s <= idx < e for s, e in quoted):
            return  # 引号内是上一处引文的正文，不是本引用的归属线索
        if idx >= best_pos:
            best_pos, best_tok = idx, tok

    for m in DOC_TOKEN_RE.finditer(ctx):
        consider(m.start(), m.group(0))
    for m in DOC_TOKEN_CJK_RE.finditer(ctx):
        consider(m.start(), canonical_token(m))
    for p in src_files:
        for lit in (p.stem, p.name):
            if lit:
                consider(ctx.rfind(lit), lit)
    for k in (alias_map or {}):
        if k:
            consider(ctx.rfind(k), k)
    return best_tok


def scan_citations(text: str):
    """提取 [00XX]"摘录" 引用指纹。返回 (cites, diagnostics)。

    cites: [{'para','quote','start','end'}]
    diagnostics: [{'reason','snippet'}] —— 疑似引用但未被解析（漏解析必须可见）
    """
    cites, spans = [], []
    for m in CITE_RE.finditer(text):
        spans.append((m.start(), m.end()))
        cites.append({'para': m.group(1), 'quote': m.group(2).strip(),
                      'start': m.start(), 'end': m.end()})
    diagnostics = []
    for m in PARA_INLINE_RE.finditer(text):
        if any(s <= m.start() < e for s, e in spans):
            continue
        tail = text[m.end():m.end() + 440]
        j = next((i for i, ch in enumerate(tail) if ch in QUOTE_OPEN), -1)
        if j < 0 or not CONNECTOR_RE.match(tail[:j]):
            continue  # 正文交叉引用等，非引用指纹
        close = next((i for i, ch in enumerate(tail[j + 1:]) if ch in '”"」』\''), -1)
        if close < 0:
            reason = '疑似引用但引号未闭合或摘录为空——未解析，须人工核对'
        elif close == 0:
            reason = '疑似引用但摘录为空——未解析，须人工修正'
        else:
            reason = '疑似引用但格式未被识别（检查引号/长度/换行）——未解析'
        diagnostics.append({'reason': reason,
                            'snippet': re.sub(r'\s+', ' ', text[m.start():m.start() + 90])})
    return cites, diagnostics


def load_citations(path: Path):
    """加载引用清单，兼容 doc/source、para/paragraph、quote/text/src_text 字段名。"""
    raw = read_text(path)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InputError(f'引用清单不是合法 JSON: {path} ({exc})') from exc
    if isinstance(data, dict):
        data = data.get('citations', [])
    if not isinstance(data, list):
        raise InputError('引用清单必须是数组，或含 citations 数组的对象')
    rows = []
    for i, it in enumerate(data, 1):
        if not isinstance(it, dict):
            raise InputError(f'引用清单第 {i} 项不是对象')
        rows.append({
            'no': i,
            'doc': str(it.get('doc') or it.get('source') or '').strip(),
            'para': str(it.get('para') or it.get('paragraph') or '').strip(),
            'quote': str(it.get('quote') or it.get('text') or it.get('src_text') or '').strip(),
        })
    return rows


def collect_sources(args):
    """构建源文件列表。--src 为显式白名单；--src-dir 只收公开号样式源。

    去重按解析后的绝对路径比较：--src 用绝对路径、--src-dir 用相对路径时
    同一文件会被收录两次，导致每条引用都报 DOC_AMBIGUOUS。
    """
    src_files, excluded, seen = [], [], set()

    def add(p: Path):
        key = p.resolve()
        if key not in seen:
            seen.add(key)
            src_files.append(p)

    for s in args.src:
        p = Path(s)
        if not p.is_file():
            raise InputError(f'--src 指定的源文档不存在: {s}')
        add(p)
    if args.src_dir:
        d = Path(args.src_dir)
        if not d.is_dir():
            raise InputError(f'--src-dir 不是目录: {args.src_dir}')
        for p in sorted(d.glob('*.md')):
            if p.resolve() in seen:
                continue
            if PUB_STEM_RE.match(p.stem) and not p.name.endswith(DERIVED_SUFFIXES):
                add(p)
            else:
                excluded.append(p)
    if not src_files:
        hint = ''
        if excluded:
            hint = '；已排除非公开号样式文件: ' + ', '.join(p.name for p in excluded[:8])
        raise InputError('--src-dir 内没有合规的公开号样式源文档（可 D1_ 前缀，'
                         '说明书/权利要求/description/claims 后缀）；'
                         '建议改用 --src 显式白名单' + hint)
    return src_files, excluded


def _doc_cache_get(cache, path):
    if path not in cache:
        paras, dups = parse_source(read_text(path))
        if dups:
            raise InputError(
                f'源文档段号重复，结构异常，拒绝核验: {path.name} '
                f'(重复段号: {", ".join(str(d) for d in dups)})')
        if not paras:
            raise InputError(f'源文档未解析到任何行首段号: {path.name}')
        cache[path] = paras
    return cache[path]


def _verify_row(row, src_files, cache, hint_enabled=True, alias_map=None,
                default_doc=None):
    """核验单条引用，返回结果 dict（status != OK 即未通过）。"""
    res = dict(row)
    para_txt = re.sub(r'\D', '', str(row['para']))
    if not row['quote']:
        res.update(status='EMPTY_QUOTE', reason='摘录为空（引用指纹缺失）')
        return res
    if not para_txt:
        res.update(status='PARA_MISSING_INPUT', reason='未给出段号，无法定位到具体段落')
        return res

    path, hits = resolve_exact(row['doc'], src_files)
    if path is None:
        if len(hits) > 1:
            res.update(status='DOC_AMBIGUOUS',
                       reason=f'文档标识匹配到多个源文档（歧义），须改用精确文件名: {row["doc"]}',
                       candidates=[p.name for p in hits])
            return res
        # 非精确标识：走别名/前缀/公开号解析，并用段号在场性消歧
        path, _hits2, why = resolve_token(
            row['doc'] or (default_doc or ''), src_files,
            row.get('para'), cache, alias_map)
        if path is None and not row['doc'] and len(src_files) == 1:
            path = src_files[0]
        if path is None:
            res.update(status='DOC_NOT_FOUND',
                       reason=f'源文档未匹配到文件名/stem/别名: {row["doc"] or "(空)"}'
                              f'{"（" + why + "）" if why else ""}；'
                              f'不接受模糊/包含匹配，请改用精确文件名、stem 或 --alias')
            return res

    paras = _doc_cache_get(cache, path)
    res['src'] = path.name
    res['doc'] = path.stem
    key = int(para_txt)
    if key not in paras:
        res.update(status='PARA_MISSING',
                   reason=f'段号 [{para_txt}] 在该源文档中不存在（段号错误或文档错误）')
        return res
    if quote_in_para(row['quote'], paras[key]):
        res.update(status='OK')
        return res

    # 严格判定失败。给出「同一摘录是否出现在别处」的提示，但不改变判定。
    if hint_enabled:
        hint = []
        for p in src_files:
            if p == path:
                continue
            try:
                other = _doc_cache_get(cache, p)
            except InputError:
                continue
            for k, v in other.items():
                if norm(row['quote']) in v['norm']:
                    hint.append(f'{p.stem}[{k:04d}]')
                    break
        if hint:
            res['hint'] = ('仅提示，不改变本次判定：同一摘录亦出现在 '
                           + '、'.join(hint[:3]) + '（核对是否写错 doc/段号）')
    res.update(status='FAIL',
               reason='摘录未完整出现在指定文档的指定段落内（前缀命中不算通过）')
    return res


def _check_out_path(out_path: Path, inputs):
    for i in inputs:
        if out_path.resolve() == Path(i).resolve():
            raise InputError(f'输出路径与输入文件相同，拒绝覆盖输入: {out_path}')


def _write_report(out_path: Path, payload: dict):
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError as exc:
        raise InputError(f'无法写出报告 {out_path}: {exc}') from exc


def _main() -> int:
    ap = argparse.ArgumentParser(
        description='引用核验器（严格）：摘录必须完整落在指定文档的指定段落内')
    ap.add_argument('citations', nargs='?', help='引用清单 JSON（doc/para/quote 数组）；与 --scan 二选一')
    ap.add_argument('--scan', help='辅助模式：从 md 文件自动提取 [00XX]"摘录" 引用指纹')
    ap.add_argument('--src-dir', help='落盘 md 目录（只收公开号样式源；更推荐 --src 显式白名单）')
    ap.add_argument('--src', action='append', default=[], help='源文档路径（可多次，显式白名单）')
    ap.add_argument('--alias', action='append', default=[],
                    help='文档标识别名，形如 --alias D1=CN1466709A（可多次）。'
                         '正文写「对比文件1」时脚本规范化为 D1，再按此映射定位源文件')
    ap.add_argument('--default-doc', dest='default_doc',
                    help='正文未写文档标识时的兜底文档（别名或精确 stem）；'
                         '使用情况会记入报告的 default_doc_used_for，不静默生效')
    ap.add_argument('--out', help='报告输出路径（默认 citations_verify.json）')
    args = ap.parse_args()

    if args.scan and args.citations:
        raise InputError('--scan 与 citations.json 位置参数不能同时使用；'
                         '多个待扫描文件请分别多次调用 --scan')

    alias_map = {}
    for a in args.alias:
        if '=' not in a:
            raise InputError(f'--alias 格式应为 标识=公开号前缀，例如 D1=CN1466709A: {a}')
        k, v = a.split('=', 1)
        k, v = k.strip(), v.strip()
        if not k or not v:
            raise InputError(f'--alias 格式应为 标识=公开号前缀，例如 D1=CN1466709A: {a}')
        alias_map[k] = v

    # --default-doc 同时兼作「原说明书/本申请说明书」这一规范化标识的落点：
    # 中文正文常写「原说明书第[00XX]段」，未显式 --alias 时不该因此判 DOC_NOT_FOUND。
    if args.default_doc and '本申请说明书' not in alias_map:
        alias_map['本申请说明书'] = args.default_doc

    src_files, excluded = collect_sources(args)
    cache = {}
    default_doc_used = []

    if args.scan:
        scan_path = Path(args.scan)
        if not scan_path.is_file():
            raise InputError(f'扫描文件不存在 {scan_path}')
        src_files = [p for p in src_files
                     if p.resolve() != scan_path.resolve()
                     and not p.name.endswith(DERIVED_SUFFIXES)]
        if not src_files:
            raise InputError('排除被扫描文件后没有可用源文档（--src-dir/--src）')
        text = read_text(scan_path)
        cites, diagnostics = scan_citations(text)
        if not cites:
            raise InputError('未提取到任何引用指纹（格式 [00XX]"摘录"）——'
                             '检查 <分析> 是否按引用指纹规则撰写')
        rows = []
        for i, c in enumerate(cites, 1):
            token = infer_doc_token(text, c['start'], src_files,
                                    alias_map=alias_map)
            if not token and args.default_doc:
                token = args.default_doc
                default_doc_used.append(i)
            if token:
                path, hits, why = resolve_token(token, src_files, c['para'],
                                                cache, alias_map)
                if path is None:
                    rows.append({'no': i, 'doc': token, 'para': c['para'],
                                 'quote': c['quote'],
                                 'status': 'DOC_AMBIGUOUS' if why == '歧义' else 'DOC_NOT_FOUND',
                                 'reason': (f'文档标识 {token} 匹配到多个源文档（歧义），'
                                            '须用 --alias 指定到具体公开号，或改用精确文件名'
                                            if why == '歧义'
                                            else f'文档标识 {token} 未匹配到任何源文档'
                                                 '（可用 --alias ' + token + '=<公开号前缀> 指定）')})
                    continue
                doc = path.stem
            elif len(src_files) == 1:
                doc = src_files[0].stem
            else:
                rows.append({'no': i, 'doc': '(未给出文档标识)', 'para': c['para'],
                             'quote': c['quote'], 'status': 'DOC_UNKNOWN',
                             'reason': '引用前未见 D1/D2/对比文件N/公开号或精确文件标识，'
                                       '且源文档不唯一；拒绝在任意文档中寻找同一句，'
                                       '请改用 JSON、--alias 或 --default-doc'})
                continue
            rows.append({'no': i, 'doc': doc, 'para': c['para'], 'quote': c['quote']})
        base_path = scan_path
    else:
        if not args.citations:
            raise InputError('需提供 citations.json 或 --scan <md>')
        cit_path = Path(args.citations)
        if not cit_path.is_file():
            raise InputError(f'引用清单不存在 {cit_path}')
        rows = load_citations(cit_path)
        diagnostics = []
        base_path = cit_path

    if not rows:
        raise InputError('引用清单为空')

    out_path = Path(args.out) if args.out else base_path.parent / 'citations_verify.json'
    _check_out_path(out_path, [base_path] + src_files)

    cache, results = cache, []
    for r in rows:
        if r.get('status'):
            results.append(dict(r))
            continue
        results.append(_verify_row(r, src_files, cache,
                                   alias_map=alias_map,
                                   default_doc=args.default_doc))

    n_ok = sum(1 for x in results if x['status'] == 'OK')
    failed = [x for x in results if x['status'] != 'OK']
    payload = {
        'strict': True,
        'mode': 'scan' if args.scan else 'json',
        'summary': {
            'total': len(results),
            'ok': n_ok,
            'failed': len(failed),
            'unparsed_citations': len(diagnostics),
            'src_docs': [p.name for p in src_files],
            'src_dir_excluded': [p.name for p in excluded],
            'aliases': dict(alias_map),
            'default_doc': args.default_doc,
            'default_doc_used_for': default_doc_used,
        },
        'disclaimer': DISCLAIMER,
        'diagnostics': diagnostics,
        'results': results,
    }
    _write_report(out_path, payload)

    print(f"total={len(results)} ok={n_ok} failed={len(failed)} "
          f"unparsed={len(diagnostics)}")
    print(f"报告: {out_path}")
    print(f"说明: {DISCLAIMER}")
    for x in failed:
        print(f"  [{x['status']}] #{x['no']} {x['doc']} [{x['para']}] | "
              f"{x['quote'][:50]} | {x.get('reason', '')}")
    for d in diagnostics:
        print(f"  [UNPARSED] {d['reason']} | {d['snippet'][:70]}")
    return EXIT_DEFECT if (failed or diagnostics) else EXIT_OK


def main() -> int:
    try:
        return _main()
    except InputError as exc:
        print(f'错误: {exc}', file=sys.stderr)
        return EXIT_INPUT
    except SystemExit:
        raise
    except Exception as exc:  # 避免 Traceback 外泄
        print(f'错误: 内部异常 {type(exc).__name__}: {exc}', file=sys.stderr)
        return EXIT_INPUT


if __name__ == '__main__':
    sys.exit(main())

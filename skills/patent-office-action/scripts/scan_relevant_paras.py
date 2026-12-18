#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scan_relevant_paras.py — 对比文件相关段落扫描核销

职责：以争议特征关键词扫描对比文件落盘 md，命中段落生成核销 ledger——每条命中段落
必须在 <分析> 中被处理（引用论证，或明确标注不相关+理由），防止漏读反向教导。

分段规则：
  - 只在**真实行首**识别段号（可带 md 标题/引用/列表前缀；支持 【0023】 [0023] ［0023］）；
    正文中的交叉引用（如「参见[0001]」）不产生新段落。
  - 源文档完全没有行首段号时，按空行分段并分配 L 编号（L0001…），同时给出警示：
    L 编号不是原文段号，须人工确认。
  - 段号重复 → 结构异常，退出 2。

核销规则（--check 只接受严格 JSON 数组）：
  [{"doc": "D1_CN000000001A_说明书", "para": "0002",
    "status": "cited", "reason": "...", "location": "..."}]
  - doc 必须是本次扫描文档的精确文件名或 stem；错误文档 → 退出 2；
  - para 必须在本次命中段落内（未命中该扫描结果）→ 退出 2；
  - 重复 para、status 非法、reason/location 缺失 → 退出 2；
  - 命中段落无核销记录 → 退出 1；
  - 纯段号文本（例如只写「[0002]」）不再构成核销依据。

重要声明：未命中关键词不等于该段落与争议无关，也不代表已完整阅读；
核销只证明「该命中段落已被记录处理」，不证明阅读或检索的充分性。

用法：
  python scan_relevant_paras.py D1_说明书.md --keywords "传感器,检测,温度"
  python scan_relevant_paras.py D1_说明书.md --keywords "传感器" --check <coverage.json>

输出：
  {stem}_relevant_paras.md   — 核销表
  {stem}_relevant_paras.json — 机器可读清单
退出码：0 无遗漏；1 存在未处理命中段落；2 输入/结构错误。
"""
import argparse
import json
import re
import sys
from pathlib import Path

EXIT_OK, EXIT_DEFECT, EXIT_INPUT = 0, 1, 2

_D = r'0-9０-９'
MARK = r'[［\[【]\s*[%s]{3,5}\s*[］\]】]' % _D
MARK_CAP = r'[［\[【]\s*([%s]{3,5})\s*[］\]】]' % _D
LINE_PARA_RE = re.compile(r'^[ \t]*(?:#{1,6}[ \t]*|[>+\-*][ \t]*)*' + MARK_CAP)

DISCLAIMER = ('未命中关键词不等于该段落与争议无关，也不代表已完整阅读；'
              '核销只证明命中段落已被记录处理，不证明阅读/检索充分性。')


class InputError(Exception):
    """输入/用法错误 → 退出码 2。"""


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8-sig', errors='replace')
    except OSError as exc:
        raise InputError(f'无法读取文件 {path}: {exc}') from exc


def norm(s: str) -> str:
    return re.sub(r'\s+', '', s)


def parse_paragraphs(text: str):
    """按真实行首段号切分。返回 (paras, warnings, numbering)。

    paras: [(段号字符串, 段文本)]；无段号时按空行分段并使用 L 编号。
    numbering: 'para' | 'L' | 'mixed'
    """
    lines = text.splitlines()
    entries = []
    for i, line in enumerate(lines):
        m = LINE_PARA_RE.match(line)
        if m:
            entries.append((i, m.group(1)))
    paras, warnings = [], []
    if entries:
        seen, dups = set(), []
        for _, num in entries:
            key = int(num)
            if key in seen:
                if key not in dups:
                    dups.append(key)
            seen.add(key)
        if dups:
            raise InputError('源文档段号重复，结构异常，拒绝扫描: '
                             + ', '.join(str(d) for d in dups))
        first_line = entries[0][0]
        preamble = '\n'.join(lines[:first_line]).strip()
        if preamble:
            paras.append(('L0001', preamble))
            warnings.append('首个段号标记前存在无段号内容，已按 L0001 编号（L 编号非原文段号）')
        for idx, (lineno, num) in enumerate(entries):
            end = entries[idx + 1][0] if idx + 1 < len(entries) else len(lines)
            paras.append((num, '\n'.join(lines[lineno:end])))
        numbering = 'mixed' if preamble else 'para'
    else:
        for i, seg in enumerate(re.split(r'\n\s*\n', text), 1):
            seg = seg.strip()
            if seg:
                paras.append((f'L{i:04d}', seg))
        numbering = 'L'
        if paras:
            warnings.append('源文档无行首段号，已按空行分段并使用 L 编号'
                            '（L 编号非原文段号，须人工确认）')
    return paras, warnings, numbering


def load_keywords(args):
    """关键词加载：纯数字/纯符号关键词一律忽略（不能作为争议特征关键词）。"""
    kws = []
    for k in re.split(r'[,，;；\s]+', args.keywords or ''):
        k = k.strip()
        if k:
            kws.append(k)
    if args.keywords_file:
        p = Path(args.keywords_file)
        if not p.is_file():
            raise InputError(f'关键词文件不存在 {p}')
        for ln in read_text(p).splitlines():
            ln = ln.strip()
            if ln and not ln.startswith('#'):
                kws.append(ln)
    seen, out, dropped = set(), [], []
    for k in kws:
        if k in seen:
            continue
        seen.add(k)
        # 有效关键词字符：拉丁/汉字/平假名/片假名/谚文（日文关键词如「タッチパネル」
        # 原被误判为纯符号而忽略——189734 案实测发现）
        if not re.search(r'[A-Za-z\u4e00-\u9fff\u3040-\u30ff\uAC00-\uD7AF]', k):
            dropped.append(k)
            continue
        out.append(k)
    return out, dropped


def load_check(path: Path, doc_name: str, doc_stem: str, hit_paras):
    """加载严格核销 JSON。返回 {para: {'status','reason','location'}}。"""
    raw = read_text(path)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InputError(
            f'--check 只接受严格 JSON 数组（纯段号文本不再作为核销依据）: {path} ({exc})') from exc
    if not isinstance(data, list):
        raise InputError('--check JSON 必须是数组')
    ok_docs = {norm(doc_name), norm(doc_stem)}
    handled, seen = {}, set()
    for i, it in enumerate(data, 1):
        if not isinstance(it, dict):
            raise InputError(f'--check 第 {i} 项不是对象')
        doc = str(it.get('doc') or '').strip()
        para = str(it.get('para') or '').strip()
        status = str(it.get('status') or '').strip()
        reason = str(it.get('reason') or '').strip()
        location = str(it.get('location') or '').strip()
        if norm(doc) not in ok_docs:
            raise InputError(f'--check 第 {i} 项 doc 与本次扫描文档不符: '
                             f'{doc or "(空)"}（应为 {doc_name} 或 {doc_stem}）')
        if not para:
            raise InputError(f'--check 第 {i} 项缺 para')
        if para not in hit_paras:
            raise InputError(f'--check 第 {i} 项 para={para} 未命中本次扫描结果'
                             '（可能核销的是另一次扫描）')
        if para in seen:
            raise InputError(f'--check para 重复: {para}')
        seen.add(para)
        if status not in ('cited', 'irrelevant'):
            raise InputError(f'--check para={para} 的 status 非法: {status or "(空)"}'
                             '（只允许 cited / irrelevant）')
        if not reason:
            raise InputError(f'--check para={para} 缺 reason（理由必填）')
        if not location:
            raise InputError(f'--check para={para} 缺 location（定位必填）')
        handled[para] = {'status': status, 'reason': reason, 'location': location}
    return handled


def _check_out_paths(paths, inputs):
    for out in paths:
        for i in inputs:
            if out.resolve() == Path(i).resolve():
                raise InputError(f'输出路径与输入文件相同，拒绝覆盖输入: {out}')


def _main() -> int:
    ap = argparse.ArgumentParser(
        description='对比文件相关段落扫描核销：关键词命中段落一条不漏摆上台面')
    ap.add_argument('doc', help='对比文件落盘 md')
    ap.add_argument('--keywords', help='争议特征关键词（逗号/空格分隔）')
    ap.add_argument('--keywords-file', help='关键词清单文件（每行一个，# 注释）')
    ap.add_argument('--check', help='核销 JSON 数组（doc/para/status/reason/location）')
    ap.add_argument('--outdir', help='输出目录（默认与输入同目录）')
    args = ap.parse_args()

    src = Path(args.doc)
    if not src.is_file():
        raise InputError(f'文件不存在 {src}')
    kws, dropped = load_keywords(args)
    if not kws:
        raise InputError('未提供有效关键词（--keywords/--keywords-file）；'
                         '纯数字或纯符号关键词一律忽略')
    if dropped:
        print(f'提示: 已忽略纯数字/纯符号关键词: {"、".join(dropped)}', file=sys.stderr)

    text = read_text(src)
    paras, warnings, numbering = parse_paragraphs(text)
    if not paras:
        raise InputError('未解析到任何段落')
    for w in warnings:
        print(f'警示: {w}', file=sys.stderr)

    hits = []
    for no, ptext in paras:
        pn = norm(ptext)
        matched = [k for k in kws if norm(k) in pn]
        if matched:
            hits.append({'para': no, 'keywords': matched,
                         'excerpt': re.sub(r'\s+', ' ', ptext.strip())[:80]})

    outdir = Path(args.outdir) if args.outdir else src.parent
    outdir.mkdir(parents=True, exist_ok=True)
    json_path = outdir / f'{src.stem}_relevant_paras.json'
    ledger_path = outdir / f'{src.stem}_relevant_paras.md'
    inputs = [src] + ([args.check] if args.check else [])
    _check_out_paths([json_path, ledger_path], inputs)

    handled, uncovered = {}, None
    if args.check:
        chk = Path(args.check)
        if not chk.is_file():
            raise InputError(f'--check 文件不存在 {chk}')
        handled = load_check(chk, src.name, src.stem, {h['para'] for h in hits})
        uncovered = [h for h in hits if h['para'] not in handled]

    json_path.write_text(json.dumps({
        'doc': src.name, 'doc_stem': src.stem, 'numbering': numbering,
        'paragraphs': len(paras), 'keywords': kws, 'warnings': warnings,
        'disclaimer': DISCLAIMER, 'hits': hits,
    }, ensure_ascii=False, indent=2), encoding='utf-8')

    check_note = ''
    if args.check:
        check_note = (f' | 核销: covered={len(hits) - len(uncovered)}'
                      f' uncovered={len(uncovered)}')
    lines = [f'# 相关段落核销 — {src.stem}', '',
             f'关键词 {len(kws)} 个 | 命中段落 {len(hits)}/{len(paras)}'
             f' | 分段方式: {"L 编号（非原文段号，须人工确认）" if numbering != "para" else "原文段号"}'
             f'{check_note}', '',
             '> 规则：每条命中段落必须在 <分析> 中被处理——引用论证，或明确标注「不相关+理由」。'
             '禁止静默跳过（审查员未引用的段落可能藏有反向教导/W6弹药）。', '',
             f'> {DISCLAIMER}', '',
             '| 段落号 | 命中关键词 | 内容摘录 | 核销 | 定位 | 理由 |',
             '|---|---|---|---|---|---|']
    for h in hits:
        if not args.check:
            mark, loc, rsn = '[ ]', '', ''
        elif h['para'] in handled:
            e = handled[h['para']]
            mark, loc, rsn = f'[OK:{e["status"]}]', e['location'], e['reason']
        else:
            mark, loc, rsn = '[MISSING]', '', ''
        lines.append(f"| {h['para']} | {'、'.join(h['keywords'])} | {h['excerpt']}… "
                     f"| {mark} | {loc} | {rsn} |")
    ledger_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    print(f'paragraphs={len(paras)} numbering={numbering} keywords={len(kws)} '
          f'hits={len(hits)}{check_note}')
    print(f'清单: {json_path}')
    print(f'核销表: {ledger_path}')
    print(f'说明: {DISCLAIMER}')
    if uncovered:
        for h in uncovered:
            print(f"  [UNCOVERED] 段[{h['para']}] 命中{'、'.join(h['keywords'])} "
                  f"| {h['excerpt'][:50]}")
        print('→ 未处理命中段落须在 <分析> 中引用或标注不相关+理由；尤其警惕反向教导'
              '（误区4/W6弹药）')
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

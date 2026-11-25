#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_punctuation.py — 意见陈述（中文正式稿）标点合规检查

依据：
  GB/T 15834—2011《标点符号用法》（点号/标号形式与基本用法、附录 A 补充规则、附录 B 若干用法说明）
  GB/T 9704—2012《党政机关公文格式》7.3.3（结构层次序数「一、」「（一）」「1.」「（1）」）
  《国家行政机关公文处理办法》第二十五条（六）（同上层次序数）

只查**确定性**错误（形式、配对、位置），不做语法判断。规则与出处见
references/punctuation-cn.md；每条命中都给出依据条款与改法。

检查项（HARD=硬伤，WARN=提示）：
  H1 半角点号混入中文        中文语境用 , . ; : ? !  → 应为全角（小数点、9:30 除外）
  H2 半角括号混入中文        ( ) 紧邻汉字        → 应为（），但 (2021)最高法… 等案号括注除外
  H3 点号叠用                。。 ，， 、、 ；； ：： 以及 ，。 。， 、， 等组合
  H4 省略号形式              ...  …  。。。      → 应为「……」（六点，占两字）
  H5 数值/时间起止连接号     3-5年、2013-2015年   → 数值用「～」，时间起止用「—」
  H6 并列书名号/引号之间加顿号 《A》、《B》；"甲"、"乙"  → 去掉顿号
  H7 阿拉伯数字序次用顿号     1、 2、              → 应为「1.」（下脚点）
  H8 汉字数字序次用逗号       一， 二，            → 应为「一、」（「第一，」除外）
  H9 同形式括号套用          （…（…）…）          → 外层改方括号或调整语序
  H10 引号/括号不配对         “ 与 ” 数量不等       → 补齐
  W1 正文段落末尾无句号       以汉字结尾的正文行     → 补「。」
  W2 汉字与阿拉伯数字间夹空格  第 0054 段            → 去掉空格

用法：
  python3 check_punctuation.py <草稿.md> [--json] [--out 报告.md] [--only H4,H5]
退出码：0 无硬伤；1 存在硬伤；2 输入/用法错误。
"""
import argparse
import json
import re
import sys
from pathlib import Path

EXIT_OK, EXIT_DEFECT, EXIT_INPUT = 0, 1, 2

HAN = r'\u4e00-\u9fff'
HAN_RE = re.compile(f'[{HAN}]')
# 中文语境里的半角点号：前或后紧邻汉字
HALF_PUNCT = {',': '，', '.': '。', ';': '；', '?': '？', '!': '！', ':': '：'}

RULES = {
    'H1': ('半角点号混入中文', 'GB/T 15834-2011 4.1/4.4/4.6/4.7 规定句号、逗号、分号、冒号的形式为全角'),
    'H2': ('半角括号混入中文', 'GB/T 15834-2011 4.9 括号的形式为（）'),
    'H3': ('点号叠用', 'GB/T 15834-2011 附录 A：标点符号不得叠用、不得两种点号连用'),
    'H4': ('省略号形式不规范', 'GB/T 15834-2011 4.11：省略号形式为「……」，六点，占两个字位置'),
    'H5': ('数值/时间起止连接号错误', 'GB/T 15834-2011 附录 B：数值范围用浪纹线「～」，时间地域起止用一字线「—」'),
    'H6': ('并列书名号/引号之间加顿号', 'GB/T 15834-2011 4.5.3.5：并列的引号、书名号之间通常不用顿号'),
    'H7': ('阿拉伯数字序次用了顿号', 'GB/T 15834-2011 附录 B.3.3：不带括号的阿拉伯数字做序次语时后用下脚点'),
    'H8': ('汉字数字序次用了逗号', 'GB/T 15834-2011 附录 B.3.2：不带括号的汉字数字做序次语时后用顿号'),
    'H9': ('同形式括号套用', 'GB/T 9704-2012 及公文惯例：同形式括号不得套用，须用不同形式'),
    'H10': ('引号或括号不配对', 'GB/T 15834-2011 4.8.1/4.9：引号、括号须成对使用'),
    'W1': ('正文段落末尾无句号', 'GB/T 15834-2011 4.1.3.1：陈述句末尾用句号'),
    'W2': ('汉字与阿拉伯数字之间夹空格', '公文排版惯例（非 GB/T 15834 条款）：中文与数字之间不加空格'),
    'W3': ('拉丁字母序次用了顿号', 'GB/T 15834-2011 附录 B.3.3（资料性附录）：拉丁字母做序次语时后用下脚点'),
}
HARD = tuple(k for k in RULES if k.startswith('H'))


class InputError(Exception):
    pass


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8-sig', errors='replace')
    except OSError as exc:
        raise InputError(f'无法读取文件 {path}: {exc}') from exc


def is_case_number_paren(text: str, i: int) -> bool:
    """(2021)最高法知行终83号 一类案号括注保留半角，是行业惯例，不判错。"""
    tail = text[i:i + 8]
    return bool(re.match(r'\(\d{4}\)', tail))


def add(found, rule, line_no, col, snippet, detail, fix):
    name, basis = RULES[rule]
    found.append({'rule': rule, 'name': name, 'line': line_no, 'col': col,
                  'snippet': snippet.strip(), 'detail': detail, 'fix': fix, 'basis': basis})


def check_line(line: str, line_no: int, found):
    # H1 半角点号
    for i, ch in enumerate(line):
        if ch not in HALF_PUNCT:
            continue
        prev = line[i - 1] if i > 0 else ''
        nxt = line[i + 1] if i + 1 < len(line) else ''
        if ch == '.' and prev.isdigit() and nxt.isdigit():
            continue  # 小数点
        if ch == '.' and (prev == '.' or nxt == '.'):
            continue  # 连续点是省略号，由 H4 处理
        if ch == '.' and re.search(r'(^|[。；：\s])[0-9A-Za-z]{1,3}$', line[:i]):
            continue  # 序次语下脚点「1.」「A.」，GB/T 15834 附录 B.3.3
        if ch == ':' and prev.isdigit() and nxt.isdigit():
            continue  # 9:30 时刻，GB/T 15834 附录 B 允许半角冒号
        if ch == '.' and re.match(r'[A-Za-z0-9]', nxt or '') and re.match(r'[A-Za-z0-9]', prev or ''):
            continue  # 型号、域名、文献号内部
        if HAN_RE.search(prev or '') or HAN_RE.search(nxt or ''):
            add(found, 'H1', line_no, i + 1, line[max(0, i - 12):i + 12],
                f'中文语境使用半角「{ch}」', f'改为「{HALF_PUNCT[ch]}」')

    # H2 半角括号
    for i, ch in enumerate(line):
        if ch not in '()':
            continue
        prev = line[i - 1] if i > 0 else ''
        nxt = line[i + 1] if i + 1 < len(line) else ''
        if ch == '(' and is_case_number_paren(line, i):
            continue
        if ch == ')' and re.search(r'\(\d{4}\)$', line[:i + 1]):
            continue  # 判例号/文献号年份括注的右括号
        if HAN_RE.search(prev or '') or HAN_RE.search(nxt or ''):
            add(found, 'H2', line_no, i + 1, line[max(0, i - 12):i + 12],
                f'中文语境使用半角「{ch}」', '改为全角「（」或「）」；案号括注 (2021)… 可保留半角')

    # H3 点号叠用 / 两种点号连用
    for m in re.finditer(r'([。，、；：？！])\1+|[。，、；：？！]{2,}', line):
        seq = m.group(0)
        if seq in ('……',):
            continue
        add(found, 'H3', line_no, m.start() + 1, line[max(0, m.start() - 12):m.end() + 8],
            f'连续使用「{seq}」', '保留一个合适点号；句末只能用一种点号')

    # H4 省略号
    for m in re.finditer(r'\.{2,}|。{2,}|…+', line):
        seq = m.group(0)
        if seq == '……':
            continue
        add(found, 'H4', line_no, m.start() + 1, line[max(0, m.start() - 12):m.end() + 8],
            f'省略号写成「{seq}」', '改为「……」；正文引用摘录不得用省略号代替原文')

    # H5 连接号
    for m in re.finditer(r'(\d{4})\s*[-－—~～]\s*(\d{4})\s*年', line):
        add(found, 'H5', line_no, m.start() + 1, m.group(0),
            '年份起止使用了短横线', '改为一字线「—」，如「2013—2015年」')
    for m in re.finditer(r'(?<!\d)(\d+(?:\.\d+)?)\s*[-－]\s*(\d+(?:\.\d+)?)\s*(年|月|日|万|个|%|％|℃|小时|天|次|倍|份|项)', line):
        if re.fullmatch(r'(19|20)\d{2}', m.group(1)) and re.fullmatch(r'(19|20)\d{2}', m.group(2)):
            continue  # 年份起止已由上一规则报过
        add(found, 'H5', line_no, m.start() + 1, m.group(0),
            '数值范围使用了短横线', f'改为浪纹线「～」，如「{m.group(1)}～{m.group(2)}{m.group(3)}」')

    # H6 并列书名号/引号之间加顿号
    for m in re.finditer(r'[》」”]\s*[、,]\s*[《「“]', line):
        add(found, 'H6', line_no, m.start() + 1, line[max(0, m.start() - 14):m.end() + 10],
            '并列的书名号/引号之间用了顿号', '删除该顿号（如《A》《B》），有括注插入时才用顿号')

    # H7 阿拉伯数字序次 + 顿号
    for m in re.finditer(r'(^|[。；：\s])(\d{1,2})\s*[、,]\s*(?=[^\d])', line):
        add(found, 'H7', line_no, m.start(2) + 1, line[max(0, m.start() - 6):m.end() + 10],
            f'序次「{m.group(2)}、」用了顿号', f'改为「{m.group(2)}.」（下脚点）')

    # H8 汉字数字序次 + 逗号
    for m in re.finditer(r'(^|[。；：\s])([一二三四五六七八九十]{1,2})\s*[，,]\s*(?=\S)', line):
        add(found, 'H8', line_no, m.start(2) + 1, line[max(0, m.start() - 6):m.end() + 10],
            f'序次「{m.group(2)}，」用了逗号', f'改为「{m.group(2)}、」；「第一，」等「第」字头序次语才用逗号')

    # W3 拉丁字母序次 + 顿号
    for m in re.finditer(r'(^|[。；：\s])([A-Za-z])\s*[、,，]\s*(?=\S)', line):
        add(found, 'W3', line_no, m.start(2) + 1, line[max(0, m.start() - 6):m.end() + 10],
            f'序次「{m.group(2)}、」用了顿号', f'改为「{m.group(2)}.」；若客户模板沿用「A、」，保留并在案卷注明')

    # H9 同形式括号套用
    for m in re.finditer(r'（[^（）]*（', line):
        add(found, 'H9', line_no, m.start() + 1, line[max(0, m.start() - 10):m.start() + 24],
            '圆括号内再套圆括号', '外层改方括号〔〕或调整语序，避免同形式括号套用')

    # W2 汉字与数字之间空格（同一行只报一次）
    if not line.lstrip().startswith(('|', '#', '-')):
        m = re.search(f'[{HAN}][ \t]+\\d|\\d[ \t]+[{HAN}]', line)
        if m:
            add(found, 'W2', line_no, m.start() + 1, m.group(0),
                '汉字与阿拉伯数字之间夹空格', '去掉空格')


def check_pairs(text: str, found):
    lines = text.splitlines()
    for i, line in enumerate(lines, 1):
        for open_ch, close_ch, name in (('“', '”', '双引号'), ('（', '）', '圆括号')):
            if line.count(open_ch) != line.count(close_ch):
                add(found, 'H10', i, 0, line.strip()[:40],
                    f'{name}数量不等（{line.count(open_ch)} 个前引/{open_ch}，{line.count(close_ch)} 个后引/{close_ch}）',
                    '补齐或删除多余的一侧')


def check_tail(text: str, found):
    """正文段落末尾无句号（W1）：跳过标题、表格、列表、代码块与已知结构行。"""
    in_code = False
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line.startswith('```'):
            in_code = not in_code
            continue
        if in_code or not line:
            continue
        if raw[:1] in (' ', '\t'):
            continue  # 缩进续行（上一段未完），不要求句号
        if line.startswith(('#', '|', '-', '*', '>', '```')) or re.match(r'^[（(]?[0-9一二三四五六七八九十]{1,3}[、，,.)）]', line):
            continue
        if line.endswith(('。', '？', '！', '；', '：', '）', '」', '』', '”', '…', '——')):
            continue
        if HAN_RE.search(line[-1]):
            add(found, 'W1', i, len(line), line[-30:],
                '正文段落以汉字结尾、缺句号', '补「。」；标题、表格、引文块不适用本条')


def main(argv=None):
    ap = argparse.ArgumentParser(description='意见陈述标点合规检查（GB/T 15834-2011）')
    ap.add_argument('draft', help='待检查的 md/文本')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--out', help='报告输出路径')
    ap.add_argument('--only', help='只查指定规则，逗号分隔，如 H4,H5')
    args = ap.parse_args(argv)

    try:
        path = Path(args.draft)
        if not path.is_file():
            raise InputError(f'文件不存在: {path}')
        text = read_text(path)
    except InputError as exc:
        print(f'错误: {exc}', file=sys.stderr)
        return EXIT_INPUT

    only = {x.strip().upper() for x in args.only.split(',')} if args.only else None
    found = []
    for i, line in enumerate(text.splitlines(), 1):
        check_line(line, i, found)
    check_pairs(text, found)
    check_tail(text, found)
    if only:
        found = [f for f in found if f['rule'] in only]

    hard = [f for f in found if f['rule'] in HARD]
    warn = [f for f in found if f['rule'] not in HARD]

    if args.json:
        out = json.dumps({'file': str(path), 'hard': len(hard), 'warn': len(warn),
                          'findings': found}, ensure_ascii=False, indent=2)
    else:
        rows = ['# 标点合规检查报告', '',
                f'- 文件：{path.name}',
                f'- 硬伤 {len(hard)} 项｜提示 {len(warn)} 项',
                '',
                '> 依据 GB/T 15834—2011《标点符号用法》与 GB/T 9704—2012 结构层次序数规定；',
                '> 只查形式与配对，不做语法判断。命中项按「依据」条款核对后再改。',
                '']
        if found:
            rows += ['| # | 规则 | 行:列 | 原文片段 | 问题 | 改法 | 依据 |',
                     '|---|---|---|---|---|---|---|']
            for k, f in enumerate(found, 1):
                esc = lambda t: str(t).replace('|', r'\|').replace('\n', ' ')
                rows.append(f"| {k} | {f['rule']} {f['name']} | {f['line']}:{f['col']} | "
                            f"{esc(f['snippet'])} | {esc(f['detail'])} | {esc(f['fix'])} | "
                            f"{esc(f['basis'])} |")
            rows.append('')
        else:
            rows += ['未发现标点形式问题。', '']
        out = '\n'.join(rows)

    if args.out:
        outp = Path(args.out)
        if outp.resolve() == path.resolve():
            print('错误: 输出路径与输入相同，拒绝覆盖原稿', file=sys.stderr)
            return EXIT_INPUT
        outp.parent.mkdir(parents=True, exist_ok=True)
        outp.write_text(out, encoding='utf-8')
        print(f'硬伤 {len(hard)}｜提示 {len(warn)}｜报告: {outp}')
    else:
        print(out)
    return EXIT_DEFECT if hard else EXIT_OK


if __name__ == '__main__':
    sys.exit(main())

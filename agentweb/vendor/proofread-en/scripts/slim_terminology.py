#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""术语表瘦身（校对阶段专用视图）。

背景（2026-09-17 实测，10 案例）
--------------------------------
`internal_terminology.md` 是每个 A/B agent 的**共享上下文**，实测体积 96.6~101.7 KB。
剖析其构成：
  · 原文列（术语本身）      4.9 KB   ( 5%)
  · 译文列（= [译文线索] 摘录，截断 70 字）75.1 KB (78%)
  · 状态/备注列             余量
而 486 行只对应 **114 个不重复线索**（最高频线索重复 18 次），
**重复摘录单独占 63~68%**；486 行中仅 10~12 行含真正的「译法映射」，
其余 476 行是部件名/符号，其「译文」格装的是摘录而非译法。

这是「正文体量比 spec:claims = 7:1，但 A agent 耗时比只有 1.34:1」的原因——
claims agent 只读 14 KB 正文，却仍要吞 96.6 KB 术语表，共享上下文把 scope 差异稀释了。
**因此优化杠杆是「削共享上下文」，不是「按正文段落数重排 agent 槽位」。**

本脚本做什么
------------
把「译文线索」摘录替换为**段落号定位**（<=8 字节，且严格更有用——agent 可直接跳段），
并按段落聚合部件术语。信息不丢：术语清单全保留、译法映射全保留、
线索的定位能力由「段落号」更强地保留（摘录只有 70 字且被截断）。

输出 `_terminology_slim.md`（默认），供 A/B agent 读取；原表保留供追溯。

用法
----
    python3 slim_terminology.py -w <workspace>            # 自动探测输入
    python3 slim_terminology.py -w <ws> -o _terms.md --stats

Python 3.9+（不依赖第三方库）。
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import OrderedDict
from pathlib import Path

CLUE_PREFIX = "[译文线索]"
PARA_RE = re.compile(r"【\s*(\d{1,4})\s*】|【\s*(請求項\s*\d+)\s*】")
LEAD_PARA = re.compile(r"^【\s*(\d{1,4})\s*】|^【\s*(請求項\s*\d+)\s*】")
ANY_PARA = re.compile(r"【\s*\d{1,4}\s*】|【\s*請求項\s*\d+\s*】")
TRUNC_TAIL = re.compile(r"[.．・]{2,}$|…+$")
NO_VALUE = ("", "—", "-", "－", "―", "n/a", "N/A", "待补充", "待确定")

DEF_TERM = ["internal_terminology.md", "_terminology.md", "术语表.md"]
DEF_SRC = ["原文_spec_split.txt", "原文_spec.txt", "原文_claims_split.txt",
           "原文_claims.txt", "原文.txt", "原文_raw.txt"]
DEF_TRS = ["译文_spec_split.txt", "译文_spec.txt", "译文_claims_split.txt",
           "译文_claims.txt", "译文.txt", "译文_raw.txt"]


def strip_ws(s: str) -> str:
    return re.sub(r"\s+", "", s)


def parse_table(path: Path):
    """解析 markdown 表格 -> [(原文, 译文格, 状态, 备注/附加), ...]"""
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        line = line.strip()
        if not line.startswith("|"):
            continue
        if re.match(r"^\|[\s:\-|]+\|$", line):
            continue
        cells = [c.strip() for c in line.split("|")[1:-1]]
        if len(cells) < 2:
            continue
        if cells[0] in ("原文", "日文", "原語"):      # 表头
            continue
        rows.append(cells)
    return rows


def build_para_index(paths):
    """拼接所有原文/译文，返回 (normalized_text, [段落号 per char])"""
    text, marks = [], []
    for p in paths:
        if not p.is_file():
            continue
        raw = p.read_text(encoding="utf-8", errors="replace")
        # 按【段号】切段，记录每段所属段号
        pos, cur = 0, "?"
        parts = []
        for m in PARA_RE.finditer(raw):
            seg = raw[pos:m.start()]
            if seg:
                parts.append((cur, seg))
            cur = m.group(1) or (m.group(2) or "?").replace(" ", "")
            pos = m.end()
        tail = raw[pos:]
        if tail:
            parts.append((cur, tail))
        if not parts:
            parts = [(p.stem, raw)]
        text.append("\n".join(seg for _, seg in parts))
        marks.extend([label for label, seg in parts for _ in strip_ws(seg)])
    return strip_ws("\n".join(text)), marks


def locate(clue: str, norm_text: str, marks) -> str:
    """线索 -> 段落号（找不到返回 ''）

    两条路径（2026-09-17 修正）：
    1. **线索自带段号**——部分案件（如 231459）的线索写成 `[译文线索] 【0045】…`，
       此时直接取该段号，无需检索（此为踩过的坑：早期版本先剥【段号】再匹配，
       导致 480 条线索全部落空）。
    2. **无线索段号**——去掉正文中出现的任何【段号】后做前缀检索，
       依次退化 全文 / 40 / 24 / 14 字。
    """
    core = clue.replace(CLUE_PREFIX, "").strip()
    m = LEAD_PARA.match(core)
    if m:
        return m.group(1) or (m.group(2) or "").replace(" ", "")
    core = ANY_PARA.sub("", core)
    core = TRUNC_TAIL.sub("", core).strip()
    core = strip_ws(core)
    for probe in (core, core[:40], core[:24], core[:14]):
        if len(probe) < 8:
            continue
        i = norm_text.find(probe)
        if i >= 0 and i < len(marks):
            return marks[i]
    return ""


def emit(rows, norm_text, marks):
    """-> (markdown, stats)"""
    mapping, parts, missing, unlocated = [], OrderedDict(), [], []
    for cells in rows:
        term = cells[0].strip()
        col2 = cells[1].strip() if len(cells) > 1 else ""
        state = cells[2].strip() if len(cells) > 2 else ""
        extra = cells[3].strip() if len(cells) > 3 else ""
        if CLUE_PREFIX in col2:
            para = locate(col2, norm_text, marks)
            if para:
                parts.setdefault(para, []).append(term)
            else:
                unlocated.append(term)
        elif col2 and col2 not in NO_VALUE:
            mapping.append((term, col2, state, extra))
        else:
            missing.append((term, state))

    n_parts = sum(len(v) for v in parts.values())
    L = []
    L.append("# 内部术语表（瘦身版 / 校对阶段视图）\n")
    L.append("> 由 `slim_terminology.py` 自 `internal_terminology.md` 生成。"
             "原表的「译文线索」摘录（占原体积 ~78%、其中 ~65% 为跨行重复）"
             "已替换为**段落号定位**——字节更少，且 agent 可直接跳段。"
             "术语清单与译法映射**零丢失**。\n")
    L.append(f"- 原始表：{len(rows)} 行")
    L.append(f"- A 译法映射：{len(mapping)} 条（可直接照抄的译法）")
    L.append(f"- B 部件/符号术语：{n_parts} 条，分布于 {len(parts)} 个段落（译法需回译文核对）")
    L.append(f"- C 无译法信息：{len(missing)} 条（原表未给出译法）")
    if unlocated:
        L.append(f"- ⚠️ 未定位：{len(unlocated)} 条（线索在原文/译文中找不到，"
                 f"可能是摘录被截断或已改写）")
    L.append("")

    L.append(f"## A. 译法映射（{len(mapping)} 条，逐条保留）\n")
    if mapping:
        L.append("| 原文 | 译法 | 状态 | 备注 |")
        L.append("|------|------|------|------|")
        for term, tr, st, ex in mapping:
            L.append(f"| {term} | {tr} | {st} | {ex} |")
    else:
        L.append("_（无）_")
    L.append("")

    L.append(f"## B. 部件 / 符号术语（{n_parts} 条，按出现段落索引）\n")
    L.append("> 这些条目在原表中的「译文」格是摘录而非译法。**核对译法请按段落号回译文查**。\n")
    if parts:
        for para, terms in sorted(parts.items(), key=lambda x: (
                int(x[0]) if x[0].isdigit() else 10 ** 6, x[0])):
            label = f"【{int(para):04d}】" if para.isdigit() else f"【{para}】"
            L.append(f"### {label}")
            L.append("、".join(sorted(set(terms))))
            L.append("")
    if unlocated:
        L.append("### 【未定位】")
        L.append("、".join(sorted(set(unlocated))))
        L.append("")
    if not parts and not unlocated:
        L.append("_（无）_\n")

    if missing:
        L.append(f"## C. 无译法信息（{len(missing)} 条，仅作术语清单）\n")
        L.append("、".join(sorted({t for t, _ in missing})))
        L.append("")

    md = "\n".join(L)
    return md, {"rows": len(rows), "mapping": len(mapping), "parts": n_parts,
                "paras": len(parts), "missing": len(missing),
                "unlocated": len(unlocated)}


def resolve(ws: Path, names, explicit):
    if explicit:
        out = []
        for n in explicit:
            p = Path(n)
            out.append(p if p.is_absolute() else ws / p)
        return out
    found = [ws / n for n in names if (ws / n).is_file()]
    return found


def main() -> int:
    ap = argparse.ArgumentParser(
        description="内部术语表瘦身（译文线索 -> 段落号定位）")
    ap.add_argument("-w", "--workspace", required=True, help="案件 workspace")
    ap.add_argument("-t", "--terminology", action="append",
                    help="原始术语表（可多次；默认自动探测）")
    ap.add_argument("-s", "--src", action="append", help="原文文件（可多次）")
    ap.add_argument("-S", "--trans", action="append", help="译文文件（可多次）")
    ap.add_argument("-o", "--output", help="输出文件（默认 <ws>/_terminology_slim.md）")
    ap.add_argument("--stats", action="store_true", help="打印体积对比")
    ap.add_argument("--force", action="store_true",
                    # argparse 会对 help 串做 % 插值，裸 % 必须写成 %%，
                    # 否则任何触发帮助输出的路径（--help / 参数错误）都会
                    # ValueError: unsupported format character（实测 3.9.6 与 3.13.12 均崩）
                    help="即使节省不足 5%% 也强制写出瘦身版")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    ws = Path(args.workspace).expanduser().resolve()
    if not ws.is_dir():
        print(f"ERROR: workspace 不存在: {ws}", file=sys.stderr)
        return 1

    terms = resolve(ws, DEF_TERM, args.terminology)
    if not terms:
        print(f"ERROR: 在 {ws} 未找到术语表（{', '.join(DEF_TERM)}）", file=sys.stderr)
        return 1
    if len(terms) > 1:
        print(f"WARN: 匹配到多份术语表，仅用第一份: {terms[0].name}", file=sys.stderr)

    refs = resolve(ws, DEF_SRC, args.src) + resolve(ws, DEF_TRS, args.trans)
    if not refs:
        print(f"ERROR: 未找到任何原文/译文，无法定位段落（可用 -s/-S 指定）",
              file=sys.stderr)
        return 1

    rows = parse_table(terms[0])
    if not rows:
        print(f"ERROR: {terms[0].name} 中未解析到表格行", file=sys.stderr)
        return 1

    norm_text, marks = build_para_index(refs)
    md, st = emit(rows, norm_text, marks)

    before = terms[0].stat().st_size
    after_len = len(md.encode("utf-8"))
    # 小表本来就紧凑（如 1.6~2.8 KB 的纯译法表），加上表头反而变大。
    # 节省不足 5% 时不写文件——下游以「文件是否存在」判断用哪一份，避免制造冗余。
    if not args.force and after_len >= before * 0.95:
        if not args.quiet:
            print(f"SKIP 原表已足够紧凑（{before:,} 字节，瘦身后 {after_len:,}），"
                  f"继续使用 {terms[0].name}；未生成瘦身版")
        return 0

    out = Path(args.output) if args.output else ws / "_terminology_slim.md"
    if not out.is_absolute():
        out = ws / out
    out.write_text(md, encoding="utf-8")
    after = out.stat().st_size

    if args.stats and not args.quiet:
        pct = (1 - after / before) * 100 if before else 0
        print(f"原始表  : {before:>9,} 字节  ({terms[0].name})")
        print(f"瘦身版  : {after:>9,} 字节  ({out.name})")
        print(f"精简    : {pct:.0f}%   行 {st['rows']} -> A译法 {st['mapping']} + "
              f"B部件 {st['parts']}（{st['paras']} 段） + C无译法 {st['missing']}")
        if st["unlocated"]:
            print(f"⚠️ 未定位 {st['unlocated']} 条（见输出【未定位】节）")
    elif not args.quiet:
        print(f"OK {terms[0].name} -> {out.name}  "
              f"{before:,} -> {after:,} 字节（-{(1-after/before)*100:.0f}%）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

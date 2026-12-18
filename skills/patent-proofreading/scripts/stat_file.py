#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stat_file.py —— 精简查看大文件 / JSON 结构（替代 cat 全文与内联 python）

为什么需要它：实测 190077 复测，主 agent 37 次 `cat` 整文件、90 次内联 python 数条目。
一份 8 万字说明书一次 cat ≈ 6 万 tokens，且之后每轮都带着它重发。本脚本只输出「够决策的最小信息」。

用法：
  python3 stat_file.py out/agentA1_spec_issues.json          # 条目数 + 字段 + 前 3 条摘要
  python3 stat_file.py out/译文_spec.txt                     # 行数/字数 + 前 5 行
  python3 stat_file.py out/译文_spec.txt --para 0152         # 只看某段（按【NNNN】或段号）
  python3 stat_file.py out/译文_spec.txt --kw 所述 --limit 5 # 关键词命中数与上下文
  python3 stat_file.py out/x.csv --head 5                    # CSV 表头 + 前几行

输出上限约 40 行，绝不整篇回显。
"""
import argparse
import json
import re
import sys
from pathlib import Path

MAX_JSON_KEYS = 20
MAX_SNIPPET = 160


def brief(obj, depth=0):
    if isinstance(obj, dict):
        keys = list(obj)[:MAX_JSON_KEYS]
        return "{" + ", ".join(f"{k}: {brief(obj[k], depth+1) if depth < 1 else type(obj[k]).__name__}" for k in keys) + \
               ("…" if len(obj) > MAX_JSON_KEYS else "") + "}"
    if isinstance(obj, list):
        return f"[{len(obj)} 项]"
    s = str(obj)
    return s[:MAX_SNIPPET] + ("…" if len(s) > MAX_SNIPPET else "")


def do_json(path, args):
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "issues" in data:
        issues = data["issues"] or []
        print(f"{path.name}: issues {len(issues)} 条 | role={data.get('agent_role')} scope={data.get('scope')}")
        if issues:
            print("字段:", ", ".join(list(issues[0])[:12]))
            for it in issues[: args.head or 3]:
                loc = it.get("location") or it.get("para_no") or "-"
                print(f"  [{loc}] {it.get('type','')} | {str(it.get('description',''))[:80]}")
        return
    print(f"{path.name}: {type(data).__name__}")
    print("结构:", brief(data))
    if isinstance(data, dict):
        for k, v in list(data.items())[:10]:
            print(f"  {k}: {brief(v)}")
    elif isinstance(data, list):
        for it in data[: args.head or 3]:
            print("  -", brief(it))


def do_text(path, args):
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    if args.para:
        pat = re.compile(r"[【\[]\s*0*%s\s*[】\]]" % re.escape(args.para))
        idx = [i for i, l in enumerate(lines) if pat.search(l)]
        if not idx:
            print(f"未找到段落 {args.para}（文件共 {len(lines)} 行）")
            return
        i = idx[0]
        print(f"段落 {args.para} @ 行 {i+1}")
        for l in lines[i:i + 12]:
            print(" ", l[:200])
        return
    if args.kw:
        hits = [i for i, l in enumerate(lines) if args.kw in l]
        print(f"关键词「{args.kw}」命中 {len(hits)} 行（文件 {len(lines)} 行 / {len(text)} 字）")
        for i in hits[: args.limit or 5]:
            print(f"  L{i+1}: {lines[i].strip()[:160]}")
        return
    print(f"{path.name}: {len(lines)} 行 / {len(text)} 字")
    for l in lines[: args.head or 5]:
        print("  ", l[:160])


def main():
    ap = argparse.ArgumentParser(description="精简查看文件（替代 cat / 内联 python）")
    ap.add_argument("file")
    ap.add_argument("--para", help="按段落号看某段（【0152】或 [0152]）")
    ap.add_argument("--kw", help="关键词检索（命中数 + 上下文）")
    ap.add_argument("--limit", type=int, default=5, help="关键词最多显示几处")
    ap.add_argument("--head", type=int, default=3, help="JSON/文本显示前几项")
    args = ap.parse_args()
    path = Path(args.file)
    if not path.is_file():
        sys.exit(f"错误：找不到 {path}")
    if path.suffix.lower() in (".json", ".jsonl") and not (args.para or args.kw):
        do_json(path, args)
    else:
        do_text(path, args)


if __name__ == "__main__":
    main()

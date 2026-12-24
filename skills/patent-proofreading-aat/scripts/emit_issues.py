#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""emit_issues.py —— 把校对条目（TSV/JSONL）组装成标准 agent*_issues.json

为什么需要它：模型原先用「写临时 python 脚本 + 硬编码元组」的方式产出 issues JSON
（实测 190077：`_mkM.py` 17 KB、`_mkrev.py` 9 KB 都是这么来的），中文引号/换行/反斜杠
极易转义出错，出错后还要再花几轮修脚本。改为「一行一条的 TSV」后，转义问题交给脚本。

用法：
  python3 emit_issues.py --role M --scope spec --in issues.tsv --out out/agentM_spec_issues.json
  python3 emit_issues.py --role B --scope claims --in issues.jsonl --out out/_verify_result.json --validate-only

TSV 列（制表符分隔，首行可写表头，字段顺序固定）：
  location  type  level  description  src_text  trans_text  suggestion
  （location 如 0152 / 权利要求3 / 权3；src_text、trans_text、suggestion 可留空）

JSONL：每行一个对象，键名同上（可多带 reason / discovered_by）。

输出结构：{"agent_role": ..., "scope": ..., "issues": [ ... ]}
校验：location 必填、type 必填、description 必填；同 location+type+description 前 20 字视为重复并剔除。
"""
import argparse
import json
import sys
from pathlib import Path

COLS = ["location", "type", "level", "description", "src_text", "trans_text", "suggestion"]
REQUIRED = ["location", "type", "description"]


def parse_tsv(path):
    rows = []
    for i, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        cells = line.split("\t")
        if i == 1 and cells[0].strip() in ("location", "位置"):
            continue
        cells += [""] * (len(COLS) - len(cells))
        rows.append({c: cells[j].strip() for j, c in enumerate(COLS)})
    return rows


def parse_jsonl(path):
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        rows.append({k: (str(v).strip() if v is not None else "") for k, v in obj.items()})
    return rows


def main():
    ap = argparse.ArgumentParser(description="TSV/JSONL → 标准 issues JSON")
    ap.add_argument("--role", required=True, help="A1/A2/M/C/T/B 等")
    ap.add_argument("--scope", required=True, help="spec / claims / oa")
    ap.add_argument("--in", dest="infile", required=True, help="TSV 或 JSONL")
    ap.add_argument("--out", help="输出 JSON 路径")
    ap.add_argument("--validate-only", action="store_true", help="只校验，不写文件")
    ap.add_argument("--allow-empty", action="store_true", help="允许 0 条（默认报错，防止空产出被当成「查过没问题」）")
    args = ap.parse_args()

    src = Path(args.infile)
    if not src.is_file():
        sys.exit(f"错误：找不到 {src}")
    rows = parse_jsonl(src) if src.suffix.lower() in (".jsonl", ".json") else parse_tsv(src)

    problems, clean, seen = [], [], set()
    for n, r in enumerate(rows, 1):
        missing = [k for k in REQUIRED if not r.get(k)]
        if missing:
            problems.append(f"第 {n} 行缺字段：{','.join(missing)}")
            continue
        key = (r.get("location", ""), r.get("type", ""), r.get("description", "")[:20])
        if key in seen:
            problems.append(f"第 {n} 行重复（{r['location']} / {r['type']}），已剔除")
            continue
        seen.add(key)
        clean.append(r)

    if problems:
        print("校验问题：", file=sys.stderr)
        for p in problems:
            print("  -", p, file=sys.stderr)
    if not clean and not args.allow_empty:
        sys.exit("错误：0 条有效条目。若确实未发现问题，加 --allow-empty 显式声明。")

    payload = {"agent_role": args.role, "scope": args.scope, "issues": clean}
    if args.validate_only or not args.out:
        print(json.dumps({"ok": True, "count": len(clean), "problems": len(problems)}, ensure_ascii=False))
        return
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ok": True, "count": len(clean), "problems": len(problems), "file": str(out)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()

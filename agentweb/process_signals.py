#!/usr/bin/env python3
"""过程信号：从 trace + out/ 判定「关键步骤是否真的执行了」。

背景（2026-11-26 案 216528）：任务显示 done，报告也生成了，但模型跳过了
rank_issues（六栏排序）与 generate_html_report，用 91 次 shell + 27 次 write_file
手写了一个 44 KB 的 HTML。最终信号只有 done，肉眼看不出差别。

这个脚本把「过程」变成可判定的信号：读 trace.jsonl 的工具调用与 shell 命令，
对照 process_checks.json 里声明的关键步骤，逐条给 ok / missing。

用法：
    python3 process_signals.py -w work/{task_id}
    python3 process_signals.py -w work/{task_id} --skill patent-proofreading --json

退出码：0 全部完成；2 有缺失步骤（供调用方判断）。
"""
import argparse
import json
import pathlib
import re


def load_checks(skill_id):
    """读取声明式清单。文件与脚本同目录。"""
    p = pathlib.Path(__file__).resolve().parent / "process_checks.json"
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return []
    return data.get(skill_id) or []


def scan(work):
    """收集证据：shell 命令、工具调用次数、out/ 文件名。"""
    cmds, tools = [], {}
    trace = work / "state" / "trace.jsonl"
    if trace.is_file():
        try:
            text = trace.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("type") != "tool":
                continue
            name = str(row.get("tool") or "")
            if name:
                tools[name] = tools.get(name, 0) + 1
            cmd = row.get("cmd")
            if isinstance(cmd, str) and cmd:
                cmds.append(cmd)
    out = work / "out"
    files = set()
    if out.is_dir():
        try:
            files = {p.name for p in out.iterdir()}
        except OSError:
            files = set()
    return cmds, tools, files


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def judge(rule, cmds, tools, files):
    """返回命中的证据列表；空表示未执行。"""
    hits = []
    for pat in _as_list(rule.get("cmd")):
        if any(pat in c for c in cmds):
            hits.append("cmd:" + pat)
    rx = rule.get("cmd_re")
    if rx:
        try:
            if any(re.search(rx, c) for c in cmds):
                hits.append("cmd_re:" + rx)
        except re.error:
            pass
    name = rule.get("tool")
    if name:
        need = int(rule.get("min") or 1)
        if tools.get(name, 0) >= need:
            hits.append("tool:%s×%d" % (name, tools.get(name, 0)))
    for f in _as_list(rule.get("file")):
        if f in files:
            hits.append("file:" + f)
    return hits


def evaluate(work, skill_id=None):
    checks = load_checks(skill_id or "")
    if not checks:
        return {"ok": True, "skipped": "no checks for %r" % (skill_id or ""), "steps": []}
    cmds, tools, files = scan(work)
    steps = []
    for rule in checks:
        hits = judge(rule, cmds, tools, files)
        steps.append({
            "id": rule.get("id") or "",
            "label": rule.get("label") or rule.get("id") or "",
            "ok": bool(hits),
            "optional": bool(rule.get("optional")),
            "evidence": hits,
        })
    required = [s for s in steps if not s["optional"]]
    done = [s for s in required if s["ok"]]
    missing = [s["label"] for s in required if not s["ok"]]
    return {
        "ok": not missing,
        "skill": skill_id,
        "done": len(done),
        "total": len(required),
        "missing": missing,
        "steps": steps,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-w", "--work", required=True, help="任务工作目录（含 state/ 与 out/）")
    ap.add_argument("--skill", default="", help="技能 id，用于选择检查清单")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = ap.parse_args()

    work = pathlib.Path(args.work).resolve()
    if not work.is_dir():
        print(json.dumps({"ok": False, "error": "work dir not found"}, ensure_ascii=False))
        return 1
    result = evaluate(work, args.skill)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        if result.get("skipped"):
            print("跳过：%s" % result["skipped"])
            return 0
        print("过程信号 %d/%d 步完成" % (result["done"], result["total"]))
        for s in result["steps"]:
            mark = "✓" if s["ok"] else ("·" if s["optional"] else "✗")
            tail = "" if s["ok"] else ("（可选，未做）" if s["optional"] else "  ← 未执行")
            print("  %s %s%s" % (mark, s["label"], tail))
        if result["missing"]:
            print("缺失：%s" % "、".join(result["missing"]))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())

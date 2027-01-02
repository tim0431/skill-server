#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Consistency and CNIPA compliance checker for patent drawings.

Checks both structural/CNIPA rules inside the drawing spec JSON and
cross-document consistency against a patent specification / disclosure file
(.md, .txt, or .json).

Usage:
    python3 check_drawings.py drawings.json [--doc spec.md] [--json report.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from draw_common import (  # noqa: E402
    FIGURE_NO_RE,
    STEP_ID_RE,
    flatten_text,
    normalize_figures,
    read_json,
    text_units,
)

LOOP_TEXT_RE = re.compile(
    r"修订|重试|重新生成|重新执行|迭代|循环|返回至|返回到|直至|直到|未通过|轮数|收敛|重复执行|回退"
)
MAX_NODES_WARN = 15
MAX_LABEL_UNITS_WARN = 18


class Report:
    def __init__(self) -> None:
        self.items: list[dict[str, str]] = []

    def add(self, level: str, code: str, where: str, message: str) -> None:
        self.items.append({"level": level, "code": code, "where": where, "message": message})

    def error(self, code: str, where: str, message: str) -> None:
        self.add("ERROR", code, where, message)

    def warn(self, code: str, where: str, message: str) -> None:
        self.add("WARN", code, where, message)

    @property
    def errors(self) -> int:
        return sum(1 for i in self.items if i["level"] == "ERROR")

    @property
    def warnings(self) -> int:
        return sum(1 for i in self.items if i["level"] == "WARN")


def load_doc_text(doc_path: Path | None, spec_data: dict[str, Any]) -> str:
    if doc_path is not None:
        raw = doc_path.read_text(encoding="utf-8-sig")
        if doc_path.suffix.lower() == ".json":
            try:
                parsed = json.loads(raw)
                return flatten_text(parsed)
            except json.JSONDecodeError:
                return raw
        return raw
    # Fallback: if the spec JSON itself embeds description/claims (like paper2patent JSON)
    parts = []
    for key in ("claims", "description", "abstract"):
        if key in spec_data:
            parts.append(flatten_text(spec_data[key]))
    return "\n".join(parts)


def has_loop_or_decision(fig: dict[str, Any]) -> bool:
    if fig["type"] == "sequence":
        for msg in fig.get("messages") or []:
            if isinstance(msg, dict) and msg.get("kind") in {"alt", "loop", "opt"}:
                return True
        return False
    if any(n.get("shape") == "decision" for n in fig.get("nodes") or []):
        return True
    adj: dict[str, list[str]] = {}
    for edge in fig.get("edges") or []:
        adj.setdefault(edge["from"], []).append(edge["to"])
    state: dict[str, int] = {}

    def dfs(u: str) -> bool:
        state[u] = 1
        for v in adj.get(u, []):
            if state.get(v) == 1 or (not state.get(v) and dfs(v)):
                return True
        state[u] = 2
        return False

    return any(not state.get(u) and dfs(u) for u in list(adj))


def collect_refs_and_labels(fig: dict[str, Any]) -> tuple[list[tuple[str, str]], list[str]]:
    """Return (list of (ref, owner_label), list of all visible labels)."""
    refs: list[tuple[str, str]] = []
    labels: list[str] = []
    if fig["type"] == "sequence":
        for p in fig.get("participants") or []:
            labels.append(p.get("label", ""))
            if p.get("ref"):
                refs.append((str(p["ref"]), p.get("label", p["id"])))
        for m in fig.get("messages") or []:
            if isinstance(m, dict) and m.get("label"):
                labels.append(str(m["label"]))
    else:
        for n in fig.get("nodes") or []:
            labels.append(n.get("label", ""))
            if n.get("ref"):
                refs.append((str(n["ref"]), n.get("label", n["id"])))
        for g in fig.get("groups") or []:
            if isinstance(g, dict):
                if g.get("label"):
                    labels.append(str(g["label"]))
                if g.get("ref"):
                    refs.append((str(g["ref"]), str(g.get("label") or g.get("id", ""))))
        container = fig.get("container")
        if isinstance(container, dict):
            if container.get("label"):
                labels.append(str(container["label"]))
            if container.get("ref"):
                refs.append((str(container["ref"]), str(container.get("label") or "外框")))
    return refs, labels


def run_checks(data: dict[str, Any], doc_text: str) -> Report:
    report = Report()
    figures = normalize_figures(data)
    if not figures:
        report.error("F00", "附图清单", "未找到任何附图配置（drawings 为空）。")
        return report

    fig_nos = [f["figure_no"] for f in figures]
    if fig_nos != list(range(1, len(fig_nos) + 1)):
        report.error("F01", "图号连续性", f"附图应从图1起连续编号，当前为 {fig_nos}。")

    # Global ref-to-name consistency across figures
    global_refs: dict[str, tuple[str, int]] = {}
    compact_doc = re.sub(r"\s+", "", doc_text)

    for fig in figures:
        n = fig["figure_no"]
        where = f"图{n}"
        ftype = fig["type"]

        if ftype == "sequence":
            parts = fig.get("participants") or []
            msgs = fig.get("messages") or []
            if len(parts) < 2:
                report.error("F02", where, "时序图至少需要 2 个参与者（participants）。")
            if not msgs:
                report.warn("F03", where, "时序图没有任何消息交互（messages）。")
            part_ids = {p["id"] for p in parts}
            for idx, m in enumerate(msgs, start=1):
                if not isinstance(m, dict):
                    continue
                if m.get("kind") in {"alt", "loop", "opt", "else", "end"}:
                    continue
                if m.get("from") not in part_ids or m.get("to") not in part_ids:
                    report.error("F05", where, f"第 {idx} 条消息引用了不存在的参与者：{m.get('from')} -> {m.get('to')}。")
            if len(parts) > 6:
                report.warn("F11", where, f"时序图有 {len(parts)} 个参与者，横向过宽，建议控制在 6 个以内或拆图。")
        else:
            nodes = fig.get("nodes") or []
            edges = fig.get("edges") or []
            if not nodes:
                report.error("F02", where, "附图没有任何节点（nodes）。")
                continue
            node_ids = {nd["id"] for nd in nodes}
            connected: set[str] = set()
            for e in edges:
                if e["from"] not in node_ids or e["to"] not in node_ids:
                    report.error("F05", where, f"连线 {e['from']} -> {e['to']} 引用了不存在的节点。")
                else:
                    connected.add(e["from"])
                    connected.add(e["to"])
            if len(nodes) > 1 and not edges:
                report.warn("F09", where, "附图没有任何连接关系，请补充明确连线。")
            elif len(nodes) > 1:
                isolated = [nd["id"] for nd in nodes if nd["id"] not in connected]
                if isolated:
                    report.warn("F09", where, f"存在孤立节点（无连线）：{', '.join(isolated)}。")
            if len(nodes) > MAX_NODES_WARN:
                report.warn("F11", where, f"节点数达到 {len(nodes)} 个（建议 ≤ {MAX_NODES_WARN}），版面可能偏挤，建议拆为主图+子图。")

            if ftype == "layered":
                groups = fig.get("groups") or []
                if not groups:
                    report.error("F02", where, "分层架构图（layered）缺少 groups 分组定义。")
                group_ids = {g["id"] for g in groups if isinstance(g, dict) and g.get("id")}
                for nd in nodes:
                    if nd.get("group") not in group_ids:
                        report.error("F05", where, f"分层图节点 {nd['id']} 的 group（{nd.get('group')}）未在 groups 中定义。")

        refs, labels = collect_refs_and_labels(fig)
        for lbl in labels:
            if FIGURE_NO_RE.search(lbl):
                report.error("F06", where, f"图内文字“{lbl}”包含图号；图号只能放在图下方。")
            if text_units(lbl) > MAX_LABEL_UNITS_WARN and ftype != "sequence":
                report.warn("F12", where, f"节点文字偏长（“{lbl[:20]}…”），建议精简为 15 字以内动宾短语。")
            if doc_text:
                for step in STEP_ID_RE.findall(lbl):
                    if step not in doc_text:
                        report.warn("F07", where, f"图中步骤号 {step} 未在正文/说明书中出现。")

        for ref, owner in refs:
            if ref in global_refs:
                prev_owner, prev_fig = global_refs[ref]
                if prev_owner != owner:
                    report.error(
                        "F08",
                        where,
                        f"附图标记 {ref} 在图{prev_fig}指代“{prev_owner}”，在本图指代“{owner}”；同一标号必须指代同一部件。",
                    )
            else:
                global_refs[ref] = (owner, n)
            if doc_text and ref not in doc_text:
                report.error("F08", where, f"附图标记 {ref}（{owner}）未在正文/说明书文字中出现（违反实施细则第21条）。")

        if doc_text and f"图{n}" not in compact_doc:
            report.warn("F04", where, f"正文/说明书中未提及“图{n}”，请确认附图说明和具体实施方式是否遗漏。")

    # Mechanism check: if doc describes retry/loop/verification, at least one figure should show decision/loop
    if doc_text:
        hit = LOOP_TEXT_RE.search(doc_text)
        if hit and not any(has_loop_or_decision(f) for f in figures):
            report.warn(
                "F10",
                "机制覆盖",
                f"正文包含校验/重试/迭代机制（“{hit.group(0)}”），但所有附图均无判断框、条件块或回环路径。",
            )

    return report


def format_report(report: Report) -> str:
    lines = [f"校验完成：{report.errors} 个错误，{report.warnings} 个警告"]
    for level in ("ERROR", "WARN"):
        for item in report.items:
            if item["level"] == level:
                lines.append(f"[{level}] {item['code']} {item['where']}: {item['message']}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check patent drawing specs and document consistency.")
    parser.add_argument("input", type=Path, help="Drawing spec JSON file.")
    parser.add_argument("--doc", type=Path, help="Optional patent specification / disclosure (.md/.txt/.json).")
    parser.add_argument("--json", type=Path, help="Optional path to write JSON report.")
    args = parser.parse_args()

    try:
        data = read_json(args.input)
        doc_text = load_doc_text(args.doc, data)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    report = run_checks(data, doc_text)
    print(format_report(report))
    if args.json:
        args.json.write_text(
            json.dumps(
                {"errors": report.errors, "warnings": report.warnings, "items": report.items},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    return 1 if report.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

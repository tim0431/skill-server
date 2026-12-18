#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
专利附图文字层提取与坐标分析脚本
=================================
用途：从专利附图 PDF（矢量文字层）中提取：
  1. 每页（每张图）的全部文字 span 及其 bbox 坐标（text_spans.json；上标/下标 span 带 va=sup/sub）
     以及按行拼接、带上下标标记的文字（text_lines.json，如 λ(α^{0})の評価回路）
  2. 每页的矩形框坐标（rects.json）——用于将文字关联到框体
  3. 每页的疑似附图标记列表（数字/字母编号 span）——用于人工/LLM 关联
同时输出人类可读报告（--report），辅助确认「附图标记 ↔ 日文原文」映射。

依赖：PyMuPDF (fitz)。安装：pip install PyMuPDF
用法：
  python extract_drawing_text.py <附图.pdf> <输出目录> [--report] [--min-rect-w 15 --min-rect-h 8]
示例：
  python extract_drawing_text.py Drawings.pdf ./out --report

输出文件（均写入 <输出目录>）：
  text_spans.json   每页 span 列表：[{t, x0, y0, x1, y1, size, cx, cy}]
  rects.json        每页矩形框列表：[[x0,y0,x1,y1], ...]
  marks_report.txt  每页疑似附图标记（纯数字 / 数字+字母如 32A / S10 / d / p1 等）
"""

import argparse
import json
import os
import re
import sys

try:
    import fitz  # PyMuPDF
except ImportError:
    sys.exit("缺少依赖 PyMuPDF，请先执行: pip install PyMuPDF")


def _script_kind(s, base, ldir):
    """相对同一行正常字号的 span 判断上标/下标；按行方向换算基线偏移，竖排/旋转图同样适用。"""
    if s.get("flags", 0) & 1:
        return "sup"
    if base is None or s["size"] >= 0.85 * base["size"]:
        return None
    dx, dy = ldir
    off = (s["origin"][0] - base["origin"][0]) * dy - (s["origin"][1] - base["origin"][1]) * dx
    if off > 0.12 * base["size"]:
        return "sup"
    if off < -0.05 * base["size"]:
        return "sub"
    return None


def extract_spans(page):
    """提取页面中所有文字 span（含坐标、字号、上下标）及按行拼接的文字（上标 ^{…}、下标 _{…}）。"""
    spans, lines = [], []
    d = page.get_text("dict")
    for block in d.get("blocks", []):
        if block.get("type") != 0:  # 仅文字块
            continue
        for line in block.get("lines", []):
            raw = [sp for sp in line.get("spans", []) if sp.get("text", "").strip()]
            if not raw:
                continue
            big = max(sp["size"] for sp in raw)
            full = [i for i, sp in enumerate(raw) if sp["size"] >= 0.85 * big]
            parts = []
            for i, span in enumerate(raw):
                base = raw[min(full, key=lambda j: abs(j - i))] if full else None
                va = _script_kind(span, base, line.get("dir", (1, 0)))
                t = span["text"].strip()
                x0, y0, x1, y1 = span["bbox"]
                item = {
                    "t": t,
                    "x0": round(x0, 1), "y0": round(y0, 1),
                    "x1": round(x1, 1), "y1": round(y1, 1),
                    "cx": round((x0 + x1) / 2, 1), "cy": round((y0 + y1) / 2, 1),
                    "size": round(span.get("size", 0), 1),
                }
                if va:
                    item["va"] = va
                spans.append(item)
                if va and parts and parts[-1][0] == va:
                    parts[-1][1] += t
                else:
                    parts.append([va, t if va else span["text"]])
            lx0, ly0, lx1, ly1 = line["bbox"]
            lines.append({
                "t": "".join(("^{%s}" if va == "sup" else "_{%s}" if va == "sub" else "%s") % txt
                             for va, txt in parts if txt.strip() or not va).strip(),
                "cx": round((lx0 + lx1) / 2, 1), "cy": round((ly0 + ly1) / 2, 1),
                "size": round(big, 1),
            })
    return spans, lines


def extract_rects(page, min_w=15, min_h=8):
    """提取页面中大于阈值的矩形框（过滤细线/装饰）。"""
    rects = []
    for d in page.get_drawings():
        r = d["rect"]
        if r.width > min_w and r.height > min_h:
            rects.append([round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)])
    return rects


def looks_like_mark(t):
    """判断 span 是否疑似附图标记（数字、数字+字母、Sxx、d、p1~p3 等短标记）。"""
    if re.fullmatch(r"\d{1,4}", t):
        return True
    if re.fullmatch(r"\d{1,3}[A-Za-z]", t):  # 32A / 2A 等
        return True
    if re.fullmatch(r"S\d{2}", t):           # S10 等步骤号
        return True
    if t in ("d", "D") or re.fullmatch(r"p\d", t):
        return True
    return False


def main():
    ap = argparse.ArgumentParser(description="专利附图文字层提取")
    ap.add_argument("pdf", help="附图 PDF 路径")
    ap.add_argument("outdir", help="输出目录")
    ap.add_argument("--report", action="store_true", help="同时输出人类可读报告")
    ap.add_argument("--min-rect-w", type=float, default=15.0)
    ap.add_argument("--min-rect-h", type=float, default=8.0)
    args = ap.parse_args()

    os.makedirs(args.outdir, exist_ok=True)
    doc = fitz.open(args.pdf)
    n = len(doc)

    all_spans, all_lines, all_rects, all_marks = {}, {}, {}, {}
    for pno in range(n):
        page = doc[pno]
        spans, lines = extract_spans(page)
        rects = extract_rects(page, args.min_rect_w, args.min_rect_h)
        marks = sorted({s["t"] for s in spans if looks_like_mark(s["t"])})
        all_spans[pno + 1] = spans
        all_lines[pno + 1] = lines
        all_rects[pno + 1] = rects
        all_marks[pno + 1] = marks

    with open(os.path.join(args.outdir, "text_spans.json"), "w", encoding="utf-8") as f:
        json.dump(all_spans, f, ensure_ascii=False, indent=1)
    with open(os.path.join(args.outdir, "text_lines.json"), "w", encoding="utf-8") as f:
        json.dump(all_lines, f, ensure_ascii=False, indent=1)
    with open(os.path.join(args.outdir, "rects.json"), "w", encoding="utf-8") as f:
        json.dump(all_rects, f, ensure_ascii=False, indent=1)

    if args.report:
        rep = []
        for pno in range(1, n + 1):
            rep.append(f"===== 第 {pno} 页（共 {n} 页）=====")
            rep.append(f"文字 span 数: {len(all_spans[pno])} | 矩形框数: {len(all_rects[pno])}")
            rep.append(f"疑似附图标记: {'、'.join(all_marks[pno]) if all_marks[pno] else '(无)'}")
            rep.append("")
            scripted = [ln["t"] for ln in all_lines[pno] if "^{" in ln["t"] or "_{" in ln["t"]]
            if scripted:
                rep.append("含上下标的行（上标 ^{…}、下标 _{…}，填表时照此保留）:")
                rep.extend(f"  {t}" for t in scripted)
                rep.append("")
            for s in sorted(all_spans[pno], key=lambda x: (round(x["y0"] / 8), x["x0"])):
                va = f" {s['va']}" if s.get("va") else ""
                rep.append(f"  {s['t']!r:<24} x0={s['x0']:6.1f} y0={s['y0']:6.1f} size={s['size']}{va}")
            rep.append("")
        with open(os.path.join(args.outdir, "marks_report.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(rep))

    print(f"完成：{n} 页，输出至 {os.path.abspath(args.outdir)}")


if __name__ == "__main__":
    main()

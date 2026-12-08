#!/usr/bin/env python3
"""
按 figtable.json 生成附图翻译 Word 交付文档：只含标题、各图图号与三列对照表。

单元格文字中的上下标用标记写：上标 ^{…}、下标 _{…}，如 λ(α^{0})の評価回路、e_{p-1}、(α^{i})^{5}；
本脚本把标记转为 Word 上标/下标格式，标记本身不会出现在文档里。

figtable.json 格式：
{"title": "附图文字中文翻译对照表",
 "header": ["附图标记", "外语原文（日文）", "中文译文"],
 "figures": [{"no": "图1", "rows": [["1", "情報処理システム", "信息处理系统"], ...]}, ...]}

用法：python build_docx.py figtable.json 输出.docx
"""
import argparse
import json
import re
import sys

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt

SCRIPT = re.compile(r"(\^\{[^{}]*\}|_\{[^{}]*\})")
LATIN = "Times New Roman"
CN_FONT = "SimSun"
JA_FONT = "MS Mincho"


def set_font(run, east, size=10.5, bold=False):
    run.font.name = LATIN
    run.font.size = Pt(size)
    run.font.bold = bold
    rpr = run._element.get_or_add_rPr()
    rpr.get_or_add_rFonts().set(qn("w:eastAsia"), east)


def add_text(par, text, east, size=10.5, bold=False):
    for part in SCRIPT.split(str(text)):
        if not part:
            continue
        if part[:2] in ("^{", "_{"):
            run = par.add_run(part[2:-1])
            if part[0] == "^":
                run.font.superscript = True
            else:
                run.font.subscript = True
        else:
            run = par.add_run(part)
        set_font(run, east, size, bold)


def leftover_marks(text):
    rest = SCRIPT.sub("", str(text))
    return "^{" in rest or "_{" in rest


def main():
    ap = argparse.ArgumentParser(description="附图翻译对照表 docx 生成（支持上下标）")
    ap.add_argument("figtable")
    ap.add_argument("out")
    args = ap.parse_args()

    data = json.load(open(args.figtable, encoding="utf-8"))
    title = data.get("title") or "附图文字中文翻译对照表"
    header = data.get("header") or ["附图标记", "外语原文（日文）", "中文译文"]
    figures = [f for f in data.get("figures", []) if f.get("rows")]

    doc = Document()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_text(p, title, CN_FONT, 16, True)

    bad, n_script = [], 0
    for fig in figures:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(10)
        p.paragraph_format.keep_with_next = True
        add_text(p, fig["no"], CN_FONT, 12, True)

        table = doc.add_table(rows=1, cols=3)
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for i, h in enumerate(header):
            cp = table.rows[0].cells[i].paragraphs[0]
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            add_text(cp, h, CN_FONT, 10.5, True)
        for row in fig["rows"]:
            row = (list(row) + ["", "", ""])[:3]
            cells = table.add_row().cells
            for i, val in enumerate(row):
                cp = cells[i].paragraphs[0]
                if i == 0:
                    cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
                add_text(cp, val, JA_FONT if i == 1 else CN_FONT)
                n_script += len(SCRIPT.findall(str(val)))
                if leftover_marks(val):
                    bad.append(f"{fig['no']}: {val}")

    doc.save(args.out)
    print(f"完成：{len(figures)} 张图，{sum(len(f['rows']) for f in figures)} 行，上下标 {n_script} 处 -> {args.out}")
    if bad:
        print("警告：以下单元格的上下标标记未能解析（检查括号是否成对、是否嵌套）：", *bad, sep="\n  ")
        sys.exit(2)


if __name__ == "__main__":
    main()

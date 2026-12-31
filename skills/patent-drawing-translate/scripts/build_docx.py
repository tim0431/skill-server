#!/usr/bin/env python3
"""
按 figtable.json 生成附图翻译 Word 交付文档：只含标题、各图图号与三列对照表；
说明书中图片形式的表格 / 化学式 / 数学式（no 为 表N、化N、数N、式N）排在各图之后，同样一个编号一张三列表，
表头默认「序号 / 外语原文（日文） / 中文译文」，序号列留空时自动编号。

单元格文字中的上下标用标记写：上标 ^{…}、下标 _{…}，如 λ(α^{0})の評価回路、e_{p-1}、(α^{i})^{5}；
本脚本把标记转为 Word 上标/下标格式，标记本身不会出现在文档里。

生成前做译法一致性检查（不通过则不生成文档，退出码 3）：
  1. 同一日文原文（整格相同）在所有图中只能有一种中文译文；
  2. terms 中登记的每个术语，以及整格出现过且译法唯一的日文名词术语（不含助词/标点的格），凡在其他单元格的日文里出现，
     对应中文里必须含同一译法（如「最大の静電容量」→「最大静电电容」，不能有的格写「最大的静电电容」）。
  确属语境不同、必须用不同译法的日文，写进 variants_ok 并在回复中说明理由。

figtable.json 格式：
{"title": "附图文字中文翻译对照表",
 "header": ["附图标记", "外语原文（日文）", "中文译文"],
 "terms": {"静電容量": "静电电容", "最大の静電容量": "最大静电电容"},
 "variants_ok": [],
 "figures": [{"no": "图1", "rows": [["1", "情報処理システム", "信息处理系统"], ...]},
             {"no": "表2", "rows": [["", "粘着剤層", "粘合剂层"], ["", "厚み(μm)", "厚度(μm)"], ...]}, ...]}
每项可用 "header" 覆盖该表表头。

用法：python build_docx.py figtable.json 输出.docx
"""
import argparse
import json
import re
import sys
import unicodedata

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt

SCRIPT = re.compile(r"(\^\{[^{}]*\}|_\{[^{}]*\})")
JA_CHAR = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
SENTENCE = re.compile(r"[をがはにでへと、。，．？！]")
SPEC_ITEM = re.compile(r"^(表|化|数|式)\s*\d+")
SPEC_HEADER = ["序号", "外语原文", "中文译文"]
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


def norm(text):
    text = SCRIPT.sub(lambda m: m.group(0)[2:-1], str(text))
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def check_terms(figures, terms, variants_ok):
    """返回译法不一致的问题清单。"""
    skip = {norm(v) for v in variants_ok}
    cells = [(f["no"], norm(r[1]), norm(r[2])) for f in figures for r in f["rows"]
             if len(r) >= 3 and norm(r[1]) and norm(r[1]) not in skip]
    problems = []

    by_ja = {}
    for no, ja, cn in cells:
        by_ja.setdefault(ja, {}).setdefault(cn, []).append(no)
    for ja, cns in by_ja.items():
        if len(cns) > 1:
            alts = "；".join(f"「{cn}」({'、'.join(dict.fromkeys(nos))})" for cn, nos in cns.items())
            problems.append(f"同一外文「{ja}」有 {len(cns)} 种译法：{alts}")

    glossary = {norm(k): norm(v) for k, v in terms.items() if norm(k) and norm(k) not in skip}
    for ja, cns in by_ja.items():
        if len(cns) == 1 and len(ja) >= 3 and JA_CHAR.search(ja) and not SENTENCE.search(ja) and ja not in glossary:
            glossary[ja] = next(iter(cns))
    explicit_terms = {norm(k) for k, v in terms.items() if norm(k) and norm(k) not in skip and norm(v)}
    kana_word = re.compile(r"^[\u30a0-\u30ff]+$")
    ascii_word = re.compile(r"^[A-Za-z0-9]+$")
    def _is_embedded_in_word(short_t, long_t):
        # 仅当短词被包在更长的纯片假名/纯字母数字词内（如 インター⊂インターネット），
        # 或长词来自显式术语表 terms 时，才视为词条覆盖而非复合词。
        if long_t in explicit_terms:
            return True
        if kana_word.match(short_t):
            for m in re.finditer(re.escape(short_t), long_t):
                l_ch = long_t[m.start() - 1] if m.start() > 0 else ""
                r_ch = long_t[m.end()] if m.end() < len(long_t) else ""
                if (l_ch and kana_word.match(l_ch)) or (r_ch and kana_word.match(r_ch)):
                    return True
        if ascii_word.match(short_t):
            for m in re.finditer(re.escape(short_t), long_t):
                l_ch = long_t[m.start() - 1] if m.start() > 0 else ""
                r_ch = long_t[m.end()] if m.end() < len(long_t) else ""
                if (l_ch and ascii_word.match(l_ch)) or (r_ch and ascii_word.match(r_ch)):
                    return True
        return False

    glossary_items = [(k, v) for k, v in sorted(glossary.items(), key=lambda kv: -len(kv[0])) if v]
    for term, tr in glossary_items:
        longer = [lt for lt, _ in glossary_items if len(lt) > len(term) and term in lt and _is_embedded_in_word(term, lt)]
        for no, ja, cn in cells:
            if term not in ja:
                continue
            if longer:
                masked = ja
                for lt in longer:
                    if lt in masked:
                        masked = masked.replace(lt, "\x00" * len(lt))
                if term not in masked:
                    continue
            if tr not in cn:
                problems.append(f"{no}「{ja}」→「{cn}」：其中「{term}」应译作「{tr}」")
    return list(dict.fromkeys(problems))


def main():
    ap = argparse.ArgumentParser(description="附图翻译对照表 docx 生成（支持上下标、检查译法一致）")
    ap.add_argument("figtable")
    ap.add_argument("out")
    args = ap.parse_args()

    data = json.load(open(args.figtable, encoding="utf-8"))
    title = data.get("title") or "附图文字中文翻译对照表"
    _has_ja = any(JA_CHAR.search(str(r[1])) for f in data.get("figures", []) for r in f.get("rows", []) if len(r) >= 2)
    _lang_label = "日文" if _has_ja else "英文"
    header = data.get("header") or ["附图标记", f"外语原文（{_lang_label}）", "中文译文"]
    figures = [f for f in data.get("figures", []) if f.get("rows")]
    figures = ([f for f in figures if not SPEC_ITEM.match(str(f["no"]))]
               + [f for f in figures if SPEC_ITEM.match(str(f["no"]))])

    problems = check_terms(figures, data.get("terms") or {}, data.get("variants_ok") or [])
    if problems:
        print("译法不一致，未生成文档。请按中文说明书的译法统一后重跑"
              "（确属语境不同的日文写进 variants_ok，并在回复中说明）：", *problems, sep="\n  ")
        sys.exit(3)

    doc = Document()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_text(p, title, CN_FONT, 16, True)

    bad, n_script = [], 0
    for fig in figures:
        spec = bool(SPEC_ITEM.match(str(fig["no"])))
        head = fig.get("header") or (SPEC_HEADER if spec else header)
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(10)
        p.paragraph_format.keep_with_next = True
        add_text(p, fig["no"], CN_FONT, 12, True)

        table = doc.add_table(rows=1, cols=3)
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for i, h in enumerate(head):
            cp = table.rows[0].cells[i].paragraphs[0]
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            add_text(cp, h, CN_FONT, 10.5, True)
        for k, row in enumerate(fig["rows"], 1):
            row = (list(row) + ["", "", ""])[:3]
            if spec and not str(row[0]).strip():
                row[0] = str(k)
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
    n_spec = sum(1 for f in figures if SPEC_ITEM.match(str(f["no"])))
    print(f"完成：{len(figures) - n_spec} 张图、{n_spec} 个说明书表格/公式，{sum(len(f['rows']) for f in figures)} 行，上下标 {n_script} 处，译法一致性检查通过 -> {args.out}")
    if bad:
        print("警告：以下单元格的上下标标记未能解析（检查括号是否成对、是否嵌套）：", *bad, sep="\n  ")
        sys.exit(2)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""把取回的四部分内容排成一份 Word 文档。

只放专利正文：发明名称 + 摘要 + 权利要求 + 说明书，不加任何说明性文字
（不写「数据源」「原文照录」，不插入模型自己的备注）。

原文里的富文本要保住：
- <sub>/<sup> → Word 的上下标（化学式 Al_x Ga_y In_1-x-y As_z P_1-z 全靠它）
- <b>/<i>     → 粗体/斜体
- <table>     → Word 表格
- <img>       → 占位「[图]」，并在统计里计数（图片需鉴权下载，不静默丢弃）
- 段号【NNNN】单独成行，与正文分两段输出（便于阅读与后续模板/校对匹配）
"""
import argparse
import html
import json
import pathlib
import re
import sys
from html.parser import HTMLParser

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt, Cm

from recover_headings import enrich_description

_INLINE = {"sub": "sub", "sup": "sup", "b": "bold", "strong": "bold",
           "i": "italic", "em": "italic"}
_LEADING_PARA_RE = re.compile(r"^(\s*)(【[0-9０-９]{4}】|\[[0-9０-９]{4}\])(.*)$", re.S)


class _RichText(HTMLParser):
    """把 HTML 片段解析成「行 → [(文字, 样式)]」，并收集表格与图片数。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = [[]]
        self.done = []
        self.stack = []
        self.table_rows = []
        self.cur_row = None
        self.cur_cell = None
        self.images = 0
        self.in_wo_sec = False

    def _style(self):
        st = {}
        for tag in self.stack:
            if tag in _INLINE:
                st[_INLINE[tag]] = True
        return st

    def _emit(self, text):
        if getattr(self, "pending_num", None) and text.strip():
            if re.match(r"\s*%s\s*[.．、]" % re.escape(self.pending_num[:-2]), text):
                self.pending_num = None
            else:
                text, self.pending_num = self.pending_num + text.lstrip(), None
        if not text:
            return
        if self.cur_cell is not None:
            self.cur_cell.append(text)
            return
        self.lines[-1].append((text, self._style()))

    def _newline(self, as_heading=False):
        if self.cur_cell is not None:
            return
        if self.lines[-1]:
            if as_heading:
                self.done.append(("__HEADING__", self.lines[-1]))
            else:
                self.done.append(self.lines[-1])
        self.lines.append([])

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "br":
            self._newline()
        elif tag in ("p", "div", "li", "h1", "h2", "h3", "h4"):
            self._newline()
            a = dict(attrs)
            if tag == "h3" and "wo-sec" in (a.get("class") or ""):
                self.in_wo_sec = True
            if tag == "div" and "clm" in (a.get("class") or "") and (a.get("num") or "").strip():
                self.pending_num = "%s. " % (a["num"].strip().lstrip("0") or "0")
        elif tag == "img":
            self.images += 1
            self._emit("[图]")
        elif tag == "table":
            self._newline()
            self.table_rows = []
        elif tag == "tr":
            self.cur_row = []
        elif tag in ("td", "th"):
            self.cur_cell = []
        elif tag in _INLINE:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _INLINE:
            if self.stack and self.stack[-1] == tag:
                self.stack.pop()
            elif tag in self.stack:
                self.stack.remove(tag)
        elif tag in ("p", "div", "li", "h1", "h2", "h3", "h4"):
            is_h = (tag == "h3" and self.in_wo_sec)
            self._newline(as_heading=is_h)
            if tag == "h3":
                self.in_wo_sec = False
        elif tag in ("td", "th"):
            if self.cur_row is not None and self.cur_cell is not None:
                self.cur_row.append("".join(self.cur_cell).strip())
            self.cur_cell = None
        elif tag == "tr":
            if self.cur_row:
                self.table_rows.append(self.cur_row)
            self.cur_row = None
        elif tag == "table":
            if self.table_rows:
                self.done.append(("__TABLE__", self.table_rows))
            self.table_rows = []

    def handle_data(self, data):
        self._emit(data)

    def result(self):
        self._newline()
        out = []
        for item in self.done:
            if isinstance(item, tuple) and item and item[0] == "__TABLE__":
                out.append(("table", item[1]))
                continue
            is_heading = isinstance(item, tuple) and item and item[0] == "__HEADING__"
            raw_runs = item[1] if is_heading else item
            runs = []
            for text, st in raw_runs:
                t = re.sub(r"[ \t\u3000]+", " ", text)
                if t:
                    runs.append((t, st))
            if not runs:
                continue
            runs[0] = (runs[0][0].lstrip(), runs[0][1])
            runs[-1] = (runs[-1][0].rstrip(), runs[-1][1])
            if any(t.strip() for t, _ in runs):
                out.append(("heading" if is_heading else "text", runs))
        return out, self.images


def parse_rich(text):
    """返回 (blocks, image_count)。无标签时走快路径，避免每行开解析器。"""
    if not text:
        return [], 0
    s = html.unescape(str(text))
    # unescape 后才可能出现 <br/>，统一成 <br>
    s = s.replace("<br/>", "<br>").replace("<br />", "<br>")
    if "<" not in s:
        blocks = [("text", [(ln, {})]) for ln in s.replace("\r\n", "\n").split("\n") if ln.strip()]
        return blocks, 0
    p = _RichText()
    p.feed(s)
    blocks, imgs = p.result()
    # HTMLParser 把 \n 当普通字符，这里按行拆开，且**每个 run 保留自己的样式**
    # （早先写成 st = style or st 会把某个 <sub> 的样式串到后面所有文字上）。
    if not any(k == "table" for k, _ in blocks):
        flat = []
        for kind, runs in blocks:
            if kind != "text":
                flat.append((kind, runs))
                continue
            cur = []
            for txt, style in runs:
                parts = txt.split("\n")
                for i, seg in enumerate(parts):
                    if i and cur:
                        flat.append(("text", cur))
                        cur = []
                    if seg:
                        cur.append((seg, dict(style)))
            if cur:
                flat.append(("text", cur))
        blocks = flat
    return blocks, imgs


def _split_leading_para_no(runs):
    """若段首含【NNNN】或[NNNN]段号，拆成 (段号字符串, 剩余 runs)，保留后续上下标等富文本。"""
    full = "".join(t for t, _ in runs)
    m = _LEADING_PARA_RE.match(full)
    if not m:
        return None, runs
    num_tok = m.group(2)
    drop = len(m.group(1)) + len(num_tok)
    rem = []
    pos = 0
    for txt, st in runs:
        end = pos + len(txt)
        if end <= drop:
            pos = end
            continue
        piece = txt[max(0, drop - pos):]
        pos = end
        if piece:
            rem.append((piece, dict(st)))
    while rem:
        stripped = rem[0][0].lstrip()
        if stripped:
            rem[0] = (stripped, rem[0][1])
            break
        rem.pop(0)
    return num_tok, rem


def set_font(run, size=10.5, bold=False, italic=False, sub=False, sup=False):
    run.font.size = Pt(size)
    run.bold = bold
    run.italic = italic
    if sub:
        run.font.subscript = True
    if sup:
        run.font.superscript = True
    run.font.name = "Times New Roman"
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), "SimSun")


def add_blocks(doc, blocks):
    for kind, payload in blocks:
        if kind == "table":
            rows = payload
            if not rows:
                continue
            cols = max(len(r) for r in rows)
            t = doc.add_table(rows=len(rows), cols=cols)
            t.style = "Table Grid"
            for ri, row in enumerate(rows):
                for ci in range(cols):
                    cell = t.cell(ri, ci)
                    para = cell.paragraphs[0]
                    para.text = ""
                    set_font(para.add_run(row[ci] if ci < len(row) else ""), size=9)
            continue
        if kind == "heading":
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(6)
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.line_spacing = 1.4
            p.paragraph_format.keep_with_next = True
            for text, st in payload:
                set_font(p.add_run(text), bold=True, italic=st.get("italic", False),
                         sub=st.get("sub", False), sup=st.get("sup", False))
            continue

        para_no, body_runs = _split_leading_para_no(payload)
        if para_no:
            np = doc.add_paragraph()
            np.paragraph_format.space_after = Pt(0)
            np.paragraph_format.line_spacing = 1.4
            np.paragraph_format.keep_with_next = True
            set_font(np.add_run(para_no), bold=True)
            if not any(t.strip() for t, _ in body_runs):
                continue
            payload = body_runs

        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(2)
        p.paragraph_format.line_spacing = 1.4
        for text, st in payload:
            set_font(p.add_run(text), bold=st.get("bold", False), italic=st.get("italic", False),
                     sub=st.get("sub", False), sup=st.get("sup", False))


def add_section(doc, title, text, counter):
    h = doc.add_paragraph()
    h.paragraph_format.space_before = Pt(14)
    h.paragraph_format.space_after = Pt(6)
    set_font(h.add_run(title), size=14, bold=True)
    blocks, imgs = parse_rich(text)
    counter["images"] += imgs
    if blocks:
        add_blocks(doc, blocks)
    return blocks


def build(data_path, out_path, number=None, pdf_path=None):
    data = json.loads(pathlib.Path(data_path).read_text(encoding="utf-8"))
    pn = number or data.get("number") or ""
    title = str(data.get("title") or "").strip()
    counter = {"images": 0}

    out = pathlib.Path(out_path)
    resolved_pdf = pdf_path or ""
    if not resolved_pdf and pn:
        cand = out.parent / f"{pn}-国际公开.pdf"
        if cand.is_file():
            resolved_pdf = str(cand)

    desc_text = data.get("description") or ""
    enrich_info = {"used_pdf": False, "headings": [], "prefixes": [], "fig_splits": 0, "pages_scanned": []}
    if resolved_pdf:
        try:
            desc_text, enrich_info = enrich_description(desc_text, resolved_pdf, title=title)
        except Exception as exc:
            enrich_info["error"] = f"{type(exc).__name__}: {exc}"

    doc = Document()
    for s in doc.sections:
        s.top_margin = Cm(2.2)
        s.bottom_margin = Cm(2.2)
        s.left_margin = Cm(2.4)
        s.right_margin = Cm(2.4)

    # 标题 + 公开号（只这两行，不加数据源/申请人等说明性内容）
    t = doc.add_paragraph()
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    t.paragraph_format.space_before = Pt(6)
    t.paragraph_format.space_after = Pt(4)
    set_font(t.add_run(title), size=17, bold=True)

    sub = doc.add_paragraph()
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_font(sub.add_run(pn), size=10)

    stats = {"title": len(title)}
    sec_texts = {
        "abstract": data.get("abstract") or "",
        "claims": data.get("claims") or "",
        "description": desc_text,
    }
    for name, key in (("摘要", "abstract"), ("权利要求", "claims"), ("说明书", "description")):
        blocks = add_section(doc, name, sec_texts[key], counter)
        stats[key] = sum(
            len(txt) for kind, runs in blocks
            if kind in ("text", "heading") for txt, _ in runs
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return {
        "ok": True,
        "output": str(out),
        "bytes": out.stat().st_size,
        "chars": stats,
        "images_marked": counter["images"],
        "paragraphs": len(doc.paragraphs),
        "pdf_enrich": enrich_info,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--number", default="")
    ap.add_argument("--pdf", default="", help="可选：国际公开 PDF 路径，用于补回缺失的小标题/文献前缀/图号")
    a = ap.parse_args()
    try:
        stats = build(a.data, a.out, a.number, a.pdf)
    except FileNotFoundError:
        print(json.dumps({"ok": False, "error": "找不到 %s" % a.data}, ensure_ascii=False))
        return 1
    except (ValueError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": "数据格式错误：%s" % exc}, ensure_ascii=False))
        return 1
    print(json.dumps(stats, ensure_ascii=False))
    if stats["bytes"] < 10 * 1024:
        print("警告：文档仅 %d 字节，正文可能不完整" % stats["bytes"], file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

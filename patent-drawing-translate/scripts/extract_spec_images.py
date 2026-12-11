#!/usr/bin/env python3
"""
导出说明书中图片形式的表格 / 化学式 / 数学式（【表N】【化N】【数N】【式N】），供 OCR 后翻译。

用法：python extract_spec_images.py <说明书.docx|.pdf> <输出目录>
输出：<输出目录>/表1.png、化1.png、数1.png …（同一编号多张图时为 表3-2.png），以及 index.json：
  [{"label": "表1", "file": "表1.png", "width": 1169, "height": 222, "tall": false, "source": "docx 第851段"}, ...]
tall=true 表示图片竖长，常见为整页旋转 90° 的大表，OCR 前要用 PIL 旋转后再识别。
"""
import io
import json
import os
import re
import sys
import unicodedata

from PIL import Image

LABEL = re.compile(r"[【\[［]\s*(表|化学式|化|数学式|数|式)\s*(\d+)\s*[】\]］]|^(表|化学式|数学式)\s*(\d+)$")


def label_of(text):
    t = unicodedata.normalize("NFKC", text or "").strip()
    m = LABEL.search(t)
    if not m:
        return None
    kind, n = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    kind = {"化学式": "化", "数学式": "数"}.get(kind, kind)
    return f"{kind}{int(n)}"


def save(blob_or_img, outdir, label, used, source, items):
    try:
        im = blob_or_img if isinstance(blob_or_img, Image.Image) else Image.open(io.BytesIO(blob_or_img))
        im.load()
    except Exception as e:
        items.append({"label": label, "file": None, "source": source, "error": f"无法读取图片：{e}"})
        return
    used[label] = used.get(label, 0) + 1
    name = label if used[label] == 1 else f"{label}-{used[label]}"
    path = os.path.join(outdir, name + ".png")
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    im.save(path)
    w, h = im.size
    items.append({"label": label, "file": name + ".png", "width": w, "height": h,
                  "tall": h > 1.3 * w, "source": source})


def from_docx(src, outdir):
    from docx import Document
    from docx.oxml.ns import qn
    doc = Document(src)
    items, used, current = [], {}, None
    for i, par in enumerate(doc.paragraphs):
        lab = label_of(par.text)
        if lab:
            current = lab
        blips = par._p.findall(".//" + qn("a:blip"))
        if not blips:
            if par.text.strip() and not lab:
                current = None
            continue
        if not current:
            continue
        for b in blips:
            part = doc.part.related_parts.get(b.get(qn("r:embed")))
            if part is not None:
                save(part.blob, outdir, current, used, f"docx 第{i}段", items)
    return items


def from_pdf(src, outdir):
    import fitz
    doc = fitz.open(src)
    items, used = [], {}
    for pno, page in enumerate(doc, 1):
        marks = []
        for b in page.get_text("blocks"):
            lab = label_of(b[4].strip().splitlines()[0] if b[4].strip() else "")
            if lab:
                marks.append((b[3], lab))
        if not marks:
            continue
        marks.sort()
        imgs = [(r, x[0]) for x in page.get_images(full=True) for r in page.get_image_rects(x[0])]
        for k, (y, lab) in enumerate(marks):
            y_end = marks[k + 1][0] if k + 1 < len(marks) else page.rect.y1
            hit = [(r, xref) for r, xref in imgs if r.y0 >= y - 5 and r.y0 < y_end]
            if hit:
                for r, xref in hit:
                    pix = page.get_pixmap(clip=r, dpi=300)
                    save(Image.open(io.BytesIO(pix.tobytes("png"))), outdir, lab, used, f"PDF 第{pno}页", items)
            else:
                clip = fitz.Rect(page.rect.x0, y, page.rect.x1, y_end)
                if clip.height > 20:
                    pix = page.get_pixmap(clip=clip, dpi=300)
                    save(Image.open(io.BytesIO(pix.tobytes("png"))), outdir, lab, used, f"PDF 第{pno}页（按版面裁剪）", items)
    return items


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    src, outdir = sys.argv[1], sys.argv[2]
    os.makedirs(outdir, exist_ok=True)
    items = from_pdf(src, outdir) if src.lower().endswith(".pdf") else from_docx(src, outdir)
    with open(os.path.join(outdir, "index.json"), "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    for it in items:
        print(it["label"], it.get("file"), f'{it.get("width")}x{it.get("height")}', "竖长(可能需旋转)" if it.get("tall") else "", it["source"], it.get("error", ""))
    print(f"共 {len(items)} 张 -> {outdir}/index.json")


if __name__ == "__main__":
    main()

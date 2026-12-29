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
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata

from PIL import Image

LABEL = re.compile(
    r"[【\[［]\s*(表|化学式|化|数学式|数|式)\s*(\d+(?:\s*[-－−]\s*\d+)?)\s*[】\]］]"
    r"|^(表|化学式|数学式)\s*(\d+(?:\s*[-－−]\s*\d+)?)$"
)


def label_of(text):
    t = unicodedata.normalize("NFKC", text or "").strip()
    m = LABEL.search(t)
    if not m:
        return None
    kind, n = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    kind = {"化学式": "化", "数学式": "数"}.get(kind, kind)
    parts = [str(int(p)) for p in re.split(r"\s*[-－−]\s*", n.strip())]
    return f"{kind}{'-'.join(parts)}"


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


def vector_kind(blob):
    """EMF/WMF 矢量图（Pillow 在 Linux 上读不了）：返回 'EMF' / 'WMF'，否则 None。"""
    if len(blob) > 44 and blob[:4] == b"\x01\x00\x00\x00" and blob[40:44] == b" EMF":
        return "EMF"
    if blob[:4] in (b"\xd7\xcd\xc6\x9a", b"\x01\x00\x09\x00", b"\x02\x00\x09\x00"):
        return "WMF"
    return None


# 7eb1：Word 公式导出的 EMF 会把「伸缩符号」写成伪码位（字体仍是 Cambria Math）：
#   ∫ → U+0DB1（僧伽罗字母）、大左/右括号 → U+123A/U+123B（埃塞俄比亚字母）。
# 这些码位在数学字体里没有字形，装字体也补不出，LibreOffice 渲染成空白/□，
# 公式不可读（实测 c273c3590e52433f 数1/数2）。送转前改回真实数学码位。
# 仅当 EMF 确用 Cambria Math（公式图）时才改，避免误伤真含僧伽罗/埃塞俄比亚文字的图。
_EMF_ARTIFACT = {0x0DB1: 0x222B, 0x123A: 0x0028, 0x123B: 0x0029}
_CAMBRIA_MATH_UTF16 = "Cambria Math".encode("utf-16-le")


def _fix_emf_math(blob):
    """把 EMF 文本记录里的伪码位改回真实数学码位。返回 (新blob, 命中的原码位列表)。"""
    if _CAMBRIA_MATH_UTF16 not in blob:
        return blob, []
    out = bytearray(blob)
    hits = []
    off, n = 0, len(blob)
    while off + 8 <= n:
        typ, size = struct.unpack_from("<II", blob, off)
        if size < 8 or off + size > n:
            break
        if typ == 84:  # EMR_EXTTEXTOUTW
            nchars, offstr = struct.unpack_from("<II", blob, off + 44)
            so = off + offstr
            if so + nchars * 2 <= off + size:
                for i in range(nchars):
                    cp = struct.unpack_from("<H", blob, so + i * 2)[0]
                    if cp in _EMF_ARTIFACT:
                        struct.pack_into("<H", out, so + i * 2, _EMF_ARTIFACT[cp])
                        hits.append(cp)
        off += size
    return bytes(out), hits


def render_vector_runs(src, runs):
    """a7f0：把含 EMF/WMF 的 run 放进只剩这些图的副本 docx（每页一张），LibreOffice 转 PDF 后逐页渲染、裁掉白边。
    返回 (images, error)；images 与 runs 一一对应。"""
    import copy
    from docx import Document
    from docx.oxml.ns import qn
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return [None] * len(runs), "服务器没有 LibreOffice", {}
    doc = Document(src)
    remap = {}
    for part in doc.part.package.iter_parts():
        if getattr(part, "content_type", "") in ("image/x-emf", "image/x-wmf"):
            fixed, hits = _fix_emf_math(part.blob)
            if hits:
                part._blob = fixed
                remap[str(part.partname)] = sorted(set(hits))
    body = doc.element.body
    sect = body.find(qn("w:sectPr"))
    for c in list(body):
        if c is not sect:
            body.remove(c)
    for k, r in enumerate(runs):
        p = body.makeelement(qn("w:p"), {})
        p.append(copy.deepcopy(r))
        if k + 1 < len(runs):
            br_r = p.makeelement(qn("w:r"), {})
            br_r.append(br_r.makeelement(qn("w:br"), {qn("w:type"): "page"}))
            p.append(br_r)
        if sect is not None:
            sect.addprevious(p)
        else:
            body.append(p)
    tmp = tempfile.mkdtemp(prefix="spec_img_")
    try:
        docx_path = os.path.join(tmp, "vector.docx")
        doc.save(docx_path)
        cmd = [soffice, "-env:UserInstallation=file://" + os.path.join(tmp, "profile"),
               "--headless", "--convert-to", "pdf", "--outdir", tmp, docx_path]
        try:
            subprocess.run(cmd, capture_output=True, timeout=180, env=dict(os.environ, HOME=tmp))
        except subprocess.TimeoutExpired:
            return [None] * len(runs), "LibreOffice 转换超时", {}
        pdf_path = os.path.join(tmp, "vector.pdf")
        if not os.path.isfile(pdf_path):
            return [None] * len(runs), "LibreOffice 转 PDF 失败", {}
        import fitz
        from PIL import ImageChops
        pdf = fitz.open(pdf_path)
        if len(pdf) != len(runs):
            return [None] * len(runs), f"转出的 PDF 有 {len(pdf)} 页，与 {len(runs)} 张图对不上", {}
        out = []
        for page in pdf:
            im = Image.open(io.BytesIO(page.get_pixmap(dpi=300).tobytes("png"))).convert("RGB")
            bbox = ImageChops.difference(im, Image.new("RGB", im.size, "white")).getbbox()
            if not bbox:
                out.append(None)
                continue
            x0, y0, x1, y1 = bbox
            pad = 10
            out.append(im.crop((max(0, x0 - pad), max(0, y0 - pad), min(im.width, x1 + pad), min(im.height, y1 + pad))))
        return out, "转换后是空白页", remap
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def from_docx(src, outdir):
    from docx import Document
    from docx.oxml.ns import qn
    doc = Document(src)
    items, used, current, pending = [], {}, None, []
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
            if part is None:
                continue
            kind = vector_kind(part.blob)
            if kind:
                r = b
                while r is not None and r.tag != qn("w:r"):
                    r = r.getparent()
                if r is not None:
                    pending.append((len(items), current, f"docx 第{i}段", r, kind, str(part.partname)))
                    items.append(None)
                    continue
            save(part.blob, outdir, current, used, f"docx 第{i}段", items)
    if pending:
        imgs, err, remap = render_vector_runs(src, [x[3] for x in pending])
        for (pos, label, source, _, kind, pn), im in zip(pending, imgs):
            one = []
            if im is not None:
                save(im, outdir, label, used, f"{source}（{kind} 矢量图经 LibreOffice 转换）", one)
                hits = remap.get(pn)
                if hits:
                    one[0]["glyph_remapped"] = ["U+%04X→U+%04X" % (c, _EMF_ARTIFACT[c]) for c in hits]
                    one[0]["glyph_note"] = ("源 EMF 把积分/大括号等伸缩符号写成伪码位（Word 公式导出缺陷），"
                                            "已改回真实数学码位后渲染；仍须对照说明书正文核对公式")
                    print(f"[glyph] {label}: 源 EMF 伪码位已重映射 "
                          + ", ".join("U+%04X" % c for c in hits), file=sys.stderr)
            else:
                one.append({"label": label, "file": None, "source": source, "error": f"{kind} 矢量图无法转换：{err}"})
            items[pos] = one[0]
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

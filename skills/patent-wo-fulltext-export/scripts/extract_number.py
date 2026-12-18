#!/usr/bin/env python3
"""从国际公开文本 PDF 里提取 WO 公开号。

做法：先读前 3 页文字（号码几乎总在首页），逐行找 WO 号；找不到再全文扫一遍。
不做 OCR —— 扫描件抽不出文字时明确返回 ok:false，由调用方停下问用户。
"""
import argparse
import json
import re
import sys

_WO = re.compile(r"WO\s*[/\-\s]?\s*(\d{4})\s*[/\-\s]?\s*(\d{6})\s*([A-Z]\d)", re.I)


def _pages_text(path, limit=None):
    """返回 (text, pages_read, method)。优先 pdfplumber，退回 pypdf。"""
    pages = []
    try:
        import pdfplumber  # type: ignore
        with pdfplumber.open(path) as pdf:
            for i, page in enumerate(pdf.pages):
                if limit and i >= limit:
                    break
                pages.append(page.extract_text() or "")
        return "\n".join(pages), len(pages), "pdfplumber"
    except ImportError:
        pass
    except Exception as exc:  # 损坏/加密
        return "", 0, "pdfplumber-error:%s" % type(exc).__name__
    try:
        from pypdf import PdfReader  # type: ignore
        reader = PdfReader(path)
        total = len(reader.pages)
        n = min(total, limit) if limit else total
        for i in range(n):
            try:
                pages.append(reader.pages[i].extract_text() or "")
            except Exception:
                pages.append("")
        return "\n".join(pages), n, "pypdf"
    except ImportError:
        return "", 0, "no-pdf-library"
    except Exception as exc:
        return "", 0, "pypdf-error:%s" % type(exc).__name__


def extract(path):
    text, pages, method = _pages_text(path, limit=3)
    if method.startswith("no-pdf-library"):
        return {"ok": False, "reason": "缺少 PDF 解析库（pdfplumber 或 pypdf）", "method": method}
    if not text.strip():
        return {"ok": False, "reason": "前 3 页抽不出文字（可能是扫描件，需先 OCR）",
                "method": method, "pages_read": pages}
    hits = _WO.findall(text)
    if not hits:
        # 全文再扫一次
        text2, pages2, _ = _pages_text(path)
        hits = _WO.findall(text2)
        pages = pages2
    if not hits:
        return {"ok": False, "reason": "PDF 中找不到 WO 公开号", "method": method, "pages_read": pages,
                "preview": re.sub(r"\s+", " ", text[:300])}
    # 取出现次数最多的那个
    from collections import Counter
    ranked = Counter("WO%s%s%s" % (y, s, k) for y, s, k in hits)
    pn, count = ranked.most_common(1)[0]
    return {"ok": True, "pn": pn, "count": count, "candidates": dict(ranked),
            "method": method, "pages_read": pages}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-f", "--file", required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = extract(a.file)
    print(json.dumps(r, ensure_ascii=False))
    if not r.get("ok"):
        print(r.get("reason"), file=sys.stderr)
    return 0 if r.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())

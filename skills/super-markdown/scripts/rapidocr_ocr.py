#!/usr/bin/env python3
"""
RapidOCR 文本提取脚本（super-markdown 扫描件 OCR 引擎，替代 paddleocr）

相比 paddleocr：
  - 不依赖 paddlepaddle（安装从 40+ 分钟降到约 30 秒）
  - 用 ONNX Runtime 推理，同一套 PP-OCR 模型，准确率接近
  - 支持中文/英文/日文（日文需 models/ 下的 japan 模型）

用法：
  python3 rapidocr_ocr.py <图片路径> [--lang ch|en|japan] [--out file.md]
  python3 rapidocr_ocr.py <PDF路径>  [--lang ch|en|japan] [--out file.md] [--dpi 200]

依赖：
  pip install rapidocr_onnxruntime pymupdf
"""
import sys
import os
import argparse
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = SKILL_DIR / "models"

# 各语言识别模型（相对 models/）
LANG_MODELS = {
    "ch": None,   # 用 rapidocr 内置中英模型
    "en": None,   # 用 rapidocr 内置中英模型
    "japan": "japan_PP-OCRv4_rec_infer.onnx",
}


def load_engine(lang):
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        sys.stderr.write(
            "[rapidocr] 未安装 rapidocr_onnxruntime。请先执行：\n"
            "  pip install rapidocr_onnxruntime\n"
            "（约 30 秒，无需 paddlepaddle）\n"
        )
        sys.exit(2)

    model = LANG_MODELS.get(lang)
    if model:
        model_path = MODELS_DIR / model
        if not model_path.exists():
            sys.stderr.write(
                "[rapidocr] 缺少日文模型 %s\n"
                "  下载：https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.5.0/onnx/PP-OCRv4/rec/japan_PP-OCRv4_rec_infer.onnx\n"
                "  放到 %s 目录\n" % (model, MODELS_DIR)
            )
            sys.exit(2)
        return RapidOCR(rec_model_path=str(model_path))
    return RapidOCR()


def pdf_to_images(pdf_path, dpi=200):
    """PDF 逐页转图像（numpy 数组）"""
    try:
        import fitz  # pymupdf
    except ImportError:
        sys.stderr.write("[rapidocr] 需安装 pymupdf 处理 PDF：pip install pymupdf\n")
        sys.exit(2)
    zoom = dpi / 72
    mat = fitz.Matrix(zoom, zoom)
    images = []
    doc = fitz.open(str(pdf_path))
    for page in doc:
        pix = page.get_pixmap(matrix=mat)
        import numpy as np
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        if pix.n == 4:  # RGBA -> RGB
            img = img[:, :, :3]
        images.append(img)
    doc.close()
    return images


def ocr_image(engine, img):
    result, _ = engine(img)
    if not result:
        return ""
    return "\n".join(str(item[1]) for item in result)


def main():
    ap = argparse.ArgumentParser(description="RapidOCR 文本提取")
    ap.add_argument("input", help="图片或 PDF 路径")
    ap.add_argument("--lang", default="ch", choices=["ch", "en", "japan"], help="识别语言")
    ap.add_argument("--out", default=None, help="输出文件（默认 stdout）")
    ap.add_argument("--dpi", type=int, default=200, help="PDF 转图 DPI")
    args = ap.parse_args()

    src = Path(args.input).expanduser()
    if not src.exists():
        sys.stderr.write("[rapidocr] 文件不存在: %s\n" % src)
        sys.exit(1)

    engine = load_engine(args.lang)
    suffix = src.suffix.lower()

    parts = []
    if suffix == ".pdf":
        images = pdf_to_images(src, args.dpi)
        for i, img in enumerate(images):
            text = ocr_image(engine, img)
            parts.append("## 第%d页\n\n%s\n" % (i + 1, text))
    else:
        text = ocr_image(engine, str(src))
        parts.append(text + "\n")

    output = "\n".join(parts)
    if args.out:
        Path(args.out).write_text(output, encoding="utf-8")
        print("Done: %s" % args.out)
    else:
        sys.stdout.write(output)


if __name__ == "__main__":
    main()

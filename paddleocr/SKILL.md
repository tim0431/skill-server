---
name: paddleocr
description: OCR text extraction from images and scanned PDFs using Baidu's PaddleOCR (PP-OCRv6). Use this skill when the user provides scanned documents, photos, screenshots, or image-based PDFs that need text extraction (OCR). Supports Chinese, English, Japanese, and 100+ languages. Handles table recognition and document layout analysis. Use this skill when markitdown or textutil cannot extract text from a PDF (i.e., the PDF is a scanned/image-based document with no text layer). NOT needed for electronic PDFs or Office documents with embedded text — use office-to-markdown for those.
compatibility: Requires Python 3.9+ and the `paddleocr` + `paddlepaddle` packages (install into any Python 3.9+ environment, see Setup). Runs on CPU, no GPU required. Platform notes: Apple Silicon (M1-M4) must use `paddlepaddle==3.2.1` CPU wheel (3.3.0 has a macOS CPU inference bug); Windows/Linux use the standard CPU wheel.
---

# paddleocr

## Overview

Use PaddleOCR (PP-OCRv6) to extract text from images and scanned PDFs. This is the go-to tool when documents have no embedded text layer (scanned PDFs, photos, screenshots).

## Routing Rules

| Input Type | Tool |
|------------|------|
| Scanned PDF / image-based PDF | **paddleocr** (this skill) |
| Photos / screenshots (.jpg, .png) | **paddleocr** (this skill) |
| Electronic PDF (has text layer) | `office-to-markdown` (markitdown) or `xparse-parse` |
| Office files (.docx, .xlsx, .pptx) | `office-to-markdown` (markitdown) |
| Need table structure from image | **paddleocr** with `--table` mode |

### How to tell if a PDF is scanned

```bash
# Check if PDF has extractable text
python3 -c "
import subprocess
result = subprocess.run(['python3', '-c', '''
from markitdown import MarkItDown
md = MarkItDown()
r = md.convert(\"FILE.pdf\")
text = r.text_content.strip()
print(f\"Text length: {len(text)}\")
print(text[:200])
'''], capture_output=True, text=True)
"
# If text length is near 0 or garbage → scanned PDF → use paddleocr
# If text is readable → electronic PDF → use markitdown
```

Quick check: if `markitdown` returns empty or near-empty content from a PDF, it's likely a scanned document → switch to paddleocr.

## Setup

PaddleOCR is installed in a dedicated Python venv (recommended). Default location `~/paddleocr-venv/`:

```
venv path:  ~/paddleocr-venv/
python:     python3            (Windows: ~/paddleocr-venv/Scripts/python.exe)
cli:        paddleocr          (Windows: ~/paddleocr-venv/Scripts/paddleocr.exe)
```

If not installed, install with:

```bash
# Create venv
python3 -m venv ~/paddleocr-venv

# Install paddlepaddle (CPU version)
# macOS  : pip install paddlepaddle==3.2.1 -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
# Windows: pip install paddlepaddle==3.2.1
# Linux  : pip install paddlepaddle==3.2.1 -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
~/paddleocr-venv/bin/pip install paddlepaddle==3.2.1

# Install paddleocr
~/paddleocr-venv/bin/pip install paddleocr
```

> **Windows**: use `~/paddleocr-venv/Scripts/pip.exe` instead of `~/paddleocr-venv/bin/pip`, and `python -m paddleocr` / `python -m pip` if PATH is not set up.
> **macOS (Apple Silicon M1-M4)**: must use `paddlepaddle==3.2.1` CPU version. Do NOT use 3.3.0 (has CPU inference bug on macOS).
> **First run** downloads model files (~200MB) to `~/.paddlex/` — requires network and disk space.

## Quick Reference

| Goal | Command |
|------|---------|
| OCR an image | `paddleocr ocr -i image.jpg --lang ch` |
| OCR a PDF | `paddleocr ocr -i document.pdf --lang ch` |
| OCR with Japanese | `paddleocr ocr -i image.jpg --lang japan` |
| OCR with English | `paddleocr ocr -i image.jpg --lang en` |
| Save result to file | `paddleocr ocr -i image.jpg --lang ch --save_path output/` |
| Python API (recommended) | `ocr.predict("file.pdf")` → returns list of page results with `rec_texts` |

## Supported Languages

| Language | `--lang` value |
|----------|----------------|
| Chinese | `ch` (default) |
| English | `en` |
| Japanese | `japan` |
| Korean | `korean` |
| French | `french` |
| German | `german` |
| ... | 100+ languages |

## Default Path

1. Confirm the input is an image or scanned PDF (no text layer)
2. Run `paddleocr ocr --input <FILE> --lang ch`
3. Parse the output — extract `rec_texts` from the JSON result
4. If processing a multi-page PDF, results include `page_index` for each page
5. Return extracted text to user, or save to a .txt/.md file

## Usage Examples

### Basic image OCR

```bash
paddleocr ocr -i photo.jpg --lang ch
```

### PDF OCR (scanned documents)

```bash
paddleocr ocr -i scanned.pdf --lang ch
```

### Japanese document OCR

```bash
paddleocr ocr -i patent.jpg --lang japan
```

### Save results to output directory

```bash
paddleocr ocr -i document.pdf --lang ch --save_path /tmp/ocr_output/
```

> ⚠️ `--save_path` 需要写图片可视化结果，依赖字体下载到 `~/.paddlex/fonts/`。如果该目录不可写，会报 PermissionError。纯文本提取建议用 Python API（见下方）。

### Python API usage (v3.7+ — use predict(), NOT ocr())

> ⚠️ **API 变更**：PaddleOCR 3.5+ 废弃了 `ocr()` 方法和 `use_angle_cls` / `cls` 参数，改用 `predict()` 和 `use_textline_orientation`。

```python
from paddleocr import PaddleOCR

ocr = PaddleOCR(use_textline_orientation=True, lang="ch")
result = ocr.predict("image.jpg")

for page in result:
    texts = page['rec_texts']      # list of recognized text strings
    scores = page['rec_scores']    # list of confidence scores
    for t, s in zip(texts, scores):
        print(f"{t} ({s:.4f})")
```

### Extract only text (clean output)

```bash
python3 -c "
from paddleocr import PaddleOCR
ocr = PaddleOCR(use_textline_orientation=True, lang='ch')
result = ocr.predict('image.jpg')
for page in result:
    for t in page['rec_texts']:
        print(t)
"
```

## Multi-page PDF Handling

PaddleOCR processes each page of a PDF automatically. `predict()` returns a list of page results, each containing `rec_texts` (list of strings).

```python
from paddleocr import PaddleOCR

ocr = PaddleOCR(use_textline_orientation=True, lang="ch")
result = ocr.predict("scanned.pdf")

with open("output.md", "w") as f:
    for i, page in enumerate(result):
        f.write(f"## Page {i+1}\n\n")
        for t in page['rec_texts']:
            f.write(t + "\n")
        f.write("\n")
print(f"Done: {len(result)} pages")
```

## When to Stop

Stop and ask the user if:

- The image is too low resolution for meaningful OCR
- The document language is not supported by PaddleOCR
- The PDF is password-protected
- Results are consistently garbage (may need image preprocessing)

## Performance Notes

- **First run** downloads model files (~200MB) to `~/.paddlex/official_models/`
- CPU mode on M3: ~3 seconds per image (first run slower due to model loading)
- Multi-page PDF: proportional to page count (8-page PDF ~25秒)
- Japanese OCR may be slightly slower than Chinese
- If `~/.paddlex/` directory doesn't exist, create it first: `mkdir -p ~/.paddlex/locks/official_models`
- **CLI `--save_path` 需要 `~/.paddlex/fonts/` 可写**（用于可视化结果），纯文本提取用 Python API 更稳妥
- **API 变更**：3.5+ 废弃 `ocr()` / `use_angle_cls` / `cls`，改用 `predict()` / `use_textline_orientation`

## Fallback Options

If PaddleOCR fails:

1. **For electronic PDFs**: Use `office-to-markdown` skill (markitdown)
2. **For PDF parsing**: Use `xparse-parse` skill
3. **For simple text extraction**: Use `pdftotext` (poppler-utils) if available

## Learn More

- GitHub: https://github.com/PaddlePaddle/PaddleOCR
- Docs: https://www.paddleocr.ai/
- Apple Silicon guide: https://www.paddleocr.ai/main/version3.x/pipeline_usage/PaddleOCR-VL-Apple-Silicon.html

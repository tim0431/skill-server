---
name: doc-to-markdown
description: "全能文档转Markdown工具。自动识别文档类型并路由到最佳解析引擎：Office文件(.docx/.xlsx/.pptx/.doc)用markitdown、电子PDF用markitdown/xparse-parse、扫描件PDF自动OCR识别(pytesseract)、图片OCR、HTML/URL、音频转写。支持批量转换、表格提取、结构化分析、多文档对比。"
version: "1.0.0"
---

# doc-to-markdown — 文档转Markdown全能工具

整合三个子引擎，自动路由：

| 子引擎 | 来源 | 适用场景 |
|--------|------|---------|
| **markitdown** | `office-to-markdown` | Office文件、电子PDF、HTML、音频、图片OCR |
| **xparse-cli** | `xparse-parse` | PDF/图片→Markdown/JSON（免费API，零配置） |
| **pdf-ocr** | `pdf-reader-assistant` | 扫描件PDF→自动OCR→结构化分析+Markdown |

---

## 路由规则（按优先级）

### 第一步：判断文件类型

| 文件扩展名 | 首选引擎 | 备选/说明 |
|-----------|---------|-----------|
| `.docx` | markitdown | 结构保留最完整 |
| `.xlsx` | markitdown | 每个sheet→Markdown表格 |
| `.pptx` | markitdown | 每页slide→章节 |
| `.doc`（旧版Word） | textutil→markitdown | `textutil -convert docx` 转docx后再用markitdown |
| `.pdf` | **自动检测**：扫描件→pdf-ocr，电子版→markitdown | markitdown失败时用xparse-parse |
| `.jpg` / `.png` / `.jpeg` / `.tiff` / `.bmp` | pdf-ocr (pytesseract) | 或 markitdown(需额外OCR依赖) |
| `.html` / `.htm` | markitdown / xparse-parse | 两者均可 |
| `.csv` / `.tsv` | markitdown | →Markdown表格 |
| `.json` | markitdown | →结构化Markdown |
| `.mp3` / `.wav` / `.m4a` | markitdown | 音频转写（需额外依赖） |
| 其他/未知 | 先试markitdown | 失败则提示用户 |

### 第二步：PDF 扫描件自动检测

```
前5页文字量 < 50字/页 → 判定为扫描件 → 走 pdf-ocr（pytesseract → easyocr）
前5页文字量 ≥ 50字/页 → 判定为电子版 → 走 markitdown
```

### 第三步：失败回退链

```
markitdown 失败 → xparse-parse → pdf-ocr → 提示用户
```

---

## 环境与依赖

### markitdown（需安装）

```bash
# 安装（Python 3.9+）
python3 -m pip install "markitdown[all]"

# 使用
markitdown <FILE> -o <OUTPUT.md>
```

### xparse-cli（需安装）

```bash
# 安装（macOS/Linux）
source <(curl -fsSL https://dllf.intsig.net/download/2026/Solution/xparse-cli/install.sh)
# 安装（Windows PowerShell）
# irm https://dllf.intsig.net/download/2026/Solution/xparse-cli/install.ps1 | iex

# 使用
xparse-cli parse <FILE>              # Markdown → stdout
xparse-cli parse <FILE> --view json  # JSON → stdout
```

### pdf-ocr（Python依赖需安装，系统需 tesseract）

Python依赖：
```bash
python3 -m pip install pymupdf pdfplumber pytesseract pillow
```

系统依赖（需要安装）：
```bash
brew install tesseract tesseract-lang   # macOS
apt install tesseract-ocr tesseract-ocr-chi-sim  # Linux
# Windows: 安装 https://github.com/UB-Mannheim/tesseract/wiki 并加入 PATH
```

> 说明：本 skill 的 `scripts/` 目录与 SKILL.md 同级（含 extract_pdf.py、analyze_pdf.py），
> 执行脚本时以 skill 目录为当前工作目录，或使用 scripts 的完整路径。

---

## 快速使用

### 1. 转换单个文件

```bash
# Office文件 → Markdown
markitdown document.docx -o document.md

# 电子PDF → Markdown
markitdown report.pdf -o report.md

# 扫描件PDF → OCR → Markdown
python3 \
  scripts/extract_pdf.py \
  scanned.pdf 2>/dev/null | \
  python3 -c "
import sys, json
data = json.load(sys.stdin)
if data.get('success'):
    print('# OCR提取结果\n')
    print(data.get('full_text', ''))
    if data.get('tables'):
        print('\n## 表格\n')
        for t in data['tables']:
            print(f'第{t[\"page\"]}页 表格{t[\"table_index\"]} ({t[\"rows\"]}行×{t[\"cols\"]}列)')
            print(t['markdown'])
            print()
"

# PDF → 结构化分析报告
python3 \
  scripts/extract_pdf.py \
  report.pdf > /tmp/pdf_extract.json
python3 \
  scripts/analyze_pdf.py \
  /tmp/pdf_extract.json

# URL → Markdown
markitdown https://example.com -o page.md
```

### 2. 批量转换

```bash
# 批量转换 Office 文件
for f in *.docx; do
    markitdown "$f" -o "${f%.docx}.md"
done

# 批量转换 PDF（自动处理电子版和扫描件）
for f in *.pdf; do
    python3 \
      scripts/extract_pdf.py "$f" 2>/dev/null | \
      python3 -c "
import sys, json
data = json.load(sys.stdin)
if data.get('success'):
    md = f'# {data[\"filename\"]}\\n\\n'
    md += data.get('full_text', '')
    with open('${f%.pdf}.md', 'w') as f: f.write(md)
"
done
```

### 3. 英文旧版 .doc 文件

```bash
textutil -convert docx -output /tmp/input.docx "old.doc"
markitdown /tmp/input.docx -o output.md
```

---

## 结构化分析（扫描件/电子版通用）

```bash
# 一步提取+分析
python3 \
  scripts/extract_pdf.py \
  document.pdf 10 > /tmp/pdf_extract.json
python3 \
  scripts/analyze_pdf.py \
  /tmp/pdf_extract.json
```

分析输出包括：
- **元信息**：标题、作者、页数
- **目录**：自动识别章节标题和页码
- **摘要**：前800字+中间采样+尾部预览
- **关键词**：Top 15（中文词+英文专有名词）
- **表格**：Markdown格式展示
- **图片注记**：每页图表数量
- **统计**：总字数、中文字数、英文词数、数字数

---

## 多文档对比

```python
# Python API（将 <SKILL_DIR> 替换为本 skill 的 scripts 目录实际路径）
import sys, json
sys.path.insert(0, "<SKILL_DIR>/scripts")
from analyze_pdf import analyze_pdf, compare_pdfs, batch_analyze

# 批量分析
result = batch_analyze(["/path/a.pdf", "/path/b.pdf"])
print(json.dumps(result, ensure_ascii=False, indent=2))
```

---

## 常见问题

| 问题 | 解决 |
|------|------|
| markitdown: command not found | 安装：`python3 -m pip install "markitdown[all]"` |
| OCR 识别为空 | 检查 tesseract 是否安装（macOS: `brew list tesseract`，Windows: 检查 PATH），确保中文语言包 |
| xparse-cli: command not found | 运行安装脚本（见上文「环境与依赖」章节） |
| 加密 PDF | 需要密码才能读取，提示用户提供密码 |
| 文件太大 | 使用 `max_pages` 参数先预览前10页：`extract_pdf.py document.pdf 10` |

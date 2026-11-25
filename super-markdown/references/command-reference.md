# 命令速查

## 按文件类型

### Office 文件

```bash
# .docx → Markdown
/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown document.docx -o document.md

# .xlsx → Markdown 表格
/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown data.xlsx -o data.md

# .pptx → Markdown
/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown slides.pptx -o slides.md
```

### PDF — 电子版

```bash
/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown report.pdf -o report.md
```

### PDF — 扫描版 (rapidocr，中日文推荐)

```bash
# 中文扫描件
/Users/work/.workbuddy/binaries/python/envs/rapidocr/bin/python3 \
  ~/.workbuddy/skills/super-markdown/scripts/rapidocr_ocr.py \
  scanned.pdf --lang ch --out output.md

# 日文扫描件
/Users/work/.workbuddy/binaries/python/envs/rapidocr/bin/python3 \
  ~/.workbuddy/skills/super-markdown/scripts/rapidocr_ocr.py \
  scanned.pdf --lang japan --out output.md
```

### PDF — 扫描版 (pytesseract)

```bash
/Users/work/.workbuddy/binaries/python/envs/default/bin/python3 \
  ~/.workbuddy/skills/super-markdown/scripts/extract_pdf.py \
  scanned.pdf 2>/dev/null | \
  /Users/work/.workbuddy/binaries/python/envs/default/bin/python3 -c "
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
```

### xparse 方案（免费 API）

```bash
xparse-cli parse document.pdf                 # Markdown → stdout
xparse-cli parse document.pdf --output /tmp   # 保存到目录
xparse-cli parse document.pdf --page-range 1-5
```

### 图片 OCR

```bash
# rapidocr（中文/日文推荐，无需 paddlepaddle）
/Users/work/.workbuddy/binaries/python/envs/rapidocr/bin/python3 \
  ~/.workbuddy/skills/super-markdown/scripts/rapidocr_ocr.py image.jpg --lang ch
/Users/work/.workbuddy/binaries/python/envs/rapidocr/bin/python3 \
  ~/.workbuddy/skills/super-markdown/scripts/rapidocr_ocr.py image.jpg --lang japan

# xparse-cli
xparse-cli parse image.jpg
```

### URL / HTML

```bash
/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown https://example.com -o page.md
```

### .doc 旧格式

```bash
textutil -convert docx -output /tmp/input.docx "old.doc"
/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown /tmp/input.docx -o output.md
```

## 批量转换

```bash
# Office 文件
for f in *.docx; do
    /Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown "$f" -o "${f%.docx}.md"
done

# PDF（自动处理电子/扫描版）
for f in *.pdf; do
    /Users/work/.workbuddy/binaries/python/envs/default/bin/python3 \
      ~/.workbuddy/skills/super-markdown/scripts/extract_pdf.py "$f" 2>/dev/null | python3 -c "
import sys, json
data = json.load(sys.stdin)
if data.get('success'):
    md = '# ' + data['filename'] + '\n\n' + data.get('full_text', '')
    with open('${f%.pdf}.md', 'w') as f: f.write(md)
"
done
```

## PDF 结构化分析

```bash
# 提取 + 分析
/Users/work/.workbuddy/binaries/python/envs/default/bin/python3 \
  ~/.workbuddy/skills/super-markdown/scripts/extract_pdf.py \
  document.pdf 10 > /tmp/pdf_extract.json

/Users/work/.workbuddy/binaries/python/envs/default/bin/python3 \
  ~/.workbuddy/skills/super-markdown/scripts/analyze_pdf.py \
  /tmp/pdf_extract.json
```

---

# Windows 命令速查

以下为 Windows 平台的等效命令。推荐在 **Git Bash** 中执行（路径最接近 macOS 风格）。

## 路径变量速查（Windows Git Bash）

```bash
# Git Bash 路径前缀
PY_DEFAULT="/c/Users/work/.workbuddy/binaries/python/envs/default/Scripts/python"
MARKITDOWN="/c/Users/work/.workbuddy/binaries/python/envs/default/Scripts/markitdown"
PY_RAPIDOCR="/c/Users/work/.workbuddy/binaries/python/envs/rapidocr/Scripts/python"
SKILL_DIR="/c/Users/work/.workbuddy/skills/super-markdown"
TEMP_DIR="/c/Users/work/AppData/Local/Temp"
```

## 按文件类型（Windows）

### Office 文件

```bash
# .docx → Markdown (Git Bash)
"$MARKITDOWN" document.docx -o document.md

# .xlsx → Markdown 表格
"$MARKITDOWN" data.xlsx -o data.md

# .pptx → Markdown
"$MARKITDOWN" slides.pptx -o slides.md
```

### PDF — 电子版

```bash
"$MARKITDOWN" report.pdf -o report.md
```

### PDF — 扫描版 (rapidocr)

```bash
# 中文扫描件
"$PY_RAPIDOCR" "$SKILL_DIR/scripts/rapidocr_ocr.py" scanned.pdf --lang ch --out output.md

# 日文扫描件
"$PY_RAPIDOCR" "$SKILL_DIR/scripts/rapidocr_ocr.py" scanned.pdf --lang japan --out output.md
```

### PDF — 扫描版 (pytesseract)

```bash
"$PY_DEFAULT" "$SKILL_DIR/scripts/extract_pdf.py" scanned.pdf | \
"$PY_DEFAULT" -c "
import sys, json
data = json.load(sys.stdin)
if data.get('success'):
    print('# OCR提取结果\n')
    print(data.get('full_text', ''))
"
```

### .doc 旧格式

```bash
# 方案1：LibreOffice（推荐，无需 Word 许可）
& "C:\Program Files\LibreOffice\program\soffice.exe" --headless --convert-to docx --outdir "$TEMP_DIR" "old.doc"
"$MARKITDOWN" "$TEMP_DIR/old.docx" -o output.md

# 方案2：Git Bash 语法
"/c/Program Files/LibreOffice/program/soffice" --headless --convert-to docx --outdir /c/Users/work/AppData/Local/Temp "old.doc"
```

### 图片 OCR

```bash
# rapidocr（中文/日文推荐）
"$PY_RAPIDOCR" "$SKILL_DIR/scripts/rapidocr_ocr.py" image.jpg --lang ch
"$PY_RAPIDOCR" "$SKILL_DIR/scripts/rapidocr_ocr.py" image.jpg --lang japan
```

### URL / HTML

```bash
"$MARKITDOWN" https://example.com -o page.md
```

## 批量转换（Windows）

```bash
# Git Bash
for f in *.docx; do
    "$MARKITDOWN" "$f" -o "${f%.docx}.md"
done
```

## PowerShell 变体

若必须在 PowerShell 中执行：

```powershell
$PY = "$env:USERPROFILE\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
$MD  = "$env:USERPROFILE\.workbuddy\binaries\python\envs\default\Scripts\markitdown.exe"

# 转换
& $MD document.docx -o document.md

# rapidocr（扫描件 OCR，无需 paddlepaddle）
& "$env:USERPROFILE\.workbuddy\binaries\python\envs\rapidocr\Scripts\python.exe" `
  "$env:USERPROFILE\.workbuddy\skills\super-markdown\scripts\rapidocr_ocr.py" scanned.pdf --lang ch --out output.md
```

### 关键注意事项（Windows）

- **路径分隔符**：Git Bash 用 `/`，PowerShell 用 `\` 或 `/`（均可）
- **引号冲突**：PowerShell heredoc `@"..."@` 内部的 `"` 无需转义
- **编码**：PowerShell 输出重定向默认 UTF-16，建议用 `| Out-File -Encoding UTF8` 或直接用 Python file I/O
- **临时目录**：Git Bash 中 `/tmp/` 映射到 `%USERPROFILE%\AppData\Local\Temp\`
- **换行符**：PowerShell 多行命令用 `` ` ``（反引号），Git Bash 用 `\`

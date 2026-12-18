# 环境与依赖安装指南

## markitdown

```bash
# 安装
/Users/work/.workbuddy/binaries/python/versions/3.13.12/bin/python3 -m pip install 'markitdown[all]'
# 注意：必须是 markitdown[all]，否则缺少 docx/xlsx/pptx 依赖

# Python API
/Users/work/.workbuddy/binaries/python/envs/default/bin/python3 -c "
from markitdown import MarkItDown
md = MarkItDown()
result = md.convert('<FILE>')
print(result.text_content)
"
```

## xparse-cli

```bash
# 安装
source <(curl -fsSL https://dllf.intsig.net/download/2026/Solution/xparse-cli/install.sh)

# 验证
xparse-cli --version
```

免费 API 支持 PDF + 图片，零配置。付费 API 解锁 Office/HTML/OFD 等格式，需 `xparse-cli auth` 配置凭证。

## rapidocr（扫描件 OCR 引擎，替代 paddleocr）

相比 paddleocr：**不依赖 paddlepaddle**，安装从 40+ 分钟降到约 30 秒，同一套 PP-OCR 模型、准确率接近。

venv 路径：
- `venv`:  `/Users/work/.workbuddy/binaries/python/envs/rapidocr/`
- `python`: `/Users/work/.workbuddy/binaries/python/envs/rapidocr/bin/python3`

```bash
# 安装（约 30 秒，无需 paddlepaddle）
/Users/work/.workbuddy/binaries/python/versions/3.13.12/bin/python3 -m venv /Users/work/.workbuddy/binaries/python/envs/rapidocr
/Users/work/.workbuddy/binaries/python/envs/rapidocr/bin/pip install rapidocr_onnxruntime pymupdf
```

日文模型：`models/japan_PP-OCRv4_rec_infer.onnx`（已随 skill 内置，约 9.3M，无需额外下载）。

Windows（Python 3.13）用清华源安装：
```bash
pip install rapidocr_onnxruntime pymupdf -i https://pypi.tuna.tsinghua.edu.cn/simple
```

## pytesseract (pdf-ocr 引擎)

Python 依赖（均在管理环境）：
- `pymupdf` — PDF读写
- `pdfplumber` — 表格提取
- `pytesseract` — OCR引擎封装
- `pillow` — 图片处理

系统依赖：
```bash
brew install tesseract tesseract-lang   # macOS（含中文语言包）
```

---

# Windows 环境安装

以下为 Windows 平台独立的安装步骤。macOS 部分见上文。

## markitdown (Windows)

```powershell
# 安装（PowerShell）
& "$env:USERPROFILE\.workbuddy\binaries\python\versions\3.13.12\python.exe" -m pip install 'markitdown[all]'

# Python API 使用
& "$env:USERPROFILE\.workbuddy\binaries\python\envs\default\Scripts\python.exe" -c "
from markitdown import MarkItDown
md = MarkItDown()
result = md.convert('<FILE>')
print(result.text_content)
"
```

## xparse-cli (Windows)

```powershell
# 方式1：通过 scoop 安装（推荐）
scoop bucket add intsig https://github.com/intsig/scoop-bucket.git
scoop install xparse-cli

# 方式2：手动下载
# 访问 https://dllf.intsig.net/download/2026/Solution/xparse-cli/
# 下载 windows_amd64.zip，解压后将 xparse-cli.exe 放入 PATH 目录
```

## rapidocr (Windows)

```powershell
# 创建 venv（如未创建）
& "$env:USERPROFILE\.workbuddy\binaries\python\versions\3.13.12\python.exe" -m venv "$env:USERPROFILE\.workbuddy\binaries\python\envs\rapidocr"

# 安装（约 30 秒，无需 paddlepaddle）
& "$env:USERPROFILE\.workbuddy\binaries\python\envs\rapidocr\Scripts\pip.exe" install rapidocr_onnxruntime pymupdf -i https://pypi.tuna.tsinghua.edu.cn/simple
```

日文模型已随 skill 内置（`models/japan_PP-OCRv4_rec_infer.onnx`），无需额外下载。

## tesseract (Windows)

```powershell
# 方式1：Chocolatey
choco install tesseract

# 方式2：手动安装（推荐，可自选语言包）
# 1. 下载安装包：https://github.com/UB-Mannheim/tesseract/wiki
# 2. 安装时勾选需要的语言包：
#    - Chinese Simplified (chi_sim)
#    - Chinese Traditional (chi_tra)
#    - Japanese (jpn)
#    - English (eng)
# 3. 默认安装路径：C:\Program Files\Tesseract-OCR\
# 4. 确认：tesseract --version
```

Python 依赖与 macOS 相同（pymupdf / pdfplumber / pytesseract / pillow），安装到同一 managed venv 即可。

## LibreOffice (Windows，.doc 转换方案)

```powershell
# Chocolatey
choco install libreoffice

# 手动：https://www.libreoffice.org/download/

# 使用方式
& "C:\Program Files\LibreOffice\program\soffice.exe" --headless --convert-to docx --outdir C:\temp\ old.doc

# 或 PowerShell Word COM（需安装 Microsoft Word）
$word = New-Object -ComObject Word.Application
$word.Visible = $false
$doc = $word.Documents.Open("C:\path\to\old.doc")
$doc.SaveAs2("C:\path\to\tmp.docx", 16)  # 16 = wdFormatXMLDocument
$doc.Close()
$word.Quit()
```

## Git Bash 推荐配置

在 Windows 上优先使用 Git Bash 执行命令，因其路径格式（`/c/Users/...`）与 macOS 最接近：

```bash
# Git Bash 中的路径示例
/c/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown file.pdf -o output.md
```

PowerShell 命令需转换为 Windows 风格路径和语法；Git Bash 命令可直接沿用 macOS 风格（仅需调整用户目录前缀）。

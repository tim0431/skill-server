---
name: super-markdown
description: "超级文档转Markdown工具 — 统一入口。自动识别文档类型并路由到最佳解析引擎：Office文件用markitdown、电子PDF用markitdown、扫描件PDF用rapidocr(中日文)或pytesseract(英文)、图片OCR、音频转写。支持批量转换、表格提取、结构化分析、多文档对比。触发词：文档转Markdown、读取PDF、分析PDF、PDF摘要、提取PDF、转换文档、OCR识别、研报分析、论文分析、convert to markdown。取代原有的 doc-to-markdown / office-to-markdown / xparse-parse / pdf-reader-assistant。"
version: "2.3.1"
agent_created: true
---
# super-markdown — 文档转Markdown统一入口

整合四个子引擎，按文件类型自动路由，失败自动回退。

## 平台适配

本 skill 同时支持 macOS 和 Windows。执行任何命令之前，必须判定当前操作系统并选用对应路径。

### 路径映射

| 组件 | macOS | Windows |
|------|-------|---------|
| 默认 Python | `/Users/work/.workbuddy/binaries/python/envs/default/bin/python3` | `%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\python.exe` |
| markitdown CLI | `/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown` | `%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\markitdown.exe` |
| rapidocr Python | `/Users/work/.workbuddy/binaries/python/envs/rapidocr/bin/python3` | `%USERPROFILE%\.workbuddy\binaries\python\envs\rapidocr\Scripts\python.exe` |
| skill 脚本目录 | `~/.workbuddy/skills/super-markdown/scripts/` | `%USERPROFILE%\.workbuddy\skills\super-markdown\scripts\` |
| 临时输出目录 | `/tmp/` | `%TEMP%\` 或 `%USERPROFILE%\AppData\Local\Temp\` |

### 平台检测

执行命令前判定：

```bash
# bash/zsh（macOS / Git Bash on Windows）
uname -s  # Darwin → macOS, MINGW* / MSYS* → Windows Git Bash

# PowerShell（Windows）
$env:OS   # Windows_NT → Windows
```

**Windows 上的 shell 选择**：
- 优先使用 **Git Bash**（路径格式与 macOS 最接近，`/c/Users/...` 风格）
- 其次用 **PowerShell**（需注意 `\` 路径、环境变量用 `$env:VAR`）
- 避免 **CMD**（路径和引号处理差异过大）

### .doc 旧格式 — 平台差异

| 平台 | 方案 |
|------|------|
| macOS | `textutil -convert docx` |
| Windows（有 Word） | PowerShell COM：`$w=New-Object -ComObject Word.Application; $d=$w.Documents.Open('old.doc'); $d.SaveAs2('tmp.docx',16); $d.Close(); $w.Quit()` |
| Windows（无 Word） | 安装 LibreOffice：`"C:\Program Files\LibreOffice\program\soffice.exe" --headless --convert-to docx old.doc` |

### 系统依赖安装 — 平台差异

| 工具 | macOS | Windows |
|------|-------|---------|
| tesseract | `brew install tesseract tesseract-lang` | 下载安装包：https://github.com/UB-Mannheim/tesseract/wiki，安装时勾选中文/日文语言包；或 `choco install tesseract` |
| LibreOffice（.doc转换） | 通常不需要 | `choco install libreoffice` 或官网下载 |

## 路由规则

### 第一步：判定文件类型 → 选择引擎

| 扩展名 | 引擎 | 备注 |
|--------|------|------|
| `.docx` / `.xlsx` / `.pptx` | **markitdown** | 结构保留最完整 |
| `.doc`（旧版） | textutil → markitdown | `textutil -convert docx` 先转格式 |
| `.pdf` | 扫描检测 → 分流（见第二步） | — |
| `.jpg` / `.png` / `.tiff` / `.bmp` | **paddleocr**（中文/日文）或 pytesseract（英文） | — |
| `.html` / `.htm` | markitdown | — |
| `.csv` / `.tsv` / `.json` | markitdown | → 表格/结构化 |
| `.mp3` / `.wav` / `.m4a` | markitdown | 音频转写 |

### 第二步：PDF 分流（扫描检测）

```
1. 先用 markitdown 快速提取前5页文字
2. 文字量 < 50字/页 → 扫描件 → 走 OCR（第三步）
3. 文字量 ≥ 50字/页 → 电子版 → 走 markitdown
```

检测命令（可选，markitdown 对扫描件自然返回空文本）：
```bash
/Users/work/.workbuddy/binaries/python/envs/default/bin/python3 -c "
from markitdown import MarkItDown
r = MarkItDown().convert('FILE.pdf')
t = r.text_content.strip()
print(len(t), 'chars')
"
```

🔴 **CHECKPOINT**：检测完成后，向用户汇报判定结果（电子PDF / 扫描件 / 混合），等待确认再继续。若用户对判定有异议，以用户指定为准。

### 第三步：OCR 引擎选择

| 场景 | 引擎 | 原因 |
|------|------|------|
| 中文 / 日文 / 韩文 | **paddleocr** | PP-OCRv6，精度最高 |
| 英文 | pytesseract 或 paddleocr | 两者均可 |
| 需要表格识别 | paddleocr | 支持表格模式 |
| paddleocr 不可用 | pytesseract（回退） | — |

🔴 **CHECKPOINT**：当文件语言不确定（如中英文混排、用户未说明语言）时，先问用户确认语言再选引擎。不要猜测。

### 第四步：失败回退链

转换失败时，按以下顺序逐级回退。每次回退前必须报告当前失败的引擎和原因。

| 失败场景 | 回退动作 | 需告知用户的信息 |
|----------|---------|-----------------|
| markitdown 返回空文本或报错 | 切换到 xparse-cli 重试 | "markitdown 无法解析（原因），正在用 xparse-cli 重试" |
| xparse-cli 报错或不可用 | 切换到 paddleocr | "xparse-cli 失败（原因），正在用 PaddleOCR 重试" |
| paddleocr 报错或不可用 | 切换到 pytesseract | "PaddleOCR 不可用（原因），正在用 pytesseract 重试" |
| 所有引擎均失败 | 告知用户，询问是否上传截图/手动处理 | 列出所有失败原因，提供替代方案 |
| 加密 PDF | 询问密码后用 xparse `--password` | markitdown 不支持加密PDF，需切换到 xparse |
| 文件损坏无法打开 | 立即停止，告知用户 | 说明具体报错信息，不要继续尝试其他引擎 |

🔴 **CHECKPOINT**：触发任何回退后，必须先向用户报告当前状态再继续。不要静默切换引擎。

## 执行命令

详细命令见 `references/command-reference.md`。核心模式：

**markitdown（电子PDF/Office/URL）：**
```bash
/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown <FILE> -o output.md
```

**paddleocr（扫描件/图片，中日文推荐）：**
```bash
/Users/work/.workbuddy/binaries/python/envs/paddleocr/bin/python3 -c "
from paddleocr import PaddleOCR; import sys
ocr = PaddleOCR(use_textline_orientation=True, lang='ch')
for i, page in enumerate(ocr.predict(sys.argv[1])):
    print(f'## P{i+1}')
    for t in page.get('rec_texts',[]): print(t)
" FILE.pdf > output.md
```

**pytesseract（扫描件回退方案）：**
```bash
/Users/work/.workbuddy/binaries/python/envs/default/bin/python3 \
  ~/.workbuddy/skills/super-markdown/scripts/extract_pdf.py FILE.pdf
# 输出 JSON → 取 .full_text 字段
```

**xparse-cli（PDF/图片，免费API）：**
```bash
xparse-cli parse FILE.pdf
```

**PDF 结构化分析：**
```bash
# 先提取 JSON → 再分析
/Users/work/.workbuddy/binaries/python/envs/default/bin/python3 \
  ~/.workbuddy/skills/super-markdown/scripts/extract_pdf.py document.pdf 10 > /tmp/pdf.json
/Users/work/.workbuddy/binaries/python/envs/default/bin/python3 \
  ~/.workbuddy/skills/super-markdown/scripts/analyze_pdf.py /tmp/pdf.json
# 输出：元信息 / 目录 / 摘要 / Top15关键词 / 表格 / 图表 / 统计
```

**.doc 旧格式：**
```bash
textutil -convert docx -output /tmp/tmp.docx "old.doc"
/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown /tmp/tmp.docx -o output.md
```

## 工作流程

### 单文档
1. 接收文件 → 判类型 → 选引擎 → 转换/提取
2. PDF 自动检测扫描件 → 是则切换 OCR
3. 🔴 大文件（>50页）：先提取前5页概览+目录 → 展示目录 → **必须询问用户**要精读哪些章节，不要直接全文转换
4. 展示：**元信息 → 目录 → 摘要 → 关键词 → 表格 → 图表 → 统计**
5. 🔴 展示完成后，询问：深读某章节 / 提取表格 / 回答问题？不要自行决定下一步。

### 多文档对比
1. 逐个提取（每份限10页快速摘要）
2. 输出：各文档摘要对比 + 共同关键词 + 差异要点

### 批量处理
1. 列出目录下目标文件 → 🔴 向用户确认文件清单后再开始
2. 逐个提取（每份最多5页）
3. 输出汇总表：文件名 | 页数 | 字数 | Top5关键词 | 表格数量

## 常见错误与约束

### 绝对不要做的事

| ❌ 禁止行为 | ✅ 正确做法 | 违反后果 |
|------------|-----------|---------|
| 直接对扫描件 PDF 用 markitdown | 必须先做扫描检测 | 返回空文本，浪费一次调用 |
| 不检测语言就选 OCR 引擎 | 看文件内容/用户说明，不确定就问 | 中文扫描件用 pytesseract 几乎不可读 |
| 对 >200 页的 PDF 做全文 markitdown | 先提取目录，按章节分批处理 | 超时/内存溢出，无法获得结果 |
| 加密 PDF 强行用 markitdown | 切换到 xparse + `--password` | markitdown 直接报错 |
| 跳过扫描检测，凭文件名判断 | 必须实际提取前5页文字量 | `.pdf` 扩展名不区分电子版/扫描件 |
| 静默切换引擎不告知用户 | 每次回退必须说明原因和当前引擎 | 用户无法理解为什么结果与预期不同 |
| 猜测文件语言（如中文/日文） | 查文件内容或直接问用户 | OCR 语言参数错误导致乱码 |
| `.doc` 旧格式直接丢给 markitdown | 先用 `textutil -convert docx` 转格式 | markitdown 无法处理旧 .doc 格式 |
| paddleocr 安装 paddlepaddle 3.3.0 | Apple Silicon 必须用 3.2.1 | 3.3.0 在 M 系列芯片上不兼容 |
| 大文件转换前不告知用户预计耗时 | 先估算页数并告知"约需 X 分钟" | 用户不知道要等多久，误以为卡死 |
| Windows 上 `.doc` 文件用 `textutil` | 用 LibreOffice `--headless --convert-to docx` 或 Word COM | textutil 是 macOS 专用，Windows 上没有 |
| Windows 上用 `~/.workbuddy/` 路径 | 用 `%USERPROFILE%\.workbuddy\` 或 Git Bash 的 `/c/Users/...` | CMD/PowerShell 不解析 `~` |

### 关键约束

- Apple Silicon (macOS M1-M4) 必须用 `paddlepaddle==3.2.1` CPU 版，3.3.0 不兼容
- Windows 上 paddlepaddle 可用 `3.2.1` 或 `3.3.0`（Windows 不受该 bug 影响），优先 `3.2.1` 与 macOS 统一
- PaddleOCR 3.5+ 用 `predict()` 替代 `ocr()`，`use_textline_orientation` 替代 `use_angle_cls`
- `.doc` 旧格式：macOS 用 `textutil -convert docx`，Windows 用 LibreOffice 或 Word COM
- 扫描件检测不准时，允许用户手动指定引擎
- 加密 PDF 用 xparse `--password`，markitdown 不支持加密 PDF

## 环境

| 引擎 | 状态 | macOS | Windows |
|------|------|-------|---------|
| markitdown | 已安装 | `.../envs/default/bin/markitdown` | `...\envs\default\Scripts\markitdown.exe` |
| paddleocr | 已安装 | `.../envs/paddleocr/bin/python3` (paddlepaddle==3.2.1) | `...\envs\paddleocr\Scripts\python.exe` (paddlepaddle==3.2.1) |
| pytesseract | 需系统 tesseract | `brew install tesseract tesseract-lang` | 下载 UB-Mannheim 安装包 或 `choco install tesseract` |
| xparse-cli | 需安装 | `source <(curl ...)` | 下载 exe 或通过 scoop/winget |

详细安装步骤见 `references/environment-setup.md`。

## 参考文档

| 文件 | 内容 |
|------|------|
| `references/environment-setup.md` | 各引擎安装步骤 |
| `references/command-reference.md` | 按文件类型的完整命令 |
| `references/troubleshooting.md` | FAQ / 常见错误 |
| `references/cli-guidance.md` | xparse-cli 详细参数 |

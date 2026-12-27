# 文档读取方法

> 本文件从 SKILL.md 拆出：文档读取方法（doc/docx/pdf 输入时读）。

## 文档读取方法

> **强制规则**：处理专利文档（doc/docx）时，**docx 一律用 `scripts/docx_to_text_subsup.py` 转换纯文本（保留上下标/角标）**，不再用 markitdown 转纯文本——markitdown 会把 Word 上下标压平成普通字符（mm²→mm2、CO₂→CO2、10⁶→106），导致原文译文的角标同时丢失、A agent 无法发现角标问题。`.doc` 先用 textutil 转 `.docx`，再用本脚本。电子 PDF 用 `xparse-parse` skill；**扫描件 PDF / 图片型 PDF** 用 `paddleocr` skill（百度 PaddleOCR PP-OCRv6）。**⚠️ PDF 优先智慧芽（v3.2.21）**：PDF 输入先识别专利号、用智慧芽获取权利要求/说明书/摘要，失败才回退上述提取/OCR，见「PDF 优先智慧芽获取」小节。markitdown 仅在需保留表格/标题结构（非正文校对）或 PDF 文字层检测时使用。
>
> ⚠️ **角标强制规则（v2.20.2）**：上下标（角标）属 A 级检查项。markitdown 压平角标是「系统性漏检」的根源——原文 mm² 和译文 mm2 都被压平后看起来一致，A agent 不会报告类型13，`docx_to_text_subsup.py` 的"事后回查"也因此永不触发。**故原文/译文 docx 必须用 `docx_to_text_subsup.py` 从源头转换**，脚本用 vertAlign 把上下标渲染为 Unicode 字符（mm²/CO₂/s⁻¹/10⁶/10ₐ），下游 pre_scan / briefing 分段只依赖【段落号】纯文本匹配，可直接兼容。

### 读取优先级

| 格式 | 推荐方式 | 备选方式 | 说明 |
|------|---------|---------|------|
| **doc** | `textutil` 转 `.docx` → `docx_to_text_subsup.py` | `office-to-markdown` skill | .doc 先转 .docx，再用 subsup 脚本转纯文本（保留角标） |
| **docx** | `docx_to_text_subsup.py` | `office-to-markdown` skill | subsup 脚本保留上下标；markitdown 仅在需表格/标题结构时用 |
| **PDF（有专利号）** | 读专利号 → 智慧芽获取权利要求/说明书/摘要 | `xparse-parse` / `paddleocr` | **v3.2.21 新默认**：优先智慧芽取结构化公开文本（无 OCR 错字），失败回退提取/OCR |
| **PDF（无专利号）** | `xparse-parse` skill（电子版）/ `paddleocr` skill（扫描件） | — | PDF 无专利号或智慧芽无数据时，走原有提取/OCR 兜底 |

### PDF 优先智慧芽获取（v3.2.21 新增）

> **规则**：输入为 PDF 时，**不直接提取/OCR**，而是先识别 PDF 中的专利号，用智慧芽获取「权利要求 + 说明书 + 摘要」作为文本来源；**智慧芽获取不到时才回退**原有提取（电子版 `xparse-parse`）或 OCR（扫描件 `paddleocr`）。动机：智慧芽返回的是权威公开文本，无 OCR 错字、无分栏/页眉页脚噪声，可靠性高于从 PDF 提取或 OCR（尤其扫描件）。

**第 1 步：识别专利号**
- 电子版 PDF（有文字层）：先提取首页文字，正则匹配公开号（`CN103368229A`、`US12345678B2`、`EPxxxxxxxA1`、`WO20xx/xxxxxx`、`特開2023-xxxxx` 等）。
- 扫描件 PDF（无文字层）：先对**首页**做 paddleocr，从著录项目页（(10) 公开号 / 【書類名】等）定位专利号。

**第 2 步：智慧芽获取权利要求 + 说明书 + 摘要**

```bash
PY=${PY_DEF:-python3}
SK=${PATSNAP_SCRIPT:-~/.workbuddy/skills/patsnap-search/scripts/patsnap.py}
$PY "$SK" claims --number <公开号>        # 权利要求（P018）
$PY "$SK" description --number <公开号>   # 说明书全文（P019）
$PY "$SK" bibliography --number <公开号>  # 著录项 → 取 abstract 摘要（P012）
```

日本专利号可用 `--apno` 申请号直达或换公开号变体重试；接口明细见 `patsnap-search` skill。

**第 3 步：判定与回退**
- ✅ 权利要求/说明书非空 → 用智慧芽文本（存为 txt 后进入流程）。
- ❌ 智慧芽无数据（查无此号 / 未收录 / 无权限）→ 回退：电子版 `xparse-parse` 提取、扫描件 `paddleocr` 全文 OCR。

**注意**
1. 智慧芽文本是**公开文本**（公开号对应版本），可能与用户 PDF 版本有差异（如 PDF 为授权公告 B 版、智慧芽默认公开 A 版）。若必须严格对应「用户 PDF 那一版」，应回退用 PDF 提取/OCR。
2. 获取文本的角色（原文 or 译文）取决于用户上传 PDF 的原始角色，不因来源改为智慧芽而改变。

### 上下标验证（类型13 确认）

> **v2.20.2 变更**：主流程已改用 `docx_to_text_subsup.py` 转换原文/译文，从源头保留上下标（mm²/CO₂/10⁶/10ₐ），无需再"事后回查"。本脚本仍保留两个用途：① 校对前预检——确认 docx 原文哪些位置确实带上下标；② 当 A agent 报告的角标问题存疑时，用它重新渲染该段落核对 Unicode 上下标字符。

> ⚠️ **v2.20.3 重大纠错 + 脚本修复（案号 231812 实证）**：`docx_to_text_subsup.py` 旧版用 vertAlign 把 Word 下标渲染为 Unicode 下标字符时，存在**两类静默抹平**，导致上下标误判：
> 1. **全角字母下标**：日文原文常用全角字母作下标（ｄｐ、ｓｐ、ａｌｌ、ｏｎ 等），旧版不归一全角字母，使**原文"有下标"被渲染成"无下标"**。
> 2. **无 Unicode 下标的半角字母**：d/q/c/w/b/f/g/y/z 无 Unicode 下标字形（ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ 覆盖不全），旧版保留原样，使**译文"有下标"被渲染成"部分无下标"**（kdp→kdₚ，d 看起来像正体）。
>
> **v2.20.3 修复**（已改 `docx_to_text_subsup.py`）：① 全角字母（Ａ-Ｚ、ａ-ｚ）纳入归一化，先转半角再映射；② 无 Unicode 字形字母改用 **`_{x}`（下标）/ `^{x}`（上标）标记**保留，不再静默抹平。修复后 `k[sub:dp]` → `k_{d}ₚ`、`ω[sub:ic]` → `ωᵢ_{c}`，原文/译文下标语义完整保留、可直接对照。
>
> **标记语法约定**：转换后 txt 中 `_{x}` = x 为下标、`^{x}` = x 为上标（仅用于无 Unicode 字形的字母 b/c/d/f/g/q/w/y/z 及大写字母、上标 q）。A agent 读 txt 时须理解此约定，勿把 `_{d}` 当作正文或误判为"下标缺失"。
>
> **兜底规则**：若对某处上下标仍存疑（如标记与正文 `_`/`{}` 混淆），再用 python-docx 回查原始 docx 的 `vertAlign` 属性逐处确认，不得仅凭 txt 下结论。
>
> **回查代码**（直接读 docx 的 run 级 vertAlign，不受 Unicode 映射限制）：
> ```python
> import docx
> from docx.oxml.ns import qn
> d = docx.Document('原文或译文.docx')
> for p in d.paragraphs:
>     for r in p.runs:
>         rPr = r._r.find(qn('w:rPr'))
>         va = None
>         if rPr is not None:
>             el = rPr.find(qn('w:vertAlign'))
>             if el is not None:
>                 va = el.get(qn('w:val'))
>         if va in ('subscript', 'superscript'):
>             print(f'[{va}]{r.text}')  # 这些 run 才是真正的上下标
> ```

### 用 `docx_to_text_subsup.py` 读取 doc/docx（保留角标）

```bash
PY=${PY_DEF:-python3}
$PY scripts/docx_to_text_subsup.py document.docx -o output.txt --halfwidth
# .doc 先用 textutil 转 .docx 到 /tmp 或 workspace，绝不写源文件目录
textutil -convert docx -output /tmp/document.docx document.doc
$PY scripts/docx_to_text_subsup.py /tmp/document.docx -o output.txt --halfwidth
```

### 扫描件与图片：OCR 双引擎

- 仅在无文本层时启用 OCR（有文本层直接提取，保留 `vertAlign` 上下标）。
- 默认策略（`engine=auto`）：中文/英文 → `paddle`（PP-OCRv5 mobile）；日文 → `tesseract`（不混载 `chi_sim+jpn`）。
- 门户多页扫描件批量 CLI：`/opt/ocr-venv/bin/python /opt/ocr-venv/ocr_cli <png> <lang> <out.txt>`。

### 转换后截断检查

转换后检查 `tail -5 output.txt`（末行是否完整结束或含说明书结尾标记）与 `wc -l output.txt`；若截断则依次降级 `pandoc` → `textutil -convert txt` → 分页 OCR。

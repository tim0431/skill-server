---
name: patent-family-claim-translation
version: 0.3.1
description: >
  同族/分案权利要求约束翻译工具。将同族专利或分案专利的外文权利要求（日文/英文）翻译为中文，
  翻译时保持与母案/原案中文说明书的术语、表述、句式风格完全一致。
  支持：日→中 和 英→中 两个方向。
  触发词：同族权利要求翻译、分案权利要求翻译、同族クレーム翻訳、family claim translation、
  约束翻译权利要求、按照母案翻译权利要求、对照母案翻权利要求。
---

# 同族/分案权利要求约束翻译

将同族专利或分案专利的外文权利要求（日文/英文）翻译为中文，翻译时**术语和表述必须与母案/原案中文说明书完全一致**。

---

## 案件记忆与个人偏好（门户）

> 仅在专利工作门户执行、且可用工具含 `remember` 时适用；本地或其他环境运行时忽略本节。

- 系统提示中的【本案记忆】【个人偏好记忆】是以往任务的沉淀，只作参考；与本次材料或用户本次明示要求冲突时以本次为准，不得当作本次事实直接抄录。
- 任务收尾、输出最终结果前，检查本次是否产生了下列可复用结论；有则每条调用一次 `remember`，没有就不调用：
  - `scope="case"`（本案，同案号的后续任务可见）：母案中文说明书确立的术语与外文的对应、用户裁决的允许偏离母案表述的例外；
  - `scope="user"`（本人，跨案件生效）：个人稳定的译法偏好（与母案用语冲突时仍以母案为准）。
- 每条 ≤300 字，写结论不写过程，开头带案号或对象（下例中尖括号为占位符，须换成真实值），例如：
  `remember("<案号>：「所定の範囲」沿用母案「预定范围」，不用「规定范围」", scope="case")`
- 不要记：一次性的中间结果、可从材料直接读到的事实、未经用户确认的推测、密钥或账号等敏感信息；已在【本案记忆】中出现的结论不重复记。
- 返回 `no case id` 表示本任务未填案号：本案级结论改在最终结果中提示用户补填案号，个人偏好仍可用 `scope="user"`；不要反复重试。

## 触发条件

**触发词（任一命中即激活）：**

| 中文 | 日文/英文 |
|------|----------|
| 同族权利要求翻译、同族クレーム翻訳 | family claim translation |
| 分案权利要求翻译、分案クレーム翻訳 | divisional claim translation |
| 约束翻译权利要求 | constrained claim translation |
| 按照母案翻译权利要求 | translate claims per parent case |
| 对照母案翻权利要求 | — |
| 保持与母案术语一致翻译 | — |

**Do NOT use this skill when:**
- 用户要做普通专利翻译（不涉及母案约束） → 使用 `patent-japanese-letter`
- 用户要校对已有译文 → 使用 `patent-proofreading`
- 用户要翻译OA通知书 → 使用 `patent-oa-translation`
- 用户要答复审查意见 → 使用 `patent-office-action`

---

## 输入/输出

### 输入

| 参数 | 必选 | 说明 |
|------|:----:|------|
| 母案中文说明书（完整） | ✅ | .docx/.pdf，含说明书全文+权利要求书 |
| 同族/分案外文权利要求 | ✅ | .docx/.pdf，日文或英文 |
| 母案外文原文 | 建议 | 有则术语映射100%准确，无则降级为概念推理 |
| 案号 | ✅ | 用于输出文件命名 |

### 输出

| # | 文件 | 内容 |
|---|------|------|
| ① | `{案号}-claims-CN.txt` | 纯中文权利要求译文 |
| ② | `{案号}-term-mapping.csv` | 术语对照：外文原词 → 母案中文 → 出现位置 |
| ③ | `{案号}-consistency-report.md` | 一致性验证报告 + 新增特征清单 |

---

## 核心原则

1. **术语 = 母案术语**：所有技术术语译法必须与母案中文说明书完全相同，不得自创译法
2. **句式 = 母案风格**：「所述」「前述」「该」等虚词用法以母案为准
3. **新增必标**：外文权利要求中母案没有的技术特征，必须标注并列入新增清单
4. **原文为据**：所有分析/翻译以实际文档内容为依据，不凭记忆或推理生成

---

## 完整工作流

涉及 6 个 Phase，含 2 个用户确认检查点（⏸️）。

### Phase 0: 前置确认

> ⏸️ **必须暂停等待用户确认，不可跳过。**

```markdown
## 权利要求约束翻译任务确认

- 母案案号：________
- 母案中文说明书：[文件名] （格式：docx/pdf）
- 母案外文原文：[文件名] / **无**
- 同族/分案外文权利要求：[文件名] （语言：日文 / 英文）
- 翻译方向：日→中 / 英→中

请确认以上信息，或指定调整项。
```

---

### Phase 1: 文档解析

**文件读取优先级**（与 `patent-proofreading` 一致）：

| 格式 | 方法 |
|------|------|
| `.docx` | `super-markdown` skill (markitdown 引擎) |
| `.doc` | 🍎 `textutil -convert docx` → markitdown / 🪟 LibreOffice 或 Word COM → docx → markitdown |
| `.pdf`（电子） | `super-markdown` skill (markitdown 引擎) 或 xparse-cli |
| `.pdf`（扫描） | `super-markdown` skill (rapidocr 引擎，无需 paddlepaddle) |

**🔴 Step 0.6: 扫描件 PDF 前置检测（CHECKPOINT OCR，v0.3.0 新增）**

> **背景**：扫描件 PDF（无文本层）需走 OCR 引擎（`super-markdown` 现用 **rapidocr**，已弃用 paddleocr，无需装 paddlepaddle——安装约 30 秒）。虽已大幅提速，仍应**进入 OCR 前先做前置检测与确认**，避免首次依赖准备（约 30 秒 + 模型）与识别耗时无提示（201370-TDSL 案旧版 paddleocr 曾卡 40+ 分钟）。

**检测方式**（二选一）：
1. 用 `super-markdown` 的 `scripts/extract_pdf.py` 提取，看返回 JSON 的 `is_scanned` 字段；
2. 或直接采样前 5 页检查可提取文本长度（每页 > 50 字符视为有文本层）。

**命中扫描件时的 CHECKPOINT OCR（必须暂停询问用户）**：

```
检测到输入为【扫描件 PDF】（无文本层），需 OCR 识别。
OCR 引擎为 rapidocr（无需 paddlepaddle），首次准备约 30 秒（安装依赖 + 模型）。

请选择处理方式：
  A. 继续 OCR（约 30 秒准备 + 逐页识别，期间分阶段上报进度）；
  B. 你已有扫描件的页面图像（PNG）→ 走「图像直入 OCR」；
  C. 跳过扫描件，改用文档自带文本（如母案为电子档，JP 授权文本与母案权项差异可人工标注）。

⛔ 在用户明确选择前，不得擅自启动 OCR。
```

**OCR 环境安装方案（macOS / Windows 通用）**：

```bash
# rapidocr（约 30 秒，无需 paddlepaddle）
pip install rapidocr_onnxruntime pymupdf
# Windows 用清华源：pip install rapidocr_onnxruntime pymupdf -i https://pypi.tuna.tsinghua.edu.cn/simple
```

**OCR 长流程进度上报**：OCR 环境安装、逐页识别两个阶段必须**分阶段上报进度**，不得全程静默；识别阶段每完成一批页（如每 5 页）上报一次进度。

**解析后自动执行：**

```
# 1. 语言识别
IF 权利要求文本含日文假名（ひらがな/カタカナ）:
    source_lang = "JP"
ELIF 权利要求文本以英文为主:
    source_lang = "EN"
ELSE:
    提示用户确认语言

# 2. 权利要求结构解析
识别：
- 独立权利要求 vs 从属权利要求
- 权利要求编号体系（請求項X / Claim X）
- 引用关系（請求項Xに記載の… / as claimed in claim X…）
- 权项总数

# 3. 中文说明书结构解析
识别：
- 说明书段落号范围（【0001】~【XXXX】）
- 是否包含权利要求书（分割处理，参考 patent-proofreading Step 0.5）
- 技术领域、背景技术、发明内容、具体实施方式等章节边界
```

**⚠️ Step 1.5: 修订标记检测（新增 v0.2.0，v0.2.1 增补 docx 优先路径）**

> **背景**：xparse-parse 和 markitdown 等文本提取工具会将 PDF/Word 中的修订标记（删除线、下划线）**碾平为纯文本**，无法区分删除内容和新增加内容。这会导致翻译中包含已被删除的文本，产生实质性错误。
>
> **✅ docx 文件优先路径（v0.2.1，200542 案验证）**：源文件为 `.docx`（或 `.doc` 经 textutil 转 docx）时，**不要用图像识别**，直接用 python-docx 读取 run 属性判定，零歧义、无需用户确认：
> - `run.font.strike` / `run.font.double_strike` → 删除线（不译入）
> - `run.font.underline` → 下划线（新增内容，译入）
> - `run.font.color.rgb` → 可同时提取着色语义（如日方补正案中 FFC000=橙色实质新增、0070C0=蓝色注释），供报告使用
>
> 图像识别路径（PDF 转 PNG 逐页检视）仅用于 **PDF 扫描件**等无法读取格式属性的情况。
>
> **触发条件**：外文权利要求文本中出现以下任一特征：
> - 标题含 "Amendment" / "Amended"
> - 权项状态标记："(Currently Amended)"、"(Original)"、"(Canceled)"、"(Withdrawn)"
> - 文本中出现 `[[...]]` 或 `**...**` 等伪修订标记
> - 同一短语存在语义冗余/矛盾（如 `outputs-generates`）

```
IF 检测到修订标记:
    1. 将 PDF 各页转换为 PNG 图像（pypdfium2 render, scale=2）
    2. 逐页逐行阅读图像，识别：
       - 删除线（strikethrough）：横穿文字中部的水平线
       - 下划线（underline）：文字下方的水平线
       - 方括号 [[...]]：标记删除内容
    3. ⚠️ 删除线与下划线在低分辨率图像中容易混淆
       → 遇到不确定时，❌不猜测，⏸️ 逐项列出让用户确认
    4. 生成「修订标记识别清单」供用户确认：
       - 删除内容列表（每项标注页码+行位置）
       - 新增内容列表（每项标注页码+行位置）
    5. 🛑 用户确认后再进入翻译阶段

IF 未检测到修订标记:
    → 正常进入下一阶段
```

**修订标记识别清单格式：**

```markdown
## 修订标记识别结果（请确认）

### 删除线（以下内容将不翻译）
| 位置 | 原文 | 页/行 |
|------|------|-------|
| Claim 1 | outputs | P1 L7 |
| Claim 1 | a（[[a]] the → the）| P1 L8 |
| Claim 1 | information related to | P1 L3 |

### 下划线（以下为新增内容）
| 位置 | 原文 | 页/行 |
|------|------|-------|
| Claim 1 | a class of | P1 L3 |
| Claim 1 | generates | P1 L7 |

### 不确定项
| 位置 | 原文 | 疑问 |
|------|------|------|
| Claim 1 句末 | as training data used in machine learning | 删除线还是下划线？ |
```

**⏸️ 解析完成后输出摘要：**

```markdown
## 文档解析结果

- 母案中文说明书：XX 段落（【0001】~【XXXX】），含权利要求书 XX 条
- 外文权利要求：XX 条（独立项 X 条，从属项 X 条），语言：日文/英文
- 修订标记：[有/无]（如有 → 见上方识别清单）
```

---

### Phase 2: 母案术语体系挖掘

从母案中文说明书中提取完整术语体系，这是后续所有翻译的「金标准」。

#### 2.1 提取方法

**有母案外文原文（推荐）：**

```bash
# 直接从外文原文对照提取，100% 精确
# 日文原文
python3 ~/.workbuddy/skills/patent-terminology-manager/scripts/extract_candidates_ja.py \
  母案日文.txt --translation 母案中文.txt -o /tmp/parent_terms_raw.csv

# 英文原文
python3 ~/.workbuddy/skills/patent-terminology-manager/scripts/extract_candidates_en.py \
  母案英文.txt --translation 母案中文.txt -o /tmp/parent_terms_raw.csv
```

**无母案外文原文（降级）：**

```bash
# 用 map_foreign_terms.py 从中文反向提取高频技术词
python3 ~/.workbuddy/skills/patent-family-claim-translation/scripts/map_foreign_terms.py \
  --parent-cn 母案中文.txt \
  --foreign-claims 外文权利要求.txt \
  --mode reverse \
  -o /tmp/parent_terms_raw.csv
```

#### 2.2 AI 语义确认

提取结果经 AI 确认后，生成内部术语索引，按类别组织：

| 术语类别 | 示例 | 优先级 |
|---------|------|:----:|
| 发明名称/技术主体 | 图像处理装置、透镜镜筒 | ⭐⭐⭐⭐⭐ |
| 部件/结构 | 凸缘部、卡合爪、保持框 | ⭐⭐⭐⭐⭐ |
| 动作/操作 | 抵接、卡合、驱动 | ⭐⭐⭐⭐ |
| 参数/属性 | 焦距、光轴 | ⭐⭐⭐⭐ |
| 功能性限定 | 构成为能够… | ⭐⭐⭐⭐⭐ |

**术语索引内部结构：**
```
term_id | category | parent_cn | parent_foreign | first_para | variants
T001    | 部件     | 凸缘部    | フランジ部     | [0021]     | -
T002    | 动作     | 抵接      | 当接する       | [0032]     | 抵接/抵接于
```

---

### Phase 3: 术语桥梁构建

> **这是本 skill 的核心步骤。** 将外文权利要求中的每个技术术语，映射到母案中文术语索引中的对应词。

#### 3.1 脚本预映射

```bash
python3 ~/.workbuddy/skills/patent-family-claim-translation/scripts/map_foreign_terms.py \
  --parent-cn 母案中文.txt \
  --parent-foreign 母案外文.txt \
  --foreign-claims 外文权利要求.txt \
  --lang JP|EN \
  -o /tmp/term_mapping_pre.csv
```

脚本对照外文权利要求中的术语与母案术语索引，自动判断匹配状态：

| 状态 | 含义 | 处理 |
|:----:|------|------|
| `exact` | 外文术语与母案外文完全一致 | 直接使用母案中文对应词 |
| `partial` | 漢字部分匹配（如"撮像部"→"摄像部" vs 母案"摄像单元"） | AI 判断是否实质相同 |
| `concept` | 概念级匹配（片假名/英文通过概念对应） | AI 确认语义一致性 |
| `not_found` | 母案中完全找不到 | 🟡 标记新增 |

#### 3.2 AI 确认与消歧

AI 逐条审查脚本的预映射结果：

```
审查要点：
1. exact 项：验证母案中文上下文与权利要求语境是否一致
2. partial 项：判断是否为同义变体（如"摄像部" vs "摄像单元"）
   - 是 → 统一为母案用词
   - 否 → 🟡 标记冲突
3. concept 项：确认概念映射准确（如"image sensor" → "图像传感器"）
4. not_found 项：记录到新增特征候选清单
```

#### 3.3 异常处理

| 场景 | 标记 | 处理 |
|------|:----:|------|
| 外文术语精确匹配母案 1 个中文词 | ✅ | 直接使用 |
| 外文术语在母案中有 2+ 个中文对应 | ⚠️ | 选上下文最贴切的 + 标注备选 |
| 外文术语母案中找不到 | 🟡 | 按通用译法翻译，列入新增清单 |
| 同一外文词在权利要求中多次出现但母案中译法不统一 | ⚠️ | 选最常用译法，在报告中说明 |

---

### Phase 4: 约束翻译

基于 Phase 3 确认后的术语映射表，逐权项翻译。

#### 4.1 翻译规则（优先级从高到低）

```
规则1（最高）：术语 = 母案术语
  所有技术术语必须使用 Phase 3 映射表中的母案中文对应词
  ❌ 母案用"凸缘部" → 翻译用"法兰部"
  ✅ 母案用"凸缘部" → 翻译用"凸缘部"

规则2：句式风格 = 母案说明书
  - 「所述」/「前述」/「该」→ 以母案说明书中的用法为准
  - 「包括」/「包含」/「具有」→ 以母案为准
  - 「构成为能够…」/「可以…」→ 以母案为准
  - 「抵接于」/「与…抵接」→ 以母案语序习惯为准

规则3：权利要求结构保留
  - 独立权利要求：「一种…，其特征在于，…」
  - 从属权利要求：「根据权利要求X所述的…，其中，…」
  - 编号格式与母案一致
  - 保持原有的引用关系和从属层级

规则4：保护范围不增不减
  - 不得添加原文没有的限定或下位概念
  - 不得删除原文中的限定条件
  - 修饰语的管辖范围必须与原文一致
  - 并列关系（及/或）的连接范围与原文一致
```

#### 4.2 权利要求标准译法

| source_lang | 原文 | 中文（标准） |
|:-----------:|------|------------|
| JP | ～において | 其中， |
| JP | ～を特徴とする | 其特征在于 |
| JP | 請求項Xに記載の | 根据权利要求X所述的 |
| JP | 前記 / 該 / 当該 | 所述 / 前述（以母案为准） |
| EN | wherein | 其中， |
| EN | characterized in that | 其特征在于 |
| EN | as claimed in claim X | 根据权利要求X所述的 |
| EN | said / the | 所述（以母案为准） |

#### 4.3 日→中 翻译特别注意事项

> 参考 `patent-proofreading` 的「日→中机器翻译结构错误高发清单」13 类，翻译时逐句防范。

**最危险的 3 类（保护范围直接受影响）：**

- **类型7（による修饰方向）**：区分定语（"的"）vs 状语（"通过"）
- **类型1（格助词管辖范围）**：に+を同句 → 逐词确认语义角色
- **类型8（多重并列+定语嵌套）**：成分列表 → 确认并列层级

#### 4.4 新增术语翻译

对于 Phase 3 标记为 🟡（母案无对应）的术语：

```
翻译原则：
1. 优先参考母案说明书中类似概念的表述方式
2. 使用专利领域通用译法
3. 保持与母案其余术语的构词风格一致
   （例如母案用"XX部"而非"XX单元"，新增词也用"XX部"）

标注要求：
- 在译文后以注释形式标注 <!-- 新增：母案无对应 -->
- 不在纯译文文件中输出注释，仅在内部追踪
```

---

### Phase 5: 一致性验证 + 新增特征分析

#### 5.1 术语一致性验证

对译文中每个技术术语，验证其译法是否与母案术语索引一致：

```bash
# 使用 patent-terminology-manager 的审计脚本
python3 ~/.workbuddy/skills/patent-terminology-manager/scripts/audit_terminology.py \
  外文权利要求.txt 译文.txt \
  --terminology /tmp/term_mapping_confirmed.csv \
  -o /tmp/audit_report.csv
```

**AI 补充验证（脚本覆盖不到的）：**
- 句式一致性：同族/分案中与母案完全相同的技术描述，译文句式是否一致？
- 虛词一致性：「所述」「前述」「该」用法是否与母案一致？
- 多义词消歧：同一语境下多个可能译法中是否选对了？

#### 5.2 新增特征检测

```bash
python3 ~/.workbuddy/skills/patent-family-claim-translation/scripts/detect_new_features.py \
  --claims-cn 译文.txt \
  --parent-cn 母案中文.txt \
  -o /tmp/new_features.csv
```

**新增特征分类：**

| 类型 | 判断标准 | 影响 |
|:----:|---------|------|
| **Type A** | 纯新增：母案说明书+权利要求中完全不存在 | 保护范围可能扩大 |
| **Type B** | 上位→下位：母案用了宽泛表述，外文权利要求具体化 | 保护范围限缩 |
| **Type C** | 表述差异：用词不同但实质技术方案相同 | 无实质影响 |

#### 5.3 保护范围变化提示

```
IF 外文独立权利要求的技术特征数量 < 母案独立权利要求:
    → "外文权利要求特征更少，保护范围可能更宽"
IF 外文权利要求新增了母案没有的从属权利要求:
    → "外文权利要求新增了 X 项从属权利要求，扩大了从属保护范围"
IF 外文权利要求删除了母案中的某些从属权利要求:
    → "外文权利要求删除了 X 项从属权利要求，保护范围可能缩小"
```

---

### Phase 6: 输出交付

#### 输出①：中文权利要求译文

```
文件：{案号}-claims-CN.txt

格式（示例）：

═══════════════════════════════
  权 利 要 求 书
═══════════════════════════════

1. 一种图像处理装置，其特征在于，
   具备摄像单元，该摄像单元构成为拍摄被摄体并生成图像数据；
   具备图像处理单元，该图像处理单元构成为对所述图像数据
   执行预定的图像处理。

2. 根据权利要求1所述的图像处理装置，其中，
   所述摄像单元具有透镜镜筒，该透镜镜筒保持多个透镜。

3. 根据权利要求2所述的图像处理装置，其中，
   所述透镜镜筒具有：对所述多个透镜进行保持的保持框；和
   配置在所述保持框的外周的凸缘部。

...
```

#### 输出②：术语映射对照表

```
文件：{案号}-term-mapping.csv

字段：
source_term, source_lang, target_cn, parent_para, match_type, note

示例：
フランジ部,JP,凸缘部,[0021],exact,
レンズ鏡筒,JP,透镜镜筒,[0018],exact,
撮像部,JP,摄像单元,[0005],partial,母案用"摄像单元"
image processor,EN,图像处理单元,[0012],concept,
振動補正ユニット,JP,抖动校正单元,-,new,母案无对应
```

**match_type 说明：**
- `exact`：外文术语 = 母案外文对应词，100% 精确
- `partial`：漢字/词根部分匹配，AI 确认语义相同
- `concept`：通过概念映射确定（片假名→英文→中文 / 英文→中文）
- `new`：母案中找不到对应，按通用译法翻译

#### 输出③：一致性验证报告

```
文件：{案号}-consistency-report.md

## 一致性验证摘要

| 项目 | 数量 |
|------|-----:|
| 总技术术语数 | XX |
| 精确匹配（母案有对应） | XX |
| 部分匹配（经AI确认） | XX |
| 新增术语（母案无对应） | XX |
| 术语统一性（全文一致） | ✅ / ⚠️ |

## 术语一致性详情

### 精确匹配（XX 项）
| # | 外文原词 | 中文译词 | 母案出处 | 权利要求位置 |
|---|---------|---------|---------|------------|
| 1 | 撮像装置 | 摄像装置 | [0003] | 权利要求1 |

### 部分匹配（XX 项）
| # | 外文原词 | 中文译词 | 母案用词 | 权利要求位置 | 判定理由 |
|---|---------|---------|---------|------------|---------|
| 1 | 撮像部 | 摄像单元 | 摄像单元 | 权利要求1 | 母案统一用"摄像单元"，已统一 |

### 新增术语（XX 项）
| # | 外文原词 | 中文译词 | 权利要求位置 | 译法依据 |
|---|---------|---------|------------|---------|
| 1 | 振動補正ユニット | 抖动校正单元 | 权利要求5 | 通用译法 |

## 新增特征清单

| # | 新增特征 | 所属权利要求 | 类型 | 母案对应情况 | 影响评估 |
|---|---------|:----------:|:----:|------------|---------|
| 1 | 抖动校正单元 | 权利要求5 | Type A | 母案无对应 | 新增从属特征 |
| 2 | 焦距为50mm以上 | 权利要求3 | Type B | 母案表述为"预定焦距" | 保护范围限缩 |

## 保护范围变化提示
- 外文独立权利要求 X 特征少于母案独立权利要求 → 保护范围可能更宽
- 外文权利要求新增 X 项从属权利要求 → 扩大了从属保护范围
```

---

## 脚本说明

### map_foreign_terms.py

外文权利要求术语 → 母案中文术语的预映射脚本。

```bash
# 基本用法（有母案外文原文）
python3 ~/.workbuddy/skills/patent-family-claim-translation/scripts/map_foreign_terms.py \
  --parent-cn 母案中文.txt \
  --parent-foreign 母案外文.txt \
  --foreign-claims 外文权利要求.txt \
  --lang JP \
  -o /tmp/term_mapping_pre.csv

# 无母案外文原文（反向模式）
python3 ~/.workbuddy/skills/patent-family-claim-translation/scripts/map_foreign_terms.py \
  --parent-cn 母案中文.txt \
  --foreign-claims 外文权利要求.txt \
  --mode reverse \
  -o /tmp/term_mapping_pre.csv
```

**输入格式要求**：
- `--parent-cn`：母案中文说明书纯文本，段落以 `【XXXX】` 标记
- `--parent-foreign`：母案外文原文纯文本（日文/英文）
- `--foreign-claims`：外文权利要求纯文本
- `--lang`：`JP` 或 `EN`
- `--mode`：`exact`（默认，有外文原文时）或 `reverse`（无外文原文时，从中文反向提取）

**输出 CSV 字段**：
```
source_term, source_lang, target_cn, target_confidence, parent_para, match_type
```

### detect_new_features.py

译文 vs 母案的新增特征检测脚本。

```bash
python3 ~/.workbuddy/skills/patent-family-claim-translation/scripts/detect_new_features.py \
  --claims-cn 译文.txt \
  --parent-cn 母案中文.txt \
  -o /tmp/new_features.csv
```

**输出 CSV 字段**：
```
claim_no, feature_term, feature_type, parent_status, impact
```

**feature_type 分类**：
- `Type A`：纯新增（母案中完全不存在）
- `Type B`：上位→下位（母案表述更宽泛）
- `Type C`：表述差异（实质相同）

---

## 与现有 Skill 的复用

| 能力 | 复用自 | 方式 |
|------|--------|------|
| 文档解析 .docx/.pdf/扫描件 | `patent-proofreading` 文档读取方法 | 引用 |
| 日文术语候选提取 | `patent-terminology-manager` extract_candidates_ja.py | 直接调用 |
| 英文术语候选提取 | `patent-terminology-manager` extract_candidates_en.py | 直接调用 |
| 术语库搜索 | `patent-terminology-manager` search_terminology.py | 直接调用 |
| 一致性审计 | `patent-terminology-manager` audit_terminology.py | 直接调用 |
| 日→中结构错误检查 | `patent-proofreading` 13 类错误清单 | 引用规则 |
| OA 固定术语 | `patent-oa-translation` references/terminology-ja.md | 引用 |
| 校对禁止事项 | `patent-proofreading` 8 条禁止事项 | 引用规则 |
| 专利书信商务规范 | `patent-japanese-letter` | 不适用（权利要求非书信） |

---

## On Failure（异常处理）

| # | 场景 | 表现 | 处理 | 阻断 |
|---|------|------|------|:----:|
| **F1** | 母案中文说明书缺失 | Phase 0 检测到文件不存在 | 提示用户补充，无母案中文则无法执行约束翻译 | 🔴 |
| **F2** | 外文权利要求缺失 | Phase 0 检测到文件不存在 | 提示用户补充 | 🔴 |
| **F3** | 权利要求语言无法自动识别 | Phase 1 语言检测结果不确定 | 提示用户明确指定日文/英文 | ⚠️ |
| **F4** | 母案外文原文缺失 | Phase 2 无法执行精确提取 | 降级为 `--mode reverse` 反向模式，术语映射准确度约 80-90%，不确定项标注 | ✅ |
| **F5** | 文档转换截断 | Phase 1 输出内容明显不完整 | 参考 patent-proofreading 验证截断检查，尝试备选工具 | ⚠️ |
| **F6** | 脚本预映射输出大量 not_found | Phase 3 超过 30% 术语标为新增 | 可能为母案/外文权利要求技术方案差异较大，标记并在报告中重点提示 | ✅ |
| **F7** | 权利要求结构异常（无编号/格式混乱） | Phase 1 无法识别权项边界 | 尝试从文本中推断结构；无法推断则提示用户检查原始文件 | ⚠️ |
| **F8** | 术语映射大量冲突（同一外文→多中文候选） | Phase 3 AI 确认阶段发现 | 逐项判断，选最贴切译法，在一致性报告中列出所有冲突 | ✅ |
| **F9** | 检测到保护范围显著变化 | Phase 5 新增特征 > 20% 或独立权利要求特征数偏差 > 50% | 在报告中重点提示，建议用户确认是否为方案变更 | ✅ |
| **F10** | 修订标记无法从图像可靠识别 | Phase 1.5 删除线与下划线混淆 | 🛑 **不猜测**，逐项列出待确认项让用户确认 | ⚠️ |

### 降级决策树

```
母案外文原文？
├─ 有 → Phase 2/3 精确映射（100% 准确）
└─ 无 → Phase 2 反向提取 + Phase 3 概念映射（80-90% 准确）
         └─ 不确定术语标注，让用户确认

文档可解析？
├─ 是 → 正常流程
└─ 否 → 尝试备选工具
         ├─ 成功 → 继续
         └─ 失败 → 🔴 阻断，要求用户提供 .txt
```

---

## Examples

### Example 1: 完整日→中同族权利要求翻译

**用户输入：**
> "帮我把这个同族案的日文权利要求翻成中文，案号 JP-CN-2026-003，要和母案的中文说明书术语保持一致。"

附带文件：母案中文说明书.docx + 同族日文权利要求.docx

**执行：**
```
Phase 0: 确认文件清单 → 用户确认
Phase 1: markitdown 解析两个 docx，识别日文权利要求
Phase 2: 无母案日文原文 → 降级反向模式提取术语
Phase 3: AI 确认术语映射（母案无对应术语 🟡 标记）
Phase 4: 约束翻译（每条用母案对应词）
Phase 5: 一致性验证 + 新增特征检测
Phase 6: 输出 3 个文件
```

### Example 2: 有母案外文原文的精确翻译

**用户输入：**
> "母案日文说明书和中文说明书都在这里，帮我把这个美国同族案的权利要求翻成中文，要和母案保持术语一致。"

附带文件：母案日文说明书.docx + 母案中文说明书.docx + 美国同族英文权利要求.docx

**执行：**
```
Phase 0: 确认文件 → 用户确认
Phase 1: 解析三个文件
Phase 2: 日文→中文精确对照提取术语（100% 准确）
Phase 3: 英文权利要求术语 → 日文→中文映射链（EN→JP→CN）
Phase 4: 约束翻译
Phase 5: 验证 + 新增特征
Phase 6: 输出
```

### Example 3: 分案权利要求翻译

**用户输入：**
> "翻一下这个分案的日文权利要求，案号 DIV2026-001，母案中文说明书在这里。"

**执行：**
```
同 Example 1 流程。特别关注：
- 分案的权利要求范围可能与母案差异更大
- Phase 5 新增特征检测可能需要标注更多 Type A/B 项
```

---

## Skill 边界

| Skill | 职责范围 |
|-------|----------|
| **patent-family-claim-translation** | 同族/分案外文权利要求→中文约束翻译 |
| `patent-proofreading` | 专利译文校对（有译文才校） |
| `patent-oa-translation` | OA 通知书翻译（审查术语固定译法） |
| `patent-office-action` | OA 答复策略与撰写 |
| `patent-japanese-letter` | 专利商务信函撰写 |
| `patent-docx-formatter` | 新申请 docx 格式套用 |
| `patent-drawing-translate` | 专利附图标注翻译 |

---

## 版本历史

| 版本 | 日期 | 变更 |
|------|------|------|
| v0.3.1 | 2026-09-10 | OCR 引擎切换：扫描件 OCR 从 paddleocr（依赖 paddlepaddle，安装 40+ 分钟）改为 rapidocr（onnxruntime，安装约 30 秒），同步更新 Step 0.6 安装方案与耗时提示 |
| v0.3.0 | 2026-09-10 | 新增 Step 0.6「扫描件 PDF 前置检测（CHECKPOINT OCR）」：进入 OCR 前先检测文本层，命中扫描件时提示依赖首次安装耗时并给确认节点与降级路径（继续等待/图像直入 OCR/改用自带文本）；OCR 长流程分阶段进度上报（201370-TDSL 案反馈） |
| v0.2.1 | 2026-08-05 | Step 1.5 增补 docx 优先路径：python-docx 直接读 run 属性（strike/underline/color）判定修订标记，零歧义无需确认；图像识别仅用于扫描件 PDF（200542 案验证） |
| v0.2.0 | 2026-08-03 | 新增 Step 1.5「修订标记检测」：自动识别 Amendment 文档，PDF 转图逐页检视删除线/下划线，不确定项列出让用户确认而非猜测；新增 F10 修订标记识别失败降级策略 |
| v0.1.0 | 2026-08-03 | 初始版本：6-Phase 约束翻译流程、术语桥梁构建、新增特征检测、日→中/英→中双方向支持 |

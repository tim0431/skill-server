# 对比文件引用清单（自动获取中）

> 本文件从 SKILL.md 拆出：对比文件引用清单（OA 模式需要取对比文件时读）。

## 对比文件引用清单（自动获取中）
| D | 公开号 | 国别 | OA引用位置 | 日文原文获取 |
|---|--------|------|-----------|-------------|
| D1 | JP2004313234A | JP | 理由1-[0025][0026] | 本身为日文 |
| D2 | CN110216649A | CN | 理由2-[0031] | 自动下载（含查日文同族） |
```

获取判定规则（全自动）：
- 用户已上传对比文件（或案件目录/工作区已有）→ 直接用，不调 API
- 未提供 → **自动走 C3 降级链获取**（智慧芽按量计费 ~0.45~0.85元/篇，成本可控，无需逐次确认）
- 仅当用户明确指示"跳过核查 / 不下载" → 该对比文件降级为「按 OA 中文核对译文对应关系」
- 🔴 无日文原文且无日文同族 → 仍必须明确报告用户（铁律不变）

**C3: 对比文件日文原文获取（降级链）**

| 优先级 | 来源 | 说明 |
|:------:|------|------|
| 1 | 用户提供的对比文件（PDF/docx） | 按`reading-methods.md`转换（电子 PDF → xparse-parse；扫描件 → paddleocr；docx → docx_to_text_subsup.py） |
| 2 | 案件目录中已有的下载文件 | 检查 workspace/{案号}/ 及案件文件夹是否已有（patent-cited-docs-patsnap 下载产物） |
| 3 | 调用 `patent-cited-docs-patsnap` 的 `oa_cited_download.py` | `python3 ~/.workbuddy/skills/patent-cited-docs-patsnap/scripts/oa_cited_download.py --oa {OA文件} --case-number {案号}`（自动下载本体 + 日文同族，无同族会报告） |
| 4 | 智慧芽 API 手动 | P002 检索拿 patent_id → P019 description-data 全文 / P020 PDF。⚠️ **description-data 只认 patent_id 不认公开号**，必须先 P002 |
| 5 | Google Patents | `https://patents.google.com/patent/{公开号}/ja`，免费降级 |

- **国别判定**：`JP…` → 本身为日文；`WO…` → 按同族结构判定是否日文 PCT（有对应 JPWO 公表则为日文，双通道规则见 patent-cited-docs-patsnap）；其他国别（CN/US/EP…）→ 查日文同族（优先级 WO > JPWO > JP，A 类公开优先）
- 🔴 **无日文原文且无日文同族的对比文件：必须明确报告用户**（对齐 patent-cited-docs-patsnap 铁律），该对比文件降级为「按 OA 中文引用忠实核对译文对应关系」，**不得伪造核对结果、不得用第三方译文或 AI 自译文本冒充原文**

**C4: AC agent 三方核对**

AC agent 上下文：引用清单（C1）+ 译文中的引用部分 + 对比文件日文原文对应段落 + {术语表}。对每条引用执行：

```
Step 1 定位：在对比文件日文原文中定位引用位置（【0025】等段落号 / 权利要求N）
    → 定位失败 → 标记「定位失败」列入报告提示，不判译文错误

Step 2 三方对照：OA中文引用文字 ↔ 译文引用 ↔ 对比文件日文原文
    a. 术语一致性：译文引用中的技术术语是否与日文原文用词一致
       （例：OA中文"载置台" → 译文引用应为「載置台」而非「ステージ」）
       → 不一致 = A级，source: translation，type: 引用一致性
    b. 段落定位：译文引用的段落号/内容是否指向日文原文正确段落
       → 错位 = A级，source: translation，type: 引用一致性
    c. 表述还原度：译文是否回溯日文原文表述（而非中文中转的翻译腔）
       → 语义一致但表述生硬 = B/C级，source: translation
    d. 审查员引用与日文原文的出入（OA中文引用 ≠ 日文原文实际记载）
       → source: original，type: 对比文件引用出入
       → 仅标注「建议向审查员/客户确认」，不得据此要求修改译文
```

输出：`workspace/{案号}/agentAC_issues.json`（格式同 A 输出 JSON；**scope 填 `spec`**；src_text 逐字引自 原文_oa_numbered.txt 的正文——不含段号前缀即可命中；日文原文片段写入 description；paragraph 填自动段落号，description 注明驳回理由编号）。

**C5: 并入 B**：AC 输出与 A 输出一同进入 Round 2 仲裁。

### OA-4: 并行启动（🚨 铁律）

与主流程相同的并行铁律：一条消息发出全部 Agent tool call、**均不传 `run_in_background`**、零依赖同时启动。

| 模式 | agent 数 | 组成 | 启动时机 |
|------|:-------:|------|---------|
| 完整模式 | 3 | A1_oa（全文）+ A2_oa（briefing）+ AC（引用核查） | briefing 生成后 + AC 的 C1~C3 准备完成后，三路同时启动 |
| 快速模式 | 2 | A2_oa（briefing）+ AC（引用核查） | 同上 |

> **执行前自检**：数一下 tool call 数——完整模式恰好 3 个，快速模式恰好 2 个。AC 的输入准备（引用清单+日文原文段落）在启动前完成，agent 启动后互不等待。

### OA-5: B 适配（scope=oa）

B 上下文：A1_oa/A2_oa（或仅 A2_oa）输出 + AC 输出 + _briefing_oa.md + {术语表}。在主流程的盲区检测 / 仲裁 / 合并之外，新增：

【引用核查覆盖度校验】
- 对 C1 引用清单中的每一条引用，检查 AC 是否给出核对结论
- 无结论（含「定位失败」「无日文原文降级」未说明）→ 标记盲区，生成 challenge
- AC 标记「无日文同族」的对比文件 → 核对最终报告是否已明确告知用户

【审查术语仲裁】
- A/AC 对固定译法有分歧时，以 terminology-ja.md / -en.md 为最高权威（等同主流程的术语表权威规则）

### OA-6: 报告适配（Step 5）

在标准报告结构（执行摘要 / 译文问题清单 / 原文问题清单 / 全部问题明细）基础上，新增独立章节「**对比文件引用一致性核查结果**」：

```

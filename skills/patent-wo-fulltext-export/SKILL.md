---
name: patent-wo-fulltext-export
description: 输入国际公开号（WO 号）、PCT 申请号（如 PCT/JP2025/012329）或国际公开文本 PDF，自动取回发明名称、摘要、权利要求、说明书，拼成一份 Word 文档。数据源优先智慧芽，取不到时用 J-PlatPat OPD 核对号码与同族。不做翻译、不做 OCR、不修改原文。
version: 1.1.1
---

# 国际公开全文导出

## 何时用

用户给出 **WO 公开号**（如 `WO2023162123A1`）、**PCT 申请号**（如 `PCT/JP2025/012329`）
或一份**国际公开文本 PDF**，要一份包含
「发明名称 / 摘要 / 权利要求 / 说明书」的 Word 文档。

不做的事：
- 不翻译（原文照录）
- 不排版成公开文本版式（只分四节）
- 不补写、不删节、不"整理"原文
- 不做 OCR（PDF 无文字层时直说）

## 输入形态

| 输入 | 处理 |
|---|---|
| `WO2023162123A1` / `WO 2023 162123 A1` / `WO2023/162123` | 归一到 `WO2023162123A1` |
| `PCT/JP2025/012329` / `PCTJP2025012329` / `JP2025012329W` | 归一为 PCT 申请号（`input_type=pct_application`），先走 Step 1b 换成 WO 公开号 |
| 一份 PDF | 先 `python3 scripts/extract_number.py -f 文件.pdf` 提取 WO 号；提取不到就读 PDF 正文前两页人工判读，仍无则停下问用户 |

**号码规则**：WO 号 = `WO` + 4 位年份 + 6 位流水 + 种类代码（A1/A2/A3）。种类代码是号码的一部分，
不能省略也不能猜；缺种类代码时先用 `search` 按 `PN=(WO2023162123)` 查一次拿全的。
PCT 申请号 = `PCT/` + 国别码 + 4 位年份 + `/` + 6 位流水（规范写法 `JP2025012329W`），
**不是公开号**，取全文前必须先换成 WO 公开号。

## 流程

### Step 1 · 归一号码

```bash
python3 scripts/normalize_number.py "用户输入"
# WO 公开号输出: {"ok":true,"input_type":"wo_publication","pn":"WO2023162123A1","warnings":[...]}
# PCT 申请号输出: {"ok":true,"input_type":"pct_application","pn":null,"an":"JP2025012329W","apn_query":"PCT/JP2025/012329","warnings":[...]}
```

`ok:false` 时按返回的 `reason` 停下问用户，不要自己补位。
`input_type=pct_application` 时先走 Step 1b；`wo_publication` 直接进 Step 2。

用户没输种类代码（`has_kind:false`）时不用问用户：Step 2 用不带种类代码的裸号 search，
取返回结果中与年份、流水号一致的 `pn`（如 `WO2023162123A1`）作为后续公开号；
同号有多条（A1/A2/A3 等）时取 A1，没有 A1 取最早公开的一条，并在 `result.md` 写明补全依据。

### Step 1b · PCT 申请号 → WO 公开号（仅申请号输入时）

用归一返回的 `apn_query` 字段做 APN 检索（**必须用 `PCT/JP2025/012329` 原格式**）：

```
patsnap_call("search", '{"query_text":"APN:(PCT/JP2025/012329)","offset":0,"limit":5}')
```

**实测（2026-12-25，PCT/JP2025/012329）**：
- `APN:(PCT/JP2025/012329)` → 精确命中 1 条：`WO2026004276A1`（智慧芽 `apno` 字段存的就是 PCT/ 原格式）
- `APN:(JP2025012329W)`（带 W 的规范写法）→ **0 条**，不要用它检索
- `APN:(JP2025012329)`（裸号）→ 返回模糊匹配噪声，不可信

命中后**按 `apno` 与输入精确一致回筛**，取该条的 `pn`（应为 WO 号）；
把 `pn` 再过一遍 `normalize_number.py` 确认种类代码齐全，然后进 Step 2。
0 条命中、或无 `apno` 精确一致的条目 → 停下问用户，不要拿模糊命中的号码继续。
（若流水号曾由 5 位补零，先用原 5 位写法重试一次再下结论。）

### Step 2 · 取著录项与摘要（智慧芽）

```
patsnap_call("search", '{"query_text":"PN=(WO2023162123A1)","offset":0,"limit":5}')
```

**实测（2026-11-27，WO2019021802A1）**：`query_text` 写 `PN=(WO2019021802A1)` 时接口返回
「未返回严格成功状态」；改写**裸号** `WO2019021802A1` 即成功（1 条，`pn_verified:true`）。
所以**优先传裸号**，`PN=(...)` 只作兜底。两者都空 → 停下问用户，不要拿模糊命中的号码继续。

**search 只返回题录，不返回摘要**（2f24 实测 WO2026079183：`results[0]` 只有 `patent_id`、
`pn`、`apno`、`title`、`original_assignee`、`current_assignee`、`inventor`、`apdt`、`pbdt`、
`authority`，没有任何 `abstract` / `abstract_text` / `abstracts` 字段）。
从 search 结果取：`title`（发明名称）、`apno`（申请号）、`original_assignee` /
`current_assignee`（申请人）、`pbdt`（公开日）。**不要因为 search 里没有 abstract 就写
「该库未返回摘要」**——那是接口分工，不是数据缺失。

**摘要必须另调 `simple_bibliography`**（取摘要的必经步骤，不是「search 空了才兜底」）：

```
patsnap_call("simple_bibliography", '{"patent_number":"WO2023162123A1"}')
```

摘要在 `data[0].bibliographic_data.abstracts`，为 `[{"lang":"EN","text":"…"}, …]` 数组
（WO 常含 EN / FR / JP 等多语种）。按需选语种：优先 `JP`，其次 `EN`；都没有时取第一条
并在报告里标注实际语种。同一 `bibliographic_data` 里还有 `invention_title`（发明名称）、
`application_reference` / `publication_reference`（申请与公开信息）、`parties`（申请人/发明人）、
`priority_claims`（优先权）、`classification_data`（分类号），可一并核对。

确实取不到摘要时记为空，并在报告里写明「该库未返回摘要」。**不要用模型记忆补摘要。**

### Step 3 · 取权利要求与说明书

```
patsnap_call("claims",       '{"patent_number":"WO2023162123A1"}')
patsnap_call("description",  '{"patent_number":"WO2023162123A1"}')
```

两者都按公开号取**全文**。返回若被截断（末尾出现 `...` 或 `truncated:true`），
记录下来并在报告里标注「说明书/权利要求可能不完整（接口返回 N 字符）」。

### Step 3b · 取国际公开文本 PDF（智慧芽）

用户给的是 WO 号（不是上传 PDF）时，再取一次公开文本 PDF，和 Word 一起交付：

```
patsnap_call("pdf", '{"patent_number":"WO2023162123A1"}')
# 门户把 PDF 存为 out/patsnap-wo2023162123a1-xxxxxxxxxxxx.pdf
```

```bash
mv out/patsnap-wo2023162123a1-*.pdf "out/WO2023162123A1-国际公开.pdf"
```

- 只调一次，号码用 Step 1/2 补全后的带种类代码公开号。
- 取不到（报错或无 PDF）不算失败：Word 照常生成，在 `result.md` 写「智慧芽未返回国际公开 PDF」。
- 用户上传了 PDF 时不再下载。

### Step 4 · 智慧芽取不到时（兜底）

```
family_opd(file=out/wo_input.txt)   # 首行写「WO 2023162123」；不带 keywords＝只照会不下载，确认号码存在、拿同族
```

- OPD 有该 WO 号 → 说明号码对，但 OPD 不给公开文本全文 → 报告写明「智慧芽未取到全文，OPD 确认号码存在但无文本通道」
- OPD 也没有 → 号码很可能错，停下问用户，不要试探其他号码

### Step 5 · 生成 Word（必须用脚本）

若已有国际公开 PDF（Step 3b 下载的 `out/{WO号}-国际公开.pdf` 或用户上传的 `in/*.pdf`），务必通过 `--pdf` 传入，脚本会自动对照 PDF 补回智慧芽接口丢失的小标题（`技術分野`、`背景技術`、`先行技術文献`、`特許文献`、`発明の概要`、`図面の簡単な説明`、`発明を実施するための形態`、`符号の説明` 等）、`特許文献N：` 前缀与 `[図N]` 编号（扫描件会并行 OCR 关键页，建议 `timeout_seconds=180`）：

```bash
python3 scripts/build_docx.py \
    --number WO2023162123A1 \
    --data out/fulltext.json \
    --pdf out/WO2023162123A1-国际公开.pdf \
    -o out/WO2023162123A1-全文.docx
```

如未取得 PDF，可省略 `--pdf`。脚本同时会将说明书段号（`【0001】` 等）单独成行输出。

**关键：四部分原样存放库返回的 HTML 片段，不要预先清理标签。**
`<sub>/<sup>` 是化学式与单位（Al_x Ga_y In_1-x-y As_z P_1-z、m^2、cm^1/2）的唯一载体，
`<table>` 是表格，`<img>` 是附图/公式图——先删掉它们，Word 里就再也还原不出来。
去标签、转上下标、建表格全部由 `build_docx.py` 负责。

`out/fulltext.json` 结构（claims / description 里保留原始 HTML）：

```json
{
  "number": "WO2023162123A1",
  "title": "…",
  "abstract": "…",
  "claims": "…",
  "description": "…",
  "meta": {"applicants": ["…"], "publication_date": "2023-08-31", "source": "patsnap"}
}
```

**禁止手写 python-docx 代码**。脚本负责字体、标题层级、小标题补全、段号单独成行、表格宽度。
手写的文档在门户里会被标为「未走规范管线」。

## 输出

| 文件 | 说明 |
|---|---|
| `out/{WO号}-全文.docx` | 主交付：发明名称 + 公开号 + 摘要 + 权利要求 + 说明书，**只有专利正文** |
| `out/{WO号}-国际公开.pdf` | 国际公开文本 PDF（智慧芽，输入为 WO 号时；取不到在 result.md 写明） |
| `out/result.md` | 取到了什么、缺什么、每节字数、数据源（说明只写在这里，不进 Word） |

**Word 里禁止出现**：数据源名称、「原文照录」「未取到」之类说明、模型自己写的注释、
申请人/公开日等着录项（除非用户明确要）。文档里除了专利正文，只保留发明名称与公开号两行。

`result.md` 必须写清：四部分各自是否取到、来源（智慧芽/OPD）、字符数、是否可能被截断。

## 判定「完成」的标准

| 项 | 必须 |
|---|---|
| 发明名称 | 非空 |
| 摘要 | 非空，或明确写「该库未返回摘要」 |
| 权利要求 | 非空且含 `1.`（或 `1．`）起首的权项编号 |
| 说明书 | 非空且 ≥ 500 字符（低于此值大概率只拿到片段，要标注） |
| Word | 由 `build_docx.py` 生成，文件 > 10 KB |
| 上下标 | 化学式下标、单位上标在 Word 里仍是 sub/sup（不是压平的 `AlxGay`） |
| 表格 | 原文有表格时，Word 里是表格而非一行文字 |

任一项缺失：任务标 `blocked`，在 `result.md` 与错误信息里写清缺哪项、为什么，不要用「已完成」糊过去。

## 常见失败与处理

| 现象 | 原因 | 处理 |
|---|---|---|
| `search` 返回 0 条 | 号码错 / 库未收录 | 用 OPD 核对；仍无 → 停下问用户 |
| APN 检索 0 条或全是模糊命中 | 申请号写法不对 / 号码不存在 | 必须用 `apn_query`（PCT/ 原格式）；按 `apno` 精确回筛后仍无 → 停下问用户 |
| `claims`/`description` 报「须含种类代码」 | PN 少了 A1/A2 | 回 Step 1 补种类代码 |
| 返回内容含大量 `&lt;` 等实体 | 库返回的是 HTML 片段 | 用脚本去标签（`build_docx.py` 已处理），不要手工改 |
| PDF 抽不出文字 | 扫描件 | 报 blocked，说明需要先 OCR，不要自行 OCR |

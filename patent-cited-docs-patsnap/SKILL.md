---
name: patent-cited-docs-patsnap
metadata:
  version: "1.0.0"
description: |
  OA对比文件智慧芽下载工具。用户上传OA通知书（CNIPA审查意见通知书等），自动识别引用的对比文件，
  调用智慧芽开放平台API下载对比文件公开文本PDF；非日文对比文件（US/EP/CN/WO等）自动查询并下载其
  日文同族公开文本；若某对比文件无日文同族，下载完成后必须明确报告用户。
  触发词：下载对比文件、智慧芽下载对比文件、对比文件日文同族、Japanese counterpart、
  OA对比文件下载、帮我把OA里的对比文件下下来（指定智慧芽时）。
version: "1.0.0"

---

# OA 对比文件智慧芽下载（含日文同族）

## 案件记忆与个人偏好（门户）

> 仅在专利工作门户执行、且可用工具含 `remember` 时适用；本地或其他环境运行时忽略本节。

- 系统提示中的【本案记忆】【个人偏好记忆】是以往任务的沉淀，只作参考；与本次材料或用户本次明示要求冲突时以本次为准，不得当作本次事实直接抄录。
- 任务收尾、输出最终结果前，检查本次是否产生了下列可复用结论；有则每条调用一次 `remember`，没有就不调用：
  - `scope="case"`（本案，同案号的后续任务可见）：本案对比文件清单与号码归一结果、各对比文件的日文同族对应或「无日文同族」结论；
  - `scope="user"`（本人，跨案件生效）：下载、命名与报告格式偏好。
- 每条 ≤300 字，写结论不写过程，开头带案号或对象（下例中尖括号为占位符，须换成真实值），例如：
  `remember("<案号> OA1：D2 无日文同族（已告知用户）；D1 日文同族为 <公开号>", scope="case")`
- 不要记：一次性的中间结果、可从材料直接读到的事实、未经用户确认的推测、密钥或账号等敏感信息；已在【本案记忆】中出现的结论不重复记。
- 返回 `no case id` 表示本任务未填案号：本案级结论改在最终结果中提示用户补填案号，个人偏好仍可用 `scope="user"`；不要反复重试。

## 概述

输入 OA 通知书 → 识别对比文件 → 智慧芽 API 下载 PDF → 非日文对比文件自动下载日文同族 → 无日文同族的明确报告用户。

与 `patent-cited-docs-downloader`（Google Patents 版）的区别：
- 数据源：**智慧芽开放平台**（`https://connect.zhihuiya.com`，Bearer key 鉴权，按量计费）
- 新增：**日文同族自动下载**（供日方代理人阅读）
- 公开号归一化由智慧芽处理（如 `US2020227895A1` → `US20200227895A1`）

## API 链路（已验证）

```
search  POST /search/patent/query-search-patent/v2  {"query_text":"PN: <公开号>","offset":0}
        → data.results[].patent_id / pn / authority
pdf     GET  /basic-patent-data/pdf-data?patent_id=<id>
        → data[0].pdf.path（签名URL，有效期约10天，直接GET下载）
family  GET  /basic-patent-data/patent-family?patent_id=<id>
        → data[0].patent_family.simple_family[]（country/doc_number/kind）
        → JP成员公开号 = "JP" + doc_number + kind，如 JP + WO2019021802 + A1 = JPWO2019021802A1
```

- **日文同族选择优先级：`WO` 开头 > `JPWO` 开头 > `JP` 开头**
  1. `WO…`（日文 PCT 原文）——仅当该 WO 成员有对应 JPWO 公表（doc_number 对得上：WO 成员 `2019021802` ↔ JP 成员 `WO2019021802`）才确认是日文 PCT，英文 PCT 的 WO 成员不算
  2. `JPWO…`（日文 PCT 在日本的公表）
  3. `JP…`（普通日文公开/特表，A 类公开优先于 B 类授权公告）
  首个候选下载失败时顺延尝试下一个（最多 2 个）；每篇对比文件只下载 1 篇日文同族
- **WO 对比文件的原文语言判定（双通道）**：①本体 PDF 有文本层 → 首页含 ≥5 个假名即判日文，零 API 成本；②PDF 为扫描件无文本层 → 用同族结构推断：该 WO 有对应 JPWO 公表 ⇒ 原文为日文。两通道任一命中即跳过同族下载（本体即日文本）
- API key 读取顺序见下方「命令行」节
- 平台支持：macOS / Windows（启动器自动适配；主脚本为纯 Python，无平台依赖）

## 对话工作流（必须按此执行）

```
用户上传 OA 文件
    │
    ▼
Step 1 识别对比文件（--dry-run）
    │
    ▼
Step 2 🔴 CHECKPOINT · 🛑 STOP
    列出识别结果（案号 + D编号+公开号+国别）；
    文件名无6位数字案号时必须在此询问用户；
    未获用户确认/增删前禁止继续
    │
    ▼
Step 3 下载本体 + 日文同族
    │
    ▼
Step 4 汇总报告：
    ├── 成功 X 篇 / 失败 Y 篇
    ├── 日文同族下载 Z 篇
    └── ⚠️ 无日文同族的对比文件清单（必须明确告知用户）
```

**🔴 用户确认检查点（🛑 STOP，必须停）**：识别完成后列出清单让用户确认，**未获明确确认前禁止发起任何下载调用**（API 按量计费，避免浪费）。

## 命令行（跨平台：macOS / Windows）

**推荐用启动器**——自动定位 Python、首次运行自动建 venv 并安装依赖（requests/pdfplumber/python-docx）：

```bash
# macOS / Linux
bash ~/.workbuddy/skills/patent-cited-docs-patsnap/scripts/run.sh --oa /path/to/OA.pdf --dry-run
bash ~/.workbuddy/skills/patent-cited-docs-patsnap/scripts/run.sh --oa /path/to/OA.pdf

# Windows（cmd / PowerShell 均可）
%USERPROFILE%\.workbuddy\skills\patent-cited-docs-patsnap\scripts\run.bat --oa C:\path\to\OA.pdf --dry-run
%USERPROFILE%\.workbuddy\skills\patent-cited-docs-patsnap\scripts\run.bat --oa C:\path\to\OA.pdf
```

环境已就绪时也可直接调主脚本（`python` / `python3` 按平台替换）：

```bash
python scripts/oa_cited_download.py --oa OA.pdf --dry-run   # 只识别不下载（用户确认用）
python scripts/oa_cited_download.py --oa OA.pdf             # 识别+下载（含日文同族）
python scripts/oa_cited_download.py --cited "D1:US2020227895A1,D2:US2007165685A1" --case-number 182166
python scripts/oa_cited_download.py --oa OA.pdf --no-family          # 跳过日文同族
python scripts/oa_cited_download.py --oa OA.pdf --outdir <输出目录>   # 指定输出目录
```

**启动器 Python 探测顺序**（两平台一致）：
1. WorkBuddy managed 环境 `~/.workbuddy/binaries/python/envs/default/`（macOS: `bin/python`，Windows: `Scripts\python.exe`）
2. WorkBuddy managed 版本目录 `~/.workbuddy/binaries/python/versions/<最高版本>/` → 建 skill 本地 `.venv`
3. 系统 `python3` / `python` / `py` → 建 skill 本地 `.venv`

**API key**：本 skill 自包含，key 存于本目录 `config.json`（`{"api_key":"sk-xxx","base_url":"https://connect.zhihuiya.com"}`）。也可用 `--config` 指定其他路径。不依赖 patsnap-search skill。

## 对比文件识别规则（CNIPA OA）

| 来源 | 格式示例 | 提取 |
|------|---------|------|
| 对比文件表格 | `1 US2020227895A1 20200716` | D1 → US2020227895A1 |
| 正文引用 | `对比文件1（US2020227895A1）公开了…` | D1 → US2020227895A1 |
| 兜底 | 全文扫描 `[A-Z]{2}+数字+种类码` | 按出现顺序 D1..Dn |

- 表格区定位：「引用下列对比文件」之后 3000 字符内的 `编号+公开号+日期` 行（日期兼容 `20200716` 和 `2014-08-27` 两种格式）
- **案号规则**：从 OA 文件名提取**最后一个恰好 6 位的数字串**（如 `2020-0071CN01_JPUSH182166-spy-OA1.pdf` → `182166`；12 位申请号、8 位编号内的子串不会误匹配）。案号仅用于输出文件命名（`{案号}-D1-xxx.pdf`）和输出目录名，**与智慧芽检索无关**（检索只用公开号）。文件名无 6 位数字时：**对话流中必须询问用户案号**；命令行用 `--case-number` 指定，缺省时文件命名不带案号前缀并打印警告
- **识别范围 = 首页表格 ∪ 正文引用**：以「引用下列对比文件」表格为主来源（source=table）；正文「对比文件N（公开号）」中**表格未列出的编号**（多为 A 类补充引用）同样收录下载，source=body 并在确认清单标注「正文补充引用」。正文扫描范围限定在「结论性意见」之后、「检 索 报 告」标题之前——检索报告区（X/Y/A 类列表）一律不采。表格区按编号分组解析（兼容长标题折行）；不做全文扫描兜底，识别为空则报错请用户 `--cited` 手动指定
- **非专利文献（论文/教科书等）**：表格条目中无合法专利公开号的判为非专利文献——**不下载**，列入 `non_patent_refs`，识别清单和最终汇总中都必须显式列出（编号+标题/期刊信息），提醒用户人工获取并报告客户

## 命名与输出

```
{案号}_cited_docs/
├── download_report.json
├── 182166-D1-US20200227895A1.pdf          ← 对比文件本体（智慧芽标准公开号）
├── 182166-D1-日文同族-JPWO2019021802A1.pdf ← D1 的日文同族
├── 182166-D2-US20070165685A1.pdf
└── 182166-D2-日文同族-JPWO2005062433A1.pdf
```

`download_report.json` 关键字段：
- `results[]`：每篇对比文件的 label/pn/country/source（table=首页表格，body=正文补充引用）/status/file/jp_family
- `no_jp_family[]`：**无日文同族的对比文件清单**（label/pn/reason）——必须报告用户
- `non_patent_refs[]`：**非专利文献清单**（label/desc，论文/教科书等）——未下载，必须报告用户
- status 取值：`success` / `not_found` / `no_pdf` / `download_failed`

## 异常处理（触发条件 → 一线修复 → 仍失败兜底）

| 触发条件 | 一线修复 | 仍失败兜底 |
|---------|---------|-----------|
| OA 为扫描件，pdfplumber 提取文本为空 | 换 PaddleOCR 识别 | 请用户手动提供公开号，走 `--cited` 模式 |
| 智慧芽检索无结果（results 为空） | 检查公开号是否标准化（去横杠），换写法重试 1 次 | 标记 `not_found` 记入报告，继续下一篇 |
| API 返回 error_code=67200004（接口无权限） | 确认 config.json 用的是已开通套餐的 key | 报告用户该接口未开通；备选：Google Patents 公开 PDF 直链 `https://patentimages.storage.googleapis.com/pdfs/{公开号}.pdf` |
| API 返回 error_code=67200005（余额不足 Insufficient balance） | 脚本自动中止，已下载文件保留，report 记 `aborted` | 提示用户充值智慧芽套餐后重跑 |
| API 返回配额耗尽 / 429 限流 | 暂停 60s 后重试 1 次 | 中止本次任务，已下载文件保留，告知用户剩余清单 |
| pdf-data 无 path（该专利无 PDF 数据） | 标记 `no_pdf` 记入报告 | 提示用户改用 Google Patents 版 skill 补下 |
| 签名 URL 过期（下载 403） | 重新调 pdf-data 取新 URL（有效期约 10 天） | 重取后仍 403 则标记 `download_failed` |
| 下载内容非 %PDF 头 / 超时 | 自动重试 3 次（间隔 2/4/6s） | 标记 `download_failed` 记入报告 |
| 同族中无 JP 成员 | 记入 `no_jp_family` | 汇总时显式报告用户（不可省略） |
| JP 同族存在但检索/PDF 失败 | 尝试下一个 JP 成员（最多 2 个） | 记入 `no_jp_family`（reason 注明同族号） |
| 对比文件本身是 JP | 无需修复 | 跳过同族查询（本身就是日文） |
| WO 原文为日文（日文 PCT） | PDF 首页假名检测；扫描件则看同族有无 JPWO 公表成员 | 判定为日文则跳过同族下载（本体即日文本）；判定失败保守走正常同族下载，宁多下不漏下 |

## 反例与黑名单（不要做的事）

| # | 不要做什么 | 后果 | 正确做法 |
|---|-----------|------|---------|
| 1 | 跳过用户确认直接下载 | API 按量计费，识别错误白扣费 | 先 `--dry-run` 列清单，用户确认后再下载 |
| 2 | 把 B2 授权公告当日文同族 | 授权公告非公开文本，内容篇幅不同 | JP 成员只取 kind 以 A 开头的公开文本 |
| 3 | 无间隔高频连续调 API | 触发限流、浪费配额 | 调用间隔 ≥0.8s，篇间 ≥1.5s |
| 4 | 把检索报告 A 类背景文献当对比文件 | A 类只是背景技术，答复不引用 | 只下载对比文件表格 + 正文引用的编号文献 |
| 5 | 对 JP 对比文件查日文同族 | 本身就是日文，浪费 3 次调用 | 国别 == JP 直接跳过同族查询 |
| 5b | 给原文是日文的 WO 下载日文同族 | WO 本体就是日文本，重复下载浪费调用 | 先 PDF 假名检测，扫描件则看同族有无 JPWO 公表；是日文 PCT 则跳过 |
| 6 | 手工猜测/拼接 patent_id | patent_id 是智慧芽内部 UUID，拼不出来 | 必须走 `PN: <公开号>` 检索获取 |
| 7 | 下载失败静默跳过 | 用户误以为下全了 | 记入 report 并在汇总显式提示 |
| 8 | 静默忽略非专利文献 | 表格里的论文/教科书被漏掉，用户不知情 | 判为非专利文献 → 不下载 + 列入 non_patent_refs + 汇总显式报告 |
| 9 | 公开号不标准化直接检索 | `US2020-227895` 等带横杠写法可能漏检 | 先 `normalize_pn` 去横杠空格再检索 |

## 注意事项

- **按量计费**：每次 search/family/pdf 调用都消耗套餐配额，务必先 dry-run 让用户确认再下载
- 非专利文献（期刊/书籍）无法识别下载，需人工处理
- 日文同族下载的是**公开文本**（A类），不是授权公告（B类）
- 依赖：`requests`、`pdfplumber`（PDF）、`python-docx`（docx）

# 🏢 OA 翻译校对模式（scope=oa，v3.0.0 新增）

> 本文件从 SKILL.md 拆出：OA 翻译校对模式（scope=oa 时读）。

## 🏢 OA 翻译校对模式（scope=oa，v3.0.0 新增）

> 校对**中文审查意见通知书（CNIPA）的中→日（主）/ 中→英（辅）译文**。主流程（脚本预扫描 → 双A独立视角 → B 交叉仲裁）不变，按下方差异表适配；核心新增 **Step OA-C：对比文件引用一致性核查**——审查员引用对比文件内容且该对比文件为日文或有日文同族时，核对译文引用内容与对比文件日文原文的术语与表述一致性。

### 适用判定

> **v4.2.0**：OA 模式仅支持 `zh>ja` 与 `zh>en`（中文通知书 → 日/英译文）。`zh>de` 未验证，`en>de` 不适用——
> 由 `langpairs.py --pair` 判定为 ✗ 时不要进 OA 流程。

- 原文 = 中文 OA 通知书（审查意见通知书 / 驳回决定，PDF 或 Word）
- 译文 = 该 OA 的日文/英文译文（通常由 `patent-oa-translation` 产出）
- 用户要求"校对 OA 译文 / 核对译文质量"
- ⚠️ 用户要求"**翻译** OA"→ 用 `patent-oa-translation`，不进本 skill（其 Do NOT use 中"校对译文质量"即指向本模式）

### 与主流程的差异总表

| 主流程 Step | OA 模式处理 | 说明 |
|------------|------------|------|
| Step -1 文件预检 | ✅ 不变 | 原文=中文OA，译文=日文/英译文 |
| Step 0 / 0.2 范围判断 | 🔁 替换 | scope=oa；Step 0.2 改为 OA 内容特征确认 |
| Step 0.1 模式选择 | ✅ 不变 | 完整模式 = A1_oa+A2_oa+AC（3路）；快速模式 = A2_oa+AC（2路） |
| Step 0.5 分割 spec/claims | ❌ 跳过 | OA 不分说明书/权利要求，整篇为单一文本（原文_oa.txt / 译文_oa.txt） |
| Step 1 术语表初始化 | 🔁 替换 | 见 OA-1（方向反转为中文→日文/英文） |
| Step 1.A 增强术语提取 | ❌ 跳过 | 脚本针对日文原文设计，OA 原文为中文不适用 |
| Step 1.5~1.7 预扫描 | 🔁 部分 | **先跑 `oa_numbering.py` 给原文/译文自动加【段落号】**（OA 文本无【00XX】段号，不加编号则预扫描脚本全部退化为空输出）；再以 `--scope spec` 跑 pre_scan / risk_segment_selector / count_term_occurrence / **deterministic_checks** / **align_sentences**（v3.2.0：句级对齐对中→日/英同样适用，推荐传 --terminology 提升锚点质量；权利要求引用检查自动跳过——OA 无权利要求编号体系，OA 引用的权利要求号属对比文件内容，由 AC 核查）；**v3.2.14**：`align_sentences.py` 同时产出 `_sentence_index_spec.csv`（OA 模式 scope=spec），供 Step 3a.5 句级核销；**detect_structure_risks.py 跳过**（13 类结构错误规则针对日→中方向，中→日不适用） |
| Step 1.8 briefing | 🔁 替换 | 只生成一次 `_briefing_oa.md`（输入用 numbered 版文本） |
| Step 2+3 A agent | 🔁 替换 | A1_oa（读全文）/ A2_oa（读 briefing），任务清单见 OA-3 |
| **Step OA-C 引用核查** | ➕ 新增 | 对比文件引用一致性核查（核心，见下） |
| Step 3a.5 src_text 验证 | 🔁 适配 | 必须用 **`verify_src_text_oa.py`**（子串级判定；**同时验证 trans_text**；v3.2.11 起通用化，`-w` 传 workspace 即可、原文/译文自动探测），不能用默认 `verify_src_text.py`；所有 agent（含 AC）issues JSON 的 scope 字段填 `spec` 以兼容脚本。产物 `_src_verify.json` 与主流程同名，B 阶段0 无需分模式读取。理由与两脚本分工见下方 ⚠️ 注 |
| Round 2 B 仲裁 | 🔁 适配 | 读 A 输出 + _briefing_oa.md + AC 输出，新增引用核查覆盖度校验 |
| **Round 2.5 C 抽样审计** | ✅ 适用 | 与 B 并行；sample_clean_paragraphs.py 对 原文_oa_numbered.txt 自动段落抽样（-s 传 numbered 版，-c 省略），C agent 独立复审估计漏检密度 |
| Step 4 交叉一致性 | ❌ 跳过 | OA 无 spec/claims 之分；术语交叉由 B【交叉术语对比】承担 |
| Step 5 报告 | 🔁 适配 | 新增`cited-consistency.md` |
| Step 6 自反馈 | ✅ 不变 | |
| Step 7 收尾 | ✅ 不变 | 四要素同样适用；交付物为 `{案号}-full-review.md`（含引用核查章节）与 `{案号}-revisions.md` |

### OA-1: 术语表初始化（OA 版）

OA 译文的两类术语分开处理，**方向与主流程相反（中文→日文/英文）**：

**A. 审查术语（固定译法，最高权威）**
- 中→日：读取 `~/.workbuddy/skills/patent-oa-translation/references/terminology-ja.md`（**属 patent-oa-translation 技能，不在本包**）（法条编号规则 + 审查术语 A~G 类 + H 章补充固定用语 ~414 条）
- 中→英：读取 `~/.workbuddy/skills/patent-oa-translation/references/terminology-en.md`
- ⚠️ **单一数据源原则：直接读取该路径，禁止复制到本 skill 目录**（防止双份数据源分叉）
- 校对时逐条核对译文中的审查术语是否按固定译法翻译，偏离 → A 级

**B. 技术术语（以本申请为基准）**
- 有本申请日文原文（或本申请中→日译文）→ 以其中的术语译法为准（发明名称、部件/步骤/材料名等）
- 无本申请参考 → 用 `scripts/extract_candidates_zh.py` 从 OA 中文原文提取技术术语候选（**v4.0.0 起新增中文支；不要走 `extract_candidates_ja.py`，该脚本针对日文原文**），LLM 并行通路配 `extract_candidates_llm.py --src-lang zh`，再按专利领域通用译法 + 全文一致原则确认
- 生成 `internal_terminology.md`（中文→日文方向），供预扫描脚本使用

### OA-2: 预扫描与 briefing

> ⚠️ **运行环境（2026-09-14 实证）**：预扫描脚本中 `count_term_occurrence.py` 使用了 `list[str] | None` 等 PEP 604 语法，**在 Python 3.9 下直接报 TypeError**。OA 模式跑预扫描请统一用 **Python ≥ 3.10**。
>
> ⚠️ **脚本可用性（2026-09-14 核实）**：SKILL.md 正文引用的 `scripts/verify_coverage.py`、`scripts/deterministic_checks.py` 在本机 skill 目录中**不存在**（v3.1.0 描述超前于脚本落地）。缺失时按以下方式降级，并在报告"执行摘要"中注明：`verify_coverage.py` → 由 B 阶段 0 人工校验各 agent 的 `coverage` 字段（total 是否等于原文段数、checked 是否为 all、items_executed 是否含必查项）；`deterministic_checks.py` → 由 A/B 用 grep 抽验数字/编号/附图标记/勾选状态。

**第 0 步（强制）：段落号自动编号**

OA 通知书原文/译文都**没有【00XX】段落号**，而预扫描三脚本与 briefing 的 spec 路径全部依赖【段落号】分割——不编号直接跑会退化为空输出（F14/F15 假触发，预扫描形同虚设）。

```bash
# 推荐：直接从 file1-parsed.json / file2-parsed.json 规范抽取并独立编号（禁止手写临时脚本合并行，防 X/Y/A 粘连）
python3 scripts/oa_numbering.py \
    --src-parsed out/file1-parsed.json --trans-parsed out/file2-parsed.json \
    -o out/
# （已有纯文本时也兼容 --src 原文_oa.txt --trans 译文_oa.txt）
# → 原文_oa.txt + 译文_oa.txt + 原文_oa_numbered.txt + 译文_oa_numbered.txt
```

> ⚠️ **OA 排版与红头免报原则（v4.8.4）**：OA 无原生【0001】段号，PDF 与 Word 的分行/分格/并段差异（如 `2.` 与正文同行、对比文件号与日期同行、审查员姓名与代码合写为 `審査官：XXX（代码）`）不属译文错误，**严禁报「分段错位 / 译者并段 / 译者移段」或要求译文添加临时编号【00XX】**；国知局通知书页眉红头与底部邮寄/电子申请格式提示（「国家知识产权局」「纸件申请，回函请寄…」「电子申请，应当通过…视为未提交」）涉外译文惯例不译，**不得判漏译**。

**第 1 步：三脚本预扫描（用 numbered 版，`--scope spec` 跑整篇）**

```bash
python3 scripts/pre_scan.py --src workspace/{案号}/原文_oa_numbered.txt \
    --trans workspace/{案号}/译文_oa_numbered.txt \
    --terminology internal_terminology.md \
    --multi references/多译文对照.csv --scope spec \
    -o workspace/{案号}/_pre_scan.csv
python3 scripts/risk_segment_selector.py --src workspace/{案号}/原文_oa_numbered.txt \
    --trans workspace/{案号}/译文_oa_numbered.txt \
    --terminology internal_terminology.md --scope spec \
    -o workspace/{案号}/_risk_segments.json
python3 scripts/count_term_occurrence.py --src workspace/{案号}/原文_oa_numbered.txt \
    --trans workspace/{案号}/译文_oa_numbered.txt \
    --terminology internal_terminology.md --scope spec \
    -o workspace/{案号}/_term_count_mismatch.csv
# v3.1.0：确定性数字检查（数字/日期/案号对账；OA 模式同样适用）
python3 scripts/deterministic_checks.py \
    --src workspace/{案号}/原文_oa_numbered.txt \
    --trans workspace/{案号}/译文_oa_numbered.txt \
    --scope spec -o workspace/{案号}/_deterministic_checks.csv
# v3.2.0：句级对齐缺口检测（中→日/英同样适用，推荐 --terminology）
# v3.2.14：同时产出 workspace/{案号}/_sentence_index_spec.csv（句索引，供 Step 3a.5 句级核销）
python3 scripts/align_sentences.py \
    --src workspace/{案号}/原文_oa_numbered.txt \
    --trans workspace/{案号}/译文_oa_numbered.txt \
    --scope spec --terminology internal_terminology.md \
    -o workspace/{案号}/_alignment_gaps.csv
# detect_structure_risks.py 跳过：13 类结构错误规则针对日→中方向，OA 原文为中文不适用

# briefing 只生成一次
python3 scripts/generate_briefing.py \
    --pre-scan workspace/{案号}/_pre_scan.csv \
    --term-count workspace/{案号}/_term_count_mismatch.csv \
    --risk-segments workspace/{案号}/_risk_segments.json \
    --src-spec workspace/{案号}/原文_oa_numbered.txt \
    --trans-spec workspace/{案号}/译文_oa_numbered.txt \
    --output-name _briefing_oa.md -o workspace/{案号}/
```

> ⚠️ 预扫描脚本的正则以【段落号】/日文句式为对象设计，对中文 OA 原文可能产生假阳性（如句式一致性误报）。处理方式：A/B 对预扫描项逐条核实后驳回假阳性，**不因可能假阳性而跳过预扫描**。
> ⚠️ 原文/译文段数不一致属正常（两种语言分段习惯不同），脚本按各自段号独立运行。

### OA-3: A agent 任务清单（A1_oa 读全文 / A2_oa 读 briefing）

上下文：A1_oa = 原文_oa_numbered.txt + 译文_oa_numbered.txt + {术语表} + terminology-ja.md（或 -en.md）；A2_oa = _briefing_oa.md + 同上术语表。

检测项目（OA 专属清单，替代主流程的 spec/claims 清单）：

| # | 检查项 | 判级 |
|:-:|--------|:----:|
| 1 | 漏译 / 错译（以中文标点分句为界逐句对照） | A |
| 2 | **审查术语固定译法**：偏离 terminology-ja.md / -en.md 固定译法 | A |
| 3 | **法条编号转换**：`专利法第X条第Y款` → `特許法第X条第Y項`（编号不变仅术语转换），错转 | A |
| 4 | **数字/日期/案号**：申请号、公开号、日期、页码、段落号错译 | A |
| 5 | **引用完整性**：对比文件引用段落有遗漏 | A |
| 6 | **编号层级**：驳回理由编号、子项编号（1. / （1）/ ①）错乱 | A |
| 7 | **文体**：日文 `である`体，`です・ます` 混入 | B |
| 8 | **长句拆分**：中文长句适度拆分，日文表达自然 | C |
| 9 | 技术术语与本申请译法一致、全文统一 | A/B |
| 10 | 原文缺陷（OA 中文本身笔误/矛盾 → source: original） | — |

**A_oa 同时提取对比文件引用清单**（供 Step OA-C 使用）：D编号、公开号、每处引用的位置（驳回理由编号 + 引用段落号[00XX] / 权利要求号 / 页码）。

**A_oa 句级核销（v3.2.14）**：同主流程——读 `_sentence_index_{scope}.csv` 的 `needs_review=1` 待办清单（OA 模式按 `--scope spec` 产出，见 OA-2），逐条独立判断后填入 `coverage.sentence_review`；未销号将被 `verify_coverage.py` 记为 `sentences_unreviewed`。**A1_oa 的例外规则同 A1_spec**：只读待办清单，不读脚本判定结论。

输出：`workspace/{案号}/agentA1_oa_issues.json`（A1_oa）/ `agentA2_oa_issues.json`（A2_oa）——**v3.2.10 起改用 OA 专用槽位**（不再复用主流程的 spec 槽，避免 OA 输出混入 spec 核销统计）；**scope 字段填 `spec`**、**paragraph 填自动段落号**（numbered 版段号，description 内注明所属驳回理由编号）以兼容 verify_src_text.py 与 build_review_data.py。

### Step OA-C: 对比文件引用一致性核查（核心新增）

> **原理**：OA 中文里审查员引用对比文件的内容（"对比文件1的[00XX]段公开了…"）本身是审查员对对比文件原文的**中文转述**。当对比文件为日文或有日文同族时，译文中这部分引用应**回溯到对比文件日文原文的术语与表述**，而非把审查员的中文再翻译一遍。本步骤做三方一致性核对。

**C1: 引用清单提取**

从 OA 原文提取（A_oa 已完成大部分），每条引用结构：

```
{
  "d_no": "D1",
  "pub_no": "JP2004313234A",            # 对比文件公开号
  "oa_location": "理由1-(1)",            # 引用出现在 OA 的哪一节
  "cited_position": "[0025]、[0026]",    # 引用的对比文件位置
  "cited_text_zh": "公开了…",            # OA 中文引用文字
  "trans_text": "…が開示されている"       # 译文中对应引用
}
```

**C2: 引用清单展示与自动获取（v3.0.0：不阻塞，无需用户确认）**

向用户展示引用清单（信息性汇报，**不暂停等待确认**），随后自动判定获取方式：

## 对比文件引用清单（自动获取中） → `references/cited-documents.md`（对比文件引用清单（OA 模式需要取对比文件时读））

## 对比文件引用一致性核查结果 → `references/cited-consistency.md`（对比文件引用一致性核查（OA 模式核查阶段读））


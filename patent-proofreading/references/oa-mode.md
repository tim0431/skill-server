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

> ⚠️ **运行环境（2026-09-14 实证）**：预扫描脚本中 `count_term_occurrence.py` 使用了 `list[str] | None` 等 PEP 604 语法，**在 Python 3.9 下直接报 TypeError**。OA 模式跑预扫描请统一用 **Python ≥ 3.10**（本机：`/Users/work/.workbuddy/binaries/python/versions/3.13.12/bin/python3`）。
>
> ⚠️ **脚本可用性（2026-09-14 核实）**：SKILL.md 正文引用的 `scripts/verify_coverage.py`、`scripts/deterministic_checks.py` 在本机 skill 目录中**不存在**（v3.1.0 描述超前于脚本落地）。缺失时按以下方式降级，并在报告"执行摘要"中注明：`verify_coverage.py` → 由 B 阶段 0 人工校验各 agent 的 `coverage` 字段（total 是否等于原文段数、checked 是否为 all、items_executed 是否含必查项）；`deterministic_checks.py` → 由 A/B 用 grep 抽验数字/编号/附图标记/勾选状态。

**第 0 步（强制）：段落号自动编号**

OA 通知书原文/译文都**没有【00XX】段落号**，而预扫描三脚本与 briefing 的 spec 路径全部依赖【段落号】分割——不编号直接跑会退化为空输出（F14/F15 假触发，预扫描形同虚设）。

```bash

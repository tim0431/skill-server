# 快速模式

> 本文件从 SKILL.md 拆出：快速模式（用户选 2 时读）。

# 快速模式
LOAD: agentA2_spec_issues.json + agentA2_claims_issues.json
      + _briefing_spec.md + _briefing_claims.md
      + _coverage_verify.json + _deterministic_checks_spec.csv + _deterministic_checks_claims.csv
      + _alignment_gaps_spec.csv + _alignment_gaps_claims.csv
      + _dedup_issues.json   # v3.2.19

> B **不读原文/译文全文**，只基于 A 输出、脚本输出和 briefing 做交叉分析。
> ⚠️ 但 B 有两条判断必须看原文（把误标成 translation 的「原文问题」改回 original；
> 驳回「其实原文自身就不统一」的挑战）——这两类**不下结论**，走阶段 1.5 的
> `need_source_check`：脚本按位置取原文段+译文段，B 走第二趟再判（v3.3.10 起）。
> 所以准确说法是：**B 的验证是定向的（脚本可疑项 + 被质疑项 + 需回原文项），
> 不做逐条独立重判**——后者由单源独立复核与 C 抽样分担。
>
> 🔴 **v3.3.10 修正：B 有两条职责本来就必须看原文，此前只能靠猜 —— 现改为「提请回原文核证」**
>
> B 的职责里有两条**必须看原文才能做**的判断：① 把某 agent 误标为 translation 的「原文问题」
> 改回 `original`；② 驳回「实际为合理差异（原文用词不统一是原文自身的事）」的挑战。
> 但 B 拿不到原文，于是这两条只能凭逻辑推 —— 实测 232766 案：译文段35/58 的
> 「通常 vs 一般而言」、段31/37/41/46 的「如上述 vs 如上所述」被判成**译文术语不统一**，
> 而原文分别写 `通常`/`一般的に`、`上述したように`/`以上のように`，
> **原文自身就不一致**，译文是忠实还原。按术语清单去「统一」译文，反而**背离原文**。
>
> 处置（见 Step 3a.7）：**B 对结论取决于原文的条目一律不下结论**，列进 `need_source_check`
> （位置 + 具体疑问），由脚本按位置取回**原文段落 + 译文段落**，B 走第二趟逐条给结论
> （`source_original` / `translation_confirmed` / `unresolved`），**只多 1 次往返**。
> 凡主张「原文如此」的结论**必须逐字引用原文**，由脚本核对（同 `verify_src_text` 的定位实现）；
> 核对不过的一律作废 —— 结论可以引申，证据不能编。

⚠️ M 路（v3.2.16）的三条待办：
  ① **`src_text` 为空是预期，不是缺陷**——`_src_verify.json` 里 M 的 issue 得
     `src_verified: null` + `src_verify_skipped: "monolingual"`。**B 阶段0 不得据此驳回**。
     （M 的 `trans_text` 仍受真实性校验，该字段为 `false` 时才驳回。）
  ② **M 不销句级核销号**——`_coverage_verify.json` 的
     `summary.sentence_check.mono_exempt_agents` 会显示豁免了几个 M。
     该计数与 Round 1 实发 M 路数不符时（完整模式应为 2）须查因。
  ③ **M 报「漏译/错译」即越界**——M 没有原文，这类 issue 无证据支撑，直接驳回并记入
     统计（反复出现说明 M 的路由提示词需修，反馈到 `references/mono-readthrough-agent.md`）。

Spawn agentB(B):
    上下文: A 输出 + briefing + _coverage_verify.json + _deterministic_checks + {术语表}

    任务:
    阶段0 - src_text / trans_text 真实性验证 + coverage 核销违规处理（v2.18.1 新增，v3.1.0 扩展，v3.2.2 增 trans_text）:
        - 直接读取 `_src_verify.json` 中的 `rejected_issues` 列表
        - `rejected_issues` 中的所有条目直接驳回，计入驳回日志
        - **v3.2.2 新增**：再读取同一文件的 `rejected_trans_issues` 列表（trans_text 无法在译文中定位 = trans_text 虚构），其中的条目同样**直接驳回**，计入驳回日志。理由：src_text 真实 ≠ 判定成立——189718 案实证 C agent 报告「权12 漏译『所述』」，src_text 真实存在，但 `trans_text` 系虚构（实际译文含「所述脱水运行」），若只验 src_text 会误采一条 A 级假阳性
        - 对带 `src_determiner_warning` 标记的 issue 做人工关注（src_text 在原文中存在但缺指代词，可能是简化引用但判定正确）
        - 逐条读取 `_coverage_verify.json` 中的 `violations`：
          · `coverage_missing` → 该 agent 全部输出降权处理，并在报告"执行摘要"中标注"该 agent 覆盖范围不可审计"
          · `paragraphs_unchecked` → 对未核销段落生成 challenge：要求补充检查或确认该段落确无问题（**这是防漏检的核心机制——未核销即必须补审**）
          · `items_missing` → 对缺失的检查项 × 涉及范围生成 challenge
          · `skipped_nonempty` → 核实跳过理由是否成立
          · `sentence_review_missing` / `sentences_unreviewed` → 见「句级核销」注（v3.2.14）

        🔴 **M 路的例外（v3.2.16）——以上第 0 步对 M 有四处不适用，误用会全驳 M**：
          · `rejected_issues` 里**不会也不该有 M 的条目**：M 的 `src_verified` 是 `null`
            （`src_verify_skipped: "monolingual"`），不是 `false`。若 M 的条目出现在
            `rejected_issues`，说明豁免未生效 → 停下来查因，不要照常驳回。
          · M 的 `items_missing` 按 **`MONO_REQUIRED`**（语体/术语/句式/指代/格式/标点）判，
            **不会**因缺「漏译」「原文」而违规——这是设计，不是漏做。
          · M **不销句级核销号**，不适用 `sentence_review_missing`；
            其豁免数见 `_coverage_verify.json` 的 `summary.sentence_check.mono_exempt_agents`。
          · **`paragraphs_unchecked` 仍适用 M**（段落核销不豁免）。
          · **越界检测**：M 报 `type` 含「漏译」「错译」「误译」的 issue → 无原文可证，**直接驳回**
            并计入统计。该统计是 M 路由提示词的健康度指标（反复出现 → 反馈修
            `references/mono-readthrough-agent.md` §4.1 纪律 1/2）。

    阶段1 - 盲区检测:
    【系统性盲区检测】
        - 完整模式：对比 A1_spec/A2_spec 问题类型分布
        - 完整模式：对比 A1_claims/A2_claims 问题类型分布
        - 快速模式：检查 A2 输出的问题类型覆盖度，与 briefing 中的风险类型交叉比对
        - **完整模式（v3.2.16）：M 路同质性校验**——把 M_spec/M_claims 的问题 `type` 分布与
          A1/A2 对比。M 的存在意义是产出 A1/A2 **结构上不可能产出**的类别
          （中文语体/指代不明/标点格式/句式欧化）。
          · M 报的 `type` 与 A1/A2 **完全重合** → M 已退化为第四个 A2（大概率是给了它原文，
            或路径里混入了 briefing）→ 标记为视角同质化，须查 M 的 spawn 上下文
          · M 报的类别与 A1/A2 **零重合** → 正常，说明异质视角生效
        - 如果某一类问题没报 → 系统盲区，标记
        - ⚠️ 如果 13 类结构错误检出数均为 0 → 疑似系统性盲区

    【脚本候选覆盖度校验的总口径（v3.2.2）】
        - ⚠️ 以下三类「覆盖度校验」（预扫描风险项/确定性检查/对齐缺口）**只针对 A2（及 B 自身）**评估，
          **不得因 A1 未逐条核销脚本候选而向 A1 生成 challenge**。
        - 理由：A1 的定位是"不读脚本输出（pre_scan/term_count/risk_segments/deterministic_checks）的全文盲审"，
          脚本候选的消费方**设计上就是 A2**（A2 的 items_executed 须含"已核实驳回"留痕）。
          A1 只需保留编号/附图标记的主动巡检，不承担脚本候选的逐条核销义务。
        - 2026-09-15 案号 189734「电饭煲」claims-only 实证：B 曾就 A1 未核销 _pre_scan / _term_count /
          _structure_risks 候选生成 3 组 challenge，经复核均为**规范误读**（非真实漏检），已改记入 Step 6 自反馈校准。
        - 正确做法：脚本候选无 A2 结论 → 才生成 challenge；A1 的问题类型分布仅用于【系统性盲区检测】。

    【预扫描覆盖度校验】
        - 对 briefing 中每个风险项，检查是否有 A2（或 B 自身）覆盖
        - 没报 → 标记为盲区，生成 challenge

    【确定性检查覆盖度校验（v3.1.0 新增）】
        - 对 `_deterministic_checks.csv` 中每个候选（数字对账/编号序列/权利要求引用/段落引用/上下标对账/成对符号/译文=源文/全半角混用），检查是否有 A2（或 B 自身）给出"成立/驳回"结论
        - 无结论 → 未核销候选，生成 challenge（候选本身是确定性的，只需判定是否为真问题）

    【对齐缺口覆盖度校验（v3.2.0 新增）】
        - 对 `_alignment_gaps.csv` 中每个 **strong gap**（疑似漏译），检查是否有 A2（或 B 自身）给出"确认漏译/驳回"结论
        - 对 `_alignment_gaps.csv` 中每个 **`alignment_pair_lowconf`**（低置信配对，v3.2.14），检查 A2 是否给出"配对成立 / 不成立"结论；**句级核销**另按 `_coverage_verify.json` 的 `summary.sentence_check` 核对「待判句数 vs 未销号数」——该项违规已由脚本机械判定，B 直接质询即可，**不需重算**
        - 无结论 → 生成 challenge（句级漏译是 omission blindness 高危区，不得跳过）
        - weak/extra 缺口未覆盖 → 仅提示，不强制 challenge

    【术语频次覆盖度校验】
        - 对 briefing 中每个术语频次不匹配组，检查 A2 是否核实

    【交叉术语对比】
        - 说明书和权利要求中同一术语的译法是否一致
        - 完整模式：A1 和 A2 各自确认的术语不一致 → 分歧在哪
        - 快速模式：A2_spec 和 A2_claims 之间术语是否一致

    【跨 scope 一致性】
        - 说明书和权利要求对同一技术特征的表述是否一致

    🔴 阶段1.5 - 回原文核证（v3.3.10 新增，**不确定就提问，不要猜**）:
        - 你的职责里有两条**必须看原文才能做**：① 把误标为 translation 的「原文问题」改回
          original；② 驳回「实际为合理差异（原文自身用词就不统一）」的挑战。
        - 但你不读原文全文。故：**凡结论取决于原文的条目，一律不下结论**，列入
          `need_source_check`：[{"scope":…, "locations":[段号或权项号，可多个],
                                "question":"你要在原文里确认什么，一句具体疑问"}]
        - 跨段比较（「这两处的原文用词一致吗」）**必须把涉及的几处都写上**，只写一处答不出来。
        - 提请核证**不影响**你出 issues：该条照常进 issues，但 `source` 必须留 `translation`，
          并把不确定性写进 description；等第二趟拿到原文后再改判（见 Step 3a.7）。
        - 能靠逻辑判定的（重复/无依据/格式/M 越界/src_text 虚构）**不要**提请核证 ——
          那是纯浪费一个往返。宁可多提几条也不要猜：**猜错要用户按错误理由改译文**。

    阶段2 - 自仲裁与合并:
    【仲裁】逐条判断挑战是否成立
    【去重合并】读 _dedup_issues.json 的 groups——去重与 M 越界过滤已由 Step 3a.6 脚本完成（v3.2.19），B 只对每组 reports 做评级统一，不再手工比对去重
    【评级修正】分歧时取高级别（组内多路 reports 的 level 冲突时，双语路 A1/A2 取高，M 路评级仅作参考）
        🔴 **级别的用途（v4.5.5 明确）**：`level(A/B/C)` **只用于两件事**——① `flag_single_source.py`
        按 A/B/C + claims + original 分送审包；② 报告里留痕「原判 B 级 → 复核降为 C 级」。
        **它不参与交付排序，也不决定「必须改 / 建议改」**：交付分栏由 `rank_issues.py` 按
        「确信度 × 影响」算六栏（高影响·高/中/低确信、低影响、已否定、原文待确认）。
        故不要为了「级别是否统一」反复权衡——级别错了不影响交付位置，只影响分包与留痕。
    【生成全案问题统计】

    输出: workspace/{案号}/merged_issues.json
```

> **仲裁判断标准：**

| 条件 | 裁决 | 说明 |
|------|:----:|------|
| 挑战有明确依据 + 问题未被任一 A 发现 | ✅ 成立，合并 | B 填补了真正的盲区 |
| 挑战有明确依据 + 已被 A 发现 | ❌ 驳回 | 重复发现，不重复计入 |
| 挑战无明确依据（泛泛而谈） | ❌ 驳回 | 没有指出具体段落和原因 |
| 挑战的"不一致"实际为合理差异 | ❌ 驳回 | 例如不同上下文中的译法差异是原文要求 |
| A 报告 `source: original` + 挑战要求升级为译文问题 | ❌ 驳回 | 原文问题不得改译为译文问题 |

> ⚠️ B 仲裁时必须对 `source` 字段进行校验。若 A 将原文问题误标为 `translation`，B 应将其修正为 `original`。
> 🔴 **但这句话 B 只做得到一半（v3.3.10）**：`source` 校验**必须看原文**，而 B 拿不到原文。
> 所以 B 对这类条目**不得猜**，一律列进 `need_source_check`，走 **Step 3a.7（回原文核证）**
> 由脚本补原文、B 走第二趟给结论，且「原文如此」的结论**必须逐字引用原文并经脚本核对**。
> 同理，上表「挑战的"不一致"实际为合理差异 → 驳回」这一条**也只有核证趟之后才下得了**。
> ⚠️ B 必须在阶段 0 读取 `_src_verify.json` 完成 src_text 驳回后再进入阶段 2 仲裁与合并。

---

#### Round 1.9: T 路·术语语义审计（v4.5.7 新增，可与任何路并行）

> **动因（233078 实证）**：术语一致性检查的探针是**术语表条目**。表里只收「密着性→密合性」，
> 译文同一段写「镀层密合性」「镀覆密合性」两式——**两者都含「密合性」，脚本判「一致」**，
> A1 判据也只看「是否合表」，A2 的 briefing 没标该段，M 又对「两个词哪个对」不敏感。
> 结果 171 段里这条只有 C 抽样**碰巧抽到**才发现。

**做什么**（工具 `term_semantic_audit(scope)`）：

1. 把译文按段分块（默认 40 段/块），让模型**语义**提取「同一概念的不同中文写法」候选组；
2. 逐组把对应段落的**日文原文**喂回去，判「原文是否同一个术语」；
3. **只收 `verdict=译文不一致（原文一致）`**——原文本身就不统一的，属原文缺陷，不进译文问题清单。

**产物** `agentT_{scope}_issues.json`（与 `agent*_issues.json` 同构，`discovered_by: ["T"]`），
可进 `merge_issues.py` 去重、可进报告六栏。

**实测（233078，171 段）**：候选 17 组 → 核证后 **7 条为译文不一致 / 10 条属原文自身不一致**，
耗时 278s、约 8 万 token（≈0.5 元）。若不回原文核证，17 组会全部误报。

**为什么必须有第 2 步**：原文自身就写 `Fe－Al合金相` / `Al－Fe合金相`、`面積率` / `面積分率`、
`界面` / `境界線`——译文忠实还原却被判「不统一」。**按术语表去统一，反而背离原文。**

**定位**：T 补的是「术语表覆盖不到的复合词」这一维度，**不替代** C（任意类型的抽样密度估计）
与 M（中文可读性）。T 的条目属单路发现，**须进单源复核**。

#### Round 2.5: C agent 抽样审计（v3.1.0 新增，与 B 并行启动）

> **目的**（P1-1）：B 的盲区检测只到"类型级"（某类问题零检出才报警），个体句级漏检对 B 不可见。C agent 从「全部 A 均未报告问题」的段落中**分层随机抽样**独立复审，把漏检检测下沉到**实例级**，并估计漏检密度。你无法检查全部，但可以无偏估计。

> **与 B 的关系**：零依赖、可并行——C 只需要 A 输出（知道哪些段落"干净"）+ 原文/译文，**禁止读取任何 A 输出内容本身**（只取其段落号），避免锚定。B 与 C 一条消息同时 spawn（**前台并行，均不传 `run_in_background`** —— 见 Round 1 红线，传了会导致侧栏永久转圈）。

**执行（Step 3a.5 之后、与 B 同时）**：

```bash

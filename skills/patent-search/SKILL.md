---
name: patent-search
version: 1.2.3
updated: 2026-10-06
description: 专利现有技术检索（查新/无效/FTO）六段流水线技能。把审查员的查新思维显性化为「场景识别→特征拆解→三语词扩展→四必跑+三备选多策略检索→试检+召回探针+块检索渐进+同族反查→分层精读→输出对比文件清单」的可执行工作流。只做检索，止于输出对比文件清单，不画 claim chart、不做新颖性/创造性判断（那是 patent-office-action 的职责）。当用户要求专利查新、现有技术检索、新颖性检索、创造性检索、FTO检索、无效检索、权利要求查新、对比文件检索时激活。基于 patsnap-search 主检索 + patent-proofreading 术语库词扩展校验 + patent-office-action 特征拆解逻辑，分步确认式交互，输出可复现的审计日志与对比文件清单。v1.0.0 新增反幻觉来源纪律（只引用工具返回+[VERIFY]）、日期纪律（四日期按场景选基准）、seed 锚定前置 S0、三计数审计。v1.0.1 修复规则与示例脱节：S3 示例统一 TACD_ALL+route 字段、S0 增 cutoff_date 承载截止日硬约束、S5/S6 schema 四日期结构化、块判定规则区分主题块与通用词宽松块、S1 多权项处理、S6 Markdown 交付模板。v1.1.0 脚本化反幻觉：新增 4 个确定性脚本（build_queries 检索式组装 / run_strategies 试检探针审计 / verify_docs 公开号核实+四日期 / family_expand 同族展开），检索式拼接、命中计数、公开号与日期、同族成员全部由脚本产出，LLM 只做结构化输入与相关性判断。v1.2.1 S6 交付规则升级：对比文件清单数量下限 10 件（X/Y 不足时放宽补检用 A 类补足，仍不足禁止硬凑、显性标注召回不足），排序改为相似度降序（X/Y/A 降为标注列）。v1.2.2 X/Y 等引用类型标注纠偏（对齐《专利审查指南》第二部分第七章 12「检索报告」原文）：R 补「在申请日向专利局提交的」时点要件；P 明确为「时间关系」符号、**必须附带 X/Y/E/A 写作 P,X**，并补「会导致需要核实该申请优先权的文件」；E 明确为「单独影响新颖性的抵触申请」；T/L 按指南原表述改写；新增 O（非书面公开）与 D（申请中引用）两类；删除「强/弱/无关 → X/Y/A」的相关强度刻度映射，确立「一篇文献标 X/Y 必须绑定权利要求号（relevant_claims）」、Y 为成对/成组类别（同一权利要求下至少两篇 Y）、一篇可同标 X,Y 三条纪律。
metadata:
  emoji: 🔍
  category: 专利检索
---

## v1.2.3 门户执行纪律（优先于下文「逐次确认 / 先向用户说明 / 需批准」等表述）

1. **不逐次确认**：门户任务内的智慧芽调用（`patsnap_call`，以及 `run_checked_script` 的 build_queries / run_strategies / verify_docs / family_expand）无需用户确认或批准，直接执行；报告写明调用次数。只有检索主题、截止日等材料缺失时可暂停询问一次。
2. **IPC 反向校准必做（S1）**：build_queries 输出 `ipc_calibration`，run_strategies 逐组取 top20 题录写入 strategy-audit.json 的 `ipc_calibration`。LLM 逐组判定「吻合 / 不吻合」，不吻合则换相邻组或上位组后重跑 build_queries + run_strategies；报告列出每组校准结论。
3. **同族反查必做（路6）**：verify_docs 之后，对相关度最高的 3–5 件（X/Y 候选优先）逐件 `run_checked_script family_expand`，判定新成员（尤其 JP/US/EP）是否补充特征，必要时反向补一条检索路。
4. **引文路改为后向引文（路3）**：verify_docs 的每件结果带 `cited_patents`（著录 reference_cited）。取前 5 件候选的后向引文去重，用 verify_docs 核实后纳入 S5 筛选。前向引文（被引）当前套餐不可用，报告中注明这一项即可。
5. **全文精读必做（S5）**：对排序前 5 件（且至少覆盖全部 X/Y 候选）用 `patsnap_call description`（必要时 claims）读说明书全文，`read_level` 标 `fulltext` 后再定 X/Y/A；未读全文的不得标 X。
6. **块检索不因单条失败中止**：run_strategies 对单条检索自动重试 2 次（10s / 30s），仍失败记 `error` 并继续其余块与组合；报告列出失败的组合。
7. **「明确未完成」只列确因权限或材料缺失无法执行的项**（如前向引文、申请人未提供），不得把上述必做步骤留作「建议下一步」。

# 专利现有技术检索（Patent Search）

## 案件记忆与个人偏好（门户）

> 仅在专利工作门户执行、且可用工具含 `remember` 时适用；本地或其他环境运行时忽略本节。

- 系统提示中的【本案记忆】【个人偏好记忆】是以往任务的沉淀，只作参考；与本次材料或用户本次明示要求冲突时以本次为准，不得当作本次事实直接抄录。
- 写入条件、格式和不写的内容以系统提示中的【记忆写入规则】为准；本节只列本技能可记的内容。任务收尾、输出最终结果前检查一次，有符合的结论才调用 `remember`，一次一个结论：
  - `scope="case"`（本案，同案号的后续任务可见）：用户确认的技术特征拆解与检索要点、验证有效的检索式与分类号、已确认排除的文献及理由；
  - `scope="user"`（本人，跨案件生效）：惯用数据源、检索范围与输出格式偏好。
- 例：`remember("<案号>：D3 公开日晚于优先权日，已排除", scope="case", kind="决定", source="用户确认")`
- 返回 `no case id` 表示本任务未填案号：本案级结论改在最终结果中提示用户补填案号，个人偏好仍可用 `scope="user"`；不要反复重试。

## 1. 概述

把「审查员查新」这件事拆成**六段结构化流水线**，每一步输入/输出都是 JSON，可逐步确认、可回退、可复现。

v0.2.0 相对 v0.1.0 的三处核心升级（均为召回率杠杆）：

1. **词扩展三语化**：中 / 英 / 日三语并行，每语含同义 / 近义 / 下位词，补齐 v0.1.0 缺失的日文维度（覆盖 JP 局）。
2. **四路 → 五路检索**：新增「申请人 / 发明人」路，分类路补 CPC + 日本 FI / F-Term，引文路补前向 / 后向 / 二级引文 + 种子反查。
3. **召回探针闭环**：试检阶段强制用已知强对比文件反向验证策略是否命中，未命中即反向拆解补策略，把「漏检」从无感变成可感知。

v0.3.0 相对 v0.2.0 的三处升级（源自 CNIPA 实用新型评价报告真实检索式的逆向）：

1. **词型补全**：每语新增「上位词 hypernym」维度（如"婴儿车/童车"的上位"推车"），并把「纯效果词」与「功能特征词」区分开——后者（联动/锁止/滑动）是发明点，**要进检索式**。
2. **英文截词规划**：S2 对英文动词/可变形词系统化规划截词（fold→fold+，lock→lock+，对应 PatSnap `--stemming 1` 或通配符 `*`）。
3. **非专利文献（NPL）路**：S3 新增可选 NPL 检索（期刊/万方/超星/百度学术/Google Scholar），覆盖方法类、材料类、标准类现有技术。

v0.4.0 相对 v0.3.0 的三处升级（源自专业查新检索报告逆向，核心是**邻近算符**）：

1. **邻近算符（位置连接符）**：S3 检索式强制用 PatSnap `$Wn`（n 词内无序）/ `$PREn`（n 词内有序）/ `$SEN`（同句）/ `$PARA`（同段）控制词的位置关系，替代纯 AND（两个词全文各出现一次就命中）。这是「查准」的核心，能直接解决命中十几万的噪音问题。
2. **检索要素表**：S1+S2 整合为「检索要素表」（技术分解 → 要素 → 中英关键词 + 分类号），对齐深圳大学/CNIPA 报告的标准格式。
3. **X/Y/A 文献分类**：S5/S6 的结果标注从 strong/weak 升级为专利查新标准 X/Y/A/E/R/P 引用类型。

v0.5.0 相对 v0.4.0 的三处升级（源自对智慧芽 Hiro 工作流逆向 + API 权限实测，核心是**承认权限边界 + 用同族补召回**）：

1. **五路 → 六路**：新增「同族反查」路（P014 `family`，2026-09-04 实测可用）。当 seed 或高相关文献的关键词路/分类路未命中时，先取同族判断是否「别国文本不同措辞」导致漏检，再用同族关键词补路重跑——这是在 PatSnap 语义(P008)/引文(CITECITEDBY)均因套餐无权限的约束下，唯一可落地的横向召回增量。
2. **块检索 + 渐进式升级为独立机制（§5.0，对齐 Hiro）**：把「分块渐进」从 S4 注释升级为贯穿 S3→S4 的独立规范章节——定义块拆分原则（主题块/特征块/限定块）、单块 count、渐进收敛（主题+1特征→主题+2特征→全 AND）、判定规则（drift/错杀/过宽）与组合档输出。当全 AND 被通用词（如气流通路/通孔）带偏命中无关方向时，主动给出组合档（B1 AND B2 / B1 AND B3），避免盲目全 AND 导致的查准崩坏。
3. **块检索字段 + 固定迭代步骤（§5.0 扩展，实测认证）**：新增 `TACD_ALL`（说明书全文，命中翻4倍）、AI_SUM 字段（`PROBLEM_SUM`/`METHOD_SUM`/`BENEFIT_SUM`，发明点敏感，替代 P008 语义）、并固化 Hiro 的**四轮固定步骤**（R1 双通道基础构建 → R2 迭代调式 → R3 同族+引证扩展 → R4 收敛输出）。修正 `TACD` 字段描述（不含说明书全文）。
4. **权限诚实标注**：把 `sem_1`（语义，改用 AI_SUM 字段替代）与 `cit_1`（引文，仍降级走 Google Patents）策略显式标为 `degraded`，注明当前套餐字段不可用及兜底路径，并在审计日志强制记录——避免 skill 假装跑了这两路。
5. **代做清单（§9.6）**：新增「待办/代做清单」，收录当前套餐实现不了、但技术上可行的优化项，按「权限升级 / 数据源补齐 / 环境对齐 / 人工决策」四类归档，每条标注实测卡点 + 解锁前置条件，供未来逐条兑现并更新数据源状态。

v1.0.0 相对 v0.5.0 的升级（源自三个高评价开源 skill 原文逐条对比：alirezarezvani/patent 25.5k★、RobThePCGuy/prior-art-search 178★、ARIS/prior-art-search 15.7k★，对比报告见当日会话 workspace/reports/）：

1. **反幻觉来源纪律（核心原则 #9）**：S5/S6 输出的每个公开号必须来自本次检索工具返回；LLM 记忆命中的文献只能作为线索进入 S3 策略构建，不得直接进入结果清单；无法经工具二次核实的标 `[VERIFY]`（反例 #17）。
2. **日期纪律（§5.1）**：每个命中区分 filing/priority/publication/grant 四日期，按场景选法律相关日期（查新→priority、无效→目标专利优先权日截止线、FTO→grant+仅活跃专利）；失效专利仍计入新颖性现有技术（反例 #18）。
3. **seed 锚定前置到 S0**：S0 必问「手头是否已有相关对比文件」，已知 seed 第一轮即进引文路/同族路双向展开，不必等 S4 召回探针。
4. **P1 工程纪律**：审计三计数（queries_sent/hits_shown/docs_cited 入 S6 审计日志）、`risk_mode: strict|signal` 场景参数、工具调用速率/重试纪律（§4.2）、landscape 场景可选时间线分析（S4）。
5. **一致性修复**：快速开始 S5 标注口径（强/弱/无关 → X/Y/A，⚠️ **该映射已于 v1.2.2 废止**，见反例 #20——X/Y/A 是法定内容相关程度符号，不是相关强度刻度）、§5.5 残缺表格行修复、恢复「## 10. 快速开始」标题。

v1.0.1 相对 v1.0.0 的修复（规则与示例/schema 脱节，执行时会照抄示例导致规则被架空）：

1. **S3 示例统一 `TACD_ALL:`**（原示例全是 `TACD:`，与 §5.0「关键词块一律 TACD_ALL」直接冲突）+ 策略加 `route` 字段（1-7 路标号，供 S6 审计六路覆盖）。
2. **S0 schema 增 `cutoff_date`**：承载 §5.1 的截止日规则——无效=目标专利优先权日（必填），S3 每条策略必须追加 `PBD:[19000101 TO <cutoff_date>]` 硬约束，不得只在文字声明。
3. **S5/S6 schema 四日期结构化**：`dates:{priority,filing,publication,grant}` 四键必填（无则 null），替换原单 `date` 字段。
4. **块判定规则澄清**：主题块 B1 天然巨大不适用宽松块判定；「宽松块」看语义通用性而非纯命中数，判不准时抽看 top 10 标题验证。
5. **S1 多权项处理**：查新以独权 1 拆解、无效逐独权分别跑 S1–S4、FTO 按独权分组。
6. **S6 增用户可读 Markdown 交付模板**（对比文件清单表 + [VERIFY] 单列 + 检索审计）。
7. **§2 补 landscape / due_diligence 触发语**（S0 场景枚举原有但触发语缺失）。

v1.1.0 相对 v1.0.1 的升级（**脚本化反幻觉**：把易幻觉环节从 prompt 交给确定性脚本）：

1. **`scripts/build_queries.py`（S3）**：检索式拼接确定性组装——TACD_ALL、OR 组括号、邻近算符、PBD 截止约束全部由脚本生成，LLM 只产出结构化输入 JSON，禁止手写检索式。
2. **`scripts/run_strategies.py`（S4）**：试检 count + 召回探针 + 块检索渐进由脚本执行，审计三计数（queries_sent/hits_shown）真实记账，带速率纪律与失败熔断。
3. **`scripts/verify_docs.py`（S5/S6）**：公开号批量存在性核实 + bibliography 提取四日期 + 截止日关系判定（prior_art/E_suspect/after_cutoff），查无此号的自动进 `[VERIFY]` 单列——幻觉文献号在脚本层被拦截。
4. **`scripts/family_expand.py`（第六路）**：同族成员由 P014 机械展开 + 成员标题/日期批量取数，LLM 不得凭记忆列同族。
5. 新增核心原则 #10「脚本优先」与反例 #19。

v1.1.1 相对 v1.1.0 的升级（**P008 语义检索实测开通**，2026-09-07）：

1. **语义路 sem_1 从 `degraded` 恢复为可执行**：P008 `/search/patent/semantic-search-patent/v2` 实测可用——此前 67200004 无权限记录作废。关键坑：必填参数是 `text`（技术描述段，建议 ≥200 字）而非 `query_text`，用错参数名返回 `68300004 请求参数异常`，易被误判为无权限。
2. **脚本链路同步接通**：`patsnap.py` 新增 `semantic` 命令；`patsnap_common.py` 新增 `semantic_search()`；`run_strategies.py` 支持 `semantic` 类型（query=技术描述文本，自动注入 `pbd_to=cutoff_date` 截止约束；语义路不支持布尔组合，不做 seed 探针与命中数判定）；`build_queries.py` 从输入 `semantic_text` 字段生成 sem_1。
3. **语义路定位调整**：P008 真语义为首选（整段权利要求/交底书直接检索，按相似度降序）；AI_SUM 字段（PROBLEM_SUM/METHOD_SUM）从「替代方案」降级为「补充精调手段」（§5.3 语义路一节重写）。
4. 代做清单 T1「真语义检索」兑现销项；引文路 cit_1（CITECITEDBY 无权限）仍 degraded 不变。

v1.1.2 相对 v1.1.1 的修复（**CN115842053A 权1 全流程实测发现**，2026-09-07）：

1. **召回探针 seed 预检（run_strategies.py）**：cutoff_date 生效时，先批量取 seed 公开日（1 次 API 调用），剔除公开日晚于截止日的 seed 并显式警告——此类 seed（典型为同族成员，公开日天然晚于本申请优先权日）探针必然失败，会产生误导性「未命中 seed」告警。同族不是现有技术，应走路 6 family_expand 而非召回探针。实测：JP2023045254A/US20230090527A1/DE102022206323A1 三枚同族 seed 被正确剔除并指路。
2. **测试确认的运行机制**：语义路（sem_1）全流程贯通且截止日过滤正确（top10 全部早于 cutoff）；cls_cpc（H10D62/127）命中技术邻域精准（trench-gate IGBT 等）；块渐进能正确定位宽松块（「通过/延伸到」类通用词 1.25 亿命中 → R2 换 trench 专词后组合从 20.6 万降到 9.5 万）；verify_docs 8/9 核实 prior_art + 假号拦截仅 2 次调用。
3. **使用注意（S0/S4 衔接）**：known_seeds 只放「截止日前公开的真现有技术」；同族成员从 S0 起就直接交 family_expand（路6），不进 seeds。

v1.2.0 相对 v1.1.2 的升级（**检索路优先级重排：必跑四路 + 备选三路**，2026-09-09）：

1. **「六路并行」→「必跑四路 + 备选三路」**：必跑——关键词(route1) / 分类(route2) / 语义(route5) / 申请人·发明人(route4)，每次检索必须全部构建并试检；备选——引文(route3) / 同族反查(route6) / NPL(route7)，有 seed 或场景需要才启动，未跑须在 S6 审计注明原因。
2. **核心原则 #3 重写**：从「六路并行」改为「必跑四路 + 备选三路」，明确必跑缺失=执行错误、备选未跑=允许但须注明。
3. **S3 route 字段 + 六路列表**：标注必跑(1/2/4/5)与备选(3/6/7)，S6 审计按此核对。
4. **反例 #1 同步更新**：漏检后果与正确做法对齐「必跑四路」口径。

```
S0 场景识别 → S1 特征拆解 → S2 三语词扩展 → S3 四必跑+三备选多策略构建 → S4 试检+召回探针+块检索渐进+同族反查 → S5 分层精读 → S6 输出对比文件清单
```

> **本 skill 的边界：只做检索。** 从 S0 一路跑到「输出对比文件清单」为止。不画 claim chart、不做新颖性/创造性判断、不写意见陈述书——那些是 `patent-office-action` 的职责。检索结果（对比文件清单 + 检索式 + 审计日志）交回给用户后即结束。

## 2. 何时使用

- 用户要求「查新 / 现有技术检索 / 新颖性检索 / 创造性检索」
- 用户给出权利要求或技术交底书，要求找对比文件
- 用户要求「FTO 检索 / 自由实施分析」「无效检索 / 无效证据查找」
- 用户要求「权利要求查新 / 专利质检」
- 用户要求「技术全景 / 专利布局分析 / landscape」（走 S0 landscape 场景，risk_mode=signal，可选时间线分析）
- 用户要求「并购尽调 / 尽职调查中的专利核查」（走 S0 due_diligence 场景）

## 3. 核心原则（必须遵守）

1. **先定场景再检索**。不同场景走不同召回/准确偏好，禁止未确认用途就盲目检索。
2. **词扩展三语 + 分类号缺一不可**。「功能特征词 + 效果词」「IPC/CPC/FI/F-Term」「日文词」是审查员思维里最有价值、通用工具最常漏的三列。
3. **必跑四路 + 备选三路，不单跑关键词**。必跑：关键词 + 分类 + 语义 + 申请人/发明人（每次检索必须全部构建并试检）；备选：引文 + 同族反查 + NPL（有 seed / 场景需要才启动，未跑须在 S6 审计注明原因）。
4. **块检索 + 渐进式，不跑一条长 AND**。关键词路必须拆块（主题块 + 特征块 + 限定块），每块独立 count，渐进收敛（详见 §5.0）。禁止用一条冗长 AND 硬撞（反例 #16）。
5. **先 count 后精读**。试检阶段只取命中数，避免一次灌爆上下文。
6. **召回探针强制**。手头有已知强对比文件时，S4 必须用它反向验证策略，禁止只 count 就交差。
7. **分步确认 + 可回退**。每步产出草案 → 用户增删确认 → 再进下一步；任一步可返回修改。
8. **可复现**。保留完整检索式、数据库来源、时间戳，凭审计日志能重建检索结果。
9. **来源可核实（反幻觉，v1.0.0）**。S5/S6 输出的每个公开号/文献必须来自本次检索工具（PatSnap/Espacenet/Google Patents/NPL）的返回结果；LLM 训练记忆命中的文献**只能作为线索**进入 S3 策略构建（补充关键词/分类号/申请人），**不得直接进入结果清单**；无法经工具二次核实存在的文献标 `[VERIFY]` 并单独列出，不计入统计。
10. **脚本优先（Script-First，v1.1.0）**。凡是「确定性操作」必须走脚本而非 LLM 手工：检索式拼接 → `build_queries.py`；试检计数/召回探针/审计记账 → `run_strategies.py`；公开号存在性 + 四日期 + 截止日判定 → `verify_docs.py`；同族成员展开 → `family_expand.py`。LLM 的职责收敛为：特征拆解、词扩展、相关性判断、向脚本提供结构化输入。脚本的用法与纪律见 §4.3。
11. **引用类型标注纪律（v1.2.2）**。X/Y/A/R/P/E/T/L 是《专利审查指南》第二部分第七章 12「检索报告」的**法定符号，不是相关强度刻度**——禁止再把「强/弱/无关」直接映射成 X/Y/A。X/Y 是「**文件—权利要求**」的关系：每一条标注必须绑定 `relevant_claims`（涉及哪几项权利要求），并写明 `basis`（该文献公开了哪些特征、区别点是什么）。**禁止**把"特征覆盖多"直接等同于 X；**禁止**给单篇文献标 Y 而不同时给出配对文献。详见 S5「引用类型」一节。

### 3.1 反例与黑名单（不要做的事）

以下反模式一旦命中即视为执行错误，必须回退重做：

| # | 🔴 反模式 | 为什么错 | 正确做法 |
|---|---|---|---|
| 1 | 只跑关键词就交差 | 漏掉分类号/语义/申请人带来的增量现有技术 | 必跑四路必须全部构建并试检（S3） |
| 2 | 命中 200+ 还硬读全文 | 上下文爆掉，检索质量崩 | S4 先 count，>200 收窄、<20 放宽，锁定 20–200 再精读 |
| 3 | 把「纯效果词」当核心词 AND 检索 | 纯效果词（如"提升精度""减少磨损"）进检索式会命中大量无关专利 | 纯效果词只用于 S2 扩展 + S6 对比，不单独作 AND 约束；但「功能特征词」（如"联动""锁止""滑动"，描述部件如何动作/配合）是发明点，**必须进检索式** |
| 4 | 分类号只信 LLM 初判不校准 | LLM 猜的 IPC 常错，直接检索必漏检/误检 | IPC/CPC 必须经检索库反向验证 + 上下位展开（S1/S2） |
| 5 | 跳过场景识别直接检索 | 查新/FTO/无效偏好不同，混用要么漏检要么噪音爆炸 | S0 强制先定场景，再定召回/准确偏好 |
| 6 | 同义/近义/下位词全靠 LLM 编 | 纯 LLM 生成不稳定、易幻觉 | 先查术语库锚点，LLM 补全后二次校验（S2） |
| 7 | 强相关文档只标"相关"不标命中特征 | 后续无法判断为什么相关、无法筛选排序 | S5 精读时标注命中特征 ID（matched_features），作相关度排序依据 |
| 8 | 不留检索式与审计日志 | 结果不可复现、无法追溯 | S6 保留完整 query + 数据库 + 时间戳 |
| 9 | 只检索中文，漏掉日文/英文 | 漏掉 JP/US/EP 现有技术 | S2 三语（zh/en/ja）词表必须生成，日文补 FI/F-Term |
| 10 | 手头有已知对比文件却不做种子反查 | 放弃最强的召回入口，漏检无感知 | S4 召回探针：seed 未命中即反向拆解补策略 |
| 11 | 无效/FTO 检索不查申请人/发明人 | 漏掉竞争对手核心专利 | S3 第五路：AN/IN 检索（竞争对手+关键发明人） |
| 12 | 分类号只到 IPC 大组不展开 | 漏掉小组/点组/CPC/日本分类带来的高相关专利 | S2 分类号上下位展开 + CPC + FI/F-Term |
| 13 | 英文词不做截词规划 | 漏掉 fold/folding/folded 等词形变体，英文召回有缺口 | S2 英文词扩展时对动词/可变形词规划截词（PatSnap `--stemming 1` 或通配符 `*`） |
| 14 | 只检索专利，漏掉非专利文献 | 方法类/材料类/标准漏掉期刊论文、教科书、行业标准等现有技术 | S3 加「非专利文献」可选路（期刊/万方/超星/百度学术/Google Scholar） |
| 15 | 只用纯 AND，不用邻近算符 | 两词全文各出现一次就命中，噪音爆炸（命中十几万） | S3 关键词档必须加 `$PREn`/`$Wn` 邻近式，锁定功能特征词与主题词的位置关系 |
| 16 | 一条长 AND 式硬撞，不做块拆解 | 某块过宽（通用词）会把全 AND 带偏到无关方向，且无法定位哪块错 | S3 拆成 3–5 个独立块（§5.0），每块单独 count、渐进收敛、出组合档 |
| 17 | 凭 LLM 记忆输出专利号/文献 | 幻觉文献号摧毁检索可信度（法律场景致命） | 只引用工具返回；记忆命中作线索进 S3；无法核实标 `[VERIFY]`（原则 #9） |
| 18 | 混淆申请日/优先权日/公开日/授权日 | E/P 类文献判错、无效检索截止线定错、FTO 误排或误纳失效专利 | 日期纪律（§5.1）：四日期区分，按场景选法律相关日期 |
| 19 | LLM 手写检索式 / 手填公开号与日期 / 凭记忆列同族 | 检索式语法错（字段、括号、算符）、公开号与日期幻觉、同族成员编造——脚本能确定性完成的事交给 LLM 就是引入幻觉 | 脚本优先（原则 #10，§4.3）：build_queries / run_strategies / verify_docs / family_expand |
| 20 | 把 X/Y/A 当「相关强度刻度」用（像不像 / 覆盖多少特征 → 强标 X、弱标 Y、无关标 A） | X/Y 的法律含义是「**单独**影响该权利要求的新颖性或创造性」与「与其他 Y 类文件**组合**影响创造性」，与"覆盖多少特征"不是一回事。把"覆盖多"标成 X 会误导可行性结论；把 A 当"无关"垃圾桶会污染清单 | 按《审查指南》符号定义标注（S5）；**X 只在"该篇单独即可否定该权利要求"时使用**；不相关文献不入清单——A 是"反映权利要求部分技术特征或有关现有技术"的背景技术文件 |
| 21 | 给文献标 X/Y 却不写权利要求号、不做特征比对 | X/Y 是「文件—权利要求」关系（检索报告设有"相关部分涉及的权利要求"列）；不绑定权利要求号的标注无法复核，也无法判断是否成立 | 每条标注必带 `relevant_claims` + `basis`（公开了哪些特征 / 区别点是什么）；Y 必须成对（同一权利要求下至少两篇 Y 互相配对） |
| 22 | 声称「只做检索不判断」却擅自派 X | 本 skill 边界是不展开新颖性/创造性论证，而 X 的定义本身就是"单独影响新颖性或创造性"——无依据派 X 既越界又误导 | 检索阶段的类别为**预标注**：必须落到 `relevant_claims` + `basis`，并在 S6 显式声明「类别为检索阶段预判，最终认定以 claim chart / OA 答复为准」 |

## 4. 数据源与工具链

| 层 | 数据源 / 工具 | 用途 | 状态 |
|---|---|---|---|
| 主检索 | `patsnap-search`（P002 检索） | 关键词 / 分类 / 申请人 / 同族反查策略执行 | ✅ 可用（2026-09-04 实测已通） |
| 全文文本块 | PatSnap `TACD_ALL:` | 标题+摘要+权利要求+说明书全文（比 `TACD` 全，关键词块用此） | ✅ 可用（实测命中翻4倍） |
| AI 摘要块 | PatSnap `PROBLEM_SUM:` / `METHOD_SUM:` / `BENEFIT_SUM:` | 智慧芽 AI 分析的问题/方案/有益效果摘要（发明点敏感） | ✅ 可用（BENEFIT 过宽需慎用） |
| 语义检索 | PatSnap P008 | P008 全文语义检索（v2，`text` 参数） | ✅ 2026-09-07 实测已开通 |
| 同族 | PatSnap P014（`family`） | v0.5.0 第六路：种子/高相关文献取同族，横向扩展召回 | ✅ 可用（2026-09-04 实测已通） |
| 引文（后向） | PatSnap `CITECITEDBY:` / `reference_cited` | 引文网络 | ❌ 实测字段不可用（68300004）/ 返回 0 条，走 Google Patents 兜底 |
| 词扩展 | 术语库（见下路径，7,217 条日汉术语） | S2 同义/近义词校验锚点 | ✅ 可用（注意：此库是**翻译对照**，非技术同义词库） |
| 词扩展补强 | 技术同义词 / 上下位词源（CPC 描述文本、IPC 官方指南、WIPO） | S2 检索级词扩展（与翻译库解耦） | ✅ 按需接入 |
| 特征拆解 | `patent-office-action` | S1 特征拆解逻辑复用 | ✅ 可用 |
| 引文 | Google Patents cited-by / citing（免费公开） | 前向/后向/二级引文 | ✅ 可随时接 |
| 非专利文献 | 中国期刊网 / 万方 / 超星 / 百度学术 / Google Scholar | S3 NPL 可选路（方法类/材料类/标准类） | ✅ 按需接入 |
| 兜底全文 | Espacenet / Google Patents | 公开全文 + 引文数据兜底 | ✅ 可随时接 |
| **脚本层（v1.1.0）** | `scripts/build_queries.py` | S3 检索式确定性组装（TACD_ALL/邻近算符/PBD 约束；v1.1.1 起从 `semantic_text` 生成 sem_1） | ✅ 已实测 |
| 〃 | `scripts/run_strategies.py` | S4 试检 count + 召回探针 + 块渐进 + 审计三计数（v1.1.1 起支持 semantic 类型） | ✅ 已实测 |
| 〃 | `scripts/verify_docs.py` | S5/S6 公开号存在性核实 + 四日期 + 截止日判定 | ✅ 已实测（幻觉号拦截验证通过） |
| 〃 | `scripts/family_expand.py` | 第六路同族机械展开 + 成员标题/日期批量取数 | ✅ 已实测 |
| 〃 | `scripts/recall_test.py` | 召回率自测盲跑（seed + 检索式 → top N 命中率） | ✅ v0.2.0 |

**术语库实际路径（v0.2.0 修正）**：
- 主：`~/.workbuddy/skill-server/skills/patent-proofreading/references/术语库.csv`（7,217 条）与 `多译文对照.csv`
- 备：`~/Desktop/NTD/【AI相关】/patent-terminology-manager/references/术语库.csv`
- ⚠️ 旧版引用的 `~/.workbuddy/skills/patent-terminology-manager/...` 目录已不存在，禁止沿用。

> **数据源状态**：PatSnap API 已于 2026-09-04 实测打通（`67200005` 余额不足问题已解决）。
> - ✅ **`TACD_ALL`（说明书全文）** 与 **AI 摘要字段（`PROBLEM_SUM`/`METHOD_SUM`/`BENEFIT_SUM`）** 实测可用——这是块检索的关键字段，能捕回 `TACD` 漏检的说明书级/发明点级专利。
> - ✅ **P008 全文语义检索**（2026-09-07 实测已开通）：`POST /search/patent/semantic-search-patent/v2`，必填参数 `text`（技术描述段，建议 ≥200 字；**不是** `query_text`，用错返回 68300004 易误判为无权限），支持 `relevancy`/`apd_from/to`/`pbd_from/to`/`country` 过滤，按相似度降序最多返回 1000 条。
> - ❌ **引文字段（`CITECITEDBY:`/`reference_cited`）** 不可用（68300004/0 条），走 Google Patents 兜底。
> - ✅ **同族 P014 `family`** 可用，为 v0.5.0 新增第六路，兼作引证字段不可用时的替代。

### 4.1 patsnap-search 执行方式

```bash
PY=/Users/work/.workbuddy/binaries/python/envs/default/bin/python
SK=/Users/work/.workbuddy/skills/patsnap-search/scripts/patsnap.py

# 关键词检索（PatSnap 检索式，v1.0.1 起示例统一 TACD_ALL）
$PY $SK search "TACD_ALL:(髋关节 OR 股骨) AND TACD_ALL:(定位 OR 对准)" --limit 50
# v0.5.0 块检索字段：TACD_ALL（含说明书全文，比 TACD 全）
$PY $SK search "TACD_ALL:(X射线检测器) AND IPC:(G01T1/24 OR G01T1/20)" --limit 50
# v0.5.0 AI 摘要字段（发明点敏感）
$PY $SK search "TACD_ALL:(X射线检测器) AND PROBLEM_SUM:(散热 OR 冷却)" --limit 50
$PY $SK search "METHOD_SUM:(气流通路 OR 气流通孔)" --limit 50
$PY $SK search "BENEFIT_SUM:(散热) AND IPC:(G01T1/24)" --limit 50      # 仅组合用，不单跑
# 邻近算符（v0.4.0 新增，位置连接符，替代纯 AND 的查准核心）
$PY $SK search "TACD_ALL:(旋转 $PRE3 偏差) AND TACD_ALL:(试剂 OR 试薬)" --limit 50  # 旋转在偏差前3词内
$PY $SK search "TACD_ALL:(装载 $W4 对准) AND TACD_ALL:(试剂 OR 试薬)" --limit 50    # 装载与对准在4词内（无序）
$PY $SK search "TACD_ALL:(试剂架 $SEN 锁紧)" --limit 50                            # 同句
$PY $SK search "TACD_ALL:(感测 $PARA 补正)" --limit 50                             # 同段
# 分类号检索（IPC / CPC）
$PY $SK search "IPC: A61B34/20 AND TACD_ALL: 导航" --limit 50
$PY $SK search "CPC: A61B2034/2055" --limit 50
# 申请人 / 发明人（第五路）
$PY $SK search "AN: (Stryker OR Zimmer OR 北京天智航)" --limit 50
$PY $SK search "IN: 张三" --limit 50
# 截词
$PY $SK search "TACD_ALL: come" --stemming 1
# 同族去重
$PY $SK search "TACD_ALL: virtual reality" --collapse-type DOCDB --collapse-by PBD --collapse-order LATEST
```

**PatSnap 检索字段代码（官方 help.patsnap.com 确认，v0.5.0 实测校正）**：
- 文本：`TACD_ALL:` 标题+摘要+权利要求+**说明书全文**；`TACD:` 标题+摘要+权利要求；`TAC:` 标题+摘要；`TTL:` 标题；`ABST:` 摘要；`CLMS:` 权利要求
- AI 摘要（智慧芽 AI 分析，发明点敏感）：`PROBLEM_SUM:` 问题摘要；`METHOD_SUM:` 方案摘要；`BENEFIT_SUM:` 有益效果（过宽，仅组合用）
- 主体：`AN:` 申请人；`IN:` 发明人；`PN:` 公开号；`APN:` 申请号；`APD:` 申请日；`PBD:` 公开日；`AUTHORITY:` 国别（US/EP/CN）
- 分类：`IPC:`（IPC）、`CPC:`（CPC）、`FI:`（日本 FI）、`FT:`（日本 F-Term）——FI/F-Term 字段代码以 `analytics.zhihuiya.com/search_helper` 为准
- 逻辑：`AND` `OR` `NOT`；日期区间 `APD: [20200101 TO 20211231]`；通配符 `*` `?` `#`
- **位置连接符（邻近算符）**：
  - `$Wn`：两词在 n 词以内，**任意顺序**（如 `book $W2 case`）
  - `$PREn`：左词在右词**之前**且 n 词以内（如 `book $PRE2 case`，要求 book 在前）
  - `$SEN`：两词在同一**句**内
  - `$PARA`：两词在同一**段**内
  - `$WS`：两词在 99 词以内（同段宽泛邻近）
  - 对应关系：`$PREn` ≈ CNIPA `(nW)` ≈ 日本 `<nW>`；`$Wn` ≈ CNIPA `(nN)` ≈ 日本 `[nW]`
  - ✅ **四个算符均已实测通过（2026-09-04，基于 `TACD` 字段实测）**：`旋转 $PRE3 偏差` 命中 83（纯 AND 同组词 149192）、`装载 $W4 对准` 命中 124、`试剂架 $SEN 锁紧` 命中 51、`感测 $PARA 补正` 命中 9。实际执行用 `TACD_ALL`（召回更全），命中数会高于上述记录值

### 4.2 工具调用纪律（v1.0.0，速率/重试/降级）

1. **顺序执行**：检索调用顺序进行，同一数据源请求间隔 ≥1 秒（PatSnap 文档间间隔 ≥3 秒参照反爬约定），禁止并发轰炸。
2. **重试策略**：单次调用失败 → 等 3 秒 → 重试一次 → 记录；仍失败按 §5.5 表降级。**跨工具连续 3 次失败：停止、告知用户、说明缺失内容**，禁止静默继续。
3. **计数义务**：每次调用计入审计三计数（见 S6），失败调用同样记录（状态标注）。
4. **额度意识**：PatSnap 按次计费，S4 先试检 count 再精读取数；批量同族/引文调用前先向用户说明预估调用次数。

### 4.3 脚本优先执行纪律（v1.1.0，原则 #10 落地）

四个确定性环节**必须**调用脚本完成，LLM 只准备结构化输入、消费脚本输出做判断：

| 环节 | 脚本 | 输入 | 输出 | 禁止事项 |
|---|---|---|---|---|
| S3 检索式构建 | `build_queries.py --input spec.json --out strategies.json` | 块/词表/分类号/邻近/截止日 JSON | strategies + blocked_search | 禁止手写检索式（字段/括号/算符由脚本保证） |
| S4 试检+探针 | `run_strategies.py --input strategies.json --seeds … [--fetch] --audit audit.json` | 上一步输出 | 逐策略 count/verdict、seed 命中、审计三计数 | 禁止凭印象报命中数、禁止跳过探针 |
| S5/S6 文献核实 | `verify_docs.py <公开号…> [--cutoff 日] --out verified.json` | 候选公开号 | verified（含四日期）+ verify_failed（=[VERIFY] 单列） | 禁止把未过脚本的公开号写进清单 |
| 同族反查 | `family_expand.py <seed> --out family.json` | seed 公开号 | 成员清单（标题+四日期+跨语言标记） | 禁止凭记忆列同族成员 |

```bash
PYB=/Users/work/.workbuddy/binaries/python/envs/default/bin/python
SD=/Users/work/.workbuddy/skills/patent-search/scripts
# S3：组装检索式（不耗 API）
$PYB $SD/build_queries.py --input spec.json --out strategies.json
# S4：试检+探针+审计（count 为主，--fetch 才拉题录）
$PYB $SD/run_strategies.py --input strategies.json --seeds CN115842053A --audit audit.json
# S5/S6：候选文献核实（含幻觉拦截）
$PYB $SD/verify_docs.py CN206012680U CN115842053A --cutoff 20220624 --out verified.json
# 第六路：同族展开
$PYB $SD/family_expand.py CN115842053A --out family.json
```

**纪律细则**：
1. 脚本已内置 §4.2 速率/重试/熔断（间隔 ≥1s、3s 重试、连 3 败中止），调用方无需重复实现。
2. `verify_docs.py` 的 `verify_failed` 即 S6 的 `[VERIFY]` 单列来源——它是**脚本产出**，不是 LLM 自由裁量。
3. `run_strategies.py` 的 `api_calls`/`hits_shown` 直接填入 S6 审计三计数（`queries_sent`/`hits_shown`），`docs_cited` = verified.json 中最终列入清单的条数。
4. 脚本输出是 JSON 文件，LLM 读取后做相关性精读与 X/Y/A 标注——**判断归 LLM，事实归脚本**。
5. 批量执行前向用户说明预估 API 调用次数（run_strategies 每策略 1–2 次 + 每 seed 每策略 1 次 + 块组合 ≤12 次）。

## 5. 六段流水线

> **贯穿机制：块检索 + 渐进式检索（§5.0，v0.5.0 升级为独立规范，对齐智慧芽 Hiro）**。这是本 skill 的查准核心，从 S3 策略构建到 S4 试检全程生效，详见下方专章。

---

### §5.0 块检索 + 渐进式检索（Block & Progressive Search）

**从智慧芽 Hiro 逆向的核心方法论**。它解决的本质问题：**一个完整检索式 = 多个「检索要素块」的 AND 组合，但不同块对主题的约束力差异巨大**——直接全 AND 要么命中为零，要么被某个宽松块（通用词）带偏到无关方向。

#### 为什么值得借鉴

对比「一条长检索式一次跑」：

| 方式 | 优点 | 致命缺点 |
|---|---|---|
| 一条长式全 AND | 看起来严谨、一条得结果 | ①某块太宽 → 全被它带偏（如气流通孔命中 2900 万）；②某块太窄 → 全 AND 归零；③无法定位是哪个块出错 |
| **块检索 + 渐进式** | ①每块独立看命中数，一目了然；②哪块偏、哪块窄，精准定位；③能组合出多档「查准梯度」 | 需多次查询（但每次便宜且快） |

#### 机制定义

**一个检索式 = N 个检索要素块（Block）**。每块是一个独立的语义单元，用 AND/OR 内部组合，块之间用 AND 连接：

```
Q = B1 AND B2 AND B3 AND B4
B1 = 主题块（分类号 + 主题词）：(IPC:(G01T1/24 OR A61B6/00) OR CPC:G01T1/2928) AND TACD_ALL:(检测 OR 検出)
B2 = 特征块1（功能特征）：TACD_ALL:(防辐射 OR 屏蔽 OR 遮蔽) AND TACD_ALL:(对置 OR 相对)
B3 = 特征块2（效果/路径）：TACD_ALL:(气流通路 OR 通路 OR 通風)
B4 = 限定块（结构/位置）：TACD_ALL:(气流通孔 OR 通孔)
```

#### 五步执行流程（S3 构建 → S4 试检，贯穿）

1. **拆块（Block Decomposition）**：S3 构建策略时，**先把主题拆成 3–5 个独立要素块**（不是一条冗长 AND）。块划分原则：
   - `主题块`：分类号（IPC/CPC 上下位 OR）+ 主题词（唯一可少）
   - `特征块 k`：每个核心特征独立成块（功能特征词进检索式；纯效果词不进，见反例 #3）
   - `限定块`：结构/位置/数量等缩小要素（如「对置」「之间」「固定架上」）
2. **单块 count（Monitor Each Block）**：S4 先对**每个块单独 count**，得到 `B1_count, B2_count, ...`。这一步是「体检」，命中数体现每块对主题的约束力。
3. **渐进式收敛（Progressive Thresholding）**：按「先窄后宽 / 先主题后特征」逐步 AND：
   ```
   ① 主题 + 1个特征： Q1 = B1 AND B2
   ② 主题 + 2个特征： Q2 = B1 AND B2 AND B3
   ③ 主题 + 全部：   Q3 = B1 AND B2 AND B3 AND B4
   ```
   每步 count，看命中数如何随特征增加而收敛（这是「渐进」的本义）。
4. **判定 + 组合档（Diagnose & Suggest Combinations）**：
   - 若某个**特征/限定块** count 巨大且语义通用（如 B4=2900万「通孔」）→ 它是「宽松块/通用词」，**单独放出来看**，不与主题强 AND，而是提供「主题+该块」单独档。**主题块 B1 天然巨大，不适用此条**（见下方判定规则）。
   - 若全 AND 归零 → 是某个块过窄，回退一步用「主题 + 去除最窄块」。
   - 输出 `combination_suggest` 列表：`[B1∧B2, B1∧B3, B1∧B2∧B3, ...]` 各组合命中数，供用户挑「查准梯度」。
5. **用户选择 + 精读**：用户从组合档中选一档，进入 S5 精读。

#### 判定规则（落地为标准，避免拍脑袋）

| 场景 | 判定 | 动作 |
|---|---|---|
| **主题块（B1）count 巨大**（十万~百万级） | **正常**——主题块含分类号+主题词，天然覆盖整个技术领域，**不适用宽松块判定** | 保留在各级 AND 中不动，靠后续特征块收敛 |
| 特征块/限定块 count > 200 且语义为通用词（通孔/通路/支架/装置/方法） | 该块为宽松块（通用词/漂移源） | 单独列出「主题+该块」档，**不参与全 AND**；或改用邻近算符 `$Wn/$SEN` 收紧位置关系 |
| 单块 count < 20（主题块除外） | 该块过窄 | 该块放宽（去限定/换上位词/补同义/日英文），或从组合中剔除 |
| 全 AND 命中数 20–200 | 理想 | 直接精读 |
| 全 AND 命中 0 | 「错杀」（过窄块导致） | 返回上一步，逐步减少特征：全→3特征→2特征 |
| 全 AND 命中 > 200 且全是无关方向 | 被宽松块带偏（drift） | 拆块重排：把漂移块单独成档，用「主题+其他特征」精确档 |

> **判定关键（v1.0.1 澄清）**：「宽松块」看**语义通用性**而非纯命中数——主题块 643 万是正常基线；特征块若由通用词构成（如 B4 通孔 2912 万且词义跨领域通用）才是漂移源。判不准时抽看该块 top 10 标题：与主题无关方向占比 >50% 即判漂移源。

#### 输出 schema（S4 试用）

```json
{
  "blocked_search": {
    "blocks": [
      {"id": "B1", "role": "topic",   "query": "(IPC:(G01T1/24 OR A61B6/00) OR CPC:G01T1/2928) AND TACD_ALL:(检测 OR 検出)", "count": 6430000},
      {"id": "B2", "role": "feature", "query": "TACD_ALL:(防辐射 OR 屏蔽 OR 遮蔽) AND TACD_ALL:(对置 OR 相对)", "count": 115060},
      {"id": "B3", "role": "feature", "query": "TACD_ALL:(气流通路 OR 通路 OR 通風)", "count": 224560},
      {"id": "B4", "role": "limit",   "query": "TACD_ALL:(气流通孔 OR 通孔)", "count": 29120000}
    ],
    "progressive": [
      {"step": 1, "query": "B1 AND B2", "count": 12740, "note": "主题+屏蔽"},
      {"step": 2, "query": "B1 AND B3", "count": 12880, "note": "主题+气路"},
      {"step": 3, "query": "B1 AND B2 AND B3 AND B4", "count": 45, "verdict": "drift"}
    ],
    "and_all_verdict": "drift",
    "combination_suggest": [
      {"comb": "B1 AND B2", "count": 12740, "note": "聚焦检测器屏蔽", "recommend": true},
      {"comb": "B1 AND B3", "count": 12880, "note": "聚焦检测器散热气路", "recommend": true},
      {"comb": "B1 AND B2 AND B3", "count": 90, "note": "屏蔽+气路，查准高", "recommend": true}
    ]
  }
}
```

#### 与现有 S3/S4 的关系

- **不是替代，是增强**：S3 仍生成七路策略（关键词/分类/语义/申请人 四必跑 + 引文/同族/NPL 三备选），但对**关键词路**改用「块检索」拆分构建；S4 试检时对关键词块做「单块 count + 渐进收敛 + 组合档」。
- **引文/申请人/同族路**仍是「独立策略」，不参与块组合（它们是增量召回，非查精）。
- **邻近算符**是块内细节（`$Wn/$SEN` 用在块内），块间仍用 AND（见 §4.1）。

#### 有效边界（什么时候用 / 不用）

- **用**：主题可拆成 ≥3 个要素块、且块间约束力差异大的案件（绝大部分查新/无效案）。
- **不用**：单一要素极其明确的检索（如精确公开号、单一分类号无关键词），直接一条式即可，块检索是过度设计。

#### 块检索字段（PatSnap 官方字段，v0.5.0 实测认证）

Hiro 的块检索用**特定字段**而非通用的 `TACD:`。以下是当前套餐**实测可用**的字段（2026-09-04）：

| 字段 | 语义 | 实测命中对比 | 状态 |
|---|---|---|---|
| `TACD_ALL:` | 标题+摘要+权利要求+**说明书全文** | 同词 vs `TACD:` 432 → **1752（翻4倍）**，召回更全 | ✅ 可用 |
| `PROBLEM_SUM:` | 智慧芽 AI 分析的问题摘要 | 775 | ✅ 可用 |
| `METHOD_SUM:` | 智慧芽 AI 分析的技术方案摘要 | 4912 | ✅ 可用 |
| `BENEFIT_SUM:` | 智慧芽 AI 分析的有益效果 | 1,522,435 | ⚠️ 可用但过宽 |
| `IPC:` | IPC 分类号 | 已验证 | ✅ 可用 |
| `CITECITEDBY:` | 引证字段 | 68300004 | ❌ 不可用 |

> **为什么用 `TACD_ALL` 而非 `TACD`**：`TACD` 只覆盖标题/摘要/权利要求，`TACD_ALL` 额外含**说明书全文**。散热/气路这类细节常只出现在说明书，用 `TACD` 会漏检。**关键词块一律用 `TACD_ALL`。**

> **AI 摘要字段的价值**：`PROBLEM_SUM/METHOD_SUM` 是智慧芽对专利的 AI 分析（问题/方案），对「发明点」更敏感——当纯关键词 `TACD_ALL` 漏检时，用这两个字段能捕回**措辞不同但技术问题/方案相同**的专利。但 `BENEFIT_SUM`（有益效果）过宽（152万），**谨慎单独用**，仅作组合约束。

> **引证字段不可用**：`CITECITEDBY` 当前套餐不支持（68300004），引证信息改走 `family`（P014 同族，✅）+ Google Patents cited-by/citing（免费）兜底。

**字段选型规则**：
- 关键词块 → `TACD_ALL:`（说明书全文级）
- 发明点块 → `PROBLEM_SUM:` / `METHOD_SUM:`（AI 语义级，比关键词准）
- 效果块 → `BENEFIT_SUM:`（**仅组合用**，不单跑）
- 分类块 → `IPC:`（上下位 OR 展开）
- 组合式：`TACD_ALL:(主题词) AND (IPC:(分类号)) AND PROBLEM_SUM:(发明点词)`

#### 固定迭代步骤（Hiro 的多轮流程，v0.5.0 固化）

Hiro 的块检索走**固定的多轮步骤**（不是一次性），依次为：

```
【第1轮·基础构建】
R1A 用 TACD_ALL + IPC 组合块检索式（标题/摘要/权利要求/说明书 + 分类号）
R1B 用 PROBLEM_SUM + METHOD_SUM + BENEFIT_SUM + IPC 组合块检索式（AI摘要 + 分类号）
→ 两套并跑，各 count，取交集核对

【第2轮·检索分析迭代】
R2 基于第1轮结果的命中数/相关度分析，调整检索式（加/减词、换上下位词、调邻近算符）
→ 迭代直至命中量落在 20–200 理想区间

【第3轮·同族+引证扩展】
R3a 检索高度相关专利的同族信息（P014 family）
R3b 检索最相关5件专利的专利家族的引证信息（引证→同族→再引证，双向）
→ 用同族公开号反向补关键词路（见「同族反查路」）

【第4轮·收敛输出】
R4 汇总各轮命中，去重，标注 X/Y/A，输出对比文件清单
```

**步骤固化要点**：
1. **第1轮必须双通道**：`TACD_ALL`（原始文本）+ `AI_SUM 字段`（AI 语义）并跑——前者保证召回量，后者保证发明点命中，二者互补。
2. **第2轮是迭代核心**：不是一轮定案，而是「看命中数 → 调式 → 再跑」，直到命中量落在 20–200。调整依据 = 命中数 + 相关度（AI_SUM 字段适合此轮精调）。
3. **第3轮必须做同族+引证**：`family`（✅）+ Google Patents cited-by/citing（兜底），把高相关专利的横向网络展开。**引证字段 PatSnap 不可用，用同族反查替代**。
4. **第4轮收敛**：把几轮命中合并去重，避免重复计数。

**迭代终止条件**：命中数落在 20–200 且组合档相关度稳定，或达到 3 轮上限（R2 最多迭代 3 次，防抖）。

---

### §5.1 日期纪律（v1.0.0，反例 #18 落地）

**每个命中文献必须区分四种日期，禁止混用**：

| 日期 | 含义 | 典型用途 |
|---|---|---|
| **priority date** 优先权日 | 最早优先权日（常早于申请日） | 查新/创造性的现有技术截止基准 |
| **filing date** 申请日 | 申请首次提交日 | E 类抵触申请判定 |
| **publication date** 公开日 | 申请公开日（通常优先权后 18 个月） | P 类中间文件判定、landscape 公共知识起点 |
| **grant date** 授权日 | 授权公告日 | FTO 法律状态（active/expired） |

**按场景选法律相关日期**：
- **查新（novelty）**：以本申请 **priority date** 为截止线，对比文献用其公开日/优先权日比对；**失效/过期专利仍计入现有技术**（新颖性判断不因失效而排除）。
- **无效（invalidity）**：以**目标专利的优先权日**为现有技术截止线，S3/S4 检索式加 `PBD: [19000101 TO <目标优先权日>]` 硬约束；E 类（申请在先公开在后的抵触申请）单独标注。
- **FTO**：只看 **grant date + 当前法律状态**，**仅活跃（有效/审中）专利**入清单；失效专利标注后排除（但可注明"已失效可自由实施"作为正面结论）。
- **landscape**：用 **publication date** 做时间分布。
- **due_diligence**：grant date + 转让记录（assignment）日期。

**P 类中间文件警示**：公开日落在「本申请优先权日与申请日之间」的文献，在主张优先权时不构成现有技术、优先权不成立时构成——标注 `P` 时必须同时记录两个日期供 patent-office-action 判断。

**时间线分析（landscape 场景可选，v1.0.0）**：landscape 场景下 S4 追加按申请年分段 count（复用试检机制，`APD: [YYYY0101 TO YYYY1231]`），输出技术演进趋势与近 2 年新动向，识别技术萌芽/成熟/衰退期。

---

### S0 场景识别

**职责**：先定子用例，再定检索策略与召回/准确偏好。

**输入**：用户需求（可缺省，默认查新）。
**输出**：场景 + 偏好参数。

```json
{
  "scenario": "novelty",              // novelty | fto | invalidity | landscape | due_diligence
  "recall_preference": "high",        // high | balanced —— 查新/无效偏检全
  "precision_preference": "balanced", // high | balanced —— FTO 偏检准
  "risk_mode": "signal",              // v1.0.0：strict（命中即收敛，无效适用）| signal（优先广度，landscape 适用）
  "languages": ["zh", "en", "ja"],
  "ipc_required": true,
  "assignee_required": false,         // 无效/FTO 必须 true（第五路）
  "jurisdictions": [],                // FTO 限定目标司法辖区
  "known_seeds": [],                  // v1.0.0：S0 必问的已知对比文件/竞争产品公开号，第一轮即进引文/同族路。
                                        // v1.1.2：只放截止日【前】公开的真现有技术；同族成员直接交路6 family_expand，不进此字段
  "cutoff_date": null                 // v1.0.1：现有技术截止日（YYYYMMDD）。无效场景=目标专利优先权日（必填）；查新=本申请优先权日；FTO/landscape 为 null
}
```

**prompt 要点**：
- 强制先问清「用途」再检索。查新/无效必须走高召回策略并跑引文策略；FTO 走平衡策略、限定目标司法辖区、`assignee_required=true`。
- **已知对比文件必问（v1.0.0，锚定效应）**：S0 必须询问用户「手头是否已有相关对比文件、竞品专利或 OA 引用文献？」——已知一篇文献就在其邻近检索（引文/同族/申请人），比冷启动精确得多。获得的 seed 记入 `known_seeds`，**第一轮 S3 即进引文路和同族反查路双向展开**，不必等 S4 召回探针；S4 探针复用同一 seed 列表验证。
- **风险模式（v1.0.0）**：`strict` 模式（无效/查新收尾）激进排序、强命中即收敛；`signal` 模式（landscape/早期摸查）优先广度与可视化分布。landscape 默认 signal。
- **截止日（v1.0.1）**：`cutoff_date` 非空时，**S3 构建的每条关键词/分类/申请人策略必须追加日期硬约束**——无效场景用 `PBD:[19000101 TO <cutoff_date>]`（公开日在截止前）；查新场景用同一约束（以本申请优先权日为界）。FTO 不加 PBD，改在 S5 按授权日+法律状态过滤。日期约束不得只在文字里声明而不进检索式。

---

### S1 特征拆解

**职责**：把权利要求拆成主题 + 特征要素 + IPC + 申请人/发明人线索。

**输入**：权利要求 / 交底书文本。
**输出**：主题 + 要素（三角色）+ IPC 推荐 + 竞争主体线索。

```json
{
  "themes": [
    {
      "id": "T1", "name": "手术计算",
      "ipc": ["A61B34/20"],
      "features": [
        {"id": "F1", "text": "获取髋膝关节影像", "role": "core"},
        {"id": "F2", "text": "坐标变换", "role": "core"},
        {"id": "F3", "text": "提升定位精度", "role": "effect"}
      ]
    }
  ],
  "competitive_hints": {
    "assignees": ["Stryker", "Zimmer", "北京天智航"],
    "inventors": []
  }
}
```

**prompt 要点**：
- 复用 `patent-office-action` 的特征拆解逻辑，区分前序部分与特征部分。
- 每个要素标 `role`：`core` 核心 / `auxiliary` 辅助 / `effect` 效果。
- 「效果词」单独抽出（S2 要用）。
- IPC 由 LLM 初判 + 检索库校准。
- **竞争主体线索**（S0 为无效/FTO 时必填）：从行业知识、已知对比文件申请人中提取竞争对手 + 关键发明人，供 S3 第五路用。
- **检索要素表**（对齐专业查新报告 D 部分）：S1 要素 + S2 词扩展 + 分类号整合成「检索要素表」——每个检索要素 = 中文关键词 + 英文关键词 + IPC/CPC 分类号，供 S3 构建「分类号+关键词组合」检索式。
- **多权利要求处理（v1.0.1）**：对象为整套权项时——**查新**：默认以独立权利要求 1 拆解（保护范围最大、最能代表发明点），从权附加特征记入 `features` 标 `role: auxiliary`，不单跑；**无效**：逐条独立权利要求分别跑完整 S1–S4 流水线（每条独权一份特征拆解+策略集），从权在对应独权命中后补查其附加特征；**FTO**：以目标产品特征反推相关权项，按独权分组处理。禁止把多条独权揉进一份特征拆解。

### IPC 校准方法（S1 内执行，反例 #4 落地）

1. LLM 初判候选大组（如 `A61B34/20`）。
2. 用 PatSnap 反向验证：`IPC: A61B34/20` 检索，抽看 top 20 标题/摘要是否与主题吻合；不吻合则换相邻组或上位组。
3. 上下位展开：点组 `A61B34/20` → 相关组 `A61B34/10` → 大组 `A61B34/00`；查 IPC 官方指南或 PatSnap 分类树补全。
4. 补 CPC（更细，含 Y 段，如 `A61B2034/2055`）。
5. 补日本 FI / F-Term（覆盖 JP 局，字段 `FI:` / `FT:`）。

---

### S2 三语词扩展

**职责**：每个要素扩成「三语 × 词型」矩阵 + 限定词 + 效果词 + 分类号。这是本技能的核心壁垒。

**输入**：S1 要素。
**输出**：每个要素三语词表。

```json
{
  "feature_id": "F1",
  "terms": {
    "zh": {
      "core": ["髋关节", "股骨"],
      "synonym": ["髋部", "胯关节"],
      "near_synonym": ["关节"],
      "hyponym": ["股骨头", "髋臼", "股骨颈"],
      "hypernym": ["关节", "骨骼"]
    },
    "en": {
      "core": ["hip joint", "femoral"],
      "synonym": ["coxa", "hip articulation"],
      "near_synonym": ["joint"],
      "hyponym": ["femoral head", "acetabulum", "femoral neck"],
      "hypernym": ["joint", "bone"]
    },
    "ja": {
      "core": ["股関節", "大腿骨"],
      "synonym": ["寛骨臼", "股関節部"],
      "near_synonym": ["関節"],
      "hyponym": ["大腿骨頭", "臼蓋", "大腿骨頸"],
      "hypernym": ["関節", "骨"]
    }
  },
  "qualifier": ["手术", "术中", "置换"],
  "functional": ["定位", "对准", "导航", "追踪"],
  "effect": ["精准定位", "提高精度", "減少磨耗"],
  "stemming": ["align", "position", "track", "navigat"],
  "classification": {
    "ipc": ["A61B34/20", "A61B34/10", "A61B34/00"],
    "cpc": ["A61B2034/2055", "A61B2034/107"],
    "fi": ["4C160"],
    "fterm": []
  },
  "verified_by_terminology_db": true
}
```

**词型清单（缺一不可）**：
`zh` / `en` / `ja` 三语 ×（`core` / `synonym` / `near_synonym` / `hyponym` / `hypernym`）→ 15 格；外加 `qualifier`（限定词）/ `functional`（功能特征词）/ `effect`（纯效果词）/ `stemming`（英文截词根）/ `classification(ipc/cpc/fi/fterm)`。

**prompt 要点**：
- 三语并行，**日文维度必须生成**（覆盖 JP 局，反例 #9/#12）。日文词用假名/汉字按 JP 专利习惯书写。
- **上位词 hypernym**（如"婴儿车/童车"的上位"推车"）与**下位词 hyponym** 都要生成——上位词用于 S4 放宽（<20 时），下位词用于收窄（>200 时）。
- **区分「功能特征词」与「纯效果词」**（反例 #3）：
  - `functional`＝功能特征词（如"联动""锁止""滑动"，描述部件**如何动作/配合**）→ 是发明点，**进检索式**；
  - `effect`＝纯效果词（如"提升精度""减少磨损"）→ 只用于 S2 扩展 + S6 对比，**不进检索式**。
- **英文截词规划 `stemming`**（反例 #13）：对动词/可变形词列出截词根（fold→fold+、lock→lock+、connect→connect+、slide→slid+），检索时用 PatSnap `--stemming 1` 或通配符 `*`。
- **术语库用法正确定位**：`术语库.csv` 是「日汉**翻译**对照」，只用于校验核心词的规范译法（如"髋关节↔股関節"），**不是**技术同义/上下位词库。技术同义词、上下位词需从 CPC 描述文本 / IPC 指南 / WIPO 术语补充，LLM 补全后二次校验。
- 纯效果词只进 `effect` 列，不进 `core`（反例 #3）；功能特征词进 `functional` 列。
- 分类号沿用 S1 校准结果，并做上下位展开。

---

### S3 多策略构建（四必跑 + 三备选）

**职责**：生成多套独立检索式，四必跑（关键词/分类/语义/申请人）全构建 + 三备选（引文/同族/NPL）按需构建。

**输入**：S2 词表 + S1 竞争主体线索。
**输出**：多套独立检索式。

```json
{
  "strategies": [
    {"id": "kw_1", "route": 1, "type": "keyword",        "query": "(TACD_ALL:(髋关节 OR 股骨 OR 髋部 OR 股骨头 OR 髋臼)) AND (TACD_ALL:(定位 OR 对准 OR 配准))", "scope": "full_text"},
    {"id": "kw_2", "route": 1, "type": "keyword_balance","query": "TACD_ALL:髋关节 AND TACD_ALL:定位", "scope": "full_text"},
    {"id": "kw_prox","route": 1, "type": "keyword_proximity", "query": "TACD_ALL:(假体 $PRE4 定位) AND TACD_ALL:(髋关节 OR 股骨)", "scope": "full_text"},
    {"id": "kw_ja","route": 1, "type": "keyword_ja",     "query": "(TACD_ALL:(股関節 OR 大腿骨 OR 大腿骨頭)) AND (TACD_ALL:(位置決め OR 位置合わせ))", "scope": "full_text"},
    {"id": "kw_block","route": 1, "type": "keyword_blocked", "query": "块检索：B1=主题块(分类号+主题词) / B2..Bn=特征块 / 限定块，见 §5.0 输出 schema", "scope": "full_text"},
    {"id": "cls_1","route": 2, "type": "classification", "query": "IPC:(A61B34/20 OR A61B34/10 OR A61B34/00) AND TACD_ALL:导航", "scope": "full"},
    {"id": "cls_cpc","route": 2, "type":"classification_cpc","query": "CPC:(A61B2034/2055 OR A61B2034/107)", "scope": "full"},
    {"id": "cls_jp","route": 2, "type": "classification_jp", "query": "FI:4C160 OR FT:4C160", "scope": "full"},
    {"id": "cit_1","route": 3, "type": "citation",       "query": "seed 引文网络（前向/后向/二级）", "scope": "citation", "status": "degraded"},
    {"id": "asn_1","route": 4, "type": "assignee",       "query": "AN:(Stryker OR Zimmer OR 北京天智航) AND TACD_ALL:(髋关节 OR 导航)", "scope": "full"},
    {"id": "inv_1","route": 4, "type": "inventor",       "query": "IN:关键发明人", "scope": "full"},
    {"id": "sem_1","route": 5, "type": "semantic",       "query": "一种在髋膝关节置换术中通过坐标变换实现假体精准定位的方法（build_queries.py 从输入 semantic_text 字段取值，建议≥200字）", "scope": "semantic"},
    {"id": "fam_1","route": 6, "type": "same_family",    "query": "对 seed/高相关文献用 P014 family 取同族，再用同族公开号做关键词/分类反查", "scope": "family", "status": "required"},
    {"id": "npl_1","route": 7, "type": "npl",            "query": "非专利文献：期刊/万方/超星/百度学术/Google Scholar", "scope": "npl", "status": "optional"}
  ]
}
```

> ⚠️ **字段铁律（v1.0.1）**：以上示例已统一为 `TACD_ALL:`（含说明书全文）。**禁止照抄旧版 `TACD:` 示例**——`TACD` 只覆盖标题/摘要/权利要求，会漏掉只出现在说明书的细节特征（实测召回差 4 倍，见 §5.0 字段表）。仅分类块、申请人块等不需要全文关键词的场景可用其他字段。
> **route 字段**：标注所属路（1=关键词 / 2=分类 / 3=引文 / 4=申请人·发明人 / 5=语义 / 6=同族反查 / 7=NPL）。**必跑四路：route 1/2/4/5；备选三路：route 3/6/7**。S6 审计按 route 核对——必跑路缺失 = 执行错误；备选路未跑 = 允许，但须注明原因。

**prompt 要点**：
- **检索式组装走脚本（v1.1.0，原则 #10）**：LLM 只产出 `build_queries.py` 的输入 JSON（blocks/terms/classification/proximity/cutoff_date），检索式由脚本拼装。**禁止手写检索式**（反例 #19）。
- **必跑四路（每次检索必须构建 + 试检）**：
  1. **关键词**（宽松 + 平衡两档，含**独立日文关键词档** `kw_ja`）
  2. **分类号**（IPC + CPC + 日本 FI/F-Term 三档）
  3. **语义**（P008 真语义，v1.1.1 起可执行，见「语义路」一节）
  4. **申请人/发明人**（第五路）
- **备选三路（有 seed / 场景需要才启动，未跑须在 S6 审计注明原因）**：
  5. **引文**（前向 cited-by / 后向 citing / 二级引文链 / 种子反查）——⚠️ 当前套餐字段不可用，标注 `degraded`
  6. **同族反查**（第六路）：对 S4/S5 命中或已知 seed，用 P014 `family` 取同族 → 再用同族公开号做关键词/分类反查，横向扩展召回面（见「同族反查路完整设计」）。
  7. **非专利文献（NPL）**：见下方「非专利文献（NPL）可选路」条目。
- **邻近算符（v0.4.0 核心，反例 #15）**：关键词档里**必须**加一条 `keyword_proximity` 邻近检索式——用 `$PREn`/`$Wn` 锁定「功能特征词 + 主题词」的位置关系（如 `假体 $PRE4 定位`），替代纯 AND。这是查准的核心，能直接把命中十几万的泛词组合压到可精读的量级。
- **非专利文献（NPL）可选路**（反例 #14）：方法类、材料类、软件类、标准类案件，加跑期刊论文 / 教科书 / 行业标准检索（中国期刊网、万方、超星、百度学术、Google Scholar）。结构类（如纯机械实用新型）可跳过。
- 同主题要素 OR 合并（保检全），跨主题 AND 组合（保检准）。
- 叠加「宽松（全 OR）/ 平衡（部分 AND）」两档策略。
- **分类号 + 关键词组合**（对齐 CNIPA 官方检索式写法）：分类号（上下位 OR 展开）与关键词（同义词 OR 展开）在**同一个检索式内 AND 组合**，而不是分开各跑一条。综合式模板：
  ```
  (IPC:(大组1 OR 相关组2 OR 大组3) OR CPC:(小组1 OR 小组2)) AND (关键词块1: 主题同义词 OR 展开) AND (关键词块2: 功能特征词 OR 展开)
  ```
  示例：`(IPC:(A61B34/20 OR A61B34/10 OR A61B34/00) OR CPC:(A61B2034/2055)) AND TACD_ALL:(髋关节 OR 股骨 OR 髋部) AND TACD_ALL:(定位 OR 对准 OR 配准)`

### 引文路完整设计（反例 #1 落地）

- **后向引文（cited by / backward）**：种子专利引用的更早现有技术 → 用 Google Patents 的 "Prior art" / Espacenet "Cited documents" 抓取。
- **前向引文（citing / forward）**：引用种子专利的后续专利（改进型/竞争技术）→ Google Patents "Cited by"。
- **二级引文**：对高相关的引文再展开一层引文网络。
- **种子反查入口**：S1 已知强对比文件（seed）直接进入引文路，双向展开。种子专利从「已知对比文件」获取，是无效检索最强召回入口。
- ⚠️ **套餐限制（2026-09-04 实测）**：PatSnap `CITECITEDBY:` 字段报 `68300004 query syntax error` 不可用；`bibliography` 的 `reference_cited` 字段返回 0 条。因此**引文路当前退化为走 Google Patents/Espacenet 免费接口**（cited-by / citing），并在审计日志标注 `"引文策略部分覆盖"`。

### 同族反查路完整设计（v0.5.0 新增，第六路）

**为什么加**：智慧芽 Hiro 工作流的「语义 + 引文」两路在当前套餐都不可用，但**同族（P014 `family`）权限已有**，是当前唯一能横向扩展召回面的入口。同一发明在 JP/US/EP/CN 各国公开文本的关键词措辞、分类号、背景技术引用往往不同——**围绕同族反查能发现单语关键词检索漏掉的别国现有技术**。

**执行步骤（v1.1.0 起由 `family_expand.py` 机械执行，禁止凭记忆列成员）**：

1. 对 S4/S5 命中的高相关文献（或 S1 已知 seed），跑 `family_expand.py <seed> --out family.json`：内部调 P014 `family` 取 simple_family → 组装成员公开号（含美国公开号补前导 0 规则）→ 批量 bibliography 取成员标题/四日期 → 标注跨语言成员（`new_seeds`）。
2. 从 `new_seeds`（非当前语言成员，JP/US/EP 等）中挑候选，用其公开号逐一取摘要/权利要求，判断是否补充了关键词路漏掉的特征（尤其不同语言的术语变体）。
3. 若某同族成员命中更强（如日文成员含「遮蔽板/放熱」、英文成员含「shield/cooling」），用其关键词与分类号**反向构建一条新关键词/分类路**，回跑 `search`。
4. 同族成员可作为**新 seed**，再入引文路（Google Patents）或再入 S4 召回探针。

**边界**：同族反查是「同发明不同文本」的横向扩展，**不增加不同发明**。它能提高「别国文本」的检出率，但**不能替代引文/语义路的「不同发明」召回**——语义路（P008）v1.1.1 起已恢复可执行；引文路仍缺失，要在审计日志显式标注。

```bash
# 取同族（P014，已验证可用）
$PY $SK family --number CN118252521A --json      # 返回 simple_family / inpadoc_family
# 对同族成员逐件取摘要，判断是否强化特征
$PY $SK bibliography --number JP2024094299A --full --json
# 用同族成员的关键词反向补一条检索路
$PY $SK search 'TACD_ALL:(遮蔽板 OR 放熱) AND TACD_ALL:(X線検出 OR 検出器)' --limit 50
```

### 语义路（P008，v1.1.1 起可执行）

> **v1.1.1 升级**：P008 `/search/patent/semantic-search-patent/v2` 2026-09-07 实测已开通，语义路从「替代方案」恢复为**首选真语义检索**。

1. **首选：P008 真语义检索（v1.1.1）**：把独权全文或交底书核心段（建议 ≥200 字）作为 `text` 直接语义检索，按相似度降序取 top 30，快速圈定语义近邻文献。脚本执行：`build_queries.py` 输入 JSON 填 `semantic_text` 字段 → 生成 `sem_1` → `run_strategies.py` 自动注入 `pbd_to=cutoff_date`（无效场景）并落盘题录。⚠️ 语义检索不支持布尔组合，**不做 seed 探针与命中数判定**，结果直接作为精读候选，与关键词/分类路结果互补去重。
2. **补充：AI_SUM 字段精调**：`PROBLEM_SUM:(发明点词) OR METHOD_SUM:(发明点词)` 用于 S4 第 2 轮迭代精调（发明点敏感），如 `TACD_ALL:(X射线检测器) AND PROBLEM_SUM:(散热 OR 冷却 OR 防辐射)`。
3. **兜底：近义 OR 爆炸**：把 S2 三语同义/近义词全部 OR 进 `TACD_ALL:`，近似语义召回（如 `TACD_ALL:(髋关节 OR 股骨 OR … OR hip joint OR 股関節 …)`）。
4. 若 P008 再次失效（返回 67200004），回退 2/3 两档，并标注「P008 真语义未用，已用 AI_SUM 字段替代，召回可能略低于真语义」。

---

### S4 试检定规模 + 召回探针

**职责**：先 count 不读全文，命中数反馈收敛；**强制召回探针反向验证**。

**输入**：S3 策略 + 已知 seed 对比文件（如有）。
**输出**：命中数 + 收敛建议 + 探针结果。

```json
{
  "probe_results": [
    {"strategy_id": "kw_1", "count": 350, "verdict": "too_many"},
    {"strategy_id": "kw_2", "count": 85,  "verdict": "ideal"},
    {"strategy_id": "cls_1","count": 12,  "verdict": "too_few"}
  ],
  "ideal_range": [20, 200],
  "adjustments": [
    {"strategy_id": "kw_1", "action": "narrow", "reason": "命中 350 > 200，加限定词收窄"},
    {"strategy_id": "cls_1","action": "widen",  "reason": "命中 12 < 20，放宽分类号"}
  ],
  "recall_probe": {
    "seeds": ["JP5989172B2", "CN115842053A"],
    "seed_hit": {"JP5989172B2": ["kw_1", "cit_1"], "CN115842053A": []},
    "missed_seeds": ["CN115842053A"],
    "actions": [{"seed": "CN115842053A", "action": "reverse_decompose", "detail": "拆解其 IPC/CPC/关键词/引文，补一条策略"}]
  }
}
```

**prompt 要点**：
- **试检执行走脚本（v1.1.0，原则 #10）**：`run_strategies.py --input strategies.json --seeds … [--fetch] --audit audit.json` 完成逐策略 count、seed 探针、块渐进与审计记账；命中数与 seed 命中以脚本输出为准，禁止凭印象填报。
- 先 `count_only` 不读全文。
- 命中 >200 自动收窄、<20 自动放宽。
- **召回探针（v0.2.0 新增，反例 #10 落地）**：手头有已知强对比文件（seed）时，把 seed 公开号丢进各策略 count 验证是否命中；**未命中的 seed 必须反向拆解**——提取该 seed 的 IPC/CPC、关键词、引文，补一条针对性策略，再跑一次。禁止「有 seed 却不验证」直接交差。
- **块检索渐进（v0.5.0 新增，对齐 Hiro，详见 §5.0）**：全文权威定义见「§5.0 块检索 + 渐进式检索」。执行要点：关键词路先拆成 3–5 个独立要素块 → 每块单独 count → 从小到大渐进 AND（主题+1特征→主题+2特征→全 AND）→ 输出组合档供挑选。若全 AND 命中 45 条全是燃气轮/换热（drift），说明被「气流通路/通孔」通用词带偏——此时**给组合档（如 `B1 AND B2`=12740、`B1 AND B3`=12880）代替盲目全 AND**。
- **同族反查探针（v0.5.0 新增）**：seed 未命中任何关键词/分类路时，**先用 P014 `family` 取 seed 同族**，判断是否为「别国文本不同措辞导致漏检」。若是，用同族成员关键词补路重跑；若同族也全无（如纯 CN 无别国），才判定「该 seed 现有策略未覆盖」。
- 收敛逻辑与 stock-evaluator「自反馈校准」同构：命中数/seed 命中触发参数调整，封顶与冷却防抖。

```json
// v0.5.0 块检索渐进 + 同族探针示例（追加到 probe_results 之后）
{
  "blocked_search": {
    "blocks": [
      {"id": "B1", "query": "(IPC:(G01T1/24 OR A61B6/00) OR CPC:G01T1/2928) AND TACD_ALL:(检测 OR 検出)", "count": 6430000},
      {"id": "B2", "query": "TACD_ALL:(防辐射 OR 屏蔽 OR 遮蔽) AND TACD_ALL:(对置 OR 相对)", "count": 115060},
      {"id": "B3", "query": "TACD_ALL:(气流通路 OR 通路 OR 通風)", "count": 224560},
      {"id": "B4", "query": "TACD_ALL:(气流通孔 OR 通孔)", "count": 29120000}
    ],
    "and_all_count": 45,
    "and_all_verdict": "drift",                      // 全 AND 被通用词带偏（45条全为燃气轮/换热）
    "combination_suggest": [
      {"comb": "B1 AND B2", "count": 12740, "note": "主题+屏蔽，聚焦检测器屏蔽"},
      {"comb": "B1 AND B3", "count": 12880, "note": "主题+气路，聚焦检测器散热气路"},
      {"comb": "B1 AND B4", "count": 110690, "note": "主题+通孔，偏宽"}
    ]
  },
  "family_probe": {
    "seed": "CN118252521A",
    "family_members": ["JP2024094299A", "CN118252521A"],
    "verdict": "jp_member_stronger",                  // 日文成员命中更强（含遮蔽板/放熱）
    "action": "用 JP2024094299A 关键词补日文路重跑"
  }
}
```

---

### S5 分层精读

**职责**：标题 → 摘要 → 全文，逐层过滤，标注**引用类型**（X/Y/A/R/P/E/T/L，法定符号，见下）。

**输入**：选定策略命中列表。
**输出**：对比文件 + 引用类型标注（含涉及权利要求与判定依据）。

```json
{
  "documents": [
    {"pubno": "CN206012680U", "title": "联动控制折叠稳定减震婴儿车",
     "dates": {"priority": "2015-06-30", "filing": "2015-06-30", "publication": "2017-01-04", "grant": null},
     "ref_type": ["X"],        // 数组，可多值；取值 X|Y|A|R|P|E|T|L|O|D；P/O/D 须与 X|Y|E|A 连用
     "relevant_claims": ["1"],  // ★必填：X/Y 是「文件—权利要求」关系，必须绑定权利要求号
     "paired_with": [],         // 标 Y 时★必填：同一权利要求下与之配对的 Y 文献公开号（≥1 篇）
     "basis": "公开了 F1、F6；区别点 F2/F4/F5（无 B1+ map、未推定 WBC 接收场）",  // ★必填：判定依据
     "matched_features": ["F1", "F6"]}
  ]
}
```

> **dates 四日期必填（v1.0.1，§5.1 落地）**：`priority/filing/publication/grant` 四个键必须全部出现，无该日期（如未授权）填 `null` 而非省略；取不齐时按 §5.5「四日期信息缺失」行处理（bibliography 补齐，仍缺则降级 A 类）。E/P 类判定必须引用具体日期值，不得只写类型字母。

**引用类型（ref_type）——法定符号，⚠️ 不是「相关强度刻度」**

定义逐字对齐**《专利审查指南》第二部分第七章 12「检索报告」**（与 WIPO PCT 检索与初审指南 16.65–16.74、WIPO ST.96 CitationCategoryCode 一致）：

| 符号 | 定义（指南原文口径） | 使用要点 |
|---|---|---|
| `X` | 单独影响权利要求的新颖性或创造性的文件 | **必须"单独即可否定"**该项权利要求；缺任一必要技术特征就不是 X |
| `Y` | 与检索报告中其他 Y 类文件组合后影响权利要求的创造性的文件 | **成对/成组才有意义**——同一权利要求下必须另有 Y 与之配对；只有一篇时不得标 Y |
| `A` | 背景技术文件，即反映权利要求的部分技术特征或者有关的现有技术的文件 | 是"有关现有技术"，**不是"无关/兜底"**；真正不相关的文献不入清单 |
| `R` | 任何单位或个人**在申请日**向专利局提交的、属于同样的发明创造的专利或专利申请文件 | 含时点要件（申请日提交）；用于同日申请/重复授权核查 |
| `P` | 中间文件，其公开日在申请的申请日与所要求的优先权日之间的文件，**或者会导致需要核实该申请优先权的文件** | **表示"时间关系"**，其后必须附带内容程度符号 → 写作 `P,X` / `P,Y` / `P,E` / `P,A`（schema 用数组 `["P","X"]`）；属"未核实优先权"时的标记 |
| `E` | **单独影响权利要求新颖性的抵触申请文件** | 关键在"抵触申请"（申请日/优先权日在先、公开日在申请日当日或之后） |
| `T` | 申请日或优先权日当天或之后公布的，可以对所要求保护发明的理论或原理提供清楚解释的文件，或者可显示出所要求保护发明的推理或事实不成立的文件 | 不能用于新颖性/创造性 |
| `L` | 除 X、Y、A、R、P、E 和 T 类文件之外的**原因**引用的文件 | 须在报告内注明引用原因 |
| `O` | 口头公开、使用公开、展览等**非书面公开**的文件（PCT ST.96 / EPO 口径，CN 指南未列） | 涉外检索时使用；恒与 X/Y/A 连用（`O,X`） |
| `D` | **申请人在申请文件中已引用**的文件（PCT 口径） | 涉外检索时使用；须附内容程度符号 |

> **三条硬纪律（v1.2.2）**
> 1. **X/Y/A 表示"文件与申请的权利要求在内容上的相关程度"→ 是 per-claim 关系**。每条标注必须给 `relevant_claims` 与 `basis`（公开了哪些特征、区别点何在）。一项权利要求含多个并列技术方案而相关程度各不相同时，按指南以**最高**相关程度的符号标注该文献。
> 2. **Y 必须成对**：同一权利要求下至少两篇 Y 互相配对（`paired_with`）；标 Y 却不给配对文献 = 执行错误（反例 #21）。
> 3. **一篇可同标 X,Y**（如单独即可否定权 1 的创造性、同时又与另一篇 Y 组合否定权 5）；`ref_type` 用数组承载。
>
> ⚠️ **禁止**把 X/Y/A 对号入座成"强/弱/无关"（反例 #20）。**检索阶段给不出 X 是正常且常见的结果**（X=0 时应如实写明"未检出单独即可否定权利要求的文献"，不得硬派 X 以显得有成果）。

**prompt 要点**：
- 严格按「标题 → 摘要 → 全文」三档逐层过滤，每档设数量上限（如标题 200 → 摘要 80 → 全文 30），避免上下文爆掉。
- 每篇标注 `ref_type`（数组，可多值）+ `relevant_claims` + `basis` + 命中特征 ID；标 `Y` 时必须给出 `paired_with`。
- **日期纪律（§5.1）**：每篇精读文献记录四日期（priority/filing/publication/grant），按 S0 场景选法律相关日期；`P`/`E` 类判定必须落到具体日期值，不得凭印象。
- **来源可核实（原则 #9 + #10）**：进入精读列表的文献必须来自 S4 工具返回；精读定稿的候选清单**必须过 `verify_docs.py`**（批量存在性 + 四日期 + 截止日判定），`verify_failed` 自动进 `[VERIFY]` 单列，不混入正式清单。LLM 记忆补充的"似曾相识"文献同样先交脚本核实。
- **边界**：类别是**检索阶段预标注**（相关程度初判）。`basis` 只写"公开了哪些特征 / 区别点是什么"，**不写**"因而显而易见"这类推理链，不画 claim chart、不做新颖性/创造性论证——最终类别认定与论证属 `patent-office-action`。没有把握时宁可标 `A` 并在 `basis` 注明"需精读全文确认"，不得拔高为 X/Y。

---

### S6 输出检索结果清单（终点）

**职责**：汇总检索结果，输出「对比文件清单 + 检索式 + 审计日志」。**本 skill 到此结束。**

**输入**：S5 强相关文档 + 各策略检索式。
**输出**：对比文件清单 + 检索式记录 + 审计日志。

```json
{
  "results": [
    {"pubno": "CN206012680U", "title": "联动控制折叠稳定减震婴儿车",
     "ref_type": ["Y"], "relevant_claims": ["1"], "paired_with": ["CN216734442U"],
     "basis": "公开 F3/F4；区别点 F5/F6", "similarity": 0.93, "hit_by": ["kw_prox", "cls_1"],
     "dates": {"priority": "2015-06-30", "filing": "2015-06-30", "publication": "2017-01-04", "grant": null}},
    {"pubno": "CN216734442U", "title": "可联动折叠的婴儿车座椅及婴儿车",
     "ref_type": ["Y"], "relevant_claims": ["1"], "paired_with": ["CN206012680U"],
     "basis": "公开 F5/F6；区别点 F3/F4", "similarity": 0.71, "hit_by": ["kw_1"],
     "dates": {"priority": "2021-11-02", "filing": "2021-11-02", "publication": "2022-06-10", "grant": "2022-06-10"}}
  ],
  "sort_rule": "similarity DESC（ref_type 为法定类别标注列，非排序键）",
  "ref_type_disclaimer": "类别为检索阶段预标注（相关程度初判）；最终认定以逐特征比对（claim chart）与 OA 答复为准",
  "ref_type_counts": {"X": 0, "Y": 2, "A": 10},
  "min_results": 10,
  "search_log": {
    "strategies_used": ["kw_1", "kw_prox", "cls_1", "cit_1"],
    "final_queries": ["…"],
    "databases": ["patsnap", "google_patents"],
    "recall_probe": {"seeds": ["CN210734263U"], "hit": true},
    "y_pairing_check": "passed",
    "audit_counts": {"queries_sent": 23, "hits_shown": 412, "docs_cited": 12},
    "degraded_strategies": ["cit_1(引文字段无权限→Google Patents)"],
    "timestamp": "2026-09-04T20:30:00+08:00"
  }

}
```

**prompt 要点**：
- 输出「对比文件清单」：公开号 + 标题 + 引用类型（可多值）+ **涉及权利要求** + 配对文献 + 命中策略 + 相似度，**按相似度从高到低排序**（相似度 = 语义路相似分（如有）+ 区别特征覆盖度 + 命中策略数综合评定，无语义分时按特征覆盖度排序并在审计日志注明「排序依据：特征覆盖」）。**排序键与类别是两个维度**——排序用相关度，类别用法定符号；不得把 X/Y/A 当作排序键或"成果量"刻度（反例 #20）。
- **类别声明（v1.2.2，必备）**：清单头部必须写明「引用类型为**检索阶段预标注**（相关程度初判），依据为摘要/权利要求层面的特征覆盖；最终类别认定以逐特征比对（claim chart）与 OA 答复为准」。同时给出 X/Y/A 各类件数；**若 X = 0，须显式写明「未检出单独即可否定独立权利要求的文献」**——X=0 是正常且有价值的结论，不得为凑数硬派。
- **Y 配对校验（v1.2.2，必备）**：清单中每篇 Y 必须在同一 `relevant_claims` 下另有至少一篇 Y 与该篇配对；交付前逐篇核对，出现"孤立 Y"即回退重判（补配对文献或按实际程度改判 A）。
- **数量下限（v1.2.1）：清单至少 10 件**（`docs_cited` ≥ 10）。不足 10 件时依次放宽补检：去 AND 限定 / 换上位词 / 补同义词与英日文词 / 扩大分类号层级，以 A 类背景技术文献补足到 10 件；补检过程记入审计日志。补检后仍不足 10 件（如技术领域过窄），**不得硬凑**——如实输出实际数量并在清单头部标注「⚠️ 召回不足：仅 N 件（原因：……）」，交用户确认是否接受。`[VERIFY]` 单列文献不计入 10 件下限。**补足件数不得通过把 A 拔高为 X/Y 实现**（反例 #20）。
- **三计数审计（v1.0.0）**：`queries_sent`（发出检索调用数）/ `hits_shown`（工具返回并浏览过的文献数）/ `docs_cited`（最终列入清单数），三数必须真实填写，量化"看了多少、用了多少"。**v1.1.0 起三数直接取自脚本输出**：`queries_sent`=`run_strategies.py` 的 `api_calls`（含 verify/family 脚本调用数）、`hits_shown`=audit 的 `hits_shown`、`docs_cited`=最终清单条数。
- 保留完整检索式与数据库来源，保证可复现、可追溯；审计日志含召回探针结果、降级策略记录（`degraded_strategies`）、`[VERIFY]` 单列文献（如有）。
- **边界（本 skill 到此为止）**：**只做检索**。引用类型是**检索阶段预标注**（相关程度初判），`basis` 只写"公开了哪些特征 / 区别点是什么"，**不写**"因而显而易见"这类推理链，不画 claim chart（逐特征定位公开位置）、不展开新颖性/创造性论证、不写意见陈述书——那些是 `patent-office-action` 的职责。输出对比文件清单后即结束。

**用户可读交付模板（v1.2.2，JSON 之外必须同时输出本表）**：

```markdown
## 对比文件清单（共 N 件：X x / Y x / A x / R x / P x…；N ≥ 10，按相似度降序）

> 引用类型为**检索阶段预标注**（相关程度初判，依据为摘要/权利要求层面的特征覆盖）；
> 最终类别认定以逐特征比对（claim chart）与 OA 答复为准。
> Y 类均已成对（见「配对文献」列）。X 类 x 件；若为 0 → 写「未检出单独即可否定独立权利要求的文献」。

| # | 公开号 | 标题 | 类别 | 涉及权利要求 | 配对文献 | 相似度 | 优先权日 | 公开日 | 命中策略 | 判定依据（公开特征 / 区别点） |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | CN106574955A | 使用由表面线圈和体线圈同时接收的磁共振数据的表面线圈灵敏度校正 | Y | 1 | US20230314535A1 | 0.93 | 2014-07-24 | 2017-04-19 | N1 | 公开 F1/F6；区别点 F2/F4/F5（无 B1+ map、未推定 WBC 接收场） |

[VERIFY] 待核实文献（不计入统计，不占 10 件下限）：<公开号或线索描述 + 无法核实原因>

## 检索审计
- 数据源 / 最终检索式 / 三计数（queries_sent / hits_shown / docs_cited）
- 排序依据（语义相似分 or 特征覆盖）/ 补检记录（为凑足 10 件而放宽的策略，如有）
- **类别分布（X/Y/A/R/P…）与 Y 配对校验结果**
- 召回探针结果 / 降级策略 / 截止日约束（如有）
```

> 排序按相似度降序——**排序键 ≠ 类别**：X/Y/A 是法定"内容相关程度"符号，既不是排序主键也不是成果刻度。`类别` 列按 S5 法定定义填写，`P`/`O`/`D` 用 `P,X` 这类并列形式（`ref_type` 用数组）。四日期列按 S0 场景可精简（查新/无效至少保留优先权日+公开日；FTO 换为授权日+法律状态列）。清单不足 10 件时必须显性标注召回不足原因，禁止硬凑。

## 5.5 失败模式与回退（if-then 三段式）

每个失败场景按「触发条件 → 一线修复 → 仍失败兜底」三级处理，禁止静默跳过或卡死。调用速率/重试统一遵守 §4.2 工具调用纪律：

| 触发条件 | 一线修复 | 仍失败兜底 |
|---|---|---|
| PatSnap 返回 `67200005`（余额不足） | 提示用户充值积分（$100≈1 万积分） | 切换 Espacenet / Google Patents 兜底检索 |
| PatSnap 返回 `67200004`（接口无权限） | 确认该接口是否在套餐内，换有权限的接口 | 同上兜底 + 记录「该策略未执行」 |
| 命中数 > 200 | S4 收窄：加限定词、分类号下位、截词 | 换「平衡」档策略，拆主题分别检索 |
| 命中数 < 20 | S4 放宽：去 AND 限定、换上位词、补同义/英文/日文词 | 标记「低召回风险」，询问用户是否接受 |
| S6 清单不足 10 件 | 放宽补检：去 AND 限定、换上位词、扩分类号层级，以 A 类背景技术文献补足到 10 件，补检过程记入审计日志（**不得把 A 拔高为 X/Y**） | 如实输出实际数量，清单头部标注「⚠️ 召回不足：仅 N 件（原因）」，禁止硬凑，交用户确认 |
| 检索阶段派不出 X（单篇文献总缺必要技术特征） | 如实写「X = 0」，并给出最接近的 Y 类及其组合配对关系 | 属正常且有用的结论，直接交付；禁止为"显得有成果"硬派 X（反例 #20 / #22） |
| 清单出现「孤立 Y」（同项权利要求下无配对文献） | 回退重判：补配对 Y，或按实际相关程度改判 A | 记入审计「Y 配对校验未通过 → 已改判」 |
| 把"特征覆盖多 / 很像"当作 X 的判定依据 | 回 S5 三条硬纪律：X 须"**单独**即可否定该项权利要求" | 无依据者改判 Y/A，并在 `basis` 写明区别点 |
| 语义路 P008 失效（67200004） | 走「语义路」一节第 2/3 档：AI_SUM 字段 + 近义 OR 爆炸 | 标注「P008 真语义未用，已用 AI_SUM 字段替代」 |
| 引文路接口缺失 | 用 Google Patents cited-by / citing 抓取 | 标记「引文策略部分覆盖」，由其余五路（含同族反查）兜底 |
| 全 AND 命中被通用词带偏 | S4 块检索渐进：拆块、单独 count、给组合档 | 标记「该组合档偏向」，换邻近算符收窄 |
| 同族（P014 `family`）seed 反查 | 种子未命中 → 先取同族判断是否别国文本漏检 | 用同族关键词补路重跑；同族也全无 → 判定「现有策略未覆盖」，标记召回风险交用户确认 |
| LLM 记忆命中文献无法核实 | 经 `search "PN:..."` / bibliography 二次核实 | 标 `[VERIFY]` 单列，不混入正式清单，不计入统计 |
| 四日期信息缺失（无法判 E/P/法律状态） | 用 bibliography 取数补齐 priority/filing/publication/grant | 标注「日期未核实」，该文献降级为 A 类待人工确认 |
| CPC / FI / F-Term 无数据或字段代码报错 | 核对字段代码（以 search_helper 为准），换 IPC 检索 | 标注「日本分类未覆盖」，用日文关键词档 kw_ja 兜底 |
| 术语库查无该词 | LLM 补全该维（区分翻译库 vs 技术同义词库） | 标记 `verified_by_terminology_db: false`，交用户人工确认 |
| 召回探针：seed 未命中任何策略 | 反向拆解 seed 的 IPC/CPC/关键词/引文，补策略重跑 | 记录「该 seed 现有策略未覆盖」，标注召回风险 |

## 6. 交互模式

采用**分步确认式**，而非一步到位。每个关键决策点必须显性标记 🔴 CHECKPOINT，未经用户确认**禁止**进入下一步：

| 阶段 | AI 动作 | 🔴 CHECKPOINT（用户确认点） |
|---|---|---|
| S0–S1 | 输出「场景 + risk_mode + 已知 seed 清单 + 特征拆解 + 竞争主体线索草案」 | 🛑 STOP：确认场景、增删要素、改主题、调 IPC、补竞争对手、补 seed 后再进 S2 |
| S2 | 输出三语词表（含上位/下位/功能/截词/分类） | 🛑 STOP：确认点选/删词/加词（含日文词、截词、分类号）后再进 S3 |
| S3–S4 | 跑四必跑+三备选策略 + 试检 + 召回探针 + 块检索渐进 + 同族反查 | 🛑 STOP：确认命中数对照表、seed 命中结果、组合档、选定策略后再精读 |
| S5–S6 | 精读标注 + 输出清单 | 🛑 STOP：确认对比文件清单无误后结束（不画 claim chart、不做判断） |

每步之间设「回退」：任一步确认后可返回上一步修改，避免错误累积。

## 7. 验收指标体系

把「智慧芽 Eureka X 检出率 81%」平移成可量化自测标准：

| 指标 | 定义 | 目标 |
|---|---|---|
| 召回率 | 已知强对比文件进入 top 30 的比例 | ≥ 80%（对标 81%） |
| 精确率 | top 30 中真正强相关的占比 | ≥ 50% |
| 策略覆盖率 | 单案是否命中引文 / 分类 / 申请人 / 同族策略带来的增量现有技术 | 每案至少 1 条来自引文或分类或申请人或同族 |
| 块查准梯度 | S4 是否输出「渐进收敛 + 组合档」（单块 count → 全 AND → 组合档） | 100%（关键词路必出块检索档，防被通用词带偏） |
| 种子命中率 | S4 召回探针中 seed 被至少 1 条策略命中的比例 | 100%（漏了必须补策略） |
| 同族覆盖率 | 高相关文献是否均做了同族反查（P014 family） | 100%（对 top 相关文献必跑同族） |
| 来源可核实率 | S6 清单中公开号经工具返回/二次核实的比例（`[VERIFY]` 不计入） | 100%（反幻觉底线，原则 #9） |
| **类别标注合规率（v1.2.2）** | S6 清单中带 `relevant_claims` + `basis` 的 X/Y 标注比例 | 100%（无权利要求号或无依据的 X/Y 标注 = 不合格，反例 #21） |
| **Y 配对通过率（v1.2.2）** | 同项权利要求下每篇 Y 均有 ≥1 篇配对 Y 的比例 | 100%（"孤立 Y" 必须回退改判，§5.5） |
| **X 类抗审性** | 标 X 的文献能否"单独"覆盖该权利要求的全部必要技术特征 | 100%（缺任一特征即降为 Y/A，禁止按"覆盖多"派 X，反例 #20） |
| 日期完整率 | E/P/FTO 相关文献是否记录四日期并按场景选对基准日 | 100%（§5.1） |
| 可复现性 | 凭审计日志（含三计数）能否重建检索结果 | 100% |

**自测方法**：收集 20 个已办结 OA 案（已知强对比文件），让 skill 盲跑，统计强对比文件是否进 top 30。方法与你做的双源交叉验证一致。可用 `scripts/recall_test.py` 自动化盲跑（见下）。

## 8. 召回率自测脚本（P2）

`scripts/recall_test.py`：给定测试集（seed 专利 + 对应检索式），逐条跑 PatSnap 检索，检查 seed 是否进 top N，输出召回率 / 精确率 / 种子命中率报表。

```bash
PY=/Users/work/.workbuddy/binaries/python/envs/default/bin/python
$PY ~/.workbuddy/skills/patent-search/scripts/recall_test.py \
  --tests ~/.workbuddy/skills/patent-search/recall-tests.example.json \
  --top 30
```

测试集格式（参照 `recall-tests.example.json`，替换为你真实的已办结 OA 案件）：
```json
{
  "cases": [
    {
      "case_id": "OA-192402",
      "seed_pn": "JP5989172B2",
      "strategies": [
        {"id": "kw_1", "query": "(TACD_ALL:(髋关节 OR 股骨)) AND (TACD_ALL:(定位 OR 对准))"},
        {"id": "cls_1", "query": "IPC:A61B34/20 AND TACD_ALL:导航"}
      ]
    }
  ]
}
```

## 9. 落地路线图

| 阶段 | 交付 | 状态 |
|---|---|---|
| **P0** 打通数据源 | PatSnap key 权限 / Espacenet / Google Patents 兜底 | ✅ |
| **P0** 骨架 SKILL.md | 六段结构 + JSON schema + prompt 模板 | ✅ |
| **P0** 三语词扩展 | 中/英/日 ×（core/synonym/hyponym/hypernym）+ 功能/效果/截词 + 分类号（IPC/CPC/FI/F-Term） | ✅ v0.3.0 |
| **P0** 七路检索（四必跑+三备选） | 关键词/分类/语义/申请人 必跑 + 引文/同族反查/NPL 备选 + 种子反查 | ✅ v1.2.0 |
| **P0** NPL 可选路 | 期刊/万方/超星/百度学术/Google Scholar | ✅ v0.3.0 |
| **P1** 召回探针 | S4 seed 反向验证闭环 | ✅ v0.2.0 |
| **P1** 块检索+渐进式 | §5.0 拆块 + 单块 count + 渐进收敛 + 组合档（对齐 Hiro） | ✅ v0.5.0 |
| **P1** 结果清单 | 对比文件清单 + 检索式 + 审计日志 | ✅ |
| **P2** 召回率自测 | `recall_test.py` 20 案盲跑 + 指标报表 | ✅ v0.2.0 |
| **P0** 反幻觉来源纪律 | 原则 #9 + 反例 #17 + S5/S6 落地 + `[VERIFY]` 单列 | ✅ v1.0.0 |
| **P0** 日期纪律 | §5.1 四日期区分 + 按场景选法律相关日期 + 反例 #18 | ✅ v1.0.0 |
| **P0** seed 锚定前置 | S0 必问已知对比文件，第一轮进引文/同族路 | ✅ v1.0.0 |
| **P1** 工程纪律 | §4.2 速率/重试 + 三计数审计 + risk_mode + landscape 时间线 | ✅ v1.0.0 |
| **P0** 规则-示例一致性 | S3 示例 TACD_ALL+route、cutoff_date 承载、S5/S6 四日期 schema、块判定澄清、多权项处理、S6 Markdown 模板 | ✅ v1.0.1 |
| **P0** 脚本化反幻觉 | build_queries / run_strategies / verify_docs / family_expand 四脚本 + 原则 #10 + 反例 #19 + §4.3 纪律 | ✅ v1.1.0（四脚本均已实测） |

## 9.5 对智慧芽 Hiro 工作流的逆向（v0.5.0 参考）

**背景**：智慧芽 Hiro 智能体的查新工作流为「①输入与总结技术要点 → ②技术特征提取 → ③检索要素提取 → ④检索执行（语义 + 块检索渐进 + 引文网络）→ ⑤特征对比表」。以下是其可借鉴 / 需警惕之处，已部分吸收进 v0.5.0。

**值得借鉴（已吸收）**：
| Hiro 机制 | 本 skill 对应 | 状态 |
|---|---|---|
| 块检索渐进（S1~S4 独立开合 + 组合档） | §5.0 块检索 + 渐进式检索（独立规范） | ✅ v0.5.0 |
| 引文网络（CITECITEDBY 545 条） | 引文路（因套餐限权限降级，走 Google Patents） | ⚠️ degraded |
| 语义检索（整段权利要求 SEMANTIC） | 语义路（P008，v1.1.1 起已开通可执行） | ✅ 已恢复 |
| 特征对比表（Claim Chart，X/A 逐特征） | 本 skill **刻意不做**，属 patent-office-action 职责 | ⛔ 边界 |
| 检索要素表（中英同类/扩展词 + 分类号） | S1+S2 检索要素表 | ✅（本 skill 更全，含日文+FI/F-Term） |

**需警惕（本 skill 不照搬）**：
1. **Hiro 只做中英文，缺日文**——本案是 JP 系翻译体（被检体/固定架/支撑臂），Hiro 全程无日语关键词，等于丢掉整个 JP 局。本 skill 三语扩展是显著优势。
2. **Hiro 分类号偏浅**——只给 G01T1/20、A61B6/00、H05G1/00，漏本案关键散热/屏蔽分类（H05K7/20、G21F1/00）。本 skill 的 IPC/CPC 上下位校准更准。
3. **Hiro 把效果词/功能词混进 `$SEN` 同句**——导致六路全 AND 后命中 45 条全是燃气轮/换热非 X 射线专利（查准崩坏）。本 skill「纯效果词不进 AND」铁律是对的。
4. **Hiro 的语义路/引文路强依赖内网权限**——当前 PatSnap 套餐 P008 已开通（2026-09-07 实测），但 CITECITEDBY 仍不可用，**不能假设能跑**，须按「数据源状态」表诚实降级。

## 9.6 代做清单 / 待办（v0.5.0）

> **本清单只收录「当前实现不了、但技术上可行」的优化项**。每条已实测确认卡点（权限 / 额度 / 数据源 / 内网），标注**解锁前置条件**与**兑现后动作**。已实现的不在此列。当前版本以「同族反查 + TACD_ALL/AI_SUM 字段」为可落地抓手，**引证字段（CITECITEDBY）仍不可用**。

### 类别一：需 PatSnap 套餐/权限升级（最高价值）

| # | 待办项 | 卡点（实测） | 解锁前置 | 兑现后动作 |
|---|---|---|---|---|
| T1 | ~~**真语义检索**（Hiro 强项）~~ ✅ **已兑现（v1.1.1，2026-09-07）** | P008 实测已开通；历史卡点为参数名误用（`query_text`→68300004 误判无权限） | 已解锁 | sem_1 已恢复可执行；整段权利要求 `text` 直接语义检索 top30；AI_SUM 字段降为补充精调 |
| T2 | **引文路（后向/前向）** | `CITECITEDBY:` 报 `68300004` 语法错误；`reference_cited` 返回 0 条 | 开通引文/被引接口 | S3 `cit_1` 恢复 `live`；种子专利双向展开（前向 citing + 后向 cited-by + 二级）；替换「Google Patents 手动抓取」 |
| T3 | **引文网络字段标准** | 无标准字段代码可查（search_helper 未覆盖） | 智谱/智慧芽提供 CITE 字段文档 | 按官方字段语法构建 `CITECITEDBY:(US9513266B2 OR ...)` 批量引文查询 |

### 类别二：需数据源补齐（中等价值，多为免费公开）

| # | 待办项 | 卡点 | 解锁前置 | 兑现后动作 |
|---|---|---|---|---|
| T4 | **NPL 非专利文献自动检索** | 当前仅按需人工接入期刊/万方/超星 | 打通知网/万方/百度学术 API 或代理 | S3 `npl_1` 从可选变默认；方法/材料/标准类案件强制跑期刊论文 + 教科书 + 标准时序校验 |
| T5 | **日语同义词/上下位词库** | 术语库.csv 是「日汉翻译对照」，非技术同义词 | 接入 JPO 术语库 / 日文 IPC 定义 / WIPO 日文词 | S2 日文维度从「翻译校验」升级为「技术同义词+上下位」，覆盖 FI/F-Term 更彻底 |
| T6 | **FI / F-Term 覆盖缺失** | 字段代码以 search_helper 为准，未系统接入 | 核对日方分类号映射表 | S3 `cls_jp` 从「日文关键词兜底」升级为「真 FI/F-Term 检索」，减少 JP 局漏检 |

### 类别三：需内网/环境（智慧芽工作流对齐）

| # | 待办项 | 卡点 | 解锁前置 | 兑现后动作 |
|---|---|---|---|---|
| T7 | **特征对比表（Claim Chart）** | 本 skill 刻意不做（属 patent-office-action 边界） | 无硬权限，纯能力整合 | 若决定闭环：在 S6 后新增 S7 自动生成逐特征 X/A 对比表，复用 patent-formal-review 的四维度框架 |
| T8 | **相似专利接口** | P008 之外无相似专利 API | 智慧芽提供 similar-patent 接口 | S4 语义路替代第二档「相似专利兜底」从跳过升级为真调用 |
| T9 | **批量引文/同族去重合流** | 当前单次 P014 调用，多 seed 需逐条 | 批量接口 / 循环计费优化 | S4 同族反查 + 引文路合并为「同族+引文网络」一体化反查脚本 |

### 类别四：低优先级 / 需人工决策

| # | 待办项 | 卡点 | 解锁前置 | 兑现后动作 |
|---|---|---|---|---|
| T10 | **`cit_1` 是否彻底移除** | 现为占位 `degraded`，防误跑空查询（sem_1 已于 v1.1.1 恢复可执行，不再适用本条） | 用户拍板（保留占位 vs 移出默认） | 若移除：从默认策略数组剔除，改为「仅用户明确要求且额度允许时尝试」 |
| T11 | **召回率盲跑测试集扩充** | `recall_test.py` 需 20 真实 OA 案 | 用户提供已办结案例集 | 填充 recall-tests.example.json + 跑盲跑出召回率/精确率报表 |
| T12 | **「防辐射」术语语义二义性** | 可能实指 EMI/电磁屏蔽或光屏蔽 | 用户核实本案术语 | 按其实际含义补关键词二次检索，并标注术语决策记录 |

---

**代做清单使用规则**：
1. 每条待办必须标注「实测卡点 + 解锁前置」，**禁止假设权限已开**。
2. 解锁某条后，从本清单移除并更新「数据源状态」表 + 版本号（+0.0.1）。
3. 未解锁前，对应策略须按「数据源状态」表诚实降级，不得假装执行。

## 10. 快速开始（示例）

```
用户：帮我查新 CN115842053A 的权利要求
→ S0：识别为 novelty，高召回，语言 zh/en/ja；必问「是否已有相关对比文件」得 seed 清单；定 risk_mode
→ S1：输出特征拆解草案（主题+要素+IPC+竞争主体线索），请用户确认
→ S2：输出三语词表（含日文词、上位/下位词、英文截词、IPC/CPC/FI），请用户增删
→ S3：词表喂 build_queries.py 生成四必跑+三备选策略（含块结构、PBD 约束）；seed 第一轮即进引文/同族路
→ S4：run_strategies.py 试检各策略命中数 + 召回探针 + 块检索渐进 + family_expand.py 同族反查，收窄/放宽/补策略/出组合档
→ S5：分层精读，按《审查指南》第二部分第七章 12「检索报告」的法定符号标注引用类型（X/Y/A/R/P/E/T/L，每条须带 relevant_claims + basis，Y 须成对）；候选清单过 verify_docs.py（四日期 + 幻觉拦截，查无此号进 [VERIFY]）
→ S6：输出对比文件清单（Markdown 模板 + JSON）+ 检索式 + 审计日志（三计数取脚本记账），到此结束
```

# 脚本全量速查表（`scripts/`）

> 各脚本详细参数请直接运行 `python3 scripts/<脚本>.py --help`。

## 1. 文档读取、段对齐与语言检测

| 脚本 | 作用 |
|---|---|
| `source_guard.py` | 本机 Word 源文件只读/占用风险体检、解锁、副本准备与 md5 自证 |
| `check_holders.py` | 收尾读写句柄体检（排查 `editor_sdk` 跨天占用） |
| `docx_to_text_subsup.py` | `.docx` → 纯文本（保留上下标/角标与 `--halfwidth` 段号归一） |
| `para_mark.py` | 说明书段落号解析、自动补号与锚点对齐共享实现 |
| `claim_mark.py` | 权利要求分节与权项起始标记共享实现 |
| `realign_spec_numbering.py` | 译文段号与原文不一致/无段号时按锚点重挂段号 |
| `check_para_alignment.py` | 文档相似度与段对齐核验（`_align_check` / `_align_gate`） |
| `oa_numbering.py` | OA 模式预处理：自动给无段号 OA 文本加【NNNN】段号 |
| `lang_detect.py` | 语种与语言对自动检测 |
| `langpairs.py` | 6 个支持语言对的能力档与检查项降级矩阵（唯一事实来源） |
| `textnorm.py` | 全角数字归一、数字提取与统一分句共享模块 |

## 2. 术语提取、对齐与增强（含 Step 1.A 可选）

| 脚本 | 作用 |
|---|---|
| `extract_candidates_ja.py` | 日文原文术语候选提取 |
| `extract_candidates_zh.py` | 中文原文术语候选提取 |
| `extract_candidates_en.py` | 英文原文术语候选提取 |
| `extract_candidates_llm.py` | LLM 并行术语发现提示词生成与合并（Step 1.A 可选） |
| `score_candidates.py` | 候选术语 DC-value 评分（Step 1.A 可选） |
| `filter_by_llr.py` | LLR 通用词自动过滤（Step 1.A 可选） |
| `score_collocations.py` | PMI 固定搭配识别（Step 1.A 可选） |
| `align_terminology.py` | v4.7 术语表按译文实际写法对齐并写 `.internal_terminology.sha256` 锁定 |
| `slim_terminology.py` | 术语表瘦身（削减 agent 共享上下文，输出 `_terminology_slim.md`） |
| `update_terminology.py` | 合并用户上传术语表与冲突标注 |

## 3. 预扫描、Briefing、切批与回收

| 脚本 | 作用 |
|---|---|
| `run_prescan.py` | **默认预扫描统一入口**：并行运行全部预扫描脚本并分 scope 落盘 |
| `pattern_rules.py` | 句式规则与重复片段检测共享实现 |
| `pre_scan.py` | 句式译法一致性与句子级冗余扫描 |
| `check_terms.py` | 术语审计统一入口（一次切分产出 `_term_consistency` 与 `_term_count_mismatch`） |
| `check_term_consistency.py` | 术语译法一致性底层模块（由 `check_terms.py` 调用） |
| `count_term_occurrence.py` | 术语频次对账底层模块（由 `check_terms.py` 调用） |
| `risk_segment_selector.py` | 说明书风险段落预选与权利要求强制项清单 |
| `detect_structure_risks.py` | 日→中可规则化结构风险句预筛 |
| `deterministic_checks.py` | 数字/编号/引用/上下标/成对符号/全半角/工序/限定语确定性检查 |
| `detect_jp_chars.py` | 日文新字体残留确定性扫描 |
| `check_antecedent.py` | 权利要求「所述」引用基础逐路径初筛 |
| `align_sentences.py` | 句级锚点 DP 对齐、漏译缺口检测与句索引 `_sentence_index_*.csv` |
| `scan_template_sentences.py` | 模板句关系词扫描 |
| `generate_briefing.py` | 将 4 类预扫描产物压缩为 `_briefing_{spec|claims}.md` |
| `align_paragraphs.py` | 段落按内容锚点对齐（输出 `_para_align_{scope}.json/csv`） |
| `split_pair_batches.py` | 段对/项对切批（含 `--overlap 10` 与本批术语子表） |
| `merge_pair_verdicts.py` | A1 批次裁决回收、缺判闸门与引文核验 |
| `run_a1_collect.py` | **A1 回收一条命令**（自动汇总 spec/claims 批次与跨段遍） |
| `detect_parallel_variants.py` | 同源异译 / 平行句型分歧候选检测 |

## 4. 校验、仲裁、复核与报告交付

| 脚本 | 作用 |
|---|---|
| `emit_issues.py` | TSV → 标准 issues JSON 组装与校验 |
| `stat_file.py` | 查看文件行数、字段与样例 |
| `diagnose.py` | 过程诊断四合一（`status` / `fields` / `counts` / `gaps`） |
| `verify_src_text.py` | `src_text` / `trans_text` 逐字真实性核验 |
| `verify_src_text_oa.py` | OA 模式专用子串级真实性核验 |
| `verify_coverage.py` | 段级/项级/检查项/句级/跨段遍/确定性候选覆盖核销校验 |
| `merge_issues.py` | B 前置确定性预处理（M 越界过滤 + 跨 agent 去重） |
| `fill_source_context.py` | B 回原文核证（整段原文/译文上下文 + `src_quote` 核对） |
| `fill_revisions.py` | Method B 结构化改后（`replacements` / `after_text`）生成与确定性校验 |
| `sample_clean_paragraphs.py` | C 抽样审计分层抽样 |
| `check_cross_consistency.py` | 说明书 vs 权利要求交叉一致性检查 |
| `audit_rejections.py` | B 驳回记录三要素审计与未完成驳回回流 |
| `flag_single_source.py` | 单源条目与驳回复核送审包打包 |
| `apply_single_source_review.py` | 独立复核结论按 id 回填、去重标记与分档（支持 `--no-dedup`） |
| `apply_scorer_v2.py` | 零依赖纯 Python 打分器 v2 后置二值分栏器（搭配 `scorer_v2_model.json`，硬护栏保护，由门户 `review_b` 自动调用） |
| `fewshot_retriever.py` | B 复核动态贴例检索器（从人工判例库按类型与 2-gram 相似度检索 Top-3 正例+Top-3 反例，严格跨案排除防泄漏，注入 user 消息开头保住 Prefix Cache） |
| `apply_hard_rules.py` | 100% 客观硬错直通闭环器（全角字母数字、双横线不等号 ≧/≦、日文汉字/平假名残留、译文独有括号未闭合、重复标点直通主表，由 `apply_scorer_v2.py` 自动调用） |
| `route_weight.py` | 各路实测命中率、路权重与展示门槛 |
| `pattern_merge.py` | 病句定级下限与同型合并（支持 `no_dedup`） |
| `rank_issues.py` | 「影响 × 确信度」双维六栏排序（支持 `--no-dedup`） |
| `build_review_data.py` | 生成 `_review_data.json`（含三色锚点、Method B 改后、体例栏，支持 `--no-dedup`） |
| `generate_html_report.py` | 注入 `assets/report_template.html` 产出交付 HTML |
| `finalize_report.py` | **收尾一条命令**：覆盖率校验 → 复核重填 → 六栏排序 → 报告数据 → HTML → 口径断言 |

## 5. 测试、回归与分支同步

| 脚本 | 作用 |
|---|---|
| `acceptance_check.py` | 逐项验收测试集 |
| `selftest_pipeline.py` | 端到端脚本与闸门回归自测 |
| `golden_check.py` | 六栏映射与模板口径离线金标校验 |
| `test_claim_mark.py` | `claim_mark.py` 单元测试 |
| `test_para_align.py` | `para_mark.py` 对齐单元测试 |
| `test_fill_source_context.py` | `fill_source_context.py` 单元测试 |
| `test_template_render.py` | HTML 报告模板与前端渲染单测（依赖 `_web_layer/test_unify_elsewhere.js`） |
| `regress_align.py` | `align_sentences.py` 回归闸门 |
| `probe_align.py` | HTML 报告版面无头浏览器探针 |
| `check_skill_doc.py` | `SKILL.md` 与文档健康检查 |
| `sync_aat.py` | `patent-proofreading` ↔ `patent-proofreading-aat` 三方基线双向同步工具 |

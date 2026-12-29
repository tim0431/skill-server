---
name: patent-proofreading-aat
slug: ntdjp-patent-proofreading-aat
displayName: 专利译文综合校对工具 · AAT句段直传版
version: "1.1.1"
summary: patent-proofreading 的 AAT 句段直传独立分支（供「专利门户助手」插件调用）：接收 AAT 已对齐句段列表，通过 aat_prepare.py 跳过 Word 导出、段号补齐与段落重匹配，并将 aat_segment_map.json 嵌入交付 HTML 供插件按句段/权项直达定位；支持 JP/CN/WO/US 任意分节排布（含前置摘要与「权利要求」标题）、全链路 --no-dedup 不折叠重复条目、A1 跨段遍（review_cross）与 Method B 结构化改后（fill_revisions）；其余判据、预扫描与参考文档与主技能通过 sync_aat.py 双向同步。
license: MIT
author: spy
contact: tims0431@gmail.com
description: AAT 句段直传专用独立分支（patent-proofreading-aat，供「专利门户助手」插件调用）：接收 AAT 已对齐句段 JSON（in/file1.json），经 aat_prepare.py 直接生成对齐文本与 aat_segment_map.json，跳过 docx 导出与段落重匹配；全链路保留逐处问题（--no-dedup 不跨 agent/同型折叠），支持 Method B 结构化改后（replacements/after_text）与六栏三色高亮 HTML 交付，嵌入句段映射供插件直接定位采纳。与主技能共用核心脚本与判据，由 sync_aat.py 双向同步维护。
metadata:
  emoji: 🧩
  category: 专利校对
  integrates: []
  supersedes:
    - patent-translation-review
    - patent-spec-review
    - patent-claim-review
    - patent-terminology-manager
---

# 专利译文综合校对专家 · AAT 句段直传版

> 本技能是 `patent-proofreading` 的 **AAT 独立分支**：
> - **独有/分叉文件（仅 4 个）**：`SKILL.md`、`scripts/aat_prepare.py`、`scripts/merge_issues.py`、`scripts/finalize_report.py`。
> - **共享文件**：其余全部脚本、参考文档与报告模板均与主技能共用，通过 `scripts/sync_aat.py` 双向同步。

---

## 0. 门户路径与 AAT 来料契约

- 门户运行时当前目录即任务目录：直接用 `in/…`、`out/…`；不要 `cd` 或用 `pwd`/`ls`/`find` 探路。
- **本分支脚本路径前缀**：`/skills/patent-proofreading-aat/scripts/<脚本>.py`（以下简写为 `SC=/skills/patent-proofreading-aat/scripts`；不要写相对路径 `scripts/...` 或主技能路径）。
- **工具名固定**：`review_paths`、`review_cross`、`review_b`、`review_c`、`review_verify`、`send_progress`、`wait_for_user`、`run_command`、`read_file`、`write_file`。
- **静默汇报**：除 Step 0 首报、术语表就绪、以及收尾汇总外，**禁止**向用户刷屏中间命令输出；不暴露脚本名与内部参数。
- **AAT 来料格式**：`in/file1.json` 为插件提交的 `aat-segments` JSON，包含 `segments: [{id, idx, src, trg}, ...]`（已由 AAT 保证句段一一对应）；如有 `in/file2.csv` 为 AAT 当前术语表。
  - **跳过** `docx_to_text_subsup.py`、`para_mark.py`、`check_para_alignment.py`、`realign_spec_numbering.py`、`align_paragraphs.py`。
  - **任意分节排布**：`aat_prepare.py` 采用状态机分节，自动兼容 JP（说明书→权利要求→摘要→附图）、CN/WO（封面→摘要→权利要求→说明书）、US/PCT（权利要求→说明书→摘要）排布，并自动规范权利要求分节标题。
  - **不折叠重复条目（AAT 策略）**：`merge_issues.py` 不做跨 agent 去重，`finalize_report.py` 全链路自动透传 `--no-dedup` 给 `apply_single_source_review.py`、`rank_issues.py`、`build_review_data.py`，确保 AAT 逐句段定位不丢条目。
  - **禁止把原文当成已定稿译文**：严禁编造或篡改 `src_text` / `trans_text` / `src_quote`（详阅 `references/source-guard.md`）。

---

## 1. 全流程总览（AAT 直传路径）

```
Step 0  aat_prepare.py（句段 JSON → 原文/译文 + _para_align + aat_segment_map.json）
   ↓
Step 1  术语表提取 / 对齐锁定（internal_terminology.md + _terminology_slim.md）
   ↓
Step 2  并行预扫描 run_prescan.py（spec + claims 分别落盘，不互覆）+ generate_briefing.py
   ↓
Step 3  切批 split_pair_batches.py + 并行多路审阅（A1/A2/M/T）+ A1 回收 run_a1_collect.py + A1 跨段遍 review_cross
   ↓
Step 4  B 交叉仲裁（merge_issues 不去重 → review_b，需核证时用 fill_source_context）
        + C 抽样审计（sample_clean_paragraphs → review_c）
        + 交叉一致性（check_cross_consistency）
   ↓
Step 5  单源与驳回独立复核（audit_rejections → flag_single_source → review_verify）
   ↓
Step 6  Method B 结构化改后（fill_revisions）+ 收尾一次成型（finalize_report --no-dedup + 嵌入 aat_segment_map.json）
```

---

## 2. Step 0 — AAT 来料适配（必须第一步执行）

```bash
SC=/skills/patent-proofreading-aat/scripts
python3 $SC/aat_prepare.py --input in/file1.json --workdir out --case-no {案号}
```

产出（全部落在 `out/`）：
- `原文.txt` / `译文.txt`（合并全文，供 `build_review_data.py` 拆分）
- `原文_spec.txt` / `译文_spec.txt`（剥离原文段号后按句段顺序重编 `【1】..【S】`，两侧同号）
- `原文_claims.txt` / `译文_claims.txt`（保留权项标记与标准分节标题）
- `_para_align_spec.json` / `_para_align_claims.json`（合成 `matched`，`score=1.0`，`aat_direct=true`）
- `aat_segment_map.json`（`spec`/`claims`/`claimsHead`/`abstract`/`drawings` 与 AAT `segId` 映射；最终由 `finalize_report.py` 嵌入 HTML，插件据此直接定位回 AAT）

> 若 `specCount == 0` 仅跑 `claims` 侧；若 `claimCount == 0` 仅跑 `spec` 侧。

---

## 3. Step 1 — 语言对、术语表提取与对齐锁定

### 3.1 语言对矩阵
| 语言对 | 支持等级 | 备注 |
|---|---|---|
| `ja>zh`、`zh>ja` | 完整 | 全流程 + 全确定性检查 |
| `en>zh`、`zh>en` | 部分降级 | 跳过日文新字体与日→中结构预筛 |
| `zh>de`、`en>de` | 部分降级 | 跳过日文专用检查 |

### 3.2 术语提取、对齐锁定与瘦身
```bash
SC=/skills/patent-proofreading-aat/scripts
# 1. 检测语种 & 提取候选（按原文语种选用 extract_candidates_ja / en / zh）
python3 $SC/lang_detect.py out/原文.txt out/译文.txt
python3 $SC/extract_candidates_ja.py out/原文.txt --translation out/译文.txt -o out/candidates.csv
# 2. 对齐锁定（自动读 out/candidates.csv、out/原文_*.txt、out/译文_*.txt，写 out/internal_terminology.md 与 .internal_terminology.sha256）
python3 $SC/align_terminology.py --dir out --candidates out/candidates.csv -o out/internal_terminology.md
# 3. 如有 AAT 术语表 in/file2.csv，aat_prepare 已自动转为 out/用户术语表.md，align_terminology 会自动并入（无需再调 update_terminology.py）
# 4. 术语表瘦身（-w 指定工作区，无需重复拼 out/ 前缀；产出 out/_terminology_slim.md）
python3 $SC/slim_terminology.py -w out --stats
```
> 对齐后自动写入 `.internal_terminology.sha256` 锁；后续严禁未经重新对齐擅改术语表。后文 `{术语表}` 指 `out/_terminology_slim.md`（若存在）否则 `out/internal_terminology.md`；脚本参数 `--terminology` 一律传原表 `out/internal_terminology.md`。

---

## 4. Step 2 — 并行预扫描与简报生成

按有效 scope（`spec` / `claims`）各跑一次统一入口 `run_prescan.py`（内部自动多线程并行并按 scope 分文件落盘，双 scope 互不覆盖）：

```bash
SC=/skills/patent-proofreading-aat/scripts
python3 $SC/run_prescan.py \
  --src out/原文_spec.txt --trans out/译文_spec.txt \
  --terminology out/internal_terminology.md --scope spec -o out
python3 $SC/run_prescan.py \
  --src out/原文_claims.txt --trans out/译文_claims.txt \
  --terminology out/internal_terminology.md --scope claims -o out
```

生成双 scope 简报（供 A2 与后续复核；参数与实际脚本 CLI 严格一致）：
```bash
python3 $SC/generate_briefing.py \
  --pre-scan out/_pre_scan.csv \
  --term-count out/_term_count_mismatch_spec.csv \
  --term-consistency out/_term_consistency_spec.csv \
  --risk-segments out/_risk_segments_spec.json \
  --src-spec out/原文_spec.txt --trans-spec out/译文_spec.txt \
  -o out --output-name _briefing_spec.md

python3 $SC/generate_briefing.py \
  --term-count out/_term_count_mismatch_claims.csv \
  --term-consistency out/_term_consistency_claims.csv \
  --risk-segments out/_risk_segments_claims.json \
  --src-claims out/原文_claims.txt --trans-claims out/译文_claims.txt \
  -o out --output-name _briefing_claims.md
```

---

## 5. Step 3 — 切批、四路独立审阅（A1 / A2 / M / T）与 A1 跨段遍

### 5.1 切批（含重叠上下文与本批术语子表；术语表参数为 `--glossary`）
```bash
SC=/skills/patent-proofreading-aat/scripts
python3 $SC/split_pair_batches.py \
  --align out/_para_align_spec.json --src out/原文_spec.txt --trans out/译文_spec.txt \
  --glossary out/_terminology_slim.md --scope spec --overlap 10 -o out
python3 $SC/split_pair_batches.py \
  --align out/_para_align_claims.json --src out/原文_claims.txt --trans out/译文_claims.txt \
  --glossary out/_terminology_slim.md --scope claims --overlap 10 -o out
```
> 产出 `out/_pair_batches/` 与 `out/_pair_batch_index_{spec|claims}.json`。

### 5.2 四路并行审阅（`review_paths`）
按门户工具 `review_paths(action="start" → "collect")` 一次性并发调度 A1（段对逐对裁决）、A2（风险聚焦）、M（单语通读，不读原文）、T（术语语义审计）：
- **A1 判据**：`references/reading-methods.md` + `references/sentence-semantic-agent.md`（七维关系 + 四类高危句型「管辖核对法」+ 同档措辞不报 + 忠实优先于清晰）。每对必须给 `没问题`/`有问题`，缺判会被回收脚本拦截。
- **A2 判据**：重点核查 `_briefing_{scope}.md` 中的预扫描命中、术语不一致、频次不符、确定性候选与风险段落。
- **M 判据**：`references/mono-readthrough-agent.md`（不看原文，只查中文语病/缺失成分/指代不清/格式标点）。
- **T 判据**：核查术语译法分歧与跨段一致性。

### 5.3 A1 回收与跨段汇总遍（`review_cross`）
```bash
SC=/skills/patent-proofreading-aat/scripts
python3 $SC/detect_parallel_variants.py -w out
```
随后调用门户工具 `review_cross` 对 A1 全量问题做**跨段汇总遍**（识别跨段不统一、平行句分歧与 `unify_items`），再用一条命令完成回收：
```bash
python3 $SC/run_a1_collect.py -w out
```

---

## 6. Step 4 — B 交叉仲裁、C 抽样审计与交叉一致性

### 6.1 B 前置预处理（AAT 不去重）与仲裁
```bash
SC=/skills/patent-proofreading-aat/scripts
python3 $SC/merge_issues.py -w out -o out/_dedup_issues.json
```
> 注意：AAT 分支的 `merge_issues.py` 故意不做跨 agent 合并，每条报告各自成组，确保每处句段都能独立定位。

调用门户工具 `review_b` 逐组仲裁（若 B 需查原文整段上下文或核对引文，由 `fill_source_context.py -w out --requests ... -o out/_b_source_context.json` 提供；确定性候选必须逐条处置写入 `out/_det_dispositions.json` 或采纳进对应 issues JSON）。

### 6.2 C 抽样审计与说明书/权利要求交叉一致性
```bash
SC=/skills/patent-proofreading-aat/scripts
python3 $SC/sample_clean_paragraphs.py -w out
python3 $SC/check_cross_consistency.py \
  --spec-issues out/agentA1_spec_issues.json out/agentA2_spec_issues.json \
  --claim-issues out/agentA1_claims_issues.json out/agentA2_claims_issues.json \
  -t out/internal_terminology.md --case-no {案号} --json -o out/_cross_consistency.json
```
调用 `review_c` 对抽样干净段做防漏检复查（只查须对照原文的漏检问题，含 A1 低检出批次补抽）。

---

## 7. Step 5 — 驳回审计与单源独立复核

```bash
SC=/skills/patent-proofreading-aat/scripts
python3 $SC/audit_rejections.py --merged out/merged_issues.json --rewrite
python3 $SC/flag_single_source.py \
  --merged out/merged_issues.json \
  --src-spec out/原文_spec.txt --trans-spec out/译文_spec.txt \
  --src-claims out/原文_claims.txt --trans-claims out/译文_claims.txt \
  -o out
```
- `audit_rejections.py`：核验 B 驳回记录的三要素（理由、原文依据、译文依据），未齐备者回流待确认。
- `flag_single_source.py`：打包单源条目与待复核驳回包，调用 `review_verify` 独立复核（结果落盘 `out/_review_*.json`）。

---

## 8. Step 6 — Method B 结构化改后与收尾交付

### 8.1 结构化「改后」修订（Method B）
每条成立且非原文缺陷的问题，优先在 JSON 中给出：
- `replacements: [{"old": "现译中的精确唯一原片段", "new": "替换后片段"}]`（最优先，确保精准替换且不改动无关文字）；
- 仅当整句句式重组时才输出完整无省略号的 `after_text`。

由 `fill_revisions.py` / `build_review_data.py` 做确定性校验（确认 `old` 在现译中精确唯一命中），在报告中优先渲染高亮改后文本。

### 8.2 收尾一条命令（AAT 自动 `--no-dedup` + 嵌入 `aat_segment_map.json`）
```bash
SC=/skills/patent-proofreading-aat/scripts
python3 $SC/finalize_report.py -w out --case-no {案号}
```
`finalize_report.py` 串行完成 6 步并强制口径自洽：
1. `verify_coverage.py`（核销段数/权项数/检查项/句级/跨段遍/确定性候选；若存在未处置确定性候选，返回 `undisposed_det_candidates` 供补写 `_det_dispositions.json` 后重跑，**校验未过绝不输出 HTML**）
2. `apply_single_source_review.py --no-dedup`（按 id 回填复核结论，**不做同型/重复折叠**）
3. `rank_issues.py --no-dedup`（按「影响 × 确信度」双维六栏排序，不读旧 A/B/C 分级）
4. `build_review_data.py --no-dedup --terminology out/internal_terminology.md`（生成 `_review_data.json`，附三色锚点、Method B 改后与体例栏）
5. **AAT 3.5 步**：自动将 `out/aat_segment_map.json` 嵌入 `_review_data.json["aat_segment_map"]`
6. `generate_html_report.py` + 五组数字口径断言 → 产出交付件 `out/{案号}-revisions.html`

> 过程排障随时可用：`python3 $SC/diagnose.py {status|fields|counts|gaps} -w out`

---

## 9. 参考文档与脚本索引（按需阅读）

| 文档 | 何时读 |
|---|---|
| `references/scripts/INDEX.md` | 查全部脚本职责与分类 |
| `references/reading-methods.md` | A1/A2 阅读与查漏方法 |
| `references/sentence-semantic-agent.md` | A1 七维语义判据与管辖核对法 |
| `references/mono-readthrough-agent.md` | M 单语通读判据 |
| `references/ja-zh-structure-errors.md` | 日→中结构错误图谱 |
| `references/ja-zh-consistency.md` | 术语与译法一致性判据 |
| `references/translation-rules.md` | 专利翻译通用规范 |
| `references/priority-rules.md` | 问题分级与影响×确信度规则 |
| `references/sampling-audit.md` | C 抽样审计规范 |
| `references/source-guard.md` | 原文真实性防幻觉硬约束 |
| `references/design-rationale.md` | 防漏检与六栏排序设计依据 |
| `references/troubleshooting.md` | 常见异常与排障 |
| `references/changelog.md` | 近期版本变更记录 |

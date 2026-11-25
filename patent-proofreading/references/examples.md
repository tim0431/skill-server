# 示例

> 本文件从 SKILL.md 拆出：需要参照输出样例时再读。


## Examples

### Example 1: 整案综合校对（完整模式）

**用户输入：**
> "帮我校对这个专利译文，案号 JP-CN-2026-001，原文和译文都包含说明书和权利要求书。"

**执行：**
```
Step 0.1: 询问模式 → 用户选择"完整模式"
Step 0: 检测到说明书 + 权利要求书 → scope = full
Step 1: 初始化内部术语表（不输出文件）
Step 1.5+1.6+1.7: 预扫描八脚本并行 → _pre_scan.csv + _term_consistency.csv + _risk_segments.json + _term_count_mismatch.csv
                  + _structure_risks.csv + _deterministic_checks.csv + _alignment_gaps.csv
                  + _jp_chars.csv + _antecedent.csv
Step 1.8: 生成 briefing → _briefing_spec.md + _briefing_claims.md
Step 2+3（完整模式）:
  Round 1（6路并行）:
  - A1_spec（段对分批·v4.1.0 起）：先对齐切段对，分批逐对裁决（每对必须答「没问题/有问题」），
    再用「跨段汇总」遍合并（输出含 coverage 核销）
  - A2_spec(briefing+确定性候选+对齐缺口)：说明书风险聚焦审阅
  - A1_claims(全文)：权利要求全文独立审阅（输出含 coverage 核销）
  - A2_claims(briefing)：权利要求独立审阅
  - M_spec(仅译文)：说明书单语通读——中文语体/指代/标点（输出**不含** sentence_review）
  - M_claims(仅译文)：权利要求单语通读——同上
  Step 3a.5: src_text 验证 + coverage 核销校验 → _src_verify.json + _coverage_verify.json
  Step 3a.6: B 前置确定性预处理（M 越界过滤 + 跨 agent 去重）→ _dedup_issues.json
  Round 2+2.5（B ∥ C 并行）:
  - B：6份A/M输出 + 2份briefing + 核销违规 → 交叉仲裁合并
  - C：抽样8段独立审计 → 漏检密度
Step 4: 交叉一致性检查（脚本化）→ _cross_consistency.json
Step 5: 生成报告（含`sampling-audit.md`）
  - text: workspace/JP-CN-2026-001-full-review.md + revisions.md
  - html: build_review_data.py → _review_data.json → report.html
```

### Example 2: 整案综合校对（快速模式）

**用户输入：**
> "帮我校对这个专利译文，案号 JP-CN-2026-002，快点就行。"

**执行：**
```
Step 0.1: 询问模式 → 用户选择"快速模式"
Step 0: 检测到说明书 + 权利要求书 → scope = full
Step 1: 初始化内部术语表（不输出文件）
Step 1.5+1.6+1.7: 预扫描八脚本并行 → _pre_scan.csv + _term_consistency.csv + _risk_segments.json + _term_count_mismatch.csv
                  + _structure_risks.csv + _deterministic_checks.csv + _alignment_gaps.csv
                  + _jp_chars.csv + _antecedent.csv
Step 1.8: 生成 briefing → _briefing_spec.md + _briefing_claims.md
Step 2+3（快速模式）:
  Round 1（2路并行）:
  - A2_spec(briefing)：说明书风险聚焦审阅（唯一校对 agent，输出含 coverage 核销）
  - A2_claims(briefing)：权利要求独立审阅（唯一校对 agent）
  ⚠️ v3.2.16：快速模式**不启用 M 路**——M 必须读译文全文，与「只读 briefing」的模式定义冲突。
     代价：「中文本身读不通」一类缺陷（多层「的」字定语链/指代歧义/全半角混用）零覆盖。
  Step 3a.5: src_text 验证 + coverage 核销校验
  Step 3a.6: B 前置确定性预处理（跨 agent 去重；快速模式无 M，越界过滤不适用）→ _dedup_issues.json
  Round 2+2.5（B ∥ C 并行）:
  - B：2份A输出 + 2份briefing + 核销违规 → 交叉仲裁合并
  - C：抽样审计（快速模式同样适用）
Step 4: 交叉一致性检查（脚本化）→ _cross_consistency.json
Step 5: 生成报告（含`sampling-audit.md`）
  - text: workspace/JP-CN-2026-002-full-review.md + revisions.md
  - 报告中注明"快速模式"
```

### Example 3: 只有说明书（或文件名指示为说明书）

**用户输入：**
> "这次只校说明书。"

**执行：**
```
scope = spec（文件名判断）
Step 0.2 内容复核：扫描转换后文本中的权利要求书标题行
  ├─ 未检测到 → scope 维持 spec
  └─ 检测到 → 自动升级 scope = full，向用户汇报
输出：
  - workspace/{案号}-full-review.md
  - workspace/{案号}-revisions.md
```

### Example 4: 只有权利要求书

**用户输入：**
> "请按読点逐句校对这个权利要求译文。"

**执行：**
```
scope = claim
输出：
  - workspace/{案号}-full-review.md
  - workspace/{案号}-revisions.md
```

### Example 5: OA 翻译校对（OA 模式）

**用户输入：**
> "校对这个 OA 译文，中文原文和日文译文都在，D1 是 JP2004313234A，D2 是 CN110216649A。"

**执行：**
```
Step 0: 文件名/内容检出"审查意见通知书" → scope = oa
Step 0.1: 询问模式 → 用户选择"完整模式"
Step 0.5: 跳过（OA 不分割）
OA-1: 术语表 = terminology-ja.md 固定审查术语 + 本申请技术术语（中文→日文方向）
OA-2: oa_numbering.py 编号 → 预扫描（pre_scan / risk_segment / count_term / deterministic_checks / align_sentences，跳过 detect_structure_risks）→ _briefing_oa.md
OA-C C1~C2: 提取引用清单（D1/D2 + 引用位置）→ 展示清单（不阻塞），用户已提供 D1 直接用；
  D2 未提供 → 自动 oa_cited_download.py 下载（含日文同族 JP2020-XXXXXX）
OA-4 Round 1（3路并行）:
  - A1_oa(全文)：OA 专属清单审阅（审查术语/法条编号/引用完整性/文体…）
  - A2_oa(briefing)：风险聚焦审阅
  - AC(引用核查)：D1/D2 引用段落三方核对（OA中文 ↔ 译文 ↔ 日文原文）
  Step 3a.5: src_text 验证 + coverage 核销校验（-s 原文_oa_numbered.txt）
  Step 3a.6: B 前置确定性预处理（跨 agent 去重；OA 无 M，越界过滤不适用）→ _dedup_issues.json
Round 2+2.5（B ∥ C 并行）:
  - B：A1_oa + A2_oa + AC 输出 + briefing → 交叉仲裁 + 引用核查覆盖度校验
  - C：对 OA 自动段落抽样独立审计 → 漏检密度
Step 4: 跳过
Step 5: 报告含`cited-consistency.md`
  - workspace/{案号}-full-review.md（含引用核查章节）
  - workspace/{案号}-revisions.md
```

---


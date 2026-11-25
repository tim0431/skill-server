# 金标回归集（gold fixtures）

> **用途**：沉淀历史漏检实证，skill 升级后回归验证"已知问题是否仍能检出"，防退化。
> 这是反幻觉方法论中「种子锚定」的 recall 版：verify_src_text 管 precision（不输出假问题），金标集管 recall（不漏真问题）。

## 目录结构

```
references/gold-fixtures/
├── README.md          ← 本文件
├── TEMPLATE.json      ← fixture 模板（复制后填写）
└── fixtures/
    └── {案号}-{序号}.json   ← 每个漏检实证一个文件
```

## 何时新增 fixture（P0-2 漏检回流通道）

每案校对**交付后**，若人工/客户/用户事后发现漏检问题，随手新增一个 fixture（1~2 分钟）：

1. 复制 `TEMPLATE.json` 到 `fixtures/{案号}-{序号}.json`
2. 填写原文/译文片段（逐字复制，遵守 src_text 纪律）与期望 issue
3. 填写 `layer_missed`（哪一层没兜住）：
   - `script` — 预扫描/确定性脚本规则没覆盖（→ 应转化为新脚本规则）
   - `A` — A agent 双漏（读到了没发现）
   - `B` — 检出了但被 B 误驳回（旧记为 `BC`，v3.2.10 更名）
   - `briefing` — 风险段落标记遗漏导致 A2 未聚焦
4. 同步在 `_calibration.json` 的 `post_delivery_misses` 中记一笔（见 SKILL.md Step 6）

## 回归验证流程（skill 升级后执行）

1. 遍历 `fixtures/*.json`，对每个 fixture 的 `src_text`/`trans_text` 片段：
   - 若 `layer_missed = script`：跑对应预扫描/确定性脚本，确认规则命中
   - 若 `layer_missed ∈ {A, B, briefing}`：用 A agent prompt（当前 SKILL.md 版本的
     任务清单）单独审该片段，确认 `expected_issue` 被检出
2. 任何一个 fixture 检不出 → 本次升级存在 recall 退化，修复后再合入
3. 结果记录在 fixture 同目录 `_regression_log.md`（追加一行：日期/版本/通过数/失败数）

## 判定标准

fixture 的 `expected_issue` 中 `level`、`type`、核心 `description` 语义被检出即算通过；
suggestion 措辞差异不算失败。

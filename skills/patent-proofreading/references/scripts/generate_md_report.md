# generate_md_report

- 所属步骤：5.7
- 脚本：`generate_md_report.py`

## 一句话

**v3.6.0（新增）** `format=text` 的两份 md 产物（`{案号}-full-review.md` / `{案号}-revisions.md`）生成器

## 完整说明（原文）

**v3.6.0（新增）** `format=text` 的两份 md 产物（`{案号}-full-review.md` / `{案号}-revisions.md`）生成器。此前该格式只在 SKILL.md 里定义、无脚本，靠模型手写，多次出现两份 md 计数与 `_final_issues_all.json` 对不上。本脚本从 `_final_issues_reviewed.json` 一次生成两份，**计数与分档直接取自同一份 JSON**；revisions.md 按复核后分档分节（必须改／建议改／单源·复核维持／单源·复核降级／原文待确认／C级规范 + 留档档），每节五栏表；full-review.md 另含执行摘要（四个数 + 单源复核计数 + B 阶段真实边界 + 路权重表）、交叉一致性、抽样审计、重复登记、说明与局限

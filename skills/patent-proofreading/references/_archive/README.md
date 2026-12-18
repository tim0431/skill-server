# 归档说明（_archive）

本目录存放已从主流程退役的 reference 文件，仅作历史回溯，**不再被 SKILL.md 或脚本引用**。

归档时间：2026-08-31（skill v2.20.4）

## 归档清单与原因

| 文件 | 归档原因 |
|------|---------|
| `spec-sync.md` | 描述已废弃的 `workspace/terminology/{案号}-terminology.md` 旧术语表机制，已被 `references/术语库.csv` 单一数据源取代（见 changelog 2.20.0） |
| `review-checklist.md` | 大部分内容已内联进 SKILL.md；残留的 `workspace/terminology` 旧机制引用已过时 |
| `three-role-framework.md` | 「三角色迭代」框架已被 SKILL.md 的 A1/A2/BC 四 agent 流程取代 |
| `ja-zh-issues.md` | 术语/动作/引用表达已并入 `ja-zh-consistency.md`；结构问题已并入 `ja-zh-structure-errors.md` |
| `language-issues.md` | 中英独有内容（冠词/单复数/二外校对）已并入 `translation-rules.md` 5.8 节 |

## 如需恢复

直接将文件移回 `references/` 根目录，并在 SKILL.md 中补回对应引用即可。

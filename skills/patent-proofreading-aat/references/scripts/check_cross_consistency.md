# check_cross_consistency

- 所属步骤：4
- 脚本：`check_cross_consistency.py`

## 一句话

说明书 vs 权利要求交叉一致性

## 完整说明（原文）

说明书 vs 权利要求交叉一致性。**v3.4.7**：md 报告不再渲染「权利要求新增术语」表（属术语表维护，不进报告），且组非空时**不给**「✅ 已全部回写」的结论；`total_issues` 与 stdout 汇总同口径剔除该类，避免打印「共发现 N 项问题」而报告写「✅ 未发现」的自相矛盾。**v3.3.8** 修 4 个叠加缺陷（`terminology_notes` 只认一种形态 / issue 类型用 `==` 精确匹配 / 表格行丢空单元格致列错位 / 输出键名与页面端不匹配），并新增第 4 组检查「术语表未落实」与 `extraction_stats` 自证块、`uncomparable`（无从比对 ≠ 一致）口径。**双键名输出**，改这里必须同步 `runner.build_agent_report()` 与 `build_review_data.build_consistency_items()`

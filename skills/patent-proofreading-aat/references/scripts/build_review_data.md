# build_review_data

- 所属步骤：5
- 脚本：`build_review_data.py`

## 一句话

**v3.4.7** 生成 HTML 报告数据

## 完整说明（原文）

**v3.4.7** 生成 HTML 报告数据。v3.4.7：默认**剔除「建议回写到术语表」类条目**（`WRITEBACK_ACTION` + `is_terminology_writeback()`；只认「开头即该动作」，不做关键词包含，避免误删描述里含「术语表」的真·译文问题），加 `--include-writeback` 开关可恢复。v3.4.6：修 `reason_short()` 的 42 字越界（截断留 1 字给文末「…」，修前「截满 42 + 补省略号」会得 43 字）。v3.4.5：新增 `reason_short`（一句话原因，≤42 字）与 `src_hl`（原文列要着色的日文锚点）两字段 + `--terminology`；`discovered_by`/`route_class` 一并落盘供卡片分档。v3.4.1：`build_section()` 段落/权项键含 str（摘要类）时 `sorted()` 不再 TypeError 崩掉整份报告，改按 (类型序号, 数值, 字符串) 排序

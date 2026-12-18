# verify_coverage

- 所属步骤：3a.5
- 脚本：`verify_coverage.py`

## 一句话

**v3.4.1** coverage 核销校验（v3.4.1：`checked` 范围写法容错——`"1-41 + 摘要"` 这类带中文补注/加号连接的写法不再被解析成空集而误报全段未核销

## 完整说明（原文）

**v3.4.1** coverage 核销校验（v3.4.1：`checked` 范围写法容错——`"1-41 + 摘要"` 这类带中文补注/加号连接的写法不再被解析成空集而误报全段未核销；C 抽样审计角色豁免段落全覆盖校验并计入 `sampling_exempt_agents`）：① A 输出的 checked 范围与 items_executed 对照原文实际数校验（v3.1.0 防漏检）；② **v3.2.14 句级核销**——读句索引取 `needs_review=1` 配对级 ID 作分母，校验 `coverage.sentence_review` 是否覆盖（未销号 → `sentences_unreviewed`；缺字段 → `sentence_review_missing`），**无索引时整体跳过**（旧流程零回归）

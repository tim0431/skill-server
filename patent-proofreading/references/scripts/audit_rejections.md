# audit_rejections

- 所属步骤：0.9
- 脚本：`audit_rejections.py`

## 一句话

**v4.2.3（新增）** 驳回记录审计与归一：从 `rejected`/`rejected_log`/`dismissed` 等六种历史键名收集驳回，逐条判定**三要素**（位置／依据／类型）是否齐备

## 完整说明（原文）

**v4.2.3（新增）** 驳回记录审计与归一：从 `rejected`/`rejected_log`/`dismissed` 等六种历史键名收集驳回，逐条判定**三要素**（位置／依据／类型）是否齐备；`--rewrite` 归一为 `rejected_log`，**未完成者回流为 `issues[*].status="待确认"`（不删除条目）**；`--strict` 存在未完成驳回则 exit 3。实测 5 个真实案卷：齐备率 12/13、9/10、4/5、6/7、5/5

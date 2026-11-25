# route_weight

- 所属步骤：5.6
- 脚本：`route_weight.py`

## 一句话

**v3.4.3（新增）** 各路路权重计算 + 展示门槛标注：按 `discovered_by` 算每路「参与数 / 其中 A/B 级数 / 命中率」（**用本案例实测值，不套用他案经验值**），并给每条 issue …

## 完整说明（原文）

**v3.4.3（新增）** 各路路权重计算 + 展示门槛标注：按 `discovered_by` 算每路「参与数 / 其中 A/B 级数 / 命中率」（**用本案例实测值，不套用他案经验值**），并给每条 issue 打 `route_class`（main / mono_hint / mono_dropped）与 `weight`。输出 `_route_weight.json`（统计，stdout 同时给出可直接粘进报告执行摘要的 markdown 表）与 `_final_issues_weighted.json`（标注后的 issues，报告生成器读这份）。**只算与标，不改级别、不删条目**——M 是唯一覆盖中文可读性的路，漏检责任在路、不在条目

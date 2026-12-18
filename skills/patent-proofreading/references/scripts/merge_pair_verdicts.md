# merge_pair_verdicts

- 所属步骤：1.95b
- 脚本：`merge_pair_verdicts.py`

## 一句话

**v4.1.0（新增）** 裁决回收：① 缺判墙——索引里每对必须恰被裁决一次，`--require-full` 时 exit 2 并写 `_pair_coverage_{scope}.json`

## 完整说明（原文）

**v4.1.0（新增）** 裁决回收：① 缺判墙——索引里每对必须恰被裁决一次，`--require-full` 时 exit 2 并写 `_pair_coverage_{scope}.json`；② 台账 `_pair_ledger_{scope}.csv`（kind/verdict/dims/issue 数）；③ 引文核验——`src_text`/`trans_text` 必须落在**该对所属段**内，不实者剔除并记 `unverified`；④ 合成 `agentA1_{scope}_issues.json`（唯一进 glob 的成品），`coverage.total` 仍填**原文段数**（填 pair 数会让 verify_coverage 全量误判），另附 `pair_review` 与 `sentence_review`。**v4.1.0 回写** `src_verified`/`trans_verified`/`pair_kind`（引文本脚本已按所属段核验过），供 `build_review_data` 的证据门槛与 `route_weight` 的路由识别使用；`--cross` 并入跨段汇总遍的 `_cross_para_{scope}.json`（术语漂移/附图标记首现/所述引用基础/平行句型，逐对覆盖不到的部分）

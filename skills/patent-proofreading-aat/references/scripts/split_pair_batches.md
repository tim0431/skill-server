# split_pair_batches

- 所属步骤：1.95a
- 脚本：`split_pair_batches.py`

## 一句话

**v4.1.0（新增）** 段对切批：读 `_para_align_{scope}.json`，把每对实体化为 `P0001…` 并写送审批 `_pair_batches/{scope}_pNN.md`

## 完整说明（原文）

**v4.1.0（新增）** 段对切批：读 `_para_align_{scope}.json`，把每对实体化为 `P0001…` 并写送审批 `_pair_batches/{scope}_pNN.md`。批内含判据 A/B/C、段对原文与译文全文、该批待判句；`kind` 非 1:1 者各带处置提示；`matched` 但**锚点弱且译文/原文长度比 <0.45 或 >2.2** 时标「**配对存疑**」（只用 score 会误伤：正确配对的 score 常低至 0.0，长度比却稳定在 0.6~0.9；真错配的形态是长度严重失衡）。批次按 `--batch-size`（默认 60）与 `--max-chars`（默认 24000）双闸断批

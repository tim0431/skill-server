# align_sentences

- 所属步骤：1.5d
- 脚本：`align_sentences.py`

## 一句话

**v3.3.9** 句级对齐漏译缺口检测：锚点（数字/拉丁/术语/**序数**）+单调 DP 对齐，**有共享锚点者自动核销**

## 完整说明（原文）

**v3.3.9** 句级对齐漏译缺口检测：锚点（数字/拉丁/术语/**序数**）+单调 DP 对齐，**有共享锚点者自动核销**；进 CSV 交 A2 判定的是 strong/weak/extra 缺口 **+ v3.2.14 新增 `alignment_pair_lowconf`**（配对成立但锚点依据薄弱：`conflict` 零交集 / `one_side` 单边丢锚）。**v3.3.9**：序数锚点归一把 `第1`/`第１`/`第一` 收成同一锚点；`needs_review` 收紧为「只看正面证据」（只 `conflict` + 「仅原文侧有锚点」强制；`no_anchor` 与「仅译文侧有锚点」不强制）。**第二产物**：句索引 `_sentence_index_{scope}.csv`——逐句 `status`/`needs_review`/`pair_id`/**`evidence`**，为句级核销提供**客观分母**（治段内漏译盲区），`evidence` 列让「0 条待复核」自证成因

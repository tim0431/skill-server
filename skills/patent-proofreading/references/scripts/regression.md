# regression

- 所属步骤：6
- 脚本：`regression.py`

## 一句话

**v3.2.20** 金标回归自动化：遍历 `gold-fixtures/fixtures/*.json`，对 `layer_missed=script` 跑确定性检测（num_parity / jp_chars），对…

## 完整说明（原文）

**v3.2.20** 金标回归自动化：遍历 `gold-fixtures/fixtures/*.json`，对 `layer_missed=script` 跑确定性检测（num_parity / jp_chars），对 A/B/briefing 层标「需 LLM 回归」，追加 `_regression_log.md`——防 skill 升级后的 recall 退化（verify_src_text 管 precision、金标集管 recall）

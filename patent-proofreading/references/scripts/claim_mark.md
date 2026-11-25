# claim_mark

- 所属步骤：通用
- 脚本：`claim_mark.py`

## 一句话

**v3.3.0** 权项起始标记的**唯一实现**（无 CLI，供 runner 与各脚本 import）

## 完整说明（原文）

**v3.3.0** 权项起始标记的**唯一实现**（无 CLI，供 runner 与各脚本 import）。6 条按强→弱排列的标记正则：`【权利要求N】/【請求項N】/【権利要求N】`、`[权利要求N]`、`（附记N）`、`附記N`、裸 `【N】`（日文补正书）、`N、/N.`；**样式单一化**（一份文稿并列主权项与附记两份清单时，取首个出现的样式，防权项号互相覆盖）；**弱标记分场景**（`N、`/`【N】` 只在已确认权项区内启用）；`N.` 加 `(?![0-9])` 挡小数。对外 API：`match_claim` / `claim_mark_end` / `split_claims` / `split_claims_list` / `split_spec_claims` / `find_claims_section` / `pick_style`。**改这里即改动 runner 与全部 8 个脚本的口径**，改后必须跑 `test_claim_mark.py`

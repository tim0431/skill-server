# flag_single_source

- 所属步骤：5.5
- 脚本：`flag_single_source.py`

## 一句话

**v3.6.0** 单源条目识别 + 独立复核送审包生成：按 `discovered_by` 路数分档（多路 / 单源），输出统计（`_verify_single_source.json`）、**五包全覆盖**的送审包…

## 完整说明（原文）

**v3.6.0** 单源条目识别 + 独立复核送审包生成：按 `discovered_by` 路数分档（多路 / 单源），输出统计（`_verify_single_source.json`）、**五包全覆盖**的送审包（`_verify_bundle_{A,B,C}.md` 说明书按级别分档 + `_verify_bundle_claims.md` 权项专属（带原文 + `scope_risk` 专项）+ `_verify_bundle_original.md` 原文类）与序号↔issue_id 索引。**送审包必须连原文一起给**——只给中文会让复核员分不清「译文缺陷」与「原文如此」，实测正是因此才把 3 条原文既有表述误判为 B 级。**v3.6.0 修两处静默降级**：① 原只出 B/C 两档，案号 233623 实测 69 条单源中 **11 条从未进包**（7 条 A 级译文问题 + 4 条原文类）；② 原只读 `paragraph`/`issue_id`，而 agent 实测产出 `para_no`/`id`，导致送审包位置全落成「（未标位置）」、原文译文全落成「（未取到）」且**脚本不报错**

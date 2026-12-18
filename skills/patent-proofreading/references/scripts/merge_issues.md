# merge_issues

- 所属步骤：3a.6
- 脚本：`merge_issues.py`

## 一句话

**v3.2.19** B 前置确定性预处理：① M 越界过滤（type 含漏译/错译/误译 → 无原文可证，直接驳回）② 跨 agent 去重（scope+位置+译文引用相似度 ≥0.9 归并，difflib.Sequ…

## 完整说明（原文）

**v3.2.19** B 前置确定性预处理：① M 越界过滤（type 含漏译/错译/误译 → 无原文可证，直接驳回）② 跨 agent 去重（scope+位置+译文引用相似度 ≥0.9 归并，difflib.SequenceMatcher）——只做 100% 确定性的事，评级统一/假阳性判定仍留 B

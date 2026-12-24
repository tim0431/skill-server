# check_skill_doc

- 所属步骤：维护
- 脚本：`check_skill_doc.py`

## 一句话

**v3.2.9** SKILL.md 文档层健康检查（不进校对 pipeline，供改 skill 后自检）：① frontmatter 可被 YAML 解析（治 `键: 值` 形态文本写入标量导致的整个 frontm…

## 完整说明（原文）

**v3.2.9** SKILL.md 文档层健康检查（不进校对 pipeline，供改 skill 后自检）：① frontmatter 可被 YAML 解析（治 `键: 值` 形态文本写入标量导致的整个 frontmatter 崩溃）；② 版本历史表逐行竖线数=4（治行内代码裸竖线断格、缺换行吞并整行）；③ 版本号无未消歧重号（`〔MM-DD〕` 标记者视为已消歧）；④ 引用的脚本确实存在 + 孤儿脚本提示；⑤ 体积预算。**分级：ERROR = 确定损坏 / WARN = 惯例偏离**，`--strict` 可把惯例偏离升为 ERROR。`python3 scripts/check_skill_doc.py [--strict]`（exit 0/1/2 = 通过/ERROR/仅WARN）；无 pyyaml 时自动退化为启发式检查，Python 3.9 亦可运行；`--file <路径>` 可检查其他 skill

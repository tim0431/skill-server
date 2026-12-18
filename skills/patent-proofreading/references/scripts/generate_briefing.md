# generate_briefing

- 所属步骤：1.8
- 脚本：`generate_briefing.py`

## 一句话

**v3.2.13** 预扫描结果压缩为 agent briefing（含 .doc 译文自动编号回退）

## 完整说明（原文）

**v3.2.13** 预扫描结果压缩为 agent briefing（含 .doc 译文自动编号回退）；claims 版表头指针按「spec briefing 是否真实存在」动态生成（claims-only 运行时退回 CSV 指针，不再悬空），合并调用（spec+claims 同进程）发 stderr 警告

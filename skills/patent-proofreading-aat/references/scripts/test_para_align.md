# test_para_align

- 所属步骤：维护
- 脚本：`test_para_align.py`

## 一句话

**v3.3.2** `para_mark.normalize_pair()` 自测（**v3.3.7 随网页版同步**）：四种对齐结局（`exact`/`by-number`/`by-order`/`none`）+ 段…

## 完整说明（原文）

**v3.3.2** `para_mark.normalize_pair()` 自测（**v3.3.7 随网页版同步**）：四种对齐结局（`exact`/`by-number`/`by-order`/`none`）+ 段号样式与单调性 + 全角段号 + 合成段号必须带 `confidence`/`notes` 不得被当原文段号。段号口径是脚本层与报告侧对齐的**隐性硬前置**，失灵时表现为「另一侧整列空白」而不报错，故固化为可执行用例。`python3 scripts/test_para_align.py`，exit 0/1。**v3.4.0 追加纪律**：`none`／`by-order` 两支的「N 段在对侧找不到证据充分的对应段，已单独成行」note **必须中性**——该形状既可能是分段口径不同（非漏译），**也可能是整段缺失／真漏译**（实测 232766 的段 6／28 即属后者），故旧文案「两侧分段口径不同所致，**不是漏译**」已删，改为「**成因未定**……须回两侧核对，两种结论都不许下」

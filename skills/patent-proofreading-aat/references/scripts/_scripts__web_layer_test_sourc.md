# _scripts__web_layer_test_sourc

- 所属步骤：维护
- 脚本：`scripts/_web_layer/test_source_check.py`

## 一句话

**v3.3.10（新增）／v3.4.0（补 [S3b][S3c]）／v3.4.9（夹具改合成件）** **网页层**（`runner.py` + `agents.py`）编排的端到端测试，**不是 skill 脚本的测…

## 完整说明（原文）

**v3.3.10（新增）／v3.4.0（补 [S3b][S3c]）／v3.4.9（夹具改合成件）** **网页层**（`runner.py` + `agents.py`）编排的端到端测试，**不是 skill 脚本的测试**——用桩替换「B 趟 2」，因此**不消耗任何模型额度**；`PF_HARNESS` 指向**网页层目录**（含 `runner.py`／`agents.py`／`scripts/`），不设时按候选表自动找（`/opt/skill-server/proofread` → `~/.workbuddy/skill-server/proofread`，取第一个同时含 `runner.py`＋`agents.py` 的）；`PF_SRV` 指向夹具目录，不设时用本文件同级的 `fixtures/`（**合成件**，逐段自造，只有 3 句测试硬编码的引文逐字保留；`fixtures/gen_fixture.py` 带不变量自检，改夹具前先读它）。工作目录用 `tempfile`，随跑随删。覆盖：**S1** 正常路径（2 条跨段请求 → 取回原文 → 改判 2 条）、**S2** 防幻觉三分支（编造 / 引用过短 / 未给引用 → 一律作废不下发）、**S2b** 送审范围（引文真实但不在范围内 → 不通过，且理由与「疑似虚构」可区分）、**S3** 位置取不到（不阻断、显性记账、不当成「原文为空」）、**S3b（v3.4.0）** 全线取不到 → 报告须给出**成因细分 + B 写下的原始值**（`missing`／`bad_loc`／`unresolved_raw`），**S3c（v3.4.0）** 仅取到单侧 → note 必须**中性**（**断言「不是漏译」不得出现**）——该分支此前**无任何覆盖**，正因如此那句假安慰才活到线上实测；**S4** 索引制（`issue_idx` 越界 → 丢弃并计数，不串行改错条目）、**S5** B 未提问（0 条是**正常结局**，须与「没跑」可区分）、**S6** 追加驳回与修正落地（只改对应 idx）。`python3 scripts/_web_layer/test_source_check.py`（**零参数即可**；`proofread/tests/test_source_check.py` 是 1.4 KB 薄壳，`runpy` 转调本体）；**需 Python ≥ 3.10**（网页层用了 `X \

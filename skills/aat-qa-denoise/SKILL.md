---
name: aat-qa-denoise
version: "1.0.1"
description: 对 AAT 平台导出的 QA 检查结果 JSON 进行去噪（准确率优先，宁可漏滤不可错判），输出可一键回导 AAT 的去噪 JSON（仅将高置信噪声置 ignored=true，不改译文）与精简已忽略噪声清单 HTML 报告。触发词：AAT QA去噪、QA去噪、消除QA噪声、AAT QA。
---

# AAT QA 去噪技能（aat-qa-denoise）

## 适用场景与输入

- **必选输入**：AAT 平台「导出QA结果」生成的 JSON 文件（`AIP-QAR-*.json`）。
- **可选输入**：本案术语表（如 `terms.json`）或团队自定义 QA 忽略白名单 JSON。
- **硬性边界（准确率优先级最高，可适当牺牲覆盖率）**：
  - **只标记 `ignored: true`，绝不修改译文 `trgText`**，也不改动 `warning_id`、`id`、`para_id`、`sid`、`index` 等原字段。
  - **宁保不删**：任何疑似漏译、截断、括号缺失、案內术语不一致、异体字不统一（如「其它」vs「其他」）、权利要求书实词重复、英文拼写存疑或低置信边界条目，一律保留 `ignored: false`。
  - **全案一致但异于 AAT 词库的实词术语**（如 `延伸部` vs 词库 `延在部`、`干蚀刻` vs `干式蚀刻`）：保留 `ignored: false`，归类为 `term_confirm`（供人工确认）。
  - 最终只向用户展示交付件（去噪 JSON + 精简已忽略清单 HTML 报告），过程文件放入临时工作目录不暴露。

---

## 执行步骤

### 第一步：确定性预处理与聚类（Stage 0，0 token）

使用 `run_shell` 运行 `/skills/aat-qa-denoise/scripts/prefilter_and_cluster.py`（输入文件位于 `in/`，如 `in/file1.json`）：

```bash
mkdir -p out/work  # 任务根目录不可写，过程文件放 out/work/（不列入交付件）
python3 /skills/aat-qa-denoise/scripts/prefilter_and_cluster.py "in/file1.json" -o out/work/stage0_result.json
```

如存在用户/团队额外白名单，追加 `--extra-whitelist "<白名单路径>"`。

该脚本会自动完成：
1. **高优保护（`protected_must_fix`）**：识别译文截断（如 `<` 吞字）、括号不成对且原译差值不一致（`10019`）、全/半角（`10007`）、HTML 标签（`10008`）与单句多类非术语并发告警，绝不被自动过滤。
2. **确定性去噪（`auto_ignored`）**：零错判过滤全角小数/日文量词数字误报（R1a/R1b）、日中专利固定体例与附图重复图号（R2）、AAT「只检查最长术语」引发的重叠切分（R3a–R3e，限定词长 ≥ 2 防止单字跨词误撞，兼容 1:N / N:1 聚合术语；纯英文词条跳过机械计数交由 Stage 1 审阅）及已确认白名单（R4）。
3. **剩余聚类（`llm_clusters` + `llm_singles`）**：把剩余术语告警（含 1:1、1:N、N:1 聚合词对）按 `(warning_code, term_src, term_trg)` 聚合成词对簇，非术语告警保留逐条明细。

### 第二步：AI 批量语义复核（Stage 1）

读取 `out/work/stage0_result.json` 中的 `llm_clusters` 和 `llm_singles`（若条目较多，按每批 20–30 个词对簇分批或派子代理并行处理）。

对每个 `cluster` 给出判定 `decision`（三选一，**严格遵守准确率优先：有任何不确定就保留 `must_fix` 或 `term_confirm`**）：
- **`noise`**（标为噪声，`ignored: true`）：
  - 100% 确定无误的通用虚词/助词/连接词同义改写（如 `示→表示`、`よって→因此`、`てもよい→可以`、`について→关于`、`すると、→当…时`、`よりも→高于/低于`、`起因→因…而`、`各々→分别/各自`、`平面視で→在俯视观察时`、`および→以及` 并列增补等）。
  - 译文自然增补的括号注释或合法结构重复（如 `ESC（Electro Static Chuck：静电吸盘）`、`メーカー→制造商`、`能够…能够…`）。
  - 数字/符号的明确等价表达（如 `１サイクル→一个循环`）。
- **`term_confirm`**（术语统一确认，`ignored: false`）：
  - 实词/技术术语在**全案译法一致**，仅与 AAT 词库目标词不同（例如 `延伸部` 统一译「延伸部」而词库为「延在部」，或 `ドライエッチング` 统一译「干蚀刻」而词库为「干式蚀刻」）。
- **`must_fix`**（必须处理，`ignored: false`）：
  - 真正的漏译（如权利要求主题名称缺失、技术特征遗漏）、错译、案內术语不一致（如 `チャック工程` 一处译「夹持工序」他处译「吸盘工序」）、异体字不统一（如「其它」vs「其他」）、权利要求书实词重复、英文拼写存疑（如 `chein`）、漏数字/符号/括号。
  - 若同一词对簇中大多数为噪声但个别句段属于真问题，必须在该簇的 `overrides` 中单独将该 `warning_id` 标为 `must_fix`！

将判定结果写入 `out/work/llm_decisions.json`（用 `run_shell` 落盘；`write_file` 不能写 .py 等脚本，`out/work/` 下的过程文件不列入交付件），格式如下：

```json
{
  "clusters": [
    {
      "cluster_id": "10010__示__所示",
      "decision": "noise",
      "group": "虚词/动词同义改写",
      "reason": "「示している」译为「表示」，符合中文专利表达习惯",
      "overrides": []
    }
  ],
  "singles": [
    {
      "warning_id": "xxxx",
      "decision": "noise",
      "group": "汉字数字等价",
      "reason": "「１サイクル」译为「一个循环」，无技术编号含义"
    }
  ]
}
```

### 第三步：生成交互式确认报告（Stage 2）

使用 `run_shell` 运行 `/skills/aat-qa-denoise/scripts/finalize_qa.py`（用原始 JSON 文件名去后缀作为 `<stem>`；**不要**预生成 `_denoised.json`，由用户在报告内勾选确认后点击「确认并生成 JSON」实时生成下载）：

```bash
python3 /skills/aat-qa-denoise/scripts/finalize_qa.py "in/file1.json" \
  --stage0 out/work/stage0_result.json \
  --decisions out/work/llm_decisions.json \
  --out-html "out/<stem>_qa_report.html"
```

交付给用户的最终文件（仅写入 `out/` 以下一项）：
1. **`<stem>_qa_report.html`**：交互式「QA噪声清单」报告（支持逐条勾选、按组勾选或全选确认，点击「确认并生成 JSON」后生成并下载可回导 AAT 的 `_denoised.json`；未确认不会生成 JSON）。

---

## 反馈与持续学习（可选）

当校对员在 AAT 中复核完去噪 JSON 并重新导出终版 JSON 后，可运行 `/skills/aat-qa-denoise/scripts/diff_feedback.py` 按稳定的 `warning_id` 做 diff：

```bash
python3 /skills/aat-qa-denoise/scripts/diff_feedback.py "out/<stem>_denoised.json" "<人工终版QA_JSON>" -o out/work/feedback_diff.json
```

- 统计噪声去除率（NRR）与真问题漏判率（FNR）；
- 列出所有 `false_negatives`（AI 误删、人工改回的条目）供收紧规则；
- 汇总 `whitelist_candidates`（人工高频忽略的新词对）供确认后写入团队记忆白名单（不改动既有 legacy memory）。

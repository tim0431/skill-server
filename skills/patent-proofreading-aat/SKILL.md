---
name: patent-proofreading-aat
slug: ntdjp-patent-proofreading-aat
displayName: 专利译文综合校对工具 · AAT句段直传版
version: "1.0.0"
summary: 整合术语表维护、说明书校对、权利要求校对三个模块，统一处理日文/英文/中文专利译文的术语一致性、逐句对应、格式问题与交叉一致性，输出共享术语表及全套校对报告；**v4.0.0 补齐中文原文支**（新增 extract_candidates_zh.py，术语提取由「日/英双轨」扩为「日/英/中三轨」，extract_candidates_llm.py 加 --src-lang、filter_by_llr.py 与 score_collocations.py 与 score_candidates.py 加 --lang zh）；支持 OA 翻译校对模式（校对中文审查意见通知书的中→日/英译文，含对比文件引用一致性核查）；内置防漏检体系（段落核销 ledger + 句级核销、单语通读 M 路、确定性数字与编号检查、C agent 抽样审计、句级对齐漏译缺口检测、漏检回流与金标回归集）与防幻觉体系（src_text / trans_text 真实性脚本验证、A 输出必读脚本候选核销）；校对以本申请中文既有文本为最高术语基准；并使用术语表瘦身控制 agent 共享上下文体积。**v4.2.0 起支持 6 个语言对**（`ja>zh` 完整，`zh>ja`/`en>zh`/`zh>en`/`zh>de`/`en>de` 部分；日文专用检查在不适用时明确拒跑）。**v4.1.0 起 A1 改为「先切段对、再逐对裁决」**（原 S 路五个关系维度并入 A1，S 不再单独 spawn；每对必须给 `没问题`/`有问题`，缺判由回收脚本拦下）。逐版本变更明细见文末`references/changelog.md`及 references/changelog-archive.md。
license: MIT
author: spy
contact: tims0431@gmail.com
description: AAT 句段直传专用分支（patent-proofreading 的 AAT 版，供「专利门户助手」插件调用）：接收 AAT 已对齐句段列表，跳过 Word 导出与段落重匹配，报告按句段序号/权项号直接定位回 AAT；判据与主技能一致。专利译文综合校对工具。整合术语表维护、说明书校对、权利要求校对三个模块，统一处理日文/英文专利译文的术语一致性、逐句对应、格式问题与交叉一致性，输出共享术语表及全套校对报告；配套形式审查式的三层校验（脚本预扫描 → A 级双视角审阅 → B 交叉仲裁 + C 抽样审计）。支持 OA 翻译校对模式（scope=oa）：校对中文审查意见通知书的中→日/英译文，核对译文引用内容与对比文件日文原文的术语与表述一致性。术语以本申请中文既有文本为最高基准，避免为对齐日文字面而改动本申请既有用语。逐版本变更明细见文末`references/changelog.md`及 references/changelog-archive.md。
metadata:
  emoji: 🧩
  category: 专利校对
  integrates: []
  supersedes:
    - patent-translation-review
    - patent-spec-review
    - patent-claim-review
    - patent-terminology-manager
---

# 专利译文综合校对专家

统一入口，一个技能统一处理专利译文的术语管理、说明书校对、权利要求校对和交叉一致性检查全流程。

---

## 门户运行时的路径（v4.6.2；仅门户任务，WorkBuddy 本机忽略本节）

- 命令的当前目录就是任务目录：直接写 `in/…`、`out/…`；不要 `cd /opt/skill-server/...`，也不要用 `pwd`、`ls -a`、`find` 探路。
- 输入在 `in/`（只读，按上传顺序编号，如 `file1.docx`、`file2.docx`，对应关系见任务说明）；所有产物写 `out/`。正文中的 `workspace/{案号}/` 在门户里一律读作 `out/`。
- 脚本路径用 `/skills/patent-proofreading/scripts/<脚本>.py`（可先设 `SC=/skills/patent-proofreading/scripts`）。
- 派 `task` 子代理（v4.6.5）：描述里只写相对路径（`out/xxx.md`），子代理调脚本写 `python3 scripts/<脚本>.py`（门户自动解析到技能目录）；不要让子代理写 `/out`、`/opt/...` 等绝对路径，也不要派「只问几行／试连通」的探查子代理。子代理失败时先看报错原因再改，不要只换措辞重派。
- `state/` 是门户内部目录，不要读。
- 执行以本文件为准；`references/SKILL.md`、`references/split_pair_batches.py` 是旧副本，`references/_archive/` 是历史资料，均不作执行依据。

---

## AAT 句段直传模式（本技能默认来料；优先于 Step -1~0.5 与 Step 1.95 的 align_paragraphs）

> **本技能是 patent-proofreading 的 AAT 专用分支**，供「专利门户助手」插件在 AAT 翻译平台内
> 一键校对调用。来料不是 Word，而是 **AAT 已对齐的句段列表**（`CAT.dataListFlat`：每条自带
> 句段 ID、原文、当前译文，AAT 已保证一一对应）。主技能的判据、预扫描、A1/A2/B/M、报告
> **全部不变**；本模式只替换「来料 → 编号配对文本」这一段，省掉「导出 Word → 重新匹配原译文
> → 再匹配回 AAT」。

### 报告展示：重复内容不合并（AAT 版专用，不影响普通版）

- **不做任何同位置/同文本的问题合并、去重或归并**（`merge_issues.py` 在 AAT 副本已关去重；B 仲裁时遇到同一处被多路分别报出，也各自保留原条目，不按「重复登记须归并」合并）。
- 报告按 **AAT 句段顺序**排列（说明书 para_no 升序 → 权利要求 → 跨段）；同一句段的重复条目相邻列出、各自保留。
- 插件展示只显示 原文/现译/改后（不显示问题描述、原因、建议）。

### 全程不暂停确认（硬规则）

本模式由插件一键触发，用户要求「点击开始后完整运行」。**全程不得暂停确认**（不调用暂停/interrupt 工具、不设 must_ask）：

- **案号缺失**：从来料 `fileName` 前缀推导（如 `P24-00102_翻訳用原稿….docx` → `P24-00102`）；推导不出就用 `aat` 占位继续，**不得为案号暂停**。
- **对齐**：已由 AAT 给定（句段一一对应），**跳过对齐关 / check_para_alignment 的暂停确认**；用 aat_prepare 合成的 matched 对齐直接进切批。
- **资料疑问**：按来料处理，不暂停问用户。

唯一例外：脚本硬性报错无法继续时如实报错退出，不假装成功。

### 触发与来料识别

- 来料 `in/file1.json` 含 `"kind": "aat-segments"` 与非空 `segments` 数组 → **走本模式**。
- 来料 schema：`{kind, taskId, caseNo, srcLang, trgLang, fileName, segments:[{id, idx, src, trg}]}`。
  `src`/`trg` 为**纯文本**（插件已去格式标记）；`id` 是 AAT 句段 ID，`idx` 是 0 基顺序。
- 若来料仍是 Word（手动上传兜底），回退主技能 Step -1~0.5 的 docx 流程，本模式不启用。

### 输入适配（一条命令，替代 docx 转换 / 补号 / 内容对齐）

```bash
RUN: python3 scripts/aat_prepare.py --input in/file1.json --workdir out --case-no {案号}
```

产物（均在 `out/`，即正文 `workspace/{案号}/`）：

| 产物 | 作用 |
|------|------|
| `原文.txt` / `译文.txt` | 合并全文（说明书＋权利要求书），供 `build_review_data.py` 内部 `split_spec_claims` |
| `原文_spec.txt` / `译文_spec.txt` | 说明书编号文本，**单元号 = 句段序号 1..S，两侧同号**（已剥行首原文段号【0021】） |
| `原文_claims.txt` / `译文_claims.txt` | 权利要求文本，**保留【請求項N】/【权利要求N】**，地址用权项号 |
| `_para_align_spec.json` / `_para_align_claims.json` | **合成 matched 对齐**（src_no=trans_no，score=1.0，`aat_direct:true`）——对齐已由 AAT 给定 |
| `aat_segment_map.json` | **句段序号/权项号 → AAT segId 映射**（交付件，插件据此直接定位/采纳） |

### 对主流程的覆盖关系（务必照此执行）

| 主技能步骤 | 本模式处置 |
|-----------|-----------|
| Step -1 文件预检 / 源文件保护 source_guard | **跳过 docx 相关**：来料是 JSON，无 Word 占用风险；只校验 segments 非空、id 齐全（aat_prepare 已做） |
| Step 0 / 0.2 scope 判断 | 用适配产物计数：`specCount>0` 跑 spec，`claimCount>0` 跑 claims；两者皆有 = full。**不再按文件名/标题行猜** |
| Step 0.5 分割 / 0.5b 项号预检 | **跳过**：spec/claims 已由 aat_prepare 按权利要求书标题句段切好；两侧权项号天然一致（AAT 同源），无需编号对齐版 |
| Step 1 术语表初始化 | **照常**：用 `原文.txt`/`译文.txt` 跑 `lang_detect.py` + 候选提取 + `build_terminology`（语言对取来料 srcLang/trgLang，仍用 lang_detect 复核） |
| Step 1.5~1.8 预扫描 / briefing | **照常**：`run_prescan.py --src out/原文_spec.txt --trans out/译文_spec.txt --scope spec`（claims 同理）；briefing 用 spec/claims 分件 |
| Step 1.95 的 `align_paragraphs.py` | **跳过**：对齐已由 AAT 给定，直接用 aat_prepare 合成的 `_para_align_{scope}.json` |
| Step 1.95 的 `split_pair_batches.py` | **照常**：`--align out/_para_align_spec.json --src out/原文_spec.txt --trans out/译文_spec.txt --scope spec`（claims 同理）。批内段对 src_no=trans_no=句段序号，score=1.0 不触「配对存疑」 |
| Step 2+3 A1/A2/B/M、Step 4 交叉一致性、Step 5 报告 | **完全照主流程**，判据与命令不变 |

### 报告地址与回填（与插件的契约）

- 说明书问题的 `para_no` = **句段序号**（1..S）；权利要求问题的 `claim_no` = **权项号**。
- `aat_segment_map.json` 必须随报告一起交付（在 `out/`）：`spec:{序号:segId}`、`claims:{权项号:[segId,...]}`。
  插件拉取报告后**再拉这个映射**，点「定位句段」直接按 segId 跳，不再文字匹配；采纳前仍比对当前译文。
- 跨句问题（`consistency_items`）携带多个段号/权项号 → 映射到多个 segId。

### 已知取舍（首版，如实声明）

- **句级粒度**：AAT 句段是句级，比 Word 段落更细。A1 逐对裁决在句级上更准；术语一致性/指代/平行句型
  仍由跨段遍＋B＋`check_cross_consistency` 承担（只要句段顺序保留即可，不受粒度影响）。
- **说明书原文段号已剥离**：正文中残留的段落引用（如「【0021】」）可能让 `deterministic_checks`
  的「段落引用存在性」产候选——属预期，由 A2/B 核实驳回，不作真问题。
- 本模式**不改译文**、不自动回填；所有写入仍由插件侧单处词对确认保护承担。

---

## 案件记忆（v4.4.1）

同一案件多次任务之间可复用结论：

- 起手先看 `cases/{案号}/memory.md`（门户已自动注入到系统提示，无需再读文件）；
- 值得留存的决策用工具 `remember("……")` 追加，例如：
  `remember("233543：クレーム1「所定の範囲」统一译「预定范围」，客户 2026-11 确认")`；
- 记忆只作参考，与本次材料冲突时以本次材料为准。

## 触发条件

**Use this skill when:**
- 用户上传专利译文（说明书、权利要求书或整案），要求校对
- 用户上传 OA 通知书的日文/英文译文，要求校对译文质量（→ 见 `references/oa-mode.md`）
- 用户要求建立或更新术语表
- 用户要求整案综合校对（统一术语口径）
- 用户先要术语表，再继续校对正文
- 语言对为 **中日 / 英中 / 中英 / 中德 / 英德** 之一（见下方「支持的语言对与降级矩阵」）

**Do NOT use this skill when:**
- 用户只做形式审查，不关注译文对应关系（请使用 `patent-formal-review`）
- 用户要答复审查意见（请使用 `patent-office-action`）
- 用户要**翻译** OA 通知书（非校对，请使用 `patent-oa-translation`；校对 OA 译文则用本 skill 的 OA 模式）
- 用户要撰写全新说明书或交底书（请使用 `patent-writing`）
- 原文为非专利类技术文档

---

## 输入（Inputs）

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| 原文文件 | .docx / .txt / .pdf | ✅ | 原文（**支持 日/英/中 为源**；OA 模式下为**中文 OA 通知书**） |
| 译文文件 | .docx / .txt | ✅ | 译文（**支持 中/英/德 为目标**；OA 模式下为**日文或英文译文**） |
| 语言对 | 见下表 | — | **v4.2.0 新增**：`ja>zh`（默认）/ `zh>ja` / `en>zh` / `zh>en` / `zh>de` / `en>de`。不确定就让 `lang_detect.py` 判，别猜 |
| 案号 | string | ✅ | 用于术语表和报告命名 |
| 既有术语表 | .md | — | 有则传入，无则自动初始化 |
| 校对范围 | spec / claim / full / **oa** | — | 默认 `full`；`oa` = OA 翻译校对模式（自动检测或用户指定） |
| 报告格式 | **html** / text / both | — | **默认 `html`**（v3.4.5 起）—— 三色高亮卡片式修订清单，浏览器直接打开。`text` 输出纯文本 md（无高亮、无颜色，仅在用户明确要求或需机器读取时用）；`both` 两者都出 |
| 对比文件 | PDF / docx | — | **OA 模式**：OA 引用的对比文件原文（含日文同族），有则直接核对，无则按降级链自动获取 |
| 本申请原文/译文 | docx / txt | — | **OA 模式**：本申请日文原文或中→日译文，技术术语基准 |
| 本申请中文基准 | docx / md / txt | — | **非 OA 模式强烈建议提供**：同案中文说明书、原始权利要求书或 CN 公开文本。**术语最高基准**——译文用语若与该文本一致，即使与日文字面直译有差（如「一次処理」译作本申请既有的「初级处理」），也**不得判为术语错误**。详见禁止事项 #9 |

---

## 支持的语言对与降级矩阵（v4.2.0）

完整能力只给 **ja>zh**（本 skill 的原生方向）。其余方向可跑，但**部分检查项不适用**——
不适用时脚本必须**明确拒跑并说明**，绝不产出空表（空表 + exit 0 会被读成「查过了，没问题」）。

| 语言对 | 能力 | 不适用（须跳过的项） |
|------|------|------|
| `ja>zh` 日→中 | **full** | — |
| `zh>ja` 中→日 | **full** | `jp_chars`（日文汉字残留只对日→中成立）；`structure_risks` 降级（清单方向不同） |
| `en>zh` 英→中 | partial | `pre_scan`（日文句式）、`structure_risks`、`jp_chars` |
| `zh>en` 中→英 | partial | `pre_scan`、`structure_risks`、`jp_chars`、`antecedent`（「所述」是中文侧现象） |
| `zh>de` 中→德 | partial | 同上四项 |
| `en>de` 英→德 | partial | 同上四项 + `oa_mode` |

**所有语言对都可用**（与语言无关的确定性检查）：`align_paragraphs`（内容配对）、`align_sentences`（漏译探针）、
`deterministic_checks`（数字/编号/引用/上下标/括号对）、术语确认与落表、逐对语义七维、`src_text`/`trans_text` 真实性核验、段级/句级核销。

**判据侧的适用性（脚本之外，A1/A2 的检查清单也要按对调整）**

| 判据 | 适用语言对 | 不适用时怎么办 |
|------|-----------|---------------|
| 日→中 **13 类结构错误** | 仅 `ja>zh` | 换对后**整套不套用**（`zh>ja` 用方向相反的另一份清单；en/de 无对应清单，改用通用语义五维） |
| **逐对语义七维**（限定强度与情态/集合性质与列举项数/管辖范围/量化框架/专业义项/施受与主语/边界与单位） | 全部 | —— 这是跨语言通用的 |
| 「所述/前述」一致性 + 引用基础 | 译文为中文（`ja>zh` `en>zh`） | 目标语言非中文时跳过（`zh>en` `zh>de` `en>de`） |
| 术语一致性 / 术语表落实 | 全部，但**表须有译法** | 无译法条目占比高时，该维度实际空转，报告须声明（`confirm_terminology` 会报比例） |
| 句式译法一致性、平行句型 | 全部 | 需全文通读（A1 跨段遍承担） |

**机器可读的矩阵（唯一事实来源）**

```bash
python3 scripts/langpairs.py --list            # 支持哪些对、各自能力档
python3 scripts/langpairs.py --pair 'zh>de'    # 该对逐项 ✓正常跑 / △降级跑 / ✗不适用
python3 scripts/langpairs.py --pair 'zh>de' --json
```

> 未登记的方向（如 `ja>de`）会被 `langpairs.py` 直接拒绝并列出可选项——**不得绕过它硬跑**。
> 四个「日文专用」脚本（`pre_scan` / `detect_structure_risks` / `detect_jp_chars` / `check_antecedent`）
> 均已接受 `--pair`，不适用时打印 `[N/A] …不适用于 <pair>——本项跳过`，**报告须在「本对未做的检查」里列出**（见 Step 7）。

---

## 源文件保护（Word「一直被占用 / 能打开不能保存」防护）

> **触发**：校对对象是用户上传的 `.docx` / `.doc` 时，**Step 0 之前必做**。
>
> **成因先摆清**：本 skill 全程只读源文件（python-docx / zipfile / textutil 均不写源路径，产出落 `workspace/`），
> **不会**锁住用户的文档。用户反馈「能打开但无法保存」，风险几乎全在**源文件自身的状态**上——
> 让 Word 进入只读的四类成因，逐项由脚本实测，不靠猜。

**① 体检源文件**

```bash
python3 scripts/source_guard.py check "<源文件.docx>"
# 退出码 2 = 命中风险；0 = 无风险
```

命中项与后果：

| 命中项 | Word 的表现 | 处置 |
|---|---|---|
| `com.apple.quarantine` | 进「受保护的视图」，只能看，**保存即失败** | `unlock` |
| `uchg` / `schg` 不可变标志 | 文件被锁，"存储"灰掉，只能另存 | `unlock` |
| 所在目录不可写 | 能编辑，保存时报错（Word 保存＝临时文件＋替换） | 换目录/改权限 |
| 残留 `~$xxx.docx` 属主文件 | 提示「文件正被 XXX 锁定编辑」，以只读打开 | 关闭 Word 后 `unlock` |
| 位于应用私有目录 | 第三方 Word 无权写入 | 复制到案例目录再编辑 |

处置**必须先告知用户命中项，由用户确认**再执行（`unlock` 默认 dry-run，只打印清单）：

```bash
python3 scripts/source_guard.py unlock "<源文件.docx>"          # 看清单
python3 scripts/source_guard.py unlock "<源文件.docx>" --yes    # 用户同意后执行
```

**② 只在副本上干活（铁律）**

```bash
python3 scripts/source_guard.py prepare "<源文件.docx>" --workdir workspace/{案号}
# → workspace/{案号}/<同名>.docx ＋ .source_guard.json（记录源文件 md5）
```

- 后续**所有**转换、分段、校对、落地**一律用副本路径**；
- **禁止写回源路径**；**禁止在源文件所在目录生成任何中间文件**（`_tmp.docx`、`*.txt`、`_prep_*.py` 也不行）——
  目录里冒出本 skill 的中间产物，等于让 Word 认为文档被外部改动；
- 落地修订只输出**新文件**（`…_{YYYYMMDDNN}.docx`），原件不动、备份进 `workspace/{案号}/`；
- 交付话术固定一句：**「请在案例目录的新文件上编辑，不要编辑上传的那份」**——上传副本属于工作区，
  用户在上面编辑既容易被 Word 判为占用，也容易把校对结果覆盖掉。

**③ 收尾自证**

```bash
python3 scripts/source_guard.py verify "<源文件.docx>" --workdir workspace/{案号}
# 0 = 源文件 md5 未变；2 = 被改动了，属事故，必须在交付里写明
```

**④ 收尾必须验句柄（真正的「占用」就在这里）**

> **实测事故（2026-11-04）**：WorkBuddy 的本地编辑器后端
> `@tencent/tencent-docs-ai-engine/bin/darwin-arm64/editor_sdk` 在 `POST /localapi/open` 之后
> 若没有对应的 `POST /localapi/editor/close`，会以 **O_RDWR** 一直持有用户的 docx，进程还常驻。
> 取证：PID 36235，2026-10-30 13:34 启动，日志 `open` 7 次 / `close` 5 次，跨 5 天持有 3 个 docx
> （FD `13u`/`15u`/`17u`）——用户再用 Word 打开同一文件即只读、存不了。
> **此时 `source_guard.py check` 全绿**：不是文件属性问题，是句柄没放。

- **落地修订一律用 python-docx 写副本**（`workspace/{案号}/` 内）。
  **不要**为了"可视化改稿"用 `workbuddy-local-office-edit` / `editor_sdk` 打开用户的 docx——
  那条链的契约是「保存后不要主动 close_file」，agent 一旦没关干净就是跨天占用；
- 收尾跑一遍：

```bash
python3 scripts/check_holders.py "<源文件>" "<产出文件>"
# exit 2 = 有进程以读写句柄持有，需处置
```

- 命中 `editor_sdk … u` → 先让用户在 WorkBuddy 里关闭该文档标签；仍不放再 `kill <pid>`
  （动手前确认编辑器里没有未保存内容）；
- Word / WPS 自己持有属正常（用户正在编辑）；`Electron … r` 是平台的只读缓存，不阻塞保存。

---

## 输出（Outputs）

| 参数 | 类型 | 说明 |
|------|------|------|
| **修订清单（默认交付物）** | **.html** | `workspace/{案号}-revisions.html` — **三色高亮卡片式**修订清单（原文=蓝／现译=红删除线／改后=绿 + 一句话原因），按 **A 内容错 / B 不统一·待取证 / C 不规范 / 原文缺陷** 四档展示（**仅单语路发现的条目默认不渲染**，见 Step 5），浏览器直接打开，`present_files` 排第一位 |
| 修订清单（纯文本） | .md | `workspace/{案号}-revisions.md` — 仅 `format=text/both` 时输出；无颜色，供机器读取或存档 |
| 完整校对报告 | .md | `workspace/{案号}-full-review.md` — 完整校对结果（术语确认 + 说明书 + 权利要求 + 交叉一致性 + 执行过程与质量控制），附随交付，供追溯 |
| 交互式报告 | .html | `workspace/{案号}-report.html` — 与 revisions.html 同源（同一份 `_review_data.json`），页内可在「修订清单 / 段落对照」两视图间切换 |

> **默认交付形态（v3.4.5，用户 2026-09-29 明确要求）**：**三色高亮 + 一句话原因**的卡片式 HTML。
> 颜色语义固定为**按列**：原文列 = 蓝、现译列 = 红（删除线）、改后列 = 绿。**严重度不再用颜色表达**，
> 改由行首色条与级别徽章承担（否则同一列会出现红/橙/蓝三色，读者无法判断自己在看哪一侧）。
> 交付时 `present_files` **把 `{案号}-revisions.html` 排在第一位**；最终回复只点名该文件。

---

> ⚠️ **术语一致性检查要求两侧段号体系一致**（v4.6.7）：`check_term_consistency.py` 遇到
> 「一侧有【NNNN】、另一侧没有」或「未匹配率 > 80%」会**直接 exit 2**，不再输出看似有用的假 risk。
> 实测 190077：原文 0 个段号 / 译文 266 个，结果 82 个术语全部「未匹配」却输出 79 行 risk——
> 那是空转，不是"查过了没问题"。处置：先用 `para_mark` 把两侧统一编号再跑；
> **不要**用 `--allow-degraded` 把这类失败糊过去（它只用于人工确认过"未匹配是真实的"的场合）。

> 🔴 **`verify_coverage.py` 返回 `ok:false` 时不得直接进 B**（v4.6.10）：先按违规清单补齐
> （`coverage` 字段缺失 / `items_executed` 缺项 / 句级未销号），补不齐就在报告里写明"覆盖率校验未通过"。
> 实测 190077：10 份 agent 输出里 9 份违规，流程却照常出报告，用户看到的是"完整校对"。

## 🔧 工具选择对照表（v4.6.6，强制）

> 实测 190077 复测：主 agent 336 轮里 **260 轮是 shell**——其中 90 次内联 python、42 次 grep 命令、
> 37 次 cat、只有 71 次用技能脚本。**每多一轮就重发一遍全部历史（平均 95 k tokens）**，这是 token 的主要来源。
> 下表左边一律用右边，不要绕道 shell：

| 需求 | 用什么 | **禁止** |
|---|---|---|
| 看文件某几行 | `read_file(file_path, offset, limit)` | `cat 整文件`、`sed -n` 截取 |
| 找关键词及上下文 | `grep` 工具 | shell `grep` / `rg` |
| 列目录 | `ls` 工具 | shell `ls` |
| 数条目、看 JSON 结构 | `stat_file.py` | 内联 python |
| 产物齐备 / 分布统计 / 覆盖缺口 | `diagnose.py status|counts|gaps -w out` | 写 `_chk*.py` 临时脚本 |
| 预扫描（六个脚本） | `run_prescan.py`（一次跑完） | 逐个 RUN 六次 |
| 把校对条目写成 JSON | `emit_issues.py`（TSV→JSON，见下） | 写临时 python 拼 JSON |
| 已经有的加工 | 技能脚本（61 个，先用 `--help` 看） | 自己重写一遍 |
| 等待子代理 | `review_paths(action="status")` / `wait_for` | `sleep` + `ls` |

**为什么禁 `cat` 整文件**：一份说明书 8 万字 ≈ 6 万 tokens，一次 `cat` 等于把整篇塞进上下文，
之后每一轮都带着它重发。看 200 行以内用 `read_file` 的 `offset`/`limit`。

**禁止回抄工具输出**（v4.6.9）：不要写「我运行了 X，输出是 ……，因此 ……」。
工具输出已经在你上下文里，复述一遍等于让它再留一份，之后每轮都重发。
直接给结论与产物路径即可，例如「预扫描完成，risk 3 处 → `_pre_scan_spec.csv`」。

**单次读取不得超过 300 行**：`read_file` 一次读整份 8 万字说明书 ≈ 6 万 tokens，
之后每轮都带着。先 `stat_file.py <file>` 看结构（行数/字段/前几条），再按 `offset`/`limit` 取需要的部分；
确需全文时才整读，且读完不要复述。

**为什么禁手写 python 拼 JSON**：中文引号、换行、反斜杠极易转义出错，出错后要再花几轮修脚本。
改用 `emit_issues.py`：把条目写成一行一条的 TSV，脚本负责组装与校验。

---

## ⚠️ 执行规范强制声明（v2.11.0 新增，v2.16.1 修订）

> **以下规则凌驾于一切成本优化判断之上。在任何情况下，不得跳过、降级、或合并执行。（快速模式中经用户明确选择的降级除外）**

| # | 禁止事项 | 后果 | 正确做法 |
|---|---------|------|---------|
| 1 | **禁止以"案子小"为由跳过 pipeline** | 即使小案（<100段），双A独立视角 + B交叉盲区检测仍有发现——A2可能检出A1遗漏的独立问题（2026-08-06 实证：A1检出8件，A2检出A1遗漏的1件） | **完整模式**：执行完整 pipeline（Step 1.5+1.6+1.7→1.8→4A+B→4→5）；**快速模式**：用户在 Step 0.1 明确选择后，可跳过 A1，仅执行 A2+B |
| 2 | **禁止以"省token"为由降级为人工逐段校对** | 手工逐段校对无法暴露系统性盲区（如2026-08-06实证：B组检出3条权利要求系统性盲区，全部成立），且重跑成本高于一次到位 | 仅当明确收到用户指令"不要多agent"时，才可降级为人工校对，且必须在报告开头注明降级原因 |
| 3 | **禁止把「同批无依赖的调用」拆成多条消息** | 拆开发 = 每轮工具调用都要重发一遍全部历史（实测 190077：工具 300 次 vs 模型回合 315 次，几乎 1:1，本可压到 1/6）；且平台侧会累积无谓的往返 | **同一条消息里发出**：Step 1.5 的六个预扫描脚本、Step 3a.5 的三项校验、Step 2/3 的 A1 各批 + A2 + M，都必须一次发全（见「同一条消息并发」各节） |
| 4 | **禁止在执行过程中自行合并 agent 角色** | 合并 A1+A2 为单 A、跳过 B 等操作会导致交叉视角缺失，B 的盲区检测和仲裁能力被架空 | 每个 agent 角色必须独立 spawn，不得将 B 的任务并入 A（快速模式中 A1 由用户选择跳过，不属于自行合并） |

> **一句话**：走用户选定的 pipeline，不自行降级。完整模式走完整流程，快速模式走快速流程。

---

## ⚠️ 禁止事项（反例清单）

> 使用本 skill 进行专利译文校对时，必须遵守以下禁止规则。违反任意一条将导致校对结果失真，对用户造成误导。**这是校对工作的最高优先级守则，每一步操作前必须对照检查。**

| # | 禁止事项 | 为什么危险 | 正确做法 |
|---|---------|-----------|---------|
| 1 | **禁止自行修改原文或译文中不存在的内容** | AI容易"脑补"——发现句子不通顺时擅自添加原文没有的词语或修改术语，导致校对结果偏离原文 | 校对的唯一依据是原文/译文对照。发现不通顺时，标注为"疑似笔误/漏译/不一致"，由用户或客户确认，不得自行修正 |
| 2 | **禁止将个人判断凌驾于术语表之上** | 校对过程中可能觉得某个术语译法"不妥"，擅自替换为自认为更合适的译法，导致术语表内部不一致 | 术语表是最高权威。所有术语译法必须与术语表一致；如认为术语表有误，标注【待确认】并说明理由，不得擅自修改 |
| 3 | **禁止仅凭单条译文判断术语译法正误** | 同一术语在说明书和权利要求中可能采用不同译法（客户要求），仅看单条译文就判断"不一致"会导致误报 | 必须通读全篇后再做术语一致性判断；对于疑似不一致的术语，先检索全文所有出现位置再下结论 |
| 4 | **禁止将"原文可能有误"当作校对发现的错误** | 原文（日文/英文）中可能存在笔误或表述不清，直接建议译文修改会导致"以错改对" | 标注"原文疑似有误，建议向客户确认"，不得据此要求修改译文 |
| 5 | **禁止过度修改"习惯性表达"** | 将"所述""的""及""或"等虚词用法统一为个人偏好写法，反而破坏译文风格一致性 | 除非原文明确区分或客户有书面要求，否则保留译文原有的虚词用法；对习惯性表达的修改应降级为 C 级建议。**例外：「所述」与原文（前記/該/当該）的一致性检查为 A 级（v2.18.0 升级），见 Step 3b，不适用本条禁止**。**但「定语后置拆句的句内回指」除外（见 Step 3b 例外，v2.19.0）** |
| 6 | **禁止在无原文对照的情况下仅看译文做校对** | 无原文时无法判断译文是否准确，只能做形式审查，此时标记"校对"会导致用户误以为译文内容也经过了核对 | 必须始终以原文对照为基础。如无原文，在报告开头明确标注"本报告仅做形式审查，未进行内容校对" |
| 7 | **禁止在没做全域搜索的情况下对同源词译法下结论** | 同一日文词/句式在全文多处出现时，仅看当前段落就判定译法"正确"会漏掉其他位置的译法偏移。例如"穿設"在【0021】译为"穿设"、在【0024】相关位置译为"贯穿设置"——只看一处看不出来，必须全文检索才能暴露 | 对于校稿中发现的任何术语/句式译法，先用 grep 在译文中全文搜索该日文词的所有中文对应，确认全文统一后再下结论。不允许仅凭"当前段落看起来没问题"就放过 |
| 8 | **禁止将原文疑似错误混入译文问题** | 原文（日文/英文）本身可能存在笔误、矛盾或保护范围缺陷。若将其归类为"译文问题"，会导致用户据此修改译文，造成"以错改对" | 所有发现自原文的问题必须标注 `source: original`，单独列入"原文问题清单"，且建议只能为"向客户确认原文"，不得建议修改译文 |
| 9 | **禁止在未核对本申请中文既有文本用语的情况下判定术语错误（v3.2.3 新增）** | 译文的术语选择往往**承袭本申请中文原始文本**（说明书 / 原始权利要求书 / 公开文本）。只看日文做字面直译比对，会把本申请既有用语误判为"术语错误"，给出的修改建议反而是错误方向；若案件处于复审/补正阶段，改动既有用语还可能构成专利法第 33 条超范围风险。2026-09-16 案号 189718 实证：A1/A2/B 三方**一致**产出 2 条 B 级假阳性（「一次処理→初级处理」「不具合→不良」），而 CN115772773A 权利要求 1 与说明书 [0011][0051] 用的正是「初级处理」，复审说明书 19 处「初级处理」／42 处「不良」——经基准校验全部驳回 | ①**Step -1 时先扫描案件目录**，若存在同案中文说明书、原始权利要求书、CN 公开文本（文件名常含 `说明书`／`权利要求`／`公开文本`／公开号），**必须一并作为输入提供给 A1/A2/B 并写入其上下文**；②术语判定以本申请中文既有文本为最高基准，与日文字面直译不一致时**不判错**，仅在 notes 中说明差异；③只有译文用语与该既有文本不一致、且无正当理由时，才是真问题；④报告须附"基准校验记录"，逐项说明术语问题的基准来源与结论 |

---

## ⚠️ 日→中机器翻译结构错误高发清单（v2.8.0 新增）

> **背景**：实证研究显示，日汉机器翻译中「句段逻辑误译」占影响理解的误译总量的 32%（排名第一），超过术语误译（12%）和一般词义误译（9%）。格助词「で」的在线翻译准确率仅 20%~50%（IEEE 论文）。此类错误的最大特征是**译文句法合法但语义错误，不逐句对照原文极难发现**。
>
> **强制规则**：日→中校对时，A agent 必须参照以下清单逐句检查。发现任何一类问题，标记为 **A 级**（必须修正）。

### 13 类结构错误速查表

| # | 类型 | 触发条件 | 检查要点 | 优先级 |
|:-:|------|---------|---------|:------:|
| 1 | 格助词管辖范围误判 | 同句含「に」+「を」 | 逐词核对语义角色 | ⭐⭐⭐⭐⭐ |
| 2 | 长定语修饰关系误挂 | 句尾修饰语+名词 | 确认修饰终点 | ⭐⭐⭐⭐ |
| 3 | 并列结构断句错误 | と/や/及び/又は 多层嵌套 | 确认归属层级 | ⭐⭐⭐ |
| 4 | 主语省略→施受颠倒 | 缺主语+授受/被动/使役 | 确认施受关系未颠倒 | ⭐⭐⭐⭐ |
| 5 | 从句嵌套层级错乱 | こと/もの/の 嵌套 | 确认内外层边界 | ⭐⭐⭐⭐ |
| 6 | 否定范围误判 | 句尾「ない」 | 确认前方从句是否在否定范围内 | ⭐⭐⭐⭐⭐ |
| 7 | による修饰方向误判 | 「による/によって/により」 | 判断是定语（的）还是状语（通过） | ⭐⭐⭐⭐⭐ |
| 8 | 多重并列+定语嵌套归属错误 | 成分列表+长定语 | 确认并列层级 | ⭐⭐⭐⭐ |
| 9 | 被动/使役连锁误判 | 多个「れる/られる」 | 逐一确认语态 | ⭐⭐⭐ |
| 10 | 限定词作用范围误判 | のみ/だけ/しか | 确认限定作用域 | ⭐⭐⭐⭐ |
| 11 | 同格/同位断句错误 | すなわち/つまり | 确认解释关系 | ⭐⭐⭐ |
| 12 | 平行句型翻译不一致 | 紧邻复句 | 对照翻译一致性 | ⭐⭐ |
| 13 | 上下标丢失/错位 | 化学式/数学式/单位/附图标记 | 逐处对照原文上下标 | ⭐⭐⭐⭐⭐ |

> ⚠️ **类型13 铁律（v2.20.3 后复发，v3.0.0 重申）**：A agent 判定「上下标丢失/错位」**必须用 python-docx 回查原始 docx 的 `vertAlign` 属性逐处确认，不得仅凭 `docx_to_text_subsup.py` 转出的 txt 下结论**。原因：d/q/c/w/b/f/g/y/z 等字母无 Unicode 下标字符，脚本会把 Word 下标（如 `dp`、`qp`、`ic`）渲染成「dₚ」（d 显示为正体），A agent 若只看 txt 会误报「d/q/c 下标丢失」。231842 案实证：A1 据此误报 8 项（kdₚ 的 d/q 未降下标、权利要求 kdp/ωic 的 d/q/c 丢失），B 回查 docx 确认 dp/di/qp/qi/ic/sc/pc 均为 run 级 subscript、与日文原文全角下标 run 一致，全部驳回。

> **完整模式库**（含典型误译模式、实例、检查方法）：详见 `references/ja-zh-structure-errors.md`

---

## ⚠️ 日文汉字残留专项检查（v3.2.4 新增）

> **背景**：日→中译文（尤其权利要求）中常残留**日文专用字形**——「渉」（中文作「涉」，故「干涉」被写成「干渉」）、「値」（中文作「值」，故「像素值」被写成「像素値」）、以及実/験/圧/団/対/発/関/経/価/単/変/転/帰/応/適/込 等。
> 此类问题**术语频次脚本与句式规则均无法命中**（术语表通常不收录单字条目、正则规则亦不覆盖字形），属纯 recall 风险点。
> **203414-TAI 案实证**（2026-09-16，日→中权利要求校对）：权6「干渉」「像素値」两处日文汉字残留，由 A1/A2 双路肉眼检出，六脚本预扫描**零命中**（唯 count_term_occurrence 因「画素値」匹配失败而间接暴露一处）；全文检索确认两处为孤例、说明书部分无扩散。
> **v3.2.17 变更**：新增第七脚本 `detect_jp_chars.py`——用封闭的「日文新字体 → 中文简体」字形映射表（约 70 字）机械扫描译文，确定性命中日文残留。日文新字体与中文简体是**不同 Unicode 码位**（渉 U+6E09 ≠ 涉 U+6D89），精确匹配即可靠、无误报；中日同形字不在映射表中，天然排除。检测由「A1/A2 肉眼逐字扫读」转为「脚本机械扫描 + A2 核实」，**A1 不再承担逐字扫读日文字形的机械义务**（省时且更可靠）。

**强制规则**：
1. **v3.2.17 起**：日文汉字残留由 `detect_jp_chars.py` 脚本机械检测（第 7 个加入的预扫描脚本；当前预扫描共 8 个），**A2 逐条核实 `_jp_chars.csv` 候选**——成立→报「用字错误」issue（按是否影响技术含义判 A/B 级，通常 B 级），驳回在 `coverage.items_executed` 标注。**A1 不再承担逐字扫读日文字形的义务**（逐句对照语义时顺带遇到即报，不主动全扫）。
2. B 在盲区检测中须校核该类问题是否已覆盖；若译文存在日文字形而脚本+A 全部零报告 → 生成 challenge（脚本漏召回，须扩充字形清单）。
3. 交付报告中须给出**全文检索结论**（该字形出现次数与位置），以判断是孤例还是系统性残留。

**高频日文专用字形速查**（在中文译文中出现即可疑）：

| 日文字形 | 中文正字 | 日文字形 | 中文正字 | 日文字形 | 中文正字 |
|:---:|:---:|:---:|:---:|:---:|:---:|
| 渉 | 涉 | 値 | 值 | 実 | 实 |
| 験 | 验 | 圧 | 压 | 団 | 团 |
| 対 | 对 | 発 | 发 | 関 | 关 |
| 経 | 经 | 価 | 价 | 単 | 单 |
| 変 | 变 | 転 | 转 | 帰 | 归 |
| 応 | 应 | 適 | 适 | 説 | 说 |
| 権 | 权 | 訳 | 译 | 両 | 两 |
| 覚 | 觉 | 抜 | 拔 | 払 | 拂 |
| 撃 | 击 | 売 | 卖 | 読 | 读 |
| 塩 | 盐 | 齢/龄 | 龄 | 込 | —（日文独有，直接删改） |

> ⚠️ 注意排除**中日同形字**（当/断/装/号/医/院/数/量 等在中日文中字形相同），不得误报。

---

## ⚠️ 伪编辑残留标记核查（v3.2.7 新增）

> **背景**：译文中出现形似编者/编辑遗留标记的字符串时（`NG`、`OK`、`TODO`、`FIXME`、`※※`、`★★`、`【要確認】`、批注式括号等），字面直觉倾向于判为「译文混入非技术内容」——**这是高发假阳性源**。
> **203414 系列与 196583 案对比实证**（2026-09-17，日→中权利要求校对）：196583 案日文原文権7/権8 出现「前記第2受信信号**NG**」，表面极像「NG＝no good」的编辑退稿标记。若按字面判读，将产出 **2 条 A 级假阳性**。

**强制规则**：凡译文（或原文）中出现疑似残留标记／异常字符，**必须先用 grep 在原文全文中确认该字符串是否为原文既有的技术符号**：

| 核查结果 | 判定 |
|---------|------|
| 原文中**存在**该字符串，且为技术符号（信号名/端子名/状态名/型号/公式变量） | ✅ **不得判为译文问题**（译文忠实翻译）；必要时在 `terminology_notes` 说明其为技术符号 |
| 原文中**存在**该字符串，但确为编辑标记（前后文语义断裂、无技术定义） | ⚠️ `source: original`，建议向客户确认原文 |
| 原文中**不存在**该字符串，仅译文有 | ❌ 译文问题（擅自添加/混入），按影响判 A 或 B 级 |

**核查方法（本案实操）**：`grep -c "NG" 原文.txt` → 36 处；进一步确认其命名对偶（「第1受信信号 **PG**」↔「第2受信信号 **NG**」，P/N 惯例）与说明书定义段落（明細書 [0098][0104] 明确定义「第2受信信号NGを出力する」）→ 判定为**正当信号名**，译文保留正确。

> 同类需警惕的字符还包括：`P`/`N`（极性/信号对偶）、`X`/`Y`/`Z`（节点/坐标）、`d1`/`d2`/`t1`（延迟/时间）、`H`/`L`（电平）等——均属技术符号，不得因「看起来像简写」而误报。

---

## 核心工作流（必须按序执行）

### Step -1: 文件完整性预检

> **在进入校对流程之前，必须先确认输入文件完整可用。**

```
# 检查原文文件
IF 原文文件路径为空 OR 文件不存在:
    → 🔴 完全阻断，提示用户提供原文文件

# 检查译文文件
IF 译文文件路径为空 OR 文件不存在:
    → 🔴 完全阻断，提示用户提供译文文件

# 检查案号
IF 案号为空:
    → 🔴 完全阻断，提示用户输入案号

# 检查文件非空
IF 原文文件大小为0 OR 译文文件大小为0:
    → 🔴 完全阻断，提示用户检查文件内容

# 全部通过
→ 进入 Step 0
```

> 🔴 CHECKPOINT · 文件完整性受阻时，必须暂停等待用户补充

### Step 0: 判断材料范围（文件名初步判断）

> ⚠️ 此步骤仅基于**文件名**做初步判断。最终 scope 在 Step 0.2（内容级复核）确认。
> 文件内容可能包含文件名未指示的部分（例如文件名写 "Specification" 但内容实际含权利要求书）。

```
# OA 通知书检测（优先级最高，v3.0.0）
IF 文件名含 [审查意见通知书 / 驳回决定 / OA / 拒绝理由 / 拒絶理由] OR 用户明确说是 OA 译文校对:
    SET scope = oa
    → 读 `references/oa-mode.md` 执行（内含与主流程的逐步差异表）

# 文件名关键词检测
IF 原文中含 [spec / 说明书 / 明細 / 明細書] OR 译文同:
    has_spec = true
IF 原文中含 [claim / 权利要求 / 特許請求] OR 译文同:
    has_claim = true

IF has_spec AND has_claim:
    SET scope = full
ELIF has_spec:
    SET scope = spec       # ⚠️ 初步判断，Step 0.2 会复核
ELIF has_claim:
    SET scope = claim      # ⚠️ 初步判断，Step 0.2 会复核
ELSE:
    # 无法从文件名判断
    询问用户确认 scope

> 🔴 CHECKPOINT · scope 无法从文件名判断时，必须暂停等待用户确认
```

### Step 0.1: 选择校对模式

> **规则**：每轮校对开始前，必须让用户选择模式。**不自动判断，不推测用户意图。**

向用户展示两种模式，等待用户选择后再继续：

```
🤔 请选择校对模式：

| 选项 | 说明 |
|------|------|
| **1. 完整模式** | 双 A 独立视角 + B 交叉仲裁（当前默认模式），检出率最高 |
| **2. 快速模式** | 预扫描→briefing 全走，但跳过 A1（读全文），仅 A2（读 briefing）+ B，耗时减少 ~40% |

输入 1 或 2，或说"完整/快速"。
```

> 🔴 CHECKPOINT · 用户必须选择模式后才能继续。不得默认、不得猜测、不得跳过。
> **scope=oa 时**：模式选择同样适用（完整模式 = A1_oa + A2_oa + AC 三路，快速模式 = A2_oa + AC 两路），详见 `references/oa-mode.md`。

**两种模式对比：**

| 环节 | 完整模式 | 快速模式 |
|------|:--:|:--:|
| Step -1 文件预检 | ✅ | ✅ |
| Step 0 判断范围 | ✅ | ✅ |
| Step 0.2 内容复核 | ✅ | ✅ |
| Step 0.5 分割 | ✅ | ✅ |
| Step 1 术语表 | ✅ | ✅ |
| Step 1.5 预扫描 pre_scan | ✅ | ✅ |
| Step 1.6 风险预选 risk_select | ✅ | ✅ |
| Step 1.7 术语频次 term_count | ✅ | ✅ |
| Step 1.8 生成 briefing | ✅ | ✅ |
| Step 1.95 段对切批（align + split_pair_batches） | ✅ | ❌ 跳过（A1 不做则无需配对） |
| A1·spec·段对逐对（分批） | ✅ | ❌ 跳过 |
| A2·spec·briefing | ✅ | ✅ |
| A1·claims·段对逐对（分批） | ✅ | ❌ 跳过 |
| A2·claims·briefing | ✅ | ✅ |
| B 交叉仲裁 | ✅（A1 各批合成 1 份 + A2×2 + M×2 + 跨段遍） | ✅（2 份 A2 输出） |
| Step 4 交叉一致性 | ✅ | ✅ |
| Step 5 报告 | ✅ | ✅ |

> 🔒 **A2 / M 的判据是固定的，`a2_rules` / `m_rules` 只作「本案事实」（v4.6.12）**。
> 判据写在 `review_paths` 内部，调用时传入的内容会被追加到「本案事实」段，
> **不能覆盖判据**（与 B 的 `rules` 同一做法）。
> 因此：**不要再写长篇判据**，只写本案特有信息——项号映射、OA 修改说明、术语基准来源、修订标记处理方式。
> 背景：实测 190077 两次运行，A2 的 `a2_rules` 一次 1282 字（要求把 20%/50% 下限单列）、
> 一次 937 字（写「数值范围改写不得报为译文错误」），结果 8 条 → 0 条。
> **同一案件两次结论不同，根因是指令措辞漂移，不是模型随机性。**

> ⏱ **判断 A1/A2/M 是否还在跑：用 `review_paths(action="status")`**（v4.6.3，必读）。
> 子代理是同进程线程，status 会返回每批次 `state`（running/done/queued）与已运行秒数，**这是唯一可靠信号**。
> **禁止**凭「产物文件在不在」推断批次成败：批次落盘有先后，先完成的批次会让未完成的看起来像「失败」——
> 实测 190077 案：p01–p04 先落盘，模型据此判定 `spec_p05` 失败并重跑，而当时 p05 **正在跑**，
> 结果两路同时写同一文件（白跑 126 秒，且有覆盖丢数据的风险）。
> 正确顺序：`start` → `status`（看到 running 就继续等）→ 全部 done 后再 `collect`。
>
> 🚫 **禁止用 `task` 做探查**（v4.6.5，平台会直接拒绝）：问「这份包有几条」、数行数、试连通性，
> 用 `read_file` / `run_shell`（`grep -c "" out/x.md`、`wc -l out/x.md`、`ls out/`）一次就够。
> 实测 190077 复测：同一份 5 条复核包被 spawn 了 4 次，其中 2 次只是去问「共有几条条目」。
> `task` 只用于**需要独立判断**的复核/审阅，描述里要写明判据。
>
> ⏱ **`collect` 的返回语义（v4.6.4）**：给 `timeout_seconds`（默认 600）——等到就返回合并结果；
> 等不到返回 `{"pending": ["spec_p05"]}`，**`pending` 表示还在跑，`failed` 才是真失败**。
> 见 `pending` 时：`status` 看进度后**再 collect 一次**，**禁止**另起 task 重跑同一批次（会两路同写一个文件）。
> 并发 `concurrency` 默认 6、上限 10；7 个任务（A1×5+M+A2）给 8 即可，再多受服务器 2 核/3.5 G 限制。
>
> ⏱ **等待子代理产物：用 `wait_for`，不要 `sleep`**（v4.6.2）。
> `review_paths` / `parallel_subagents` 是**异步启动**（调用立即返回），产物稍后才落盘。
> 启动后调用 `wait_for("agentA1_claims,agentA2_claims,agentM_claims", timeout_seconds=180)`——
> 它每 1 秒检查一次 `out/`，产物齐了立即返回（`{ok, waited, found, missing}`），不会白等。
> **禁止** `sleep 120; ls …` 这种盲睡试探：实测 8 次盲睡累计 810 秒，其中大部分时间产物早已就绪，
> 且盲睡无法区分「还没生成」与「生成失败」。

> **快速模式原理**：脚本预扫描已经提取了术语频次不匹配、风险段落、句式一致性等全局信息并浓缩为 briefing。A2 读 briefing 时已经拿到了全文级的结构化摘要 + 全部风险段落的原文/译文，本质上是在做"带地图的聚焦审阅"。省掉 A1（无地图盲审）减少了一半的 agent 工作量，但预扫描的全局视角仍在 briefing 和 B 中保留。

### Step 0.2: 内容级 scope 复核（⚠️ 防漏检）

> **背景**：Step 0 仅基于文件名判断 scope。但实际案例（2026-08-11）证明：文件名含 "Specification" 的 docx 文件内容可能也包含权利要求书。
> 仅凭文件名判断会导致整个 claims pipeline（A1_claims + A2_claims）被跳过，权利要求校对完全缺失。
> **scope=oa 时**：本步骤改为 OA 内容确认——转换后文本中应检出「第X次审查意见通知书 / 驳回决定 / 申请号 / 对比文件」等特征词；若 OA 检测为误判（内容实为说明书/权利要求），回退主流程按 spec/claim/full 判断并向用户汇报。

**执行时机**：文档转换完成（docx_to_text_subsup.py → txt）后立即执行，在 Step 0.5 分割之前。

```
# 在转换后的原文文本中扫描权利要求书标题行
grep_claims_in_src = 原文_txt 中是否存在独立标题行：
    - 日文：「【書類名】特許請求の範囲」
    - 中文：「权利要求书」（独立成行，非正文内引用）

# 在转换后的译文中同样扫描
grep_claims_in_trans = 译文_txt 中是否存在独立标题行：
    - 中文：「权利要求书」（独立成行，非正文内引用）

IF (grep_claims_in_src OR grep_claims_in_trans) AND scope != "full":
    → ⚠️ 内容检测到权利要求书，但文件名未指示
    → 自动升级 scope = full
    → 向用户汇报："文件名仅指示说明书，但内容检测到权利要求书，已将校对范围自动升级为 full"

IF NOT (grep_claims_in_src OR grep_claims_in_trans) AND scope == "full":
    → 文件名指示 full 但内容未检测到权利要求书标题
    → 保持 scope = full，但向用户提示："内容中未检测到权利要求书独立标题行，可能为说明书独案"

ELSE:
    → scope 维持 Step 0 的判断结果，无需调整
```

> **检测规则**：必须匹配**独立标题行**（行首【書類名】或行首"权利要求书"），正文中引用「…在权利要求书所记载的…」不触发。

> 🔴 CHECKPOINT · scope 升级后，Step 0.5 的分割范围、Step 1.5~1.7 脚本的 `--scope` 参数、Step 2+3 的 A agent 数量全部按新 scope 执行。

---

### Step 0.5: 分割说明书与权利要求书（⚠️ 高频 bug 点）

> **关键规则**：使用 Python 分割时，不能直接用"权利要求书"或"特許請求の範囲"做全文子串匹配。
> 段落正文内容（如【0107】"在**权利要求书**所记载的…"）也会命中，导致分割错误。
> 必须匹配**独立标题行**，而非正文中的提及。

**分割方式**：日文匹配 `【書類名】特許請求の範囲` 标题行；中文匹配独立成行的 `权利要求书`。

> **⚠️ 严重警告：分割后必须执行三步完整性验证，缺一不可。**

| 验证 | 内容 | 失败处理 |
|:----:|------|---------|
| 1 | 分段号连续性 | 🔴 阻断，重新检查分割逻辑 |
| 2 | spec 完整性（防静默截断） | 🟡 警告，重新从原始文件读取 |
| 3 | 总段落数对比 | 🔴 完全阻断，修复数据源后继续 |

> 🔴 CHECKPOINT · 验证3失败时，完全阻断，必须修复数据源或分割逻辑后才能继续
> **详细验证代码**：见 `references/split-validation.md`

---

### Step 0.5b: 项号一致性预检（v3.2.4 新增 —— 项数/项号不一致时必做）

> **背景**（2026-09-15 案号 190158「半导体装置」claims-only 实证）：译文与原文的**权利要求项数/项号可能不一致**——常见于 ①按客户指令修改（如「案1：把请求项2并入独立权利要求」，日文 8 项 → 中文 7 项、其后顺移一位）；②分案/国内阶段主动修改；③译文漏译或误并。此时**脚本层会全面失真**：
>
> | 脚本 | 失真表现 | 本案实测 |
> |------|---------|---------|
> | `deterministic_checks.py` 的 `num_parity` | 按「项号 ↔ 项号」对账 → 拿譯文权N 与原文請N 比（实际对应請N+1），候选 100% 假阳性 | 7 条候选 7/7 驳回 |
> | `verify_coverage.py` | 以**原文项数**为基准校验 `coverage.total` → 声称全覆盖但 total=译文项数 → 判 `coverage_undercount` | A1/A2 各 1 条假违规 |
> | `align_sentences.py` | 同上，按项号配对，对齐结果无意义 | 0 条缺口（无信息量） |
>
> **处理步骤（三步）**：
> 1. **预检**：分割后立即比对两侧项数（`claims_nos()` 计数）与每项首句语义对应关系。**项数一致** → 按常规流程；**项数不一致** → 先向用户确认该改动是否为既有指令产物（如客户指令书已明示合并），确认后进入 2。
> 2. **生成编号对齐版原文**：把原文各项按实际对应关系重编号为与译文一致的项号（合并项则拼接为一项、去掉被合并项的引用尾如「請求項1記載の」），引用号同步顺移（`請求項1乃至4` → `請求項1乃至3`），输出 `原文_{scope}_aligned.txt` + `_claim_mapping.md`（编号映射表）。**该文件仅供脚本消费，权威原文不变**，A1 必须读原始文件。
> 3. **传递映射给 A agent**：A1/A2 的任务 prompt 中附上编号映射表，并要求 `claim_no` 一律填**译文项号**、问题源自原文某项时在 description 注明「对应日文原稿【請求項N】」；A2 另需知悉 `num_parity` 候选属编号错位失真，须逐条驳回并留痕。
> 4. **B 阶段 0**：对 `coverage_undercount` 类违规，先判定是否为「项数不一致」的必然产物——若是，驳回为假阳性（须复核合并项内容无遗漏），**不生成补审 challenge、不作降权**。
>
> ⚠️ **另一类 num_parity 高频假阳性（与项号无关）**：译文全文使用**汉字数字**（第一电极/第二层）而原文用**阿拉伯数字**（第1電極/第2層）时，脚本按数字字符对账必然报「译文缺少 {1:N, 2:M}」。此类候选应整体驳回（理由：汉字数字转换 + 「いずれか1つ→任一项」的数字消失），但**必须逐条留痕**，且**不得与同项内真实存在的错译混淆**（本案权4 同时存在 num_parity 假阳性与真实绝缘对象错译，二者毫无关联）。

> 🔴 CHECKPOINT · 项数不一致且无法确认是否为既有指令产物时，暂停并向用户确认，不得径直按错位数据跑 pipeline

### Step 1: 术语表初始化（AI 内部处理，不输出文件）

> v2.5.0 变更：术语候选不再按 HIGH/MED/LOW 分级过滤。`confidence` 字段仅作为排序提示，所有候选均进入 AI 语义确认阶段。术语的重要性由 AI 在确认阶段统一判断，避免漏词。

```
# ⓿ 方向确定性校验（v4.1.0 接线；lang_detect.py 自 v3.3.2 加入后一直无调用点，只在版本历史里被提到）
RUN: python3 scripts/lang_detect.py 原文.txt 译文.txt
     # 输出 src/tgt/pair/capability/supported（含假名数/汉字数/日文专用字形/德文变元音等判据）
     # pair 与本案预期方向不符（如 中→日 被当成 日→中）→ **停**，先与用户确认方向，再继续
     # pair 不在支持列表（如 ja>de）→ **停**，把 langpairs --list 的可选项给用户，不得硬跑
RUN: python3 scripts/langpairs.py --pair '{src}>{tgt}'
     # 打印该对逐项能力：✓正常跑 / △降级跑 / ✗不适用。标 ✗ 的脚本一律不调用，
     # 并在 Step 7 的「本对未做的检查」里如实列出（这是交付声明的一部分，不是可选项）

# 语言对判断（v4.0.0：由日/英双轨扩为日/英/中三轨）
IF 原文含假名（日文）:
    RUN: python3 scripts/extract_candidates_ja.py 原文.txt \
        [--translation 译文.txt] -o candidates.csv
ELIF 原文含汉字且拉丁字母不占优（中文）:
    # 产出「中文原文 → 日文译文」方向表（字段语义与 ja/en 版相反）
    RUN: python3 scripts/extract_candidates_zh.py 原文.txt \
        [--translation 日文译文.txt] -o candidates.csv
ELSE:
    RUN: python3 scripts/extract_candidates_en.py 原文.txt \
        [--translation 译文.txt] -o candidates.csv

# 可选：LLM 并行发现（与正则结果取并集，补正则盲区）
RUN: python3 scripts/extract_candidates_llm.py 原文.txt --src-lang {ja|zh|en} --prompt
     # 把 prompt 交给 LLM，保存响应为 llm_terms.json
RUN: python3 scripts/extract_candidates_llm.py --merge candidates.csv llm_terms.json -o merged_candidates.csv

# 生成内部术语表（v4.7：按本案译文实际写法对齐；只生成一次，生成后锁定）
# 门户里：拆分出 原文/译文_{spec,claims}.txt 后调用工具 build_terminology()，只调一次。
#   候选去残片、术语库双向匹配（查候选 + 术语库反扫原文），术语库/简体写法能覆盖全部出现的直接定，
#   其余由模型逐段取译文原样写法；多种写法取次数最多，少数写法写入 _term_variants_{scope}.json，
#   由 term_semantic_audit（T 路）并入 agentT_{scope}_issues.json，经 B 复核。对不上的不进表。
# 有用户上传术语表时，仍按 update_terminology.py 以用户表为准。
# 门户外单独运行（无模型）：python3 scripts/align_terminology.py --dir . --no-llm
# 旧流程 confirm_terminology.py 不再用于生成 internal_terminology.md。

LOAD: 候选术语 + 术语库.csv + 多译文对照.csv
MERGE: 去重，冲突标记【待确认】（内部记录）
```

> ⚠️ **v4.0.0 踩坑记录（务必按此分支走）**：v3.x 只有 `extract_candidates_ja.py`（日语）
> 与 `extract_candidates_en.py`（英语），判断写的是「含片假名 → ja；**否则** → en」。
> **中文原稿既无假名也几乎无拉丁词，会被 ELSE 兜到英文提取器** —— 该脚本正则按 `[A-Za-z]`
> 切词、法律用语表是 `comprising/wherein`，在 15,201 字的真实中文专利申请（案号 234028-TOR）
> 上**仅抽出 23 条候选且多为 ASCII 残留**，即用户反馈的「中文候选是噪声」。
> 改用 `extract_candidates_zh.py` 后同文本得 **725 条**，**已知 MRI 术语 18/19 命中**
> （含括注缩写对「磁共振成像（以下，称为MRI）」、附图标记、法律套语），
> 且 10 个「词内截断 / 从句残片」**全部清除**（边界判定见版本历史 v4.0.0 ⑪）。
> **结论：判据不能只写「含不含假名」，必须显式给出中文分支。**

> **术语表格式说明（v2.13.1）**：
> - `.md` 输出：markdown 表格（`| 原文 | 译文 | 状态 | 备注 |`），可直接供 pre_scan.py / count_term_occurrence.py / risk_segment_selector.py 使用
> - `.csv` 输出：CSV 格式（`original, zh_translation, ...`），供人工审阅和 Excel 编辑
> - **注意**：下游三个脚本（pre_scan / count_term_occurrence / risk_segment_selector）只接受 `.md` markdown 表格格式

> **多译文对照表格式（6 列概念导向）**：
> - 结构：`原文(日语) | 译文(用|分隔) | 首选 | 领域 | 禁用/慎用 | 备注`
> - `首选`：默认译法，`pre_scan.py` 的术语检查以此为准，偏离首选才报风险（`--multi` 参数传入）。
> - `领域`：真多义术语的消歧标签（如 チャネル→半导体/通信）；`禁用/慎用`：台湾译法、误译、特定语境限用。
> - 新冲突条目（`update_terminology.py` 合并用户术语表时）首选留空，待人工判定。

> **术语候选分级说明（v2.5.0）**:
> - `confidence` 字段（HIGH/MED/LOW）仅用于候选列表排序和 AI 优先处理提示，**不决定候选是否进入术语表**。
> - 所有候选（除明确通用词外）均进入 `confirm_terminology.py` 的语义确认流程。
> - 确认后的最终状态：`确定`（有标准译法）、`待确认`（存在多译法冲突）、`待补充`（新词需 AI 补充译文）。
> - **v4.7 起术语表只生成一次、生成后锁定**：`internal_terminology.md` 为只读，旁边的 `.internal_terminology.sha256` 记录指纹，`run_prescan.py` / `split_pair_batches.py` 发现被改动即报错退出。主代理和各路子代理**不得**手工增删改、覆盖或重写术语表，也不得为「补译法」「改译法」再写一张；表里没有的词就是本案译文里对不上的词，不补。

> **注**：术语表不输出为独立文件，在最终报告中引用术语决策即可。

> **⚠️ 建表纪律（v3.2.16，硬约束）——「译文」列必须是译文中的连续字符串**：
> 下游 `pre_scan.py` / `count_term_occurrence.py` 按**字面连续串**在译文中检索。若「译文」列写入含省略号 / 不连续的词条
> （如「暂时**…**连接」「以**…**成为共用的方式连接」），则译文即使已正确译出，检索也**必然落空** → 产出成片
> 「原文 N 次 / 译文 0 次」的假阳性，白白推高 A2/B 的核销成本（2026-09-17 案号 176513 实证：5 组假阳性全部源于此）。
> **正确做法**：① 只把**连续**译法写入该列（如「负载箱」「断开」「功率」）；② 句式/不连续结构（「〜つつ」「〜たうえで」
> 「〜状態において」「以…方式连接」）**不入术语表**，改在 briefing 或 A agent 任务清单中以句式规则形式提示；
> ③ 确需保留时拆为两条连续子串，并在「备注」列写明「跨词，预扫描会落空，属预期」。

> **v2.5.0 增强**：术语提取器现在不仅提取纯片假名/纯汉字，还包括：
> - 混合词（汉字+片假名，如 `操作パネル`；片假名+汉字，如 `パネル部材`）
> - 符号说明/附图标记绑定（如 `59 ボタンブラケット`）
> - 英文/数字标记（如 `LED`、`図1`、`式2`）
> - 前缀剥离（`前記貫通孔` 同时保留 `貫通孔`）
> - 可选 `--translation` 参数，从中文译文中提取线索辅助确认
> - 输出新增 `parent` 字段，标记子串-父词关系（不删除子串，满足用户对底层词的一致性需求）

### Step 1.A: 增强术语提取 pipeline（v2.12.0 新增，可选）

> **v2.12.0 新增**：三阶段统计增强 pipeline，在正则提取基础上提升术语候选质量。
> 默认关闭，用户可通过 `--enhanced` 参数或显式调用开启。
> 
> 所有增强脚本独立运行，适合逐阶段执行（上游输出 → 下游输入）。

```
原始文本
    │
    ├─→ extract_candidates_{ja|zh|en}.py  # 阶段0：正则提取（按原文语种选一支）
    │       ↓ candidates.csv
    ├─→ score_candidates.py               # 阶段1：DC-value 评分
    │       ↓ candidates_scored.csv       #   追加 score/频率/嵌套惩罚
    │                                     #   中文加 --lang zh（嵌套父词只取最近一个）
    ├─→ filter_by_llr.py                  # 阶段2：LLR 通用词过滤
    │       ↓ candidates_filtered.csv     #   自动标记低领域特异词
    │                                     #   中文加 --lang zh（查内置中文常用词频表）
    ├─→ extract_candidates_llm.py         # 阶段P：LLM 并行发现
    │       ↓                             #   LLM 直接读原文输出术语
    │                                     #   --src-lang {ja|zh|en} 切换提示词语种
    └─→ [合并正则+LLM结果]                # 阶段P：取并集
            ↓ merged_candidates.csv
            ↓
    confirm_terminology.py                # 阶段3：AI 语义确认（现有）
```

**各阶段说明**：

| 阶段 | 脚本 | 功能 | 输入 | 输出 |
|:----:|------|------|------|------|
| 0 | `extract_candidates_ja.py` | 正则规则提取（日文原文） | 原文.txt | candidates.csv |
| 0 | `extract_candidates_zh.py` | 正则规则提取（中文原文，**v4.0.0**） | 中文原文.txt | candidates.csv（中文→日文方向） |
| 0 | `extract_candidates_en.py` | 正则规则提取（英文原文） | 原文.txt | candidates.csv |
| 1 | `score_candidates.py` | DC-value 评分（`--lang zh` 改最近父词口径） | candidates.csv + 原文 | + score/frequency/nesting 列 |
| 2 | `filter_by_llr.py` | LLR 自动过滤（`--lang zh` 查中文词频表） | candidates.csv + 原文 | + llr/domain_specificity 列 |
| P | `extract_candidates_llm.py` | LLM 并行发现（`--src-lang` 切提示词语种） | 原文.txt | llm_terms.json |
| 3 | `confirm_terminology.py` | AI 语义确认（现有） | candidates.csv | internal_terminology.md |

**配套工具**（P1 增强，独立使用）：

| 脚本 | 功能 | 使用场景 |
|------|------|---------|
| `score_collocations.py` | PMI 固定搭配识别 | 校对时检查「電源を投入する」等固定搭配的译法一致性 |
| `align_terms_labse.py` | LaBSE 跨语言术语对齐 | 新术语出现时，从历史译文库推荐译法 |

> **推荐用法**：校对时至少执行阶段 1（DC-value 评分），可显著减少 AI 在术语确认阶段的工作量。
> 对于超过 200 条候选术语的大案，建议执行阶段 1+2。

---

### Step 1.5+1.6+1.7: 预扫描（八脚本并行，v4.4.6 起 8 个——4 个产物族 + 术语审计 + 日文汉字残留 + 「所述」引用基础）

> 🔴 **默认用一条命令跑完（v4.6.8）**：下列六～八个脚本互不依赖、参数高度重合，
> 逐个 RUN = 逐个模型往返（每轮重发全部历史）。**默认只调用这一个**：
>
> ```bash
> RUN: python3 scripts/run_prescan.py \
>        --src 原文_spec.txt --trans 译文_spec.txt \
>        --terminology internal_terminology.md \
>        --scope spec|claims -o workspace/{案号}
> ```
>
> 它依次跑 pre_scan / check_terms / detect_structure_risks / deterministic_checks /
> detect_jp_chars / check_antecedent / align_sentences，产物名与单独调用完全一致，
> 并落 `_prescan_summary.json`（每步耗时、退出码、产物是否存在）——**看这一个文件即可判断哪步失败**。
> 只有需要单独重跑某一步时，才用下面列出的分步命令。

> **目的**：在 AI 校对前，先用脚本做全文级扫描，暴露逐段校对容易遗漏的系统性问题。
> **v2.13.2 变更**：三个脚本互相独立（都只依赖原文+译文+术语表），**必须并行执行**，不可用串行。
> **v2.20.0 变更**：新增第四脚本 `detect_structure_risks.py`（只依赖原文，与其余三脚本并行），对 13 类结构错误中可规则化的 6 类做召回式预筛，产出候选风险句供 A2 聚焦核查。
> **v3.1.0 变更**：新增第五脚本 `deterministic_checks.py`（P1-2，只依赖原文+译文）——数字/编号类检查全脚本化，凡可规则判定不交给 AI；产出候选问题供 A2/B 确认。
> **v3.2.0 变更**：新增第六脚本 `align_sentences.py`（只依赖原文+译文，可选术语锚点）——**句级对齐 + 漏译缺口检测**：段内切句→锚点匹配（数字/拉丁/术语）+ 单调 DP 对齐（容忍拆句/合句），**有共享锚点**的配对脚本自动核销（AI 不看），其余进 gap log（strong=疑似漏译 B 级 / weak=合并语序候选 C 级 / extra=多译候选 C 级）——异常驱动，成本与问题量成正比。治 omission blindness 高危区（段落对齐良好但段内少译一句）。
>
> ⚠️ **v3.2.14 补正上述设计假设**：原表述「对齐成功的句子脚本自动核销」经实测**不成立**——DP 中配对得分下限 `0.0` 恒大于「双方各跳一句」的 `-1.2`，故**锚点零交集的两句也会被判「对齐成功」并静默核销**（5 案 1376 对中低置信 81 对 = 5.9%；同期 strong gap 仅 1 条，原设计的主力信号被架空）。v3.2.14 起只有**有共享锚点**的配对可静默核销；低置信配对以 `alignment_pair_lowconf` 交 A2 核实，并由句索引 `_sentence_index_{scope}.csv` + `coverage.sentence_review` 做**句级核销**（机制与本轮实测数据见 Step 1.5 后的 🔴 块）。**v3.3.9**：低置信配对进一步拆成「强制裁决」与「不强制」两档——只有 `conflict`（双侧有锚点却零交集）与「仅原文侧有锚点」两类强制，`no_anchor` 与「仅译文侧有锚点」（原文术语词形未匹配，属证据缺失）不强制；并修掉「日文 `第1` ／ 中文 `第一`」序数写法差异造成的假阳性。

```
# ⚠️ 下面的 原文.txt / 译文.txt 只是占位，实际须用「带标记的版本」（命名不稳定，见「实测命名变体」）：
#    scope=spec 需【NNNN】段号（如 原文_spec.txt / 原文_full_numbered.txt），scope=claim 需【請求項N】或
#    【权利要求N】。喂错时 pre_scan / count_term_occurrence / detect_structure_risks 曾静默输出空表并
#    exit 0；v3.2.13 起三者加守卫，0 单元即 exit 2 并打印原因。
# ⚠️ v4.2.0：语言对不是 ja>zh 时，本块中「日文专用」的四个脚本要带 --pair（或按矩阵直接不跑）：
#    pre_scan / detect_structure_risks / detect_jp_chars / check_antecedent
#    先用 langpairs.py --pair '{src}>{tgt}' 看 ✗ 标记，标 ✗ 的不调用，并在交付里声明
# 八个脚本同时启动（并行，无依赖关系）：4 个产物族 + check_terms + detect_jp_chars + check_antecedent
RUN: python3 scripts/pre_scan.py \
        --src 原文.txt --trans 译文.txt \
        --terminology internal_terminology.md \
        --multi references/多译文对照.csv \
        --scope spec|claims|full \
        -o workspace/{案号}/_pre_scan.csv

RUN: python3 scripts/risk_segment_selector.py \
        --src 原文.txt --trans 译文.txt \
        --terminology internal_terminology.md \
        --scope spec|claims|full \
        -o workspace/{案号}/_risk_segments.json

RUN: python3 scripts/count_term_occurrence.py \
        --src 原文.txt --trans 译文.txt \
        --terminology internal_terminology.md \
        --scope spec|claims|full \
        -o workspace/{案号}/_term_count_mismatch.csv

RUN: python3 scripts/detect_structure_risks.py \
        --src 原文.txt \
        --scope spec|claims|full \
        -o workspace/{案号}/_structure_risks.csv

# v3.1.0：确定性数字检查（spec 与 claim 各跑一次，OA 模式对 numbered 文本跑，--scope spec）
RUN: python3 scripts/deterministic_checks.py \
        --src 原文.txt --trans 译文.txt \
        --scope spec|claims \
        -o workspace/{案号}/_deterministic_checks.csv

# v3.2.17：日文汉字残留检测（只依赖译文；spec 与 claim 各跑一次）
RUN: python3 scripts/detect_jp_chars.py \
        --trans 译文.txt \
        --scope spec|claims \
        -o workspace/{案号}/_jp_chars.csv

# v3.2.17：所述引用基础检查（只依赖译文；claim 跑一次）
RUN: python3 scripts/check_antecedent.py \
        --trans 译文.txt \
        --scope claims \
        -o workspace/{案号}/_antecedent.csv

# v3.2.0：句级对齐缺口检测（spec 与 claim 各跑一次，--terminology 启用术语锚点可提升对齐精度）
# v3.2.14：同时产出句索引 _sentence_index_{scope}.csv（句级核销的客观分母），默认自动派生
RUN: python3 scripts/align_sentences.py \
        --src 原文.txt --trans 译文.txt \
        --scope spec|claims \
        [--terminology internal_terminology.md] \
        -o workspace/{案号}/_alignment_gaps.csv
```

**各脚本输出摘要**：

| 脚本 | 输出文件 | 核心内容 |
|------|---------|---------|
| `textnorm.py` | （模块，无独立产物） | **v4.4.9 新增** 文本归一唯一实现：`FW_DIGITS`（全角数字→半角）、`to_half()`、`numbers()`（多重集，`mark=False` 用 `\d+` 与 num_parity 一致；`mark=True` 用带连字符的附图标记正则）、`number_set()`、`split_sentences(text, ascii_dot, keep_original)`（v4.5.0：只按句末标点 `。！？!?` 切——**不切分号、不切小数点**；在归一副本上切再回原文切片）。原「全角归一」在 10+ 脚本各写一遍，现统一 import 本模块 |
| `pattern_rules.py` | （模块，无独立产物） | **v4.4.7 新增** 句式规则唯一实现：`RULES`（ja/expected/bad/note/priority + `require_src` 附加限定）、`verdict()` 统一判定（expected→ok / bad→risk / 第三种表达不判）、`repeated_fragment()` 重复片段检测；`pre_scan.py` 与 `risk_segment_selector.py` 均 import 本模块，规则只改一处 |
| `pre_scan.py` | `_pre_scan.csv` | **v4.4.5 起只做两件事**：高频句式译法一致性（偏离 expected 才报）+ 句子级冗余；术语部分见下一行 |
| `check_terms.py` | `_term_consistency.csv` + `_term_count_mismatch.csv` | **v4.4.6 术语审计唯一入口**（合并原 `check_term_consistency.py` 译法维度 + `count_term_occurrence.py` 频次维度 + `risk_segment_selector` 的 `terminology_check` 对照表）：一次切分、一次扫描同时出两张表——译法表（术语×写法，`issue_type ∈ {偏离首选,多译法,未匹配,一致}`）与频次表（句级/段级次数不等，含原文/译文原句）；口径统一，不再三处各算一遍 |
| `risk_segment_selector.py` | `_risk_segments.json` | 说明书风险段落（**仅内容级信号**：长度比/编号缺失/重复片段/句式模式）+ 权利要求强制审阅项 + 抽样正常段落；**v4.1.1 起术语译法不再参与风险判定**，改出 `terminology_check` 对照表（表定译法 vs 译文命中次数 + 首现段 + 该段译文片段，不判对错） |
| `count_term_occurrence.py` | `_term_count_mismatch.csv` | 术语出现频次不匹配项（漏译/多译/假阳性待确认） |
| `detect_structure_risks.py` | `_structure_risks.csv` | 13 类结构错误中 6 类可规则化类型的候选风险句（格助词管辖/被动使役/否定范围/による修饰/限定词/上下标），供 A2 聚焦 |
| `deterministic_checks.py` | `_deterministic_checks.csv` | **v3.1.0**：数字对账（附图标记/数量/日期漏译）/编号家族序列（式N・数N・図N・步骤N 跳号缺号）/权利要求引用合法性（后向引用・自引用・引用不存在）/段落引用存在性/上下标数量对账/**成对符号对账（括号・引号・书名号）/译文=源文（漏翻译・日文残留）/全角半角标点与空白混用**，全部 severity=B 候选 |
| `detect_jp_chars.py` | `_jp_chars.csv` | **v3.2.17**：日文汉字残留检测——用「日文新字体→中文简体」字形映射表精确匹配译文中残留的日文专用字形（渉/値/実/駆/動/揺/側/線/軸 等约 70 字），severity=B 候选，供 A2 核实 |
| `check_antecedent.py` | `_antecedent.csv` | **v3.2.17**：所述引用基础检查（引用链四步核查法·半机械化）——解析引用图 + 引用节点并集 + 「所述X」字面前缀搜索，产出「字面找不到引用基础」的候选（高置信缺失），severity=B 候选，供 A2 核实；术语等价/句内回指/路径级精确判定留给 A |
| `align_sentences.py` | `_alignment_gaps_{scope}.csv` + `_sentence_index_{scope}.csv` | **v3.2.0**：句级对齐缺口——strong（原文句锚点在段内译文完全未出现，疑似漏译，B级）/ weak（未匹配但锚点出现过，合并・语序候选，C级）/ extra（译文句锚点未见于原文段，多译候选，C级）。**v3.2.14 新增 `alignment_pair_lowconf`**（C级）：**配对成立但锚点依据薄弱**——`conflict` 双方有锚点零交集 / `one_side` 单边锚点丢失（`no_anchor` 默认隐藏）。**v3.2.14 第二产物**：句索引 `_sentence_index_{scope}.csv`（逐句 status/needs_review/pair_id），是句级核销的客观分母。**v3.3.9**：① 序数锚点归一（日文 `第1` ／ 中文 `第一` → 同一锚点 `N:1`，修「待判定句数随术语表规模漂移」的假阳性）；② **强制裁决只看正面证据**（`needs_review` 收紧：只 conflict 与「仅原文侧有锚点」强制，`no_anchor` 与「仅译文侧有锚点」不强制）；③ 句索引新增 `evidence` 列（`shared=N/M` 或 lowconf 明细），让「0 条待复核」自证是「查了没问题」而非「探针没跑」 |

> ⚠️ **deterministic_checks / detect_jp_chars / check_antecedent / align_sentences 的消费方式**：不进 briefing（briefing 输入不变），直接作为 **A2 的上下文**（A2 逐条核实候选并判定成立与否）与 **B 的覆盖度校验依据**。A agent 任务清单中的编号笔误/附图标记/漏译/日文汉字残留/所述引用基础巡检类检查由"主动巡检"改为"核实脚本候选"——脚本漏检的问题仍须报告，但主力是脚本。

> 🔴 **句级核销（v3.2.14）——为什么段级核销不够**
>
> 段级核销的 `coverage.checked = "1-120"` 是一个**不变量**：段落【0021】里 5 句只判了 2 句、与全判 5 句，写出来的字符串**完全一样**。因此它证明的是「这段被翻开过」，不是「每句都被判过」——**一份不可证伪的自述**。缺口不在段间（整段跳过会留下断号，脚本一比对就出来），而在**段内少判**：段落对齐良好、编号连续、脚本层零告警，只是 5 句里判了 2 句。`align_sentences.py` 的 docstring 自己就把这里标为最高危区（「段落对齐良好但少译一句 = omission blindness 高危区」）。
>
> v3.2.14 的三方分工把它变成可证伪的命题：
>
> | 环节 | 承担者 | 内容 |
> |------|--------|------|
> | **分母** | 脚本（客观事实） | 句索引 `_sentence_index_{scope}.csv`，逐句标 `status` 与 `needs_review` |
> | **销号** | A（申报） | `coverage.sentence_review` 的 `reviewed` / `dismissed`，按**配对级** ID 销号 |
> | **校验** | 脚本（机械比对） | `verify_coverage.py` 校验销号集合 ⊇ `needs_review=1` 集合，未覆盖即违规 |
>
> **`needs_review=1` 只有两类**——脚本无法独立核销、必须 AI 给结论的：`gap_strong`（原文句疑漏译）与 `auto_cleared_lowconf`（**v3.3.9 收紧后**：`conflict` 型 + 「仅原文侧有锚点」的 `one_side` 型）。其余句子的状态为 `auto_cleared`（有共享锚点，脚本已核销，AI 不看）/ `gap_weak` / `extra`，均不计入待办。**实测规模很小**（5 案件 1376 对配对中：强锚定 1295 = 94.1%、低置信 81 = 5.9%），故逐条销号的成本可忽略——这也是本机制「近乎零 token」的实测依据。
>
> ⚠️ **v3.3.9 为什么把「低置信」拆成强制／不强制两档**：`needs_review` 是**客观分母**，分母里混假阳性等于把 AI 的裁决预算烧在非问题上，更坏的是会**诱导 A 为凑核销率而编造 `reviewed`**——与提示词自己的「宁可少而准」直接冲突。判据只有一条：**只看「正面证据」，不看「证据缺失」**。
>
> | 低置信类型 | 是否强制裁决 | 理由 |
> |---|---|---|
> | `conflict`（双侧都有锚点却零交集） | ✅ 强制 | 正面证据：配对可疑（错配/错位） |
> | `one_side`，**原文侧**有锚点 | ✅ 强制 | 正面证据：译文侧一个锚点都没有 → 疑截断/漏译 |
> | `one_side`，**仅译文侧**有锚点 | ❌ 不强制 | 证据缺失：只是原文那句的**术语表词形没被匹配上**（活用语尾，如 `含む` vs `含まれる`），非缺陷 |
> | `no_anchor`（双侧都无锚点，仅按长度比配对） | ❌ 不强制 | 证据缺失（原有行为） |
>
> **实测标定**（2026-09-25，232766 案说明书 173 对配对；见下方 v3.3.9 版本历史）：旧规则强制裁决 5 对、**5 对全是假阳性** —— 4 对源于「日文写 `第1` ／ 中文写 `第一`」的**序数写法差异**（已由 `_ordinal_anchors` 从锚点层修掉），1 对是「原文 `含まれる` ／ 译文 `包括`」的活用语尾差异。收紧后本案 **0 对**，与 262 条术语表的 skill 侧一致 —— 即「待判定句数」**不再随术语表规模漂移**（旧行为：70 条表 → 5 对，262 条表 → 0 对，同一个案卷因术语表大小给出不同的待办量，属**不可比的自述**）。
>
> ⚠️ **「0 条待复核」必须能自证**：`needs_review=0` 有两种完全不同的成因——「脚本比过了、锚点对得上」与「脚本压根没比」。v3.3.7 就栽在这里（skill 侧 407 行句索引 `needs_review` 全 0，被读成「探针全哑」，实为「术语表 262 条锚点充足、真无强制项」）。故 v3.3.9 给句索引加 **`evidence` 列**（`shared=N/M` 或 `lowconf:<kind> shared=… src_anc=… trans_anc=…`），并让控制台在 0 条时打印依据（「**不等于探针没跑**：逐句比过锚点后无强制裁决项（已配对 N 对高置信 + lowconf no_anchor M 对不强制）」）。
>
> ⚠️ **低置信配对为何不能静默核销**（实测驱动）：`match_score()` 在锚点零交集时返回 `0.0`，而 DP 里「双方各跳过一句」的代价是 `SKIP_PENALTY×2 = -1.2` —— **`0.0 > -1.2`，所以锚点完全不同的句子对也会被判为「对齐成功」并静默核销，AI 永远看不到**。这同时解释了另一个反直觉的实测结果：5 案件合计 **strong gap 仅 1 条，而低置信配对 70 条**——DP 倾向硬配而非跳过，原设计的主力信号（strong gap）实际被架空了。实证错配：232925-HYU 段74 原文句1「本発明の実施形態は、以下の特徴を含む。」被配到译文句2「拍摄装置，对所述工具的作业的对象物进行拍摄；」（该段为特征清单，`（特徴1）` 被改写成权利要求式表述，结构差异大 → DP 路径偏移）。
>
> 边界：**核销 ≠ 判对**。它保证的是「每句都被判过」，不保证「判得对」；销号只要求给出结论（成立记 issue / 不成立给理由并入 `dismissed`），**不要求逐句展开明细**，故输出量按「区间申报 + 仅对问题项展开」设计。

> 🔴 CHECKPOINT · **六个**预扫描输出全部生成后，立即执行 Step 1.8 生成 briefing
>
> ⚠️ **v4.2.0 非 ja>zh 语言对**：按 `langpairs --pair` 的 ✗ 标记，`_pre_scan.csv` / `_term_count.csv` 可能**不产出**。
> 此时 `generate_briefing.py` 仍可运行（对应节标「本对不适用/未产出」并打 WARN），**不得因缺文件跳过 briefing**——
> 否则 A2 拿不到任何风险聚焦信息，退化成无地图盲审。（deterministic_checks.csv / alignment_gaps.csv / v3.2.14 句索引 均不进 briefing，与预扫描并行生成即可，不阻塞 Step 1.8）。

---

### 扫描件与图片：OCR 双引擎（v4.6.0）

> 仅在**没有文本层**时才用 OCR。有文本层的 PDF/docx 直接取文本（上下标靠 `vertAlign`/字体基线判断，
> OCR 会把 `L₀` 读成 `Lo`，反而引入错误）。

| 引擎 | 中文 | 日文 | 英文 | 速度（2 核 CPU） |
|---|:--:|:--:|:--:|:--:|
| `paddle`（PP-OCRv5 mobile） | ✅ 准 | ✅ 准 | ✅ 准 | 60~80s/页 |
| `tesseract` | 一般（易错字） | ✅ 较准 | ✅ | 7~20s/页 |

**默认策略（engine=auto）**：中文/英文 → paddle；日文 → tesseract。
用户明确要求统一用 PaddleOCR 时，日文也传 `engine='paddle'`（实测日文精度与 tesseract 相当，但慢 8 倍）。

**不要混载语言**：`tesseract -l chi_sim+jpn` 会互相干扰——实测中文页混载比单 `chi_sim` 更差
（`2026年08月20日` 被读成 `126年的月0有`）。务必按语种单载。

**多页扫描件**：先 `pdftoppm -r 300 -png`，再逐页 `ocr_image`；页数多时直接用 CLI 一次处理，
避免每页重复加载模型（PaddleOCR 每次启动约 6s）：

```bash
/opt/ocr-venv/bin/python /opt/ocr-venv/ocr_cli（外部 CLI，不在本技能 scripts 内） 第1页.png japan 第1页.txt
```

---

### Step 1.8: 生成 Agent Briefing（v2.17.1 更新）

> **目的**：将预扫描产物压缩为精简 briefing，供 A2/B agent 使用。
>
> **v4.5.3 明确口径：只有 4 个产物进 briefing** —— `_pre_scan.csv`、`_term_consistency.csv`、
> `_term_count_mismatch.csv`、`_risk_segments.json`。其余（`_structure_risks.csv`、
> `_deterministic_checks.csv`、`_jp_chars.csv`、`_antecedent.csv`、`_alignment_gaps_*.csv`、
> `_sentence_index_*.csv`）**不进 briefing**：它们是候选清单，由 A2/B 直接读取并逐条确认，
> 塞进 briefing 会让上下文膨胀、且容易被当成已确认结论。
> A1 agent 不读 briefing，直接读全文。
>
> ⚠️ **实测体积（v3.2.13）**：`_briefing_spec.md` **36.2~277.3 KB**、`_briefing_claims.md` **4.8~27.9 KB**；
> v2.15.0 的「~80KB」设计目标**已失效**（细节见 `references/performance.md`）。
>
> ⚠️ **重要**：说明书和权利要求书有**各自独立的** pre_scan / term_count / risk_segments 数据，
> 因此必须**分两次调用** generate_briefing.py，用 `--output-name` 指定不同输出名，**不可合并为一次调用**
> ——三个输入各只含一个 scope 的数据，合并会让另一侧统计**静默出错**（v3.2.13 起发 stderr 警告）。

```bash
# 说明书 briefing（使用 spec 专用预扫描数据）
python3 scripts/generate_briefing.py \
        --pre-scan workspace/{案号}/_pre_scan_spec.csv \
        --term-count workspace/{案号}/_term_count_mismatch_spec.csv \
        --risk-segments workspace/{案号}/_risk_segments_spec.json \
        --term-consistency workspace/{案号}/_term_consistency_spec.csv \
        --src-spec workspace/{案号}/原文_spec_split.txt \
        --trans-spec workspace/{案号}/译文_spec_split.txt \
        --output-name _briefing_spec.md \
        -o workspace/{案号}/

# 权利要求 briefing（使用 claims 专用预扫描数据）
python3 scripts/generate_briefing.py \
        --pre-scan workspace/{案号}/_pre_scan_claims.csv \
        --term-count workspace/{案号}/_term_count_mismatch_claims.csv \
        --risk-segments workspace/{案号}/_risk_segments_claims.json \
        --term-consistency workspace/{案号}/_term_consistency_claims.csv \
        --src-claims workspace/{案号}/原文_claims_split.txt \
        --trans-claims workspace/{案号}/译文_claims_split.txt \
        --output-name _briefing_claims.md \
        -o workspace/{案号}/
```

**输出**：`_briefing_spec.md` + `_briefing_claims.md`（两次独立调用，互不覆盖）

**Briefing 结构**（说明书 5 段式）：
- ① 统计概览：段落数、风险项数、术语组数
- ② 术语频次不匹配汇总：全部条目，只保留术语/次数/段落号（无完整句子）
- ③ 预扫描风险项：按段落分组，每段一行
- ④ 风险段落列表：段落号 + priority + 触发原因（无文本）
- ④b 术语口径对照（v4.1.1）：表定译法 vs 译文命中次数 + 首现段 + 该段译文片段，**只列事实不判对错**
- ⑤ 涉及段落原文/译文对照：②③④ 的并集，每段只出现一次

**Briefing 结构**（权利要求）：
- ① 统计概览
- ② 全部权利要求原文/译文对照（文本量小，全部嵌入）

> 🔴 CHECKPOINT · briefing 文件生成后，进入 Round 1。

---

### Step 1.9: 术语表瘦身（v3.2.12 新增 —— 削 A/B agent 共享上下文）

> **动因（2026-09-17 实测 10 案例）**：`internal_terminology.md` 是**每个 A/B agent 的共享上下文**，
> 实测体积 **96.6 ~ 139.8 KB**，其中「译文线索」摘录列占 ~78%、且 ~65% 是**跨行重复**
> （486 行只对应 114 个不重复线索，最高频线索重复 18 次；486 行里仅 ~10 行含真正的译法）。
> 这解释了「正文体量比 spec:claims = 7.07:1，但 A agent 耗时比只有 1.34:1」——
> claims agent 只读 ~14 KB 正文却仍要吞 96.6 KB 术语表，**共享上下文把 scope 差异稀释了**。
> 故 Round 1 的优化杠杆是**削共享上下文**，不是按正文段落数重排槽位（详见 `references/performance.md`）。

```
python3 scripts/slim_terminology.py -w workspace/{案号} --stats
```

- **产物** `workspace/{案号}/_terminology_slim.md`：把「译文线索」摘录替换为**段落号定位**
  （≤8 字节，且严格更有用——agent 可直接跳段），按段落聚合部件/符号术语。
  分三节：A 译法映射（可照抄）／B 部件术语（按段号索引，译法回译文核对）／C 无译法信息。
  **术语清单与译法映射零丢失**（实测 486 条 → 458 + 18 + 10 = 486）。
- **自决门槛**：节省不足 5% 时不写文件（小表本来就紧凑，加表头反而变大）。
  故下游一律以「**文件是否存在**」判断用哪一份，无需额外参数。
- **`{术语表}` 约定**：本 skill 全文 A/B/AC agent 上下文中的 `{术语表}` 均表示
  **`_terminology_slim.md`（若存在）否则 `internal_terminology.md`**。
  脚本类调用（预扫描 `--terminology`、`confirm_terminology.py -o`）**一律使用原表**，不受影响。
- 实测：232925-HYU 96,606 → 8,710 字节（-91%）／232772-HAA 101,706 → 8,703（-91%）／
  231459 139,825 → 15,954（-89%）；小表案例（196386 2.8 KB、189734 1.6 KB）自动跳过。
- ⚠️ 本步骤削减的是**上下文体积**（6 个 A/M agent 各省 ~88 KB，B 同样受益）；
  对墙钟的影响**尚未单独实测**，不得引用未验证的加速比例。

---

### Step 1.95: 段对切分与逐对校对（v4.1.0 —— 原「S 路逐句语义校对」并入 A1；编号于 v4.2.4 由 1.75 改为 1.95，因它实际执行在 1.9 之后）

> **v4.1.0 变更**：原 **S 路（独立 agent）取消**，其五个关系维度并入 A1 的判据 B；本步只做
> **前置切批**，实际裁决发生在 Step 2+3 的 A1 批次（`agentA1_{scope}` 改为分批 spawn）。
> 合并不是因为 S 的条目多余——它的五维本就落在 A1 的「错译 + 13 类结构错误」里；
> 真正缺的是 **A1 通读式检索报不出这五类**（233078：清单全写着，四类零命中）。
> 故合并保的是**读法**（逐对强制裁决、不答不算完成），不是把清单抄一遍。
> 独立 spawn 带来的重复登记与两套判据，则随合并一并消失。
>
> **动因（原始证据，2026-11-19 案号 233078）**：`_sentence_index_*.csv` 的判定依据是**锚点重合**
> （`auto_cleared shared=3/3`），不是语义比对。该案 1277 行索引 `needs_review=0`，各路 A/M
> 加独立复核共 55 条问题中，**语气/助词/倍数/修饰管辖四类一条未报**；而逐对试点 50 对一次抓出 8 条。
> 复现的缺陷同 v3.3.7 记录的「术语表越全 → 漏译探针越哑」（当时 407 行 needs_review 全 0），系第二次复现。

**触发**：完整模式启用（A1 分批逐对）；快速模式、OA 模式不启用——快速模式本就不跑 A1，OA 的译文为日/英文、五维判据为日中而设。

**前置：段落按内容对齐（v4.0.11）**

```bash
python3 scripts/align_paragraphs.py --src 原文_spec.txt --trans 译文_spec.txt \
    --scope spec -o .
```

段号在两侧**本就不同**（译文删段/并段是常态：232921 的 25 段纯代码段落，译文删掉后
此后编号整体与原文不一致）。按号硬配会把结构性错位读成「整块漏译」。本脚本用
`para_mark.align_by_anchor()`（数字／拉丁词／汉字二元组锚点 + 单调 DP + 允许留空）
做内容配对，输出 `_para_align_{scope}.csv/json`：

- `matched`：1:1 配对（含 score）
- `merged`：原文段被并入前/后一段译文（v4.1.0 起**双向**判定）→ 判「是否完整并入」
- `src_only`：原文段无对应译文 → **漏译候选**（不是结论）
- `trans_only`：译文多出 → 多译候选
- `code_block`：CJK 占比 <5% 且 >40 字的纯代码/公式段 → **不得判段落漏译 A 级**
- `weak_match` / `empty_side`：锚点弱 / 任一侧为空 → 按未配对处理

切批时**所有 kind 都会变成段对**（未配对的不另落 orphan 文件，而是以 `src_only` / `trans_only`
的单边段对进批，并自动附带前后各一对的原文与译文作邻域证据）。实测（773 段的 232921，
人为删去 601/609/669 模拟译文）：**恰好 3 段标为 code_block、其余 770 段全部 1:1，无整体错位**。

**段号类问题不入正文**（v4.0.11）：两侧段号是各自排版产物，「段落编号不连续／未标注段落号／
章节标题与编号排布不统一」一律标 `archive`（留档、不作问题），不再占 C 级位。

**两步（前置）+ 一次回收**：

```bash
# ① 段落按内容对齐（段号仅辅助）—— A1 的配对来源
python3 scripts/align_paragraphs.py --src 原文_spec.txt --trans 译文_spec.txt \
    --scope spec -o .

# ② 段对切批（含判据、段对全文、该批待判句）
#    默认 batch-size 80、max-chars 24000（v4.5.8 由 60 提高，减少批次与模型往返）；
#    仅当 A1 出现漏判/输出截断等退化信号时，才下调到 60
python3 scripts/split_pair_batches.py --align _para_align_spec.json \
    --overlap 10 \
    --src 原文_spec.txt --trans 译文_spec.txt --scope spec \
    --sentence-index _sentence_index_spec.csv --batch-size 80 -o .

# ③（Step 2+3 的 A1 批次跑完后）回收：引文核验 + 台账 + 缺判墙 + 合成正式文件
python3 scripts/merge_pair_verdicts.py --index _pair_batch_index_spec.json \
    --verdicts _pair_verdicts --cross _cross_para_spec.json \
    --src 原文_spec.txt --trans 译文_spec.txt --scope spec --require-full -o .
# 缺判 → exit 2；清单见 _pair_coverage_spec.json
```

> **段对不是「凑一对」**：`src_only` / `trans_only` / `merged` / `code_block` / `weak_match`
> 各有处置（见批内表格）；`matched` 但 score < 0.15（无共享锚点）标「**配对存疑**」，
> 要求 A1 先判配对是否成立。原因：全汉字段落没有数字可锚时，脚本无法区分「同义异形」与「配错」
> （日文汉字与简体不同形，二元组重合度天然低），这一步只能交给读得懂两种语言的角色。

**判据 B：五个关系维度，不是关键词清单**（v4.0.5 重构，v4.1.0 并入 A1；逐维度的判定细则与反例见 `references/sentence-semantic-agent.md`，该文件现为 **A1 判据 B 的细则**，不再是独立角色契约）。理由：词表只覆盖已发现的实例，
换一个同义日文表达即失效；关系维度覆盖的是**错误形态**。逐句依次问：

| # | 维度 | 判定问句 | 典型漂移 |
|---|---|---|---|
| ① | 限定强度 | 原文是「必须／优选／可以」哪一档？译文同档吗？ | 优选→可以；两档被译成同一档 |
| ② | 集合性质 | 列举穷尽还是举例？成分封闭（からなる）还是开放（含有）？ | `や`→和；`など` 被吃；`からなる`→含有 |
| ③ | 管辖范围 | 该修饰语／状语／并列项管到哪一段？ | `またはＢによって形成` → 把Ａ也算作形成者 |
| ④ | 量化框架 | 这个数字是倍数／增量／占比／上下限？基准点是谁？ | `1.2倍高い`→「高1.2倍」（读成 2.2 倍） |
| ⑤ | 专业义项 | 该词在本领域取哪个义项？是否丢了承载限定的语素？ | `格子点`→晶格点；`地鉄`→「基底」丢「铁」 |

⚠️ 这类错误的中文**往往比原文更通顺**（「可以为」比「优选为」顺），故「读着别扭才可疑」对其反向失效。

**分级口径（v4.0.5 修正）**：`偏差` 不再一律记 C。五类关系偏移登记为 Ⅱ 档（→ B），
理由：「优选变可选」「封闭变开放」「管辖错挂」「倍数框架」直接影响范围解释与实施例支持范围，
按「表面是否刺眼」压到 C 是比漏检更危险的偏差。

**P0 加固（v4.0.6，针对「强度类整类零命中」）**：

1. **量化框架进脚本**：`deterministic_checks.py` 新增 `multiplicative_frame` 候选——扫日文
   `N倍高い／N倍多く／％増`，比对译文是否出现 `高N倍／多N倍／增加N倍`（基准点错位）
   或整段丢失「倍」。本案 233078 命中 [0113][0129] 2 条、零误报；数字字符串一致时脚本层原本完全看不见。
2. **覆盖闸门**（v4.1.0 起由段对回收承担）：`merge_pair_verdicts.py --require-full` 未跑全则退出码 2，并写
   `_pair_coverage_{scope}.json`（列出缺判段对）。原句级版本 `merge_sentence_verdicts.py --require-full`
   已归档至 `scripts/_legacy/`（见其 README）。**理由**：强度类问题分布稀疏，
   少跑一批就可能整类零命中，而台账上只会显示「未裁决」，不会报警。
3. **关系类撤销不得静默消失**：`flag_single_source.py` 在关系类条目的送审包内加硬约束
   （「只是语气」不构成撤销理由，撤销须给原文语义依据）；`apply_single_source_review.py`
   对关系类条目的 `撤销` 一律改为**降级 C 级留档**（`review_verdict="撤销→降级留档"`），
   不再从清单消失。**理由**：这类错误的中文往往比原文更通顺，撤销门槛天然偏低，
   本案两轮 skill 的强度类零命中很可能就死在这一步。

**四条实现约束**：

1. **句数不等的段落整段成对**（脚本已内置）。按序硬配会产生「原文整段 vs 译文第一分句」的伪句对，
   233078 实测：段[0101] 原文 3 句、译文 5 句，硬配后 agent 判出 2 条「严重漏译」，全是配对错位。
2. **`_sentence_index` 不能当配对源**：它只对低置信句记 `pair_id`（本案 633 句只有 13 对显式配对），
   不覆盖 `auto_cleared` 句。配对一律走 `_para_align_{scope}.json`；索引只用于取「待判句」清单。
3. **引文必须可回溯**：`src_quote`/`trans_quote` 由脚本回原文/译文核对，不实者标 `unverified` 并在台账留痕。
4. **合并后分工仍要守**：术语候选的成立/驳回归 A2（脚本候选的消费方）、格式标点归 M；
   A1 只判「该对里术语用错/漂移」与段内结构与语义，避免同一处缺陷各报一次。

**成本**：段对远少于句对（605 句对约合 120~180 段对）。批 60 → 每 scope 2~3 批，墙钟低于原 S 的 7 批；
单批上下文更大（段全文而非单句），token 略升。跨段汇总遍另计 1 次。

### Step 2+3: 统一校对 pipeline（v2.16.0 双模式）

> **v3.2.16 变更**：新增 M 路（单语通读 agent）。完整模式 Round 1 由 4 路增至 6 路（v4.1.0 起 A1 再按段对分批，批数见 `_pair_batch_index_{scope}.json`）
> （4 个 A + 2 个 M）；**快速模式与 OA 模式不启用 M**（理由见各自小节）。
> **v2.16.0 变更**：新增快速模式。脚本 pipeline 全走，但跳过 A1（读全文），仅保留 A2（读 briefing）+ B。
> **v2.15.0 变更**：原 Step 2（说明书）和 Step 3（权利要求）合并为统一 pipeline。
> 完整模式：A1 按段对**分批**（spec / claims 各 N 批）+ A2×2 + M×2 一次性并行启动，1 个 B 统一仲裁，
随后 A1 跨段汇总遍（串行）。A1 读段对批包，A2 读 briefing，M 读译文全文。
> 快速模式：2 个 A2 agent 并行启动，1 个 B agent 统一仲裁。

#### Agent 命名约定（v3.2.10 统一）

> **规则**：输出文件名 = `agent` + **角色主干** + 可选 `_<scope>` 段 + `_issues.json`；**spawn 标签 = 文件名去掉 `_issues.json`**。一个角色一个名字，不再使用 spawn 序号。
>
> **改名动因**：旧版 spawn 序号（`agent1`~`agent5`）与角色**不对应**——`agent3` 实为 A1_claims、`agent4` 实为 A2_claims；文件名另有两套编码（按角色的 `agent1_spec`／`agent2_spec`，按字母的 `agent_c_`／`agent_ac_`）。三套标识并存，排查与脚本对接时极易把文件配错 agent。

| 角色 | spawn 标签 | 输出文件 | JSON `scope` |
|------|-----------|---------|:------------:|
| A1（说明书·段对逐对，**分批**） | `agentA1_spec` | 批次 `_pair_verdicts/spec_pNN.json` → 合成为 `agentA1_spec_issues.json` | `spec` |
| A1-跨段（说明书·汇总遍，串行） | `agentA1_spec_cross` | `_cross_para_spec.json` → 并入合成文件 | `spec` |
| A2（说明书·briefing 聚焦） | `agentA2_spec` | `agentA2_spec_issues.json` | `spec` |
| A1（权利要求·项对逐对，**分批**） | `agentA1_claims` | 批次 `_pair_verdicts/claims_pNN.json` → 合成为 `agentA1_claims_issues.json` | `claims` |
| A1-跨段（权利要求·汇总遍） | `agentA1_claims_cross` | `_cross_para_claims.json` → 并入合成文件 | `claims` |
| A2（权利要求·briefing 聚焦） | `agentA2_claims` | `agentA2_claims_issues.json` | `claims` |
| M（说明书·单语通读，**只读译文**） | `agentM_spec` | `agentM_spec_issues.json` | `spec` |
| M（权利要求·单语通读，**只读译文**） | `agentM_claims` | `agentM_claims_issues.json` | `claims` |
| T（术语语义审计，**工具调用，不 spawn**） | —（调用 `term_semantic_audit(scope)`，工具内部自行分块、回原文核证） | `agentT_spec_issues.json` ／ `agentT_claims_issues.json` | 按文件段 |
| ~~S（逐句语义校对）~~ | **v4.1.0 并入 A1**，不再单独 spawn | 判据并入 A1 判据 B；批次机制沿用 `split_pair_batches` / `merge_pair_verdicts` | — |
| B（交叉仲裁，原 `BC`） | `agentB` | `merged_issues.json` | — |
| C（抽样审计） | `agentC` | `agentC_spec_issues.json` ／ `agentC_claims_issues.json` | 按文件段 |
| A1（OA·全文审阅） | `agentA1_oa` | `agentA1_oa_issues.json` | `spec` |
| A2（OA·briefing 聚焦） | `agentA2_oa` | `agentA2_oa_issues.json` | `spec` |
| AC（对比文件引用核查） | `agentAC` | `agentAC_issues.json` | `spec` |

**三条硬约束**（改名时必须同时满足）：

1. **glob 不可破** —— 文件名必须匹配 `agent*_issues.json`：`verify_src_text.py` / `verify_coverage.py` / `sample_clean_paragraphs.py`（收集已报问题段落）/ `verify_src_text_oa.py` 四个脚本全靠该 glob 发现输出。保留 `agent` 前缀与 `_issues.json` 后缀，中段可自由改。**v4.1.0 注意**：批次文件（`_pair_verdicts/*.json`、`_cross_para_*.json`）**故意不匹配**该 glob，避免下游把半成品当成品；只有 `merge_pair_verdicts.py` 合成的 `agentA1_{scope}_issues.json` 才进 merge 链路。
2. **scope 与文件名段一致** —— `_claims_` 段 → `"scope": "claims"`；`_spec_` / `_oa_` 段 → `"scope": "spec"`。误填会让 `verify_src_text.py` 去错误语言的原文文件里找引用，把真问题整表驳回为「AI 虚构／改写」（2026-09-16 案号 190158 实证）。
3. **一个文件一个 scope** —— C agent 同时抽到 spec 与 claims 项时**必须分写两个文件**，不得合并进一个 `scope: "spec"` 的文件（同上误判成因）。

> ⚠️ **历史名称对照（仅用于读旧记录）**：`agent1` = A1_spec、`agent2` = A2_spec、`agent3` = A1_claims、`agent4` = A2_claims、`agent5` = B；旧文件 `agent_c_issues.json` → 今 `agentC_spec_issues.json` ／ `agentC_claims_issues.json`，`agent_ac_issues.json` → 今 `agentAC_issues.json`。
> ⚠️ **`BC` → `B`**：`BC` 是 v2.14.0 把 B（交叉盲区检测）与 C（仲裁）合并后的复合角色名（v3.1.0 又把 `C` 分配给了抽样审计员，同字母两义）。自 v3.2.10 起正文统一称 **`B`**——`B 阶段0` / `B 仲裁` / `B 层` / `B 交叉仲裁` 中的 `B` 均指该角色；**注意与 issue 严重度 `B 级` 区分**（前者是 agent 角色，后者是问题等级）。版本历史与 `references/changelog-archive.md` 中的旧称**保持原样不改写**，以存历史真貌。

#### 模式判断

```
IF mode == "fast":
    → 跳转到`references/fast-mode.md`小节
ELSE:
    → 执行下方「完整模式」流程
```

#### Round 1: 完整模式 — A1 分批（段对/项对）+ A2/M 并行

> # 🚨 并行启动铁律 — 违反将导致半个 pipeline 缺失
>
> | 必须做到 | 禁止行为 |
> |---------|---------|
> | **一条消息中同时发出全部批次**（spec 批 N₁ + claims 批 N₂ + A2×2 + M×2） | ❌ 分两条消息先后发出 |
> | **各批与 A2/M 零依赖，无需等待任何人** | ❌ 先发 spec 批，等它完成再发 claims 批 |
> | **前台并行：不传 `run_in_background`** | ❌🚫 **任何 agent 传 `run_in_background: true`**（见下方红线） |
> | **确认批次全部发出**（`_pair_batch_index_{scope}.json` 里有几批就发几个，spec 与 claims 各一份） | ❌ 只发 spec 的批，漏掉 claims 的批 |
>
> **执行前自检**：数一下你的 tool call — 应等于「spec 批数 + claims 批数 + 4」（4 = A2_spec / A2_claims / M_spec / M_claims）。
> 批数以 `_pair_batch_index_{scope}.json` 的 `batches` 为准；少发一批 = 该批段对全部未判，回收时 exit 2。
> **A1 跨段汇总遍不在此列**：它依赖批次回收的台账，在 `merge_pair_verdicts.py` 之后串行发出。
>
> **为什么可以继续加路/加批**（v3.2.16 实测）：批量墙钟 = `max(各 agent 耗时)`，**不是求和**。
> 实测 3 路批量墙钟中位 7.2m（3.3m~11.4m），批内尾差中位 3.0m——只要新路不是最慢的那条，
> **边际墙钟 ≈ 0**。M 只读译文（比 A1 的「原文+译文」更小），结构性上不会成为 straggler。
> 付出的是 token 成本，不是时间成本。
>
> ---
>
> ### 🔴🚫 红线（v3.2.8）：禁止对 Agent 工具使用 `run_in_background: true`
>
> **同一条消息中并发发出的多个前台 Agent 调用本身就会并行执行**，`run_in_background` 对并行性毫无贡献，却会触发客户端缺陷，导致**本次校对任务在侧栏永久显示「进行中」/转圈**（2026-09-15 案号 189734、2026-09-17 复查确认）。
>
> 机制（源码取证，见 `workbuddy-state-diag` skill）：
>
> 1. `handleSessionUpdate()` 对**每一条**会话更新都调用 `trackRunningBackground(update)`；该函数对**任何** `rawInput.run_in_background === true` 的更新执行 `runningBackgroundIds.add(terminalId ?? toolCallId)`——**不区分工具类型**，Agent 调用同样被计入。
> 2. 但清除条件**只认 `terminal_update` + `exitStatus`**（终端/命令专有事件）。Agent 后台任务的收尾走 `childProjection`（子代理投影），**不产生 `terminal_update`** → **钥匙永久泄漏**。
> 3. 泄漏后 `info.hasRunningBackgroundTasks` 恒为 true，而侧栏映射函数 `mapConversationInfoToSidebarStatus()` 对「非 `pending`/`failed`/`terminated`」的状态**一律返回 `working`** → 即使会话早已 `idle`/`completed`，侧栏**照样转圈**。
> 4. 同时 `isIdleForConnectionReclaim()` 首行即 `if (runningBackgroundIds.size > 0) return false;` → 会话**永远无法收敛到 `idle`**。
> 5. 唯一恢复途径是 **worker 进程退出**（`WORKER_EXIT` 时 renderer 兜底伪造 SIGKILL `terminal_update` 逐个清除）→ 恢复时机不可预期，表现为「转很久，某刻又自己好了」。
>
> **泄漏量**：完整模式 **「批数 + 4」再加 B/C 的 2 个**（例：6 批 → 10 个）；快速模式 **4 个**。
> **这正是「只有校对任务不结束、其他 skill 都正常」的原因**——全量 skill 库中只有本 skill 指示 `run_in_background: true`（其余专利类 skill 均为 0 处）。
>
> **正确做法**：4 个 Agent 调用放在**同一条消息**里、**都不传 `run_in_background`**，然后等待它们全部返回。并行性与原来完全一致（前台也可以并发），只是不再泄漏钥匙。

```
# 4 个 A agent 同时启动，无依赖关系（2 个 M agent 放在同一条消息里，见下方「M 路」）

Spawn agentA1_spec(A1·spec·**段对逐对，分批**):

> **v4.4.1：在门户/SDK 环境里，分批改为一次工具调用完成** —— 调用
> `review_pairs(scope="spec")`：它读 `_pair_batch_index_{scope}.json` 与
> `_pair_batches/*.md`，内部并发跑完全部批次、合并裁决并写出
> `out/agentA1_{scope}_issues.json`（含 coverage：total/reviewed/missing）。
> **不要逐批派发 task**，也不要自行再细分批次——并发由工具保证。
> 下方「Spawn agentA1」的流程与判据仍然适用，只是执行者从「模型手动分批」变为「工具扇出」。
>
> **v4.5.4 就绪即启动（取代同波并发）**：`review_paths(scope, a2_rules, m_rules, action=...)` 改为三态——
> `action=start` 只启动**当前已具备条件**的路径并立刻返回；`action=collect` 等待并写出 issues；`action=auto` 为旧用法（start 后 collect）。
> 就绪条件：**A1** 需 `_pair_batch_index_{scope}.json` + `_pair_batches/*.md`；**M** 需 `译文_{scope}.txt`（几乎总是最先就绪）；
> **A2** 需 `_briefing_{scope}.md` 且已给 `a2_rules`。
> 推荐时序：切批完成 → `start`（A1+M 立刻跑）→ briefing 完成 → `start`（追加 A2）→ 收尾 `collect`。
> 返回里的 `waiting` 会说明每条路径还差什么，不要用「三路一起等」的写法。
>
> **v4.4.3 A1+A2+M 同波并发**（已被 v4.5.4 取代，保留作沿革）：在门户/SDK 环境，用 `review_paths(scope, a2_rules, m_rules)` **一次调用**同时起
> A1 全部批次 + A2 + M（工具内 ThreadPool，并发默认 6）。`a2_rules` / `m_rules` 由你按本文 A2、M 小节的判据撰写，
> **材料（briefing、译文全文）由工具自动附加**，不要把长文本贴进参数。三个产物一次落地：
> `agentA1_{scope}_issues.json` / `agentA2_{scope}_issues.json` / `agentM_{scope}_issues.json`。
> A1 不必再单独调 `review_pairs`（它仍保留，作为只跑 A1 的入口）。
>
> **v4.4.2 相邻批重叠**：切批默认带 `--overlap 10`——每批除判定区外，另附上一批尾部/下一批头部各 10 对，
> 标【上下文·不判】。这批段只用于判断「是否并入 / 是否移位 / 术语是否漂移」，
> **不得给 verdict、不得计入核销**；`review_pairs` 只接受判定区（core）的裁决，
> 重叠段重复出现不会造成重复计数。
    前置（一次性，见 Step 1.95）: align_paragraphs.py → _para_align_spec.json
                                  split_pair_batches.py → _pair_batches/spec_pNN.md
    上下文（每批）: _pair_batches/spec_pNN.md（自带本批段对原文/译文全文 + 判据 + 该批待判句
                    + 本批原文出现的术语表条目——v4.6.5 起由 split_pair_batches 写进批次文件，门户只发这个文件）
                    + {术语表} + translation-rules.md + 本申请中文基准（若有）
    ⚠️ A1 仍不读风险类脚本产物（pre_scan / term_count / risk_segments / deterministic_checks /
       alignment_gaps）：配对清单只回答「哪段对哪段」，不含任何风险标记，盲审属性不变
    任务: 对本批**每一个 pair 给裁决**，一个不漏（`没问题` / `有问题`）
      - 判据 A 段级（**只判本段内可见的**）：漏译错译 / 术语是否合术语表 / 编号笔误 /
        格式 / 技术方案完整性 / 原文缺陷（source=original）；另加「所述」与原文
        （前記/該/当該）一致性及「所述」引用基础（均按 A 级，定语后置拆句的句内回指除外）
        与 translation-rules.md 的规则违反
      - ⚠️ **跨段项不在批内判**（全文术语一致性、跨段落术语漂移、附图标记首现说明、
        平行句型译法）——逐对看不到全文，硬判会产出假阳性；交 `agentA1_{scope}_cross` 汇总遍
      - 判据 B 段内逐句五维（v4.1.0 自 S 路并入）：限定强度 / 集合性质 / 管辖范围 /
        量化框架 / 专业义项 —— 任一答「否」即问题
      - 判据 C 13 类结构错误段内逐句过（上下标须回 docx 查 vertAlign）
      - kind 处置：src_only→判漏译或说明并入何处；trans_only→判多译或说明对应原文何处；
        merged→判是否完整并入；code_block→不得判段落漏译 A 级；weak_match 与「配对存疑」→
        先判配对是否成立，再按两侧实际内容判
      - 「没问题」必须给 `dims`（matched/merged：五维逐项）或 `reason`（其余 kind），
        只有结论没有依据 = 未判；「有问题」必须给 type / src_text / trans_text / reason / suggest
      - 🔴 句级核销销号：批内附的待判句（`_sentence_index` 的 `needs_review=1`）须逐条给结论，
        成立的进 `reviewed`、驳回的进 `dismissed` 并附理由；未销号 → `verify_coverage.py` 记
        `sentences_unreviewed`
    输出: workspace/{案号}/_pair_verdicts/spec_pNN.json（**不写正式 issues 文件**，每批只交裁决）
    回收: merge_pair_verdicts.py --require-full → 合成 agentA1_spec_issues.json（唯一交付文件）
    v4.6.4 B：收口只用 `finalize_report.py`（会按标准参数重建 _final_issues_reviewed.json）；禁止手写脚本改写 _final_issues_*.json 或给条目标 hidden
    v4.6.4 S3：一条命令 `python3 scripts/run_a1_collect.py -w .`（spec+claims 一起回收，有 _cross_para_{scope}.json 自动带 --cross）；禁止手写脚本拼 agentA1_*_issues.json

Spawn agentA1_spec_cross(A1·spec·**跨段汇总遍，批次回收后串行**):
    上下文: {术语表} + _pair_ledger_spec.csv（各批判定的 dims 汇总）+ 术语首现/附图标记清单 + `_parallel_variants_spec.md`（同源异译候选，v4.6.3）
    ⚠️ 这一遍存在的理由：术语漂移、附图标记首现、所述引用基础、平行句型**不属于任何单一段对**，
       逐对校对天然覆盖不到，必须单独一遍；否则合并后这几项会整类静默消失
    任务: 只判跨段项（术语全文一致 / 漂移、附图标记首现是否说明、所述引用基础链、
          平行句型译法一致），逐条给 paragraph + src_text + trans_text
    输出: _cross_para_spec.json（issues 数组）→ 由 merge_pair_verdicts.py --cross 并入
    🔴 同源异译候选（v4.6.3，必做）：启动本遍前先运行（零费用，一次产出两侧）
         python3 scripts/detect_parallel_variants.py -w .
       读 原文/译文_{claims,spec}.txt + _para_align_*.csv，产出 `_parallel_variants_{spec,claims}.json/.md`：
       原文同句/同句首/高度相似的平行句，中文却有两种以上写法的组（每组列全部位置）。
       对 md 里**每个 gid** 给处置，写进 `_cross_para_{scope}.json` 的 `parallel_dispositions` 数组：
         {"gid":"SP03","verdict":"统一"|"不改"|"已报issue","unify_to":"建议统一的写法",
          "variants":["现状写法1","现状写法2"],"positions":["【0074】","【0075】"],"reason":"一句话"}
       - 「统一」：原文同源、中文并用多种写法、不影响保护范围 → **只写 dispositions，不另报 issue**；
         报告「中文体例统一建议」栏按组列出全部位置（positions 写全，不得只挑一处）
       - 「已报issue」：差异改变技术含义/限定范围或造成病句（缺「中」、主语错位）→ 照常逐处写 issues
         同组里只有部分分支报了 issue、其余分支属体例分歧时，把未报的分支写进该条 `unify_items`：[{"variants":[..],"positions":[..],"unify_to":"..","reason":".."}]（v4.6.4），报告体例栏照列
       - 缺「中」、句式杂糅、主干断裂等病句**一律报 issue，type 写「病句」**，不得写「其他」、不得只判「统一」
       - 「不改」：差异来自原文本身不同（方法/装置、第1/第2、被比较对象不同）→ reason 写明
       权利要求侧（agentA1_claims_cross）同样逐组处置 `_parallel_variants_claims.md`。
       `verify_coverage.py`：缺 `_cross_para_{scope}.json` → `cross_pass_missing`；有 gid 未处置 → `parallel_groups_undisposed`。
       报告层兜底（v4.6.4，确定性，无需处置）：体例栏按「位置相交 + 现状写法互含」合并重复组、位置统一为【NNNN】/权N；权利要求字级写法分歧（拍摄的/拍摄到的、比较而得到的结果/比较的结果）未被处置或有效条目同时提及的自动补入；`scripts/pattern_merge.py`（rank_issues / build_review_data / generate_md_report 读入时调用）把描述写明缺「中」/杂糅/主干断裂的条目改为 type「病句」（不低于「高影响·中」、B 级），同型缺「中」跨段合并为一条、级别取最高，并按「在X，」+原文「では、」句式补出漏报位置。


Spawn agentA2_spec(A2·spec·briefing):
    上下文: _briefing_spec.md + _deterministic_checks_spec.csv + _alignment_gaps_spec.csv + {术语表} + translation-rules.md
    任务: 基于 briefing 的 5 段式结构进行风险聚焦审阅：
    - ② 术语频次表：逐条核实每个不匹配项，到 ⑤ 找对应段落验证（判断真实漏译/多译还是假阳性）
    - ③ 预扫描风险项：逐段核实，到 ⑤ 找对应段落验证
    - ④ 风险段落列表：对 high/medium priority 段落做深度审阅，low 做快速抽查
    - ④b 术语口径对照：**只作参考，不承担核销义务**——未命中的术语请读该段译文片段判断「表错 / 文换词 / 表未定译法」，不要直接判译文错误
    - ⑤ 涉及段落原文/译文对照：主要工作区，逐段审阅原文/译文
    - ⚠️ 逐条核实 _deterministic_checks 的候选（数字对账/编号序列/上下标对账）：成立的升级为 issue（编号类按 A 级），不成立的（如汉字数字转换导致的假阳性）在 coverage.items_executed 中标注已核实驳回
    - ⚠️ 逐条核实 _jp_chars.csv 的候选（日文汉字残留）：成立→「用字错误」issue（按是否影响技术含义判 A/B 级，通常 B 级），驳回在 coverage.items_executed 标注
    - ⚠️ 逐条核实 _alignment_gaps 的 strong gap（原文句锚点未见于段内译文）：确认漏译→A级 issue；驳回的（如该句内容已并入邻句翻译）给出理由并计入 coverage.items_executed（"句对齐-驳回（合并翻译）"）；weak/extra 快速过，成立的记 issue
    - ⚠️ **v3.2.14 逐条核实 `alignment_pair_lowconf`（低置信配对：`conflict` 双方有锚点零交集 / `one_side` 单边锚点丢失）**：此类句子此前被计入"对齐成功、自动核销"、AI 从不查看，是段内错位/漏译的主要藏身处（实证：232925-HYU 段74 原文句1「本発明の実施形態は、以下の特徴を含む。」被错配到译文句2「拍摄装置，对所述工具的作业的对象物进行拍摄；」）。配对不成立（错配/错位）→ 按两侧实际内容判定漏译或误译并记 issue；配对成立 → 给理由驳回
    - 🔴 句级核销销号（v3.2.14，必做）：句索引 `_sentence_index_{scope}.csv` 中 `needs_review=1` 的每一条（= `gap_strong` + `conflict` 型与「仅原文侧有锚点」型的 `auto_cleared_lowconf`，v3.3.9 收紧）都须在 `coverage.sentence_review` 给出结论：成立的列 `reviewed`、驳回的列 `dismissed` 并附理由。ID 为配对级（`{段号}@{原句序}-{译句序}`，如 `74@1-3`；`gap_strong` 为 `{段号}#{句序}`），一对配对只销一次号。未销号 → `verify_coverage.py` 记 `sentences_unreviewed` 违规
    - 检测项目与 A1 相同（含13类结构错误），但聚焦风险区域
    - ⚠️ 优先核查 `_structure_risks.csv` 中 scope=spec 的候选句：对每句确认其结构错误类型（格助词管辖/被动使役/否定范围/による修饰/限定词/上下标）在译文中是否被误译（召回式预筛，未命中的 7 类仍须按 13 类清单全文检查）
    输出: workspace/{案号}/agentA2_spec_issues.json（含 coverage 核销字段）

Spawn agentA1_claims(A1·claims·**项对逐对，分批**):
    前置: align_paragraphs.py --scope claims → _para_align_claims.json
          split_pair_batches.py --scope claims → _pair_batches/claims_pNN.md
    ⚠️ 权利要求侧的「段对」= **权项对**。项数/项号不一致时先走 Step 0.5b 的编号映射；
       A1 读原始文件，`claim_no` 一律填**译文项号**，源自原文某项时在 reason 注「对应日文原稿【請求項N】」
    上下文（每批）: _pair_batches/claims_pNN.md（v4.6.5 起自带本批相关术语表条目）+ translation-rules.md + 本申请中文基准（若有）
    ⚠️ A1 仍不读风险类脚本产物，只做逐对独立审阅
    任务: 对本批每一个项对给裁决，一个不漏
      - 漏译 / 错译（以読点分句为界对照；**缩小保护范围者按 A 级标注**）
      - 术语一致性；修饰关系陷阱（长定语链）；技术逻辑漏洞；编号引用一致性
      - 「所述」与原文一致性、「所述」引用基础（引用链四步核查法，见 3b 节）
      - 判据 B 段内五维（v4.1.0 自 S 路并入）：限定强度 / 集合性质 / 管辖范围 / 量化框架 / 专业义项
      - 判据 C 13 类结构错误逐句过
      - 原文缺陷（source=original）
      - 🔴 句级核销销号：同 spec 侧，逐条给结论（reviewed / dismissed + 理由）
      - 跨段项（术语全文一致、平行句型）交 agentA1_claims_cross 汇总遍（含 `_parallel_variants_claims.md` 逐组处置，同 spec 侧）
    输出: _pair_verdicts/claims_pNN.json → merge_pair_verdicts.py 合成 agentA1_claims_issues.json


Spawn agentA2_claims(A2·claims·briefing):
    上下文: _briefing_claims.md + _deterministic_checks_claims.csv + _alignment_gaps_claims.csv + {术语表} + translation-rules.md
    任务: 基于 briefing 逐条校对权利要求，独立视角
    - 检测项目与 A1_claims 相同（含"所述"一致性 A 级检查与引用链四步核查法）
    - 利用 briefing 中的权利要求全文进行验证
    - ⚠️ 逐条核实 _deterministic_checks 的候选（权利要求引用合法性/数字对账），成立升级为 issue，驳回在 coverage.items_executed 标注
    - ⚠️ 逐条核实 _jp_chars.csv 的候选（日文汉字残留）：成立→「用字错误」issue（按是否影响技术含义判 A/B 级，通常 B 级），驳回在 coverage.items_executed 标注
    - ⚠️ 逐条核实 _antecedent.csv 的候选（所述引用基础字面缺失）：核实「所述X」是否确有引用基础（含术语等价/句内回指），确无基础→「引用基础缺失」A 级 issue；有基础（术语等价或回指）→驳回并给理由
    - ⚠️ 逐条核实 _alignment_gaps 的 strong gap（权利要求句对齐缺口）：确认漏译→A级 issue；驳回给理由；weak/extra 快速过
    - ⚠️ **v3.2.14 逐条核实 `alignment_pair_lowconf`（低置信配对：`conflict` 双方有锚点零交集 / `one_side` 单边锚点丢失）**：此类句子此前被计入"对齐成功、自动核销"、AI 从不查看，是段内错位/漏译的主要藏身处（实证：232925-HYU 段74 原文句1「本発明の実施形態は、以下の特徴を含む。」被错配到译文句2「拍摄装置，对所述工具的作业的对象物进行拍摄；」）。配对不成立（错配/错位）→ 按两侧实际内容判定漏译或误译并记 issue；配对成立 → 给理由驳回
    - 🔴 句级核销销号（v3.2.14，必做）：句索引 `_sentence_index_{scope}.csv` 中 `needs_review=1` 的每一条（= `gap_strong` + `conflict` 型与「仅原文侧有锚点」型的 `auto_cleared_lowconf`，v3.3.9 收紧）都须在 `coverage.sentence_review` 给出结论：成立的列 `reviewed`、驳回的列 `dismissed` 并附理由。ID 为配对级（`{段号}@{原句序}-{译句序}`，如 `74@1-3`；`gap_strong` 为 `{段号}#{句序}`），一对配对只销一次号。未销号 → `verify_coverage.py` 记 `sentences_unreviewed` 违规
    - ⚠️ 优先核查 `_structure_risks.csv` 中 scope=claim 的候选句，逐句确认对应结构错误类型是否误译
    输出: workspace/{案号}/agentA2_claims_issues.json（含 coverage 核销字段）

（以上 4 个 A agent 与下方 2 个 M agent 在**同一条消息**中发出，无先后关系）
```

---

### M 路（v3.2.16）— 单语通读 agent，与 A 路同批并行发出

> **完整任务清单见 `references/mono-readthrough-agent.md`（spawn 前必读）。** 此处只给契约与槽位。

**它解决什么**：A1/A2/C 全是双语校对，注意力被原文锚定 → 译文中「中文本身读不通」的问题
读起来「有依据」就被放过（多层「的」字定语链、指代两个候选先行词、全半角混用、
中文缺引用基础却因原文有「前記」而放过）。**共同特征：只看译文能发现，对着原文反而看不出。**
所以 M 的契约是**只读译文、不读原文**——这不是省 token 的妥协，是产生异质视角的**必要条件**；
一旦给它原文，它就退化成第四个 A2。

**三条不可违反**（违反即被脚本拦下或误杀）：

| 约束 | 落地要求 | 不遵守的后果 |
|------|---------|------------|
| 只读译文 | 不加载 `原文_*.txt`；也不加载任何脚本产物（briefing / pre_scan / deterministic_checks / align_sentences / 术语频次 / 结构风险） | 视角退化为 A2；briefing 的「风险段落」标记会把注意力引向已知区域，正是要避免的锚定 |
| 不写 `src_text` | 必须留空字符串 `""` | v3.2.16 前会因「src_text 为空」判失败 → B 阶段0 **全驳**；v3.2.16 已豁免 |
| **不销句级核销号** | 不写 `coverage.sentence_review` | 判定配对是否成立**必须同时看两侧**，M 强求销号只会编造 `reviewed`——把「未检查」伪装成「已检查」，比不销更糟 |

⚠️ **豁免范围只有两处**（凡「需对照原文」的校验项 M 一律豁免，是一条规则不是两个特例）：
① `src_text` 校验（`verify_src_text.py` 置 `src_verified = None`）；
② 句级核销（`verify_coverage.py` 跳过并计入 `mono_exempt_agents`）。
**段落核销不豁免**——M 同样要读遍全部段落、`coverage.checked` 同样要全覆盖。
**`trans_text` 真实性校验照常执行**——M 没有原文可佐证，逐字引用译文就是它唯一的证据，
改写/总结过的「大意」会被判虚构而驳回。

```
# 与上面 4 个 A 路（A1 分批 + A2）放在同一条消息里；总调用数 = A1 批数 + 4

Spawn agentM_spec(M·spec·monolingual):
    上下文: 译文_spec.txt + {术语表} + translation-rules.md + references/mono-readthrough-agent.md
    ❌ 不加载: 原文_spec.txt、任何脚本产物
    任务: 按 references/mono-readthrough-agent.md §4.1 + §4.2 逐段通读译文
          （六个检测项：中文语体／术语中文统一／句式欧化／指代不明／格式规范／标点符号）
    ⚠️ 不判「漏译」「错译」——没有原文，无从判断 → 该两类留给 A1/A2
    ⚠️ 每条必须给 suggestion（改后的通顺中文）；trans_text 逐字引用译文
    输出: workspace/{案号}/agentM_spec_issues.json（含 coverage 核销字段，
          items_executed 必含上述六项，**不含 sentence_review**）

Spawn agentM_claims(M·claims·monolingual):
    上下文: 译文_claims.txt + {术语表} + translation-rules.md + references/mono-readthrough-agent.md
    ❌ 不加载: 原文_claims.txt、任何脚本产物
    任务: 按 references/mono-readthrough-agent.md §4.1 + §4.3 逐条通读译文权利要求
    ⚠️ 中文层面即构成保护范围不清的（「可以/优选/例如」）→ A 级
    输出: workspace/{案号}/agentM_claims_issues.json（含 coverage 核销字段，
          items_executed 必含上述六项，**不含 sentence_review**）

等待全部批次与 A2/M 完成（再跑回收 + 跨段遍）
```

> **输入量对比**（v3.2.13 按 10+ 案例实测修正；原表为 v2.15.0 设计目标值，已失效）：

| Agent | 输入 | 实测大小 |
|-------|------|---------|
| A1_spec | 原文+译文+`{术语表}` | 原文/译文全文（术语表 slim 后 8.7~16 KB） |
| A2_spec | briefing_spec | **36.2~277.3 KB**（中位量级 ~120 KB；受 §⑤ 段落对照与术语频次候选量支配） |
| A1_claims | 原文+译文+`{术语表}` | 原文/译文全文（claims 文本短） |
| A2_claims | briefing_claims | **4.8~27.9 KB**（§⑤ 嵌入权利要求全文） |
| M_spec | 译文_spec + `{术语表}` | 仅译文（比 A1 少一整份原文，故不是 straggler） |
| M_claims | 译文_claims + `{术语表}` | 仅译文（同上） |

> 🔴 CHECKPOINT · 6 个 A/M 输出全部就绪后，进入 Round 2。

---

#### Round 1: 快速模式 — 两路 A2 agent 并行

> 快速模式跳过 A1（读全文），仅保留 A2（读 briefing）+ B。预扫描 pipeline 已产出 briefing，A2 做的是"带地图的聚焦审阅"。
>
> ⚠️ **快速模式不启用 M 路**（v3.2.16）：M 的契约是**读译文全文**，而快速模式的定义正是
> 「不读全文、只读 briefing」。硬塞进去会破坏模式语义（且 M 的输入本身就是全文）。
> **代价须知情**：快速模式下「中文本身读不通」这一类缺陷（多层「的」字定语链、指代歧义、
> 全半角混用、中文缺引用基础）**零覆盖**——A2 有原文锚定，结构上看不见这类问题。
> 需要该类覆盖时请改用完整模式。OA 模式同理不启用 M（其「译文」是日文，M 的中文检测项不适用）。
>
> # 🚨 并行启动铁律
>
> | 必须做到 | 禁止行为 |
> |---------|---------|
> | **一条消息中同时发出 2 个 Agent tool call** | ❌ 分两次消息先后发出 |
> | **2 个 agent 零依赖** | ❌ 先发一个等结果再发另一个 |
> | **前台并行：不传 `run_in_background`**（同 Round 1 红线） | ❌🚫 **任何 agent 传 `run_in_background: true`** |
>
> **执行前自检**：必须恰好 2 个 Agent 调用 — A2_spec 和 A2_claims。

```
# 2 个 A2 agent 同时启动，无依赖关系

Spawn agentA2_spec(A2·spec·briefing):
    上下文: _briefing_spec.md + _deterministic_checks_spec.csv + _alignment_gaps_spec.csv + {术语表} + translation-rules.md
    任务: 基于 briefing 的 5 段式结构进行风险聚焦审阅：
    - ② 术语频次表：逐条核实每个不匹配项，到 ⑤ 找对应段落验证（判断真实漏译/多译还是假阳性）
    - ③ 预扫描风险项：逐段核实，到 ⑤ 找对应段落验证
    - ④ 风险段落列表：对 high/medium priority 段落做深度审阅，low 做快速抽查
    - ④b 术语口径对照：**只作参考，不承担核销义务**——未命中的术语请读该段译文片段判断「表错 / 文换词 / 表未定译法」，不要直接判译文错误
    - ⑤ 涉及段落原文/译文对照：主要工作区，逐段审阅原文/译文
    - 检测项目：漏译/错译/术语一致性/编号笔误/格式/跨段落术语漂移/附图标记/技术方案完整性/翻译规则违反/句式译法一致性/原文缺陷/日→中13类结构错误
    - ⚠️ 逐条核实 _deterministic_checks 的候选，成立升级为 issue，驳回在 coverage.items_executed 标注
    - ⚠️ 逐条核实 _alignment_gaps 的 strong gap（疑似漏译）：确认→A级 issue；驳回给理由；weak/extra 快速过
    - ⚠️ **v3.2.14 逐条核实 `alignment_pair_lowconf`（低置信配对：`conflict` 双方有锚点零交集 / `one_side` 单边锚点丢失）**：此类句子此前被计入"对齐成功、自动核销"、AI 从不查看，是段内错位/漏译的主要藏身处（实证：232925-HYU 段74 原文句1「本発明の実施形態は、以下の特徴を含む。」被错配到译文句2「拍摄装置，对所述工具的作业的对象物进行拍摄；」）。配对不成立（错配/错位）→ 按两侧实际内容判定漏译或误译并记 issue；配对成立 → 给理由驳回
    - 🔴 句级核销销号（v3.2.14，必做）：句索引 `_sentence_index_{scope}.csv` 中 `needs_review=1` 的每一条（= `gap_strong` + `conflict` 型与「仅原文侧有锚点」型的 `auto_cleared_lowconf`，v3.3.9 收紧）都须在 `coverage.sentence_review` 给出结论：成立的列 `reviewed`、驳回的列 `dismissed` 并附理由。ID 为配对级（`{段号}@{原句序}-{译句序}`，如 `74@1-3`；`gap_strong` 为 `{段号}#{句序}`），一对配对只销一次号。未销号 → `verify_coverage.py` 记 `sentences_unreviewed` 违规
    ⚠️ 快速模式下 A2 是唯一说明书校对 agent，必须覆盖 briefing 中全部风险项
    - ⚠️ 优先核查 `_structure_risks.csv` 中 scope=spec 的候选句（同完整模式）
    输出: workspace/{案号}/agentA2_spec_issues.json（含 coverage 核销字段）

Spawn agentA2_claims(A2·claims·briefing):
    上下文: _briefing_claims.md + _deterministic_checks_claims.csv + _alignment_gaps_claims.csv + {术语表} + translation-rules.md
    任务: 基于 briefing 逐条校对权利要求：
    - 漏译/错译（以読点分句为界对照；缩小保护范围者按 A 级标注）
    - 术语一致性
    - 修饰关系陷阱（长定语链）
    - 技术逻辑漏洞
    - 编号引用一致性
    - "所述"与原文一致性 + "所述"引用基础检查（引用链四步核查法，见 3b 节）
    - 原文缺陷检查
    - ⚠️ 逐条核实 _deterministic_checks 的候选（权利要求引用合法性/数字对账），成立升级为 issue，驳回在 coverage.items_executed 标注
    - ⚠️ 逐条核实 _jp_chars.csv 的候选（日文汉字残留）：成立→「用字错误」issue（按是否影响技术含义判 A/B 级，通常 B 级），驳回在 coverage.items_executed 标注
    - ⚠️ 逐条核实 _antecedent.csv 的候选（所述引用基础字面缺失）：核实「所述X」是否确有引用基础（含术语等价/句内回指），确无基础→「引用基础缺失」A 级 issue；有基础（术语等价或回指）→驳回并给理由
    - ⚠️ 逐条核实 _alignment_gaps 的 strong gap（权利要求句对齐缺口）：确认漏译→A级 issue；驳回给理由；weak/extra 快速过
    - ⚠️ **v3.2.14 逐条核实 `alignment_pair_lowconf`（低置信配对：`conflict` 双方有锚点零交集 / `one_side` 单边锚点丢失）**：此类句子此前被计入"对齐成功、自动核销"、AI 从不查看，是段内错位/漏译的主要藏身处（实证：232925-HYU 段74 原文句1「本発明の実施形態は、以下の特徴を含む。」被错配到译文句2「拍摄装置，对所述工具的作业的对象物进行拍摄；」）。配对不成立（错配/错位）→ 按两侧实际内容判定漏译或误译并记 issue；配对成立 → 给理由驳回
    - 🔴 句级核销销号（v3.2.14，必做）：句索引 `_sentence_index_{scope}.csv` 中 `needs_review=1` 的每一条（= `gap_strong` + `conflict` 型与「仅原文侧有锚点」型的 `auto_cleared_lowconf`，v3.3.9 收紧）都须在 `coverage.sentence_review` 给出结论：成立的列 `reviewed`、驳回的列 `dismissed` 并附理由。ID 为配对级（`{段号}@{原句序}-{译句序}`，如 `74@1-3`；`gap_strong` 为 `{段号}#{句序}`），一对配对只销一次号。未销号 → `verify_coverage.py` 记 `sentences_unreviewed` 违规
    ⚠️ 快速模式下 A2 是唯一权利要求校对 agent，必须逐条全覆盖
    - ⚠️ 优先核查 `_structure_risks.csv` 中 scope=claim 的候选句（同完整模式）
    输出: workspace/{案号}/agentA2_claims_issues.json（含 coverage 核销字段）

等待全部 2 个 A2 agent 完成
```

> **快速模式输入量**（v3.2.13 实测）：A2_spec = `briefing_spec` **36.2~277.3 KB**、A2_claims = `briefing_claims` **4.8~27.9 KB**；合计随 briefing 体量波动，无单一目标值（早期文档的「~85KB（完整模式 ~280KB）」已失效）。

> 🔴 CHECKPOINT · 2 个 A 输出全部就绪后，进入 Round 2。

---

### Step 3a.5: src_text / trans_text 真实性验证 + coverage 核销校验（脚本化 — v2.18.1 新增，v3.1.0 扩展，v3.2.2 增 trans_text）

> 在 A agent 全部完成后、B/C 启动前，运行两个脚本：
> ① `verify_src_text.py` 逐条验证 src_text 是否在原文中真实存在（防幻觉），**并（v3.2.2 起）验证 trans_text 是否在译文中真实存在**. 只用 `-s/-c` 时若 workspace 内存在 `译文_spec*.txt` / `译文_claims*.txt` 会自动探测，也可用 `-S/-T` 显式指定；`--no-trans-check` 可关闭以兼容旧行为；
> ② `verify_coverage.py`（v3.1.0 P0-1）校验各 agent 的 coverage 核销字段——漏检从概率问题变成计数问题。
>
> 🔴 **M 路（v3.2.16）无需额外参数，但要知道两处豁免**：两个脚本都用 `agent*_issues.json` glob
> 自动发现 M 的输出，并靠 `agent_role` 的 `M` 前缀（或顶层 `monolingual: true`）识别角色。
> ① 对 M 跳过 src_text 校验（`src_verified = null`，**不进 `rejected_issues`**），trans_text 照验；
> ② 对 M 改用 `MONO_REQUIRED` 必查项并跳过句级核销（计入 `mono_exempt_agents`）。
>
> 🔴 **「多译」类条目的豁免（v4.1.0）**：A1 段对流程判 trans_only 段成立的条目，`src_text` 必然为空
> （原文根本没有对应段）。`verify_src_text.py` 对 `type` 含 `多译/新增/衍文` 或 `pair_kind=trans_only` 的条目
> 豁免原文侧（`src_verify_skipped="multi_translation"`，**不进 `rejected_issues`**），译文侧照常校验。
> 不打这个补丁，「多译」会在 B 阶段 0 被整类驳光——与 M 路 v3.2.16 踩的是同一个坑。
> ⚠️ **`-c` 不可省**：缺 `-c` 时 claims scope 的 agent（含 `agentM_claims`）会被**整体跳过**，
> `_src_verify.json` 的 `summary.skipped_no_original` 会列出它们——该列表非空即视为校验未完成，须补参数重跑。
> （v3.2.16 前这行 WARN 只 print 不落盘，下游从 JSON 看不出「这份文件根本没校验」。）

```bash
# ① src_text / trans_text 真实性验证（译文自动探测；也可 -S/-T 显式指定）
python3 scripts/verify_src_text.py \
    -w workspace/{案号}/ \
    -s workspace/{案号}/原文_spec.txt \
    -c workspace/{案号}/原文_claims.txt \
    -T workspace/{案号}/译文_claims.txt

# ② coverage 核销校验（v3.1.0；v3.2.14 增句级；v3.2.16 增 M 角色感知）
python3 scripts/verify_coverage.py \
    -w workspace/{案号}/ \
    -s workspace/{案号}/原文_spec.txt \
    -c workspace/{案号}/原文_claims.txt
    # 可选 --total-spec N --total-claims M 手动覆盖段落/权利要求总数
    # 句索引默认按 scope 自动探测 _sentence_index_{scope}.csv（--no-sentence-check 可关闭句级校验）
```

**验证逻辑**：
1. 加载所有 `agent*_issues.json`
2. ① 逐条读取 `src_text`，在对应原文文件中做文字级匹配（精确 → 空白标准化 → 多行标准化 → 相似度评估），对「所述/前記」相关 issue 加指代词完整性标记
2b. **v3.2.2 新增**：逐条读取 `trans_text`，在对应译文文件中做同样的匹配。src_text 真实 ≠ 判定成立——`trans_text` 虚构意味着 agent 误读了译文（189718 案：C 报告「权12 漏译所述」，实际译文有「所述」，trans_text 被凭空删掉「所述」），此类 issue 必须驳回，否则会向用户交付假阳性。trans_text 为空的 issue 不参与本项校验。
2c. **本脚本的已知盲区（v3.3.4 实证，232766 案）**：有两类驳回**不是幻觉**，却会被判成「trans_text 虚构」进 `rejected_trans_issues`——
    - 该段译文**为空**（CN 侧「附图说明＋具体实施方式」被 `autonumber_units` 黏成一段时，对侧段号单元会落空）；
    - agent 引用的是**该段应有的写法**（提议文）或**带段号的完整行**（如 `【0006】…`，而原文该处无段号）。
    实证：232766 案 4 条驳回中有 2 条属此型，驳回理由自述「src_text 虽真实，但 trans_text 在对应文本中定位不到（相似度0.0%），系虚构引用」，**同一句里又写**「该内容实并入【0005】译文末尾」——即自证内容并不缺失。
    **处置**：不影响交付正确性（同问题由带「编号缺失」类型的条目覆盖，B 已按重复驳回）；但若某案驳回记录**全为此型且无同义条目兜底**，须人工复查对应段号单元，**不要直接判 agent 幻觉**。
3. ② 校验 coverage 字段：`checked` 声明范围 vs 原文实际段落/权利要求总数；`items_executed` vs 该 scope 必查项清单（漏译/术语/所述/结构/编号/附图标记/格式/原文缺陷）；coverage 缺失即 schema 违规
4. ③ **句级核销（v3.2.14）**：读 `_sentence_index_{scope}.csv`，取 `needs_review=1` 的**配对级 ID** 集合作客观分母，校验 `coverage.sentence_review`（`reviewed ∪ dismissed`）是否覆盖之。缺 `sentence_review` 字段 → `sentence_review_missing`；有字段但未覆盖全 → `sentences_unreviewed`（detail 内列未销号 ID）。**无句索引时本项整体跳过，不报违规**（旧流程零回归）；claims agent 不会误用 spec 侧索引（按 scope 匹配文件名）

**输出**：
- `workspace/{案号}/_src_verify.json`：`rejected_issues`（src_text 驳回）+ `rejected_trans_issues`（trans_text 驳回）两个列表，供 B 阶段0 使用
- `workspace/{案号}/_coverage_verify.json`：核销违规清单（B 阶段0 使用），`summary.sentence_check` 记录 `index_file` / `pending_pairs` / `unreviewed_pairs`；
  **v4.5.6 新增 `summary.det_check`**：`{total, by_issue, by_record, undisposed, files}`——校验 `_deterministic_checks*.csv` 的每条候选**是否有人处置**：

  > **为什么加**：这些候选是 severity=B、需 A2/B 确认才升级为 issue。此前没有任何机制检查「有没有人看」——
  > 实测 233078 段49 的括号残句，脚本报了、A2 没接、B 没提，最终靠 M 单语通读偶然发现。候选报了等于没报。

  判定「已处置」两条路径（满足其一即可）：
  ① 某 agent 在同 scope 同段号报过任何 issue（说明该段被看过并出了结论）；
  ② `_det_dispositions.json` 显式登记驳回：
     `[{"scope":"spec","location":"49","check_type":"pair_symbol","verdict":"驳回","reason":"…"}]`。
  两者皆无 → 违规 `det_candidates_undisposed`，detail 列前 10 条位置。`table_gap` 行（表格标题提示）不要求处置。

> ⚠️ B 阶段 0 改为直接读取 `_src_verify.json` 中的 `rejected_issues` 与 `_coverage_verify.json` 中的 `violations` 进行驳回/质询，不再自行逐条验证。

> ⚠️ **scope 只含 claim（无说明书、无 OA）时的调用要点**（2026-09-16 案号 190158 实证）：
> - `verify_coverage.py` 可只传 `-c`（`-s` 省略）。
> - `check_cross_consistency.py` **强制要求 `--spec-issues` 与 `--claim-issues` 同时存在**，需传一个**放在 workspace 之外**的空占位文件（如 `/tmp/_dummy_spec_issues.json`，内容 `{"agent_role":"A1","scope":"spec","issues":[]}`）。**禁止**把占位文件放进 `workspace/{案号}/`——会被 `agent*_issues.json` glob 捕获，污染 `verify_src_text.py` 与核销统计。
> - 「claim scope」的完整 A 集合只有 2 路（A1_claims + A2_claims），Round 2 后同样跑 B + C；C 的抽样清单用 `-c 原文_claims*.txt` 生成（`-s` 省略）。
> - **并项情形**（日文請求項 k 项 ↔ 中文 k−n 项）：为让 `pre_scan/count_term/align_sentences` 的逐项配对正确，需另建一份「对齐版原文」（把被并项的内容合并到目标项、其余顺次重编号），供脚本使用；同时**保留逐字原文文件**供 agent 引用与 `verify_src_text.py` 校验。→ 该对齐版会让 `deterministic_checks.py` 的 `claim_ref` 检查产生「原文权N自引用」假阳性（原文末尾引用句在并项后指向自身），须在 briefing/prompt 中明示驳回。`num_parity` 对「日文半角数字 vs 中文汉字数字」的转换假阳性已于 v3.2.19 由脚本自动归一化消除（`extract_cn_numbers` 把「第一/一次/一周期」等汉字数字归一化为阿拉伯数字参与对账），不再全表飘红。

---

### Step 3a.6: B 前置确定性预处理（脚本化 — v3.2.19 新增）

> 在 Step 3a.5 之后、B 启动前，运行 `merge_issues.py`，把 B 的两件**纯确定性**工作前置脚本化，
> 让 B 只做「评级统一 + 语义假阳性判定」：
> ① **M 越界过滤**——M 路（单语通读）报 `type` 含「漏译/错译/误译」的 issue 无原文可证，直接驳回
>   （Round 2 阶段0 的既有规则，此处脚本化，不再消耗 B 的裁决）。
> ② **跨 agent 去重**——同一 scope + 同一位置（claim_no/paragraph）+ 译文引用片段相似度
>   （difflib.SequenceMatcher.ratio ≥ 0.9）的 issue 归并为一组，标记全部发现者。
>
> ⚠️ **只做 100% 确定性的事，不做语义判断**：评级统一、假阳性判定、suggestion 合并、challenges 撰写
> 仍由 B 承担。去重阈值 0.9 是保守值——宁可少合并（B 多看几条重复），不误合并（把「标点 vs 指代」等
> 不同问题混成一条）。

```bash
python3 scripts/merge_issues.py \
    -w workspace/{案号}/ \
    -o workspace/{案号}/_dedup_issues.json
    # 可选 --threshold 0.9 覆盖相似度阈值
```

**输出**：`workspace/{案号}/_dedup_issues.json`
- `m_rejected`：M 越界驳回的 issue（B 计入统计即可，不再仲裁）
- `groups`：按 scope 分组的去重后问题组，每组含 `location` + `reports`（多路发现者的完整 issue）
- `stats`：A 路/M 路总数、越界驳回数、去重后组数、省掉的重复条数

---

### Step 3a.7: B 回原文核证（v3.3.10 新增 —— 两趟，只多 1 次往返）

> **动因**：B 的职责里有两条**必须看原文才能做**，但它拿不到原文（设计上只读 A 输出 +
> 脚本产物 + briefing），于是只能凭逻辑猜。实测 232766 案：译文把原文**自身**的不一致
> （原文段35 `通常` ／ 段58 `一般的に`；段31/37/41 `上述したように` ／ 段46 `以上のように`）
> 如实还原成了两种译法，却被判成「译文术语不统一」——**按术语清单去统一，反而背离原文**。
> 这不是 B 不努力，是它手上没有证据。

> ⚠️ **判据是「你有没有看过这句话」，不是「原文里有没有这句话」。** 引用校验的范围限于
> **本次送审过的段落**（跨段比对按并集判），不放开到整篇 —— 放开等于奖励 B 引用它从没被
> 展示过的段落，防幻觉形同虚设。引文在整篇里真实存在却不在送审范围内时，判定为**不通过**，
> 理由必须与「疑似虚构」区分得开。

**四步（趟 1 与趟 2 之间由脚本补齐，全程不阻断）**：

| 步 | 承担者 | 动作 | 产物 |
|---|---|---|---|
| ① 提问 | B（趟 1） | 凡结论取决于原文的条目**不下结论**，列进 `need_source_check`（`locations` 可多写几处，跨段比较必须都写上；附一句具体疑问） | `merged_issues.json` 的 `need_source_check` |
| ② 补齐 | 脚本 | 按位置取**原文段落 + 译文段落**整段（重复位置走缓存；同一段只取一次） | `_b_source_requests.json` → `_src_context.json` |
| ③ 结论 | B（趟 2） | 逐条给 `source_original` / `translation_confirmed` / `unresolved`；**只当补丁，不重出 issues** | `_b2_source_check.json` |
| ④ 核对 | 脚本 | 逐字核对每条 `source_original` 的 `src_quote`；**核对不过的一律作废、不下发** | `_b2_verified.json` |

```bash
# ② 取上下文（--requests 用 B 趟 1 的 need_source_check）
# ⚠️ -s/-c/-S/-T 一旦显式给出，`-w` 就**不再给它们补目录前缀**（`-w` 只在「没给
#    这几个参数」时才用于自动探测）—— 所以路径必须写全，写裸文件名会按 CWD 解析、
#    找不到文件却**不报错**（实测：src_spec_paras 变 0、rc 仍是 0，只报「位置取不到」，
#    正好落进「以为原文为空」的误读）。要么只给 -w 让它自动探测，要么全部写全路径。
python3 scripts/fill_source_context.py \
        -s workspace/{案号}/原文_spec.txt -c workspace/{案号}/原文_claims.txt \
        -S workspace/{案号}/译文_spec.txt -T workspace/{案号}/译文_claims.txt \
        --requests workspace/{案号}/_b_source_requests.json \
        -o workspace/{案号}/_src_context.json
# 等价写法（自动探测 原文_spec/claims、译文_spec/claims，无需写 -s/-c/-S/-T）：
#   python3 scripts/fill_source_context.py -w workspace/{案号} \
#           --requests workspace/{案号}/_b_source_requests.json \
#           -o workspace/{案号}/_src_context.json
# rc=0 全部取到 / rc=2 有位置取不到（「有发现」，不是失败）/ rc=1 输入错误

# ④ 核对引用（--context 必传：范围＝本次送审段落）
python3 scripts/fill_source_context.py \
        -s workspace/{案号}/原文_spec.txt -c workspace/{案号}/原文_claims.txt \
        --context workspace/{案号}/_src_context.json \
        --check-quotes workspace/{案号}/_b2_source_check.json \
        -o workspace/{案号}/_b2_verified.json
# rc=0 全部通过 / rc=2 有作废（缺引用 / 不实 / 过短）
```

**几条硬纪律（都来自实测）**：
- **修正必须按 `issue_idx` 落到具体某一条**，不得用「段落号 + 主题词」对号 ——
  同一段常有多条问题（段35 同时有「术语中文统一」与「中文语体」），主题词匹配会**串行改错条目**。
- **`src_quote` 不得短于 6 字符**：太短必然偶然命中，不构成证据。
- **趟 2 只当补丁**（改判 `source` / 追加驳回），**不重出 issues** —— 否则两条清单会互相矛盾。
- **「原文如此」不降级 level**：改判后该条不再要求改译文，但原文问题仍值得提示客户，
  与既有「原文问题」口径一致；证据以 `【回原文核证】原文作「…」` 一行写进 description，可在报告里看到。
- **`0 条请求` 是正常结局**（B 认为无需回原文），必须与「没跑」区分：产物落盘
  `stats.requested = 0`，报告写「B 未提出核证请求」而非留空。
- **取不到位置有三种成因，必须分开说**（v3.4.0）：`location_missing`（段号超出送审范围）
  ／ `bad_location`（B 写的段号**解析不出**，如「第35段」）／ 压根没给位置。
  三者该修的东西完全不同（放宽范围 vs 改 B 的段号写法 vs 修提示词契约），
  混成一句「位置不存在」就等于**故障不可诊断** —— 2026-09-25 线上实测正是如此：
  核证趟 `resolved=0`，报告只有一句「位置不存在」，无从下手。故：
  ① 产物与报告一律带上 **B 写下的原始值**（`stats.unresolved_raw` / 逐位置 `raw`）；
  ② 报告按成因细分（「N 处超出送审范围；M 处段号不可解析（B 写的是 …）」）。
- **不得据此判定「原文为空」，也不得据此判定「译文漏译」**：编号缺失／并项／
  编号错位都会造成取不到。`partially_resolved`（仅取到单侧）尤其危险 —— 对没有
  【NNNN】段号的文稿，两侧分段口径本就可能不同（实测 232766：原文 84 段 / 译文 65 段，
  规整成 67 行后有 2 行单侧为空），但**它同样可能真·整段漏译**：232766 的这 2 行
  （段6/段28）**恰恰就是真漏译**。故 note 一律**中性**：「成因未定，既可能是分段口径不同，
  也可能是整段缺失／真漏译，须回两侧核对，两种结论都不许下」——
  **不许写「不是漏译」**（v3.4.0 修正；同一句话在 `para_mark.py` 的段落配对 note 与
  `fill_source_context.py` 的 CLI WARN 里也一度存在，已一并改掉）。
- **记账必须能自证**（v3.4.0）：`resolved + unresolved == locations` 要**由构造成立**
  （`unresolved` 由差导出），且未取到的分类**穷尽**（`partially_resolved` +
  `location_missing` + `bad_location` + `other` == `unresolved`）。
  早先版本只累加 `resolved` 与 `location_missing`，`partially_resolved` 两边都不计 ——
  实测 `resolved 6 + unresolved 1` vs `locations 9`，注释里那句「不变量」是假的。
  自测夹具**恰好没有 `partially_resolved`**，于是断言恒真、形同虚设。

**输出**：`_src_context.json`（送审上下文）、`_b2_source_check.json`（趟 2 结论）、`_b2_verified.json`（引用核对结果，`passed` 是唯一可下发的子集）

---

---

#### Round 2: B 统一交叉仲裁

> **完整模式**：B 读 6 份 A/M 输出（A1_spec + A2_spec + A1_claims + A2_claims + M_spec + M_claims）+ 2 份 briefing
> **快速模式**：B 读 2 份 A 输出（A2_spec + A2_claims）+ 2 份 briefing，盲区检测逻辑相同但无双 A 交叉对比

```
# 完整模式
LOAD: agentA1_spec_issues.json + agentA2_spec_issues.json
      + agentA1_claims_issues.json + agentA2_claims_issues.json
      + agentM_spec_issues.json + agentM_claims_issues.json
      + _briefing_spec.md + _briefing_claims.md
      + _coverage_verify.json + _deterministic_checks_spec.csv + _deterministic_checks_claims.csv
      + _alignment_gaps_spec.csv + _alignment_gaps_claims.csv
      + _dedup_issues.json   # v3.2.19：M 越界过滤 + 跨 agent 去重已由 Step 3a.6 脚本完成

# 快速模式 → `references/fast-mode.md`（快速模式（用户选 2 时读））

# 第 1 步：抽样选取（带 seed，可复现；分层：风险段无问题/正常段各半；
#        v4.6.5 另从 A1 低检出批次（每 20 对报不到 1 条）的无问题段额外抽 4 段，stratum=a1_low_yield；
#        权利要求侧优先抽低检出批次的项）
python3 scripts/sample_clean_paragraphs.py \
    -w workspace/{案号}/ \
    -s workspace/{案号}/原文_spec.txt \
    -c workspace/{案号}/原文_claims.txt \
    --size 8 --seed 42

# 第 2 步：与 B 同时 spawn C agent（同一条消息，前台并行，不传 run_in_background）
```

```
Spawn agentC(C·抽样审计):
    上下文: _c_sample.json（抽样段落清单）+ 原文/译文全文 + {术语表} + translation-rules.md
    ⚠️ 禁止读取 agent*_issues.json / merged_issues.json / briefing（防锚定——审计员必须是独立视角）
    任务: 对 _c_sample.json 中每个段落做逐句独立审阅。v4.6.5 只查须对照原文才能坐实的问题：
      漏译／错译／术语（对照术语表）／数值、单位、边界／编号与附图标记／A1 判据 B 七维／日→中结构错误；
      不报中文语体、措辞润色、标点格式（M 路与确定性检查负责，C 报这几类历史上约三成被 B 否定）：
    - 发现问题 → 按 A 输出 JSON 格式记录（含 src_text 逐字引用纪律），标记 discovered_by: "C-audit"
    - 无问题 → 不记录
    输出（按 scope 分开写，一个文件一个 scope；禁止合并）:
      - workspace/{案号}/agentC_spec_issues.json
          scope 填 "spec"，paragraph 填说明书/OA 段落号
      - workspace/{案号}/agentC_claims_issues.json（仅当抽到 claims 项时）
          scope 填 "claims"，paragraph 填权利要求号并在 description 注明

# 第 3 步：C 完成后对 C 输出重跑 src_text / trans_text 验证（agentC_spec_issues.json / agentC_claims_issues.json 均匹配 agent*_issues.json glob，秒级）
RUN: python3 scripts/verify_src_text.py -w workspace/{案号}/ \
        -s workspace/{案号}/原文_spec.txt -c workspace/{案号}/原文_claims.txt \
        -S workspace/{案号}/译文_spec.txt -T workspace/{案号}/译文_claims.txt
```

**漏检密度判定（写入报告）**：

```
miss_density = C 新发现问题数 / 抽样段落数

IF miss_density > 0.5:
    → 报告"抽样审计结果"章节标记 🔴 "漏检密度超标，建议对同类型段落定向重扫"
    → 定向重扫范围：抽样命中问题所在的 stratum（risk_flagged_clean 或 clean）对应的全量段落
ELIF miss_density > 0:
    → 报告标注 ⚠️ "抽样发现 N 处漏检（密度 x.xx/段）"，C 的 issue 直接并入修改清单（标 discovered_by: C-audit）
ELSE:
    → 报告标注 ✅ "抽样审计未发现漏检（n 段，密度 0）"
```

> ⚠️ **C 的 issue 并入方式**：因 B 与 C 并行，C 的 issue 不经 B 仲裁，在 Step 5 报告组装时直接并入修改清单（A/B 级），标注 `discovered_by: "C-audit"`；C 的 issue 须通过第 3 步的 **src_text 与 trans_text 双重验证**（任一失败即丢弃，v3.2.2）。
> ⚠️ **OA 模式同样适用**：对 原文_oa_numbered.txt 的自动段落抽样（--scope 语义同 spec）。
> 🔴 CHECKPOINT · C agent 启动失败不阻断（见 On Failure F19），但报告必须注明"本轮未做抽样审计"。

#### A 输出 JSON 格式

> **v4.1.0：A1 不直接写本文件**。A1 的批次只交 `_pair_verdicts/{scope}_pNN.json`（裁决）与 `_cross_para_{scope}.json`（跨段遍），
> 由 `merge_pair_verdicts.py` 按本格式**合成** `agentA1_{scope}_issues.json`——`coverage.pair_review` 记录段对覆盖率，
> `coverage.sentence_review` 由批内销号汇总，`issues[].discovered_by` 为 `A1-pair` / `A1-cross`，`pair_id` 指回具体段对。

每个 A agent 的结构化 JSON 输出（写入 `workspace/{案号}/agentA{N}_{scope}_issues.json`，N=1/2；OA 模式为 `agentA{N}_oa_issues.json`）——完整命名对照见上文「Agent 命名约定」：

> **M 路（`agentM_{scope}_issues.json`）的差异（v3.2.16）**：结构同上，但有四处不同——
> 顶层加 `"monolingual": true`；每条 issue 的 `src_text` 为 `""`、
> `discovered_by: "M-readthrough"`、`source: "monolingual"`；
> `items_executed` 用 `["中文语体","术语中文统一","句式欧化","指代不明","格式规范","标点符号"]`；
> **不写 `coverage.sentence_review`**（M 不销句级核销号）。
> 完整契约与任务清单见 `references/mono-readthrough-agent.md`。

```json
{
  "agent_role": "A1",
  "scope": "spec",
  "coverage": {
    "total": 120,
    "checked": "1-120",
    "items_executed": ["漏译", "术语一致性", "所述一致性", "结构错误", "编号/附图标记", "格式", "原文缺陷"],
    "skipped": [],
    "sentence_review": {
      "index_file": "_sentence_index_spec.csv",
      "pending_total": 28,
      "reviewed": ["74@1-3"],
      "dismissed": [
        {"id": "23@4-4", "reason": "配对成立：原文句已并入译文前句；术语表未覆盖该术语导致假 conflict"}
      ]
    }
  },
  "issues": [
    {
      "paragraph": 5,
      "level": "A",
      "source": "translation",
      "type": "漏译",
      "description": "原文段落[5]中「前記載置台」对应译文缺少"前述"限定",
      "src_text": "前記載置台は",
      "trans_text": "载置台",
      "suggestion": "改为「前述载置台」"
    }
  ],
  "terminology_notes": [],
  "stats": {"A_count": 0, "B_count": 0, "C_count": 0, "total": 0}
}
```

**字段说明：**

| 字段 | 说明 |
|------|------|
| `agent_role` / `scope` | **⚠️ `scope` 必须与输出文件的 scope 段一致**：文件名带 `_claims_` 段者（`agentA1_claims_issues.json` / `agentA2_claims_issues.json` / `agentC_claims_issues.json` / `agentM_claims_issues.json`）→ `"scope": "claims"`；带 `_spec_` / `_oa_` 段者（含 `agentM_spec_issues.json`）→ `"scope": "spec"`（OA 模式一律填 `spec`，由 `verify_src_text_oa.py` 取 `原文_oa_numbered.txt`）。`verify_src_text.py` 按该字段挑原文文件（只有 `claims` 才会去 `原文_claims.txt` 查找），`verify_coverage.py` 按其**与 `agent_role`** 挑必查项清单（v3.2.16：`M` 前缀走 `MONO_REQUIRED`）。**claims 侧误填 `"spec"` 会让全部 src_text 被误判为「AI 虚构/改写」（相似度显示为个位数百分比）**——2026-09-16 案号 190158 实证 |
| `coverage.total` | 本 agent 处理的段落/权利要求总数（与原文实际数对照，verify_coverage.py 校验）。**译文项数与原文项数不等时**（如日文請求項 k 项 ↔ 中文 k−n 项，存在并项/删项），按**译文侧实际项数**申报，并以 `--total-claims N` / `--total-spec N` 显式覆盖脚本的自动统计，同时在 `items_executed` 中写明确映射（如「CN権1←JP請求項1+2」） |
| `coverage.checked` | 核销范围：`"all"`/`"1-120"`/`"1,2,5"`/JSON 数组。**漏检从概率问题变计数问题——未核销段落会被 B 质询补审** |
| `coverage.items_executed` | 实际执行的检查项清单（含"已核实驳回"的脚本候选，如"数字对账-驳回（汉字数字转换）"）。⚠️ **必查项关键词必须写成中文简体原词**，否则子串匹配失败 → 被 `verify_coverage.py` 误报 `items_missing`。词表：spec 侧 `漏译/术语/所述/结构/编号/附图标记/格式/原文`；claims 侧 `漏译/术语/保护范围/所述/编号/原文`；**M 侧 `语体/术语/句式/指代/格式/标点`（v3.2.16，`MONO_REQUIRED`——不含「漏译」「原文」，M 无原文）**。写成日文（「漏訳」「用語一致性」「保護範囲」「番号」）不算命中——2026-09-16 案号 190158 实证。缺必查项会被 verify_coverage.py 标记 |
| `coverage.skipped` | 跳过的段落/检查项及理由（默认空；非空必须给理由，B 核实） |
| `coverage.sentence_review` | **v3.2.14 句级核销销号**（`align_sentences.py` 已产出 `_sentence_index_{scope}.csv` 时**必须提供**，否则 `verify_coverage.py` 报 `sentence_review_missing`）。`reviewed` 列成立的条目 ID、`dismissed` 列驳回的（`{"id": ..., "reason": ...}`，**理由必填**）。**ID 为配对级**：低置信配对形如 `{段号}@{原句序}-{译句序}`（如 `74@1-3`，两侧共享同一 ID，**只需销一次号**）；`gap_strong` 形如 `{段号}#{句序}`。待办全集以句索引 `needs_review=1` 为准（每案通常十余条）。未销号 → 违规 `sentences_unreviewed`，B 据此生成 challenge。**🔴 M 路例外（v3.2.16）：M 不要写本字段**——判定配对成立须同时看两侧，M 无原文，强求只会编造 `reviewed`；`verify_coverage.py` 对 M 跳过该检查并计入 `mono_exempt_agents` |
| `paragraph` / `claim_no` | 段落号（说明书）或权利要求编号（权利要求）。**OA 模式**：paragraph 填 `oa_numbering.py` 生成的自动段落号，所属驳回理由编号写入 description |
| `level` | **⚠️ v3.5.0 起：不必自己填 —— 由 `build_review_data.py` 的 `grade_issue()` 按「错误程度 × 证据门槛」算出**（见 `references/priority-rules.md` 的「分级」）。语义：**A** = 已坐实的内容错（译文与原文不符且附原文原句）／**B** = 未坐实的内容错，或表述不统一／**C** = 表述不规范。旧口径「A 影响技术方案 / B 影响清楚支持 / C 规范性」**已废止**（「影响不影响保护范围」是法律判断，校对无从判）。**你只需如实填 `type`**，错误程度由 `TYPE_ERROR_LEVEL` 映射。 |
| `source` | `translation` = 译文问题；`original` = 原文问题（需向客户确认，不得建议修改译文） |
| `type` | 漏译/错译/术语不一致/笔误/编号错误/格式/保护范围缩小/原文笔误/原文矛盾/其他（**v3.5.0：`type` 决定错误程度，必须如实填** —— 未登记的取值会按 Ⅲ 兜底并告警，见 `TYPE_ERROR_LEVEL`） |
| `description` | 问题描述（具体、可复现） |
| `src_text` | **原文片段（必须逐字复刻，禁止删改/简化/概括。尤其是日文指代词「前記」「該」「当該」「上記」等不得删除——删除后会产生"译文擅自添加所述"的误报）** |
| `trans_text` | 译文片段 |
| `suggestion` | 建议修改 |
| `terminology_notes` | A 发现的术语不一致（供 B 交叉对比） |

#### ⚠️ src_text 逐字引用纪律（v2.18.1 新增，A 级强制）

> **所有 A agent 在填写 `src_text` 时必须逐字复刻原文，禁止任何形式的删改、简化、概括、或格式化。**

| 禁止事项 | 实际案例（2026-08-12，案号 231390） | 后果 |
|---------|----------------------------------|------|
| **删除日文高频指代词** | A1 引用权6原文时删除了全部 6 处「前記」（`前記原料供給口は…`→`原料供給口は…`） | 基于篡改后的假原文，误报"译文擅自添加所述"（实际每处「前記」都忠实地译成了「所述」） |
| **省略重复句式** | 将重复出现的「…によって…」简化为单次引用 | 遗漏系统性误译的完整上下文 |
| **合并多行引用** | 将原文 4 行合并为 1 行并用「…」省略 | 丢失关键对照信息，B 无法做准确仲裁 |

**执行规则**：
1. `src_text` 必须是原文中真实、连续、完整存在的字符串（可用 grep 在原文中定位到唯一匹配）
2. 指代词（前記/該/当該/上記/前述の/同）**一个不能删、一个不能加**
3. 长短自定但必须逐字抄录——宁可短而精准，不可长而失真
4. 如果发现问题需要展示上下文，在 `description` 中说明，`src_text` 保持原文原貌
5. ⚠️ **日文中前記/該/当該等指代词极其高频，LLM 有自然"压缩"倾向。A agent 输出前必须自问：我引用的 src_text 中所有指代词是否都与原文完全一致？**
6. **v3.2.2：`trans_text` 同受本纪律约束**——必须逐字复刻译文原貌，禁止"按预期应有写法"回填。典型违规：报告「译文漏译『所述』」时，把 trans_text 写成删掉「所述」后的样子（那是*你想要的*译文，不是*实际*译文）。`verify_src_text.py` 现已自动校验 trans_text，虚构即驳回。

---

### 3b. "所述"引用基础检查（引用链四步核查法 / 路径级判定）

> ⚠️ **v2.18.0 新增（A 级）**：对齐 `patent-formal-review` C6 规则。本步骤对**每一个权利要求**（包括从属和独立权利要求）逐一执行，不能仅检查权1。
> ⚠️ **级别**：以下两类问题均为 **A 级（必须修正）**：
> - 「所述X」中 X 在引用路径上无引用基础（引用链四步核查法判定）
> - 「所述」与原文（前記/該/当該）一致性缺失——原文有指代词而译文未译出「所述/前述」，或原文无指代词而译文擅自加「所述」

> ⚠️ **例外：句内 / 紧邻前文回指（v2.19.0 新增，v3.2.5 明确适用范围，不构成「擅自添加所述」）**
> 日文「Aする第Nの動作/推定」等**长定语前置结构**，中文无法自然保留时，拆译为「第N动作 + 所述第N动作是A」的**句内回指**结构——其中的「所述」回指**同句刚提到的**「第N动作」，引用基础真实存在、语义无损，属中文专利标准拆句译法，**不构成「擅自添加所述」**，不得判为 A 级。
>
> **判定法（关键）**：看译文加的「所述」是否有**同句（或紧邻前文，含同权项内前一步骤、前一分句）明确的指代对象**：
> - 有指代对象 → 回指，合理（至多 C 级句式统一建议，不得判 A 级，**也不得因「原文该处无前記」而升为 B 级**）
> - 无指代对象（凭空捏造引用基础）→ 擅自添加，A 级
>
> ⚠️ **适用范围铁律（v3.2.5 新增）**：本例外**不限于「定语后置拆句」这一种场景**。"拆句"只是该例外最常见的触发形式，判定要件**只有一条**——译文所加「所述」在同句 / 紧邻前文是否有**明确的指代对象**。
> 典型：权利要求中**后一步骤引用前一步骤已引入的部件**而加「所述」（203414-TAI 案实证，2026-09-16）：原文权6 步骤1「物光の光路上に配置すること」已引入「物光」，步骤2 译文作「所述物光」——引用基础成立、符合中文权利要求回指规范、不改变保护范围 → 判 C 或直接标注「无需修改」，**禁止仅以"该处未作拆句处理"为由排除本例外、进而取高级别**（本案 B 即因过窄解释该例外，把该处误判为 B 级，经用户复核撤销）。
> 立法理由：日文原文对同一部件在不同步骤可能混用「物光」/「前記物体光」（原文自身口径即不统一，属原文瑕疵而非译文问题）；若要求译文逐处对齐指代词，中文将出现"同一特征忽而『所述』、忽而无『所述』"的反规范表述，反而损害可读性与指代明确性。
>
> **实例**（2026-08-19，案号 231221）：
> - 原文：`型番特定に至る情報を推定する第１の動作と、…促す第３の動作と、を行う`
> - 译文：`进行第一动作和第三动作，所述第一动作推定…，所述第三动作…`
> - 判定：`所述第一动作/所述第三动作`回指同句刚提到的`第一动作/第三动作`，句内回指，**合理**（非 A 级）

**执行方法（引用链四步核查法）**：

> ⚠️ **v3.2.17 脚本分工**：`check_antecedent.py` 已做「引用图解析 + 引用节点并集 + 字面前缀搜索」的初筛，产出「字面找不到引用基础」的候选（`_antecedent.csv`，A2 逐条核实）。**A 不再手工做字面搜索**，只需核实脚本候选并承担脚本无法机械化的部分：术语等价（「所述线」vs「形状记忆合金线」）、句内回指、以及「并集找到但特定路径缺失」的路径级精确判定。

**步骤一：路径穷举**
- 对每个包含「所述X」的从属权利要求 N，穷举 N 到其所属独立权利要求的所有完整引用路径。
- 多项引用（如"根据权利要求 2 或 3 所述的…"）产生多条路径分支；每条分支递归回溯至独立权利要求。

**步骤二：路径特征累积**
- 对每条路径 P，计算累积特征集 S(P) = 路径上除 N 外所有节点引入的特征并集。
- S(P) 必须包含路径末端独立权利要求的全部特征。

**步骤三：逐路径判定**
- 对每条路径 P，判断 X ∈ S(P) 是否成立：
  - X ∈ S(P) → 该路径具有引用基础 ✓
  - X ∉ S(P) → 该路径缺乏引用基础 ✗（A级）

**步骤四：精确报告**
- 仅报告实际缺乏引用基础的特定路径，指明是哪个特征在哪条路径上缺失。
- 全部路径均有引用基础的特征不报告问题。

**独立权利要求**：不引用在先权利要求，仅在本条款上文中检查"所述X"的 X 是否已出现。

**常见遗漏模式（必须重点检查）**：
- 从属权利要求引入了**新的技术特征**，但在引入时就直接使用"所述"
- 独立权利要求（如方法权利要求）中，前序部分未定义的技术特征在特征部分首次出现时加"所述"
- 多项引用时，仅检查其中一条路径而忽略另一条路径
- 把多条路径的特征集混合成一个"总集"后统一判断，掩盖路径级缺陷

**禁止的错误模式**：
- ❌ 逐节点孤立检查：要求路径上每个中间节点都显式包含 X
- ❌ 仅检查直接引用节点：不回溯被引用权利要求的上游权利要求
- ❌ 跨路径混合判定：将不同路径的特征集合并后统一判断

**说明书部分**：说明书中"所述+技术特征"须在该特征首次出现并定义之后才能使用（D9 对齐）。

---

### 编号引用一致性参考（B 检查使用）

**典型错误模式：**

| 错误类型 | 原文（日文） | 译文（中文）错误 | 错误描述 |
|----------|-------------|-----------------|----------|
| 编号重复 | 数１、数２、数３ | 式1、式2、**式2** | 第三个编号应为"式3" |
| 编号缺失 | 数１、数２、数３ | 式1、式2 | 缺少"式3"定义 |
| 编号错位 | 数１、数２、数３ | 式1、式3、式2 | 定义顺序与引用不一致 |
| 编号错误 | 数１、数２、数３ | 式1、式4、式3 | 中间编号"式4"在引用中不存在 |

**检查流程（B 引用）：**

```
# Step 1: 提取引用列表
FOR each claim:
    提取模式: "使用[式/数/图/図]1、式2以及式3" 等引用格式
    构建引用列表: [编号1, 编号2, 编号3, ...]

# Step 2: 提取定义列表
    提取模式: "所述式1是" / "数１は" / "式1は" 等定义格式
    构建定义列表: [编号1, 编号2, 编号3, ...]

# Step 3: 交叉核对
    FOR each 引用编号 in 引用列表:
        IF 引用编号 NOT in 定义列表:
            ❌ 标记：编号缺失（A级）
        IF count(定义列表中该编号出现次数) > 1:
            ❌ 标记：编号重复（A级）
```

### Step 4: 交叉一致性检查（v2.6.0 脚本化）

> **v2.6.0 变更**：交叉一致性不再由 AI 读取两份报告后判断，而是由脚本直接读取 agent issues JSON 和内部术语表，输出结构化冲突列表。

```
RUN: python3 scripts/check_cross_consistency.py \
    --spec-issues agentA1_spec_issues.json agentA2_spec_issues.json \
    --claim-issues agentA1_claims_issues.json agentA2_claims_issues.json \
    --terminology internal_terminology.md \
    --json \
    -o workspace/{案号}/_cross_consistency.json

# ⚠️ `--json` 与输出扩展名二者等效（2026-09-17 修正，案号 196386 / 196583 实证）：
#    脚本默认输出 **markdown 报告**。不加 `--json` 且输出名以 .md 结尾时写 markdown；
#    **输出名以 .json 结尾时自动输出 JSON**（v3.2.7 起），故上面命令可省略 --json。
#    但若把 markdown 写进 `_cross_consistency.json`（旧版行为），Step 5 的
#    build_review_data.py --cross-consistency 读该文件会直接 JSONDecodeError 崩溃。
#    若确实只想人读，请把输出名改为 .md。

# 检查项（脚本实现）：
# 1. 说明书术语 vs 权利要求术语：双向比对，标记冲突
# 2. 说明书确定译法是否在权利要求中被错误替换
# 3. 权利要求新增关键术语是否已纳入术语表
#    ⚠️ v3.4.7：这一组属**术语表维护动作**（建议恒为「建议回写到术语表」），
#    **不进报告**（用户 2026-09-29 明确要求：「建议回写到术语表 这种项目不显示」）。
#    md 报告里不再出现该表格；组非空时也不给「✅ 已全部回写」的结论（那会与事实相反）。
#    条目仍保留在 JSON 的 `claim_missing_in_terminology` 键，stdout 照旧打印项数。
# 4. 术语表未落实（实际译法 ≠ 术语表规定译法；v3.3.8 新增，标「需确认」不定罪）
# 5. 编号引用一致性（附图标记、公式编号、段落引用）
```

> **注**：交叉一致性检查结果以 JSON 暂存，并入 Step 5 的最终报告。AI 仅在脚本输出存在歧义或需要保护范围判断时才介入。

> ⚠️ **v3.3.8：输出是「双键名」的，改动脚本或消费方时两边都要动。**
> 脚本同时输出两套键：
> - **旧键名**（`conflicts` / `spec_missing_in_claim` / `claim_missing_in_terminology` / `ok_items`）—— 给自带 md 渲染器与 `build_review_data.build_consistency_items()` 用；
> - **runner 键名**（`term_conflicts` / `consistency_issues` / `termbase_deviations` / `number_issues`）—— 给网页版 `/proofread/` 的 `runner.build_agent_report()` 用。
>
> 每条记录**自带 `location` + `detail`** 两个展示字段，两个消费方引用的是同一批对象、不做二次拼装 —— 2026-09-17（v3.2.7）与 2026-09-25 两次「章节静默丢失」都是「同一份数据、多个消费方、各拼各的」造成的。**再动这里，先确认这两处键名。**
>
> ⚠️ **`extraction_stats` 是自证块，不要删**：它记录「读入 agent 输出 N 份、抽出术语 M 条、剔除非术语片段 K 条」。空结果与「真无问题」在报告上长得一样，没有它就无法区分「查了没有」和「根本没查」。`terms_extracted == 0` 时脚本会打警告、报告也会写明「本次结论不具备证据力」。

> ⚠️ **单 scope 运行（scope=claim 或 scope=spec 独案）**：脚本 `check_cross_consistency.py` 强制要求 `--spec-issues` 与 `--claim-issues` **同时**提供，缺一方会直接报错退出（`错误：必须提供 (--spec 和 --claim) 或 (--spec-issues 和 --claim-issues)`）。两种可行处理（2026-09-15 案号 189734「电饭煲」claims-only 实证）：
> 1. **推荐**：写一个空占位 issues JSON 传入缺失的一侧，使脚本正常输出本侧检查结果——
>    `printf '{"agent_role":"A1","scope":"spec","coverage":{"total":0,"checked":"none","items_executed":[],"skipped":[]},"issues":[],"terminology_notes":[],"stats":{"A_count":0,"B_count":0,"C_count":0,"total":0}}' > _empty_spec_issues.json`
> 2. 或跳过脚本，由 B 在 merged_issues.json 的 `cross_scope_consistency` 中承担该项核对（须在报告"执行过程与质量控制"中注明脚本未运行及原因）。
> **单 scope 下的「权利要求新增未回写术语表」误报已由 v3.3.8 消除**（旧版把 issue 的 `src_text` 原句当术语收进来，会输出「权利要求新增术语：〜ように構成された回路」这类噪声行；现改为「术语表内长键优先匹配 + 原子术语形状」双闸门，实测噪声行 10 → 1）。
>
> ⚠️ **v3.2.7**：单 scope 运行时传入的空占位 JSON（`coverage.total = 0` 且无 issue）会被 `build_review_data.py` 识别为「未审阅」并**跳过对应 section**，HTML 中不再出现「说明书共 N 段，发现问题 0」这类**虚假保证**（该 scope 实际从未校对）。因此 claims-only 案的 HTML 只显示「权利要求校对」章节属**预期行为**，不是渲染故障。

### Step 5: 生成最终报告

> 🔴 **Step 5 是唯一允许产出交付件的入口，四条机械约束（v4.6.17，不可绕过）**
>
> 1. 交付 HTML **必须**由 `generate_html_report.py` 从 `_review_data.json` 生成。**禁止手写 HTML**——
>    手写件不会有六栏、三色高亮、统计面板，也无法通过口径断言。
> 2. `_review_data.json` **必须**由 `build_review_data.py` 生成，且**必须**带 `--ranking _ranking.json`。
> 3. 因此 `rank_issues.py` **必须**先跑。**`out/` 下没有 `_ranking.json`，一律视为收尾未完成，不得交付。**
> 4. 以上五步由一条命令串起（见本节末尾 `finalize_report.py`）。**优先用它，不要分步手敲。**
>
> **实证（2026-11-26 案 216528）**：模型跑了 `build_review_data` 却没跑 `rank_issues`，直接跳过
> `generate_html_report`，用 91 次 shell + 27 次 write_file 手写了 44 KB HTML。结果交付件分级退回
> 早已废止的 A/B/C 口径，六栏全部缺失，`_ranking.json` / `ranking.md` 均未产出。
> 平台已加机械检查：出现「有 `*-revisions.html` 但无 `_ranking.json`」即标记「报告未走规范管线」。

> **排序口径（v4.3.8 起必做）**：交付件按 **影响 × 确信度** 分六栏，**不再按 A/B/C 排序**。
> `rank_issues.py` 在 `apply_single_source_review.py` 之后跑一次即可，**不改变任何条目的成立判定**，
> 只决定「先看哪条、放哪一栏」。

```
RUN: python3 scripts/rank_issues.py \
    --issues workspace/{案号}/_final_issues_reviewed.json \
    --b2 workspace/{案号}/_b2_verified.json \    # 无该文件则整行省略
    --src-spec workspace/{案号}/原文_spec.txt \
    --src-claims workspace/{案号}/原文_claims.txt \
    -o workspace/{案号}
# 产出 _ranking.json + ranking.md（六栏、每条标注通过了哪些流程）
```

> md 报告要一并显示分栏时，给 `generate_md_report.py` 加 `--ranking workspace/{案号}/_ranking.json`，
> 报告开头会插入「分栏概览」表（条数 + 动作），正文条目仍按原分档渲染。

> **六栏与动作**：
> | 栏 | 含义 | 动作 |
> |---|---|---|
> | 高影响 · 高确信 | 与原文不一致，且多道流程确认 | 直接改 |
> | 高影响 · 中确信 | 与原文不一致，部分流程确认 | 建议改，扫一眼即决 |
> | 高影响 · 低确信 | 与原文不一致，但流程证据不足 | 回原文核 |
> | 低影响 | 中文表达问题，不涉及与原文的一致性 | 顺手改 |
> | 已否定（不成立） | 复核或 B 判不成立 | 留档备查，不动 |
> | 原文待确认 | 原文疑似有误 | 联系客户，**不得由译者径改** |
>
> ⚠️ **A/B/C 级别只是历史徽章**，不参与排序与分档。复核员也不再评级别（只判成立／不成立）。

> **format 参数**：**`html`（默认）** 输出**三色高亮卡片式修订清单**（`{案号}-revisions.html`，浏览器直接打开）；
> `text` 输出纯文本 md 报告（无颜色，供机器读取/存档）；`both` 两者都出。
> **除非用户明确要 md，一律走 html** —— 代理人执行的动作是「改哪些、改成什么」，
> 颜色把「哪一侧的哪个字」直接标出来，比加粗标记快得多。

#### 🔴 收尾只调用一条命令（v4.6.14，优先于下面所有分步命令）

```bash
RUN: python3 scripts/finalize_report.py -w workspace/{案号}/ --case-no {案号}
```

它依次执行 **覆盖率校验 → rank_issues → build_review_data → generate_html_report → 口径断言**，
任一失败即非零退出，并打印五组数字（各路合计 / B 采纳 / 排序 / 报告展示）供核对。
实测价值：一条命令立刻抓出「报告展示 78 条 vs B 采纳 72 条」——**报告把已驳回的条目又塞了回去**，
原因是 build_review_data 原先喂的是 agent 原始输出而非仲裁结果。已修（改为喂 `_final_issues_reviewed.json`）。

- 覆盖率校验不通过但确需出报告：加 `--allow-violations`（报告中须写明）
- 只想出报告不校验：`--skip-coverage`

只有 finalize 失败、需要单独重跑某一步时，才用下面的分步命令。

#### format = html（默认）

```
# 1. 用脚本从 agent issues 和原文/译文生成 _review_data.json
RUN: python3 scripts/build_review_data.py \
    --case-no {案号} \
    --src 原文.txt \
    --trans 译文.txt \
    --spec-issues workspace/{案号}/_live_issues.json \
    --claim-issues workspace/{案号}/_live_issues.json \
    --cross-consistency workspace/{案号}/_cross_consistency.json \
    --terminology workspace/{案号}/internal_terminology.md \
    -o workspace/{案号}/_review_data.json

# 🔴 `--src` / `--trans` 必须传「含说明书＋权利要求书的合并全文」（v4.1.0 实测补充）：
#    脚本内部用 split_spec_claims() 自己再拆一次；传已拆好的 原文_spec.txt 会让 claims 侧原文为空
#    → 权项条目的 src_text 查不到 → 证据降为「译文本体」→ A 级被压成 B。
#    实测 233853：传 spec 分件得 A1/B1，传 原文_full.txt 得 A2/B0（同一份 issue）。
# ⚠️ 输入选择（2026-09-17 补充，案号 196386 实证）：
#   · 传 agent1/agent2 原始 json → HTML 显示 **未仲裁的 A 输出合计**（A1+A2 重复条目、
#     以及 src_text 验证失败的条目都会出现），与 md 报告的数字对不上。
#   · 传 _live_issues.json（只含交付条目、带 discovered_by / route_class）→
#     统计与分档同 md 报告完全一致。**推荐作为 --spec-issues / --claim-issues 输入。**
#   · --cross-consistency 必须传 `check_cross_consistency.py --json` 的产物（见 Step 4）。
#   · --terminology 传案件术语表（md 表格即可）——**不传则「原文」列只在
#     source=original 时着色**，译文类问题的原文侧无高亮。
#   · v3.4.7：**「建议回写到术语表」类条目不进报告**（术语表维护动作 ≠ 译文问题，
#     用户 2026-09-29 明确要求）。脚本会剔除并打印「术语表维护类条目 N 条未列入报告」；
#     该组若被全部剔除，交叉一致性章节自然不渲染。要看它们加 `--include-writeback`，
#     或直接读 `_cross_consistency.json` 的 `claim_missing_in_terminology` 键。

# 2. 注入 HTML 模板
RUN: python3 scripts/generate_html_report.py \
    workspace/{案号}/_review_data.json \
    --case-no {案号} \
    --output workspace/{案号}-revisions.html
    # 可选： 写进报告头口径
    # 可选：--view table 改成默认打开「段落对照」（一般不需要）

# 3. 清理中间文件（可选，调试时保留）
# rm workspace/{案号}/_review_data.json
```

**输出：**
```
workspace/{案号}-revisions.html  ← 自包含 HTML，三色高亮卡片式修订清单，浏览器直接打开
```

> **v3.4.8：「附录 A · 单语提示」整档默认不渲染。** 该类条目为 `route_class == mono_hint`
> （仅 M 一路发现），属**提示级**（只看中文得到的语体/指代/句式观察，无原文可证），
> 与「必须改／建议改」并列会稀释重点。**用户 2026-09-29 明确要求「这个默认不显示」**，
> 且这与本文档「展示门槛」一节原有的口径（「HTML 报告只渲染正文条目」）一致 —— 此前是实现多渲染了。
> 需要查看时在地址后加 **`?mono=1`**（或 `#mono`）；**刻意不留可见开关**（交付件要给客户看，
> 多一个「显示单语提示」勾选框等于把这批条目又摆回台面上）。
> 过滤在**判据层只有一处**（`SHOW_MONO` + `visibleIssues()`），统计面板、左侧导航、
> 段落对照三个消费点共用，避免出现「修订清单里没有、段落对照里却有」（v3.4.6 修过的同类缺陷）。
> 代价：单语提示是**唯一覆盖中文可读性的路**，默认不显示等于把中文语体类问题留在数据里而不呈现 ——
> 这是刻意的取舍，`--note` 里写清条数即可追溯。

> **v3.4.7：报告条数与「交付条数」应当相等。** 「建议回写到术语表」类条目（Step 4 检查项 3）
> 属**术语表维护动作**，已在数据层剔除，故交叉一致性章节若只剩该类条目则整体不渲染。
> 核对口径：**卡片四档之和 === 交付条数**（案号 233489 v3.5.0：20+11+5+16 = 52 === 默认交付 52）。若不相等，先查
> `build_review_data.py` 打印的「术语表维护类条目 N 条未列入报告」。

> **v3.5.0：统计面板与卡片分档必须同源。** 二者都数 `tier` 字段，故
> **A + B + C + 原文缺陷 === 全部**、**A+B+C === 译文问题**。此前统计数 `level`、卡片数 `tier`，
> 同一批条目被切两次，侧栏与卡片数字互不相等（233489 旧口径实测：侧栏 A7/B17/C28 ↔ 卡片 5/9/5/16/17）。
> 改这层时**只改 `grade_issue()` 一处**，前端 `rvTier()` 只读不算。

**颜色约定（硬约束，不要改）：**

| 列 | 颜色 | 含义 |
|----|------|------|
| 原文 | 蓝（`hl-src`） | 该条问题对应的**日文原文词句**。锚点由 `build_review_data.py` 依术语表反查 + 描述里的日文引文算出，**必须真出现在 src_text 里**（不做推测）；取不到锚点时译文类问题不着色、原文类退化为整句 |
| 现译 | 红 + 删除线（`hl-trans`） | 译文中有问题、**需替换**的那一段 |
| 改后 | 绿 + 加粗（`diff-add`） | 修改后译文，突出改动后的字句 |

> **严重度不用颜色表达**（旧版按 A/B/C 上色，同一列会出现三种颜色，读者无法判断看的是哪一侧）；
> 严重度由**行首色条 + 级别徽章**承担。改配色前先读 `assets/report_template.html` 的
> 「三色高亮」注释块。

**「修改后的译文」怎么来（两个视图同一口径，v3.5.1）：**

不是把建议罗列一遍，而是**能机械重建的才写成整句**，重建不出的如实标注、不硬凑。
判据只有一处实现（`planFix()` / `fixPairs()` / `pickRewrite()` / `tailAnchorPos()`），
卡片视图与段落对照视图共用：

| 建议形态 | 处理 |
|---|---|
| `「A」改为「B」`（可一条含多对，用「；」连接；连接词允许 应/需/可/宜/必须/**分别/统一/逐处/逐一/全部/均/各自/一一**/直接） | 由 `fixPairs()` 解析**全部**词对，`applyWordPairs()` 把 A **全部**原位替换为 B（同一术语一段里出现多次一起换）。命中的进改后栏并以绿色标出；一处也没找到的进「未套用」，附在修改说明列末尾 |
| **整句改写**（建议里给出本句的完整改写） | `pickRewrite()` 挑出「确实是**本句**改写」的引号片段：与原句共享 ≥6 字前缀，**或**与原句的最长公共子串 ≥ 原句一半长；**且长度不短于原句 60%**。前后缀归并后标出改动区 |
| **省略号尾段**（`「…X」`／`「……X」`） | 省略号是 AI 的**前文锚点**（前文不动、只改尾部）。`tailAnchorPos()` 用 X 的最长前缀（≥8 字）在现译里定位，定位到就把「现译的前文 + X」拼回整句；收尾标点 X 未写就补回原句的 |
| 只给目标片段（无明确改前词、非本句改写、无省略号锚点） | **不伪造**：卡片视图标「**需人工改写**」并把**建议原文**附在下面（卡片视图原本不展示建议全文，不附等于读者无从下手）；段落对照视图进「（未套用，需人工处理）」 |
| 指令型 / 原文缺陷型（「全篇统一为…」「原文疑似衍字，不在译文层面改动」） | 同上，一律不猜、不硬凑 |

> **判据是「能不能重建出整句」，不是「建议里有没有引号」**（用户 2026-09-30 反馈
> 「4、5条的译文和修改译文有问题，不对应」）：旧实现只有「引号片段 → 与整句做前后缀归并」
> 一条路，于是建议写「改为「…应用编程接口（…：API）201。」」时，改后栏只剩那个尾段、与现译
> 不成句（【0044】）；建议写「两处「组入」分别改为「内置」」时，词对正则不认「分别」，
> 同样退化成残段（【0036】）。
>
> **⚠️ 推翻了 v3.4.6 ⑥ 的一项决定**：v3.4.6 刻意不把「分别/统一」等修饰词认进词对正则，理由是
> 「宁可少套也不误套」。实测下来这个取舍是错的 —— 它避免的**不是**误套（`applyWordPairs()`
> 本来要求改前词**逐字命中**才替换，命中不了照样落「未套用」），而是把一条本可机械套用的建议
> 退化成**错误的**改后栏。现补上分配型连接词，但仍**刻意不补「或」**
> （「删去「A」或改为「B」」是二选一指令，不是词对）。
>
> **原文类问题（`source=original`）的建议说的是原文，一律不套到译文上。**

**「修改原因」列 = 一句话（≤42 字）+ 折叠详情：**

`build_review_data.py` 预计算 `reason_short` 写入 `_review_data.json`，模板优先展示它，
完整描述折进「详情」。机械摘录保证**一定有**，人工覆写保证**足够准** ——
若某条的 `reason_short` 读着别扭（如首句引文太长、重点在后半句），
**直接在 `_review_data.json` 里改该条的 `reason_short` 字段**（不要改脚本），一句话说清「错在哪」。

**HTML 交互功能：**
| 功能 | 说明 |
|------|------|
| **修订清单（默认视图）** | 按 **A 内容错 / B 不统一·待取证 / C 不规范 / 原文缺陷** 四档的卡片，每条三色对照 + 一句话原因。**仅单语路发现（无原文佐证）的条目默认不渲染**（加 `?mono=1` 可查看），统计面板/侧栏/段落对照三处同步过滤。每张卡片另带两枚徽章摊开定级依据：**错误程度**（Ⅰ 内容错 / Ⅱ 不统一 / Ⅲ 不规范）与**证据**（原文原句 / 译文本体）。统计面板与卡片分档**同源**（都数 `tier`），故 A + B + C + 原文缺陷 === 全部 |
| 段落对照视图 | 4 列（原文／译文／修改后的译文／修改说明）逐段比对，勾「只显示有问题的段落」后只留有问题的行，供追溯 |
| 统计面板 | 顶部 A/B/C 错误数统计，点击筛选；同时显示"译文问题"与"原文问题"两种计数 |
| 侧边栏导航 | 按章节分组的问题列表，区分"译文问题"与"原文问题"入口 |
| 打印友好 | 自动隐藏侧边栏，分页排版 |

#### format = text（已停用：2026-12-02 起不生成 md，即使用户要求也只出 html）

**文件1：完整校对结果报告**
```
OUTPUT: workspace/{案号}-full-review.md

CONTENT:
    - 执行摘要（总问题数、六栏（影响×确信度）统计、原文问题/译文问题分列；coverage 核销违规注记）
    - 译文问题清单（五栏表格式，按「说明书部分/权利要求部分」分节，按位置号升序排列；C agent 发现的问题标 discovered_by: C-audit）
    - 原文问题清单（五栏表格式，修改原因列标注【原文疑似有误，建议向客户确认】）
    - 交叉一致性检查结果
    - 抽样审计结果（v3.1.0 新增，见下方格式）
    - 全部校对问题明细（含 C 级规范性问题，五栏表，每条标注 `source`）
    - 注：术语表为内部使用，不输出到报告
```

**抽样审计结果章节格式（v3.1.0）**：

```
## 抽样审计结果（C agent，seed=42） → `references/sampling-audit.md`（抽样审计结果说明（C 阶段读））

# 2026-12-02 起：只输出 {案号}-revisions.html，不再生成 full-review.md / revisions.md（两套分栏口径不一致，md 已废止）
```

```
# 只输出 html 文件（不生成 md）
```

---

---

#### 🔴 驳回审计与驳回复核（v4.2.3 新增，交付前必做）

> **治的是「驳回即消失」**。B 的驳回是终审：被驳条目不进单源复核，也不在 C 的抽样池里
> （C 只抽「没有任何 agent 报过」的段落）。2026-11-22 对 13 个真实案卷做全量回测（65 条有效驳回）发现
> 约三成记录没有位置、或没有引文、或没有依据类型 —— 想核也核不了。

```bash
# ① 审计：三要素（位置／依据／类型）齐备才算完成
RUN: python3 scripts/audit_rejections.py --merged workspace/{案号}/merged_issues.json
#   产出 _rejection_audit.json；--rewrite 归一为 rejected_log 并把未完成者回流为「待确认」条目
#   交付前建议加 --strict：有未完成驳回即 exit 3，不得当作「已核实删除」
```

```
# ② 驳回复核：把驳回条目也送独立复核（不给驳回理由，防锚定）
RUN: python3 scripts/flag_single_source.py --merged workspace/{案号}/merged_issues.json \
      --src-spec … --trans-spec … [--src-claims … --trans-claims …] \
      --include-rejected [N] -o workspace/{案号}
#   产出 _verify_bundle_rejected.md + _rejected_review_items.json，index 增 bundle_rejected
#   复核 verdict：成立（B 误驳，条目恢复进清单）／撤销（驳回正确，记 rejection_confirmed）

# ③ 回填
RUN: python3 scripts/apply_single_source_review.py --issues … --index … \
      --review rejected=workspace/{案号}/_review_rejected.json -o workspace/{案号}
#   复核「成立」的条目按复核给的级别恢复，tier 走「单源·复核维持」；「撤销」的只留痕
```

> **报告须写**：本轮驳回 N 条，其中 M 条送复核、K 条被推翻（K > 0 时说明原驳回存在误判，须说明处置）。

---

#### 🔴 单源标注与独立复核（v3.4.2 新增，交付前必做）

> **「单源」按独立路计，不按 `discovered_by` 标签数计**（v4.2.2）：
> `A1-pair` 与 `A1-cross` 是 A1 的**两个 pass（同一路）**，`A1_spec` 与 `A1_claims` 同样是 A1；
> 只有出现 **A2 / C / M** 才构成第二路。判据实现为 `route_weight.base_route()` 归一后取集合大小（唯一实现，两脚本共用）。
> 反例：旧口径下 `['A1-pair','A1-cross']` 被当成「两路互相印证」→ 跳过独立复核，
> 恰好抵消 v3.4.2 引入这套机制的目的（233378：56% 条目只有一路发现）。

> **这一节治的是「B 看起来在把关、其实只有一路来源」**。2026-09-27 案号 233378 实测：45 条交付问题中
> **25 条（56%）只有一路 agent 发现**；B 的「回原文核证」趟只覆盖了 B 自己想核的 **4 条、驳回 0 条**——
> 即 B 的职责实际落在「去重合并 + 评级统一」，**不是逐条独立验证**。
> 把这 25 条单源条目交给一个**不看原判理由**的独立复核员重判后：**维持 6 / 降级 11 / 建议不改 5，
> 无一条维持原 B 级**。原判的三类偏差：①把风格偏好当缺陷、断言强度失控（「不知所云」「句子不通」）；
> ②把**源自原文**的表述当译文缺陷；③引用的中文与实际译文不符（原描述写「权 3、权 4、权 10 作
> 『根据……变更』」，实测权 4 作「基于……**来**变更」）。
> ⚠️ 客户拿到的清单若把可改可不改的风格润色标成 B 级，代价是**代理人会去改不该改的地方**，
> 而改权利要求书的措辞是有保护范围风险的。

**执行（Step 5 报告生成后、交付前）：**

```
1. 识别单源条目并生成送审包（不判断、只打包）
RUN: python3 scripts/flag_single_source.py \
    --merged workspace/{案号}/merged_issues.json \
    --extra-issues workspace/{案号}/agentC_spec_issues.json \
    --src-spec workspace/{案号}/原文_spec.txt --trans-spec workspace/{案号}/译文_spec.txt \
    --src-claims workspace/{案号}/原文_claims.txt --trans-claims workspace/{案号}/译文_claims.txt \
    -o workspace/{案号}
# 产出 _verify_single_source.json（统计）、_verify_bundle_{B,C}.md、_verify_bundle_claims.md、_verify_index.json

2. 派独立复核 agent（每包一个；只给送审包，不给其他 agent 的输出）
   · 要求 verdict ∈ {成立, 降级, 撤销}、逐字依据、最小修改建议
   · 强制两栏自证：quote_check（原判引用的中文是否逐字存在于译文）+ src_check（原文是否支持该主张）
   · 权项包另加 scope_risk（按原建议改是否影响保护范围）
   · 提示词必须写「你的价值在于抓出不成立的条目」，否则复核员倾向全盘维持

3. 回填结论并在交付物中显式分档（**不得把单源与多路混在一张表里按级别平铺**）
   RUN: python3 scripts/apply_single_source_review.py \
       --issues workspace/{案号}/_final_issues_all.json \
       --index  workspace/{案号}/_verify_index.json \
       --review A=workspace/{案号}/_review_A.json \
       --review B=workspace/{案号}/_review_B.json \
       --review C=workspace/{案号}/_review_C.json \
       --review claims=workspace/{案号}/_review_claims.json \
       --review original=workspace/{案号}/_review_original.json \
       [--patch workspace/{案号}/_post_review_patch.json] \
       -o workspace/{案号}
   # 产出 _final_issues_reviewed.json（含 tier / level_original / dup_of / review_* 字段）
   #      + _review_apply_stats.json（分档统计）
   · 报告「执行摘要」须写：N 条中 X 条多路确认 / Y 条单源；单源里维持 a / 降级 b / 撤销 c
   · 修改清单分档（**v4.5.5 起为六栏**，不再用「必须改／建议改」）：**先过「路权重与展示门槛」（见下一节 v3.4.3）**，
     再由 `rank_issues.py` 按「确信度 × 影响」落到六栏——
     **高影响·高确信 / 高影响·中确信 / 高影响·低确信 / 低影响 / 已否定（不成立）/ 原文待确认**。
     原文类（原文缺陷/笔误/矛盾/结构缺陷）单列最末，动作是「向客户确认」而非改译文；
     已被 B 判译文无误的进「已否定」栏，不再占用正文。**「单语提示」默认不列**（见 v3.4.8）
   · **交付分类以复核后级别为准**，原判级别在正文注明（如「原判 B 级 → 经独立复核降为 C 级」）
   · 报告须写明 B 阶段的实际边界（驳回数、回原文核证的条数），不得让读者以为每条都过了二道审
   · **两条硬口径（v3.6.0 新增，均为实证教训）**：
     (a) **送审包必须覆盖全部单源条目** —— 此前只出 B/C 两档说明书包，
         案号 233623 实测 69 条单源中 **11 条从未进包**（7 条 A 级译文问题 + 4 条原文类），
         而 A 级正是代理人会直接执行的档位；现 `flag_single_source.py` 按 A/B/C + claims + original **五包全覆盖**（另有可选的 `rejected` 驳回复核包，见「驳回审计与驳回复核」节），
         `apply_single_source_review.py` 会打印「已复核 X / 未复核 Y」，**Y 必须为 0 才可交付**。
     (b) **`★[译文无对应段]` 不等于漏译** —— 它是重建段对齐文本的产物。案号 233623 的 4 处 ★ 中
         3 处（【0151】【0222】【0226】）回原始译文文件逐字核查后确认译文已有对应文字，
         其中【0222】的免责声明在译文中出现两次、与原文两处一一对应。
         **凡以 ★ 为依据的「漏译」条目，必须回 `译文_full.txt` / 原 docx 复核后才可定级。**
     (c) **重复登记须归并** —— 同一处缺陷常被多路分别报出且 `merge_issues.py` 因引用片段差异
         （相似度 <0.9）未归并；`apply_single_source_review.py` 按（scope, 位置, 类型粗类）
         自动标记 `dup_of` 并保留信息量最大的正条，避免清单虚增（233623：16 条重复 / 84 条）。
```

**不做什么**：单源 ≠ 有问题，**不得仅因单源就删除条目**；也不得把复核结论直接当定论——风格类判断
本身有口径差异，复核的价值是把「必须改」与「可改可不改」分开，不是替代理人拍板。

---

#### 🔴 路权重与展示门槛（v3.4.3 新增，Step 5 报告生成时必做）

> **这一节治的是「各来源等权、把提示级噪声和证据级问题平铺在同一张表里」**。2026-09-27 案号 233378
> 实测（同一案内自校准，不需要跨案经验值）：
>
> | 路 | 参与条数 | 其中最终达 A/B 级 | 命中率 |
> |----|:--:|:--:|:--:|
> | A1 全文盲审 | 22 | 12 | **55%** |
> | A2 briefing 聚焦 | 20 | 11 | **55%** |
> | C 抽样审计／术语注记 | 3 | 1 | 33%（样本过小） |
> | M 单语通读 | 31 | 8 | **26%** |
>
> 更关键的是**单路单独发现**时的结局：M 单独 18 条、A1 单独 3 条、A2 单独 2 条、C 单独 2 条——
> **四类单独发现最终全部落在 C 级，无一条达到 A/B**。也就是说「≥2 路确认」在实测中才是 A/B 级的
> 必要条件；而 M **单独**发现的那一批，类型几乎全是「中文语体偏好」与「格式」。把这些条目按 B 级
> 平铺进主表，代价是**代理人花时间去改不影响技术方案、也不影响保护范围的措辞**，还会稀释真正的 A/B 级项。
> ⚠️ 但这**不等于 M 没用**：M 是**唯一**覆盖中文可读性的路（现有 9 个预扫描脚本均不查中文语体，
> 见 Step 6 的 `script_missed_types`）。所以处置是**降级展示，不是删除**。

**路权重（`ROUTE_WEIGHT`）：**

| 路 | 角色 | 权重 | 含义 |
|----|------|:--:|------|
| A1 / A2 | **证据级** | 2.0 | 双语对照、逐句核原文；发现即视为有证据支撑 |
| C（抽样审计／术语注记） | **校验级** | 1.5 | 反向抽检或术语回写；发现即可立案 |
| M（单语通读） | **提示级** | 1.0 | 只读译文，**结构上无法判断是否原文如此**；属提示而非证据 |

**执行（Step 5 报告生成时）：**

```
1. 算权重并打展示门槛（不改级别、不删条目）
RUN: python3 scripts/route_weight.py \
    --issues workspace/{案号}/_final_issues_all.json \
    [--verify workspace/{案号}/_verify_final.json] \
    -o workspace/{案号}
# 产出 _route_weight.json（per-route 命中率 + 门槛清单）
#      _final_issues_weighted.json（带 route_class / weight 的 issues，报告生成器读这份）
# stdout 直接给出 markdown 统计表，可粘进报告「执行摘要」

2. 按 route_class 落交付形态
   · main         → 进正文（说明书/权利要求清单、修改清单前几档）
   · mono_hint    → 另立「附录·单语提示」：不展开原文/译文、不给强制建议，每条压一行
   · mono_dropped → 不展示，只在统计里写明条数与位置留档

3. 报告口径（四个数必须写全，不得只报一个总数）
   各路共报 X 条 → 正文 N 条 / 提示级 m 条（默认不列） / 不展示 k 条

4. HTML 只渲染正文，用 --note 在报告头写明口径
RUN: python3 scripts/generate_html_report.py workspace/{案号}/_review_data.json \
    --case-no {案号} \
    -o workspace/{案号}/{案号}-report.html
```

**展示门槛（交付形态硬约束）：**

```
route_class == "main"         → 进正文
  = A1/A2 参与（证据级） 或 C 单独发现（校验级）
route_class == "mono_hint"    → **默认不渲染**（原「附录·单语提示」）；加 ?mono=1 可查看
  = 仅 M 一路发现，且 A1/A2/C 均未报；且独立复核未判「建议不改」
route_class == "mono_dropped" → **完全不展示**，仅在统计中计数
  = 仅 M 一路发现，且独立复核判「撤销 / 建议不改」
```

1. **仅 M 单独发现的条目不得进正文主表**，且**默认整档不渲染**（v3.4.8，用户 2026-09-29 要求：
   「这个默认不显示：附录 A · 单语提示」）—— 该类条目属**提示级**（只看中文得到的语体/指代/句式观察，
   无原文可证），与「必须改／建议改」并列会稀释重点。需要查看时在地址后加 `?mono=1`（或 `#mono`）：
   那时仍**不展开原文/译文对照、不给强制修改建议**，每条压缩为一行（位置 + 原判级别 + 复核结论 + 摘要）；
2. **其中复核判「建议不改」的直接不展示**，只在统计里写明条数与位置留档；
3. **M 作为辅助路**参与多路确认的条目（`discovered_by` 含 A1/A2/C **且** 含 M）**不受影响**，
   仍按多路条目进正文；
4. 正文只写纳入口径的条数，**同时给出「各路共报 / 正文 / 附录 / 不展示」四个数**，
   不得只报一个总数让读者把展示口径当成问题总量；
5. **HTML 报告只渲染正文条目**（`route_class == "main"`），并在报告头用 `--note` 写明口径
   （v3.4.8 起实现与这条口径一致：此前把「附录·单语提示」也渲染了）：
   ```
   RUN: python3 scripts/generate_html_report.py workspace/{案号}/_review_data.json \
       --case-no {案号} \
       -o workspace/{案号}/{案号}-report.html
   ```
   （md 与 HTML 必须取自同一份 `_final_issues_all.json`，否则两边计数对不上）

**不做什么**：**不得因某条来自 M 就删除它**（M 是唯一的中文可读性防线，漏检责任在路，不在条目）；
也不得把路权重当成跨案的固定经验值——**权重必须用本案例的实测命中率重新算一遍**（案源、领域、
AI 译稿质量都会变），本案数字仅作方法示例。

---

### Step 6: 自反馈校准（v2.20.0 新增）

> **目的**：把每轮校对的仲裁结果回流，持续优化预扫描规则与 briefing 权重，形成「脚本预扫 → AI 校对 → B 仲裁 → 回流优化脚本」的闭环。
>
> **背景**：`verify_src_text.py` 已能防止 AI 幻觉（src_text 不存在则驳回），但预扫描规则本身长期不变，会漏掉新出现的系统性错误模式。本步骤在报告生成后、交付前自动执行，纯统计、成本极低。

**执行（Step 5 报告生成后）**：

```
1. 统计四类回流信号：
   a. 脚本漏检项：A 检出的 issue 中，type 未出现在任何预扫描脚本输出
      （_pre_scan / _term_count / _structure_risks / _deterministic_checks / _alignment_gaps）里的条目
   b. AI 误报项：被 verify_src_text.py 驳回（src_text 不存在）或被 B 驳回的 issue
   c. 脚本误报项：_structure_risks.csv / _pre_scan.csv / _deterministic_checks.csv 命中，
      但 A 与 B 均确认无问题的条目
   d. 漏检密度（v3.1.0 新增）：C agent 抽样新发现问题数 / 抽样段数，连续记录观察趋势

2. 写入 workspace/{案号}/_calibration.json：
   {
     "case_no": "...",
     "rejected_by_src_verify": N,   # src_text 无法验证（AI 幻觉）
     "rejected_by_bc": N,           # B 仲裁驳回（字段名为历史遗留、沿用不改：旧 _calibration.json 里就是这个键，改名会断档）
     "script_missed_types": {       # 脚本漏检的问题类型 → 计数
       "漏译": 2, "结构错误": 1
     },
     "script_false_positive": {     # 脚本误报的类型 → 计数
       "格助词管辖范围": 3
     },
     "miss_density": 0.125,         # v3.1.0：C 抽样漏检密度（问题/段）
     "coverage_violations": 0,      # v3.1.0：核销违规数（目标恒为 0，>0 说明 A 输出不规范）
     "post_delivery_misses": [      # v3.1.0（P0-2）：交付后人工发现的漏检回流
       {
         "paragraph": 21, "level": "A", "type": "结构错误",
         "layer_missed": "script",   # script | A | B | briefing
         "fixture": "fixtures/231842-1.json",  # 已沉淀金标 fixture 时填
         "note": "段落标记为 low 风险但存在による修饰误译"
       }
     ],
     "notes": "人工复核建议"
   }

3. 复核触发（v3.1.0 收紧：从"累积≥5案"改为两类触发）：
   - 任何 post_delivery_misses 非空 → 该案立即记入金标回归集（references/gold-fixtures/，见其 README）
   - 累积 ≥5 案或 ≥2 案同层漏检（layer_missed 相同）→ 触发定向修复：
     · script 层 → 把该类规则加入 pre_scan.py / detect_structure_risks.py / deterministic_checks.py
     · A 层 → 检查 briefing 权重与任务清单措辞，必要时调高该类风险段落 priority
     · B 层 → 复核驳回标准是否过严
     · briefing 层 → 修 risk_segment_selector.py 的风险标记规则
   - 某预筛规则「脚本误报」率 > 50% → 收紧或删除该规则
   - 某类 issue 反复「AI 误报」→ 强化该类型 src_text 逐字引用纪律，或降低 briefing 中该类权重
   - miss_density 连续 3 案 > 0.5 → 考虑启用 P2 分窗/多遍方案（用 token 换召回）

4. skill 升级后执行金标回归（references/gold-fixtures/README.md 的回归验证流程），
   任何 fixture 检不出 → 本次升级存在 recall 退化，修复后再合入。
   **v3.2.20 起可用 `regression.py` 一键跑 script 层回归**（A/B/briefing 层仍需 LLM）：

   ```bash
   python3 scripts/regression.py \
       --fixtures references/gold-fixtures/fixtures \
       --log references/gold-fixtures/_regression_log.md \
       --version {当前版本}
   ```

   脚本自动遍历 fixtures、对 `layer_missed=script` 跑确定性检测（num_parity / jp_chars）、
   对 A/B/briefing 层标「需 LLM 回归」、对无法片段化的 type 标「需完整上下文」，并追加回归日志。
```

> 🔴 CHECKPOINT · `_calibration.json` 为内部追踪文件，不对外输出、不计入交付报告。

---

---

### Step 7: 收尾与闭合（v3.2.3 新增 —— 交付即闭环）

> **为什么必须有这一步**：Step 1~6 覆盖了「产出」的全过程，却没有覆盖「收尾」。实证（2026-09-15 案号 189734）：本 skill **自身从不创建 todo**（全 skill 目录 grep `TaskCreate` / `TaskUpdate` / `待办` **零命中**），但执行过程中模型为跟踪 pipeline 常会自行建 todo；pipeline 跑完后若不显式勾销，会在任务面板留下 pending 项。收尾是 skill 的显式职责，不得靠临场发挥。
>
> ⚠️ **关于「侧栏在回合结束后仍显示『进行中』/转圈」——已定位到本 skill 的触发条件（2026-09-17 更正）**
>
> 2026-09-15 曾在本块写下「该现象与本 skill 无关」，**该结论已被推翻，请注意**。当时的论证是「agent 侧正确 `end_turn` + DB `sessions.status` 正确 `completed`」，但取证停在了 DB 层——缺陷在更上面一层（客户端 renderer），DB 正确完全无法排除它。
>
> 2026-09-17 源码级取证确认：**本 skill 指示的 `run_in_background: true` 正是该现象的触发器。**
>
> - 全量 skill 库中**只有本 skill** 指示对 Agent 工具使用 `run_in_background: true`（其余专利类 skill 均 0 处）→ 与用户观察「只有运行校对 skill 时才出现、其他 skill 没事」完全吻合。
> - 客户端的后台钥匙 `runningBackgroundIds` **只按 `rawInput.run_in_background === true` 置位、只按 `terminal_update` + `exitStatus` 清除**；Agent 后台任务不产生 `terminal_update` → 钥匙永久泄漏。
> - 泄漏后侧栏映射 `mapConversationInfoToSidebarStatus()` 会把非 `pending`/`failed`/`terminated` 的状态**一律强制为 `working`**，且 `isIdleForConnectionReclaim()` 因 `runningBackgroundIds.size > 0` 直接返回 false → 会话永远到不了 idle。唯一恢复靠 worker 进程退出。
>
> **对策（v3.2.8 已落地）**：全文 5 处 `run_in_background: true` 已改为**前台并行**（同一条消息并发多个前台 Agent 调用，并行性不变）。这是本 skill 侧可做的、也是应当做的修复。
>
> 客户端侧仍建议修：`trackRunningBackground` 不应把 Agent 类后台任务计入终端钥匙集合。完整取证见 `workspace/189734/WB-侧栏进行中-缺陷报告.md` 第九节。

**在最终回复发出之前，必须逐一完成以下四要素（缺一不可）：**

1. **todo 闭环** —— 若本轮执行中创建过任何 todo / Task 项（不论由 skill 还是模型创建），**全部**通过 TaskUpdate 置为 `completed`。禁止留 pending。若本轮未建 todo，本项记为「不适用」。
2. **无悬空调用** —— 不得留下未返回的 agent 或未完成的工具调用。（v3.2.8 起 agent 一律前台并行启动，正常路径下不会存在「后台 agent」；若出现未返回，按 On Failure 对应条目（F6 / F19 / F22 等）记录降级说明后**继续收尾**，**不得静默等待**。）
3. **交付物清点** —— 三份产物均已落盘，且**以修改清单为默认交付主体**：

   | 产物 | 地位 | 说明 |
   |------|------|------|
   | `workspace/{案号}-revisions.html` | **默认交付物** | **三色高亮卡片式**修订清单（原文=蓝／现译=红删除线／改后=绿 + 一句话原因），代理人直接执行的就是这份。**`present_files` 必须把它排在第一位**（首项会被优先打开/聚焦） |
   | `workspace/{案号}-full-review.md` | 附随（按需） | 完整校对报告，供追溯复核过程、依据与审计记录；不主动展开说明 |
   | `workspace/{案号}-report.html` | 可选（同源） | 与 revisions.html 同一份 `_review_data.json`，页内可切「段落对照」视图；仅当用户需要逐段浏览时交付 |
   | `workspace/{案号}-revisions.md` | 可选（`format=text/both`） | 纯文本版修改清单，无颜色；供机器读取或存档 |

   > **为什么默认是修订清单**：专利代理人的动作是「改哪些、改成什么」，一眼看完就该能开工；
   > 完整报告里的执行摘要、复核记录、附录都是**审计依据**，不是执行入口（用户 2026-09-27 明确要求）。
   > **为什么默认是 HTML 而不是 md**：三色把「哪一侧的哪个字要动」直接标出来，且原文列给出
   > 对应日文词句，比 `**加粗**` 标记快得多（用户 2026-09-29 明确要求「默认按这种方式交付」）。
   > 因此**最终回复只点名修订清单路径**，另外两份存在即可、不逐项解释其内容。

4. **显式声明本轮已结束** —— 最终回复中须列出：（a）**修改清单路径（默认交付物）**，另两份仅在用户索取时给出；（b）A/B/C 级问题计数；（c）因 On Failure 降级的环节（若有）；（d）本 skill 未做/跳过的事项（如单 scope 下跳过的交叉一致性脚本）。四小项齐备才算收尾完成。

> 🔴 CHECKPOINT · 四要素（todo 闭环 / 无悬空调用 / 交付物清点 / 显式声明）缺一不可；漏做任一项 = 本轮未收尾，会话将残留未完成状态。

---

## 🏢 OA 翻译校对模式（scope=oa，v3.0.0 新增） → `references/oa-mode.md`（OA 翻译校对模式（scope=oa 时读））

# 原文/译文独立编号（不强行对齐），输出 *_numbered.txt
python3 scripts/oa_numbering.py \
    --src 原文_oa.txt --trans 译文_oa.txt \
    -o workspace/{案号}/
# → 原文_oa_numbered.txt + 译文_oa_numbered.txt
```

**第 1 步：三脚本预扫描（用 numbered 版，`--scope spec` 跑整篇）**

```bash
python3 scripts/pre_scan.py --src workspace/{案号}/原文_oa_numbered.txt \
    --trans workspace/{案号}/译文_oa_numbered.txt \
    --terminology internal_terminology.md \
    --multi references/多译文对照.csv --scope spec \
    -o workspace/{案号}/_pre_scan.csv
python3 scripts/risk_segment_selector.py --src workspace/{案号}/原文_oa_numbered.txt \
    --trans workspace/{案号}/译文_oa_numbered.txt \
    --terminology internal_terminology.md --scope spec \
    -o workspace/{案号}/_risk_segments.json
python3 scripts/count_term_occurrence.py --src workspace/{案号}/原文_oa_numbered.txt \
    --trans workspace/{案号}/译文_oa_numbered.txt \
    --terminology internal_terminology.md --scope spec \
    -o workspace/{案号}/_term_count_mismatch.csv
# v3.1.0：确定性数字检查（数字/日期/案号对账；OA 模式同样适用）
python3 scripts/deterministic_checks.py \
    --src workspace/{案号}/原文_oa_numbered.txt \
    --trans workspace/{案号}/译文_oa_numbered.txt \
    --scope spec -o workspace/{案号}/_deterministic_checks.csv
# v3.2.0：句级对齐缺口检测（中→日/英同样适用，推荐 --terminology）
# v3.2.14：同时产出 workspace/{案号}/_sentence_index_spec.csv（句索引，供 Step 3a.5 句级核销）
python3 scripts/align_sentences.py \
    --src workspace/{案号}/原文_oa_numbered.txt \
    --trans workspace/{案号}/译文_oa_numbered.txt \
    --scope spec --terminology internal_terminology.md \
    -o workspace/{案号}/_alignment_gaps.csv
# detect_structure_risks.py 跳过：13 类结构错误规则针对日→中方向，OA 原文为中文不适用

# briefing 只生成一次
python3 scripts/generate_briefing.py \
    --pre-scan workspace/{案号}/_pre_scan.csv \
    --term-count workspace/{案号}/_term_count_mismatch.csv \
    --risk-segments workspace/{案号}/_risk_segments.json \
    --src-spec workspace/{案号}/原文_oa_numbered.txt \
    --trans-spec workspace/{案号}/译文_oa_numbered.txt \
    --output-name _briefing_oa.md -o workspace/{案号}/
```

> ⚠️ 预扫描脚本的正则以【段落号】/日文句式为对象设计，对中文 OA 原文可能产生假阳性（如句式一致性误报）。处理方式：A/B 对预扫描项逐条核实后驳回假阳性，**不因可能假阳性而跳过预扫描**。
> ⚠️ 原文/译文段数不一致属正常（两种语言分段习惯不同），脚本按各自段号独立运行。

### OA-3: A agent 任务清单（A1_oa 读全文 / A2_oa 读 briefing）

上下文：A1_oa = 原文_oa_numbered.txt + 译文_oa_numbered.txt + {术语表} + terminology-ja.md（或 -en.md）；A2_oa = _briefing_oa.md + 同上术语表。

检测项目（OA 专属清单，替代主流程的 spec/claims 清单）：

| # | 检查项 | 判级 |
|:-:|--------|:----:|
| 1 | 漏译 / 错译（以中文标点分句为界逐句对照） | A |
| 2 | **审查术语固定译法**：偏离 terminology-ja.md / -en.md 固定译法 | A |
| 3 | **法条编号转换**：`专利法第X条第Y款` → `特許法第X条第Y項`（编号不变仅术语转换），错转 | A |
| 4 | **数字/日期/案号**：申请号、公开号、日期、页码、段落号错译 | A |
| 5 | **引用完整性**：对比文件引用段落有遗漏 | A |
| 6 | **编号层级**：驳回理由编号、子项编号（1. / （1）/ ①）错乱 | A |
| 7 | **文体**：日文 `である`体，`です・ます` 混入 | B |
| 8 | **长句拆分**：中文长句适度拆分，日文表达自然 | C |
| 9 | 技术术语与本申请译法一致、全文统一 | A/B |
| 10 | 原文缺陷（OA 中文本身笔误/矛盾 → source: original） | — |

**A_oa 同时提取对比文件引用清单**（供 Step OA-C 使用）：D编号、公开号、每处引用的位置（驳回理由编号 + 引用段落号[00XX] / 权利要求号 / 页码）。

**A_oa 句级核销（v3.2.14）**：同主流程——读 `_sentence_index_{scope}.csv` 的 `needs_review=1` 待办清单（OA 模式按 `--scope spec` 产出，见 OA-2），逐条独立判断后填入 `coverage.sentence_review`；未销号将被 `verify_coverage.py` 记为 `sentences_unreviewed`。**A1_oa 的例外规则同 A1_spec**：只读待办清单，不读脚本判定结论。

输出：`workspace/{案号}/agentA1_oa_issues.json`（A1_oa）/ `agentA2_oa_issues.json`（A2_oa）——**v3.2.10 起改用 OA 专用槽位**（不再复用主流程的 spec 槽，避免 OA 输出混入 spec 核销统计）；**scope 字段填 `spec`**、**paragraph 填自动段落号**（numbered 版段号，description 内注明所属驳回理由编号）以兼容 verify_src_text.py 与 build_review_data.py。

### Step OA-C: 对比文件引用一致性核查（核心新增）

> **原理**：OA 中文里审查员引用对比文件的内容（"对比文件1的[00XX]段公开了…"）本身是审查员对对比文件原文的**中文转述**。当对比文件为日文或有日文同族时，译文中这部分引用应**回溯到对比文件日文原文的术语与表述**，而非把审查员的中文再翻译一遍。本步骤做三方一致性核对。

**C1: 引用清单提取**

从 OA 原文提取（A_oa 已完成大部分），每条引用结构：

```
{
  "d_no": "D1",
  "pub_no": "JP2004313234A",            # 对比文件公开号
  "oa_location": "理由1-(1)",            # 引用出现在 OA 的哪一节
  "cited_position": "[0025]、[0026]",    # 引用的对比文件位置
  "cited_text_zh": "公开了…",            # OA 中文引用文字
  "trans_text": "…が開示されている"       # 译文中对应引用
}
```

**C2: 引用清单展示与自动获取（v3.0.0：不阻塞，无需用户确认）**

向用户展示引用清单（信息性汇报，**不暂停等待确认**），随后自动判定获取方式：

```
## 对比文件引用清单（自动获取中） → `references/cited-documents.md`（对比文件引用清单（OA 模式需要取对比文件时读））

## 对比文件引用一致性核查结果 → `references/cited-consistency.md`（对比文件引用一致性核查（OA 模式核查阶段读））

## 问题优先级与来源分类 → `references/priority-rules.md`（问题优先级与来源分类（报告分级时读））

## 输出命名规范

```
workspace/
├── {案号}-revisions.html      # 修订清单（三色高亮卡片式）—— 默认交付物
├── {案号}-full-review.md      # 完整校对结果（含所有问题）
└── {案号}-revisions.md        # 纯文本版修改清单（仅 format=text/both 时）
```

### ⚠️ 实测命名变体与顺序不保证（v3.2.12，扫 21 个真实案例得出）

**1. 文件名存在变体，发现类逻辑必须容忍。** 同一产物在不同运行中出现过下列写法
（多为模型临场改写命令参数所致，非脚本分叉）：

| 产物 | 实测变体 |
|------|---------|
| 术语候选 | `candidates.csv` ／ `_candidates.csv` ／ `_candidates_claims.csv` |
| 预扫描 | `_pre_scan_spec.csv` ／ `_pre_scan_claims.csv`（**单数**）／ `_pre_scan_claims.csv` |
| 术语频次 | `_term_count_mismatch_spec.csv` ／ `_term_count_mismatch_claims.csv` |
| C agent 输出 | `agentC_spec_issues.json` ／ `agent_c_issues.json`（旧名，v3.2.10 前） |
| A agent 输出 | `agentA1_spec_issues.json` ／ `agent1_spec_issues.json`（旧名）／ `agent1b_claims_issues.json`（200238 变体） |

> **硬约束**：任何脚本/步骤**不得硬编码单一文件名**去发现上游产物。
> 统一用「**候选名列表 + 首个存在者**」或 glob `agent*_issues.json`。
> 只在唯一名字上做判断 = 静默跳过（v3.2.11 已因同类问题修过 `_src_verify_oa.json` 一次）。

**2. 阶段落盘顺序不作保证。** 实测 `_src_verify`（⑤）与 `merged`（⑥）在不同案例中顺序互换；
`_cross_consistency`（⑦）出现过 3 种位置（最前／最后／merged 前 5 分钟）。
故：**不要把「某文件已存在」当作「前一阶段已完成」的证据**；需要顺序保证时应显式检查，
而不是依赖目录列表的顺序。

---

## 脚本速查（详细说明见 `references/scripts/<脚本名>.md`）

| Step | 脚本 | 一句话 | 详情 |
|:--:|---|---|---|
| 1 | `extract_candidates_ja.py` | 日文术语候选提取（混合词/附图标记/前缀剥离/译文线索） | `references/scripts/extract_candidates_ja.md` |
| 1 | `extract_candidates_zh.py` | **v4.0.0** 中文术语候选提取（原文=中文方向，产出「中文原文→日文译文」表） | `references/scripts/extract_candidates_zh.md` |
| 1 | `extract_candidates_en.py` | 英文术语候选提取 | `references/scripts/extract_candidates_en.md` |
| 1 | `confirm_terminology.py` | AI 语义确认 → 内部术语表（`.md` 输出供下游脚本） | `references/scripts/confirm_terminology.md` |
| 1.95a | `split_pair_batches.py` | **v4.1.0（新增）** 段对切批：读 `_para_align_{scope}.json`，把每对实体化为 `P0001…` 并写送审批 `_pair_batches/{scope}_pNN.md` | `references/scripts/split_pair_batches.md` |
| 1.95b | `merge_pair_verdicts.py` | **v4.1.0（新增）** 裁决回收：① 缺判墙——索引里每对必须恰被裁决一次，`--require-full` 时 exit 2 并写 `_pair_coverage_{scope}.json` | `references/scripts/merge_pair_verdicts.md` |
| 1.5 | `pre_scan.py` | 句式与冗余预扫描（**v4.4.5 起术语部分已拆出**，本脚本只出 pattern / redundancy） | `references/scripts/pre_scan.md` |
| 1.5b | `check_terms.py` | **v4.4.6** 术语审计统一入口：译法一致性 + 频次对账（一次切分两张表） | `references/scripts/check_terms.md` |
| 0.8 | `rank_issues.py` | **v4.3.8** 「影响 × 确信度」双维排序，**不读 A/B/C**：确信度＝通过流程数之和（A1/A2 1.0、C 0.75、M 0.5、B核证 1.5、逐字原文 0.5、复核成立 1.0 | `references/scripts/rank_issues.md` |
| 0.9 | `audit_rejections.py` | **v4.2.3（新增）** 驳回记录审计与归一：从 `rejected`/`rejected_log`/`dismissed` 等六种历史键名收集驳回，逐条判定**三要素**（位置／依据／类型）是否齐备 | `references/scripts/audit_rejections.md` |
| 1.0 | `langpairs.py` | **v4.2.0（新增）** 语言对注册表 + 检查矩阵（唯一事实来源）：登记 6 个对的能力档与逐项状态（✓正常跑 / △降级跑 / ✗不适用），`--list` / `--pair` / `--json` | `references/scripts/langpairs.md` |
| 1.6 | `risk_segment_selector.py` | **v2.6.0** 风险段落预选 | `references/scripts/risk_segment_selector.md` |
| 1.7 | `count_term_occurrence.py` | **v2.13.0** 术语出现频次对齐检查 | `references/scripts/count_term_occurrence.md` |
| 1.5b | `detect_structure_risks.py` | **v2.20.0** 13 类结构错误中 6 类可规则化类型的召回式预筛 | `references/scripts/detect_structure_risks.md` |
| 1.5c | `deterministic_checks.py` | **v3.1.0** 数字/编号类确定性检查（数字对账/编号家族序列/权利要求引用/段落引用/上下标对账/**成对符号/译文=源文/全半角混用**），P1-2 防漏检 | `references/scripts/deterministic_checks.md` |
| 1.5e | `detect_jp_chars.py` | **v3.2.17** 日文汉字残留检测（「日文新字体→中文简体」字形映射表精确匹配，severity=B 候选），P1-2 防漏检 | `references/scripts/detect_jp_chars.md` |
| 1.5f | `check_antecedent.py` | **v3.2.17** 所述引用基础检查（引用链四步核查法·半机械化：引用图解析 + 引用节点并集 + 「所述X」字面前缀搜索，severity=B 候选），P1-2 防漏检 | `references/scripts/check_antecedent.md` |
| 1.5d | `align_sentences.py` | **v3.3.9** 句级对齐漏译缺口检测：锚点（数字/拉丁/术语/**序数**）+单调 DP 对齐，**有共享锚点者自动核销** | `references/scripts/align_sentences.md` |
| 3a.5 | `verify_coverage.py` | **v3.4.1** coverage 核销校验（v3.4.1：`checked` 范围写法容错——`"1-41 + 摘要"` 这类带中文补注/加号连接的写法不再被解析成空集而误报全段未核销 | `references/scripts/verify_coverage.md` |
| 3a.5 | `verify_src_text.py` | **v3.2.2** src_text / trans_text 真实性验证（逐条在对应原文/译文中定位，防 AI 虚构 | `references/scripts/verify_src_text.md` |
| 3a.6 | `merge_issues.py` | **v3.2.19** B 前置确定性预处理：① M 越界过滤（type 含漏译/错译/误译 → 无原文可证，直接驳回）② 跨 agent 去重（scope+位置+译文引用相似度 ≥0.9 归并，difflib.Sequ… | `references/scripts/merge_issues.md` |
| 6 | `regression.py` | **v3.2.20** 金标回归自动化：遍历 `gold-fixtures/fixtures/*.json`，对 `layer_missed=script` 跑确定性检测（num_parity / jp_chars），对… | `references/scripts/regression.md` |
| 3a.7 | `fill_source_context.py` | **v3.3.10** B 回原文核证的两半（同一文件两种模式，**共用一套定位实现**：直接 `from verify_src_text import verify_src_text`） | `references/scripts/fill_source_context.md` |
| OA-3a.5 | `verify_src_text_oa.py` | **v3.2.11** OA 模式专用（先跑 `oa_numbering.py` 再加段号）：归一化（NFKC + 去【段号】+ 去空白）后做**子串包含**判定——默认脚本按整段相似度判定时，OA 超长段落会把段内子串… | `references/scripts/verify_src_text_oa.md` |
| 2.5 | `sample_clean_paragraphs.py` | **v3.1.0** C agent 抽样选取：从双A无问题段落分层随机抽样（seed 可复现，P1-1 防漏检） | `references/scripts/sample_clean_paragraphs.md` |
| OA-2 | `oa_numbering.py` | **v3.0.0** OA 模式预处理：OA 原文/译文自动分段加【段落号】（下游预扫描脚本依赖段号分割，不编号则空输出） | `references/scripts/oa_numbering.md` |
| 1.8 | `generate_briefing.py` | **v3.2.13** 预扫描结果压缩为 agent briefing（含 .doc 译文自动编号回退） | `references/scripts/generate_briefing.md` |
| 1.9 | `slim_terminology.py` | **v3.2.12** 术语表瘦身（校对阶段视图）：把 `internal_terminology.md` 的「译文线索」摘录（占原表 ~78%、其中 ~65% 跨行重复）替换为**段落号定位**，按段聚合部件术语，输出… | `references/scripts/slim_terminology.md` |
| 1.A | `score_candidates.py` | **v2.12.0** DC-value 术语评分（推荐始终执行） | `references/scripts/score_candidates.md` |
| 1.A | `filter_by_llr.py` | **v2.12.0** LLR 通用词过滤 | `references/scripts/filter_by_llr.md` |
| 1.A | `extract_candidates_llm.py` | **v2.12.0** LLM 并行术语发现 | `references/scripts/extract_candidates_llm.md` |
| 4 | `check_cross_consistency.py` | 说明书 vs 权利要求交叉一致性 | `references/scripts/check_cross_consistency.md` |
| 5 | `build_review_data.py` | **v3.4.7** 生成 HTML 报告数据 | `references/scripts/build_review_data.md` |
| 5 | `generate_html_report.py` | 生成交互式 HTML 报告 | `references/scripts/generate_html_report.md` |
| 5.6 | `route_weight.py` | **v3.4.3（新增）** 各路路权重计算 + 展示门槛标注：按 `discovered_by` 算每路「参与数 / 其中 A/B 级数 / 命中率」（**用本案例实测值，不套用他案经验值**），并给每条 issue … | `references/scripts/route_weight.md` |
| 5.5 | `flag_single_source.py` | **v3.6.0** 单源条目识别 + 独立复核送审包生成：按 `discovered_by` 路数分档（多路 / 单源），输出统计（`_verify_single_source.json`）、**五包全覆盖**的送审包… | `references/scripts/flag_single_source.md` |
| 5.6 | `apply_single_source_review.py` | **v3.6.0（新增）** 复核结论回填 + 交付分档：按 `_verify_index.json` 的 `包名→[issue_id]` **按 id 回填**（不靠 seq，避免序号漂移） | `references/scripts/apply_single_source_review.md` |
| 5.7 | `generate_md_report.py` | **v3.6.0（新增）** `format=text` 的两份 md 产物（`{案号}-full-review.md` / `{案号}-revisions.md`）生成器 | `references/scripts/generate_md_report.md` |
| OA-C | `oa_cited_download.py`（外部） | **v3.0.0** OA 模式专用，位于 `~/.workbuddy/skills/patent-cited-docs-patsnap/scripts/`，下载对比文件本体+日文同族（按量计费 | `references/scripts/oa_cited_download.md` |
| — | `score_collocations.py` | **v2.12.0** PMI 固定搭配识别 | `references/scripts/score_collocations.md` |
| — | `align_terms_labse.py` | **v2.12.0** LaBSE 跨语言术语推荐（模型支持 109 语言，机制与语言无关，可直接用于中↔日，仅文档示例为日→中） | `references/scripts/align_terms_labse.md` |
| — | `generate_terminology.py` | 初始化空术语表模板 | `references/scripts/generate_terminology.md` |
| 防护 | `check_holders.py` | **v4.0.2（新增）** 收尾句柄体检——回答「校对完为什么这个 word 打不开/存不了」 | `references/scripts/check_holders.md` |
| 防护 | `source_guard.py` | **v4.0.1（新增）** 源文件「占用 / 能打开不能保存」体检与处置，见「源文件保护」章节 | `references/scripts/source_guard.md` |
| 读取 | `docx_to_text_subsup.py` | **v3.3.0** docx → 纯文本（保留上下标/角标，全角字母下标归一 + 无 Unicode 字形字母用 `_{x}`/`^{x}` 标记），主流程文档读取入口 | `references/scripts/docx_to_text_subsup.md` |
| 通用 | `claim_mark.py` | **v3.3.0** 权项起始标记的**唯一实现**（无 CLI，供 runner 与各脚本 import） | `references/scripts/claim_mark.md` |
| 维护 | `test_claim_mark.py` | **v3.3.0** `claim_mark.py` 自测（33 例，纯标准库，Python 3.9+ 可跑）：全部标记写法 + 假阳性陷阱（`1.5`/`2个`/`4 位段号`/行内引用）+ 两份清单并存 + 权项区截… | `references/scripts/test_claim_mark.md` |
| 维护 | `test_para_align.py` | **v3.3.2** `para_mark.normalize_pair()` 自测（**v3.3.7 随网页版同步**）：四种对齐结局（`exact`/`by-number`/`by-order`/`none`）+ 段… | `references/scripts/test_para_align.md` |
| 维护 | `probe_align.py` | **v3.3.7（重建并固化）** 报告版面回归闸门（无头浏览器实测，需 `playwright` | `references/scripts/probe_align.md` |
| 维护 | `regress_align.py` | **v3.3.9（新增）** `align_sentences.py` 的回归闸门——四层：**L1 锚点层**（序数归一 `第1`/`第１`/`第一`/`第十一` | `references/scripts/regress_align.md` |
| 维护 | `scripts/_web_layer/test_source_check.py` | **v3.3.10（新增）／v3.4.0（补 [S3b][S3c]）／v3.4.9（夹具改合成件）** **网页层**（`runner.py` + `agents.py`）编排的端到端测试，**不是 skill 脚本的测… | `references/scripts/_scripts__web_layer_test_sourc.md` |
| 维护 | `test_fill_source_context.py` | **v3.3.10（新增）／v3.4.0（补记账与可诊断性）** `fill_source_context.py` 自测（**72 例**，纯标准库、Python 3.9+ 可跑，临时目录自建自清）：**① 上下文提取*… | `references/scripts/test_fill_source_context.md` |
| 维护 | `check_skill_doc.py` | **v3.2.9** SKILL.md 文档层健康检查（不进校对 pipeline，供改 skill 后自检）：① frontmatter 可被 YAML 解析（治 `键: 值` 形态文本写入标量导致的整个 frontm… | `references/scripts/check_skill_doc.md` |

> 参数与调用顺序见对应 Step 章节；本表只解决「用哪个脚本」。

## 文档读取方法 → `references/reading-methods.md`（文档读取方法（doc/docx/pdf 输入时读））

# python-docx 已装在 default venv
PY_DEF=/Users/work/.workbuddy/binaries/python/envs/default/bin/python3

# 转换原始 docx（脚本用 vertAlign 把上下标渲染为 Unicode 字符：m₁/tan⁻¹/1/2⁸/10⁶）
$PY_DEF scripts/docx_to_text_subsup.py document.docx -o /tmp/verify.txt

# 然后 grep 该段落的 Unicode 上下标字符，确认 docx 里是否真的有上下标
grep -n "m₂\|n₁\|tan⁻¹\|1/2⁸\|10⁶" /tmp/verify.txt
# 若 grep 命中 → 上下标实际存在，撤销"未作上下标"的误报
# 若 grep 未命中 → 上下标确实缺失，issue 成立
```

### 用 docx_to_text_subsup.py 读取 doc/docx（保留角标）

```bash
# python-docx 已装在 default venv
PY_DEF=/Users/work/.workbuddy/binaries/python/envs/default/bin/python3

# docx 文件 → 纯文本（保留上下标/角标）
# --halfwidth 把全角段落号【０００１】转半角【0001】，供 pre_scan 的半角正则【(\d+)】识别
$PY_DEF scripts/docx_to_text_subsup.py document.docx -o output.txt --halfwidth

# doc 文件需先转 docx（textutil），再用脚本
textutil -convert docx -output /tmp/document.docx document.doc
$PY_DEF scripts/docx_to_text_subsup.py /tmp/document.docx -o output.txt --halfwidth

# 读取转换后的纯文本
# 直接 Read output.txt
```

### 使用 paddleocr skill 读取扫描件 PDF

> 当 PDF 为扫描件（无文字层）时，使用 PaddleOCR 进行 OCR 识别。参考 `paddleocr` skill。

```bash
# PaddleOCR Python 路径（已安装在独立 venv）
PADDLE_PYTHON=/Users/work/.workbuddy/binaries/python/envs/paddleocr/bin/python3

# 扫描件 PDF → OCR 文本（输出到 .md 文件）
$PADDLE_PYTHON -c "
from paddleocr import PaddleOCR
ocr = PaddleOCR(use_textline_orientation=True, lang='ch')
result = ocr.predict('scanned.pdf')
lines = []
for i, page in enumerate(result):
    lines.append(f'=== Page {i+1} ===')
    texts = page.get('rec_texts', [])
    for t in texts:
        lines.append(t)
    lines.append('')
with open('output.md', 'w') as f:
    f.write('\n'.join(lines))
print(f'Total pages: {len(result)}')
"
```

**PDF 类型判断（电子版 vs 扫描件）**：

```bash
# 先用 markitdown 快速检测是否有文字层
/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown document.pdf 2>&1 | head -5
# 有输出 → 电子 PDF，用 xparse-parse 或 markitdown 提取
# 无输出/乱码 → 扫描件，用 paddleocr OCR
```

### 完整工作流

```
用户上传文件
        ↓
自动检测格式
    ├─ .doc  → textutil 转 .docx → docx_to_text_subsup.py 转 .txt（保留角标）
    ├─ .docx → docx_to_text_subsup.py 转 .txt（保留角标）
    └─ .pdf  → ① 识别专利号（电子版文字层正则 / 扫描件 OCR 首页）
               ② 智慧芽获取权利要求+说明书+摘要（claims + description + bibliography）
               ③ 成功 → 用智慧芽文本；失败/无专利号 → 检测文字层
                   ├─ 有文字层 → xparse-parse 提取
                   └─ 无文字层（扫描件）→ paddleocr OCR
        ↓
读取文本内容
        ↓
验证截断检查（见下方说明）
    ├─ 通过 → Step -1: 文件完整性预检 → 进入 Step 0
    └─ 截断 → 尝试 textutil + pandoc 降级补完
                ↓ 均失败 → 提示用户手动提供 txt
        ↓
Step -1: 文件完整性预检（检查原文/译文是否存在、非空）
        ↓
Step 0: 判断材料范围（文件名初步判断）
    ├─ OA 通知书检出 → scope=oa → 读 `references/oa-mode.md`
    │   （OA-1 术语 → OA-2 编号+预扫描 → OA-C 引用核查准备 →
    │     A1_oa∥A2_oa∥AC → B → 报告含引用核查章节）
    └─ spec/claim/full 路线（下方主流程）
Step 0.1: 选择校对模式（完整 / 快速）← 用户选择
Step 0.2: 内容级 scope 复核（扫描内容中的权利要求书标题行）← 自动升级
Step 1: 术语表初始化
Step 1.5+1.6+1.7: 预扫描八脚本并行（_pre_scan.csv + _term_consistency.csv + _risk_segments.json + _term_count_mismatch.csv
                   + _structure_risks.csv + _deterministic_checks.csv + _alignment_gaps.csv
                   + _jp_chars.csv + _antecedent.csv）
Step 1.8: 生成 briefing（_briefing_spec.md + _briefing_claims.md；deterministic CSV 不进 briefing）
Step 2+3: 统一校对 pipeline
  完整模式（6路→B∥C）: A1_spec(段对分批·v4.1.0) ∥ A2_spec(briefing+确定性候选) ∥ A1_claims(项对分批)
                       ∥ A2_claims(briefing) ∥ M_spec(仅译文·单语通读) ∥ M_claims(仅译文·单语通读)
                       → （A1 合并后各补一遍「跨段汇总」）→ B ∥ C(抽样审计)
  快速模式（2A→B∥C）: A2_spec(briefing) ∥ A2_claims(briefing) → B ∥ C(抽样审计)
                      （v3.2.16：快速模式不启用 M——M 必须读译文全文，与「只读 briefing」的模式定义冲突）
Step 3a.5: src_text 真实性验证 + coverage 核销校验（脚本化）→ _src_verify.json + _coverage_verify.json
Step 3a.6: B 前置确定性预处理（脚本化：M 越界过滤 + 跨 agent 去重）→ _dedup_issues.json
Round 2: B 交叉仲裁（含核销违规质询 + 确定性候选覆盖度校验）∥ Round 2.5: C agent 抽样审计（漏检密度估计）
Step 3a.7: B 回原文核证（脚本补原文 → B 第二趟 → 脚本核对引用；只多 1 次往返，见下）
Step 4: 交叉一致性检查（脚本化）
Step 5: 生成报告（含`references/sampling-audit.md`章节；脚本化生成 _review_data.json）
Step 6: 自反馈校准（含 post_delivery_misses 漏检回流 → 金标回归集 references/gold-fixtures/）
```

### 验证截断检查

⚠️ **文档转换可能存在静默截断问题**：
当 .doc 文件中包含复杂表格、嵌入 OLE 对象、修订标记、表单域等内容时，**可能在中途静默停止处理**，不报错，但输出文件仅包含前半部分内容（通常 ~200 行左右）。

**检查方法（转换后自动执行）**：

```
# 方案A：检查最后一段是否完整结束于某个段落标记
# 专利说明书通常以「【符号说明】」或「【図面の簡単な説明】」类段落结尾
tail -5 output.txt
# ✅ 正常情况：最后一行是完整的段落（如【図面の簡単な説明】或编号段落）
# ❌ 截断情况：最后一行是句子中断（如"前記構成によ"无标点结束）

# 方案B：检查总段落数是否明显偏少（对比同类专利文档）
wc -l output.txt
# ✅ 正常：通常 500+ 行（含空行）
# ❌ 截断：约 200 行左右

# 方案C：检查是否包含关键后段标志（说明书常见结尾标记）
tail output.txt | grep -q '【符号説明\|【図面\|【産業上の利用'
# ✅ 正常：找到说明书结尾标志
# ❌ 截断：文件提前终止，未包含后段标志
```

**检测到截断后的降级策略**：
1. 尝试 `pandoc document.docx -o output.md`（如已安装）
2. 尝试 `textutil -convert txt document.doc -stdout > output.txt`（纯文本降级）
3. PDF 扫描件截断：重新用 paddleocr 分页 OCR，检查每页识别结果
4. 若均不可用：提示用户手动将文件另存为 .txt 后重试

### 常见问题

| 问题 | 解决方案 |
|------|---------|
| python-docx 未安装（subsup 脚本报错） | `/Users/work/.workbuddy/binaries/python/envs/default/bin/pip install python-docx` |
| markitdown 未安装（仅 PDF 文字层检测/表格结构用） | `/Users/work/.workbuddy/binaries/python/envs/default/bin/pip install 'markitdown[all]'` |
| 转换后截断（输出约200行） | 验证截断检查 → 尝试 pandoc 或 textutil 降级 |
| .doc 格式不支持 | 先 `textutil -convert docx` 转 .docx，再用 `docx_to_text_subsup.py` |
| 编码问题 | 脚本自动处理 UTF-8，无需手动指定 |
| 日文 docx 段落号是全角数字 | 全角段落号【０００１】无法被 `pre_scan.py` 的半角正则 `【(\d+)】` 识别 → 用 `docx_to_text_subsup.py --halfwidth` 把全角数字/字母（0xFF10-0xFF19、0xFF21-0xFF5A、0xFF41-0xFF5A）转为半角（保留全角标点与全角空格） |
| 原文权利要求标题非「特許請求の範囲」 | 部分日文稿标题写作「請求の範囲」或「権利請求の範囲」，`split_spec_claims` 只匹配「特許請求の範囲/权利要求书/權利要求書」→ 预处理时把独立标题行规范化为「特許請求の範囲」（译文同理去空格后规范化「权利要求书」） |
| **scope=claim 运行时四个预扫描脚本报「未能从输入解析出任何段落/权利要求单元」（exit 2）** | **v3.2.15**：`pre_scan` / `risk_segment_selector` / `count_term_occurrence` / `detect_structure_risks` 均先调 `split_spec_claims()`，而该函数**只认独立标题行**「特許請求の範囲 / 权利要求书 / 權利要求書」。claim-only 案件从全文拆出的 `原文_claims.txt` / `译文_claims.txt`（仅有【請求項N】或「N、」编号行）**天然没有该标题行** → claims 侧被解析为空 → v3.2.13 的守卫直接 exit 2（表现为报错而非静默）。**处理**：拆出 claims 文件后立即为两侧各补一行独立标题（日文侧「特許請求の範囲」、中文侧「权利要求书」），另存为 `原文_claims_scan.txt` / `译文_claims_scan.txt` 供脚本消费；**逐字原文件（`原文_claims.txt`）保持不变**，继续供 A agent 引用与 `verify_src_text.py` 校验（2026-09-17 案号 176513 实证） |
| **预扫描术语频次出现「原文 N 次 / 译文 0 次」的成片假阳性** | **v3.2.15**：`count_term_occurrence.py` / `pre_scan.py` 按**字面连续串**在译文中检索术语。若内部术语表的「译文」列写入了**含省略号的不连续词条**（如「暂时…连接」「以…成为共用的方式连接」），译文中该术语虽已正确译出（「暂时与交流电源装置和负载箱连接」），却因串不连续而必然落空 → 成片假阳性交 A2/B 额外核销。**建表纪律**：术语表「译文」列**必须写译文中的连续字符串**（可拆为两条连续子串，或改标为「句式」而不入术语表）；句式类条目（「〜つつ」「〜たうえで」「〜状態において」）不得以省略号形态入表（2026-09-17 案号 176513 实证，5 组假阳性） |
| markitdown 丢失上下标格式 | markitdown 转纯文本会把 docx 的上下标压平成普通字符（m₁→m1、tan⁻¹→tan-1、1/2⁸→1/28、10⁶→106），角标信息从源头丢失、A agent 无法发现角标问题（原文 mm² 与译文 mm2 都被压平后看似一致）。**处理（v2.20.2）**：docx 一律改用 `scripts/docx_to_text_subsup.py` 转换纯文本（从源头保留角标），markitdown 不再用于正文校对转换 |
| 需要编辑内容 | 解包 XML 后编辑 |
| 扫描件 PDF 无法提取文字 | 使用 paddleocr skill 进行 OCR 识别 |
| PDF 智慧芽获取不到（查无此号 / 未收录 / 无权限） | 回退电子版 `xparse-parse` 提取或扫描件 `paddleocr` OCR（见「PDF 优先智慧芽获取」第 3 步） |
| paddleocr 未安装 | 参考 paddleocr skill 安装到独立 venv |
| PDF 类型不确定（电子版/扫描件） | 先用 markitdown 检测文字层，无输出则走 paddleocr |
| OA 预扫描输出全空（OA 模式） | OA 文本无【00XX】段落号 → 先跑 `scripts/oa_numbering.py` 编号再预扫描（见 OA-2 第 0 步） |
| OA 通知书是扫描件 PDF | OCR 后保存 txt 再进流程（paddleocr）；OCR 质量差的引用段落须在 AC 核对时标注"OCR 存疑" |

---

## On Failure（异常处理）→ `references/troubleshooting.md`（命令失败时读）

## Examples → `references/examples.md`（需要样例时读）

## 性能实测与优化边界 → `references/performance.md`（评估耗时时读）

## Skill 边界

| Skill | 职责范围 |
|-------|----------|
| `patent-proofreading` | 专利译文综合校对（术语+说明书+权利要求+交叉一致性） |
| `patent-formal-review` | 申请文件形式审查 |
| `patent-office-action` | 审查意见答复 |
| `patent-writing` | 交底书/说明书撰写 |
| `patent-docx-formatter` | 新申请 docx 格式套用 |

---

## 版本历史 → `references/changelog.md`（变更记录，执行时不必读）

> **结构化「改后」修订（Method B）**：每条成立且非原文缺陷的问题，优先在 JSON 中输出 `replacements: [{"old":"现译中的精确唯一原片段","new":"替换后片段"}]`；仅整句句式重组才输出完整无省略号的 `after_text`。脚本 `fill_revisions.py` / `build_review_data.py` 会做确定性校验并在报告中优先渲染。

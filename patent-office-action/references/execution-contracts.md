# 2.7 执行契约

本文件与 SKILL.md、legal-boundaries.md 定义当前流程。旧版本命令、核销规则和例子若不一致，以当前契约为准。脚本是辅助核对，不证明法律结论正确。

## 环境与目录

选择当前环境已有的 Python 3.9+；宿主管理了运行时时优先使用其绝对路径。不硬编码其他用户目录。`PY` 表示已核实的解释器绝对路径，`SKILL_ROOT` 表示实际技能根目录，`CASE_DIR` 表示本案工作目录；执行前设为真实路径，不能原样运行占位值。

每案使用独立目录：`sources/` 保存确认身份的原文；`derived/` 保存OCR、片段和核销结果；`output/` 保存草稿及报告。来源表记录文档ID、实际文件名、版本、取得来源、公开日、SHA-256、读取范围与缺失项。未公开资料只在获准范围内处理。

离线脚本仅用Python标准库。下载脚本另外需要 `requests`；只在宿主允许的隔离环境安装，不全局安装。已安装PDF/Office能力优先按宿主路由使用，未发现能力先说明缺项，不假设某个外部skill或命令存在。

## 引用清单：推荐路径

显式JSON数组，每条绑定精确文件名（或不含扩展名的完整stem）：

```json
[
  {
    "doc": "D1_CN123456789A_说明书.md",
    "para": "0023",
    "quote": "传感器检测容器位置",
    "claim": "权利要求1",
    "location": "答复稿第2节"
  }
]
```

以上仅为合成格式示例，不是真实证据。`doc/para/quote` 是脚本核验字段，附加字段用于人工追踪。摘录必须连续且完整；需省略时拆成多条真实短摘录，不在摘录内用省略号冒充原文。

```bash
"$PY" "$SKILL_ROOT/scripts/verify_citations.py" "$CASE_DIR/derived/citations.json" --src "$CASE_DIR/sources/D1_CN123456789A_说明书.md" --out "$CASE_DIR/output/citations_verify.json"
```

- 只核验指定原文的指定段落；错文档、错段号、前缀相同但后半虚构都不通过。
- 段号必须位于原文真实行首（支持常用中日括号及Markdown前缀）。正文交叉引用不算新段。段号重号需先核对原文件，不悄悄选第一段。
- `--src` 是显式来源白名单，调用者要检查身份，不把草稿或分析稿列作原文。`--src-dir` 按文件名筛选仅为辅助，文件名不是真实性证明。
- `--scan` 是辅助识别：须有明确文件标识或唯一指定源；不能识别或存在歧义时改用显式JSON，不在所有文件中“找得到就算对”。
  中文意见陈述书惯例写「对比文件1」而非「D1」，脚本会把该形态规范化为 `D1`，因此源文件未按 `D1_` 前缀命名时须用 `--alias` 把编号接到实际公开号：

```bash
# 对比文件1/2 落盘为 CN1466709A_说明书.md / CN110455799A_说明书.md 时的扫描核验
"$PY" "$SKILL_ROOT/scripts/verify_citations.py" --scan "$CASE_DIR/derived/答复稿.md" \
    --src-dir "$CASE_DIR/sources" \
    --alias D1=CN1466709A --alias D2=CN110455799A \
    --default-doc CN117098987A_说明书 \
    --out "$CASE_DIR/output/citations_verify.json"
```

  `--alias` 生效范围仅限该标识：同一公开号下并存「说明书/权利要求」时，脚本用该引用的段号在场性自动收窄；段号在两份文件里都存在则仍判歧义。正文里裸写的公开号保持原契约（歧义即拒绝）。
  `--default-doc` 只在正文未写任何文档标识时兜底，使用情况记入报告 `summary.default_doc_used_for`——必须回报用户或自查该列表是否为空，不能当作已自动归属。正文已写标识时该参数不越权顶替。

- 图号、页码、栏行号、无段号文献目前不由此脚本自动证明。人工核对并记录实际定位；不要为了运行脚本伪造段号。
- 返回0为文本核验全部通过，1为存在缺陷或漏解析，2为输入/格式错误。未执行不能写“通过”。

## 权利要求片段及核销

```bash
"$PY" "$SKILL_ROOT/scripts/split_claims.py" "$CASE_DIR/sources/current_claims.md" --outdir "$CASE_DIR/derived"
"$PY" "$SKILL_ROOT/scripts/split_claims.py" "$CASE_DIR/sources/current_claims.md" --check "$CASE_DIR/derived/feature_coverage.json" --outdir "$CASE_DIR/derived"
```

核销文件不再接受复制几句原文的分析稿，改为：

```json
[
  {"id": "C1-F1", "status": "mapped", "reason": "已逐限定与D1比较", "location": "特征对比表第1行"},
  {"id": "C1-F2", "status": "excluded", "reason": "拟删除，尚待代理人确认", "location": "待决事项2"}
]
```

`mapped` 必须有理由和定位。`excluded` 只是记录例外，仍返回未核销，不能自动免除比较。必须人工确认例外、修正目标范围并重新生成相应记录；不能只改状态消除错误。重复、未知ID、缺理由会报错。脚本检测括号不平衡、权项重号/倒序及部分非法引用，异常时回原文校对。

独从权识别是启发式，`unknown` 必须人工判断；脚本不自动展开全部继承特征，也不完整理解英文权利要求或复杂引用形式。机械片段可人工细分，保留父ID核销和语义子项表。结构核销通过不等于对比正确。

## 相关段落扫描

```bash
"$PY" "$SKILL_ROOT/scripts/scan_relevant_paras.py" "$CASE_DIR/sources/D1_CN123456789A_说明书.md" --keywords "传感器,检测,温度" --outdir "$CASE_DIR/derived"
"$PY" "$SKILL_ROOT/scripts/scan_relevant_paras.py" "$CASE_DIR/sources/D1_CN123456789A_说明书.md" --keywords "传感器,检测,温度" --check "$CASE_DIR/derived/paragraph_coverage.json" --outdir "$CASE_DIR/derived"
```

```json
[
  {"doc": "D1_CN123456789A_说明书.md", "para": "0023", "status": "cited", "reason": "用于传感器结构对比", "location": "证据表E3"},
  {"doc": "D1_CN123456789A_说明书.md", "para": "0045", "status": "irrelevant", "reason": "该段只讨论包装，不涉及争议检测机构", "location": "阅读记录第5项"}
]
```

文档身份、段号、状态、理由和定位都须正确。仅出现相同段号不算处理。无段号时的 `L` 编号只是临时分段ID，不能作为原文段号引用。零命中不证明无相关技术，也不豁免通读。两个核销脚本：0=本次结构检查通过；1=未覆盖；2=输入错误。

`--check` 的命中集合按**本次** `--keywords` 重算，因此核销文件必须来自同一次关键词扫描：换关键词后旧核销文件会因"未命中本次扫描结果"整体报错，该报错不代表段号写错。核销条目数也须与本次命中数一致（只覆盖命中段落，未命中的段落不进核销文件，另在阅读记录中说明通读范围）。

## 双源diff与版本确认

```bash
"$PY" "$SKILL_ROOT/scripts/diff_claims.py" "$CASE_DIR/sources/published_claims.md" "$CASE_DIR/sources/current_claims.md" --out "$CASE_DIR/derived/claims_diff.json"
```

0只表示严格比较下相同，1表示差异或非严格模式，2表示输入错误。归一化空白/全角不是逐字节一致。`--ratio` 降低阈值不能获得严格通过。标题外观、文件名、相似度都不能代替当前权要版本确认。

已确认的公开稿→修改稿差异记录为正常修订，并另核修改依据；来源未知或声称同版却不一致时暂停成稿。该脚本不认定修改是否合法。

## 全文调取（智慧芽优先，强制主路径）

**处理具体OA时，本节是进入特征对比的前置步骤，不是可选工具**：本案申请与全部被引文献（D1/D2/D3…）的说明书＋权利要求，必须先用 OA 所载公开号经本脚本取回带 `[00xx]` 段号的电子全文（理由与失败分流见 `file-processing.md` 第六节）。**不问用户"是否授权调取"、不先做能力探测、不以"用户已提供PDF"为由跳过**。

凭据优先从环境变量 `PATSNAP_API_KEY` 读取；未设置或空白时，读取本skill根目录 `config.json` 的字符串字段 `api_key`。v2.7.1按用户明确授权在私用ZIP内携带原明文配置，仅供用户本人使用。不要将此包公开或转发，不在命令历史、聊天、报告、案卷归档中展示密钥。配置里的 `base_url` 为兼容保留但不参与请求路由，API主机仍固定；不搜索其他skill或历史目录的配置。

```bash
# 每篇被引文献各跑一次，--outdir 一律写本案 derived/
"$PY" "$SKILL_ROOT/scripts/fetch_fulltext_md.py" "CN1466709A" --outdir "$CASE_DIR/derived"
"$PY" "$SKILL_ROOT/scripts/fetch_fulltext_md.py" "CN110455799A" --outdir "$CASE_DIR/derived"
# 本申请：有公开号用公开号，只有申请号时用 --apn
"$PY" "$SKILL_ROOT/scripts/fetch_fulltext_md.py" --apn "202111428627.3" --outdir "$CASE_DIR/derived"
# 同族（需要跨同族审查経過参照时才跑）
"$PY" "$SKILL_ROOT/scripts/fetch_family_fulltext.py" "CN1466709A" --countries "JP" --max-family 5 --outdir "$CASE_DIR/derived"
```

例中号码是占位示例，执行时换成经核对的真实公开号。`--apn` 可代替公开号，不得同时提供两者。PN先解析patent_id；检索失败不退回已知不支持的参数。多结果需要更精确标识，不自动选第一件。

- `--ref` 仅兼容校验参考文件存在，不再自动写其父目录。**本案一律显式 `--outdir "$CASE_DIR/derived"`**。
- 不写 `--outdir` 时默认落到当前工作目录的 `outputs/fulltext_公开号`／`outputs/family_公开号`——**该默认值不符合本案三区目录契约，仅作兜底**，用完要挪到 `derived/` 并登记来源表。
- 固定HTTPS主机，拒绝重定向；缺凭据、认证、HTTP、JSON异常均报告失败，不冒充“专利不存在”。
- 文件存在且内容不同就停止，同内容可复用；无强制覆盖选项。先检查全部计划文件的冲突，但系统故障下不保证多文件原子事务。
- 0=本次所请求文本完整；1=失败；2=部分成功。文字完整不等于附图表格齐全或身份已经人工核实。
- `--max-family` 限同族下载尝试数，默认5，上限20，回退也占配额；非每个国家无限取。
- **退出码 1／2 不等于"该文献无数据"**：先分辨网络、凭据、号码解析三类原因。此类失败要提示重跑，不得直接降级 OCR（分流表见 `file-processing.md` 第六节）。凭据在本机 `config.json` 已配置，无需等待任何授权即可执行。

## 同族映射与测试

```bash
"$PY" "$SKILL_ROOT/scripts/map_paragraphs.py" "$CASE_DIR/sources/cn.md" "$CASE_DIR/sources/jp.md" --outdir "$CASE_DIR/derived"
"$PY" "$SKILL_ROOT/scripts/extract_numbers.py" "$CASE_DIR/derived/oa.md" --json
PYTHONDONTWRITEBYTECODE=1 "$PY" -m unittest discover -s "$SKILL_ROOT/tests" -v
```

映射的 `high` 只是锚点匹配标签，每条均 `requires_semantic_review=true`，不能自动替换引文。号码提取的原始值、含校验位和不含校验位分别保留，格式或两处都未提取时不能称双重验证。对比文件号同时支持紧凑式（JP2015173787A）与日文书写式（「JP 特开 2015-173787A」「JPH 特开平 11-137421A」，按平成/昭和纪年转标准号），转换记录（jp_written_normalized）须人工核对；JPH/JPS 紧凑老编号调取错配时脚本会提示年/号位数歧义，不自动改写。

派生结果可能在工作目录内重写同名报告；为保留旧版本使用新的运行子目录。任何脚本不得写到源文件路径；输出路径必须由调用者核对。全套测试只验证合成输入与离线HTTP替身，不替代真实案卷回归。

## 校验结果属内部记录

脚本退出码、核销与覆盖统计、引用指纹扫描结果、角色B/C复核记录、双采样结论、版本与哈希清单，服务于**自查与可追溯**，不构成交付内容（口径见 SKILL.md 第7.1节）。用户可见交付只呈现：发现了什么争议、怎么改、为什么能克服，以及影响决策的未解决事项与状态标识；用户明确索取时才附内部记录。

未执行时仍须在内部记录中写“未运行”，但不必向用户逐条汇报未执行项——“未运行写未运行”约束的是记录不得作假，不是要求把记录贴出来。同理，脚本返回0只作为内部状态判据，不写入答复稿或交付摘要充当论据。

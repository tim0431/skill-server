---
name: patsnap-search
version: "1.5.0"
description: 智慧芽开放平台专利数据检索工具。通过 REST API 检索全球专利（PatSnap 检索式）、获取著录项/法律状态/权利要求/说明书全文/复审无效/全文附图/海外审查文件、下载PDF、查询同族。当用户要求用智慧芽检索专利、查专利文献、下载专利全文、获取专利著录信息、查同族、查法律状态时使用。基于用户提供的 API Key，仅授权接口可用。
---

# 智慧芽专利检索（PatSnap Search）

## 案件记忆与个人偏好（门户）

> 仅在专利工作门户执行、且可用工具含 `remember` 时适用；本地或其他环境运行时忽略本节。

- 系统提示中的【本案记忆】【个人偏好记忆】是以往任务的沉淀，只作参考；与本次材料或用户本次明示要求冲突时以本次为准，不得当作本次事实直接抄录。
- 任务收尾、输出最终结果前，检查本次是否产生了下列可复用结论；有则每条调用一次 `remember`，没有就不调用：
  - `scope="case"`（本案，同案号的后续任务可见）：本案相关专利号的规范写法与 patent_id 对应、用户确认有效的检索式；
  - `scope="user"`（本人，跨案件生效）：常用字段与输出格式偏好（**不得记录 API key 等凭据**）。
- 每条 ≤300 字，写结论不写过程，开头带案号或对象（下例中尖括号为占位符，须换成真实值），例如：
  `remember("<案号>：对比文件 <原始号> 规范号为 <规范号>，已核对 patent_id", scope="case")`
- 不要记：一次性的中间结果、可从材料直接读到的事实、未经用户确认的推测、密钥或账号等敏感信息；已在【本案记忆】中出现的结论不重复记。
- 返回 `no case id` 表示本任务未填案号：本案级结论改在最终结果中提示用户补填案号，个人偏好仍可用 `scope="user"`；不要反复重试。

## 概述
通过智慧芽开放平台 REST API（`https://connect.zhihuiya.com`）访问全球专利数据库。
鉴权方式：`Authorization: Bearer <API_KEY>`，密钥保存在本技能 `config.json`。

## 何时使用
- 用户要求"用智慧芽检索/查专利/查文献"
- 用户给出专利检索式或关键词，要求查专利
- 用户给出 patent_id 或公开号，要求获取著录项/权利要求/说明书/PDF
- 用户要求查某专利的同族信息

## 可用接口（当前 Key 权限已验证）
| 编号 | 命令 | 接口 | 说明 |
|---|---|---|---|
| P002 | `search` | `/search/patent/query-search-patent/v2` | 专利检索，返回公开号/标题/申请人等 |
| P011 | — | `/basic-patent-data/simple-bibliography` | 简单著录项目（含 IPC/CPC/优先权，**分类号已是拼好的字符串**） |
| P012 | `bibliography` | `/basic-patent-data/bibliography` | 著录项 |
| P013 | `legal-status` | `/basic-patent-data/legal-status` | 法律状态（简单/详细/事件） |
| P014 | `family` | `/basic-patent-data/patent-family` | 同族（simple/inpadoc/patsnap） |
| P018 | `claims` | `/basic-patent-data/claim-data` | 权利要求 |
| P019 | `description` | `/basic-patent-data/description-data` | 说明书全文 |
| P020 | `pdf` | `/basic-patent-data/pdf-data` | PDF 全文下载 |
| P027 | `reexamination` | `/advanced-patent-data/re-examination-and-invalidation` | 复审无效（中国） |
| P042 | `fulltext-image` | `/basic-patent-data/fulltext-image` | 全文附图（路径有效期9小时） |
| P048 | `overseas-docs` | `/advanced-patent-data/overseas-patent-documents` | 海外专利审查文件（不含中国） |
| P008 | `semantic` | `/search/patent/semantic-search-patent/v2` | 语义检索相似专利（按相似度降序，最多1000条） |

✅ P008 语义检索 2026-09-07 实测**已开通可用**（此前 67200004 无权限记录作废）。
**关键**：必填参数是 `text`（一段技术描述，建议 ≥200 字），不是 `query_text`——用错参数名会返回 `68300004 请求参数异常`，易被误判为无权限。
可选过滤：`relevancy`（如 `50%`）、`apd_from/apd_to`、`pbd_from/pbd_to`（无效检索截止约束）、`country`（如 `["CNA","CNB"]`）、`field/order`（RELEVANCY/APD/PBD 排序）。

✅ **P011 简单著录项目 2026-09-22 实测已开通可用**（此前「simple-bibliography 无权限」记录作废）。
路径 `/basic-patent-data/simple-bibliography`，**GET**，支持 `patent_id` 逗号分隔批量（上限同样 100 个）。
- 结构差异（易踩坑）：P011 的 `classification_data.classification_ipcr` 是
  `{"main": "H02M3/158", "further": ["H02M3/07", ...]}` —— **值是拼好的字符串**；
  P012 则是 `{"main_classification": {section,class,sub_class,main_group,sub_group}, ...}` —— **值是要手工拼的字典**。
  两条路径都要兼容，漏了 P011 那种会得到空列表。
- **同批 100 个 patent_id 实测：P011 与 P012 的 IPC 列表 100/100 一致、CPC 100/100 一致**（连顺序相同）。
- 因此**取 IPC/CPC/优先权/申请日一律优先用 P011**（0.02 元/条），比 P012（0.05 元/条）省 60%。
  仅当需要 P012 独有字段（代理人/代理机构/审查员/分案/继续申请/UPC/日本FI·F-term）时才用 P012。

## 官方计价（源自用户 2026-09-22 提供的《API接口服务数据清单》）
| 接口 | 单价 | 接口 | 单价 |
|---|---|---|---|
| P002 检索式检索专利 | **0.20 元/次** | P012 著录项目 | **0.05 元/条** |
| P001 检索式统计专利量 | 0.20 元/次 | P011 简单著录项目 | **0.02 元/条** |
| P008 语义检索 | 0.50 元/次 | P018 权利要求 / P019 说明书 / P013 法律状态 / P014 同族 | 0.05 元/条 |
| P060 单图检索 | 0.50 元/次 | P041 简单法律状态 | 0.02 元/条 |
| P061 多图检索 | 1 元/次 | P069 按申请号检索 | 0.01 元/次 |
| P020 PDF 全文 | 0.20 元/条 | P048 海外审查文件 / P063 智能附图 | 1 元 |
- 批量接口（P011/P012/P013/P014）**按成功条数多次扣费**，不是按调用次数。
- ⚠️ 未在任何文档中记录的只有「积分余额查询」——无公开 API，只能登录
  `open.zhihuiya.com/dashboard` 看。

## 批量调用三个静默丢数的坑（2026-09-22 全库实战踩到，务必遵守）
1. **限流会被当成「命中 0 条」**：收到 `67200002` 若不判 error_code，
   `data.results` 为空、`total=0`，很容易被当成「这批真的没数据」而归档。
   实测因此**静默丢掉 3 批共 1,500 件**。必须按 `error_code` 判重试，且 `total==0` 一律视为无效强制重跑。
2. **单批命中数 > `limit`(1000) 会静默截断**：500 个申请号约命中 800 条尚安全，
   但命中数随号码数增长；超出时应把批次对半拆开重跑，不能直接取前 1000 条。
3. **`APN:` 批量检索会返回模糊匹配噪声**：把 147 个「查无数据」的申请号提交检索，
   返回 34 条命中，**没有一条与输入对应**（全是部分匹配的无关专利）。
   → 结果必须按目标申请号白名单回筛，**绝不能相信 `total_search_result_count`**。
   → 另：某申请号「查不到」时不要立刻判定智慧芽无覆盖，先按主体单独回查一次再下结论。

## 执行方式
```bash
PY=/Users/work/.workbuddy/binaries/python/envs/default/bin/python
SK=/Users/work/.workbuddy/skills/patsnap-search/scripts/patsnap.py

# 检索
$PY $SK search "TACD: virtual reality"
$PY $SK search "AN: (Sony OR Panasonic) AND APD: [20200101 TO 20211231]" --offset 20
$PY $SK search "TACD: virtual reality" --limit 50              # 最多1000条
$PY $SK search "TACD: virtual reality" --sort '{"field":"PBDT_YEARMONTHDAY","order":"desc"}'  # 排序

# 语义检索（P008，text 为技术描述段）
$PY $SK semantic "本发明涉及一种在髋膝关节置换术中通过坐标变换实现假体精准定位的导航系统……" --limit 20
$PY $SK semantic "<技术描述>" --pbd-to 20220624     # 无效检索：公开日截止硬约束
$PY $SK search "TACD: virtual reality" --collapse-type DOCDB --collapse-by PBD --collapse-order LATEST  # 同族去重
$PY $SK search "TACD: come" --stemming 1                       # 截词
$PY $SK search "PN: CN116782984A"   # 按公开号
$PY $SK search "TACD: virtual reality" --json   # 原始JSON

# 获取详情：patent_id 或 --number 公开号，可逗号分隔批量（P012/013/014）
$PY $SK bibliography 8083337b-5b97-43bb-9eb8-6040a00355a9
$PY $SK bibliography --number CN103368229A
$PY $SK bibliography --number CN103368229A --full   # 完整输出（默认截断8000字符并提示）
$PY $SK family "id1,id2"          # 批量
$PY $SK claims --number CN103368229A --replace-by-related 1   # 原文缺失用同族替代
$PY $SK description --number CN103368229A
$PY $SK legal-status --number CN103368229A
$PY $SK reexamination --number CN103368229A
$PY $SK fulltext-image --number CN103368229A --limit 10       # 附图（链接9小时有效）
$PY $SK overseas-docs 8083337b-5b97-43bb-9eb8-6040a00355a9    # 海外审查文件（不含中国）
$PY $SK pdf --number CN103368229A --outdir ~/Desktop

# 申请号直达：--apno 自动「APN:检索 → patent_id → 取数」（多消耗1次检索调用）
$PY $SK bibliography --apno CN202210728748.8
$PY $SK claims --apno 202210728748.8
$PY $SK description --apno CN202210728748.8
$PY $SK pdf --apno CN202210728748.8 --outdir ~/Desktop
```

## PatSnap 检索式常用语法
- `TACD:` 标题+摘要+权利要求+说明书 全文检索；`TI:` 标题；`AB:` 摘要；`CL:` 权利要求
- `AN:` 申请人；`IN:` 发明人；`PN:` 公开号；`APN:` 申请号；`APD:` 申请日；`PBD:` 公开日
- 逻辑：`AND` `OR` `NOT`；日期区间 `APD: [20200101 TO 20211231]`
- 通配符：`*`（多字符）、`?`（单字符），如 `TACD: electric* vehicle`
- 详细语法见 https://analytics.zhihuiya.com/search_helper

## 响应关键字段（search）
`patent_id`（后续详情查询用）、`pn` 公开号、`apno` 申请号、`apdt` 申请日、`pbdt` 公开日、
`title` 标题、`inventor` 发明人、`current_assignee` 当前申请人、`total_search_result_count` 命中总数。

⚠️ **P002 检索响应只有这 11 个字段，不含任何 IPC/CPC**（2026-09-22 探针实测）。
→ 想要分类号必须另调 P011/P012；申请日则可随检索免费拿到（`apdt`/`pbdt`），不必为它单独付费。

## 申请号 → 公开号 转换规则（重要）
- 智慧芽取数接口（P012/013/014/018/019/020/027/042/048）**只认 `patent_id` 或 `patent_number`（公开号）**，**不认申请号**：
  - 传 `apno` 参数 → 报 `68300004` "Patent id or patent number must be provided!"
  - 把申请号当 `patent_number` 传 → 返回空 `data:[]`（申请号 ≠ 公开号，查不到）
- 申请号只能用检索字段 `APN:`（别名 `APNO:` 亦可）；`AP:` 会报语法错误。
- 转换流程：`APN:(申请号)` 检索 → 取第一条 `patent_id` → 用 patent_id 取数。
- 本工具已内置：所有取数命令加 `--apno <申请号>` 即可自动完成转换（先打印「申请号 → 公开号 + patent_id」，再取数；**多消耗 1 次检索调用**）。
- 申请号格式：带国别（`CN202210728748.8`）或纯数字（`202210728748.8`）均可，逗号/连字符/空格由 PatSnap 自动处理。

## 失败模式与处理（错误码 fallback）
| 触发条件 | 一线修复 | 仍失败兜底 |
|---|---|---|
| `error_code=67200004` 无权限/套餐超限 | 改用有权限的接口（见接口表），跳过该功能 | 告知用户需在智慧芽开放平台开通对应套餐，不重试 |
| `error_code=67200005` 余额不足 | 停止一切调用，避免继续扣费 | 告知用户充值后再继续 |
| `error_code=67200002` 调用限流 | 等待 1-2 秒后重试一次 | 仍失败则停止，告知用户稍后再试 |
| `error_code=68300004` 参数异常 | 检查检索式语法（引号/括号/字段代码），修正后重试 | 改用简化检索式（如 TACD: 关键词） |
| HTTP 5xx / 连接超时 | 重试一次（最多 2 次） | 报告用户服务不可用 |
| `status:false` + 空 data | 属正常（如 P027 无复审记录、P048 无审查文件） | 不视为错误，明确告知用户"无数据" |
| 检索返回 0 条 | 检查检索式是否过严，去掉 AND 条件或放宽日期 | 换同义词/上位词重试 |
| PDF/附图链接失效（403/过期） | 重新调用接口获取新链接 | 告知用户链接过期需重取 |

## 反例与黑名单（不要做什么）
- ❌ **不要**直接向用户暴露完整 API Key 或带签名的下载链接（会泄露计费凭证）
- ❌ **不要**为找数据反复调用 P027/P048 逐条轮询——数据稀疏且按次扣费，先问用户是否需要
- ❌ **不要**用 v3 端点、query-search-count（当前 Key 无权限，白调）。
  （`simple-bibliography` 已于 2026-09-22 实测可用，见上文 P011，不再属于黑名单）
- ❌ **不要**在一次请求里批量超过 100 条 patent_id（接口上限，且按成功条数多次扣费）
- ❌ **不要**把 `--full` 用于批量结果——超长输出会撑爆上下文，用 `--json` 按需取字段
- ❌ **不要**在检索式里硬编码日期为当前日期之外的值而不确认——先跟用户核实检索范围

## 注意事项（2026-08-17 完整功能测试结论）
- v2 检索式最长 **12000 字符**（不是1500）；`limit <= 1000`，`limit + offset <= 20000`
- **批量查询**：P012/013/014 支持 patent_id 逗号分隔（最多100条），按成功条数多次扣费
- P018/019/020 支持 `replace_by_related=1`：原文缺失时自动用同族替代
- P042 附图下载链接 **9 小时有效**；P048 不支持中国专利；P027 复审无效数据很少（抽查40+条仅1条有记录），查不到属正常
- P048 单页 **limit ≤ 10**（超过报 68300004）；`overseas-docs` 已内置自动翻页合并，注意**每页 1 次调用按次扣费（1元/页）**；P048 实测覆盖率：US≈100%、EP≈83%、JP≈60%（JP 2022+ 新案基本无数据）
- 按量计费：每次调用消耗套餐配额，检索式尽量精确，避免无效调用
- 详细接口文档：https://open.zhihuiya.com/devportal/api-reference

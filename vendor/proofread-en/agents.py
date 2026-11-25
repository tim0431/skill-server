#!/usr/bin/env python3
"""
多 agent 校对层（服务器端）

实现 patent-proofreading skill 三种模式所要求的 agent 链路：
  完整模式 Round 1 : A1_spec / A2_spec / A1_claims / A2_claims / M_spec / M_claims（6 路并行）
  快速模式 Round 1 : A2_spec / A2_claims（2 路并行）
  OA 模式  Round 1 : A1_oa / A2_oa（2 路并行）
  Round 2          : B 交叉仲裁  ∥  Round 2.5 C 抽样审计
  OA 追加          : AC 对比文件引用一致性核查

与 ai_review.py 的分工：
  - ai_review.py 管「基础设施」：密钥读取、HTTP、usage 记账、术语表归一化、候选核销
  - agents.py    管「角色」：每个 agent 的材料装配、提示词、JSON 归一化、落盘

⚠️ 设计约束（来自 SKILL.md，勿改）：
1. agent 输出文件名必须匹配 `agent*_issues.json` —— verify_src_text / verify_coverage /
   sample_clean_paragraphs 三个脚本全靠该 glob 发现输出。
2. `scope` 字段必须与文件名段一致：`_claims_` → `"claims"`；`_spec_` / `_oa_` → `"spec"`。
   误填会让 verify_src_text 去错误语言的原文里找引用，把真问题整表驳回为「AI 虚构」。
3. M 路（单语通读）只读译文、`src_text` 留空 `""`、**不写** `coverage.sentence_review`。
4. `src_text` / `trans_text` 必须逐字复刻，禁止删改/概括 —— verify_src_text 会校验并驳回。
5. A2/B 逐条消费脚本候选（deterministic_checks / alignment_gaps / jp_chars / antecedent /
   structure_risks），脚本候选的消费方设计上就是 A2，不得向 A1 追责。
"""

import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import ai_review

HERE = Path(__file__).resolve().parent
REFERENCES_DIR = HERE / "references"

# 材料尺寸软上限（字符）。模型上下文 1M tokens，这里的上限只为挡住异常输入。
MAT_LIMIT = 900_000
BRIEF_LIMIT = 600_000
AGENT_TIMEOUT = 1200          # 单个 agent 的 HTTP 超时（秒）——读全文的 A1 可能跑很久
AGENT_WORKERS = 6             # Round 1 并行度
AGENT_RETRIES = 1
AGENT_MAX_TOKENS = 48000      # 审阅类输出量大（issue 清单一长就几万 token）

# 审阅/仲裁是重推理任务 → 先保留推理；推理模型偶尔会把 max_tokens 全花在 reasoning 上
# 导致正文腰斩（ai_review 有 _salvage 抢救），故失败后降级为关推理重试一次。
AGENT_STRATEGIES = (None, ai_review.THINK_OFF)


# ── 材料读取 ──────────────────────────────────────────────

def _read(path, limit: int = MAT_LIMIT) -> str:
    """读文本材料；不存在返回空串，超限截断并标注。"""
    if not path:
        return ""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return ""
    except UnicodeDecodeError:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    if len(text) > limit:
        return text[:limit] + f"\n…（材料超长，已截断至 {limit} 字符）"
    return text


def _csv_tail(path, limit: int = MAT_LIMIT) -> str:
    """读 CSV，压掉空行。"""
    text = _read(path, limit)
    return "\n".join(ln for ln in text.splitlines() if ln.strip())


def _block(title: str, text: str) -> str:
    if not text or not text.strip():
        return ""
    return f"\n\n========== {title} ==========\n{text.strip()}"


def ref_file(name: str) -> Path:
    return REFERENCES_DIR / name


# ── 通用提示词片段 ────────────────────────────────────────

JSON_CONTRACT = """
【输出格式 · 必须严格遵守】
只输出一个 JSON 对象，不要任何解释文字、不要 markdown 代码块围栏。结构：

{
  "agent_role": "<你自己的角色名>",
  "scope": "<spec 或 claims，与本任务声明一致>",
  "coverage": {
    "total": <你处理的总段数/总权项数>,
    "checked": "all" 或 "1-120" 或 "1,2,5",
    "items_executed": ["<你实际执行的检查项，用简体中文原词>"],
    "skipped": []
  },
  "issues": [
    {
      "paragraph": <段落号（说明书）或 null>,
      "claim_no": <权项号（权利要求）或 null>,
      "level": "A|B|C",
      "source": "translation|original",
      "type": "<问题类型>",
      "description": "<具体、可复现的问题描述>",
      "src_text": "<原文片段，逐字复刻>",
      "trans_text": "<译文片段，逐字复刻>",
      "suggestion": "<建议修改>",
      "discovered_by": "<你的角色名>"
    }
  ],
  "terminology_notes": [{"term": "<原文术语>", "expected": "<应有译法>", "found": "<实际译法>", "locations": ["<位置>"]}],
  "stats": {"A": <n>, "B": <n>, "C": <n>, "total": <n>}
}

【纪律摘要】（违反会导致产出被判为幻觉并整条驳回）
1. src_text / trans_text 必须**逐字复刻**原文与译文，禁止删改、简化、概括、「按预期应有写法回填」。
   英文回指词（said/the aforementioned）一个都不能删；the 不能一律当所述 —— 删了会造成「译文擅自添加所述」的误报。
2. 拿不到原文的（单语通读路）src_text 必须是空字符串 ""，不要写占位文本。
3. level 判级：A = 必须修正（漏译、缩小保护范围、术语系统性偏离、引用基础缺失、
   所述与原文不一致）；B = 影响清楚支持（错译、术语不一致、修饰关系、结构错误）；
   C = 规范性（格式、标点、句式统一）。
4. source：译文有问题填 "translation"；原文自身有问题（笔误/矛盾）填 "original"，
   且 suggestion 只写「向客户确认原文」，不得建议改译文。
5. items_executed 必须写成简体中文原词（写成日文或英文会导致核销校验失败）。
6. 宁可少而准。无问题的段落不要凑数，但 coverage.checked 必须覆盖你实际读过的全部范围。
"""

MONO_CONTRACT = """
【输出格式 · 必须严格遵守】
只输出一个 JSON 对象，不要任何解释文字、不要 markdown 围栏。结构：

{
  "agent_role": "M_spec",
  "scope": "<spec 或 claims>",
  "monolingual": true,
  "coverage": {
    "total": <总段数/总权项数>,
    "checked": "all",
    "items_executed": ["中文语体", "术语中文统一", "句式欧化", "指代不明", "格式规范", "标点符号"],
    "skipped": []
  },
  "issues": [
    {
      "paragraph": <段号 或 null>,
      "claim_no": <权项号 或 null>,
      "level": "A|B|C",
      "source": "monolingual",
      "type": "<必须是：中文语体 / 术语中文统一 / 句式欧化 / 指代不明 / 格式规范 / 标点符号 之一>",
      "description": "<具体描述>",
      "src_text": "",
      "trans_text": "<逐字复刻的译文片段>",
      "suggestion": "<改后的通顺中文>",
      "discovered_by": "M-readthrough"
    }
  ],
  "terminology_notes": [],
  "stats": {"A": <n>, "B": <n>, "C": <n>, "total": <n>}
}

【三条铁律】
1. **不判漏译 / 错译 / 误译** —— 你没有原文，无从判断。type 只能用上面六个类别词。
   误报漏译是本路最典型的越界，会被直接驳回。
2. **src_text 必须是空字符串 ""**，不要省略该键，不要写「（无原文）」。
3. 每一条必须给 suggestion（改后的通顺中文）—— 本路一半的价值在于给出可直接采用的改法。
   严重度克制：A 级只留给语义层（指代不明到无法判断保护范围、术语不统一到实质影响理解），
   纯语体/标点问题一律 B/C；同类问题重复出现时归并为一条，在 description 里列举位置。
"""


def _role_hint(role: str) -> str:
    return f"\n\n【本任务的角色名】{role}（写入 JSON 的 agent_role 字段，输出文件名由系统指定，你不用管）\n"


# ── 材料装配 ──────────────────────────────────────────────

class Ctx:
    """一次校对任务的全部材料。

    文本按 scope 分开取（`text("src", "claims")`）—— A1_spec 与 A1_claims
    必须各自读自己那一段，给同一份全文会让两路输出互相污染：
    claims 路会把说明书的内容也报一遍，报告里则按权项号分发不到、全掉进「未定位」桶。
    """

    def __init__(self, work: Path, split: dict | None = None,
                 term_path=None, mode: str = "full"):
        self.work = Path(work)
        self.mode = mode                 # full | fast | oa

        # split 是「scope → 文件路径」的映射，**只取约定的四个 scope 键**。
        #
        # ⚠️ 曾经这里是无条件 `{k: Path(v) for k, v in split.items()}`。问题在于
        #    split 字典里**混着非路径元数据**：`oa_number_files()` 返回
        #    {"oa": True, "src_spec": …, "trans_spec": …}（外加出错时的 "error": "…"），
        #    于是 `Path(True)` 直接 TypeError。
        #
        #    后果不是「OA 报错」而是**静默降级**：run_task 用 except Exception 兜住了
        #    agent 链路异常，转去跑「脚本候选逐条核销」的降级路径，报告照常生成、
        #    页面照常显示完成 —— 用户拿到的是**少了 5 路 AI 审阅**的报告而毫不知情
        #    （2026-09-24 实测 OA 190937：agents={}、pipeline=fallback、
        #      C 抽样未运行，而页面无任何异常提示）。
        #
        #    修法上选择了「按契约白名单取值」而不是「过滤掉 bool」：白名单能同时挡住
        #    未来的任何新元数据键，不必每加一个标志就回来补一次 filter。
        self.split = {f"{w}_{s}": Path(split[f"{w}_{s}"])
                      for w in ("src", "trans") for s in ("spec", "claims")
                      if split and f"{w}_{s}" in split}
        self.term_path = term_path

        self.term_text = _read(term_path) if term_path else ""
        self.rules_text = _read(ref_file("en-zh-translation-rules.md"))
        self.structure_text = _read(ref_file("en-zh-structure-errors.md"))
        self.mono_doc = _read(ref_file("mono-readthrough-agent.md"))

    # 正文
    def text(self, which: str, scope: str) -> str:
        """取切分后的原文/译文。which: 'src' | 'trans'；scope: 'spec' | 'claims'。"""
        p = self.split.get(f"{which}_{scope}")
        if p and p.exists():
            return _read(p)
        return ""

    def full(self, which: str) -> str:
        """spec + claims 合并（C 抽样审计要通读两侧）。"""
        parts = [self.text(which, s) for s in ("spec", "claims")]
        return "\n\n".join(p for p in parts if p.strip())

    def has_claims(self) -> bool:
        return "src_claims" in self.split

    # 脚本产物
    def script(self, name: str, scope: str, ext: str = "csv", limit: int = MAT_LIMIT) -> str:
        return _csv_tail(self.work / f"_{name}_{scope}.{ext}", limit)

    def briefing(self, scope: str) -> str:
        """briefing 文件。OA 模式的 briefing 只生成一次、名为 _briefing_oa.md
        （OA 不分说明书/权利要求，整篇是一份文本），故 OA 下优先取它。"""
        names = ["_briefing_oa.md"] if self.mode == "oa" else []
        names.append(f"_briefing_{scope}.md")
        for n in names:
            text = _read(self.work / n, BRIEF_LIMIT)
            if text:
                return text
        return ""

    def sentence_index(self, scope: str) -> str:
        """句索引中 needs_review=1 的待办清单（A/B 要销号的那批）。"""
        path = self.work / f"_sentence_index_{scope}.csv"
        text = _csv_tail(path, 400_000)
        if not text:
            return ""
        lines = text.splitlines()
        if not lines:
            return ""
        head = lines[0]
        cols = [c.strip() for c in head.split(",")]
        try:
            idx = cols.index("needs_review")
        except ValueError:
            return text
        keep = [head]
        for ln in lines[1:]:
            parts = ln.split(",")
            if len(parts) > idx and parts[idx].strip() in ("1", "1.0", "true", "True"):
                keep.append(ln)
        return "\n".join(keep)

    def count(self, scope: str) -> int:
        """段落数 / 权项数，供 coverage.total 参考。"""
        p = self.work / f"_count_{scope}.txt"
        try:
            return int(p.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return 0


def _shared_head(ctx: Ctx) -> str:
    """所有 A 类 agent 共享的开场材料（术语表 + 翻译规则 + 结构错误清单）。"""
    return (
        _block("术语表（本次校对的术语基准；表内未覆盖的术语按本申请上下文与专利惯用译法判断）",
               ctx.term_text)
        + _block("翻译规则（必须遵守）", ctx.rules_text)
        + _block("英→中 13 类结构错误高发清单（逐类核）", ctx.structure_text)
    )


def _src_trans_block(ctx: Ctx, scope: str) -> str:
    return (_block(f"原文全文（scope={scope}）", ctx.text("src", scope))
            + _block(f"译文全文（scope={scope}）", ctx.text("trans", scope)))


def _candidate_block(ctx: Ctx, scope: str) -> str:
    """A2 要逐条核销的脚本候选。

    ⚠️ 这里的名字是 runner.OUT_NAME 里的**产物名**（不是脚本名），
    例如 align_sentences 的产物叫 alignment_gaps、detect_jp_chars 的叫 jp_chars。
    """
    return (
        _block("确定性检查候选（数字对账/编号序列/权项引用/段落引用/上下标/成对符号/全半角）"
               "—— 逐条核实：成立则升级为 issue，不成立在 items_executed 里留痕「已核实驳回」",
               ctx.script("deterministic_checks", scope))
        + _block("句级对齐缺口候选（strong gap = 疑似漏译；alignment_pair_lowconf = 低置信配对，"
                 "是段内错位/漏译的主要藏身处）—— 逐条判定",
                 ctx.script("alignment_gaps", scope))
        + _block("术语频次不匹配候选", ctx.script("term_count_mismatch", scope))
        + _block("风险段落清单（priority / reasons / sampled_normal_paragraphs）",
                 ctx.script("risk_segments", scope, "json"))
        + _block("句式与译法预扫描候选", ctx.script("pre_scan", scope))
        + _block("英→中结构风险候选句（召回式预筛，未命中不等于无问题，13 类仍需按清单全文检查）",
                 ctx.script("structure_risks", scope))
        + _block("所述引用基础候选（「所述X」在译文中字面缺引用基础）",
                 ctx.script("antecedent", "claims") if scope == "claims" else "")
    )


def _sentence_todo_block(ctx: Ctx, scope: str) -> str:
    idx = ctx.sentence_index(scope)
    if not idx:
        return ""
    return _block(
        "句级核销待办清单（needs_review=1 的全部配对）——【必做】逐条独立判断后填入 "
        "coverage.sentence_review：成立的列 reviewed、驳回的列 dismissed 并附理由。"
        "ID 为配对级（{段号}@{原句序}-{译句序}，如 74@1-3）；gap_strong 形如 {段号}#{句序}。"
        "一对配对只销一次号，未销号会被判定为漏检违规。\n"
        "注意：这里只给你「待办清单」，不给你脚本的判定结论 —— 请独立判断。",
        idx)


# ── Round 1 各角色 ────────────────────────────────────────

def _a1_messages(ctx: Ctx, scope: str) -> list:
    role = f"A1_{scope}"
    label = "说明书" if scope == "spec" else "权利要求书"
    if scope == "spec":
        task = """你负责【说明书】全文盲审。

【你的定位】不读任何脚本输出，只做全文独立审阅。你唯一的例外是下方「句级核销待办清单」——
那是脚本给你的**待办事项列表**（只有段号/句序/原文译句文本），不是结论，请独立判断。

【逐项检查】
1. 漏译 / 错译 —— 逐段逐句对照原文与译文（原文较长时按自然段推进，不要跳读）
2. 术语一致性：译文用词是否与术语表一致；同一英文术语在全文是否有两种以上中文译法（跨段落漂移）
3. 编号笔误：段落号、附图标记、公式编号（你保留主动巡检义务）
4. 格式问题：段落号缺失/重复、上下标丢失、全半角混用、符号成对性
5. 附图标记首次出现是否有说明；同一标记是否对应两个不同部件名
6. 技术方案完整性：译文的方案描述是否有逻辑断裂、前后矛盾
7. 翻译规则违反（见上方翻译规则）
8. 句式译法一致性：同类句式在全文是否译法统一
9. 「所述」与原文一致性：原文的said/the aforementioned → 译文应作「所述/前述」。
   漏译或擅自添加均判 A 级。**例外**：定语后置拆句造成的句内回指（译文所加「所述」在同句或
   紧邻前文有明确指代对象）属中文标准拆句译法，**不得判 A 级**，至多 C 级。
10. 「所述」引用基础：说明书中的特征须首次出现并定义后才能用「所述」
11. 原文缺陷：原文自身笔误/矛盾/表述不清 → source="original"
12. 英→中 13 类结构错误（按上方清单逐类核）

【items_executed 必含这些简体中文原词】漏译、术语、所述、结构、编号、附图标记、格式、原文
""" + _sentence_todo_block(ctx, scope)
    else:
        task = """你负责【权利要求书】全文盲审。

【你的定位】不读任何脚本输出，只做全文独立审阅。你唯一的例外是下方「句级核销待办清单」——
那是脚本给你的**待办事项列表**，不是结论，请独立判断。

【逐项检查】
1. 漏译 / 错译 —— 按英文分号、并列特征与从句边界逐句对照。**缩小保护范围的漏译一律 A 级**
2. 术语一致性：与术语表一致、全文统一
3. 修饰关系陷阱：长定语链的修饰对象是否译对（by/with/of 引导的修饰类结构）
4. 技术逻辑漏洞：技术特征之间的逻辑关系是否成立
5. 编号引用一致性：权项引用编号（「根据权利要求N所述」）是否指向正确的权项
6. 「所述」与原文一致性（同 A1_spec 的判定与例外）
7. 「所述」引用基础（引用链四步核查法）：
   对每一个权项（含从属）逐一执行 —— 沿引用路径回溯，「所述X」中 X 是否在
   引用路径上（本权项前文 / 所引权项及其递归引用路径）被**首次引入并定义**过。
   路径上无基础 → A 级「引用基础缺失」。
8. 原文缺陷检查（source="original"）
9. 保护范围表述：不确定用语（可以/优选/例如/等）出现在权利要求中 → 结合原文判断是否需改

【items_executed 必含这些简体中文原词】漏译、术语、保护范围、所述、编号、原文
""" + _sentence_todo_block(ctx, scope)

    sys_text = (f"你是专利译文校对专家，担任 {role}（{label}·全文盲审）。"
                "你以本申请中文既有文本为最高术语基准，避免为对齐英文字面而改动本申请既有用语。"
                + _role_hint(role) + JSON_CONTRACT)
    user = task + _shared_head(ctx) + _src_trans_block(ctx, scope)
    return _english_messages([{"role": "system", "content": sys_text}, {"role": "user", "content": user}])


def _a2_messages(ctx: Ctx, scope: str) -> list:
    role = f"A2_{scope}"
    label = "说明书" if scope == "spec" else "权利要求书"
    brief = ctx.briefing(scope)
    if scope == "spec":
        focus = """按 briefing 的 5 段式结构做风险聚焦审阅：
- ① 统计概览：了解全文规模
- ② 术语频次不匹配汇总：逐条核实每个不匹配项，到 ⑤ 找对应段落验证（判断真漏译/多译还是假阳性）
- ③ 预扫描风险项：逐段核实，到 ⑤ 找对应段落验证
- ④ 风险段落列表：high/medium priority 段落做深度审阅，low 做快速抽查
- ⑤ 涉及段落原文/译文对照：你的主要工作区，逐段审阅
"""
        items = "漏译、术语、所述、结构、编号、附图标记、格式、原文"
    else:
        focus = """基于 briefing 逐条校对权利要求，独立视角：
- briefing 里嵌入了权利要求全文，逐条审阅原文/译文
- 重点：漏译（**缩小保护范围者 A 级**）、修饰关系陷阱、技术逻辑漏洞、
  权项引用编号正确性、「所述」与原文一致性、「所述」引用基础（引用链四步核查法）
- 每个权项都要给结论，包括独立权项与从属权项
"""
        items = "漏译、术语、保护范围、所述、编号、原文"

    task = f"""你负责【{label}】的 briefing 聚焦审阅（{role}）。

【你的定位】你读 briefing（脚本预扫描浓缩出来的「带地图的聚焦审阅」材料），
外加脚本候选清单。你必须**逐条核销**脚本给出的候选 —— 这是本路的核心职责。

【{focus}】

【逐条核销义务】（不核销会被判为漏检违规）
- 确定性检查候选：数字对账 / 编号序列 / 权项引用 / 段落引用 / 上下标对账 / 成对符号 /
  译文=源文 / 全半角混用 —— 成立则升级为 issue（编号类按 A 级），
  不成立在 items_executed 中写「<检查项>-驳回（理由）」留痕
- 句级对齐缺口 strong gap：确认漏译 → A 级 issue；驳回要给理由；weak/extra 快速过
- alignment_pair_lowconf（低置信配对）：此类句子是段内错位/漏译的主要藏身处。
  配对不成立（错配/错位）→ 按两侧实际内容判漏译或误译并记 issue；配对成立 → 给理由驳回
- 英文结构与限定范围候选：仅是召回提示；对照英文原文与中文译文后判成立/驳回/存疑，不预设级别
- 术语频次不匹配：逐条核实
- 结构风险候选句：逐句确认对应结构错误类型是否被误译（未命中的类别仍须按 13 类清单全文检查）
"""
    if scope == "claims":
        task += "- 所述引用基础候选（_antecedent）：核实「所述X」是否确有引用基础（含术语等价/句内回指），确无基础 → A 级「引用基础缺失」；有基础 → 驳回并给理由\n"
    task += f"\n【items_executed 必含这些简体中文原词】{items}\n" + _sentence_todo_block(ctx, scope)

    sys_text = (f"你是专利译文校对专家，担任 {role}（{label}·briefing 聚焦）。"
                "你以本申请中文既有文本为最高术语基准。"
                + _role_hint(role) + JSON_CONTRACT)
    user = (task + _shared_head(ctx)
            + _block(f"Agent Briefing（scope={scope}）", brief)
            + _candidate_block(ctx, scope))
    return _english_messages([{"role": "system", "content": sys_text}, {"role": "user", "content": user}])


def _m_messages(ctx: Ctx, scope: str) -> list:
    role = f"M_{scope}"
    label = "说明书" if scope == "spec" else "权利要求书"
    extra = ""
    if scope == "claims":
        extra = """【权利要求专有检查】
- 引用关系中文表述：「根据权利要求1所述的…」是否通顺、指代是否清楚
- 保护范围表述的**中文确定性**：「可以/可/优选/例如/等」等不确定用语 ——
  **中文层面即已构成保护范围不清的，判 A 级**（这是权利要求 M 路最重要的产出）
- 独立权项与从属权项的主语一致性（中文读来是否像在讲同一个东西）
- 权项序号与引用号的一致性（纯中文可判）
"""
    else:
        extra = """【说明书专有检查】
- 段落级可读性：逐段通读，段落之间是否有跳跃（中文读来缺过渡、读不懂逻辑推进）
- 说明书中「所述」的**中文引用基础**：不看原文，只看中文 —— 该特征在中文里是否已先被引入过。
  中文层面缺引用基础即报（即使原文侧有said，如果中文该特征根本没译出，中文读者仍读不通）
- 附图标记在中文正文中的使用一致性（同一标记对应两个不同部件名 / 同一部件名两个标记）
- 段落号连续性（【0001】【0002】… 有无跳号、重号）
"""

    task = f"""你负责【{label}】的单语通读审阅（{role}·monolingual）。

【你为什么存在】所有双语校对 agent 的眼睛都同时盯着原文与译文，注意力被原文锚定 ——
译文中「中文本身读不通」的问题，因为原文那边有对应句，读起来「有依据」就被放过了。
你的契约是**只读译文**，产生这种异质视角。一旦你去看原文，你就退化成第四个 A2、失去价值。
所以：**不要试图猜测原文，也不要报告任何需要对照原文才能判断的问题。**

【六项检测（items_executed 必须逐项出现这六个词）】
| 项 | 查什么 | 典型级别 |
|----|--------|---------|
| 中文语体 | 生硬直译腔；「～的～的～」多层定语；「进行～」滥用；主谓宾错位；被动式「被」字缺失或滥用 | B |
| 术语中文统一 | 同一概念在全文出现**两种以上**中文译法；术语表规定译法未被采用；同一英文缩写中文展开不一致 | A |
| 句式欧化 | 一个中文句子里连续 3 个以上「的」；长定语句读至句末无法回到主干；「作为…，…被…」式英文语序套用 | B |
| 指代不明 | 「该/所述/其」的先行词在中文里有两个以上候选；跨句指代在中文句序下断链；代词与名词性数不匹配 | A |
| 格式规范 | 半角/全角混用；中英文间距；括号类型（（）/()）全篇不统一；数字与单位空格 | C |
| 标点符号 | 中文语境下误用「、」与「，」；句末「。」缺失；「；」在非并列结构中出现；引号类型混用 | C |

{extra}
【再次强调三条铁律】
1. 不判漏译/错译/误译（你没有原文）。
2. src_text 必须是空字符串 ""。
3. 每条必须给 suggestion（改后的通顺中文）。
"""

    sys_text = ("你是中文专利文本的可读性审阅专家，担任单语通读 agent。"
                "你的任务不是核对忠实度，而是判断这份中文本身读不读得通。"
                + _role_hint(role) + MONO_CONTRACT)
    user = (task
            + _block("术语表（用于判断术语中文译法是否统一）", ctx.term_text)
            + _block("翻译规则", ctx.rules_text)
            + _block("本路完整任务清单（references/mono-readthrough-agent.md）", ctx.mono_doc)
            + _block(f"译文全文（scope={scope}）—— 你唯一要读的正文", ctx.text("trans", scope)))
    return _english_messages([{"role": "system", "content": sys_text}, {"role": "user", "content": user}], mono=True)


# ── OA 模式 Round 1 ───────────────────────────────────────

OA_CHECKLIST = """| # | 检查项 | 判级 |
|:-:|--------|:----:|
| 1 | 漏译 / 错译（以中文标点分句为界逐句对照） | A |
| 2 | **审查术语固定译法**：偏离 terminology-ja.md / -en.md 固定译法 | A |
| 3 | **法条编号转换**：`专利法第X条第Y款` → `特許法第X条第X項`（编号不变，仅术语转换），错转 | A |
| 4 | **数字/日期/案号**：申请号、公开号、日期、页码、段落号错译 | A |
| 5 | **引用完整性**：对比文件引用段落有遗漏 | A |
| 6 | **编号层级**：驳回理由编号、子项编号（1. / （1）/ ①）错乱 | A |
| 7 | **文体**：日文 `である`体，`です・ます` 混入 | B |
| 8 | **长句拆分**：中文长句适度拆分，日文表达自然 | C |
| 9 | 技术术语与本申请译法一致、全文统一 | A/B |
| 10 | 原文缺陷（OA 中文本身笔误/矛盾 → source: "original"） | — |
"""


def _oa_messages(ctx: Ctx, role_kind: str) -> list:
    """role_kind: a1 | a2 | ac"""
    role = {"a1": "A1_oa", "a2": "A2_oa", "ac": "AC"}[role_kind]
    common_head = (f"""【背景】本次校对的是**中文审查意见通知书（CNIPA）的中→日/英译文**。
方向与主流程相反：中文是原文，日文/英文是译文。术语基准是审查术语的固定译法。

【OA 专属检测清单】
{OA_CHECKLIST}
""")

    if role_kind == "a1":
        task = common_head + """
你担任 A1_oa：**读全文的独立审阅路**。不读脚本判定结论，逐段对照中文原文与日文/英译文。

【额外产出 · 对比文件引用清单】（供后续 AC 引用核查使用）
在 issues 之外，请把 OA 原文中审查员引用对比文件的每一处整理出来，追加到 JSON 的
`citation_list` 字段（数组）：
[
  {
    "d_no": "D1",
    "pub_no": "JP2004313234A",
    "oa_location": "理由1-(1)",
    "cited_position": "[0025]、[0026]",
    "cited_text_zh": "公开了…",
    "trans_text": "…が開示されている"
  }
]
`pub_no` 拿不到就留空字符串；`cited_position` 是审查员标注的对比文件段落号/权项号/页码。

【items_executed 必含这些简体中文原词】漏译、术语、法条、数字、引用、编号、文体、原文
"""
    elif role_kind == "a2":
        task = common_head + """
你担任 A2_oa：**读 briefing 的聚焦路**，并逐条核销脚本候选。

【逐条核销义务】同主流程 —— 确定性检查候选（数字/日期/案号对账、编号层级）、
句级对齐缺口（strong gap / alignment_pair_lowconf）、术语频次不匹配、预扫描风险项，
逐条给出「成立 / 驳回」结论，驳回要在 items_executed 里留痕。
⚠️ OA 模式下 detect_structure_risks 未运行（13 类结构错误针对日→中方向，中→日不适用），
`_structure_risks` 若为空属正常，不要据此报错。

【items_executed 必含这些简体中文原词】漏译、术语、法条、数字、引用、编号、文体、原文
"""
    else:  # ac
        task = common_head + """
你担任 AC：**对比文件引用一致性核查**（本模式的核心新增）。

【原理】OA 中文里审查员引用对比文件的内容（「对比文件1的[00XX]段公开了…」）本身是审查员
对对比文件原文的**中文转述**。当对比文件为日文或有日文同族时，译文中这部分引用应**回溯到
对比文件日文原文的术语与表述**，而不是把审查员的中文再翻译一遍。你负责核对这三方。

【核查规则】
1. 对每一处引用，比对：OA 中文引用文字 ↔ 译文对应引用 ↔ 对比文件原文（若下方提供了）。
2. 未提供对比文件原文时，降级为「按 OA 中文核对译文的对应关系」——核查译文是否忠实转述了
   审查员的中文引用（不得凭空添加、不得遗漏引用位置号），并在 description 中注明本次为降级核查。
3. 引用位置号（[00XX] / 权项号 / 页码）错译、遗漏、张冠李戴 → A 级。
4. 术语表述与对比文件原文不一致（对比文件原文可获取时）→ A 级，并给出对比文件原文用词。
5. 审查员的中文转述本身与对比文件原文有出入 → 这是**审查员的问题**，记 source="original"，
   建议向客户/代理人确认，不得改译文。

【输出】issues 按常规格式，type 用「引用不一致」「引用遗漏」「术语不一致」「原文疑似有误」。
另在 JSON 追加 `citation_check` 数组，每条给出
{"d_no":…, "pub_no":…, "oa_location":…, "cited_position":…, "verdict":"一致|不一致|无法核查", "note":"…"}。

【items_executed 必含这些简体中文原词】引用、术语、数字、原文
"""

    term_note = ("\n\n⚠️ 本模式的术语基准是**审查术语固定译法**（见上方术语表），"
                 "技术术语以本申请译法为准。")
    sys_text = ("你是专利审查意见通知书翻译校对专家。你熟悉中日两国的审查术语、法条编号体系"
                "与 OA 文书的固定表述。" + _role_hint(role) + JSON_CONTRACT + term_note)
    user = (task
            + _block("术语表（审查术语固定译法 + 技术术语）", ctx.term_text)
            + _block("翻译规则", ctx.rules_text)
            + _block("OA 原文全文（中文，带段落号）", ctx.text("src", "spec") if role_kind != "a2" else "")
            + _block("OA 译文全文（日文/英文，带段落号）", ctx.text("trans", "spec")))
    if role_kind == "a2":
        # A2_oa 读 briefing（不读原文全文，这是「聚焦路」的定义）
        user += _block("Agent Briefing（OA 模式）", ctx.briefing("spec"))
        user += _candidate_block(ctx, "spec")
    if role_kind == "ac":
        user += _block("对比文件原文（若已获取；未提供时按降级规则核查）",
                       _read(ctx.work / "_d_refs.md"))
    if role_kind == "a1":
        user += _sentence_todo_block(ctx, "spec")
    return [{"role": "system", "content": sys_text}, {"role": "user", "content": user}]


# ── Round 2：B 交叉仲裁 ───────────────────────────────────

def _b_messages(ctx: Ctx, agent_outputs: dict, dedup_text: str,
                coverage_text: str, src_verify_text: str, mode: str) -> list:
    parts = []
    for key, out in sorted(agent_outputs.items()):
        name = out.get("file", key)
        doc = dict(out.get("raw") or {})
        # 给每条 issue 补上 scope，并要求 B 原样带出 —— 报告按 scope + 位置分发，
        # 缺了它就只能靠「有 claim_no 就算 claims」猜，含双定位的条目会分错桶。
        sc = doc.get("scope") or ("claims" if "_claims" in name else "spec")
        doc["issues"] = [dict(i, scope=i.get("scope") or sc) for i in (doc.get("issues") or [])]
        parts.append(_block(f"agent 输出：{name}", json.dumps(doc, ensure_ascii=False)))

    scopes = sorted({k.split("_")[-1] for k in agent_outputs if "_" in k})
    briefs = "".join(_block(f"briefing（{s}）", ctx.briefing(s))
                     for s in ("spec", "claims") if ctx.briefing(s))

    blind = ("- 对比 A1_spec / A2_spec 的问题类型分布；对比 A1_claims / A2_claims 的问题类型分布\n"
             "  （完整模式才有双 A 交叉，这是发现「某一路系统性看不见某类问题」的主要手段）") \
        if mode == "full" else \
        ("- 检查 A2 输出的问题类型覆盖度，与 briefing 中的风险类型交叉比对\n"
         "  （快速模式无双 A 交叉对比，盲区检测只能靠「与脚本风险类型比对」）")

    mono_rule = """【M 路（单语通读）的四处例外 —— 误用会把它整表驳回】
① `rejected_issues` 里**不会也不该**出现 M 的条目：M 的 src_verified 是 null
   （src_verify_skipped="monolingual"），不是 false。若出现，说明豁免未生效，**停下来查因**，
   不要照常驳回。
② M 的 items_missing 按 MONO_REQUIRED（语体/术语/句式/指代/格式/标点）判，
   **不会**因缺「漏译」「原文」而违规 —— 这是设计，不是漏做。
③ M **不销句级核销号**，不适用 sentence_review_missing；其豁免数见 coverage_verify 的
   summary.sentence_check.mono_exempt_agents。
④ M 报 type 含「漏译/错译/误译」的 issue → 无原文可证，**直接驳回**并计入统计
   （该统计是 M 路由提示词的健康度指标）。
★ M 路同质性校验：把 M 的 type 分布与 A1/A2 对比。M 的存在意义是产出 A1/A2 **结构上
  不可能产出**的类别（中文语体/指代不明/标点格式/句式欧化）。
  与 A1/A2 完全重合 → M 已退化为第四个 A2，标记「视角同质化」；
  零重合 → 正常，异质视角生效。
⑤ paragraphs_unchecked **仍适用 M**（段落核销不豁免）。"""

    task = f"""你担任 B —— 交叉仲裁者。你不读原文/译文全文，只基于各 agent 的输出、脚本产物和 briefing
做交叉分析、盲区检测与仲裁合并。这是全流程唯一的合并出口，你的输出就是最终问题清单。

========== 阶段 0：真实性验证与核销违规处理 ==========
【必做，先做】
1. 读下方「src_text / trans_text 真实性验证结果」（_src_verify.json）：
   - `rejected_issues` 中的所有条目**直接驳回**，计入驳回日志。
     理由：src_text 在原文中定位不到 = agent 引用的原文是虚构/改写过的。
   - `rejected_trans_issues` 中的所有条目**同样直接驳回**。
     理由：src_text 真实 ≠ 判定成立 —— 实测有案例 src_text 真实存在、但 trans_text 系虚构
     （实际译文含该词，agent 报「漏译」时把 trans_text 写成了删掉该词的样子）。
   - 带 `src_determiner_warning` 的条目做人工关注（src_text 存在但缺指代词，
     可能是简化引用但判定正确）。
2. 读「coverage 核销校验结果」（_coverage_verify.json）的 violations，逐条处理：
   - `coverage_missing` → 该 agent 全部输出**降权处理**，并在报告的「执行摘要」标注
     「该 agent 覆盖范围不可审计」
   - `paragraphs_unchecked` → 对未核销段落生成 challenge，要求补审（**这是防漏检的核心机制 ——
     未核销即必须补审**）
   - `items_missing` → 对缺失的检查项 × 涉及范围生成 challenge
   - `skipped_nonempty` → 核实跳过理由是否成立
   - `sentence_review_missing` / `sentences_unreviewed` → 见下方句级核销说明
{mono_rule}

========== 阶段 1：盲区检测 ==========
【系统性盲区检测】
{blind}
- 如果某一类问题没报 → 系统盲区，标记
- ⚠️ 如果 13 类结构错误检出数为 0 → 疑似系统性盲区

【脚本候选覆盖度校验 —— 口径警告】
⚠️ 以下三类覆盖度校验**只针对 A2（及你自身）**评估，
**不得因 A1 未逐条核销脚本候选而向 A1 生成 challenge**。
理由：A1 的定位是「不读脚本输出的全文盲审」，脚本候选的消费方设计上就是 A2。
A1 的问题类型分布只用于上面的【系统性盲区检测】。
- 预扫描覆盖度：对 briefing 中每个风险项，检查是否有 A2（或你自身）覆盖；没报 → 生成 challenge
- 确定性检查覆盖度：对每个候选，检查是否有 A2（或你）给出「成立/驳回」结论；无结论 → challenge
- 对齐缺口覆盖度：对每个 strong gap 与 alignment_pair_lowconf，检查 A2 是否有结论；
  无结论 → challenge（句级漏译是 omission blindness 高危区，不得跳过）；weak/extra 未覆盖仅提示

【术语频次覆盖度】对 briefing 中每个术语频次不匹配组，检查 A2 是否核实
【交叉术语对比】说明书与权利要求中同一术语的译法是否一致；
  完整模式对比 A1/A2 的术语分歧；快速模式对比 A2_spec 与 A2_claims
【跨 scope 一致性】说明书与权利要求对同一技术特征的表述是否一致

========== 阶段 1.5：回原文核证 —— 不确定就提问，**不要猜** ==========
你的职责里有两条**必须看原文才能做**的判断：
  ① 把某 agent 误标为 translation 的「原文问题」改回 original；
  ② 驳回「实际为合理差异（原文自身用词就不统一/原文自身有缺陷）」的挑战。
但你不读原文全文。因此：**凡结论取决于原文的条目，一律不要下结论**，列入 `need_source_check`：
  {{"scope": "spec|claims", "locations": [35, 58], "question": "<一句具体疑问>"}}
- `locations` 写**段号**（scope=spec）或**权项号**（scope=claims），**可以写多个** ——
  跨段比较（「这两处的原文用词一致吗」）必须把涉及的几处都写上，只写一处答不出来。
- `question` 要具体到「你要在原文里确认什么」，例如「原文这两处分别用的是哪个词？原文自身
  是否就不一致？」；不要写「请确认一下」这类空问。
- 提请核证**不影响**你出 issues：该条照常进 issues，**但 `source` 必须留 `translation`**，
  并把不确定性写进 description；等第二趟拿到原文后再改判。
- 真正能靠逻辑判定的（重复、无依据、格式、M 越界、src_text 虚构）**不要**提请核证，
  那是纯浪费一个往返。
- 宁可多提几条也不要猜：**猜错的代价是让用户按错误的理由改译文**。

========== 阶段 2：自仲裁与合并 ==========
【仲裁】逐条判断上述 challenge 是否成立。判断标准：
| 条件 | 裁决 |
|------|------|
| 挑战有明确依据 + 问题未被任一 A 发现 | ✅ 成立，合并（你填补了真正的盲区） |
| 挑战有明确依据 + 已被 A 发现 | ❌ 驳回（重复发现，不重复计入） |
| 挑战无明确依据（泛泛而谈、没指出具体段落和原因） | ❌ 驳回 |
| 挑战的「不一致」实际为合理差异（不同上下文的译法差异是原文要求） | ❌ 驳回 |
| A 报告 source=original 而挑战要求升级为译文问题 | ❌ 驳回（原文问题不得改译为译文问题） |

【去重合并】读下方「去重分组结果」（_dedup_issues.json）的 groups ——
跨 agent 去重与 M 越界过滤已由脚本完成，你**只对每组 reports 做评级统一**，不再手工比对去重。
【评级修正】组内多路 reports 的 level 冲突时取高级别（双语路 A1/A2 取高，M 路评级仅作参考）。
【source 校验】必须校验 source 字段：若某 agent 把原文问题误标为 translation，
你必须修正为 original。
【生成全案问题统计】

========== 输出（严格 JSON） ==========
{{
  "agent_role": "B",
  "issues": [
    {{
      "scope": "spec 或 claims（原样保留来源 agent 的 scope，不得改写）",
      "paragraph": <段号或 null>,
      "claim_no": <权项号或 null>,
      "level": "A|B|C",
      "source": "translation|original",
      "type": "<问题类型>",
      "description": "<问题描述>",
      "src_text": "<逐字原文>",
      "trans_text": "<逐字译文>",
      "suggestion": "<建议修改>",
      "discovered_by": "<最先发现它的 agent 角色名>"
    }}
  ],
  "rejected_log": [
    {{"target": "<被驳回条目的简述>", "from": "<哪个 agent>", "reason": "<驳回理由>",
      "category": "src_text虚构|trans_text虚构|重复|无依据|M越界|其他"}}
  ],
  "need_source_check": [
    {{"scope": "spec 或 claims", "locations": [<段号或权项号，可多个>],
      "paragraph": <首个段号或 null>, "claim_no": <首个权项号或 null>,
      "question": "<你要在原文里确认什么，一句具体疑问>"}}
  ],
  "blind_spots": [
    {{"kind": "系统盲区|覆盖度不足", "detail": "<描述>", "action": "<建议动作>"}}
  ],
  "coverage_challenges": [
    {{"target_agent": "<角色名>", "kind": "<violation 类型>", "verdict": "成立|驳回", "reason": "<理由>"}}
  ],
  "stats": {{"A": <n>, "B": <n>, "C": <n>, "total": <n>,
            "rejected": <n>, "merged_groups": <n>, "blind_spots": <n>,
            "need_source_check": <n>}}
}}
⚠️ issues 是**仲裁合并后的最终清单**，不是原始条目的堆叠。已驳回的不要放进 issues，
放进 rejected_log。
"""
    sys_text = ("你是专利译文校对流程的交叉仲裁者（B）。你的职责是把多路独立审阅的结果"
                "与脚本候选合并成一份可信、无重复、无幻觉的最终问题清单，并如实报告盲区。"
                "你不得凭空新增问题 —— 你只能合并、驳回、修正级别，或基于脚本候选"
                "（有客观依据）补提被所有 agent 漏掉的确定性问题。"
                "⚠️ 你不读原文全文，所以**凡结论取决于原文的条目（尤其「这是原文问题还是"
                "译文问题」），不要凭猜测下结论**，列入 need_source_check 交第二趟核证 ——"
                "猜错的代价是让用户按错误的理由去改译文。"
                + _role_hint("B") + JSON_CONTRACT)
    user = (task
            + _block("术语表", ctx.term_text)
            + _block("src_text / trans_text 真实性验证结果（_src_verify.json）", src_verify_text)
            + _block("coverage 核销校验结果（_coverage_verify.json）", coverage_text)
            + _block("去重分组结果（_dedup_issues.json）", dedup_text)
            + briefs
            + "".join(parts))
    return _english_messages([{"role": "system", "content": sys_text}, {"role": "user", "content": user}])


# ── Round 2 第二趟：B 回原文核证（v3.3.10） ─────────────────

def _b2_issue_projection(b_result: dict) -> list:
    """把趟 1 的 issues 压成「够对上号」的最小投影，并**显式编号**。

    ⚠️ 必须带 `idx`：下游要拿它的 `issue_idx` 精确定位要改判哪一条。
    早先想过用「段落号 + 主题词」匹配，但同一段里常有两条问题共用词面
    （如段35 同时有「术语中文统一」与「中文语体」），匹配会串行改错条目 ——
    「同一份数据、多个消费方、各拼各的」是本 skill 反复踩过的坑，故改索引制。
    """
    out = []
    for i, it in enumerate(b_result.get("issues") or []):
        out.append({
            "idx": i,
            "scope": it.get("scope"),
            "paragraph": it.get("paragraph"),
            "claim_no": it.get("claim_no"),
            "level": it.get("level"),
            "type": it.get("type"),
            "source": it.get("source"),
            "description": str(it.get("description") or "")[:200],
            "src_text": str(it.get("src_text") or "")[:120],
            "trans_text": str(it.get("trans_text") or "")[:120],
        })
    return out


def _b2_messages(ctx: Ctx, b_result: dict, src_context_text: str) -> list:
    """B 趟 2：把趟 1 提的 need_source_check 逐条给出结论。

    ⚠️ 只做「改判 source / 追加驳回」，**不重出 issues** —— 趟 1 已产出最终清单，
    让趟 2 重出等于让模型把同一件事做两遍，既贵又会让两条清单互相矛盾。
    下游只把本趟当**补丁**应用（见 runner 的 `apply_source_corrections`）。
    """
    asks = b_result.get("need_source_check") or []
    proj = _b2_issue_projection(b_result)
    task = f"""你担任 B —— 第二趟：**回原文核证**。

第一趟你提出了 {len(asks)} 条「结论取决于原文、不敢凭猜下结论」的疑问，
现已按你给的位置把**原文段落 + 译文段落**取来（见下方「回原文核证上下文」）。

【逐条给结论】对每个请求，从下列三种里选一个：
| verdict | 含义 | 是否必须逐字引用原文 |
|---------|------|----------------------|
| `source_original` | **原文自身即如此**（原文自身用词不统一／原文本身有缺陷）→ 译文是忠实还原，应把该条改判 `source=original`，不得再要求按中文习惯统一 | ✅ **必须**填 `src_quote` |
| `translation_confirmed` | 原文没问题，确实是译文的问题 → 维持原判 | ❌ 不需要 |
| `unresolved` | 取到的上下文不足以判断（位置取不到／段落被截断／信息不够）→ 说明原因 | ❌ 不需要 |

【定位纪律】结论必须落在**具体某一条 issue** 上：填 `issue_idx`（见下方「第一趟 issues
索引投影」的 `idx`）。**不要**用段落号+主题词来描述目标 —— 同一段常有多条问题，
靠主题词对号会改错条目。判不清是哪一条就填 `unresolved`。

【硬纪律】
- `src_quote` 会被脚本**逐字核对**（同一套定位实现，与 src_text 真实性校验一致）。
  核对不过的结论**一律作废、不下发**。所以**不要为了凑结论而编引用**——
  判不了就填 `unresolved`，那不算失职。
- `src_quote` 不得短于 6 个字符（太短必然偶然命中，不构成证据）。
- 「原文自身不一致」是最常见的 `source_original` 情形：原文在平行语境用了不同的词
  （如 `generally` 与 `typically`、`as described above` 与 `as noted above`），译文如实还原了这种不一致——
  **这种情况下按术语清单去「统一」译文，反而背离原文**。请重点核这一类。
- 你只看给出的段落对；**不要**推测没取到的段落，也不要要求更多上下文。

【输出（严格 JSON）】
{{
  "agent_role": "B2",
  "source_corrections": [
    {{
      "issue_idx": <整数，来自下方索引投影的 idx>,
      "scope": "spec 或 claims",
      "paragraph": <段号或 null>,
      "claim_no": <权项号或 null>,
      "from_agent": "<该条原始来自哪个 agent>",
      "topic": "<该条问题简述>",
      "verdict": "source_original|translation_confirmed|unresolved",
      "src_quote": "<verdict=source_original 时必填：逐字原文>",
      "reason": "<结论理由>"
    }}
  ],
  "extra_rejections": [
    {{"issue_idx": <整数>, "target": "<被驳回条目简述>", "from": "<agent>",
      "reason": "<理由>", "category": "原文自身不一致|原文缺陷|其他"}}
  ],
  "notes": "<本趟的总体说明；若有 unresolved，说明缺什么>"
}}
"""
    sys_text = ("你是专利译文的交叉仲裁者（B），本轮只做一件事：拿着原文段落对，"
                "逐条回答第一趟记下的「这条到底是原文问题还是译文问题」。"
                "你的每条「原文如此」结论都会被逐字核对，证据必须真实。"
                "判不了就如实说判不了。" + _role_hint("B") + JSON_CONTRACT)
    user = (task
            + _block("第一趟的核证请求（need_source_check）",
                     json.dumps(asks, ensure_ascii=False))
            + _block("第一趟 issues 索引投影（**只用于定位，不要重出 issues**）",
                     json.dumps(proj, ensure_ascii=False))
            + _block("回原文核证上下文（按你给的位置取回的原文段落 + 译文段落）",
                     src_context_text))
    return _english_messages([{"role": "system", "content": sys_text}, {"role": "user", "content": user}])


def run_b2(ctx: Ctx, b_result: dict, src_context_text: str, on_stage=None) -> dict:
    if on_stage:
        on_stage("B 回原文核证中…")
    msgs = _b2_messages(ctx, b_result, src_context_text)
    results, usage = _run_parallel({"B2": msgs}, ctx.work, None, "")
    return {"result": results.get("B2", {}), "usage": usage}


# ── Round 2.5：C 抽样审计 ─────────────────────────────────

def _c_messages(ctx: Ctx, sample_text: str) -> list:
    task = """你担任 C —— 抽样审计员。

【你为什么存在】B 的盲区检测只到「类型级」（某类问题零检出才报警），个体句级漏检对 B 不可见。
你从「全部 agent 都未报告问题」的段落中**分层随机抽样**独立复审，把漏检检测下沉到**实例级**，
并估计漏检密度。你无法检查全部，但可以无偏估计。

【硬约束】**禁止读取任何 agent 输出**（agent*_issues.json / merged_issues.json）与 briefing ——
审计员必须是独立视角，读了就锚定了，发现不了它们漏掉的东西。

【任务】对下方抽样清单中每个段落做**逐句独立审阅**，检测项目同主流程的完整清单：
漏译/错译、术语一致性、编号笔误、格式、附图标记、技术方案完整性、翻译规则违反、
句式译法一致性、「所述」与原文一致性、「所述」引用基础、原文缺陷、13 类结构错误。
- 发现问题 → 按常规格式记录（含 src_text / trans_text 逐字引用纪律），
  `discovered_by` 填 "C-audit"
- 无问题 → 不记录（不要为了凑数报 C 级格式问题）

【items_executed 必含这些简体中文原词】漏译、术语、所述、结构、编号、附图标记、格式、原文
"""
    sys_text = ("你是专利译文的抽样审计员（C）。你独立复审那些「被判定为干净」的段落，"
                "用实际发现来估计漏检密度。你只报告确有依据的问题，宁可漏报也不制造假阳性。"
                + _role_hint("C") + JSON_CONTRACT)
    user = (task + _shared_head(ctx)
            + _block("抽样段落清单（分层抽样：风险段无问题 / 正常段各半）", sample_text)
            + _block("原文全文（说明书 + 权利要求书）", ctx.full("src"))
            + _block("译文全文（说明书 + 权利要求书）", ctx.full("trans")))
    return _english_messages([{"role": "system", "content": sys_text}, {"role": "user", "content": user}])


# ── 执行器 ────────────────────────────────────────────────

ROLE_FILES = {
    "A1_spec": "agentA1_spec_issues.json",
    "A2_spec": "agentA2_spec_issues.json",
    "A1_claims": "agentA1_claims_issues.json",
    "A2_claims": "agentA2_claims_issues.json",
    "M_spec": "agentM_spec_issues.json",
    "M_claims": "agentM_claims_issues.json",
    "A1_oa": "agentA1_oa_issues.json",
    "A2_oa": "agentA2_oa_issues.json",
    "AC": "agentAC_issues.json",
    # B 的产物名不是 agent*_issues.json —— 它是 skill 约定的合并出口 merged_issues.json。
    # 这个「不合规」的名字是有意的：load_agent_outputs 的 glob 是 agent*_issues.json，
    # 若 B 也落成 agentB_issues.json，B 会把自己的上一轮输出读成输入。
    "B": "merged_issues.json",
    # B2（回原文核证趟）同理，且理由更强：它的产物**没有 issues 数组**，
    # 若落成 agentB2_issues.json，会被 verify_src_text / load_agent_outputs /
    # check_cross_consistency 的 agent*_issues.json glob 当成一个「零问题的 agent 路」收进去，
    # 既污染 files_read 计数，也会让「8 路完成」这类口径凭空多一路。
    "B2": "_b2_source_check.json",
    "C_spec": "agentC_spec_issues.json",
    "C_claims": "agentC_claims_issues.json",
}


def _normalize_issue(iss: dict, role: str, scope: str) -> dict:
    """把模型输出的 issue 归一成脚本与报告都能吃的结构。"""
    if not isinstance(iss, dict):
        return {}
    lv = str(iss.get("level") or "B").strip().upper()[:1]
    if lv not in ("A", "B", "C"):
        lv = "B"
    src = str(iss.get("source") or "").strip().lower()
    if src not in ("translation", "original", "monolingual"):
        src = "monolingual" if role.startswith("M_") else "translation"
    para = iss.get("paragraph")
    if isinstance(para, str):
        para = int(re.sub(r"\D", "", para) or 0) or None
    cno = iss.get("claim_no")
    if isinstance(cno, str):
        cno = int(re.sub(r"\D", "", cno) or 0) or None
    return {
        "paragraph": para,
        "claim_no": cno,
        "level": lv,
        "source": src,
        "type": str(iss.get("type") or "").strip(),
        "description": str(iss.get("description") or iss.get("text") or "").strip(),
        "src_text": str(iss.get("src_text") or ""),
        "trans_text": str(iss.get("trans_text") or ""),
        "suggestion": str(iss.get("suggestion") or "").strip(),
        "discovered_by": str(iss.get("discovered_by") or role).strip(),
        "_role": role,
        "_scope": scope,
    }


def _agent_call(messages: list, max_tokens: int) -> tuple:
    """调一次模型并解析出 JSON 对象。返回 (obj, raw_response)。

    与 ai_review._call_json 的差别只有两处：HTTP 超时更长（读全文的 A1 可能跑十分钟）、
    max_tokens 更大（issue 清单本身就很长）。解析与截断抢救逻辑直接复用，口径一致。
    """
    last = None
    for extra in AGENT_STRATEGIES:
        try:
            r = ai_review.llm.chat(messages, max_tokens=max_tokens, json_mode=True,
                                   timeout=AGENT_TIMEOUT, retries=AGENT_RETRIES, extra=extra)
        except ai_review.llm.LLMError as e:
            last = e
            continue
        obj = ai_review._loads(r.get("content"))
        if obj is None:
            obj = ai_review._salvage(r.get("content"))
        if obj is not None:
            return obj, r
        last = ai_review.llm.LLMError(
            f"输出非合法 JSON 且无法抢救（finish={r.get('finish_reason')}）")
    raise last if last else ai_review.llm.LLMError("模型未返回合法 JSON")


def _run_one(role: str, messages: list, work: Path, usage) -> dict:
    """跑一个 agent，落盘 agent*_issues.json。失败不抛异常（单路失败不阻断整体）。"""
    out = {"role": role, "ok": False, "issues": [], "raw": None, "error": "",
           "file": ROLE_FILES.get(role, f"agent{role}_issues.json")}
    t0 = time.time()
    try:
        obj, resp = _agent_call(messages, AGENT_MAX_TOKENS)
    except Exception as e:                       # noqa: BLE001 —— 单路失败不阻断整体
        out["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        out["elapsed"] = round(time.time() - t0, 1)
        return out

    # 记账（_Usage.add 自带锁，不要再套外层锁，否则死锁）
    try:
        usage.add(resp)
    except Exception:
        pass

    scope = "claims" if role.endswith("_claims") else "spec"
    if not isinstance(obj, dict):
        out["error"] = "模型输出不是 JSON 对象"
        out["elapsed"] = round(time.time() - t0, 1)
        return out
    issues = [_normalize_issue(i, role, scope) for i in (obj.get("issues") or [])]
    issues = [i for i in issues if i]

    # M 路越界拦截：M 报漏译/错译 = 无原文可证（B 阶段0 也会再拦一次，此处先标记）
    if role.startswith("M_"):
        for i in issues:
            if any(k in i["type"] for k in ("漏译", "错译", "误译")):
                i["_mono_violation"] = True

    cov = obj.get("coverage") or {}
    if not isinstance(cov, dict):
        cov = {}
    if role.startswith("M_"):
        cov.pop("sentence_review", None)         # M 不销句级核销号

    doc = {
        "agent_role": role,
        "scope": scope,
        "coverage": cov,
        "issues": [{k: v for k, v in i.items() if not k.startswith("_")} for i in issues],
        "terminology_notes": obj.get("terminology_notes") or [],
        "stats": obj.get("stats") or {},
    }
    if role.startswith("M_"):
        doc["monolingual"] = True
    # ⚠️ 这里曾是**白名单**，只放 citation_* 两类，于是 B 的
    #    rejected_log / blind_spots / coverage_challenges 在落盘时被静默丢掉 ——
    #    runner.build_agent_report 读的正是 raw 里的这几个键，收不到就永远渲染不出
    #    「仲裁驳回记录」与「盲区」两节，驳回原因、盲区告警全部无从追溯
    #    （实测 2026-09-24：完整模式跑完报告里 A 级 0 条、且看不到任何驳回记录，
    #      M 路报的 2 条 A 级问题凭空消失且无处对账）。
    #    故改为「把 B 的仲裁出口契约里所有结构性键原样带下去」。
    for extra_key in ("citation_list", "citation_check",
                      "rejected_log", "blind_spots", "coverage_challenges",
                      "need_source_check", "source_corrections",
                      "extra_rejections"):
        if obj.get(extra_key):
            doc[extra_key] = obj[extra_key]

    try:
        (work / out["file"]).write_text(
            json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        out["error"] = f"落盘失败：{e}"

    out.update({"ok": True, "issues": issues, "raw": doc,
                "elapsed": round(time.time() - t0, 1),
                "counts": _level_counts(issues)})
    return out


def _level_counts(issues) -> dict:
    c = {"A": 0, "B": 0, "C": 0}
    for i in issues:
        lv = i.get("level", "C")
        c[lv] = c.get(lv, 0) + 1
    return c


def _run_parallel(jobs: dict, work: Path, on_stage=None, label: str = "") -> tuple:
    """jobs: {role: messages}。返回 (results, usage_dict)。

    ⚠️ 并行度是有意的：Round 1 的 6 路彼此零依赖，串行发会让墙钟变成求和而非取最大。
    """
    results = {}
    usage = ai_review._Usage()
    tick = {"n": 0}
    lock = threading.Lock()

    def _wrap(item):
        role, msgs = item
        r = _run_one(role, msgs, work, usage)
        with lock:
            tick["n"] += 1
            if on_stage:
                on_stage(f"{label}{tick['n']}/{len(jobs)} · {role}")
        return role, r

    with ThreadPoolExecutor(max_workers=min(AGENT_WORKERS, max(1, len(jobs)))) as ex:
        for role, r in ex.map(_wrap, list(jobs.items())):
            results[role] = r
    return results, usage.as_dict()


# ── 对外入口 ──────────────────────────────────────────────

def build_round1(ctx: Ctx) -> dict:
    """按模式组装 Round 1 的 agent 任务表。

    full : A1_spec / A2_spec / A1_claims / A2_claims / M_spec / M_claims（6 路）
    fast : A2_spec / A2_claims（2 路，跳过 A1 全文盲审；按 skill 定义快速模式不启用 M）
    oa   : A1_oa / A2_oa（2 路；AC 引用核查在 B 之前单独跑，因为它依赖 A1_oa 提取的引用清单）
    """
    if ctx.mode == "oa":
        return {"A1_oa": _oa_messages(ctx, "a1"), "A2_oa": _oa_messages(ctx, "a2")}
    jobs = {}
    for scope in ("spec", "claims"):
        if not any(f"{which}_{scope}" in ctx.split for which in ("src", "trans")):
            continue
        if ctx.mode != "fast":
            jobs[f"A1_{scope}"] = _a1_messages(ctx, scope)
        jobs[f"A2_{scope}"] = _a2_messages(ctx, scope)
        if ctx.mode != "fast":
            jobs[f"M_{scope}"] = _m_messages(ctx, scope)
    return jobs


def run_round1(ctx: Ctx, on_stage=None) -> dict:
    jobs = build_round1(ctx)
    results, usage = _run_parallel(jobs, ctx.work, on_stage, "AI 审阅中 ")
    return {"agents": results, "usage": usage}


def run_b(ctx: Ctx, agent_outputs: dict, mode: str, dedup_text: str = "",
          coverage_text: str = "", src_verify_text: str = "", on_stage=None) -> dict:
    if on_stage:
        on_stage("B 交叉仲裁中…")
    msgs = _b_messages(ctx, agent_outputs, dedup_text, coverage_text, src_verify_text, mode)
    results, usage = _run_parallel({"B": msgs}, ctx.work, None, "")
    return {"result": results.get("B", {}), "usage": usage}


def run_c(ctx: Ctx, sample_text: str, on_stage=None) -> dict:
    if on_stage:
        on_stage("C 抽样审计中…")
    msgs = _c_messages(ctx, sample_text)
    role = "C_spec" if "src_spec" in ctx.split or "trans_spec" in ctx.split else "C_claims"
    results, usage = _run_parallel({role: msgs}, ctx.work, None, "")
    return {"result": results.get(role, {}), "usage": usage}


def run_ac(ctx: Ctx, on_stage=None) -> dict:
    if on_stage:
        on_stage("AC 引用核查中…")
    msgs = _oa_messages(ctx, "ac")
    results, usage = _run_parallel({"AC": msgs}, ctx.work, None, "")
    return {"result": results.get("AC", {}), "usage": usage}


def load_agent_outputs(work: Path, include_c: bool = False) -> dict:
    """读回工作区里所有 agent*_issues.json（供 B 使用）。

    ⚠️ 默认**排除 C 的输出**：C 与 B 并行且零依赖，C 的 issue 不经 B 仲裁、
    由报告组装时直接并入。若把 C 塞进 B 的输入，等于让被审计者看到审计结论。
    """
    out = {}
    for p in sorted(Path(work).glob("agent*_issues.json")):
        if not include_c and p.name.startswith("agentC"):
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        role = doc.get("agent_role") or p.stem
        out[role] = {"file": p.name, "raw": doc,
                     "issues": doc.get("issues") or [],
                     "counts": _level_counts(doc.get("issues") or [])}
    return out


def _selftest() -> int:
    """不消耗额度的自检：材料装配是否正常。"""
    import tempfile
    w = Path(tempfile.mkdtemp(prefix="agents_selftest_"))
    (w / "s.txt").write_text("【0001】前記装置はテストを行う。", encoding="utf-8")
    (w / "t.txt").write_text("【0001】所述装置进行测试。", encoding="utf-8")
    split = {"src_spec": w / "s.txt", "trans_spec": w / "t.txt"}
    ctx = Ctx(w, split=split, mode="full")
    for mode in ("full", "fast", "oa"):
        ctx.mode = mode
        jobs = build_round1(ctx)
        print(f"[{mode}] roles={list(jobs)}")
        for role, msgs in jobs.items():
            n = sum(len(m["content"]) for m in msgs)
            print(f"    {role:12s} prompt_chars={n:>9,}")
    print("selftest ok")
    return 0


if __name__ == "__main__":
    sys.exit(_selftest())


_ENGLISH_NOTICE = '【方向纪律】本任务仅审阅英文→中文（English original → Chinese translation）。原文引文必须逐字复刻 English original，译文引文必须逐字复刻中文译文；字段名/JSON schema 不变，历史 ja 键仍表示英文原文，不得改成 en。said / the aforementioned 按实际先行词核查所述/前述；the 是定冠词，不能一律译为所述。结构候选仅提示风险不是结论，未命中仍须检查全部13类；保留术语补全、真实性验证、句级及段落 coverage，不得跳过。\n'

def _english_messages(messages, mono=False):
    notice = (_ENGLISH_NOTICE if not mono else
              "【方向】本流程为英文→中文，但本 M 路仅通读中文译文，禁止读取/猜测英文原文；src_text 必须为空，禁止 sentence_review。\n")
    return [dict(message, content=notice + message["content"]) for message in messages]

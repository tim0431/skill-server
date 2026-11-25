#!/usr/bin/env python3
"""
校对 AI 复核层（服务器端，依赖同目录上一级的 llm.py）

职责两块，均为「脚本层之上」的增益，且**任一失败都不得阻断脚本层**：
  1. 术语表生成：用户未提供术语表时，从原文+译文抽取术语对，写成
     count_term_occurrence / pre_scan / risk_segment_selector / align_sentences
     四个脚本能消费的 **markdown 表格**（表头含「原文」，格式见 load_terminology）。
     ⚠️ 实测：这四个脚本的 load_terminology 只认带 `|` 的表格行，纯 CSV 一律解析为 0 条
     —— 所以用户上传的 .csv 也必须转成 markdown 表格，否则术语检查全程空跑。
     normalize_terminology 因此承担「任意格式 → markdown 表格」的归一化，支持
     .csv/.tsv/.txt/.md（文本分隔）、.xlsx（标准库 zip+xml 直读，不引入依赖）、
     .docx（python-docx 读表格）、.json（数组/对象/映射三种形态）。
  2. 候选核销：脚本是规则召回，必然带假阳性。把每条候选连同**其所在段落的原文+译文**
     交给模型逐条判 成立／驳回／存疑 并定级，对应 skill 里 A2 的角色。

设计红线（沿用 skill 的禁止事项，写进系统提示）：
  - 术语以本申请既有中文用语为最高基准，不因与英文字面直译不同就判错
  - 证据不足 → uncertain，禁止臆测
  - 判驳回必须说明理由；判成立必须给出可落地的改法

成本纪律（2026-09-23 实测 token 数据）：
  - 这是推理模型：max_tokens 给小了会被 reasoning 吃光、正文被腰斩（实测 16384 全额
    被 16364 个 reasoning token 吃掉，返回截断 JSON）。故一是给足 max_tokens，
    二是抽取类任务直接关推理。
  - `thinking={"type":"disabled"}` 实测：同一输入 0 reasoning / 2.8s / 输出完整，
    对比推理开启的 16364 reasoning / 60s，省约 95% tokens。
  - 因此：术语抽取关推理；候选核销保留推理（判定类），失败再降级为关推理。
  - 截断的 JSON 不整次丢弃，用 _salvage 抽出完整条目。
  - 单任务上限：术语 1 次调用、核销 ≤MAX_CANDIDATES 条候选。
"""

import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))          # llm.py 在 proofread/ 的上一级
try:
    if not (HERE / "llm.py").is_file():
        raise ImportError("overlay 未装配本地授权 llm adapter；禁止回退原目录")
    import llm
except Exception:                              # llm.py 缺失或导入失败 → AI 层整体降级
    llm = None

# ── 预算与并发 ────────────────────────────────────────────
MAX_TERMS = 120                # 术语表条数上限
MAX_CANDIDATES = 150           # 单次任务核销的候选上限（超出部分标注「未核销」）
BATCH = 10                     # 每次调用送几条候选
WORKERS = 4                    # 核销并发
PARA_CHARS = 900               # 单侧段落截断长度
INPUT_CHARS = 300_000          # 术语抽取单侧输入上限（防超长文本打爆成本）
TERM_MAX_TOKENS = 16384
VERIFY_MAX_TOKENS = 32768

# 抽取类任务关推理：实测同一输入，推理开=16364 reasoning tokens / 60s 且把
# max_tokens 吃光导致 JSON 截断，推理关=0 reasoning / 2.8s / 输出完整、术语质量无差。
THINK_OFF = {"thinking": {"type": "disabled"}}
EXTRACT_STRATEGIES = (THINK_OFF, None)     # 先省推理，失败再开推理重试
VERIFY_STRATEGIES = (None, THINK_OFF)      # 判定类保留推理，失败降级为关推理

_ILLEGAL = re.compile(r"[|\r\n\t]")
# 脚本 load_terminology 的拆分字符：出现在译文里会把它切成分离的变体
_SPLIT_CHARS = re.compile(r"[|｜/／]")


# ── 通用 ──────────────────────────────────────────────────

def available() -> bool:
    return llm is not None and llm.available()


def health() -> dict:
    if llm is None:
        return {"available": False, "reason": "llm.py 未加载"}
    h = llm.health()
    h["available"] = bool(h.get("configured"))
    return h


def _clip(text: str, n: int = PARA_CHARS) -> str:
    """超长文本截断：头尾各取一半。

    只留开头会让长段落**尾部**的内容对模型完全不可见——实测末段【0183】的
    术语频次候选因此只能一律判「存疑（该次出现位于截断部分，无法核实）」，
    等于浪费额度。头尾各半可覆盖尾部证据。
    """
    text = text or ""
    if len(text) <= n:
        return text
    half = n // 2
    return text[:half] + f"\n……（中间略，共 {len(text)} 字）……\n" + text[-half:]


def _clean_cell(s: str) -> str:
    return _ILLEGAL.sub(" ", str(s or "")).strip()


def _loads(text: str):
    """宽松解析模型输出（允许 ``` 包裹）。失败返回 None。"""
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t).strip()
    try:
        return json.loads(t)
    except Exception:
        return None


def _salvage(text: str):
    """抢救被 max_tokens 截断的 JSON：取数组里所有完整的扁平对象。

    实测推理模型会把 max_tokens 全花在 reasoning 上、正文被腰斩，
    此时丢掉整次调用太浪费——能被解析出来的条目照样可用。
    """
    t = text or ""
    m = re.search(r'"(\w+)"\s*:\s*\[', t)
    if not m:
        return None
    items = []
    for raw in re.findall(r"\{[^{}]*\}", t[m.end():]):
        try:
            items.append(json.loads(raw))
        except Exception:
            continue
    return {m.group(1): items} if items else None


def _call_json(usage: "_Usage", messages, max_tokens: int, strategies):
    """按策略依次尝试 JSON 调用；返回解析出的对象，全失败抛 LLMError。

    每次成功得到的响应都计入 usage（重试也计费，账要如实）。
    """
    last = None
    for extra in strategies:
        try:
            r = llm.chat(messages, max_tokens=max_tokens, json_mode=True, extra=extra)
        except llm.LLMError as e:
            last = e
            continue
        usage.add(r)
        obj = _loads(r["content"])
        if obj is not None:
            return obj
        obj = _salvage(r["content"])
        if obj is not None:
            return obj
        last = llm.LLMError(
            f"输出非合法 JSON 且无法抢救（finish={r.get('finish_reason')}）")
    raise last if last else llm.LLMError("模型未返回合法 JSON")


class _Usage:
    """累计 token 用量，供报告如实标注。"""

    def __init__(self):
        self.calls = 0
        self.prompt = 0
        self.completion = 0
        self.reasoning = 0
        self.elapsed = 0.0
        self.lock = threading.Lock()

    def add(self, r):
        u = r.get("usage") or {}
        d = u.get("completion_tokens_details") or {}
        with self.lock:
            self.calls += 1
            self.prompt += u.get("prompt_tokens") or 0
            self.completion += u.get("completion_tokens") or 0
            self.reasoning += d.get("reasoning_tokens") or 0
            self.elapsed += r.get("elapsed") or 0

    def as_dict(self):
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt,
            "completion_tokens": self.completion,
            "reasoning_tokens": self.reasoning,
            "total_tokens": self.prompt + self.completion,
            "model_seconds": round(self.elapsed, 1),
        }


# ── 一、术语表 ────────────────────────────────────────────

TERM_SYS = (
    '【方向纪律】本任务仅审阅英文→中文（English original → Chinese translation）。原文引文必须逐字复刻 English original，译文引文必须逐字复刻中文译文；字段名/JSON schema 不变，历史 ja 键仍表示英文原文，不得改成 en。said / the aforementioned 按实际先行词核查所述/前述；the 是定冠词，不能一律译为所述。结构候选仅提示风险不是结论，未命中仍须检查全部13类；保留术语补全、真实性验证、句级及段落 coverage，不得跳过。\n'
    "你是英文专利说明书中译稿的术语管理者。任务：从给出的英文原文（English original）与中文译文中，\n"
    "抽取**成对出现**的术语，供后续脚本做术语一致性计数。\n"
    "\n"
    "硬性要求：\n"
    "1. 只收录在原文中**逐字出现**的英文术语，以及在译文中**逐字出现**的对应中文。\n"
    "   不要做词形归一，不要给译文里没出现过的译法。\n"
    "2. 优先收录：技术名词、机构/部件名称、方法动词短语、表示关系的专利惯用语\n"
    "   （如 said／the aforementioned／comprising／abutting／configured to 等）。\n"
    "3. 同一英文术语若译文中确实存在多种译法，用 / 分隔（如 抵接/接触）。\n"
    "   但**术语本身就含斜杠的不要收录**（如 A/D转换器、AC/DC）——下游脚本按 / 拆分\n"
    "   译文单元格，这类术语会被切断导致计数错误。\n"
    "4. 跳过纯助词、纯数字、单独的标点。\n"
    f"5. 条数控制在 40~{MAX_TERMS} 条，按对译文质量的影响从高到低排。\n"
    "\n"
    '只输出 JSON：{"terms":[{"ja":"英文原文逐字字符串（schema键ja保留）","zh":"中文","note":"类别，≤8字"}]}'
)


def extract_terminology(src_text: str, trans_text: str, out_path: Path,
                        on_stage=None) -> dict:
    """生成术语表 markdown 表格。返回 info dict（失败时 ok=False 并带回原因）。"""
    info = {"ok": False, "source": "ai", "terms": 0, "dropped": 0, "error": "",
            "usage": _Usage().as_dict()}
    if not available():
        info["error"] = "AI 未配置"
        return info
    usage = _Usage()
    if on_stage:
        on_stage("AI 抽取术语表…")

    src_in, trans_in = src_text, trans_text
    truncated = False
    if len(src_in) > INPUT_CHARS or len(trans_in) > INPUT_CHARS:
        src_in, trans_in = src_in[:INPUT_CHARS], trans_in[:INPUT_CHARS]
        truncated = True

    user = ("【英文原文（English original）】\n" + src_in + "\n\n【中文译文】\n" + trans_in
            + "\n\n请输出 JSON：{\"terms\":[{\"ja\":\"…\",\"zh\":\"…\",\"note\":\"…\"}]}")
    try:
        obj = _call_json(usage,
                         [{"role": "system", "content": TERM_SYS},
                          {"role": "user", "content": user}],
                         TERM_MAX_TOKENS, EXTRACT_STRATEGIES)
    except Exception as e:                     # 网络/解析失败一律降级
        info["error"] = str(e)[:200]
        info["usage"] = usage.as_dict()
        return info

    rows, dropped, seen = [], 0, set()
    for t in (obj.get("terms") or [])[:MAX_TERMS]:
        ja = _clean_cell(t.get("ja"))
        zh_raw = _clean_cell(t.get("zh"))
        note = _clean_cell(t.get("note"))
        if not ja or not zh_raw or ja in seen:
            dropped += 1
            continue
        # 日文侧必须在原文中逐字出现，否则脚本计数恒为 0，纯属噪声
        if ja not in src_text:
            dropped += 1
            continue
        # ⚠️ 脚本的 load_terminology 按 `| ｜ / ／` 拆分译文单元格（多译法机制），
        #    因此**术语本身含斜杠时无法表达**：例如「A/D转换器」会被拆成
        #    「A」与「D转换器」两个变体，"A" 到处都能匹配 → 频次检查全是假阳性。
        #    （2026-09-23 真实案卷实测：AI 生成的 71 条术语因此产出 166 条假候选。）
        #    既然无法安全表达，一律剔除并计入 dropped。
        if _SPLIT_CHARS.search(zh_raw):
            dropped += 1
            continue
        if zh_raw not in trans_text:
            dropped += 1
            continue
        seen.add(ja)
        rows.append((ja, zh_raw, note or "术语"))

    if not rows:
        info["error"] = "模型未给出可用的术语对"
        info["usage"] = usage.as_dict()
        return info

    out = ["| 原文 | 译文 | 备注 |", "| --- | --- | --- |"]
    out += [f"| {ja} | {zh} | {note} |" for ja, zh, note in rows]
    out_path.write_text("\n".join(out) + "\n", encoding="utf-8")

    info.update(ok=True, terms=len(rows), dropped=dropped, truncated=truncated,
                usage=usage.as_dict())
    return info


FILL_SYS = (
    '【方向纪律】本任务仅审阅英文→中文（English original → Chinese translation）。原文引文必须逐字复刻 English original，译文引文必须逐字复刻中文译文；字段名/JSON schema 不变，历史 ja 键仍表示英文原文，不得改成 en。said / the aforementioned 按实际先行词核查所述/前述；the 是定冠词，不能一律译为所述。结构候选仅提示风险不是结论，未命中仍须检查全部13类；保留术语补全、真实性验证、句级及段落 coverage，不得跳过。\n'
    "你是英文专利说明书中译稿的术语管理者。任务：为术语表里 `待补充` 的条目\n"
    "补齐**译文中实际使用的中文译法**。\n"
    "\n"
    "硬性要求：\n"
    "1. 只输出在该条目「译文线索」段落中**逐字出现**的连续字符串 ——\n"
    "   答的是「这里实际译成了什么」，**不是**「应该怎么译」。找不到就返回空串，不许猜。\n"
    "2. 译文单元格**不得含斜杠**（下游脚本按 / 拆多译法，斜杠会把术语切断导致计数错误）。\n"
    "3. 宁可留空，也不编造。\n"
    "\n"
    '只输出 JSON：{"terms":[{"ja":"英文原文逐字字符串（schema键ja保留）","zh":"实际中文译法或空串"}]}'
)


def fill_terminology(md_path: Path, src_text: str, trans_text: str,
                     on_stage=None) -> dict:
    """补齐术语表里 `待补充` 条目的译文（SKILL.md Step 1 末句的 AI 环节）。

    ⚠️ 与 `extract_terminology` 的分工：这里**不产生术语**，只把
    `confirm_terminology.py` 已定好的结构（原文 / 状态 / 译文线索）里缺译文的那几行补上。
    故必然在 Step 1 的脚本链**之后**调用，且失败不阻断 —— 留空的下游照样跳过。

    ⚠️ 落地校验与 `extract_terminology` 同一套：必须**在译文中逐字存在**
    （`zh in trans_text`）、不含斜杠拆分符、日文侧在原文中出现。编造一个译文里没有的
    「正确译法」会让 `pre_scan` 产出成片「原文 N 次 / 译文 0 次」假阳性。
    """
    info = {"ok": False, "filled": 0, "dropped": 0, "pending": 0, "error": "",
            "usage": _Usage().as_dict()}

    lines = md_path.read_text(encoding="utf-8").splitlines()
    head: list = []
    body: list = []                     # [(cells, raw)]，下标即回写下标
    todo: list = []                     # [(body 下标, 日文, 线索)]
    for raw in lines:
        ln = raw.strip()
        if not ln.startswith("|"):
            head.append(raw)
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        is_sep = bool(cells) and set(cells[0]) <= set("-: ")
        if len(cells) < 3 or cells[0] in ("原文", "术语") or is_sep:
            head.append(raw)
            continue
        if (cells[2] if len(cells) > 2 else "") == "待补充" and cells[0]:
            todo.append((len(body), cells[0], cells[3] if len(cells) > 3 else ""))
        body.append(cells)

    info["pending"] = len(todo)
    if not todo:
        info["ok"] = True
        return info
    if not available():
        info["error"] = "AI 未配置，待补充条目未补全"
        return info
    if on_stage:
        on_stage(f"补全术语表（待补充 {len(todo)} 条）…")

    usage = _Usage()
    filled: dict = {}

    def _ctx(ja: str, note: str) -> str:
        """给一条待补充术语构造上下文。

        ⚠️ **不把整篇原文/译文塞进提示词**：`confirm_terminology.py` 写下的
        「[译文线索] 【000X】<该术语所在的中文段落>」已经就是定位所需的最小证据，
        整篇送入会让一次调用变成几十万字符（大案卷实测成本失控）。
        无线索时才退回原文里该术语附近的窗口。
        """
        note = (note or "").strip()
        if note and note not in ("—", "-", "–"):
            return _clip(note, 400)
        pos = src_text.find(ja)
        if pos < 0:
            return ""
        return _clip(src_text[max(0, pos - 150):pos + 250], 400)

    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        items = "\n".join(
            f"{n + 1}. 英文术语：{ja}\n   上下文：{_ctx(ja, note) or '（无）'}"
            for n, (_bi, ja, note) in enumerate(batch))
        user = ("【英文→中文；schema 的 ja 保留并逐字回填英文原文】\n【待补充条目】\n" + items
                + "\n【English original，可能截断】\n" + _clip(src_text, INPUT_CHARS)
                + "\n【中文实际译文，可能截断】\n" + _clip(trans_text, INPUT_CHARS)
                + "\n只给译文中实际逐字存在的连续字符串；找不到留空。请输出 JSON。")
        try:
            obj = _call_json(usage,
                             [{"role": "system", "content": FILL_SYS},
                              {"role": "user", "content": user}],
                             TERM_MAX_TOKENS, EXTRACT_STRATEGIES)
        except Exception as e:                     # 单批失败不影响其余批与主流程
            info["error"] = str(e)[:200]
            continue
        got: dict = {}
        for t in (obj.get("terms") or []):
            ja = _clean_cell(t.get("ja"))
            if ja and ja not in got:
                got[ja] = _clean_cell(t.get("zh"))
        for bi, ja, _note in batch:
            zh = got.get(ja) or ""
            if (zh and not _SPLIT_CHARS.search(zh)
                    and ja in src_text and zh in trans_text):
                filled[bi] = zh
            else:
                info["dropped"] += 1

    if filled:
        for bi, cells in enumerate(body):
            zh = filled.get(bi)
            if zh:
                cells[1] = zh
                cells[2] = "确定"
        out = list(head) + ["| " + " | ".join(c) + " |" for c in body]
        md_path.write_text("\n".join(out) + "\n", encoding="utf-8")

    info.update(ok=True, filled=len(filled), usage=usage.as_dict())
    return info


# ── 单源条目独立复核（SKILL.md Step 5「单源标注与独立复核」的 LLM 环节）──
#
# 这一段治的是「B 看起来在把关、其实只有一路来源」。`flag_single_source.py` 只**识别与
# 打包**（不判断），`apply_single_source_review.py` 只**回填与分档**（不做语义判断），
# 中间那一次「不看原判理由的重判」在 skill 里由 agent 完成 —— 网页层若省掉它，
# 送审包就白打了：每条单源条目都会因为 `review_verdict` 缺失而落进 else 分支，
# 被当成「C 级规范」，等于把复核结论整档丢掉。

REVIEW_SYS = (
    '【方向纪律】本任务仅审阅英文→中文（English original → Chinese translation）。原文引文必须逐字复刻 English original，译文引文必须逐字复刻中文译文；字段名/JSON schema 不变，历史 ja 键仍表示英文原文，不得改成 en。said / the aforementioned 按实际先行词核查所述/前述；the 是定冠词，不能一律译为所述。结构候选仅提示风险不是结论，未命中仍须检查全部13类；保留术语补全、真实性验证、句级及段落 coverage，不得跳过。\n'
    "你是专利译文校对流程的**独立复核员**。交给你的条目**只有一路 agent 发现**，\n"
    "没有第二路交叉确认。**你的价值在于抓出不成立的条目** —— 倾向全盘维持等于没复核。\n"
    "\n"
    "对每一条，**不采信原判理由**，只依据给出的英文原文（English original）与中文译文重新判断：\n"
    "1. 尺子：**技术含义是否改变** > 中文顺不顺。不读原判理由、只读译文仍能准确还原\n"
    "   技术方案 → 至多 C 级；纯风格偏好（可读但拗口、语体偏好、句式欧化）→ `撤销`。\n"
    "2. 三类高发误判，须逐条排查：\n"
    "   ① 把风格偏好当缺陷、断言强度失控（「不知所云」「句子不通」「无法唯一确定」）；\n"
    "   ② 把**源自原文**的表述当译文缺陷（原文就这么写，译文只是照译）；\n"
    "   ③ 原判引用的中文与实际译文不符。\n"
    "3. verdict 三选一：`维持`（确属缺陷且级别恰当）／`降级`（问题存在但级别偏高或\n"
    "   类型标错，**必须**给 new_level）／`撤销`（不构成译文缺陷）。\n"
    "4. `quote_check`：原判引用的中文片段是否**逐字**存在于译文\n"
    "   （填「通过」「引文有误」或「未引用」）。\n"
    "5. `src_check`：原文是否支持该主张（填「原文支持」「原文不支持」「无法判定」）。\n"
    "6. 权项条目另给 `scope_risk`：按原建议修改是否影响保护范围（会 / 不会 / 说不清）。\n"
    "7. 原文类条目（该批主张的是「原文自身有误」而非译文有误）另给 `source_correct`：\n"
    "   原文是否真如描述所述（是 / 否）。\n"
    "8. `min_fix`：最小修改建议，只改必要字词；`撤销` 时留空。\n"
    "9. 不得新增送审包之外的条目。\n"
    "\n"
    "**必须原样回填 `id`**：每条标题形如 `## [C-3] 【0006】（原级别 C·中文语体）`，\n"
    "   该条的 `id` 就是 `C-3`，照抄即可。\n"
    "   ⚠️ **不要**改成位置号（`【0006】` 里的 6、`权2` 里的 2、`## 1.` 里的 1 都不是 id）。\n"
    "   回填错 id 会让复核结论张冠李戴到别的条目上，比不复核更坏。\n"
    "\n"
    '只输出 JSON：{"reviews":[{"id":"C-3","seq":3,"verdict":"维持|降级|撤销",'
    '"new_level":"A|B|C|—","reason":"逐字依据+判断","min_fix":"最小修改建议",'
    '"quote_check":"通过|引文有误|未引用",'
    '"src_check":"原文支持|原文不支持|无法判定","scope_risk":"…","source_correct":"是|否"}]}'
)

# 复核结论词表归一。
# ⚠️ 送审包抬头（`flag_single_source.HEADER`）让复核员答「成立」，而
# `apply_single_source_review.py` 的 tier 分支判的是 `verdict == "维持"` ——
# 照抬头字面作答会**一条也匹配不上**，每条单源条目都被推进 else 分支当成
# 「C 级规范」，复核结论整档丢失且不报错（典型的静默降级）。
# 这里做唯一一次归一到脚本真正认得的三个词。
_VERDICT_ALIAS = {"维持": "维持", "成立": "维持", "降级": "降级",
                  "撤销": "撤销", "建议不改": "撤销", "不改": "撤销"}
_LEVELS = ("A", "B", "C")
REVIEW_BATCH = 12              # 每次调用送几条（送审包条目多，整包一次易被 max_tokens 腰斩）


def split_bundle(text: str) -> tuple:
    """把送审包切成 (抬头, [(seq, 条目正文)])。

    条目以 `## N. ` 开头（`flag_single_source.write_bundle` 的固定格式）。
    抬头含复核要求与背景，每次调用都要带上。
    """
    head: list = []
    entries: list = []
    cur_seq = None
    cur: list = []
    for ln in (text or "").splitlines():
        m = re.match(r"^##\s+(\d+)\.\s", ln)
        if m:
            if cur_seq is not None:
                entries.append((cur_seq, "\n".join(cur).rstrip()))
            cur_seq = int(m.group(1))
            cur = [ln]
            continue
        if cur_seq is None:
            head.append(ln)
        else:
            cur.append(ln)
    if cur_seq is not None:
        entries.append((cur_seq, "\n".join(cur).rstrip()))
    return "\n".join(head).strip(), entries


def review_single_source(bundle_path: Path, pack: str, on_stage=None) -> dict:
    """对一份送审包做独立复核。返回 {ok, pack, reviews, calls, error, usage}。

    ⚠️ 只送**送审包内容本身**（内含该位置的英文原文（English original）与中文译文全文），**不给原判 agent
    的其他输出** —— 复核员一旦看到「别的 agent 也报了同一处」，就会从「独立重判」
    退化成「附和原判」，而这一步的全部价值恰恰在于抓出不成立的条目。

    ⚠️ **条目编号必须换成不会与位置号混淆的形式**（`[C-3]` 而不是 `seq 3`）。
    `apply_single_source_review.build_review_map()` 是**按 seq 排序后逐位对齐**
    索引里的 issue_id 的，所以「哪条结论属于哪条 issue」全靠 seq。而送审包的条目标题
    里同时有「`## N.` 序号」和「`【0006】` 段号」两个数字，实测模型**会拿段号当 seq**
    （夹具实测：`bundle_C` 的条目 `## 1. 【0006】` 与 `## 2. 【0001】`，模型回的是
    seq=1／seq=6 —— 于是两条结论**互换**，且因为两条 verdict 恰好相同，从统计上
    完全看不出来）。改用 `pack-N` 形式的 id 后无歧义；`seq` 仍照写，供脚本消费。

    ⚠️ 按 `REVIEW_BATCH` 分批：整包一次送（大案卷实测单包可达 30+ 条）会让输出被
    `max_tokens` 腰斩，少回一条后面全部错位。
    """
    info = {"ok": False, "pack": pack, "reviews": [], "calls": 0,
            "batches": 0, "error": "", "usage": _Usage().as_dict()}
    try:
        text = bundle_path.read_text(encoding="utf-8")
    except OSError as e:
        info["error"] = f"读送审包失败：{type(e).__name__}"
        return info
    head, entries = split_bundle(text)
    if not entries:
        info["error"] = "送审包无可解析条目"
        return info
    if not available():
        info["error"] = "AI 未配置，单源条目未复核"
        return info
    if on_stage:
        on_stage(f"独立复核单源条目（{pack} 包 · {len(entries)} 条）…")

    usage = _Usage()
    got: dict = {}
    errs: list = []
    for i in range(0, len(entries), REVIEW_BATCH):
        chunk = entries[i:i + REVIEW_BATCH]
        info["batches"] += 1
        want = {f"{pack}-{n}": n for n, _b in chunk}
        blocks = [f"## [{pack}-{n}]" + re.sub(r"^##\s+\d+\.\s*", " ", b, count=1)
                  for n, b in chunk]
        user = ((head + "\n\n") if head else "") + "\n\n".join(blocks) + \
            ("\n\n---\n请按上面的要求逐条复核，`id` 原样回填方括号里的编号"
             f"（{ '、'.join(want) }），`seq` 填该 id 短横线后的数字，输出 JSON。")
        user = '【方向纪律】本任务仅审阅英文→中文（English original → Chinese translation）。原文引文必须逐字复刻 English original，译文引文必须逐字复刻中文译文；字段名/JSON schema 不变，历史 ja 键仍表示英文原文，不得改成 en。said / the aforementioned 按实际先行词核查所述/前述；the 是定冠词，不能一律译为所述。结构候选仅提示风险不是结论，未命中仍须检查全部13类；保留术语补全、真实性验证、句级及段落 coverage，不得跳过。\n' + user
        try:
            obj = _call_json(usage,
                             [{"role": "system", "content": REVIEW_SYS},
                              {"role": "user", "content": user}],
                             VERIFY_MAX_TOKENS, VERIFY_STRATEGIES)
        except Exception as e:                 # 单批失败不吞掉整包
            errs.append(str(e)[:120])
            continue
        for r in (obj.get("reviews") or []):
            if not isinstance(r, dict):
                continue
            seq = want.get(str(r.get("id") or "").strip())
            if seq is None:
                # 兼容：模型没回 id（或回了旧版提示词里的 seq）时，只接受**落在本批范围内**
                # 的 seq。越界的（如把段号 6 当 seq）一律丢弃 —— 宁可留空让
                # 「已复核 X / 未复核 Y」如实变红，也不要张冠李戴。
                try:
                    s = int(str(r.get("seq")).strip())
                except (TypeError, ValueError):
                    s = None
                if not str(r.get("id") or "").strip() and s in set(want.values()):
                    seq = s
                else:
                    errs.append(f"id={r.get('id')!r} seq={r.get('seq')!r} 不在本批内（已丢弃）")
                    continue
            verdict = _VERDICT_ALIAS.get(str(r.get("verdict") or "").strip())
            if not verdict:
                errs.append(f"{pack}-{seq} verdict 无法识别")
                continue
            lv = str(r.get("new_level") or "").strip().upper()[:1]
            item = {
                "seq": seq, "verdict": verdict,
                "new_level": lv if lv in _LEVELS else "—",
                "reason": _clean_cell(r.get("reason")),
                "min_fix": _clean_cell(r.get("min_fix")),
                "quote_check": _clean_cell(r.get("quote_check")),
                "src_check": _clean_cell(r.get("src_check")),
            }
            if r.get("scope_risk"):
                item["scope_risk"] = _clean_cell(r["scope_risk"])
            if r.get("source_correct"):
                item["source_correct"] = _clean_cell(r["source_correct"])
            got.setdefault(seq, item)

    reviews = [got[k] for k in sorted(got)]
    info.update(ok=bool(reviews), reviews=reviews, calls=usage.calls,
                usage=usage.as_dict())
    missing = [n for n, _b in entries if n not in got]
    if missing:
        info["error"] = f"有 {len(missing)} 条未回结论：{missing[:8]}"
    elif errs:
        info["error"] = "；".join(errs[:3])
    return info


# ── 用户上传术语表的格式归一化 ────────────────────────────

TEXT_EXTS = (".csv", ".tsv", ".txt", ".md")
BINARY_EXTS = (".xlsx", ".docx", ".json")
TERM_EXTS = TEXT_EXTS + BINARY_EXTS

# 表头识别：只在首行做包含匹配（避免误杀真术语，如「原文書」）
_H_JR = ("原文", "英文", "English", "日文", "日语", "原語", "术语")
_H_ZH = ("译文", "中文", "汉语", "訳文", "术语")
# 精确匹配的表头词（任意行都跳过）
_E_JR = {"英文", "english", "en", "original", "原文", "日文", "日语", "ja", "jp", "source", "原語", "术语", "原文（日）"}
_E_ZH = {"译文", "中文", "汉语", "zh", "cn", "target", "訳文", "中文译文", "术语"}


def _read_text_any(path: Path):
    """按常见中文/日文编码依次尝试读文本；全失败返回 None。"""
    for enc in ("utf-8-sig", "utf-8", "cp932", "shift_jis", "gb18030", "utf-16"):
        try:
            return path.read_text(encoding=enc)
        except (UnicodeDecodeError, OSError):
            continue
    return None


def _col_idx(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n


def _xlsx_rows(path: Path):
    """用标准库直读 .xlsx（zip + sheet xml）。

    刻意不引入 openpyxl：服务器上没装，且这个项目一直保持「runner 侧零第三方依赖」，
    术语表只取前两列文本，没必要为此背一个包。取第一个 worksheet。
    """
    import zipfile
    import xml.etree.ElementTree as ET
    NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    rows = []
    with zipfile.ZipFile(str(path)) as z:
        names = z.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(f"{NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{NS}t")))
        sheet = next((n for n in sorted(names)
                      if re.match(r"xl/worksheets/sheet\d+\.xml$", n)), None)
        if not sheet:
            return rows
        for r in ET.fromstring(z.read(sheet)).iter(f"{NS}row"):
            cells = {}
            for c in r.findall(f"{NS}c"):
                ref = re.match(r"([A-Z]+)", c.get("r") or "")
                if not ref:
                    continue
                t = c.get("t")
                v, istr = c.find(f"{NS}v"), c.find(f"{NS}is")
                if t == "s" and v is not None and (v.text or "").strip().isdigit():
                    i = int(v.text)
                    val = shared[i] if 0 <= i < len(shared) else ""
                elif istr is not None:
                    val = "".join(x.text or "" for x in istr.iter(f"{NS}t"))
                elif v is not None:
                    val = v.text or ""
                else:
                    val = ""
                cells[_col_idx(ref.group(1))] = val.strip()
            if cells:
                rows.append([cells[k] for k in sorted(cells)])
    return rows


def _docx_rows(path: Path):
    """优先读 Word 表格；无表格则按段落文本分列。"""
    rows = []
    try:
        import docx
    except Exception:
        return rows
    d = docx.Document(str(path))
    for tb in d.tables:
        for r in tb.rows:
            cells = [c.text.strip() for c in r.cells]
            if len(cells) >= 2:
                rows.append(cells)
    if not rows:
        for p in d.paragraphs:
            s = p.text.strip()
            if s:
                rows.append([c.strip() for c in re.split(r"[,\t;|]", s) if c.strip()])
    return rows


def _json_rows(path: Path):
    """接受 [["原","译"],…] / [{"原文":…,"译文":…},…] / {"原":"译",…} 三种形态。"""
    text = _read_text_any(path)
    if text is None:
        return []
    data = json.loads(text)
    rows = []

    def from_item(it):
        if isinstance(it, (list, tuple)) and len(it) >= 2:
            rows.append([str(it[0]), str(it[1])])
        elif isinstance(it, dict):
            vals = list(it.values())
            if len(vals) >= 2:
                rows.append([str(vals[0]), str(vals[1])])

    if isinstance(data, list):
        for it in data:
            from_item(it)
    elif isinstance(data, dict):
        if data and all(isinstance(v, str) for v in data.values()):
            rows = [[str(k), str(v)] for k, v in data.items()]
        else:
            for v in data.values():
                if isinstance(v, list):
                    for it in v:
                        from_item(it)
    return rows


def _pairs_from_rows(rows):
    """行 → (原文, 译文) 对；跳过表头与残缺行。"""
    pairs = []
    for idx, cells in enumerate(rows or []):
        cells = [_clean_cell(c) for c in (cells or [])]
        if len(cells) < 2:
            continue
        ja, zh = cells[0], cells[1]
        if not ja or not zh:
            continue
        if ja in _E_JR or zh in _E_ZH:                    # 精确表头，任意行跳过
            continue
        if idx == 0 and (any(h in ja for h in _H_JR) or any(h in zh for h in _H_ZH)):
            continue
        pairs.append((ja, zh))
    return pairs


def normalize_terminology(src_path: Path, out_path: Path) -> dict:
    """把用户上传的术语表统一成脚本能读的 markdown 表格。

    脚本的 load_terminology 只解析 `| a | b |` 形式的表格行；任何格式直接喂进去
    都会解析出 0 条、且脚本不报错——表现为「术语检查全程无输出」。
    因此这里做「任意格式 → markdown 表格」的归一化。
    """
    src_path = Path(src_path)
    ext = src_path.suffix.lower()
    info = {"ok": False, "rows": 0, "converted": False, "error": "", "fmt": ext.lstrip(".")}

    if ext in TEXT_EXTS:
        text = _read_text_any(src_path)
        if text is None:
            info["error"] = "术语表读取失败：无法按文本解码"
            return info
        # 已经是 markdown 表格 → 原样使用（顺带数一下条目，供前端/报告显示）
        n = 0
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("|") and ("原文" in s or "日文" in s or "英文" in s or "english" in s.lower()):
                n = sum(1 for x in text.splitlines()
                        if x.strip().startswith("|") and "---" not in x)
                info.update(ok=True, converted=False, rows=max(0, n - 1))
                if Path(out_path).resolve() != src_path.resolve():
                    Path(out_path).write_text(text, encoding="utf-8")
                return info
        rows = []
        for raw in text.splitlines():
            line = raw.strip().lstrip("\ufeff")
            if not line or line.startswith("#"):
                continue
            rows.append([c.strip().strip('"').strip("'")
                         for c in re.split(r"[,\t;]", line)])
    elif ext == ".xlsx":
        try:
            rows = _xlsx_rows(src_path)
        except Exception as e:
            info["error"] = f"Excel 读取失败：{str(e)[:80]}"
            return info
    elif ext == ".docx":
        try:
            rows = _docx_rows(src_path)
        except Exception as e:
            info["error"] = f"Word 读取失败：{str(e)[:80]}"
            return info
    elif ext == ".json":
        try:
            rows = _json_rows(src_path)
        except Exception as e:
            info["error"] = f"JSON 读取失败：{str(e)[:80]}"
            return info
    elif ext == ".xls":
        info["error"] = "不支持旧版 .xls，请在 Excel 中另存为 .xlsx 后重试"
        return info
    else:
        info["error"] = f"不支持的术语表格式：{ext or '无扩展名'}"
        return info

    if not rows:
        info["error"] = "术语表未解析出内容（Excel/Word 请把术语放在前两列）"
        return info

    pairs = _pairs_from_rows(rows)
    if not pairs:
        info["error"] = "术语表未解析出可用条目（需两列：原文, 译文）"
        return info

    out = ["| 原文 | 译文 | 备注 |", "| --- | --- | --- |"]
    out += [f"| {ja} | {zh} | 用户上传 |" for ja, zh in pairs]
    out_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    info.update(ok=True, rows=len(pairs), converted=True)
    return info


# ── 二、候选核销 ──────────────────────────────────────────

VERIFY_SYS = (
    '【方向纪律】本任务仅审阅英文→中文（English original → Chinese translation）。原文引文必须逐字复刻 English original，译文引文必须逐字复刻中文译文；字段名/JSON schema 不变，历史 ja 键仍表示英文原文，不得改成 en。said / the aforementioned 按实际先行词核查所述/前述；the 是定冠词，不能一律译为所述。结构候选仅提示风险不是结论，未命中仍须检查全部13类；保留术语补全、真实性验证、句级及段落 coverage，不得跳过。\n'
    "你是英文专利申请文件中文译文的校对复核专家。确定性脚本已用规则扫出若干"
    "「候选问题」，你的任务是**逐条核实候选是否真的成立**。\n"
    "\n"
    "判定纪律（逐条遵守）：\n"
    "1. 只能依据给你的原文段落与译文段落判断；不得引入外部资料，不得臆测未给出的上下文。\n"
    "2. 证据不足、或需要看别的段落才能判断 → 判 uncertain，不要猜。\n"
    "3. 译文术语若承袭了本申请自身的中文用语，即使与英文字面直译不同也**不判问题**"
    "——本申请既有用语优先级最高，改动它反而有超范围风险。\n"
    "4. 虚词用法（所述／的／及／或）、习惯性表达的个人偏好差异，不构成问题；"
    "仅当同段内自相矛盾或与原文语义不符时才算问题。\n"
    "5. 判 rejected 必须在 reason 里说清「为什么不是问题」。\n"
    "6. 判 confirmed 必须给出可直接落地的 suggestion（写成「把 X 改为 Y」），"
    "确实无需具体改法时留空字符串。\n"
    "7. level 只按影响程度定：A＝影响技术含义／保护范围／法律效力；"
    "B＝术语或表述错误但不改变技术含义；C＝可改进的表达、风格统一。\n"
    "8. 脚本给出的是规则召回，允许有假阳性——不要为了迎合脚本而勉强判成立。"
)


def _cand_block(i: int, c: dict) -> str:
    lines = [f"{i}) 候选编号：{c['id']}",
             f"   来源脚本：{c.get('script','')}（{c.get('script_cn','')}）",
             f"   脚本判定：severity={c.get('severity','')}"
             + (f"，类型={c.get('kind')}" if c.get("kind") else ""),
             f"   脚本描述：{_clip(c.get('detail',''), 300)}"]
    if c.get("src_unit"):
        lines.append(f"   --- 原文段落（{c.get('loc_label','')}）---\n{_clip(c['src_unit'])}")
    if c.get("trans_unit"):
        lines.append(f"   --- 译文段落（{c.get('loc_label','')}）---\n{_clip(c['trans_unit'])}")
    if not c.get("src_unit") and not c.get("trans_unit"):
        if c.get("src_snippet"):
            lines.append(f"   --- 原文片段 ---\n{_clip(c['src_snippet'], 300)}")
        if c.get("trans_snippet"):
            lines.append(f"   --- 译文片段 ---\n{_clip(c['trans_snippet'], 300)}")
    return "\n".join(lines)


def _verify_batch(batch, idx_base, usage, on_stage, done_box):
    head = ("【英文→中文；引用英文原文与中文译文必须逐字；schema 不变】\n【核对任务】下面是需要核实的候选问题清单，逐条给出结论。\n\n"
            + "\n\n".join(_cand_block(idx_base + i + 1, c) for i, c in enumerate(batch))
            + "\n\n【输出要求】\n"
              '只输出 JSON：{"results":[{"id":"候选编号原样回填","verdict":"confirmed|rejected|uncertain",'
              '"level":"A|B|C","reason":"≤60字","suggestion":"≤80字，无则空串"}]}\n'
              "必须覆盖全部候选，不得新增或遗漏。")
    try:
        obj = _call_json(usage,
                         [{"role": "system", "content": VERIFY_SYS},
                          {"role": "user", "content": head}],
                         VERIFY_MAX_TOKENS, VERIFY_STRATEGIES)
    except Exception as e:
        with done_box["lock"]:
            done_box["errors"].append(str(e)[:160])
            done_box["done"] += len(batch)
        if on_stage:
            on_stage(f"AI 核销中 {done_box['done']}/{done_box['total']}")
        return {}

    ids = {c["id"] for c in batch}
    out = {}
    for r in (obj.get("results") or []):
        cid = str(r.get("id") or "").strip()
        if cid not in ids:
            continue
        verdict = str(r.get("verdict") or "").strip().lower()
        if verdict not in ("confirmed", "rejected", "uncertain"):
            verdict = "uncertain"
        level = str(r.get("level") or "").strip().upper()[:1]
        if level not in ("A", "B", "C"):
            level = ""
        out[cid] = {
            "verdict": verdict,
            "level": level,
            "reason": _clean_cell(r.get("reason"))[:200],
            "suggestion": _clean_cell(r.get("suggestion"))[:200],
        }
    with done_box["lock"]:
        done_box["done"] += len(batch)
    if on_stage:
        on_stage(f"AI 核销中 {done_box['done']}/{done_box['total']}")
    return out


def verify_candidates(candidates, on_stage=None) -> dict:
    """逐批核实候选。返回 {"verdicts":{id:...}, "usage":..., "errors":[...], "skipped":n}"""
    res = {"verdicts": {}, "usage": _Usage().as_dict(), "errors": [], "skipped": 0,
           "total": len(candidates)}
    if not candidates:
        return res
    if not available():
        res["errors"].append("AI 未配置")
        res["skipped"] = len(candidates)
        return res

    usage = _Usage()
    # ⚠️ 额度必须按严重度分配，不能直接切片。
    #    脚本按自己的顺序产出候选，C 级（如逐句结构风险）动辄上千条，直接 todo=candidates[:N]
    #    会把全部额度吃在 C 级噪声上，A/B 级（真正影响保护范围的）一条都核销不到。
    #    2026-09-23 真实案卷实测：837 条候选、150 条额度全被 C 级占用，11 条 B 级全部未核销。
    #    sorted 是稳定排序 → 同severity 内保持脚本原有顺序。
    _rank = {"A": 0, "B": 1, "C": 2}
    ordered = sorted(candidates,
                     key=lambda c: _rank.get(str(c.get("severity") or "C").strip().upper()[:1], 3))
    todo = ordered[:MAX_CANDIDATES]
    res["skipped"] = len(candidates) - len(todo)
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    box = {"done": 0, "total": len(todo), "errors": [], "lock": threading.Lock()}
    if on_stage:
        on_stage(f"AI 核销中 0/{len(todo)}")

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(_verify_batch, b, 0, usage, on_stage, box) for b in batches]
        for f in futs:
            res["verdicts"].update(f.result())

    res["usage"] = usage.as_dict()
    res["errors"] = box["errors"][:3]
    return res


SCRIPT_CN = {
    "deterministic_checks": "数字/编号确定性检查",
    "detect_jp_chars": "日文汉字残留检测",
    "check_antecedent": "所述引用基础检查",
    "align_sentences": "句级对齐/漏译缺口",
    "pre_scan": "句式与译法预扫描",
    "count_term_occurrence": "术语频次一致性",
    "detect_structure_risks": "日→中结构风险预筛",
}


def script_cn(name: str) -> str:
    return SCRIPT_CN.get(name, name)

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""段落（说明书段）起始标记的唯一实现 + 无段号文本的自动补号。

为什么要有这个模块
------------------
与 claim_mark.py 是同一个病。原先 runner.py 与 9 个脚本各写了一份
「按【00XX】切段」的实现，**返回类型有 5 种、回退行为有 3 种**：

  脚本                        返回          无段号时
  --------------------------  ------------  ------------------------------
  align_sentences.py          dict          静默回退「非空块 1..N」
  deterministic_checks.py     dict          静默回退「非空块 1..N」
  detect_jp_chars.py          dict          静默回退「非空块 1..N」
  build_review_data.py        dict[int,str] 无回退 → {}
  detect_structure_risks.py   list          无回退 → []
  count_term_occurrence.py    list          无回退 → []
  pre_scan.py                 list          无回退 → []
  risk_segment_selector.py    list          无回退 → 整篇记「段号 0」
  runner.py（报告侧）          list          无回退 → []

上表 8 个脚本已于 2026-09-24 全部改走本模块。**oa_numbering.py 刻意不改**：
它是「给没段号的文稿加段号」的**编号工具**（分段口径是空行优先，针对 OA
通知书排版），不是解析工具；本模块的补号口径是「非空行 + 标题行并入上一段」，
两者服务不同输入，合并反而会互相伤害。

后果（2026-09-24 用户实跑一次即命中，中→日方向、中文原文无段号）：
  · 回退的那几个**静默产出假数据**——`align_sentences` 交 431 行、`deterministic_checks`
    交 100 行，编号与对侧完全不对齐，但流程全绿、零告警；
  · 不回退的那几个**报 rc=2**——`count_term_occurrence` / `detect_structure_risks`
    的上游文件没产出，把下游 briefing 拖成 FileNotFoundError（用户唯一看到的「报错」）；
  · `pre_scan` 只认【NNNN】且无守卫 → **0 行，静默**；
  · 报告侧 `runner.parse_paragraphs` 解析出 0 段 → 说明书「原文」列整列空白。

「有的脚本回退、有的脚本报错」是最坏组合：回退的产出看似正常的假数据，
报错的才让人知道有问题。故统一到本模块。

本模块做两件事
--------------
1. **认段号**：唯一样式表 + 单调性校验（防误认正文里的 `[1]` 之类），
   全角/半角数字都认（日文原稿主流是【０００１】，`\\d` 能匹配但 int() 前需归一）。
2. **补段号**：原文没段号时（**CN 提交稿的常态**——段号是公布时才加的），
   按「非空行 = 一段」补，并把「标题行 / <小标题> / 图N 列表行」并入**上一段**，
   这一口径与「带号文本里未标号的行本来就归上一段」的既有语义一致。

⚠️ 补出来的段号是**合成段号**，不是原文段号。normalize_pair() 会把这件事
   记在 confidence / notes 里，报告必须据此标注，绝不能让人误当原文段号引用。

对外 API
--------
    parse(text, autonumber=True)     -> ParaResult
    split(text, autonumber=True)     -> [(段号, 段全文)]      多数脚本用这个
    as_dict(res, body=True)          -> {段号: 正文}
    normalize_pair(src, trans)       -> 两侧用同一个段号空间重写文本
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError
import textnorm

import re

import claim_mark       # 权项起始标记的唯一实现（自动分块时用来强制断段）

# ── 段号样式（按可靠性排序，越靠前越优先）──────────────────
# 【0001】日文原稿主流（实测量：全角）｜[0001] 中文公布文本｜〔0001〕少见
# 数字类用 [0-9０-９] 显式列出：`\d` 虽能匹配全角，但显式更清楚，且
# 本模块**不**对全文做全角→半角 translate（那是既有两个脚本的副作用：
# 它们连正文里的全角数字一起改了，属内容污染，见 SKILL.md 的「入口契约」）。
_DIGIT = r"[0-9０-９]"
_STYLE_DEFS = (
    ("corner", r"^\s*【\s*(" + _DIGIT + r"{1,4})\s*】"),
    ("bracket", r"^\s*\[\s*(" + _DIGIT + r"{1,4})\s*\]"),
    ("corner2", r"^\s*〔\s*(" + _DIGIT + r"{1,4})\s*〕"),
)
_FW = textnorm.FW_DIGITS

# 说明书里的固定标题（中日英）。这些行不带段号，且按既有语义归**上一段**。
HEADINGS = frozenset({
    # 中
    "技术领域", "背景技术", "发明内容", "发明所要解决的课题", "发明所要解决的技术问题", "发明所要解决的问题",
    "用于解决问题的手段",
    "用于解决课题的手段", "用于解决技术问题的手段", "发明效果", "发明的效果",
    "附图说明", "图面说明", "具体实施方式", "实施例", "符号说明", "现有技术文献",
    "专利文献", "非专利文献", "相关申请", "优先权", "摘要", "权利要求书", "说明书",
    "技术方案", "有益效果", "实施方式", "发明所属的技术领域", "序列表",
    # 日
    "技術分野", "背景技術", "発明の概要", "発明が解決しようとする課題",
    "課題を解決するための手段", "発明の効果", "図面の簡単な説明",
    "発明を実施するための形態", "符号の説明", "実施例", "特許文献", "非特許文献",
    # 英
    "TECHNICAL FIELD", "BACKGROUND", "SUMMARY", "BRIEF DESCRIPTION OF THE DRAWINGS",
    "DETAILED DESCRIPTION", "DESCRIPTION OF EMBODIMENTS", "REFERENCE SIGNS LIST",
    "CLAIMS", "ABSTRACT",
})

# 不以这些标点结尾的行按「标题行」处理（头部标题区判定用）
_TIGHT_END = ("。", "．", ".", "！", "？", "!", "?", "：", ":", "；", ";", "，", ",", "、")
_BARE_WRAP = re.compile(r"^[<＜>＞【】〔〕].{0,30}[<＜>＞【】〔〕]$")


def _to_int(s):
    return int(s.translate(_FW))


# ── 认段号 ─────────────────────────────────────────────────

def pick_style(lines):
    """在若干候选样式里挑出**真正在用**的那一个。

    只看「命中数最多」会把正文里的偶然写法认成段号，故加两道闸：
      1. 命中数 ≥ 3；
      2. 命中到的段号**单调不减**（允许跳号，至少 80% 递增）——正文里
         东一处 `[1]`、西一处 `[2]` 的偶然引用过不了这一关。

    返回 (样式名, 编译好的正则, 命中数)；都不满足返回 None。
    """
    best = None
    for name, pat in _STYLE_DEFS:
        rx = re.compile(pat)
        nums = []
        for ln in lines:
            m = rx.match(ln)
            if m:
                nums.append(_to_int(m.group(1)))
        if len(nums) < 3:
            continue
        up = sum(1 for a, b in zip(nums, nums[1:]) if b >= a)
        if len(nums) > 1 and up / (len(nums) - 1) < 0.8:
            continue
        if best is None or len(nums) > best[2]:
            best = (name, rx, len(nums))
    return best


def match_mark(line, rx):
    """返回 (段号, 标记结束位置)；不命中返回 None。"""
    m = rx.match(line)
    if not m:
        return None
    return _to_int(m.group(1)), m.end()


# ── 无段号时的自动分块 ─────────────────────────────────────
# 校准依据（真实文本，真值＝原文自带的段号数）：
#   规则                        227976(zh)  227976(ja)  231812(zh)
#                              真值 184     真值 184     真值 145
#   空行分块                        15          198          28
#   短行并入上一段                  +112        +127        +133
#   贪婪合并到句末标点（本方案）      +18         +27          +7
# 结论：**专利正文段几乎都以句末标点收尾，标题行不会** —— 这条性质比行长可靠。
_END_PUNCT = ("。", "．", ".", "！", "？", "!", "?")
_STRUCT_HEAD = re.compile(r"^(?:图|表|Fig(?:ure)?\.?|Table)\s*[0-9０-９]")


def _starts_claim(s):
    """这一行是否是新权项的起始行（走 claim_mark 的唯一口径，不另写正则）。

    不分段的话，权利要求书整块会被并进最后一段 —— 权项正文常以「；」收尾，
    不给句末标点，贪婪合并会一路吞下去。
    """
    try:
        return bool(claim_mark.match_claim(s))
    except Exception:                                   # noqa: BLE001
        return False


def _headish(s):
    """头部行判定：文档标题、发明名称、首个章节标题都算。"""
    s = s.strip()
    if not s:
        return True
    if s in HEADINGS:
        return True
    if _BARE_WRAP.match(s):
        return True
    # 文档标题「说     明     书」字间有空格，去掉空白后判断
    if re.sub(r"\s+", "", s) in ("说明书", "摘要", "说明书摘要", "权利要求书",
                                 "明細書", "要約", "特許請求の範囲"):
        return True
    return len(s) <= 40 and not s.endswith(_TIGHT_END)


def _split_title_head(lines):
    """切出开头的标题区（【0001】之前的内容）。

    带号文本里「【0001】之前」就是标题区（说 明 书 / 发明名称 / 技术领域），
    无号文本必须认同一件事，否则标题会各占一段，把整篇顺序对齐整体推移 2~3 段。
    遇到第一段「像正文」的行就停（正文一般以句末标点收尾）。

    返回 (标题行列表, 正文起始下标)。⚠️ 不能拿 len(标题行) 当下标——中间有空行。
    """
    head, start = [], 0
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        if _headish(s):
            head.append(s)
            continue
        start = i
        break
    else:
        start = len(lines)
    return head, start


def autonumber_units(text):
    """无段号文本 → 段落列表（已 strip，不含段号、不含标题区）。

    规则：**贪婪合并到某行以句末标点收尾为止**（一段 = 连续行，直到出现句末
    标点）；图N/表N/【…】/<…> 这类结构行不断段；权项起始行强制断段。
    校准数据见上方常量注释（偏差从 +112 降到 +18）。
    """
    units, buf = [], []
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue
        # v4.2.5：权项起始行的判断**必须排在「句末标点」之前**。
        # 旧顺序下，中文权项以「。」收尾时会被并进上一段（实测 3 条权项→2 段，
        # 段号整体错位且无告警）。权项起始行无论有无标点，都要先断前段再起新段。
        if _starts_claim(s) and buf:
            units.append("\n".join(buf))
            buf = [s]
            if s.endswith(_END_PUNCT):
                units.append("\n".join(buf))
                buf = []
            continue
        buf.append(s)
        # 仅无句末标点的短标题式结构行（如单独一行「图1」「Fig. 1」「表1 组成」）不断段；
        # 「图1是表示…的图。」这类以句末标点收尾的完整句必须正常断段，防 11 行附图说明并成巨段致对齐漂移
        if (_STRUCT_HEAD.match(s) and not s.endswith(_END_PUNCT)) or _BARE_WRAP.match(s):
            continue
        if s.endswith(_END_PUNCT):
            units.append("\n".join(buf))
            buf = []
            continue
    if buf:
        if units:
            units[-1] = units[-1] + "\n" + "\n".join(buf)
        else:
            units.append("\n".join(buf))
    return units


# ── 主解析 ────────────────────────────────────────────────

class ParaResult:
    """parse() 的返回值。

    units    [(段号, 段全文含标记)] —— 原文自带段号时保留原标记
    bodies   [(段号, 段正文)]       —— 去掉首行标记
    numbered 原文是否自带段号（False 表示段号是现在补的）
    style    命中的样式名 / None
    preamble 第一个段号标记之前的正文（标题、发明名称等）
    """

    __slots__ = ("units", "bodies", "numbered", "style", "preamble")

    def __init__(self, units, numbered, style, preamble=""):
        self.units = units
        self.bodies = [(no, _strip_mark(t, style)) for no, t in units]
        self.numbered = numbered
        self.style = style
        self.preamble = preamble

    def __len__(self):
        return len(self.units)

    def __bool__(self):
        return bool(self.units)


def _strip_mark(text, style=None):
    """去掉段首的段号标记（标记与正文可能同行）。

    v4.2.0：style="mixed"（回退路径逐行认标记）不是 _STYLE_DEFS 里的样式名，
    按原名过滤会得到空模式表 → **标记剥不掉** → 段号数字混进正文，
    被 align_sentences 当锚点（`N:1`），两侧都含「【0001】」于是假性高置信，
    低置信配对与 needs_review 全被吃掉（实测 regress_align 5 条回归失败）。
    故未知样式一律按「任一模式」剥。
    """
    known = {d[0] for d in _STYLE_DEFS}
    pats = _STYLE_DEFS if (style is None or style not in known) else \
        tuple(d for d in _STYLE_DEFS if d[0] == style)
    for _name, pat in pats:
        m = re.compile(pat).match(text)
        if m:
            return text[m.end():].strip()
    return text.strip()


def _units_by_any_marker(lines):
    """回退路径：逐行认标记，不要求全篇风格统一。

    为什么需要：`pick_style` 要求「命中数 ≥3 且单调」，2 段的小样本（摘录、
    短通知书、CRLF 双段稿）永远选不出样式，随后整篇落进 autonumber 分支；
    而 autonumber 之前的 `_split_title_head` 会把**短行**都当标题，于是
    「【0001】A / 【0002】B」被当标题吞掉 → **0 段且无告警**（v4.2.0 实测）。
    0 段的下游表现是「报告为空且全绿」，属最坏的一类静默失败。

    本函数保号：命中标记就用原段号，不重编，避免摘录稿（从【0050】起）被改成 1..N。
    """
    units, cur_no, cur_lines, preamble = [], None, [], []
    _w = [len(m.group(1).strip()) for m in (next((re.match(p_, x) for _n, p_ in _STYLE_DEFS if re.match(p_, x)), None)
                                          for x in lines) if m]
    _need4 = bool(_w) and sum(1 for x in _w if x == 4) >= 0.8 * len(_w)
    for ln in lines:
        hit = None
        for _name, pat in _STYLE_DEFS:
            m = re.match(pat, ln)
            if m:
                if not (_need4 and len(m.group(1).strip()) != 4):
                    hit = _to_int(m.group(1))
                break
        if hit is not None:
            if cur_no is not None:
                units.append((cur_no, "\n".join(cur_lines).strip()))
            cur_no, cur_lines = hit, [ln]
        elif cur_no is None:
            preamble.append(ln)
        else:
            cur_lines.append(ln)
    if cur_no is not None:
        units.append((cur_no, "\n".join(cur_lines).strip()))
    return units, "\n".join(preamble).strip()


# v4.2.7：括号种类必须捕获并原样拼回。旧写法只认【】/[]，重建时**写死全角【】+4 位**：
# 中文稿主流的 [0001] 被改写成【0002】，pick_style 选中 bracket 后该行不再被认成段首 →
# 段号消失、正文里多出假「【0002】」被 align_sentences 当锚点（假性高置信）；〔0001〕直接不匹配。
# 半角 [ ] 只认 4 位（[0014]）：译文正文里的文献引用 [14]、[1] 不得当段号切开
_INLINE_MARK = re.compile(r"(?<=.)([【〔]|\[(?=\s*[0-9０-９]{4}\s*\]))\s*([0-9０-９]{1,4})\s*([】\]〕])")


_CITE_PRE_RE = re.compile(
    r"(?:说明书|明細書|段落|段|文献|引例|公报|公報|第|の|、|，|,|；|;|及|和|与|至|～|~|-|—|（|\()\s*$"
)
_CITE_POST_RE = re.compile(r"^\s*[）)】』」〕，,。\.;；：:段のにをはがでともへ]")


def _split_inline_marks(line):
    """把「【0001】A【0002】B」这类同行多段切成多行（34ca：严禁切开正文引用如「明細書【００５９】に」「说明书[0014]）」）。"""
    if len(_INLINE_MARK.findall(line)) < 1:
        return [line]
    parts = _INLINE_MARK.split(line)
    # split 带三个捕获组：[前段, 左括号, 数字, 右括号, 后续文本, 左括号, ...]
    out, buf = [], parts[0]
    for i in range(1, len(parts), 4):
        mark = f"{parts[i]}{parts[i + 1]}{parts[i + 2]}"
        nxt = parts[i + 3] if i + 3 < len(parts) else ""
        # 34ca：前文带引用引导词或后文紧接助词/闭括号（如「[0014]）」「【0059】に」）→ 正文引用，不切行
        if _CITE_PRE_RE.search(buf) or _CITE_POST_RE.match(nxt):
            buf = buf + mark + nxt
        else:
            out.append(buf)
            buf = mark + nxt
    out.append(buf)
    return [x for x in out if x.strip()]


def _scheme_numbers(lines, rx):
    """译文无【NNNN】段号、只有正文里的方案编号 [1]～[15] 时，不能把它们当段号。

    判据：命中的号多数不足 4 位，且第一个标记之前已有 ≥3 行成句正文（真段号从正文开头就有，
    只有标题/「技术领域」之类在它前面）。实测 4b22：译文 15 个 [N] 被认成 15 段，对原文 122 段。
    """
    w = [len(m.group(1).strip()) for m in (rx.match(x) for x in lines) if m]
    if not w or sum(1 for x in w if x == 4) >= 0.5 * len(w):
        return False
    prose = 0
    for ln in lines:
        if rx.match(ln):
            break
        t = ln.strip()
        if len(t) >= 15 and t not in HEADINGS and t.endswith(_END_PUNCT):
            prose += 1
    return prose >= 3


def parse(text, autonumber=True):
    """按段号切段；无段号时（autonumber=True）按非空行补号。

    注意：**不对全文做全角→半角替换**——段号本身的全角数字在 _to_int 里归一，
    正文里原本的全角数字保持原样（既有两个脚本的 translate(_FW_DIGITS) 会
    连正文数字一起改掉，属内容污染）。
    """
    if not text or not text.strip():
        return ParaResult([], False, None)

    # v4.2.0：BOM 会让首行「【0001】」认不出来（\ufeff 挡在标记前），
    # 首段因此被当成前言、段号丢失。BOM 只是文件编码残留，解析前一律剥掉。
    text = text.lstrip("\ufeff")

    lines = text.splitlines()
    # v4.0.16 的加强版：段号与正文同行、且一行里塞了两段（【0001】A【0002】B）时，
    # 按 4 位补零标记切成多行，否则两段被并成一段、段号只剩一个。
    lines = [seg for ln in lines for seg in _split_inline_marks(ln)]
    picked = pick_style(lines)
    def _citation_only_marks(lns, rx_):
        # 34ca：全文正文无段号，仅在引用段号处偶发折行到行首（如「[0014]）」「【0059】に記載」）
        hits = [(idx, m) for idx, x in enumerate(lns) for m in (rx_.match(x),) if m]
        if not hits:
            return False
        cite_sfx = sum(1 for idx, m in hits if _CITE_POST_RE.match(lns[idx][m.end():]))
        if cite_sfx >= max(2, 0.5 * len(hits)):
            return True
        first_idx = hits[0][0]
        prose_before = sum(
            1 for x in lns[:first_idx]
            if len(x.strip()) >= 15 and x.strip() not in HEADINGS and x.strip().endswith(_END_PUNCT)
        )
        prose_total = sum(1 for x in lns if len(x.strip()) >= 15 and x.strip() not in HEADINGS)
        if prose_before >= 3 and prose_total >= 15 and len(hits) < 0.25 * prose_total:
            return True
        return False

    _scheme = bool(picked) and (_scheme_numbers(lines, picked[1]) or _citation_only_marks(lines, picked[1]))
    if _scheme:
        picked = None

    if picked:
        name, rx, _n = picked
        # 段号几乎都是 4 位时，位数不足的「[14]」「【1】」行首标记是正文引用，不是段号
        _w = [len(m.group(1).strip()) for m in (rx.match(x) for x in lines) if m]
        _need4 = bool(_w) and sum(1 for x in _w if x == 4) >= 0.8 * len(_w)
        units, cur_no, cur_lines, preamble = [], None, [], []
        for ln in lines:
            hit = match_mark(ln, rx)
            if hit and _need4 and len(rx.match(ln).group(1).strip()) != 4:
                hit = None
            if hit:
                no, _end = hit
                if cur_no is not None:
                    units.append((cur_no, "\n".join(cur_lines).strip()))
                cur_no, cur_lines = no, [ln]
            elif cur_no is None:
                preamble.append(ln)
            else:
                cur_lines.append(ln)
        if cur_no is not None:
            units.append((cur_no, "\n".join(cur_lines).strip()))
        return ParaResult(units, True, name, "\n".join(preamble).strip())

    if not autonumber:
        return ParaResult([], False, None, text.strip())

    # v4.2.0：样式选不出但确实有段号（2 段样本 / 跳号 / 乱序 / 重号）→ 逐行认标记
    units, pre = _units_by_any_marker(lines) if not _scheme else ([], "")
    if units:
        return ParaResult(units, True, "mixed", pre)

    head, start = _split_title_head(lines)
    # 兜底：标题启发式不许吞掉全文（短行文档会被全部判成标题 → 0 段）
    if start >= len(lines):
        # v4.2.5：全文被判成标题时，head 仍保留全文，正文又从头自动分块
        # → 输出里全文出现两遍（normalize_pair 写回 _src.txt 时污染下游）。
        start = 0
        head = []
    body = "\n".join(lines[start:]) if start else text
    units = [(i, t) for i, t in enumerate(autonumber_units(body), 1)]
    return ParaResult(units, False, None, "\n".join(head).strip())


def split(text, autonumber=True):
    """[(段号, 段全文含标记)]，段号是补的则不含标记。"""
    return parse(text, autonumber=autonumber).units


def as_dict(res, body=True):
    """{段号: 正文或全文}。"""
    return dict(res.bodies if body else res.units)


def as_list(res, body=False):
    return list(res.bodies if body else res.units)


def render_numbered(units, width=4, preamble=""):
    """把 [(no, text)] 渲染成带【NNNN】段号的文本。text 里若已有标记先剥掉。

    preamble 是第一个段号标记之前的正文（「说 明 书」「发明名称」等），
    必须原样保留——报告与脚本虽不按它定位，但**丢正文**是不可接受的副作用。
    """
    out = []
    for no, t in units:
        out.append(f"【{no:0{width}d}】" + _strip_mark(t))
    body = "\n\n".join(out)
    if preamble.strip():
        return preamble.strip() + "\n\n" + body
    return body


# ── 两侧段号空间规整化 ─────────────────────────────────────

# ── 无段号时的「谁配谁」（锚点比对）──────────────────────────
# 两侧都没有段号时，旧实现把两侧各按自然段顺序编成 1..N，报告侧再取段号并集
# —— 等价于「第 k 段对第 k 段」。但两侧的**分段口径本来就不同**：日文稿常见
# 「一句一行」，中文稿靠空行分块、还会把多句并成一段，因此第 k 段往往并不是同一段。
# 实测（2026-09-24 案件 232766，日 84 段 / 中 65 段）：65 对里 **34 对（52%）**
# 锚点零交集，第 5 段起整体错位。段号又是要写回 _src.txt/_trans.txt 的，
# 错位会顺着段号污染下游所有脚本，不只是报告显示问题。
#
# 故本段补一层「锚点比对」：用数字/拉丁词/汉字二元组当锚点做单调对齐，
# 只有当它**明显优于**按序号硬配时才采纳（硬配本身就是候选之一，不可能更差）。
_ANCHOR_FW = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz")

# ⚠️ 汉字数字必须一并归一：日文稿写「第１の配線」，中译稿写「第一布线」——
# 不归一的话两段明明是同一段，数字锚点却是 {1} vs {}，相似度算出来近乎 0
# （实测 232766：sim(JP4,CN4)=0.019，且 CN4 被误配到第 10 段）。
# 只归一「第N」里的 N、以及连续 2 个以上的汉字数字；单个「一」在中文里
# 太常见（一般/一方/一种），不归一，避免制造满篇假锚点。「十」歧义大，不处理。
_HAN2D = str.maketrans("〇一二三四五六七八九", "0123456789")
_RE_ORD = re.compile(r"第\s*([〇一二三四五六七八九]+)")
_RE_HDIGIT = re.compile(r"([〇一二三四五六七八九]{2,})")


def _normalize_numerals(s):
    s = _RE_ORD.sub(lambda m: "第" + m.group(1).translate(_HAN2D), s)
    return _RE_HDIGIT.sub(lambda m: m.group(1).translate(_HAN2D), s)


def _anchor(s):
    """段落锚点：(数字集, 拉丁词集, 汉字二元组集)。

    日↔中之间最可靠的共享信号正是这三类：数字（技术文本里几乎不会译错，
    且「第１/第一」「１００/100」必须归一后才可比）、拉丁词（型号/单位，
    原样保留）、汉字二元组（日文用汉字，与中文有大量同形词）。
    """
    t = _normalize_numerals(s.translate(_ANCHOR_FW).lower())
    num = frozenset(re.findall(r"\d+", t))
    lat = frozenset(re.findall(r"[a-z]{2,}", t))
    han = re.findall(r"[\u4e00-\u9fff]", t)
    big = frozenset(han[i] + han[i + 1] for i in range(len(han) - 1))
    return num, lat, big


def _jaccard(a, b):
    if not a and not b:
        return 0.0
    return len(a & b) / len(a | b)


def _sim_anchored(anc_a, anc_b):
    """用**预计算**的锚点算相似度 ∈ [0,1]。

    三类都用 Jaccard（旧版对数字用「交集/单侧」，在小集合上会饱和 ——
    几乎每段都含「第１」，于是什么都能配上，判据等于失效）。
    """
    na, la, ba = anc_a
    nb, lb, bb = anc_b
    return (0.5 * _jaccard(ba, bb) + 0.3 * _jaccard(na, nb) + 0.2 * _jaccard(la, lb))


def _pair_sim(a, b):
    """两段的锚点相似度（未预计算版本，供外部调用）。"""
    if not a.strip() or not b.strip():
        return 0.0
    return _sim_anchored(_anchor(a), _anchor(b))


# 相似度低于此值视为「配上了但没证据」——只用于统计与告警，不用于丢弃。
SIM_EVIDENT = 0.10

# 「把落单段并入相邻行」的证据门槛。与 DP 判据**不是同一把尺子**：
# DP 是两段互比（对称 Jaccard 合适），并入是「小段 vs 大块」，见 _absorb_sim。
SIM_ABSORB = 0.10


def align_by_anchor(A, B):
    """锚点驱动的**单调**对齐（Needleman-Wunsch），返回 [(i|None, j|None)]。

    只允许单调：译文的段序整体与原文一致，允许交叉等于允许误配。
    代价口径使「硬配一个零证据的对」不比「两侧各跳一段」更划算，
    因此图面清单这类两侧合并方式不同的块，宁可留空也不乱配。
    """
    GAP = -0.16            # 单侧跳过一段
    # 配对基线 -0.30 > 2×GAP(-0.32)：即「零证据也配对」略优于「两侧各跳一段」。
    # v4.2.6 说明：这与本函数上文「宁可留空也不乱配」**不是同一层**——
    # 本函数只保证「单调 + 有证据优先」；「全无锚点时按序号硬配」是
    # normalize_pair 的**回落策略**（test_para_align 用例 [4] 明确锁定该行为）。
    # 曾误按上文注释把 BASE 改成 -0.33，导致 2:2 弱锚点输入裂成「落单-配对-落单」三行，
    # 故回退并在此写清两层口径。
    BASE = -0.30
    m, n = len(A), len(B)
    if not m or not n:
        return [(i, None) for i in range(m)] + [(None, j) for j in range(n)]
    ancA = [_anchor(t) for t in A]          # 预计算：DP 内每对只做集合运算
    ancB = [_anchor(t) for t in B]
    # v4.8.5 (3f404e40)：原文仅为表格标题/表注残片（如「[表1-1] [表1-2]」「[表2-1] 圧延開始までの時間…」）时，
    # 不得仅因译文正文句中顺带提及「表1-1」「表2-1」就把前面拆段的正文吸进表格段号里导致整体顺延错挂。
    _TBL_STUB_RE = re.compile(r"^\s*(?:[\[【]\s*表\s*[0-9０-９一二三四五六七八九十]|表\s*[0-9０-９一二三四五六七八九十]+(?:[-－—][0-9０-９]+)?\s*$)")
    _PROSE_TBL_REF_RE = re.compile(r"^\s*(?:[\[【]\s*表|表\s*[0-9０-９]|\[嵌入图片/对象)")
    def _is_table_stub_line(t: str) -> bool:
        s = (t or "").strip()
        return bool(_TBL_STUB_RE.match(s)) and len(s) <= 120
    def _is_prose_not_table(t: str) -> bool:
        s = (t or "").strip()
        return len(s) >= 16 and ("\t" not in s) and (not _PROSE_TBL_REF_RE.match(s))
    _a_tbl = [_is_table_stub_line(t) for t in A]
    _b_prose = [_is_prose_not_table(t) for t in B]
    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    tb = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        dp[i][0] = dp[i - 1][0] + GAP
        tb[i][0] = 1
    for j in range(1, n + 1):
        dp[0][j] = dp[0][j - 1] + GAP
        tb[0][j] = 2
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            _s_ij = _sim_anchored(ancA[i - 1], ancB[j - 1])
            if _a_tbl[i - 1] and _b_prose[j - 1]:
                best = (dp[i - 1][j - 1] - 0.15, 0)
            elif _a_tbl[i - 1] and "[嵌入图片/对象" in B[j - 1]:
                best = (dp[i - 1][j - 1] + 0.6 + BASE, 0)
            else:
                best = (dp[i - 1][j - 1] + _s_ij + BASE, 0)
            v = dp[i - 1][j] + GAP
            if v > best[0]:
                best = (v, 1)
            v = dp[i][j - 1] + GAP
            if v > best[0]:
                best = (v, 2)
            dp[i][j], tb[i][j] = best
    i, j, out = m, n, []
    while i > 0 or j > 0:
        d = tb[i][j]
        if d == 0:
            out.append((i - 1, j - 1)); i -= 1; j -= 1
        elif d == 1:
            out.append((i - 1, None)); i -= 1
        else:
            out.append((None, j - 1)); j -= 1
    out.reverse()
    return out


def _contain(a, b):
    """a 被 b 覆盖的比例。用于「小段 vs 大块」这种**不对称**比较。

    典型场景：日文把十张图各写一段（【図１】…【図１０】），中文把十张图的说明
    并成一段。拿【図５】那一小段去比中文那一大段，对称 Jaccard 会被大段的大小
    稀释（实测仅 0.08，判据失效）；而「这小段的编号都出现在那一大段里」才是
    真正要用的含入证据。
    """
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _absorb_sim(unit_text, block_text):
    """判定「把 unit 并入 block」用的**非对称**相似度（与 DP 的尺子不同）。

    数字、拉丁词用含入率（小段的编号出现在大段里就是强证据）；汉字二元组仍用
    Jaccard —— 汉字是文本主体，若也用含入率，短段会因为自身汉字少而虚高。
    """
    nu, lu, bu = _anchor(unit_text)
    nb, lb, bb = _anchor(block_text)
    return (0.3 * _contain(nu, nb) + 0.2 * _contain(lu, lb)
            + 0.5 * _jaccard(bu, bb))


def align_groups(A, B):
    """单调对齐 + 把**单侧段并入相邻的双侧行**，返回 [([ga], [gb]), ...]。

    分工很明确：
      · **谁和谁配** —— 完全由 align_by_anchor 决定（单调、1:1），本函数不动；
      · **落单的段放哪儿** —— 本函数决定：并进上一行、下一行，还是自己单独成行。

    为什么不干脆让 DP 支持「合并」：试过，会被目标函数钻空子 —— DP 为了消掉空
    行，会把**前文**并成一大块从而把配对整体挪位（实测 232766：第 1 段日文
    「本発明の実施形態は、記憶装置に関する。」被并上中文前三段
    「本发明的实施方式涉及存储装置。+ 背景技术… + 发明内容…」，全局错位两段；
    而长度比与锚点证据两个指标都发现不了 —— 合并后的长文本反而更像）。
    故合并只做「落单段归位」，且必须过 SIM_ABSORB 证据门槛，够不着就如实留空。
    """
    pairs = align_by_anchor(A, B)

    def as_row(i, j):
        return [[i] if i is not None else [], [j] if j is not None else []]

    rows, gaps, lead = [], [], []
    for i, j in pairs:
        if i is not None and j is not None:
            rows.append([[i], [j]])
            gaps.append([])
        else:
            (gaps[-1] if rows else lead).append((i, j))
    if not rows:                       # 一段都没配上：原样保留单侧行
        return [as_row(i, j) for i, j in pairs]

    def push(row, i, j, front=False):
        """把落单段挂进 row；front=True 表示它排在该行原有段之前。"""
        if i is not None:
            row[0].insert(0, i) if front else row[0].append(i)
        if j is not None:
            row[1].insert(0, j) if front else row[1].append(j)

    # efbd：严格保持原行序单调递增——前导段只允许把「连续后缀」并入 rows[0]，
    # 区间段只允许把「连续前缀」并入 rows[k]、「连续后缀」并入 nxt，绝不跨行跳序（防图14跑到图16后面）。
    out = []
    if lead:
        m0 = len(lead)
        sn0 = [_absorb_score(rows[0], i, j, A, B) for i, j in lead]
        best_q0, best_val0 = m0, 0.0
        cur_val = 0.0
        for q0 in range(m0 - 1, -1, -1):
            cur_val += sn0[q0] - SIM_ABSORB
            if cur_val > best_val0:
                best_val0, best_q0 = cur_val, q0
        for i, j in lead[:best_q0]:
            out.append(as_row(i, j))
        for i, j in reversed(lead[best_q0:]):
            push(rows[0], i, j, front=True)
    out.append(rows[0])

    for k, units in enumerate(gaps):
        nxt = rows[k + 1] if k + 1 < len(rows) else None
        m = len(units)
        if m:
            sp = [_absorb_score(rows[k], i, j, A, B) for i, j in units]
            sn = [_absorb_score(nxt, i, j, A, B) if nxt is not None else -1.0 for i, j in units]
            # 枚举 0 <= p <= q <= m：units[:p] 并入上一行，units[p:q] 保持独立，units[q:] 并入下一行
            pref = [0.0] * (m + 1)
            for t in range(m):
                pref[t + 1] = pref[t] + (sp[t] - SIM_ABSORB)
            suff = [0.0] * (m + 1)
            for t in range(m - 1, -1, -1):
                suff[t] = suff[t + 1] + (sn[t] - SIM_ABSORB)
            # 仅当 nxt 存在时允许 q < m
            best_score = -1e18
            best_pq = (0, m)
            for p_idx in range(m + 1):
                q_lo = p_idx if nxt is not None else m
                for q_idx in range(q_lo, m + 1):
                    # 防止单侧全是负增益时硬吞：仅取正收益（但允许中间偶发低分项被两侧高分夹住一起归位，如图14夹在图12-16之间）
                    if p_idx > 0 and pref[p_idx] < 0.0:
                        continue
                    if q_idx < m and suff[q_idx] < 0.0:
                        continue
                    sc_val = pref[p_idx] + suff[q_idx]
                    # 同分偏好更多有效吸收，其次归上一行
                    key_cmp = (round(sc_val, 6), p_idx + (m - q_idx), p_idx)
                    if best_score == -1e18 or key_cmp > best_score:
                        best_score = key_cmp
                        best_pq = (p_idx, q_idx)
            p_cut, q_cut = best_pq
            for i, j in units[:p_cut]:
                push(rows[k], i, j)
            for i, j in units[p_cut:q_cut]:
                out.append(as_row(i, j))
            for i, j in reversed(units[q_cut:]):
                push(nxt, i, j, front=True)
        if nxt is not None:
            out.append(nxt)
    return out


def _absorb_score(row, i, j, A, B):
    """落单段 vs 某一行：相似度（row 为 None 表示该行不存在、不可选）。

    拿落单段的**对侧**那一列做基准：原文的落单段比该行的译文，反之亦然。
    """
    if row is None:
        return -1.0
    if i is not None:                      # 落单段来自原文 → 比该行的译文
        block = "\n".join(B[x] for x in row[1])
        txt = A[i]
    else:                                  # 落单段来自译文 → 比该行的原文
        block = "\n".join(A[x] for x in row[0])
        txt = B[j]
    if not block:
        return -1.0
    return _absorb_sim(txt, block)


def _absorb_ok(row, i, j, A, B):
    return _absorb_score(row, i, j, A, B) >= SIM_ABSORB


def _evidence(A, B, groups):
    """对齐质量：(含双侧的行数, 有锚点证据的行数, 落单段数)。

    有证据 = 该行两侧文本的锚点相似度过 SIM_EVIDENT（按**整行聚合**算，
    因为并入后一行可能含多段）。
    """
    both, ok, single = 0, 0, 0
    for ga, gb in groups:
        if not ga or not gb:
            single += max(len(ga), len(gb))
            continue
        both += 1
        if _pair_sim("\n".join(A[i] for i in ga),
                     "\n".join(B[j] for j in gb)) >= SIM_EVIDENT:
            ok += 1
    return both, ok, single


def _index_groups(m, n):
    """现状口径：按序号硬配，多出来的一侧自己成行（无并入）。"""
    return [([i], [j]) if (i is not None and j is not None)
            else ([i], []) if i is not None else ([], [j])
            for i, j in _index_pairs(m, n)]


def _index_pairs(m, n):
    """现状口径：按序号硬配，多出来的一侧留空。"""
    k = min(m, n)
    out = [(i, i) for i in range(k)]
    out += [(i, None) for i in range(k, m)]
    out += [(None, j) for j in range(k, n)]
    return out


def _render_alignment(groups, A, B, width, preamble_s, preamble_t):
    """按分组给两侧**同一套段号**：同组的同号，单侧的只出现在自己那侧。

    一组的同侧若有**多段**（并入的结果），合并成**一个**段落输出（段内用
    单个换行分隔，parse 回读时仍是一段）。不重复使用同一个段号 ——
    重复段号会被下游按 {段号: 正文} 建索引的脚本静默丢掉多余的段。

    与报告侧「取段号并集」的口径天然吻合（runner 用
    `sorted(set(src_p) | set(trans_p))` 出行）。
    """
    us, ut, no = [], [], 0
    for ga, gb in groups:
        no += 1
        if ga:
            us.append((no, "\n".join(A[i] for i in ga)))
        if gb:
            ut.append((no, "\n".join(B[j] for j in gb)))
    return (render_numbered(us, width, preamble_s),
            render_numbered(ut, width, preamble_t), no)


def normalize_pair(src_text, trans_text, width=4):
    """把原文/译文规整到**同一个段号空间**，返回规整后的两侧文本 + 元信息。

    四种情形与处置：
      exact      两侧都自带段号且段数相同 → 原样，confidence 高
      by-number  两侧都自带段号但段数不同 → 原样（各自段号都是权威的），confidence 中/低
      by-order   只有一侧自带段号 → 以**带段号那侧**的段号为准，另一侧按自然段
                 顺序依次挂上去；段数相同 = 高，不同 = 中/低（尾部多出的段
                 顺延编号，报告会因此出现单侧为空的段）
      none       两侧都没段号 → 两侧各自按自然段顺序编号，段级并列不可靠，confidence 低

    ⚠️ by-order / none 产生的段号是**合成段号**，报告必须标注，否则会被当成原文段号引用。
    """
    S = parse(src_text, autonumber=True)
    T = parse(trans_text, autonumber=True)
    notes = []

    def _mk(aligned, conf, src_units, trans_units, out_s, out_t, extra=None):
        info = {
            "aligned": aligned, "confidence": conf,
            "src_numbered": S.numbered, "trans_numbered": T.numbered,
            "src_units": src_units, "trans_units": trans_units,
            "style_src": S.style, "style_trans": T.style,
            "notes": notes,
        }
        if extra:
            info.update(extra)
        info["src_text"] = out_s
        info["trans_text"] = out_t
        return info

    # ── 两侧都没段号 ──
    if not S.numbered and not T.numbered:
        if len(S) == 0 and len(T) == 0:
            notes.append("两侧都解析不出任何段落")
            return _mk("none", "低", 0, 0, src_text, trans_text)

        A = [t for _n, t in S.units]
        B = [t for _n, t in T.units]

        # 两个候选：① 现状（按序号硬配）② 锚点单调对齐 + 落单段归位。
        # **只在②明显更好时才采纳**，故本改动不可能比现状更差。
        # 判据 = 「有锚点证据的行」覆盖了多少段（覆盖率高才叫真的配上了）。
        cand_idx = _index_groups(len(A), len(B))
        cand_dp = align_groups(A, B)
        bi, oi, si = _evidence(A, B, cand_idx)
        bd, od, sd = _evidence(A, B, cand_dp)
        sc_idx = oi / max(len(A) + len(B), 1)
        sc_dp = od / max(len(A) + len(B), 1)
        if sc_dp > sc_idx:
            groups, strategy = cand_dp, "anchor"
            n_pairs, ok_pairs, single = bd, od, sd
            ok_idx, n_idx = oi, bi
            s_idx = si
        else:
            groups, strategy = cand_idx, "index"
            n_pairs, ok_pairs, single = bi, oi, si
            ok_idx, n_idx = oi, bi
            s_idx = si

        out_s, out_t, units = _render_alignment(
            groups, A, B, width, S.preamble, T.preamble)

        rate = ok_pairs / max(n_pairs, 1)
        conf = "中" if rate >= 0.9 else "低"
        notes.append("原文与译文都没有【NNNN】段号，两侧段号均为**合成段号**")
        if strategy == "anchor":
            notes.append(f"已用锚点（数字/拉丁词/汉字词）做单调比对来配对："
                         f"{n_pairs} 行中 {ok_pairs} 行（{rate*100:.0f}%）有锚点证据"
                         f"（按序号硬配只有 {ok_idx}/{n_idx} 行有证据）")
        else:
            notes.append(f"按自然段顺序配对（锚点比对未能给出更好结果）："
                         f"{n_pairs} 行中仅 {ok_pairs} 行（{rate*100:.0f}%）有锚点证据")
        if single:
            notes.append(f"另有 {single} 段在其对侧找不到证据充分的对应段，"
                         f"已如实单独成行（该行对侧为空）—— "
                         f"⚠️ **成因未定**：既可能是两侧分段口径不同（此种情形确非漏译），"
                         f"也可能是该段在对侧**整段缺失（真漏译）**；本步只做段级配对，"
                         f"凭证据强弱区分不出，**须回两侧核对**，两种结论都不许下")
        if s_idx and strategy == "anchor":
            notes.append(f"（按序号硬配会有 {s_idx} 段落单）")
        if rate < 0.9:
            notes.append("两侧分段口径差异较大，段级并列**可能错位**，"
                         "请以问题清单里给出的原文/译文片段为准")
        extra = {"pairing": strategy, "pair_total": n_pairs,
                 "pair_evident": ok_pairs, "single_side_units": single,
                 "units": units}
        return _mk("none", conf, len(S), len(T), out_s, out_t, extra)

    # ── 只有一侧有段号 ──
    if S.numbered != T.numbered:
        numbered, other = (S, T) if S.numbered else (T, S)
        nums = [no for no, _t in numbered.units]
        conf = _conf_by_count(len(nums), len(other))
        side = "原文" if S.numbered else "译文"
        other_side = "译文" if S.numbered else "原文"
        A = [t for _no, t in numbered.units]      # 带段号那侧：段号权威
        B = [t for _no, t in other.units]         # 未带段号那侧

        # 无段号侧挂到哪个号：与 none 分支同构 —— 「按自然段顺序硬挂」与
        # 「锚点对齐 + 落单段归位」两个候选取证据高的，**只有在锚点明显更好时
        # 才采纳**，故本改动不可能比现状更差。
        #
        # 为什么硬挂不够：带段号那侧段号是连续的、权威的，无段号那侧却常因分段
        # 口径不同而段数不等（实测 204296：日 70 段 / 中 61 段），于是「第 i 段
        # 对第 i 个号」从第 4 段起就整体错位 —— 实测有锚点证据的行由 16/61 升到
        # 56/61（200237：56/135 → 129/135）。错位会顺着段号污染下游所有脚本。
        cand_order = _index_groups(len(A), len(B))
        cand_dp = align_groups(A, B)
        bo, oo, so = _evidence(A, B, cand_order)
        bd, od, sd = _evidence(A, B, cand_dp)
        tot_units = max(len(A) + len(B), 1)
        if od / tot_units > oo / tot_units:
            groups, strategy = cand_dp, "anchor"
            n_pairs, ok_pairs, single = bd, od, sd
            ok_ord, n_ord = oo, bo
        else:
            groups, strategy = cand_order, "order"
            n_pairs, ok_pairs, single = bo, oo, so
            ok_ord, n_ord = oo, bo

        # 段号只能取自带段号那侧（权威号），无段号侧多出来的段**并进相邻行**：
        # 若给它顺延号，会与后面的真实段号撞号，而撞号会被下游按 {段号: 正文}
        # 建索引时**静默丢掉**多余的段。
        rows, lead = [], []
        for ga, gb in groups:
            if ga:
                rows.append([nums[ga[0]], list(gb)])
            elif gb:
                (rows[-1][1].extend(gb) if rows else lead.extend(gb))
        if lead and rows:
            rows[0][1] = lead + rows[0][1]
        mapped = [(no, "\n".join(B[j] for j in bs)) for no, bs in rows if bs]
        kept = set(no for no, _t in mapped)
        single = len([1 for no in nums if no not in kept]) or single

        if len(other) == len(nums) and strategy == "order":
            notes.append(f"{other_side}未带【NNNN】段号，已按自然段顺序与{side}的段号一一对应"
                         f"（合成段号，非{other_side}原始段号）")
        else:
            notes.append(f"{other_side}未带【NNNN】段号且自然段数与{side}段数不同"
                         f"（{len(other)} vs {len(nums)}）")
            if strategy == "anchor":
                rate = ok_pairs / max(n_pairs, 1)
                notes.append(f"已用锚点（数字/拉丁词/汉字词）做单调比对，把{other_side}各段挂到"
                             f"{side}段号上：{n_pairs} 行中 {ok_pairs} 行（{rate*100:.0f}%）"
                             f"有锚点证据（纯按自然段顺序只有 {ok_ord}/{n_ord} 行有证据）；"
                             f"{side}段号保持原样未改")
            else:
                notes.append(f"按自然段顺序挂到{side}段号上（锚点比对未能给出更好结果）")
            if single:
                notes.append(f"另有 {single} 段在其对侧找不到证据充分的对应段，"
                             f"已如实单独成行（该行对侧为空）—— "
                             f"⚠️ **成因未定**：既可能是两侧分段口径不同（此种情形确非漏译），"
                             f"也可能是该段在对侧**整段缺失（真漏译）**；本步只做段级配对，"
                             f"凭证据强弱区分不出，**须回两侧核对**，两种结论都不许下")
        # 只有**未带段号的那一侧**需要重写；带段号那侧已权威，原样保留
        # （不重写也避免把它的全角【０００１】改成半角，减少无谓改动）。
        extra = {"pairing": strategy, "pair_total": n_pairs,
                 "pair_evident": ok_pairs, "single_side_units": single,
                 "units": len(rows)}
        if S.numbered:
            return _mk("by-order", conf, len(S), len(T),
                       src_text, render_numbered(mapped, width, T.preamble), extra)
        return _mk("by-order", conf, len(S), len(T),
                   render_numbered(mapped, width, S.preamble), trans_text, extra)

    # ── 两侧都有段号 ──
    ns = [no for no, _t in S.units]
    nt = [no for no, _t in T.units]
    if ns == nt:
        return _mk("exact", "高", len(ns), len(nt), src_text, trans_text)
    conf = _conf_by_count(len(ns), len(nt))
    only_s = [n for n in ns if n not in set(nt)]
    only_t = [n for n in nt if n not in set(ns)]
    notes.append(f"两侧都带段号但段号不一致（原文 {len(ns)} 段 / 译文 {len(nt)} 段；"
                 f"仅原文有 {len(only_s)} 段，仅译文有 {len(only_t)} 段），"
                 f"按段号并列，对不上的段会单侧为空")
    if conf == "低":
        notes.append("两侧段数差异较大，段号并列可能整体错位，请以问题清单的定位为准")
    return _mk("by-number", conf, len(ns), len(nt), src_text, trans_text)


def _conf_by_count(a, b):
    if a == b and a > 0:
        return "高"
    m = max(a, b)
    if m == 0:
        return "低"
    return "中" if abs(a - b) / m <= 0.05 else "低"


# ── 两侧都带段号、但译文段号与原文不是同一套时：按结构标记 + 内容重挂（v4.8.0）──────
# 实测 234579（luhao）：译者把原文【0009】一整段的「態様1…N」拆成译文【0007】【0008】【0009】，
# 又把原文【0006】～【0008】（文献/课题）并进译文【0006】，【0012】并进【0011】，【0078】并进【0077】。
# 段数只差 2，by-number 照号硬配 → 原文【0007】（专利文献）对译文【0007】（方案1～8），
# A1/C 判「错译」「漏译」，M 按译文段号报的问题又挂到原文同号段上。
# 另：日文稿标题行（【先行技術文献】等）写在上一段末尾，中文稿写在下一段段首，
# 照号对时上一段「原文有标题、译文没有」→ 被报漏译。

_HEAD_KEYS = {
    "H_field": ("技術分野", "技术领域", "发明所属的技术领域"),
    "H_bg": ("背景技術", "背景技术"),
    "H_prior": ("先行技術文献", "现有技术文献"),
    "H_pl": ("特許文献", "专利文献"),
    "H_npl": ("非特許文献", "非专利文献"),
    "H_sum": ("発明の概要", "发明内容"),
    "H_prob": ("発明が解決しようとする課題", "发明所要解决的课题", "发明要解决的课题",
               "发明所要解决的技术问题", "要解决的技术问题", "发明要解决的问题", "发明所要解决的问题"),
    "H_means": ("課題を解決するための手段", "用于解决课题的手段", "用于解决技术问题的手段",
                "解决课题的手段", "解决问题的手段", "技术方案"),
    "H_eff": ("発明の効果", "发明效果", "发明的效果", "有益效果"),
    "H_fig": ("図面の簡単な説明", "附图说明", "图面说明"),
    "H_emb": ("発明を実施するための形態", "具体实施方式"),
    "H_sign": ("符号の説明", "符号说明", "附图标记说明", "附图标记"),
    "H_ex": ("実施例", "实施例"),
}
_HEAD_LOOKUP = {w: k for k, ws in _HEAD_KEYS.items() for w in ws}
_RE_HEAD_WRAP = re.compile(r"^[【\[〔<＜《]?\s*(.*?)\s*[】\]〕>＞》]?$")
_RE_KEY_LINE = (
    (re.compile(r"^[<＜〈《]\s*(?:態様|方案|方式|实施方案|技术方案)\s*([0-9０-９]{1,3})\s*[>＞〉》]"), "ASP"),
    (re.compile(r"^【\s*非特許文献\s*([0-9０-９]{1,3})\s*】|^非专利文献\s*([0-9０-９]{1,3})\s*[：:]"), "NPL"),
    (re.compile(r"^【\s*特許文献\s*([0-9０-９]{1,3})\s*】|^专利文献\s*([0-9０-９]{1,3})\s*[：:]"), "PL"),
    (re.compile(r"^【\s*図\s*([0-9０-９]{1,3}[A-ZＡ-Ｚa-z]?)\s*】|^图\s*([0-9]{1,3}[A-Za-z]?)(?![0-9A-Za-z及和、～至到])"), "FIG"),
)


_RE_SIGN_LIST = re.compile(
    r"(?:[0-9０-９]{1,4}[A-Za-zＡ-Ｚａ-ｚ'’]?\s*(?:…+|\.{2,}|・+|：|:)\s*[^、，,；;。\n]+[、，,；;。]?\s*){3,}")


def _is_sign_list(line):
    return bool(_RE_SIGN_LIST.search(line.strip()))


def _heading_key(line):
    t = line.strip().replace("\u3000", "").replace(" ", "")
    if not t or len(t) > 24:
        return None
    m = _RE_HEAD_WRAP.match(t)
    core = m.group(1) if m else t
    if core in _HEAD_LOOKUP:
        return _HEAD_LOOKUP[core]
    if core in HEADINGS:
        return "H:" + core
    return None


def _line_key(line):
    k = _heading_key(line)
    if k:
        return k
    t = line.strip().replace("\u3000", "")
    for rx, tag in _RE_KEY_LINE:
        m = rx.match(t)
        if m:
            v = next(g for g in m.groups() if g)
            return f"{tag}:{v.translate(_ANCHOR_FW).upper()}"
    return None


def _split_mark_line(unit, style):
    """unit 文本 → (段号标记串, 正文行列表)。"""
    body = _strip_mark(unit, style)
    head = unit[: len(unit) - len(unit.lstrip())]
    m = None
    for _n, pat in _STYLE_DEFS:
        m = re.compile(pat).match(unit)
        if m:
            break
    mark = unit[: m.end()].strip() if m else ""
    return mark, [ln for ln in body.split("\n")]


def _move_trailing_headings(bodies):
    """各段段尾的标题行挪到下一段段首（两侧统一口径）。返回 (新 bodies, 挪动次数)。"""
    out = [list(b) for b in bodies]
    moved = 0
    for k in range(len(out) - 1):
        tail = []
        while out[k] and (not out[k][-1].strip() or _heading_key(out[k][-1])):
            ln = out[k].pop()
            if ln.strip():
                tail.insert(0, ln)
        if tail and any(x.strip() for x in out[k]):
            out[k + 1] = tail + out[k + 1]
            moved += len(tail)
        else:
            out[k].extend(tail)
    return out, moved


REALIGN_NUM_BONUS = 0.20     # 段号相同的先验：内容证据不足时维持照号配对
REALIGN_EMPTY = 0.15         # 原文某段一个译文片段都没分到的代价
REALIGN_PIN = 10.0
REALIGN_CONT_SWITCH = 0.05           # 结构标记硬锚定


_SENT_END = re.compile(r"(?<=[。！？])(?![」』）)”’。！？])")


def _sentences(line):
    """按句末标点切一行，标点留在句尾；切不开时原样返回。"""
    parts = [p for p in _SENT_END.split(line) if p]
    return parts if len(parts) > 1 else [line]


_EMB_HEADS = sorted({h for h in HEADINGS | {w for ws in _HEAD_KEYS.values() for w in ws}
                     if len(h) >= 4 and re.search(r"[\u4e00-\u9fff]", h)} -
                    {"专利文献", "非专利文献", "特許文献", "非特許文献", "实施方式", "附图标记", "技术方案"},
                    key=len, reverse=True)
_RE_EMB_HEAD = re.compile(r"(?:(?<=^)|(?<=[。．！？]))(" + "|".join(map(re.escape, _EMB_HEADS)) + r")(?=[^\s。，、：:；;）)」』])")


def _split_embedded_heads(body):
    """译文段内标题与正文首尾相接（如「发明所要解决的课题然而，…」「附图标记说明30…」）→ 标题单独成行。"""
    out, n = [], 0
    for ln in body:
        cuts = [m.start(1) for m in _RE_EMB_HEAD.finditer(ln)]
        ends = [m.end(1) for m in _RE_EMB_HEAD.finditer(ln)]
        if not cuts:
            out.append(ln); continue
        pos = 0
        for a, b in zip(cuts, ends):
            if ln[pos:a].strip():
                out.append(ln[pos:a])
            out.append(ln[a:b]); pos = b; n += 1
        out.append(ln[pos:])
    return out, n


def _number_by_lines(S, trans_text, width, res):
    """原文带段号、译文完全没有段号：逐行按内容对齐，把译文各行挂到原文段号上。

    按段对齐时，原文一段多行（式子、「なお…測定される。」这类引导句单独成行）与译文的行数
    口径不同，段界会错一两行；逐行比对后每行跟着它对上的原文行走，段界与原文一致。
    对不上的译文行并入上一段；原文某段没有对应行时留空段，不顺延段号。
    """
    # 按原文段的序号（不是段号）归行：原文段号有重复时（419a 两个【0127】）按段号归会把同一组译文行渲染两遍
    src_lines = [(None, ln.strip()) for ln in S.preamble.splitlines() if ln.strip()]
    for k, (_no, body) in enumerate(S.bodies):
        src_lines += [(k, ln.strip()) for ln in body.splitlines() if ln.strip()]
    t_lines = [ln.strip() for ln in trans_text.splitlines() if ln.strip()]
    if not src_lines or not t_lines:
        return res
    groups = align_groups([t for _n, t in src_lines], t_lines)
    by_no, pre, cur, n_pair, n_ok = {}, [], None, 0, 0
    for ga, gb in groups:
        if ga:
            cur = src_lines[ga[0]][0] if src_lines[ga[0]][0] is not None else cur
            if gb:
                n_pair += 1
                n_ok += _pair_sim("\n".join(src_lines[i][1] for i in ga),
                                  "\n".join(t_lines[j] for j in gb)) >= SIM_EVIDENT
        (pre if cur is None else by_no.setdefault(cur, [])).extend(t_lines[j] for j in gb)
    # 70c2 (6814b38d)：原文前言以标题/栏头收尾（如「技術分野」），但译文把【0001】拆成两段时，
    # 第一句可能被吸收进无段号前言 pre、导致【0001】只剩第二句而报「首句漏译」。把 pre 末尾完整正文句收回【0001】段首。
    _src_pre_lines = [ln.strip() for ln in S.preamble.splitlines() if ln.strip()]
    _src_pre_ends_prose = bool(
        _src_pre_lines
        and len(_src_pre_lines[-1]) >= 15
        and _src_pre_lines[-1].endswith(_END_PUNCT)
        and not _headish(_src_pre_lines[-1])
    )
    if pre and (not _src_pre_ends_prose) and S.bodies:
        _pulled = []
        while pre:
            _last = pre[-1].strip()
            if (
                len(_last) >= 12
                and _last.endswith(_END_PUNCT)
                and not _headish(_last)
                and not re.match(r"^(?:发明名称|发明创造名称|实用新型名称|技術分野|技术领域|背景技术|背景技術)[:：]?", _last)
            ):
                _pulled.append(pre.pop())
            else:
                break
        if _pulled:
            _pulled.reverse()
            by_no[0] = _pulled + by_no.get(0, [])
    rate = n_ok / max(n_pair, 1)
    nos = [no for no, _b in S.bodies]
    empty = [no for k, no in enumerate(nos) if not by_no.get(k)]
    res["stats"] = {"mode": "by-lines", "src_lines": len(src_lines), "trans_lines": len(t_lines),
                    "pairs": n_pair, "evident": n_ok, "empty_paras": len(empty)}
    if rate < 0.5:
        res["notes"].append(f"译文未带【NNNN】段号，逐行比对只有 {n_ok}/{n_pair} 行有锚点证据，未挂段号")
        return res
    res["adopted"] = True
    # 不走 render_numbered：它会剥行首标记，把译文行首的「[1]」这类式号当段号删掉（a05e）
    body = "\n\n".join(f"【{no:0{width}d}】" + "\n".join(by_no.get(k, [])) for k, no in enumerate(nos))
    res["trans_text"] = ("\n".join(pre).strip() + "\n\n" + body) if "".join(pre).strip() else body
    res["rows"] = [{"src_no": no, "trans_lines": len(by_no.get(k, []))} for k, no in enumerate(nos)]
    res["notes"].append(f"译文未带【NNNN】段号：已逐行按内容对齐挂到原文段号上（合成段号，非译文原有段号），"
                        f"{n_pair} 组中 {n_ok} 组有锚点证据")
    if empty:
        res["notes"].append("原文段 %s 在译文中没有对应行（译者并段或漏译，须核对）"
                            % "、".join("%04d" % n for n in empty[:20]))
    return res


def _fit(S, trans_text):
    """(有锚点证据的原文段数, 错位段数 + 空段数)：错位 = 相邻译文段比本段更像该原文段。"""
    SP = dict(S.bodies)
    TP = dict(parse(trans_text, autonumber=True).bodies)
    ks = sorted(SP)
    sim = lambda k, x: _pair_sim(SP[k], x) if x else 0.0
    ok = bad = 0
    for i, k in enumerate(ks):
        a = sim(k, TP.get(k, ""))
        ok += a >= SIM_EVIDENT
        nb = [sim(k, TP.get(ks[j], "")) for j in (i - 1, i + 1) if 0 <= j < len(ks)]
        bad += (not TP.get(k)) or (bool(nb) and max(nb) > a + 0.02)
    return ok, bad


def realign_numbered(src_text, trans_text, width=4, band=80):
    """按段重挂（_realign_numbered_core）之后，再试一次「无视译文段号、逐行按内容挂到原文段号」，
    明显更好才换用。译文开头多出原文没有的段（如自加的优先权声明）、或拆并段落时，按段重挂会把
    后面若干段整体挤错一位（实测 81d5：原文 128 段里 26 段错位、10 段空；逐行 1 段错位、1 段空）。
    """
    # 84de：译文结构段号应单调递增。若 parse 出的段号含回跳（如 33→35→34、45→108→46），
    # 多是正文里引用的他段段号（全角【００３５】等）被 _split_inline_marks 误当结构段号切成独立段，
    # 据此重挂会删引文标记/拆段（实测 5dffc8a0：6 处引文被当 6 段，【0033】【0045】【0050】【0053】
    # 丢引文、【0056】的 [0079] 句被并入【0055】，当时靠 manual_override 手工撤销）。
    # 段号不可信时维持原样不重挂，交由主代理按原文写法把引文记为半角 [0035] 等处置。
    try:
        _T = parse(trans_text, autonumber=True)
        _tn = [n for n, _u in _T.units]
        if _T.numbered and any(_tn[i] < _tn[i - 1] for i in range(1, len(_tn))):
            return {"adopted": False, "src_text": src_text, "trans_text": trans_text,
                    "rows": [], "stats": {},
                    "notes": ["译文段号含回跳（疑似正文引文段号被误切为结构段号），段号不可信，"
                              "不采纳重挂，维持原样；引文段落号宜按原文写法记为半角 [NNNN]"]}
    except Exception:
        pass
    res = _realign_numbered_core(src_text, trans_text, width, band)
    try:
        S = parse(src_text, autonumber=True)
        T = parse(trans_text, autonumber=True)
        if not (S.numbered and T.numbered) or len(S) < 5:
            return res
        # 80cb：两侧段号序列完全相同 = 译者按原文段号逐段翻译，不再无视段号逐行重挂（会切错段界、丢行首标记）
        if [n for n, _b in S.bodies] == [n for n, _b in T.bodies]:
            return res
        a_ok, a_bad = _fit(S, res["trans_text"])
        if a_bad < max(3, 0.03 * len(S)):
            return res
        flat = re.sub(r"【[0-9０-９]{4}】|\[[0-9]{4}\]", "", trans_text)
        alt = _number_by_lines(S, flat, width, {"adopted": False, "src_text": src_text, "trans_text": trans_text,
                                                "rows": [], "notes": [], "stats": {}})
        if not alt["adopted"]:
            return res
        b_ok, b_bad = _fit(S, alt["trans_text"])
        if b_ok >= a_ok and a_bad - b_bad >= max(3, 0.03 * len(S)):
            alt["stats"]["replaced"] = {"by_para": [a_ok, a_bad], "by_lines": [b_ok, b_bad]}
            alt["notes"] = [f"译文段号与原文不是同一套，按段重挂后仍有 {a_bad} 段错位或落空，"
                            f"改为不看译文段号、逐行按内容挂到原文段号（{b_bad} 段）"] + alt["notes"][1:]
            return alt
    except Exception as exc:  # 备选失败不影响按段重挂结果
        res["notes"].append("逐行备选异常，未采用：%s" % type(exc).__name__)
    return res


def _realign_numbered_core(src_text, trans_text, width=4, band=80):
    """两侧都带段号时，按「结构标记硬锚定 + 内容 + 段号先验」把译文重挂到原文段号。

    返回 dict：adopted(bool)、src_text/trans_text（adopted 时为重写后的全文，否则原样）、
    rows=[{src_no, trans_nos}]、notes、stats。原文段号与正文不改，只把段尾标题行挪到下一段段首。
    只有「照号配对与结构标记冲突」且新配法的锚点证据不比照号差时才采纳。
    """
    S = parse(src_text, autonumber=True)
    T = parse(trans_text, autonumber=True)
    res = {"adopted": False, "src_text": src_text, "trans_text": trans_text,
           "rows": [], "notes": [], "stats": {}}
    if S.numbered and S.units and not T.numbered and T.units:
        return _number_by_lines(S, trans_text, width, res)
    if not (S.numbered and T.numbered) or not S.units or not T.units:
        return res
    s_marks, s_bodies = zip(*[_split_mark_line(u, S.style) for _no, u in S.units])
    t_bodies = [_split_mark_line(u, T.style)[1] for _no, u in T.units]
    _eh = [_split_embedded_heads(b) for b in t_bodies]
    t_bodies = [b for b, _n in _eh]
    t_emb = sum(n for _b, n in _eh)
    s_nos = [no for no, _u in S.units]
    t_nos = [no for no, _u in T.units]
    s_bodies, s_moved = _move_trailing_headings(s_bodies)
    t_bodies, t_moved = _move_trailing_headings(t_bodies)

    # 结构标记：两侧各自只出现一次的才当锚
    from collections import Counter
    s_keys = Counter(k for b in s_bodies for ln in b for k in [_line_key(ln)] if k)
    t_keys = Counter(k for b in t_bodies for ln in b for k in [_line_key(ln)] if k)
    pin = {}
    for i, b in enumerate(s_bodies):
        for ln in b:
            k = _line_key(ln)
            if k and s_keys[k] == 1 and t_keys.get(k) == 1:
                pin[k] = i

    # 段数差得多 = 译者把原文多段并成一段（235543：原文 83 段、译文 45 段），段内各句
    # 才对应原文各段，段号先验失效 → 按句切片、不加段号先验。
    count_off = abs(len(s_nos) - len(t_nos)) > max(2, 0.1 * len(s_nos))
    # 段数只差一两段（如译文少一行「【書類名】要約書」）也要按内容试挂，否则其后各段整体错一位
    small_off = len(s_nos) != len(t_nos) and not count_off
    # 译文切片：段首、以及每个带锚的行起一片；段数差得多时每句起一片。
    # 片内元素为 (行内续接?, 文本)：同一行切出的后续句标 True，回填时接回同一行。
    sign_pin = "H_sign" in pin and any(_is_sign_list(ln) for ln in s_bodies[pin["H_sign"]])

    def _mk_segs(fine):
        segs = []          # [orig_unit_index, key, [(cont, text)]]
        for j, b in enumerate(t_bodies):
            cur = None
            hd_list = False
            for ln in b:
                k = _line_key(ln)
                k = k if k in pin else None
                # 符号说明清单行跟着「符号说明」锚走（364f：标题在译文【0008】段尾，清单被拆到【0009】段首）
                if k is None and sign_pin and _is_sign_list(ln):
                    k = "H_sign"
                # 标题后面跟着的短列表行（如「符号说明」下的「1 试剂库」）整体成片，不按行拆散到各原文段
                if fine and _heading_key(ln):
                    hd_list = True
                elif hd_list and k is None and cur is not None and len(ln.strip()) <= 40 and not re.search(r"[。．]", ln):
                    cur[2].append((False, ln))
                    continue
                else:
                    hd_list = False
                # 片里只有章节标题行（如「用于解决课题的手段」）时，下一句并入同一片，不让标题单独占一个原文段
                pieces = _sentences(ln) if (fine and k is None) else [ln]
                for pi, pc in enumerate(pieces):
                    kk = k if pi == 0 else None
                    cont = pi > 0
                    if cur is None or kk is not None or (fine and pc.strip() and any(x.strip() and not _heading_key(x) for _c, x in cur[2])):
                        if cur is not None and kk is not None and cur[1] is None and not any(x.strip() for _c, x in cur[2]):
                            cur[1] = kk; cur[2].append((cont, pc)); continue
                        cur = [j, kk, [(cont, pc)]]
                        segs.append(cur)
                    else:
                        cur[2].append((cont, pc))
            if cur is None:
                segs.append([j, None, []])
        return segs

    segs = _mk_segs(count_off)
    # 同一锚组内（连续、指向同一原文段）的片在打分时各自独立，无需合并

    # 照号配对的冲突数
    s_index = {no: i for i, no in enumerate(s_nos)}
    conflicts = [(t_nos[j], s_nos[pin[k]]) for j, k, _l in segs
                 if k is not None and s_index.get(t_nos[j]) != pin[k]]
    res["stats"].update({"pins": len(pin), "pin_conflicts_by_number": len(conflicts),
                         "src_headings_moved": s_moved, "trans_headings_moved": t_moved, "trans_heads_split": t_emb,
                         "count_off": count_off, "small_off": small_off and not conflicts})
    def _headings_only():
        if s_moved != t_moved:
            # 段号一致，但两侧标题行放的位置不同（日文在上一段段尾、中文在下一段段首）→ 只统一标题行
            def _render(marks, bodies, pre):
                out = "\n".join(mk + ("\n" + "\n".join(b) if b else "") for mk, b in zip(marks, bodies))
                return (pre.strip() + "\n" + out) if pre.strip() else out
            t_marks = [_split_mark_line(u, T.style)[0] for _no, u in T.units]
            res.update({"adopted": True, "headings_only": True,
                        "src_text": _render(s_marks, s_bodies, S.preamble) if s_moved else src_text,
                        "trans_text": _render(t_marks, t_bodies, T.preamble) if t_moved else trans_text,
                        "rows": [{"src_no": no, "trans_nos": [no]} for no in s_nos]})
            res["notes"].append(f"两侧标题行位置不同，已统一挪到下一段段首（原文 {s_moved} 行、译文 {t_moved} 行），段号未改")
        return res

    # 段数只差一两段且无锚点冲突：按内容试挂（不加段号先验），证据严格变好才采纳，否则同段号一致时处理
    small_off = small_off and not conflicts
    if not conflicts and not count_off and not small_off:
        res["notes"].append("译文段号与原文结构标记一致，维持按段号配对")
        return _headings_only()

    def _solve(segs, displaced, fine, bonus=None):
        bonus = (not fine) if bonus is None else bonus
        m, n = len(s_bodies), len(segs)
        s_txt = ["\n".join(b) for b in s_bodies]
        s_anc = [_anchor(t) for t in s_txt]
        g_txt = ["\n".join(x for _c, x in l) for _j, _k, l in segs]
        g_anc = [_anchor(t) for t in g_txt]

        def sc(jj, i):
            j, k, _l = segs[jj]
            v = 0.0
            if g_txt[jj].strip():
                nu, lu, bu = g_anc[jj]
                nb, lb, bb = s_anc[i]
                # 按句切片时片小段大，对称 Jaccard 偏向短段；汉字二元组改用「片被段覆盖」的比例
                bj = (0.5 * _jaccard(bu, bb) + 0.5 * (len(bu & bb) / len(bu) if bu else 0.0)) if fine else _jaccard(bu, bb)
                v = 0.3 * _contain(nu, nb) + 0.2 * _contain(lu, lb) + 0.5 * bj
            if s_nos[i] == t_nos[j] and bonus and not small_off and not displaced:
                v += REALIGN_NUM_BONUS
            if k is not None:
                v += 0.0 if pin[k] == i else -REALIGN_PIN
            return v

        NEG = float("-inf")
        E = REALIGN_EMPTY
        dp = [[NEG] * m for _ in range(n)]
        bk = [[-1] * m for _ in range(n)]

        def window(jj):
            j = segs[jj][0]
            c = s_index.get(t_nos[j], int(j * m / max(len(t_bodies), 1)))
            lo, hi = max(0, c - band), min(m, c + band + 1)
            k = segs[jj][1]
            if k is not None:
                lo, hi = min(lo, pin[k]), max(hi, pin[k] + 1)
            return lo, hi

        lo, hi = window(0)
        for i in range(lo, hi):
            dp[0][i] = sc(0, i) - i * E
        for jj in range(1, n):
            prev = dp[jj - 1]
            run_v, run_i = NEG, -1          # max_{i'<i} prev[i'] + i'*E
            best_upto = []
            for i in range(m):
                best_upto.append((run_v, run_i))
                if prev[i] != NEG and prev[i] + i * E > run_v:
                    run_v, run_i = prev[i] + i * E, i
            lo, hi = window(jj)
            for i in range(lo, hi):
                cand = (prev[i], i) if prev[i] != NEG else (NEG, -1)
                rv, ri = best_upto[i]
                # 同一行里切出的续句换到下一原文段要多付一点：证据打平时留在本段
                sw = REALIGN_CONT_SWITCH if segs[jj][2] and segs[jj][2][0][0] else 0.0
                if ri >= 0 and rv - (i - 1) * E - sw > cand[0]:
                    cand = (rv - (i - 1) * E - sw, ri)
                if cand[0] == NEG:
                    continue
                dp[jj][i] = cand[0] + sc(jj, i)
                bk[jj][i] = cand[1]
        last = max(range(m), key=lambda i: dp[n - 1][i] - (m - 1 - i) * E if dp[n - 1][i] != NEG else NEG)
        if dp[n - 1][last] == NEG:
            return None
        assign = [0] * n
        i = last
        for jj in range(n - 1, -1, -1):
            assign[jj] = i
            i = bk[jj][i]

        new_t = [[] for _ in range(m)]
        trans_nos = [[] for _ in range(m)]
        prev_i = None
        for jj, i in enumerate(assign):
            for cont, x in segs[jj][2]:
                if cont and prev_i == i and new_t[i]:
                    new_t[i][-1] += x
                else:
                    new_t[i].append(x.lstrip() if cont else x)
                prev_i = i
            tn = t_nos[segs[jj][0]]
            if tn not in trans_nos[i]:
                trans_nos[i].append(tn)

        for j, k, l in displaced:
            i = pin[k]
            for cont, x in l:
                new_t[i].append(x.lstrip() if cont else x)
            if t_nos[j] not in trans_nos[i]:
                trans_nos[i].append(t_nos[j])

        def ok_rows(pairs):
            return {i for i, (a, b) in enumerate(pairs) if a.strip() and b.strip() and _pair_sim(a, b) >= SIM_EVIDENT}
        t_by_no = {no: "\n".join(b) for no, b in zip(t_nos, t_bodies)}
        old_set = ok_rows([(s_txt[i], t_by_no.get(s_nos[i], "")) for i in range(m)])
        new_set = ok_rows([(s_txt[i], "\n".join(new_t[i])) for i in range(m)])
        old_ok, new_ok = len(old_set), len(new_set)
        left_conf = sum(1 for jj, (j, k, _l) in enumerate(segs) if k is not None and assign[jj] != pin[k])
        return {"new_t": new_t, "trans_nos": trans_nos, "m": m, "old_ok": old_ok, "new_ok": new_ok, "left_conf": left_conf,
                "old_set": old_set, "new_set": new_set}

    def _bad(sol):
        return sol is None or sol["left_conf"] or sol["new_ok"] < sol["old_ok"] or (small_off and sol["new_ok"] <= sol["old_ok"])

    sol = _solve(segs, [], count_off)
    if not count_off:
        # 段数相近但有并段（译者把两段并成一段、或锚点冲突）：按句切片再试一次（保留同号加分），证据更好才用
        # 只在不拆散原有任何一处明显对上的段、且确有新增时才用（4dc97b34：译者拆段的案子按句切会把无编号的句挂错位）
        solf = _solve(_mk_segs(True), [], True, bonus=True)
        base = solf and (solf["old_set"] if _bad(sol) else sol["new_set"])
        if solf is not None and not _bad(solf) and base <= solf["new_set"] and solf["new_ok"] > len(base):
            sol = solf
            res["stats"]["fine_segs"] = True
    if _bad(sol):
        # 少量锚的位置与段号推定位置相差很远（如译者把「符号说明」挪到附图说明后面，原文在末段），
        # 单调配对无法兼顾 → 这几片移出配对、按锚直接回填，其余重挂；证据更好才用
        _ns, _nt = len(s_nos), max(len(t_bodies), 1)
        far = [jj for jj, (j, k, _l) in enumerate(segs) if k is not None and
               abs(pin[k] - s_index.get(t_nos[j], int(j * _ns / _nt))) > max(3, _ns // 5)]
        npin = sum(1 for _j, k, _l in segs if k is not None)
        if far and len(far) <= max(2, npin // 5):
            fs = set(far)
            # 段号已不是同一套：不再给同号加分，并按句切片（译者并段时也能拆开）
            fsegs = _mk_segs(True)
            fl = [sg for sg in fsegs if sg[1] is not None and any(sg[1] == segs[jj][1] for jj in far)]
            _fl = {id(sg) for sg in fl}
            sol2 = _solve([sg for sg in fsegs if id(sg) not in _fl], fl, True)
            if not _bad(sol2):
                sol = sol2
                res["stats"]["pins_displaced"] = [s_nos[pin[segs[jj][1]]] for jj in far]
    if sol is None:
        res["notes"].append("重挂求解失败，维持按段号配对")
        return res
    new_t, trans_nos, m = sol["new_t"], sol["trans_nos"], sol["m"]
    old_ok, new_ok, left_conf = sol["old_ok"], sol["new_ok"], sol["left_conf"]
    res["stats"].update({"evident_rows_by_number": old_ok, "evident_rows_realigned": new_ok,
                         "pin_conflicts_after": left_conf,
                         "src_only": [s_nos[i] for i in range(m) if not any(x.strip() for x in new_t[i])]})
    if left_conf or new_ok < old_ok or (small_off and new_ok <= old_ok):
        res["notes"].append(f"重挂后锚点证据未改善（{new_ok} vs 照号 {old_ok}，残留冲突 {left_conf}），维持按段号配对")
        return _headings_only() if small_off else res

    src_out = []
    for mark, body in zip(s_marks, s_bodies):
        src_out.append(mark + ("\n" + "\n".join(body) if body else ""))
    src_txt = "\n".join(src_out)
    if S.preamble.strip():
        src_txt = S.preamble.strip() + "\n" + src_txt
    units = [(s_nos[i], "\n".join(x for x in new_t[i] if x.strip())) for i in range(m)
             if any(x.strip() for x in new_t[i])]
    res.update({"adopted": True, "src_text": src_txt,
                "trans_text": render_numbered(units, width, T.preamble),
                "rows": [{"src_no": s_nos[i], "trans_nos": trans_nos[i]} for i in range(m)]})
    moved = [f"原文【{s_nos[i]:0{width}d}】←译文" + "、".join(f"【{x:0{width}d}】" for x in trans_nos[i])
             for i in range(m) if trans_nos[i] != [s_nos[i]]]
    why = (f"{len(conflicts)} 处结构标记对不上，如译文【{conflicts[0][0]:0{width}d}】的内容在原文【{conflicts[0][1]:0{width}d}】"
           if conflicts else f"原文 {len(s_nos)} 段、译文 {len(t_nos)} 段")
    res["notes"].append(f"译文段号与原文不是同一套（{why}），已按结构标记+内容把译文重挂到原文段号；"
                        f"段号与原文不同的段：" + "；".join(moved[:40]))
    return res


if __name__ == "__main__":       # 自检
    import sys
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        print("用法: python3 para_mark.py [文件 …]（无参数读 stdin；输出段数/自带段号/样式）")
        sys.exit(0)
    for p in sys.argv[1:] or ["-"]:
        t = sys.stdin.read() if p == "-" else open(p, encoding="utf-8").read()
        r = parse(t)
        print(f"{p}: 段数={len(r)} 自带段号={r.numbered} 样式={r.style} "
              f"前言={len(r.preamble)}字")

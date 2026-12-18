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
_FW = str.maketrans("０１２３４５６７８９", "0123456789")

# 说明书里的固定标题（中日英）。这些行不带段号，且按既有语义归**上一段**。
HEADINGS = frozenset({
    # 中
    "技术领域", "背景技术", "发明内容", "发明所要解决的课题", "发明所要解决的技术问题",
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
        buf.append(s)
        if _STRUCT_HEAD.match(s) or _BARE_WRAP.match(s):
            continue
        if s.endswith(_END_PUNCT):
            units.append("\n".join(buf))
            buf = []
            continue
        if len(buf) > 1 and _starts_claim(s):
            units.append("\n".join(buf[:-1]))
            buf = [s]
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
    """去掉段首的段号标记（标记与正文可能同行）。"""
    pats = _STYLE_DEFS if style is None else tuple(d for d in _STYLE_DEFS if d[0] == style)
    for _name, pat in pats:
        m = re.compile(pat).match(text)
        if m:
            return text[m.end():].strip()
    return text.strip()


def parse(text, autonumber=True):
    """按段号切段；无段号时（autonumber=True）按非空行补号。

    注意：**不对全文做全角→半角替换**——段号本身的全角数字在 _to_int 里归一，
    正文里原本的全角数字保持原样（既有两个脚本的 translate(_FW_DIGITS) 会
    连正文数字一起改掉，属内容污染）。
    """
    if not text or not text.strip():
        return ParaResult([], False, None)

    lines = text.splitlines()
    picked = pick_style(lines)

    if picked:
        name, rx, _n = picked
        units, cur_no, cur_lines, preamble = [], None, [], []
        for ln in lines:
            hit = match_mark(ln, rx)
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

    head, start = _split_title_head(lines)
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
    BASE = -0.30           # 配对基线：sim 要超过 0.30 才「划算」
    m, n = len(A), len(B)
    if not m or not n:
        return [(i, None) for i in range(m)] + [(None, j) for j in range(n)]
    ancA = [_anchor(t) for t in A]          # 预计算：DP 内每对只做集合运算
    ancB = [_anchor(t) for t in B]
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
            best = (dp[i - 1][j - 1] + _sim_anchored(ancA[i - 1], ancB[j - 1]) + BASE, 0)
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

    out = []
    for i, j in lead:                  # 前导落单段：只够得着第一行
        if _absorb_ok(rows[0], i, j, A, B):
            push(rows[0], i, j, front=True)
        else:
            out.append(as_row(i, j))
    out.append(rows[0])

    for k, units in enumerate(gaps):
        nxt = rows[k + 1] if k + 1 < len(rows) else None
        hold_next = []
        for i, j in units:
            # 同一段落只并进一侧：比较「上一行」与「下一行」谁的对侧文本更像它
            sp = _absorb_score(rows[k], i, j, A, B)
            sn = _absorb_score(nxt, i, j, A, B) if nxt is not None else -1.0
            best = max(sp, sn)
            if best < SIM_ABSORB:
                out.append(as_row(i, j))          # 够不着，如实留空
            elif sn >= sp:
                hold_next.append((i, j))          # 并进下一行（待会儿挂到它前面）
            else:
                push(rows[k], i, j)               # 并进上一行
        for i, j in reversed(hold_next):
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


if __name__ == "__main__":       # 自检
    import sys
    for p in sys.argv[1:] or ["-"]:
        t = sys.stdin.read() if p == "-" else open(p, encoding="utf-8").read()
        r = parse(t)
        print(f"{p}: 段数={len(r)} 自带段号={r.numbered} 样式={r.style} "
              f"前言={len(r.preamble)}字")

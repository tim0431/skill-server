import os
from pathlib import Path
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""权项起始标记的唯一实现（runner.py 与 scripts/*.py 共用）。

为什么要有这个模块
------------------
原先 runner.py 与 6 个脚本各写了一份「权项起始标记」正则，口径互不相同：

  runner.py                            只认【权利要求N】/【請求項N】
  align_sentences.py                   【…】 或  ^N[、．.）)]
  check_antecedent.py                  同上
  detect_jp_chars.py                   同上
  deterministic_checks.py              同上
  count_term_occurrence.py             ^N 后跟 [.．、,，空白] 就算（很松）
  detect_structure_risks.py            同上（很松）
  pre_scan.py                          同上（很松）

后果：runner 与脚本对同一份文稿切出的权项号不一致——脚本按权项号产出的候选，
在报告里找不到对应权项文本，AI 只能看到「原文有、译文空」，于是通篇判
「未提供译文」。实测 NTD 全库 1713 份带「权利要求书/特許請求の範囲」标题的
文稿（用 docx_to_text_supsup 的真实输出统计），runner 侧只有 548 份（31%）
能切出权项，中文译稿的主流写法 N、 几乎全为 0 项。

实测标记口径（1713 份）
----------------------
    N、/N.                       1070 份   中文译稿主流
    【权利要求N】/【請求項N】       515 份   日文原稿主流
    [权利要求N]                    46 份
    （附记N）/附記N                 与主权项并列的另一份清单（「上述」体）
统一口径后能切出权项的比例 31% → 98%（余下 21 份是空模板，切不出才对）。
"""

import textnorm
import re

# ── 分节标题 ──────────────────────────────────────────────
# 权利要求书在日文原稿里有两种写法，实务里都大量出现：
#   ① 明細書内の見出し   「【特許請求の範囲】」  ← 整个标题被【】包住
#   ② 書類単位の出願     「【書類名】特許請求の範囲」
# 中文侧常写作「权   利   要   求   书」（字间有空格）。
# 故比对前要去空白、剥文件前缀、剥外层括号 —— 三件都做才齐（见 _norm_title）。
# ⚠️ 早期版本只做了前两件，导致 ① 下的整块权项切不出来（2026-09-24 实测命中）。
CLAIM_SECTION_TITLES = frozenset({
    "特許請求の範囲", "請求の範囲", "権利請求の範囲",
    "权利要求书", "權利要求書", "権利要求書",
    "权利要求", "權利要求", "権利要求",
    "クレーム", "クレーム一覧", "CLAIMS", "Claims", "claims",
})

DOC_TITLE_PREFIXES = ("【書類名】", "[文件名]", "[書類名]", "【文件名】", "書類名")

# 标题的外层包裹括号。日文明細書里的分节标题写作「【特許請求の範囲】」——
# 整个标题被【】包住，而**没有**【書類名】前缀；只有以「書類名」为单位出願的
# 文稿才写「【書類名】特許請求の範囲」。两种都在实务里大量出现，比对前必须
# 把这层包裹剥掉，否则第二种写法下的整块权项都切不出来。
_BRACKET_PAIRS = (("【", "】"), ("［", "］"), ("[", "]"))

# 权项区到下一份文件标题为止。CN 常规排版是「权利要求书」在前、「说明书」在后，
# 若不截断，权项区会一路延伸到文末，把说明书正文里的编号列表当成权项。
SECTION_END_TITLES = frozenset({
    "说明书", "說明書", "明細書",
    "摘要", "说明书摘要", "要約書", "要约书",
    "附图说明", "附圖說明", "圖式", "図面",
})

# 上表里属于「说明书正文」的那几个 —— 权项区之后的终止标题若是它，
# 说明正文排在权项区后面（CN 公开文本顺序），那段必须并回说明书，不能丢。
SPEC_BODY_TITLES = frozenset({"说明书", "說明書", "明細書"})

_FW2HW = textnorm.FW_DIGITS

# ── 权项起始标记 ───────────────────────────────────────────
# (正则, 是否强标记)。强标记指「带括号或带『附记』字样、误命中概率低」的写法，
# 只有在整篇文档兜底时才允许用到；弱标记（【N】/ N、）在正文里太常见，
# 必须先把范围收敛到权项区再用。
CLAIM_PATTERNS = (
    (re.compile(r"^【(?:权利要求|請求項|権利要求|技术方案|技術方案)\s*([0-9]+)】\s*"), True),
    (re.compile(r"^[\[［](?:权利要求|請求項|権利要求|技术方案|技術方案)\s*([0-9]+)[\]］]\s*"), True),
    (re.compile(r"^[（(](?:附记|附記)\s*([0-9]+)[）)]\s*"), True),
    (re.compile(r"^(?:附记|附記)\s*([0-9]+)\s*[、.．:：]?\s*"), True),
    # 日文补正書常见【１】（補正あり）——无「請求項」字样，只有【N】。
    # {1,3} 是刻意的：说明书的段号标记是 4 位（【0001】），N 位不重叠。
    (re.compile(r"^【([0-9]{1,3})】\s*"), False),
    # (?![0-9]) 挡住「1.5倍」这类小数，否则权项 1 会被它再切一刀
    (re.compile(r"^([0-9]{1,3})\s*[、.．](?![0-9])\s*"), False),
)

# 弱标记（N、/【N】）的样式序号，供调用方判断「本次是不是靠弱标记切的」
WEAK_STYLES = frozenset(i for i, (_, strong) in enumerate(CLAIM_PATTERNS) if not strong)


def strip_doc_title_prefix(s):
    """去掉「【書類名】」/「[文件名]」等文件标题前缀。"""
    for p in DOC_TITLE_PREFIXES:
        if s.startswith(p):
            return s[len(p):]
    return s


def strip_bracket_wrap(s):
    """剥掉整体包裹标题的一层括号：『【特許請求の範囲】』→『特許請求の範囲』。

    只剥「整串被同一对括号包住」的情形，不做括号内容的截取，
    因此『【物件名】　　特許請求の範囲　22』这类**页眉**不会被误剥、也就不会被
    误认成分节标题（J-PlatPat 下载件每页都带这种页眉，若误认会把权项区锚到第 1 页）。
    """
    for a, b in _BRACKET_PAIRS:
        if len(s) > len(a) + len(b) and s.startswith(a) and s.endswith(b):
            return s[len(a):-len(b)]
    return s


def norm_line(line):
    """全角数字归一为半角。

    str.translate 是 1:1 映射，字符数不变，所以匹配结果里的 end() 偏移
    可以直接用在原始行上，不会破坏正文。
    """
    return line.translate(_FW2HW)


def _norm_title(line):
    """把一行归一成可与标题集合比较的形式。

    顺序要紧：先去掉空白（「权  利  要  求  书」）、再剥文件前缀
    （「【書類名】…」）、最后剥外层括号（「【特許請求の範囲】」）。
    ```
    【書類名】特許請求の範囲  → 特許請求の範囲   ✓
    【特許請求の範囲】        → 特許請求の範囲   ✓
    【請求の範囲】            → 請求の範囲       ✓
    权  利  要  求  书         → 权利要求书       ✓
    【請求項１】              → 請求項1          ✗（不是标题，是权项标记）
    【技術分野】              → 技術分野         ✗（不是标题集合里的词）
    ```
    """
    s = norm_line(line).strip().replace(" ", "").replace("\u3000", "")
    return strip_bracket_wrap(strip_doc_title_prefix(s))


def is_claim_section_title(line):
    return _norm_title(line) in CLAIM_SECTION_TITLES


def is_section_end_title(line):
    return _norm_title(line) in SECTION_END_TITLES


def is_spec_body_title(line):
    """是不是「说明书」正文标题（区别于「摘要 / 図面 / 附图说明」等其他分节标题）。

    只用于一件事：判断权项区**之后**那一段是说明书正文（CN 公开文本顺序），
    还是附图/摘要（日文原稿顺序）。见 split_parts 的注释。
    """
    return _norm_title(line) in SPEC_BODY_TITLES


def match_claim(line):
    """判断一行是不是权项起始行。

    返回 (权项号, 去掉标记后的正文, 样式序号)；不是则返回 None。
    """
    raw = line.strip()
    s = norm_line(raw)
    for i, (pat, _strong) in enumerate(CLAIM_PATTERNS):
        m = pat.match(s)
        if m:
            return int(m.group(1)), raw[m.end():].strip(), i
    return None


def claim_mark_end(line):
    """返回该行权项标记的结束偏移；不是权项起始行则返回 None。

    供只需要「去掉标记」的调用方使用（match_claim 返回的正文经过 strip，
    反推偏移在正文含首尾空白时会算错）。norm_line 是 1:1 映射，偏移可直接
    用在原行上。
    """
    s = norm_line(line.strip())
    for pat, _strong in CLAIM_PATTERNS:
        m = pat.match(s)
        if m:
            return m.end()
    return None


def pick_style(lines, loose=True):
    """选出该文稿实际使用的标记样式：取**首个**出现的标记的样式。

    一份文稿里可能并列两份清单——主权项用「所述」、附记用「上述」
    （实测 198490 / 213229 / 227640 均如此）。若两种都收，两份清单的
    权项号会互相覆盖。取首个出现的样式即可稳定锁定真正的主权项清单。
    """
    for line in lines:
        s = norm_line(line.strip())
        for i, (pat, strong) in enumerate(CLAIM_PATTERNS):
            if not loose and not strong:
                continue
            if pat.match(s):
                return i
    return None


def split_claims_list(text, loose=True, keep_mark=False):
    """切权项，返回 [(权项号, 权项文本)]。

    keep_mark=False 时权项文本不含首行的编号标记（align_sentences 等要）；
    keep_mark=True 时保留原始行（count_term_occurrence 等要）。
    """
    lines = text.splitlines()
    style = pick_style(lines, loose=loose)
    if style is None:
        return []
    pat, is_strong = CLAIM_PATTERNS[style]
    extra_claim_pats = [CLAIM_PATTERNS[0][0], CLAIM_PATTERNS[1][0]] if not is_strong else []
    out, no, buf = [], None, []
    for line in lines:
        nl = norm_line(line.strip())
        m = pat.match(nl)
        if not m and extra_claim_pats:
            for sp in extra_claim_pats:
                m = sp.match(nl)
                if m:
                    break
        if m:
            if no is not None:
                out.append((no, "\n".join(buf).strip()))
            no, buf = int(m.group(1)), [line if keep_mark else line.strip()[m.end():]]
        elif no is not None:
            buf.append(line)
    if no is not None:
        out.append((no, "\n".join(buf).strip()))
    # 若首条识别出的权项号为 2（如开头漏标「1、」），尝试从其前正文恢复无项号首项权1
    if os.environ.get("PP_CLAIM1_UNNUM", "1") != "0" and out and out[0][0] == 2:
        pre_lines = []
        for ln in lines:
            if pat.match(norm_line(ln.strip())):
                break
            s_ln = ln.strip()
            if not s_ln or is_claim_section_title(s_ln) or is_section_end_title(s_ln):
                continue
            pre_lines.append(ln)
        pre_body = "\n".join(pre_lines).strip()
        if len(pre_body) >= 15 and re.search(r"一种|其特征在于|包括|具备|方法|装置|系统|所述|を備え|ことを特徴", pre_body):
            out.insert(0, (1, pre_body))
    # 编号重复且后一条只有编号没有正文（Word 自动编号残留的空行「1、」）：丢掉空的那条，
    # 否则 split_claims 的 dict 会让它覆盖真正的权1（235540 实测：权1 变空串，引用基础/符号对等全项误报）。
    body = {}
    for n, t in out:
        if _claim_body(t, keep_mark):
            body[n] = True
    return [(n, t) for n, t in out if _claim_body(t, keep_mark) or not body.get(n)]


def _claim_body(t, keep_mark):
    if keep_mark:
        lines = t.splitlines()
        if not lines:
            return False
        end = claim_mark_end(lines[0]) or 0
        t = lines[0].strip()[end:] + "\n".join(lines[1:])
    return bool(t.strip())


def split_claims(text, loose=True, keep_mark=False):
    """切权项，返回 {权项号: 权项文本}。

    编号重复时后者覆盖前者——同一样式内不应出现重复编号，出现了说明
    该文稿本身有问题，此处不擅自合并（交由读者的 parity 检查去报）。
    """
    return dict(split_claims_list(text, loose=loose, keep_mark=keep_mark))


def find_claims_section(text):
    """取出权项区原文（含标题行，到下一份文件标题为止）。找不到返回 ""。"""
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if is_claim_section_title(line):
            start = i
            break
    if start is None:
        return ""
    for j in range(start + 1, len(lines)):
        if is_section_end_title(lines[j]):
            return "\n".join(lines[start:j])
    return "\n".join(lines[start:])


def split_parts(text):
    """切成 (head, claims, tail, tail_is_spec)。三段按顺序拼回即为原文。

    head / claims / tail 都是 str（可能为空串）。分节顺序有两种常态：

      · 日文原稿：「【書類名】明細書 → 【書類名】特許請求の範囲 → 【書類名】要約書/図面」
        → head = 明細書（正文），tail = 要約書/図面（**不是**说明书正文），tail_is_spec=False
      · CN 公开文本/申请文件：「摘要 → 权利要求书 → 说明书」
        → head = 摘要，tail = 说明书正文，tail_is_spec=True

    ⚠️ `split_spec_claims` 过去只返回 head 当说明书，于是**第二种顺序下整份说明书
       被静默丢弃**（实测 8 份 *_ChineseSpec.docx 里 7 份中招，
       单份最多丢 62,266 字符 ≈ 全文 96%），且报告只显示「说明书 1 段」而不报错。
       故拆出本函数：让调用方既能拿到合并后的 spec，也能知道正文到底在哪一段。
    """
    lines = text.splitlines()
    start = -1
    for i, line in enumerate(lines):
        if is_claim_section_title(line):
            start = i
            break
    if start < 0:
        return text, "", "", False
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if is_section_end_title(lines[j]):
            end = j
            break
    return ("\n".join(lines[:start]), "\n".join(lines[start:end]),
            "\n".join(lines[end:]), end < len(lines) and is_spec_body_title(lines[end]))


def split_spec_claims(text):
    """按标题行分成 (说明书, 权利要求书) 两段。

    权利要求书那段**截断到下一份文件标题**，理由见 SECTION_END_TITLES 注释。
    说明书 = 权项区**之前**那一段；若权项区之后的终止标题是「说明书」正文标题
    （CN 公开文本顺序），那一段也并进来 —— 否则整份说明书会被丢掉（见 split_parts）。
    找不到权利要求书标题时第二个返回值为 ""（调用方自行决定兜底策略）。
    """
    head, claims, tail, tail_is_spec = split_parts(text)
    if tail_is_spec and tail.strip():
        spec = f"{head}\n{tail}" if head.strip() else tail
    else:
        spec = head
    return spec, claims

#!/usr/bin/env python3
"""
deterministic_checks.py — 数字/编号类确定性检查 (v3.1.0 — P1-2；v3.2.19 增 num_parity 汉字数字归一化补偿)

凡能用确定性规则判定的检查，不交给 AI：附图标记/数字对账、编号家族序列、
权利要求引用、段落引用、上下标对账。产出候选问题（severity=B，待 A2/B 确认），
与预扫描四脚本并行执行。

检查项：
  1. num_parity     — 段落级数字多重集对账（原文 vs 译文；附图标记/数量/日期漏译即命中）
  2. family_seq     — 编号家族序列（式N/数N/図N/ステップN 的跳号/缺号/原文译文家族不一致）
  3. claim_ref      — 权利要求引用合法性（引用的权利要求必须存在且编号在前）
  4. para_ref       — 段落引用存在性（正文中引用的【00XX】段落必须存在）
  5. subsup_parity  — 上下标数量对账（_{x}/^{x} 标记 + Unicode 上下标字符）
  6. pair_symbol    — 译文成对符号对账（括号/引号/书名号成对性）
  7. target_eq_source — 译文=源文（漏翻译/日文残留）
  8. fullwidth_halfwidth — 全角/半角标点与空白混用（半角标点紧邻汉字、双空格、全角空格）
  10. format_marks — v4.6.4：全角～/摘要标签/附图标题（代理人定稿常改项）
  9. multiplicative_frame — 量化框架候选（v4.0.6）：日文「N倍高い／N倍多く／％増」与中文
     「高N倍／多N倍／增加N倍」的基准点错位。数字字符串一致时脚本层原本完全看不见，
     本案 233078 的「1.2倍高く→高1.2倍」「1.01～1.20倍多く→多1.01倍至1.20倍」即此类型。

用法：
  python3 deterministic_checks.py \
      --src workspace/{案号}/原文_spec_split.txt \
      --trans workspace/{案号}/译文_spec_split.txt \
      --scope spec -o workspace/{案号}/_deterministic_spec.csv

  权利要求：--scope claim，OA 模式：--scope spec（numbered 版文本）
"""

import textnorm
import argparse
import csv
import re
import unicodedata
import sys
from collections import Counter
from pathlib import Path
import claim_mark  # 权项标记的唯一实现（与 runner.py 共用）
import para_mark  # 段号标记的唯一实现（与 runner.py 共用）

_FW_DIGITS = textnorm.FW_DIGITS


# Unicode 上下标字符范围（对齐 docx_to_text_subsup.py v2.20.2 的 _SUBSUP_RE）
_SUBSUP_CHARS = (
    "\u00b2\u00b3\u00b9"
    "\u02b0-\u02ff"
    "\u1d2c-\u1d6a"
    "\u1d9c-\u1dbf"
    "\u2070-\u209f"
    "\u2c7c"
)
_SUBSUP_RE = re.compile(f"[{_SUBSUP_CHARS}]")
_SPACED_UNIT_SUP = re.compile(r"(?<![A-Za-zＡ-Ｚａ-ｚ])[cmkμµｃｍｋ]?[mｍ][ 　]([２３23])(?![0-9０-９．.,，])")
_MARKER_RE = re.compile(r"[_^]\{[A-Za-z0-9Ａ-Ｚａ-ｚ０-９+\-=−()（）]+\}")

# 编号家族：家族名 → (日文/原文模式, 中文译文模式)
FAMILIES = [
    ("式", re.compile(r"(?<![数学])式\s*(\d+)")),
    ("数", re.compile(r"(?:(?:数学式|数式)|(?<![\u4e00-\u9fff\u3040-\u30ffA-Za-z])数)\s*(\d+)(?![個个本枚回次つ件種种層层])")),
    ("図/图", re.compile(r"[図图]\s*(\d+)")),
    ("步骤", re.compile(r"(?:ステップ|步骤)\s*(\d+)")),
]


def split_paragraphs(text: str) -> dict:
    """按段号切段，返回 {段号: 段正文}。统一走 scripts/para_mark.py。

    原先本文件自带一份「无段号则按空行分块 1..N」的**静默回退**——实测它把
    184 段并成 15 块，产出与对侧完全不对齐的假数据却全流程绿灯。现统一到
    唯一实现（para_mark），段号口径与 runner / 其它脚本天然一致。
    """
    return para_mark.as_dict(para_mark.parse(text, autonumber=True), body=True)



def split_claims(text: str) -> dict:
    """按权利要求起始行切分，返回 {权项号: 权项正文}。

    标记识别统一走 scripts/claim_mark.py——runner 与各脚本共用一份口径。
    原先每个脚本各写一份正则且互不一致，实测 runner 侧只认【权利要求N】，
    中文译稿（主流写法「1、」）被切成 0 项，脚本按权项号产出的候选在报告里
    找不到对应权项文本，AI 只能判「未提供译文」。
    """
    return claim_mark.split_claims(text)


def strip_markers(text: str) -> str:
    """去掉段落/权项标记（引用性段落号由 para_ref 单独检查）。

    v4.5.1：原来只认全角【00XX】。实测 233078 译文用半角 `[0011]`、权项起头用 `[-0000]`，
    两种都被当成正文数字，num_parity 因此报「译文多出 0011 / 0000」——纯标记噪声。
    现覆盖：【0011】/ [0011] / [-0000] / ［0011］/ （0011） 五种写法（含全角数字）。
    """
    text = re.sub(r"【\s*[0-9０-９]{1,4}\s*】", "", text)
    # 四位数标记（0011 / 0073）与权项起头 [-0000]：只删这两种，避免误删正文里的 [1]/[2] 列表项
    text = re.sub(r"[\[［]\s*4?-?\s*[0-9０-９]{4}\s*[\]］]", "", text)
    text = re.sub(r"\[-\s*[0-9０-９]{1,4}\s*\]", "", text)
    return text


def _strip_body_markers(text: str, scope: str) -> str:
    """剥离段落标记与权利要求行首编号，供纯正文字符级硬规则使用。"""
    s = strip_markers(text)
    if scope in ("claim", "claims"):
        s = re.sub(r"^\s*(?:【(?:請求項|权利要求|请求项)\s*[0-9０-９]+】|[0-9０-９]+\s*[、．.）)])\s*", "", s)
    return s


def extract_numbers(text: str) -> Counter:
    """数字/附图标记多重集（v4.4.9 统一走 textnorm.numbers；3edf 去纯整数前导零，如 ００５０ → 50）"""
    raw = textnorm.numbers(strip_markers(text))
    out = Counter()
    for k, cnt in raw.items():
        nk = k.lstrip("0") or "0" if k.isdigit() else k
        out[nk] += cnt
    return out


# ---- v3.2.19 新增：汉字数字归一化（num_parity 补偿）----
# 译文常把原文的阿拉伯数字转写为汉字数字（第１→第一、１回→一次、１周期→一周期、１の→一个），
# 旧 extract_numbers 只认 \d，导致 num_parity 把这些「转换」误判为「漏译」。
# 以下两个函数把汉字数字归一化为阿拉伯数字参与对账，纯查表 + 正则，无任何语义判断。

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
             "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000}
# 「第X」序数 + 「X量词」，只在这两类上下文里认汉字数字，避免「一致/统一/一般/共同」等非数字词误配
_CN_ORDINAL_RE = re.compile(r"第([零〇一二两三四五六七八九十百千]+)")
# 消耗式匹配「数字+量词」，便于精确排除「一种」这一中文专利冠词式固定表达
_CN_MEASURE_RE = re.compile(
    r"([零〇一二两三四五六七八九十百千]+)(次(?!元)|[个回周种层圈条只张面点度位名台部件根段块枚相极轴端侧边路级通维元重向方者半组对步排行列孔槽口齿])"  # 6a6e：含三相/两相/两极/两端等专利常用数词
)


def _cn_to_int(s: str):
    """汉字数字串 → 阿拉伯整数；无法解析返回 None。支持 1~9999（十/百/千组合）。"""
    if not s:
        return None
    section = 0
    num = 0
    for ch in s:
        if ch in _CN_DIGIT:
            num = _CN_DIGIT[ch]
        elif ch in _CN_UNIT:
            u = _CN_UNIT[ch]
            section += (num if num else 1) * u
            num = 0
        else:
            return None
    section += num
    return section if section > 0 else None


def extract_cn_numbers(text: str) -> Counter:
    """提取文本中的汉字数字并归一化为阿拉伯数字（仅识别「第X」与「X量词」两类）。

    键统一为字符串（与 extract_numbers 的 re.findall 返回一致），否则 Counter 无法互相抵消。
    """
    nums = Counter()
    for m in _CN_ORDINAL_RE.finditer(text):
        v = _cn_to_int(m.group(1))
        if v is not None:
            nums[str(v)] += 1
    for m in _CN_MEASURE_RE.finditer(text):
        if m.group(2) == "种" and m.group(1) == "一":
            continue  # 「一种」是中文专利冠词式固定表达（如「一种电饭煲」），日文原文无对应数字，不参与对账
        v = _cn_to_int(m.group(1))
        if v is not None:
            nums[str(v)] += 1
    return nums


def check_num_parity(scope, src_paras, trans_paras, rows):
    for no, src_text in src_paras.items():
        trans_text = trans_paras.get(no)
        if trans_text is None:
            rows.append({
                "check_type": "num_parity", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": "原文段落无对应译文段落（编号未对齐或漏译段落）",
                "src_snippet": src_text[:60].replace("\n", " "),
                "trans_snippet": "",
            })
            continue
        # v3.2.19：两侧同时归一化汉字数字，消除「第１→第一」「１回→一次」类转换假阳性
        # 076a：汉字数字只用来抵消对侧同值的数字（１つ↔一个、第１↔第一）。中文固定写法
        # 「一个」「另一个」「至少一个」对应日文「一の」「他の」「一方」，单独出现不计。
        src_d, src_c = extract_numbers(src_text), extract_cn_numbers(src_text)
        tr_d, tr_c = extract_numbers(trans_text), extract_cn_numbers(trans_text)
        src_nums = src_d + Counter({k: v for k, v in src_c.items() if k in tr_d or k in tr_c})
        trans_nums = tr_d + Counter({k: v for k, v in tr_c.items() if k in src_d or k in src_c})

        # v4.5.1：表格段跳过数字对账。实测 233078 第162段原文只有「【表1A】」标题（表体在译文里），
        # 直接对账会报「译文多出 0:112 / 1:21 …」共 120 余项，全是结构错位而非翻译错误。
        _src_body = strip_markers(src_text).strip()
        if len(_src_body) <= 20 and sum(trans_nums.values()) > 3 * max(1, sum(src_nums.values())):
            rows.append({
                "check_type": "table_gap", "scope": scope, "location": str(no), "severity": "B",
                "detail": "原文该段仅有表格标题（%d 字），表体可能未随原文提供；未做数字对账" % len(_src_body),
                "src_snippet": _src_body[:60], "trans_snippet": trans_text[:60].replace("\n", " "),
            })
            continue
        # v4.5.2：只比数值集合，不比出现次数。同一数字两侧次数天然不等
        # （第1↔第一、1つ↔一个、小数被拆、合并句重复引用），233078 剩 4 条各差 1 次皆属此类。
        missing = set(src_nums) - set(trans_nums)
        extra = set(trans_nums) - set(src_nums)
        if missing or extra:
            detail = []
            if missing:
                detail.append(f"译文缺少: {sorted(missing)[:6]}")
            if extra:
                detail.append(f"译文多出: {sorted(extra)[:6]}")
            rows.append({
                "check_type": "num_parity", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": "；".join(detail),
                "src_snippet": src_text[:60].replace("\n", " "),
                "trans_snippet": trans_text[:60].replace("\n", " "),
            })


def _fam_nums(pattern, texts):
    """取家族编号并**转成 int**。

    v3.2.14 修复：四组 FAMILIES 正则都带一个 `(\\d+)` 捕获组，`findall` 因此返回
    **字符串**；原实现直接 `max(nums) + 1` → `TypeError: can only concatenate str
    (not "int") to str`，只要某家族出现 ≥3 个不同编号（说明书几乎必有 ≥3 张图）
    就整脚本崩。这也是各案例**只有 claims 版 CSV、没有 spec 版**的原因。
    同时 `sorted()` 对字符串按字典序排（「10」<「2」）会给出错误编号序列。
    """
    out = set()
    for text in texts:
        for v in pattern.findall(text):
            try:
                out.add(int(v))
            except (TypeError, ValueError):
                continue
    return out


def check_family_seq(scope, src_paras, trans_paras, rows):
    for fam_name, pat in FAMILIES:
        for side, paras in [("原文", src_paras), ("译文", trans_paras)]:
            nums = _fam_nums(pat, paras.values())
            if len(nums) >= 3:
                gaps = [n for n in range(1, max(nums) + 1) if n not in nums]
                if gaps:
                    rows.append({
                        "check_type": "family_seq", "scope": scope,
                        "location": "-",
                        "severity": "B",
                        "detail": f"{side}「{fam_name}」编号不连续: 缺 {gaps}（可能为跳号笔误，需确认）",
                        "src_snippet": f"{fam_name}家族 原文={sorted(nums)}",
                        "trans_snippet": "",
                    })
        # 原文/译文家族集合对账
        src_nums = _fam_nums(pat, src_paras.values())
        trans_nums = _fam_nums(pat, trans_paras.values())
        if src_nums != trans_nums:
            rows.append({
                "check_type": "family_seq", "scope": scope, "location": "-",
                "severity": "B",
                "detail": (f"「{fam_name}」编号集合原文/译文不一致: "
                           f"仅原文={sorted(src_nums - trans_nums)}，仅译文={sorted(trans_nums - src_nums)}"),
                "src_snippet": f"原文={sorted(src_nums)}",
                "trans_snippet": f"译文={sorted(trans_nums)}",
            })


def check_claim_ref(scope, src_claims, trans_claims, rows):
    def check(side, claims, pat, side_label):
        all_nos = set(claims.keys())
        for no, text in claims.items():
            for ref in pat.findall(strip_markers(text)):
                ref = int(ref)
                if ref == no:
                    rows.append({
                        "check_type": "claim_ref", "scope": scope, "location": str(no),
                        "severity": "B",
                        "detail": f"{side_label}权{no}自引用（引用了自身编号）",
                        "src_snippet": text[:60].replace("\n", " "),
                        "trans_snippet": "",
                    })
                elif ref > no:
                    rows.append({
                        "check_type": "claim_ref", "scope": scope, "location": str(no),
                        "severity": "B",
                        "detail": f"{side_label}权{no}后向引用权{ref}（引用的权利要求编号应在前）",
                        "src_snippet": text[:60].replace("\n", " "),
                        "trans_snippet": "",
                    })
                elif ref not in all_nos:
                    rows.append({
                        "check_type": "claim_ref", "scope": scope, "location": str(no),
                        "severity": "B",
                        "detail": f"{side_label}权{no}引用的权{ref}不存在",
                        "src_snippet": text[:60].replace("\n", " "),
                        "trans_snippet": "",
                    })
    if src_claims:
        check("src", src_claims, re.compile(r"請求項\s*(\d+)"), "原文")
    if trans_claims:
        check("trans", trans_claims, re.compile(r"权利要求\s*(\d+)"), "译文")


def check_para_ref(scope, src_paras, trans_paras, rows):
    """正文中引用的【00XX】段落必须存在（行首标记已被 split 剥离，剩余即引用）。"""
    for label, paras in [("原文", src_paras), ("译文", trans_paras)]:
        all_nos = set(paras.keys())
        for no, text in paras.items():
            # split_paragraphs 已把行首标记剥离为键；文本内剩余【00XX】即引用
            for ref in set(re.findall(r"【(\d{1,4})】", text)):
                if int(ref) not in all_nos:
                    rows.append({
                        "check_type": "para_ref", "scope": scope, "location": str(no),
                        "severity": "B",
                        "detail": f"{label}段{no}引用的段落【{int(ref):04d}】不存在",
                        "src_snippet": text[:60].replace("\n", " "),
                        "trans_snippet": "",
                    })


def subsup_count(text: str) -> int:
    return len(_MARKER_RE.findall(text)) + len(_SUBSUP_RE.findall(text))


_UNI_SUB_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ", "0123456789+-=()aehijklmnoprstuvx")
_UNI_SUP_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ", "0123456789+-=()abcdefghijklmnoprstuvwxyz")
_UNI_SUB_RUN_RE = re.compile(r"[₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ]+")
_UNI_SUP_RUN_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ]+")


def _canon_marker(m: str) -> str:
    s = unicodedata.normalize("NFKC", m).strip()
    if s.startswith("_{") and s.endswith("}"):
        return "_{" + s[2:-1].translate(_UNI_SUB_MAP).strip() + "}"
    if s.startswith("^{") and s.endswith("}"):
        return "^{" + s[2:-1].translate(_UNI_SUP_MAP).strip() + "}"
    return s


def subsup_marks(text: str):
    """上下标标记的多重集（v4.6.6 / P0-5；5720：统一归一 _{2}↔₂、^{2}↔²，消除 DOCX 下标与 OCR Unicode 下标假阳性）。"""
    c = Counter(_canon_marker(m) for m in _MARKER_RE.findall(text))
    # 剔除已在 _{...}/^{...} 内部的字符，再把连续 Unicode 下标/上标串归一为 _{...}/^{...}
    stripped = _MARKER_RE.sub(" ", text)
    for m in _UNI_SUB_RUN_RE.findall(stripped):
        c["_{" + m.translate(_UNI_SUB_MAP) + "}"] += 1
    for m in _UNI_SUP_RUN_RE.findall(stripped):
        c["^{" + m.translate(_UNI_SUP_MAP) + "}"] += 1
    # 6de9：原稿把 m² 打成「ｍ ２」（普通字符加空格、无上标格式），按上标计
    c.update("^{2}" if unicodedata.normalize("NFKC", d) == "2" else "^{3}" for d in _SPACED_UNIT_SUP.findall(stripped))
    return c


def check_subsup_parity(scope, src_paras, trans_paras, rows):
    for no, src_text in src_paras.items():
        trans_text = trans_paras.get(no, "")
        a, b = subsup_marks(src_text), subsup_marks(trans_text)
        if a == b:
            continue
        n_src, n_trans = sum(a.values()), sum(b.values())
        missing = sorted((a - b).elements())[:6]
        extra = sorted((b - a).elements())[:6]
        if n_src != n_trans:
            detail = f"上下标数量不一致: 原文 {n_src} 处 vs 译文 {n_trans} 处（类型13 A级候选）"
        else:
            detail = "上下标数量相同但内容不符（类型13 A级候选）"
        if missing:
            detail += f"；译文缺 {missing}"
        if extra:
            detail += f"；译文多 {extra}"
        rows.append({
            "check_type": "subsup_parity", "scope": scope, "location": str(no),
            "severity": "B", "detail": detail,
            "src_snippet": src_text[:60].replace("\n", " "),
            "trans_snippet": trans_text[:60].replace("\n", " "),
        })


_LIST_CLOSE_RE = re.compile(r"(?:^|[\n；。：:\s])(?:[0-9]{1,2}|[a-zA-Z]|[一二三四五六七八九十])$")


def _scan_paren_problems(text: str) -> list:
    OPEN = {'（': '）', '(': ')'}
    CLOSE = {'）': '（', ')': '('}
    stack, probs = [], []
    for i, ch in enumerate(text or ""):
        if ch in OPEN:
            stack.append((ch, i))
        elif ch in CLOSE:
            if not stack:
                # 排除句首/分号后的列表项编号（如 1) / a)），不排除正文残缺右括号
                if _LIST_CLOSE_RE.search(text[:i]):
                    continue
                probs.append(('多余的右括号', ch, i))
            elif stack[-1][0] == CLOSE[ch]:
                stack.pop()
            else:
                probs.append(('括号类型不匹配', ch, i))
                stack.pop()
    for ch, i in stack:
        probs.append(('未闭合的左括号', ch, i))
    return probs


def check_pair_symbols(scope, trans_paras, rows, src_paras=None):
    """译文侧成对符号检查：**栈式扫描**（v4.5.6 起，取代计数比较；v4.8.4 增加原文同段公式残缺降级）。

    若原文同段亦存在未闭合/多余括号（常见于 Word 公式对象抽取残缺，如 235482 的 5 处），
    对未闭合/多余类降为 severity=C（不直通主表）；「括号类型不匹配」（如 (xxx）混用）仍为 B。
    """
    for no, text in trans_paras.items():
        probs = _scan_paren_problems(text)
        src_unbal = False
        if src_paras is not None and probs:
            src_t = src_paras.get(no) or ""
            if src_t:
                src_unbal = any(
                    k in ('未闭合的左括号', '多余的右括号')
                    for k, _, _ in _scan_paren_problems(src_t)
                )
        seen = set()
        for kind, ch, i in probs[:4]:
            snip = text[max(0, i - 25):i + 8].replace('\n', ' ')
            key = (kind, ch)
            if key in seen:
                continue
            seen.add(key)
            is_src_inherited = src_unbal and kind in ('未闭合的左括号', '多余的右括号')
            detail = f"{kind}「{ch}」（位置 {i}）：…{snip}…"
            if is_src_inherited:
                detail += "（原文同段亦存在括号不闭合，疑为公式提取残缺）"
            rows.append({
                "check_type": "pair_symbol", "scope": scope, "location": str(no),
                "severity": "C" if is_src_inherited else "B",
                "detail": detail,
                "src_snippet": "",
                "trans_snippet": snip,
            })

def check_target_equals_source(scope, src_paras, trans_paras, rows):
    """译文=源文检测（漏翻译/日文残留）。

    归一化（去段号/引用标记、去首尾空白）后译文与源文完全相同 → 疑似未翻译。
    纯数字/公式/化学式段落可能合理相同，故为 B 候选交 A2/B 确认。
    """
    for no, src_text in src_paras.items():
        trans_text = trans_paras.get(no)
        if trans_text is None:
            continue
        src_norm = strip_markers(src_text).strip()
        trans_norm = strip_markers(trans_text).strip()
        # 源文既无假名也无汉字 → 纯数字/公式/化学式段落，翻译后合理相同，跳过
        if not re.search(r'[\u3040-\u30ff\u4e00-\u9fff]', src_norm):
            continue
        if src_norm and trans_norm and src_norm == trans_norm:
            rows.append({
                "check_type": "target_eq_source", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": "译文与源文完全相同，疑似未翻译（日文残留）",
                "src_snippet": src_text[:60].replace("\n", " "),
                "trans_snippet": trans_text[:60].replace("\n", " "),
            })


def check_multiplicative_frame(scope, src_paras, trans_paras, rows):
    """量化框架候选（v4.0.6）。

    只做「定位 + 提示」，不做判定：命中即出行，交 A2/S 裁决。

    命中的两种情形：
      A. 原文有倍数／增量表达，译文出现「高N倍／多N倍／增加N倍」——中文该表述
         通常被读成「原值的 (N+1) 倍」，与日文「为原值 N 倍」不同基准，属高嫌疑。
      B. 原文有「N倍」，译文整段无「倍」——倍数被吃掉（漏译或改写为百分比）。
    """
    MULT_JA = re.compile(r'(\d+(?:[.．]\d+)?)\s*倍\s*(高|多|増|以上|程度)?')
    INC_JA = re.compile(r'(\d+(?:[.．]\d+)?)\s*[％%]\s*(?:以上)?\s*(?:増|多く|高)')
    CN_WRONG = re.compile(r'(?:高|多|增加|增|提高)\s*(\d+(?:[.．]\d+)?)\s*倍')
    CN_MULT = re.compile(r'(\d+(?:[.．]\d+)?)\s*倍')

    def _digits(t):
        return t.translate(_FW_DIGITS).replace('．', '.')

    for no, src_text in src_paras.items():
        trans_text = trans_paras.get(no)
        if trans_text is None:
            continue
        hits = [m.group(1) for m in MULT_JA.finditer(_digits(src_text))]
        hits += [m.group(1) for m in INC_JA.finditer(_digits(src_text))]
        if not hits:
            continue
        cn = _digits(trans_text)
        wrong = [m.group(0) for m in CN_WRONG.finditer(cn)]
        has_mult = bool(CN_MULT.search(cn))
        if wrong:
            rows.append({
                "check_type": "multiplicative_frame", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": (f"原文倍数/增量表达 {sorted(set(hits))}；译文出现 {'、'.join(wrong)}——"
                           f"中文「高N倍/多N倍」读作原值的 (N+1) 倍，日文「N倍高い」为原值 N 倍，"
                           f"基准点疑似错位，须逐句确认"),
                "src_snippet": src_text[:80].replace("\n", " "),
                "trans_snippet": trans_text[:80].replace("\n", " "),
            })
        elif not has_mult:
            rows.append({
                "check_type": "multiplicative_frame", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": (f"原文有倍数表达 {sorted(set(hits))}，译文整段无「倍」——"
                           f"倍数可能被漏译或改写为百分比，须确认"),
                "src_snippet": src_text[:80].replace("\n", " "),
                "trans_snippet": trans_text[:80].replace("\n", " "),
            })


def check_fullwidth_halfwidth(scope, trans_paras, rows, src_paras=None):
    """译文侧全角/半角标点与空白混用检测。

    中文译文中半角标点紧邻汉字即视为混用；连续双空格、全角空格残留一并报告。
    用汉字上下文约束降噪，避开纯数字/英文缩写场景。仅查译文侧。
    """
    # 100% 客观半角标点错误（中文紧邻半角 ; , ? !，16 案实测 5/5 改完、0 误报）拆为独立硬规则类型 halfwidth_cjk_punct
    re_cjk_strict = re.compile(r'[\u4e00-\u9fff][;,?!]|[;,?!][\u4e00-\u9fff]')
    re_cjk_colon = re.compile(r'[\u4e00-\u9fff]:|:[\u4e00-\u9fff]')
    # 只报「半角括号包裹中文内容」（如 (中央处理器) 应改全角）；
    # 不报「中文+英文缩写注释」（如 中央处理器(CPU)，括号内为英文属可接受写法）
    re_paren_cjk = re.compile(r'\([\u4e00-\u9fff]|[\u4e00-\u9fff]\)')
    re_double_space = re.compile(r' {2,}')
    for no, text in trans_paras.items():
        body = _strip_body_markers(text, scope)
        s_matches = list(re_cjk_strict.finditer(body))
        if s_matches:
            shits = [m.group(0) for m in s_matches]
            m0 = s_matches[0]
            snip = body[max(0, m0.start() - 18):m0.end() + 18].replace("\n", " ")
            rows.append({
                "check_type": "halfwidth_cjk_punct", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": f"中文紧邻半角标点 {len(s_matches)} 处（{'、'.join(dict.fromkeys(shits[:6]))}），应改为中文全角标点",
                "src_snippet": "",
                "trans_snippet": snip,
            })
        hits = re_cjk_colon.findall(text) + re_paren_cjk.findall(text)
        if hits:
            rows.append({
                "check_type": "fullwidth_halfwidth", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": f"半角标点与汉字紧邻，疑似全半角混用: {hits[:8]}",
                "src_snippet": "",
                "trans_snippet": text[:60].replace("\n", " "),
            })
        if re_double_space.search(text):
            rows.append({
                "check_type": "fullwidth_halfwidth", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": "译文存在连续半角双空格",
                "src_snippet": "",
                "trans_snippet": text[:60].replace("\n", " "),
            })
        # 行首全角空格是缩进（段首，以及自动编号/重挂段号后每行的行首），合法排版；
        # 逐行去掉段号标记与行首空白后再查行内残留（235884：重挂段号后 45 条全是行首缩进）
        _src_same_u3000 = bool(src_paras and '\u3000' in (src_paras.get(no) or ''))
        if (not _src_same_u3000) and any('\u3000' in re.sub(r'^[ \t\u3000]*[【\[［]\s*\d{1,4}\s*[】\]］]', '', ln).lstrip('\u3000 \t')
               for ln in text.splitlines()):
            rows.append({
                "check_type": "fullwidth_halfwidth", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": "译文存在全角空格（U+3000）残留",
                "src_snippet": "",
                "trans_snippet": text[:60].replace("\n", " "),
            })


_FW_ALNUM_RUN = re.compile(r"[Ａ-Ｚａ-ｚ０-９]+")
_JP_MATH_INEQ_RE = re.compile(r"[≧≦]")
_JP_MATH_INEQ_MAP = {"≧": "≥", "≦": "≤"}



_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_ALPHA_RE = re.compile(r"[A-Za-z]")


def is_zh_target(text: str) -> bool:
    """判定译文目标语言是否为中文（而非 zh→ja 日文译文或 zh→en 英文译文）。
    中文译文偶尔残留几个假名时假名占比 <0.5%；正常日文译文假名占比通常 35%~55%。
    """
    sample = (text or "")[:20000]
    if not sample.strip():
        return True
    kana = len(_KANA_RE.findall(sample))
    han = len(_HAN_RE.findall(sample))
    ascii_a = len(_ASCII_ALPHA_RE.findall(sample))
    cjk = kana + han
    if kana >= 8 and cjk >= 20 and (kana / cjk) >= 0.20:
        return False  # 日文译文（如中→日 OA）
    tot = cjk + ascii_a
    if ascii_a >= 80 and (ascii_a / tot) >= 0.80 and han < 10:
        return False  # 英文/拉丁文译文
    return True


def check_fullwidth_alnum(scope, trans_paras, rows):
    """译文正文残留全角英文字母/数字（Ａ-Ｚａ-ｚ０-９）检测（16 案实测 359/359 改完、0 误报）。"""
    for no, text in trans_paras.items():
        body = _strip_body_markers(text, scope)
        matches = list(_FW_ALNUM_RUN.finditer(body))
        if not matches:
            continue
        total_chars = sum(len(m.group(0)) for m in matches)
        uniq = list(dict.fromkeys(m.group(0) for m in matches))
        m0 = matches[0]
        snip = body[max(0, m0.start() - 18):m0.end() + 18].replace("\n", " ")
        rows.append({
            "check_type": "fullwidth_alnum", "scope": scope, "location": str(no),
            "severity": "B",
            "detail": f"译文残留全角字母/数字 {total_chars} 处（{'、'.join(uniq[:6])}），应统一改为半角",
            "src_snippet": "",
            "trans_snippet": snip,
        })


def check_jp_math_symbols(scope, trans_paras, rows):
    """日文双横线不等号（≧/≦）残留检测（中文专利规范要求单横线 ≥/≤；不含全角 ＋－＝％＜＞）。"""
    for no, text in trans_paras.items():
        body = _strip_body_markers(text, scope)
        matches = list(_JP_MATH_INEQ_RE.finditer(body))
        if not matches:
            continue
        uniq = list(dict.fromkeys(m.group(0) for m in matches))
        mapped = [f"{ch}→{_JP_MATH_INEQ_MAP[ch]}" for ch in uniq]
        m0 = matches[0]
        snip = body[max(0, m0.start() - 18):m0.end() + 18].replace("\n", " ")
        rows.append({
            "check_type": "jp_math_symbol", "scope": scope, "location": str(no),
            "severity": "B",
            "detail": f"日文双横线不等号残留 {len(matches)} 处（{'、'.join(mapped)}），中文专利规范应使用单横线",
            "src_snippet": "",
            "trans_snippet": snip,
        })


def check_dup_punct(scope, trans_paras, rows):
    """译文重复/叠用标点：「，，」「。。」「、、」「；；」「，。」等（省略号「……」、破折号「——」不在此列）。"""
    re_dup = re.compile(r'([，。、；：！？])\1+|[，、；：][。！？]|[。！？][，、；]')
    for no, text in trans_paras.items():
        hits = [m.group(0) for m in re_dup.finditer(text)]
        if not hits:
            continue
        m = re_dup.search(text)
        rows.append({
            "check_type": "dup_punct", "scope": scope, "location": str(no),
            "severity": "B",
            "detail": f"译文标点重复/叠用: {hits[:8]}",
            "src_snippet": "",
            "trans_snippet": text[max(0, m.start() - 25):m.end() + 25].replace("\n", " "),
        })


_FW = str.maketrans("０１２３４５６７８９", "0123456789")
_LABELS = {"課題": ("课题", "要解决的问题"), "解決手段": ("解决手段", "解决方案"),
           "選択図": ("选择图", "代表图", "附图选择图")}


def check_format_marks(scope, src_paras, trans_paras, src_text, trans_text, rows):
    """v4.6.4 E4：代理人定稿常改、模型不报的格式项（确定性）。
    ① 原文全角「～」连接的范围，译文写成半角「~」；② 摘要【課題】【解決手段】【選択図】标签缺失；
    ③ 附图页【図N】标题（独占一行，非「附图说明」段首）在译文缺【图N】。"""
    rng_src = re.compile(r"[0-9０-９a-zA-Zａ-ｚＡ-Ｚ%％][～〜]")
    rng_half = re.compile(r"[0-9a-zA-Z%] ?~ ?[0-9a-zA-Z]")
    locs, ex = [], []
    for no, t in trans_paras.items():
        s = src_paras.get(no, "")
        m = rng_half.search(t)
        if m and rng_src.search(s):
            locs.append(str(no)); ex.append(m.group(0))
    if locs:
        rows.append({"check_type": "format_marks", "scope": scope, "location": ",".join(locs),
                     "severity": "C",
                     "detail": f"原文范围用全角「～」，译文用半角「~」共 {len(locs)} 段（全篇一条），建议统一为全角「～」",
                     "src_snippet": "", "trans_snippet": "；".join(ex[:5])})
    # 52ef：中文摘要常按 CN 体例写成一段，不带这些标签；合并成一条 C 级提示
    lab_miss = [(jp, zh[0]) for jp, zh in _LABELS.items()
                if f"【{jp}】" in src_text and not any(f"【{z}】" in trans_text for z in zh)]
    if lab_miss:
        rows.append({"check_type": "format_marks", "scope": scope, "location": "全文",
                     "severity": "C",
                     "detail": "原文有" + "".join(f"【{jp}】" for jp, _ in lab_miss) + "标签，译文没有对应的"
                               + "".join(f"【{z}】" for _, z in lab_miss) + "（全篇一条）；中文摘要按 CN 体例不带标签的可忽略",
                     "src_snippet": "".join(f"【{jp}】" for jp, _ in lab_miss), "trans_snippet": ""})
    fs = {m.translate(_FW) for m in re.findall(r"^[ \t　]*【図\s*([0-9０-９]+)】[ \t　]*$", src_text, re.M)}
    ft = {m.translate(_FW) for m in re.findall(r"^[ \t　]*(?:【[0-9０-９]{1,5}】)?[ \t　]*【?图\s*([0-9０-９]+)】?[ \t　]*$", trans_text, re.M)}
    miss = sorted(fs - ft, key=int)
    if fs and miss:
        rows.append({"check_type": "format_marks", "scope": scope, "location": "附图",
                     "severity": "B", "detail": "附图页标题：原文有【図" + "、".join(miss) + "】，译文缺对应【图N】标题",
                     "src_snippet": "", "trans_snippet": ""})


_FUNC_WORDS = [  # v4.6.4 #1：权利要求「禁省」虚词，日文次数多于中文即候选漏译
    ("さらに", ("还", "进一步", "另外", "此外", "又")),
    ("少なくとも", ("至少",)),
    ("のみ", ("仅", "只", "唯一", "单独")),
    ("好ましくは", ("优选", "较佳", "最好", "理想")),
    ("主として", ("主要",)),
    ("主に", ("主要",)),
    ("実質的に", ("实质", "基本", "大致", "大体")),
]


def _han(s):
    return set(re.findall(r"[\u4e00-\u9fff]", str(s)))


def _misaligned(no, src_claims, trans_claims):
    """原文权N 与译文权N 内容不对应（权项错位/整项错译）时，逐词计数无意义——
    实测 c44b8485 译文权2 实为另一项，「少なくとも」0 处全是假阳性。按汉字集合 Jaccard 看，
    若原文权N 与译文另一项明显更像，判错位、跳过。"""
    a = _han(src_claims[no])
    def j(t):
        b = _han(t)
        return len(a & b) / max(1, len(a | b))
    own = j(trans_claims.get(no, ""))
    best = max((j(t) for m, t in trans_claims.items() if m != no), default=0)
    return best > own * 1.2 and best - own > 0.05


def check_func_words(scope, src_claims, trans_claims, rows):
    # 两侧项数不同（原文为另一版权项、或有删并）时逐项计数没有意义：c44b8485 原文 11 项、译文 9 项，
    # 「少なくとも」0 处全是假阳性。引用关系不同的同号项同理跳过。
    if len(src_claims) != len(trans_claims):
        return
    for no, s in src_claims.items():
        t = trans_claims.get(no)
        if not t or _misaligned(no, src_claims, trans_claims) or _refs_of(s, True) != _refs_of(t, False):
            continue
        for jp, zh in _FUNC_WORDS:
            nj = s.count(jp)
            if not nj:
                continue
            nc = sum(t.count(z) for z in zh)
            if nj > nc:
                i = s.find(jp)
                rows.append({"check_type": "func_word", "scope": scope, "location": str(no),
                             "severity": "B",
                             "detail": f"权{no}原文「{jp}」{nj} 处，译文对应词（{'/'.join(zh)}）仅 {nc} 处，疑漏译（权利要求中不可省，影响保护范围）",
                             "src_snippet": s[max(0, i - 15):i + 15].replace("\n", " "),
                             "trans_snippet": ""})


def _refs_of(text, jp):
    h = strip_markers(text)[:160].translate(_FW)
    if jp:
        m = re.search(r"請求項\s*(\d[\d\s～~〜\-－乃至から又はおよび及び、，,]*\d|\d+)", h)
    else:
        m = re.search(r"权利要求\s*(\d[\d\s至～~〜到\-－或、，,和及]*\d|\d+)", h)
    if not m:
        return set()
    g = m.group(1)
    refs = {int(x) for x in re.findall(r"\d+", g)}
    for a, b in re.findall(r"(\d+)\s*(?:至|～|~|〜|到|-|－|乃至|から)\s*(\d+)", g):
        refs |= set(range(int(a), int(b) + 1))
    return refs


def check_abstract_said(trans_path, rows):
    """v4.6.4 #9：摘要常照搬权1而残留「所述」；摘要不是权利要求，一般不用「所述」。"""
    p = Path(trans_path).with_name("译文_abstract.txt")
    if not p.exists():
        return
    t = p.read_text(encoding="utf-8-sig")
    hits = [m.start() for m in re.finditer(r"所述(?!的)", t)]
    if hits:
        i = hits[0]
        rows.append({"check_type": "abstract_said", "scope": "spec", "location": "摘要",
                     "severity": "C",
                     "detail": f"摘要出现「所述」{len(hits)} 处（摘要不是权利要求，一般不用「所述」，建议改为「该」或直接用名称）",
                     "src_snippet": "", "trans_snippet": t[max(0, i - 10):i + 20].replace("\n", " ")})


def check_step_count(scope, src_claims, trans_claims, rows):
    """v4.6.4 #7：方法权项的工序对应（借 OA 二校 5-H-4）。日文「…工程と、」逐项并列，
    中文应各有一个以「；」分隔的独立工序；中文分项少于日文 → 疑工序被并入他句或漏译。"""
    for no, s in src_claims.items():
        t = trans_claims.get(no)
        if not t:
            continue
        s1 = re.sub(r"\s+", "", s)
        nj = len(re.findall(r"(?:工程|ステップ|処理)と[、，]", s1))
        if nj < 2:
            continue
        t1 = re.sub(r"\s+", "", t)
        k = t1.find("：")
        nc = t1[k:].count("；") + 1 if k >= 0 else 1
        if nc < nj:
            rows.append({"check_type": "step_count", "scope": scope, "location": str(no),
                         "severity": "B",
                         "detail": f"权{no}原文并列工序 {nj} 个（…工程と、），译文以「；」分隔的工序仅 {nc} 个——疑工序被并入他句或漏译",
                         "src_snippet": s1[:60], "trans_snippet": t1[:60]})


def check_qualifier_drop(scope, trans_claims, rows):
    """v4.6.4 #6：同一部件的限定语完整性（借新申请校对「权利要求专有四查」1）。
    多数处写「所述Ｘ的Ｙ」、少数处省成「所述Ｙ」→ 候选，须回原文核是否同为「前記Ｘの」。"""
    full, where = {}, {}
    for no, t in trans_claims.items():
        for m in re.finditer(r"所述([\u4e00-\u9fa5A-Za-z0-9]{2,12}?)的([\u4e00-\u9fa5]{2,6})(?=[，。；、：\s]|所述|$)", t):
            x = m.group(1)
            if re.search(r"所述|进行|并|对|将|被|使", x) or len(x) > 8:
                continue
            full.setdefault((x, m.group(2)), []).append((no, x))
    for (x0, y), lst in full.items():
        if len(lst) < 2:
            continue
        bare = []
        for no, t in trans_claims.items():
            bare += [no for _ in re.finditer(r"所述" + re.escape(y) + r"(?![\u4e00-\u9fa5])", t)]
        if bare and len(bare) < len(lst):
            xs = sorted({x for _, x in lst})
            rows.append({"check_type": "qualifier_drop", "scope": scope,
                         "location": ",".join(str(n) for n in sorted(set(bare))),
                         "severity": "C",
                         "detail": (f"「所述{'/'.join(xs)}的{y}」{len(lst)} 处，但权{'、权'.join(map(str, sorted(set(bare))))}"
                                    f"省作「所述{y}」{len(bare)} 处——请核原文是否同为「前記Ｘの」，同则补齐限定语"),
                         "src_snippet": "", "trans_snippet": f"所述{y}"})


def main():
    parser = argparse.ArgumentParser(
        description="数字/编号类确定性检查 (v3.1.0 P1-2)")
    parser.add_argument("--src", required=True, help="原文 txt")
    parser.add_argument("--trans", required=True, help="译文 txt")
    parser.add_argument("--scope", choices=["spec", "claim", "claims", "full", "oa"],
                        default="spec", help="spec=说明书, claim/claims=权利要求, oa=OA编号文本")
    parser.add_argument("-o", "--output", required=True, help="输出 CSV 路径")
    args = parser.parse_args()

    src_text = Path(args.src).read_text(encoding="utf-8-sig")
    trans_text = Path(args.trans).read_text(encoding="utf-8-sig")
    is_claims = args.scope in ("claim", "claims")
    if is_claims:
        src_paras, trans_paras = split_claims(src_text), split_claims(trans_text)
    else:
        src_paras, trans_paras = split_paragraphs(src_text), split_paragraphs(trans_text)

    rows = []
    check_num_parity(args.scope, src_paras, trans_paras, rows)
    check_family_seq(args.scope, src_paras, trans_paras, rows)
    if is_claims:
        check_claim_ref(args.scope, src_paras, trans_paras, rows)
    check_para_ref(args.scope, src_paras, trans_paras, rows)
    check_subsup_parity(args.scope, src_paras, trans_paras, rows)
    check_pair_symbols(args.scope, trans_paras, rows, src_paras=src_paras)
    check_target_equals_source(args.scope, src_paras, trans_paras, rows)
    if is_zh_target(trans_text):
        check_fullwidth_halfwidth(args.scope, trans_paras, rows, src_paras=src_paras)
        check_fullwidth_alnum(args.scope, trans_paras, rows)
        check_jp_math_symbols(args.scope, trans_paras, rows)
    check_dup_punct(args.scope, trans_paras, rows)
    check_multiplicative_frame(args.scope, src_paras, trans_paras, rows)
    check_format_marks(args.scope, src_paras, trans_paras, src_text, trans_text, rows)
    if is_claims:
        check_func_words(args.scope, src_paras, trans_paras, rows)
        check_step_count(args.scope, src_paras, trans_paras, rows)
        check_qualifier_drop(args.scope, trans_paras, rows)
    else:
        check_abstract_said(args.trans, rows)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["check_type", "scope", "location", "severity",
                           "detail", "src_snippet", "trans_snippet"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"{'='*60}")
    print(f"  deterministic_checks 完成（scope={args.scope}）")
    print(f"{'='*60}")
    print(f"  原文段落/条数: {len(src_paras)} | 译文: {len(trans_paras)}")
    by_type = Counter(r["check_type"] for r in rows)
    for t, n in by_type.items():
        print(f"  ⚠️  {t}: {n} 条候选")
    if not rows:
        print(f"  ✅ 未发现数字/编号类候选问题")
    print(f"[INFO] 输出已保存: {out_path}")
    print(f"[INFO] 所有条目为 severity=B 候选，须 A2/B 确认后才能升级为 issue")
    return 0


if __name__ == "__main__":
    sys.exit(main())
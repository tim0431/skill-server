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

import argparse
import csv
import re
import sys
from collections import Counter
from pathlib import Path
import claim_mark  # 权项标记的唯一实现（与 runner.py 共用）
import para_mark  # 段号标记的唯一实现（与 runner.py 共用）

_FW_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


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
_MARKER_RE = re.compile(r"[_^]\{[A-Za-z0-9]+\}")

# 编号家族：家族名 → (日文/原文模式, 中文译文模式)
FAMILIES = [
    ("式", re.compile(r"式\s*(\d+)")),
    ("数", re.compile(r"数\s*(\d+)")),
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
    """去掉【00XX】段落标记（引用性段落号单独检查）。"""
    return re.sub(r"【\d{1,4}】", "", text)


def extract_numbers(text: str) -> Counter:
    return Counter(re.findall(r"\d+", strip_markers(text)))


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
    r"([零〇一二两三四五六七八九十百千]+)([个次回周种层圈条只张面点度位名台部件根段块枚])"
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
        src_nums = extract_numbers(src_text) + extract_cn_numbers(src_text)
        trans_nums = extract_numbers(trans_text) + extract_cn_numbers(trans_text)
        missing = src_nums - trans_nums   # 原文有、译文无
        extra = trans_nums - src_nums     # 译文有、原文无
        if missing or extra:
            detail = []
            if missing:
                detail.append(f"译文缺少: {dict(missing)}")
            if extra:
                detail.append(f"译文多出: {dict(extra)}（可能为汉字数字转换，需确认）")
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


def check_subsup_parity(scope, src_paras, trans_paras, rows):
    for no, src_text in src_paras.items():
        trans_text = trans_paras.get(no, "")
        n_src, n_trans = subsup_count(src_text), subsup_count(trans_text)
        if n_src != n_trans:
            rows.append({
                "check_type": "subsup_parity", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": f"上下标数量不一致: 原文 {n_src} 处 vs 译文 {n_trans} 处（类型13 A级候选）",
                "src_snippet": src_text[:60].replace("\n", " "),
                "trans_snippet": trans_text[:60].replace("\n", " "),
            })


def check_pair_symbols(scope, trans_paras, rows):
    """译文侧成对符号对账（括号/引号/书名号）。

    中文译文中括号/引号/书名号必须成对。开闭不同的符号按计数对比；
    开闭相同的符号（半角双引号）按奇偶判断。仅查译文侧（交付物须配对）。
    """
    PAIRS = [
        ('全角括号', '（', '）'),
        ('半角括号', '(', ')'),
        ('书名号', '《', '》'),
        ('全角双引号', '“', '”'),
        ('全角单引号', '‘', '’'),
    ]
    for no, text in trans_paras.items():
        for name, op, cl in PAIRS:
            n_op, n_cl = text.count(op), text.count(cl)
            if n_op != n_cl:
                rows.append({
                    "check_type": "pair_symbol", "scope": scope, "location": str(no),
                    "severity": "B",
                    "detail": f"{name}不成对: 开{n_op}处 / 闭{n_cl}处",
                    "src_snippet": "",
                    "trans_snippet": text[:60].replace("\n", " "),
                })
        n_dq = text.count('"')
        if n_dq % 2 != 0:
            rows.append({
                "check_type": "pair_symbol", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": f"半角双引号数量为奇数（{n_dq}处），可能未配对",
                "src_snippet": "",
                "trans_snippet": text[:60].replace("\n", " "),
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


def check_fullwidth_halfwidth(scope, trans_paras, rows):
    """译文侧全角/半角标点与空白混用检测。

    中文译文中半角标点紧邻汉字即视为混用；连续双空格、全角空格残留一并报告。
    用汉字上下文约束降噪，避开纯数字/英文缩写场景。仅查译文侧。
    """
    re_cjk_half = re.compile(r'[\u4e00-\u9fff][,;:?!]|[,;:?!][\u4e00-\u9fff]')
    # 只报「半角括号包裹中文内容」（如 (中央处理器) 应改全角）；
    # 不报「中文+英文缩写注释」（如 中央处理器(CPU)，括号内为英文属可接受写法）
    re_paren_cjk = re.compile(r'\([\u4e00-\u9fff]|[\u4e00-\u9fff]\)')
    re_double_space = re.compile(r' {2,}')
    for no, text in trans_paras.items():
        hits = re_cjk_half.findall(text)
        hits += re_paren_cjk.findall(text)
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
        # 段首全角空格缩进是合法排版，lstrip 后再查段内残留
        if '\u3000' in text.lstrip('\u3000 '):
            rows.append({
                "check_type": "fullwidth_halfwidth", "scope": scope, "location": str(no),
                "severity": "B",
                "detail": "译文存在全角空格（U+3000）残留",
                "src_snippet": "",
                "trans_snippet": text[:60].replace("\n", " "),
            })


def main():
    parser = argparse.ArgumentParser(
        description="数字/编号类确定性检查 (v3.1.0 P1-2)")
    parser.add_argument("--src", required=True, help="原文 txt")
    parser.add_argument("--trans", required=True, help="译文 txt")
    parser.add_argument("--scope", choices=["spec", "claim", "full", "oa"],
                        default="spec", help="spec=说明书, claim=权利要求, oa=OA编号文本")
    parser.add_argument("-o", "--output", required=True, help="输出 CSV 路径")
    args = parser.parse_args()

    src_text = Path(args.src).read_text(encoding="utf-8")
    trans_text = Path(args.trans).read_text(encoding="utf-8")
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
    check_pair_symbols(args.scope, trans_paras, rows)
    check_target_equals_source(args.scope, src_paras, trans_paras, rows)
    check_fullwidth_halfwidth(args.scope, trans_paras, rows)
    check_multiplicative_frame(args.scope, src_paras, trans_paras, rows)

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
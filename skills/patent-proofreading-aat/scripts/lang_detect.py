#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""语言方向的确定性判定（zh / ja / en / de）+ 方向能力表。

为什么要有这个模块
------------------
2026-09-24 用户实跑一次即命中：工具**没有方向概念**——全部提示词、结构清单、
残留检测、术语表资产都按「原文=日文、译文=中文」写死。用户提交了
「原文=中文、译文=日文」的材料，结果是一份**看似正常但一半是噪声**的报告：

  · detect_jp_chars 口径是「日文新字体残留在中文译文里」，译文本来就是日文
    → spec 1192 行 / claim 243 行候选，全篇命中；
  · 术语抽取按「日文术语 → 中文译法」做存在性校验，61 条剔掉 58 条只剩 3 条；
  · M 路（只读译文找**中文**语病）读日文 → 报「全篇未翻译」，被 B 全部驳回；
  · 流程**全绿**，零告警。

做法
----
只用**廉价确定性特征**，不为此调模型：假名占比（日文独有）、拉丁字母占比与
德文变元音/停用词（区分英德）、汉字占比（区分中日）。判不出时返回低置信并
在入口阻断，绝不猜。

方向能力表
----------
PAIR_CAPABILITY 决定某个方向当前能不能跑、以及能跑到什么程度。新增一个方向
= 新增 references/<pair>-*.md 资产 + 在下表登记一行，代码无需改判方向的分支。
"""

import re

# 日文专用字形（新字体）——直接复用 detect_jp_chars 的表，避免第二份口径。
# 该模块与 runner 同目录且已在其被调用链上，导入失败时退化为内置子集，
# 保证本模块单独可用（例如被 lang_detect 的自检调用）。
try:                                                    # pragma: no cover
    from detect_jp_chars import JP2CN as _JP2CN
    JP_DISTINCT = frozenset(_JP2CN)
except Exception:                                       # noqa: BLE001
    JP_DISTINCT = frozenset(
        "渉値実験圧団対発関経価単変転帰応適説権訳両覚抜払撃売読塩齢"
        "図検視続個気製鉄伝報約様類緑録練処質現記設構駆動側線軸機際"
        "帯層囲円済測導電満複雑補傷込働"
    )

# 7ae5/a87d：U+30FB「・」与 U+30FC「ー」是中日通用符号（中文符号说明分隔符「・・・」、
# 延长号），不是日文独有假名字母。计入会让纯中文译文（如 235307 译文 126 次「・・・」）
# 误判 ja>ja unsupported。假名计数排除这两个码位，只统计真正的平/片假名；阈值不变。
KANA = re.compile(r"[\u3041-\u309f\u30a0-\u30fa\u30fd-\u30ff]")
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
LATIN = re.compile(r"[A-Za-z]")
UMLAUT = re.compile(r"[äöüßÄÖÜ]")
ZH_PUNCT = re.compile(r"[，。；：、“”（）]")
JP_PUNCT = re.compile(r"[、。「」『』]")

# 德文高频功能词（区分 en/de；英文里几乎不出现）
DE_STOP = frozenset({
    "der", "die", "das", "und", "eine", "einer", "einen", "einem", "eines",
    "wird", "werden", "ist", "sind", "durch", "mit", "für", "des", "den",
    "dem", "auf", "aus", "bei", "nach", "über", "gemäß", "sowie", "wobei",
    "dadurch", "gekennzeichnet", "vorrichtung", "verfahren", "anspruch",
})
WORD = re.compile(r"[A-Za-zÄÖÜäöüß]{2,}")

LANGS = ("zh", "ja", "en", "de")
LANG_CN = {"zh": "中文", "ja": "日文", "en": "英文", "de": "德文"}

# ── 方向能力表 ─────────────────────────────────────────────
# full    : 全链路（语言专属结构清单 + 残留检测 + 目标语言质量规则 + A1/A2/M/B/C）
# reverse : 全链路反方向（译文为目标语言，规则按目标语言给；结构清单方向相关，暂缺）
# planned : 尚未开放——入口**阻断**并说明，不得让脚本层跑去静默造数
# v4.2.0：能力表改为从 `langpairs.py` 派生（单一事实来源），避免两处口径分叉。
# 支持的方向：ja>zh / zh>ja（full）；en>zh / zh>en / zh>de / en>de（partial）。
try:                                                      # pragma: no cover
    import langpairs as _lp
    PAIR_CAPABILITY = {(v['src'], v['tgt']): v['capability']
                       for v in _lp.PAIRS.values()}
except Exception:                                         # noqa: BLE001
    PAIR_CAPABILITY = {
        ("ja", "zh"): "full",
        ("zh", "ja"): "full",
        ("en", "zh"): "partial",
        ("zh", "en"): "partial",
        ("zh", "de"): "partial",
        ("en", "de"): "partial",
    }

PLANNED_HINT = "该方向的「结构错误清单 / 残留检测 / 目标语言质量规则」尚需按语言成对补齐"


def _ratio(a, b):
    return a / b if b else 0.0


def detect_lang(text, sample=None):
    """判定单份文本的语种，返回 (lang, detail)。

    只用字符分布，不做模型调用。空文本返回 ("", ...)。
    """
    t = text or ""
    if sample and len(t) > sample:
        t = t[:sample]
    if not t.strip():
        return "", {"reason": "空文本"}

    n_kana = len(KANA.findall(t))
    n_cjk = len(CJK.findall(t))
    n_latin = len(LATIN.findall(t))
    n_uml = len(UMLAUT.findall(t))
    n_zh_p = len(ZH_PUNCT.findall(t))
    n_jp_p = len(JP_PUNCT.findall(t))
    n_jp_glyph = sum(1 for ch in t if ch in JP_DISTINCT)
    east = n_kana + n_cjk
    n_alpha = east + n_latin

    detail = {
        "kana": n_kana, "cjk": n_cjk, "latin": n_latin, "umlaut": n_uml,
        "jp_glyph": n_jp_glyph, "zh_punct": n_zh_p, "jp_punct": n_jp_p,
        "kana_ratio": round(_ratio(n_kana, east), 4),
        "east_ratio": round(_ratio(east, n_alpha), 4),
        "latin_ratio": round(_ratio(n_latin, n_alpha), 4),
    }

    if n_alpha < 20:
        return "", {**detail, "reason": "有效字符太少，判不出"}

    # ① 假名：日文独有特征。真实日文专利文本必然大量出现（である・および・する…）
    # 拉丁字母占多数时，少量假名只是夹在英文稿里的日文标题（如「特許請求の範囲」），不能据此判 ja
    _latin_major = _ratio(n_latin, n_alpha) > 0.5 and n_kana < 30
    if not _latin_major and (_ratio(n_kana, east) >= 0.005 or (n_kana >= 30 and _ratio(n_kana, east) >= 0.002)):
        return "ja", {**detail, "reason": f"假名 {n_kana} 个，占表意字符 {detail['kana_ratio']}"}

    # ② 拉丁字母占优 → 西文。但无假名、汉字多于拉丁单词数时是夹大量学名/序列的中文稿（5aa3：latin 0.70 仍是中文）
    _zh_heavy = n_kana < 30 and n_cjk >= 200 and n_zh_p >= 20 and n_cjk >= len(WORD.findall(t))
    if _ratio(n_latin, n_alpha) > 0.5 and not _zh_heavy:
        words = [w.lower() for w in WORD.findall(t)]
        de_hits = sum(1 for w in words if w in DE_STOP)
        de_rate = _ratio(de_hits, len(words))
        detail["de_stop_rate"] = round(de_rate, 4)
        uml_ratio = _ratio(n_uml, n_latin)
        detail["umlaut_ratio"] = round(uml_ratio, 4)
        if uml_ratio >= 0.002 or de_rate >= 0.02:
            return "de", {**detail, "reason": f"德文变元音占比 {uml_ratio}，德文功能词命中率 {de_rate}"}
        return "en", {**detail, "reason": f"拉丁字母占比 {detail['latin_ratio']}，无德文特征"}

    # ③ 汉字占优、无假名 → 中文
    return "zh", {**detail, "reason": f"无假名；汉字 {n_cjk}，中文标点 {n_zh_p}，日文专用字形 {n_jp_glyph}"}


def detect_pair(src_text, trans_text, sample=None):
    """判原文/译文方向，返回 dict（含 pair 串与能力档）。

    pair 串形如 "ja>zh"。判不出方向时 pair 为 ""，capability 为 "unknown"。
    """
    sl, sd = detect_lang(src_text, sample)
    tl, td = detect_lang(trans_text, sample)
    if not sl or not tl:
        return {"src": sl, "tgt": tl, "pair": "", "capability": "unknown",
                "src_cn": LANG_CN.get(sl, "未知"), "tgt_cn": LANG_CN.get(tl, "未知"),
                "detail": {"src": sd, "tgt": td},
                "reason": f"方向判定失败（原文：{sd.get('reason','')}；译文：{td.get('reason','')}）"}
    pair = f"{sl}>{tl}"
    cap = PAIR_CAPABILITY.get((sl, tl), "unsupported")
    return {"src": sl, "tgt": tl, "pair": pair,
            "capability": cap,
            "supported": cap in ("full", "partial", "reverse"),
            "src_cn": LANG_CN[sl], "tgt_cn": LANG_CN[tl],
            "detail": {"src": sd, "tgt": td},
            "reason": f"原文={LANG_CN[sl]}（{sd.get('reason','')}），译文={LANG_CN[tl]}（{td.get('reason','')}）"}


def block_message(info, mode=None, expect=(), mode_cn=None):
    """方向不可跑时给用户的可执行提示（**唯一实现**，runner.preflight 直接调用）。

    曾经的坑：这段文案在 runner 里另写了一份，两份很快分叉——lang_detect 这份写着
    「当前已开放：日文→中文、中文→日文」，runner 那份写着「…OA 模式另开放 中文→日文、
    中文→英文」，而两者描述的门禁规则本身也不同（后者把 `cap != "full"` 当闸门，
    直接把 OA 模式整条误杀）。同一逻辑多份实现 = 迟早互相打脸，故收敛到此处。

    mode / expect / mode_cn 由调用方传入：lang_detect 不认识 runner 的模式表，
    只负责按「已判定方向 + 能力等级 + 本模式期望方向」给出该说的那句话。
    """
    pair = info.get("pair") or "未知"
    cap = info.get("capability")
    s_lang, t_lang = info.get("src"), info.get("tgt")

    if s_lang and s_lang == t_lang:
        return (f"原文与译文判定为同一语种（{info.get('src_cn', s_lang)}）——"
                f"看起来是同一份文件传了两次，或漏传了另一语言版本。已停止，未产出报告。")
    if cap == "unknown":
        return ("无法判定语言方向，已停止（不猜方向跑）。请确认两份文件内容完整、"
                "且确实是同一件申请的两个语言版本。")
    if cap == "planned" or not expect:
        # 方向本身还没开放：说清是哪条方向、缺什么，比「与模式不符」有用
        return (f"检测到本次方向为 {_pair_cn(pair)}，本工具当前尚未开放该方向。"
                f"{PLANNED_HINT}。已开放：日文→中文（完整/快速模式）；"
                f"OA 模式另开放 中文→日文、中文→英文。已停止，未产出报告。")
    # 方向开放，但不在本模式期望之内（cap 已是 full/reverse）
    want = "、".join(_pair_cn(a + ">" + b) for a, b in expect)
    return (f"本次方向判定为 {_pair_cn(pair)}，与本模式期望的方向不符"
            f"（{mode_cn or mode or '当前模式'} 期望 {want}）。已停止，未产出报告。")


def _pair_cn(pair: str) -> str:
    if not pair or ">" not in pair:
        return "未知"
    a, b = pair.split(">", 1)
    return f"{LANG_CN.get(a, a)}→{LANG_CN.get(b, b)}"


if __name__ == "__main__":       # 自检
    import sys
    # v4.1.0：本脚本已接进 Step 1「⓿ 方向确定性校验」，被误加 --help/-h 时不能抛 traceback
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if not args or any(a in ("-h", "--help") for a in sys.argv[1:]):
        print("用法: python3 lang_detect.py 原文 译文 [原文2 译文2 …]")
        print("      输出 src/tgt/pair/capability；无译文时只判原文语种")
        sys.exit(0 if len(sys.argv) > 1 else 2)
    for i in range(1, len(args) + 1, 2):
        s = open(args[i - 1], encoding="utf-8").read()
        t = open(args[i], encoding="utf-8").read() if i < len(args) else ""
        info = detect_pair(s, t) if t else {"pair": detect_lang(s)[0], "reason": detect_lang(s)[1]}
        print(f"{args[i - 1].split('/')[-1]}: {info}")

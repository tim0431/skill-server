# -*- coding: utf-8 -*-
"""para_mark.py 单测：无段号案卷的「谁配谁 + 落单段归位」。

重点覆盖本次改动（2026-09-24 案件 232766）：
  · 日文十张图各一段、中文并成一段 → 必须归到同一行；
  · 没有对侧证据的段落**必须如实单独成行**，不许硬拉郎配；
  · 任何情况下都不许丢段、不许错位（覆盖数必须守恒）。
"""
import sys, os
# 本文件既可能放在仓库根（scripts 在 srv/scripts/），也可能被直接拷到
# 服务器的 scripts/ 目录下与 para_mark.py 同级 —— 两处都要能 import。
_HERE = os.path.dirname(os.path.abspath(__file__))
for _cand in (os.path.join(_HERE, "srv", "scripts"), _HERE):
    if os.path.isdir(_cand) and _cand not in sys.path:
        sys.path.insert(0, _cand)
import para_mark as P

PASS = FAIL = 0
def eq(got, want, label):
    global PASS, FAIL
    if got == want:
        PASS += 1; print(f"  ok   {label}")
    else:
        FAIL += 1; print(f"  FAIL {label}\n       got ={got!r}\n       want={want!r}")


def check(cond, label):
    eq(bool(cond), True, label)


def cover(groups, A, B):
    """覆盖数守恒：每个下标恰好出现一次。"""
    ia = [i for ga, _ in groups for i in ga]
    ib = [j for _, gb in groups for j in gb]
    return sorted(ia) == list(range(len(A))) and sorted(ib) == list(range(len(B)))


def monotone(groups):
    """单调：各行的下标区间必须递增、不交叉。"""
    lo = [(min(ga) if ga else None, min(gb) if gb else None) for ga, gb in groups]
    for (a1, b1), (a2, b2) in zip(lo, lo[1:]):
        if a1 is not None and a2 is not None and a2 <= a1:
            return False
        if b1 is not None and b2 is not None and b2 <= b1:
            return False
    return True


# ── 1. 相似度的两把尺子 ──
print("[1] 含入率 vs Jaccard")
eq(P._contain({"1", "2"}, {"1", "2", "3", "4"}), 1.0, "小集被大集包含 = 1.0")
eq(P._contain({"1", "9"}, {"1", "2"}), 0.5, "半包含 = 0.5")
eq(P._contain(set(), {"1"}), 0.0, "空集 = 0")
eq(round(P._jaccard({"1", "2"}, {"1", "2", "3", "4"}), 4), 0.5, "Jaccard 会被大集稀释")

# ── 2. 日文图面清单（10 段）vs 中文一段：必须归到同一行 ──
print("[2] 图面清单 10:1")
A = [
    "【背景技術】\n半導体基板上に記憶装置が設けられる。",
    "【図面の簡単な説明】\n【図１】　第１の実施形態に係る記憶装置の全体構成を示したブロック図である。",
    "【図２】　第１の実施形態に係る記憶装置のメモリセルアレイ部の構成を示した斜視図である。",
    "【図３】　第１の実施形態に係る記憶装置の磁気抵抗効果素子の構成を示した断面図である。",
    "【図４】　第１の実施形態に係る記憶装置のセレクタの構成を示した断面図である。",
    "【図５】　第１の実施形態に係る記憶装置の回路構成を示した電気回路図である。",
    "【図６】　第１の実施形態に係る記憶装置の信号供給回路を示した図である。",
    "【図７】　第１の実施形態に係る記憶装置の判定回路を示した図である。",
    "【図８】　第１の実施形態に係る記憶装置の読み出し動作を示したタイミングチャートである。",
    "【図９】　第２の実施形態に係る記憶装置の回路構成を示した電気回路図である。",
    "【図１０】　第２の実施形態に係る記憶装置の読み出し動作を示したタイミングチャートである。",
    "【発明を実施するための形態】\n以下、図面を参照して実施形態を説明する。",
]
B = [
    "背景技术\n在半导体基板上设置有存储装置。",
    "附图说明\n图1是表示第一实施方式的存储装置的整体构成的框图。\n"
    "图2是表示第一实施方式的存储装置的存储单元阵列部的构成的立体图。\n"
    "图3是表示第一实施方式的存储装置的磁阻效应元件的构成的剖面图。\n"
    "图4是表示第一实施方式的存储装置的选择器的构成的剖面图。\n"
    "图5是表示第一实施方式的存储装置的电路构成的电路图。\n"
    "图6是表示第一实施方式的存储装置的信号供给电路的图。\n"
    "图7是表示第一实施方式的存储装置的判定电路的图。\n"
    "图8是表示第一实施方式的存储装置的读出动作的时序图。\n"
    "图9是表示第二实施方式的存储装置的电路构成的电路图。\n"
    "图10是表示第二实施方式的存储装置的读出动作的时序图。",
    "具体实施方式\n以下，参照附图对实施方式进行说明。",
]
g = P.align_groups(A, B)
eq(len(g), 3, "分成 3 行")
eq(sorted(len(ga) for ga, _ in g), [1, 1, 10], "一行为 10 段（图面清单全部并入）")
eq(sorted(len(gb) for _, gb in g), [1, 1, 1], "译文侧每行都是一段")
fig = [x for x in g if len(x[0]) == 10][0]
import re as _re
eq([_re.match(r"^【[^】]*】", A[i]).group(0) for i in fig[0]],
   ["【図面の簡単な説明】", "【図２】", "【図３】", "【図４】", "【図５】",
    "【図６】", "【図７】", "【図８】", "【図９】", "【図１０】"],
   "并入的正是整段图面清单，顺序不变")
eq(fig[1], [1], "并到中文「附图说明」那一段")
check(cover(g, A, B), "覆盖数守恒（无丢段、无重复）")
check(monotone(g), "单调不交叉")

# ── 3. 没有证据的段落必须如实留空，不许拉郎配 ──
print("[3] 落单段如实留空")
A2 = ["装置は第１の配線を備える。", "本発明の実施形態を説明したが、これに限定されない。"]
B2 = ["装置具备第一布线。", "对本发明的实施方式进行了说明，但不限于此。"]
g2 = P.align_groups(A2, B2)
eq([len(ga) for ga, _ in g2], [1, 1], "两段一一对应，不凭空合并")

A3 = ["装置は第１の配線を備える。", "【符号の説明】１１…ワード線", "次に動作を説明する。"]
B3 = ["装置具备第一布线。"]
g3 = P.align_groups(A3, B3)
eq(len(g3), 3, "原文 3 段、译文 1 段 → 3 行")
eq(sum(1 for ga, gb in g3 if ga and not gb), 2, "对不上的 2 段如实留空")
check(cover(g3, A3, B3), "覆盖数守恒")

# ── 4. 完全没证据时回落按序号硬配（不得比现状差）──
print("[4] 无证据回落")
A4 = ["あいうえお。", "かきくけこ。"]
B4 = ["甲乙丙丁戊。", "己庚辛壬癸。"]
g4 = P.align_groups(A4, B4)
eq(g4, [[[0], [0]], [[1], [1]]], "全无锚点 → 与原「按序号硬配」完全一致")

# ── 5. 渲染：一组的同侧多段必须并成一个段落，且不重复用段号 ──
print("[5] 渲染")
s, t, n = P._render_alignment([([0, 1], [0]), ([2], [1])],
                              ["甲一。", "甲二。", "甲三。"], ["乙一。", "乙二。"], 4, "", "")
eq(n, 2, "2 行 → 2 个段号")
eq(t, "【0001】乙一。\n\n【0002】乙二。", "对侧正常")
eq(s, "【0001】甲一。\n甲二。\n\n【0002】甲三。",
   "同侧两段并为一个段落（段内单换行），段号不重复")

# 3 行以上时 pick_style 才会认（命中数需 ≥3），借此验证渲染结果能被 parse 回读
A5 = ["甲一。", "甲二。", "甲三。", "甲四。"]
B5 = ["乙一。", "乙二。", "乙三。"]
s3, _t3, _n3 = P._render_alignment([([0, 1], [0]), ([2], [1]), ([3], [2])],
                                   A5, B5, 4, "", "")
eq(P.parse(s3).units, [(1, "【0001】甲一。\n甲二。"),
                       (2, "【0002】甲三。"), (3, "【0003】甲四。")],
   "渲染结果可被 parse 原样回读（合并段仍是一段）")

# ── 6. 不变量：内容守恒 + 幂等 ──
print("[6] 内容守恒与幂等")
jp = "".join(A[i] + "\n" for i in range(len(A)))
cn = "".join(B[j] + "\n" for j in range(len(B)))
r1 = P.normalize_pair(jp, cn)
r2 = P.normalize_pair(r1["src_text"], r1["trans_text"])


def flat(res):
    return "".join("".join(P._strip_mark(x).split()) for _n, x in res.units)


eq(flat(P.parse(r1["src_text"])) == "".join(
    "".join(t.split()) for _n, t in P.parse(jp, autonumber=True).units), True,
   "原文内容一字不丢")
eq(flat(P.parse(r1["trans_text"])) == "".join(
    "".join(t.split()) for _n, t in P.parse(cn, autonumber=True).units), True,
   "译文内容一字不丢")
eq((r2["src_text"], r2["trans_text"]), (r1["src_text"], r1["trans_text"]),
   "规整后的文本再规整一次完全不变（幂等）")
eq(r1["single_side_units"] <= 1, True,
   f"落单段极少（实测 {r1.get('single_side_units')}）")

# ── 7. 带段号的两条路必须纹丝不动 ──
# 注：pick_style 要求命中数 ≥3 才认（防正文里的偶然 [1][2]），故这里都用 3 段。
print("[7] 带段号案卷不受影响")
sn = "【0001】甲。\n\n【0002】乙。\n\n【0003】丙。"
tn = "【0001】A.\n\n【0002】B.\n\n【0003】C."
rn = P.normalize_pair(sn, tn)
eq(rn["aligned"], "exact", "段号一致 → exact")
eq(rn["src_text"], sn, "原文原样返回")
eq(rn["trans_text"], tn, "译文原样返回")

tn2 = "【0001】A.\n\n【0002】B.\n\n【0004】D."
rn2 = P.normalize_pair(sn, tn2)
eq(rn2["aligned"], "by-number", "两侧都有段号但号不一致 → by-number")
eq(rn2["src_text"], sn, "by-number：原文原样返回（不吃不改）")
eq(rn2["trans_text"], tn2, "by-number：译文原样返回")

tn3 = "A.\n\nB.\n\nC."
rn3 = P.normalize_pair(sn, tn3)
eq(rn3["aligned"], "by-order", "只有一侧带段号 → by-order")
eq(rn3["src_text"], sn, "by-order：带段号那侧原样保留")
eq(P.parse(rn3["trans_text"]).units,
   [(1, "【0001】A."), (2, "【0002】B."), (3, "【0003】C.")], "另一侧挂上同一套段号")

# ── 8. 只有一侧带段号且**段数不同**：必须用锚点定「谁配谁」 ──
# 场景：原文带【０００１】，译文没有段号，且译文把前两段并成了一段。
# 旧实现把译文第 i 段硬挂到第 i 个段号上 → 从第 2 段起整体前移一位
# （实测真实案卷 204296：日 70 段 / 中 61 段，有锚点证据的行仅 16/61；
#   改后 56/61。200237：56/135 → 129/135。）
print("[8] 只有一侧带段号 + 段数不同")
jp8 = ("【０００１】第１の実施形態に係る記憶装置は、メモリセルアレイ部１００を含む。\n\n"
       "【０００２】メモリセルアレイ部１００は、複数のメモリセル２０を含む。\n\n"
       "【０００３】制御回路４００は、読み出し動作を制御する。\n\n"
       "【０００４】制御回路４００は、書き込み動作を制御する。\n")
cn8 = ("第1实施方式的存储装置包括存储单元阵列部100。存储单元阵列部100包括多个存储单元20。\n\n"
       "控制电路400控制读出动作。\n\n"
       "控制电路400控制写入动作。\n")
r8 = P.normalize_pair(jp8, cn8)
u8 = P.parse(r8["trans_text"]).units
row8 = dict(u8)
nos8 = [n for n, _t in u8]
eq(r8["aligned"], "by-order", "只有一侧带段号 → by-order")
eq(r8["src_text"], jp8, "带段号那侧原样保留（段号权威、不改写）")
eq(r8.get("pairing"), "anchor", "段数不同时改用锚点定位，而非按自然段硬挂")
eq(len(nos8) == len(set(nos8)), True, "段号不重复（撞号会被下游按段号建索引时静默丢段）")
check("读出" in row8.get(3, ""), "「读出」落在原文第 3 段（旧实现会错位到第 2 段）")
check("写入" in row8.get(4, ""), "「写入」落在原文第 4 段（旧实现会错位到第 3 段）")
check(not row8.get(2, "").strip(), "被并段的那一行译文留空，不硬拉郎配")
r8b = P.normalize_pair(r8["src_text"], r8["trans_text"])
eq((r8b["src_text"], r8b["trans_text"]), (r8["src_text"], r8["trans_text"]),
   "by-order 规整后幂等")

print("[9] 两侧都带段号但不是同一套：结构标记重挂（v4.8.0，234579 实测形态）")
jp9 = ("【0001】\n本願は装置を開示する。\n【先行技術文献】\n【特許文献】\n"
       "【0002】\n【特許文献1】特開2020－123456号公報\n【発明の概要】\n"
       "【0003】\n本願は以下の態様を開示する。\n＜態様1＞\n装置であって、センサ100を備える装置。\n"
       "＜態様2＞\n態様1に記載の装置であって、制御部200を備える装置。\n【発明の効果】\n"
       "【0004】\n本開示によれば、温度300を管理できる。\n")
cn9 = ("【0001】本申请公开一种装置。\n\n【0002】现有技术文献\n专利文献\n专利文献1：日本特开2020-123456号公报\n"
       "发明内容\n本申请公开以下的方案。\n\n【0003】<方案1>\n一种装置，其具备传感器100。\n\n"
       "【0004】<方案2>\n根据方案1的装置，其具备控制部200。\n\n【0005】发明效果\n根据本公开，能够管理温度300。\n")
r9 = P.realign_numbered(jp9, cn9)
eq(r9["adopted"], True, "照号配对与结构标记冲突 → 采纳重挂")
t9 = dict(P.parse(r9["trans_text"]).bodies)
s9 = dict(P.parse(r9["src_text"]).bodies)
check("专利文献1" in t9.get(2, ""), "专利文献1 挂到原文【0002】")
check("<方案1>" in t9.get(3, "") and "<方案2>" in t9.get(3, ""), "方案1、2 都挂到原文【0003】")
check("温度300" in t9.get(4, "") and 5 not in t9, "发明效果挂到原文【0004】，不再有【0005】")
check(s9.get(2, "").startswith("【先行技術文献】"), "原文段尾标题行挪到下一段段首")
check("【先行技術文献】" not in s9.get(1, ""), "原文【0001】不再带下一节标题")
eq(P.realign_numbered(r9["src_text"], r9["trans_text"])["adopted"], False, "重挂后再跑一次不再改写（幂等）")

print("[10] 段号一致、只有标题行位置不同")
jp10 = "【0001】\n本願は装置を開示する。\n【先行技術文献】\n【0002】\n【特許文献1】特開2020－123456号公報\n"
cn10 = "【0001】本申请公开一种装置。\n\n【0002】现有技术文献\n专利文献1：日本特开2020-123456号公报\n"
r10 = P.realign_numbered(jp10, cn10)
s10 = dict(P.parse(r10["src_text"]).bodies)
check(r10["adopted"] and r10.get("headings_only"), "只统一标题行")
check("【先行技術文献】" not in s10.get(1, "") and s10.get(2, "").startswith("【先行技術文献】"), "原文标题行挪到【0002】段首")
eq(r10["trans_text"], cn10, "译文原样不动")
eq(P.realign_numbered(r10["src_text"], r10["trans_text"])["adopted"], False, "统一后再跑不再改写")

_total = PASS + FAIL
if _total < 41:
    print(f"[FAIL] 用例数 {_total} < 41：用例被删除或未注册")
    sys.exit(1)
print(f"\n通过 {PASS} / 失败 {FAIL}")
sys.exit(1 if FAIL else 0)

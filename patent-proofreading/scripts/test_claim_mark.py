# -*- coding: utf-8 -*-
"""claim_mark.py 单测：覆盖实测到的全部权项标记写法与已知陷阱。"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "srv", "scripts"))
import claim_mark as C

PASS = FAIL = 0
def eq(got, want, label):
    global PASS, FAIL
    if got == want:
        PASS += 1; print(f"  ok   {label}")
    else:
        FAIL += 1; print(f"  FAIL {label}\n       got ={got!r}\n       want={want!r}")

# ── 1. 各标记样式的单行识别 ──
print("[1] 单行标记识别")
eq(C.match_claim("【請求項１】"), (1, "", 0), "JP 【請求項１】")
eq(C.match_claim("【权利要求1】一种装置"), (1, "一种装置", 0), "CN 【权利要求1】")
eq(C.match_claim("[权利要求3] 如权利要求1所述"), (3, "如权利要求1所述", 1), "[权利要求3]")
eq(C.match_claim("［請求項４］装置"), (4, "装置", 1), "全角［請求項４］")
eq(C.match_claim("（附记2）根据附记1所述"), (2, "根据附记1所述", 2), "（附记2）")
eq(C.match_claim("(附記3)装置"), (3, "装置", 2), "(附記3)")
eq(C.match_claim("附記4"), (4, "", 3), "附記4")
eq(C.match_claim("1、一种装置"), (1, "一种装置", 5), "1、")
eq(C.match_claim("2．根据权利要求1所述"), (2, "根据权利要求1所述", 5), "全角句点 2．")
eq(C.match_claim("３、装置"), (3, "装置", 5), "全角数字 ３、")
eq(C.match_claim("【１】（補正あり）"), (1, "（補正あり）", 4), "日文补正书 【１】")
eq(C.match_claim("【２】装置"), (2, "装置", 4), "裸【N】")

# ── 2. 陷阱：不能误判的情况 ──
print("[2] 陷阱")
eq(C.match_claim("1.5倍的厚度"), None, "小数 1.5 不算权项")
eq(C.match_claim("2个以上"), None, "2个 不算权项")
eq(C.match_claim("1000．大型"), None, "4 位数字不算权项")
eq(C.match_claim("所述装置具有第一区域"), None, "普通正文")
eq(C.match_claim("【０００１】本发明涉及"), None, "说明书段号(4位)不算权项")
eq(C.match_claim("【0107】本发明涉及"), None, "说明书段号(4位hw)不算权项")
eq(C.match_claim("【書類名】特許請求の範囲"), None, "文件标题不算权项")
eq(C.match_claim("权利要求1所述的装置"), None, "行内引用不算权项")

# ── 3. 多样式并存：只认首个出现的样式 ──
print("[3] 两份清单并存时取首个样式")
dual = """权  利  要  求  书
1．一种磁带盒，其具备所述磁带。
2．根据权利要求1所述的磁带盒。
（附记1）一种磁带盒，其具备上述磁带。
（附记2）根据附记1所述的磁带盒。
"""
r = C.split_claims(dual)
eq(sorted(r), [1, 2], "主权项 + 附记 → 只取 N、 那两份")
eq("上述" in r[1], False, "附记内容未被收进权项 1")

jpc = """【書類名】特許請求の範囲
【請求項１】装置。
【請求項２】請求項１に記載の装置。
"""
r = C.split_claims(jpc)
eq(sorted(r), [1, 2], "JP 【請求項N】")
eq(r[2], "請求項１に記載の装置。", "JP 正文去掉标记")

# ── 4. 弱标记仅用于权项区 ──
print("[4] loose=False 时不用弱标记")
eq(C.split_claims("1、一种装置\n2、又一种装置", loose=False), {}, "loose=False 拒 N、")
eq(sorted(C.split_claims("[权利要求1]装置\n[权利要求2]装置", loose=False)), [1, 2], "loose=False 仍认强标记")
# v4.2.6：删除一条被 `if False` 永久关闭的断言——它与上一行「loose=False 拒 N、」矛盾
# （实测 split_claims("1、一种装置", loose=False) 返回 []，设计就是拒绝弱标记）

# ── 5. 权项区截断 ──
print("[5] 权项区截断")
doc = """权  利  要  求  书
1、一种装置。
2、根据权利要求1所述的装置。
说  明  书
【0001】本发明涉及一种装置。
1、这是说明书里的一条编号列表，不是权项。
2、这条也不是。
"""
sec = C.find_claims_section(doc)
eq("说明书里的一条编号列表" in sec, False, "权项区在「说明书」处截断")
eq(len(C.split_claims(sec)), 2, "截断后只切出 2 项权项")
spec, cl = C.split_spec_claims(doc)
eq("【0001】" in cl, False, "split_spec_claims 的权项段也被截断")

# ── 6. keep_mark ──
print("[6] keep_mark")
lst = C.split_claims_list("1、一种装置。\n2、另一装置。", keep_mark=True)
eq(lst[0][1], "1、一种装置。", "keep_mark=True 保留编号")
lst = C.split_claims_list("1、一种装置。\n2、另一装置。", keep_mark=False)
eq(lst[0][1], "一种装置。", "keep_mark=False 去掉编号")

# ── 7. 空/无标记输入 ──
print("[7] 空输入")
eq(C.split_claims(""), {}, "空串 → 空 dict")
eq(C.split_claims("说明书\n【0001】正文"), {}, "无权项 → 空 dict")
eq(C.find_claims_section("说明书\n【0001】正文"), "", "无权项标题 → 空串")
eq(C.split_spec_claims("说明书\n【0001】正文")[1], "", "split_spec_claims 第二值为空串")

# ── 8. 两种文件顺序：正文块在头 / 在尾（P0-③ 回归） ──
# 背景：实测 55 份 *_ChineseSpec.docx 中，CN 公开文本顺序为
#   「摘要 → 权利要求书 → 说明书」
# 旧 split_spec_claims 只返回 head 当说明书，于是整份说明书被静默丢弃
# （单份最多丢 62,266 字符 ≈ 全文 96%），报告只显示「说明书 1 段」而不报错。
print("[8] 两种顺序下正文块都不能丢")
cn = """摘  要
本发明提供一种装置。

权  利  要  求  书
1、一种装置，其特征在于包括本体。
2、根据权利要求1所述的装置。

说  明  书
【0001】本发明涉及一种装置。
【0002】具体地，所述本体为金属。
"""
h, c, t, tis = C.split_parts(cn)
eq(tis, True, "CN 顺序 tail_is_spec=True")
eq(abs(len(h) + len(c) + len(t) - len(cn)) <= 3, True, "三段拼回≈原文（仅差分隔换行）")
spec, cl = C.split_spec_claims(cn)          # 第二值是「权项区原文串」，不是 dict
eq("【0002】具体地" in spec, True, "CN：说明书正文进 spec（旧版在此丢字）")
eq(len(C.split_claims(cl)), 2, "CN：切出 2 项权项（第2项以 N、 起头）")
eq("本体为金属" in cl, False, "CN：说明书内容未混进权项")
eq(len(spec) > len(h), True, "CN：spec 长于 head（即 tail 已并入）")

jp = """【書類名】明細書
【0001】本発明は装置に関する。
【0002】前記本体は金属である。

【書類名】特許請求の範囲
【請求項１】装置であって、本体を備える。
【請求項２】請求項１に記載の装置。

【書類名】要約書
本発明は装置を提供する。
"""
h, c, t, tis = C.split_parts(jp)
eq(tis, False, "JP 顺序 tail_is_spec=False（要約書不是说明书正文）")
spec, cl = C.split_spec_claims(jp)
eq("【0002】前記本体は金属である" in spec, True, "JP：正文在 head，进 spec")
eq("要約書" in spec, False, "JP：要約書不进 spec")
eq(sorted(C.split_claims(cl)), [1, 2], "JP：切出 2 项权项")

# ── 9. 分节标题的两种日文写法（P0 回归：2026-09-24 案件 232766）──
# 明細書内の見出し「【特許請求の範囲】」整个标题被【】包住、没有【書類名】前缀；
# 早期版本只剥【書類名】前缀，于是这种写法下整块权项切不出来 ——
# 实测 232766 权项 20 项「原文」列全空、交叉一致性被跳过、权项侧术语频次检查失败。
print("[9] 分节标题的两种写法都要认")
for t in ("【特許請求の範囲】", "【書類名】特許請求の範囲",
          "【請求の範囲】", "【書類名】請求の範囲",
          "特許請求の範囲", "权  利  要  求  书", "【权利要求书】"):
    eq(C.is_claim_section_title(t), True, f"认作权项标题 {t!r}")
for t in ("【請求項１】", "【技術分野】", "【発明の概要】", "【０００１】",
          "【発明を実施するための形態】", "【符号の説明】"):
    eq(C.is_claim_section_title(t), False, f"不认作权项标题 {t!r}")
eq(C.is_claim_section_title("【物件名】\u3000\u3000\u3000\u3000特許請求の範囲\u300022"), False,
   "J-PlatPat 每页页眉（带页码）不算标题 —— 误认会把权项区锚到第 1 页")
eq(C.is_section_end_title("【要約書】"), True, "【要約書】是结尾标题")
eq(C.is_section_end_title("【明細書】"), True, "【明細書】是结尾标题")

# 端到端：明細書見出し写法下，权项要能切出来且不吞要約書
jp_bracket = """【書類名】明細書
【技術分野】
　本発明は装置に関する。
【特許請求の範囲】
【請求項１】装置であって、本体を備える。
【請求項２】請求項１に記載の装置。
【要約書】
本発明は装置を提供する。
"""
h, c, t, tis = C.split_parts(jp_bracket)
eq(tis, False, "【特許請求の範囲】写法：tail_is_spec=False")
eq(sorted(C.split_claims(c)), [1, 2], "【特許請求の範囲】写法：切出 2 项权项")
eq("要約書" in c, False, "【特許請求の範囲】写法：在【要約書】处截断，不吞摘要")
eq("本発明は装置に関する" in h, True, "【特許請求の範囲】写法：正文留在 head")

_total = PASS + FAIL
if _total < 65:
    print(f"[FAIL] 用例数 {_total} < 65：用例被删除或未注册")
    sys.exit(1)
print(f"\n通过 {PASS} / 失败 {FAIL}")
sys.exit(1 if FAIL else 0)

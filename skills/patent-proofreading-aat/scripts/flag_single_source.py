#!/usr/bin/env python3
"""单源（未被交叉确认）条目识别 + 独立复核送审包生成  —— v3.4.2 新增

## 为什么要这个脚本（2026-09-27 案号 233378 实证）

本轮 45 条交付问题中有 25 条（56%）**只有一路 agent 发现**，无第二路交叉确认；
而 B 阶段的「回原文核证」趟只覆盖了 B 自己想核的 4 条（驳回 0 条）——
即 **B 的职责实际落在「去重合并 + 评级统一」，不是「逐条独立验证」**。
把这类条目交给一个**不看原判理由**的独立复核员重判后，结果是：

    维持 6 / 降级 11 / 建议不改 5   （45 条 → 单源 25 条 → 无一条维持原 B 级）

也就是说，**交付清单上「B 级」的条目有相当一部分其实是可改可不改的风格润色**。
根因不是 B 不干活，而是 **B 的输入里没有「这条是谁发现的、有几种独立来源」这个信号**，
而模型对「只有一个来源」和「三个来源互相印证」的条目给同一级别。

## 本脚本做三件事

1. **识别单源条目**：按 `merged_issues.json` 每条 `discovered_by` 的路数分档
   （多路 / 单源），并把统计写进 `--stats-out`（JSON），供报告「执行摘要」引用。
   `discovered_by` 可能是 list，也可能是字符串（老格式），一律归一化后计数。
2. **生成送审包**：把单源条目连同**该位置的日文原文与中文译文全文**写成 markdown，
   交独立复核员逐条重判。**必须连原文一起给**——只给中文会让复核员无法判断
   「这条主张是译文缺陷还是原文如此」，实测正是因此才把 3 条「原文既有表述」误判为 B 级。
   按级别分档输出（B/C），权项条目**另出一份带原文的包**并附「是否影响保护范围」专项核查要求。
3. **生成索引**：`_verify_index.json` 记录「包内序号 → issue_id」，供复核结果回填时对齐
   （复核员只回序号，不保证回 issue_id）。

## 用法

    python3 scripts/flag_single_source.py \
        --merged workspace/233378/merged_issues.json \
        --src-spec workspace/233378/原文_spec.txt \
        --trans-spec workspace/233378/译文_spec.txt \
        --src-claims workspace/233378/原文_claims.txt \
        --trans-claims workspace/233378/译文_claims.txt \
        -o workspace/233378

输出（`-o` 目录下）：
    _verify_single_source.json   统计（供报告引用）
    _verify_bundle_B.md          单源 B 级送审包
    _verify_bundle_C.md          单源 C 级送审包
    _verify_bundle_claims.md     单源权项送审包（带原文 + 保护范围专项）
    _verify_index.json           包内序号 → issue_id

> ⚠️ 本脚本只**识别与打包**，不做判断；复核由独立 agent 完成。
> 复核结论回填后，报告应把「单源/多路」与「复核结论」两栏显式写出——
> 用户有权知道哪几条只有一个来源支撑。
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import para_mark   # noqa: E402  段号标记唯一实现
import claim_mark  # noqa: E402  权项标记唯一实现
from route_weight import base_route  # noqa: E402  路名归一（唯一实现）
from audit_rejections import collect as collect_rejections  # noqa: E402  驳回记录归一（唯一实现）


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def norm_discovered(issue):
    """discovered_by 可能是 list、字符串或缺失，一律归一化为 list[str]"""
    d = issue.get("discovered_by")
    if isinstance(d, list):
        return [str(x) for x in d if str(x).strip()]
    if isinstance(d, str):
        return [d] if d.strip() else []
    return []


def para_of(issue):
    """段号的别名归一：兼容 `paragraph`（merge_issues.py 口径）与 `para_no`（agent 实测口径）。

    2026-09-30 案号 233623 实证：B 路 agent 直接产出的 merged_issues.json 用 `para_no`，
    而本脚本原只读 `paragraph`，于是送审包 33 条的位置全落成「（未标位置）」、
    原文/译文栏全落成「（未取到）」——但脚本本身不报错，静默降级，极难察觉。
    一并兼容 `id`/`issue_id`。
    """
    for k in ("paragraph", "para_no", "para", "paraNum"):
        v = issue.get(k)
        if v is not None and str(v).strip() != "":
            return v
    return None


def id_of(issue):
    for k in ("issue_id", "id", "issueId"):
        v = issue.get(k)
        if v is not None and str(v).strip() != "":
            return str(v)
    return None


def loc_label(i):
    if i.get("scope") == "claims" or i.get("claim_no"):
        return f"权{i.get('claim_no')}"
    p = para_of(i)
    if p is None:
        return "（未标位置）"
    if str(p) == "摘要":
        return "摘要"
    try:
        return f"【{int(p):04d}】"
    except (TypeError, ValueError):
        return f"【{p}】"


def build_maps(src_spec_text, trans_spec_text, src_claim_text, trans_claim_text):
    src_claim_text = src_claim_text or ""
    trans_claim_text = trans_claim_text or ""
    sp = para_mark.as_dict(para_mark.parse(src_spec_text, autonumber=True), body=False)
    tp = para_mark.as_dict(para_mark.parse(trans_spec_text, autonumber=True), body=False)
    _, sc_raw = claim_mark.split_spec_claims(src_claim_text)
    _, tc_raw = claim_mark.split_spec_claims(trans_claim_text)
    sc = claim_mark.split_claims(sc_raw or src_claim_text, keep_mark=True)
    tc = claim_mark.split_claims(tc_raw or trans_claim_text, keep_mark=True)
    return sp, tp, sc, tc


def texts_for(i, sp, tp, sc, tc):
    if i.get("scope") == "claims" or i.get("claim_no"):
        n = int(i["claim_no"])
        return sc.get(n, "（未取到）"), tc.get(n, "（未取到）")
    p = para_of(i)
    if str(p) == "摘要":
        return "（摘要：原文见要約書）", "（摘要：译文见摘要部分）"
    if p is None:
        return "（未取到）", "（未取到）"
    try:
        return sp.get(int(p), "（未取到）"), tp.get(int(p), "（未取到）")
    except (TypeError, ValueError):
        return "（未取到）", "（未取到）"


def strip_discoverer(text):
    return re.split(r"发现者[：:]", str(text or ""))[0].strip()


HEADER = """# 单源条目独立复核送审包 —— {title}（共 {n} 条）

**背景**：下列条目**只有一路 agent 发现**，没有第二路交叉确认。请做**对抗性独立复核**：
不采信原判理由，只依据下面给出的原文与译文重新判断。
**反锚定**：原判理由/B 结论仅供参考，常含报告者以技术理解对原文自身写法的改写；你必须独立回原文核对，不得照抄原判理由。凡原判以技术理解改了原文自身写法、或把忠实直译当语病/不清的，判 `撤销`。

复核要求：
- verdict **二选一**：`成立`（确属译文缺陷）／`撤销`（不构成译文问题）
- **不需评级别**（v4.3.6）：级别不参与交付排序，真实性问题由 B 阶段0 引文核验、
  B2 回原文核证与 C 抽样复现负责。复核只需回答「这条问题是否存在」。
- 尺子：**技术含义是否改变** > 中文顺不顺。不读原判理由、只读译文仍能准确还原技术方案 → 至多 C 级；纯风格偏好 → `撤销`
- **同档措辞不报（不限类型，无论标成错译/限定强度/句子不成立）**：限定强度/情态只看**跨档**
  （强制↔推荐↔许可、封闭↔开放、能够↔必须）。原文为非强制的推荐/选择性表达（がよい／好ましい／望ましい／
  〜するとよい 等）时，译文用「可以为／可以／宜为／优选为」属同档译法选择；凡建议仅在同档词之间替换
  （如「可以为」改「宜为/优选为」）的，一律判 `撤销`，src_check 填「不支持」。不得以「がよい 偏推荐、
  可以为 偏许可」为由维持——说明书中这属可接受译法，不是缺陷。
- **忠实优先于清晰、不得以技术理解改原文（不限类型）**：① 译文已按原文修饰/语序忠实直译、技术含义可还原，
  仅以「中文更清晰/指代更明/语序更顺」要求重构（括号例示化、移主语、改修饰关系）的，判 `撤销`，src_check 填
  「不支持」；原文本身紧凑/含糊的，不因译文同样紧凑/含糊而报。② 原文已明确记载的写法（如「作为合金成分及
  化合物成分而含有氧化物」），即使中文略显别扭，也不得以技术理解或中文清晰为由建议改成与原文不符的内容
  （如删去「作为合金成分」）；这类判 `撤销`，src_check 填「不支持」。
- **不得以技术理解质疑原文（原文类 source=original）**：原文待确认只限客观原文错误（笔误/拼写、漏字脱字、同一对象数值/范围/编号两处不同、同一概念术语混用、文献引用错误、括号格式缺陷、引用基础缺失）。译文忠实照译、仅凭逻辑/搭配/语义解读主张「原文前后矛盾」（总起句与随后定义的字面张力——定义优先属正常撰写、排除范围/「つまり」重述、主谓搭配）的，判 `撤销`，src_check 填「不支持」。
- **客观语病不是风格偏好**（v4.6.5）：成分残缺、句式杂糅、搭配不当、介词结构缺「中」、主语被「作为」架空等，
  只要引文里确实存在，就判 `成立`（技术含义未变时注明「降至 C 级」），不得以「属措辞」「读者可还原」撤销。
  `撤销` 只用于：引文里不存在所说的问题／原文本身如此／两种写法都合乎中文规范、只是用词偏好。
- **前后译法不一致类**（同一原文在不同段译成不同写法）：判的是「是否确有不同写法」，每种写法单独看都合规范不是撤销理由；撤销了脚本也会留档为 C 级。
- 每条给：逐字依据（引用不到就说明引文有误）、最小修改建议（只改必要字词）
- 额外两栏：`quote_check`（原判引用的中文片段是否逐字存在于译文）、`src_check`（原文是否支持该主张）
- 不要新增送审包之外的条目；新发现另列 found_extra
- **关系类条目（类型含「限定强度／情态／集合性质／列举项数／管辖范围／量化框架／专业义项／施受／边界与单位」）**：
  判的是**限定关系是否被改变**，不是用了哪个词。① 同档措辞替换 → `撤销`（见上「同档措辞不报」）；
  ② 忠实直译的清晰化改写 → `撤销`（见上「忠实优先于清晰」）；③ **真正跨档/改限定关系 → 成立**：
  强制↔推荐↔许可、封闭↔开放、能够↔必须等，不得以「只是语气」「读着顺」撤销——这类错误的中文往往比原文
  更通顺，「读着顺」是其特征而非免责理由；撤销须给**原文语义依据**。无依据的撤销会被脚本降为 C 级留档，不会从清单消失。
"""


def write_bundle(path, title, rows, sp, tp, sc, tc, extra_note="", claim_mode=False):
    lines = [HEADER.format(title=title, n=len(rows))]
    if extra_note:
        lines += [extra_note.strip(), ""]
    for n, i in enumerate(rows, 1):
        # v4.0.14：权项条目可能只有 location/paragraph 而无 claim_no（agent 输出不统一），
        # 旧写法直接 i["claim_no"] → KeyError 打断整批送审包生成（2026-11-20 案号 233853 实测）。
        _cno = i.get("claim_no")
        if _cno is None:
            for _k in ("location", "paragraph", "para_no"):
                if i.get(_k) is not None:
                    _cno = i.get(_k)
                    break
        if claim_mode and _cno is not None and (
                i.get("scope") in ("claims", "claim") or i.get("claim_no")):
            try:
                _cno = int(_cno)
            except (TypeError, ValueError):
                _cno = None
            if _cno is None:
                ja, zh = "（未取到）", "（未取到）"
            else:
                ja = sc.get(_cno, "（未取到）")
                zh = tc.get(_cno, "（未取到）")
        else:
            ja, zh = texts_for(i, sp, tp, sc, tc)
        lines += [
            f"## {n}. {loc_label(i)}（原级别 {i.get('level')}·{i.get('type')}）",
            "",
            ("**本条属关系类**（限定强度／集合性质／管辖范围／量化框架／专业义项）："
             "只判跨档/改限定关系；同档措辞替换、忠实直译的清晰化改写判撤销（src_check 填不支持）；"
             "真正跨档的撤销须给原文语义依据，『只是语气』不构成理由。"
             if str(i.get('type') or '') in {
                 '限定强度偏差', '集合性质偏差', '管辖范围偏差', '量化框架偏差', '专业义项偏差'}
             else ""),
            "",
            f"**原判理由**：{strip_discoverer(i.get('description'))}",
            "",
            f"**原建议**：{str(i.get('suggestion') or '（无）')}",
            "",
            "**日文原文**：",
            "",
            f"> {ja}" if ja else "> （无原文：单语通读条目）",
            "",
            "**中文译文**：",
            "",
            f"> {zh}",
            "",
        ]
    Path(path).write_text("\n".join(lines), encoding="utf-8")
    return f"{Path(path).name}: {len(rows)} 条"


def main():
    ap = argparse.ArgumentParser(description="单源条目识别 + 独立复核送审包生成")
    ap.add_argument("--merged", required=True, help="merged_issues.json（B 仲裁产物）")
    ap.add_argument("--extra-issues", nargs="*", default=[],
                    help="可选：额外的 agent*_issues.json（如 C 抽样审计新发现），一并纳入识别")
    ap.add_argument("--src-spec", required=True)
    ap.add_argument("--trans-spec", required=True)
    # v4.0.17：纯申请案件原文可能没有权利要求书（如 233763 的 WO 明細書）。
    # 旧版 required=True 会直接 argparse 退出，整条送审链路断在半路。
    ap.add_argument("--src-claims", default=None)
    ap.add_argument("--trans-claims", default=None)
    ap.add_argument("--include-rejected", nargs="?", const="all", default=None,
                    metavar="N",
                    help="v4.2.3：把 B 已驳回的条目也纳入独立复核（不提供驳回理由，防锚定）。"
                         "N=最多取几条；不带值=全部（仅取位置可定位者）")
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()

    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    merged = load_json(args.merged)
    issues = list(merged.get("issues", []))
    for p in args.extra_issues:
        d = load_json(p)
        issues.extend(d.get("issues", []) if isinstance(d, dict) else d)

    for i in issues:
        i["_disc"] = norm_discovered(i)
        # v4.2.2：单源按**独立路**计，不按 discovered_by 标签数计。
        # v4.1.0 起 A1 分两遍产出 `A1-pair` / `A1-cross`，同一路两条标签会被
        # 当成「两路互相印证」而跳过独立复核——正是 233378 那条教训的反面。
        i["_n_src"] = len({base_route(x) for x in i["_disc"]})
        i["_n_labels"] = len(i["_disc"])

    single = [i for i in issues if 0 < i["_n_src"] == 1]
    multi = [i for i in issues if i["_n_src"] >= 2]
    single_tr = [i for i in single if i.get("source", "translation") == "translation"]
    single_og = [i for i in single if i.get("source") == "original"]

    sp, tp, sc, tc = build_maps(
        Path(args.src_spec).read_text(encoding="utf-8"),
        Path(args.trans_spec).read_text(encoding="utf-8"),
        (Path(args.src_claims).read_text(encoding="utf-8") if args.src_claims else ""),
        (Path(args.trans_claims).read_text(encoding="utf-8") if args.trans_claims else ""))

    # v3.4.6：覆盖补全——原只出 B/C 两档说明书包，于是「单源 A 级译文问题」与
    #   「单源原文类条目」整体漏出送审包（2026-09-30 案号 233623 实证：69 条单源中
    #   11 条未被任何包覆盖 = 7 条单源 A 级译文问题 + 4 条原文类）。A 级是代理人会
    #   直接执行的档位，单源且无第二路确认的风险最高，必须一并复核。
    index = {}
    for lvl in ("A", "B", "C"):
        rows = [i for i in single_tr if i.get("level") == lvl
                and not (i.get("scope") == "claims" or i.get("claim_no"))]
        if rows:
            p = out / f"_verify_bundle_{lvl}.md"
            print("  " + write_bundle(p, f"{lvl} 级·说明书", rows, sp, tp, sc, tc))
            index[f"bundle_{lvl}"] = [f"{i.get('scope')}:{id_of(i) or loc_label(i)}" for i in rows]

    claim_rows = [i for i in single_tr if i.get("scope") == "claims" or i.get("claim_no")]
    if claim_rows:
        p = out / "_verify_bundle_claims.md"
        print("  " + write_bundle(
            p, "权项", claim_rows, sp, tp, sc, tc, claim_mode=True,
            extra_note="**本批最高优先约束**：权利要求改错会改保护范围。请对每条另给一栏 "
                       "`scope_risk`（按原建议修改是否影响保护范围），并核查「从属权项用语"
                       "在其引用的权项中是否无字面依据」这一类实质风险。"))
        index["bundle_claims"] = [f"{i.get('scope')}:{id_of(i) or loc_label(i)}" for i in claim_rows]

    if single_og:
        p = out / "_verify_bundle_original.md"
        print("  " + write_bundle(
            p, "原文类（source=original）", single_og, sp, tp, sc, tc,
            extra_note="**本批主张的是「原文自身有误」而非「译文有误」**。请核查："
                       "① 原文是否真如描述所述（引文须逐字核对）；② 译文是否忠实照译"
                       "（若译文已擅自改动，则该问题应转入译文类）；③ 是否确需向客户确认原文；④ 是否属客观原文错误（笔误/拼写、漏字脱字、数值/范围/编号矛盾、术语混用、文献引用、括号格式、引用基础缺失）——仅凭逻辑/搭配/语义解读（总起句与定义张力、排除范围、主谓搭配）主张「原文前后矛盾」的忠实译文不构成原文问题，判撤销。"))
        index["bundle_original"] = [f"{i.get('scope')}:{id_of(i) or loc_label(i)}" for i in single_og]

    # ── v4.2.3：驳回条目也可进独立复核 ───────────────────────────────
    # 为什么：B 的驳回是终审——被驳条目不进单源复核、也不在 C 的抽样池
    # （C 只抽「没有任何 agent 报过」的段落）。误驳即永久丢失。
    # 做法：按位置取原文/译文，**不给驳回理由**（防锚定），让复核员独立判断
    # 「这个位置到底有没有问题」。
    rejected_items = []
    if args.include_rejected:
        recs = [r for r in collect_rejections(merged) if r.get("loc")]
        n = len(recs) if args.include_rejected == "all" else int(args.include_rejected)
        for k, r in enumerate(recs[:n], 1):
            # loc 是「【0008】」「权3」这类标签，必须还原成 paragraph/claim_no，
            # 否则 texts_for 取不到原文/译文（首版实测整包「（未取到）」）。
            _loc = str(r.get("loc") or "")
            row = {"id": f"REJ-{k:03d}", "scope": r.get("scope") or "spec",
                   "type": r.get("kind") or "（驳回）", "loc": _loc}
            m = re.fullmatch(r"【(\d{3,4})】", _loc)
            if m:
                row["paragraph"] = int(m.group(1)); row["scope"] = "spec"
            else:
                m = re.match(r"权(\d{1,3})", _loc)
                if m:
                    row["claim_no"] = int(m.group(1)); row["scope"] = "claims"
                else:
                    m = re.search(r"(\d{1,3})", _loc)
                    if m:
                        # 裸数字分不清说明书还是权利要求：先按记录 scope，取不到再换另一侧
                        row["paragraph"] = int(m.group(1))
            ja, zh = texts_for(row, sp, tp, sc, tc)
            # ⚠️ texts_for 取不到时返回哨兵字符串「（未取到）」而不是空串，
            # 用 `not ja` 判断永远不成立（首版实测：镜像回退形同虚设）。
            _missing = (ja == "（未取到）" and zh == "（未取到）")
            if _missing:
                # v4.2.3：裸数字位置（驳回记录常只写 "4"）可能落在另一侧。
                # 先做一次镜像尝试：paragraph→claim_no，claim_no→paragraph。
                alt = dict(row)
                if row.get("paragraph") is not None and sc:
                    alt["claim_no"] = row["paragraph"]; alt.pop("paragraph", None)
                    _ja2, _zh2 = texts_for(alt, sp, tp, sc, tc)
                    if not (_ja2 == "（未取到）" and _zh2 == "（未取到）"):
                        ja, zh, row = _ja2, _zh2, alt
                elif row.get("claim_no") is not None and sp:
                    alt["paragraph"] = row["claim_no"]; alt.pop("claim_no", None)
                    _ja2, _zh2 = texts_for(alt, sp, tp, sc, tc)
                    if not (_ja2 == "（未取到）" and _zh2 == "（未取到）"):
                        ja, zh, row = _ja2, _zh2, alt
            # 标签规范化：裸数字落位后回写成「权N」/「【NNNN】」，送审包里才看得出是权项还是段落
            if row.get("claim_no") is not None and ja.startswith("【請求項"):
                row["loc"] = f"权{row['claim_no']}"
            elif row.get("paragraph") is not None and ja.startswith("【"):
                row["loc"] = f"【{int(row['paragraph']):04d}】"
            rejected_items.append({**row, "src": ja, "trans": zh,
                                   "complete": r.get("complete"), "missing": r.get("missing")})
        if rejected_items:
            lines = [
                f"# 驳回复核送审包（共 {len(rejected_items)} 条）", "",
                "**背景**：下列位置的问题曾被前一轮**驳回**。本包**故意不提供驳回理由**——",
                "请只依据原文与译文独立判断：**这个位置到底有没有问题？**", "",
                "- verdict：`成立`（确有问题，请给类型与级别 A/B/C）／`撤销`（确无问题，驳回正确）",
                "- 必填：逐字依据（引用不到就说明引文有误）；仅「成立」时给最小修改建议",
                "- 若成立但属原文问题，写明 `source_original` 并引用原文依据", "",
            ]
            for it in rejected_items:
                lines += [f"## {it['id']}. {it['loc']}（原驳回类型 {it['type']}）", "",
                          "**日文原文**：", "", f"> {it['src'] or '（未取到）'}", "",
                          "**中文译文**：", "", f"> {it['trans'] or '（未取到）'}", ""]
            (out / "_verify_bundle_rejected.md").write_text("\n".join(lines), encoding="utf-8")
            (out / "_rejected_review_items.json").write_text(
                json.dumps(rejected_items, ensure_ascii=False, indent=1), encoding="utf-8")
            index["bundle_rejected"] = [it["id"] for it in rejected_items]
            print(f"  _verify_bundle_rejected.md: {len(rejected_items)} 条")

    stats = {
        "total_issues": len(issues),
        "multi_source": len(multi),
        "single_source": len(single),
        "rejected_reviewed": len(rejected_items),
        "single_source_translation": len(single_tr),
        "single_source_original": len(single_og),
        "single_by_level": {L: sum(1 for i in single_tr if i.get("level") == L) for L in "ABC"},
        "single_ratio": round(len(single) / len(issues), 3) if issues else 0,
        "single_by_agent": _count_by_agent(single),
        "note": ("单源占比高（>40%）时，交付报告必须显式标注每条的路数，并对单源条目做独立复核——"
                 "B 阶段默认只做去重合并与评级统一，其回原文核证趟只覆盖 B 自己提的条目。"),
    }
    (out / "_verify_single_source.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "_verify_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"单源 {len(single)}/{len(issues)}（{stats['single_ratio']:.0%}）"
          f"：译文类 {len(single_tr)} / 原文类 {len(single_og)}")
    print(f"  按发现者：{stats['single_by_agent']}")
    # v4.0.15：把**全部**送审包汇总到末行。此前各包尺寸分散在多行打印，
    # 用 tail 看结果时 A/B 包会被截掉，导致漏送复核（2026-11-20 复现 3 次，
    # 每次都是 bundle_B 被漏；脚本本身有写文件，属「看得见却看不见」）。
    _packs = [f"{k.replace('bundle_', '')} {len(v)}" for k, v in index.items() if v]
    print(f"送审包（复核须覆盖全部）：{' / '.join(_packs)}")
    print("已写出：_verify_single_source.json / _verify_index.json")
    return 0


def _count_by_agent(single):
    c = {}
    for i in single:
        k = "/".join(i["_disc"]) or "（未标）"
        c[k] = c.get(k, 0) + 1
    return c


if __name__ == "__main__":
    sys.exit(main())

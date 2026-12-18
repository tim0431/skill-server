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
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import para_mark   # noqa: E402  段号标记唯一实现
import claim_mark  # noqa: E402  权项标记唯一实现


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

复核要求：
- verdict 三选一：`成立`（确属译文缺陷且级别恰当）／`降级`（问题存在但级别偏高或类型标错，须写明降到哪级）／`撤销`（不构成译文问题）
- 尺子：**技术含义是否改变** > 中文顺不顺。不读原判理由、只读译文仍能准确还原技术方案 → 至多 C 级；纯风格偏好 → `撤销`
- 每条给：逐字依据（引用不到就说明引文有误）、最小修改建议（只改必要字词）
- 额外两栏：`quote_check`（原判引用的中文片段是否逐字存在于译文）、`src_check`（原文是否支持该主张）
- 不要新增送审包之外的条目；新发现另列 found_extra
- **关系类条目（类型含「限定强度／集合性质／管辖范围／量化框架／专业义项」）**：
  不得以「只是语气」「属风格偏好」「可改可不改」为由撤销。这类错误的中文往往比原文更通顺，
  「读着顺」恰恰是它的特征而不是免责理由；撤销必须给出**原文语义依据**（引原文片段说明
  译文其实未改变限定关系）。无依据的撤销会被脚本降为 C 级留档，不会从清单消失。
"""


def write_bundle(path, title, rows, sp, tp, sc, tc, extra_note="", claim_mode=False):
    lines = [HEADER.format(title=title, n=len(rows))]
    if extra_note:
        lines += [extra_note.strip(), ""]
    for n, i in enumerate(rows, 1):
        if claim_mode and (i.get("scope") == "claims" or i.get("claim_no")):
            ja, zh = sc.get(int(i["claim_no"]), "（未取到）"), tc.get(int(i["claim_no"]), "（未取到）")
        else:
            ja, zh = texts_for(i, sp, tp, sc, tc)
        lines += [
            f"## {n}. {loc_label(i)}（原级别 {i.get('level')}·{i.get('type')}）",
            "",
            ("**本条属关系类**（限定强度／集合性质／管辖范围／量化框架／专业义项）："
             "撤销须给原文语义依据，『只是语气』不构成理由。"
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
    ap.add_argument("--src-claims", required=True)
    ap.add_argument("--trans-claims", required=True)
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
        i["_n_src"] = len(i["_disc"])

    single = [i for i in issues if 0 < i["_n_src"] == 1]
    multi = [i for i in issues if i["_n_src"] >= 2]
    single_tr = [i for i in single if i.get("source", "translation") == "translation"]
    single_og = [i for i in single if i.get("source") == "original"]

    sp, tp, sc, tc = build_maps(
        Path(args.src_spec).read_text(encoding="utf-8"),
        Path(args.trans_spec).read_text(encoding="utf-8"),
        Path(args.src_claims).read_text(encoding="utf-8"),
        Path(args.trans_claims).read_text(encoding="utf-8"))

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
            index[f"bundle_{lvl}"] = [id_of(i) or loc_label(i) for i in rows]

    claim_rows = [i for i in single_tr if i.get("scope") == "claims" or i.get("claim_no")]
    if claim_rows:
        p = out / "_verify_bundle_claims.md"
        print("  " + write_bundle(
            p, "权项", claim_rows, sp, tp, sc, tc, claim_mode=True,
            extra_note="**本批最高优先约束**：权利要求改错会改保护范围。请对每条另给一栏 "
                       "`scope_risk`（按原建议修改是否影响保护范围），并核查「从属权项用语"
                       "在其引用的权项中是否无字面依据」这一类实质风险。"))
        index["bundle_claims"] = [id_of(i) or loc_label(i) for i in claim_rows]

    if single_og:
        p = out / "_verify_bundle_original.md"
        print("  " + write_bundle(
            p, "原文类（source=original）", single_og, sp, tp, sc, tc,
            extra_note="**本批主张的是「原文自身有误」而非「译文有误」**。请核查："
                       "① 原文是否真如描述所述（引文须逐字核对）；② 译文是否忠实照译"
                       "（若译文已擅自改动，则该问题应转入译文类）；③ 是否确需向客户确认原文。"))
        index["bundle_original"] = [id_of(i) or loc_label(i) for i in single_og]

    stats = {
        "total_issues": len(issues),
        "multi_source": len(multi),
        "single_source": len(single),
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
    print(f"已写出：_verify_single_source.json / _verify_index.json")
    return 0


def _count_by_agent(single):
    c = {}
    for i in single:
        k = "/".join(i["_disc"]) or "（未标）"
        c[k] = c.get(k, 0) + 1
    return c


if __name__ == "__main__":
    sys.exit(main())

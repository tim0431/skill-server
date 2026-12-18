#!/usr/bin/env python3
"""单源复核结论回填 + 交付分档  —— v3.4.6 新增

## 为什么要这个脚本（2026-09-30 案号 233623 实证）

`flag_single_source.py` 把单源条目打成送审包、独立复核员给出结论后，SKILL.md Step 5
要求「回填结论并在交付物中显式分档」。但这一步**此前没有脚本**，全靠模型手写——
于是出现三类问题：

  1. **seq 漂移**：送审包的 `## N.` 序号与 issue_id 的对应关系靠人眼维持，
     案号 233623 实测 69 条单源里 11 条（5 条 A 级译文问题 + 6 条原文类）
     **根本没进任何送审包**（脚本当时只出 B/C 两档），却没人发现。
  2. **重复登记**：同一处缺陷被多路 agent 分别报出、`merge_issues.py` 因引用片段
     差异过大（相似度 <0.9）未归并，于是在清单里出现两次（233623：【0003】×3、
     【0059】×3、【0073】×3、【0057】×2、【0048】×2…），虚增工作量。
  3. **分档口径漂移**：复核结论（维持/降级/撤销）与路权重门槛（main / mono_hint /
     mono_dropped）两套口径各自表述，交付时容易把「单源·撤销」的条目混进主表。

本脚本把这三件事一次做完，**只做确定性映射，不做语义判断**：

  · 按 `_verify_index.json` 的 `包名 → [issue_id…]` 把复核结论**按 id 回填**（不靠 seq）
  · 按（scope, 位置, 类型粗类）标记重复条目（`dup_of`），保留首见者为正条
  · 计算「复核后有效级别」与「交付分档 tier」，并输出统计供报告引用

## 用法

    python3 scripts/apply_single_source_review.py \
        --issues workspace/{案号}/_final_issues_all.json \
        --index  workspace/{案号}/_verify_index.json \
        --review A=workspace/{案号}/_review_A.json \
        --review B=workspace/{案号}/_review_B.json \
        --review C=workspace/{案号}/_review_C.json \
        --review claims=workspace/{案号}/_review_claims.json \
        --review original=workspace/{案号}/_review_original.json \
        -o workspace/{案号}

输出：
    _final_issues_reviewed.json   回填后的 issues（新增 review_*/dup_of/tier/level 字段）
    _review_apply_stats.json      分档统计（供报告「执行摘要」引用）

> ⚠️ 复核 JSON 只要求含 `seq` 与 `verdict`；`new_level` 在 `verdict=降级` 时必填。
> 本脚本**不删除条目**（`verdict=撤销` 只改 tier，条目仍在 JSON 里，供留档与统计）。
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# 类型粗类：把同义词归到一组，用于**重复登记**识别（同位置 + 同粗类 = 同一问题被多路报出）
# 顺序敏感：先匹配到的组胜出（如「原文缺陷」须先于「缺陷」类兜底）。
_TYPE_ORDER = [
    ("引用基础", ("引用基础",)),
    ("原文类", ("原文矛盾", "原文缺陷", "原文结构缺陷", "原文笔误", "原文疑似")),
    ("内容错", ("错译", "漏译", "误译", "否定颠倒", "编号错误", "附图标记", "数值", "修饰")),
    ("术语", ("术语", "所述一致性")),
    ("语体", ("中文语体", "句式欧化", "指代不明", "擅自添加")),
    ("格式", ("格式", "标点", "笔误", "排版")),
    ("其他", ("其他",)),
]

TIER_MUST = "必须改"
TIER_SUGGEST = "建议改"
TIER_ORIGINAL = "原文待确认"
TIER_SINGLE_KEEP = "单源·复核维持"
TIER_SINGLE_DOWN = "单源·复核降级"
TIER_SINGLE_DROP = "单源·建议不改"
TIER_WITHDRAWN = "不成立（复核撤销）"
RELATION_TYPES = {'限定强度偏差', '集合性质偏差', '管辖范围偏差', '量化框架偏差', '专业义项偏差'}

TIER_DROP = "不展示"
TIER_C = "C级规范"
TIER_MONO = "单语提示"


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def coarse_type(t):
    t = str(t or "")
    for name, keys in _TYPE_ORDER:
        if any(k in t for k in keys):
            return name
    return "其他"


def disc_of(issue):
    d = issue.get("discovered_by")
    if isinstance(d, list):
        return [str(x) for x in d if str(x).strip()]
    if isinstance(d, str):
        return [d] if d.strip() else []
    return []


def route_class(issue):
    """与 route_weight.py 同一口径：A1/A2 参与或 C 单独发现 → main；仅 M → mono_hint"""
    disc = disc_of(issue)
    if any(x.startswith(("A1", "A2")) for x in disc):
        return "main"
    if any(x.startswith("C") for x in disc):
        return "main"
    if disc and all(x.startswith("M") for x in disc):
        return "mono_hint"
    return "main"


def build_review_map(index, review_paths):
    """按 _verify_index.json 的 issue_id 回填（不看 seq，避免序号漂移）"""
    m = {}
    for pack, path in review_paths.items():
        ids = index.get(f"bundle_{pack}")
        if ids is None:
            print(f"  ⚠️ 索引里没有 bundle_{pack}，跳过 --review {pack}")
            continue
        revs = load_json(path)
        if isinstance(revs, dict):
            revs = revs.get("reviews") or revs.get("items") or []
        revs = [r for r in revs if isinstance(r, dict) and r.get("seq") is not None
                and str(r.get("seq")).isdigit()]
        revs.sort(key=lambda r: int(r["seq"]))
        if len(revs) != len(ids):
            print(f"  ⚠️ bundle_{pack}: 索引 {len(ids)} 条 / 复核 {len(revs)} 条，按位置对齐")
        for i, iid in enumerate(ids):
            if i < len(revs):
                m[iid] = dict(revs[i], review_pack=pack)
    return m


def main():
    ap = argparse.ArgumentParser(description="单源复核结论回填 + 交付分档")
    ap.add_argument("--issues", required=True, help="_final_issues_all.json")
    ap.add_argument("--index", required=True, help="_verify_index.json")
    ap.add_argument("--review", action="append", default=[],
                    help="包名=复核json，可多次（如 --review B=_review_B.json）")
    ap.add_argument("--patch", default=None,
                    help="可选：人工裁决补丁 JSON（list of {id, set:{...}, note}），在分档前应用。"
                         "用于处理脚本无法判定的事项，例如「B 第二趟判为原文缺陷、但独立复核指出"
                         "偏差落在译文侧」或「★[译文无对应段] 系对齐产物、实为假阳性」")
    ap.add_argument("--require-all-reviews", action="store_true",
                    help="送审包有任何一个未提交复核结果时退出码 2（v4.0.7）")
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()

    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    data = load_json(args.issues)
    issues = data["issues"] if isinstance(data, dict) else data
    index = load_json(args.index)
    review_paths = dict(r.split("=", 1) for r in args.review)
    rmap = build_review_map(index, review_paths)

    # ── 0) 应用人工裁决补丁（在去重与分档之前）
    # ── 包级漏复核检测（v4.0.7）
    # 动因：2026-11-19 案号 233078 复跑时漏送 bundle_B（16 条含全部关系类条目），
    # 这些条目因无 verdict 一路落到默认档「C级规范」——**降级而非报错**，
    # 交付件表面上正常，最要紧的一类问题却被压到最低档。属静默失效。
    missing_packs = [k for k in index if k.startswith('bundle_')
                     and k.replace('bundle_', '') not in review_paths and index.get(k)]
    if missing_packs:
        n_aff = sum(len(index[k]) for k in missing_packs)
        print(f'  ⚠️ 有 {len(missing_packs)} 个送审包未提交复核：'
              f'{", ".join(f"{k}({len(index[k])}条)" for k in missing_packs)}')
        print(f'     → 这 {n_aff} 条将无 verdict，按既定逻辑落到默认档（多为 C 级规范），'
              f'不是「复核后维持」，交付前须补送或显式接受')
        if args.require_all_reviews:
            print('[FAIL] --require-all-reviews：复核包不全，退出码 2', file=sys.stderr)
            sys.exit(2)

    patches = load_json(args.patch) if args.patch else []
    by_id = {i.get("id"): i for i in issues}
    n_patch = 0
    for p in patches:
        tgt = by_id.get(p.get("id"))
        if not tgt:
            print(f"  ⚠️ 补丁 id={p.get('id')} 在 issues 中不存在，跳过")
            continue
        for k, v in (p.get("set") or {}).items():
            tgt[k] = v
        if p.get("note"):
            tgt["patch_note"] = p["note"]
        n_patch += 1
    if n_patch:
        print(f"  人工裁决补丁：{n_patch} 条")

    # ── 1) 标记重复登记（同 scope + 同位置 + 同类型粗类）
    #    主条选取：优先「独立来源多的」（多路确认 > 单源）→ 再「描述更长的」（信息更全）
    groups = {}
    for i in issues:
        key = (i.get("scope"), i.get("location"), coarse_type(i.get("type")))
        groups.setdefault(key, []).append(i)

    def _score(i):
        return (len(disc_of(i)), len(str(i.get("description") or "")))

    for key, members in groups.items():
        if len(members) < 2:
            continue
        primary = max(members, key=_score)
        for i in members:
            if i is not primary:
                i["dup_of"] = primary.get("id")

    # ── 2) 回填复核结论 + 计算有效级别与分档
    stats = Counter()
    for i in issues:
        iid = i.get("id")
        i["level_original"] = i.get("level")
        i["single_source"] = len(disc_of(i)) == 1
        i["route_class"] = route_class(i)
        i["type_coarse"] = coarse_type(i.get("type"))

        r = rmap.get(iid)
        if r:
            i["review_pack"] = r.get("review_pack")
            i["review_verdict"] = r.get("verdict")
            i["review_new_level"] = r.get("new_level")
            i["review_reason"] = r.get("reason")
            i["review_min_fix"] = r.get("min_fix")
            i["review_quote_check"] = r.get("quote_check")
            i["review_src_check"] = r.get("src_check")
            if r.get("scope_risk"):
                i["review_scope_risk"] = r["scope_risk"]
            if r.get("source_correct"):
                i["review_source_correct"] = r["source_correct"]

        verdict = i.get("review_verdict")
        orig_lv = i.get("level")
        eff = orig_lv
        if verdict == "降级" and i.get("review_new_level") and i["review_new_level"] != "—":
            eff = i["review_new_level"]
        elif verdict == "维持" and i.get("review_new_level") in ("A", "B", "C"):
            eff = i["review_new_level"]
        i["level"] = eff  # 交付分类以复核后级别为准

        # ── 分档
        is_mono = i["route_class"] == "mono_hint"
        if verdict == "撤销":
            # v4.0.6：关系类（强度/集合/管辖/量化/义项）不得因「只是语气/风格」整条消失。
            # 这类错误在中文里往往比原文更通顺，撤销门槛比一般体例项低得多；
            # 事实是本案 233078 两轮 skill 都因此整类零命中。故撤销后仍降为 C 级留档。
            if str(i.get('type') or '') in RELATION_TYPES:
                tier = TIER_SINGLE_DOWN
                i['level'] = 'C'
                i['relation_overridden'] = True
                i['review_verdict'] = '撤销→降级留档'
            else:
                tier = TIER_DROP if is_mono else (
                    TIER_SINGLE_DROP if i["single_source"] else TIER_WITHDRAWN)
        elif is_mono:
            tier = TIER_MONO
        elif i.get("source") == "original":
            tier = TIER_ORIGINAL
        elif verdict == "降级":
            tier = TIER_SINGLE_DOWN
        elif i["single_source"] and verdict == "维持" and eff in ("A", "B"):
            tier = TIER_SINGLE_KEEP
        elif not i["single_source"] and eff == "A":
            tier = TIER_MUST
        elif not i["single_source"] and eff == "B":
            tier = TIER_SUGGEST
        else:
            tier = TIER_C
        i["tier"] = tier

        # ── 供 HTML 渲染用的 4 档映射（模板只认 A/B/C/orig）；不可执行的档位留空 = 不进 HTML
        if tier == TIER_MUST:
            i["tier_html"] = "A"
        elif tier == TIER_SUGGEST:
            i["tier_html"] = "B"
        elif tier in (TIER_SINGLE_KEEP,):
            i["tier_html"] = eff if eff in ("A", "B") else "C"
        elif tier == TIER_SINGLE_DOWN:
            i["tier_html"] = "C"
        elif tier == TIER_C:
            i["tier_html"] = "C"
        elif tier == TIER_ORIGINAL:
            i["tier_html"] = "orig"
        else:
            i["tier_html"] = ""

        # ── 字段别名归一：SKILL.md 规定的字段名是 `paragraph`/`claim_no`，
        #    但实测 agent 输出常用 `para_no`。这里两种都写，保证下游 skill 脚本
        #    （build_review_data.py / merge_issues.py 等按 `paragraph` 读取）不需要改。
        if i.get("paragraph") is None and i.get("para_no") is not None:
            i["paragraph"] = i["para_no"]
        if i.get("issue_id") is None and i.get("id") is not None:
            i["issue_id"] = i["id"]
        # 分档标签并入描述首部，使 HTML 卡片自带「单源·维持／降级」口径
        # （模板只认 A/B/C/orig 四档，单源与多路的区别只能靠文案承载）
        _tag = {TIER_SINGLE_KEEP: "[单源·维持]",
                TIER_SINGLE_DOWN: "[单源·降级]",
                TIER_SINGLE_DROP: "[单源·复核撤销]",
                TIER_WITHDRAWN: "[复核撤销·不成立]",
                TIER_ORIGINAL: "[原文疑似有误]",
                TIER_MUST: "[多路确认]",
                TIER_SUGGEST: "[多路确认]"}.get(i["tier"])
        if _tag and not str(i.get("description", "")).startswith("["):
            i["description"] = _tag + str(i.get("description") or "")

        # ── 统计（重复条目单独计，不算入分档计数）
        if i.get("dup_of"):
            stats["重复登记(dup)"] += 1
        else:
            stats[i["tier"]] += 1

    # ── 3) 汇总
    single = [i for i in issues if i["single_source"]]
    verdicts = Counter(i.get("review_verdict") for i in single)
    summary = {
        "total_issues": len(issues),
        "multi_source": len(issues) - len(single),
        "single_source": len(single),
        "single_reviewed": sum(1 for i in single if i.get("review_verdict")),
        "single_unreviewed": sum(1 for i in single if not i.get("review_verdict")),
        "single_verdicts": {k: v for k, v in verdicts.items() if k},
        "tier_counts": {k: v for k, v in stats.items()},
        "by_level_after": dict(Counter(i["level"] for i in issues if not i.get("dup_of"))),
        "by_level_before": dict(Counter(i["level_original"] for i in issues if not i.get("dup_of"))),
        "dup_of_pairs": {i["id"]: i["dup_of"] for i in issues if i.get("dup_of")},
        "review_packs_loaded": {p: len(v) for p, v in index.items() if p.replace("bundle_", "") in review_paths},
    }

    (out / "_final_issues_reviewed.json").write_text(
        json.dumps({"issues": issues,
                    "stats": (data.get("stats") if isinstance(data, dict) else None),
                    "review_summary": summary},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "_review_apply_stats.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"回填完成：单源 {len(single)} 条，其中已复核 {summary['single_reviewed']} / "
          f"未复核 {summary['single_unreviewed']}")
    print(f"  单源复核结论：{summary['single_verdicts']}")
    print(f"  重复登记 {stats['重复登记(dup)']} 条 → 去重后正条 "
          f"{len(issues) - stats['重复登记(dup)']} 条")
    print("  分档：")
    for t in (TIER_MUST, TIER_SUGGEST, TIER_ORIGINAL, TIER_SINGLE_KEEP,
              TIER_SINGLE_DOWN, TIER_SINGLE_DROP, TIER_WITHDRAWN, TIER_MONO,
              TIER_DROP, TIER_C):
        if stats.get(t):
            print(f"    {t}: {stats[t]}")
    print(f"  级别（去重后）：{summary['by_level_before']} → {summary['by_level_after']}")
    print("已写出：_final_issues_reviewed.json / _review_apply_stats.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())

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

> ⚠️ 复核 JSON 只要求含 `seq`、`verdict`（成立／不成立）与 `reason`。
> v4.3.6 起**复核员不再评级别**：级别不参与排序，真实性问题由 B 阶段0 引文核验、
> B2 回原文核证与 C 抽样复现负责。历史数据里的「降级」按「成立」处理；`new_level` 仅为兼容保留。
> 本脚本**不删除条目**（`verdict=撤销` 只改 tier，条目仍在 JSON 里，供留档与统计）。
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from route_weight import base_route, GRAMMAR_RE  # noqa: E402  路名归一（唯一实现）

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
# v4.6.5：A1 七维的类型名不固定（「限定强度与情态」「施受与主语」「边界与单位」…），按关键词认
RELATION_KEYS = ('限定强度', '情态', '集合性质', '列举项数', '管辖范围', '量化框架', '专业义项',
                 '施受', '边界与单位')


# v4.6.5：「同一原文前后译法不一致」类。B 单条复核只看得到本段，常以「每种写法都合规范」撤销，
# 但用户要求这类一律留档（234572：【0056】具体而言/具体来说/具体地 三种并存被撤销）。
CONSIST_TYPES = ('术语不一致', '用语不统一', '译法不一致', '体例不一致', '表述不统一')
CONSIST_KEYS = ('混用', '不统一', '未统一', '不一致', '前后不一', '并存', '两种写法', '多种写法', '种写法')


def is_consistency_item(i):
    t = str(i.get('type') or '') + '|' + str(i.get('type_agent') or '')
    return any(k in t for k in CONSIST_TYPES) or any(k in str(i.get('description') or '') for k in CONSIST_KEYS)


def is_relation_type(t):
    t = str(t or '')
    return t in RELATION_TYPES or any(k in t for k in RELATION_KEYS)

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
        # v4.6.3：与 route_weight.py 同口径——只读中文即可确证的病句进正文
        if GRAMMAR_RE.search(str(issue.get("type") or "")):
            return "main"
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
        # v4.2.7：必须按 seq 定位，不能「排序后按下标 zip」。复核员漏一条或跳号时，
        # 其后所有结论整体错位一格，A 级被标「撤销」、C 级被标「维持」，比漏复核更难发现。
        if len(revs) != len(ids):
            print(f"[FAIL] bundle_{pack}: 索引 {len(ids)} 条 / 复核 {len(revs)} 条，"
                  f"数量不符不得按位置对齐", file=sys.stderr)
            sys.exit(2)
        _seen = set()
        for r in revs:
            k = int(r["seq"]) - 1
            if not (0 <= k < len(ids)) or k in _seen:
                print(f"[FAIL] bundle_{pack}: seq={r['seq']} 越界或重复", file=sys.stderr)
                sys.exit(2)
            _seen.add(k)
            m[ids[k]] = dict(r, review_pack=pack)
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
    ap.add_argument("--rejected-items", default=None,
                    help="v4.2.3：驳回复核条目表（默认取 index 同目录的 "
                         "_rejected_review_items.json）。复核『成立』者恢复为交付条目")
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

    # ── 0.5) 驳回复核：把复核员推翻的驳回恢复成交付条目（v4.2.3）
    # 背景：B 的驳回是终审，被驳条目不进单源复核、也不在 C 抽样池里。
    # 现在它们可以进独立复核（flag --include-rejected）：复核『成立』= 驳回错误，
    # 条目必须回到清单；『撤销』= 驳回正确，只记 `rejection_confirmed` 留痕。
    restored, confirmed = [], []
    if "bundle_rejected" in index:
        rp = Path(args.rejected_items) if args.rejected_items else \
            Path(args.index).resolve().parent / "_rejected_review_items.json"
        if rp.exists():
            items = {it["id"]: it for it in json.loads(rp.read_text(encoding="utf-8"))}
            for rid in index["bundle_rejected"]:
                it = items.get(rid) or {}
                r = rmap.get(rid) or {}
                v = str(r.get("verdict") or "").strip()
                if v in ("成立", "确认成立"):
                    lv = str(r.get("new_level") or "B").strip().upper()
                    lv = lv if lv in ("A", "B", "C") else "B"
                    issues.append({
                        "id": rid,
                        "scope": it.get("scope") or "spec",
                        "paragraph": (int(str(it["loc"]).strip("【】"))
                                      if str(it.get("loc", "")).startswith("【") else None),
                        "claim_no": (int(m2.group(1))
                                     if (m2 := re.search(r"权\s*(\d{1,3})", str(it.get("loc", ""))))
                                     else None),
                        "type": r.get("type") or it.get("type") or "（驳回复核推翻）",
                        "level": lv,
                        "source": ("original" if str(r.get("source_correct") or "").lower()
                                   in ("true", "1", "yes") else "translation"),
                        "description": (f"【驳回复核·推翻】{r.get('reason') or ''} "
                                        f"｜原驳回类型：{it.get('type')}").strip(),
                        "suggestion": r.get("min_fix") or "",
                        "discovered_by": ["R-rejected"],
                        "restored_from_rejection": True,
                        "rejection_kind": it.get("type"),
                    })
                    restored.append(rid)
                elif v in ("撤销", "驳回", "不成立"):
                    confirmed.append(rid)
            # 全撤销时也必须打印——否则看起来像「没跑」（2026-11-22 三案实测暴露）
            if restored or confirmed:
                print(f"  驳回复核：{len(restored)} 条被推翻 → 恢复进清单；"
                      f"{len(confirmed)} 条确认驳回")
            if confirmed:
                (out / "_rejection_confirmed.json").write_text(
                    json.dumps({"confirmed": confirmed}, ensure_ascii=False, indent=1),
                    encoding="utf-8")
        else:
            print(f"  ⚠️ 索引含 bundle_rejected，但找不到 {rp.name}——跳过驳回恢复")

    # ── 1) 标记重复登记（同 scope + 同位置 + 同类型粗类）
    #    主条选取：优先「独立来源多的」（多路确认 > 单源）→ 再「描述更长的」（信息更全）
    # v4.2.5：键必须用「归一后的位置」。旧版取 i["location"]，而 agent 产物普遍只有
    # paragraph/claim_no/para_no、没有 location → 同 scope 同粗类的**所有条目**落进一组，
    # 除主条外全被打上 dup_of，从正文与统计里消失（233853 类案卷必现）。
    def _loc_key(i):
        for k in ("claim_no", "paragraph", "para_no", "location", "para"):
            v = i.get(k)
            if v not in (None, ""):
                return str(v)
        return "?"

    groups = {}
    for i in issues:
        key = (i.get("scope"), _loc_key(i), coarse_type(i.get("type")))
        groups.setdefault(key, []).append(i)

    def _score(i):
        return (len(disc_of(i)), len(str(i.get("description") or "")))

    for _key, members in groups.items():
        if len(members) < 2:
            continue
        primary = max(members, key=_score)
        for i in members:
            if i is not primary:
                i["dup_of"] = primary.get("id")

    # ── 2) 回填复核结论 + 计算有效级别与分档
    stats = Counter()
    invalid_new_level = []
    for i in issues:
        iid = i.get("id")
        i["level_original"] = i.get("level")
        # v4.2.2：按独立路计（A1-pair + A1-cross 同属 A1，不算两路）
        i["single_source"] = len({base_route(x) for x in disc_of(i)}) == 1
        i["route_class"] = route_class(i)
        i["type_coarse"] = coarse_type(i.get("type"))

        r = rmap.get(f"{i.get('scope')}:{iid}") or rmap.get(iid)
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
        # v4.0.14：new_level 必须是 A/B/C/orig 之一。复核员会写 "D"（表「降级」）
        # 等非法值，旧版照单全收 → 最终清单出现 level="D"，前端徽章与分档全部错位。
        _nl = str(i.get("review_new_level") or "").strip().upper()
        if _nl and _nl not in ("A", "B", "C", "ORIG", "—", "-", ""):
            i["review_new_level_invalid"] = _nl
            invalid_new_level.append((i.get("id"), _nl))
            _nl = "C"
        i["review_new_level"] = _nl if _nl else i.get("review_new_level")

        if verdict == "降级" and i.get("review_new_level") and i["review_new_level"] not in ("—", "-", ""):
            eff = i["review_new_level"]
        elif verdict == "维持" and i.get("review_new_level") in ("A", "B", "C"):
            eff = i["review_new_level"]
        i["level"] = eff  # 交付分类以复核后级别为准

        # 前后不一致类：B 已驳回的，复核再判成立也不恢复（234989 两次运行 B 对同一组少数写法结论不同）
        if is_consistency_item(i) and "驳回" in (str(i.get("b_verdict") or ""), str(i.get("verdict") or "")):
            verdict = "撤销"

        # ── 分档
        is_mono = i["route_class"] == "mono_hint"
        _v_norm = str(verdict or "").strip()
        if _v_norm in ("撤销", "不成立", "驳回") or _v_norm.startswith(("不成立", "建议不改")):
            verdict = "撤销"
        if verdict == "撤销":
            # v4.0.6：关系类（强度/集合/管辖/量化/义项）不得因「只是语气/风格」整条消失。
            # 这类错误在中文里往往比原文更通顺，撤销门槛比一般体例项低得多；
            # 事实是本案 233078 两轮 skill 都因此整类零命中。故撤销后仍降为 C 级留档。
            if is_relation_type(i.get('type')):
                tier = TIER_SINGLE_DOWN
                i['level'] = 'C'
                i['relation_overridden'] = True
                i['review_verdict'] = '撤销→降级留档'
            elif is_consistency_item(i):
                # 2026-12-02：前后不一致被驳回/撤销 → 进「已被否定」栏（archive），不再降级留在低影响。
                tier = TIER_WITHDRAWN
                i["display"] = "archive"
                i["review_verdict"] = "撤销·前后不一致（留档）"
            else:
                tier = TIER_DROP if is_mono else (
                    TIER_SINGLE_DROP if i["single_source"] else TIER_WITHDRAWN)
        elif is_mono and not i.get("b_review"):
            # 2026-12-02：统一 B 已逐条回原文核证过的仅 M 条目，按 B 结论分档，不再降为单语提示
            tier = TIER_MONO
        elif i.get("source") == "original":
            tier = TIER_ORIGINAL
        elif verdict == "降级":
            # v4.2.5：缺 single_source 判断 → 多路确认的条目被标「[单源·降级]」，
            # 报告谎称「只有一个 agent 发现」。多路降级归 TIER_MUST 之外的通用 C 档。
            tier = TIER_SINGLE_DOWN if i["single_source"] else TIER_C
        # v4.2.3：驳回复核用「成立」而非「维持」——两者语义相同（问题成立、级别恰当），
        # 旧写法只认「维持」，被推翻恢复的条目会被误落到 C 级规范
        elif i["single_source"] and verdict in ("维持", "成立") and eff in ("A", "B"):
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
        # v4.6.8：分档标签不再拼进描述（用户看不懂「单源·维持」这类内部口径），只留在 tier 字段
        if _tag:
            i["tier_tag"] = _tag

        # ── 统计（重复条目单独计，不算入分档计数）
        # v4.0.8：复核撤销的条目不得保留原级别。
        # 旧行为：tier 改「单源·复核撤销」但 level 仍是 A/B，报告出现
        # 「A 级 · [单源·复核撤销]」这种自相矛盾的徽章（2026-11-20 报告实证）。
        # v4.0.8：复核结论结构化标位，供展示层过滤。
        # 旧版只把「[单源·复核撤销]」写进描述文本，展示层无法识别 →
        # 已判「不成立/建议不改」的条目照旧混在正文里，成为纯噪声（2026-11-20 三份报告实证）。
        # display：main=进正文；archive=留档；hidden=完全不展示
        _disp = {
            TIER_SINGLE_KEEP: ("维持", "main"),
            TIER_SINGLE_DOWN: ("降级", "main"),
            TIER_SINGLE_DROP: ("建议不改", "archive"),   # 单源且复核认为不构成缺陷
            TIER_WITHDRAWN: ("撤销", "archive"),         # 被判不成立 → 进「已被否定」栏留档（2026-12-02 起不再隐藏）
            TIER_DROP: ("撤销", "hidden"),               # 仅 M 路且复核撤销 → 完全不展示
            TIER_MONO: ("单语提示", "hidden"),           # 单语提示未过统一 B → 默认不展示
        }.get(i.get("tier"))
        if _disp:
            i["review_status"], i["display"] = _disp

        # v4.0.11：段号体系差异不再作为问题上报。
        # 两侧段号是各自排版产物（译文删段/并段必然导致编号不同），把它当缺陷报
        # 只会制造噪声——2026-11-20 报告里 232853 的 4 条「格式规范」全属此类。
        _NUMKEY_STRICT = ('段落编号体系', '未标注段落号', '编号不连续', '段号体系', '段落编号')
        _typ_s = str(i.get('type') or '')
        _desc_s = str(i.get('description') or '')
        _txt = _desc_s + _typ_s
        if (('编号' in _typ_s or '格式' in _typ_s) and (
                ('编号' in _typ_s and any(k in _txt for k in ('段落编号', '段落号', '段号', '未标注', '不连续')))
                or any(k in _desc_s for k in _NUMKEY_STRICT))):
            # v4.2.7：归档必须同时改 tier —— 两份交付件分别读 tier（md）与 tier_html（HTML），
            # 只写 display 时该条目照旧出现在「单源·复核维持」必改清单里，n_main 一并虚高。
            i['display'] = 'archive'
            i['tier'] = TIER_C
            i['tier_html'] = ''
            i['review_status'] = '编号体系差异（不作问题）'

        # 撤销／建议不改的条目不得保留原级别（「A 级 · 复核撤销」是自相矛盾的徽章）
        if i.get("display") in ("hidden", "archive"):
            i["level"] = "C"
            i["error_level"] = "Ⅲ"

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
        # v4.2.3：agent 输出并非都带 id（232925 实测整案无 id）→ 旧写法 KeyError 打断收尾
        "dup_of_pairs": {(i.get("id") or f"loc:{i.get('paragraph') or i.get('claim_no')}"):
                         i["dup_of"] for i in issues if i.get("dup_of")},
        "review_packs_loaded": {p: len(v) for p, v in index.items() if p.replace("bundle_", "") in review_paths},
        # v4.2.3：驳回复核的账（全撤销时也要有数，否则看起来像「没跑」）
        "rejected_reviewed": len(index.get("bundle_rejected") or []),
        "rejected_overturned": len(restored),
        "rejected_confirmed": len(confirmed),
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

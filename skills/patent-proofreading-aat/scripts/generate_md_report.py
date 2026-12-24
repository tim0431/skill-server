#!/usr/bin/env python3
"""md 交付物生成器（完整校对报告 + 修改清单）—— v3.4.6 新增

SKILL.md 的 `format = text` 一节定义了两份 md 产物（`{案号}-full-review.md` /
`{案号}-revisions.md`）的**内容与五栏表格式**，但此前**没有生成脚本**，全靠模型临场
手写——案号 233623 之前的几次交付里，两份 md 的计数与 `_final_issues_all.json` 对不上
（手抄漏项），且「单源·复核维持」等新口径无处安放。

本脚本从 `_final_issues_reviewed.json`（`apply_single_source_review.py` 的产物）出发，
把两份 md 一次生成，**计数与分档直接取自同一份 JSON**，杜绝两处不一致。

## 用法

    python3 scripts/generate_md_report.py \
        --issues workspace/{案号}/_final_issues_reviewed.json \
        --case-no 233623-TOR \
        --stats workspace/{案号}/_review_apply_stats.json \
        --coverage workspace/{案号}/_coverage_verify.json \
        --sample workspace/{案号}/_c_sample.json \
        --cross workspace/{案号}/_cross_consistency.json \
        --route-weight workspace/{案号}/_route_weight.json \
        -o workspace/{案号}
"""
import argparse
import datetime
import json
import re
from collections import Counter
from pathlib import Path

import pattern_merge

# 分档顺序与标题
TIERS = [
    ("必须改", "必须改（A 级 · 多路确认）", "确属内容错、且有两路以上独立发现互相印证。"),
    ("建议改", "建议改（B 级 · 多路确认）", "问题成立、影响清楚，有两路以上独立发现。"),
    ("单源·复核维持", "单源 · 独立复核维持", "**只有一个 agent 发现**，独立复核员维持原判。这些同样要改，只是缺少第二路佐证。"),
    ("单源·复核降级", "单源 · 独立复核降级", "只有一个 agent 发现，独立复核认为级别偏高或性质标错，已下调。"),
    ("原文待确认", "原文待确认（不改译文）", "问题落在**原文（本案为中文原稿）**侧：原文自身存在笔误、矛盾或引用缺陷，译文系忠实照译。**不建议单方改动译文**，应向客户/原稿方确认后统一处理。"),
    ("C级规范", "C 级规范性问题", "格式、标点、术语统一等，不影响技术方案与保护范围，可随其他修改一并处理。"),
    ("单源·建议不改", "复核判「建议不改」（留档）", "独立复核认为不构成译文缺陷，**无需动作**，仅留档备查。"),
    ("不成立（复核撤销）", "复核判「不成立」（留档）", "经回原文核证为假阳性，**无需动作**，仅留档备查。"),
    ("单语提示", "附录 · 单语提示（默认不展示）", "仅单语路（只读中文）发现，无原文佐证，属提示级；默认不进正文，需要时在 HTML 加 `?mono=1` 查看。"),
    ("不展示", "不展示（复核判建议不改）", "仅单语路发现且复核判建议不改，**默认完全不展示**。"),
]


def cn_num(n):
    """1 → 一 … 20 → 二十（md 章节序号用）"""
    d = "零一二三四五六七八九"
    if n <= 10:
        return d[n] if n < 10 else "十"
    if n < 20:
        return "十" + d[n - 10]
    return "二十"


def load_json(p):
    return json.loads(Path(p).read_text(encoding="utf-8")) if p and Path(p).exists() else None


def clean_desc(s):
    """去掉追踪标记（交叉仲裁括注、回原文核证括注、单源标签、复核员内部序号），留下问题本体。"""
    s = str(s or "").strip()
    s = re.sub(r"^\[[^\]]{1,12}\]\s*", "", s)          # 分档标签
    s = re.sub(r"［交叉仲裁：[^］]*］", "", s)           # 交叉仲裁括注
    s = re.sub(r"【回原文核证[^】]*】", "", s)           # 回原文核证标记
    s = re.sub(r"【回原文核证】", "", s)
    # 复核员的口径是送审包内的 seq 编号，对代理人无意义，全部剥掉
    s = re.sub(r"（与\s*seq\s*\d+[^）]*）", "", s)
    s = re.sub(r"（(?:与\s*)?seq\s*\d+[^）]*）", "", s)
    s = re.sub(r"与\s*seq\s*\d+\s*同一处[：:，,]?", "", s)
    s = re.sub(r"(?:本条)?与\s*seq\s*\d+[^。]*。", "", s)
    s = re.sub(r"seq\s*\d+\s*", "", s)
    s = re.sub(r"〔独立复核：([^〕]*?)·[A-Za-z]* ?包〕", r"〔独立复核：\1〕", s)
    s = s.replace("。。", "。").replace("．。", "。").replace(" ，", "，")
    s = re.sub(r"^\s*[，。；、]\s*", "", s)
    return s.strip()


def esc(s):
    """md 表格单元格：去换行、转义竖线"""
    return str(s or "").replace("\n", " ").replace("|", "｜").strip()


def cell(s, limit=180):
    s = esc(s)
    return s if len(s) <= limit else s[:limit] + "…"


def reason_cell(it):
    lv = it.get("level")
    orig = it.get("level_original")
    tier = it.get("tier")
    parts = []
    if orig and lv and orig != lv:
        parts.append(f"{lv}级（原判 {orig} 级 → 复核降为 {lv} 级）")
    else:
        parts.append(f"{lv}级")
    r = clean_desc(it.get("review_reason") or it.get("description"))
    head = f"**{'·'.join(parts)}·{it.get('type') or '—'}**："
    tail = ""
    if it.get("review_verdict"):
        tail = f"〔独立复核：{it['review_verdict']}"
        if it.get("review_verdict") in ("维持", "降级") and it.get("review_pack"):
            tail += f"·{it['review_pack']} 包"
        tail += "〕"
    return head + esc(r) + tail


def fix_cell(it):
    if it.get("tier") == "原文待确认" or it.get("source") == "original":
        return "（不改译文）"
    return esc(clean_desc(it.get("review_min_fix") or it.get("suggestion") or "（见修改原因）"))


def rows_table(items):
    out = ["| 位置 | 原文 | 译文 | 修改后译文 | 修改原因 |",
           "|------|------|------|-----------|---------|"]
    for it in items:
        out.append("| {} | {} | {} | {} | {} |".format(
            esc(it.get("location")),
            cell(it.get("src_text")) or "（—）",
            cell(it.get("trans_text")) or "（—）",
            cell(fix_cell(it), 220),
            cell(reason_cell(it), 320),
        ))
    return out


def main():
    ap = argparse.ArgumentParser(description="md 交付物生成器（full-review + revisions）")
    ap.add_argument("--issues", required=True, help="_final_issues_reviewed.json")
    ap.add_argument("--case-no", required=True)
    ap.add_argument("--stats", default=None, help="_review_apply_stats.json")
    ap.add_argument("--coverage", default=None, help="_coverage_verify.json")
    ap.add_argument("--sample", default=None, help="_c_sample.json")
    ap.add_argument("--cross", default=None, help="_cross_consistency.json")
    ap.add_argument("--route-weight", dest="route_weight", default=None, help="_route_weight.json")
    ap.add_argument("--mode", default="full", choices=["full", "fast", "oa"],
                    help="校对模式（影响「几路 agent」的表述，不再写死六路）")
    ap.add_argument("--src-verify", dest="src_verify", default=None,
                    help="_src_verify.json（用于统计真实性驳回条数；缺省则显示「—」）")
    ap.add_argument("--c-issues", dest="c_issues", nargs="*", default=None,
                    help="agentC_*_issues.json（用于统计抽样新发现数与漏检密度）")
    ap.add_argument("--ranking", default=None,
                    help="rank_issues.py 的 _ranking.json：插入「分栏概览」，"
                         "并把每条正文的所属栏写进清单（口径以影响×确信度为准）")
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()

    out = Path(args.output_dir)
    # v4.2.4：输出目录不存在时旧版直接 FileNotFoundError（实测 -o 指向新目录即崩）
    out.mkdir(parents=True, exist_ok=True)
    data = load_json(args.issues)
    issues = data["issues"] if isinstance(data, dict) else data
    issues = pattern_merge.apply(issues, ws=Path(args.issues).resolve().parent)  # v4.6.4
    stats = (data.get("review_summary") if isinstance(data, dict) else None) or load_json(args.stats) or {}

    # 正条（排除重复登记）
    primary = [i for i in issues if not i.get("dup_of")]
    dup = [i for i in issues if i.get("dup_of")]
    by_tier = {t: [i for i in primary if i.get("tier") == t] for t, _, _ in TIERS}
    by_tier = {t: sorted(v, key=lambda x: (str(x.get("scope")), str(x.get("location"))))
               for t, v in by_tier.items()}
    # 位置排序用「说明书在前、权项在后」+ 位置号
    def _key(it):
        loc = str(it.get("location") or "")
        m = re.search(r"(\d+)", loc)
        return (0, int(m.group(1))) if (it.get("scope") != "claims" and m) else (1, loc)
    for t in by_tier:
        by_tier[t] = sorted(by_tier[t], key=_key)

    main_tiers = ["必须改", "建议改", "单源·复核维持", "单源·复核降级", "原文待确认", "C级规范"]
    n_main = sum(len(by_tier[t]) for t in main_tiers)
    front = n_main - len(by_tier["原文待确认"])          # 需改译文的条数

    today = datetime.date.today().isoformat()

    # ── v4.2.4：报告数字必须来自产物，不得写死 ──────────────────────
    # 旧版把「驳回 0 条」「新发现 0 处」「六路」直接写进模板：即使真实驳回了 13 条，
    # 报告仍写 0 —— 这是交付件里的假数字，比缺数字更坏。
    _mode_label = {"full": "完整模式（六路 agent + B 交叉仲裁 + 独立复核）",
                   "fast": "快速模式（两路 A2 + 独立复核）",
                   "oa": "OA 模式（中→日/英，含引用核查）"}[args.mode]
    _routes = {"full": "六路", "fast": "两路", "oa": "OA 两路"}[args.mode]

    def _load_json(pth):
        try:
            return json.loads(Path(pth).read_text(encoding="utf-8"))
        except Exception:
            return None

    _sv = _load_json(args.src_verify) if args.src_verify else None
    if _sv:
        _rej_src = len(_sv.get("rejected_issues") or [])
        _rej_tr = len(_sv.get("rejected_trans_issues") or [])
        rej_line = (f"- 真实性核销（src_text / trans_text 逐字校验）：**驳回 {_rej_src + _rej_tr} 条**"
                    f"（src {_rej_src} / trans {_rej_tr}）")
    else:
        rej_line = "- 真实性核销：—（未提供 `_src_verify.json`，本轮数字不可得）"

    _c_new = None
    _dens = None
    if args.c_issues:
        _c_new = 0
        for fp in args.c_issues:
            d = _load_json(fp) or {}
            for it in (d.get("issues") or []):
                if any(str(x).startswith("C") for x in (it.get("discovered_by") or [])):
                    _c_new += 1
    _sampled = ((_load_json(args.sample) or {}).get("stats") or {}).get("total_sampled") if args.sample else None
    if _c_new is not None and isinstance(_sampled, int) and _sampled > 0:
        _dens = _c_new / _sampled
        c_line = (f"- C 抽样审计：抽样 {_sampled} 段，新发现 **{_c_new} 处**，"
                  f"漏检密度 {_dens:.2f}" + ("（>0.5，建议定向重扫）" if _dens > 0.5 else ""))
    elif _c_new is not None:
        c_line = f"- C 抽样审计：新发现 **{_c_new} 处**（未提供抽样段数，密度不可算）"
    else:
        c_line = "- C 抽样审计：—（未提供 `agentC_*_issues.json`，本轮数字不可得）"

    # ══════════════════════ 修改清单 ══════════════════════
    rev = [f"# {args.case_no} 修改清单", "",
           f"生成日期：{today}　|　校对模式：{_mode_label}", "",
           "> **口径**：本轮" + _routes + "共报 **{} 条** → 去重后 **{} 条**；"
           "正文 **{} 条**（其中需改译文 **{} 条**、原文待确认 **{} 条**）／"
           "附录·单语提示 {} 条（默认不展示）／不展示 {} 条。".format(
               stats.get("total_issues", len(issues)), len(primary), n_main, front,
               len(by_tier["原文待确认"]), len(by_tier["单语提示"]), len(by_tier["不展示"])),
           "> 交付分类以**独立复核后级别**为准，原判级别在「修改原因」列注明。"
           "标注「单源」的条目只有一路 agent 发现，已由独立复核员复核。", "",
           "---", ""]

    for idx, (tier, title, blurb) in enumerate(TIERS, 1):
        items = by_tier[tier]
        if not items:
            continue
        if tier in ("单语提示", "不展示", "单源·建议不改", "不成立（复核撤销）"):
            continue  # 附录/不展示/留档档只在报告里统计与留档，不进修改清单主表
        num = cn_num(idx)
        rev += [f"## {num}、{title}　（{len(items)} 条）", "",
                blurb, ""]
        rev += rows_table(items)
        rev += [""]

    # v4.6.3：中文体例统一建议
    try:
        from detect_parallel_variants import load_style_items
        style = load_style_items(Path(args.issues).resolve().parent)
    except Exception:
        style = []
    if style:
        rev += ["---", "", f"## 中文体例统一建议（{len(style)} 组 · 不改也合法）", "",
                "以下均为同一日文原文（同源）在中文侧出现两种以上写法。不影响保护范围、不改也合法；"
                "但同一份文件内并用两种写法会影响观感，建议按下表统一。", "",
                "| # | 位置 | 现状 | 建议统一为 | 说明 |", "|---|------|------|-----------|------|"]
        for k, si in enumerate(style, 1):
            rev.append("| {} | {} | {} | {} | {} |".format(
                k, esc("、".join(si["positions"])), esc(" ／ ".join(si["current"])),
                esc(si.get("unify_to")), cell(si.get("reason"), 160)))
        rev += [""]

    # 留档档
    arch = by_tier["单源·建议不改"] + by_tier["不成立（复核撤销）"]
    if arch:
        rev += ["---", "", f"## 附：复核判「建议不改／不成立」（{len(arch)} 条，留档备查，无需动作）", "",
                "| 位置 | 原判 | 复核结论 | 理由 |", "|------|------|---------|------|"]
        for it in arch:
            rev.append("| {} | {}级·{} | {} | {} |".format(
                esc(it.get("location")), it.get("level_original"), esc(it.get("type")),
                it.get("review_verdict"), cell(it.get("review_reason"), 200)))
        rev += [""]

    # 单语提示 & 不展示 位置清单
    for tier, label in (("单语提示", "附录 · 单语提示"),
                        ("不展示", "不展示")):
        items = by_tier[tier]
        if not items:
            continue
        locs = "、".join(sorted({str(i.get("location")) for i in items},
                                key=lambda s: (len(s), s)))
        rev += ["---", "", f"## {label}（{len(items)} 条）", "",
                ("仅单语路发现、无原文佐证，属提示级；默认不进正文。需要在 HTML 中"
                 "加 `?mono=1` 查看。" if tier == "单语提示"
                 else "仅单语路发现且复核判「建议不改」，默认完全不展示。"), "",
                f"位置：{locs}", ""]

    (out / f"{args.case_no}-revisions.md").write_text("\n".join(rev), encoding="utf-8")

    # ══════════════════════ 完整校对报告 ══════════════════════
    rw = load_json(args.route_weight) or {}
    cov = load_json(args.coverage) or {}
    smp = load_json(args.sample) or {}
    cross = load_json(args.cross) or {}

    lvl_before = Counter(i.get("level_original") for i in primary)
    lvl_after = Counter(i.get("level") for i in primary)
    sv = stats.get("single_verdicts", {})

    full = [f"# {args.case_no} 完整校对报告", "",
            f"生成日期：{today}　|　校对模式：{_mode_label}",
            "", "---", "",
            "## 一、执行摘要", ""]

    full += [
        "### 1. 展示口径（四个数必须写全）", "",
        f"- 各路 agent 共报 **{stats.get('routes_reported', stats.get('total_issues', len(issues)))} 条**",
        f"- 去重后正条 **{len(primary)} 条**（另有重复登记 {len(dup)} 条已归并，见文末）",
        f"- **正文 {n_main} 条**：需改译文 {front} 条 + 原文待确认 {len(by_tier['原文待确认'])} 条",
        f"- **附录·单语提示 {len(by_tier['单语提示'])} 条**（仅单语路发现、无原文佐证，默认不展示）",
        f"- **不展示 {len(by_tier['不展示'])} 条**（仅单语路发现且复核判建议不改）", "",
        "### 2. 级别分布（复核前 → 复核后）", "",
        "| 级别 | 复核前 | 复核后 |", "|------|:--:|:--:|",
    ]
    for lv in ("A", "B", "C"):
        full.append(f"| {lv} 级 | {lvl_before.get(lv, 0)} | {lvl_after.get(lv, 0)} |")
    full += ["", "### 3. 单源条目与独立复核", "",
             f"- 单源（仅一路 agent 发现）**{stats.get('single_source', 0)} 条**，"
             f"占比 **{round(stats.get('single_source', 0) / max(len(issues), 1) * 100)}%**"
             f"；多路确认 {stats.get('multi_source', 0)} 条",
             f"- 单源复核结论：**维持 {sv.get('成立', sv.get('维持', 0))} / 降级 {sv.get('降级', 0)} / "
             f"撤销 {sv.get('撤销', 0)}**",
             ("- 单源复核送审包（均含日文原文与中文译文全文）："
              + "、".join(f"{k.replace('bundle_', '')} 包 "
                           f"{len(v) if isinstance(v, (list, dict)) else v} 条"
                           for k, v in stats.get("review_packs_loaded", {}).items())
              if stats.get("review_packs_loaded") else "- 送审包：—"),
             "",
             "> **复核员看到的与看不到的**：每个送审包只给「该位置的日文原文 + 中文译文 + 原判建议」，"
             "**不给原判理由**，目的是让复核员独立重判。复核员另须自证两栏："
             "`quote_check`（原判引用的中文片段是否逐字存在于译文）与 `src_check`（原文是否支持该主张）。", ""]

    full += ["### 4. B 阶段的真实边界（不得让读者以为每条都过了二道审）", ""]
    cov_sum = cov.get("summary", {}) if isinstance(cov, dict) else {}
    sc = cov_sum.get("sentence_check", {}) if isinstance(cov_sum, dict) else {}
    full += [
        rej_line,
        f"- M 路越界过滤（M 只读译文，报「漏译/错译」即无原文可证）：由脚本预处理驳回",
        "- 回原文核证：" + (stats.get("source_check_note")
                            or "未运行「提请核证」两趟（B 已直接回原文核对）") + "",
        f"- 句级核销：`needs_review=1` 共 {sc.get('pending_pairs', '—')} 条，"
        f"未核销 {sc.get('unreviewed_pairs', '—')} 条；coverage 违规 {cov_sum.get('violations', '—')} 条",
        c_line,
        "",
        "> ⚠️ B 阶段的实际职责是「去重合并 + 评级统一 + 对自提条目回原文核证」，"
        "**不是逐条独立验证**。因此本轮另设了「单源条目独立复核」环节作为补强；"
        "即便如此，风格类判断本身存在口径差异，复核结论只是把「必须改」与「可改可不改」分开，"
        "**不替代理人拍板**。", ""]

    if rw:
        full += ["### 5. 路权重与展示门槛（本案例内自校准）", "",
                 "| 路 | 角色 | 权重 | 参与条数 | 其中 A/B 级 | 命中率 |",
                 "|----|------|:--:|:--:|:--:|:--:|"]
        for r, d in (rw.get("per_route") or {}).items():
            hr = d.get("hit_rate")
            full.append(f"| {r} | {d.get('role')} | {d.get('weight')} | "
                        f"{d.get('participated')} | {d.get('high_level')} | "
                        f"{hr if hr is not None else '—'} |")
        full += [""]

    # 分节清单
    sec_no = 6
    for tier, title, blurb in TIERS:
        items = by_tier[tier]
        if not items:
            continue
        num = cn_num(sec_no)
        full += ["---", "", f"## {num}、{title}　（{len(items)} 条）", "", blurb, ""]
        if tier in ("单语提示", "不展示"):
            for it in items:
                full.append(f"- {esc(it.get('location'))}（{it.get('level_original')} 级 · "
                            f"{esc(it.get('type'))}）—— {cell(it.get('review_reason') or clean_desc(it.get('description')), 130)}")
            full += [""]
        else:
            full += rows_table(items) + [""]
        sec_no += 1

    # 交叉一致性
    conf = cross.get("conflicts") or cross.get("term_conflicts") or []
    dev = cross.get("termbase_deviations") or []
    full += ["---", "", f"## {cn_num(sec_no)}、交叉一致性检查结果", "",
             f"- 跨 scope 译法冲突：**{len(conf)} 项**",
             f"- 术语表回写建议（术语表维护动作，非译文问题，不列入修改清单）：**{len(dev)} 项**"]
    for d in dev[:8]:
        full.append(f"  - {cell(d if isinstance(d, str) else json.dumps(d, ensure_ascii=False), 160)}")
    full += [""]
    sec_no += 1

    # 抽样审计
    full += ["---", "", f"## {cn_num(sec_no)}、抽样审计结果（C agent，seed=42）", ""]
    st = smp.get("stats", {}) if isinstance(smp, dict) else {}
    if st:
        full += [f"- 抽样：说明书 {len((smp.get('sample') or {}).get('spec', []))} 段 + "
                 f"权利要求 {len((smp.get('sample') or {}).get('claims', []))} 条",
                 # v4.2.4：旧版此处写死「0 处 / 0.00 / 未发现漏检」，抽样真有问题也报 0
                 (f"- 新发现问题：**{_c_new} 处**（漏检密度 {_dens:.2f} 问题/段）"
                  if _c_new is not None and isinstance(_sampled, int) and _sampled > 0
                  else f"- 新发现问题：**{_c_new if _c_new is not None else '—'} 处**"
                       f"（未提供抽样段数，密度不可算）"),
                 ("- 判定：🔴 漏检密度超标，建议对同类型段落定向重扫" if (_dens or 0) > 0.5 else
                  "- 判定：⚠️ 抽样发现漏检，相关条目已并入清单" if (_c_new or 0) > 0 else
                  "- 判定：✅ 未发现漏检"), ""]
    else:
        full += ["本轮未做抽样审计。", ""]
    sec_no += 1

    # 重复登记
    if dup:
        full += ["---", "", f"## {cn_num(sec_no)}、重复登记（{len(dup)} 条，已归并）", "",
                 "同一处缺陷被多路 agent 分别报出、去重脚本因引用片段差异过大未归并，"
                 "清单中已只保留一条正条；下表供追溯。", "",
                 "| 重复条目 | 位置 | 归并至 |", "|---------|------|-------|"]
        for it in dup:
            full.append(f"| {esc(it.get('id'))}（{it.get('level_original')} 级·{esc(it.get('type'))}） "
                        f"| {esc(it.get('location'))} | {esc(it.get('dup_of'))} |")
        full += [""]

    # v4.3.8：分栏概览（排序口径 = 影响 × 确信度，与 A/B/C 无关）
    _rk = _load_json(args.ranking) if args.ranking else None
    if _rk and _rk.get("summary"):
        _titles = {"高影响·强": "高影响·高确信", "高影响·中": "高影响·中确信",
                   "高影响·待核": "高影响·低确信", "低影响": "低影响",
                   "已被否定（B 判译文无误）": "已否定（不成立）", "原文待确认": "原文待确认"}
        full += ["---", "", "## 分栏概览（按影响 × 确信度）", "",
                 "| 栏 | 条数 | 动作 |", "|---|---|---|"]
        _act = {"高影响·强": "直接改", "高影响·中": "建议改",
                "高影响·待核": "回原文核", "低影响": "顺手改",
                "已被否定（B 判译文无误）": "留档", "原文待确认": "联系客户确认原文"}
        for k, v in _rk["summary"].items():
            full.append(f"| {_titles.get(k, k)} | {v} | {_act.get(k, '')} |")
        full += ["", "> 确信度＝通过的流程数之和（A1/A2、C 抽样、M、B 回原文核证、逐字原文、复核成立）；"
                     "影响＝是否与原文不一致。**A/B/C 不参与排序**。", ""]
        if _rk.get("excluded") is not None:
            full += [f"> 另有 {_rk['excluded']} 条撤销/隐藏未列入。", ""]

    full += ["---", "", "## 说明与局限", "",
             "1. **原文对齐**：两侧若未使用【00XX】段号，段号为脚本按自然段自动补号；"
             "补号后仍存在落单段或低置信配对时，相关判断请回原文/原 docx 核对，"
             "**不要把段号顺序当作内容顺序的证据**。",
             "2. **「★[译文无对应段]」标记**：系重建段对齐文本的产物，**不等于漏译**。"
             "凡以 ★ 为依据的「漏译」条目，必须回 `译文_full.txt` 或原 docx 逐字核查后才能定级。",
             f"3. **原文疑似有误项**：本轮 {len(by_tier['原文待确认'])} 条，均建议向客户/原稿方确认，"
             "**不建议单方改动译文**——改译文等于替客户改原文，可能引入超范围风险。",
             "4. **本报告未做的事**：未评估译文的专利法/审查层面风险（保护范围、"
             "修改超范围等），仅做译文与原文的一致性与规范性校对。", ""]

    (out / f"{args.case_no}-full-review.md").write_text("\n".join(full), encoding="utf-8")

    print(f"  {args.case_no}-revisions.md：正文 {n_main} 条（需改译文 {front} / 原文待确认 "
          f"{len(by_tier['原文待确认'])}），留档 {len(arch)} 条")
    print(f"  {args.case_no}-full-review.md：共 {len(primary)} 条正条 + {len(dup)} 条重复登记")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

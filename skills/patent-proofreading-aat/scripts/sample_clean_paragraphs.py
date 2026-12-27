#!/usr/bin/env python3
"""
sample_clean_paragraphs.py — C agent 抽样选取 (v3.1.0 — P1-1)

从「全部 A agent 均未报告问题」的段落中，分层随机抽样（带 seed，可复现），
供 C agent（抽样审计员）独立复审，估计漏检密度。

分层策略（每半）：
  - risk_flagged_clean — 预扫描标记为风险但 A 无问题的段落（聚焦偏差高危区）
  - clean             — 预扫描未标记且 A 无问题的段落（"正常段"盲区）

用法：
  python3 sample_clean_paragraphs.py \
      -w workspace/{案号}/ \
      -s workspace/{案号}/原文_spec.txt \
      [-c workspace/{案号}/原文_claims.txt] \
      [--size 8] [--seed 42] \
      [--risk-segments workspace/{案号}/_risk_segments.json]

输出：
  - workspace/{案号}/_c_sample.json — 抽样清单（C agent 的任务来源）
"""

import textnorm
import argparse
import json
import random
import re
import sys
from pathlib import Path

_FW_DIGITS = textnorm.FW_DIGITS


def split_paragraph_numbers(text: str) -> set:
    """枚举说明书/OA 段落号集合。

    v4.2.7：直接复用 `para_mark.parse(autonumber=True)`——全流程唯一段号口径。
    旧实现的回退分支按「空行」分块，而 para_mark 是「非空行 = 一段」：CN 提交稿
    无段号时同一份三行原文 para_mark 得 [1,2,3]、本脚本得 [1]，C 的抽样池只剩第 1 段
    且不告警；`issue_locs` 用的是真实段号，与抽样空间不同源还会重复抽到已报段。
    """
    import para_mark
    try:
        return {no for no, _ in para_mark.parse(text, autonumber=True).units}
    except Exception:
        text = text.translate(_FW_DIGITS)
        markers = re.findall(r"【(\d{1,4})】", text)
        if markers:
            return {int(x) for x in markers}
        blocks = [b for b in re.split(r"\n\s*\n", text) if b.strip()]
        return set(range(1, len(blocks) + 1))


def split_claim_numbers(text: str) -> set:
    """枚举权利要求号集合（复用 claim_mark.split_claims 单一数据源，避免 0.3mm 小数与 [請求項N] 误切）。"""
    import claim_mark
    claims = claim_mark.split_claims(text, loose=True)
    return set(claims.keys())


def collect_risk_paragraphs(risk_json_path: Path) -> set:
    """防御式解析 _risk_segments.json，递归收集任何 paragraph/para/id 数值键。"""
    if not risk_json_path or not risk_json_path.exists():
        return set()
    try:
        data = json.loads(risk_json_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return set()

    found = set()

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("paragraph", "para", "paragraph_no", "para_no", "id") \
                        and isinstance(v, int):
                    found.add(v)
                elif k == "paragraphs" and isinstance(v, list):
                    for x in v:
                        if isinstance(x, int):
                            found.add(x)
                        elif isinstance(x, dict):
                            walk(x)
                else:
                    walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(data)
    return found


def is_a_route(name: str, role: str) -> bool:
    """C 只在「A1/A2 判过且未报问题」的段落里抽。M（单语通读）、T（术语语义）、C 自身等的条目
    不算 A 已报问题：M 常对每段都给语体提示，算进来会把抽样池清空（046b/5198/17d3）。"""
    if role.upper().startswith(("A1", "A2")):
        return True
    return bool(re.match(r"agent(A1|A2|[1-4])_", name))


LOW_YIELD_RATE = 0.05   # A1 每 20 对报不到 1 条 → 视为低检出批次


def low_yield_paragraphs(ws: Path, scope: str):
    """v4.6.5：A1 低检出批次覆盖的段号（spec=原文段号；claims=原文项号）。

    A1 按批判，最常见的失效形态是整批一路「没问题」（234572 四批 80 对报 0~2 条）。
    C 本来就在「A 没报问题的段落」里抽样，把抽样向这些批次倾斜，等于对判宽了的批次做独立复查。
    """
    idx_f = ws / f"_pair_batch_index_{scope}.json"
    a1_f = ws / f"agentA1_{scope}_issues.json"
    if not idx_f.is_file() or not a1_f.is_file():
        return set(), []
    try:
        idx = json.loads(idx_f.read_text(encoding="utf-8"))
        a1 = json.loads(a1_f.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return set(), []
    pairs = {p.get("id"): p for p in idx.get("pairs", []) if isinstance(p, dict)}
    hit_pairs = {i.get("pair_id") for i in a1.get("issues", []) if isinstance(i, dict)}
    hit_locs = set()
    for i in a1.get("issues", []):
        if isinstance(i, dict):
            v = i.get("paragraph") or i.get("claim_no") or i.get("para_no")
            if isinstance(v, int):
                hit_locs.add(v)
    paras, report = set(), []
    for b, ids in (idx.get("batches") or {}).items():
        ids = list(ids or [])
        if len(ids) < 8:
            continue
        nos = [pairs.get(x, {}).get("src_no") for x in ids]
        hits = sum(1 for x, no in zip(ids, nos) if x in hit_pairs or (no and no in hit_locs))
        rate = hits / len(ids)
        if rate < LOW_YIELD_RATE:
            paras |= {n for n in nos if isinstance(n, int)}
            report.append({"batch": b, "pairs": len(ids), "a1_hits": hits})
    return paras, report


def build_instruction(sample: dict) -> str:
    """按实际抽样范围生成 C agent 指令（v3.2.10）。

    ⚠️ 必须按 scope 分开写文件：C 的 issue 由 verify_src_text.py 按**各文件的 scope 字段**
    选择要查找的原文文件（claims → 原文_claims.txt）。旧版此处**硬编码**「scope 填 spec」，
    claims 抽样时同样如此 → claims 项被写进 scope="spec" 的文件，src_text 去说明书里找
    权利要求引用必然全部落空，整表被误判为「AI 虚构/改写」（同 2026-09-16 案号 190158 实证）。
    """
    parts = [
        "C agent：对以上段落做独立逐句审阅（读原文+译文，禁止读取任何 A 输出以防锚定）。",
        "只查须对照原文才能坐实的问题：漏译／错译／术语（对照术语表）／数值、单位、边界（以上・未満）／"
        "编号与附图标记／限定强度与情态／集合性质与列举项数／管辖范围／施受与主语／日→中结构错误；"
        "不报中文语体、措辞润色、标点格式（由 M 路与确定性检查负责）。",
        "须遵守 src_text / trans_text 逐字引用纪律，按 A 输出 JSON 格式记录，"
        '并标记 discovered_by: "C-audit"。',
    ]
    if sample.get("spec"):
        parts.append(
            '说明书/OA 抽样项 → 写入 agentC_spec_issues.json，scope 填 "spec"，'
            "paragraph 填段落号；")
    if sample.get("claims"):
        parts.append(
            '权利要求抽样项 → 写入 agentC_claims_issues.json，scope 填 "claims"，'
            "paragraph 填权利要求号并在 description 注明；")
    if not sample.get("spec") and not sample.get("claims"):
        parts.append("（本次无抽样项，无输出。）")
    else:
        parts.append("一个文件只能有一个 scope，禁止把两类抽样项合并进同一文件。")
    parts.append("漏检密度 = 新发现问题数 / 抽样段落数，> 0.5 时报告须标记建议定向重扫。")
    return "".join(parts)


def main():
    parser = argparse.ArgumentParser(description="C agent 抽样选取 (v3.1.0 P1-1)")
    parser.add_argument("-w", "--workspace", required=True, help="workspace/{案号}/")
    parser.add_argument("-s", "--spec-original", dest="spec_original",
                        help="原文说明书 txt（枚举段落用）")
    parser.add_argument("-c", "--claims-original", dest="claims_original",
                        help="原文权利要求 txt（枚举权利要求用）")
    parser.add_argument("--size", type=int, default=8,
                        help="总抽样数（spec 侧，默认 8；claims 侧自动减半）")
    parser.add_argument("--seed", type=int, default=42,
                        help="随机种子（保证可复现，默认 42）")
    parser.add_argument("--risk-segments", dest="risk_segments", default=None,
                        help="_risk_segments.json 路径（默认取 workspace 下同名文件）")
    parser.add_argument("--low-yield-extra", dest="low_yield_extra", type=int, default=4,
                        help="spec 侧在 A1 低检出批次里额外抽的段数（默认 4；0 关闭）")
    args = parser.parse_args()

    ws = Path(args.workspace)
    rng = random.Random(args.seed)

    # 1. 枚举全部段落/权利要求
    scopes = {}
    if args.spec_original and Path(args.spec_original).exists():
        scopes["spec"] = split_paragraph_numbers(
            Path(args.spec_original).read_text(encoding="utf-8"))
    if args.claims_original and Path(args.claims_original).exists():
        scopes["claims"] = split_claim_numbers(
            Path(args.claims_original).read_text(encoding="utf-8"))
        # 464e/3cd4：对照批次索引/段对齐里的真实权项集合，不匹配直接拦截而不是抽不存在的权项
        idx_claims = set()
        for ref_name in ("_pair_batch_index_claims.json", "_para_align_claims.json"):
            ref_p = ws / ref_name
            if not ref_p.is_file():
                continue
            try:
                ref_d = json.loads(ref_p.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            cand_nos = {
                p.get("src_no") for p in (ref_d.get("pairs") or [])
                if isinstance(p, dict) and isinstance(p.get("src_no"), int)
            }
            if cand_nos:
                idx_claims = cand_nos
                break
        if not scopes["claims"]:
            print("[ERROR] 未从 claims 原文解析出任何权利要求编号，拒绝抽样", file=sys.stderr)
            sys.exit(2)
        if idx_claims and scopes["claims"] != idx_claims:
            print(f"[ERROR] claims 权项集合与索引不一致: parsed={sorted(scopes['claims'])[:10]} (n={len(scopes['claims'])}) "
                  f"!= index={sorted(idx_claims)[:10]} (n={len(idx_claims)})", file=sys.stderr)
            sys.exit(2)
    if not scopes:
        print("[ERROR] 至少提供一个原文文件（-s 或 -c）", file=sys.stderr)
        sys.exit(1)

    # 2. 收集 A agent 已报告问题的位置
    issue_locs = {"spec": set(), "claims": set()}
    agent_files = sorted(ws.glob("agent*_issues.json"))
    if not agent_files:
        print("[ERROR] 未找到 agent*_issues.json", file=sys.stderr)
        sys.exit(1)
    for f in agent_files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print(f"[WARN] 无法解析 {f.name}，跳过")
            continue
        if not isinstance(data, dict) or not is_a_route(f.name, str(data.get("agent_role") or "")):
            continue
        scope = data.get("scope", "spec")
        eff = "claims" if scope in ("claim", "claims") else "spec"
        for issue in data.get("issues", []):
            loc = issue.get("paragraph") or issue.get("claim_no")
            if isinstance(loc, int):
                issue_locs[eff].add(loc)

    # 3. 风险段落集合（分层依据）
    risk_path = (Path(args.risk_segments) if args.risk_segments
                 else ws / "_risk_segments.json")
    risk_paras = collect_risk_paragraphs(risk_path)
    low_spec, low_spec_rep = low_yield_paragraphs(ws, "spec")
    low_claims, low_claims_rep = low_yield_paragraphs(ws, "claims")

    # 4. 分层抽样
    def stratified_sample(candidates_spec):
        clean_all = sorted(candidates_spec - issue_locs["spec"])
        risk_flagged = [n for n in clean_all if n in risk_paras]
        plain_clean = [n for n in clean_all if n not in risk_paras]
        half = max(1, args.size // 2)
        picked_risk = rng.sample(risk_flagged, min(half, len(risk_flagged))) \
            if risk_flagged else []
        picked_clean = rng.sample(plain_clean,
                                   min(args.size - len(picked_risk), len(plain_clean))) \
            if plain_clean else []
        taken = set(picked_risk) | set(picked_clean)
        low_pool = [n for n in clean_all if n in low_spec and n not in taken]
        picked_low = rng.sample(low_pool, min(args.low_yield_extra, len(low_pool))) \
            if low_pool else []
        return ([{"paragraph": n, "stratum": "risk_flagged_clean"}
                 for n in sorted(picked_risk)]
                + [{"paragraph": n, "stratum": "clean"}
                   for n in sorted(picked_clean)]
                + [{"paragraph": n, "stratum": "a1_low_yield"}
                   for n in sorted(picked_low)])

    sample = {}
    if "spec" in scopes:
        sample["spec"] = stratified_sample(scopes["spec"])
    if "claims" in scopes:
        claims_size = max(2, args.size // 2)
        clean_claims = sorted(scopes["claims"] - issue_locs["claims"])
        low_c = [n for n in clean_claims if n in low_claims]
        rest_c = [n for n in clean_claims if n not in low_claims]
        picked_low = rng.sample(low_c, min(claims_size, len(low_c))) if low_c else []
        picked = rng.sample(rest_c, min(claims_size - len(picked_low), len(rest_c))) \
            if rest_c and claims_size > len(picked_low) else []
        sample["claims"] = sorted(
            [{"claim_no": n, "stratum": "a1_low_yield"} for n in picked_low]
            + [{"claim_no": n, "stratum": "clean"} for n in picked],
            key=lambda x: x["claim_no"])

    total_sampled = sum(len(v) for v in sample.values())
    if total_sampled == 0:
        print("[WARN] 无可抽样段落（全部段落均有问题报告或原文为空）")

    output = {
        "seed": args.seed,
        "sample": sample,
        "stats": {
            "spec_total": len(scopes.get("spec", set())),
            "spec_with_issues": len(issue_locs["spec"] & scopes.get("spec", set())),
            "claims_total": len(scopes.get("claims", set())),
            "claims_with_issues": len(issue_locs["claims"] & scopes.get("claims", set())),
            "total_sampled": total_sampled,
            "a1_low_yield_batches": low_spec_rep + low_claims_rep,
        },
        "instruction": build_instruction(sample),
    }
    if total_sampled == 0:
        output["skipped"] = "无可抽样段落：A1/A2 已对全部段落报告问题，或原文为空"
    out_path = ws / "_c_sample.json"
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2),
                        encoding="utf-8")

    print(f"{'='*60}")
    print(f"  C agent 抽样选取完成（seed={args.seed}）")
    print(f"{'='*60}")
    for scope_key, items in sample.items():
        if items:
            locs = [str(x.get("paragraph") or x.get("claim_no")) for x in items]
            print(f"  {scope_key}: {len(items)} 段 → {', '.join(locs)}")
    print(f"[INFO] 抽样清单已保存: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

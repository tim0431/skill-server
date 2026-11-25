#!/usr/bin/env python3
"""
coverage 核销校验工具 (v3.2.16 — 段级 ledger + 句级核销 + 角色感知)

在 A agent 输出完成后、B 启动前运行（与 verify_src_text.py 同批）。

⚠️ C agent（抽样审计）的输出 agentC_*_issues.json 是**抽样结果**，不承担全覆盖核销，
   因此本脚本必须在 C 之前运行（SKILL.md Step 3a.5）；若 C 已产出后再跑，C 文件会因
   coverage 不完整而被误报，属预期行为，忽略即可。

校验每份 agent*_issues.json 的 coverage 字段：
  1. checked 声明的段落/权利要求范围是否覆盖全部（对照原文实际段落数）
  2. items_executed 是否覆盖该 scope 的必查项清单
  3. coverage 字段缺失 = schema 违规
  4. **句级核销（v3.2.14）**——读 align_sentences.py 产出的句索引
     `_sentence_index_{scope}.csv`，取其中 needs_review=1 的配对级 ID 作为**客观分母**，
     校验 A 的 `coverage.sentence_review`（reviewed ∪ dismissed）是否覆盖之。

⚠️ 为什么需要第 4 项（实测驱动）：
   段级核销的 `coverage.checked = "1-120"` 是一个**不变量**——段落里 5 句只判了 2 句
   与全判 5 句，写出来的完全一样，故它证明的是「段落被翻开过」，不是「每句都被判过」。
   句索引把分母交给脚本（客观事实），销号留给 A（申报），校验回到脚本（机械比对），
   使「每句都被判过」首次成为可证伪的命题。未销号的句不再是一句无法验证的自述。

漏检从概率问题变成计数问题：核销对不上就是漏，B 据此生成 challenge。

⚠️ 角色感知（v3.2.16）——单语通读 agent（角色 M）：
   M **只读译文、不读原文**，这是它异质视角的来源。由此带来两处必然误报，故做定向豁免：
     ① 必查项第 2 项：SPEC/CLAIMS_REQUIRED 含「漏译」「原文」，M 无原文无从判漏译，
        套用即 100% 报 items_missing。M 改用 MONO_REQUIRED。
     ② 第 4 项句级核销：判定「低置信配对是否成立」必须同时看两侧原文，
        M 强求销号只会得到编造的 reviewed，故直接豁免（计入 mono_exempt_agents）。
   M 的段落核销（第 1 项）**不豁免**——它同样要读遍全部段落。

用法：
  python3 verify_coverage.py \
      -w workspace/{案号}/ \
      -s workspace/{案号}/原文_spec.txt \
      -c workspace/{案号}/原文_claims.txt \
      [--total-spec N --total-claims M] \
      [--sentence-index workspace/{案号}/_sentence_index_spec.csv]
      # 句索引未显式给出时按 scope 自动探测；--no-sentence-check 可关闭第 4 项校验

输出：
  - workspace/{案号}/_coverage_verify.json — 违规清单（B 阶段0 直接使用）
"""

import argparse
import csv
import json
import re
import sys
from pathlib import Path

# 必查项关键词（对 items_executed 做子串匹配；scope=spec 与 claim 分别适用）
SPEC_REQUIRED = ["漏译", "术语", "所述", "结构", "编号", "附图标记", "格式", "原文"]
CLAIMS_REQUIRED = ["漏译", "术语", "所述", "编号", "原文"]

# v3.2.16：单语通读 agent（角色 M）专属必查项。
# 它**只读译文、不读原文**（异质视角的关键），故必查项里不能出现「漏译」「原文」
# ——无原文无法判漏译，强求即必然误报 items_missing。上表对 M 不适用。
MONO_REQUIRED = ["语体", "术语", "句式", "指代", "格式", "标点"]

# v4.0.7：S（逐句语义校对）的必查项是五个关系维度，不是段级清单。
# 它不判术语表口径（A2 的活）、不判格式标点（M 的活），套用 SPEC_REQUIRED 必然误报。
SENT_REQUIRED = ["逐句", "强度", "集合", "管辖", "量化", "义项"]

_FW_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


def is_monolingual(agent_role, obj=None) -> bool:
    """判定该 agent 是否单语通读角色（M），从而豁免「须对照原文」类校验。

    与 verify_src_text.py 的同名函数同一判据；第二参在本脚本接收的是 agent 顶层对象
    （本脚本的校验粒度是整份 coverage，没有 issue 级判断）。
    多认一个来源：顶层 `monolingual: true`（角色名缺失或异常时仍可正确豁免）。
    """
    if str(agent_role or "").strip().upper().startswith("M"):
        return True
    if isinstance(obj, dict) and obj.get("monolingual") is True:
        return True
    return False


def count_spec_paragraphs(text: str) -> int:
    """统计说明书/OA 段落数：优先数行首【00XX】标记，退化数唯一【XX】标记，再退化数非空块。"""
    text = text.translate(_FW_DIGITS)
    line_markers = re.findall(r"^\s*【(\d{1,4})】", text, re.M)
    if line_markers:
        return len(set(line_markers))
    any_markers = re.findall(r"【(\d{1,4})】", text)
    if any_markers:
        return len(set(any_markers))
    blocks = [b for b in re.split(r"\n\s*\n", text) if b.strip()]
    return len(blocks)


def count_claims(text: str) -> int:
    """统计权利要求数：数【請求項N】/【权利要求N】/ 行首 N、 / N. 等权利要求起始行。
    （v3.2.14 起补上中文标记，原实现遇中文【权利要求N】会退回按空行分块。）"""
    text = text.translate(_FW_DIGITS)
    m = re.findall(r"【(?:請求項|权利要求)\s*(\d+)】|請求項\s*(\d+)\s*[にが]", text)
    nums = {a or b for a, b in m}
    if nums:
        return len(nums)
    line_starts = re.findall(r"^\s*(\d+)\s*[、．.）)]", text, re.M)
    if line_starts:
        return len(set(line_starts))
    blocks = [b for b in re.split(r"\n\s*\n", text) if b.strip()]
    return len(blocks)


def parse_checked(checked) -> set:
    """把 coverage.checked 解析为段落号集合。接受 'all' / '1-120' / '1,2,5' / [1,2] / 混合。

    v3.4.1（容错）：A agent 常把覆盖范围写成 `"1-41 + 摘要"` 这类**带后缀说明**的形式。
    旧实现按 `,` 切分后要求每段 `fullmatch` 数字式，`"1-41 + 摘要"` 整段既不匹配范围式
    也不是纯数字 → 整个 checked 解析成**空集** → 下游把 41 段全报 `paragraphs_unchecked`
    （实测：2026-09-27 案号 233378 三个 spec agent 各报 41 段未核销，实为格式假阳性，
    迫使人工逐条改写 coverage）。现改为：先按「逗号/顿号/分号/斜杠/加号/空白」切分，
    每段再用 `match`（非 fullmatch）取**前导**数字式，尾部说明性文字（如「摘要」）忽略。
    """
    if checked is None:
        return set()
    if isinstance(checked, str):
        s = checked.strip().translate(_FW_DIGITS).lower()
        if s in ("all", "全部", "全文"):
            return None  # None = 声称全覆盖，由调用方对照总数判定
        nums = set()
        for part in re.split(r"[,，、;；/／+＋\s]+", s):
            part = part.strip()
            if not part:
                continue
            m = re.match(r"(\d+)\s*[-~～]\s*(\d+)", part)
            if m:
                lo, hi = int(m.group(1)), int(m.group(2))
                if hi - lo > 100000:  # 防失控
                    hi = lo + 100000
                nums.update(range(lo, hi + 1))
                continue
            m = re.match(r"(\d+)", part)   # 前导数字（容忍尾随说明文字）
            if m:
                nums.add(int(m.group(1)))
        return nums
    if isinstance(checked, list):
        return {int(x) for x in checked if str(x).strip().isdigit()}
    return set()


def is_sampling_auditor(agent_role, obj=None) -> bool:
    """判定该 agent 是否抽样审计角色（C）。

    C 的职责是**分层随机抽样复审**（`sample_clean_paragraphs.py` 决定抽哪几段），
    其 `coverage.checked` 本来就只有抽样清单（如 `"3,12,13,16,18,26,35,39"`）。
    按「全覆盖」校验它必然报 `paragraphs_unchecked`，且该假违规会顺着
    B 的阶段0 质询流程浪费一整轮裁决 —— 这是**机制层假阳性**，不是 C 漏做。
    故与 M 的豁免同源：凡「对照原文逐段覆盖」类校验，按角色豁免。

    仍保留对 C 的其他校验：`coverage_missing`、`items_missing`、`skipped_nonempty`。
    """
    if str(agent_role or "").strip().upper().startswith("C"):
        return True
    if isinstance(obj, dict) and obj.get("sampling_audit") is True:
        return True
    return False


def check_items(items_executed, required):
    """返回缺失的必查项关键词。"""
    if not items_executed or not isinstance(items_executed, list):
        return list(required)
    blob = " ".join(str(x) for x in items_executed)
    return [kw for kw in required if kw not in blob]


# ---------- 句级核销（v3.2.14） ----------

# scope → 句索引文件名候选（v3.2.12 已记录同类教训：命名变体必须用候选名列表或 glob）
_INDEX_SCOPE_ALIASES = {
    "spec": ["spec", ""],
    "claims": ["claims", "claim", ""],
}


def find_sentence_index(ws: Path, eff_scope: str, explicit: str = None):
    """定位句索引 CSV。显式路径优先，否则按 scope 候选名，最后 glob 兜底。"""
    if explicit:
        p = Path(explicit)
        return p if p.exists() else None
    for suffix in _INDEX_SCOPE_ALIASES.get(eff_scope, [eff_scope]):
        p = ws / (f"_sentence_index_{suffix}.csv" if suffix
                  else "_sentence_index.csv")
        if p.exists():
            return p
    stem = eff_scope.rstrip("s")
    hits = [p for p in sorted(ws.glob("_sentence_index*.csv")) if stem in p.name]
    return hits[0] if hits else None


def load_pending_sentences(path: Path) -> dict:
    """读句索引，返回 {pair_id: (location, status, text)}；仅 needs_review=1，按 pair_id 去重。

    去重是必要的：一对低置信配对在索引里有两行（原文侧/译文侧），pair_id 相同，
    A 只需销号一次。
    """
    pending = {}
    if path is None or not Path(path).exists():
        return pending
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if str(row.get("needs_review", "")).strip() not in ("1", "True", "true"):
                continue
            pid = (row.get("pair_id") or "").strip() or \
                f"{row.get('location', '?')}#{row.get('sent_no', '?')}"
            pending.setdefault(pid, (row.get("location", "?"),
                                     row.get("status", "?"),
                                     (row.get("text") or "")[:50]))
    return pending


def parse_sentence_review(cov) -> set:
    """从 coverage.sentence_review 解析 A 的销号集合（reviewed ∪ dismissed）。

    返回 None 表示字段缺失（与「字段存在但销号为空集」区分，二者处置不同）。
    """
    sr = cov.get("sentence_review")
    if not isinstance(sr, dict):
        return None
    ids = set()
    for key in ("reviewed", "dismissed"):
        val = sr.get(key)
        if not isinstance(val, list):
            continue
        for item in val:
            if isinstance(item, dict):
                v = (item.get("id") or item.get("pair_id")
                     or item.get("sentence_id") or "")
                if str(v).strip():
                    ids.add(str(v).strip())
            elif str(item).strip():
                ids.add(str(item).strip())
    return ids


def load_issues_files(ws: Path) -> list:
    files = sorted(ws.glob("agent*_issues.json"))
    if not files:
        print(f"[ERROR] 未找到任何 agent*_issues.json 在 {ws}", file=sys.stderr)
        sys.exit(1)
    data = []
    for f in files:
        content = json.loads(f.read_text(encoding="utf-8"))
        content["_file"] = f.name
        data.append(content)
    return data


def main():
    parser = argparse.ArgumentParser(
        description="coverage 核销校验工具 (v3.2.16，段级 ledger + 句级核销 + 角色感知)")
    parser.add_argument("-w", "--workspace", required=True, help="workspace/{案号}/ 目录")
    parser.add_argument("-s", "--spec-original", dest="spec_original",
                        help="原文说明书 txt（用于统计总段落数）")
    parser.add_argument("-c", "--claims-original", dest="claims_original",
                        help="原文权利要求 txt（用于统计总权利要求数）")
    parser.add_argument("--total-spec", dest="total_spec", type=int, default=None,
                        help="手动指定说明书总段落数（覆盖自动统计）")
    parser.add_argument("--total-claims", dest="total_claims", type=int, default=None,
                        help="手动指定权利要求总数（覆盖自动统计）")
    parser.add_argument("--sentence-index", dest="sentence_index", default=None,
                        help="句索引 CSV 路径（默认按 scope 自动探测 "
                             "_sentence_index_{scope}.csv）")
    parser.add_argument("--no-sentence-check", dest="no_sentence_check",
                        action="store_true",
                        help="关闭句级核销校验（第 4 项，v3.2.14）")
    args = parser.parse_args()

    ws = Path(args.workspace)

    src_countable = {}
    try:
        import para_mark as _pm
        for _no, _u in _pm.parse(Path(args.spec_original).read_text(encoding="utf-8"),
                                 autonumber=True).units:
            _body = _u.split("】", 1)[-1].split("]", 1)[-1].strip() if ("】" in _u or "]" in _u) else _u.strip()
            src_countable[_no] = len(_body) >= 20
    except Exception:
        src_countable = {}

    totals = {}
    if args.total_spec is not None:
        totals["spec"] = args.total_spec
    elif args.spec_original and Path(args.spec_original).exists():
        totals["spec"] = count_spec_paragraphs(
            Path(args.spec_original).read_text(encoding="utf-8"))
    if args.total_claims is not None:
        totals["claims"] = args.total_claims
    elif args.claims_original and Path(args.claims_original).exists():
        totals["claims"] = count_claims(
            Path(args.claims_original).read_text(encoding="utf-8"))

    agents = load_issues_files(ws)
    violations = []
    # 句级核销统计（v3.2.14）：index=所用句索引文件名（None 表示未找到）
    # v3.2.16：pending 改为 {索引名: 待判定配对数}，避免同 scope 多 agent 重复计数；
    #          mono_exempt=被豁免句级核销的 M 角色 agent 数（可解释性）
    sent_stats = {"index": None, "pending": {}, "unreviewed": 0, "mono_exempt": 0,
                  "sampling_exempt": 0}

    for agent in agents:
        role = agent.get("agent_role", "?")
        scope = agent.get("scope", "spec")
        fname = agent["_file"]
        # OA 模式下 scope 统一填 spec，同样按段落核销处理
        eff_scope = "claims" if scope in ("claim", "claims") else "spec"
        # v3.2.16：M（单语通读）走自己的必查项清单——它无原文，
        # 「漏译」「原文」两项对它不成立，套用 SPEC/CLAIMS_REQUIRED 必然误报。
        mono = is_monolingual(role, agent)
        sent = str(role).strip().upper().startswith("S")
        if mono:
            required = MONO_REQUIRED
        elif sent:
            required = SENT_REQUIRED
        else:
            required = CLAIMS_REQUIRED if eff_scope == "claims" else SPEC_REQUIRED
        total = totals.get(eff_scope)

        cov = agent.get("coverage")
        if not cov or not isinstance(cov, dict):
            violations.append({
                "file": fname, "agent_role": role, "scope": scope,
                "violation": "coverage_missing",
                "detail": "输出缺少 coverage 字段（schema 违规），该 agent 的覆盖范围不可审计",
            })
            continue

        # 1. 段落核销
        # v3.4.1：C（抽样审计）豁免——它的 checked 本来就只有抽样清单，按全覆盖校验
        # 必然产出机制层假阳性，并顺着 B 阶段0 白烧一轮裁决。计入 sampling_exempt 以便解释。
        if is_sampling_auditor(role, agent):
            sent_stats["sampling_exempt"] += 1
        else:
            checked = parse_checked(cov.get("checked", cov.get("paragraphs_checked")))
            if total is not None:
                if checked is None:  # 声称 all/全文
                    reported = cov.get("total")
                    if isinstance(reported, int) and reported < total * 0.95:
                        violations.append({
                            "file": fname, "agent_role": role, "scope": scope,
                            "violation": "coverage_undercount",
                            "detail": f"声称全覆盖但 coverage.total={reported} < 原文实际 {total}",
                        })
                elif checked is not None:
                    missing = set(range(1, total + 1)) - checked
                    # v4.0.7：原文该段只有标签/表题（正文 <20 字）时不参与核销——
                    # 例如【0168】原文仅「【表4A】」（表体为图片，文本层为空），
                    # 与译文侧 621 字的表格根本无法成对，强求核销只会得到编造的覆盖声明。
                    missing = {n for n in missing if src_countable.get(n, True)}
                    if missing:
                        sorted_missing = sorted(missing)
                        compact = (f"{len(missing)} 段: " +
                                   (str(sorted_missing[:20]) if len(sorted_missing) > 20
                                    else str(sorted_missing)))
                        violations.append({
                            "file": fname, "agent_role": role, "scope": scope,
                            "violation": "paragraphs_unchecked",
                            "detail": f"未核销段落 {compact}",
                        })

        # 2. 检查项核销
        missing_items = check_items(cov.get("items_executed"), required)
        if missing_items:
            violations.append({
                "file": fname, "agent_role": role, "scope": scope,
                "violation": "items_missing",
                "detail": f"items_executed 缺失必查项: {missing_items}",
            })

        # 3. skipped 必须给理由
        skipped = cov.get("skipped", [])
        if skipped:
            violations.append({
                "file": fname, "agent_role": role, "scope": scope,
                "violation": "skipped_nonempty",
                "detail": f"声明跳过 {len(skipped)} 项: {str(skipped)[:120]}（B 须核实理由）",
            })

        # 4. 句级核销（v3.2.14）——分母来自句索引，销号由 A 申报
        #    豁免：M（单语通读）手上没有原文，无法判定「低置信配对是否成立」，
        #    强求它销号只会得到编造的 reviewed。异质视角的价值正来自不读原文，
        #    故此处豁免是设计的一部分，不是漏做。
        if mono:
            sent_stats["mono_exempt"] += 1
        elif not args.no_sentence_check:
            idx = find_sentence_index(ws, eff_scope, args.sentence_index)
            pending = load_pending_sentences(idx) if idx else {}
            if pending:
                sent_stats["index"] = idx.name
                # v3.2.16：同一 scope 会有多个 agent（A1/A2/M 共用 spec 索引），
                # 逐 agent 累加会把同一个分母重复计数。改用 {索引名: 分母} 去重。
                sent_stats["pending"][idx.name] = len(pending)
                done = parse_sentence_review(cov)
                if done is None:
                    violations.append({
                        "file": fname, "agent_role": role, "scope": scope,
                        "violation": "sentence_review_missing",
                        "detail": f"句索引列出 {len(pending)} 条待判定句，但 coverage 缺少 "
                                  f"sentence_review 字段（句级核销未做，schema 违规）",
                    })
                else:
                    unreviewed = sorted(set(pending) - done)
                    if unreviewed:
                        sent_stats["unreviewed"] += len(unreviewed)
                        compact = (f"{len(unreviewed)} 条: "
                                   + (str(unreviewed[:20]) if len(unreviewed) > 20
                                      else str(unreviewed)))
                        violations.append({
                            "file": fname, "agent_role": role, "scope": scope,
                            "violation": "sentences_unreviewed",
                            "detail": (f"句级核销未覆盖 {compact}"
                                       f"（每项格式 段号@原句序-译句序；"
                                       f"须逐条核实配对是否成立，并入 "
                                       f"sentence_review.reviewed/dismissed）"),
                        })

    output = {
        "summary": {
            "agents_checked": len(agents),
            "totals": totals,
            "violations": len(violations),
            "sentence_check": {
                "index_file": sent_stats["index"],
                "pending_pairs": sum(sent_stats["pending"].values()),
                "pending_by_index": sent_stats["pending"],
                "unreviewed_pairs": sent_stats["unreviewed"],
                "mono_exempt_agents": sent_stats["mono_exempt"],
                "sampling_exempt_agents": sent_stats.get("sampling_exempt", 0),
            },
        },
        "violations": violations,
    }
    out_path = ws / "_coverage_verify.json"
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2),
                        encoding="utf-8")

    print(f"{'='*60}")
    print(f"  coverage 核销校验完成")
    print(f"{'='*60}")
    print(f"  agent 输出: {len(agents)} 份")
    for k, v in totals.items():
        print(f"  原文 {k} 总数: {v}")
    if sent_stats["index"]:
        n_pending = sum(sent_stats["pending"].values())
        print(f"  句级核销: 索引 {sent_stats['index']}，待判定配对 "
              f"{n_pending} 条（按 pair_id 去重），未销号 {sent_stats['unreviewed']} 条次")
    elif not args.no_sentence_check and not sent_stats["mono_exempt"]:
        print("  ⚠️  未找到句索引（_sentence_index_*.csv），句级核销未执行"
              "——请确认 align_sentences.py 已运行且未加 --no-index")
    if sent_stats.get("sampling_exempt"):
        print(f"  ℹ️  {sent_stats['sampling_exempt']} 个抽样审计 agent（角色 C）豁免「段落全覆盖」校验"
              f"（其 checked 只列抽样清单，属设计，不是漏做）")
    if sent_stats["mono_exempt"]:
        print(f"  ℹ️  {sent_stats['mono_exempt']} 个单语通读 agent（角色 M）豁免句级核销"
              f"（无原文，无法判定配对成立与否）")
    print(f"  ✅ 通过 / ❌ 违规: {len(agents) - len(set(v['file'] for v in violations))} / {len(set(v['file'] for v in violations))}")
    for v in violations:
        print(f"    [{v['agent_role']}/{v['scope']}] {v['violation']}: {v['detail'][:80]}")
    print(f"[INFO] 校验结果已保存: {out_path}")
    return len(violations)


if __name__ == "__main__":
    sys.exit(main())

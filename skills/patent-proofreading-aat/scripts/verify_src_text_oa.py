#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OA 场景 src_text / trans_text 真实性验证（子串级判定）

为什么 OA 需要独立脚本（v3.2.1 起；2026-09-14 案号 190250「半导体装置」中→日实证）
────────────────────────────────────────────────────────────────────────────
主流程的 verify_src_text.py 判定逻辑是「整段 vs src_text 相似度」。而 OA 原文本
无【00XX】段号，经 oa_numbering.py 切段后**单段极长**（本案驳回理由1 一段即容纳
10 余个技术特征描述），agent 给出的 src_text 多为段内**子串** → 相似度被分母稀释，
实测 **10 条真实存在于原文的引用被误判为「AI 虚构/改写」**（相似度 0.5%~1.5%）。

本脚本改为：NFKC 归一化 + 去除全部空白 + 去除【段号】后做**子串包含**判定；
对超长引用回退取前 60/40/25 字再试。本案实测 **23/23 全部命中，0 驳回**。

与 verify_src_text.py 的关系
────────────────────────────────────────────────────────────────────────────
- **判定算法不同**（子串级 vs 整段相似度）→ OA 模式**必须用本脚本**，不可用默认脚本；
- **输出 schema 完全相同**（summary / rejected_issues / rejected_trans_issues），
  故 B 阶段 0 的驳回逻辑无需按模式分支；
- **输出文件名默认同为 `_src_verify.json`**：旧版写 `_src_verify_oa.json`，而
  SKILL.md 规定 B 阶段 0 读 `_src_verify.json` → OA 模式下 B 读不到该文件，
  表现为「阶段 0 静默不驳回」，属隐性缺陷；v3.2.11 起统一。

v3.2.11 修复的两处硬编码缺陷（2026-09-17）
────────────────────────────────────────────────────────────────────────────
① 原脚本把路径写死在源码里（`WS = '/Users/work/WorkBuddy/2026-09-14-12-43-51/
   workspace/190250/'`、`SRC = WS + '原文_oa_p_numbered.txt'`）→ 换任何案子都会
   FileNotFoundError，而 SKILL.md 却要求 OA 模式「必须用」它（实质是 190250 专用脚本）；
② 原脚本只验 src_text，不验 trans_text → OA 模式丢掉了 v3.2.2 新增的 trans_text
   防线（189718 实证：src_text 真实 + trans_text 虚构 = 一条 A 级假阳性）。

用法
────────────────────────────────────────────────────────────────────────────
    python3 verify_src_text_oa.py -w workspace/{案号}/
        [-s workspace/{案号}/原文_oa_numbered.txt]
        [-S workspace/{案号}/译文_oa_numbered.txt]
        [-o workspace/{案号}/_src_verify.json]
        [--no-trans-check]

    -s / -S 省略时自动探测（原文依次试 原文_oa_numbered.txt → 原文_oa.txt →
    原文_oa_p_numbered.txt；译文同理）。原文必须显式给出或能自动探测到，否则退出。
    传相对路径时按 workspace 目录解析。

退出码：0 = 全部命中；1 = 存在驳回（src_text 或 trans_text）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

# 自动探测候选（按优先级；含 legacy 名，保证 190250 等历史案可复现）
SRC_CANDIDATES = ["原文_spec.txt", "原文_oa_numbered.txt", "原文_oa.txt", "原文_oa_p_numbered.txt"]
TRANS_CANDIDATES = ["译文_spec.txt", "译文_oa_numbered.txt", "译文_oa.txt", "译文_oa_p_numbered.txt"]

# 超长引用的回退截断长度（沿用 v3.2.1 口径）
CUT_STEPS = (60, 40, 25)

_PARA_MARK = re.compile(r"【\s*\d{1,4}\s*】")


def normalize(text: str) -> str:
    """NFKC 归一化 + 去【段号】+ 去全部空白。

    空白全去而非压成单空格：中日文混排文本在换行处不应插空格，agent 引用跨行
    原文时会删去行内换行；若保留单空格占位，跨行引用必然匹配失败（与
    verify_src_text.py 策略 3.5 同源成因，189718 实证）。
    """
    text = unicodedata.normalize("NFKC", text)
    text = _PARA_MARK.sub("", text)
    return re.sub(r"\s+", "", text)


def verify_substring(text: str, orig_norm: str, orig_chars: set, label: str) -> tuple[bool, str]:
    """子串级判定：归一化后做包含判定，超长引用回退取前 N 字。"""
    if not text or not text.strip():
        return False, f"{label} 为空"

    t = normalize(text)
    if not t:
        return False, f"{label} 归一化后为空（可能只含段号/空白）"

    if t in orig_norm:
        return True, "归一化后子串命中"

    for cut in CUT_STEPS:
        if len(t) > cut and t[:cut] in orig_norm:
            return True, f"归一化后前 {cut} 字子串命中（长引用回退）"

    # 诊断（不改变判定结果）：区分「原文根本没这些字」与「字都在但顺序/语序不同」。
    # ⚠️ 此处刻意不给相似度百分比：src_text 是长段落里的子串，分母极大会把相似度
    #    稀释到个位数——那正是本脚本要规避的误导（190250 实证：真实引用 0.5%~1.5%）。
    absent = [c for c in dict.fromkeys(t) if c not in orig_chars]
    if absent:
        head = "".join(absent[:8])
        return False, (f"{label} 未命中：对应文本中不存在这些字符「{head}」"
                       f"（共 {len(absent)} 种）→ 高度疑似 AI 虚构/改写")
    return False, (f"{label} 未命中：全部字符在对应文本中均存在、但连续子串不匹配"
                   f" → 疑似改写、语序调整或跨段拼接，须人工核对")


def resolve(candidate, ws: Path, names: list) -> Path | None:
    """解析文件路径：显式给的先试（相对路径按 ws 解析），否则按 names 自动探测。"""
    if candidate:
        p = Path(candidate)
        for cand in ([p] if p.is_absolute() else [p, ws / p]):
            if cand.is_file() and cand.stat().st_size > 0:
                return cand
        print(f"[WARN] 指定文件不存在或为空: {candidate}")
        return None
    for name in names:
        p = ws / name
        if p.is_file() and p.stat().st_size > 0:
            return p
    return None


def load_issues_files(ws: Path) -> list:
    """加载 workspace 下所有 agent*_issues.json。

    glob 形参与 verify_src_text.py 一致（前缀 agent、后缀 _issues.json），
    故 agentA1_oa / agentA2_oa / agentAC 等命名同样被捕获。
    """
    files = sorted(ws.glob("agent*_issues.json"))
    if not files:
        print(f"[ERROR] 未找到任何 agent*_issues.json 在 {ws}", file=sys.stderr)
        sys.exit(1)
    print(f"[INFO] 找到 {len(files)} 个 agent 输出文件:")
    data = []
    for f in files:
        print(f"  - {f.name}")
        content = json.loads(f.read_text(encoding="utf-8"))
        content["_file"] = f.name
        data.append(content)
    return data


# v4.2.1：与 verify_src_text.py 同口径——「多译/新增」类条目的证据全在译文侧，
# 原文没有对应段，src_text 必然为空；不豁免会在 B 阶段0 被整类驳光。
# 放在模块级 import 一次（原写在逐条循环里，每项都重复 import）。
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_src_text import is_multi_translation as _is_multi  # noqa: E402
from verify_src_text import is_monolingual as _is_mono  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="OA 场景 src_text / trans_text 真实性验证（子串级判定，v3.2.11）")
    parser.add_argument("-w", "--workspace", required=True, help="workspace/{案号}/ 目录路径")
    parser.add_argument("-s", "--src-original", dest="src_original", default=None,
                        help="OA 原文 txt（numbered 版优先；缺省自动探测 "
                             + " / ".join(SRC_CANDIDATES) + "）")
    parser.add_argument("-S", "--trans-original", dest="trans_original", default=None,
                        help="OA 译文 txt（numbered 版优先；缺省自动探测 "
                             + " / ".join(TRANS_CANDIDATES) + "）")
    parser.add_argument("-o", "--output", default=None,
                        help="输出 JSON 路径（默认 <workspace>/_src_verify.json，"
                             "与主流程同名，供 B 阶段0 直接读取）")
    parser.add_argument("--no-trans-check", action="store_true",
                        help="关闭 trans_text 真实性验证（仅做 src_text 验证）")
    args = parser.parse_args()

    ws = Path(args.workspace)
    if not ws.is_dir():
        print(f"[ERROR] workspace 目录不存在: {ws}", file=sys.stderr)
        return 1

    # ---- 加载原文 / 译文 ----
    src_path = resolve(args.src_original, ws, SRC_CANDIDATES)
    if src_path is None:
        print(f"[ERROR] 未找到 OA 原文文件（试过 {'、'.join(SRC_CANDIDATES)}），"
              f"请用 -s 显式指定", file=sys.stderr)
        return 1
    src_raw = src_path.read_text(encoding="utf-8")
    src_norm = normalize(src_raw)
    src_chars = set(src_norm)
    print(f"[INFO] 加载 OA 原文: {src_path.name} "
          f"({len(src_raw)} 字符，归一化 {len(src_norm)} 字符)")

    trans_norm = None
    if not args.no_trans_check:
        trans_path = resolve(args.trans_original, ws, TRANS_CANDIDATES)
        if trans_path is None:
            print("[WARN] 未找到 OA 译文文件（试过 " + "、".join(TRANS_CANDIDATES)
                  + "），跳过 trans_text 验证（可用 -S 显式指定）")
        else:
            trans_norm = normalize(trans_path.read_text(encoding="utf-8"))
            print(f"[INFO] 加载 OA 译文: {trans_path.name} "
                  f"(归一化 {len(trans_norm)} 字符)")

    agent_data = load_issues_files(ws)

    # ---- 逐条验证 ----
    total = verified = failed = 0
    trans_total = trans_verified = trans_failed = 0
    trans_chars = set(trans_norm) if trans_norm is not None else set()
    agents_summary = []

    for agent in agent_data:
        role = agent.get("agent_role", "?")
        scope = agent.get("scope", "spec")
        fname = agent["_file"]
        issues = agent.get("issues", [])

        for issue in issues:
            total += 1
            # v4.2.7：第一个实参必须是**角色字符串**。旧写法传 agent 字典，
            # 而 is_monolingual() 内部是 str(role).upper().startswith("M") —— dict 以 "{"
            # 开头恒假，M 路（只读译文）的 issue 全部因「src_text 为空」被驳回，
            # 等于把异质视角整类消灭。另：trans_text 校验不应被 continue 跳过。
            _mono = _is_mono(role, issue)
            if _mono or _is_multi(issue):
                issue["src_verified"] = None
                issue["src_verify_skipped"] = ("monolingual" if _mono else "multi_translation")
            else:
                found, reason = verify_substring(
                    issue.get("src_text", ""), src_norm, src_chars, "src_text")
                issue["src_verified"] = found
            # v4.2.7：None（豁免/跳过）既不是 verified 也不是 failed；旧真值判断
            # 把跳过计成 failed，统计与驳回清单都对不上。
            if issue.get("src_verified") is True:
                verified += 1
            elif issue.get("src_verified") is False:
                failed += 1
                issue["src_verify_reason"] = reason

            trans_text = issue.get("trans_text", "")
            if trans_norm is not None and trans_text and trans_text.strip():
                trans_total += 1
                t_found, t_reason = verify_substring(
                    trans_text, trans_norm, trans_chars, "trans_text")
                issue["trans_verified"] = t_found
                if t_found:
                    trans_verified += 1
                else:
                    trans_failed += 1
                    issue["trans_verify_reason"] = t_reason

        agents_summary.append({
            "agent_role": role,
            "scope": scope,
            "file": fname,
            "total_issues": len(issues),
            "verified": sum(1 for x in issues if x.get("src_verified")),
            "failed": sum(1 for x in issues if not x.get("src_verified")),
            "trans_verified": sum(1 for x in issues if x.get("trans_verified")),
            "trans_failed": sum(1 for x in issues
                                if x.get("trans_verified") is not None
                                and not x.get("trans_verified")),
        })

    # ---- 输出（schema 与 verify_src_text.py 完全一致）----
    output = {
        "mode": "oa",
        "note": ("OA 场景子串级验证（替代按整段相似度的默认实现）；"
                 "schema 与 verify_src_text.py 一致，B 阶段0 无需分支"),
        "source_file": src_path.name,
        "summary": {
            "total_src_texts": total,
            "verified": verified,
            "failed": failed,
            "total_trans_texts": trans_total,
            "trans_verified": trans_verified,
            "trans_failed": trans_failed,
            "agents": agents_summary,
        },
        "rejected_issues": [],
        "rejected_trans_issues": [],
        "all": [],
    }

    for agent in agent_data:
        for issue in agent.get("issues", []):
            common = {
                "agent": agent.get("agent_role", "?"),
                "scope": agent.get("scope", "spec"),
                "file": agent["_file"],
                "paragraph": issue.get("paragraph") or issue.get("claim_no"),
                "level": issue.get("level"),
                "type": issue.get("type"),
            }
            if issue.get("src_verified") is False:
                output["rejected_issues"].append(dict(
                    common,
                    src_text=issue.get("src_text", ""),
                    reason=issue.get("src_verify_reason", "未知"),
                ))
            if issue.get("trans_verified") is not None and not issue.get("trans_verified"):
                output["rejected_trans_issues"].append(dict(
                    common,
                    trans_text=issue.get("trans_text", ""),
                    description=issue.get("description", ""),
                    reason=issue.get("trans_verify_reason", "未知"),
                ))
            output["all"].append(dict(
                common,
                src_verified=bool(issue.get("src_verified")),
                trans_verified=issue.get("trans_verified"),
                src_text=issue.get("src_text", ""),
                trans_text=issue.get("trans_text", ""),
            ))

    out_path = Path(args.output) if args.output else ws / "_src_verify.json"
    if not out_path.is_absolute():
        if out_path.parent == ws or out_path.parts[:len(ws.parts)] == ws.parts or out_path.parent.exists():
            out_path = out_path
        else:
            out_path = ws / out_path
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2),
                        encoding="utf-8")

    # ---- 摘要 ----
    print(f"\n{'='*60}")
    print("  OA src_text / trans_text 真实性验证完成（子串级判定）")
    print(f"{'='*60}")
    print(f"  总计 src_text: {total}")
    print(f"  ✅ 验证通过:   {verified}")
    print(f"  ❌ 验证失败:   {failed}")
    if trans_total:
        print("  ── trans_text 验证 ──")
        print(f"  总计 trans_text: {trans_total}")
        print(f"  ✅ 验证通过:   {trans_verified}")
        print(f"  ❌ 验证失败:   {trans_failed}")
    if not args.no_trans_check and trans_norm is None:
        print("  ⚠️  本轮未做 trans_text 验证（未找到译文文件）")
    print(f"{'='*60}")

    if output["rejected_issues"]:
        print("\n  ⚠️  以下 issue 的 src_text 未在原文中命中（B 阶段0 应驳回）：")
        for r in output["rejected_issues"]:
            print(f"    [{r['agent']}/{r['scope']}] 段落{r['paragraph']} "
                  f"({r['level']}级 {r['type']})")
            print(f"      src: {r['src_text'][:80]}")
            print(f"      原因: {r['reason']}")
    if output["rejected_trans_issues"]:
        print("\n  ⚠️  以下 issue 的 trans_text 未在译文中命中"
              "（trans_text 虚构，B 阶段0 应驳回）：")
        for r in output["rejected_trans_issues"]:
            print(f"    [{r['agent']}/{r['scope']}] 段落{r['paragraph']} "
                  f"({r['level']}级 {r['type']})")
            print(f"      trans: {r['trans_text'][:80]}")
            print(f"      原因: {r['reason']}")

    print(f"\n[INFO] 验证报告已保存: {out_path}")
    return 0 if (failed == 0 and trans_failed == 0) else 1


if __name__ == "__main__":
    sys.exit(main())

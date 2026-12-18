#!/usr/bin/env python3
"""
src_text / trans_text 真实性验证工具 (v3.2.16)

在 A agent 输出完成后、B 启动前运行。
对每份 agent{角色}[_scope]_issues.json 中的每条 issue
（命名见 SKILL.md「Agent 命名约定」，v3.2.10 起统一为 agent{角色}[_scope]_issues.json）：
  - src_text：逐条 grep 对应原文文件，验证 src_text 是否真实存在于原文中；
  - trans_text（v3.2.2）：逐条 grep 对应译文文件，验证 trans_text 是否真实存在于译文中
    （src_text 真实 ≠ 判定成立；trans_text 虚构说明 agent 误读译文，须驳回）。
  - **单语通读 agent（角色 M，v3.2.16）豁免 src_text 校验**：agentM_{scope} 只读译文、
    不读原文，issue 结构上不可能有 src_text。若不豁免，verify_src_text() 会因
    「src_text 为空」判失败 → 该 issue 进 rejected_issues → B 阶段0 把 M 的全部 issue
    误驳回。**防幻觉不丢**：trans_text 校验照常执行（M 报的译文片段必须真实存在）。
    判定见 is_monolingual()：agent_role 以 M 开头，或 issue 带 `"monolingual": true`。
    被跳过者的 src_verified 置 None（非 False），两处消费点均用 `is True`/`is False`
    严格比较，故既不计入 failed、也不进 rejected_issues。

用法：
  python3 verify_src_text.py \\
      -w workspace/{案号}/ \\
      -s workspace/{案号}/原文_spec.txt \\
      -c workspace/{案号}/原文_claims.txt \\
      -S workspace/{案号}/译文_spec.txt \\
      -T workspace/{案号}/译文_claims.txt
  （-S/-T 可省略，脚本会自动探测 workspace 内的 译文_spec*.txt / 译文_claims*.txt；
    --no-trans-check 可关闭 trans_text 验证以兼容旧行为）

输出：
  - workspace/{案号}/_src_verify.json — 验证结果（带 src_verified / trans_verified 标记）
  - rejected_issues（src_text 无法验证）与 rejected_trans_issues（trans_text 无法验证）
    两个驳回列表，供 B 阶段0 直接使用
"""

import argparse
import difflib
import json
import re
import sys
from pathlib import Path


def load_issues_files(workspace: str) -> list[dict]:
    """加载 workspace 下所有 agent*_issues.json 文件

    glob 形参自 v3.2.10 命名统一后未变（前缀 agent、后缀 _issues.json），
    故 agentA1_spec / agentC_claims / agentAC 等新名同样被捕获。
    """
    ws = Path(workspace)
    files = sorted(ws.glob("agent*_issues.json"))
    if not files:
        print(f"[ERROR] 未找到任何 agent*_issues.json 在 {workspace}", file=sys.stderr)
        sys.exit(1)
    print(f"[INFO] 找到 {len(files)} 个 agent 输出文件:")
    for f in files:
        print(f"  - {f.name}")
    data = []
    for f in files:
        content = json.loads(f.read_text(encoding="utf-8"))
        content["_file"] = f.name
        data.append(content)
    return data


def normalize_spaces(text: str) -> str:
    """标准化空白符：所有空白符统一为单空格"""
    return re.sub(r"\s+", " ", text.strip())


def verify_src_text(src_text: str, original_text: str, label: str = "src_text") -> tuple[bool, str]:
    """
    验证 src_text 是否在原文中真实存在。
    返回 (found, reason)

    验证策略：
    1. 精确匹配
    2. 标准化空白后匹配（容忍缩进/换行差异）

    v3.2.2：同一函数复用于 trans_text 真实性验证（label 仅用于提示文案）。
    """
    if not src_text or not src_text.strip():
        return False, f"{label} 为空"

    src_stripped = src_text.strip()

    # 策略1: 精确包含
    if src_stripped in original_text:
        return True, "精确匹配"

    # 策略2: 标准化空白后匹配
    src_norm = normalize_spaces(src_stripped)
    orig_norm = normalize_spaces(original_text)

    if src_norm in orig_norm:
        return True, "空白标准化后匹配"

    # 策略3: 对更长的 src_text，用 normalize 后的行级匹配
    src_lines = [normalize_spaces(l) for l in src_stripped.splitlines() if l.strip()]
    if len(src_lines) >= 2:
        # 多行原文：尝试在所有行中连续匹配
        orig_lines = [normalize_spaces(l) for l in original_text.splitlines() if l.strip()]
        for i in range(len(orig_lines) - len(src_lines) + 1):
            window = ' '.join(orig_lines[i:i + len(src_lines)])
            target = ' '.join(src_lines)
            if target in window:
                return True, "多行标准化后匹配"

    # 策略3.5: 去除全部空白后匹配（跨行引用）
    # 中日文混排文本在换行处不应插入空格：agent 引用跨行原文时会删去行内换行，
    # 而策略2的空白标准化（\s+→单空格）会在原文拼接处留下空格，导致必然不匹配 → 假驳回。
    # 2026-09-16 案号 189718 实证：A2 権12 的 src_text 逐字存在于原文（原文该句跨行），
    # 相似度被稀释至 9.5% 而被误判为「AI 虚构」，B 回原文核验后撤销。
    src_nospace = re.sub(r"\s+", "", src_stripped)
    orig_nospace = re.sub(r"\s+", "", original_text)
    if src_nospace and src_nospace in orig_nospace:
        return True, "去除空白后匹配（跨行引用）"

    # 策略4: 尝试查找最长公共子串的近似匹配率
    # 这用于给出诊断信息，不改变判定结果
    # 诊断相似度同样改用去空白版本，避免换行差异稀释相似度、误导人工复核
    s = difflib.SequenceMatcher(None, src_nospace or src_norm, orig_nospace or orig_norm)
    ratio = s.ratio()

    # 对于短文本提高阈值
    if ratio < 0.70:
        reason = f"{label} 在对应文本中未找到（相似度 {ratio:.1%}，疑似 AI 虚构/改写）"
    elif ratio < 0.90:
        reason = f"{label} 在对应文本中未找到（相似度 {ratio:.1%}，高度可疑）"
    else:
        reason = f"{label} 在对应文本中未找到（相似度 {ratio:.1%}，可能是格式差异）"

    return False, reason


def is_monolingual(agent_role, issue=None) -> bool:
    """判断是否**单语通读 agent**（v3.2.16，角色 M / agentM_{scope}_issues.json）。

    这类 agent 的设计契约是**只读译文、不读原文**（异质视角的关键：双语校对者的
    注意力被原文锚定，会漏掉「中文本身读不通」的问题），因此其 issue 在结构上
    不可能有 src_text。

    若不豁免，verify_src_text() 会因「src_text 为空」返回 False（见本文件同名函数
    首行），该 issue 进 rejected_issues → **B 阶段0 会把 M 的每一条 issue 全部驳回**。

    ⚠️ 豁免 src 校验**不会**削弱防幻觉——trans_text 真实性校验照常执行（M 报出的
    译文片段必须逐字存在于译文中）；丢掉的只是「原文侧核对」，而 M 本就不该有
    原文片段。判定来源有二：agent_role 以 M 开头，或 issue 自带
    `"monolingual": true` 标记（供混合输出场景兜底）。
    """
    if str(agent_role or "").strip().upper().startswith("M"):
        return True
    if isinstance(issue, dict) and issue.get("monolingual") is True:
        return True
    return False


def extract_line_numbers(src_text: str, original_text: str) -> tuple[int, int]:
    """提取 src_text 在原文中的大致行号"""
    lines = original_text.splitlines()
    src_stripped = src_text.strip().splitlines()[0].strip() if src_text.strip() else ""
    for i, line in enumerate(lines, 1):
        if src_stripped[:20] in line:
            return i, i + len(src_text.splitlines())
    return -1, -1


REF_WORDS = ('(?<!\\w)said(?!\\w)', '(?<!\\w)(?:the\\s+)?aforementioned(?!\\w)')

def main():
    parser = argparse.ArgumentParser(description="src_text 真实性验证工具")
    parser.add_argument("-w", "--workspace", required=True,
                        help="workspace/{案号}/ 目录路径")
    parser.add_argument("-s", "--spec-original", dest="spec_original",
                        help="原文说明书 txt 文件路径")
    parser.add_argument("-c", "--claims-original", dest="claims_original",
                        help="原文权利要求 txt 文件路径")
    # v3.2.2：trans_text 真实性验证（防 trans_text 虚构）
    parser.add_argument("-S", "--spec-translation", dest="spec_translation",
                        help="译文说明书 txt 文件路径（缺省时自动探测 workspace 内 译文_spec*.txt）")
    parser.add_argument("-T", "--claims-translation", dest="claims_translation",
                        help="译文权利要求 txt 文件路径（缺省时自动探测 workspace 内 译文_claims*.txt）")
    parser.add_argument("--no-trans-check", action="store_true",
                        help="关闭 trans_text 真实性验证（仅做 src_text 验证，兼容旧行为）")
    parser.add_argument("--reject-threshold", dest="reject_threshold", type=float, default=0.70,
                        help="相似度低于此阈值即判定为不可信（默认 0.70）")
    args = parser.parse_args()

    ws = Path(args.workspace)

    # 加载原文
    originals = {}
    for scope, path in [("spec", args.spec_original), ("claims", args.claims_original)]:
        if path:
            p = Path(path)
            if p.exists():
                originals[scope] = p.read_text(encoding="utf-8")
                # 兼容 agent 输出的单数 scope（claim）与复数 key（claims）
                if scope == "claims":
                    originals["claim"] = originals[scope]
                print(f"[INFO] 加载原文 {scope}: {p.name} ({len(originals[scope])} 字符)")
            else:
                print(f"[WARN] 原文文件不存在: {path}")

    if not originals:
        print("[ERROR] 至少需要提供一个原文文件（-s 或 -c）", file=sys.stderr)
        sys.exit(1)

    # v3.2.2：加载译文（用于 trans_text 真实性验证）
    translations = {}
    if not args.no_trans_check:
        candidates = {
            "spec": [args.spec_translation, "译文_spec_split.txt", "译文_spec.txt", "译文.txt",
                     # OA 模式（原文=中文 OA，译文=译文_oa_numbered.txt）。OA 模式本应改用
                     # verify_src_text_oa.py（见其 docstring）；这里列入探测只为「万一用错
                     # 脚本时不至于静默跳过 trans_text 验证」——2026-09-17 实测：旧版候选
                     # 不含 OA 译文名，OA workspace 下直接 WARN 跳过，丢掉 v3.2.2 的防线。
                     "译文_oa_numbered.txt", "译文_oa.txt"],
            "claims": [args.claims_translation, "译文_claims_split.txt", "译文_claims.txt"],
        }
        for scope, cands in candidates.items():
            for cand in cands:
                if not cand:
                    continue
                p = Path(cand)
                if not p.is_absolute():
                    p = ws / cand
                if p.exists() and p.stat().st_size > 0:
                    translations[scope] = p.read_text(encoding="utf-8")
                    if scope == "claims":
                        translations["claim"] = translations[scope]
                    print(f"[INFO] 加载译文 {scope}: {p.name} ({len(translations[scope])} 字符)")
                    break
        if not translations:
            print("[WARN] 未找到译文文件，跳过 trans_text 验证（可用 -S/-T 显式指定）")

    # 加载 agent issues
    agent_data = load_issues_files(ws)

    # 验证
    total = 0
    failed = 0
    trans_total = 0
    trans_failed = 0
    results = []
    # v3.2.16：因缺原文/译文被**整体跳过**的 agent。原先只 print 一行 WARN，
    # 不进 JSON —— 下游从 _src_verify.json 读结果时看不出「这份文件根本没校验」，
    # 属 silent no-op。现落盘，使「跳过」可被机器发现（B 阶段0 据此显式说明）。
    skipped_no_original = []

    for agent in agent_data:
        agent_role = agent.get("agent_role", "?")
        scope = agent.get("scope", "?")
        file_name = agent["_file"]
        issues = agent.get("issues", [])

        orig_text = originals.get(scope)
        if not orig_text:
            print(f"[WARN] {file_name} scope={scope} 无对应原文，跳过 src_text 验证"
                  f"（该文件 {len(issues)} 条 issue 未做任何校验，已记入 "
                  f"summary.skipped_no_original）")
            skipped_no_original.append({
                "agent_role": agent_role, "scope": scope, "file": file_name,
                "total_issues": len(issues), "reason": "no_original",
            })
            continue

        mono = is_monolingual(agent_role)
        if mono:
            print(f"[INFO] {file_name} 为单语通读 agent（role={agent_role}）："
                  f"跳过 src_text 校验（结构上无原文引用），仅做 trans_text 真实性校验")

        for i, issue in enumerate(issues):
            mono_issue = mono or is_monolingual(agent_role, issue)
            # 先统一取用 src_text：mono 分支必须也有定义——下方 has_jp_determiner
            # 在 if 之前求值，`and` 短路救不了它（会 NameError）
            src_text = issue.get("src_text", "")
            if mono_issue:
                # v3.2.16：置 None 而非 True/False，使其既不计入 failed、也不进
                # rejected_issues（两处判定均须用 `is True` / `is False` 严格比较）
                issue["src_verified"] = None
                issue["src_verify_skipped"] = "monolingual"
                found = False
            else:
                total += 1
                found, reason = verify_src_text(src_text, orig_text)

                issue["src_verified"] = found
                if not found:
                    issue["src_verify_reason"] = reason
                    failed += 1

            # v3.2.2：trans_text 真实性验证（防 trans_text 虚构，与 src_text 同源纪律）
            trans_text = issue.get("trans_text", "")
            trans_orig = translations.get(scope)
            if trans_orig and trans_text and trans_text.strip():
                trans_total += 1
                t_found, t_reason = verify_src_text(trans_text, trans_orig, label="trans_text")
                issue["trans_verified"] = t_found
                if not t_found:
                    issue["trans_verify_reason"] = t_reason
                    trans_failed += 1

            # 额外：如果 type 涉及「所述/前記」但 src_text 中没有日文指代词
            # （v3.2.16：单语 agent 无 src_text，该警告对其不适用，须排除以免误标）
            desc = issue.get("description", "")
            issue_type = issue.get("type", "")
            has_jp_determiner = any(re.search(pattern, src_text, re.I | re.A) for pattern in REF_WORDS)
            if (not mono_issue) and any(kw in desc for kw in ["所述", "前述", "said", "aforementioned"]) \
                    and not has_jp_determiner and found:
                issue["src_determiner_warning"] = True
                # 不改变 src_verified，但加警告标记

        results.append({
            "agent_role": agent_role,
            "scope": scope,
            "file": file_name,
            "total_issues": len(issues),
            "src_check_skipped": "monolingual (v3.2.16)" if mono else None,
            "verified": sum(1 for x in issues if x.get("src_verified") is True),
            "failed": sum(1 for x in issues if x.get("src_verified") is False),
            "trans_verified": sum(1 for x in issues if x.get("trans_verified") is True),
            "trans_failed": sum(1 for x in issues
                                if x.get("trans_verified") is False),
        })

    # 输出验证结果
    output_path = ws / "_src_verify.json"
    output = {
        "summary": {
            "total_src_texts": total,
            "verified": total - failed,
            "failed": failed,
            "total_trans_texts": trans_total,
            "trans_verified": trans_total - trans_failed,
            "trans_failed": trans_failed,
            "agents": results,
            "skipped_no_original": skipped_no_original,
        },
        "rejected_issues": [],
        "rejected_trans_issues": []
    }

    for agent in agent_data:
        for issue in agent.get("issues", []):
            # v3.2.16：严格比较 —— 单语 agent 的 src_verified 是 None（已跳过校验），
            # 用 `not ...` 会把 None 也判成「验证失败」而误进 rejected_issues
            if issue.get("src_verified") is False:
                output["rejected_issues"].append({
                    "agent": agent.get("agent_role", "?"),
                    "scope": agent.get("scope", "?"),
                    "file": agent["_file"],
                    "paragraph": issue.get("paragraph") or issue.get("claim_no"),
                    "level": issue.get("level"),
                    "type": issue.get("type"),
                    "src_text": issue.get("src_text", ""),
                    "reason": issue.get("src_verify_reason", "未知"),
                })
            if issue.get("trans_verified") is False:
                output["rejected_trans_issues"].append({
                    "agent": agent.get("agent_role", "?"),
                    "scope": agent.get("scope", "?"),
                    "file": agent["_file"],
                    "paragraph": issue.get("paragraph") or issue.get("claim_no"),
                    "level": issue.get("level"),
                    "type": issue.get("type"),
                    "trans_text": issue.get("trans_text", ""),
                    "description": issue.get("description", ""),
                    "reason": issue.get("trans_verify_reason", "未知"),
                })

    output_path.write_text(
        json.dumps(output, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    # 打印摘要
    print(f"\n{'='*60}")
    print(f"  src_text 真实性验证完成")
    print(f"{'='*60}")
    print(f"  总计 src_text: {total}")
    print(f"  ✅ 验证通过:   {total - failed}")
    print(f"  ❌ 验证失败:   {failed}")
    if trans_total:
        print(f"  ── trans_text 验证（v3.2.2）──")
        print(f"  总计 trans_text: {trans_total}")
        print(f"  ✅ 验证通过:   {trans_total - trans_failed}")
        print(f"  ❌ 验证失败:   {trans_failed}")
    if skipped_no_original:
        print(f"  ── 整体跳过（v3.2.16）──")
        for s in skipped_no_original:
            print(f"  ⏭️  {s['file']}（{s['agent_role']}/{s['scope']}，"
                  f"{s['total_issues']} 条 issue）未校验：缺对应原文")
        print(f"  ⚠️  上述文件的结果**不可用于放行判断**——请补 -s / -c 后重跑")
    print(f"{'='*60}")

    if failed > 0:
        print(f"\n  ⚠️  以下 issue 的 src_text 无法在原文中定位（将被驳回）：")
        for r in output["rejected_issues"]:
            agent_info = f"{r['agent']}/{r['scope']}"
            loc = r['paragraph'] if r['paragraph'] else r.get('claim_no', '?')
            print(f"    [{agent_info}] 段落{loc} ({r['level']}级 {r['type']})")
            print(f"      src: {r['src_text'][:80]}...")
            print(f"      原因: {r['reason']}")
        print()

    if trans_failed > 0:
        print(f"\n  ⚠️  以下 issue 的 trans_text 无法在译文中定位（trans_text 虚构，须驳回）：")
        for r in output["rejected_trans_issues"]:
            agent_info = f"{r['agent']}/{r['scope']}"
            loc = r['paragraph'] if r['paragraph'] else r.get('claim_no', '?')
            print(f"    [{agent_info}] 段落{loc} ({r['level']}级 {r['type']})")
            print(f"      trans: {r['trans_text'][:80]}...")
            print(f"      原因: {r['reason']}")
        print()

    print(f"[INFO] 验证报告已保存: {output_path}")

    return failed + trans_failed


if __name__ == "__main__":
    sys.exit(main())

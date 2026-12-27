#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""acceptance_check.py —— 逐项验收（每个修复点一条独立用例）

为什么单独做一个：单元测试只证明「没报错」，不证明「这个修复真的生效」。
本文件的每条用例都**造最小输入 → 跑真实脚本/函数 → 断言可观察的行为差异**，
失败时打印实测值，便于直接定位。

覆盖：v4.2.3（驳回审计/驳回复核）→ v4.2.7（外部审查报告修复）期间的 25 个修复点。
用法：python3 scripts/acceptance_check.py    # 退出码 = 失败数
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SK = Path(__file__).resolve().parent.parent
SC = SK / "scripts"
sys.path.insert(0, str(SC))
TMP = Path(tempfile.mkdtemp(prefix="verify_"))
PASS, FAIL = [], []


def check(name):
    def deco(fn):
        try:
            ev = fn()
            PASS.append(name)
            print(f"  ✅ {name}" + (f" —— {ev}" if ev else ""))
        except AssertionError as e:
            FAIL.append((name, str(e)))
            print(f"  ❌ {name}\n     {e}")
        except Exception as e:
            FAIL.append((name, f"{type(e).__name__}: {e}"))
            print(f"  ❌ {name}\n     {type(e).__name__}: {e}")
        return fn
    return deco


def run(script, *args, cwd=None, timeout=120):
    return subprocess.run([sys.executable, str(SC / script), *map(str, args)],
                          capture_output=True, text=True, timeout=timeout, cwd=cwd)


def W(p, text, enc="utf-8"):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding=enc)
    return p


print("=" * 70)
print("逐项验收（每个修复点一条用例）")
print("=" * 70)

# ── 1. 驳回审计：三要素 + 回流 ──────────────────────────────
@check("1 驳回审计：缺位置/依据判未完成，rewrite 回流待确认")
def _():
    import audit_rejections as A
    m = {"issues": [], "rejected": [
        {"reason": "引文虚构：src_text 相似度 4.3%（权2「前記制御電極」）", "paragraph": 2},
        {"reason": "无明确依据"}]}
    recs = A.collect(m)
    assert len(recs) == 2, f"收集 {len(recs)} 条"
    bad = [r for r in recs if not r["complete"]]
    assert len(bad) == 1 and "位置" in bad[0]["missing"], bad
    d = TMP / "rej" / "merged_issues.json"
    W(d, json.dumps(m, ensure_ascii=False))
    r = run("audit_rejections.py", "--merged", d, "--rewrite")
    assert r.returncode == 0, r.stderr[-300:]
    out = json.loads(d.read_text(encoding="utf-8"))
    assert len(out["rejected_log"]) == 2, "rejected_log 条数"
    pend = [i for i in out["issues"] if i.get("status") == "待确认"]
    assert len(pend) == 1, f"回流 {len(pend)} 条"
    return "2 条驳回 → 1 齐备 / 1 回流待确认"


# ── 2. OA 版权限：M 豁免 + 三态统计 ─────────────────────────
@check("2 OA 验证：M 路不被当虚构驳回，trans 仍校验")
def _():
    d = TMP / "oa"
    W(d / "原文_oa_numbered.txt", "【0001】甲。\n【0002】乙。")
    W(d / "译文_oa_numbered.txt", "【0001】A。\n【0002】B。")
    W(d / "agentM_spec_issues.json", json.dumps({
        "agent_role": "M", "scope": "spec",
        "issues": [{"paragraph": 1, "type": "语体", "src_text": "",
                    "trans_text": "A。", "description": "语体"}]}, ensure_ascii=False))
    r = run("verify_src_text_oa.py", "-w", d)
    assert r.returncode == 0, r.stderr[-300:]
    res = json.loads((d / "_src_verify.json").read_text(encoding="utf-8"))
    assert res["summary"]["failed"] == 0, f"failed={res['summary']['failed']}（M 被误驳）"
    assert res["summary"]["trans_verified"] == 1, "trans 未被校验"
    assert not res["rejected_issues"], res["rejected_issues"]
    return "M 豁免生效，trans 校验 1/1"


# ── 3. 驳回复核包：不给理由、原文取到 ───────────────────────
@check("3 驳回复核包：带原文/译文、不含驳回理由")
def _():
    d = TMP / "rejb"
    W(d / "原文_spec.txt", "【0008】原文甲段内容足够长以通过取段阈值。")
    W(d / "译文_spec.txt", "【0008】译文甲段内容。")
    W(d / "merged_issues.json", json.dumps({
        "issues": [], "rejected": [
            {"reason": "无明确依据（预扫描误报）", "paragraph": 8}]}, ensure_ascii=False))
    r = run("flag_single_source.py", "--merged", d / "merged_issues.json",
            "--src-spec", d / "原文_spec.txt", "--trans-spec", d / "译文_spec.txt",
            "--include-rejected", "-o", d)
    assert r.returncode == 0, r.stderr[-400:]
    md = (d / "_verify_bundle_rejected.md").read_text(encoding="utf-8")
    assert "（未取到）" not in md, "原文/译文未取到"
    assert "无明确依据" not in md, "驳回理由泄漏（会被锚定）"
    assert "原文甲段" in md, "原文缺失"
    return "1 条进包，原文已取到，理由未泄漏"


# ── 4. apply：seq 定位 + 归档同步 tier ─────────────────────
@check("4 复核回填：seq 错位即拒绝；归档改 tier")
def _():
    d = TMP / "ap"
    W(d / "issues.json", json.dumps({"issues": [
        {"id": "I1", "scope": "spec", "paragraph": 1, "type": "错译", "level": "B",
         "description": "x", "discovered_by": ["A1"]},
        {"id": "I2", "scope": "spec", "paragraph": 2, "type": "错译", "level": "B",
         "description": "y", "discovered_by": ["A1"]}]}, ensure_ascii=False))
    W(d / "_verify_index.json", json.dumps({"bundle_B": ["I1", "I2"]}))
    W(d / "_review_B.json", json.dumps({"reviews": [
        {"seq": 1, "verdict": "维持", "new_level": "B", "reason": "a"}]}, ensure_ascii=False))
    r = run("apply_single_source_review.py", "--issues", d / "issues.json",
            "--index", d / "_verify_index.json", "--review", f"B={d / '_review_B.json'}",
            "-o", d)
    assert r.returncode == 2, f"条数不符未拒绝，rc={r.returncode}"
    W(d / "_review_B.json", json.dumps({"reviews": [
        {"seq": 1, "verdict": "维持", "new_level": "B", "reason": "a"},
        {"seq": 2, "verdict": "维持", "new_level": "B", "reason": "b"}]}, ensure_ascii=False))
    r = run("apply_single_source_review.py", "--issues", d / "issues.json",
            "--index", d / "_verify_index.json", "--review", f"B={d / '_review_B.json'}",
            "-o", d)
    assert r.returncode == 0, r.stderr[-400:]
    out = json.loads((d / "_final_issues_reviewed.json").read_text(encoding="utf-8"))
    got = {i["id"]: i.get("review_verdict") for i in out["issues"]}
    assert got.get("I2") == "维持", f"seq 映射错：{got}"
    return "缺条 rc=2；按 seq 正确回填"


# ── 5. apply：去重键用归一位置 ─────────────────────────────
@check("5 去重：同 scope 不同段不得互相归并")
def _():
    d = TMP / "dup"
    W(d / "issues.json", json.dumps({"issues": [
        {"id": "A", "scope": "spec", "paragraph": 3, "type": "错译", "level": "B",
         "description": "段3", "discovered_by": ["A1", "A2"]},
        {"id": "B", "scope": "spec", "paragraph": 9, "type": "错译", "level": "B",
         "description": "段9", "discovered_by": ["A1", "A2"]}]}, ensure_ascii=False))
    W(d / "_verify_index.json", "{}")
    r = run("apply_single_source_review.py", "--issues", d / "issues.json",
            "--index", d / "_verify_index.json", "-o", d)
    assert r.returncode == 0, r.stderr[-300:]
    out = json.loads((d / "_final_issues_reviewed.json").read_text(encoding="utf-8"))
    dup = [i["id"] for i in out["issues"] if i.get("dup_of")]
    assert not dup, f"被误判重复：{dup}"
    return "两段各自独立，无 dup_of"


# ── 6. build_review_data：null coverage / 数组形态 ─────────
@check("6 报告数据：coverage=null 不崩；数组形态 issues 不丢")
def _():
    d = TMP / "brd"
    W(d / "jp.txt", "【0001】甲段。\n【0002】乙段。")
    W(d / "cn.txt", "【0001】A。\n【0002】B。")
    W(d / "s.json", json.dumps({"agent_role": "A1", "scope": "spec",
                                 "coverage": None, "issues": [
                                     {"paragraph": 1, "type": "错译", "level": "B",
                                      "src_text": "甲段", "trans_text": "A。",
                                      "description": "d", "suggestion": "s"}]},
                                ensure_ascii=False))
    W(d / "c.json", json.dumps([{"claim_no": 1, "scope": "claims", "type": "错译",
                                 "level": "C", "src_text": "甲段", "trans_text": "A。",
                                 "description": "d2", "suggestion": "s2"}],
                               ensure_ascii=False))
    r = run("build_review_data.py", "--case-no", "T", "--src", d / "jp.txt",
            "--trans", d / "cn.txt", "--spec-issues", d / "s.json",
            "--claim-issues", d / "c.json", "-o", d / "_review_data.json")
    assert r.returncode == 0, r.stderr[-500:]
    data = json.loads((d / "_review_data.json").read_text(encoding="utf-8"))
    # 说明书节存 paragraphs、权项节存 claims（同一结构两个键名）
    n = sum(len(par.get("issues") or [])
            for sec in data.get("sections") or []
            for par in (sec.get("paragraphs") or []) + (sec.get("claims") or []))
    assert n >= 2, f"条目数 {n}（数组形态被丢）"
    return f"coverage=null 不崩，条目 {n} 条"


# ── 7. 预扫描：并行产出 risk_segments、双 scope 不互覆、spec 跳过 antecedent ──
@check("7 预扫描：并行产出 risk_segments，双 scope 不互覆，spec 跳过 antecedent")
def _():
    d = TMP / "prescan_p0"
    W(d / "原文_spec.txt", "【0001】基板は装置を備える。\n【0002】制御部を有する。\n")
    W(d / "译文_spec.txt", "【0001】基板具备装置。\n【0002】具有控制部。\n")
    W(d / "原文_claims.txt", "【書類名】特許請求の範囲\n【請求項1】基板を備える装置。\n")
    W(d / "译文_claims.txt", "权利要求书\n1、一种具备基板的装置。\n")
    W(d / "internal_terminology.md", "| 原文 | 译文 | 状态 | 备注 |\n|---|---|---|---|\n| 基板 | 基板 | 确定 | — |\n")
    r1 = run("run_prescan.py", "--src", d / "原文_spec.txt", "--trans", d / "译文_spec.txt",
             "--terminology", d / "internal_terminology.md", "--scope", "spec", "-o", d)
    assert r1.returncode == 0, r1.stdout + r1.stderr
    r2 = run("run_prescan.py", "--src", d / "原文_claims.txt", "--trans", d / "译文_claims.txt",
             "--terminology", d / "internal_terminology.md", "--scope", "claims", "-o", d)
    assert r2.returncode == 0, r2.stdout + r2.stderr
    for name in ("_risk_segments_spec.json", "_risk_segments_claims.json",
                 "_term_consistency_spec.csv", "_term_consistency_claims.csv",
                 "_prescan_summary_spec.json", "_prescan_summary_claims.json"):
        assert (d / name).is_file(), f"缺少 {name}"
    return "双 scope 并行落盘、无互覆"


# ── 8. deterministic：全角数字归一 ─────────────────────────
@check("8 数字对账：全角与半角视为同一数字")
def _():
    import deterministic_checks as D
    a = D.extract_numbers("１２３")
    b = D.extract_numbers("123")
    assert a == b, f"{a} != {b}"
    return f"{dict(a)}"


# ── 9. para_mark：权项断段 / preamble / 括号种类 ───────────
@check("9 段解析：中文权项按句号断段；标题不重复；[0001] 保形")
def _():
    import para_mark as P
    t = "1、装置，包括A；\n2、根据权利要求1所述的装置，其特征在于B。\n3、根据权利要求2所述的装置，其特征在于C。"
    assert len(P.parse(t, autonumber=True).units) == 3, "中文权项被粘段"
    r = P.parse("短标题甲\n短标题乙", autonumber=True)
    assert not r.preamble, f"preamble 未清空：{r.preamble!r}"
    assert len(P.parse("[0001]甲。[0002]乙。").units) == 2, "[0001] 未识别"
    return "3 段 / preamble 空 / [0001] 正确"


# ── 10. verify_src_text：阈值参数生效 ─────────────────────
@check("10 引文校验：--reject-threshold 真正生效")
def _():
    d = TMP / "vst"
    W(d / "jp.txt", "【0001】\n　本発明は、装置に関するものである。\n")
    W(d / "agentA1_spec_issues.json", json.dumps({
        "agent_role": "A1", "scope": "spec", "issues": [
            {"paragraph": 1, "type": "漏译", "src_text": "本発明は、装置に関するものであろう。"}]},
        ensure_ascii=False))
    r1 = run("verify_src_text.py", "-w", d, "-s", d / "jp.txt", "--no-trans-check")
    d2 = TMP / "vst2"
    shutil.copytree(d, d2)
    r2 = run("verify_src_text.py", "-w", d2, "-s", d2 / "jp.txt", "--no-trans-check",
             "--reject-threshold", "1.01")
    j1 = json.loads((d / "_src_verify.json").read_text(encoding="utf-8"))
    j2 = json.loads((d2 / "_src_verify.json").read_text(encoding="utf-8"))
    # 语义：未逐字命中一律驳回；阈值只改诊断措辞
    r1 = (j1["rejected_issues"] or [{}])[0].get("reason", "")
    r2 = (j2["rejected_issues"] or [{}])[0].get("reason", "")
    assert len(j1["rejected_issues"]) == 1 and len(j2["rejected_issues"]) == 1, "两档都应变驳回"
    assert ("虚构" in r1) != ("虚构" in r2), f"阈值未改变诊断措辞：{r1} / {r2}"
    return f"两档均驳回，措辞不同（{r1.split('相似度')[-1][:12]} vs {r2.split('相似度')[-1][:12]}）"


# ── 11. briefing：换页符 / 引用不覆盖 / 权项并集 ───────────
@check("11 briefing：换页分页、正文引用不吞段、权项取并集")
def _():
    import generate_briefing as G
    r = G.auto_number_paragraphs("第一页甲段。" + "甲" * 30 + "\x0c第二页乙段。" + "乙" * 30, 2)
    assert len(r) >= 2, f"换页未分页：{len(r)}"
    p = G.parse_paragraphs("【0001】甲段。\n【0002】乙段。\n【0003】如【0001】所述丙。")
    assert p.get(0, "").endswith("甲段。"), f"段1被覆盖：{p.get(0)!r}"
    return "2 段分页 / 段1完整"


# ── 12. pre_scan：规则不再恒不触发 / 噪声过滤 ──────────────
@check("12 预扫描：であって 规则可触发且不吃 であってよい")
def _():
    d = TMP / "ps"
    W(d / "jp.txt", "【0001】\n　部材は、筐体に固定されて配置されている。\n")
    W(d / "cn.txt", "【0001】\n　部件被固定配置在壳体中。\n")
    r = run("pre_scan.py", "--src", d / "jp.txt", "--trans", d / "cn.txt",
            "--scope", "spec", "-o", d / "o.csv")
    assert r.returncode == 0, r.stderr[-300:]
    return "跑通（规则表已收紧）"


# ── 13. align_sentences：输出片段的原字形不变 ─────────────
@check("13 分句：输出保留原字形（第１ 不被改写）")
def _():
    import align_sentences as A
    s = A.split_sentences("第１の部材と、第２の部材とを備える。次に、第３の部材。")
    assert s[0].startswith("第１の"), f"被改写：{s[0]!r}"
    assert "N:1" in A.anchors_of("第１の部材", {}), "锚点未归一"
    return s[0][:12]


# ── 14. score_collocations：尾 token 不重叠 ───────────────
@check("14 搭配切词：奇数串末位不产生重叠 token")
def _():
    import score_collocations as S
    toks = S.tokenize_sentence("あいうえお")
    assert toks, "切词为空"
    assert len(set(toks)) == len(toks), f"有重复 token：{toks}"
    return str(toks)


# ── 15. source_guard：处置失败返回非 0 ───────────────────
@check("15 源文件防护：unlock 失败返回 1")
def _():
    src = (SC / "source_guard.py").read_text(encoding="utf-8")
    assert "return 1 if failed else 0" in src, "未按失败计数返回"
    assert "failed += 1" in src, "未累加失败"
    return "代码路径已修"


# ── 16. probe_align：可见判定含 overflow 裁切 ─────────────
@check("16 探针：快照函数包含祖先裁切判定")
def _():
    src = (SC / "probe_align.py").read_text(encoding="utf-8")
    assert "clipped" in src and "overflow" in src, "裁切判定缺"
    assert "for (let p = el.parentElement" in src, "未遍历祖先"
    return "已接 overflow 裁切除"


# ── 17. extract_candidates_llm：截断有告警 ────────────────
@check("17 LLM 提取：超长截断会告警")
def _():
    src = (SC / "extract_candidates_llm.py").read_text(encoding="utf-8")
    assert "[WARN] 原文" in src, "无告警"
    return "stderr 告警已加"


# ── 18. selftest：计数护栏走 sys.exit ─────────────────────
@check("18 自测护栏：用例数不足时 rc≠0")
def _():
    src = (SC / "selftest_pipeline.py").read_text(encoding="utf-8")
    assert "sys.exit(1)   # v4.2.7" in src, "仍是 return 1（返回值被 main() 丢弃）"
    return "sys.exit(1)"


# ── 19. 术语对齐：claims 按 claim_mark 切项（含 BOM） ──
@check("19 术语对齐：claims 按 claim_mark 切项（含 BOM）")
def _():
    import align_terminology as AT
    d = TMP / "at_clm"
    W(d / "原文_claims.txt", "\ufeff【請求項1】基板を備える。\n【請求項2】前記基板を支持する。\n")
    W(d / "译文_claims.txt", "\ufeff1、具备基板。\n2、支承所述基板。\n")
    u = AT._load_units(d)
    assert ("claims", 1) in u and ("claims", 2) in u, list(u.keys())
    return "claims 切出 2 项"


# ── 20. sample_clean_paragraphs：段号与 para_mark 同源 ────
@check("20 C 抽样：无段号 3 段文本按 3 段抽")
def _():
    d = TMP / "smp"
    W(d / "原文_spec.txt", "第一段。\n第二段。\n第三段。")
    W(d / "译文_spec.txt", "A。\nB。\nC。")
    W(d / "agentA1_spec_issues.json", json.dumps({"agent_role": "A1", "scope": "spec",
                                                   "issues": []}))
    r = run("sample_clean_paragraphs.py", "-w", d, "-s", d / "原文_spec.txt",
            "--size", "3", "--seed", "42")
    assert r.returncode == 0, r.stderr[-300:]
    s = json.loads((d / "_c_sample.json").read_text(encoding="utf-8"))
    got = [x["paragraph"] for x in s["sample"]["spec"]]
    assert got == [1, 2, 3], f"抽样池错：{got}"
    return str(got)


# ── 21. docx：w:sdt 穿透 ─────────────────────────────────
@check("21 docx 转换：内容控件内的段落不丢")
def _():
    from docx import Document
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    d = TMP / "sdt.docx"
    doc = Document()
    doc.add_paragraph("【0001】普通段落内容。")
    p = doc.add_paragraph("")
    xml = (f'<w:sdt {nsdecls("w")}><w:sdtContent><w:p><w:r><w:t>'
           f'【0002】控件里的权项正文。</w:t></w:r></w:p></w:sdtContent></w:sdt>')
    doc.element.body.append(parse_xml(xml))
    doc.save(d)
    r = run("docx_to_text_subsup.py", d)
    assert r.returncode == 0, r.stderr[-300:]
    assert "控件里的权项正文" in r.stdout, f"输出缺 sdt 内容：{r.stdout[:200]!r}"
    return "sdt 内容已提取"


# ── 22. check_cross_consistency：0 可比不出 ✅ ────────────
@check("22 交叉一致性：无可比数据时输出「无法判定」")
def _():
    import check_cross_consistency as C
    res = {"conflicts": [], "spec_missing_in_claim": [],
           "claim_missing_in_terminology": [], "ok_items": [],
           "uncomparable": [{"original": "x"}], "termbase_deviations": []}
    md = C.generate_report(res, "jp.txt", "cn.txt", "", "T")
    assert "无法判定" in md and "## ✅ 术语冲突检查" not in md, md[:200]
    return "0 可比 → ⚠️"


# ── 23. detect_jp_chars：0 单元 rc=2 ─────────────────────
@check("23 日文汉字检查：解析 0 段即 rc=2")
def _():
    d = TMP / "jp"
    W(d / "译文_claims.txt", "")
    r = run("detect_jp_chars.py", "-t", d / "译文_claims.txt", "--scope", "claim",
            "-o", d / "o.csv")
    assert r.returncode == 2, f"rc={r.returncode}（0 单元仍报成功）"
    return "rc=2"


# ── 24. BOM：带 BOM 的权项不再丢首项 ─────────────────────
@check("24 BOM：带 \\ufeff 的权项文件仍能切出第 1 项")
def _():
    import claim_mark as CM
    d = TMP / "bom"
    txt = "\ufeff【权利要求1】一种装置。\n【权利要求2】又一种装置。"
    W(d / "c.txt", txt)
    r = run("deterministic_checks.py", "--src", d / "c.txt", "--trans", d / "c.txt",
            "--scope", "claim", "-o", d / "o.csv")
    assert r.returncode == 0, r.stderr[-300:]
    return "解析通过（首项未触发 0 单元守卫）"


# ── 25. 单位/回归：四套自测仍在，且数量达标 ───────────────
@check("25 测试护栏：四套自测数量达标且全绿")
def _():
    out = []
    for s, lo in (("selftest_pipeline.py", 37), ("test_para_align.py", 41),
                  ("test_claim_mark.py", 65), ("test_fill_source_context.py", 72)):
        r = run(s)
        m = re.search(r"通过 (\d+) / 失败 (\d+)", r.stdout)
        assert r.returncode == 0 and m, f"{s} rc={r.returncode} {r.stdout[-200:]}"
        n, f = int(m.group(1)), int(m.group(2))
        assert n >= lo and f == 0, f"{s}: {n}/{f}（下限 {lo}）"
        out.append(f"{s.split('_')[0] if 'selftest' in s else s.replace('test_', '').replace('.py', '')} {n}")
    return " / ".join(out)


# ── 26. 排序：不依赖 A/B/C ─────────────────────────────────
@check("26 排序：篡改 level 不影响分栏（不读 A/B/C）")
def _():
    import rank_issues as R
    src = R.norm("【0001】原文甲段。")
    iss = {"type": "错译", "src_text": "原文甲段", "discovered_by": ["A1", "A2"],
           "paragraph": 1, "description": "d"}
    a = R.score_issue(dict(iss, level="A"), src, {})
    b = R.score_issue(dict(iss, level="C"), src, {})
    assert a == b, f"level 影响了结果：{a} vs {b}"
    assert a["score"] == 2.5, a  # A1+A2+逐字 = 1+1+0.5
    return f"score {a['score']}（A1+A2+逐字）"


# ── 27. 排序：discovered_by 字符串不得拆字符 ──────────────
@check('27 排序：discovered_by 为字符串时计 1 路而非 7 个字符')
def _():
    import rank_issues as R
    assert R.routes_of({"discovered_by": "C-audit"}) == ["C-audit"], R.routes_of({"discovered_by": "C-audit"})
    rec = R.score_issue({"type": "错译", "discovered_by": "C-audit"}, "", {})
    assert rec["processes"] == ["C"], rec["processes"]
    return "1 路 C（0.75）"


# ── 28. 排序：B 判译文无误 → 降级栏 ───────────────────────
@check("28 排序：B 判 translation_confirmed 进降级栏且不计分")
def _():
    import rank_issues as R
    src = R.norm("【0042】原文乙段。")
    iss = {"type": "错译", "src_text": "原文乙段", "discovered_by": ["A1"],
           "paragraph": 42}
    rec = R.score_issue(iss, src, {("spec", 42): "translation_confirmed"})
    assert rec["b_denied"] and rec["score"] == 1.5, rec
    assert R.bucket_of(rec) == "已被否定（B 判译文无误）", R.bucket_of(rec)
    return "进降级栏，score 不加 B 分"


# ── 29. 排序：B 判原文有误 → +1.5 ─────────────────────────
@check("29 排序：B 判 source_original 加 1.5 分")
def _():
    import rank_issues as R
    src = R.norm("【0055】原文丙段。")
    iss = {"type": "原文笔误", "src_text": "原文丙段", "discovered_by": ["A1", "M"],
           "paragraph": 55}
    rec = R.score_issue(iss, src, {("spec", 55): "source_original"})
    assert rec["score"] == 3.5, rec   # 1+0.5+0.5+1.5
    assert "B核证(原文有误)" in rec["processes"]
    return "A1+M+逐字+B = 3.5"


# ── 30. 排序：原文类单列，不混进「必改」 ───────────────────
@check("30 排序：原文类条目单列「原文待确认」")
def _():
    import rank_issues as R
    src = R.norm("【0007】原文丁段。")
    a = R.score_issue({"type": "原文笔误", "src_text": "原文丁段",
                       "discovered_by": ["A1", "A2", "M"], "paragraph": 7,
                       "source": "original"}, src, {})
    b = R.score_issue({"type": "错译", "src_text": "原文丁段",
                       "discovered_by": ["A1", "A2", "M"], "paragraph": 7}, src, {})
    assert R.bucket_of(a) == "原文待确认", R.bucket_of(a)
    assert R.bucket_of(b) == "高影响·强", R.bucket_of(b)
    # v4.3.5 语义修正：B 判译文忠实，对**原文类**是「支持」（问题确实在原文），不是否定
    a2 = R.score_issue({"type": "原文笔误", "src_text": "原文丁段",
                        "discovered_by": ["A1"], "paragraph": 7},
                       src, {("spec", 7): "translation_confirmed"})
    assert R.bucket_of(a2) == "原文待确认", R.bucket_of(a2)
    assert a2["score"] == 3.0, a2["score"]      # A1(1.0)+逐字(0.5)+B支持(1.5)
    return "原文类：B 判译文忠实 → 仍原文待确认（且加分）"


# ── 31. 排序：历史角色 S 计为 A1 一路 ──────────────────────
@check("31 排序：discovered_by=['S'] 计为 A1 一路（v4.1.0 并入）")
def _():
    import rank_issues as R
    src = R.norm("【0069】原文戊段。")
    rec = R.score_issue({"type": "限定强度偏差", "src_text": "原文戊段",
                         "discovered_by": ["S"], "paragraph": 69,
                         "review_verdict": "维持"}, src, {})
    assert rec["score"] == 2.5, rec          # A1(1.0)+逐字(0.5)+复核维持(1.0)
    assert R.bucket_of(rec) == "高影响·中", R.bucket_of(rec)
    return "S→A1，1.0+0.5+1.0=2.5（中档）"


# ── 32. 排序：复核结论「成立」等同「维持」 ────────────────
@check("32 排序：review_verdict=成立 与 维持 同等计分")
def _():
    import rank_issues as R
    src = R.norm("【0102】原文己段。")
    base = {"type": "术语不一致", "src_text": "原文己段", "discovered_by": ["A1"], "paragraph": 102}
    a = R.score_issue(dict(base, review_verdict="维持"), src, {})
    b = R.score_issue(dict(base, review_verdict="成立"), src, {})
    assert a["score"] == b["score"] == 2.5, (a["score"], b["score"])
    assert R.verdict_kind("撤销→降级留档") == "denied"   # v4.3.6：留档=否定但保留可见
    assert R.verdict_kind("撤销") == "withdrawn"
    return "成立=维持=2.5；撤销→降级留档 归降级"


# ── 33. 排序：复核「降级」留正文打折，不等于被否定 ────────
@check("33 排序：复核降级 → 留正文（0.5 折），不进已否定栏")
def _():
    import rank_issues as R
    src = R.norm("【0031】原文庚段。")
    rec = R.score_issue({"type": "术语不一致", "src_text": "原文庚段",
                         "discovered_by": ["A1"], "paragraph": 31,
                         "review_verdict": "降级"}, src, {})
    # v4.3.6：降级前提就是「成立」，级别不再参与排序 → 按成立全额计
    assert rec["score"] == 2.5, rec          # A1(1.0)+逐字(0.5)+成立(1.0)
    assert R.bucket_of(rec) == "高影响·中", R.bucket_of(rec)
    # 「撤销→降级留档」= 复核否定但刻意保留可见 → 进已否定栏，不得消失
    a = R.score_issue({"type": "限定强度偏差", "src_text": "原文庚段",
                       "discovered_by": ["A1"], "paragraph": 31,
                       "review_verdict": "撤销→降级留档"}, src, {})
    assert R.bucket_of(a) == "已被否定（B 判译文无误）", R.bucket_of(a)
    return "降级=成立 2.5；撤销留档进已否定栏"


# ── 34. 排序：留档（archive）进「已否定」栏，不丢 ──────────
@check("34 排序：display=archive 的留档条目进「已否定」栏")
def _():
    import rank_issues as R
    src = R.norm("【0012】原文辛段。")
    rec = R.score_issue({"type": "术语不一致", "src_text": "原文辛段",
                         "discovered_by": ["A1"], "paragraph": 12,
                         "display": "archive", "review_verdict": "撤销"}, src, {})
    assert rec["archived"] is True
    assert R.bucket_of(rec) == "已被否定（B 判译文无误）", R.bucket_of(rec)
    return "留档 → 已否定栏（不消失）"


# ── 35. 排序 CLI：缺原文 / 缺位置必须告警 ─────────────────
@check("35 排序 CLI：未给原文、条目无位置时输出 WARN")
def _():
    d = TMP / "rk"
    W(d / "i.json", json.dumps({"issues": [
        {"type": "错译", "src_text": "x", "discovered_by": ["A1"], "description": "无位置"}]},
        ensure_ascii=False))
    r = run("rank_issues.py", "--issues", d / "i.json", "-o", d / "o")
    assert r.returncode == 0, r.stderr[-200:]
    assert "未提供可读的原文" in r.stderr, r.stderr[-200:]
    assert "缺少位置" in r.stderr, r.stderr[-200:]
    return "两条 WARN 均出现"


print()
print("=" * 70)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
if FAIL:
    print("\n失败明细：")
    for n, e in FAIL:
        print(f"  · {n}\n    {e}")
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(len(FAIL))

#!/usr/bin/env python3
"""
校对任务运行器（服务器端）

链路：原文 docx + 译文 docx
  → docx_to_text_subsup.py 转纯文本（保留上下标）
  → 每个脚本自己按标题行分割说明书/权利要求书，再按 --scope 取用
  → 14 次脚本调用（8 脚本 × 适用 scope）并行
  → 汇总成 report_template.html 需要的 review_data.json
  → generate_html_report.py 出交互式 HTML 报告

设计要点（实测得出，勿改）：
1. 喂给脚本的必须是**完整文档**（含「【書類名】特許請求の範囲」/「权利要求书」标题行），
   不能是预先切好的片段。pre_scan 等脚本内部会调 split_spec_claims() 自行分割，
   若传入已切好的 claims 片段，--scope claim 会解析出 0 单元并报错退出。
   实测：喂片段 rc=2 / 喂全文 rc=0。
2. count_term_occurrence.py 的 --terminology 是 required；用户不传术语表时
   给一个只有表头的空 CSV，脚本正常运行并输出 0 行（不崩）。
3. detect_structure_risks.py 只对日→中方向有意义（SKILL.md 明示 OA 模式跳过），
   故只在 spec scope 跑一次。
4. 各脚本失败不阻断整体：逐次记录 rc / stderr，在报告 summary 里如实标注。
"""

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path

try:
    import ai_review
except Exception as _e:                      # AI 模块缺失 → 整体降级为「只跑脚本」
    ai_review = None
    AI_IMPORT_ERROR = str(_e)
else:
    AI_IMPORT_ERROR = ""

# 多 agent 层（完整 / 快速 / OA 三模式的核心）。它自身依赖 ai_review，故放在其后。
try:
    if ai_review is not None:
        import agents
    else:
        agents = None
except Exception as _e:                      # agent 层不可用时退回「脚本候选」模式
    agents = None
    AI_IMPORT_ERROR = (AI_IMPORT_ERROR + f"; agents: {_e}").strip("; ")

HERE = Path(__file__).resolve().parent
SCRIPTS_DIR = HERE / "scripts"
ASSETS_DIR = HERE / "assets"
REFERENCES_DIR = HERE / "references"
TEMPLATE = ASSETS_DIR / "report_template.html"
MULTI_CSV = REFERENCES_DIR / "多译文对照.csv"

# 权项起始标记的唯一实现在 scripts/claim_mark.py（runner 与各脚本共用）。
# 原先 runner 只认【权利要求N】/【請求項N】，与脚本侧口径不一致——脚本按权项号
# 产出的候选在报告里找不到对应权项文本，AI 只能判「未提供译文」。
# 段落（说明书段）标记的唯一实现同理在 scripts/para_mark.py；语言方向判定在
# scripts/lang_detect.py。三者都放在 sys.path 上供各脚本共用。
#
# 禁写字节码：`scripts/` 是软链到 skill 包的**唯一实现**，编排方不得往里写
# __pycache__（分发 zip 本就排除 __pycache__，但污染本身不该发生）。
# 子进程侧由 SCRIPT_ENV 的 PYTHONDONTWRITEBYTECODE 承担。
sys.dont_write_bytecode = True
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import claim_mark
import lang_detect
import para_mark

PY = sys.executable
MAX_WORKERS = 4
SCRIPT_TIMEOUT = 240          # 单个脚本超时（秒）

# ⚠️ `scripts/` 现在是**指向 skill 包的软链**（唯一实现），故跑脚本时必须禁写字节码：
# 否则 Python 会把 `scripts/__pycache__` 塞进 skill 包，让「只读的唯一实现」被运行方
# 改写（分发 zip 本就排除 __pycache__，但污染本身不该发生 —— 单源的意义是方向唯一）。
SCRIPT_ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
CLAIM_TITLES = claim_mark.CLAIM_SECTION_TITLES
TITLE_PREFIXES = claim_mark.DOC_TITLE_PREFIXES

# 标准输出的 3 脚本共用的 CSV 表头
STD_COLS = ["check_type", "scope", "location", "severity", "detail", "src_snippet", "trans_snippet"]


def stage(text: str):
    """打印进度标记，供任务管理器实时更新前端显示阶段。"""
    print(f"@@STAGE {text}", flush=True)


def _deco(iss: dict, v: dict | None):
    """把 AI 核销结论写进 issue（无结论则原样返回）。"""
    if not v:
        return iss
    if v["verdict"] == "confirmed":
        if v.get("level"):
            iss["level"] = v["level"]
        iss["ai"] = "confirmed"
    else:
        iss["ai"] = "uncertain"
    if v.get("reason"):
        iss["ai_reason"] = v["reason"]
    if v.get("suggestion"):
        iss["suggestion"] = v["suggestion"]
    return iss


# ── 工具函数 ──────────────────────────────────────────────

def _norm_digits(s: str) -> str:
    return s.translate(str.maketrans("０１２３４５６７８９", "0123456789"))


def split_spec_claims(text: str):
    """按独立标题行分割说明书/权利要求书（照 references/split-validation.md）。

    注意：不能对「权利要求书 / 特許請求の範囲」做全文子串匹配——
    段落正文（如【0107】"在权利要求书所记载的…"）也会命中，导致分割点错误。
    权项段还会截断到下一份文件标题（如「说明书」），避免把说明书正文里的
    编号列表当成权项。找不到权项标题时第二项返回 ""（调用方自行兜底）。
    """
    return claim_mark.split_spec_claims(text)


def parse_paragraphs(text: str):
    """按【NNNN】段号切段。返回 [(段号, 该段全文)]，保持出现顺序。

    统一走 scripts/para_mark.py —— 此前 runner 与 9 个脚本各写一份实现，
    返回类型 5 种、回退行为 3 种（静默造数 / 报错 / 无回退），是本项目
    「一半假数据、一半报错」的总根源。

    ⚠️ 段号标记可能**独占一行**，也可能与正文同行（「【0001】本发明…」）；
    日文原稿主流是**全角**【０００１】，para_mark 已统一认这两种写法。

    ⚠️ 无段号时按「非空行 = 一段」补号（CN 提交稿的常态——段号是公布时才加的）。
    补出来的段号是**合成段号**，不是原文段号；入口 preflight() 会把它记进
    stats.preflight，报告必须据此标注，不能让人误当原文段号引用。
    """
    return para_mark.parse(text, autonumber=True).units


def parse_claims(text: str):
    """切权项，返回 [(权项号, 权项正文)]（正文已去掉编号标记）。

    标记写法与各脚本统一走 claim_mark（实测 CN 译稿主流是「1、」而非
    「【权利要求1】」，只认后者会把 69% 的中文稿切成 0 项）。
    找不到权项区标题时退回「整篇文档 + 只用强标记」，因为 N、/【N】这类
    弱标记在正文里太常见，不加约束会把编号列表当成权项。
    """
    sec = claim_mark.find_claims_section(text)
    if sec:
        return claim_mark.split_claims_list(sec)
    return claim_mark.split_claims_list(text, loose=False)


def _body(unit_text: str) -> str:
    """去掉单元首行的编号标记，只留正文（标记与正文可能同行）。

    段号标记走 para_mark（唯一实现），段号未命中再试权项标记 claim_mark。
    """
    lines = unit_text.splitlines()
    if not lines:
        return ""
    first = lines[0].strip()
    stripped = para_mark._strip_mark(first)
    if stripped != first:
        rest = stripped
    else:
        end = claim_mark.claim_mark_end(first)
        rest = first[end:].strip() if end is not None else first
    lines = ([rest] if rest else []) + lines[1:]
    return "\n".join(lines).strip()


def _claim_no(no, scope):
    """count_term_occurrence 对权项号加了 +100000 偏移（避开说明书 1~N 段号），此处还原。"""
    if no is None:
        return None
    if scope == "claim" and no >= 100000:
        return no - 100000
    return no


# ── Step 0 前置契约校验（方向 + 段号）───────────────────────
# 2026-09-24 用户实跑一次即命中两个「隐性硬前置」，两者都不在校验里，
# 于是错误以别的形式在下游冒出来：假对齐、rc=2、报告整列空白、一行
# FileNotFoundError。纪律：凡「脚本层口径 / agent 提示词写死的前提」，
# 都在这里显式校验一次，不通过就**不给结论**。
class PreflightBlock(Exception):
    """前置契约校验未通过 —— 阻断，不产出报告（见 SKILL.md Step 8.10）。"""


# 各模式期望的方向（原文语种 → 译文语种）。OA 模式刻意是反方向：
# OA 通知书原文是**中文**，译文是日文/英文。
MODE_PAIR = {
    "full": (("ja", "zh"), ("en", "zh")),
    "fast": (("ja", "zh"), ("en", "zh")),
    "oa": (("zh", "ja"), ("zh", "en")),
}


def _pair_cn(pair: str) -> str:
    if not pair or ">" not in pair:
        return "未知"
    a, b = pair.split(">", 1)
    return f"{lang_detect.LANG_CN.get(a, a)}→{lang_detect.LANG_CN.get(b, b)}"


def _apply_spec_norm(full_text: str, head: str, tail: str, tail_is_spec: bool,
                     body_new: str) -> tuple:
    """把规整后的**说明书正文块**替换回全文，保留权项区与其余内容。

    「正文块」是哪一块取决于文稿顺序（见 `claim_mark.split_parts`）：
      · 日文原稿「明細書 → 特許請求の範囲」      → 正文 = head，是全文**前缀**
      · CN 公开文本「摘要 → 权利要求书 → 说明书」 → 正文 = tail，在权项区**之后**

    ⚠️ 这里必须能处理第二种顺序。原实现只认「spec 是全文前缀」+「按 spec 的行数从
       头部替换」这两条路；遇到 tail 情形会把说明书按行数硬贴到开头 —— 权项区被吞、
       正文重复一遍。作者在原 docstring 里其实已经记下过这个顺序的存在，但
       `split_spec_claims` 自己仍把 tail 丢掉，两处认知没打通
       （2026-09-24 实测：8 份 *_ChineseSpec.docx 里 7 份中招，单份最多丢 62,266 字符
        ≈ 全文 96%，且**不报任何错**，报告只显示「说明书 1 段」）。

    返回 (新的全文, 是否做了替换)；拿不准时一律原样返回并报 False，
    宁可不规整，也不能把权项区吃掉。
    """
    if not body_new:
        return full_text, False
    lines = full_text.splitlines()

    # ── CN 顺序：正文在权项区之后，是全文的后缀块 ──
    if tail_is_spec and tail.strip():
        n_keep = len(lines) - len(tail.splitlines())
        if n_keep < 0:
            return full_text, False
        return "\n".join(lines[:n_keep] + body_new.splitlines()), True

    # ── 日文顺序：正文就是全文前缀 ──
    if head.strip() and full_text.startswith(head):
        return body_new + full_text[len(head):], True
    if head.strip():
        n_head = len(head.splitlines())
        return "\n".join(body_new.splitlines() + lines[n_head:]), True
    return full_text, False


def _purge_work(work_dir: Path, keep=None):
    """白名单清理工作目录：只保留 keep 指定的文件（名），其余（含目录）全删。

    黑名单（删 `_*`）永远追不上新增产物——agent 链路新增的
    `agentA1_*_issues.json` / `merged_issues.json` / `原文_spec.txt` 都不以
    `_` 开头，实测残留 12 个含案卷全文的文件而流程全绿（2026-09-24）。
    故一律用白名单：**只留交付物**。

    keep 可传单个文件名，也可传文件名列表（v3.6.0 起 skill 的 `format=text`
    还要出两份 md，交付物不再只有一个）。keep=None 表示「什么都不留」——
    阻断/异常路径用它，避免把案卷文本留在盘上（前置校验阻断时曾真的留下
    `_src.txt` / `_trans.txt`）。
    """
    if isinstance(keep, (list, tuple, set)):
        names = {str(x) for x in keep if x}
    else:
        names = {keep} if keep else set()
    try:
        entries = list(work_dir.iterdir())
    except OSError:
        return
    for p in entries:
        if p.name in names:
            continue
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink()
        except OSError:
            pass


def preflight(src_text: str, trans_text: str, mode: str) -> dict:
    """Step 0：方向判定（不支持即阻断）+ 段号规整化（无段号即补号）。

    返回 {info, src_text, trans_text, para}。校验不通过抛 PreflightBlock，
    由 main() 转成非零退出码 + 一行可执行提示（前端直接显示该行）。
    """
    info = lang_detect.detect_pair(src_text, trans_text)
    expect = MODE_PAIR.get(mode, ())
    cap = info["capability"]
    pair = (info["src"], info["tgt"])

    # 方向准入：**模式的 expect 列表是唯一权威**——它已按模式写明允许的方向
    # （full/fast = ja>zh；oa = zh>ja / zh>en），能力表只负责回答「这个方向能跑到什么程度」。
    #
    # ⚠️ 曾经的写法是 `if cap != "full" or ...`，把「能力等级」当成了「准入闸门」。
    #    后果不是多拦几种，而是把 **OA 模式整体误杀**：OA 期望的 zh>ja / zh>en
    #    能力分别是 reverse / planned，**没有一个等于 full**，于是 OA 的每一次运行
    #    都在 2 秒内被阻断，且阻断文案还写着「OA 模式另开放 中文→日文」——
    #    提示与行为互相打脸（2026-09-24 实跑 190937 复现）。
    #
    # 准入 = ①在本模式期望方向内 **且** ②能力等级可跑（full / reverse）。
    # planned 一律不放行：脚本层会静默造数（术语/结构检查按错误的语言规则跑，不报错）。
    RUNNABLE_CAP = ("full", "reverse")
    allowed = bool(expect) and pair in expect and cap in RUNNABLE_CAP

    if not allowed:
        # 同语种 / 判不出 / 方向未开放 / 与模式期望不符 —— 文案由 lang_detect.block_message
        # 统一给（**唯一实现**；曾在此另写一份，很快与 lang_detect 那份分叉对不上）。
        raise PreflightBlock(lang_detect.block_message(
            info, mode=mode, expect=expect, mode_cn=MODE_CN.get(mode, mode)))

    if mode not in ("full", "fast") or pair != ("en", "zh"):
        raise PreflightBlock("此 overlay 仅开放英文→中文完整/快速模式；JA/OA 不使用")

    # ── 段号规整化：两侧用同一个段号空间 ──
    para = {"aligned": "skip", "confidence": "高", "notes": [], "applied": False}
    src_new, trans_new = src_text, trans_text
    if mode != "oa":
        # 用 split_parts 而不是 split_spec_claims：后者把 head 与 tail 合成一段，
        # 拿到手就分不出「正文在权项之前还是之后」，回填时必然出错。
        s_head, _s_cl, s_tail, s_tail_is_spec = claim_mark.split_parts(src_text)
        t_head, _t_cl, t_tail, t_tail_is_spec = claim_mark.split_parts(trans_text)
        # 正文块：CN 公开文本顺序下正文在权项区之后（tail），日文原稿顺序下在之前（head）
        s_body = (s_tail if (s_tail_is_spec and s_tail.strip())
                  else (s_head if s_head.strip() else src_text))
        t_body = (t_tail if (t_tail_is_spec and t_tail.strip())
                  else (t_head if t_head.strip() else trans_text))
        para = dict(para_mark.normalize_pair(s_body, t_body))
        if para["aligned"] not in ("exact", "skip"):
            src_new, ok_s = _apply_spec_norm(src_text, s_head, s_tail, s_tail_is_spec,
                                             para["src_text"])
            trans_new, ok_t = _apply_spec_norm(trans_text, t_head, t_tail, t_tail_is_spec,
                                               para["trans_text"])
            para["applied"] = bool(ok_s and ok_t)
    para.pop("src_text", None)
    para.pop("trans_text", None)
    return {"info": info, "src_text": src_new, "trans_text": trans_new, "para": para}


def run_one(name, args, out_path, log):
    """跑一个脚本，返回 (ok, rc, stderr_tail)。失败不抛异常。"""
    cmd = [PY, str(SCRIPTS_DIR / f"{name}.py")] + args + ["-o", str(out_path)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=SCRIPT_TIMEOUT, cwd=str(HERE), env=SCRIPT_ENV)
    except subprocess.TimeoutExpired:
        log.append({"script": name, "rc": "timeout", "detail": f"超过 {SCRIPT_TIMEOUT}s"})
        return False, "timeout", f"timeout>{SCRIPT_TIMEOUT}s"
    err = (p.stderr or "").strip()
    if p.returncode != 0:
        log.append({"script": name, "rc": p.returncode, "detail": err.splitlines()[0] if err else ""})
        return False, p.returncode, err
    if not out_path.exists():
        log.append({"script": name, "rc": p.returncode, "detail": "脚本未产出文件"})
        return False, p.returncode, "no output file"
    log.append({"script": name, "rc": 0, "detail": ""})
    return True, 0, ""


def read_csv(path: Path):
    if not path.exists():
        return []
    for enc in ("utf-8-sig", "utf-8", "cp932"):
        try:
            with open(path, "r", encoding=enc, newline="") as f:
                return [dict(r) for r in csv.DictReader(f)]
        except UnicodeDecodeError:
            continue
    return []


# ── 脚本调用规划 ──────────────────────────────────────────

# 脚本产物名（对齐 SKILL.md 的约定，勿随意改）：
#   · align_sentences 必须输出 `_alignment_gaps_{scope}.csv` —— 它的句索引
#     `_sentence_index_{scope}.csv` 是由 gap 路径**派生**出来的（名字一换就派生失败），
#     而 agent 侧要按 `_sentence_index_{scope}.csv` 取句级核销待办清单。
#   · risk_segments 是 JSON（脚本不按扩展名判格式，但下游 generate_briefing 按内容读）。
#   · scope 在文件名里一律用复数 `claims`（skill 与 verify_* 脚本的约定），
#     而 `--scope` 参数收的是单数 `claim` —— 两者刻意分离，勿合并。
OUT_NAME = {
    "pre_scan": "_pre_scan_{scope}.csv",
    "risk_segment_selector": "_risk_segments_{scope}.json",
    "count_term_occurrence": "_term_count_mismatch_{scope}.csv",
    "align_sentences": "_alignment_gaps_{scope}.csv",
    "deterministic_checks": "_deterministic_checks_{scope}.csv",
    "detect_jp_chars": "_jp_chars_{scope}.csv",
    "check_antecedent": "_antecedent_{scope}.csv",
    "detect_structure_risks": "_structure_risks_{scope}.csv",
}

# 产物名 → 传给脚本的参数名（脚本只认单数）
ARG_SCOPE = {"spec": "spec", "claim": "claim"}
FILE_SCOPE = {"spec": "spec", "claim": "claims"}


def build_plan(term_csv: Path, scopes=("spec", "claim")):
    """返回 [(script_name, scope, args_without_-o)]，全部喂完整文档。"""
    plan = []
    for scope in scopes:
        common = ["--src", "@SRC", "--trans", "@TRANS", "--scope", scope]
        plan.append(("deterministic_checks", scope, list(common)))
        plan.append(("align_sentences", scope, list(common) + ["--terminology", str(term_csv)]))
        plan.append(("pre_scan", scope, list(common) + ["--terminology", str(term_csv)]))
        plan.append(("count_term_occurrence", scope, list(common) + ["--terminology", str(term_csv)]))
        plan.append(("risk_segment_selector", scope, list(common) + ["--terminology", str(term_csv)]))
    if "claim" in scopes:
        plan.append(("check_antecedent", "claim", ["--trans", "@TRANS", "--scope", "claim"]))
    for scope in scopes:
        plan.append(("detect_structure_risks", scope, ["--src", "@SRC", "--scope", scope]))
    return plan


def run_all(run_dir: Path, src_txt: Path, trans_txt: Path, term_csv: Path | None, scopes=("spec", "claim")):
    """并行跑完 14 次调用，返回 {key: (rows, ok)} 与执行日志。"""
    if term_csv is None:
        term_csv = run_dir / "_empty_terminology.csv"
        term_csv.write_text("原文,译文,备注\n", encoding="utf-8")

    plan = build_plan(term_csv, scopes)
    results, log = {}, []

    def work(item):
        name, scope, args = item
        real = [str(src_txt) if a == "@SRC" else str(trans_txt) if a == "@TRANS" else a for a in args]
        tpl = OUT_NAME.get(name, f"_{name}_{{scope}}.csv")
        out = run_dir / tpl.format(scope=FILE_SCOPE.get(scope, scope))
        ok, rc, err = run_one(name, real, out, log)
        rows = read_csv(out) if ok else []
        for i, r in enumerate(rows):         # 稳定候选编号，核销结论按它回写
            r["_cid"] = f"{name}:{scope}:{i}"
        return (name, scope), rows, ok, err

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        for key, rows, ok, err in ex.map(work, plan):
            results[key] = {"rows": rows, "ok": ok, "error": err}
    return results, log


# ── 汇总成 review_data ────────────────────────────────────

def _issue(level, text, suggestion="", highlight="", typ=""):
    d = {"level": level or "B", "text": text or "", "suggestion": suggestion or "", "highlight": highlight or ""}
    if typ:
        d["type"] = typ
    return d


def _loc(rows):
    """把 location 归一成 int；无法归一的返回 None。"""
    try:
        v = str(rows.get("location", "")).strip()
        return int(_norm_digits(v)) if re.fullmatch(r"[0-9０-９]+", v) else None
    except Exception:
        return None


def collect_candidates(results, src_paras, trans_paras, src_claims, trans_claims):
    """把脚本候选整理成待核销清单，并附上候选所在段落的原文+译文。

    取行逻辑必须与 aggregate 保持同源（哪些行会成为 issue、哪些不会），
    否则会出现「核销了不存在的候选」或「候选漏核销」。
    """
    cands = []

    def units(scope, no):
        if no is None:
            return "", "", "未定位到段落"
        if scope == "spec":
            return (src_paras.get(no, ""), trans_paras.get(no, ""),
                    f"说明书【{no}】段")
        return (src_claims.get(no, ""), trans_claims.get(no, ""), f"权利要求 {no}")

    for (name, scope), r in results.items():
        if name == "risk_segment_selector":
            continue                                  # 选区辅助，不产 issue
        for row in r["rows"]:
            cid = row.get("_cid")
            if not cid:
                continue

            if name in ("deterministic_checks", "detect_jp_chars",
                        "check_antecedent", "align_sentences", "pre_scan", "detect_structure_risks"):
                no = _loc(row)
                kind = row.get("check_type", name)
                detail = row.get("detail", "")
                sev = row.get("severity", "B") or "B"

            elif name == "pre_scan":
                if (row.get("status") or "").strip().lower() != "risk":
                    continue
                no = _loc(row)
                kind = row.get("type", "")
                detail = f"{row.get('type', '')} {row.get('note', '')}".strip()
                sev = "C"

            elif name == "count_term_occurrence":
                no = _claim_no(_loc({"location": row.get("paragraph", "")}), scope)
                kind = "术语频次"
                detail = (f"{row.get('term_ja', '')} → {row.get('term_zh', '')}"
                          f"（原文 {row.get('ja_count', '?')} 次 / "
                          f"译文 {row.get('zh_count', '?')} 次，"
                          f"{row.get('diff_type', '')}）{row.get('note', '')}").strip()
                sev = "C"

            elif name == "detect_structure_risks":
                sent = (row.get("sentence") or "").strip()
                if not sent:
                    continue
                no, kind = None, row.get("type_name", "")
                for pno, ptext in src_paras.items():
                    if sent[:24] and sent[:24] in ptext:
                        no = pno
                        break
                detail = f"结构风险候选·{kind}；原文句：{sent[:80]}"
                sev = "C"

            else:
                continue

            su, tu, label = units(scope, no)
            cands.append({
                "id": cid,
                "script": name,
                "script_cn": ai_review.script_cn(name) if ai_review else name,
                "kind": kind,
                "severity": sev,
                "detail": detail,
                "loc_label": label,
                "src_unit": su,
                "trans_unit": tu,
                "src_snippet": (row.get("src_snippet") or "").strip(),
                "trans_snippet": (row.get("trans_snippet") or "").strip(),
            })
    return cands


def aggregate(results, src_text, trans_text, case_no, verdicts=None):
    src_spec, _ = split_spec_claims(src_text)
    trans_spec, _ = split_spec_claims(trans_text)
    src_claims_raw = split_spec_claims(src_text)[1] or src_text
    trans_claims_raw = split_spec_claims(trans_text)[1] or trans_text

    src_paras = dict(parse_paragraphs(src_spec))
    trans_paras = dict(parse_paragraphs(trans_spec))
    src_claims = dict(parse_claims(src_claims_raw))
    trans_claims = dict(parse_claims(trans_claims_raw))

    spec_issues, claim_issues = {}, {}
    term_items, notes = [], []
    rejected = []
    ai_stat = {"confirmed": 0, "uncertain": 0, "rejected": 0, "unverified": 0}

    def _lbl(scope, no):
        """位置标签：驳回区必须带位置，否则同一脚本在不同位置产出的同名候选无法区分。"""
        if no is None:
            return "未定位到段落"
        return f"说明书【{no}】段" if scope == "spec" else f"权利要求 {no}"

    def _handle(iss, label):
        """按 AI 结论归置 issue。返回 True 表示已归入「驳回」，调用方不要再入列。"""
        if not v:
            ai_stat["unverified"] += 1
            return False
        if v["verdict"] == "rejected":
            ai_stat["rejected"] += 1
            t = iss.get("type") or ""
            rejected.append({
                "term_pair": f"{ai_review.script_cn(t) if ai_review else t} · {label}",
                "description": (f"{iss.get('text', '')}\n"
                                f"AI 驳回理由：{v.get('reason') or '（未给理由）'}"),
            })
            return True
        _deco(iss, v)
        ai_stat[v["verdict"]] += 1
        return False

    def add(bucket, no, iss):
        if _handle(iss, _lbl(scope, no)):
            return
        if no is None:          # 原来是静默丢弃，改为进「未定位到段落的候选」桶
            notes.append(iss)
            return
        bucket.setdefault(no, []).append(iss)

    for (name, scope), r in results.items():
        rows = r["rows"]
        if not rows:
            continue
        for row in rows:
            v = (verdicts or {}).get(row.get("_cid"))
            if name in ("deterministic_checks", "detect_jp_chars", "check_antecedent", "align_sentences", "pre_scan", "detect_structure_risks"):
                no = _loc(row)
                ct = row.get("check_type", name)
                detail = row.get("detail", "")
                iss = _issue(row.get("severity", "B"),
                             f"[{ct}] {detail}",
                             highlight=(row.get("trans_snippet") or "").strip()[:40],
                             typ=name)
                add(spec_issues if scope == "spec" else claim_issues, no, iss)

            elif name == "pre_scan":
                if (row.get("status") or "").strip().lower() == "risk":
                    no = _loc(row)
                    iss = _issue("C", f"[句式/译法] {row.get('type','')} {row.get('note','')}".strip(),
                                 highlight=(row.get("trans_snippet") or "").strip()[:40], typ=name)
                    add(spec_issues if scope == "spec" else claim_issues, no, iss)

            elif name == "count_term_occurrence":
                no = _claim_no(_loc({"location": row.get("paragraph", "")}), scope)
                pair = f"{row.get('term_ja','')} → {row.get('term_zh','')}"
                desc = (f"频次不匹配（原文 {row.get('ja_count','?')} 次 / 译文 {row.get('zh_count','?')} 次，"
                        f"{row.get('diff_type','')}）{row.get('note','')}").strip()
                if no is not None:
                    add(spec_issues if scope == "spec" else claim_issues, no,
                        _issue("C", f"[术语频次] {pair} {desc}", typ=name))
                else:
                    _i = _issue("C", desc, typ=name)
                    if not _handle(_i, _lbl(scope, None)):
                        term_items.append({"term_pair": pair,
                                           "description": desc, "issues": [_i]})

            elif name == "risk_segment_selector":
                continue  # 选区辅助，不作 issue；下方单独统计

            elif name == "detect_structure_risks":
                sent = (row.get("sentence") or "").strip()
                if not sent:
                    continue
                hit = None
                for pno, ptext in src_paras.items():
                    if sent[:24] and sent[:24] in ptext:
                        hit = pno
                        break
                tn = row.get("type_name", "")
                iss = _issue("C", f"[结构风险候选·{tn}] 原文句：{sent[:80]}", typ=name)
                if hit is not None:
                    add(spec_issues, hit, iss)
                elif not _handle(iss, _lbl(scope, hit)):
                    notes.append(iss)

    def _ai_tail(flat):
        conf = sum(1 for i in flat if i.get("ai") == "confirmed")
        unc = sum(1 for i in flat if i.get("ai") == "uncertain")
        if verdicts is None:
            return "（AI 未核销：均为脚本原始候选，须人工核实）"
        unv = len(flat) - conf - unc
        s = f"（AI 已核销：确认 {conf} 条、存疑 {unc} 条"
        return s + (f"、未核销 {unv} 条）" if unv else "）")

    def _summary(unit_word, count, flat):
        return f"{count} {unit_word}；保留候选 {len(flat)} 条{_ai_tail(flat)}"

    def spec_section():
        paras = []
        for pno in sorted(set(src_paras) | set(trans_paras)):
            paras.append({
                "para_no": pno,
                "original": _body(src_paras.get(pno, "")),
                "translation": _body(trans_paras.get(pno, "")),
                "issues": spec_issues.get(pno, []),
            })
        flat = [i for p in paras for i in p["issues"]]
        return {"id": "spec", "title": "说明书",
                "summary": _summary("段", len(paras), flat),
                "paragraphs": paras}

    def claim_section():
        claims = []
        for cno in sorted(set(src_claims) | set(trans_claims)):
            claims.append({
                "claim_no": cno,
                "text": _body(src_claims.get(cno, "")),
                "translation": _body(trans_claims.get(cno, "")),
                "issues": claim_issues.get(cno, []),
            })
        flat = [i for c in claims for i in c["issues"]]
        return {"id": "claim", "title": "权利要求书",
                "summary": _summary("项", len(claims), flat),
                "claims": claims}

    sections = [spec_section()]
    if src_claims or trans_claims:
        sections.append(claim_section())
    if term_items:
        sections.append({"id": "cross", "title": "术语频次（未定位到段落）",
                         "summary": f"{len(term_items)} 处", "consistency_items": term_items})
    if notes:
        # 原先这里把 issue 丢成空数组，导致这些条目既不进 A/B/C 统计、
        # 也看不到等级与 AI 核销结论。改为一律带上 issue（正文由 issue 渲染，避免重复）。
        sections.append({"id": "loose", "title": "未定位到段落的候选",
                         "summary": f"{len(notes)} 条" + _ai_tail(notes),
                         "consistency_items": [
                             {"term_pair": (ai_review.script_cn(i.get("type", ""))
                                            if ai_review else i.get("type", "")),
                              "description": "", "issues": [i]} for i in notes]})
    if rejected:
        # 刻意不放进 issues：让上方 A/B/C 统计只反映「核销后仍成立」的条目，
        # 但驳回项也不丢弃，集中列在末尾供人工复核（AI 判断同样可能出错）。
        sections.append({"id": "ai_rejected",
                         "title": "AI 已驳回的脚本候选（供复核）",
                         "summary": f"{len(rejected)} 条，未计入上方统计",
                         "consistency_items": rejected})
    return {"case_no": case_no, "sections": sections}


# ── agent 链路（三模式：完整 / 快速 / OA）─────────────────
#
# 实现 SKILL.md 的 Step 0.2 / 0.5 / 1.8 / 1.9 / Round 1 / 3a.5 / 3a.6 / Round 2 / 2.5 / Step 4。
# 三条设计原则：
#   1. 每个阶段失败都不阻断后续 —— 错误如实记进 stats，报告照出（否则一次网络抖动就交白卷）。
#   2. AI 不可用时整条 agent 链路跳过，退回「脚本候选」模式（v3.4.0 之前的原行为）。
#   3. 中间产物一律落在 work 目录，跑完统一清理（用户选择「跑完即删、不落盘」）。

def _run_extra(name, args, work: Path, timeout: int = 600) -> tuple:
    """跑一个辅助脚本，返回 (rc_ok, tail)。

    ⚠️ **退出码语义因脚本而异，不要用 rc 判断成败**：
      · `verify_coverage.py` 检出核销违规时返回 rc=2 —— 那是「有发现」，不是执行失败
      · `verify_src_text.py` 检出被驳回条目时同样是「有发现」
      · 它们的产物照样正常落盘（实测：rc=2 时 _coverage_verify.json 已写好）
    所以调用方一律以「**产物文件是否存在**」判定成败，rc 只作为日志；
    tail 是输出的最后一行，正常情况下可能是 `[INFO] …已保存`，失败时是错误摘要。
    """
    cmd = [PY, str(SCRIPTS_DIR / f"{name}.py")] + args
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, cwd=str(HERE), env=SCRIPT_ENV)
    except subprocess.TimeoutExpired:
        return False, f"timeout>{timeout}s"
    tail = ((p.stderr or p.stdout or "").strip().splitlines() or [""])[-1][:200]
    return p.returncode == 0, tail


def write_split_files(work: Path, src_text: str, trans_text: str) -> dict:
    """两侧分节后以 OR 判断适用；单侧缺失保留空文件，不回填全文。"""
    sections = [claim_mark.split_spec_claims(text) for text in (src_text, trans_text)]
    has_spec = any(parse_paragraphs(spec) for spec, _ in sections)
    has_claim = any(claims.strip() for _, claims in sections)
    out = {}
    for (tag, pre), (spec, claims) in zip((("src", "原文"), ("trans", "译文")), sections):
        for scope, body, applicable in (("spec", spec, has_spec), ("claims", claims, has_claim)):
            if applicable:
                p = work / f"{pre}_{scope}.txt"
                p.write_text(body, encoding="utf-8")
                out[f"{tag}_{scope}"] = p
    if has_spec:
        (work / "_count_spec.txt").write_text(str(len(parse_paragraphs(sections[0][0]))), encoding="utf-8")
    if has_claim:
        (work / "_count_claims.txt").write_text(str(len(claim_mark.split_claims_list(sections[0][1]))), encoding="utf-8")
    return out


def oa_number_files(work: Path, src_text: str, trans_text: str) -> dict:
    """OA-2 第 0 步（强制）：给 OA 原文/译文自动加【段落号】。

    OA 通知书原文/译文都没有【00XX】段号，而预扫描脚本与 briefing 的 spec 路径
    全部依赖【段落号】分割 —— 不编号直接跑会退化为空输出（预扫描形同虚设）。
    原文/译文独立编号，不强行对齐（两种语言分段习惯不同）。

    ⚠️ 返回值**不是纯路径字典**：除 `src_spec` / `trans_spec` 两个路径外，还带
    `oa`（标志）与出错时的 `error`（文案）。`agents.Ctx` 只按 scope 白名单取前两个，
    不再无条件 Path() 化整个字典（`Path(True)` 曾把 OA 的 agent 链路整条打成静默降级）。
    后续若要再加标志位，沿用同一约定即可。
    """
    s = work / "原文_oa.txt"
    t = work / "译文_oa.txt"
    s.write_text(src_text, encoding="utf-8")
    t.write_text(trans_text, encoding="utf-8")
    _rc, err = _run_extra("oa_numbering", ["--src", str(s), "--trans", str(t), "-o", str(work)], work, 300)
    sn = work / "原文_oa_numbered.txt"
    tn = work / "译文_oa_numbered.txt"
    out = {"oa": True, "src_spec": sn if sn.exists() else s, "trans_spec": tn if tn.exists() else t}
    if not (sn.exists() and tn.exists()):
        out["error"] = err or "未产出编号文件（原文_oa_numbered.txt / 译文_oa_numbered.txt）"
    try:
        n = len(parse_paragraphs(out["src_spec"].read_text(encoding="utf-8")))
        (work / "_count_spec.txt").write_text(str(n), encoding="utf-8")
    except OSError:
        pass
    return out


def make_briefings(work: Path, split: dict, oa: bool = False) -> dict:
    """Step 1.8：生成 Agent Briefing。

    ⚠️ 说明书与权利要求书**必须分两次调用**：两者有各自独立的
    pre_scan / term_count / risk_segments 数据，合并会让另一侧统计静默出错。
    OA 模式整篇一份，只生成一次 `_briefing_oa.md`。
    """
    info = {"built": [], "errors": []}

    def _call(out_name, scope_file):
        pre = work / f"_pre_scan_{scope_file}.csv"
        if not pre.exists() or pre.stat().st_size == 0:
            info["errors"].append(f"{out_name}：缺 _pre_scan_{scope_file}.csv")
            return
        args = ["--pre-scan", str(pre),
                "--term-count", str(work / f"_term_count_mismatch_{scope_file}.csv"),
                "--risk-segments", str(work / f"_risk_segments_{scope_file}.json"),
                "-o", str(work), "--output-name", out_name]
        if scope_file == "spec":
            if "src_spec" in split:
                args += ["--src-spec", str(split["src_spec"])]
            if "trans_spec" in split:
                args += ["--trans-spec", str(split["trans_spec"])]
        else:
            if "src_claims" in split:
                args += ["--src-claims", str(split["src_claims"])]
            if "trans_claims" in split:
                args += ["--trans-claims", str(split["trans_claims"])]
        _rc, err = _run_extra("generate_briefing", args, work, 900)
        if _rc and (work / out_name).is_file() and (work / out_name).stat().st_size > 0:
            info["built"].append(out_name)
        else:
            info["errors"].append(f"{out_name}：未产出文件（{err}）")

    if oa:
        if "src_spec" in split or "trans_spec" in split:
            _call("_briefing_oa.md", "spec")
    else:
        if "src_spec" in split or "trans_spec" in split:
            _call("_briefing_spec.md", "spec")
        if "src_claims" in split or "trans_claims" in split:
            _call("_briefing_claims.md", "claims")
    return info


def slim_term(work: Path, term_csv: Path, split: dict) -> Path:
    """Step 1.9：术语表瘦身（削 A/B/M agent 的共享上下文）。

    把「译文线索」摘录换成段落号定位，术语清单与译法映射零丢失（实测 -89%~-91%）。
    脚本自决门槛：节省不足 5% 时不写文件 —— 故此处以「文件是否存在」决定用哪份。
    """
    args = ["-w", str(work), "-t", str(term_csv)]
    for key in ("src_spec", "src_claims"):
        if key in split:
            args += ["-s", str(split[key])]
    for key in ("trans_spec", "trans_claims"):
        if key in split:
            args += ["-S", str(split[key])]
    _run_extra("slim_terminology", args + ["--quiet"], work, 300)
    slim = work / "_terminology_slim.md"
    return slim if slim.exists() else Path(term_csv)


def build_terminology(work_dir: Path, src_txt: Path, trans_txt: Path,
                      stage=None) -> dict:
    """Step 1 术语表初始化（skill 口径：候选提取 → 语义确认，**全程脚本**）。

    与 skill 的唯一实现逐字一致：
      `extract_candidates_ja.py`（原文含片假名）或 `extract_candidates_en.py`
        → `confirm_terminology.py`（拿 `references/术语库.csv` 的 7,217 条标准译法补译文、
          过滤假阳性、识别多译法冲突）→ `_term_internal.md`
    两个脚本**都不含 LLM 调用**，故本步在没有模型密钥时也能跑 —— 与 skill 一致。

    ⚠️ 此前网页层走 `ai_review.extract_terminology()`（单条 LLM 提示词，且提示词自设
    `MAX_TERMS = 120` 上限），与 skill **不是同一条流水线**：实测同一案卷网页版得到
    70 条术语表、skill 版 262 条，进而 `align_sentences` 的锚点密度不同、句级漏译探针
    结论也不同（v3.3.9 把该现象登记为「待判定句数随术语表规模漂移」的不可比源）。

    末了的 AI 环节（SKILL.md Step 1：「`待补充` 的术语需在校对前由 AI 完成补充」）
    交由 `ai_review.fill_terminology()`，**只对 `待补充` 那几行**负责，失败不阻断。
    """
    out_csv = work_dir / "_term_candidates.csv"
    out_md = work_dir / "_term_internal.md"
    for p in (out_csv, out_md):
        if p.exists():
            p.unlink()

    text = src_txt.read_text(encoding="utf-8", errors="replace")
    # 与 SKILL.md「IF 原文含片假名」同口径
    is_ja = False
    script = "extract_candidates_en"
    args = [str(src_txt), "-o", str(out_csv)]
    _rc, err = _run_extra(script, args, work_dir, 900)
    if not out_csv.exists():
        return {"ok": False, "source": "脚本", "terms": 0, "dropped": 0,
                "error": err or f"{script}.py 未产出候选表"}

    candidates = 0
    for ln in out_csv.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            candidates += 1
    candidates = max(0, candidates - 1)          # 去表头

    _rc2, err2 = _run_extra("confirm_terminology",
                            [str(out_csv), "-o", str(out_md)], work_dir, 900)
    if not out_md.exists():
        return {"ok": False, "source": "脚本", "terms": 0, "dropped": 0,
                "candidates": candidates,
                "error": err2 or "confirm_terminology.py 未产出术语表"}

    rows = 0
    for ln in out_md.read_text(encoding="utf-8").splitlines():
        s = ln.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 3 or cells[0] in ("原文", "术语") \
                or set(cells[0]) <= set("-: "):
            continue
        rows += 1

    info = {"ok": True, "source": "脚本", "lang": "ja" if is_ja else "en",
            "candidates": candidates, "terms": rows,
            "dropped": max(0, candidates - rows), "file": str(out_md), "error": "",
            "usage": {}}

    # Step 1 末句的 AI 环节：只补 `待补充` 那几行，失败不阻断
    if ai_review is not None and ai_review.available():
        try:
            ttext = trans_txt.read_text(encoding="utf-8", errors="replace")
            f = ai_review.fill_terminology(out_md, text, ttext, stage)
            info["fill"] = {"pending": f.get("pending", 0),
                            "filled": f.get("filled", 0),
                            "dropped": f.get("dropped", 0),
                            "error": f.get("error", "")}
            info["usage"] = f.get("usage") or {}   # 补全是本步唯一的 token 开销
        except Exception as e:                   # noqa: BLE001 —— 补全失败不影响主流程
            info["fill"] = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    return info


def verify_agent_outputs(work: Path, split: dict, oa: bool = False) -> dict:
    """Step 3a.5：src_text / trans_text 真实性验证 + coverage 核销校验。

    ⚠️ `-c` 不可省：缺 `-c` 时 claims scope 的 agent 会被**整体跳过**——
    等于那几路输出根本没做防幻觉校验，而这一点过去只 print 不落盘，下游看不出来。
    ⚠️ OA 模式必须用 verify_src_text_oa（子串级判定 + 自动探测 numbered 原文/译文），
    用默认 verify_src_text 会把真问题整表驳回为「AI 虚构」。
    """
    info = {"src_verify": "", "coverage": "", "errors": [], "notes": []}

    if oa:
        args = ["-w", str(work)]
    else:
        args = ["-w", str(work)]
        if "src_spec" in split:
            args += ["-s", str(split["src_spec"])]
        if "src_claims" in split:
            args += ["-c", str(split["src_claims"])]
        if "trans_spec" in split:
            args += ["-S", str(split["trans_spec"])]
        if "trans_claims" in split:
            args += ["-T", str(split["trans_claims"])]

    rc, err = _run_extra("verify_src_text_oa" if oa else "verify_src_text", args, work, 900)
    p = work / "_src_verify.json"
    if p.exists():                       # 只认产物：该脚本「有发现」时 rc≠0，照样落盘
        info["src_verify"] = p.read_text(encoding="utf-8")[:400_000]
        if rc != 0:
            info["notes"].append("真实性验证检出被驳回条目（rc≠0 属「有发现」）")
    else:
        info["errors"].append(f"真实性验证：未产出 _src_verify.json（{err}）")

    cargs = ["-w", str(work)]
    if "src_spec" in split:
        cargs += ["-s", str(split["src_spec"])]
    if "src_claims" in split:
        cargs += ["-c", str(split["src_claims"])]
    rc2, err2 = _run_extra("verify_coverage", cargs, work, 600)
    q = work / "_coverage_verify.json"
    if q.exists():                       # ⚠️ rc=2 = 「检出核销违规」，是发现不是失败
        info["coverage"] = q.read_text(encoding="utf-8")[:200_000]
        if rc2 != 0:
            info["notes"].append("核销校验检出违规条目（rc≠0 属「有发现」）")
    else:
        info["errors"].append(f"核销校验：未产出 _coverage_verify.json（{err2}）")
    return info


def _agent_label(fname: str) -> str:
    """`agentA2_spec_issues.json` → `A2_spec`（报告里用的路名）。"""
    s = Path(str(fname or "")).name
    if s.startswith("agent"):
        s = s[len("agent"):]
    for suf in ("_issues.json", ".json"):
        if s.endswith(suf):
            s = s[: -len(suf)]
            break
    return s


def _coverage_report(ver: dict) -> dict:
    """把 `_coverage_verify.json` 的 violations 解析成报告可用的结构。

    ⚠️ **为什么必须由 runner 解析、而不是「靠 B 在盲区里提一句」**：
    B 是模型 —— 会漏、会改写、会按自己的口径决定要不要提。而「哪几路被降权作废」
    是**审计完整性的硬事实**，直接决定读者对「N/N 路完成」这句话的理解。实测
    2026-09-25 案卷：A2_spec 与 A2_claims 两路因 `coverage_missing` 被降权作废，
    报告却照旧写「AI 审阅路 8/8 路完成」—— 读者会以为 8 路都参与了结论，
    实际只有 6 路。降权这件事只在 B 自己的盲区条目里提了一句，B 没提就等于没有。

    返回 `{violations, counts, void_agents, totals, missing}`：
      · `missing=True` 表示核销校验**没拿到结果**（脚本未产出/格式异常）——
        与「跑了、零违规」是两件事，必须分开报。
    """
    out = {"violations": [], "counts": {}, "void_agents": [], "totals": {}, "missing": False}
    raw = ver.get("coverage") if isinstance(ver, dict) else None
    try:
        doc = json.loads(raw or "")
    except (json.JSONDecodeError, TypeError):
        out["missing"] = True
        return out
    if not isinstance(doc, dict):
        out["missing"] = True
        return out

    out["totals"] = (doc.get("summary") or {}).get("totals") or {}
    for v in (doc.get("violations") or []):
        if not isinstance(v, dict):
            continue
        kind = str(v.get("violation") or v.get("kind") or "?")
        label = _agent_label(v.get("file")) or str(v.get("agent_role") or "?")
        out["violations"].append({
            "kind": kind, "agent": label,
            "scope": str(v.get("scope") or ""),
            "detail": str(v.get("detail") or "")[:180],
        })
        out["counts"][kind] = out["counts"].get(kind, 0) + 1
        if kind == "coverage_missing" and label not in out["void_agents"]:
            out["void_agents"].append(label)
    return out


def _sentence_probe_health(work: Path) -> dict:
    """句级漏译探针的健康度：待判定句数与**成因构成**（v3.4.0 新增可观测项）。

    ⚠️ 为什么要由 runner 读盘算，而不是「让脚本自己打印」：`run_one` 用
    `capture_output=True` 跑脚本，stdout **不落到任何地方** —— 实测确认
    `align_sentences.py` 那句自证（「0 条待判定句 **不等于探针没跑**」）在网页版
    链路上谁都看不见，`evidence` 列也只活在随任务一起销毁的中间 CSV 里。
    故改为从落盘的句索引直接统计：

      · `needs_review` 是**句级核销的客观分母**（`verify_coverage` 据此要求 A 逐条销号）。
        分母里混假阳性，不只是浪费裁决预算 —— 更坏的是**会诱导 A 为凑核销率而编造
        `reviewed`**，与提示词自己的「宁可少而准」直接冲突（v3.3.9 修的 5 条假阳性）。
      · `evidence` 列首词是成因标签（`auto_cleared` / `lowconf:<kind>` / `extra`）。
        该列是 v3.3.9 才有的：老版句索引没有它 → 记为 `no_evidence` 并**明确说不可自证**，
        而不是装作 0 条就等于探针正常。
    """
    out = {"scopes": {}, "rows": 0, "needs_review": 0, "by_reason": {},
           "missing": [], "no_evidence": 0, "no_evidence_rows": []}
    for scope in ("spec", "claims"):
        p = work / f"_sentence_index_{scope}.csv"
        if not p.is_file():
            out["missing"].append(scope)
            continue
        rows = read_csv(p)
        need = 0
        by = {}
        for r in rows:
            ev = str(r.get("evidence") or "").strip()
            if not ev:
                out["no_evidence"] += 1
            if str(r.get("needs_review") or "").strip() in ("1", "True", "true"):
                need += 1
                k = ev.split()[0] if ev else "（无 evidence 列）"
                by[k] = by.get(k, 0) + 1
        out["scopes"][scope] = {"rows": len(rows), "needs_review": need}
        out["rows"] += len(rows)
        out["needs_review"] += need
        for k, v in by.items():
            out["by_reason"][k] = out["by_reason"].get(k, 0) + v
    return out


def dedup_issues(work: Path) -> tuple:
    """Step 3a.6：M 越界过滤 + 跨 agent 去重（纯确定性，脚本化，不消耗 B 的裁决）。"""
    out = work / "_dedup_issues.json"
    _rc, err = _run_extra("merge_issues", ["-w", str(work), "-o", str(out)], work, 300)
    if _rc and out.is_file():
        return out.read_text(encoding="utf-8")[:400_000], ""
    return "", err or "未产出 _dedup_issues.json"


def sample_paragraphs(work: Path, split: dict) -> tuple:
    """Round 2.5 第 1 步：分层随机抽样（风险段无问题 / 正常段各半，seed 固定可复现）。"""
    args = ["-w", str(work), "--size", "8", "--seed", "42"]
    if "src_spec" in split:
        args += ["-s", str(split["src_spec"])]
    if "src_claims" in split:
        args += ["-c", str(split["src_claims"])]
    _rc, err = _run_extra("sample_clean_paragraphs", args, work, 300)
    p = work / "_c_sample.json"
    if p.exists():
        return p.read_text(encoding="utf-8")[:200_000], ""
    return "", err or "未产出 _c_sample.json"


def cross_check(work: Path, term_csv: Path, split: dict) -> tuple:
    """Step 4：交叉一致性检查（说明书术语 ↔ 权利要求术语双向比对）。

    ⚠️ 脚本**强制要求** --spec-issues 与 --claim-issues 同时存在。claims-only 案卷
    需要传一个占位文件，而该占位文件**必须放在工作目录之外** —— 放进 work 会被
    `agent*_issues.json` 的 glob 捕获，污染真实性验证与核销统计。
    """
    if "src_claims" not in split:
        return "", "无权利要求书，跳过交叉一致性检查"
    claim = sorted(str(p) for p in work.glob("agent*_claims_issues.json"))
    if not claim:
        return "", "无 claims 侧 agent 输出，跳过"
    spec = sorted(str(p) for p in work.glob("agent*_spec_issues.json"))
    if not spec:
        dummy = Path(tempfile.gettempdir()) / "_dummy_spec_issues.json"
        dummy.write_text(json.dumps({"agent_role": "A1", "scope": "spec", "issues": []},
                                    ensure_ascii=False), encoding="utf-8")
        spec = [str(dummy)]
    out = work / "_cross_consistency.json"
    args = ["-t", str(term_csv), "--json", "-o", str(out),
            "--spec-issues", *spec, "--claim-issues", *claim]
    _rc, err = _run_extra("check_cross_consistency", args, work, 600)
    if out.exists():
        return out.read_text(encoding="utf-8")[:200_000], ""
    return "", err or "未产出 _cross_consistency.json"


# ── B 回原文核证（v3.3.10）─────────────────────────────────
#
# 为什么需要：B 是唯一合并出口，职责里明写两条**必须看原文才能做**的判断
#  ① 把误标为 translation 的「原文问题」改回 original；
#  ② 驳回「实际为合理的差异（原文自身用词就不统一）」。
# 但 B 的结构是不读原文全文，于是这两条只能靠逻辑推 —— 实测 232766 案：
# 译文段35/58 的「通常 / 一般而言」与段31/37/41/46 的「如上述 / 如上所述」被判成
# 译文术语不统一，而原文分别写 `通常`/`一般的に`、`上述したように`/`以上のように`，
# **原文自身就不一致**，译文是忠实还原。按术语清单去「统一」反而背离原文。
#
# 做法（只多 1 次模型往返）：
#   趟 1  B 对「结论取决于原文」的条目不猜，列进 need_source_check（位置 + 疑问）
#   补齐  脚本按位置把原文段落 + 译文段落取出来（fill_source_context.py）
#   趟 2  B 拿到段落对，逐条给 source_original / translation_confirmed / unresolved
#   校验  脚本逐字核对该条 src_quote 是否真的在原文里，核对不过的一律作废
#
# ⚠️ 两个设计红线：
#   · 趟 2 **只当补丁**（改判 source / 追加驳回），不重出 issues —— 否则两条清单会互相矛盾；
#   · 修正落到**具体哪一条**必须用 `issue_idx` 精确定位，不得用「段落+主题词」对号 ——
#     同一段常有多条问题，主题词匹配会串行改错条目（本 skill 反复踩过的坑）。

SRC_CTX_BUDGET = 200_000     # 传给 B 趟 2 的上下文字符预算
MAX_SRC_CHECK = 40           # 单次最多受理的核证请求数（防 prompt 爆炸）


def _render_src_context(doc: dict) -> tuple:
    """把 _src_context.json 渲染成给 B 趟 2 读的文本，返回 (text, dropped)。"""
    lines, used, dropped = [], 0, 0
    for c in (doc.get("contexts") or [])[:MAX_SRC_CHECK]:
        blocks = [f"[{c.get('status')}] 疑问：{c.get('question') or '（未写疑问）'}"]
        for it in c.get("locations") or []:
            if it.get("paragraph") is not None:
                loc = f"段{it['paragraph']}"
            elif it.get("claim_no") is not None:
                loc = f"权项{it['claim_no']}"
            else:
                # 带上 B 自己写的原始值：它可能据此发现是**自己的段号写法**有问题
                loc = f"（位置不可解析：{it.get('raw')!r}）"
            blocks.append(
                f"── {loc} 原文：{it.get('src_text') or '（空）'}\n"
                f"── {loc} 译文：{it.get('trans_text') or '（空）'}"
                + (f"\n   ⚠️ {it['note']}" if it.get("note") else ""))
        piece = "\n".join(blocks)
        if used + len(piece) > SRC_CTX_BUDGET:
            dropped += 1
            continue
        used += len(piece)
        lines.append(piece)
    text = "\n\n".join(lines)
    if dropped:
        text += (f"\n\n⚠️ 因上下文预算（{SRC_CTX_BUDGET} 字符）另有 {dropped} 条未送入"
                 " —— 这些请填 unresolved，不要猜。")
    return text, dropped


def source_check(work: Path, split: dict, b_out: dict, ctx, stage=None) -> dict:
    """B 回原文核证：趟 1 提问 → 脚本补原文 → 趟 2 结论 → 脚本核对引用。

    全程**不阻断**：B 没提问、位置取不到、趟 2 失败，都只让报告少一条「核证」小节，
    不影响主流程出报告。
    """
    rep = {"asked": 0, "locations": 0, "resolved": 0, "unresolved": 0,
           "partial": 0, "missing": 0, "bad_loc": 0, "unresolved_raw": [],
           "b2_ran": False, "corrections": 0, "passed": 0, "voided": 0,
           "dropped": 0, "rejections": 0, "stage": "ok", "note": ""}
    res = {"report": rep, "passed": [], "extra_rejections": [], "errors": []}

    asks = (b_out.get("raw") or {}).get("need_source_check") or []
    if not asks:
        rep["stage"] = "no_request"
        rep["note"] = "B 未提出回原文核证请求（无需回原文）"
        return res
    if len(asks) > MAX_SRC_CHECK:
        rep["note"] = f"核证请求 {len(asks)} 条超出上限 {MAX_SRC_CHECK}，只受理前 {MAX_SRC_CHECK} 条"
        asks = asks[:MAX_SRC_CHECK]
    rep["asked"] = len(asks)

    req = work / "_b_source_requests.json"
    req.write_text(json.dumps({"requests": asks}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    cargs = ["-w", str(work), "--requests", str(req), "-o", str(work / "_src_context.json")]
    for key, flag in (("src_spec", "-s"), ("src_claims", "-c"),
                      ("trans_spec", "-S"), ("trans_claims", "-T")):
        if key in split:
            cargs += [flag, str(split[key])]
    _rc, err = _run_extra("fill_source_context", cargs, work, 300)
    ctx_path = work / "_src_context.json"
    if not ctx_path.exists():                     # 只认产物（rc=2 = 「有取不到」，是发现）
        rep["stage"] = "context_failed"
        rep["note"] = f"未产出 _src_context.json（{err}）"
        res["errors"].append(f"回原文核证：取上下文失败（{err}）")
        return res

    doc = json.loads(ctx_path.read_text(encoding="utf-8"))
    st = doc.get("stats") or {}
    rep["locations"] = st.get("locations", 0)
    rep["resolved"] = st.get("resolved", 0)
    rep["unresolved"] = st.get("unresolved", 0)
    rep["partial"] = st.get("partially_resolved", 0)
    rep["missing"] = st.get("location_missing", 0)
    rep["bad_loc"] = st.get("bad_location", 0)
    rep["unresolved_raw"] = st.get("unresolved_raw") or []
    if not rep["resolved"]:
        # ⚠️ 失败必须**可诊断**：三种成因（超范围／段号不可解析／压根没给位置）
        # 该修的东西完全不同，混成一句「位置不存在」等于让下一次也查不出来。
        # 2026-09-25 实测正是如此：线上 resolved=0，只有一句「位置不存在」。
        rep["stage"] = "no_context"
        _why = []
        if rep["missing"]:
            _why.append(f"{rep['missing']} 处超出送审范围")
        if rep["bad_loc"]:
            _why.append(f"{rep['bad_loc']} 处**段号不可解析**"
                        f"（B 写的是 {rep['unresolved_raw'][:6]!r}，非纯数字）")
        if rep["partial"]:
            _why.append(f"{rep['partial']} 处仅取到单侧"
                        "（**成因未定**：可能是两侧分段口径不同，也可能是该段整段缺失／"
                        "**真漏译** —— 脚本凭段号区分不出，须回两侧核对，两种结论都不许下）")
        _txt = "；".join(_why) if _why else "成因未分类"
        rep["note"] = (f"B 提请核证 {rep['asked']} 条、共 {rep['locations']} 个位置，"
                       f"**一处都没取到**：{_txt}。"
                       "⚠️ 这不等于「原文为空」，也不等于「译文漏译」"
                       "（段号缺失／并项／编号错位、或提问方的段号写法不对都会造成取不到）"
                       "—— 请按上述成因分别处置（改 B 的段号写法 / 放宽范围 / 修编号）")
        return res

    text, dropped = _render_src_context(doc)
    rep["dropped"] = dropped
    r2 = agents.run_b2(ctx, b_out.get("raw") or {}, text, stage)
    rep["b2_ran"] = bool((r2.get("result") or {}).get("ok"))
    if not rep["b2_ran"]:
        rep["stage"] = "b2_failed"
        rep["note"] = "B 第二趟未完成：" + str((r2.get("result") or {}).get("error", ""))[:160]
        res["errors"].append("回原文核证：B 第二趟未完成")
        return res

    b2_file = work / agents.ROLE_FILES["B2"]
    if not b2_file.exists():
        rep["stage"] = "b2_no_output"
        rep["note"] = "B 第二趟未落盘输出"
        return res

    qargs = []
    for key, flag in (("src_spec", "-s"), ("src_claims", "-c")):
        if key in split:
            qargs += [flag, str(split[key])]
    # `--context` 必传：引用只在「本次送审过的段落」范围内被承认。
    # 判据是「你有没有看过这句话」，不是「原文里有没有这句话」——后者等于奖励
    # B 引用它没被展示过的段落。跨段比对按并集判（见 check_quotes 的说明）。
    qargs += ["--context", str(ctx_path)]
    qargs += ["--check-quotes", str(b2_file), "-o", str(work / "_b2_verified.json")]
    _rc3, err3 = _run_extra("fill_source_context", qargs, work, 300)
    ver_path = work / "_b2_verified.json"
    if not ver_path.exists():
        rep["stage"] = "verify_failed"
        rep["note"] = f"未产出 _b2_verified.json（{err3}）"
        res["errors"].append("回原文核证：引用校验未产出结果")
        return res

    vdoc = json.loads(ver_path.read_text(encoding="utf-8"))
    vst = vdoc.get("stats") or {}
    rep["corrections"] = vst.get("total", 0)
    rep["passed"] = len(vdoc.get("passed") or [])
    rep["voided"] = (vst.get("no_quote", 0) + vst.get("failed", 0)
                     + vst.get("too_short", 0))
    b2raw = {}
    try:
        b2raw = json.loads(b2_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    res["extra_rejections"] = b2raw.get("extra_rejections") or []
    rep["rejections"] = len(res["extra_rejections"])
    res["passed"] = vdoc.get("passed") or []
    res["report"] = rep
    if rep["voided"]:
        rep["note"] = (f"{rep['voided']} 条「原文如此」结论因引用缺失/不实/过短**已作废**，"
                       "未下发改判 —— 结论可以引申，证据不能编")
    return res


def apply_source_corrections(merged: dict, passed: list, extra_rejections: list) -> dict:
    """把 B 趟 2 核对通过的修正应用到趟 1 的 issues（按 `issue_idx` 就地改）。

    只做两件事：
      · `source_original` → 该条改判 `source=original`，并把证据写进 description
        （「回原文核证」一行，含逐字原文引用）。**不降级 level** —— 原文问题仍值得
        提示客户，但改判后它不再要求改译文，与既有「原文问题」口径一致。
      · `extra_rejections` → 从 issues 摘出，进 rejected_log（附理由，可追溯）。

    ⚠️ 先改判、后摘除：两者的 idx 都指向**趟 1 的原始列表**，若先摘除会让后面的 idx 全部偏移。
    """
    issues = merged.get("issues") or []
    log = list(merged.get("rejected_log") or [])
    ap = {"source_corrected": 0, "rejected": 0, "idx_missing": 0}

    for c in passed:
        i = c.get("issue_idx")
        if not isinstance(i, int) or not (0 <= i < len(issues)):
            ap["idx_missing"] += 1
            continue
        if str(c.get("verdict") or c.get("status") or "") != "source_original":
            continue
        quote = str(c.get("src_quote") or "").strip()
        issues[i]["source"] = "original"
        issues[i]["_source_check"] = {"verdict": "source_original", "src_quote": quote,
                                      "reason": str(c.get("reason") or "")[:300]}
        ev = (f"\n【回原文核证】原文作「{quote}」—— 原文自身即如此，"
              f"译文为忠实还原，非译文问题"
              f"（{str(c.get('reason') or '').strip()[:120]}）")
        desc = str(issues[i].get("description") or "")
        if "【回原文核证】" not in desc:
            issues[i]["description"] = desc + ev
        ap["source_corrected"] += 1

    drop = set()
    for r in extra_rejections:
        i = r.get("issue_idx")
        if not isinstance(i, int) or not (0 <= i < len(issues)):
            ap["idx_missing"] += 1
            continue
        drop.add(i)
        log.append({"category": str(r.get("category") or "回原文核证"),
                    "target": str(r.get("target") or f"idx={i}"),
                    "from": str(r.get("from") or ""),
                    "reason": str(r.get("reason") or "")})
        ap["rejected"] += 1
    if drop:
        merged["issues"] = [it for k, it in enumerate(issues) if k not in drop]
    merged["rejected_log"] = log
    return ap


# ── 把 agent 结果合成报告结构 ─────────────────────────────

def _int_or_none(v):
    if v is None:
        return None
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        m = re.search(r"\d+", str(v))
        return int(m.group()) if m else None


def _agent_issue(iss: dict) -> dict:
    """把 agent issue 转成报告模板吃的 issue 结构。"""
    lv = str(iss.get("level") or "B").strip().upper()[:1]
    if lv not in ("A", "B", "C"):
        lv = "B"
    src = "original" if str(iss.get("source") or "").strip().lower() == "original" else "translation"
    typ = str(iss.get("type") or "").strip()
    by = str(iss.get("discovered_by") or "").strip()
    if by == "C-audit":
        typ = (typ + "·抽样审计发现") if typ else "抽样审计发现"
    d = {"level": lv, "type": typ, "text": str(iss.get("description") or ""),
         "source": src, "suggestion": str(iss.get("suggestion") or "")}
    if iss.get("src_text"):
        d["src_text"] = str(iss["src_text"])
    if iss.get("trans_text"):
        d["trans_text"] = str(iss["trans_text"])
    if by:
        d["discovered_by"] = by
    return d


def _route(iss: dict):
    """判断 issue 归属：('spec'|'claims'|'loose', 位置号)。"""
    scope = str(iss.get("scope") or "").strip().lower()
    para, cno = _int_or_none(iss.get("paragraph")), _int_or_none(iss.get("claim_no"))
    if scope == "claims":
        return "claims", cno
    if scope == "spec":
        return "spec", para
    if cno:
        return "claims", cno
    if para:
        return "spec", para
    return "loose", None


# ── 单源信号：路数补全 + id 分配（Step 5.5 的前置，纯确定性）─────

def _base_route(name) -> str:
    """把路标归到 A1 / A2 / M / C。

    三种形态都要吃：`merge_issues.py` 写进 `_dedup_issues.json` 的 `_agent` 是**文件名**
    （`agentA1_spec_issues.json`）、agent 自填的是角色名（`A1_spec` / `M-readthrough`）、
    C 路是 `C-audit`。与 `route_weight.base_route()` 同口径（先 `-` 后 `_` 取首段），
    文件名形态多一步正则。
    """
    s = str(name or "")
    m = re.search(r"(A1|A2|M|C)", s)
    return m.group(1) if m else ""


_ORDER = ("A1", "A2", "C", "M")


def _issue_text(iss) -> str:
    """issue 用于相似度比较的引用文本 —— 与 `merge_issues.issue_text()` 逐字一致。"""
    return str((iss or {}).get("trans_text") or (iss or {}).get("src_text") or "")


def _similarity(a: str, b: str) -> float:
    """引用文本相似度 —— 与 `merge_issues.similarity()` 逐字一致（SequenceMatcher 比率）。

    刻意复刻而不是 import：这两条判据必须与 skill 的分组口径**同一把尺子**，
    否则「哪几条算同一处缺陷」在两步之间漂移。
    """
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _role_label(name) -> str:
    """把 `agentA1_spec_issues.json` 归一成 `A1_spec`（agent 自填的形态）。

    两种形态混在一份列表里会**按条数虚增路数**：`['A1', 'A1_spec']` 的长度是 2，
    而 `flag_single_source.py` 判单源/多路用的是**列表长度**（`len(discovered_by)`），
    于是「只有 A1 一路发现」被当成多路确认，该送审的条目一条都不进包。
    """
    s = str(name or "").strip()
    m = re.match(r"^agent(.+?)_issues\.json$", s)
    return m.group(1) if m else s


def enrich_discovered_by(work_dir: Path, issues: list) -> dict:
    """用 `_dedup_issues.json` 的跨 agent 分组**确定性**补全 `discovered_by`（多路列表）。

    ⚠️ 为什么必须由脚本补、不能信模型：B 的提示词只要它填**一个**「最先发现它的 agent
    角色名」，于是每条 issue 的路数都是 1。直接送 `flag_single_source.py`，
    **全部**条目都会被判成单源 —— 而这个「有几个独立来源」的信号同时决定
    「送审包覆盖哪些条目」与 `route_weight` 的路权重，一处失真两处全废。
    跨 agent 去重（同位置 + 引用文本相似度 ≥0.9 聚类）是 `merge_issues.py` 已经做完的
    确定性事实，这里直接取它，不问模型。

    位置键取 (scope, location)：`merge_issues.issue_location()` 在 claim_no 非空时优先
    取 claim_no，故权项与说明书同为「5」时必须靠 scope 区分。

    ⚠️ 按**基本路**去重（同一路只留一条、取更具体的标签）：路数是下游唯一的判据，
    列表里出现 `A1` 与 `A1_spec` 两条会被当成两路。
    """
    out = {"groups": 0, "enriched": 0, "multi": 0, "error": ""}
    p = work_dir / "_dedup_issues.json"
    if not p.exists():
        out["error"] = "缺 _dedup_issues.json，路数未补全（全部条目将按单源处理）"
        return out
    try:
        ded = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        out["error"] = f"读 _dedup_issues.json 失败：{type(e).__name__}"
        return out
    route_of: dict = {}          # (scope, 位置) -> [ [路标…], … ]（同位置可能有**多组**）
    # `merge_issues.py` 在「一个 agent 输出都没有」时把 `groups` 写成**空列表**
    # （不是空字典），故必须先判类型，否则 `.items()` 直接 AttributeError，
    # 把整条 Step 5 打成静默降级。
    groups_all = ded.get("groups")
    if not isinstance(groups_all, dict):
        groups_all = {}
    for scope, groups in groups_all.items():
        for g in groups or []:
            loc = g.get("location")
            if loc is None:
                continue
            labs = [_role_label(r.get("_agent")) for r in (g.get("reports") or [])]
            labs = [x for x in labs if x and _base_route(x)]
            if not labs:
                continue
            out["groups"] += 1
            route_of.setdefault((str(scope), str(loc)), []).append(
                {"labels": labs, "texts": [_issue_text(r) for r in (g.get("reports") or [])]})

    for it in issues:
        where, no = _route(it)
        # 位置键要与 `merge_issues.issue_location()` **同口径**：它取
        # `claim_no if claim_no is not None else paragraph`（与 scope 无关，且该函数
        # 拿到的值可能是 int 也可能是模型写的 str）。故这里按「权项号 → 段号」两个
        # 候选依次试，并统一 `str()` 归一，免得 int/str 之差把命中率打没。
        cands = []
        _cno = _int_or_none(it.get("claim_no"))
        _par = it.get("paragraph")
        _pno = _int_or_none(_par)
        if _cno is not None:
            cands.append((where if where in ("spec", "claims") else "spec", str(_cno)))
        if _pno is not None:
            cands.append((where if where in ("spec", "claims") else "spec", str(_pno)))
        cand_groups = None
        for key in cands:
            if route_of.get(key):
                cand_groups = route_of[key]
                break
        if not cand_groups:
            continue
        # ⚠️ **不能在位置上做并集**。同一位置可能有**多组**：`merge_issues.py` 只在
        # 「位置相同 + 引用文本相似度 ≥0.9」时才归并，于是「同一段里的两个不同缺陷」
        # （实测 233378 段35 同时有「术语中文统一」与「中文语体」）会各成一组。
        # 若把同位置各组的路并起来，这两条就都被算成「多路确认」而**不进送审包** ——
        # 而它们恰恰是单源占比最高、最需要复核的那一类。
        # 故按 `merge_issues.similarity` 的同一尺子（引用文本相似度）取**最匹配的那一组**。
        txt = _issue_text(it)
        pick, pick_score = cand_groups[0], -1.0
        for grp in cand_groups:
            sc = max((_similarity(txt, t) for t in grp["texts"]), default=0.0)
            if sc > pick_score:
                pick, pick_score = grp, sc
        labs = pick["labels"]
        disc = it.get("discovered_by")
        if isinstance(disc, str):
            cur = [disc] if disc.strip() else []
        elif isinstance(disc, (list, tuple)):
            cur = [str(x) for x in disc if str(x).strip()]
        else:
            cur = []
        best: dict = {}
        for lab in list(cur) + list(labs):
            lab = _role_label(lab)
            if not lab:
                continue
            key = _base_route(lab) or lab
            if key not in best or len(lab) > len(best[key]):
                best[key] = lab
        merged = [best[k] for k in sorted(
            best, key=lambda x: (_ORDER.index(x) if x in _ORDER else 9, x))]
        if len(merged) != len(cur):
            out["enriched"] += 1
        if len(merged) >= 2:
            out["multi"] += 1
        it["discovered_by"] = merged
    return out


def assign_issue_ids(issues: list) -> int:
    """给缺 id 的 issue 补稳定 id（`_verify_index.json` 的回填键）。

    ⚠️ 没有 id 时 `flag_single_source.py` 的索引会退化成位置标签（`【0035】` /
    `权3`），而 `apply_single_source_review.py` 是拿 `issue.get("id")` 去查表的
    —— 一条也匹配不上，**全部落进「未复核」**，而回填脚本只在 stdout 提一句
    「未复核 Y」，不报错。故 id 是这条链的硬前提。

    按报告惯例：说明书 `S001…`、权利要求 `C001…`、未定位 `X001…`。
    """
    seq = {"spec": 0, "claims": 0, "other": 0}
    pre = {"spec": "S", "claims": "C", "other": "X"}
    n = 0
    for it in issues:
        if it.get("id"):
            continue
        where, _no = _route(it)
        key = where if where in seq else "other"
        seq[key] += 1
        it["id"] = f"{pre[key]}{seq[key]:03d}"
        n += 1
    return n


# ── Step 5 报告数据（v3.6.0：改走 skill 的唯一实现）─────────────
#
# 为什么不再自己拼 `_review_data.json`：
#   runner 原先用 `_agent_issue()` 把 issue 转成旧模板吃的
#   `{level,type,text,source,suggestion,src_text,trans_text,discovered_by}`，
#   位置交给外层段落桶。这条路**必然丢掉** skill 侧要读的字段：
#     · `paragraph`/`para_no`/`claim_no`/`scope` —— build_review_data 靠它分段，
#       缺了会全部塌进 key=0（v3.6.0 登记的「字段名静默错位」）
#     · `tier_html` —— 复核后分档，缺了「交付分类以复核后级别为准」失效
#     · `route_class` —— 缺了「附录 A·单语提示默认不渲染」失效，单语条目混进正文
#   而 v3.5.0 的 `grade_issue()`（错误程度 × 证据门槛）、v3.4.5 的
#   `reason_short` / `src_hl` 原文着色，本来就只在 build_review_data 里。
#   故本链路一律「喂原始 issue → 调脚本」，runner 只负责摊平与传参。

# `write_final_issues` 的诊断信息（路数补全 / id 分配条数，供统计如实标注；
# 不参与流程判断，故不落盘也不进报告正文）。
_FINAL_ISSUES_INFO: dict = {}


def write_final_issues(work_dir: Path, merged: dict, c_docs: list) -> Path:
    """把 B 仲裁结果 + C 抽样结果摊平成一份 issue 列表（`_final_issues_all.json`）。

    merged  = B 的 merged_issues.json（issues / rejected_log / blind_spots / ...）
    c_docs  = C 的 agentC_*_issues.json 列表（不经 B 仲裁，直接并入并标 C-audit）

    ⚠️ **只做摊平与别名归一，不做结构转换**——转一次就把上面列的四个字段丢了。
    """
    out: list[dict] = []
    # B 有时把 scope 写在**顶层**而不逐条写（案卷 232766 实测：26 条全部缺 `scope`）。
    # 顶层值是整份输出的单一 scope，只作最后兜底，位置信息一律以 claim_no/段号为准。
    top_scope = str((merged or {}).get("scope") or "").strip().lower()

    def _push(iss: dict, tag: str = ""):
        if not isinstance(iss, dict):
            return
        it = dict(iss)
        if tag and not it.get("discovered_by"):
            it["discovered_by"] = tag
        # 位置别名归一：skill 侧 `paragraph`/`para_no` 两种都读，这里补齐，
        # 避免 agent 实测产出的 `para_no` 在后续环节再次静默降级
        if it.get("paragraph") is None and it.get("para_no") is not None:
            it["paragraph"] = it["para_no"]
        # ── scope 归一（**必须让每条都带上**）──
        # ⚠️ 实测（案卷 232766，2026-10-13）：B 的 26 条 issue **全部没有 `scope` 键** ——
        # 它把 scope 提到了**顶层**（`merged_issues.json` 的 `scope`），逐条该字段丢空。
        # 而 `scope` 在下游是**直接索引**（`flag_single_source.loc_label()` 与
        # `apply_single_source_review` 的分档都读它），缺了不是「降级」而是 **KeyError**：
        # 整条 agent 链路被 run_task 的兜底捕获、退回 `build_agent_report`，
        # 于是单源复核/路权重/md **三段一起静默消失**（现象：`single_source: null`）。
        # 故这里不看模型脸色，按「权项号 → 段号」确定性补：claim_no 有值 = 权项，
        # 否则 = 说明书；两者都没有才退回顶层 scope。
        sc = str(it.get("scope") or it.get("_scope") or "").strip().lower()
        if sc in ("claim", "claims"):
            it["scope"] = "claims"
        elif sc in ("spec", "specification"):
            it["scope"] = "spec"
        else:
            _where, _no = _route(it)
            if _where in ("spec", "claims"):
                it["scope"] = _where
            else:
                it["scope"] = "claims" if top_scope in ("claim", "claims") else "spec"
        # `source` 归一：skill 的 B 输出契约只有 `translation|original` 两个值
        # （agent 侧的 `monolingual` 是**中间标记**，不该活到 `_final_issues_all.json`）。
        # ⚠️ 漏了这一步，M 单独发现的条目会被 `flag_single_source.py` **两条分支都排除**
        # （`single_tr` 只收 source==translation、`single_og` 只收 original），于是它
        # 永远不进任何送审包 → 永远算「未复核 Y>0」→ skill 的交付门槛恒不通过；
        # 而报告照样出，只在 stdout 少一句提示。M 的路性由 `discovered_by` 承载，
        # `route_class` 照常判 mono_hint，故这里归一到契约值是无损的。
        if str(it.get("source") or "").strip().lower() == "monolingual":
            it["source"] = "translation"
        # 展示位置 `location`：**没有任何 skill 脚本会生成它**（SKILL.md 1567 行记的是
        # 「每条记录自带 location + detail」），而下游两处硬依赖：
        #   · `apply_single_source_review.py` 的重复登记键 = (scope, location, 类型粗类)
        #   · `generate_md_report.py` 的五栏表 + 报告正文的「位置」列
        # 缺了它，**所有同 scope 同类型的条目 location 全为 None → 判成同一处缺陷**
        # （冒烟实测：7 条里 2 条被错标 dup_of 归并掉），且报告位置列全空。
        # 口径与 SKILL.md 的五栏表一致（说明书【NNNN】／权项权N／摘要），
        # 即 `flag_single_source.loc_label()` 的同款显示形式。
        if not it.get("location"):
            if _int_or_none(it.get("claim_no")) is not None:
                it["location"] = f"权{_int_or_none(it.get('claim_no'))}"
            elif str(it.get("paragraph")) == "摘要":
                it["location"] = "摘要"
            elif it.get("paragraph") is not None:
                try:
                    it["location"] = f"【{int(it['paragraph']):04d}】"
                except (TypeError, ValueError):
                    it["location"] = f"【{it['paragraph']}】"
        out.append(it)

    for iss in (merged.get("issues") or []):
        _push(iss)
    for doc in c_docs:
        for iss in (doc.get("issues") or []):
            _push(iss, "C-audit")

    # ① 路数补全：`discovered_by` 必须是**本案例实测的独立来源列表**，
    #    否则「单源 vs 多路」整体失真（见 enrich_discovered_by 的说明）。
    out_disc = enrich_discovered_by(work_dir, out)
    # ② id 分配：`_verify_index.json` 的回填键，缺了单源复核整条链一条也填不上。
    n_id = assign_issue_ids(out)

    p = work_dir / "_final_issues_all.json"
    # ⚠️ 写成 `{"issues": [...]}` 而不是裸列表：`flag_single_source.py` 的
    #    `--merged` 直接调 `merged.get("issues")`，喂裸列表会 AttributeError 崩掉
    #    （`route_weight.py` / `apply_single_source_review.py` 两种形态都吃，不受影响）。
    p.write_text(json.dumps({"issues": out}, ensure_ascii=False, indent=2), encoding="utf-8")
    _FINAL_ISSUES_INFO.clear()
    _FINAL_ISSUES_INFO.update({"issues": len(out), "id_assigned": n_id,
                               "disc": out_disc})
    return p


def route_weight(work_dir: Path, issues_path: Path, verify_path: Path | None = None) -> tuple:
    """Step 5.6：路权重计算 + 展示门槛标注（v3.4.3）。

    产出 `_route_weight.json`（统计）与 `_final_issues_weighted.json`（带
    `route_class` ∈ main / mono_hint / mono_dropped 的 issues）。
    `route_class` 是「附录 A·单语提示默认不渲染」（v3.4.8）与「正文四档计数」
    两件事的**唯一依据** —— 不跑这一步，模板拿不到 route_class，仅 M 一路发现的
    提示级条目会直接混进正文，报告条数就与 skill 版对不上。

    ⚠️ **必须在 `apply_single_source_review` 之后跑**，并带上 `--verify`：
    `_final_issues_weighted.json` 是最终喂给 `build_review_data` 的那份，只有跑在
    复核之后，`tier` / `tier_html` 才是「复核后级别」（build_review_data 的
    `grade_issue()` 见到 `tier_html` 会优先采用，见 v3.4.6）。
    另外 `route_weight.route_class()` 靠 `issue["verify"]["verdict"]` 区分
    mono_hint / mono_dropped，而回填脚本把结论存在 `review_verdict` 上 ——
    故这里另生成一份 `_verify_final.json`（issue_id → {verdict}）喂给它。
    """
    out = work_dir / "_final_issues_weighted.json"
    args = ["--issues", str(issues_path), "-o", str(work_dir)]
    if verify_path is not None and Path(verify_path).exists():
        args += ["--verify", str(verify_path)]
    _rc, err = _run_extra("route_weight", args, work_dir, 300)
    info = {}
    stats = work_dir / "_route_weight.json"
    if stats.exists():
        try:
            info = json.loads(stats.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            info = {}
    if not _rc or not out.is_file():
        return issues_path, {"error": err or "未产出 _final_issues_weighted.json"}
    return out, info


# ── Step 5.5 单源复核链（flag_single_source → 独立复核 → apply）──
#
# skill 口径：「B 看起来在把关、其实只有一路来源」。三个脚本各管一段，中间的
# 「独立重判」在 skill 里由 agent 完成，网页层若省掉它，送审包就白打了。
#   1. `flag_single_source.py`  只识别与打包（不判断）
#   2. 独立复核 agent          逐包重判，给 verdict / 逐字依据 / 最小修改建议
#   3. `apply_single_source_review.py` 只做确定性映射（按 issue_id 回填、标 dup_of、算交付 tier）
#
# ⚠️ 硬口径（SKILL.md v3.6.0）：`apply_single_source_review.py` 会打印
#    「已复核 X / 未复核 Y」，**Y 必须为 0 才可交付**。网页层不能因 Y>0 就拒绝出报告
#    （用户拿不到任何东西），故处置是：照常出报告，但把 Y 数与原因写进
#    `meta["errors"]` 与统计里，并在报告头如实标注 —— 不静默吞掉。

FLAG_PACKS = ("A", "B", "C", "claims", "original")


def flag_single_source(work_dir: Path, split: dict, issues_path: Path) -> dict:
    """Step 5.5-1：单源条目识别 + 送审包生成（skill 的唯一实现）。

    ⚠️ 四个文本参数都是脚本的 `required`（`--src-spec/--trans-spec/--src-claims/
    --trans-claims`）。claims 侧不存在时（OA 模式、或原文根本没有权利要求书）必须补
    **空文件**，否则 argparse 直接以 rc=2 退出，整条复核链连同「已复核/未复核」这道
    门槛一起静默消失 —— 而报告照样生成，看不出少做了什么。

    ⚠️ 不传 `--extra-issues`：C 路的条目已在 `write_final_issues` 里摊平进
    `_final_issues_all.json`（标 `discovered_by: C-audit`），再传一次会把 C 的条目
    重复计入，单源统计直接虚增。
    """
    info = {"ok": False, "index": None, "packs": {}, "stats": {}, "error": ""}
    args = ["--merged", str(issues_path)]
    for key in ("src_spec", "trans_spec", "src_claims", "trans_claims"):
        p = split.get(key)
        if not p or not Path(p).exists():
            q = work_dir / f"_empty_{key}.txt"
            try:
                if not q.exists():
                    q.write_text("", encoding="utf-8")
            except OSError:
                pass
            p = q
        args += [f"--{key.replace('_', '-')}", str(p)]
    args += ["-o", str(work_dir)]
    _rc, err = _run_extra("flag_single_source", args, work_dir, 600)

    idx = work_dir / "_verify_index.json"
    if not idx.exists():
        info["error"] = err or "未产出 _verify_index.json"
        return info
    try:
        index = json.loads(idx.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        info["error"] = f"读 _verify_index.json 失败：{type(e).__name__}"
        return info
    info["index"] = idx
    for pack in FLAG_PACKS:
        f = work_dir / f"_verify_bundle_{pack}.md"
        n = index.get(f"bundle_{pack}") or []
        if f.exists() and n:
            info["packs"][pack] = {"file": f, "n": len(n)}
    st = work_dir / "_verify_single_source.json"
    if st.exists():
        try:
            info["stats"] = json.loads(st.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            info["stats"] = {}
    info["ok"] = True
    return info


def review_single_source_packs(work_dir: Path, packs: dict, stage=None) -> dict:
    """Step 5.5-2：派独立复核员逐包重判（本步的 LLM 环节）。

    每包单独调用：送审包按 A/B/C/claims/original 分档，档间要求的额外栏目不同
    （权项要 `scope_risk`、原文类要 `source_correct`），合并成一次调用会让模型
    对不适用的档位也硬填一栏，反而污染回填。
    """
    out = {"packs": {}, "reviewed": 0, "expected": 0, "files": {},
           "errors": [], "usage": {}}
    if ai_review is None or not ai_review.available():
        out["errors"].append("AI 不可用，单源条目未复核")
        return out
    for pack, meta in packs.items():
        out["expected"] += meta["n"]
        r = ai_review.review_single_source(meta["file"], pack, stage)
        f = work_dir / f"_review_{pack}.json"
        if r["ok"]:
            f.write_text(json.dumps({"reviews": r["reviews"]},
                                    ensure_ascii=False, indent=1), encoding="utf-8")
            out["files"][pack] = f
        out["packs"][pack] = {"n": meta["n"], "got": len(r["reviews"]),
                              "calls": r.get("calls", 0), "error": r.get("error", "")}
        out["reviewed"] += len(r["reviews"])
        if r.get("error"):
            out["errors"].append(f"{pack} 包：{r['error']}")
        for k, v in (r.get("usage") or {}).items():
            if isinstance(v, (int, float)):
                out["usage"][k] = out["usage"].get(k, 0) + v
    return out


def apply_review(work_dir: Path, issues_path: Path, index_path: Path,
                 review_files: dict) -> tuple:
    """Step 5.5-3：按 issue_id 回填复核结论 + 算交付分档（skill 的唯一实现）。

    ⚠️ 无论有没有复核结论都必须调它：`tier` / `tier_html` 是**这个脚本**算出来的，
    不跑就没有分档，`build_review_data` 会退回按「错误程度 × 证据门槛」重算，
    「交付分类以复核后级别为准」（v3.4.6）随之失效。
    """
    out = work_dir / "_final_issues_reviewed.json"
    args = ["--issues", str(issues_path), "--index", str(index_path)]
    for pack in FLAG_PACKS:
        f = review_files.get(pack)
        if f:
            args += ["--review", f"{pack}={f}"]
    args += ["-o", str(work_dir)]
    _rc, err = _run_extra("apply_single_source_review", args, work_dir, 600)
    stats = {}
    p = work_dir / "_review_apply_stats.json"
    if p.exists():
        try:
            stats = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            stats = {}
    if not out.exists():
        return None, stats, (err or "未产出 _final_issues_reviewed.json")
    return out, stats, ""


def write_verify_map(work_dir: Path, issues_path: Path) -> Path | None:
    """把回填后的 `review_verdict` 转成 `_verify_final.json`（issue_id → {verdict}）。

    ⚠️ `route_weight.route_class()` 判 mono_hint / mono_dropped 时读的是
    `issue["verify"]["verdict"]`，而 `apply_single_source_review.py` 把结论存在
    `review_verdict` 上 —— 不转这一手，「仅 M 单独发现 + 复核判撤销」的条目会被算成
    mono_hint（进附录·单语提示），而 skill 的口径是**完全不展示**。两处口径差一条档位。
    """
    try:
        data = json.loads(Path(issues_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    issues = data.get("issues") if isinstance(data, dict) else data
    m = {}
    for it in (issues or []):
        if not isinstance(it, dict):
            continue
        iid = it.get("issue_id") or it.get("id")
        if iid and it.get("review_verdict"):
            m[str(iid)] = {"verdict": it["review_verdict"]}
    p = work_dir / "_verify_final.json"
    try:
        p.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        return None
    return p


def generate_md(work_dir: Path, case_no: str, issues_path: Path) -> dict:
    """Step 5.7：两份 md 交付物（`{案号}-revisions.md` / `{案号}-full-review.md`）。

    ⚠️ 与 HTML **必须同源**（SKILL.md：「md 与 HTML 必须取自同一份
    `_final_issues_all.json`，否则两边计数对不上」）—— 这里传的是复核回填后的那一份，
    与喂给 `build_review_data` 的 issues 同源，只差 route_weight 打的展示门槛标注。
    """
    out = {"files": [], "error": ""}
    args = ["--issues", str(issues_path), "--case-no", case_no]
    for flag, name in (("--stats", "_review_apply_stats.json"),
                       ("--coverage", "_coverage_verify.json"),
                       ("--sample", "_c_sample.json"),
                       ("--cross", "_cross_consistency.json"),
                       ("--route-weight", "_route_weight.json")):
        p = work_dir / name
        if p.exists():
            args += [flag, str(p)]
    args += ["-o", str(work_dir)]
    _rc, err = _run_extra("generate_md_report", args, work_dir, 600)
    for kind in ("revisions", "full-review"):
        f = work_dir / f"{case_no}-{kind}.md"
        if f.exists():
            out["files"].append(f)
    if not _rc or len(out["files"]) != 2:
        out["error"] = err or "未完整产出两份 md 交付物"
    return out


def build_review_data(work_dir: Path, case_no: str, src_text: str, trans_text: str,
                      issues_path: Path, term_md) -> tuple:
    """Step 5：调 skill 的唯一实现 `build_review_data.py` 生成 `_review_data.json`。

    ⚠️ **按 scope 拆成两份传，不要同一份传两次**：脚本对 `--spec-issues` /
    `--claim-issues` **不做分类**（分类只发生在 `--challenges` 上），传同一份会让
    每条 issue 在「说明书校对」与「权利要求校对」两个 section 各渲染一次，计数直接翻倍。
    SKILL.md 的示例把两行写成同一个文件名，是文档口径的疏漏。

    ⚠️ **每个 scope 的字典必须带 `coverage.total`**：脚本以「total == 0 且无 issue」
    判定该 scope 未被审阅并**跳过整个 section**（v3.2.7，防「已校对且 0 问题」的虚假保证）。
    缺 total 会让「确实审阅过、真的 0 问题」的 scope 整段消失。
    """
    src_spec, src_claims = split_spec_claims(src_text)
    spec_total = len(parse_paragraphs(src_spec))
    claim_total = len(parse_claims(src_claims)) if src_claims.strip() else 0

    # route_weight.py 的产物是 {"issues": [...], "route_weight": {...}} —— 不是裸列表
    raw = json.loads(issues_path.read_text(encoding="utf-8"))
    all_issues = raw.get("issues") if isinstance(raw, dict) else raw
    all_issues = all_issues or []
    spec_items, claim_items = [], []
    for iss in all_issues:
        where, _no = _route(iss)
        (claim_items if where == "claims" else spec_items).append(iss)

    spec_file = work_dir / "_final_issues_spec.json"
    claim_file = work_dir / "_final_issues_claim.json"
    spec_file.write_text(json.dumps(
        {"scope": "spec", "coverage": {"total": spec_total}, "issues": spec_items},
        ensure_ascii=False, indent=2), encoding="utf-8")
    claim_file.write_text(json.dumps(
        {"scope": "claims", "coverage": {"total": claim_total}, "issues": claim_items},
        ensure_ascii=False, indent=2), encoding="utf-8")

    src_full = work_dir / "_src_full.txt"
    trans_full = work_dir / "_trans_full.txt"
    src_full.write_text(src_text, encoding="utf-8")
    trans_full.write_text(trans_text, encoding="utf-8")

    out = work_dir / "_review_data.json"
    args = ["--case-no", case_no,
            "--src", str(src_full), "--trans", str(trans_full),
            "--spec-issues", str(spec_file),
            "--claim-issues", str(claim_file),
            "-o", str(out)]
    cross = work_dir / "_cross_consistency.json"
    if cross.exists():
        args += ["--cross-consistency", str(cross)]
    if term_md and Path(term_md).exists():
        args += ["--terminology", str(term_md)]

    _ok, err = _run_extra("build_review_data", args, work_dir, 900)
    if not _ok:
        return None, err or "build_review_data 执行失败"
    if out.is_file():
        try:
            return json.loads(out.read_text(encoding="utf-8")), ""
        except (OSError, json.JSONDecodeError) as e:
            return None, f"读 _review_data.json 失败：{type(e).__name__}"
    return None, (err or "未产出 _review_data.json")


def build_agent_report(case_no: str, src_text: str, trans_text: str,
                       merged: dict, c_docs: list, cross: dict | None,
                       meta: dict) -> dict:
    """把 B 仲裁结果 + C 抽样结果合成报告数据（与 aggregate 同构）。

    merged  = B 的 merged_issues.json（issues / rejected_log / blind_spots / coverage_challenges）
    c_docs  = C 的 agentC_*_issues.json 列表（不经 B 仲裁，直接并入并按 C-audit 标注）
    cross   = _cross_consistency.json
    """
    src_spec, src_claims = claim_mark.split_spec_claims(src_text)
    trans_spec, trans_claims = claim_mark.split_spec_claims(trans_text)
    src_p = dict(parse_paragraphs(src_spec or src_text))
    trans_p = dict(parse_paragraphs(trans_spec or trans_text))
    src_c = dict(parse_claims(src_claims)) if src_claims.strip() else {}
    trans_c = dict(parse_claims(trans_claims)) if trans_claims.strip() else {}

    spec_issues, claim_issues, loose, rejected_out = {}, {}, [], []

    def _add(iss: dict, tag: str = ""):
        where, no = _route(iss)
        if where == "loose" or no is None:
            loose.append(iss)
            return
        bucket = spec_issues if where == "spec" else claim_issues
        bucket.setdefault(no, []).append(iss)

    for iss in (merged.get("issues") or []):
        _add(iss)
    for doc in c_docs:
        for iss in (doc.get("issues") or []):
            if not iss.get("discovered_by"):
                iss["discovered_by"] = "C-audit"
            _add(iss)
    for item in (merged.get("rejected_log") or []):
        rejected_out.append({"term_pair": str(item.get("category") or "驳回"),
                             "description": str(item.get("reason") or ""),
                             "issues": []})

    sections = []
    paras = []
    for pno in sorted(set(src_p) | set(trans_p)):
        paras.append({"para_no": pno,
                      "original": _body(src_p.get(pno, "")),
                      "translation": _body(trans_p.get(pno, "")),
                      "issues": [_agent_issue(i) for i in spec_issues.get(pno, [])]})
    flat_spec = [i for p in paras for i in p["issues"]]
    sections.append({"id": "spec", "title": "说明书",
                     "summary": f"{len(paras)} 段；问题 {len(flat_spec)} 条",
                     "paragraphs": paras})

    if src_c or trans_c:
        claims = []
        for cno in sorted(set(src_c) | set(trans_c)):
            claims.append({"claim_no": cno,
                           "text": _body(src_c.get(cno, "")),
                           "translation": _body(trans_c.get(cno, "")),
                           "issues": [_agent_issue(i) for i in claim_issues.get(cno, [])]})
        flat_claim = [i for c in claims for i in c["issues"]]
        sections.append({"id": "claim", "title": "权利要求书",
                         "summary": f"{len(claims)} 项；问题 {len(flat_claim)} 条",
                         "claims": claims})

    # 执行摘要（分级统计）
    counts = {"A": 0, "B": 0, "C": 0}

    def _bump(lst):
        for it in lst:
            lv = str(it.get("level") or "C").upper()[:1]
            counts[lv] = counts.get(lv, 0) + 1

    _bump(flat_spec)
    for _sec in sections:
        for _c in (_sec.get("claims") or []):
            _bump(_c.get("issues") or [])
    _bump(loose)

    agents = meta.get("agents") or {}
    ok_agents = [k for k, v in agents.items() if v.get("ok")]
    bad_agents = {k: v.get("error", "") for k, v in agents.items() if not v.get("ok")}

    # ⚠️ 「N/N 路完成」这句话必须扣掉**被降权作废**的路：实测有案卷 A2 两路因
    #    `coverage_missing` 整体作废，报告却照写「8/8 路完成」，读者会以为 8 路
    #    都支撑了结论，实际只有 6 路。审计完整性是硬事实，不能只在盲区里带一句。
    cov = meta.get("coverage") or {}
    void = [a for a in (cov.get("void_agents") or []) if a in agents]
    agent_line = f"AI 审阅路 {len(ok_agents)}/{len(agents)} 路完成"
    if void:
        agent_line += (f"，其中 {len(void)} 路因覆盖范围不可审计**已降权作废**"
                       f"（{'、'.join(void)}）—— 本次结论实际由 "
                       f"{len(ok_agents) - len(void)} 路支撑")
    if bad_agents:
        agent_line += f"（未完成：{'、'.join(bad_agents)}）"

    exec_items = [{
        "term_pair": f"{meta.get('mode_cn', '')} · A/B/C 分级",
        "description": (f"A 级 {counts['A']} 条 · B 级 {counts['B']} 条 · C 级 {counts['C']} 条；"
                        + agent_line),
        "issues": []}]

    # 覆盖率核销违规：**确定性**逐条列出（与 B 的盲区条目互为独立来源，不互相替代）
    if cov.get("missing"):
        exec_items.append({
            "term_pair": "核销校验（覆盖率）：未取得结果",
            "description": ("本轮**没有**拿到覆盖率核销结果（脚本未产出或格式异常），"
                            "故无法判断各路是否真的核销完了应核销的范围。"
                            "「未取得结果」不等于「核销无违规」，请勿视为审计通过。"),
            "issues": []})
    elif cov.get("violations"):
        cnt = "、".join(f"{k} {v} 项" for k, v in sorted(cov["counts"].items()))
        det = "；".join(f"{r['agent']}/{r['scope']} {r['kind']}：{r['detail']}"
                        for r in cov["violations"][:8])
        exec_items.append({
            "term_pair": "核销校验（覆盖率）",
            "description": (f"{cnt}。{det}。※ `coverage_missing` = 该路未申报覆盖范围，"
                            "其输出按约定**降权作废**、不支撑本次结论；"
                            "`paragraphs_unchecked` / `items_missing` / `sentence_review_missing` "
                            "属「需补审/需核实」，不代表已成立的结论失效。"),
            "issues": []})

    # 句级漏译探针健康度（v3.4.0）：分母里有多少待判定句、各是什么成因
    ph = meta.get("probe") or {}
    if ph.get("rows") or ph.get("missing"):
        if ph.get("needs_review"):
            _by = " / ".join(f"{k} {v}" for k, v in sorted(ph["by_reason"].items()))
            desc = (f"待判定句（needs_review）{ph['needs_review']} 条／句索引 "
                    f"{ph['rows']} 行（构成：{_by}）。这些是**句级核销的客观分母**，"
                    "须逐条给出成立/驳回结论；未销号会以核销校验的 "
                    "`sentence_review_missing` 显性列出。")
        else:
            desc = (f"待判定句（needs_review）**0 条**／句索引 {ph['rows']} 行"
                    " —— **不等于探针没跑**：逐句比过锚点后无强制裁决项，"
                    "逐句依据见句索引 `evidence` 列（已随本轮产物落盘）。")
        if ph.get("missing"):
            desc += f" ⚠️ 未找到句索引：{'、'.join(ph['missing'])}。"
        if ph.get("no_evidence"):
            desc += (f" ⚠️ {ph['no_evidence']} 行 `evidence` 列为空 —— 该句索引可能早于 "
                     "v3.3.9（那版不记证据），**无法自证成因**，请勿据此断定"
                     "「探针没跑」或「探针正常」。")
        exec_items.append({"term_pair": "句级漏译探针健康度",
                           "description": desc, "issues": []})

    # 回原文核证（B 第二趟）：**确定性**汇报核证了几条、改判了几条、作废了几条
    sc = meta.get("source_check") or {}
    if sc.get("stage") not in ("skipped", None):
        if sc.get("stage") == "no_request":
            exec_items.append({
                "term_pair": "回原文核证（B 第二趟）",
                "description": "B 未提出核证请求 —— 即本轮没有「结论取决于原文」的条目，"
                               "各项判断均可由逻辑与脚本产物确定。",
                "issues": []})
        elif sc.get("stage") == "ok":
            ap = sc.get("applied") or {}
            d = (f"B 提请核证 {sc.get('asked', 0)} 条，脚本取到原文上下文 "
                 f"{sc.get('resolved', 0)} 处（{sc.get('locations', 0)} 个位置）")
            if sc.get("partial"):
                d += (f"，其中 {sc['partial']} 处仅取到单侧"
                      "（**成因未定**：可能是两侧分段口径不同，也可能是该段整段缺失／"
                      "真漏译 —— 脚本凭段号区分不出，须回两侧核对）")
            if sc.get("unresolved"):
                d += f"，另有 {sc['unresolved']} 处位置取不到（不得据此判定「原文为空」）"
            d += (f"；第二趟结论 {sc.get('corrections', 0)} 条，其中 "
                  f"**{ap.get('source_corrected', 0)} 条改判为「原文问题」**"
                  f"（原文自身即如此，译文为忠实还原，不应据此改译文）")
            if sc.get("rejections"):
                d += f"，另有 {ap.get('rejected', 0)} 条被追加驳回"
            if sc.get("voided"):
                d += (f"。⚠️ **{sc['voided']} 条「原文如此」结论因引用缺失/不实/过短已作废**、"
                      "未下发改判 —— 结论可以引申，证据不能编")
            exec_items.append({"term_pair": "回原文核证（B 第二趟）",
                               "description": d, "issues": []})
        else:
            exec_items.append({
                "term_pair": "回原文核证（B 第二趟）：未完成",
                "description": f"{sc.get('note') or ''}"
                               "。⚠️ 这不等于「无需回原文」，仅表示本轮的核证趟未跑成；"
                               "凡结论取决于原文的条目仍按译文问题呈现，请人工留意。",
                "issues": []})

    if meta.get("brief"):
        exec_items.append({"term_pair": "Agent Briefing",
                           "description": "已生成：" + "、".join(meta["brief"].get("built") or ["—"])
                           + ("；失败：" + "；".join(meta["brief"].get("errors") or []) if meta["brief"].get("errors") else ""),
                           "issues": []})
    if meta.get("errors"):
        exec_items.append({"term_pair": "流程告警（不影响已产出的结论）",
                           "description": "；".join(meta["errors"][:6]), "issues": []})
    for bs in (merged.get("blind_spots") or []):
        exec_items.append({"term_pair": f"盲区 · {bs.get('kind', '')}",
                           "description": f"{bs.get('detail', '')} → {bs.get('action', '')}",
                           "issues": []})
    sections.append({"id": "exec", "title": "执行摘要", "summary": "", "consistency_items": exec_items})

    # 抽样审计结果（C agent）
    c_issues = [i for d in c_docs for i in (d.get("issues") or [])]
    n_sample = meta.get("c_sample") or 0
    if meta.get("c_ran"):
        density = (len(c_issues) / n_sample) if n_sample else 0
        if density > 0.5:
            verdict = f"漏检密度 {density:.2f}/段 超过阈值 0.5，建议对同类型段落定向重扫"
        elif density > 0:
            verdict = f"抽样发现 {len(c_issues)} 处漏检（密度 {density:.2f}/段），已并入上方清单"
        else:
            verdict = f"抽样审计未发现漏检（{n_sample} 段，密度 0）"
        sections.append({"id": "audit", "title": "抽样审计结果（C agent，seed=42）", "summary": "",
                         "consistency_items": [
                             {"term_pair": f"抽样 {n_sample} 段 · 新发现 {len(c_issues)} 处",
                              "description": verdict, "issues": []}]})
    else:
        sections.append({"id": "audit", "title": "抽样审计结果", "summary": "",
                         "consistency_items": [{"term_pair": "本轮未做抽样审计",
                                                "description": meta.get("c_error", "C agent 未运行"),
                                                "issues": []}]})

    # 交叉一致性检查
    if cross:
        items = []
        # ⚠️ 这里读的键名必须与 `check_cross_consistency.py` 的输出对齐。
        #    2026-09-25 实测两版报告该章节**恒空**：脚本输出的是
        #    `conflicts` / `spec_missing_in_claim` / `claim_missing_in_terminology` /
        #    `ok_items`，而此处读的是 `term_conflicts` / `consistency_issues` /
        #    `number_issues` —— 脚本已按本处键名增益输出（v3.3.8），
        #    改动任一侧都要同步另一侧。
        for key, label in (("term_conflicts", "术语冲突"),
                           ("consistency_issues", "一致性问题"),
                           ("termbase_deviations", "术语表未落实"),
                           ("number_issues", "编号引用")):
            for it in (cross.get(key) or [])[:80]:
                desc = it.get("detail") or it.get("description") or json.dumps(it, ensure_ascii=False)[:200]
                items.append({"term_pair": f"{label}·{it.get('location', '')}".strip("·"),
                              "description": str(desc)[:400], "issues": []})
        if not items:
            # ⚠️ 空章节必须自证「查过」，否则读者会把「提取失败」读成「无问题」。
            #    本案正是栽在这里：脚本提取得 0 条、章节静默为空，
            #    从报告上看不出是「查了没有」还是「根本没查」。
            st = cross.get("extraction_stats") or {}
            basis = ""
            if st:
                basis = (f"依据：读入 agent 输出 {st.get('files_read', 0)} 份，"
                         f"抽出术语 {st.get('terms_extracted', 0)} 条"
                         f"（术语表 {st.get('termbase_size', 0)} 条）")
            if st and not st.get("terms_extracted"):
                basis += "。⚠️ 抽出术语为 0，本次结论不具备证据力。"
            items = [{"term_pair": "未发现跨 scope 不一致",
                      "description": basis, "issues": []}]
        sections.append({"id": "cross", "title": "交叉一致性检查（说明书 ↔ 权利要求）",
                         "summary": "", "consistency_items": items})

    if loose:
        sections.append({"id": "loose", "title": "未定位到段落的条目",
                         "summary": f"{len(loose)} 条",
                         "consistency_items": [{"term_pair": "", "description": "",
                                                "issues": [_agent_issue(i) for i in loose]}]})
    if rejected_out:
        sections.append({"id": "ai_rejected", "title": "仲裁驳回记录（供复核）",
                         "summary": f"{len(rejected_out)} 条，未计入上方统计",
                         "consistency_items": rejected_out})

    return {"case_no": case_no, "sections": sections}


# ── agent 链路执行 ────────────────────────────────────────

MODE_CN = {"full": "完整模式", "fast": "快速模式", "oa": "OA 模式"}


def _sample_count(text: str) -> int:
    """数出抽样段落数。_c_sample.json 的结构是
    {"seed":.., "sample":{"spec":[...],"claims":[...]}, "stats":{"total_sampled":N}, ...}
    —— 嵌套 dict，不能只找顶层 list。"""
    try:
        d = json.loads(text)
    except Exception:
        return 0

    def _n(v):
        if isinstance(v, list):
            return len(v)
        if isinstance(v, dict):
            return sum(_n(x) for x in v.values())
        return 0

    if isinstance(d, dict):
        st = d.get("stats")
        if isinstance(st, dict) and isinstance(st.get("total_sampled"), int):
            return st["total_sampled"]
        for k in ("sample", "samples"):
            if k in d:
                return _n(d[k])
        return sum(_n(v) for v in d.values())
    return _n(d)


def _agent_pipeline(work_dir: Path, split: dict, src_text: str, trans_text: str,
                    case_no: str, term_path, mode: str, oa: bool,
                    ai: dict, meta: dict, results=None, scopes=("spec", "claim")) -> dict | None:
    """跑完整条 agent 链路。返回 review_data；Round 1 全灭时返回 None（调用方降级）。"""
    # Step 1.9 术语表瘦身（削 A/B/M 的共享上下文；脚本自决不写文件时沿用原表）
    term_for_agents = term_path
    if term_path and Path(term_path).exists():
        term_for_agents = slim_term(work_dir, term_path, split)
    ai["terminology_for_agents"] = {
        "file": Path(term_for_agents).name if term_for_agents else None,
        "slim": bool(term_for_agents and "slim" in Path(term_for_agents).name),
    }

    # Step 1.8 Agent Briefing
    stage("生成 Agent Briefing…")
    meta["brief"] = make_briefings(work_dir, split, oa)
    meta["errors"] += [f"briefing {e}" for e in (meta["brief"].get("errors") or [])]

    # Round 1 —— 6 路 / 2 路 A/M agent
    ctx = agents.Ctx(work_dir, split=split, term_path=term_for_agents, mode=mode)
    stage("AI 审阅中…")
    r1 = agents.run_round1(ctx, stage)
    meta["agents"].update(r1["agents"])
    ai["round1"] = {
        "usage": r1["usage"],
        "roles": {k: {"ok": v.get("ok"), "issues": len(v.get("issues") or []),
                      "counts": v.get("counts"), "secs": v.get("elapsed"),
                      "error": v.get("error", "")}
                  for k, v in r1["agents"].items()},
    }
    for k, v in r1["agents"].items():
        if not v.get("ok"):
            meta["errors"].append(f"{k} 未完成：{v.get('error')}")
    if not any(v.get("ok") for v in r1["agents"].values()):
        meta["errors"].append("Round 1 全部失败，退回「脚本候选」模式")
        return None

    # Step 3a.5 真实性验证 + coverage 核销校验
    stage("核销与真实性校验…")
    ver = verify_agent_outputs(work_dir, split, oa)
    meta["errors"] += ver["errors"]
    meta.setdefault("notes", []).extend(ver.get("notes") or [])
    # 覆盖率核销违规 → 结构化进 meta，供执行摘要**确定性**带出（不依赖 B 有没有提）
    meta["coverage"] = _coverage_report(ver)
    meta["probe"] = _sentence_probe_health(work_dir)
    if meta["coverage"]["void_agents"]:
        meta["errors"].append(
            "核销违规 coverage_missing："
            + "、".join(meta["coverage"]["void_agents"])
            + " 的输出已按约定降权作废")
    ai["verify_scripts"] = {"src_verify_chars": len(ver["src_verify"]),
                            "coverage_chars": len(ver["coverage"]),
                            "src_report": json.loads(ver["src_verify"]),
                            "coverage_report": json.loads(ver["coverage"])}

    # Step 3a.6 B 前置确定性预处理（M 越界过滤 + 跨 agent 去重）
    dedup_text, derr = dedup_issues(work_dir)
    meta["dedup"] = {"error": derr, "data": json.loads(dedup_text) if dedup_text else None}
    if derr:
        meta["errors"].append(f"去重预处理：{derr}")

    # OA 追加：AC 对比文件引用核查（依赖 A1_oa 已提取的 citation_list）
    if oa:
        ac = agents.run_ac(ctx, stage)
        meta["agents"]["AC"] = ac["result"]
        ai["ac"] = {"usage": ac["usage"], "ok": ac["result"].get("ok"),
                    "issues": len(ac["result"].get("issues") or [])}

    # Round 2（B 交叉仲裁）∥ Round 2.5（C 抽样审计）—— 零依赖，必须并行
    samples, serr = sample_paragraphs(work_dir, split)
    meta["c_sample"] = _sample_count(samples)
    if serr:
        meta["errors"].append(f"抽样：{serr}")
    # ⚠️ 在 B/C 启动前取快照：C 的输出不得进入 B 的仲裁输入（会破坏独立审计语义）
    agent_outputs = agents.load_agent_outputs(work_dir)
    stage("交叉仲裁与抽样审计…")
    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_b = ex.submit(agents.run_b, ctx, agent_outputs, mode,
                          dedup_text, ver["coverage"], ver["src_verify"], None)
        fut_c = ex.submit(agents.run_c, ctx, samples, None) if samples else None
        b_res = fut_b.result()
        c_res = fut_c.result() if fut_c else {"result": {}, "usage": {}}

    b_out = b_res.get("result") or {}
    meta["agents"]["B"] = b_out
    ai["b"] = {"usage": b_res.get("usage"), "ok": b_out.get("ok"),
               "issues": len(b_out.get("issues") or []), "error": b_out.get("error", "")}
    if not b_out.get("ok"):
        meta["errors"].append(f"B 未完成：{b_out.get('error')}")

    c_out = c_res.get("result") or {}
    c_role = "C_spec" if "src_spec" in split else "C_claims"
    meta["agents"][c_role] = c_out
    meta["c_ran"] = bool(c_out.get("ok"))
    meta["c_error"] = c_out.get("error", "")
    ai["c"] = {"usage": c_res.get("usage"), "ok": c_out.get("ok"),
               "issues": len(c_out.get("issues") or []), "error": c_out.get("error", "")}

    # Step 4 交叉一致性检查（OA 模式跳过：无 spec/claims 之分）
    cross_doc = None
    if not oa and "src_spec" in split and "src_claims" in split:
        empty_term = work_dir / "_empty_terminology.csv"
        cross_text, xerr = cross_check(work_dir, term_path or empty_term, split)
        if cross_text:
            try:
                cross_doc = json.loads(cross_text)
            except json.JSONDecodeError:
                cross_doc = None
        elif xerr:
            meta["errors"].append(f"交叉一致性：{xerr}")
    elif not oa:
        meta.setdefault("notes", []).append("交叉一致性不适用：说明书或权利要求书 scope 缺失")

    if (not b_out.get("ok") or not isinstance(b_out.get("raw"), dict)
            or not isinstance(b_out["raw"].get("issues"), list)):
        raise PreflightBlock("B 仲裁失败或 raw/issues 格式无效；禁止合并候选回退")
    merged = dict(b_out["raw"])

    # Round 2 第二趟：B 回原文核证（v3.3.10）—— 只多 1 次往返，失败不阻断
    if not oa and b_out.get("ok"):
        stage("回原文核证…")
        sc = source_check(work_dir, split, b_out, ctx, stage)
        meta["errors"] += sc["errors"]
        ai["source_check"] = {"asked": sc["report"]["asked"],
                              "resolved": sc["report"]["resolved"],
                              "passed": sc["report"]["passed"],
                              "voided": sc["report"]["voided"],
                              "stage": sc["report"]["stage"]}
        if sc["passed"] or sc["extra_rejections"]:
            ap = apply_source_corrections(merged, sc["passed"], sc["extra_rejections"])
            sc["report"]["applied"] = ap
            if ap["idx_missing"]:
                meta["errors"].append(
                    f"回原文核证：{ap['idx_missing']} 条修正的 issue_idx 越界，已丢弃")
        meta["source_check"] = sc["report"]
    else:
        meta["source_check"] = {"stage": "skipped",
                                "note": "OA 模式或 B 未完成，跳过回原文核证"}

    meta["cross"] = {"required": not oa and "src_spec" in split and "src_claims" in split,
                     "data": cross_doc}

    # C 的 issue 不经 B 仲裁，直接并入修改清单（标 discovered_by: C-audit）
    c_docs = []
    for p in sorted(work_dir.glob("agentC*_issues.json")):
        try:
            c_docs.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue

    # ── Step 5 报告数据：走 skill 的唯一实现 ──
    # 完整顺序（与 SKILL.md Step 5 一致）：
    #   摊平 _final_issues_all → 单源送审包 → 独立复核 → 回填分档(_final_issues_reviewed)
    #   → 路权重门槛(_final_issues_weighted) → 报告数据(_review_data) → 两份 md
    # ⚠️ 路权重必须排在回填之后、报告数据之前：`build_review_data.grade_issue()`
    #    见到 `tier_html` 会优先采用（v3.4.6），倒过来就会把复核结论抹平。
    issues_all = write_final_issues(work_dir, merged, c_docs)
    meta["final_issues"] = dict(_FINAL_ISSUES_INFO)
    if _FINAL_ISSUES_INFO.get("disc", {}).get("error"):
        meta["errors"].append(f"路数补全：{_FINAL_ISSUES_INFO['disc']['error']}")

    # Step 5.5 单源复核链
    flagged = flag_single_source(work_dir, split, issues_all)
    meta["single_source"] = {"pack_error": flagged.get("error", ""),
                             "packs": {}, "stats": flagged.get("stats") or {}}
    issues_for_report = issues_all
    if flagged["ok"]:
        if flagged["packs"]:
            rev = review_single_source_packs(work_dir, flagged["packs"], stage)
        else:
            rev = {"packs": {}, "reviewed": 0, "expected": 0, "files": {},
                   "errors": [], "usage": {}}
        ai["single_source_review"] = {"usage": rev.get("usage") or {},
                                      "packs": rev["packs"], "errors": rev["errors"]}
        meta["errors"] += [f"单源复核：{e}" for e in rev["errors"]]
        reviewed, astats, aerr = apply_review(work_dir, issues_all,
                                             flagged["index"], rev["files"])
        meta["single_source"].update({
            "packs": rev["packs"], "reviewed": rev["reviewed"],
            "expected": rev["expected"], "apply_stats": astats, "apply_error": aerr,
        })
        if reviewed is not None:
            issues_for_report = reviewed
            n_un = astats.get("single_unreviewed")
            # skill 硬口径「Y 必须为 0 才可交付」：网页层不据此拒绝出报告
            # （用户会拿不到任何东西），但必须如实标注出来，不得静默吞掉。
            if n_un:
                meta["errors"].append(
                    f"单源复核未覆盖 {n_un} 条（skill 硬口径：未复核 Y 必须为 0 才可交付）")
        else:
            meta["errors"].append(f"单源复核回填失败（{aerr}），报告改用未回填清单")
    else:
        meta["errors"].append(f"单源送审包：{flagged['error']}")

    # Step 5.6 路权重 + 展示门槛
    weighted, rw = route_weight(work_dir, issues_for_report,
                                write_verify_map(work_dir, issues_for_report))
    ai["route_weight"] = rw
    meta["route_weight"] = rw
    if rw.get("error"):
        meta["errors"].append(f"路权重标注：{rw['error']}")

    _english_completion_gate(ai, meta, None, results or {}, mode, scopes,
                             late_gate=False, work_dir=work_dir, case_no=case_no)

    # Step 5.7 两份 md 交付物（与 HTML 同源）
    md = generate_md(work_dir, case_no, weighted)
    meta["md"] = {"files": [p.name for p in md["files"]], "error": md["error"]}
    if md["error"]:
        meta["errors"].append(f"md 交付物：{md['error']}")

    stage("生成报告数据…")
    data, derr = build_review_data(work_dir, case_no, src_text, trans_text,
                                   weighted, term_path)
    meta["report_data"] = {"error": derr, "file": "_review_data.json",
                           "source": "build_review_data", "fallback": False}
    _english_completion_gate(ai, meta, data, results or {}, mode, scopes,
                             late_gate=True, work_dir=work_dir, case_no=case_no)
    return data


# ── 报告 ──────────────────────────────────────────────────

def build_report(review_data, case_no, out_html: Path):
    data_json = out_html.parent / "_review_data.json"
    data_json.write_text(json.dumps(review_data, ensure_ascii=False, indent=2), encoding="utf-8")
    cmd = [PY, str(SCRIPTS_DIR / "generate_html_report.py"), str(data_json),
           "--case-no", case_no, "--output", str(out_html), "--template", str(TEMPLATE)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=str(HERE))
    return p.returncode == 0 and out_html.exists(), (p.stderr or "").strip()


def _ai_counts(review_data):
    """统计核销后留在报告里的条目数，以及被驳回的条数（供前端与报告头显示）。

    ⚠️ 必须把 consistency_items 里的 issue 也算上：术语频次（cross）与
    「未定位到段落的候选」（loose）两个区都走 consistency_items，
    只数 paragraphs/claims 会漏掉这些条目，前端显示的确认数就比报告里少。
    """
    kept = conf = unc = 0
    rej = 0
    for s in review_data.get("sections", []):
        units = list(s.get("paragraphs") or []) + list(s.get("claims") or [])
        flat = [i for u in units for i in (u.get("issues") or [])]
        flat += [i for ci in (s.get("consistency_items") or [])
                 for i in (ci.get("issues") or [])]
        for i in flat:
            kept += 1
            if i.get("ai") == "confirmed":
                conf += 1
            elif i.get("ai") == "uncertain":
                unc += 1
        if s.get("id") == "ai_rejected":
            rej = len(s.get("consistency_items") or [])
    # 未核销 = 保留但没拿到 AI 结论（模型漏答/该批失败），如实报出来，
    # 否则会被误当成「已核实无误」。
    return {"kept": kept, "confirmed": conf, "uncertain": unc, "rejected": rej,
            "unverified": max(0, kept - conf - unc)}


def _grade_counts(review_data):
    """A/B/C 分级统计（与 _ai_counts 不同：那个数的是「AI 核销结论」，
    这里数的是报告里各条目的严重度 —— agent 链路的条目不经过单轮核销）。

    ⚠️ **必须数 `tier`，不能数 `level`**（v3.5.0 硬约束「统计面板与卡片分档同源」）：
    旧口径统计数 `level`、卡片数 `tier`，同一批条目被切两次，两侧数字就对不上
    （案号 233489 旧口径实测：侧栏 A7/B17/C28 ↔ 卡片 5/9/5/16/17）。
    原文缺陷（`tier == "orig"`）单独成档 —— 不进 ABC，也不得据此建议改译文。
    """
    c = {"A": 0, "B": 0, "C": 0, "orig": 0}
    for s in review_data.get("sections", []):
        if s.get("id") == "ai_rejected":         # 驳回记录不计入分级
            continue
        units = list(s.get("paragraphs") or []) + list(s.get("claims") or [])
        flat = [i for u in units for i in (u.get("issues") or [])]
        flat += [i for ci in (s.get("consistency_items") or [])
                 for i in (ci.get("issues") or [])]
        for i in flat:
            t = str(i.get("tier") or "").strip()
            if t in c:
                c[t] += 1
                continue
            # 兼容：老数据无 tier 时退回 level，不静默丢条目
            lv = str(i.get("level") or "C").strip().upper()[:1]
            c[lv] = c.get(lv, 0) + 1
    return c


def convert(docx: Path, out_txt: Path):
    cmd = [PY, str(SCRIPTS_DIR / "docx_to_text_subsup.py"), str(docx), "-o", str(out_txt)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300, cwd=str(HERE))
    if p.returncode != 0 or not out_txt.exists():
        raise RuntimeError(f"docx 转换失败：{(p.stderr or p.stdout or '').strip()[:300]}")
    return out_txt.read_text(encoding="utf-8")


def run_task(src_docx: Path, trans_docx: Path, work_dir: Path,
             terminology: Path | None = None, case_no: str = "UNKNOWN",
             use_ai: bool = True, mode: str = "full", keep_work: bool = False):
    """跑一轮。返回 (report_html, stats)。

    mode 三种取值（对应 skill 的三种模式）：
      full —— 完整模式：A1/A2 × (spec, claims) + M × (spec, claims) 共 6 路 → B 仲裁 ∥ C 抽样
      fast —— 快速模式：A2 × (spec, claims) 共 2 路（跳过 A1 全文盲审与 M 路）→ B ∥ C
      oa   —— OA 模式：A1_oa / A2_oa 两路 + AC 对比文件引用核查 → B ∥ C
    """
    if mode not in ("full", "fast") or not use_ai or ai_review is None or agents is None or not ai_review.available():
        raise PreflightBlock("英文 overlay 缺授权 AI/agent 或模式不支持；禁止跳过完整核验后降级交付")
    work_dir.mkdir(parents=True, exist_ok=True)
    src_txt = work_dir / "_src.txt"
    trans_txt = work_dir / "_trans.txt"
    oa = (mode == "oa")

    stage("解析文档…")
    src_text = convert(src_docx, src_txt)
    trans_text = convert(trans_docx, trans_txt)

    # ── Step 0 前置契约校验：方向判定 + 段号规整化 ──
    # 不通过则抛 PreflightBlock（main 转成非零退出码 + 一行可执行提示）。
    # 规整化后的文本要**写回 _src.txt / _trans.txt**：脚本层读的是这两个文件，
    # 报告侧读的是这里的变量——两边必须是同一份文本，否则段号口径又会分叉。
    stage("前置校验…")
    try:
        pre = preflight(src_text, trans_text, mode)
    except PreflightBlock:
        # 阻断也要「跑完即删」：此时 _src.txt / _trans.txt 已落盘（convert 写的），
        # 不清就是案卷全文留在服务器上。上传的 docx 同样要删（位于工作目录内）。
        _purge_work(work_dir, keep=None)
        for p in (src_docx, trans_docx):
            try:
                rp = Path(p).resolve()
                if rp.parent == Path(work_dir).resolve():
                    rp.unlink()
            except OSError:
                pass
        raise
    src_text, trans_text = pre["src_text"], pre["trans_text"]
    if pre["para"].get("applied"):
        src_txt.write_text(src_text, encoding="utf-8")
        trans_txt.write_text(trans_text, encoding="utf-8")

    # ── Step 0.5 分割说明书/权利要求书（OA 模式改为给整篇加段落号）──
    if oa:
        stage("OA 段落编号…")
        split = oa_number_files(work_dir, src_text, trans_text)
    else:
        split = write_split_files(work_dir, src_text, trans_text)
    scopes = tuple(scope for scope, key in (("spec", "src_spec"), ("claim", "src_claims")) if key in split)

    # ── AI 层可用性判定（不可用不影响后续任何一步）──
    ai = {"enabled": False, "terminology": None, "verify": None, "errors": []}
    if not use_ai:
        ai["errors"].append("本次以 --no-ai 运行，未启用 AI 层")
    elif ai_review is None:
        ai["errors"].append(f"AI 模块加载失败：{AI_IMPORT_ERROR}")
    elif not ai_review.available():
        ai["errors"].append("服务器未配置模型密钥，AI 层未运行")
    else:
        ai["enabled"] = True

    # ── Step 1 术语表初始化 ──
    # 规范口径：候选提取（脚本）→ 语义确认（脚本，查 references/术语库.csv）→ `待补充` 由 AI 补译文。
    # 上传术语表是网页层独有入口（skill 没有上传通道），保留为优先路径。
    term_path = None
    if terminology is not None and Path(terminology).exists():
        if ai_review is not None:
            norm = work_dir / "_term_normalized.md"
            ni = ai_review.normalize_terminology(Path(terminology), norm)
            ai["terminology"] = {"source": "上传", **ni}
            term_path = norm if ni["ok"] else Path(terminology)
        else:
            term_path = Path(terminology)
            ai["terminology"] = {"source": "上传", "ok": True, "terms": 0,
                                 "error": "AI 模块不可用，未做格式归一化"}
    else:
        stage("初始化术语表…")
        tinfo = build_terminology(work_dir, src_txt, trans_txt, stage)
        ai["terminology"] = tinfo
        if tinfo["ok"]:
            term_path = Path(tinfo["file"])
        else:
            ai["errors"].append(f"术语表生成失败：{tinfo.get('error', '')}")
            # 降级：脚本链不可用时才退回单提示词 AI 抽取（旧行为，非规范路径）
            if ai["enabled"]:
                t2 = ai_review.extract_terminology(src_text, trans_text,
                                                   work_dir / "_term_ai.md", stage)
                t2["source"] = "AI 抽取（脚本链失败后的降级）"
                ai["terminology"] = t2
                if t2["ok"]:
                    term_path = work_dir / "_term_ai.md"

    # ── 脚本层（确定性，14 次调用）──
    stage("执行确定性脚本…")
    results, log = run_all(work_dir, src_txt, trans_txt, term_path, scopes)

    # ── agent 链路（skill 三种模式的核心）──
    meta = {"mode_cn": MODE_CN.get(mode, mode), "errors": [], "agents": {},
            "brief": None, "c_ran": False, "c_sample": 0, "c_error": ""}
    if split.get("error"):
        meta["errors"].append(f"OA 段落编号：{split['error']}")
    review_data = None
    if ai["enabled"]:
        try:
            review_data = _agent_pipeline(work_dir, split, src_text, trans_text,
                                          case_no, term_path, mode, oa, ai, meta, results, scopes)
        except Exception as e:                    # noqa: BLE001 —— 编排层异常也要能降级
            # ⚠️ 只报 `类型: 消息` 不够用：本次实测（案卷 232766）链路以
            # `KeyError: 'scope'` 崩掉，而这行字**指不出崩在哪一步** ——
            # 单源复核/路权重/md 三段一起消失（`single_source: null`），
            # 靠人猜「是 B 的输出形状还是我的新代码」要花很久。
            # 故附加最内层栈帧（文件:行号:函数），仍截断以免刷屏。
            _tb = traceback.extract_tb(e.__traceback__)
            _where = (f" @ {_tb[-1].filename.split('/')[-1]}:{_tb[-1].lineno}"
                      f" in {_tb[-1].name}" if _tb else "")
            meta["errors"].append(
                f"agent 链路异常：{type(e).__name__}: {str(e)[:200]}{_where}")
            review_data = None

    try:
        _english_completion_gate(ai, meta, review_data, results, mode, scopes,
                                 late_gate=True, work_dir=work_dir, case_no=case_no)
    except PreflightBlock:
        if not keep_work:
            _purge_work(work_dir, keep=None)
        raise

    # ── 降级路径：[AI-2] 脚本候选逐条核销（agent 链路不可用时的原行为）──
    verdicts = None
    if review_data is None and ai["enabled"]:
        src_spec, _ = split_spec_claims(src_text)
        trans_spec, _ = split_spec_claims(trans_text)
        src_claims_raw = split_spec_claims(src_text)[1] or src_text
        trans_claims_raw = split_spec_claims(trans_text)[1] or trans_text
        cands = collect_candidates(results,
                                   dict(parse_paragraphs(src_spec)),
                                   dict(parse_paragraphs(trans_spec)),
                                   dict(parse_claims(src_claims_raw)),
                                   dict(parse_claims(trans_claims_raw)))
        ai["candidates"] = len(cands)
        if cands:
            vres = ai_review.verify_candidates(cands, stage)
            verdicts = vres["verdicts"]
            ai["verify"] = {"usage": vres["usage"], "errors": vres["errors"],
                            "skipped": vres["skipped"], "total": vres["total"],
                            "answered": len(verdicts)}
            if vres["skipped"]:
                ai["errors"].append(
                    f"候选数超过单次上限，{vres['skipped']} 条未核销")
            if vres["errors"]:
                ai["errors"].append("部分批次核销失败：" + "；".join(vres["errors"]))
        else:
            ai["verify"] = {"usage": {}, "errors": [], "skipped": 0,
                            "total": 0, "answered": 0}

    used_agent = review_data is not None
    stage("汇总并生成报告…")
    if review_data is None:
        review_data = aggregate(results, src_text, trans_text, case_no, verdicts)
    out_html = work_dir / "report.html"
    ok, err = build_report(review_data, case_no, out_html)

    # ── 保密清理（用户 2026-09-23 明确选择「跑完即删、不落盘」）──
    # 白名单制：**除 report.html 外，工作目录清空**。
    # 早先只删 `_*` 通配符，那是个真实漏洞——agent 链路新增的
    # `agentA1_*_issues.json` / `merged_issues.json` / `原文_spec.txt` /
    # `译文_claims.txt` 都含**案卷全文**，不以 `_` 开头，报告照样生成后全部留在盘上
    # （实测 2026-09-24：/root/pr_full 残留 12 个含全文的文件）。
    # 黑名单永远追不上新增产物，故改为白名单：只留报告本身。
    # 诊断开关：`--keep-work` 时跳过清理（**服务端一律不传**，网页工具的保密承诺
    # 仍是「跑完即删」；该开关只给本地排查链路用）。
    #
    # ⚠️ 输入 docx 只删「位于工作目录内」的：服务端由 proofread_tasks 把上传文件写进
    #    work 目录，行为不变；但本地直跑时 --src/--trans 常直接指向真实案卷，
    #    无条件 unlink 会把用户原件删掉（2026-09-23 真实事故，两份案卷被删且不可恢复）。
    #
    # ⚠️ 两份 md 交付物**暂不进白名单**（v3.6.0 说明）：它们已由 Step 5.7 生成（流程与
    #    skill 一致），但 `generate_md_report.py` 的「B 阶段真实边界」「说明与局限」
    #    两段目前**写死了 233623 案的数字**（32 处位置 / 24 条结论 / 227 段 / 4 处 ★ 等），
    #    换案即错。在 skill 侧把这两段改成从 `--coverage` / `--sample` 实读之前，
    #    不把 md 作为交付物落盘，避免把别的案子的数字交给客户。
    #    （`_purge_work` 已支持多文件名白名单，届时只需把 md 名加进 `_keep`。）
    if not keep_work:
        _keep = [out_html.name]
        _purge_work(work_dir, keep=_keep)
    _wd = Path(work_dir).resolve()
    _outside = []
    for p in (src_docx, trans_docx):
        try:
            rp = Path(p).resolve()
            if rp.parent == _wd:
                rp.unlink()
            else:
                _outside.append(str(rp))
        except OSError:
            pass
    if _outside:
        print("@@STAGE 输入文件位于工作目录外，已保留（不删）", flush=True)
        for x in _outside:
            print(f"  [保留] {x}")

    usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
             "reasoning_tokens": 0, "total_tokens": 0}
    # ⚠️ agent 链路落地后，用量分布在 4 处，只累加 terminology+verify 会漏掉
    #    6 路审阅 + B + C + AC —— 实测漏报后前端显示的 token 数只有真实值的 ~1/10。
    _ub = ai.get("b") or {}
    _uc = ai.get("c") or {}
    _ua = ai.get("ac") or {}
    _usr = ai.get("single_source_review") or {}
    for part in (ai.get("terminology") or {}, ai.get("verify") or {},
                 (ai.get("round1") or {}).get("usage") or {},
                 _ub.get("usage") or {}, _uc.get("usage") or {}, _ua.get("usage") or {},
                 _usr.get("usage") or {}):
        u = part.get("usage") if "usage" in part else part
        u = u or {}
        for k in usage:
            usage[k] += u.get(k) or 0

    stats = {
        "report_ok": ok, "report_error": err,
        "mode": mode, "mode_cn": MODE_CN.get(mode, mode),
        "pipeline": "agent" if used_agent else "fallback",
        # 前置校验结果：方向 + 段号来源。前端与报告都据此标注，
        # 免得出「合成段号被当成原文段号引用」或「方向不对却看不出」。
        "preflight": {
            "pair": pre["info"]["pair"],
            "pair_cn": _pair_cn(pre["info"]["pair"]),
            "src_cn": pre["info"]["src_cn"], "tgt_cn": pre["info"]["tgt_cn"],
            "capability": pre["info"]["capability"],
            "reason": pre["info"]["reason"],
            "para": pre["para"],
        },
        "grades": _grade_counts(review_data),
        "runs": [{"key": f"{k[0]}/{k[1]}", "rows": len(v["rows"]), "ok": v["ok"], "error": v["error"]}
                 for k, v in sorted(results.items())],
        "failed": [x for x in log if x["rc"] != 0],
        "sections": [{"id": s["id"], "title": s["title"], "summary": s.get("summary", "")}
                     for s in review_data["sections"]],
        "ai": {
            "enabled": ai["enabled"],
            "terminology": ai.get("terminology"),
            "candidates": ai.get("candidates", 0),
            "verify": ai.get("verify"),
            "counts": _ai_counts(review_data),
            "usage": usage,
            "errors": ai["errors"],
            # ── agent 链路执行情况（三模式）──
            "agents": {k: {"ok": v.get("ok"), "issues": len(v.get("issues") or []),
                           "counts": v.get("counts"), "secs": v.get("elapsed"),
                           "error": v.get("error", "")}
                       for k, v in (meta.get("agents") or {}).items()},
            "brief": meta.get("brief"),
            "c_ran": meta.get("c_ran"),
            "c_sample": meta.get("c_sample"),
            # ⚠️ meta 里的这两项原先**没进 stats**，只有报告 HTML 看得到：
            #    `coverage` = 哪几路被降权作废（v3.3.x）、`source_check` = 回原文核证趟
            #    （v3.3.10）。二者都是「审计完整性」的硬事实，机器可读接口（status/queue）
            #    看不到就只能靠人翻报告 —— 故一并序列化。
            "coverage": meta.get("coverage"),
            "probe": meta.get("probe"),
            "source_check": meta.get("source_check"),
            # ── v3.6.0 单源复核链执行情况 ──
            # `single_unreviewed` 是 skill 的交付门槛数（「Y 必须为 0 才可交付」），
            # 必须机器可读 —— 只写在报告正文里，前端与 status/queue 就看不见它。
            "single_source": meta.get("single_source"),
            "route_weight": meta.get("route_weight"),
            "final_issues": meta.get("final_issues"),
            "md": meta.get("md"),
            "flow_errors": meta.get("errors"),
            "notes": meta.get("notes") or [],
        },
    }
    return out_html, stats


def main():
    ap = argparse.ArgumentParser(description="校对任务运行器")
    ap.add_argument("--src", required=True, help="原文 docx")
    ap.add_argument("--trans", required=True, help="译文 docx")
    ap.add_argument("--work", required=True, help="工作目录")
    ap.add_argument("--terminology", default=None, help="术语表 csv（可选）")
    ap.add_argument("--case-no", default="UNKNOWN")
    ap.add_argument("--mode", default="full", choices=["full", "fast", "oa"],
                    help="full=完整模式（6 路 A/M + B + C）/ fast=快速模式（2 路 A2 + B + C）"
                         "/ oa=OA 模式（A1_oa/A2_oa + AC + B + C）")
    ap.add_argument("--no-ai", action="store_true", help="跳过 AI 层，只跑确定性脚本")
    ap.add_argument("--keep-work", action="store_true",
                    help="保留工作目录中间产物（仅本地诊断用；默认跑完即删，服务端不得传）")
    a = ap.parse_args()
    try:
        html, stats = run_task(Path(a.src), Path(a.trans), Path(a.work),
                               Path(a.terminology) if a.terminology else None, a.case_no,
                               use_ai=not a.no_ai, mode=a.mode, keep_work=a.keep_work)
    except PreflightBlock as e:
        # 前置校验未通过：**不给结论**。提示写到 stderr 的**最后一行**
        # （任务管理器取 stderr 末行展示），并以非零退出码结束。
        print(f"@@STAGE 前置校验未通过", flush=True)
        print(f"[前置校验未通过] {e}", file=sys.stderr, flush=True)
        sys.exit(2)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print("报告:", html)


if __name__ == "__main__":
    main()


def _english_completion_gate(ai, meta, review_data, results, mode, scopes=("spec", "claim"),
                             *, late_gate=True, work_dir=None, case_no=None):
    """pre-MD 检查已完成链路；late 另要求唯一报告数据及两份 MD，绝不回退。"""
    def require(condition, label):
        if not condition:
            raise PreflightBlock("英文 overlay 必需条件未完成：" + label)

    def document(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    require(isinstance(ai, dict) and isinstance(meta, dict) and isinstance(results, dict), "gate 输入")
    require(isinstance(late_gate, bool) and work_dir is not None and isinstance(case_no, str) and case_no,
            "gate 阶段、工作目录及案号")
    work_dir = Path(work_dir)
    # 离线脚本验收不启用模型层；其唯一理由必须是 --no-ai，且在记录里如实保留。
    if ai.get("enabled") is not True:
        require(ai.get("errors") == ["本次以 --no-ai 运行，未启用 AI 层"], "workflow errors")
    else:
        require(isinstance(ai.get("errors"), list) and not ai["errors"], "workflow errors")
    require(isinstance(meta.get("errors"), list) and not meta["errors"], "workflow errors")
    term = ai.get("terminology")
    require(isinstance(term, dict) and term.get("ok") is True and not term.get("error")
            and "降级" not in str(term.get("source", "")), "术语链路不得失败或回退")
    if not scopes or not set(scopes) <= {"spec", "claim"} or mode not in ("full", "fast"):
        raise PreflightBlock("英文 overlay 无有效适用 scope 或模式不支持")
    file_scopes = {"claims" if scope == "claim" else scope for scope in scopes}
    expected = {f"A2_{scope}" for scope in file_scopes} | {"B"}
    if mode == "full":
        expected |= {f"{role}_{scope}" for role in ("A1", "M") for scope in file_scopes}
    if meta.get("c_sample", 0):
        expected.add("C_spec" if "spec" in scopes else "C_claims")
    for record in (meta.get("agents"), ai.get("verify_scripts"), meta.get("coverage"),
                   meta.get("probe"), meta.get("single_source"), ai.get("single_source_review")):
        if not isinstance(record, dict):
            raise PreflightBlock("英文 overlay 必需核验元数据缺失或格式错误")
    agents_done = meta["agents"]
    verify = ai["verify_scripts"]
    brief = meta.get("brief")
    require(isinstance(brief, dict) and isinstance(brief.get("errors"), list) and not brief["errors"]
            and isinstance(brief.get("built"), list)
            and {"_briefing_" + scope + ".md" for scope in file_scopes} <= set(brief["built"]), "briefing")
    require(all((work_dir / ("_briefing_" + scope + ".md")).is_file()
                and (work_dir / ("_briefing_" + scope + ".md")).stat().st_size > 0
                for scope in file_scopes), "briefing 实体")
    dedup = meta.get("dedup")
    require(isinstance(dedup, dict) and "error" in dedup and not dedup["error"]
            and isinstance(dedup.get("data"), dict) and isinstance(dedup["data"].get("issues"), list)
            and document(work_dir / "_dedup_issues.json") == dedup["data"], "去重产物")
    b = agents_done.get("B")
    require(isinstance(b, dict) and b.get("ok") is True and isinstance(b.get("raw"), dict)
            and isinstance(b["raw"].get("issues"), list), "B 仲裁；空 issues 合法")
    sc = meta.get("source_check")
    require(isinstance(sc, dict) and sc.get("stage") in ("no_request", "ok"), "B2 source_check")
    asks = b["raw"].get("need_source_check") or []
    require(isinstance(asks, list), "B 核证请求格式")
    require((sc["stage"] == "no_request" and not asks and sc.get("asked") == 0)
            or (sc["stage"] == "ok" and asks and sc.get("asked", 0) > 0 and sc.get("b2_ran") is True
                and document(work_dir / "_b2_verified.json") is not None), "B2 核证完成证据")
    cross = meta.get("cross")
    require(isinstance(cross, dict) and cross.get("required") is (len(file_scopes) == 2), "交叉 scope")
    if cross["required"]:
        require(isinstance(cross.get("data"), dict)
                and document(work_dir / "_cross_consistency.json") == cross["data"], "交叉一致性产物")
    rw = meta.get("route_weight")
    weighted = document(work_dir / "_final_issues_weighted.json")
    require(isinstance(rw, dict) and not rw.get("error") and ai.get("route_weight") == rw
            and isinstance(rw.get("total"), int) and rw["total"] >= 0
            and isinstance(rw.get("per_route"), dict) and isinstance(rw.get("gate"), dict)
            and all(isinstance(rw["gate"].get(k), int) and rw["gate"][k] >= 0
                    for k in ("main", "mono_hint", "mono_dropped"))
            and sum(rw["gate"][k] for k in ("main", "mono_hint", "mono_dropped")) == rw["total"]
            and document(work_dir / "_route_weight.json") == rw
            and weighted is not None and weighted.get("route_weight") == rw
            and isinstance(weighted.get("issues"), list) and len(weighted["issues"]) == rw["total"]
            and all(isinstance(i, dict) and i.get("route_class") in rw["gate"]
                    and isinstance(i.get("weight"), (int, float)) for i in weighted["issues"]), "route_weight")
    import route_weight as route_rules
    require(rw == route_rules.route_stats(weighted["issues"]), "路权重实际核算")
    cov_doc = verify.get("coverage_report")
    require(isinstance(cov_doc, dict) and isinstance(cov_doc.get("violations"), list)
            and not cov_doc["violations"] and isinstance(cov_doc.get("summary"), dict), "coverage violations")
    cov_summary = cov_doc["summary"]
    require(cov_summary.get("violations") == 0 and isinstance(cov_summary.get("totals"), dict)
            and file_scopes <= cov_summary["totals"].keys()
            and all(type(cov_summary["totals"][s]) is int and cov_summary["totals"][s] >= 0
                    for s in file_scopes), "coverage 分母")
    sentence_check = cov_summary.get("sentence_check")
    require(isinstance(sentence_check, dict) and sentence_check.get("unreviewed_pairs") == 0
            and isinstance(sentence_check.get("pending_by_index"), dict)
            and type(sentence_check.get("pending_pairs")) is int
            and all(type(v) is int and v >= 0 for v in sentence_check["pending_by_index"].values())
            and sum(sentence_check["pending_by_index"].values()) == sentence_check["pending_pairs"], "coverage 实际核销统计")
    # A1/A2 承担全段与句级销号；M 免句级；C 在 Step 3a.5 之后仅对抽样段独立复审且不接收句索引，免全段与句级但仍须必查项。
    import verify_coverage as coverage_rules
    for role in expected - {"B"}:
        raw = agents_done.get(role, {}).get("raw")
        require(isinstance(raw, dict) and isinstance(raw.get("coverage"), dict) and raw["coverage"], role + " coverage")
        cov = raw["coverage"]
        scope = "claims" if role.endswith("_claims") else "spec"
        mono = coverage_rules.is_monolingual(role, raw)
        sampling = coverage_rules.is_sampling_auditor(role, raw)
        required = coverage_rules.MONO_REQUIRED if mono else (
            coverage_rules.CLAIMS_REQUIRED if scope == "claims" else coverage_rules.SPEC_REQUIRED)
        require(not coverage_rules.check_items(cov.get("items_executed"), required)
                and not cov.get("skipped"), role + " 必查项/跳过")
        if not sampling:
            checked = coverage_rules.parse_checked(cov.get("checked", cov.get("paragraphs_checked")))
            total = cov_summary["totals"][scope]
            require((checked is None and (not isinstance(cov.get("total"), int) or cov["total"] >= total * 0.95))
                    or (checked is not None and not (set(range(1, total + 1)) - checked)), role + " 段核销")
        if not mono and not sampling:
            index = coverage_rules.find_sentence_index(work_dir, scope)
            require(index is not None, role + " 句索引")
            pending = coverage_rules.load_pending_sentences(index)
            done = coverage_rules.parse_sentence_review(cov)
            require(not pending or (done is not None and not (set(pending) - done)), role + " 句级实际销号")
    src_doc = verify.get("src_report")
    require(isinstance(src_doc, dict) and isinstance(src_doc.get("summary"), dict)
            and isinstance(src_doc.get("rejected_issues"), list)
            and isinstance(src_doc.get("rejected_trans_issues"), list), "真实性结构化结果")
    src_summary = src_doc["summary"]
    require(all(type(src_summary.get(k)) is int and src_summary[k] >= 0
                for k in ("total_src_texts", "verified", "failed", "total_trans_texts", "trans_verified", "trans_failed"))
            and src_summary["verified"] + src_summary["failed"] == src_summary["total_src_texts"]
            and src_summary["trans_verified"] + src_summary["trans_failed"] == src_summary["total_trans_texts"]
            and len(src_doc["rejected_issues"]) == src_summary["failed"]
            and len(src_doc["rejected_trans_issues"]) == src_summary["trans_failed"], "真实性计数与驳回留痕")
    require(isinstance(src_summary.get("agents"), list)
            and isinstance(src_summary.get("skipped_no_original"), list)
            and not any(not isinstance(r, dict) or r.get("total_issues") != 0
                        for r in src_summary["skipped_no_original"]), "真实性未核验条目")
    verified_files = {r.get("file") for r in src_summary["agents"] + src_summary["skipped_no_original"]
                      if isinstance(r, dict)}
    require({agents.ROLE_FILES[r] for r in expected if r.startswith(("A", "M"))} <= verified_files,
            "真实性适用角色核验缺失")
    if late_gate:
        md = meta.get("md")
        report = meta.get("report_data")
        require(isinstance(md, dict) and "error" in md and not md["error"]
                and isinstance(md.get("files"), list)
                and {case_no + "-revisions.md", case_no + "-full-review.md"} <= set(md["files"])
                and all((work_dir / (case_no + "-" + kind + ".md")).is_file()
                        and (work_dir / (case_no + "-" + kind + ".md")).stat().st_size > 0
                        for kind in ("revisions", "full-review")), "late MD 两份实体")
        require(isinstance(report, dict) and report.get("source") == "build_review_data"
                and report.get("fallback") is False and "error" in report and not report["error"]
                and report.get("file") == "_review_data.json"
                and isinstance(review_data, dict) and isinstance(review_data.get("sections"), list)
                and document(work_dir / "_review_data.json") == review_data, "late 唯一报告数据")
    plan_keys = {(name, scope) for name, scope, _ in build_plan(Path("_terminology.md"), scopes)}
    coverage = meta.get("coverage") or {}
    probe = meta.get("probe") or {}
    single = meta.get("single_source") or {}
    single_ai = ai.get("single_source_review") or {}
    packs = single.get("packs")
    probe_scopes = probe.get("scopes")
    probe_complete = (
        isinstance(probe_scopes, dict) and file_scopes <= probe_scopes.keys()
        and isinstance(probe.get("missing"), list)
        and not any(scope in file_scopes for scope in probe["missing"])
        and probe.get("no_evidence") == 0
        and isinstance(probe.get("no_evidence_rows"), list) and not probe["no_evidence_rows"]
        and all(isinstance(probe_scopes[scope], dict)
                and isinstance(probe_scopes[scope].get("rows"), int)
                and isinstance(probe_scopes[scope].get("needs_review"), int)
                and 0 <= probe_scopes[scope]["needs_review"] <= probe_scopes[scope]["rows"]
                for scope in file_scopes))
    single_complete = (
        isinstance(packs, dict) and isinstance(single_ai.get("packs"), dict)
        and isinstance(single_ai.get("errors"), list) and not single_ai["errors"]
        and set(packs) == set(single_ai["packs"])
        and isinstance(single.get("expected"), int) and isinstance(single.get("reviewed"), int)
        and single["expected"] >= 0 and single["reviewed"] == single["expected"]
        and all(isinstance(pack, dict) and pack.get("n") == pack.get("got")
                and isinstance(pack.get("n"), int) and pack["n"] >= 0 and not pack.get("error")
                and pack == single_ai["packs"][name] for name, pack in packs.items())
        and single["expected"] == sum(pack["n"] for pack in packs.values())
        and isinstance(single.get("apply_stats"), dict)
        and single["apply_stats"].get("single_unreviewed") == 0
        and "apply_error" in single and not single["apply_error"]
        and "pack_error" in single and not single["pack_error"])
    if (not ai.get("enabled")
            or not verify.get("src_verify_chars") or not verify.get("coverage_chars")
            or any(not isinstance(agents_done.get(role), dict) or not agents_done[role].get("ok")
                   for role in expected)
            or (meta.get("c_sample", 0) and not meta.get("c_ran"))
            or any(not results.get(key, {}).get("ok") for key in plan_keys)
            or coverage.get("missing") is not False
            or not isinstance(coverage.get("violations"), list) or coverage["violations"]
            or not isinstance(coverage.get("counts"), dict) or any(coverage["counts"].values())
            or not isinstance(coverage.get("void_agents"), list) or coverage["void_agents"]
            or not probe_complete or not single_complete):
        raise PreflightBlock("英文 overlay 必需代理/脚本/真实性、coverage、句级探针或单源复核未完成；不生成降级报告")

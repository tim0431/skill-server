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

import textnorm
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

_FW_DIGITS = textnorm.FW_DIGITS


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
    line_markers = re.findall(r"^\s*(?:【(\d{1,4})】|[\[［](\d{4})[\]］])", text, re.M)
    if line_markers:
        return len({a or b for a, b in line_markers})
    any_markers = re.findall(r"【(\d{1,4})】", text)
    if any_markers:
        return len(set(any_markers))
    blocks = [b for b in re.split(r"\n\s*\n", text) if b.strip()]
    return len(blocks)


def count_claims(text: str) -> int:
    """统计权利要求数：数【請求項N】/【权利要求N】/ 行首 N、 / N. 等权利要求起始行。
    （v3.2.14 起补上中文标记，原实现遇中文【权利要求N】会退回按空行分块。）"""
    text = text.translate(_FW_DIGITS)
    m = re.findall(r"[【\[［](?:請求項|权利要求|请求项)\s*(\d+)[】\]］]|請求項\s*(\d+)\s*[にが]", text)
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


# 句索引 sentence_id（如 12#15，A 常按它销号）→ pair_id（如 12@15-15）
_PENDING_ALIAS = {}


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
            _sid = (row.get("sentence_id") or "").strip() or \
                f"{row.get('location', '?')}#{row.get('sent_no', '?')}"
            _PENDING_ALIAS.setdefault(_sid, pid)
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
            if isinstance(item, str) and item.strip().startswith("{"):
                # 门户汇总曾把 dict 写成 Python 字面量字符串（"{'id': '12@15-15', ...}"）
                import ast
                try:
                    item = ast.literal_eval(item.strip())
                except (ValueError, SyntaxError):
                    pass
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
    # 门户 review_paths 的运行倍数副本（agentM_spec_r2_issues.json …）不带 coverage，
    # 覆盖范围由同名主文件负责；主文件在时副本不参与核销，否则必报 coverage_missing。
    _names = {f.name for f in files}
    files = [f for f in files
             if not (re.search(r"_r\d+_issues\.json$", f.name)
                     and re.sub(r"_r\d+_issues\.json$", "_issues.json", f.name) in _names)]
    if not files:
        print(f"[ERROR] 未找到任何 agent*_issues.json 在 {ws}", file=sys.stderr)
        sys.exit(1)
    data = []
    for f in files:
        content = json.loads(f.read_text(encoding="utf-8"))
        content["_file"] = f.name
        data.append(content)
    return data


def check_deterministic_disposition(ws, agents, violations):
    """确定性候选的**处置核销**（v4.5.6 新增）。

    背景：`_deterministic_checks*.csv` 的候选是 severity=B、需 A2/B 逐条确认才升级为 issue。
    但此前没有任何机制检查「这条候选到底有没有人看」——实测 233078 段49 的括号残句，
    脚本报了、A2 没接、B 没提，最终靠 M 单语通读偶然发现。候选报了等于没报。

    判定「已处置」的两条路径：
      ① 有 agent 在该位置（同 scope + 同段号）报过任何 issue —— 说明该段被看过并出了结论；
      ② `_det_dispositions.json` 里显式登记了该候选的驳回理由（A2/B 写的处置记录）：
         [{"scope":"spec","location":"49","check_type":"pair_symbol","verdict":"驳回","reason":"…"}]

    未处置 → 记 `det_candidates_undisposed` 违规，列出前 10 条位置，要求补处置。
    """
    import csv as _csv
    import glob as _glob
    AUTO_CLOSE_TYPES = {
        "fullwidth_alnum", "jp_math_symbol", "jp_char_residual",
        "jp_kana_residual", "pair_symbol", "dup_punct", "halfwidth_cjk_punct",
    }
    stats = {"total": 0, "by_issue": 0, "by_record": 0, "by_auto_close": 0, "undisposed": 0, "files": []}
    # 位置+语义索引：按 check_type 核验同段是否确有对应类型的问题，防止无关术语/语体条目盖掉上下标/数字/引用号候选
    _DET_ISSUE_MATCH = {
        "subsup_parity": re.compile(r"上标|下标|上下标|角标|次方|幂|[²³¹⁰-⁹₀-₉]|[_^]\{|化学式|分子式"),
        "num_parity": re.compile(r"数字|数值|编号|附图|标记|单位|范围|数量|漏译|多译|段号|表格|错标|漏标|串号|百分比"),
        "family_seq": re.compile(r"编号|跳号|缺号|图号|式号|步骤|序列|家族"),
        "claim_ref": re.compile(r"引用|权项|权利要求|编号|自引用|后向引用"),
        "para_ref": re.compile(r"段落|段号|引用|不存在"),
        "multiplicative_frame": re.compile(r"倍|百分比|%|量化|基准|高.*倍|多.*倍|增"),
        "target_eq_source": re.compile(r"未译|未翻译|日文|残留|漏译|原文相同"),
        "func_word": re.compile(r"漏译|保护范围|进一步|至少|仅|优选|主要|实质|虚词|限定"),
        "step_count": re.compile(r"工序|步骤|漏译|并入|分号|方法"),
        "qualifier_drop": re.compile(r"限定|所述|省|漏|部件"),
        "format_marks": re.compile(r"格式|标点|全角|半角|波浪|范围|摘要|标签|附图|标题|~|～"),
        "fullwidth_halfwidth": re.compile(r"全角|半角|空格|标点|括号|格式"),
        "abstract_said": re.compile(r"摘要|所述"),
        "pair_symbol": re.compile(r"括号|未闭合|配对|括弧"),
        "dup_punct": re.compile(r"标点|重复|叠用"),
        "fullwidth_alnum": re.compile(r"全角|半角|字母|数字"),
        "jp_math_symbol": re.compile(r"≧|≦|不等号|双横线|符号"),
        "jp_char_residual": re.compile(r"日文|汉字|字形|残留"),
        "jp_kana_residual": re.compile(r"日文|假名|残留|未译"),
        "halfwidth_cjk_punct": re.compile(r"半角|分号|逗号|标点|全半角"),
    }
    covered = {}        # scope -> set of ints (未知 check_type 兜底)
    covered_blobs = {}  # (scope, loc_int) -> list of issue text blobs
    for a in agents:
        fname = a.get("_file") or ""
        scope = "claims" if re.search(r"_claims?(?:[._~]|$)", fname) else "spec"
        for it in (a.get("issues") or []):
            loc = it.get("paragraph") or it.get("para_no") or it.get("claim_no")
            try:
                loc_i = int(loc)
            except (TypeError, ValueError):
                continue
            covered.setdefault(scope, set()).add(loc_i)
            blob = " ".join(str(it.get(k) or "") for k in ("type", "type_agent", "description", "suggestion"))
            covered_blobs.setdefault((scope, loc_i), []).append(blob)
    def _expand_loc_set(loc_s: str) -> set:
        """展开单段号、逗号合并串及区间写法（支持 1-5 / 1~5 / 1～5 / 【0001】-【0005】/ 权1-3）。"""
        s_clean = str(loc_s or "").translate(str.maketrans("０１２３４５６７８９", "0123456789"))
        s_clean = re.sub(r"[【】\[\]（）()权项段]", " ", s_clean).strip()
        out_set = set()
        for part in re.split(r"[,，、;；\s]+", s_clean):
            part = part.strip()
            if not part:
                continue
            m = re.fullmatch(r"(\d+)\s*[-~～–—]\s*(\d+)", part)
            if m:
                lo, hi = int(m.group(1)), int(m.group(2))
                if lo <= hi and hi - lo <= 10000:
                    out_set.update(range(lo, hi + 1))
                else:
                    out_set.update((lo, hi))
                continue
            if part.isdigit():
                out_set.add(int(part))
        return out_set

    # 显式处置记录（支持精确字符串匹配 + 区间/合并串展开匹配）
    recs = {}
    rec_locs_typed = {}   # (scope, ctype) -> set of ints
    rec_locs_any = {}     # scope -> set of ints
    rec_types_by_scope = {}  # scope -> list of (check_type, loc, reason)
    rp = ws / "_det_dispositions.json"
    if rp.exists():
        try:
            data = json.loads(rp.read_text(encoding="utf-8"))
            for r in (data if isinstance(data, list) else data.get("dispositions") or []):
                sc_r = str(r.get("scope") or "spec")
                loc_r = str(r.get("location") or "").strip()
                ct_r = str(r.get("check_type") or "").strip()
                rsn_r = str(r.get("reason") or "")
                recs[(sc_r, loc_r, ct_r)] = rsn_r
                rec_types_by_scope.setdefault(sc_r, []).append((ct_r, loc_r, rsn_r))
                exp_r = _expand_loc_set(loc_r)
                if exp_r:
                    # 有明确 check_type 的驳回记录只核销同类型，避免 num_parity 区间驳回顺手销掉 pair_symbol 等其他硬错
                    if ct_r:
                        rec_locs_typed.setdefault((sc_r, ct_r), set()).update(exp_r)
                    else:
                        rec_locs_any.setdefault(sc_r, set()).update(exp_r)
        except Exception:
            recs = {}
    det_csvs = sorted(_glob.glob(str(ws / "_deterministic_checks*.csv"))) + sorted(_glob.glob(str(ws / "_jp_chars*.csv")))
    for path in det_csvs:
        f = Path(path)
        # run_prescan 对 claims 同时留 _claim.* 与 _claims.* 两份同内容产物：只认复数那份
        if "_claim." in f.name and f.with_name(f.name.replace("_claim.", "_claims.")).exists():
            continue
        scope = "claims" if re.search(r"_claims?(?:[._~]|$)", f.name) else "spec"
        try:
            with open(f, encoding="utf-8-sig", newline="") as fh:
                rows = list(_csv.DictReader(fh))
        except Exception:
            continue
        stats["files"].append(f.name)
        undisposed = []
        for r in rows:
            if (r.get("check_type") or "") == "table_gap":
                continue  # 提示类，不要求处置
            loc = str(r.get("location") or "").strip()
            ctype = str(r.get("check_type") or "").strip()
            sev = str(r.get("severity") or "B").strip().upper()
            stats["total"] += 1
            if ctype in AUTO_CLOSE_TYPES and sev != "C":
                # 100% 客观硬错由 apply_hard_rules 确定性直通主表闭环，不依赖 AI 手动转录驳回
                stats["by_auto_close"] += 1
                continue
            loc_set = _expand_loc_set(loc)
            _is_whole_doc = (not loc_set) and (loc in ("", "-", "—", "–", "all", "全文", "全篇"))
            _whole_doc_ok = False
            if _is_whole_doc:
                for _ct_r, _loc_r, _rsn_r in rec_types_by_scope.get(scope, []):
                    if _loc_r in ("-", "—", "–", "all", "全文", "全篇"):
                        _whole_doc_ok = True; break
                    if ctype and (_ct_r == ctype or ctype in _ct_r or _ct_r in ctype):
                        _whole_doc_ok = True; break
                    if ctype == "family_seq" and any(k in (_ct_r + " " + _rsn_r) for k in ("family", "家族", "序列", "连贯", "编号")):
                        _whole_doc_ok = True; break
            if (_whole_doc_ok
                    or (scope, loc, ctype) in recs
                    or (scope, loc, "") in recs
                    or (loc_set and (loc_set & rec_locs_typed.get((scope, ctype), set())
                                     or loc_set & rec_locs_any.get(scope, set())))):
                stats["by_record"] += 1
                continue
            _pat = _DET_ISSUE_MATCH.get(ctype)
            if _pat is not None:
                _matched_issue = any(
                    _pat.search(b)
                    for l_i in loc_set
                    for b in covered_blobs.get((scope, l_i), ())
                )
            else:
                _matched_issue = bool(loc_set & covered.get(scope, set()))
            if _matched_issue:
                stats["by_issue"] += 1
                continue
            stats["undisposed"] += 1
            undisposed.append(f"{scope}:{loc}:{ctype}")
        if undisposed:
            violations.append({
                "file": f.name, "agent_role": "-", "scope": scope,
                "violation": "det_candidates_undisposed",
                "detail": (f"{len(undisposed)} 条确定性候选无人处置（既无同段 issue，也无驳回记录）: "
                           + ", ".join(undisposed[:10])
                           + ("" if len(undisposed) <= 10 else f" …共 {len(undisposed)} 条")
                           + "。须逐条核实：成立→写入对应 agent 的 issues；驳回→登记到 _det_dispositions.json"),
            })
    return stats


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
    parser.add_argument("--preflight", action="store_true",
                        help="只校验不写 _coverage_verify.json（v4.6.8）")
    parser.add_argument("--no-sentence-check", dest="no_sentence_check",
                        action="store_true",
                        help="关闭句级核销校验（第 4 项，v3.2.14）")
    args = parser.parse_args()

    ws = Path(args.workspace)

    if not args.spec_original and args.total_spec is None:
        for _cand in ("原文_spec.txt", "原文_oa_numbered.txt", "原文_full.txt"):
            if (ws / _cand).is_file():
                args.spec_original = str(ws / _cand)
                break
    if not args.claims_original and args.total_claims is None:
        if (ws / "原文_claims.txt").is_file():
            args.claims_original = str(ws / "原文_claims.txt")

    src_countable = {}
    try:
        import para_mark as _pm
        for _no, _u in _pm.parse(Path(args.spec_original).read_text(encoding="utf-8-sig"),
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
            Path(args.spec_original).read_text(encoding="utf-8-sig"))
    if args.total_claims is not None:
        totals["claims"] = args.total_claims
    elif args.claims_original and Path(args.claims_original).exists():
        totals["claims"] = count_claims(
            Path(args.claims_original).read_text(encoding="utf-8-sig"))

    agents = load_issues_files(ws)
    violations = []
    notes = []          # 不算违规的提示（如 C 措辞、C 跳过项）
    # 句级核销统计（v3.2.14）：index=所用句索引文件名（None 表示未找到）
    # v3.2.16：pending 改为 {索引名: 待判定配对数}，避免同 scope 多 agent 重复计数；
    #          mono_exempt=被豁免句级核销的 M 角色 agent 数（可解释性）
    sent_stats = {"index": None, "pending": {}, "unreviewed": 0, "mono_exempt": 0,
                  "candidate_exempt": 0, "sampling_exempt": 0}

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
        # v4.6.10：C（抽样审计）与 T（术语语义审计）是专项角色，必查项必须按自己的职责定义。
        # 原先套 SPEC_REQUIRED（8 项），而它们的 items_executed 只写「抽样审计」「术语一致性（语义）」，
        # 必然 items_missing —— 这是角色契约与校验不一致（清单 P0-7），不是 agent 漏做。
        if mono:
            required = MONO_REQUIRED
        elif sent:
            required = SENT_REQUIRED
        elif is_sampling_auditor(role, agent):
            required = ["抽样"]
        elif str(role).upper() == "T":
            required = ["术语", "语义"]
        elif str(role).upper() == "L":
            required = ["段对齐"]
        elif str(role).upper() == "G":
            required = ["逐段"]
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
        elif str(role).strip().upper() in ("T", "L"):
            # T（术语语义审计）按术语维全文审；L（段对齐核验）只看可疑段，不按段落逐段核销；按段号核销必报 paragraphs_unchecked。
            pass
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
                    # v4.2.5：要求集必须用**原文实际段号**，不能用 range(1, total+1)。
                    # 段号不连续（补正删段后常见：1..130 缺 47/88）时，range 会
                    # (a) 把根本不存在的高段号漏掉、(b) 把不存在的段号报成未核销。
                    # 段号表只来自说明书原文；权项路按 1..N 项核销，不能拿说明书段号当要求集。
                    _by_spec = bool(src_countable) and eff_scope == "spec"
                    required_nos = set(src_countable) if _by_spec else set(range(1, total + 1))
                    missing = required_nos - checked
                    # v4.0.7：原文该段只有标签/表题（正文 <20 字）时不参与核销——
                    # 例如【0168】原文仅「【表4A】」（表体为图片，文本层为空），
                    # 与译文侧 621 字的表格根本无法成对，强求核销只会得到编造的覆盖声明。
                    missing = {n for n in missing if not _by_spec or src_countable.get(n, True)}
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
        if missing_items and is_sampling_auditor(role, agent) and (
            cov.get("no_sample") is True or parse_checked(cov.get("checked"))
        ):
            # C 由主代理手写时 items_executed 常写成具体检查项（漏译/错译…）而不写「抽样」；
            # 无可抽样段（no_sample=True）或 checked 已是抽样段号清单时豁免 items_missing。
            notes.append({"file": fname, "agent_role": role, "note": f"C 按 checked/no_sample 认定，豁免 items_missing: {cov.get('items_executed')}"})
            missing_items = []
        if missing_items:
            violations.append({
                "file": fname, "agent_role": role, "scope": scope,
                "violation": "items_missing",
                "detail": f"items_executed 缺失必查项: {missing_items}",
            })

        # 3. skipped 必须给理由
        skipped = cov.get("skipped", [])
        if skipped and is_sampling_auditor(role, agent):
            # C 是抽样复审，跳过某些抽样段不影响全覆盖（全覆盖由 A1/A2/M 承担）→ 记入 notes，不算违规
            notes.append({"file": fname, "agent_role": role, "note": f"C 声明跳过 {len(skipped)} 项: {str(skipped)[:120]}"})
            skipped = []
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
        # v4.6.10：A2（briefing 候选审阅）与 T（术语语义审计）同样不做「逐句配对销号」——
        # A2 判的是预扫描候选、T 判的是术语候选，都不产生 sentence_review。
        # 原先对它们一律要求句级销号，必然报 sentence_review_missing（实测 190077 报 2 条）。
        if mono or str(role).upper() in ("A2", "T", "L", "G"):
            sent_stats["mono_exempt" if mono else "candidate_exempt"] += 1
        elif is_sampling_auditor(role, agent):
            sent_stats["sampling_exempt"] += 1
        elif not args.no_sentence_check:
            idx = find_sentence_index(ws, eff_scope, args.sentence_index)
            pending = load_pending_sentences(idx) if idx else {}
            if idx:
                sent_stats["index"] = idx.name
                sent_stats["pending"].setdefault(idx.name, 0)
            if pending:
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
                    done = {_PENDING_ALIAS.get(x, x) for x in done}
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

    # v4.6.3：平行句型 / 同源异译只由 A1 跨段汇总遍承担；缺这一遍整类静默消失（234989 实测）
    for _sc in ("spec", "claims"):
        if not (ws / f"_pair_batch_index_{_sc}.json").exists():
            continue
        _cp = ws / f"_cross_para_{_sc}.json"
        if not _cp.exists():
            violations.append({"file": _cp.name, "agent_role": "A1-cross", "scope": _sc,
                               "violation": "cross_pass_missing",
                               "detail": f"A1 跨段汇总遍未产出 {_cp.name}（平行句型/同源异译/术语漂移整类未查）"})
            continue
        _pv = ws / f"_parallel_variants_{_sc}.json"
        if not _pv.exists():
            continue
        try:
            _gids = {g.get("gid") for g in json.loads(_pv.read_text(encoding="utf-8")).get("groups", [])}
            _disp = json.loads(_cp.read_text(encoding="utf-8")).get("parallel_dispositions") or []
            _done = {d.get("gid") for d in _disp if isinstance(d, dict)}
        except (ValueError, AttributeError):
            _gids, _done = set(), set()
        _miss = sorted(g for g in _gids - _done if g)
        if _miss:
            violations.append({"file": _cp.name, "agent_role": "A1-cross", "scope": _sc,
                               "violation": "parallel_groups_undisposed",
                               "detail": "同源异译候选 %d 组未处置：%s（逐组写 parallel_dispositions）"
                                         % (len(_miss), "、".join(_miss[:20]))})

    det_stats = check_deterministic_disposition(ws, agents, violations)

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
            "det_check": det_stats,
        },
        "violations": violations,
        "notes": notes,
    }
    out_path = ws / "_coverage_verify.json"
    if args.preflight:
        print("[preflight] 跳过写盘：%s" % out_path)
    else:
        out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2),
                            encoding="utf-8")

    # v4.6.9（C1）：stdout 只留一行 JSON，明细落 _coverage_verify.summary.txt。
    # 原先是 10~14 行（含 60 字符分隔线），单案被调 6~8 次，全部随上下文重发。
    _lines = ['coverage 核销校验完成', 'agent 输出: %d 份' % len(agents)]
    for k, v in totals.items():
        _lines.append('原文 %s 总数: %s' % (k, v))
    if sent_stats["index"]:
        _n_pending = sum(sent_stats["pending"].values())
        _lines.append('句级核销: 索引 %s，待判定配对 %d 条（按 pair_id 去重），未销号 %d 条次'
                      % (sent_stats['index'], _n_pending, sent_stats['unreviewed']))
    elif not args.no_sentence_check and not sent_stats["mono_exempt"]:
        _lines.append('未找到句索引（_sentence_index_*.csv），句级核销未执行——'
                      '请确认 align_sentences.py 已运行且未加 --no-index')
    if sent_stats.get("sampling_exempt"):
        _lines.append('%d 个抽样审计 agent（角色 C）豁免段落全覆盖校验'
                      % sent_stats['sampling_exempt'])
    if sent_stats["mono_exempt"]:
        _lines.append('%d 个单语通读 agent（角色 M）豁免句级核销' % sent_stats['mono_exempt'])
    for n_ in notes:
        _lines.append('[提示/%s] %s' % (n_['agent_role'], n_['note'][:200]))
    _bad_files = sorted(set(v['file'] for v in violations))
    for v in violations:
        _lines.append('[%s/%s] %s: %s' % (v['agent_role'], v['scope'], v['violation'],
                                          str(v['detail'])[:200]))
    _sum = ws / '_coverage_verify.summary.txt'
    try:
        _sum.write_text('\n'.join(_lines), encoding='utf-8')
    except OSError:
        _sum = None
    print(json.dumps({'ok': not violations, 'agents': len(agents),
                      'passed': len(agents) - len(_bad_files), 'violating': len(_bad_files),
                      'violations': [{'file': v['file'], 'role': v['agent_role'],
                                      'kind': v['violation']} for v in violations][:10],
                      'out': str(out_path), 'summary': str(_sum) if _sum else None},
                     ensure_ascii=False))
    return len(violations)


if __name__ == "__main__":
    sys.exit(main())

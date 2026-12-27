#!/usr/bin/env python3
"""
说明书 vs 权利要求书 交叉一致性检查工具

对说明书校对报告和权利要求校对报告进行交叉比对：
1. 说明书术语 vs 权利要求术语：双向比对，标记冲突
2. 说明书确定译法是否在权利要求中被错误替换
3. 权利要求新增关键术语是否已回写术语表
4. 术语表规定的译法与 agent 实际记录的译法不符（术语表未落实，需人工确认）

用法：
  python3 check_cross_consistency.py \
      -s workspace/reviews/{案号}-spec-review.md \
      -c workspace/reviews/{案号}-claim-review.md \
      -t workspace/terminology/{案号}-terminology.md \
      -o workspace/terminology/{案号}-consistency-report.md

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
v3.3.8 变更说明（本案 232766 双链路实测暴露，两侧长期静默失效）

本次修掉 4 个叠加缺陷。前 3 个使**提取层恒返回空**，第 4 个使**输出层键名对不上**；
四者叠加的结果是：报告「交叉一致性检查」章节**两边都是恒空**，且空得看不出是
「查了没有」还是「根本没查」。本案实测 `_cross_consistency.json` 仅 108 字节，
四组结果全为 0 —— 连 `ok_items` 都是 0，这本身就证明**输入是空的**。

  ①  `terminology_notes` 只认一种形态 —— 原实现只接受带 `term_ja` +
      `translations_found` 的 dict，其余一律跳过。实测 8 份 agent 输出里：
      49 条是**纯字符串散文**（被 `continue` 直接丢弃）、6 条是 `{term, table,
      used, note}` 形态的 dict（`term_ja` 取不到、`translations_found` 取不到）
      —— 也就是说**一份都没被读进来**。现按 4 种形态归一化。

  ②  issue 类型用 `==` 精确匹配 `'术语不一致'` —— 实测 agent 输出的类型有 12 种
      变体（`术语不统一`、`术语与术语表不一致（术语统一偏好）`、`术语中文统一`、
      `术语与术语表不符` …），精确匹配**一条都命不中**。现改为子串匹配「术语」。

  ③  术语表行的单元格解析会**丢空单元格、导致列错位** —— `line.split('|')` 后
      过滤掉 `''`，于是 `| 下層側 |  | [AI待补] |` 被解析成
      `['下層側', '[AI待补]']`，第 2 列（译文）取到的是第 3 列（备注）的内容。
      本表恰好无空译文的行，但这颗雷迟早会炸（M agent 的备注已引述过这种行）。
      现改为保位解析（先剥首尾 `|`，再 split，不丢位）。

  ④  输出层键名三方不一致 —— 脚本输出 `conflicts` / `spec_missing_in_claim` /
      `claim_missing_in_terminology` / `ok_items`，而 `runner.build_agent_report()`
      读的是 `term_conflicts` / `consistency_issues` / `number_issues`
      → 网页版章节恒空。skill 版通过 `build_review_data.build_consistency_items()`
      读旧键名，本身是通的，但受 ①②③ 拖累同样是空。现**同时输出两套键名**：
      旧键名保持给 md 渲染器与 `build_review_data.py`，新增 runner 键名视图。

另新增第 4 组检查「术语表未落实」与 `extraction_stats` 自证块：
后者记录「读了几份文件、抽出几条术语、跳过几条」，使**空结果不再可能被误读为
「已查、无问题」**（本案的 108 字节全零 JSON 就是反例）。
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Optional

# ── 常量与正则 ────────────────────────────────────────────────

# issue 类型关键词：**子串**匹配，不用精确匹配（见 v3.3.8 缺陷②）
_TERM_TYPE_KW = "术语"

# 复合术语串的分隔符：「オン状態 / オフ状態」「ボディ電圧／ボディ電位」
_TERM_SEP = re.compile(r"\s*(?:/|／|\||、)\s*")

# 散文式 note 里的引号术语：「前記」「オン状態」
_QUOTED = re.compile(r"[「『]([^」』\n]{1,40})[」』]")

# 假名（判断一个 token 像不像日文术语）
_KANA = re.compile(r"[\u3041-\u309f\u30a0-\u30ff]")

# 译法后面的括号说明：「进行（确定）」「存储单元(建议)」
_PAREN = re.compile(r"[（(][^）)]{0,24}[）)]")

# 单条术语长度上限（超过即视为句子而非术语）
_TERM_MAXLEN = 30

# 「像句子而不像术语」的标记。⚠️ 这是**降假阳性**的关键闸门：agent 的
# `src_text` 字段放的是「含该术语的原句」（如「…ように構成された回路」），
# 把整句当术语收进来，报告里就会出现「权利要求新增术语：第１の方向に延伸する
# 第１の配線と」这种噪声行 —— 比漏报更伤可信度。故只放行「原子术语」形状。
_SENTENCE_LIKE = ("する", "される", "された", "した", "している", "方法", "手段",
                  "場合", "とき", "こと", "もの", "→", "…", "〜", "～",
                  "＝", "=", "（", "）", "(", ")", "、", "。", "，", "：")
# 助词收尾 = 被截断的短语
_PARTICLE_TAIL = re.compile(r"[をがにへとでやの]$")

# 记录里保留的备注上限
_NOTE_MAXLEN = 300
_MAX_ORIGINS = 5

# 术语表里「多译法」的写法（`前述/所述`）—— 并列值都算合规，不是偏离
_ALT_SEP = re.compile(r"\s*[/／|｜、]\s*")


def _std_alts(std: str) -> list:
    """把术语表的规定译法拆成合格译法集合：`前述/所述` → ['前述','所述']。"""
    return [x for x in _ALT_SEP.split((std or "").strip()) if x]


def _strip_paren(s: str) -> str:
    """剥掉译法尾部的括号说明：「进行（确定）」→「进行」。"""
    return _PAREN.sub("", s or "").strip()


def _term_status(note: str, translation: str) -> str:
    """术语表条目的确定性等级。

    ⚠️ **判读顺序有讲究**：`[AI待补]` 里既没有「确定」也不是「AI确认」，而
    「AI确认」里没有「确定」，所以必须 待确认/待补 → AI确认 → 确定 依次判。
    倒过来判会把 `AI确认` 全判成 `确定`，凭空抬高术语表的权威性。
    """
    note = (note or "").strip()
    if not translation.strip():
        return "空"
    if any(k in note for k in ("待确认", "待补", "?", "？")):
        return "待确认"
    if "多个译法" in note or len(_std_alts(translation)) > 1:
        return "多译法"
    if "AI确认" in note:
        return "AI确认"
    if "确定" in note:
        return "确定"
    if "建议" in note:
        return "非首选"
    return "未标注"


def _atomic_term(tok: str, known: dict) -> bool:
    """是不是一条「原子术语」（而非被截断的句子）。仅在术语表查不到时才用。"""
    if tok in known:
        return True
    if len(tok) > 15 or _PARTICLE_TAIL.search(tok):
        return False
    return not any(m in tok for m in _SENTENCE_LIKE)


def _clean_tok(tok: str) -> str:
    """清洗术语候选。做两件事：

    ① 剥掉 agent 顺手写在术语后面的括号说明：
       「前記（所述一致性核查结论）」→「前記」
    ② 剥掉 agent 惯用的列表项前缀：``驳回·に対して`` → ``に対して``。
       「驳回」「成立」这类前缀是**中文标注**，只在 `·` 前不含假名时才剥，
       避免误伤本身含 `·` 的术语。
    """
    tok = _strip_paren(tok).strip("「」『』").strip()
    if "·" in tok:
        head, _, tail = tok.partition("·")
        if tail.strip() and not _KANA.search(head):
            tok = tail.strip()
    return tok


def _norm_status_label(rec: dict) -> str:
    """给人工判读用的术语表参照标注：「（确定）导通状态」/「术语表中无记录」。"""
    zh = (rec or {}).get("translation", "").strip()
    if not zh:
        return "术语表中无记录"
    st = (rec or {}).get("status", "") or "未标注"
    return f"（{st}）{zh}" if st != "未标注" else zh


# ── 表格解析（保位版）────────────────────────────────────────

def _parse_table_row(line: str) -> Optional[list]:
    """解析 Markdown 表格行，**保持列位**。

    ⚠️ 不能先 split 再过滤空串 —— 那样 `| A |  | C |` 会塌成 `['A','C']`，
    第 2 列取到第 3 列的内容（见 v3.3.8 缺陷③）。
    """
    line = line.strip()
    if not line.startswith("|"):
        return None
    cells = [c.strip() for c in line.strip("|").split("|")]
    if not cells:
        return None
    if all(re.match(r"^:?-+:?$", c) for c in cells):
        return None
    return cells


def _get_col(cells: list, header: list, names: list) -> str:
    for name in names:
        for i, h in enumerate(header):
            if name in h and i < len(cells):
                return cells[i]
    return ""


# ── 术语表加载 ───────────────────────────────────────────────

def load_terminology_table(path: str) -> list:
    """加载术语表（Markdown 表格）。"""
    p = Path(path)
    if not p.exists():
        return []

    text = p.read_text(encoding="utf-8")
    terms = []
    header = None

    for line in text.splitlines():
        cells = _parse_table_row(line)
        if cells is None:
            continue
        if header is None:
            if any("原文" in c for c in cells):
                header = cells
            continue

        original = _get_col(cells, header, ["原文"])
        translation = _get_col(cells, header, ["译文"])
        category = _get_col(cells, header, ["类别"])
        note = _get_col(cells, header, ["备注", "备注/状态"])

        if not original or original == "原文":
            continue

        terms.append({
            "original": original.strip(),
            "translation": translation.strip() if translation else "",
            "category": category.strip() if category else "",
            "status": _term_status(note.strip() if note else "",
                                   translation.strip() if translation else ""),
            "note": note.strip() if note else "",
        })

    return terms


def load_review_report(path: str) -> dict:
    """加载 md 校对报告，提取术语使用情况（旧模式 -s/-c）。"""
    p = Path(path)
    if not p.exists():
        return {"terms": [], "issues": [], "source": path}

    text = p.read_text(encoding="utf-8")
    terms = []
    issues = []

    in_term_table = False
    header = None
    for line in text.splitlines():
        if "术语对照表" in line or "术语" in line:
            in_term_table = True
        if line.startswith("## ") and in_term_table:
            in_term_table = False

        if not in_term_table:
            continue

        cells = _parse_table_row(line)
        if cells is None:
            continue
        if header is None:
            if any("原文" in c for c in cells):
                header = cells
            continue

        original = _get_col(cells, header, ["原文", "日文"])
        translation = _get_col(cells, header, ["译文", "中文", "修改建议"])
        if original and original != "原文":
            terms.append({
                "original": original.strip(),
                "translation": translation.strip() if translation else "",
            })

        if any(level in line for level in ["A级", "B级"]):
            issues.append(line.strip())

    return {"terms": terms, "issues": issues, "source": path}


# ── 术语提取（v3.3.8 重写：4 种形态归一化）────────────────────

def _blank(**kw) -> dict:
    rec = {"original": "", "translation": "", "prescribed": "",
           "prescribed_status": "", "note": "", "origins": []}
    rec.update(kw)
    return rec


def _split_term(raw: str) -> list:
    """把复合术语串拆成单条候选。

    只拆「短且不像句子」的串：含 `。` 或超过 40 字的整串不拆（拆了也是噪声）。
    每个分片仍须过 `_TERM_MAXLEN` 与调用方的「像术语」判定。
    """
    raw = (raw or "").strip()
    if not raw:
        return []
    parts = [raw] if ("。" in raw or len(raw) > 40) else _TERM_SEP.split(raw)

    out = []
    for part in parts:
        part = _clean_tok(part)
        if not part or len(part) > _TERM_MAXLEN:
            continue
        if part not in out:
            out.append(part)
    return out


def _looks_like_term(tok: str, known: dict) -> bool:
    """像术语：术语表里有这一条，或者含假名。"""
    return tok in known or bool(_KANA.search(tok))


def _terms_in_text(text: str, known: dict) -> list:
    """在一段文字里捞出**术语表已知的术语**，长键优先抑制被包含的短键。

    这是散文备注/原句里取术语的**唯一零假阳性办法**：只认术语表里有的词，
    所以捞出来的必定是术语，不会把「〜ように構成された回路」这种句子片段带进来。
    ⚠️ 必须做长键抑制 —— 否则「オン状態」会顺带命中裸词「オン」「オフ」。
    """
    hits = [k for k in known if k and k in text]
    hits.sort(key=len, reverse=True)
    out = []
    for k in hits:
        if any(k != o and k in o for o in out):
            continue
        out.append(k)
    return out


def _record(terms: dict, original: str, translation: str = "",
            prescribed: str = "", prescribed_status: str = "",
            note: str = "", origin: str = "") -> None:
    """写入一条术语记录。同一原文多次出现时**只补空字段，不覆盖已有值**
    （后到的不一定更差，但「有值」总比「被后到的空值冲掉」好）。"""
    if not original:
        return
    rec = terms.get(original)
    if rec is None:
        rec = terms[original] = _blank(original=original)
    if translation and not rec["translation"]:
        rec["translation"] = translation
    if prescribed and not rec["prescribed"]:
        rec["prescribed"] = prescribed
    if prescribed_status and not rec["prescribed_status"]:
        rec["prescribed_status"] = prescribed_status
    if note and note[:80] not in rec["note"]:
        rec["note"] = (rec["note"] + " " + note).strip()[:_NOTE_MAXLEN]
    if origin and origin not in rec["origins"] and len(rec["origins"]) < _MAX_ORIGINS:
        rec["origins"].append(origin)


def _from_note_dict(note: dict, terms: dict, known: dict, origin: str) -> None:
    """形态 1/2：dict 备注。实测两种 ——

      legacy  — `{term_ja, translations_found: [...], ...}`
      current — `{term, table, used, note}`（A1 权利要求）与 `{term, note}`（C）
    """
    raw = str(note.get("term") or note.get("term_ja") or "").strip()
    if not raw:
        return

    used = str(note.get("used") or note.get("translation") or "").strip()
    found = note.get("translations_found")
    if not used and isinstance(found, list) and found:
        used = str(found[0]).strip()

    table = str(note.get("table") or "").strip()
    body = str(note.get("note") or "").strip()
    if not body and isinstance(found, list) and len(found) > 1:
        body = "候选：" + " / ".join(str(x) for x in found[:4])

    # 复合串拆出的分片从严（须在术语表内或含假名）；整串不拆的按原样收
    toks = _split_term(raw)
    atomic = len(toks) == 1
    for tok in toks:
        if not atomic and not _looks_like_term(tok, known):
            continue
        ref = known.get(tok, {})
        _record(
            terms, tok, used,
            _strip_paren(table) or ref.get("translation", ""),
            ref.get("status", ""),
            body[:_NOTE_MAXLEN], origin,
        )


def _from_note_str(note: str, terms: dict, known: dict, origin: str) -> bool:
    """形态 3：纯字符串散文备注。返回是否至少抽出了一条术语。

    agent 常把术语核对结论写成一段话（本案 49/55 条都是这样），无法结构化成
    `原文→译文`。这里只做**能做的**：把话里的日语术语捞出来、挂上术语表参照。
    抽不出可识别术语的（纯中文结论、字数统计等）如实计入 `unparsed_notes`，
    不假装读过。
    """
    found = False

    for quoted in _QUOTED.findall(note):
        for tok in _split_term(quoted):
            if not (_looks_like_term(tok, known) and _atomic_term(tok, known)):
                continue
            ref = known.get(tok, {})
            _record(terms, tok, "", ref.get("translation", ""),
                    ref.get("status", ""), note[:_NOTE_MAXLEN], origin)
            found = True

    if not found and "：" in note:
        # 「オン状態／オフ状態：术语表定为…」这类无引号的头部形态
        for tok in _split_term(note.split("：", 1)[0]):
            if not (_looks_like_term(tok, known) and _atomic_term(tok, known)):
                continue
            ref = known.get(tok, {})
            _record(terms, tok, "", ref.get("translation", ""),
                    ref.get("status", ""), note[:_NOTE_MAXLEN], origin)
            found = True

    # 兜底：括号里的术语清单，如「成立 4 组（オン状態／オン／オフ状態／配線）」
    for span in re.findall(r"[（(]([^（）()]{1,120})[）)]", note):
        for tok in _terms_in_text(span, known):
            ref = known[tok]
            _record(terms, tok, "", ref.get("translation", ""),
                    ref.get("status", ""), note[:_NOTE_MAXLEN], origin)
            found = True

    return found


def extract_terms_from_issues(issues_paths: list, terminology: list = None) -> tuple:
    """从 agent issues JSON 中提取术语使用情况。

    返回 `(terms, stats)`。`stats` 是**自证块**：把「读了几份、抽出几条、跳过几条」
    全部记下来，避免空结果被当成「已查、无问题」。
    """
    known = {t["original"]: t for t in (terminology or []) if t.get("original")}
    terms: dict = {}
    stats = {
        "files_read": 0, "files_missing": 0, "files_bad_json": 0,
        "notes_dict": 0, "notes_str": 0, "notes_unparsed": 0,
        "issue_records": 0, "tokens_rejected": 0,
        "terms_extracted": 0, "termbase_size": len(known),
    }

    for path in issues_paths or []:
        p = Path(path)
        if not p.exists():
            stats["files_missing"] += 1
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            stats["files_bad_json"] += 1
            continue
        if not isinstance(data, dict):
            stats["files_bad_json"] += 1
            continue

        stats["files_read"] += 1
        role = str(data.get("agent_role") or "?")
        scope = str(data.get("scope") or "?")
        origin = f"{role}/{scope}"

        for note in (data.get("terminology_notes") or []):
            if isinstance(note, dict):
                stats["notes_dict"] += 1
                _from_note_dict(note, terms, known, origin)
            elif isinstance(note, str) and note.strip():
                stats["notes_str"] += 1
                if not _from_note_str(note, terms, known, origin):
                    stats["notes_unparsed"] += 1

        for issue in (data.get("issues") or []):
            if not isinstance(issue, dict):
                continue
            # ⚠️ 子串匹配：实测类型有 12 种变体，精确匹配 == '术语不一致' 命中 0 条
            if _TERM_TYPE_KW not in str(issue.get("type") or ""):
                continue
            stats["issue_records"] += 1
            ja = str(issue.get("src_text") or "").strip()
            desc = str(issue.get("description") or "").strip()

            # ⚠️⚠️ **不把 src_text/trans_text 当术语的译法**。这两个字段放的是
            #   「含该术语的**原句**及其译文」，不是术语本身。早先版本直接把
            #   整句译文记成该术语的译法，会在两个 scope 间凭空制造「术语冲突」
            #   （同一术语、两边各记了不同的句子）。这里只登记「被谁提到过」。
            #
            # ① 术语表已知术语：在原句里做长键优先匹配，零假阳性
            for tok in _terms_in_text(ja, known):
                ref = known[tok]
                _record(terms, tok, "", ref.get("translation", ""),
                        ref.get("status", ""), desc[:_NOTE_MAXLEN], origin)
            # ② 术语表查不到、但形状像「原子术语」的 → 记为「新增术语」候选
            for tok in _split_term(ja):
                if not (_looks_like_term(tok, known) and _atomic_term(tok, known)):
                    stats["tokens_rejected"] += 1
                    continue
                ref = known.get(tok, {})
                _record(terms, tok, "", ref.get("translation", ""),
                        ref.get("status", ""), desc[:_NOTE_MAXLEN], origin)

    stats["terms_extracted"] = len(terms)
    return terms, stats


# ── 交叉一致性检查主体 ───────────────────────────────────────

def check_cross_consistency(spec_terms: dict, claim_terms: dict,
                            terminology: list) -> dict:
    """执行交叉一致性检查。"""
    term_dict = {t["original"]: t for t in terminology if t.get("original")}

    conflicts = []
    spec_missing_in_claim = []
    claim_missing_in_terminology = []
    termbase_deviations = []
    seen_dev = set()
    ok_items = []          # 双侧都记录了译法且相同 —— 真·可比且一致
    uncomparable = []      # 至少一侧没记录译法，**无从比对，不等于一致**

    # 1) 同一术语在两个 scope 记录到不同译法 / 只在单侧出现
    for original in sorted(set(spec_terms) | set(claim_terms)):
        sp = spec_terms.get(original) or {}
        cl = claim_terms.get(original) or {}
        spec_zh = (sp.get("translation") or "").strip()
        claim_zh = (cl.get("translation") or "").strip()
        ref = term_dict.get(original) or {}
        std = (ref.get("translation") or "").strip()

        if spec_zh and claim_zh:
            if spec_zh == claim_zh:
                ok_items.append(original)
            else:
                conflicts.append({
                    "original": original,
                    "spec_translation": spec_zh,
                    "claim_translation": claim_zh,
                    "standard_in_terminology": _norm_status_label(ref),
                    "suggestion": f"建议统一为「{std or spec_zh}」",
                    "origin": "、".join(sp.get("origins", []) + cl.get("origins", [])),
                    "location": "说明书 ↔ 权利要求",
                    "detail": (f"「{original}」说明书作「{spec_zh}」，权利要求作"
                               f"「{claim_zh}」；术语表参照：{_norm_status_label(ref)}。"
                               f"建议统一为「{std or spec_zh}」"),
                })
        elif spec_zh and not claim_zh:
            spec_missing_in_claim.append({
                "original": original,
                "spec_translation": spec_zh,
                "note": "权利要求中未使用该标准译法",
                "origin": "、".join(sp.get("origins", [])),
                "location": "权利要求",
                "detail": (f"「{original}」说明书侧用「{spec_zh}」，"
                           f"权利要求侧未见对应译法记录"),
            })
            uncomparable.append(original)
        else:
            # ⚠️ 两侧都没捞到实际译法（agent 只写了核对结论、没写用了什么）→
            #    无从比对。**绝不能记成 ok_items**，否则「没得比」会被读成「一致」。
            uncomparable.append(original)

        # 2) 术语表未落实：agent 记录了实际译法，且与术语表规定不同
        #    ⚠️ 只报「需确认」不报「错误」—— 偏离可能是 agent 已论证过的语境适配
        #    （本案「実行→执行」agent 明确说明「本语境用『执行』符合中文搭配」），
        #    这里负责**把它捞到台面上**由人裁决，不做机器定罪。
        for side, zh, rec in (("说明书侧", spec_zh, sp), ("权利要求侧", claim_zh, cl)):
            # ⚠️ 用**合格译法集合**判偏离：术语表写「前述/所述」时两者都合规，
            #    按字符串相等判会把「所述」误报成偏离。
            if not (zh and std and zh not in _std_alts(std)):
                continue
            if (original, side) in seen_dev:
                continue
            seen_dev.add((original, side))
            tail = f"；agent 备注：{rec.get('note')[:160]}" if rec.get("note") else ""
            termbase_deviations.append({
                "original": original,
                "side": side,
                "translation": zh,
                "standard_in_terminology": _norm_status_label(ref),
                "note": (rec.get("note") or "")[:200],
                "origin": "、".join(rec.get("origins", [])),
                # ↓ runner 直接读这两个字段做展示
                "location": side,
                "detail": (f"「{original}」实际译作「{zh}」，术语表规定 "
                           f"{_norm_status_label(ref)}（需人工确认，非机器定罪）{tail}"),
            })

    # 3) 权利要求新增术语未回写术语表
    for original, info in sorted(claim_terms.items()):
        if original in term_dict or original in spec_terms:
            continue
        claim_missing_in_terminology.append({
            "original": original,
            "claim_translation": info.get("translation", ""),
            "suggestion": "建议回写到术语表",
            "origin": "、".join(info.get("origins", [])),
            "location": "权利要求 → 术语表",
            "detail": (f"权利要求新增术语「{original}」→"
                       f"「{info.get('translation') or '未记录'}」，术语表无此条，"
                       f"建议回写"),
        })

    # ⚠️ 每条记录**自带** `location` + `detail`，runner 键名视图直接引用同一批
    #    对象（不是深拷贝、不是另一套拼装）—— 这是刻意的：v3.2.7 与本次的
    #    教训都是「同一份数据、多个消费方、各拼各的 → 必然漂移」。
    return {
        # —— 旧键名：给 md 渲染器与 build_review_data.build_consistency_items() ——
        "conflicts": conflicts,
        "spec_missing_in_claim": spec_missing_in_claim,
        "claim_missing_in_terminology": claim_missing_in_terminology,
        "ok_items": ok_items,
        "uncomparable": uncomparable,
        # —— 新增检查组 ——
        "termbase_deviations": termbase_deviations,
        # —— runner 键名视图：runner.build_agent_report() 读这三个 ——
        "term_conflicts": conflicts,
        "consistency_issues": spec_missing_in_claim + claim_missing_in_terminology,
        "number_issues": [],   # 本脚本不做编号类检查，**恒空且不得编造**
    }


def term_conflicts_view(conflicts: list) -> list:
    """（保留的兼容入口）v3.3.8 起 `conflicts` 记录自带 `location` + `detail`，
    runner 键名视图直接引用同一批对象，无需再拼装。此函数只做原样返回。"""
    return conflicts


def consistency_issues_view(spec_missing: list, claim_missing: list) -> list:
    """（保留的兼容入口）同上。"""
    return list(spec_missing) + list(claim_missing)


def termbase_deviations_view(deviations: list) -> list:
    """（保留的兼容入口）同上。"""
    return deviations


# ── 报告渲染（md，旧模式）────────────────────────────────────

def generate_report(result: dict, spec_path: str, claim_path: str,
                    terminology_path: str, case_no: str,
                    stats: dict = None) -> str:
    """生成交叉一致性报告（Markdown）。"""
    lines = [
        "# 交叉一致性检查报告",
        "",
        f"**案号**：{case_no}",
        "**检查日期**：自动生成",
        "",
        "**源文件**：",
        f"- 说明书报告：`{spec_path}`",
        f"- 权利要求报告：`{claim_path}`",
        f"- 术语表：`{terminology_path}`",
        "",
    ]

    if stats:
        lines += [
            "**提取自证**："
            f"读入 agent 输出 {stats.get('files_read', 0)} 份"
            f"（缺失 {stats.get('files_missing', 0)}、格式错误 {stats.get('files_bad_json', 0)}）；"
            f"术语表 {stats.get('termbase_size', 0)} 条；"
            f"抽出术语 {stats.get('terms_extracted', 0)} 条"
            f"（备注形态 dict {stats.get('notes_dict', 0)} / 散文 {stats.get('notes_str', 0)}，"
            f"散文无法识别 {stats.get('notes_unparsed', 0)} 条；"
            f"术语类 issue {stats.get('issue_records', 0)} 条，"
            f"其中剔除非术语片段 {stats.get('tokens_rejected', 0)} 条）。",
            "",
        ]

    if result["conflicts"]:
        lines.append(f"## ⚠️ 术语冲突（{len(result['conflicts'])} 项）")
        lines.append("")
        lines.append("同一术语在说明书和权利要求中使用了不同译法：")
        lines.append("")
        lines.append("| 原文 | 说明书译法 | 权利要求译法 | 术语表规定 | 建议 |")
        lines.append("|------|-----------|------------|---------|------|")
        for c in result["conflicts"]:
            lines.append(
                f"| {c['original']} | {c['spec_translation']} | "
                f"{c['claim_translation']} | {c['standard_in_terminology']} | "
                f"{c['suggestion']} |"
            )
        lines.append("")
        lines.append("> 处理建议：以术语表规定译法为准；术语表无记录时以说明书译法为准"
                     "（通常说明书字数更多、表述更完整）。")
        lines.append("")
    elif result.get("ok_items"):
        lines.append("## ✅ 术语冲突检查：无冲突")
        lines.append("")
    else:
        # v4.2.7：冲突数 0 也可能只是「一条都比不上」。没有可比证据时不得放行。
        lines.append(f"## ⚠️ 术语冲突检查：无法判定（可比对 0 条、无从比对 "
                     f"{len(result.get('uncomparable') or [])} 条）")
        lines.append("")

    if result["spec_missing_in_claim"]:
        lines.append(f"## ⚠️ 权利要求未使用标准译法（{len(result['spec_missing_in_claim'])} 项）")
        lines.append("")
        lines.append("以下术语在说明书中已有标准译法，但权利要求中未使用：")
        lines.append("")
        lines.append("| 原文 | 说明书标准译法 | 说明 |")
        lines.append("|------|--------------|------|")
        for item in result["spec_missing_in_claim"]:
            lines.append(
                f"| {item['original']} | {item['spec_translation']} | {item['note']} |"
            )
        lines.append("")
    elif result.get("ok_items"):
        lines.append("## ✅ 权利要求译法一致性：全部使用标准译法")
        lines.append("")
    else:
        lines.append("## ⚠️ 权利要求译法一致性：无法判定（可比对 0 条）")
        lines.append("")

    # v3.4.7：「建议回写到术语表」类条目**不在报告里出现**（用户 2026-09-29 明确要求）。
    # 该组的动作是**维护术语表**，不是改译文；渲染成表会让人误判为译文问题。
    # ⚠️ 不能直接把整块删掉 —— 否则组为空时会印出「✅ 术语表完整性：…已全部回写」，
    #    在组非空时反而是**与事实相反**的结论。故改为「非空不输出、为空才给 ✅」。
    #    原始条目仍在 `_cross_consistency.json` 的 `claim_missing_in_terminology` 键里，
    #    脚本 stdout 也照旧打印项数（见 main()），供操作者自己看。
    n_writeback = len(result["claim_missing_in_terminology"])
    # v4.2.7：同样要求「有可比证据」，否则空表也会印「已全部回写」
    if not n_writeback and result.get("ok_items"):
        lines.append("## ✅ 术语表完整性：权利要求新增术语已全部回写")
        lines.append("")

    devs = result.get("termbase_deviations") or []
    if devs:
        lines.append(f"## 🔍 术语表未落实（{len(devs)} 项，需人工确认）")
        lines.append("")
        lines.append("以下术语的实际译法与术语表规定不同。**这不等于译错** —— "
                     "可能是语境适配（agent 已论证）或术语表本身待修订，请人工裁决：")
        lines.append("")
        lines.append("| 原文 | 出现侧 | 实际译法 | 术语表规定 | 来源 |")
        lines.append("|------|-------|---------|-----------|------|")
        for d in devs:
            lines.append(
                f"| {d['original']} | {d['side']} | {d['translation']} | "
                f"{d['standard_in_terminology']} | {d.get('origin') or ''} |"
            )
        lines.append("")

    # v3.4.7：术语表回写类条目不计入「跨 scope 问题」总数 —— 它们不在报告里出现，
    # 若仍计入，会在「总体结论」里报出读者在正文找不到的问题。
    # （stdout 汇总仍照原样计入，那一段是给操作者看的，且各项计数已单独打印。）
    total_issues = (len(result["conflicts"]) +
                    len(result["spec_missing_in_claim"]))

    lines.append("")
    lines.append(f"**比对口径**：抽出术语 {stats.get('terms_extracted', 0) if stats else '—'} 条；"
                 f"真·一致（双侧均有译法且相同）{len(result.get('ok_items') or [])} 条；"
                 f"**无从比对（至少一侧未记录实际译法）"
                 f"{len(result.get('uncomparable') or [])} 条 —— 后者不等于「一致」，"
                 f"只说明现有材料不足以判定**。")
    if not total_issues and not devs:
        lines.append("**总体结论**：✅ 未发现跨 scope 译法不一致。")
    else:
        lines.append(f"**总体结论**：发现 {total_issues} 项跨 scope 问题、"
                     f"{len(devs)} 项术语表未落实（需确认），建议提交前修正。")

    return "\n".join(lines)


# ── CLI ──────────────────────────────────────────────────────

def _merge_stats(a: dict, b: dict) -> dict:
    """合并 spec / claim 两侧的 extraction_stats。计数项相加，
    `termbase_size` 取较大值（两侧用的是同一份术语表）。
    `terms_extracted` 由调用方用并集大小覆写，不在这里相加。"""
    out = dict(a)
    for k, v in b.items():
        if k == "termbase_size":
            out[k] = max(a.get(k, 0), v)
        elif isinstance(v, int):
            out[k] = out.get(k, 0) + v
        else:
            out[k] = v
    return out


def main():
    parser = argparse.ArgumentParser(
        description="说明书 vs 权利要求 交叉一致性检查工具"
    )
    # 旧模式：读取 md 报告
    parser.add_argument("-s", "--spec", default=None,
                        help="说明书校对报告路径（.md），旧模式")
    parser.add_argument("-c", "--claim", default=None,
                        help="权利要求校对报告路径（.md），旧模式")
    # 新模式：读取 agent issues JSON
    parser.add_argument("--spec-issues", nargs="+", default=None,
                        help="说明书 agent issues JSON 路径列表")
    parser.add_argument("--claim-issues", nargs="+", default=None,
                        help="权利要求 agent issues JSON 路径列表")
    parser.add_argument("-t", "--terminology", required=True,
                        help="术语表路径（.md）")
    parser.add_argument("-o", "--output", default=None,
                        help="输出报告路径（默认：{案号}-consistency-report.md 或 .json）")
    parser.add_argument("--json", action="store_true",
                        help="输出 JSON 格式（默认 md）")
    parser.add_argument("--case-no", default="",
                        help="案号（用于报告标题）")
    args = parser.parse_args()

    terminology = load_terminology_table(args.terminology)
    stats = {"termbase_size": len(terminology), "terms_extracted": 0,
             "files_read": 0, "files_missing": 0, "files_bad_json": 0,
             "notes_dict": 0, "notes_str": 0, "notes_unparsed": 0,
             "issue_records": 0}

    if args.spec_issues and args.claim_issues:
        spec_terms, s1 = extract_terms_from_issues(args.spec_issues, terminology)
        claim_terms, s2 = extract_terms_from_issues(args.claim_issues, terminology)
        stats = _merge_stats(s1, s2)
        stats["terms_extracted"] = len(set(spec_terms) | set(claim_terms))
        spec_desc = ", ".join(args.spec_issues)
        claim_desc = ", ".join(args.claim_issues)
    elif args.spec and args.claim:
        spec_report = load_review_report(args.spec)
        claim_report = load_review_report(args.claim)
        spec_terms = {t["original"]: _blank(original=t["original"],
                                            translation=t["translation"])
                      for t in spec_report["terms"]}
        claim_terms = {t["original"]: _blank(original=t["original"],
                                             translation=t["translation"])
                       for t in claim_report["terms"]}
        stats["terms_extracted"] = len(set(spec_terms) | set(claim_terms))
        spec_desc = args.spec
        claim_desc = args.claim
    else:
        print("错误：必须提供 (--spec 和 --claim) 或 (--spec-issues 和 --claim-issues)",
              file=sys.stderr)
        sys.exit(1)

    case_no = args.case_no
    if not case_no:
        case_no = Path(args.terminology).stem.replace("-terminology", "")

    result = check_cross_consistency(spec_terms, claim_terms, terminology)

    # ⚠️ 自证块必须能被消费方看见：空结果与「真无问题」在报告上长得一样，
    #    这是本案 108 字节全零 JSON 能被当成「无问题」直接放行的根本原因。
    result["extraction_stats"] = stats
    result["extracted_terms"] = {
        "spec": {k: {"translation": v.get("translation", ""),
                     "origins": v.get("origins", [])} for k, v in spec_terms.items()},
        "claim": {k: {"translation": v.get("translation", ""),
                      "origins": v.get("origins", [])} for k, v in claim_terms.items()},
    }

    output_path = args.output
    if not output_path:
        suffix = "json" if args.json else "md"
        output_path = str(Path(args.terminology).parent /
                          f"{case_no}-consistency-report.{suffix}")
    elif Path(output_path).is_dir():
        fname = "_cross_consistency.json" if args.json else f"{case_no}-consistency-report.md"
        output_path = str(Path(output_path) / fname)

    # v3.2.7：输出格式自动判定 —— 显式 --json，或输出文件名以 .json 结尾时输出 JSON。
    # 此前仅在显式 --json 时输出 JSON，但 SKILL.md Step 4 指引把结果写到
    # `_cross_consistency.json` 而未加 --json，导致文件实际是 Markdown，
    # 下游 build_review_data.py 读取时 JSONDecodeError、HTML 报告生成中断。
    emit_json = args.json or str(output_path).lower().endswith(".json")

    if emit_json:
        Path(output_path).write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
    else:
        report = generate_report(result, spec_desc, claim_desc,
                                 args.terminology, case_no, stats)
        Path(output_path).write_text(report, encoding="utf-8")

    # v3.4.7：术语表回写类条目不进报告，故不计入「跨 scope 问题」总数。
    # ⚠️ stdout 与 md 必须同口径 —— 若这里仍计入，会打印「共发现 N 项跨 scope 问题」
    #    而报告里写「✅ 未发现跨 scope 译法不一致」，操作者会以为报告生成失败了。
    total_issues = (len(result["conflicts"]) +
                    len(result["spec_missing_in_claim"]))
    devs = result.get("termbase_deviations") or []
    n_writeback = len(result["claim_missing_in_terminology"])

    print("\n── 交叉一致性检查完成 ──")
    print(f"读入 agent 输出：{stats['files_read']} 份"
          f"（缺失 {stats['files_missing']} / 格式错误 {stats['files_bad_json']}）")
    print(f"抽出术语：{stats['terms_extracted']} 条"
          f"（术语表 {stats['termbase_size']} 条；"
          f"散文备注 {stats['notes_str']} 条中 {stats['notes_unparsed']} 条无法识别；"
          f"剔除非术语片段 {stats.get('tokens_rejected', 0)} 条）")
    print(f"术语冲突：{len(result['conflicts'])} 项")
    print(f"权利要求漏用标准译法：{len(result['spec_missing_in_claim'])} 项")
    print(f"权利要求新增未回写术语表：{n_writeback} 项"
          f"（v3.4.7：属术语表维护动作，**不入报告**；需查看见 JSON 的 "
          f"claim_missing_in_terminology 键）")
    print(f"术语表未落实（需确认）：{len(devs)} 项")
    print(f"真·一致（双侧均有译法且相同）：{len(result['ok_items'])} 项")
    print(f"无从比对（至少一侧未记录实际译法）：{len(result.get('uncomparable') or [])} 项")

    # ⚠️ 空结果必须说清是「查了没有」还是「没得查」—— 否则读报告的人会把
    #    提取失败当成「无问题」。本案就是栽在这里。
    if stats["terms_extracted"] == 0:
        print("\n⚠️  警告：未从 agent 输出中抽到任何术语记录 —— "
              "本次结论不具备证据力，请检查 issues JSON 的 "
              "terminology_notes / issues 字段是否存在。")

    if total_issues or devs:
        print(f"\n⚠️  共发现 {total_issues} 项跨 scope 问题、"
              f"{len(devs)} 项术语表未落实")
    elif n_writeback:
        # 与 md 的「总体结论」同口径：回写类不计入问题，但要让操作者知道它们存在
        print(f"\n✅ 无跨 scope 译法不一致"
              f"（另有 {n_writeback} 项术语表回写建议，属术语表维护，不入报告）")
    else:
        print("\n✅ 无交叉一致性问题")
    print(f"\n✓ 报告已生成: {output_path}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Stage 0: Deterministic prefilter, critical-issue protection, and clustering
for AAT QA export JSON.

Zero external dependencies (Python 3 stdlib only).
"""

import argparse
import collections
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

MARK_RE = re.compile(r"</?mark>")
BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
FULLWIDTH_TRANS = str.maketrans("０１２３４５６７８９．", "0123456789.")
DECIMAL_RE = re.compile(r"(?<![0-9.])\d+\.\d+(?![0-9.])")

DEFAULT_CODE_NAMES = {
    "10001": "遗漏数字",
    "10002": "符号检查",
    "10007": "全/半角检查",
    "10008": "html标签",
    "10009": "字母检查",
    "10010": "遗漏术语",
    "10011": "数字+字母组合",
    "10012": "多余数字",
    "10013": "多余术语",
    "10014": "错译词对检查",
    "10015": "译文禁用词检查",
    "10016": "换行前空格检查",
    "10019": "括号成对检查",
}

BRACKET_PAIRS = [
    ("（", "）"),
    ("(", ")"),
    ("【", "】"),
    ("[", "]"),
    ("「", "」"),
    ("“", "”"),
]


def strip_marks(text: str) -> str:
    return MARK_RE.sub("", text or "")


def clean_text(text: str) -> str:
    t = strip_marks(text)
    t = BR_RE.sub("\n", t)
    t = t.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return t


def normalize_digits(text: str) -> str:
    return text.translate(FULLWIDTH_TRANS)


def has_unclosed_bracket(text: str) -> bool:
    for left, right in BRACKET_PAIRS:
        if text.count(left) > text.count(right):
            return True
    return False


def detect_truncated_sentences(qa_list: List[Dict[str, Any]]) -> Dict[int, str]:
    """Detect sentences whose trgText appears truncated (e.g. `<` swallowed as HTML)."""
    by_idx: Dict[int, List[Dict[str, Any]]] = collections.defaultdict(list)
    for item in qa_list:
        by_idx[item["index"]].append(item)

    truncated: Dict[int, str] = {}
    for idx, items in by_idx.items():
        sample = items[0]
        src = clean_text(sample.get("srcText", "")).strip()
        trg = clean_text(sample.get("trgText", "")).strip()
        if not src or not trg:
            continue

        codes = {it.get("warning_code") for it in items}
        src_ends_punct = src[-1] in "。）)】"
        trg_ends_punct = trg[-1] in "。！？.）)】」”"

        # Pattern 1: src has `<` or `＜`, trg ends abruptly without terminal punct & has unclosed bracket
        if ("＜" in src or "<" in src) and src_ends_punct and not trg_ends_punct:
            if has_unclosed_bracket(trg) or len(trg) < len(src) * 0.75:
                truncated[idx] = "译文疑似在「<」处被截断（原文含不等号，译文末尾异常中断且括号未闭合）"
                continue

        # Pattern 2: severe length drop + missing terminal punctuation + multiple warning types
        if src_ends_punct and not trg_ends_punct and len(trg) < len(src) * 0.55 and len(codes) >= 2:
            truncated[idx] = "译文长度显著短于原文且末尾缺少句号，同时触发多类 QA 告警，疑似截断"
            continue

    return truncated


def get_term_entries(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    terms = item.get("term")
    if isinstance(terms, list) and terms:
        return [t for t in terms if isinstance(t, dict) and t.get("src") and t.get("trg")]
    return []


def get_term_pair(item: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    entries = get_term_entries(item)
    if len(entries) == 1:
        return (entries[0].get("src", ""), entries[0].get("trg", ""))
    return None


def get_canonical_term_key(item: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """Build canonical (src_label, trg_label) supporting 1:1, 1:N, and N:1 aggregated terms."""
    entries = get_term_entries(item)
    if not entries:
        return None
    srcs = list(dict.fromkeys(e["src"] for e in entries))
    trgs = list(dict.fromkeys(e["trg"] for e in entries))
    return ("/".join(srcs), "/".join(trgs))


def is_ascii_alpha_only(s: str) -> bool:
    return bool(s) and all((ch.isascii() and ch.isalpha()) or ch in "-_ " for ch in s)


def count_terms_in_text(text: str, terms: List[str], case_sensitive: bool) -> int:
    """Count total occurrences of unique terms in text (respecting case_sensitive for ASCII)."""
    hay = text if case_sensitive else text.lower()
    total = 0
    for t in dict.fromkeys(terms):
        needle = t if case_sensitive else t.lower()
        if needle:
            total += hay.count(needle)
    return total


JP_COUNTERS = "個つ枚本回層種倍点件組"
STANDALONE_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])\d+(?![A-Za-z0-9_.])")


def check_r1_fullwidth_decimal(item: Dict[str, Any]) -> Optional[str]:
    """R1: 10012 (多余数字) caused by fullwidth decimals (０．５) or JP counter digits (５個→5个)."""
    if item.get("warning_code") != "10012":
        return None
    src_norm = normalize_digits(clean_text(item.get("srcText", "")))
    trg_raw = item.get("trgText", "")
    trg_norm = normalize_digits(clean_text(trg_raw))

    # Case A: Fullwidth decimal split (e.g. ０．５ vs 0.<mark>5</mark>)
    marked_dec = list(re.finditer(r"(\d+\.)?<mark>(\d+)</mark>(\.\d+)?", trg_raw))
    if marked_dec and all(m.group(1) or m.group(3) for m in marked_dec):
        src_decimals = collections.Counter(DECIMAL_RE.findall(src_norm))
        trg_decimals = collections.Counter(DECIMAL_RE.findall(trg_norm))
        ok = True
        for m in marked_dec:
            full_dec = normalize_digits((m.group(1) or "") + m.group(2) + (m.group(3) or ""))
            if not DECIMAL_RE.fullmatch(full_dec) or src_decimals.get(full_dec, 0) < trg_decimals.get(full_dec, 0):
                ok = False
                break
        if ok:
            return "规则R1a：全角小数与半角小数等价（AAT 拆分全角小数引发的多余数字误报）"

    # Case B: Strict standalone integer + JP counter in src_norm (e.g. ５個→5个)
    marked_nums = re.findall(r"<mark>(\d+)</mark>", trg_raw)
    if marked_nums:
        src_nums = collections.Counter(STANDALONE_NUM_RE.findall(src_norm))
        trg_nums = collections.Counter(STANDALONE_NUM_RE.findall(trg_norm))
        if all(
            src_nums.get(n, 0) >= trg_nums.get(n, 0)
            and src_nums.get(n, 0) > 0
            and re.search(rf"(?<![A-Za-z0-9_.]){re.escape(n)}[{JP_COUNTERS}]", src_norm)
            for n in marked_nums
        ):
            return "规则R1b：原文含全角数字+日文量词（如「５個→5个」），系 AAT 数字提取遗漏引发的多余数字误报"

    return None


def check_r2_patent_boilerplate(item: Dict[str, Any]) -> Optional[str]:
    """R2: Standard JP->CN patent formatting conventions."""
    code = item.get("warning_code")
    src_clean = clean_text(item.get("srcText", ""))
    trg_clean = clean_text(item.get("trgText", ""))
    src_raw = item.get("srcText", "")
    s_cnt = item.get("srcMarkCount", 0)
    t_cnt = item.get("trgMarkCount", 0)

    # 10001: 【図N】図Nは、... -> 图N是...
    if code == "10001" and s_cnt == 2 and t_cnt == 1:
        m_src = re.search(r"【図<mark>([０-９0-9]+)</mark>】\s*図<mark>([０-９0-9]+)</mark>", src_raw)
        if m_src and m_src.group(1) == m_src.group(2):
            num_ascii = normalize_digits(m_src.group(1))
            if re.search(rf"图\s*{re.escape(num_ascii)}", normalize_digits(trg_clean)):
                return f"规则R2：专利附图说明体例（【図{num_ascii}】図{num_ascii}は→图{num_ascii}是，合并重复图号）"

    pair = get_term_pair(item)
    if not pair:
        return None
    t_src, t_trg = pair

    # 【請求項N】 -> N.
    if code == "10010" and t_src == "請求項" and t_trg == "权利要求":
        if re.search(r"【<mark>請求項</mark>[０-９0-9]+】", src_raw) and re.match(r"^\s*\d+\s*[\.、．]", trg_clean):
            if s_cnt - t_cnt == 1:
                return "规则R2：中国专利权利要求书编号体例（【請求項N】→N.，不重复写“权利要求”）"

    # 請求項Nに記載の -> 根据权利要求N所述的
    if code == "10010" and t_src == "記載" and t_trg == "记载":
        if re.search(r"請求項[０-９0-9]+に<mark>記載</mark>の", src_raw) and re.search(r"根据权利要求\d+所述的", trg_clean):
            if s_cnt - t_cnt == 1:
                return "规则R2：中国专利引用从权固定表达（請求項Nに記載の→根据权利要求N所述的）"

    # 多余「所述」 from 請求項Nに記載の -> 根据权利要求N所述的
    if code == "10013" and t_src == "前記" and t_trg == "所述":
        if re.search(r"請求項[０-９0-9]+に記載の", src_clean) and re.search(r"根据权利要求\d+所述的", trg_clean):
            if t_cnt - s_cnt == 1:
                return "规则R2：中国专利引用从权固定表达（所述的）自然多出1个「所述」"

    # 【発明を実施するための形態】 -> [具体实施方式]
    if code == "10010" and t_src in ("発明", "ため"):
        if "【発明を実施するための形態】" in src_clean and "具体实施方式" in trg_clean and s_cnt == 1 and t_cnt == 0:
            return "规则R2：中国专利说明书固定标题体例（【発明を実施するための形態】→具体实施方式）"

    return None


def is_punctuation_only(s: str) -> bool:
    return bool(s) and all(not ch.isalnum() for ch in s)


def check_r3_substring_overlap(item: Dict[str, Any]) -> Optional[str]:
    """R3: Mathematically exact AAT tokenizer/substring overlap bugs (supports 1:1, 1:N, N:1 aggregated terms)."""
    code = item.get("warning_code")
    entries = get_term_entries(item)
    if not entries:
        return None
    srcs = list(dict.fromkeys(e["src"] for e in entries))
    trgs = list(dict.fromkeys(e["trg"] for e in entries))
    case_sensitive = any(bool(e.get("case_sensitive", False)) for e in entries)

    # Skip pure punctuation terms and pure English prefix-matchable terms (leave English stem edge cases to LLM)
    if any(is_punctuation_only(s) for s in srcs) or any(is_punctuation_only(t) for t in trgs):
        return None
    if any(is_ascii_alpha_only(s) for s in srcs) or any(is_ascii_alpha_only(t) for t in trgs):
        return None

    src_clean = clean_text(item.get("srcText", ""))
    trg_clean = clean_text(item.get("trgText", ""))
    src_raw = item.get("srcText", "")
    trg_raw = item.get("trgText", "")
    src_label = "/".join(srcs)
    trg_label = "/".join(trgs)

    # R3a: 10013 (多余术语) where sum of src terms >= sum of trg terms in clean texts
    # Precision-first: require len >= 2 for all src/trg terms to avoid single-char cross-word false matches (e.g. 图 in 流程图)
    allow_substring_count = all(len(s) >= 2 for s in srcs) and all(len(t) >= 2 for t in trgs)
    if code == "10013":
        if allow_substring_count:
            actual_src = count_terms_in_text(src_clean, srcs, case_sensitive)
            actual_trg = count_terms_in_text(trg_clean, trgs, case_sensitive)
            if actual_trg > 0 and actual_src >= actual_trg:
                return f"规则R3a：原文实际包含「{src_label}」({actual_src}次)≥译文「{trg_label}」({actual_trg}次)，系 AAT 最长术语重叠切分误报"

        # R3c: Cross-word Chinese substring collisions (single-pair only)
        if len(entries) == 1:
            t_src, t_trg = srcs[0], trgs[0]
            if t_src == "成膜" and t_trg == "成膜":
                fake_hits = len(re.findall(r"形<mark>成膜</mark>", trg_raw))
                extra = item.get("trgMarkCount", 0) - item.get("srcMarkCount", 0)
                if fake_hits > 0 and fake_hits >= extra:
                    return "规则R3c：中文「形成膜」跨词边界误撞术语「成膜」"

            if t_src == "辺" and t_trg == "边":
                fake_hits = len(re.findall(r"一<mark>边</mark>", trg_raw))
                extra = item.get("trgMarkCount", 0) - item.get("srcMarkCount", 0)
                if fake_hits > 0 and fake_hits >= extra:
                    return "规则R3c：中文连词「一边」误撞单字术语「辺→边」"

            if t_src == "の中" and t_trg == "中":
                fake_hits = len(re.findall(r"在[^，。；]{1,12}<mark>中</mark>", trg_raw))
                extra = item.get("trgMarkCount", 0) - item.get("srcMarkCount", 0)
                if fake_hits > 0 and fake_hits >= extra:
                    return "规则R3c：中文介词结构「在…中」误撞术语「の中→中」"

    # R3b: 10010 (遗漏术语) where sum of trg terms >= sum of src terms in clean texts
    if code == "10010":
        if allow_substring_count:
            actual_src = count_terms_in_text(src_clean, srcs, case_sensitive)
            actual_trg = count_terms_in_text(trg_clean, trgs, case_sensitive)
            if actual_src > 0 and actual_trg >= actual_src:
                return f"规则R3b：译文实际包含「{trg_label}」({actual_trg}次)≥原文「{src_label}」({actual_src}次)，系 AAT 最长术语重叠切分误报"

        if len(entries) == 1:
            t_src, t_trg = srcs[0], trgs[0]
            if t_src == "図である" and t_trg == "的图":
                if re.search(r"[図面視]<mark>図である。?</mark>", src_raw) and re.search(r"图[。.]?\s*$", trg_clean):
                    return "规则R3d：图说句尾「～図である。」已自然译为「…图。」"

            if t_src == "分の" and t_trg == "分之":
                if "部<mark>分の</mark>" in src_raw and "部分的" in trg_clean:
                    return "规则R3e：「部分の」被误切分为分数词「分の→分之」"

    return None


def check_r4_whitelist(item: Dict[str, Any], whitelist: List[Dict[str, Any]]) -> Optional[str]:
    """R4: User/team verified whitelist rules."""
    code = item.get("warning_code")
    pair = get_term_pair(item)
    if not pair:
        return None
    t_src, t_trg = pair
    trg_clean = clean_text(item.get("trgText", ""))
    for rule in whitelist:
        if rule.get("warning_code") != code:
            continue
        if rule.get("src") != t_src or rule.get("trg") != t_trg:
            continue
        allowed = rule.get("allowed_trg_contains") or []
        if not allowed or any(tok in trg_clean for tok in allowed):
            return f"规则R4：命中已确认白名单（{rule.get('reason', '高频无害词对')}）"
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 0 prefilter & clustering for AAT QA JSON")
    parser.add_argument("input_json", help="Path to AAT QA export JSON")
    parser.add_argument("-o", "--output", required=True, help="Path to write stage0_result.json")
    parser.add_argument("--whitelist", default=None, help="Optional whitelist JSON path")
    parser.add_argument("--extra-whitelist", default=None, help="Optional user/team memory whitelist JSON path")
    args = parser.parse_args()

    input_path = Path(args.input_json)
    data = json.loads(input_path.read_text(encoding="utf-8"))
    qa_list = data.get("qaList", [])

    # Load whitelists
    code_names = dict(DEFAULT_CODE_NAMES)
    whitelist_entries: List[Dict[str, Any]] = []
    default_wl = Path(__file__).resolve().parent.parent / "rules" / "default_whitelist.json"
    for wl_path in [args.whitelist or str(default_wl), args.extra_whitelist]:
        if wl_path and Path(wl_path).is_file():
            wl_data = json.loads(Path(wl_path).read_text(encoding="utf-8"))
            code_names.update(wl_data.get("warning_code_names", {}))
            whitelist_entries.extend(wl_data.get("exact_term_whitelist", []))

    truncated_map = detect_truncated_sentences(qa_list)

    # Also detect sentences with >=2 non-term warning codes (protect from auto-ignore)
    non_term_codes_by_idx: Dict[int, Set[str]] = collections.defaultdict(set)
    for item in qa_list:
        if item.get("warning_code") not in ("10010", "10013"):
            non_term_codes_by_idx[item["index"]].add(item.get("warning_code", ""))
    multi_non_term_indices = {idx for idx, cs in non_term_codes_by_idx.items() if len(cs) >= 2}

    protected_must_fix: List[Dict[str, Any]] = []
    auto_ignored: List[Dict[str, Any]] = []
    already_ignored: List[Dict[str, Any]] = []
    remaining_term: List[Dict[str, Any]] = []
    remaining_other: List[Dict[str, Any]] = []

    for item in qa_list:
        wid = item["warning_id"]
        idx = item["index"]
        code = item.get("warning_code", "")

        if item.get("ignored") is True:
            already_ignored.append({
                "warning_id": wid,
                "index": idx,
                "warning_code": code,
                "reason": "导入前已在 AAT 中手动忽略",
            })
            continue

        # 0a: Truncated sentences -> must_fix
        if idx in truncated_map:
            protected_must_fix.append({
                "warning_id": wid,
                "index": idx,
                "warning_code": code,
                "category": "must_fix",
                "rule": "R0_truncation",
                "reason": truncated_map[idx],
            })
            continue

        # 0a: Unpaired brackets (10019)
        # Precision-first: if src & trg bracket imbalance differs -> protected must_fix;
        # if identical (e.g. multi-line formula or source-side typo) -> route to Stage 1 LLM, never blind auto-ignore.
        if code == "10019":
            src_c = clean_text(item.get("srcText", ""))
            trg_c = clean_text(item.get("trgText", ""))
            bracket_groups = [("（(", "）)"), ("【[", "】]"), ("｛{", "｝}")]
            same_imbalance = True
            for lefts, rights in bracket_groups:
                s_diff = sum(src_c.count(c) for c in lefts) - sum(src_c.count(c) for c in rights)
                t_diff = sum(trg_c.count(c) for c in lefts) - sum(trg_c.count(c) for c in rights)
                if s_diff != t_diff:
                    same_imbalance = False
                    break
            if not same_imbalance:
                protected_must_fix.append({
                    "warning_id": wid,
                    "index": idx,
                    "warning_code": code,
                    "category": "must_fix",
                    "rule": "R0_bracket_mismatch",
                    "reason": "括号不成对或格式错误（与原文括号配对不一致），需人工修正",
                })
                continue
            remaining_other.append(item)
            continue

        # 0a: Fullwidth/halfwidth (10007) and HTML tag mismatch (10008) -> keep for review
        if code in ("10007", "10008"):
            protected_must_fix.append({
                "warning_id": wid,
                "index": idx,
                "warning_code": code,
                "category": "must_fix",
                "rule": f"R0_{code}",
                "reason": "全/半角符号规范问题（如公式中残留全角字母/数字）" if code == "10007" else "上下标/HTML标签数量与原文不一致，需人工核对",
            })
            continue

        # 0b: Deterministic denoise rules (skipped if sentence has multi non-term alerts)
        if idx not in multi_non_term_indices:
            reason = (
                check_r1_fullwidth_decimal(item)
                or check_r2_patent_boilerplate(item)
                or check_r3_substring_overlap(item)
                or check_r4_whitelist(item, whitelist_entries)
            )
            if reason:
                auto_ignored.append({
                    "warning_id": wid,
                    "index": idx,
                    "warning_code": code,
                    "category": "noise",
                    "rule": reason.split("：")[0],
                    "reason": reason,
                    "term": get_term_pair(item),
                })
                continue

        # Otherwise route to Stage 1 LLM
        if code in ("10010", "10013") and get_canonical_term_key(item):
            remaining_term.append(item)
        else:
            remaining_other.append(item)

    # 0c: Cluster remaining_term by (warning_code, term_src_label, term_trg_label)
    clusters_map: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = collections.defaultdict(list)
    for item in remaining_term:
        t_src, t_trg = get_canonical_term_key(item)  # type: ignore[misc]
        clusters_map[(item["warning_code"], t_src, t_trg)].append(item)

    llm_clusters: List[Dict[str, Any]] = []
    for (code, t_src, t_trg), items in sorted(clusters_map.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        cluster_id = f"{code}__{t_src}__{t_trg}"
        # Include all items if <= 6, else include 5 diverse samples + full warning_id list
        sample_items = items if len(items) <= 6 else (items[:3] + items[-2:])
        llm_clusters.append({
            "cluster_id": cluster_id,
            "warning_code": code,
            "warning_name": code_names.get(code, code),
            "term_src": t_src,
            "term_trg": t_trg,
            "count": len(items),
            "indices": sorted({it["index"] for it in items}),
            "warning_ids": [it["warning_id"] for it in items],
            "samples": [
                {
                    "warning_id": it["warning_id"],
                    "index": it["index"],
                    "srcText": it.get("srcText", ""),
                    "trgText": it.get("trgText", ""),
                    "srcMarkCount": it.get("srcMarkCount", 0),
                    "trgMarkCount": it.get("trgMarkCount", 0),
                }
                for it in sample_items
            ],
        })

    llm_singles: List[Dict[str, Any]] = [
        {
            "warning_id": it["warning_id"],
            "index": it["index"],
            "warning_code": it.get("warning_code", ""),
            "warning_name": code_names.get(it.get("warning_code", ""), it.get("warning_code", "")),
            "term": it.get("term"),
            "srcText": it.get("srcText", ""),
            "trgText": it.get("trgText", ""),
            "srcMarkCount": it.get("srcMarkCount", 0),
            "trgMarkCount": it.get("trgMarkCount", 0),
        }
        for it in remaining_other
    ]

    # Build summary stats
    code_dist = collections.Counter(it.get("warning_code", "") for it in qa_list)
    result = {
        "meta": {
            "fileName": data.get("fileName", ""),
            "taskId": data.get("taskId", ""),
            "exportTime": data.get("exportTime", ""),
            "total_items": len(qa_list),
            "already_ignored_count": len(already_ignored),
            "protected_must_fix_count": len(protected_must_fix),
            "auto_ignored_count": len(auto_ignored),
            "remaining_for_llm_items": len(remaining_term) + len(remaining_other),
            "llm_cluster_count": len(llm_clusters),
            "llm_single_count": len(llm_singles),
            "truncated_indices": truncated_map,
            "warning_code_distribution": {
                k: {"name": code_names.get(k, k), "count": v}
                for k, v in code_dist.most_common()
            },
        },
        "already_ignored": already_ignored,
        "protected_must_fix": protected_must_fix,
        "auto_ignored": auto_ignored,
        "llm_clusters": llm_clusters,
        "llm_singles": llm_singles,
    }

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"Stage 0 done: total={len(qa_list)}, "
        f"protected_must_fix={len(protected_must_fix)}, "
        f"auto_ignored={len(auto_ignored)} ({len(auto_ignored)/max(len(qa_list),1)*100:.1f}%), "
        f"remaining={len(remaining_term)+len(remaining_other)} "
        f"({len(llm_clusters)} clusters + {len(llm_singles)} singles)"
    )


if __name__ == "__main__":
    main()

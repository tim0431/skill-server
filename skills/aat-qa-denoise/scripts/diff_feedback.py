#!/usr/bin/env python3
"""
Feedback diff learning script for AAT QA denoising.
Compares AI-denoised JSON vs human-finalized AAT export JSON by `warning_id`:
  - AI set ignored=True, human reverted to ignored=False -> False Negative (漏判反例)
  - AI kept ignored=False, human set ignored=True        -> Additional Noise (可沉淀为白名单候选)
"""

import argparse
import collections
import json
from pathlib import Path
from typing import Any, Dict, List


def get_term_pair(item: Dict[str, Any]):
    terms = item.get("term")
    if isinstance(terms, list) and terms:
        valid = [t for t in terms if isinstance(t, dict) and t.get("src") and t.get("trg")]
        if valid:
            srcs = "/".join(dict.fromkeys(t["src"] for t in valid))
            trgs = "/".join(dict.fromkeys(t["trg"] for t in valid))
            return (srcs, trgs)
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Diff AI denoised QA JSON against human-finalized AAT QA JSON")
    parser.add_argument("ai_json", help="AI denoised JSON produced by finalize_qa.py")
    parser.add_argument("human_json", help="Human-finalized JSON re-exported from AAT")
    parser.add_argument("-o", "--output", required=True, help="Output feedback diff JSON")
    args = parser.parse_args()

    ai_data = json.loads(Path(args.ai_json).read_text(encoding="utf-8"))
    human_data = json.loads(Path(args.human_json).read_text(encoding="utf-8"))

    ai_map = {it["warning_id"]: it for it in ai_data.get("qaList", [])}
    human_map = {it["warning_id"]: it for it in human_data.get("qaList", [])}

    false_negatives: List[Dict[str, Any]] = []
    human_extra_ignored: List[Dict[str, Any]] = []
    agreed_ignored = 0
    agreed_kept = 0

    for wid, ai_it in ai_map.items():
        if wid not in human_map:
            continue
        h_it = human_map[wid]
        ai_ign = bool(ai_it.get("ignored", False))
        h_ign = bool(h_it.get("ignored", False))
        if ai_ign and not h_ign:
            false_negatives.append({
                "warning_id": wid,
                "index": ai_it["index"],
                "warning_code": ai_it.get("warning_code", ""),
                "term": ai_it.get("term"),
                "srcText": ai_it.get("srcText", ""),
                "trgText": ai_it.get("trgText", ""),
            })
        elif not ai_ign and h_ign:
            human_extra_ignored.append({
                "warning_id": wid,
                "index": ai_it["index"],
                "warning_code": ai_it.get("warning_code", ""),
                "term": ai_it.get("term"),
                "srcText": ai_it.get("srcText", ""),
                "trgText": ai_it.get("trgText", ""),
            })
        elif ai_ign and h_ign:
            agreed_ignored += 1
        else:
            agreed_kept += 1

    # Aggregate candidate whitelist rules from human_extra_ignored (count >= 2)
    cand_counter = collections.Counter()
    for it in human_extra_ignored:
        pair = get_term_pair(it)
        if pair:
            cand_counter[(it["warning_code"], pair[0], pair[1])] += 1

    whitelist_candidates = [
        {
            "warning_code": code,
            "src": t_src,
            "trg": t_trg,
            "human_ignored_count": cnt,
            "reason": "人工在 AAT 中批量忽略（待确认后可加入团队白名单）",
        }
        for (code, t_src, t_trg), cnt in cand_counter.most_common()
        if cnt >= 2
    ]

    total_matched = agreed_ignored + agreed_kept + len(false_negatives) + len(human_extra_ignored)
    total_human_real = agreed_kept + len(false_negatives)
    total_human_noise = agreed_ignored + len(human_extra_ignored)

    summary = {
        "total_matched_warnings": total_matched,
        "agreed_ignored": agreed_ignored,
        "agreed_kept": agreed_kept,
        "false_negative_count": len(false_negatives),
        "human_extra_ignored_count": len(human_extra_ignored),
        "noise_reduction_rate": round(agreed_ignored / total_human_noise, 4) if total_human_noise else 1.0,
        "false_negative_rate": round(len(false_negatives) / total_human_real, 4) if total_human_real else 0.0,
        "false_negatives": false_negatives,
        "human_extra_ignored": human_extra_ignored,
        "whitelist_candidates": whitelist_candidates,
    }

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"Diff done: matched={total_matched}, "
        f"NRR={summary['noise_reduction_rate']*100:.1f}%, "
        f"FNR={summary['false_negative_rate']*100:.2f}% "
        f"(FN={len(false_negatives)}, extra_ignored={len(human_extra_ignored)})"
    )


if __name__ == "__main__":
    main()

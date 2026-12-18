#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""family_expand.py — 同族反查展开器（patent-prior-art-search 第六路的脚本落地）

对 seed 机械执行：P014 family → 组装成员公开号 → 批量 bibliography 取标题/四日期
→ 按国别标注跨语言成员（别国文本反查候选）。LLM 不得凭记忆列同族成员。

用法：
  python family_expand.py CN115842053A [--out family.json] [--json]

输出 JSON：
{
  "seed": "CN115842053A",
  "members": [{"pn","country","kind","cross_language","title","dates"}],
  "new_seeds": ["JP2023045254A", ...],   # 跨语言成员（反查入口）
  "stats": {"members","cross_language","api_calls"}
}
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from patsnap_common import (ApiError, bibliography_batch, call_count, compose_pn,
                            extract_dates, family, normalize_pubno)

BATCH = 20


def main():
    ap = argparse.ArgumentParser(description="同族反查展开器（第六路）")
    ap.add_argument("seed", help="seed 公开号")
    ap.add_argument("--out", help="结果写入 JSON 文件")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    seed = normalize_pubno(args.seed)
    seed_country = re.match(r"^[A-Z]{2}", seed)
    seed_country = seed_country.group(0) if seed_country else ""

    try:
        raw_members = family(seed)
        if not raw_members:
            print(f"⚠️ {seed} 无同族数据（纯 {seed_country} 案或接口无返回）", file=sys.stderr)
        pns = []
        for m in raw_members:
            pn = compose_pn(m.get("country"), m.get("doc_number"), m.get("kind"))
            if pn and pn != seed:
                pns.append(pn)
        pns = list(dict.fromkeys(pns))

        biblio = {}
        for i in range(0, len(pns), BATCH):
            chunk = pns[i:i + BATCH]
            try:
                biblio.update(bibliography_batch(chunk))
            except ApiError:
                # 一个成员号不被接受时不连累整个同族：逐个重取，取不到的保留号码、日期留空
                for pn in chunk:
                    try:
                        biblio.update(bibliography_batch([pn]))
                    except ApiError as e1:
                        print(f"⚠️ {pn} 著录项目取不到（{e1}），已保留号码", file=sys.stderr)
    except ApiError as e:
        print(f"中止: {e}", file=sys.stderr)
        sys.exit(2)

    members, new_seeds = [], []
    for pn in pns:
        bd = biblio.get(pn, {})
        dates = extract_dates(bd, pn)
        dates.pop("_kind", None)
        country = re.match(r"^[A-Z]{2}", pn)
        country = country.group(0) if country else ""
        cross = bool(country and country != seed_country)
        title = ""
        for t in bd.get("invention_title") or []:
            if t.get("text"):
                title = t["text"]
                break
        members.append({"pn": pn, "country": country,
                        "kind": (bd.get("publication_reference") or {}).get("kind", ""),
                        "cross_language": cross, "title": title, "dates": dates})
        if cross:
            new_seeds.append(pn)
        if not bd:
            print(f"⚠️ {pn} bibliography 无返回（可能号码组装偏差），已保留但日期为空", file=sys.stderr)

    result = {
        "seed": seed,
        "members": members,
        "new_seeds": new_seeds,
        "stats": {"members": len(members), "cross_language": len(new_seeds),
                  "api_calls": call_count()},
    }
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
    if args.json or not args.out:
        print(payload)
    if not args.json:
        print(f"\n同族 {len(members)} 件，跨语言 {len(new_seeds)} 件: {new_seeds}；"
              f"API 调用 {call_count()} 次", file=sys.stderr)


if __name__ == "__main__":
    main()

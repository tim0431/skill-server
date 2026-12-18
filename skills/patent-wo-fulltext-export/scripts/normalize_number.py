#!/usr/bin/env python3
"""把各种 WO 号写法归一到 WOxxxxxxxxxxK（WO + 4位年 + 6位流水 + 种类代码）。

只做归一与形态校验，不猜种类代码、不补位。识别不了就 ok:false 并说明原因。
"""
import argparse
import json
import re

# WO + 年(4) + 流水(6) + 可选种类（A1/A2/A3/A9）
_PATTERNS = [
    re.compile(r"(WO)\s*[/\-\s]?\s*(\d{4})\s*[/\-\s]?\s*(\d{6})\s*([A-Z]\d)?", re.I),
]


def normalize(raw):
    if not isinstance(raw, str) or not raw.strip():
        return {"ok": False, "reason": "输入为空"}
    s = raw.strip().upper()
    # 去掉常见前后缀噪声，但不动数字
    s = s.replace("ＷＯ", "WO").replace("－", "-").replace("／", "/")
    m = _PATTERNS[0].search(s)
    if not m:
        return {"ok": False, "reason": "识别不到 WO 号形态（应为 WO+4位年+6位流水+种类代码）",
                "input": raw}
    year, seq, kind = m.group(2), m.group(3), (m.group(4) or "").upper()
    warnings = []
    if not kind:
        warnings.append("缺少种类代码（A1/A2/A3）；检索时可先用不带种类的号码，取全文前必须补全")
    if not (1990 <= int(year) <= 2100):
        return {"ok": False, "reason": "年份不合理：%s" % year, "input": raw}
    pn = "WO%s%s%s" % (year, seq, kind)
    return {"ok": True, "pn": pn, "year": year, "seq": seq, "kind": kind,
            "has_kind": bool(kind), "warnings": warnings}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("raw", help="用户输入的号码")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = normalize(a.raw)
    if a.json or True:
        print(json.dumps(r, ensure_ascii=False))
    return 0 if r["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

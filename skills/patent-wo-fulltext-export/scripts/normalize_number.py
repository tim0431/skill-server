#!/usr/bin/env python3
"""把各种 WO 号 / PCT 申请号写法归一。

WO 公开号 → WOxxxxxxxxxxK（WO + 4位年 + 6位流水 + 种类代码），input_type=wo_publication。
PCT 申请号（PCT/JP2025/012329、PCTJP2025012329、JP2025012329W）→ input_type=pct_application，
pn=null，附 apn_query（PCT/XXyyyy/nnnnnn，供智慧芽 APN 检索）与 an（XXyyyynnnnnnW，规范写法）。

只做归一与形态校验，不猜种类代码、不代替检索把申请号换成公开号。
识别不了就 ok:false 并说明原因。
"""
import argparse
import json
import re

# WO + 年(4) + 流水(6) + 可选种类（A1/A2/A3/A9）
_WO = re.compile(r"(WO)\s*[/\-\s]?\s*(\d{4})\s*[/\-\s]?\s*(\d{6})\s*([A-Z]\d)?", re.I)
# PCT 申请号：必须带 PCT 前缀，或以 W 结尾（OPD 登记形式），避免误吞普通公开号
_PCT_PREFIXED = re.compile(r"PCT\s*[/\-\s]?\s*([A-Z]{2})\s*[/\-\s]?\s*(\d{4})\s*[/\-\s]?\s*(\d{5,6})", re.I)
_PCT_W = re.compile(r"\b([A-Z]{2})\s*[/\-\s]?\s*(\d{4})\s*[/\-\s]?\s*(\d{5,6})\s*W\b", re.I)


def normalize(raw):
    if not isinstance(raw, str) or not raw.strip():
        return {"ok": False, "reason": "输入为空"}
    s = raw.strip().upper()
    # 去掉常见前后缀噪声，但不动数字
    s = (s.replace("ＷＯ", "WO").replace("ＰＣＴ", "PCT")
          .replace("－", "-").replace("／", "/"))
    m = _WO.search(s)
    if m:
        year, seq, kind = m.group(2), m.group(3), (m.group(4) or "").upper()
        warnings = []
        if not kind:
            warnings.append("缺少种类代码（A1/A2/A3）；检索时可先用不带种类的号码，取全文前必须补全")
        if not (1990 <= int(year) <= 2100):
            return {"ok": False, "reason": "年份不合理：%s" % year, "input": raw}
        pn = "WO%s%s%s" % (year, seq, kind)
        return {"ok": True, "input_type": "wo_publication", "pn": pn,
                "year": year, "seq": seq, "kind": kind,
                "has_kind": bool(kind), "warnings": warnings}
    m = _PCT_PREFIXED.search(s) or _PCT_W.search(s)
    if m:
        cc, year, seq = m.group(1).upper(), m.group(2), m.group(3)
        if cc == "WO":
            return {"ok": False, "reason": "WO 后不应接 W 种类代码；公开号种类代码为 A1/A2/A3", "input": raw}
        if not (1990 <= int(year) <= 2100):
            return {"ok": False, "reason": "年份不合理：%s" % year, "input": raw}
        warnings = []
        if len(seq) == 5:
            seq = "0" + seq
            warnings.append("流水号原为5位，已按WIPO惯例补零至6位；若检索无命中，用原5位写法重试一次")
        apn_query = "PCT/%s%s/%s" % (cc, year, seq)
        an = "%s%s%sW" % (cc, year, seq)
        warnings.append("输入为PCT申请号而非公开号；须先按 APN:(%s) 检索换取WO公开号" % apn_query)
        return {"ok": True, "input_type": "pct_application", "pn": None,
                "an": an, "apn_query": apn_query,
                "country": cc, "year": year, "seq": seq, "warnings": warnings}
    return {"ok": False,
            "reason": "识别不到 WO 公开号（WO+4位年+6位流水+种类代码）或 PCT 申请号（PCT/XXyyyy/nnnnnn 或 XXyyyynnnnnnW）",
            "input": raw}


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

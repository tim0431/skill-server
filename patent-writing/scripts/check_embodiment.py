#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""枚举型实施例自检脚本（patent-writing v1.4.1）

解决的问题：枚举型方案（分档 + 查表 + 比对）的实施例动辄 20 段，
人工核对"第一判定给一个维度、第二判定补另一个维度、合成方位对不对"
极易出错，且错了很难发现——因为每一段单独读都通顺。

功能：
  1. 抽取实施例段落，解析为结构化记录（对象/象限/两判定/比较轴/合成方位）
  2. 内部一致性：两判定维度不重复、合成方位等于两者并集、退化分支、同轴相减
  3. 覆盖矩阵：情形 × 象限的覆盖度，标出缺失格
  4. 判定表互校（可选 --table）
  5. 机械自检：错别字、连续标点、重复句、术语变体

用法：
  python check_embodiment.py 说明书.docx
  python check_embodiment.py 说明书.txt --table 判定表.csv
  python check_embodiment.py 说明书.txt --json
  python check_embodiment.py 说明书.txt --typo 自定义词表.json --no-term

退出码：0 = 无 ERROR；1 = 存在 ERROR；2 = 参数/文件错误

跨平台：仅标准库 + pathlib；.docx 需 python-docx（缺省时提示改用 .txt）。
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------- 常量

QUAD_MAP = {"一": 1, "二": 2, "三": 3, "四": 4}
QUAD_CN = {1: "一", 2: "二", 3: "三", 4: "四"}
OBJ_CN = {"A": 1, "B": 2, "C": 3, "D": 4}  # 图注约定：A/B/C/D ↔ 一/二/三/四象限

FB = {"前方", "后方"}
LR = {"左方", "右方"}

RE_PARA_PREFIX = re.compile(r"^\[(\d+)\]\s*(?:\([^)]*\))?\s*")
RE_CASE = re.compile(r"第([一二三四五六七八九十]+)(实施例|情况)")
RE_OBJ = re.compile(r"邻车([A-Z])")
RE_QUAD = re.compile(r"位于第([一二三四])象限")
RE_AXIS = re.compile(r"与目标单元格的([XY])坐标值相同")
# 原文有两种语序：「邻车A的坐标值X大于」与「邻车D的Y坐标值小于」，都要认
RE_CMP = (
    re.compile(r"邻车[A-Z]的([XY])坐标值(大于|小于)参考单元格"),
    re.compile(r"邻车[A-Z]的坐标值([XY])(大于|小于)参考单元格"),
    re.compile(r"邻车[A-Z]的([XY])坐标值(大于|小于)"),
    re.compile(r"邻车[A-Z]的坐标值([XY])(大于|小于)"),
)
RE_GEO = re.compile(r"位于(前向航向射线|后向航向射线|横向基准线)(L\d)?的([左右前后])方")
RE_FINAL = re.compile(r"相对位置关系为([^。；]*)")
RE_SAME_CELL = re.compile(r"与目标单元格为同一单元格|A[’']与目标单元格重合")
RE_DETERMINE = re.compile(r"确定邻车([A-Z])位于自车的(前方|后方|左方|右方)")


def dim_of(word: str | None) -> str | None:
    if word in FB:
        return "FB"
    if word in LR:
        return "LR"
    return None


def dim_cn(d: str | None) -> str:
    return {"FB": "前后", "LR": "左右"}.get(d or "", "?")


def combine(fb_word: str | None, lr_word: str | None) -> str | None:
    """『前方』+『左方』→『左前方』"""
    if not fb_word or not lr_word:
        return None
    return f"{lr_word[0]}{fb_word[0]}方"


def norm_text(s: str) -> str:
    return s.replace("\u3000", " ").replace("\u00a0", " ").strip()


# ---------------------------------------------------------------- 读取


def read_paragraphs(path: Path) -> tuple[list[str], list[str]]:
    """返回 (段落文本, 段落标签)。标签优先用原文的 [n]，否则用序号。"""
    suffix = path.suffix.lower()
    texts: list[str] = []
    labels: list[str] = []

    if suffix == ".docx":
        try:
            import docx  # type: ignore
        except ImportError:
            raise SystemExit(
                "需要 python-docx 才能读 .docx。请先安装，或另存为 .txt 后重试。\n"
                "  pip install python-docx"
            )
        d = docx.Document(str(path))
        for i, p in enumerate(d.paragraphs):
            t = norm_text(p.text)
            if t:
                texts.append(t)
                labels.append(f"段{i}")
        return texts, labels

    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise SystemExit(f"无法解码文件：{path}")

    for i, line in enumerate(text.splitlines()):
        raw_line = norm_text(line)
        if not raw_line:
            continue
        m = RE_PARA_PREFIX.match(raw_line)
        if m:
            texts.append(norm_text(RE_PARA_PREFIX.sub("", raw_line)))
            labels.append(f"段{m.group(1)}")
        else:
            texts.append(raw_line)
            labels.append(f"第{i + 1}行")
    return texts, labels


# ---------------------------------------------------------------- 结构化


class Seg:
    __slots__ = (
        "label", "case", "case_kind", "obj", "quadrant", "first",
        "axis", "cmp_axis", "op", "geo", "second", "final", "degenerate", "text",
    )

    def __init__(self, label: str, text: str):
        self.label = label
        self.text = text
        self.case: str | None = None       # 例：第一
        self.case_kind: str | None = None  # 实施例 / 情况
        self.obj: str | None = None
        self.quadrant: int | None = None
        self.first: str | None = None
        self.axis: str | None = None
        self.cmp_axis: str | None = None
        self.op: str | None = None
        self.geo: str | None = None
        self.second: str | None = None
        self.final: str | None = None
        self.degenerate: bool = False

    @property
    def key(self) -> str:
        return f"第{(self.case or '?')}实施例-{self.obj or '?'}"

    @property
    def short(self) -> str:
        return f"第{(self.case or '?')}·{self.obj or '?'}"


def parse_segments(texts: list[str], labels: list[str]) -> tuple[list[Seg], list[dict]]:
    segs: list[Seg] = []
    issues: list[dict] = []
    cur_case: str | None = None
    cur_kind: str | None = None

    for text, label in zip(texts, labels):
        m_case = RE_CASE.search(text)
        if m_case:
            cur_case, cur_kind = m_case.group(1), m_case.group(2)
            if cur_kind == "情况":
                issues.append({
                    "level": "ERROR", "where": label,
                    "msg": f"『第{cur_case}情况』应为『第{cur_case}实施例』（标题类称谓混用）",
                    "fix": "统一为『第X实施例』；此错还会导致实施例归属识别错位",
                })

        if not (RE_OBJ.search(text) and RE_DETERMINE.search(text)):
            continue

        s = Seg(label, text)
        s.case, s.case_kind = cur_case, cur_kind
        s.obj = RE_OBJ.search(text).group(1)  # type: ignore[union-attr]

        m_q = RE_QUAD.search(text)
        if m_q:
            s.quadrant = QUAD_MAP.get(m_q.group(1))

        dets = RE_DETERMINE.findall(text)
        if dets:
            s.first = dets[0][1]
            if len(dets) >= 2:
                s.second = dets[-1][1]

        m_a = RE_AXIS.search(text)
        if m_a:
            s.axis = m_a.group(1)
        for rx in RE_CMP:
            m_c = rx.search(text)
            if m_c:
                s.cmp_axis, s.op = m_c.group(1), m_c.group(2)
                break
        m_g = RE_GEO.search(text)
        if m_g:
            s.geo = f"{m_g.group(1)}{m_g.group(2) or ''}的{m_g.group(3)}方"
        m_f = RE_FINAL.search(text)
        if m_f:
            s.final = m_f.group(1).strip()
        s.degenerate = bool(RE_SAME_CELL.search(text))

        segs.append(s)
    return segs, issues


# ---------------------------------------------------------------- 一致性


def check_consistency(segs: list[Seg]) -> list[dict]:
    issues: list[dict] = []

    def add(level: str, s: Seg, msg: str, fix: str = "") -> None:
        issues.append({"level": level, "where": f"{s.label}（{s.short}）", "msg": msg, "fix": fix})

    for s in segs:
        if s.quadrant is None:
            add("ERROR", s, "未解析到目标单元格所在象限", "补『邻车X位于第N象限』")
        if s.final is None:
            add("ERROR", s, "未解析到合成方位", "补『由此，确定邻车X相对于自车的相对位置关系为……』")

        if s.obj in OBJ_CN and s.quadrant and OBJ_CN[s.obj] != s.quadrant:
            add("WARN", s,
                f"邻车{s.obj}位于第{QUAD_CN[s.quadrant]}象限，与图注约定"
                f"（{s.obj}↔第{QUAD_CN[OBJ_CN[s.obj]]}象限）不符",
                "确认图注与实施例是否同步改动")

        if s.degenerate:
            if s.second:
                add("WARN", s, "标注为同一单元格（退化）却又给出第二判定结论",
                    "退化时结论应为『既不偏左也不偏右』，不产生第二判定")
            if s.final and ("左" in s.final or "右" in s.final) and "正前" not in s.final:
                add("WARN", s, f"退化情形结论为『{s.final}』，通常应为『同一车道的正前方』",
                    "核对是否把退化分支写成了一般分支")
            continue

        if s.first and s.second:
            d1, d2 = dim_of(s.first), dim_of(s.second)
            if d1 == d2:
                add("ERROR", s,
                    f"两个判定都给出了{dim_cn(d1)}关系（{s.first} / {s.second}）",
                    "每个判定只补一个维度，另一维度应由另一判定给出")
            else:
                fb = s.first if d1 == "FB" else s.second
                lr = s.first if d1 == "LR" else s.second
                exp = combine(fb, lr)
                if exp and s.final and exp not in s.final:
                    add("ERROR", s,
                        f"合成方位不匹配：{s.first}+{s.second} 应为『{exp}』，文中为『{s.final}』",
                        f"改为『{exp}』，或检查两个判定是否写反")
        elif s.first and not s.second:
            has_fb = s.final and any(c in s.final for c in "前后")
            has_lr = s.final and any(c in s.final for c in "左右")
            if has_fb and has_lr:
                add("WARN", s,
                    f"只有一次『确定…位于自车的』表述（{s.first}），合成方位『{s.final}』"
                    "却同时含前后与左右",
                    "若第一判定已确定双方（轴向档），应显式写明；否则补另一维度的判定")

        if s.axis and s.cmp_axis and s.axis == s.cmp_axis:
            add("ERROR", s,
                f"『与目标单元格的{s.axis}坐标值相同』却比较{s.cmp_axis}坐标值，"
                "同轴相减恒为 0，无法判定",
                "同行比 X、同列比 Y，两者必须是不同轴")
    return issues


def coverage_matrix(segs: list[Seg]) -> tuple[list[str], dict[str, set[int]]]:
    """返回 (情形列表, {情形: 已覆盖象限集合})"""
    order: list[str] = []
    table: dict[str, set[int]] = {}
    for s in segs:
        c = s.case or "?"
        if c not in table:
            order.append(c)
            table[c] = set()
        if s.quadrant:
            table[c].add(s.quadrant)
    return order, table


def check_coverage(segs: list[Seg]) -> list[dict]:
    order, table = coverage_matrix(segs)
    issues: list[dict] = []
    for c in order:
        missing = [QUAD_CN[q] for q in (1, 2, 3, 4) if q not in table[c]]
        if missing:
            issues.append({
                "level": "WARN", "where": f"第{c}实施例",
                "msg": f"未覆盖第{'、'.join(missing)}象限",
                "fix": "补该象限段落，或用一句话交代『与第X象限对称，故省略说明』",
            })
    # 同一情形内段落数异常（正常 = 4）
    cnt: dict[str, int] = {}
    for s in segs:
        c = s.case or "?"
        cnt[c] = cnt.get(c, 0) + 1
    for c, n in cnt.items():
        if n not in (3, 4):
            issues.append({
                "level": "WARN", "where": f"第{c}实施例",
                "msg": f"段落数为 {n}，通常应为 4（或 3 + 一句对称说明）",
                "fix": "核对是否漏写某象限，或某段解析失败",
            })
    return issues


def check_table(segs: list[Seg], table_path: Path) -> list[dict]:
    """判定表 CSV 表头：case,quadrant,axis,op,result"""
    issues: list[dict] = []
    rows: dict[tuple, dict] = {}
    with table_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        need = {"case", "quadrant", "axis", "op", "result"}
        missing = need - set(reader.fieldnames or [])
        if missing:
            raise SystemExit(f"判定表缺少列：{', '.join(sorted(missing))}")
        for r in reader:
            key = (
                r["case"].strip(), int(r["quadrant"]),
                r["axis"].strip().upper(), r["op"].strip(),
            )
            rows[key] = r

    for s in segs:
        if not (s.case and s.quadrant and s.cmp_axis and s.op):
            continue
        key = (s.case, s.quadrant, s.cmp_axis, s.op)
        row = rows.get(key)
        if row is None:
            issues.append({
                "level": "WARN", "where": f"{s.label}（{s.short}）",
                "msg": f"判定表中无对应行：{key}",
                "fix": "判定表与实施例未同步，或该情形未建表",
            })
            continue
        want = row["result"].strip()
        if s.second and want and want != s.second:
            issues.append({
                "level": "ERROR", "where": f"{s.label}（{s.short}）",
                "msg": f"判定表结论『{want}』≠ 实施例结论『{s.second}』",
                "fix": "以几何真值为准，二者之一必错",
            })

    got = {(s.case, s.quadrant, s.cmp_axis, s.op) for s in segs}
    for key in rows:
        if key not in got:
            issues.append({
                "level": "WARN", "where": "（实施例缺失）",
                "msg": f"判定表有此行但实施例未覆盖：{key}",
                "fix": "补实施例，或注明按对称性省略",
            })
    return issues


# ---------------------------------------------------------------- 机械自检


def load_typo(path: Path | None) -> dict:
    if path is None:
        path = Path(__file__).resolve().parent.parent / "references" / "typo-table.json"
    if not path.exists():
        print(f"[提示] 未找到词表 {path}，跳过错别字检查", file=sys.stderr)
        return {"literal": [], "regex": [], "term_variants": []}
    return json.loads(path.read_text(encoding="utf-8"))


def check_mechanical(texts: list[str], labels: list[str], typo: dict, check_terms: bool) -> list[dict]:
    issues: list[dict] = []
    for text, label in zip(texts, labels):
        for rule in typo.get("literal", []):
            wrong, right = rule["wrong"], rule["right"]
            start = 0
            while True:
                pos = text.find(wrong, start)
                if pos < 0:
                    break
                issues.append({
                    "level": "ERROR" if rule.get("severity") == "error" else "WARN",
                    "where": label,
                    "msg": f"疑似『{wrong}』→『{right}』：…{text[max(0, pos - 12):pos + 14]}…",
                    "fix": rule.get("note", ""),
                })
                start = pos + len(wrong)

        for rule in typo.get("regex", []):
            for m in re.finditer(rule["pattern"], text):
                issues.append({
                    "level": "ERROR" if rule.get("severity") == "error" else "WARN",
                    "where": label,
                    "msg": f"命中『{rule['pattern']}』：…{text[max(0, m.start() - 10):m.end() + 10]}…",
                    "fix": rule.get("note", ""),
                })

        sents = [x for x in re.split(r"(?<=[。；])", text) if x.strip()]
        for a, b in zip(sents, sents[1:]):
            core = a.strip().rstrip("。；")
            if len(core) >= 6 and b.strip().startswith(core):
                issues.append({
                    "level": "ERROR", "where": label,
                    "msg": f"相邻重复句：『{core}』",
                    "fix": "复制段落时首句未删",
                })

    if check_terms:
        blob = "\n".join(texts)
        for grp in typo.get("term_variants", []):
            present = {v: blob.count(v) for v in grp["variants"] if blob.count(v) > 0}
            if len(present) >= 2:
                detail = "、".join(f"{k}×{v}" for k, v in sorted(present.items(), key=lambda kv: -kv[1]))
                issues.append({
                    "level": "ERROR" if grp.get("severity") == "error" else "WARN",
                    "where": "全文",
                    "msg": f"术语变体混用（{grp['name']}）：{detail}",
                    "fix": grp.get("note", "统一为口径定义表中选定的那一种"),
                })
    return issues


# ---------------------------------------------------------------- 报告


def build_report(path: Path, segs: list[Seg], issues: list[dict]) -> str:
    out: list[str] = [f"文件：{path}", f"实施例段落：{len(segs)} 段"]
    order, table = coverage_matrix(segs)
    out.append(f"覆盖情形：{'、'.join('第' + c + '实施例' for c in order) if order else '（未识别）'}")

    out.append("\n====== 实施例结构 ======")
    head = ("情形", "邻车", "象限", "第一判定", "参考格", "比较", "第二判定", "合成方位")
    rows = [(
        f"第{(s.case or '?')}",
        s.obj or "-",
        QUAD_CN.get(s.quadrant or 0, "-"),
        s.first or "-",
        f"同{s.axis}" if s.axis else "-",
        f"{s.cmp_axis}{s.op or ''}" if s.cmp_axis else "-",
        s.second or ("退化" if s.degenerate else "-"),
        s.final or "-",
    ) for s in segs]
    w = [max(_disp(r[i]) for r in [head] + rows) for i in range(len(head))]

    def line(vals):
        return "  ".join(str(v) + " " * max(w[i] - _disp(v), 0) for i, v in enumerate(vals)).rstrip()

    out.append(line(head))
    out.append(line(["-" * x for x in w]))
    for r in rows:
        out.append(line(r))

    out.append("\n====== 覆盖矩阵 ======")
    if order:
        out.append("情形      " + "  ".join(f"第{QUAD_CN[q]}象限" for q in (1, 2, 3, 4)))
        for c in order:
            cells = ["  ●   " if q in table[c] else "  —   " for q in (1, 2, 3, 4)]
            out.append(f"第{c}实施例   " + "  ".join(cells))

    errors = [i for i in issues if i["level"] == "ERROR"]
    warns = [i for i in issues if i["level"] == "WARN"]
    out.append("\n====== 检查结果 ======")
    if not issues:
        out.append("✅ 未发现问题")
    for it in errors:
        out.append(f"[ERROR] {it['where']}  {it['msg']}")
        if it["fix"]:
            out.append(f"        ↳ {it['fix']}")
    for it in warns:
        out.append(f"[WARN ] {it['where']}  {it['msg']}")
        if it["fix"]:
            out.append(f"        ↳ {it['fix']}")

    out.append("\n====== 摘要 ======")
    out.append(f"ERROR {len(errors)} 项 / WARN {len(warns)} 项")
    if errors:
        out.append("结论：存在必须修正的问题。")
    elif warns:
        out.append("结论：无硬伤，WARN 项需人工确认。")
    else:
        out.append("结论：通过。")
    return "\n".join(out)


def _disp(v) -> int:
    """按东亚宽字符计显示宽度，避免中英混排表格错位。"""
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in str(v))


# ---------------------------------------------------------------- 入口


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="枚举型实施例自检")
    ap.add_argument("doc", type=Path, help="说明书文件（.txt/.md/.docx）")
    ap.add_argument("--table", type=Path, default=None, help="判定表 CSV（case,quadrant,axis,op,result）")
    ap.add_argument("--typo", type=Path, default=None, help="错别字词表 JSON")
    ap.add_argument("--no-term", action="store_true", help="跳过术语变体检查")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    if not args.doc.exists():
        print(f"文件不存在：{args.doc}", file=sys.stderr)
        return 2

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    texts, labels = read_paragraphs(args.doc)
    segs, issues = parse_segments(texts, labels)
    issues += check_consistency(segs)
    issues += check_coverage(segs)
    if args.table:
        issues += check_table(segs, args.table)
    issues += check_mechanical(texts, labels, load_typo(args.typo), check_terms=not args.no_term)

    if args.json:
        print(json.dumps({
            "file": str(args.doc),
            "segments": [{
                "label": s.label, "case": s.case, "obj": s.obj, "quadrant": s.quadrant,
                "first": s.first, "axis": s.axis, "cmp_axis": s.cmp_axis, "op": s.op,
                "second": s.second, "final": s.final, "degenerate": s.degenerate,
            } for s in segs],
            "issues": issues,
            "summary": {
                "errors": sum(1 for i in issues if i["level"] == "ERROR"),
                "warns": sum(1 for i in issues if i["level"] == "WARN"),
            },
        }, ensure_ascii=False, indent=2))
    else:
        print(build_report(args.doc, segs, issues))

    return 1 if any(i["level"] == "ERROR" for i in issues) else 0


if __name__ == "__main__":
    sys.exit(main())

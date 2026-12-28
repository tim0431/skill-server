#!/usr/bin/env python3
"""
check_antecedent.py — 「所述X」引用基础检查（引用链四步核查法·半机械化）(v3.2.17)

把 SKILL.md 3b 节「引用链四步核查法」中**纯字面搜索**的部分抽成确定性脚本，
产出「字面都找不到引用基础」的候选（高置信缺失），交 A 核实后升级。

关键设计（高召回、抗误报）：
- **X 精确切分**——「所述」后先粗提到标点前，再切到连词（与/和/及/或/而/且/以及）
  与高频谓语动词（对置/连接/配置/安装/固定/包含/具有/摆动/施力/交叉/构成/隔着/
  分离/位于/通过 等）之前，得到名词短语 X。例：「所述磁铁对置的方式…」→「磁铁」。
- **短词精确匹配 / 长词前缀递减**——core≤3 字的短词直接精确匹配（「磁铁」命中前文
  「多个磁铁」）；core>3 字的长词从长到短前缀递减、最短 3 字（「驱动电源」递减到
  「驱动电」仍不命中「驱动机构」，避免 2 字「驱动」误配）。
- **引用节点并集**（非路径穷举）——多项引用（「2～5中任一项」）会路径组合爆炸，
  但初筛只需判断「X 在所有引用节点（含间接）的并集里是否存在」：并集都找不到
  → 任何路径必缺失（高置信）；并集找到但特定路径缺失的细节，留给 A 的路径级判定。
- 排除「所述的」（= に記載の，非「所述X」）。

用法：
  python3 check_antecedent.py --trans 译文_claims.txt --scope claim -o _antecedent.csv
"""

import argparse
import csv
import re
import sys
from collections import Counter
from pathlib import Path
import claim_mark  # 权项标记的唯一实现（与 runner.py 共用）


# 「所述」后的粗提取（到下一个「所述」或标点前），排除「所述的」
_SAID_RE = re.compile(
    r"所述(?!的)([\u4e00-\u9fa5]{1,40}?)(?=所述|[、，。；：（）「」《》\s]|$)")

# 统一切分词（结构助词 + 连词 + 介词 + 无名词义的纯动词），按长度降序（长词优先）
# ⚠️ 排除「支承/支撑/固定/连接/安装/配置/设置/构成/输出/输入」——这些词兼具
# 名词修饰义（「支承部件」「固定部」「连接部」），放进切分表会误切名词短语。
# 该等谓语动词不作切分，靠 prefix_hit 的前缀递减兜底（X 稍长，长前缀搜不到、
# 短前缀命中名词）。
_SEPS = ("配置为", "构成为", "以及", "对置", "交叉", "施力", "隔着", "分离",
         "摆动", "供电", "绕着", "垂直", "平行", "正交", "弯曲", "倾斜",
         "相互", "相对", "分别", "各自", "设置", "设有", "设为", "位于",
         "可观察到", "具备", "收容", "承载", "就坐于", "包含", "具有", "显示", "通过", "形成", "与", "和", "及", "或", "而", "且",
         "向", "朝", "沿", "绕", "对", "在", "由", "经", "被", "从",
         "靠", "是", "为", "的")

# 方位词后缀（「基板上」「第二平面中」的方位助词，去后缀得名词本体；
# 不列「侧」——「第一侧/内侧」里的「侧」是术语一部分）
_SUFFIXES = ("之间", "之上", "之下", "上", "下", "中", "内", "外", "处",
             "时", "后", "前")

# 指示词前缀（去前缀）。⚠️ 不剥「第一/第二」序号——序号是编号术语的一部分
# （「第一线」≠「线」，剥掉会误配「形状记忆合金线」的子串）
_PREFIX_RE = re.compile(r"^(?:该|前述|上述|各|多个)(?=[\u4e00-\u9fa5])")


def split_claims(text: str) -> dict:
    """按权利要求起始行切分，返回 {权项号: 权项正文}。

    标记识别统一走 scripts/claim_mark.py——runner 与各脚本共用一份口径。
    原先每个脚本各写一份正则且互不一致，实测 runner 侧只认【权利要求N】，
    中文译稿（主流写法「1、」）被切成 0 项，脚本按权项号产出的候选在报告里
    找不到对应权项文本，AI 只能判「未提供译文」。
    """
    return claim_mark.split_claims(text)


def parse_refs(text: str) -> list:
    """解析一个权项引用的权项号列表。支持：
    「权利要求2」→ [2]；「权利要求2或3」「2或者3」「2、3」→ [2,3]；
    「权利要求2～5中任一项」「2至5中任一项」「2-5中任一项」→ [2,3,4,5]。"""
    refs = set()
    for m in re.finditer(r"权利要求\s*(\d+)\s*[～~至\-—]\s*(\d+)\s*中?任一项", text):
        a, b = int(m.group(1)), int(m.group(2))
        refs.update(range(a, b + 1))
    for m in re.finditer(r"权利要求\s*(\d+)(?:\s*(?:或|或者|、|，)\s*(\d+))*", text):
        for g in m.groups():
            if g:
                refs.add(int(g))
    return sorted(refs)


def collect_refs(no: int, refs: dict, memo: dict, visiting: set | None = None) -> set:
    """递归收集权 no 引用的所有节点（含间接引用），带环检测防自引用/互引用 RecursionError。"""
    if no in memo:
        return memo[no]
    vis = set() if visiting is None else visiting
    if no in vis:
        return set()
    vis.add(no)
    result = set()
    for p in refs.get(no, []):
        if p == no or p in vis:
            continue
        result.add(p)
        result |= collect_refs(p, refs, memo, vis)
    vis.discard(no)
    if visiting is None:
        memo[no] = result
    return result


def strip_prefix(x: str) -> str:
    m = _PREFIX_RE.match(x)
    return x[m.end():] if m else x


def strip_suffix(x: str) -> str:
    """去掉末尾方位词（「基板上」→「基板」），保留术语本体。"""
    while True:
        for suf in _SUFFIXES:
            if x.endswith(suf) and len(x) > len(suf):
                x = x[:-len(suf)]
                break
        else:
            return x


def core_of(x: str) -> str:
    """去指示词前缀 + 去方位词后缀，得到核心术语。"""
    return strip_suffix(strip_prefix(x))


def trim_x(raw: str) -> str:
    """粗提取后切到最近的切分词（连词/介词/谓语动词）前，得到名词短语 X。"""
    cut = len(raw)
    for sep in _SEPS:
        i = raw.find(sep)
        if 0 < i < cut:
            cut = i
    return raw[:cut]


def prefix_hit(x: str, domain: str, min_len: int = 3) -> bool:
    """判断 X 在 domain 里是否有字面引用基础。

    - core ≤ 3 字：短词直接精确匹配（「磁铁」命中「多个磁铁」，避免误报）。
    - core > 3 字：长词前缀递减到 min_len（「驱动电源」→「驱动电」，
      不降到 2 字的「驱动」以避免误配「驱动机构」）。
    """
    core = core_of(x)
    if len(core) <= min_len:
        return (core in domain) or (x in domain)
    for L in range(len(x), min_len - 1, -1):
        if x[:L] in domain:
            return True
    for L in range(len(core), min_len - 1, -1):
        if core[:L] in domain:
            return True
    return False


def main():
    parser = argparse.ArgumentParser(
        description="所述引用基础检查（引用链四步核查法·半机械化）(v3.2.17)")
    parser.add_argument("--trans", required=True, help="译文 claims txt")
    parser.add_argument("--scope", choices=["claim", "claims", "full"],
                        default="claim", help="claim=权利要求")
    parser.add_argument("-o", "--output", required=True, help="输出 CSV 路径")
    parser.add_argument('--pair', default='ja>zh',
                        help='语言对（ja>zh / en>zh / zh>de / en>de 等）；'
                             '不适用时本脚本明确跳过，不产出空表')
    args = parser.parse_args()
    if args.scope == "claims":
        args.scope = "claim"
    # v4.2.0：本脚本是「antecedent」，只在部分语言对下有意义。不适用时必须**明确拒跑**，
    # 不得产出空表——空表 + exit 0 会被读成「查过了，没问题」。
    try:
        import langpairs
        if 'antecedent' in langpairs.skipped(args.pair):
            _lbl = langpairs.PAIRS[langpairs.parse_pair(args.pair)]['label']
            print(f'[N/A] 「所述」引用基础检查 不适用于 {args.pair}（{_lbl}）——本项跳过，'
                  f'须在报告的「本对未做的检查」中声明', file=sys.stderr)
            sys.exit(0)
    except ImportError:
        # 脚本被当模块导入（sys.path 不含 scripts/）时 langpairs 可能不可见：
        # 按默认 ja>zh 继续，不得因为拿不到矩阵就崩
        pass
    except KeyError as e:
        print(f'错误：{e}', file=sys.stderr)
        sys.exit(2)

    trans_text = Path(args.trans).read_text(encoding="utf-8")
    claims = split_claims(trans_text)
    if not claims:
        print("❌ 未能从译文解析出任何权利要求单元")
        return 2

    refs = {no: parse_refs(text) for no, text in claims.items()}
    indep = [no for no, r in refs.items() if not r]
    memo = {}
    all_refs = {no: collect_refs(no, refs, memo) for no in claims}

    rows = []
    _path_seen = set()
    for no in sorted(claims):
        text = claims[no]
        for m in _SAID_RE.finditer(text):
            raw = m.group(1)
            x = trim_x(raw)
            if not x:
                continue
            before = text[:m.start()]
            domain = before
            for node in sorted(all_refs.get(no, [])):
                domain += "\n" + claims.get(node, "")
            if not prefix_hit(x, domain):
                core = core_of(x)
                rows.append({
                    "check_type": "antecedent",
                    "scope": args.scope,
                    "location": str(no),
                    "severity": "B",
                    "detail": (f"权{no}「所述{core}」在引用路径并集（含本权项前文）中"
                               f"字面找不到引用基础——若核实确无基础（含术语等价后），升级 A 级"),
                    "src_snippet": (f"权{no} 引用："
                                    f"{('，'.join(map(str, refs.get(no, [])))) if refs.get(no) else '（独立权利要求）'}"),
                    "trans_snippet": f"所述{x}",
                })
            elif len(refs.get(no) or []) >= 2 and (no, x) not in _path_seen:
                # v4.6.4 #3：多项从属——并集里有不等于每条路径都有。逐个直接引用项单独核，
                # 「所述Ｘ」只在部分被引项中定义时，引用到其余项即缺基础（234438 权20 实证）。
                _path_seen.add((no, x))
                miss = []
                for r in refs[no]:
                    if r not in claims:
                        continue
                    d = before + "\n" + claims[r]
                    for node in sorted(collect_refs(r, refs, memo)):
                        d += "\n" + claims.get(node, "")
                    if not prefix_hit(x, d):
                        miss.append(r)
                if miss:
                    rows.append({
                        "check_type": "antecedent_path",
                        "scope": args.scope,
                        "location": str(no),
                        "severity": "B",
                        "detail": (f"权{no}引用 {'、'.join(map(str, refs[no]))} 中任一项；「所述{core_of(x)}」在"
                                   f"引用权{'、权'.join(map(str, miss))} 的路径上找不到引用基础（引用基础随引用范围漂移）"),
                        "src_snippet": f"权{no} 引用：{'，'.join(map(str, refs[no]))}",
                        "trans_snippet": f"所述{x}",
                    })

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["check_type", "scope", "location", "severity",
                           "detail", "src_snippet", "trans_snippet"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"{'='*60}")
    print(f"  check_antecedent 完成（scope={args.scope}）")
    print(f"{'='*60}")
    print(f"  权项数: {len(claims)} | 独立权利要求: {indep}")
    by_no = Counter(r["location"] for r in rows)
    for no, n in sorted(by_no.items(), key=lambda t: int(t[0])):
        print(f"  ⚠️  权{no}: {n} 处字面引用基础存疑")
    if not rows:
        print(f"  ✅ 未发现字面引用基础缺失候选")
    print(f"[INFO] 输出已保存: {out_path}")
    print(f"[INFO] 所有条目为 severity=B 候选，须 A 核实（术语等价/句内回指后仍无基础 → 升级 A 级）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""
detect_jp_chars.py — 日文汉字残留确定性检测 (v3.2.17)

用封闭的「日文新字体 → 中文简体」字形映射表机械扫描中文译文，
凡译文中出现日文专用字形即输出候选问题（severity=B，待 A2 核实）。

背景：v3.2.4 的「日文汉字残留专项检查」此前依赖 A1/A2 肉眼逐字扫读，
六脚本预扫描零命中（203414-TAI 案实证：权6「干渉」「像素値」两处残留，
靠 A1/A2 双路肉眼检出）。本脚本用确定性字形匹配补上这一缺口，
使 A1 不再承担「逐字扫读日文字形」的机械义务，只保留「逐句对照语义」的本职。

设计要点：
- 日文新字体与中文简体是**不同的 Unicode 码位**（如 渉 U+6E09 ≠ 涉 U+6D89），
  故精确字符匹配即可靠命中，无误报风险。
- 中日同形字（当/断/装/号/医/院/数/量/反/射/保/持/内/点/品/台/万/令/礼/湾 等）
  **不在映射表中**，天然排除。
- 输出为 severity=B 候选，与 deterministic_checks 同口径，交 A2 逐条核实。

用法：
  python3 detect_jp_chars.py \
      --trans workspace/{案号}/译文_claims.txt \
      --scope claim -o workspace/{案号}/_jp_chars.csv
"""

import textnorm
import argparse
import csv
import re
import sys
from collections import Counter
from pathlib import Path
import claim_mark  # 权项标记的唯一实现（与 runner.py 共用）
import para_mark  # 段号标记的唯一实现（与 runner.py 共用）

_FW_DIGITS = textnorm.FW_DIGITS


# 日文专用字形 → 中文简体（None = 日文独有，无对应中文，建议删/改）
JP2CN = {
    # —— SKILL.md v3.2.4 高频清单（29 个，经 203414-TAI 案验证）——
    '渉': '涉', '値': '值', '実': '实', '験': '验', '圧': '压',
    '団': '团', '対': '对', '発': '发', '関': '关', '経': '经',
    '価': '价', '単': '单', '変': '变', '転': '转', '帰': '归',
    '応': '应', '適': '适', '説': '说', '権': '权', '訳': '译',
    '両': '两', '覚': '觉', '抜': '拔', '払': '拂', '撃': '击',
    '売': '卖', '読': '读', '塩': '盐', '齢': '龄', '込': None,
    # —— 专利文献高频补充（日文新字体 → 中文简体）——
    '図': '图', '検': '检', '視': '视', '続': '续', '個': '个',
    '気': '气', '製': '制', '鉄': '铁', '伝': '传', '報': '报',
    '約': '约', '様': '样', '類': '类', '緑': '绿', '録': '录',
    '練': '练', '処': '处', '質': '质', '現': '现', '記': '记',
    '設': '设', '構': '构', '駆': '驱', '動': '动', '揺': '摇',
    '側': '侧', '線': '线', '軸': '轴', '機': '机', '際': '际',
    '帯': '带', '層': '层', '囲': '围', '円': '圆', '済': '济',
    '測': '测', '導': '导', '電': '电', '満': '满', '複': '复',
    '雑': '杂', '補': '补', '傷': '伤', '働': None,   # v4.2.6 删除重复键「圧」（已在第 40 行）
}

# 注：此处无需去重——字典字面量的重复键由后写者覆盖（v4.2.6 已修一处重复的「圧」）
JP2CN = dict(JP2CN)


def split_claims(text: str) -> dict:
    """按权利要求起始行切分，返回 {权项号: 权项正文}。

    标记识别统一走 scripts/claim_mark.py——runner 与各脚本共用一份口径。
    原先每个脚本各写一份正则且互不一致，实测 runner 侧只认【权利要求N】，
    中文译稿（主流写法「1、」）被切成 0 项，脚本按权项号产出的候选在报告里
    找不到对应权项文本，AI 只能判「未提供译文」。
    """
    return claim_mark.split_claims(text)


def split_paragraphs(text: str) -> dict:
    """按段号切段，返回 {段号: 段正文}。统一走 scripts/para_mark.py。

    原先本文件自带一份「无段号则按空行分块 1..N」的**静默回退**——实测它把
    184 段并成 15 块，产出与对侧完全不对齐的假数据却全流程绿灯。现统一到
    唯一实现（para_mark），段号口径与 runner / 其它脚本天然一致。
    """
    return para_mark.as_dict(para_mark.parse(text, autonumber=True), body=True)



def context_of(text: str, idx: int, radius: int = 12) -> str:
    """取命中字符前后各 radius 字作为上下文。"""
    start = max(0, idx - radius)
    end = min(len(text), idx + radius + 1)
    return text[start:end].replace("\n", " ")


# 显式日文注释（如「（日文：バンバン位相検出回路）」）跳过，避免误报译者正常注音/原词说明
_JP_GLOSS_RE = re.compile(r"[（(]\s*(?:日文|日语|原文)\s*[:：][^）)]{0,80}[）)]")
# 正文日文平假名残留（不含间隔号「・」U+30FB、长音符「ー」U+30FC 与括号内片假名注音）
_HIRA_RE = re.compile(r"[\u3041-\u3096]+")


def scan(units: dict, scope: str) -> list:
    rows = []
    for no in sorted(units):
        body = units[no]
        ignored = [(m.start(), m.end()) for m in _JP_GLOSS_RE.finditer(body)]
        def _skip(pos: int) -> bool:
            return any(a <= pos < b for a, b in ignored)

        for idx, ch in enumerate(body):
            if ch in JP2CN and not _skip(idx):
                zh = JP2CN[ch]
                if zh is None:
                    detail = f"日文汉字残留: 「{ch}」为日文独有字（无对应中文），建议删改"
                else:
                    detail = f"日文汉字残留: 「{ch}」应作「{zh}」"
                rows.append({
                    "check_type": "jp_char_residual",
                    "scope": scope,
                    "location": no,
                    "severity": "B",
                    "detail": detail,
                    "src_snippet": "",
                    "trans_snippet": context_of(body, idx),
                })

        hira_hits = [m for m in _HIRA_RE.finditer(body) if not _skip(m.start())]
        if hira_hits:
            uniq = list(dict.fromkeys(m.group(0) for m in hira_hits))
            rows.append({
                "check_type": "jp_kana_residual",
                "scope": scope,
                "location": no,
                "severity": "B",
                "detail": f"日文平假名残留: 「{'」「'.join(uniq[:5])}」（中文译文中不应残留日文假名）",
                "src_snippet": "",
                "trans_snippet": context_of(body, hira_hits[0].start()),
            })
    return rows


def main():
    parser = argparse.ArgumentParser(
        description="日文汉字残留确定性检测 (v3.2.17)")
    parser.add_argument("--trans", required=True, help="译文 txt")
    parser.add_argument("--scope", choices=['spec', 'claim', 'claims', 'full'], type=lambda s: ('claims' if s == 'claim' else s),
                        default="spec", help="spec=说明书, claim=权利要求")
    parser.add_argument("-o", "--output", required=True, help="输出 CSV 路径")
    parser.add_argument('--pair', default='ja>zh',
                        help='语言对（ja>zh / en>zh / zh>de / en>de 等）；'
                             '不适用时本脚本明确跳过，不产出空表')
    args = parser.parse_args()
    # v4.2.0：本脚本是「jp_chars」，只在部分语言对下有意义。不适用时必须**明确拒跑**，
    # 不得产出空表——空表 + exit 0 会被读成「查过了，没问题」。
    try:
        import langpairs
        if 'jp_chars' in langpairs.skipped(args.pair):
            _lbl = langpairs.PAIRS[langpairs.parse_pair(args.pair)]['label']
            print(f'[N/A] 日文汉字残留检测 不适用于 {args.pair}（{_lbl}）——本项跳过，'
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
    if args.scope == "claims":
        units = split_claims(trans_text)
    else:
        units = split_paragraphs(trans_text)

    # v4.2.7：一个字都没扫时不得报「未发现残留」——0 单元不是「查过且没问题」。
    if not units:
        print(f'[ERROR] {args.trans} 未解析出任何段落（段号/权项标记缺失？），'
              f'不得报告「未发现日文汉字残留」', file=sys.stderr)
        return 2
    rows = scan(units, args.scope)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["check_type", "scope", "location", "severity",
                           "detail", "src_snippet", "trans_snippet"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"{'='*60}")
    print(f"  detect_jp_chars 完成（scope={args.scope}）")
    print(f"{'='*60}")
    print(f"  译文单元数: {len(units)}")
    by_char = Counter(r["detail"].split('「')[1].split('」')[0] for r in rows if '「' in r.get("detail", ""))
    for ch, n in by_char.items():
        print(f"  ⚠️  「{ch}」: {n} 处")
    if not rows:
        print(f"  ✅ 未发现日文汉字残留")
    print(f"[INFO] 输出已保存: {out_path}")
    print(f"[INFO] 所有条目为 severity=B 候选，须 A2 逐条核实后才能升级为 issue")
    return 0


if __name__ == "__main__":
    sys.exit(main())
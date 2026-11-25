#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中日同族专利「段落号映射」工具。

用途：中日同族专利的说明书是翻译关系，但段落号通常不对应（段落切分方式不同，
如中文 265 段 vs 日文 138 段）。本脚本通过「跨语言稳定锚点 + 序列对齐」建立
段落号映射表，供翻译意见陈述时把段落号从一种语言转换成另一种语言。

原理：
  1. 解析中/日说明书，按「行首段落号」切分为 {段号: 文本}（行首限定，
     避免把正文里的交叉引用如「如[0005]所述」误当作新段落）
  2. 每段提取「跨语言稳定锚点」：数字（含小数/单位）、英文大写缩写、专利文献号、
     附图编号（图N/図N/FIG.N）——这些在翻译中保持不变
  3. 用 Needleman-Wunsch 全局序列对齐（锚点相似度打分 + 段落顺序单调约束），
     得到 CN 段号 ↔ JP 段号 的对应（支持 1:1 / 1:N / N:1）
  4. 输出映射表 + 每对的锚点证据 + 置信度

置信度判定（收紧，避免「单数字就 high」）：
  - 相似度用 Jaccard 系数（|A∩B| / |A∪B|）
  - 判为 high 需同时满足：共享的不同锚点数 >= 2 且 Jaccard >= 0.3
  - 其余一律 low

重要：本脚本的映射全部是「候选（candidate）」，不是结论。每条记录都带
requires_semantic_review=true，最终段落号转换必须由执行翻译的 AI 回到中/日原文
做语义核对（尤其是 low 项与未映射段落）。脚本无法替代跨语言语义理解。

用法：
  python3 map_paragraphs.py <中文说明书.md> <日文说明书.md> --outdir <输出目录>

输出：
  paragraph_map.md   — 人类可读对照表（CN段号 ↔ JP段号 + 证据 + 置信度 + 未映射段落）
  paragraph_map.json — 结构化映射（含双方段落文本片段，供 AI 复核）

依赖：仅 Python 标准库。
"""

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

# 段落号正则：中文半角 [NNNN]，日文全角【NNNN】
# 必须出现在行首（允许行首空白），避免正文交叉引用被误判为新段落
CN_PARA_RE = re.compile(r'^[ \t]*\[(\d{4})\]', re.M)
JP_PARA_RE = re.compile(r'^[ \t]*【(\d{4})】', re.M)

# 置信度门槛
MIN_SHARED_ANCHORS = 2
JACCARD_HIGH = 0.3


def parse_paragraphs(text, para_re):
    """把说明书全文按行首段落号切分为 [(段号, 文本)]，保序返回。"""
    parts = para_re.split(text)
    result = []
    # parts[0] 为第一个段号前的内容；其后 [段号, 内容, 段号, 内容, ...]
    for i in range(1, len(parts) - 1, 2):
        num = parts[i]
        content = parts[i + 1]
        content = re.sub(r'\s+', ' ', content).strip()
        if content:
            result.append((num, content))
    return result


def anchor_signature(text):
    """提取跨语言稳定锚点（数字、英文缩写、专利号、附图编号），返回 set"""
    # 全角→半角归一化：日文全角数字(０-９)/字母(Ａ-Ｚ)/括号等转半角，
    # 否则「特開２００５－０６４７２７号」与中文「特开2005-064727号」的数字无法匹配
    text = unicodedata.normalize('NFKC', text)
    sig = set()
    # 数字（含小数，如 15、0.5、2022）
    for m in re.findall(r'\d+(?:\.\d+)?', text):
        sig.add(('N', m))
    # 英文大写缩写（≥2 个连续大写字母，如 HMD、AR、RGB、LD）
    for m in re.findall(r'\b[A-Z]{2,}\b', text):
        sig.add(('W', m))
    # 专利/文献号（国别码+年+序列号，如 US2019-0372306A1、JP2022-101223A）
    for m in re.findall(r'[A-Z]{2}\d{4}[-–]?\d{5,}[A-Z]\d?', text):
        sig.add(('P', m))
    # 附图编号（图1/図1/FIG.1/FIG 1，含子图 A/B）
    for m in re.findall(r'(?:图|図|FIG\.?|Fig\.?)\s*(\d+[A-Z]?)', text, re.I):
        sig.add(('F', m))
    return sig


def similarity(a, b):
    """锚点集合 Jaccard 相似度 = |A∩B| / |A∪B|，无锚点时返回 0"""
    if not a or not b:
        return 0.0
    union = len(a | b)
    if union == 0:
        return 0.0
    return len(a & b) / union


def align(cn_paras, jp_paras, gap_penalty=0.05):
    """
    Needleman-Wunsch 全局序列对齐。
    cn_paras / jp_paras: [(段号, 文本), ...]
    返回对齐路径 [(cn_idx, jp_idx)]，其中 -1 表示该侧跳过（gap）。
    """
    n, m = len(cn_paras), len(jp_paras)
    cn_sig = [anchor_signature(t) for _, t in cn_paras]
    jp_sig = [anchor_signature(t) for _, t in jp_paras]

    # dp[i][j] = 对齐 cn 前 i 段、jp 前 j 段的最佳得分
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    # 回溯方向：0=对角(match), 1=上(cn gap), 2=左(jp gap)
    bt = [[0] * (m + 1) for _ in range(n + 1)]

    for i in range(1, n + 1):
        dp[i][0] = -gap_penalty * i
        bt[i][0] = 1
    for j in range(1, m + 1):
        dp[0][j] = -gap_penalty * j
        bt[0][j] = 2

    for i in range(1, n + 1):
        for j in range(1, m + 1):
            # 零相似度的配对不得优于跳过：否则「无任何证据的两段」也会被强行配对，
            # unmapped_jp 被清空，位置错位的对应被当作映射表交付。
            sim = similarity(cn_sig[i - 1], jp_sig[j - 1])
            match = dp[i - 1][j - 1] + sim if sim > 0 else float('-inf')
            up = dp[i - 1][j] - gap_penalty
            left = dp[i][j - 1] - gap_penalty
            best = max(match, up, left)
            dp[i][j] = best
            if best == match:
                bt[i][j] = 0
            elif best == up:
                bt[i][j] = 1
            else:
                bt[i][j] = 2

    # 回溯
    path = []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and bt[i][j] == 0:
            path.append((i - 1, j - 1))
            i -= 1
            j -= 1
        elif i > 0 and bt[i][j] == 1:
            path.append((i - 1, -1))
            i -= 1
        else:
            path.append((-1, j - 1))
            j -= 1
    path.reverse()
    return path


def build_map(cn_paras, jp_paras, path):
    """根据对齐路径，构建 CN→JP 与 JP→CN 双向映射，附证据与置信度"""
    cn_to_jp = {}
    jp_to_cn = {}
    records = []

    for ci, ji in path:
        if ci >= 0 and ji >= 0:
            cn_num, cn_text = cn_paras[ci]
            jp_num, jp_text = jp_paras[ji]
            a = anchor_signature(cn_text)
            b = anchor_signature(jp_text)
            sim = similarity(a, b)
            shared = a & b
            # 单数字不再判 high：需 >=2 个不同共享锚点且 Jaccard 达阈值
            confidence = (
                "high"
                if (len(shared) >= MIN_SHARED_ANCHORS and sim >= JACCARD_HIGH)
                else "low"
            )
            cn_to_jp.setdefault(cn_num, []).append(jp_num)
            jp_to_cn.setdefault(jp_num, []).append(cn_num)
            records.append({
                "cn": cn_num, "jp": jp_num,
                "confidence": confidence,
                # 全部条目都只是候选，必须回原文做语义复核
                "requires_semantic_review": True,
                "anchor_similarity": round(sim, 3),
                "shared_anchor_count": len(shared),
                "shared_anchors": sorted([f"{k}:{v}" for k, v in shared])[:12],
                "cn_text": cn_text[:80],
                "jp_text": jp_text[:80],
            })

    # 未映射段落：对齐中被 gap 跳过的段落，翻译时遇到这些段号须回原文语义匹配
    all_cn = {num for num, _ in cn_paras}
    all_jp = {num for num, _ in jp_paras}
    unmapped_cn = sorted(all_cn - set(cn_to_jp.keys()))
    unmapped_jp = sorted(all_jp - set(jp_to_cn.keys()))

    return cn_to_jp, jp_to_cn, records, unmapped_cn, unmapped_jp


def _join_numbers(numbers, open_bracket, close_bracket):
    if not numbers:
        return "无"
    return "、".join(f"{open_bracket}{n}{close_bracket}" for n in numbers)


def to_markdown(records, cn_total, jp_total, unmapped_cn, unmapped_jp):
    high_cnt = sum(1 for r in records if r["confidence"] == "high")
    low_cnt = len(records) - high_cnt
    lines = [
        "# 中日同族段落号映射表（候选参考）",
        "",
        f"- 中文说明书段落数：{cn_total}",
        f"- 日文说明书段落数：{jp_total}",
        f"- 映射对数：{len(records)}（高 {high_cnt}、低 {low_cnt}）",
        f"- 未映射：中文 {len(unmapped_cn)} 段、日文 {len(unmapped_jp)} 段",
        "",
        "> 注意：本表由「跨语言锚点 + 序列对齐」自动生成，全部条目均为**候选**",
        "> （requires_semantic_review=true），不是最终结论。",
        "> 翻译意见陈述转换段落号时，**必须回到中/日原文做语义核对**，",
        "> 尤其 confidence=low 的项（纯文字段落、无稳定锚点）与下方未映射段落。",
        "> high 仅表示锚点证据较强（≥2 个共享锚点且 Jaccard 达阈值），仍须语义复核。",
        "",
        "| 中文段号 | 日文段号 | 置信度 | 锚点相似度(Jaccard) | 共享锚点数 | 中文文本（前80字） | 日文文本（前80字） |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in records:
        conf = "高(候选)" if r["confidence"] == "high" else "低(候选,需核对)"
        cn = f'[{r["cn"]}]'.replace("|", "\\|")
        jp = f'【{r["jp"]}】'.replace("|", "\\|")
        cn_t = r["cn_text"].replace("|", "\\|").replace("\n", " ")
        jp_t = r["jp_text"].replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {cn} | {jp} | {conf} | {r['anchor_similarity']} | "
            f"{r['shared_anchor_count']} | {cn_t} | {jp_t} |"
        )

    lines += [
        "",
        "## 未映射段落",
        "",
        "以下段落在序列对齐中被跳过，没有可用的锚点对应关系。",
        "转换这些段号时必须回原文做语义匹配，不得按序号等差推算。",
        "",
        f"- 中文未映射（{len(unmapped_cn)} 段）："
        + _join_numbers(unmapped_cn, "[", "]"),
        f"- 日文未映射（{len(unmapped_jp)} 段）："
        + _join_numbers(unmapped_jp, "【", "】"),
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="中日同族专利段落号映射工具")
    parser.add_argument("cn_md", help="中文说明书 Markdown 文件路径")
    parser.add_argument("jp_md", help="日文说明书 Markdown 文件路径")
    parser.add_argument("--outdir", default="", help="输出目录（默认：中文 md 所在目录）")
    args = parser.parse_args(argv)

    cn_path = Path(args.cn_md)
    jp_path = Path(args.jp_md)
    if not cn_path.exists() or not jp_path.exists():
        print("错误：输入文件不存在", file=sys.stderr)
        return 1

    outdir = Path(args.outdir) if args.outdir else cn_path.parent
    inputs = {cn_path.resolve(), jp_path.resolve()}
    if any((outdir / n).resolve() in inputs for n in ("paragraph_map.md", "paragraph_map.json")):
        print("错误：输出路径与输入冲突，拒绝覆盖原文", file=sys.stderr)
        return 1
    outdir.mkdir(parents=True, exist_ok=True)

    cn_text = cn_path.read_text(encoding="utf-8")
    jp_text = jp_path.read_text(encoding="utf-8")

    cn_paras = parse_paragraphs(cn_text, CN_PARA_RE)
    jp_paras = parse_paragraphs(jp_text, JP_PARA_RE)

    if not cn_paras or not jp_paras:
        print("错误：未能解析出段落（段落号须位于行首，格式 [0001] / 【0001】）",
              file=sys.stderr)
        return 1

    path = align(cn_paras, jp_paras)
    cn_to_jp, jp_to_cn, records, unmapped_cn, unmapped_jp = build_map(cn_paras, jp_paras, path)

    md_out = outdir / "paragraph_map.md"
    md_out.write_text(
        to_markdown(records, len(cn_paras), len(jp_paras), unmapped_cn, unmapped_jp),
        encoding="utf-8",
    )

    json_out = outdir / "paragraph_map.json"
    json_out.write_text(json.dumps({
        "cn_total": len(cn_paras),
        "jp_total": len(jp_paras),
        "requires_semantic_review": True,
        "confidence_note": "所有映射均为候选（candidate），必须回中/日原文做语义核对",
        "min_shared_anchors": MIN_SHARED_ANCHORS,
        "jaccard_high_threshold": JACCARD_HIGH,
        "cn_to_jp": cn_to_jp,
        "jp_to_cn": jp_to_cn,
        "unmapped_cn": unmapped_cn,
        "unmapped_jp": unmapped_jp,
        "records": records,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    high_cnt = sum(1 for r in records if r["confidence"] == "high")
    low_cnt = len(records) - high_cnt
    print(f"映射完成：{len(records)} 对（高(候选) {high_cnt}，低(候选) {low_cnt}）")
    print(f"   中文 {len(cn_paras)} 段 ↔ 日文 {len(jp_paras)} 段")
    print(f"   未映射：中文 {len(unmapped_cn)} 段、日文 {len(unmapped_jp)} 段（翻译时须回原文语义匹配）")
    print(f"   已保存：{md_out.name}、{json_out.name}")
    print("   注意：所有映射均为候选，须回中/日原文做语义核对。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

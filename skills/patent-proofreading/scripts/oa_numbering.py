#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OA 段落号自动编号器（OA 翻译校对模式预处理，v3.0.0 新增）

背景：
  OA 通知书（中文原文）及其日文/英文译文都没有【00XX】段落号，
  而下游 pre_scan.py / risk_segment_selector.py / count_term_occurrence.py
  / generate_briefing.py 的 spec 路径全部依赖【段落号】分割，
  直接输入会退化为空输出（触发 F14/F15 降级，预扫描形同虚设）。

功能：
  对 OA 原文/译文纯文本自动分段并加【0001】式段落号前缀。
  - 按空行分段（连续非空行合为一段）；全文无空行时按行分段
  - 不改动段内任何内容（含 [0025] 半角引用段号、日文全角字符等均原样保留）
  - 原文/译文独立编号（不做强行对齐）

用法：
  python3 oa_numbering.py --src 原文_oa.txt --trans 译文_oa.txt \
      [-o workspace/{案号}/] [--suffix _numbered]

  # 输出：{outdir}/{src文件名去.txt}{suffix}.txt 与 {trans文件名去.txt}{suffix}.txt
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError
import argparse
import re
import sys
from pathlib import Path


def split_paragraphs(text: str) -> list[str]:
    """分段：优先按空行；全文无空行时按行。返回段落列表（已 strip）。"""
    if not text.strip():
        return []
    # 统一换行符
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # 按连续空行切块
    blocks = re.split(r"\n\s*\n", text)
    paras = [b.strip() for b in blocks if b.strip()]
    if len(paras) <= 1:
        # 无空行分隔：按行分段（过滤空行）
        paras = [ln.strip() for ln in text.split("\n") if ln.strip()]
    return paras


def number_paragraphs(paras: list[str], width: int = 4) -> str:
    """给段落列表加【0001】前缀，返回文本。"""
    lines = []
    for i, p in enumerate(paras, 1):
        tag = f"【{i:0{width}d}】"
        # 段内保留原换行（缩进原样），仅首行加段号
        lines.append(tag + p)
    return "\n\n".join(lines)


def process(path: Path, outdir: Path, suffix: str) -> Path:
    text = path.read_text(encoding="utf-8")
    # v4.2.0：本脚本只服务「无段号的 OA 通知书」。文件已带【0001】式段号时，
    # 按空行切块会把整篇切成几大块（实测 170 段的说明书被切成 5 段），
    # 后续段落号全错、下游按号取原文全部落空。故此处明确拒跑。
    existing = len(re.findall(r"[【\[]\s*\d{1,4}\s*[】\]]", text))
    if existing >= 10:
        print(f"[ERROR] {path.name} 已含 {existing} 个【段号】标记——"
              f"oa_numbering 只用于无段号的 OA 通知书；对已有段号的文件会切错段。"
              f"请直接使用原文件。", file=sys.stderr)
        sys.exit(2)
    paras = split_paragraphs(text)
    if not paras:
        print(f"[ERROR] {path.name} 内容为空", file=sys.stderr)
        sys.exit(1)
    out = outdir / f"{path.stem}{suffix}.txt"
    out.write_text(number_paragraphs(paras), encoding="utf-8")
    print(f"[OK] {path.name} → {out.name}（{len(paras)} 段）")
    return out


def main():
    ap = argparse.ArgumentParser(description="OA 文本自动加【段落号】")
    ap.add_argument("--src", required=True, help="OA 中文原文 txt")
    ap.add_argument("--trans", required=True, help="OA 译文（日文/英文）txt")
    ap.add_argument("-o", "--outdir", default=".", help="输出目录")
    ap.add_argument("--suffix", default="_numbered", help="输出文件名后缀")
    args = ap.parse_args()

    src = Path(args.src)
    trans = Path(args.trans)
    for p in (src, trans):
        if not p.is_file():
            print(f"[ERROR] 文件不存在: {p}", file=sys.stderr)
            sys.exit(1)

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    src_out = process(src, outdir, args.suffix)
    trans_out = process(trans, outdir, args.suffix)

    # 完整性校验：段数一致性与非空
    n_src = len(split_paragraphs(src_out.read_text(encoding="utf-8")))
    n_trans = len(split_paragraphs(trans_out.read_text(encoding="utf-8")))
    print(f"[STAT] 原文 {n_src} 段 / 译文 {n_trans} 段（独立编号，不强制对齐）")
    print("[NOTE] 原文/译文段数差异属正常（两种语言分段习惯不同），"
          "预扫描按各自段号独立运行")


if __name__ == "__main__":
    main()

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
    # 25c2：只统计行首段号标记，正文句中引用（如「明細書【００５９】」「[0014]」）不算本文段号
    existing = len(re.findall(r"(?m)^\s*[【\[]\s*[0-9０-９]{1,4}\s*[】\]]", text))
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



# ── v4.8.4：直接从 file*-parsed.json 规范抽取 OA 段落（禁止手写脚本乱粘行） ──
_OA_NEW_ITEM_RE = re.compile(
    r"^(?:"
    r"[A-Za-zＡ-Ｚ]\s*[：:]"                              # 检索报告 X：/Y：/A：/R：/P：/E：/T：/L：
    r"|[0-9０-９]{1,2}\s*[.．、）)]"                       # 1. / １． / 2、
    r"|[（(]\s*[0-9０-９一二三四五六七八九十]+\s*[）)]"     # （1） / (一)
    r"|[①-⑳]"                                             # ① ②
    r"|第[一二三四五六七八九十0-9０-９]+[项条页回次]"         # 第1项 / 第一回
    r"|(?:权利要求|請求項|对比文件|引用文献|引例|审查员|審査官|审查部门|審査部門|申请人|出願人|申请号|出願番号|发文|発送|发明名称|発明の名称|表格填写|記入時の注意|国家知识产权局|纸件申请|电子申请|相关文件|関連書類)"
    r"|20\d{2}\s*[年.\-/]"                                # 日期行
    r")"
)
_SENT_END_RE = re.compile(r"[。！？；：:!?；;．.）】)》」』\"”]$")


def extract_from_parsed(parsed_path: Path) -> list[str]:
    """从 file*-parsed.json 规范抽取 OA 段落：
    - Word(docx/doc)：严格保留原 Word 段落与单元格边界，绝不把无句号条目（如 X：/Y：/A：）粘成一段。
    - PDF：仅对明显的句中软折行合并，绝不跨越条目头（X：/Y：/A：/1./（1）/表头/日期）粘连。
    """
    import json
    doc = json.loads(parsed_path.read_text(encoding="utf-8"))
    fmt = str(doc.get("format") or "").lower()
    segs = doc.get("segments") or []
    if not segs:
        return split_paragraphs(str(doc.get("text") or ""))
    is_pdf = (fmt == "pdf") or any(
        isinstance(s, dict) and ":L" in str(s.get("locator") or "")
        for s in segs[:20]
    )
    if not is_pdf:
        # Word/DOCX/RTF：每个 segment 本身就是独立段落或表格单元格，直接保留
        out = []
        for s in segs:
            t = str(s.get("text") or "").strip() if isinstance(s, dict) else str(s).strip()
            if t:
                out.append(t)
        return out
    # PDF：保守合并仅限同一页内明显句中折行
    out = []
    prev_page = None
    for s in segs:
        if not isinstance(s, dict):
            continue
        t = str(s.get("text") or "").strip()
        if not t:
            continue
        loc = str(s.get("locator") or "")
        page = loc.split(":", 1)[0] if ":" in loc else ""
        is_table = loc.startswith("t")
        if (
            out
            and not is_table
            and page == prev_page
            and len(out[-1]) >= 18
            and not _SENT_END_RE.search(out[-1])
            and not _OA_NEW_ITEM_RE.match(t)
            and not _OA_NEW_ITEM_RE.match(out[-1][:4])
        ):
            joiner = (
                ""
                if (
                    re.search(r"[\u4e00-\u9fff\u3040-\u30ff]$", out[-1])
                    and re.match(r"^[\u4e00-\u9fff\u3040-\u30ff]", t)
                )
                else " "
            )
            out[-1] = out[-1] + joiner + t
        else:
            out.append(t)
        prev_page = page
    return out


def main():
    ap = argparse.ArgumentParser(description="OA 文本自动加【段落号】")
    ap.add_argument("--src", default=None, help="OA 中文原文 txt")
    ap.add_argument("--trans", default=None, help="OA 译文（日文/英文）txt")
    ap.add_argument("--src-parsed", default=None, help="OA 原文 file1-parsed.json（推荐，防乱粘行）")
    ap.add_argument("--trans-parsed", default=None, help="OA 译文 file2-parsed.json（推荐，保留 Word 原段落）")
    ap.add_argument("-o", "--outdir", default=".", help="输出目录")
    ap.add_argument("--suffix", default="_numbered", help="输出文件名后缀")
    args = ap.parse_args()

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    if args.src_parsed:
        sp = Path(args.src_parsed)
        if not sp.is_file():
            print(f"[ERROR] 文件不存在: {sp}", file=sys.stderr)
            sys.exit(1)
        src_paras = extract_from_parsed(sp)
        src = outdir / "原文_oa.txt"
        src.write_text("\n\n".join(src_paras), encoding="utf-8")
        print(f"[OK] {sp.name} → {src.name}（{len(src_paras)} 段）")
    else:
        if not args.src:
            print("[ERROR] 须传 --src 或 --src-parsed", file=sys.stderr)
            sys.exit(1)
        src = Path(args.src)
        if not src.is_file():
            print(f"[ERROR] 文件不存在: {src}", file=sys.stderr)
            sys.exit(1)

    if args.trans_parsed:
        tp = Path(args.trans_parsed)
        if not tp.is_file():
            print(f"[ERROR] 文件不存在: {tp}", file=sys.stderr)
            sys.exit(1)
        trans_paras = extract_from_parsed(tp)
        trans = outdir / "译文_oa.txt"
        trans.write_text("\n\n".join(trans_paras), encoding="utf-8")
        print(f"[OK] {tp.name} → {trans.name}（{len(trans_paras)} 段）")
    else:
        if not args.trans:
            print("[ERROR] 须传 --trans 或 --trans-parsed", file=sys.stderr)
            sys.exit(1)
        trans = Path(args.trans)
        if not trans.is_file():
            print(f"[ERROR] 文件不存在: {trans}", file=sys.stderr)
            sys.exit(1)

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

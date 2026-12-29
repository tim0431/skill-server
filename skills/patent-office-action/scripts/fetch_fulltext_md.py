#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""调取本申请/对比文件的说明书+权利要求，转成完整 Markdown 落盘。

解决两个问题：
1. 说明书输出被截断——本脚本内部处理完整 JSON 后直接落盘，不受控制台截断影响。
2. 自动保存 md 到工作文件夹，下次可直接复用，无需重复调取。

用法：
  python3 fetch_fulltext_md.py <公开号> [--outdir <目录>]
  python3 fetch_fulltext_md.py <公开号> --ref <参考文件路径>
  python3 fetch_fulltext_md.py --apn <申请号> [--outdir <目录>]

输出（以公开号命名）：
  {公开号}_说明书.md
  {公开号}_权利要求.md

约束：
- API Key 优先从 PATSNAP_API_KEY 读取，为空时读取本skill根 config.json 的 api_key；不读取其他目录配置。
- 输出目录默认位于「当前工作目录/outputs/fulltext_<公开号>」；--ref 仅做存在性校验，
  不再把输出写到 --ref 所在目录（避免误写用户个人目录）。
- 已存在的输出文件默认不覆盖：内容完全相同则复用，内容不同则报错且不写任何文件。
- 说明书/权利要求任一缺失 => 标记 partial，并以退出码 2 结束，不伪装完整。
- 检索命中多件不同专利时拒绝自动取第一条；公开号必须先解析出 patent_id，
  解析失败即报错，不回退到不受支持的参数。
- 只输出字符数等摘要，不把下载到的全文打印到控制台。

退出码：0 完整；1 失败；2 partial（部分内容缺失）。

依赖：requests（延迟导入）；环境变量 PATSNAP_API_KEY。
"""

import argparse
import sys
from pathlib import Path

from patent_api import (
    InputError,
    OutputConflictError,
    PatentApiError,
    fetch_claims,
    fetch_description,
    resolve_apn,
    resolve_outdir,
    resolve_pn,
    safe_filename_component,
    validate_application_number,
    validate_publication_number,
    validate_ref,
    write_outputs,
)

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_PARTIAL = 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="调取说明书+权利要求并保存为 md")
    parser.add_argument("pn", nargs="?", default="", help="公开号（如 CN114678770A）")
    parser.add_argument("--apn", default="", help="申请号（如 202111428627.3）；与公开号二选一")
    parser.add_argument("--outdir", default="",
                        help="输出目录（默认：工作目录/outputs/fulltext_<公开号>）")
    parser.add_argument("--ref", default="",
                        help="兼容参数：参考文件路径，仅校验存在性，不作为输出目录")
    args = parser.parse_args(argv)

    # 1. 输入校验（全部发生在任何 API 调用之前）
    try:
        if args.apn and args.pn:
            raise InputError("请只提供公开号或 --apn 之一，不要同时提供")
        if not args.apn and not args.pn:
            raise InputError("需提供公开号或 --apn 申请号")
        if args.apn:
            validate_application_number(args.apn)
        else:
            validate_publication_number(args.pn)
        validate_ref(args.ref)
    except InputError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAIL

    # 2. 解析目标并取全文（外局特殊后缀如 EP...C0 查不到或无全文时，自动换 B1/B2/A1 兜底）
    def _fallback_pns(raw_pn: str) -> list[str]:
        import re as _re
        u = raw_pn.strip().upper()
        m = _re.fullmatch(r"([A-Z]{2})(\d+)([A-Z]\d?)", u)
        if not m:
            return [u]
        cc, num, kind = m.groups()
        cands = [u]
        if cc == "EP" and kind in ("C0", "C1", "B9", "A4", "A8", "A9"):
            cands += [f"{cc}{num}B1", f"{cc}{num}A1"]
        elif cc == "EP" and kind == "B1":
            cands += [f"{cc}{num}A1"]
        elif cc == "JP" and kind in ("B1", "B2", "B"):
            cands += [f"{cc}{num}A"]
        elif cc == "US" and kind in ("B1", "B2"):
            cands += [f"{cc}{num}A1"]
        return list(dict.fromkeys(cands))

    pn = pid = ""
    desc = claims = ""
    last_err = None
    if args.apn:
        try:
            info = resolve_apn(args.apn)
            pn, pid = info["pn"], info["patent_id"]
            print(f"检索命中：公开号 {pn} | patent_id {pid}")
            desc, _lang_desc = fetch_description(pid)
            claims, _lang_claims = fetch_claims(pid)
        except PatentApiError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return EXIT_FAIL
    else:
        cands = _fallback_pns(args.pn)
        for idx, cand in enumerate(cands):
            try:
                info = resolve_pn(cand)
                c_pn, c_pid = info["pn"], info["patent_id"]
                c_desc, _ = fetch_description(c_pid)
                c_claims, _ = fetch_claims(c_pid)
                if c_desc or c_claims:
                    pn, pid, desc, claims = c_pn, c_pid, c_desc, c_claims
                    if idx > 0:
                        print(f"原号 {args.pn} 无全文，自动改查同件 {pn} 命中 | patent_id {pid}")
                    else:
                        print(f"检索命中：公开号 {pn} | patent_id {pid}")
                    break
                last_err = f"{c_pn} 说明书与权利要求均为空"
            except PatentApiError as exc:
                last_err = str(exc)
        if not pn:
            print(f"错误：{last_err or (args.pn + ' 查无数据')}", file=sys.stderr)
            return EXIT_FAIL

    if not desc and not claims:
        print(f"错误：{pn} 说明书与权利要求均为空，可能号码有误或该专利无数据",
              file=sys.stderr)
        return EXIT_FAIL

    missing = []
    if not desc:
        missing.append("说明书")
    if not claims:
        missing.append("权利要求")
    partial = bool(missing)

    # 4. 预检 + 写盘（说明书/权利要求一起预检，避免只写一半）
    component = safe_filename_component(pn)
    outdir = resolve_outdir(args.outdir, Path.cwd(), f"fulltext_{component}")

    items = []
    if desc:
        items.append((f"{component}_说明书.md", desc))
    if claims:
        items.append((f"{component}_权利要求.md", claims))

    try:
        written = write_outputs(outdir, items)
    except (OutputConflictError, InputError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAIL

    print(f"输出目录：{outdir}")
    sizes = {name: len(text) for name, text in items}
    for kind, name in written:
        note = "已存在同内容，复用" if kind == "reuse" else "已写入"
        print(f"  - {name}（{note}，{sizes[name]} 字符）")

    if partial:
        print(f"partial：{pn} 缺失 {'、'.join(missing)}（未获取到的内容不以空文件占位）",
              file=sys.stderr)
        return EXIT_PARTIAL
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())

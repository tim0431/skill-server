#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""获取本发明全文 + 同族全文，落盘 Markdown。

在 fetch_fulltext_md.py 的基础上新增同族能力：
  1. 输入本发明公开号（或 --apn 申请号），调取本发明说明书+权利要求
  2. 调取同族（patent-family），按 --countries 选择目标国别
  3. 每个目标国别成员先解析出 patent_id 再取说明书+权利要求（不再绕过 PN->pid）
  4. 输出同族清单 family.json，供后续段落号映射使用

用法：
  python3 fetch_family_fulltext.py <公开号> [--outdir <目录>]
  python3 fetch_family_fulltext.py --apn <申请号> [--outdir <目录>]
  python3 fetch_family_fulltext.py <公开号> --countries JP,US --max-family 5

输出（以公开号命名）：
  {公开号}_说明书.md
  {公开号}_权利要求.md
  {同族公开号}_说明书.md / _权利要求.md   （每个目标国别一份）
  family.json                               （同族清单 + 来源 + 语言 + 落盘映射）

约束：
- 本脚本默认只在主 skill 明确需要同族全文时才调用（同族获取为可选步骤）。
- API Key 优先从 PATSNAP_API_KEY 读取，为空时读取本skill根 config.json 的 api_key；不读取其他目录配置。
- 输出目录默认位于「当前工作目录/outputs/family_<公开号>」；--ref 仅做存在性校验。
- --countries 走白名单校验并保序去重；--max-family 默认 5、上限 20，回退也计入配额。
- 每件专利的说明书/权利要求任一缺失 => partial，退出码 2，不伪装完整。
- 同族元数据保留来源与实际取文公开号；语言仅在 API 明确给出时记录，否则为 null。
- 所有输出先做冲突预检再写盘，已存在且内容不同则报错且不写任何文件。
- 只输出字符数等摘要，不把下载到的全文打印到控制台。

退出码：0 完整；1 失败；2 partial（部分内容缺失）。

依赖：requests（延迟导入）；环境变量 PATSNAP_API_KEY。
"""

import argparse
import json
import sys
from pathlib import Path

from patent_api import (
    InputError,
    MAX_FAMILY_DEFAULT,
    OutputConflictError,
    PatentApiError,
    family_publication_numbers,
    fetch_claims,
    fetch_description,
    fetch_family_members,
    parse_countries,
    pick_target_member,
    resolve_apn,
    resolve_outdir,
    resolve_pn,
    safe_filename_component,
    validate_application_number,
    validate_max_family,
    validate_publication_number,
    validate_ref,
    write_outputs,
)

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_PARTIAL = 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="获取本发明全文 + 同族全文并保存为 md")
    parser.add_argument("pn", nargs="?", default="", help="本发明公开号（如 CN114678770A）")
    parser.add_argument("--apn", default="", help="本发明申请号（如 202111428627.3）；与公开号二选一")
    parser.add_argument("--outdir", default="",
                        help="输出目录（默认：工作目录/outputs/family_<公开号>）")
    parser.add_argument("--ref", default="",
                        help="兼容参数：参考文件路径，仅校验存在性，不作为输出目录")
    parser.add_argument("--countries", default="JP",
                        help="同族国别，逗号分隔（白名单校验+去重；默认 JP）")
    parser.add_argument("--max-family", default=str(MAX_FAMILY_DEFAULT),
                        help=f"同族获取数量上限（默认 {MAX_FAMILY_DEFAULT}，最大 20；回退也计入）")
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
        targets = parse_countries(args.countries)
        max_family = validate_max_family(args.max_family)
    except InputError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAIL

    # 2. 解析本发明
    try:
        if args.apn:
            info = resolve_apn(args.apn)
        else:
            info = resolve_pn(args.pn)
    except PatentApiError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAIL

    pn = info["pn"]
    pid = info["patent_id"]
    print(f"本发明：公开号 {pn} | patent_id {pid}")

    # 3. 本发明全文
    try:
        desc, lang_desc = fetch_description(pid)
        claims, lang_claims = fetch_claims(pid)
    except PatentApiError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAIL

    if not desc and not claims:
        print(f"错误：本发明 {pn} 说明书与权利要求均为空，可能号码有误或该专利无数据",
              file=sys.stderr)
        return EXIT_FAIL

    component = safe_filename_component(pn)
    outdir = resolve_outdir(args.outdir, Path.cwd(), f"family_{component}")

    items = []
    fetched = {}
    notes = []
    partial = False

    def register(key, role, source, text_desc, text_claims, lang_d, lang_c):
        """登记一件专利的落盘文件与元数据；缺失说明书/权利要求即标记 partial。"""
        nonlocal partial
        comp = safe_filename_component(key)
        files, missing = [], []
        if text_desc:
            name = f"{comp}_说明书.md"
            items.append((name, text_desc))
            files.append(name)
        else:
            missing.append("说明书")
        if text_claims:
            name = f"{comp}_权利要求.md"
            items.append((name, text_claims))
            files.append(name)
        else:
            missing.append("权利要求")
        if missing:
            partial = True
        language = lang_d or lang_c
        fetched[key] = {
            "role": role,
            "source": source,
            "language": language,  # API 未给出则为 null，不按国别猜测
            "language_source": "api" if language else "unavailable",
            "files": files,
            "missing": missing,
            "status": "partial" if missing else "complete",
        }
        return files, missing

    register(pn, "本申请", pn, desc, claims, lang_desc, lang_claims)

    # 4. 同族
    members = []
    try:
        members = fetch_family_members(pid)
    except PatentApiError as exc:
        notes.append(f"同族查询失败：{exc}")
        partial = True

    pub_by_country = family_publication_numbers(members)
    members_report = []
    quota = 0

    for target in targets:
        candidates = pub_by_country.get(target, [])
        if not candidates:
            notes.append(f"同族中未找到 {target} 成员")
            partial = True
            members_report.append({
                "country": target, "publication_number": None,
                "candidates": [], "fetched": False, "reason": "no_member",
            })
            continue

        chosen = pick_target_member(candidates)
        if quota >= max_family:
            notes.append(f"已达 --max-family={max_family} 上限，跳过 {target} 同族 {chosen}")
            partial = True
            members_report.append({
                "country": target, "publication_number": chosen,
                "candidates": candidates, "fetched": False, "reason": "quota_exhausted",
            })
            continue

        quota += 1
        source = chosen
        try:
            chosen_info = resolve_pn(chosen)
            tdesc, tlang_d = fetch_description(chosen_info["patent_id"])
            tclaims, tlang_c = fetch_claims(chosen_info["patent_id"])
        except PatentApiError as exc:
            notes.append(f"{target} 同族 {chosen} 获取失败：{exc}")
            partial = True
            members_report.append({
                "country": target, "publication_number": chosen,
                "candidates": candidates, "fetched": False, "reason": "fetch_failed",
            })
            continue

        if not tdesc and not tclaims:
            # 回退：再公开号无独立全文时用 WO 同族取文；每次回退同样计入配额
            for wo in pub_by_country.get("WO", []):
                if quota >= max_family:
                    notes.append(f"已达 --max-family={max_family} 上限，停止回退")
                    break
                quota += 1
                try:
                    wo_info = resolve_pn(wo)
                    wdesc, wlang_d = fetch_description(wo_info["patent_id"])
                    wclaims, wlang_c = fetch_claims(wo_info["patent_id"])
                except PatentApiError as exc:
                    notes.append(f"回退 {wo} 获取失败：{exc}")
                    continue
                if wdesc or wclaims:
                    tdesc, tclaims = wdesc, wclaims
                    tlang_d, tlang_c = wlang_d, wlang_c
                    source = wo
                    notes.append(f"{chosen} 无全文，回退到 WO 同族 {wo}")
                    break

        if not tdesc and not tclaims:
            notes.append(f"{target} 同族 {chosen} 全文为空")
            partial = True
            members_report.append({
                "country": target, "publication_number": chosen,
                "candidates": candidates, "fetched": False, "reason": "empty_fulltext",
            })
            continue

        register(chosen, f"{target}同族", source, tdesc, tclaims, tlang_d, tlang_c)
        members_report.append({
            "country": target, "publication_number": chosen,
            "candidates": candidates, "source": source, "fetched": True,
        })

    # 5. 同族清单 + 全部输出一起预检写盘
    family_report = {
        "本申请": pn,
        "target_countries": targets,
        "max_family": max_family,
        "family_fetch_count": quota,
        "status": "partial" if partial else "complete",
        "members": members_report,
        "fetched": fetched,
        "notes": notes,
    }
    items.append(("family.json", json.dumps(family_report, ensure_ascii=False, indent=2)))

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
    for note in notes:
        print(f"  注：{note}")

    if partial:
        print("partial：部分说明书/权利要求缺失或同族未取全，详见 family.json",
              file=sys.stderr)
        return EXIT_PARTIAL
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())

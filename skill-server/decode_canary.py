#!/usr/bin/env python3
"""decode_canary.py — 金丝雀变体反查工具

根据泄露文本中每个特征点是 A（0）还是 B（1），还原 comb 二进制串，
再对照 keys.json 命中具体 key / user。

用法:
    python3 decode_canary.py <泄露文件|目录|zip> [--canary canary.json] [--keys keys.json] [--skill 名称]

示例:
    python3 decode_canary.py leaked/SKILL.md --skill patent-proofreading
    python3 decode_canary.py leaked.zip
"""
import argparse
import json
import sys
import zipfile
from pathlib import Path


def load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def collect_text(target):
    """从文件/目录/zip 收集文本内容，返回 {相对路径: 文本}"""
    files = {}
    p = Path(target)
    if not p.exists():
        print("目标不存在: %s" % target)
        return files
    if p.is_file():
        if p.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(p) as zf:
                    for n in zf.namelist():
                        try:
                            files[n] = zf.read(n).decode("utf-8", errors="replace")
                        except Exception:
                            pass
            except zipfile.BadZipFile:
                print("不是有效的 zip: %s" % target)
        else:
            try:
                files[p.name] = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                pass
    elif p.is_dir():
        for f in p.rglob("*"):
            if f.is_file():
                try:
                    files[f.relative_to(p).as_posix()] = f.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    pass
    return files


def main():
    ap = argparse.ArgumentParser(description="金丝雀变体反查工具")
    ap.add_argument("target", help="泄露的文件/目录/zip")
    ap.add_argument("--canary", default="canary.json", help="特征点配置文件")
    ap.add_argument("--keys", default="keys.json", help="keys.json 路径")
    ap.add_argument("--skill", help="只检查指定 skill 的特征点")
    args = ap.parse_args()

    canary = load_json(args.canary)
    keys = load_json(args.keys)
    features_map = canary.get("features", {})
    files = collect_text(args.target)
    if not files:
        print("没有可分析的文本内容")
        sys.exit(1)

    blob = "\n".join(files.values())

    results = []
    for skill, feats in features_map.items():
        if args.skill and skill != args.skill:
            continue
        bits = []
        for i, feat in enumerate(feats):
            a, b = feat.get("a"), feat.get("b")
            fname = feat.get("file", "")
            haystack = files.get(fname, "") if fname else blob
            if not haystack:
                haystack = blob
            has_a = bool(a) and a in haystack
            has_b = bool(b) and b in haystack
            if has_a and not has_b:
                bits.append((i, "0", a[:50]))
            elif has_b and not has_a:
                bits.append((i, "1", b[:50]))
            elif has_a and has_b:
                # 子串歧义：A/B 互相包含时按「较长者优先」判，并给出提示
                if a and b and a != b and a in b:
                    bits.append((i, "1", "⚠较长者B: " + b[:40]))
                elif a and b and a != b and b in a:
                    bits.append((i, "0", "⚠较长者A: " + a[:40]))
                else:
                    bits.append((i, "?", "同时出现A和B"))
            else:
                bits.append((i, "?", "未找到该特征点"))
        if bits:
            results.append((skill, bits))

    if not results:
        print("未在泄露内容中找到任何已配置的特征点（可能不是本系统的下发副本，或特征点已失效）")
        sys.exit(1)

    print("=" * 72)
    for skill, bits in results:
        print("\n【%s】" % skill)
        for i, bit, note in bits:
            print("  bit %-2d = %-1s  (%s)" % (i, bit, note))

    print("\n" + "=" * 72)
    print("反查结果：")
    known = {}
    conflict = False
    for skill, bits in results:
        for i, bit, note in bits:
            if bit == "?":
                continue
            if i in known and known[i] != bit:
                print("  ⚠ bit %d 判定冲突，泄露内容可能混合了多个来源" % i)
                conflict = True
            known[i] = bit

    if not known:
        print("  所有特征点均无法判定，无法还原 comb")
        sys.exit(1)

    matches = []
    for key_str, entry in keys.items():
        if entry.get("active") is False:
            continue
        comb = entry.get("comb")
        if not comb:
            continue
        score = 0
        total = len(known)
        for i, bit in known.items():
            if i < len(comb) and comb[i] == bit:
                score += 1
        if score > 0:
            matches.append((score, total, key_str, entry, comb))

    if not matches:
        print("  已知位无法匹配任何 key（comb 已被吊销或内容被改写）")
        sys.exit(1)

    matches.sort(key=lambda x: -x[0])
    best = matches[0][0]
    full = matches[0][1]
    for score, total, key_str, entry, comb in matches:
        if score == full and score == best:
            mark = "✅ 命中"
        elif score == best:
            mark = "🟡 候选"
        else:
            mark = "  - "
        print("  %s %s/%s 位匹配  user=%-16s key=%s…%s" % (
            mark, score, total, entry.get("user", "?"), key_str[:8], key_str[-6:]))
        if score == full and score == best:
            print("        完整 comb = %s" % comb)
    if best < full:
        print("\n  ⚠ 无 100%% 匹配，泄露内容可能不完整或被二次编辑过。")
    if conflict:
        print("  ⚠ 存在位冲突，请核对泄露文件是否为单一来源。")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""verify_canary.py — 金丝雀特征点安全性校验工具

在把 canary.json 部署/启用前，逐特征点校验三件事：
  1. A 文本在对应文件中「真实存在」且「恰好出现一次」（多次出现会被 replace 误伤）。
  2. A 与 B 无子串关系（否则解码器会误判，见 decode_canary.py 的子串歧义处理）。
  3. 织入 A→B 后内容确确实实发生了变化（排除 A==B 或替换无效）。

用法:
    python3 verify_canary.py [--canary canary.json] [--skills-dir 本地skills目录]

退出码 0 = 全部通过；1 = 存在需修复的特征点。
"""
import argparse
import json
import sys
from pathlib import Path

TEXT_EXTS = {".md", ".txt", ".py", ".json", ".csv", ".html", ".htm",
             ".js", ".yaml", ".yml", ".sh", ".xml"}


def load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print("读取失败 %s: %s" % (path, e))
        sys.exit(1)


def main():
    ap = argparse.ArgumentParser(description="金丝雀特征点安全性校验")
    ap.add_argument("--canary", default="canary.json", help="特征点配置文件")
    ap.add_argument("--skills-dir", default=None, help="本地 skills 根目录（默认取脚本同级的 skills/）")
    args = ap.parse_args()

    here = Path(__file__).resolve().parent
    skills_dir = Path(args.skills_dir) if args.skills_dir else here / "skills"
    canary = load_json(args.canary)
    features_map = canary.get("features", {})

    if not features_map:
        print("⚠ canary.json 的 features 为空，没有可校验的特征点")
        sys.exit(1)

    problems = 0
    total = 0
    for skill, feats in features_map.items():
        print("\n【%s】共 %d 个特征点" % (skill, len(feats)))
        for i, feat in enumerate(feats):
            total += 1
            fname = feat.get("file", "")
            a = feat.get("a", "")
            b = feat.get("b", "")
            errs = []

            if not a or not b:
                errs.append("a/b 缺失")
            if a == b:
                errs.append("A==B，替换无效")

            # 子串关系检查
            if a and b and a != b:
                if a in b:
                    errs.append("A 是 B 的子串（解码歧义）")
                elif b in a:
                    errs.append("B 是 A 的子串（解码歧义）")

            # 文件存在性 + A 唯一性 + 替换生效
            fp = skills_dir / skill / fname
            if not fname or not fp.exists():
                errs.append("文件不存在: %s" % fname)
            else:
                if fp.suffix.lower() not in TEXT_EXTS:
                    errs.append("非文本文件，不会参与织入: %s" % fname)
                else:
                    text = fp.read_text(encoding="utf-8")
                    cnt = text.count(a)
                    if cnt == 0:
                        errs.append("A 未出现在文件中（替换不会生效）")
                    elif cnt > 1:
                        errs.append("A 出现 %d 次（应唯一，否则误伤其他位置）" % cnt)
                    else:
                        woven = text.replace(a, b)
                        if woven == text:
                            errs.append("替换后内容无变化")

            if errs:
                problems += 1
                print("  bit %-2d ✗ %s" % (i, "; ".join(errs)))
                print("        A = %r" % a[:60])
                print("        B = %r" % b[:60])
            else:
                print("  bit %-2d ✓" % i)

    print("\n" + "=" * 60)
    print("总计 %d 个特征点，%d 个有问题" % (total, problems))
    if problems:
        print("❌ 存在需修复的特征点，请修正后再部署")
        sys.exit(1)
    print("✅ 全部通过，可安全织入")
    sys.exit(0)


if __name__ == "__main__":
    main()

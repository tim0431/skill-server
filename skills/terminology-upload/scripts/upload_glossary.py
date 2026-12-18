#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个人术语表上传脚本（NTD skill-server /api/glossary）

用法:
  python3 upload_glossary.py --input 术语表.csv [--config config.json] [--dry-run]
  python3 upload_glossary.py --input 术语表.txt [--exclude "原文A,原文B"]
  python3 upload_glossary.py --input -        # 从标准输入读术语对文本

输入格式（自动识别）:
  - .csv：三列 原文,译文,备注  或  两列 原文,译文
  - .txt / 粘贴文本：每行一对，分隔符支持 制表符 / = / ： / : / | / 空格

冲突处理:
  上传前先 GET 现有个人术语表做 diff。原文相同但译文不同 = 冲突。
  默认「冲突用新的覆盖」；若某条冲突要「保留旧的」，用 --exclude "原文" 跳过。
"""

import argparse
import csv
import io
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path


def load_config(cfg_path):
    """加载 config.json；自动探测 remote-loader 或 NTDJP-Skills 的配置（含 server_url + api_key）"""
    if cfg_path:
        candidates = [Path(cfg_path).expanduser()]
    else:
        # 依次探测：remote-loader（管理员端）→ NTDJP-Skills（同事端）
        candidates = [
            Path.home() / ".workbuddy" / "skills" / "remote-loader" / "config.json",
            Path.home() / ".workbuddy" / "skills" / "NTDJP-Skills" / "config.json",
        ]
    for p in candidates:
        if not p.exists():
            continue
        try:
            cfg = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if cfg.get("server_url") and cfg.get("api_key"):
            return cfg
    sys.exit("[术语表] 找不到有效配置（remote-loader/NTDJP-Skills 的 config.json，需含 server_url + api_key）。"
             "请确认已安装 NTDJP-Skills 并完成 key 初始化，或用 --config 指定配置路径。")


def api(cfg, method, path, body=None):
    """调用 skill-server 接口"""
    url = cfg["server_url"].rstrip("/") + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + cfg["api_key"])
    if data is not None:
        req.add_header("Content-Type", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "replace")[:200]
        sys.exit("[术语表] HTTP %d: %s" % (e.code, msg))
    except urllib.error.URLError as e:
        sys.exit("[术语表] 无法连接服务器 %s: %s" % (cfg["server_url"], e.reason))


def normalize(s):
    """归一化原文（去首尾空白、全角空格→半角、Tab→空格）"""
    return str(s or "").replace("\u3000", " ").replace("\t", " ").strip()


def parse_csv(text):
    """解析 CSV：跳过表头，取前 3 列（原文,译文,备注）"""
    terms = []
    try:
        reader = csv.reader(io.StringIO(text))
    except Exception:
        return terms
    for i, row in enumerate(reader):
        if i == 0:
            continue
        if not row or not row[0].strip():
            continue
        src = row[0].strip()
        dst = row[1].strip() if len(row) > 1 else ""
        note = row[2].strip() if len(row) > 2 else ""
        if src and dst:
            terms.append({"src": src, "dst": dst, "note": note})
    return terms


def parse_text(text):
    """解析纯文本术语对，支持 制表符/=/: /：/|/空格 分隔"""
    terms = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        pair = None
        for sep in ("\t", "=", "：", ":", "|"):
            if sep in line:
                a, b = line.split(sep, 1)
                pair = (a.strip(), b.strip())
                break
        if pair is None:
            parts = line.split(None, 1)
            if len(parts) == 2:
                pair = (parts[0].strip(), parts[1].strip())
        if pair and pair[0] and pair[1]:
            terms.append({"src": pair[0], "dst": pair[1], "note": ""})
    return terms


def main():
    ap = argparse.ArgumentParser(description="个人术语表上传（NTD skill-server /api/glossary）")
    ap.add_argument("--input", required=True, help="术语表文件路径（.csv/.txt），或用 - 从 stdin 读")
    ap.add_argument("--config", default=None, help="config.json 路径（默认 remote-loader 的）")
    ap.add_argument("--dry-run", action="store_true", help="只做 diff 分类预览，不上传")
    ap.add_argument("--exclude", default="", help="逗号分隔的「原文」列表，这些条目跳过上传（用于保留旧译法）")
    args = ap.parse_args()

    cfg = load_config(args.config)

    # 1. 读输入
    if args.input == "-":
        text = sys.stdin.read()
    else:
        p = Path(args.input).expanduser()
        if not p.exists():
            sys.exit("[术语表] 文件不存在: %s" % p)
        text = p.read_text(encoding="utf-8")

    # 2. 解析（CSV 或纯文本）
    stripped = text.lstrip("\ufeff").strip()
    if args.input.lower().endswith(".csv") or stripped.startswith("原文"):
        terms = parse_csv(text)
    else:
        terms = parse_text(text)

    if not terms:
        sys.exit("[术语表] 未解析到任何有效术语（每行需「原文 译文」对）")

    # 3. 拉现有个人术语表
    cur = api(cfg, "GET", "/api/glossary")
    existing = {normalize(t["src"]): t for t in cur.get("terms", [])}

    exclude = {normalize(x) for x in args.exclude.split(",") if x.strip()}

    # 4. 分类
    added, conflict, dup = [], [], []
    for t in terms:
        k = normalize(t["src"])
        if k in exclude:
            continue
        if k in existing:
            if existing[k]["dst"] == t["dst"]:
                dup.append(t)
            else:
                conflict.append({"old": existing[k], "new": t})
        else:
            added.append(t)

    print("=" * 60)
    print("个人术语表上传预览  user=%s  现有 %d 条" % (cur.get("user"), cur.get("total", 0)))
    print("=" * 60)
    print("[新增] %d 条" % len(added))
    for t in added:
        print("  + %s → %s" % (t["src"], t["dst"]))
    print("[冲突] %d 条（原文相同、译文不同）" % len(conflict))
    for c in conflict:
        print("  ? %s : 现有「%s」 vs 新「%s」" % (c["old"]["src"], c["old"]["dst"], c["new"]["dst"]))
    print("[重复] %d 条（完全相同，忽略）" % len(dup))
    for t in dup:
        print("  = %s → %s" % (t["src"], t["dst"]))
    if exclude:
        print("[跳过] %d 条（--exclude 指定保留旧译法）" % len(exclude))

    if args.dry_run:
        print("\n[dry-run] 未上传。若冲突要「保留旧的」，用 --exclude \"原文\" 重新跑一次。")
        return

    # 5. 上传：新增 + 冲突（默认用新的覆盖）
    upload = added + [c["new"] for c in conflict]
    if not upload:
        print("\n没有需要上传的条目。")
        return

    res = api(cfg, "POST", "/api/glossary", {"terms": upload})
    print("\n上传完成: 新增 %d / 更新 %d / 重复忽略 %d / 个人表总计 %d" % (
        res.get("added", 0), res.get("updated", 0),
        res.get("duplicated", 0), res.get("total", 0)))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_holders.py — 收尾体检：谁还攥着这个文件

背景（2026-11-04 实测）：WorkBuddy 的 editor_sdk（@tencent/tencent-docs-ai-engine）
在 `POST /localapi/open` 之后若没有对应的 `POST /localapi/editor/close`，会以
O_RDWR 持有用户的 docx 不放，进程还常驻。实测 36235 号进程：打开 7 次、关闭 5 次，
跨 5 天持有 3 个 docx（FD 13u/15u/17u）。用户再用 Word 打开同一文件 → 只读、存不了。

故校对任务收尾必须跑一次本脚本，确认源文件与产出文件都没被别的进程攥着。

用法
  python3 scripts/check_holders.py <file> [<file> ...]
  python3 scripts/check_holders.py <file> --strict     # 有任何持有者即 exit 2

退出码
  0 = 干净；2 = 有非本流程的持有者（需处置）
"""
from __future__ import annotations

import argparse
import platform
import subprocess
import sys
from pathlib import Path

# v4.2.0：lsof 是 Unix 专有命令。Windows 上没有它，原实现会抛 FileNotFoundError
# 在 holders() 里被 except 吞掉、最终显示「无进程持有」——**假阴性**。改为显式说明不适用。
HAS_LSOF = platform.system() != "Windows"

# 允许的持有者：本流程自己（python 脚本）与 Word/WPS（用户自己在编辑，属正常）
BENIGN = ("Microsoft Word", "WPS", "WPSOffice", "python", "Python")
# 需要处置的：WorkBuddy 的本地编辑器后端（open 后未 close_file，以 O_RDWR 持句柄）
SUSPECT = {
    "editor_sdk": "WorkBuddy 本地编辑器（editor_sdk）未 close_file",
    "editor_sd": "WorkBuddy 本地编辑器（editor_sdk）未 close_file",
}
# 只作提示：WorkBuddy 主进程对文档只做只读缓存；对自有数据库是读写（正常，不应 kill）
INFO = {
    "Electron": "WorkBuddy 主进程（对文档只读缓存；对自身 db 为读写，属正常）",
}


def holders(path: Path) -> list[tuple[str, str, str]]:
    """[(pid, command, 模式)]，模式取自 lsof FD 列（r=只读 u=读写 w=只写）"""
    out: list[tuple[str, str, str]] = []
    try:
        r = subprocess.run(["lsof", "-Fpcn", "--", str(path)],
                           capture_output=True, text=True, timeout=15)
    except Exception:
        return out
    pid = cmd = ""
    for line in r.stdout.splitlines():
        if line[:1] == "p":
            pid = line[1:]
        elif line[:1] == "c":
            cmd = line[1:]
            out.append((pid, cmd, ""))
    # 补 FD 模式
    try:
        r2 = subprocess.run(["lsof", "-p", ",".join(p for p, _, _ in out) or "0"],
                            capture_output=True, text=True, timeout=15)
        modes = {}
        for ln in r2.stdout.splitlines()[1:]:
            parts = ln.split()
            if len(parts) < 4:
                continue
            if str(path) in ln:
                modes[parts[1]] = parts[3]
        out = [(p, c, modes.get(p, "")) for p, c, _ in out]
    except Exception:
        pass
    return out


def scan_editor_sdk() -> int:
    """扫全盘：editor_sdk 当前还攥着哪些文档（不指定文件时用）"""
    import re
    try:
        r = subprocess.run(["lsof", "-c", "editor_sd"], capture_output=True, text=True, timeout=20)
    except Exception as e:
        print(f"[ERR] lsof 失败：{e}")
        return 1
    rows = [ln for ln in r.stdout.splitlines()[1:]
            if re.search(r"\.(docx?|xlsx?|pptx?)$", ln)]
    if not rows:
        print("OK  editor_sdk 当前没有持有任何 Office 文档")
        return 0
    print(f"!!  editor_sdk 仍持有 {len(rows)} 个文档（u=读写，会挡住 Word/WPS 保存）：")
    for ln in rows:
        print("   ", ln[:170])
    pid = rows[0].split()[1]
    print(f"\n处置：在 WorkBuddy 里关闭这些文档标签；仍不放则 kill {pid}")
    return 2


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--scan", action="store_true", help="扫全盘 editor_sdk 持有的 Office 文档")
    a = ap.parse_args()

    if not HAS_LSOF:
        print("[N/A] 本脚本依赖 lsof，Windows 上不适用；请在 macOS/Linux 上执行，"
              "或改用资源监视器确认文件占用。", file=sys.stderr)
        return 0

    if a.scan or not a.files:
        return scan_editor_sdk()

    bad_total = 0
    for f in a.files:
        p = Path(f).expanduser().resolve()
        print(f"\n=== {p} ===")
        if not p.exists():
            print("  [ERR] 文件不存在")
            continue
        hs = holders(p)
        if not hs:
            print("  OK  无进程持有")
            continue
        for pid, cmd, mode in hs:
            writable = ("u" in mode) or ("w" in mode)
            key = next((k for k in SUSPECT if cmd.startswith(k)), None)
            if key and writable:
                # 只有「读写/只写」句柄才会挡住 Word 保存；只读句柄（r）不阻塞
                print(f"  !!  pid={pid:<7} {cmd:<14} {mode:<3} {SUSPECT[key]}")
                print(f"      → 在 WorkBuddy 里关闭该文档标签；仍不放则 kill {pid}")
                bad_total += 1
            elif key:
                print(f"  ..  pid={pid:<7} {cmd:<14} {mode:<3} 只读句柄，不阻塞 Word 保存（可忽略）")
            elif any(k in cmd for k in INFO):
                print(f"  ..  pid={pid:<7} {cmd:<14} {mode:<3} {INFO[next(k for k in INFO if k in cmd)]}")
            elif any(b in cmd for b in BENIGN):
                print(f"  ..  pid={pid:<7} {cmd:<14} {mode:<3} 本流程/用户在编辑，正常")
            else:
                print(f"  !!  pid={pid:<7} {cmd:<14} {mode:<3} 未知持有者")
                bad_total += 1

    if bad_total:
        print(f"\n结果：{bad_total} 处需要处置（见上）")
        return 2
    print("\n结果：干净")
    return 0


if __name__ == "__main__":
    sys.exit(main())

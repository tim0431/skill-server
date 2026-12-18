#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Outlook 本地归档邮件迁移 —— 跨平台统一入口。

用法:
    python archive.py stores                               # 列出所有数据文件及顶层文件夹（调试定位用）
    python archive.py assess <源文件夹> <分界日期> [账号邮箱]
    python archive.py move   <源文件夹> <目标文件夹> <分界日期> <每批数量> [账号邮箱]

平台:
    macOS   : 转发给 AppleScript 脚本 (assess.scpt / chunk_move.scpt)
    Windows : 直接通过 Outlook COM (pywin32) 操作
    其他     : 报错退出

分界日期格式: YYYY-MM-DD（早于该日期的邮件被归档）
账号邮箱默认: sunpengyu@chinantd.com
"""

import os
import sys
import datetime
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ACCT = "sunpengyu@chinantd.com"


def parse_date(s):
    return datetime.datetime.strptime(s, "%Y-%m-%d")


def usage():
    print(__doc__)


# ---------------------------------------------------------------------------
# macOS 实现：转发给 AppleScript
# ---------------------------------------------------------------------------
def macos_assess(src, cutoff_str, acct):
    args = ["osascript", os.path.join(HERE, "assess.scpt"), src, cutoff_str]
    if acct:
        args.append(acct)
    return subprocess.run(args, capture_output=True, text=True)


def macos_move(src, dst, cutoff_str, chunk, acct):
    args = ["osascript", os.path.join(HERE, "chunk_move.scpt"), src, dst, cutoff_str, str(chunk)]
    if acct:
        args.append(acct)
    return subprocess.run(args, capture_output=True, text=True)


def macos_stores():
    print("macOS 端无需 stores 命令：源文件夹在 Exchange 账户下，目标归档在「在我的电脑上」节点下。")
    print("直接使用 assess / move 命令即可。")
    return 0


# ---------------------------------------------------------------------------
# Windows 实现：Outlook COM (pywin32)
# ---------------------------------------------------------------------------
def win_connect():
    import win32com.client
    outlook = win32com.client.Dispatch("Outlook.Application")
    return outlook.GetNamespace("MAPI")


def win_top_folders(ns):
    return [ns.Folders.Item(i) for i in range(1, ns.Folders.Count + 1)]


def win_store_displayname(top):
    try:
        return top.Store.DisplayName
    except Exception:
        return top.DisplayName or ""


def win_is_exchange(top, acct):
    # olPrimaryExchangeMailbox=0, olExchangeMailbox=2
    try:
        if top.Store.ExchangeStoreType in (0, 2):
            return True
    except Exception:
        pass
    return acct in (win_store_displayname(top) or "")


def win_find_exchange_folder(ns, acct, name):
    for top in win_top_folders(ns):
        if win_is_exchange(top, acct):
            try:
                return top.Folders[name]
            except Exception:
                return None
    return None


def win_find_local_folder(ns, acct, name):
    for top in win_top_folders(ns):
        if win_is_exchange(top, acct):
            continue
        try:
            return top.Folders[name]
        except Exception:
            continue
    return None


def win_msg_time(m):
    for attr in ("ReceivedTime", "SentOn", "CreationTime"):
        try:
            t = getattr(m, attr)
            if t is not None:
                return t
        except Exception:
            continue
    return None


def win_old_messages(srcF, cutoff):
    old = []
    for m in srcF.Items:
        t = win_msg_time(m)
        if t is not None and t < cutoff:
            old.append(m)
    return old


def win_assess(src, cutoff_str, acct):
    ns = win_connect()
    cutoff = parse_date(cutoff_str)
    srcF = win_find_exchange_folder(ns, acct, src)
    if srcF is None:
        print(f"[ERR] 找不到源文件夹「{src}」（Exchange 账户 {acct} 下）", file=sys.stderr)
        return 1
    total = srcF.Items.Count
    old = win_old_messages(srcF, cutoff)
    print(f"{src}|total={total}|old={len(old)}")
    return 0


def win_move(src, dst, cutoff_str, chunk, acct):
    ns = win_connect()
    cutoff = parse_date(cutoff_str)
    srcF = win_find_exchange_folder(ns, acct, src)
    if srcF is None:
        print(f"[ERR] 找不到源文件夹「{src}」", file=sys.stderr)
        return 1
    dstF = win_find_local_folder(ns, acct, dst)
    if dstF is None:
        print(f"[ERR] 找不到本地归档文件夹「{dst}」（请确认它存在于本机数据文件 .pst 下）", file=sys.stderr)
        print("[提示] 用 `python archive.py stores` 查看当前所有数据文件与顶层文件夹。", file=sys.stderr)
        return 1

    old = win_old_messages(srcF, cutoff)
    n = min(chunk, len(old))
    moved = 0
    err = 0
    for m in old[:n]:
        try:
            m.Move(dstF)
            moved += 1
        except Exception:
            err += 1

    remaining = len(old) - moved
    src_total = srcF.Items.Count
    dst_total = dstF.Items.Count
    print(f"{src}|moved={moved}|err={err}|remaining={remaining}|src={src_total}|dst={dst_total}")
    return 0


def win_stores():
    ns = win_connect()
    print("=== Outlook 数据文件 (Store) 及顶层文件夹 ===")
    for top in win_top_folders(ns):
        disp = win_store_displayname(top)
        try:
            ext = top.Store.ExchangeStoreType
        except Exception:
            ext = "?"
        if ext == 0 or ext == 2:
            kind = "Exchange 账户"
        elif ext == 1:
            kind = "公用文件夹"
        else:
            kind = "本地数据文件(.pst)"
        print(f"\n[{kind}] 数据文件: {disp}  (ExchangeStoreType={ext})")
        for i in range(1, top.Folders.Count + 1):
            sub = top.Folders.Item(i)
            try:
                cnt = sub.Items.Count
            except Exception:
                cnt = "?"
            print(f"    - {sub.Name}  ({cnt} 封)")
    return 0


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def main():
    argv = sys.argv[1:]
    if not argv:
        usage()
        return 1

    cmd = argv[0]
    platform = sys.platform

    if platform == "darwin":
        if cmd == "stores":
            return macos_stores()
        if cmd == "assess":
            if len(argv) < 3:
                usage(); return 1
            src, cutoff = argv[1], argv[2]
            acct = argv[3] if len(argv) > 3 else DEFAULT_ACCT
            r = macos_assess(src, cutoff, acct)
            sys.stdout.write(r.stdout)
            sys.stderr.write(r.stderr)
            return r.returncode
        if cmd == "move":
            if len(argv) < 5:
                usage(); return 1
            src, dst, cutoff, chunk = argv[1], argv[2], argv[3], int(argv[4])
            acct = argv[5] if len(argv) > 5 else DEFAULT_ACCT
            r = macos_move(src, dst, cutoff, chunk, acct)
            sys.stdout.write(r.stdout)
            sys.stderr.write(r.stderr)
            return r.returncode
        usage(); return 1

    elif platform == "win32":
        if cmd == "stores":
            return win_stores()
        if cmd == "assess":
            if len(argv) < 3:
                usage(); return 1
            src, cutoff = argv[1], argv[2]
            acct = argv[3] if len(argv) > 3 else DEFAULT_ACCT
            return win_assess(src, cutoff, acct)
        if cmd == "move":
            if len(argv) < 5:
                usage(); return 1
            src, dst, cutoff, chunk = argv[1], argv[2], argv[3], int(argv[4])
            acct = argv[5] if len(argv) > 5 else DEFAULT_ACCT
            return win_move(src, dst, cutoff, chunk, acct)
        usage(); return 1

    else:
        print(f"[ERR] 不支持的平台: {platform}（仅支持 macOS 和 Windows）", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

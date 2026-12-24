#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""source_guard.py — 源文件「占用 / 无法保存」防护（macOS / Windows）

背景：用户上传的 docx 在 Word 中「能打开但不能保存」，绝大多数不是被脚本锁住
（本 skill 全程只读源文件），而是源文件本身带了不让写的状态：

  1. com.apple.quarantine 扩展属性 —— Word 进入「受保护的视图」，只读
  2. chflags uchg（不可变标志）—— 文件被锁，只能另存
  3. 所在目录不可写 —— Word 保存靠「临时文件 + 替换」，目录只读即失败
  4. 同目录残留 ~$xxx.docx —— Word 认为文档正被他人锁定编辑，以只读打开
  5. 应用沙箱 / 应用支持目录 —— 第三方 Word 无权写入

本脚本只做检测与显式处置，不参与校对流程。

用法
  python3 source_guard.py check   <file> [<file> ...]
  python3 source_guard.py prepare <file> --workdir DIR [--name NAME]
  python3 source_guard.py unlock  <file> [--yes] [--skip quarantine,lock,flags,chmod]
  python3 source_guard.py verify  <file> [--workdir DIR]

退出码
  check  : 0 无风险 / 2 发现风险（不阻断，供 agent 读取）
  others : 0 成功 / 1 失败
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
from pathlib import Path

IS_MAC = platform.system() == "Darwin"
QUARANTINE = "com.apple.quarantine"
UF_IMMUTABLE = 0x00000002
SF_IMMUTABLE = 0x00080000

# 第三方 Word 通常无权写入的目录前缀（macOS 沙箱）
SANDBOX_HINTS = (
    "/Library/Containers/",
    "/Library/Group Containers/",
    "/Library/Application Support/",
    "/private/var/folders/",
)


def _human_flags(st_flags: int) -> list[str]:
    out = []
    if st_flags & UF_IMMUTABLE:
        out.append("uchg(用户不可变)")
    if st_flags & SF_IMMUTABLE:
        out.append("schg(系统不可变)")
    if st_flags & 0x00000020:
        out.append("uappnd(仅可追加)")
    return out


def _xattr_list(path: Path) -> list[str]:
    if not IS_MAC:
        return []
    try:
        r = subprocess.run(["xattr", str(path)], capture_output=True, text=True, timeout=15)
        return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    except Exception:
        return []


def _lock_files(path: Path) -> list[Path]:
    """Word 的属主文件：同目录下 ~$ 开头、主体与目标文件名有交集的条目。"""
    if not path.parent.is_dir():
        return []
    stem = path.stem
    hits = []
    try:
        for p in path.parent.iterdir():
            if not p.name.startswith("~$"):
                continue
            # Word 会把原名前 1~2 个字符替换掉，故用「去掉 ~$ 后是否为 stem 的子串/后缀」判定
            body = p.name[2:]
            if body and (body in stem or stem.endswith(body) or body[:6] in stem):
                hits.append(p)
    except OSError:
        pass
    return hits


def _writable_file(path: Path) -> tuple[bool, str]:
    """真实探测可写性：以追加方式打开，不写入任何字节。"""
    if not path.exists():
        return False, "文件不存在"
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND)
        os.close(fd)
        return True, "可写"
    except PermissionError:
        return False, "权限拒绝（Permission denied）"
    except OSError as e:
        return False, f"{type(e).__name__}: {e.strerror or e}"


def _writable_dir(path: Path) -> tuple[bool, str]:
    try:
        fd, tmp = _mkstemp_in(path)
        os.close(fd)
        os.unlink(tmp)
        return True, "可写"
    except OSError as e:
        return False, f"{type(e).__name__}: {e.strerror or e}"


def _mkstemp_in(path: Path):
    import tempfile
    return tempfile.mkstemp(prefix=".sg_probe_", dir=str(path))


def check_one(path: Path) -> tuple[list[dict], int]:
    rows: list[dict] = []
    risks = 0

    def add(item: str, value: str, ok: bool | None, note: str = ""):
        nonlocal risks
        rows.append({"item": item, "value": value, "ok": ok, "note": note})
        if ok is False:
            risks += 1

    if not path.exists():
        add("文件存在", "否", False, "路径不存在或不可访问")
        return rows, risks

    st = path.stat()
    add("路径", str(path), True)
    add("大小", f"{st.st_size:,} 字节", True)
    add("权限位", stat.filemode(st.st_mode), True)

    flags = _human_flags(getattr(st, "st_flags", 0))
    add("文件标志", "、".join(flags) if flags else "无", not flags,
        "带 uchg/schg 时 Word 只能另存" if flags else "")

    xattrs = _xattr_list(path)
    has_q = QUARANTINE in xattrs
    add("隔离属性 quarantine", "有" if has_q else "无", not has_q,
        "有 quarantine 时 Word 进「受保护的视图」→ 只读、无法保存" if has_q else "")

    wf, why = _writable_file(path)
    add("文件可写（实测）", why, wf)

    wd, dwhy = _writable_dir(path.parent)
    add("所在目录可写（实测）", dwhy, wd, "Word 保存＝临时文件+替换，目录只读必失败" if not wd else "")

    sandboxed = any(h in str(path) for h in SANDBOX_HINTS)
    add("是否应用私有目录", "是" if sandboxed else "否", not sandboxed,
        "第三方 Word 常无权写入该目录" if sandboxed else "")

    links = _lock_files(path)
    add("Word 属主文件 ~$", "、".join(p.name for p in links) if links else "无", not links,
        "残留 ~$ 会让 Word 以「正被他人锁定」只读打开" if links else "")

    # 卷信息只在「目录实测不可写」时作为成因解释，绝不单独判风险
    # （macOS 根卷 / 是 sealed read-only，但用户数据在 /System/Volumes/Data，按前缀匹配会误报）
    if IS_MAC and not wd:
        try:
            r = subprocess.run(["mount"], capture_output=True, text=True, timeout=10)
            cands = []
            for ln in r.stdout.splitlines():
                if " on " not in ln:
                    continue
                mp = ln.split(" on ")[1].split(" (")[0].strip()
                if mp and (str(path) == mp or str(path).startswith(mp.rstrip("/") + "/")):
                    cands.append((len(mp), mp, ln))
            if cands:
                _, mp, ln = max(cands, key=lambda x: x[0])
                if "read-only" in ln:
                    rows.append({"item": "所在卷", "value": f"只读挂载 {mp}",
                                 "ok": None, "note": "解释目录不可写的原因"})
        except Exception:
            pass

    return rows, risks


def cmd_check(args) -> int:
    total = 0
    for f in args.files:
        p = Path(f).expanduser().resolve()
        rows, risks = check_one(p)
        print(f"\n=== {p} ===")
        for r in rows:
            mark = "OK " if r["ok"] else "!! "
            line = f"  {mark}{r['item']}: {r['value']}"
            if r["note"]:
                line += f"    // {r['note']}"
            print(line)
        if risks:
            print(f"  → 命中 {risks} 项风险，Word 可能「能打开但无法保存」；"
                  f"处置：python3 source_guard.py unlock \"{p}\" --yes")
        else:
            print("  → 未发现让 Word 无法保存的属性")
        total += risks
    return 2 if total else 0


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_prepare(args) -> int:
    src = Path(args.file).expanduser().resolve()
    if not src.is_file():
        print(f"[ERR] 源文件不存在: {src}")
        return 1
    work = Path(args.workdir).expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)
    dst = work / (args.name or src.name)

    digest = md5_of(src)
    shutil.copyfile(src, dst)  # 只复制内容：不复制权限位、xattr、标志
    os.chmod(dst, 0o644)

    manifest = work / ".source_guard.json"
    data = {"source": str(src), "md5": digest, "size": src.stat().st_size,
            "copy": str(dst), "copy_md5": md5_of(dst)}
    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[OK] 已复制到工作区副本: {dst}")
    print(f"     源文件 md5: {digest}")
    print("     后续一律在副本上处理；禁止写回源路径，禁止在源目录生成中间文件。")
    return 0


def cmd_verify(args) -> int:
    src = Path(args.file).expanduser().resolve()
    manifest = Path(args.workdir).expanduser().resolve() / ".source_guard.json"
    if not manifest.is_file():
        print(f"[ERR] 未找到 {manifest}，请先执行 prepare")
        return 1
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if Path(data["source"]).resolve() != src:
        print(f"[ERR] manifest 对应的是另一个源文件: {data['source']}")
        return 1
    now = md5_of(src)
    if now != data["md5"]:
        print("[!!] 源文件已被改动（md5 变化）——本 skill 不应写回源文件，请检查落地步骤")
        print(f"     处理前 {data['md5']}\n     现在   {now}")
        return 2
    print("[OK] 源文件未改动")
    return 0


def cmd_unlock(args) -> int:
    p = Path(args.file).expanduser().resolve()
    if not p.exists():
        print(f"[ERR] 文件不存在: {p}")
        return 1
    skip = {s.strip() for s in (args.skip or "").split(",") if s.strip()}
    actions: list[tuple[str, callable]] = []

    if "quarantine" not in skip and IS_MAC and QUARANTINE in _xattr_list(p):
        actions.append((f"清除 quarantine：xattr -d {QUARANTINE}", lambda: subprocess.run(
            ["xattr", "-d", QUARANTINE, str(p)], check=True, capture_output=True)))

    if "flags" not in skip and IS_MAC and getattr(p.stat(), "st_flags", 0) & (UF_IMMUTABLE | SF_IMMUTABLE):
        actions.append(("清除不可变标志：chflags nouchg / noschg", lambda: subprocess.run(
            ["chflags", "nouchg,noschg", str(p)], check=True, capture_output=True)))

    if "chmod" not in skip and not _writable_file(p)[0]:
        actions.append((f"恢复属主写权限：chmod u+w {p.name}", lambda: os.chmod(p, p.stat().st_mode | stat.S_IWUSR)))

    if "lock" not in skip:
        for lf in _lock_files(p):
            actions.append((f"删除 Word 属主残留 {lf.name}（请先确认 Word 已关闭该文档）",
                            lambda lf=lf: lf.unlink()))

    if not actions:
        print("[OK] 没有需要处置的项")
        return 0

    print("待执行：")
    for i, (desc, _) in enumerate(actions, 1):
        print(f"  {i}. {desc}")
    if not args.yes:
        print("\n[DRY-RUN] 未执行。确认无误后加 --yes 重跑。")
        return 0

    failed = 0
    for desc, fn in actions:
        try:
            fn()
            print(f"[OK] {desc}")
        except Exception as e:
            # v4.2.6：失败不得报成功——否则调用方以为已解锁，继续踩「保存不了」
            print(f"[ERR] {desc} → {e}")
            failed += 1
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="源文件「占用/无法保存」防护")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="检测源文件为何无法保存")
    c.add_argument("files", nargs="+")
    c.set_defaults(func=cmd_check)

    pr = sub.add_parser("prepare", help="复制为工作区副本（只读源文件）")
    pr.add_argument("file")
    pr.add_argument("--workdir", required=True)
    pr.add_argument("--name")
    pr.set_defaults(func=cmd_prepare)

    v = sub.add_parser("verify", help="校验源文件在处理过程中未被改动")
    v.add_argument("file")
    v.add_argument("--workdir", required=True)
    v.set_defaults(func=cmd_verify)

    u = sub.add_parser("unlock", help="处置风险项（默认 dry-run）")
    u.add_argument("file")
    u.add_argument("--yes", action="store_true")
    u.add_argument("--skip", default="", help="跳过项，逗号分隔：quarantine,flags,chmod,lock")
    u.set_defaults(func=cmd_unlock)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

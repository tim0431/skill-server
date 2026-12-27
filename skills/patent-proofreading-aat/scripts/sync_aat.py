#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_aat.py —— 主技能 patent-proofreading 与 AAT 分支 patent-proofreading-aat 双向同步工具

自动识别两种目录布局（也可 --main / --aat 显式指定）：
  1) 服务器双仓库布局：/opt/skill-server/src/proofreading/skill/patent-proofreading
                    ↔ /opt/skill-server/src/portal/skills/patent-proofreading-aat
  2) 本机兄弟目录布局：<parent>/patent-proofreading ↔ <parent>/patent-proofreading-aat

分叉文件（SKILL.md / scripts/finalize_report.py / scripts/merge_issues.py）与 AAT 专属文件
（scripts/aat_prepare.py）永不自动覆盖；其余共享文件基于 .sync_aat_state.json 三方哈希基线双向同步。
默认 dry-run，加 --apply 执行。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import shutil
import sys
from pathlib import Path

STATE_FILE = ".sync_aat_state.json"
AAT_ONLY = {"scripts/aat_prepare.py"}
MAIN_ONLY: set[str] = set()
DIVERGENT = {"SKILL.md", "scripts/finalize_report.py", "scripts/merge_issues.py"}
IGNORE_DIRS = {"__pycache__", ".git", ".ruff_cache", ".pytest_cache", ".mypy_cache"}
IGNORE_FILES = {".DS_Store", STATE_FILE}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def scan_dir(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(root).parts
        if any(part in IGNORE_DIRS for part in rel_parts[:-1]):
            continue
        if p.name in IGNORE_FILES or p.name.endswith(".pyc"):
            continue
        out[p.relative_to(root).as_posix()] = sha256_file(p)
    return out


def detect_dirs(main_arg: str | None, aat_arg: str | None) -> tuple[Path, Path]:
    here_skill = Path(__file__).resolve().parent.parent
    srv_main = Path("/opt/skill-server/src/proofreading/skill/patent-proofreading")
    srv_aat = Path("/opt/skill-server/src/portal/skills/patent-proofreading-aat")

    if main_arg:
        main_dir = Path(main_arg).expanduser().resolve()
    elif here_skill.name == "patent-proofreading":
        main_dir = here_skill
    elif (here_skill.parent / "patent-proofreading").is_dir():
        main_dir = here_skill.parent / "patent-proofreading"
    else:
        main_dir = srv_main

    if aat_arg:
        aat_dir = Path(aat_arg).expanduser().resolve()
    elif here_skill.name == "patent-proofreading-aat":
        aat_dir = here_skill
    elif (here_skill.parent / "patent-proofreading-aat").is_dir():
        aat_dir = here_skill.parent / "patent-proofreading-aat"
    else:
        aat_dir = srv_aat

    return main_dir, aat_dir


def load_baseline(main_dir: Path, aat_dir: Path) -> dict:
    cands = []
    for d in (main_dir, aat_dir):
        sf = d / STATE_FILE
        if sf.is_file():
            try:
                data = json.loads(sf.read_text(encoding="utf-8"))
                cands.append((data.get("updated_at") or "", data))
            except Exception:
                pass
    if not cands:
        return {"updated_at": "", "files": {}, "divergent": {}}
    cands.sort(key=lambda x: x[0], reverse=True)
    return cands[0][1]


def save_baseline(main_dir: Path, aat_dir: Path, main_files: dict[str, str], aat_files: dict[str, str]) -> None:
    shared = {}
    for rel in sorted(set(main_files) & set(aat_files)):
        if rel in DIVERGENT or rel in AAT_ONLY or rel in MAIN_ONLY:
            continue
        if main_files[rel] == aat_files[rel]:
            shared[rel] = main_files[rel]
    div = {rel: {"main": main_files.get(rel), "aat": aat_files.get(rel)} for rel in sorted(DIVERGENT)}
    payload = {
        "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "shared_count": len(shared),
        "files": shared,
        "divergent": div,
    }
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    for d in (main_dir, aat_dir):
        (d / STATE_FILE).write_text(raw, encoding="utf-8")


def copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def plan_sync(main_files: dict[str, str], aat_files: dict[str, str], baseline: dict,
              direction: str, prefer: str | None, propagate_deletes: bool) -> dict:
    base_files: dict[str, str] = baseline.get("files") or {}
    base_div: dict[str, dict] = baseline.get("divergent") or {}
    plan = {
        "main_to_aat": [], "aat_to_main": [],
        "delete_in_aat": [], "delete_in_main": [],
        "delete_warnings": [], "conflicts": [],
        "divergent_alerts": [], "unchanged": 0,
    }
    for rel in sorted(DIVERGENT):
        mh, ah = main_files.get(rel), aat_files.get(rel)
        prev = base_div.get(rel) or {}
        pm, pa = prev.get("main"), prev.get("aat")
        if pm or pa:
            m_chg, a_chg = mh != pm, ah != pa
            if m_chg and not a_chg:
                plan["divergent_alerts"].append({"file": rel, "status": "main_changed_only",
                                                 "hint": "主技能已改动而 AAT 未变，请核对是否同步"})
            elif a_chg and not m_chg:
                plan["divergent_alerts"].append({"file": rel, "status": "aat_changed_only",
                                                 "hint": "AAT 已改动而主技能未变，请核对是否回流"})
            elif m_chg and a_chg:
                plan["divergent_alerts"].append({"file": rel, "status": "both_changed",
                                                 "hint": "两侧均有改动（分叉文件不自动覆盖）"})

    for rel in sorted(set(main_files) | set(aat_files)):
        if rel in DIVERGENT or rel in AAT_ONLY or rel in MAIN_ONLY:
            continue
        mh, ah, bh = main_files.get(rel), aat_files.get(rel), base_files.get(rel)
        if mh == ah:
            plan["unchanged"] += 1
            continue
        if direction == "main2aat":
            if mh is not None:
                plan["main_to_aat"].append(rel)
            elif ah is not None:
                (plan["delete_in_aat"].append(rel) if propagate_deletes else
                 plan["delete_warnings"].append({"file": rel, "side": "aat", "hint": "仅 AAT 存在；加 --propagate-deletes 可删"}))
            continue
        if direction == "aat2main":
            if ah is not None:
                plan["aat_to_main"].append(rel)
            elif mh is not None:
                (plan["delete_in_main"].append(rel) if propagate_deletes else
                 plan["delete_warnings"].append({"file": rel, "side": "main", "hint": "仅主技能存在；加 --propagate-deletes 可删"}))
            continue
        if mh is not None and ah is None:
            if bh is None:
                plan["main_to_aat"].append(rel)
            elif mh == bh:
                (plan["delete_in_main"].append(rel) if propagate_deletes else
                 plan["delete_warnings"].append({"file": rel, "side": "main", "hint": "AAT 侧已删除；加 --propagate-deletes 同步删除"}))
            else:
                if prefer == "main":
                    plan["main_to_aat"].append(rel)
                elif prefer == "aat" and propagate_deletes:
                    plan["delete_in_main"].append(rel)
                else:
                    plan["conflicts"].append({"file": rel, "reason": "主技能已修改，AAT 已删除"})
            continue
        if ah is not None and mh is None:
            if bh is None:
                plan["aat_to_main"].append(rel)
            elif ah == bh:
                (plan["delete_in_aat"].append(rel) if propagate_deletes else
                 plan["delete_warnings"].append({"file": rel, "side": "aat", "hint": "主技能侧已删除；加 --propagate-deletes 同步删除"}))
            else:
                if prefer == "aat":
                    plan["aat_to_main"].append(rel)
                elif prefer == "main" and propagate_deletes:
                    plan["delete_in_aat"].append(rel)
                else:
                    plan["conflicts"].append({"file": rel, "reason": "AAT 已修改，主技能已删除"})
            continue
        if bh is not None and ah == bh and mh != bh:
            plan["main_to_aat"].append(rel)
        elif bh is not None and mh == bh and ah != bh:
            plan["aat_to_main"].append(rel)
        else:
            if prefer == "main":
                plan["main_to_aat"].append(rel)
            elif prefer == "aat":
                plan["aat_to_main"].append(rel)
            else:
                plan["conflicts"].append({"file": rel, "reason": "两侧均已修改" if bh else "尚无基线且两侧不同"})
    return plan


def main() -> int:
    ap = argparse.ArgumentParser(description="patent-proofreading ↔ patent-proofreading-aat 双向同步")
    ap.add_argument("--main", default=None)
    ap.add_argument("--aat", default=None)
    ap.add_argument("--direction", choices=["auto", "main2aat", "aat2main"], default="auto")
    ap.add_argument("--prefer", choices=["main", "aat"], default=None)
    ap.add_argument("--propagate-deletes", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--init-baseline", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    main_dir, aat_dir = detect_dirs(args.main, args.aat)
    if not main_dir.is_dir() or not aat_dir.is_dir():
        print(f"错误：目录不存在 main={main_dir} aat={aat_dir}", file=sys.stderr)
        return 1
    main_files, aat_files = scan_dir(main_dir), scan_dir(aat_dir)
    baseline = load_baseline(main_dir, aat_dir)
    if args.init_baseline:
        save_baseline(main_dir, aat_dir, main_files, aat_files)
        print(f"✓ 已初始化同步基线：{main_dir / STATE_FILE} & {aat_dir / STATE_FILE}")
        return 0
    plan = plan_sync(main_files, aat_files, baseline, args.direction, args.prefer, args.propagate_deletes)
    applied = False
    if args.apply and not args.status:
        if plan["conflicts"]:
            print(f"❌ 存在 {len(plan['conflicts'])} 处双向冲突，已中止执行", file=sys.stderr)
            for c in plan["conflicts"]:
                print(f"   - {c['file']} ({c['reason']})", file=sys.stderr)
            return 2
        for rel in plan["main_to_aat"]:
            copy_file(main_dir / rel, aat_dir / rel)
        for rel in plan["aat_to_main"]:
            copy_file(aat_dir / rel, main_dir / rel)
        for rel in plan["delete_in_aat"]:
            (aat_dir / rel).unlink(missing_ok=True)
        for rel in plan["delete_in_main"]:
            (main_dir / rel).unlink(missing_ok=True)
        save_baseline(main_dir, aat_dir, scan_dir(main_dir), scan_dir(aat_dir))
        applied = True

    out = {"mode": "apply" if applied else "dry_run", "direction": args.direction,
           "main": str(main_dir), "aat": str(aat_dir), "has_baseline": bool(baseline.get("files")), **plan}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        tag = "已执行同步" if applied else "预览（dry-run，加 --apply 执行）"
        print(f"=== patent-proofreading ↔ patent-proofreading-aat [{tag}] ===")
        print(f"方向: {args.direction} | 基线: {'有' if out['has_baseline'] else '无'} | 已一致共享文件: {plan['unchanged']}")
        for label, key, sym in (("→ 主技能 → AAT", "main_to_aat", "+"), ("← AAT → 主技能", "aat_to_main", "+"),
                                ("× 在 AAT 删除", "delete_in_aat", "-"), ("× 在主技能删除", "delete_in_main", "-")):
            if plan[key]:
                print(f"\n{label} ({len(plan[key])}):")
                for f in plan[key]:
                    print(f"  {sym} {f}")
        if plan["conflicts"]:
            print(f"\n❌ 双向冲突 ({len(plan['conflicts'])}):")
            for c in plan["conflicts"]:
                print(f"  ! {c['file']} — {c['reason']}")
        if plan["divergent_alerts"]:
            print("\nℹ️ 分叉文件变动提示（不自动覆盖）:")
            for a in plan["divergent_alerts"]:
                print(f"  ~ {a['file']} [{a['status']}] — {a['hint']}")
        if not any(plan[k] for k in ("main_to_aat", "aat_to_main", "delete_in_aat", "delete_in_main", "conflicts")):
            print("\n✅ 共享文件已完全同步。")
    return 2 if plan["conflicts"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

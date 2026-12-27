#!/usr/bin/env python3
"""SKILL.md 文档层健康检查（纯 stdlib，pyyaml 可选）。"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

EXTERNAL_SCRIPTS = {
    "oa_cited_download.py",
    "patsnap.py",
    "aat_prepare.py",
    "runner.py",
    "agents.py",
    "ai_review.py",
    "proofread_tasks.py",
    "server.py",
}
SIZE_WARN_BYTES = 65 * 1024
VERSION_TABLE_HEADING = "## 版本历史"

STRICT = False
errors: list[str] = []
warns: list[str] = []


def err(msg: str) -> None:
    errors.append(msg)


def warn(msg: str) -> None:
    warns.append(msg)


def check_frontmatter(text: str) -> None:
    if not text.startswith("---\n"):
        (err if STRICT else warn)("frontmatter：文件未以 '---' 开头")
        return
    end = text.find("\n---\n", 3)
    if end < 0:
        err("frontmatter：找不到结束的 '---' 分隔符")
        return
    fm = text[4:end + 1]
    try:
        import yaml  # type: ignore
    except ImportError:
        _frontmatter_heuristic(fm)
        return
    try:
        data = yaml.safe_load(fm)
    except Exception as exc:  # noqa: BLE001
        err(f"frontmatter：YAML 解析失败 —— {type(exc).__name__}: {exc}")
        return
    if not isinstance(data, dict):
        err("frontmatter：解析结果不是映射（mapping）")
        return
    for key in ("name", "description", "version"):
        if key not in data:
            (err if STRICT else warn)(f"frontmatter：缺少字段 `{key}`")
    ver = data.get("version")
    if ver is not None and not re.fullmatch(r"\d+(\.\d+)*", str(ver)):
        warn(f"frontmatter：version 值 `{ver}` 不是纯数字点分版本号")


def _frontmatter_heuristic(fm: str) -> None:
    for i, line in enumerate(fm.split("\n"), start=1):
        if not line or line.startswith((" ", "-", "#")) or ": " not in line:
            continue
        _, _, value = line.partition(": ")
        if ": " in value:
            err(f"frontmatter：L{i} 的标量值内含 ASCII ': '（YAML 非法）")


def check_code_fences(text: str, label: str = "SKILL.md") -> None:
    in_fence, open_line = False, 0
    for idx, raw in enumerate(text.splitlines(), start=1):
        s = raw.strip()
        if s.startswith(">"):
            continue
        if s.startswith("```"):
            if not in_fence:
                in_fence, open_line = True, idx
            else:
                in_fence, open_line = False, 0
    if in_fence:
        err(f"{label}：第 {open_line} 行开启的 ``` 代码块未闭合")


def check_personal_paths(text: str, label: str = "SKILL.md") -> None:
    hits = re.findall(r"(?:/Users/[A-Za-z0-9_.-]+/|[A-Za-z]:\\Users\\[^\s`\"']+)", text)
    if hits:
        (err if STRICT else warn)(f"{label}：存在个人本机绝对路径：{', '.join(sorted(set(hits))[:5])}")


def check_version_table(text: str, skill_dir: Path | None = None) -> None:
    table_text, source_label = None, "SKILL.md"
    if VERSION_TABLE_HEADING in text:
        section = text.split(VERSION_TABLE_HEADING, 1)[1]
        if any(re.match(r"^\|\s*(\*\*|≤|\d)", ln) for ln in section.split("\n")):
            table_text = section
    if table_text is None and skill_dir is not None:
        cl = skill_dir / "references" / "changelog.md"
        if cl.is_file():
            table_text, source_label = cl.read_text(encoding="utf-8"), "references/changelog.md"
    if table_text is None:
        return
    rows = [ln for ln in table_text.split("\n") if re.match(r"^\|\s*(\*\*|≤|\d)", ln)]
    versions: list[str] = []
    for ln in rows:
        pipes = len(re.findall(r"(?<!\\)\|", ln))
        if pipes != 4:
            err(f"版本历史表（{source_label}）：某行 {pipes} 个竖线（应为 4）→ {ln[:70]}...")
        cell = ln.split("|")[1] if pipes else ""
        m = re.search(r"\*\*([^*]+)\*\*", cell)
        if m:
            versions.append(m.group(1).strip())
    dup = sorted({v for v in versions if versions.count(v) > 1})
    if dup:
        err(f"版本历史表（{source_label}）：存在未消歧的重号 → {', '.join(dup)}")
    norm = [re.sub(r"〔[^〕]*〕", "", v) for v in versions]
    nums = [tuple(int(x) for x in v.split(".")) for v in norm if re.fullmatch(r"[\d.]+", v)]
    if nums != sorted(nums, reverse=True):
        warn(f"版本历史表（{source_label}）：未按版本号降序排列")


def check_script_refs(text: str, skill_dir: Path) -> None:
    scripts_dir = skill_dir / "scripts"
    if not scripts_dir.is_dir():
        return
    have = {p.name for p in scripts_dir.rglob("*.py")} | EXTERNAL_SCRIPTS
    combined = text
    idx_md = skill_dir / "references" / "scripts" / "INDEX.md"
    if idx_md.is_file():
        combined += "\n" + idx_md.read_text(encoding="utf-8")
    refs = set(re.findall(r"\b([a-z][a-z0-9_]*\.py)\b", combined))
    missing = sorted(refs - have)
    if missing:
        err(f"引用了不存在的脚本（且不在白名单）：{', '.join(missing)}")
    orphans = sorted(p.name for p in scripts_dir.glob("*.py")
                     if p.name not in refs and p.name != Path(__file__).name)
    if orphans:
        (err if STRICT else warn)(f"scripts/ 中存在未被 SKILL.md 或 INDEX.md 引用的脚本：{', '.join(orphans)}")


def check_size(skill_dir: Path) -> None:
    skill_md = skill_dir / "SKILL.md"
    if skill_md.is_file():
        size = skill_md.stat().st_size
        print(f"  SKILL.md {size / 1024:.1f}KB（预算 ≤ {SIZE_WARN_BYTES // 1024}KB）")
        if size > SIZE_WARN_BYTES:
            (err if STRICT else warn)(f"SKILL.md {size / 1024:.1f}KB 超过 {SIZE_WARN_BYTES // 1024}KB 预算")


def check_key_references(skill_dir: Path) -> None:
    for rel in ("references/oa-mode.md", "references/reading-methods.md",
                "references/source-guard.md", "references/scripts/INDEX.md"):
        p = skill_dir / rel
        if p.is_file():
            txt = p.read_text(encoding="utf-8")
            check_code_fences(txt, label=rel)
            check_personal_paths(txt, label=rel)


def main() -> int:
    ap = argparse.ArgumentParser(description="SKILL.md 文档层健康检查")
    ap.add_argument("--skill-dir", default=None)
    ap.add_argument("--file", default=None)
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()
    global STRICT
    STRICT = args.strict
    if args.file:
        target = Path(args.file).expanduser().resolve()
        text = target.read_text(encoding="utf-8")
        check_frontmatter(text)
        check_code_fences(text, label=target.name)
        check_personal_paths(text, label=target.name)
        check_version_table(text)
    else:
        skill_dir = (Path(args.skill_dir).expanduser().resolve() if args.skill_dir
                     else Path(__file__).resolve().parent.parent)
        skill_md = skill_dir / "SKILL.md"
        text = skill_md.read_text(encoding="utf-8")
        print(f"检查 {skill_md}")
        check_frontmatter(text)
        check_code_fences(text, label="SKILL.md")
        check_personal_paths(text, label="SKILL.md")
        check_version_table(text, skill_dir)
        check_script_refs(text, skill_dir)
        check_size(skill_dir)
        check_key_references(skill_dir)
    for e in errors:
        print(f"  ❌ ERROR  {e}")
    for w in warns:
        print(f"  ⚠️  WARN   {w}")
    if errors:
        print(f"\n结果：{len(errors)} 个 ERROR / {len(warns)} 个 WARN")
        return 1
    if warns:
        print(f"\n结果：通过（{len(warns)} 个 WARN）")
        return 2
    print("\n结果：全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())

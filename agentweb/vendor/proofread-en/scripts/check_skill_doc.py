#!/usr/bin/env python3
"""SKILL.md 文档层健康检查（纯 stdlib，pyyaml 可选）。

校验项（对应 v3.2.9 修复的两类真实缺陷）：
  1. frontmatter 可被 YAML 解析 —— v3.2.8 在 summary 写入 `run_in_background: true`，
     其中「ASCII 冒号 + 空格」是 YAML plain scalar 的非法序列，导致整个 frontmatter
     解析崩溃（name/version/summary/description 全部读不出来）。
  2. 版本历史表结构 —— v3.2.3 那行末尾缺换行，把下一行整段吞进同一行（该行 8 个竖线、
     正常 4 个），使被吞条目在渲染时静默丢失。
  3. 版本号无重号 —— 并行分支各自发版会产生同号条目（本 skill 用 〔MM-DD〕 标记消歧）。
  4. 引用的脚本确实存在（外部依赖与已归档脚本走白名单）。
  5. 体积预算 —— SKILL.md 与归档文件的体量提示。

用法：
    python3 scripts/check_skill_doc.py                    # 检查本 skill
    python3 scripts/check_skill_doc.py --skill-dir <路径>
    python3 scripts/check_skill_doc.py --file <某个 SKILL.md>   # 仅做 frontmatter + 表格检查

分级：ERROR = 确定损坏（frontmatter 解析失败、表格竖线数异常、版本号重号、脚本引用缺失）；
      WARN = 惯例偏离（缺 name/description/version、无 frontmatter、未降序、体积超预算等）。
      加 `--strict` 可把惯例偏离也升为 ERROR。

退出码：0 = 全部通过；1 = 存在 ERROR；2 = 仅 WARN。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# 允许「引用了但不在本 skill 的 scripts/ 内」的脚本
EXTERNAL_SCRIPTS = {
    "oa_cited_download.py",   # 来自 patent-cited-docs-patsnap
    "smart_chunk.py",         # v2.6.0 起废弃，已归档至 scripts/_archive/
    "patsnap.py",             # 来自 patsnap-search（SKILL.md 以完整路径引用，非本 skill 文件）
    # 网页工具层（部署在 /opt/skill-server/agentweb/vendor/proofread-en/，不在本 skill 包内）。
    # 它 import 本目录下的脚本，故改脚本口径必须同步改它——v3.3.0 的权项标记
    # 统一即因 runner.py 长期用旧口径而中文权项切 0 项。
    # agents.py 是同一层：runner.py 的编排层（B 的提示词与 JSON 契约都写在这里），
    # v3.3.10 的「回原文核证」两趟机制必须改它才生效——口径一致性问题同 runner.py。
    "runner.py",
    "agents.py",
    "ai_review.py",
    "proofread_tasks.py",
    "server.py",
}
SIZE_WARN_BYTES = 200 * 1024      # SKILL.md 超过此值提示下沉
VERSION_TABLE_HEADING = "## 版本历史"

# ERROR = 确定损坏（平台读不出元数据 / 内容被静默丢弃）；WARN = 惯例偏离。
# --strict 把「惯例偏离」也升为 ERROR。
STRICT = False

errors: list[str] = []
warns: list[str] = []


def err(msg: str) -> None:
    errors.append(msg)


def warn(msg: str) -> None:
    warns.append(msg)


# ---------------------------------------------------------------- frontmatter
def check_frontmatter(text: str) -> None:
    if not text.startswith("---\n"):
        (err if STRICT else warn)(
            "frontmatter：文件未以 '---' 开头（无 frontmatter 的 skill 无法被平台读取元数据）")
        return
    end = text.find("\n---\n", 3)
    if end < 0:
        err("frontmatter：找不到结束的 '---' 分隔符")
        return
    fm = text[4:end + 1]

    try:
        import yaml  # type: ignore
    except ImportError:
        warn("frontmatter：未安装 pyyaml，退化为启发式检查（建议 `pip install pyyaml` 后复检）")
        _frontmatter_heuristic(fm)
        return

    try:
        data = yaml.safe_load(fm)
    except Exception as exc:  # noqa: BLE001
        line = getattr(getattr(exc, "problem_mark", None), "line", None)
        col = getattr(getattr(exc, "problem_mark", None), "column", None)
        where = f"（line {line + 1} col {col}）" if line is not None else ""
        err(f"frontmatter：YAML 解析失败 {where} —— {type(exc).__name__}: {exc}")
        _frontmatter_heuristic(fm)
        return

    if not isinstance(data, dict):
        err("frontmatter：解析结果不是映射（mapping）")
        return
    # 分级原则：ERROR = 确定损坏（会导致平台读不出元数据）；WARN = 惯例偏离。
    # name / version / description 属惯例字段而非强制字段，缺失记 WARN，--strict 时升为 ERROR。
    for key in ("name", "description", "version"):
        if key not in data:
            (err if STRICT else warn)(f"frontmatter：缺少字段 `{key}`（惯例字段，--strict 视为错误）")
    ver = data.get("version")
    if ver is not None and not re.fullmatch(r"\d+(\.\d+)*", str(ver)):
        warn(f"frontmatter：version 值 `{ver}` 不是纯数字点分版本号")


def _frontmatter_heuristic(fm: str) -> None:
    """无 pyyaml 时的保守检查：top-level 标量值内不得出现 ASCII ': '。"""
    for i, line in enumerate(fm.split("\n"), start=1):
        if not line or line.startswith((" ", "-", "#")) or ": " not in line:
            continue
        _, _, value = line.partition(": ")
        if ": " in value:
            pos = value.find(": ")
            err(f"frontmatter：L{i} 的标量值内含 ASCII ': '（YAML 非法）"
                f" → ...{value[max(0, pos - 40):pos + 30]}...")


# --------------------------------------------------------------- 版本历史表
def check_version_table(text: str) -> None:
    if VERSION_TABLE_HEADING not in text:
        warn(f"未找到「{VERSION_TABLE_HEADING}」章节，跳过表格检查")
        return

    section = text.split(VERSION_TABLE_HEADING, 1)[1]
    rows = [ln for ln in section.split("\n") if re.match(r"^\|\s*(\*\*|≤|\d)", ln)]
    if not rows:
        warn("版本历史表：该章节下未找到数据行（表格形态可能不同，跳过）")
        return

    versions: list[str] = []
    for ln in rows:
        # GFM 表格中行内代码里的裸竖线同样断格；只统计未被反斜杠转义的竖线
        pipes = len(re.findall(r"(?<!\\)\|", ln))
        if pipes != 4:
            err(f"版本历史表：某行 {pipes} 个竖线（应为 4，行内代码里的竖线需写作 \\|）"
                f" → {ln[:70]}...")
        cell = ln.split("|")[1] if pipes else ""
        m = re.search(r"\*\*([^*]+)\*\*", cell)
        if m:
            versions.append(m.group(1).strip())

    # 重号判定必须用「原始版本串」：带 〔MM-DD〕 标记者本身就是消歧后的唯一标识，
    # 若先剥掉标记再比对，会把已正确消歧的条目误报为重号。
    dup = sorted({v for v in versions if versions.count(v) > 1})
    if dup:
        err(f"版本历史表：存在未消歧的重号 → {', '.join(dup)}"
            f"（并行分支请加 〔MM-DD〕 之类的区分标记）")

    # 排序检查用剥掉标记的版本号
    norm = [re.sub(r"〔[^〕]*〕", "", v) for v in versions]
    nums = [tuple(int(x) for x in v.split(".")) for v in norm if re.fullmatch(r"[\d.]+", v)]
    if nums != sorted(nums, reverse=True):
        warn("版本历史表：未按版本号降序排列")


# ------------------------------------------------------------------ 脚本引用
def check_script_refs(text: str, skill_dir: Path) -> None:
    scripts_dir = skill_dir / "scripts"
    if not scripts_dir.is_dir():
        warn("未找到 scripts/ 目录，跳过脚本引用检查")
        return

    have = {p.name for p in scripts_dir.rglob("*.py")} | EXTERNAL_SCRIPTS
    refs = set(re.findall(r"\b([a-z][a-z0-9_]*\.py)\b", text))
    missing = sorted(refs - have)
    if missing:
        err(f"引用了不存在的脚本（且不在白名单）：{', '.join(missing)}")

    orphans = sorted(
        p.name for p in scripts_dir.glob("*.py")
        if p.name not in refs and p.name != Path(__file__).name
    )
    if orphans:
        warn(f"scripts/ 中存在未被 SKILL.md 引用的脚本（可能是孤儿，建议归档）："
             f"{', '.join(orphans)}")


# -------------------------------------------------------------------- 体积
def check_size(skill_dir: Path) -> None:
    skill_md = skill_dir / "SKILL.md"
    if skill_md.is_file():
        size = skill_md.stat().st_size
        if size > SIZE_WARN_BYTES:
            warn(f"SKILL.md {size / 1024:.0f}KB 超过 {SIZE_WARN_BYTES // 1024}KB 预算，"
                 f"建议把老旧版本条目下沉至 references/changelog-archive.md")
    archive = skill_dir / "references" / "changelog-archive.md"
    if archive.is_file():
        print(f"  changelog-archive.md {archive.stat().st_size / 1024:.0f}KB")


def main() -> int:
    ap = argparse.ArgumentParser(description="SKILL.md 文档层健康检查")
    ap.add_argument("--skill-dir", default=None, help="skill 根目录（默认取本脚本的上级目录）")
    ap.add_argument("--file", default=None, help="只检查指定的 SKILL.md")
    ap.add_argument("--strict", action="store_true",
                    help="把惯例偏离（缺 name/description/version、无 frontmatter）也判为 ERROR")
    args = ap.parse_args()

    global STRICT
    STRICT = args.strict

    if args.file:
        target = Path(args.file).expanduser().resolve()
        if not target.is_file():
            print(f"文件不存在：{target}", file=sys.stderr)
            return 1
        text = target.read_text(encoding="utf-8")
        print(f"检查 {target}")
        check_frontmatter(text)
        check_version_table(text)
    else:
        skill_dir = (Path(args.skill_dir).expanduser().resolve() if args.skill_dir
                     else Path(__file__).resolve().parent.parent)
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            print(f"未找到 {skill_md}", file=sys.stderr)
            return 1
        text = skill_md.read_text(encoding="utf-8")
        print(f"检查 {skill_md}")
        check_frontmatter(text)
        check_version_table(text)
        check_script_refs(text, skill_dir)
        check_size(skill_dir)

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

#!/usr/bin/env python3
"""金标回归：改流程/改模板前后跑一遍，退化即失败（退出码 1）。

覆盖三件确定性的事（不调用模型，成本 0）：
  1. 六栏映射：给定 fixture 的 issues + ranking，报告数据里的 bucket 计数必须与 expected 一致；
  2. 旧口径清零：报告里不得再出现 filterIssues('A'/'B'/'C') 这类分级入口；
  3. 模板完整性：六栏 chip 数量必须为 6。

用法：
    python3 scripts/golden_check.py            # 全部 fixture
    python3 scripts/golden_check.py --case g1
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
GOLDEN = SKILL / 'golden' / 'cases'
TEMPLATE = SKILL / 'assets' / 'report_template.html'
BUCKETS = ['高影响 · 高确信', '高影响 · 中确信', '高影响 · 低确信', '低影响', '已被否定', '原文待确认']


def run_case(case_dir: Path) -> list[str]:
    errs: list[str] = []
    exp = json.loads((case_dir / 'expected.json').read_text(encoding='utf-8'))
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / 'rd.json'
        cmd = [sys.executable, str(HERE / 'build_review_data.py'),
               '--case-no', case_dir.name,
               '--src', str(case_dir / 'src.txt'),
               '--trans', str(case_dir / 'trans.txt'),
               '--spec-issues', str(case_dir / 'issues.json'),
               '--claim-issues', str(case_dir / 'issues_empty.json'),
               '--ranking', str(case_dir / 'ranking.json'),
               '-o', str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            return [f'build_review_data 失败：{r.stderr.strip()[-300:]}']
        data = json.loads(out.read_text(encoding='utf-8'))

    counts: dict[str, int] = {}
    for sec in data.get('sections', []):
        for key in ('paragraphs', 'claims'):
            for item in sec.get(key) or []:
                for iss in item.get('issues') or []:
                    title = iss.get('bucket_title') or '未排序'
                    counts[title] = counts.get(title, 0) + 1
    want = exp.get('bucket_counts') or {}
    for name, n in want.items():
        got = counts.get(name, 0)
        if got != n:
            errs.append(f'bucket「{name}」期望 {n}，实得 {got}（全部：{counts}）')
    if any(iss.get('bucket') == '' for sec in data.get('sections', [])
           for key in ('paragraphs', 'claims') for item in sec.get(key) or []
           for iss in item.get('issues') or []):
        errs.append('存在 bucket 为空的条目（ranking 未匹配）')
    return errs


def check_template() -> list[str]:
    errs: list[str] = []
    tpl = TEMPLATE.read_text(encoding='utf-8')
    for legacy in ("filterIssues('A')", "filterIssues('B')", "filterIssues('C')",
                   'stat-A', 'stat-B', 'stat-C'):
        if legacy in tpl:
            errs.append(f'模板仍残留旧分级入口：{legacy}')
    chips = len(re.findall(r'class="bucket-chip"', tpl))
    if chips != 6:
        errs.append(f'六栏 chip 数量应为 6，实得 {chips}')
    for name in BUCKETS:
        if name not in tpl:
            errs.append(f'模板缺少栏名：{name}')
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--case', default=None, help='只跑指定 fixture')
    args = ap.parse_args()
    cases = sorted(p for p in GOLDEN.iterdir() if p.is_dir()) if GOLDEN.is_dir() else []
    if args.case:
        cases = [c for c in cases if c.name == args.case]
    if not cases:
        print('没有可用 fixture'); return 1
    failed = 0
    for c in cases:
        errs = run_case(c)
        tag = '✅' if not errs else '❌'
        print(f'{tag} 六栏映射：{c.name}')
        for e in errs:
            print('   -', e)
        failed += 1 if errs else 0
    terrs = check_template()
    print(('✅' if not terrs else '❌') + ' 模板口径（无 A/B/C 入口、六栏齐备）')
    for e in terrs:
        print('   -', e)
    failed += 1 if terrs else 0
    print(f'\n金标回归：{"通过" if not failed else "失败 %d 项" % failed}')
    return 0 if not failed else 1


if __name__ == '__main__':
    raise SystemExit(main())

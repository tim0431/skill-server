#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""diff_claims.py — 双源权利要求 diff

职责：把智慧芽调取落盘的权利要求（md）与用户上传的权利要求文件逐条对齐比对，
为「第零步-1.6 版本确认」提供事实材料。

判定规则：
  1. 两侧均用 split_claims.parse_claims 严格解析（确定性解析）；任一侧结构异常
     （重号/倒序/括号失衡）→ 退出 2，不产出结论。
  2. 按权项号对齐；编号集合不一致 → 记为 only_in_*。
  3. --ratio 只允许 1.0（严格）或显式降级为非严格：
     - 严格模式（默认，ratio=1.0）：只有归一化后完全一致才记 same；
     - 非严格模式（ratio<1.0）：**绝不返回 same**，近似项记为 near_same，
       完全一致项记为 same_unverified；两种情况都不构成一致性结论，退出 1。
  4. 版本差异是「人工版本确认」事项（调错专利 / 用户上传的是修改稿 / 版本不符），
     本工具不做自动结论，只列事实。

用法：
  python diff_claims.py <智慧芽落盘md> <用户上传文件> [--out diff.json] [--ratio 0.98]

输出：控制台摘要 + JSON 报告。退出码：0 仅当严格模式下两侧逐字一致；
      1 存在差异或处于非严格模式；2 输入/结构错误。
"""
import argparse
import difflib
import json
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from split_claims import InputError, parse_claims_ex  # noqa: E402

EXIT_OK, EXIT_DEFECT, EXIT_INPUT = 0, 1, 2

RULE = ('存在差异属「人工版本确认」事项（是否调错专利 / 用户上传是否为修改稿 / 版本是否相符），'
        '本工具只列事实、不做自动结论；版本未经人工确认前禁止进入特征对比。')
NONSTRICT_RULE = ('非严格模式（ratio<1.0）只用于定位近似差异，绝不作为一致性结论；'
                  '近似项一律记为未确认，须人工逐条核对。')


def norm(s: str) -> str:
    s = unicodedata.normalize('NFKC', s)
    return ''.join(s.split())


def first_diff(a: str, b: str):
    """首个差异点上下文（各取差异位置前后 20 字）。"""
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    lo = max(0, i - 20)
    return f'位置{i}: 智慧芽版「…{a[lo:i + 20]}…」 vs 用户版「…{b[lo:i + 20]}…」'


def _read_claims(path: Path, label: str):
    text = path.read_text(encoding='utf-8-sig', errors='replace')
    claims, issues = parse_claims_ex(text)
    if issues:
        raise InputError(f'{label} 权利要求结构异常，拒绝比对: {path.name} → ' + '; '.join(issues))
    if not claims:
        raise InputError(f'{label} 未解析到权利要求: {path.name}')
    return dict(claims)


def _main() -> int:
    ap = argparse.ArgumentParser(description='双源权利要求 diff：智慧芽落盘 vs 用户上传')
    ap.add_argument('patsnap_file', help='智慧芽调取落盘的权利要求 md')
    ap.add_argument('user_file', help='用户上传的权利要求文件（md/txt）')
    ap.add_argument('--out', help='报告输出 JSON 路径（默认用户文件同目录 claims_diff.json）')
    ap.add_argument('--ratio', type=float, default=1.0,
                    help='1.0（默认，严格）或 <1.0 显式降级为非严格（非严格不得判定一致）')
    args = ap.parse_args()

    pa, pu = Path(args.patsnap_file), Path(args.user_file)
    for p in (pa, pu):
        if not p.is_file():
            raise InputError(f'文件不存在 {p}')
    if pa.resolve() == pu.resolve():
        raise InputError('两个输入是同一文件，无需 diff')

    if args.ratio != 1.0:
        if not (0.0 < args.ratio < 1.0):
            raise InputError(f'--ratio 只允许 1.0 或 (0,1) 区间内的降级阈值，收到 {args.ratio}')
    strict = args.ratio == 1.0

    out_path = Path(args.out) if args.out else pu.parent / 'claims_diff.json'
    for i in (pa, pu):
        if out_path.resolve() == i.resolve():
            raise InputError(f'输出路径与输入文件相同，拒绝覆盖输入: {out_path}')

    ca = _read_claims(pa, '智慧芽版')
    cu = _read_claims(pu, '用户版')

    results, n_same, n_near = [], 0, 0
    for no in sorted(set(ca) | set(cu)):
        if no not in ca:
            results.append({'claim': no, 'verdict': 'only_in_user',
                            'detail': '仅用户上传版含此权利要求'})
            continue
        if no not in cu:
            results.append({'claim': no, 'verdict': 'only_in_patsnap',
                            'detail': '仅智慧芽版含此权利要求'})
            continue
        na, nu = norm(ca[no]), norm(cu[no])
        ratio = difflib.SequenceMatcher(None, na, nu).ratio()
        if na == nu:
            if strict:
                results.append({'claim': no, 'verdict': 'same', 'ratio': 1.0})
                n_same += 1
            else:
                results.append({'claim': no, 'verdict': 'same_unverified', 'ratio': 1.0,
                                'detail': '逐字一致，但非严格模式下不作为一致性结论'})
                n_near += 1
        elif not strict and ratio >= args.ratio:
            results.append({'claim': no, 'verdict': 'near_same', 'ratio': round(ratio, 4),
                            'detail': '近似但非逐字一致，未确认；' + first_diff(na, nu)})
            n_near += 1
        else:
            results.append({'claim': no, 'verdict': 'diff', 'ratio': round(ratio, 4),
                            'detail': first_diff(na, nu)})

    n_diff = sum(1 for r in results if r['verdict'] != 'same')
    verified = strict and n_diff == 0
    out = {
        'summary': {
            'patsnap_claims': len(ca), 'user_claims': len(cu),
            'same': n_same, 'near_same': n_near, 'any_difference': n_diff,
            'strict_mode': strict, 'ratio': args.ratio,
            'verified': verified,
            'manual_confirmation_required': not verified,
        },
        'results': results,
        'rule': RULE + ('' if strict else ' ' + NONSTRICT_RULE),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')

    print(f'patsnap={len(ca)} user={len(cu)} same={n_same} near_same={n_near} '
          f'difference={n_diff} strict={strict}')
    print(f'报告: {out_path}')
    for r in results:
        if r['verdict'] != 'same':
            print(f"  [{r['verdict']}] 权利要求{r['claim']} ratio={r.get('ratio', '-')} "
                  f"| {r.get('detail', '')}")
    if not strict:
        print('→ 非严格模式：近似项不得作为一致性结论，须人工逐条核对。')
    if n_diff:
        print('→ 版本未经人工确认：请人工确认是否调错专利 / 用户上传是否为修改稿；'
              '确认前禁止进入特征对比。')
        return EXIT_DEFECT
    print('双源逐字一致（严格模式）')
    return EXIT_OK


def main() -> int:
    try:
        return _main()
    except InputError as exc:
        print(f'错误: {exc}', file=sys.stderr)
        return EXIT_INPUT
    except SystemExit:
        raise
    except Exception as exc:
        print(f'错误: 内部异常 {type(exc).__name__}: {exc}', file=sys.stderr)
        return EXIT_INPUT


if __name__ == '__main__':
    sys.exit(main())

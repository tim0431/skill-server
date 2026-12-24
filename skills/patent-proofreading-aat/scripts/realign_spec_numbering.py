#!/usr/bin/env python3
"""译文段号与原文不是同一套时，把 译文_spec.txt 重挂到原文段号（v4.8.0）。

须在拆分出 原文/译文_spec.txt 之后、build_terminology / run_prescan 之前跑；门户 build_terminology
工具与 run_prescan.py 都会先自动调用本脚本，幂等（已有 _realign_spec.json 即跳过）。

只在「照号配对与结构标记（＜態様N＞↔<方案N>、【図N】↔图N、【特許文献N】↔专利文献N、
固定标题）冲突」且重挂后锚点证据不变差时才改写；改写前备份为 *.orig.txt。
原文只把段尾标题行挪到下一段段首，段号与正文不动。

用法：python3 scripts/realign_spec_numbering.py -w workspace/{案号}
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import para_mark  # noqa: E402


def run(base: Path) -> dict:
    base = Path(base)
    rep = base / '_realign_spec.json'
    if rep.exists():
        try:
            return json.loads(rep.read_text(encoding='utf-8')) | {'skipped': 'already done'}
        except Exception:
            return {'skipped': 'already done'}
    src, trans = base / '原文_spec.txt', base / '译文_spec.txt'
    if (base / 'internal_terminology.md').exists():
        # 术语表已按现有段号生成（或任务中途换版）：此时改段号会与术语表、各路产物错位
        return {'skipped': 'terminology already built'}
    if not (src.is_file() and trans.is_file()):
        return {'skipped': 'no spec files'}
    s, t = src.read_text(encoding='utf-8'), trans.read_text(encoding='utf-8')
    try:
        r = para_mark.realign_numbered(s, t)
    except Exception as exc:  # 重挂失败不阻断流程，维持原样
        r = {'adopted': False, 'notes': ['重挂异常，维持原样：%s' % type(exc).__name__], 'stats': {}, 'rows': []}
    out = {'adopted': r['adopted'], 'notes': r['notes'], 'stats': r['stats'], 'rows': r['rows']}
    if r['adopted']:
        (base / '原文_spec.orig.txt').write_text(s, encoding='utf-8')
        (base / '译文_spec.orig.txt').write_text(t, encoding='utf-8')
        src.write_text(r['src_text'], encoding='utf-8')
        trans.write_text(r['trans_text'], encoding='utf-8')
    rep.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    return out


def main():
    ap = argparse.ArgumentParser(description='译文段号重挂到原文段号')
    ap.add_argument('-w', '--workspace', required=True)
    a = ap.parse_args()
    r = run(Path(a.workspace))
    print(json.dumps({k: r.get(k) for k in ('adopted', 'skipped', 'notes', 'stats')}, ensure_ascii=False))


if __name__ == '__main__':
    main()

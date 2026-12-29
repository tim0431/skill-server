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
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import para_mark  # noqa: E402


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def run(base: Path) -> dict:
    r = _run(base)
    try:  # v4.8.1：每次都对最终段号做一次段对齐核验，产出 _align_check_spec.json/.md
        import check_para_alignment
        r = dict(r, align_check=check_para_alignment.run(Path(base)))
    except Exception as exc:
        r = dict(r, align_check={'status': 'error', 'reason': type(exc).__name__})
    return r


def _run(base: Path) -> dict:
    base = Path(base)
    rep = base / '_realign_spec.json'
    src, trans = base / '原文_spec.txt', base / '译文_spec.txt'
    if rep.exists():
        try:
            prev = json.loads(rep.read_text(encoding='utf-8'))
        except Exception:
            return {'skipped': 'already done'}
        # 之后 译文_spec.txt 又被整体重写（如主代理自行重拆段号）→ 对新文本再挂一次，保证后续各路与
        # 报告用的仍是原文段号（364f：重挂结果被覆盖；c328：首次未采纳，主代理并段后开头错位）
        if (prev.get('trans_sha') and src.is_file() and trans.is_file()
                and _sha(trans.read_text(encoding='utf-8')) != prev['trans_sha']):
            return _apply(src, trans, rep, base, reapply=True)
        return prev | {'skipped': 'already done'}
    if (base / 'internal_terminology.md').exists():
        # 术语表已按现有段号生成（或任务中途换版）：此时改段号会与术语表、各路产物错位
        return {'skipped': 'terminology already built'}
    if not (src.is_file() and trans.is_file()):
        return {'skipped': 'no spec files'}
    return _apply(src, trans, rep, base)


def _ordered_chars(x: str) -> str:
    return re.sub(r'【[0-9０-９]{1,5}】|\[[0-9]{4}\]|\s', '', x or '')


def _chars(x: str):
    import collections
    return collections.Counter(_ordered_chars(x))


def _apply(src: Path, trans: Path, rep: Path, base: Path, reapply: bool = False) -> dict:
    s, t = src.read_text(encoding='utf-8'), trans.read_text(encoding='utf-8')
    try:
        r = para_mark.realign_numbered(s, t)
    except Exception as exc:  # 重挂失败不阻断流程，维持原样
        r = {'adopted': False, 'notes': ['重挂异常，维持原样：%s' % type(exc).__name__], 'stats': {}, 'rows': []}
    out = {'adopted': r['adopted'], 'notes': r['notes'], 'stats': r['stats'], 'rows': r['rows']}
    if reapply:
        out['reapplied'] = True
    _displaced = bool((r.get('stats') or {}).get('pins_displaced'))
    _bad_bag = r['adopted'] and (_chars(r['src_text']) != _chars(s) or _chars(r['trans_text']) != _chars(t))
    _bad_order = r['adopted'] and (not _displaced) and (_ordered_chars(r['trans_text']) != _ordered_chars(t))
    if _bad_bag or _bad_order:
        # 重挂只能挪段号、挪段界，不能增删文字（80cb）且无异位锚时严禁打乱正文顺序（efbd）
        _msg = '重挂结果打乱了译文正文顺序，不采用，维持原样' if (_bad_order and not _bad_bag) else '重挂结果与原文本的文字不一致（多字或少字），不采用，维持原样'
        r = {'adopted': False, 'notes': [_msg] + list(r.get('notes') or []),
             'stats': r.get('stats') or {}, 'rows': r.get('rows') or []}
        out = {'adopted': False, 'notes': r['notes'], 'stats': r['stats'], 'rows': r['rows']}
        if reapply:
            out['reapplied'] = True
    if r['adopted']:
        tag = '.reapply' if reapply else ''
        (base / f'原文_spec{tag}.orig.txt').write_text(s, encoding='utf-8')
        (base / f'译文_spec{tag}.orig.txt').write_text(t, encoding='utf-8')
        src.write_text(r['src_text'], encoding='utf-8')
        trans.write_text(r['trans_text'], encoding='utf-8')
        out['trans_sha'] = _sha(r['trans_text'])
    else:
        out['trans_sha'] = _sha(t)
    rep.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    return out


def main():
    ap = argparse.ArgumentParser(description='译文段号重挂到原文段号')
    ap.add_argument('-w', '--workspace', required=True)
    a = ap.parse_args()
    r = run(Path(a.workspace))
    print(json.dumps({k: r.get(k) for k in ('adopted', 'skipped', 'notes', 'stats', 'align_check')}, ensure_ascii=False))


if __name__ == '__main__':
    main()

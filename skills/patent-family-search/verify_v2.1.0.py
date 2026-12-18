#!/usr/bin/env python3
"""patent-family-search v2.1.0 判定逻辑回归验证（案例 205612-TMEIC / CN118215545A）。"""
import json
import sys
from pathlib import Path

SKILL = Path(r"C:\Users\fangy\WorkBuddy\2026-09-10-08-43-06\patent-family-search-v2.1.0")
sys.path.insert(0, str(SKILL / 'scripts'))
import ref_match
import generate_family_analysis as gfa

FMAP = r"C:\Users\fangy\OneDrive\WORKCLOUD\02\205612-TMEIC\OPD\family_map.json"
fmap = ref_match.load_family_map(FMAP)

print('=== family_map ===')
print(json.dumps(fmap['groups'], ensure_ascii=False, indent=1))
print('by_ref keys:', sorted(fmap['by_ref']))

CASES = [
    # (a, b, 期待 verdict, 说明)
    ('US8382008B1', 'US20170066003A1', 'family', 'CN D1 vs JP引例2 —— 本案核心修正点'),
    ('US8382008B1', 'US8382008B1', 'same', '同号'),
    ('US8382008B1', 'US 8,382,008 B1', 'same', '归一化：空格/逗号'),
    ('US2017/0066003A1', 'US20170066003A1', 'same', '归一化：斜杠'),
    ('JP2021123890A', 'JP2021123890A', 'same', 'JP 引例3 自身'),
    ('CN113412163A', 'JP2021123890A', 'unknown', 'CN D3 vs JP引例3 —— JP侧不在映射，需确认'),
    ('CN113412163A', 'JP7086506B2', 'family', 'CN D3 与 JP同族（D3日本对应案）'),
    ('CN113412163A', 'US8382008B1', 'different', '两侧均已登记且分属不同 family group'),
    ('CN11341216', 'CN113412163', 'unknown', '旧逻辑子串误判案例：不应判 same'),
    ('US8382008B1', 'US8177142B2', 'family', '同族链（US12/816,986）'),
    ('US8382008A1', 'US8382008B1', 'same', '同一番号系列の公開号↔登録号'),
    ('JP2023517938A', 'JP7532655B1', 'unknown', 'JP 公開号↔登録号 は号段が別 → family_map が必須'),
]

print('\n=== classify ===')
fails = 0
for a, b, expect, note in CASES:
    got = ref_match.classify(a, b, fmap)
    ok = got['verdict'] == expect
    fails += 0 if ok else 1
    print(f'{"OK " if ok else "NG "} {a:20s} ⇔ {b:20s} → {got["verdict"]:9s} '
          f'({got["level"]}) 期待={expect}  {note}')

print('\n=== 无 family_map 时应保守（unknown，不得断言 same）===')
g = ref_match.classify('US8382008B1', 'US20170066003A1', None)
print(' ', g, '→', 'OK' if g['verdict'] == 'unknown' else 'NG')
fails += 0 if g['verdict'] == 'unknown' else 1

print('\n=== 报告语句生成（模拟 JP OA 引用 US2017/0066003A1）===')
oa_events = [{'date': '2024-02-27', 'name': '拒絶理由通知書',
              'filename': None, 'cited_refs': ['US20170066003A1', 'JP2021123890A']}]
cn_refs = [('D1', 'US8382008B1'), ('D2', 'CN209096030U'), ('D3', 'CN113412163A')]

detail = []
desc = gfa._build_reference_description(oa_events, cn_refs, 'JP',
                                        family_map=fmap, detail_sink=detail)
print('  引例描述：', desc)
print('  明细：')
for d in detail:
    if d['verdict'] != 'unknown':
        print('   ', d)

print('\n=== 对照：旧逻辑（番号子串比对）的结论 ===')
old = []
for cn_ref in [n for _, n in cn_refs]:
    for fr in oa_events[0]['cited_refs']:
        a = ''.join(ch for ch in cn_ref.upper() if ch.isalnum())
        b = ''.join(ch for ch in fr.upper() if ch.isalnum())
        if a in b or b in a:
            old.append(cn_ref)
print('  旧逻辑命中：', old, '→ 判为「別の文献」（错误）')
print('  新逻辑命中：', [d['cn_ref'] for d in detail
                    if d['verdict'] in ('same', 'family')])

print(f'\n===== 结果：{"全部通过" if fails == 0 else f"{fails} 项不符"} =====')
sys.exit(1 if fails else 0)

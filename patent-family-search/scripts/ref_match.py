#!/usr/bin/env python3
"""
同一文献 / 同族文献 判定模块  —  patent-family-search v2.1.0 新增

【为什么需要】
CN OA 的引例（对比文件）与外国（JP/US/EP/KR…）OA 的引用文献，"是否相同"
不能只做文献号字符串比对：

  1. 同一发明会以不同国别、不同阶段出现：WO 国际公开 / 各国国内阶段 /
     公开号（A1）与授权号（B1・B2）/ DE 的 T5 译文公告 等；
  2. 同一国别的连续出願（continuation / CIP / 分案）会给出**不同番号**；
  3. 反之，番号仅局部相同（如 CN11341216 vs CN113412163）并不构成同一文献，
     旧逻辑用 `in` 子串包含判断，存在误判。

【实测反例（205612-TMEIC / CN118215545A，2026-09-10 核验）】
  CN OA1 引例 D1 = US8382008B1      （出願 US13/425,478，Altapure LLC）
  JP 拒絶理由 引例 2 = US2017/0066003A1（出願 US15/351,724）
  → 両者は同一ファミリー。US15/351,724 は US13/425,478 の後続出願で、
    US11/509,332 / US12/114,454 / US12/816,986 の優先権を共有する。
  按旧逻辑（番号不同 → 「別の文献」）会得出错误结论。

【判定层级】
  L1 same      同国别 且 归一化番号全等                → 「同一文献」
  L2 family    番号不同，但同属一个 family group      → 「同一ファミリーの文献」
  L3 different 二者均不满足                            → 「別の文献」
  unknown      无法判定（跨国别且无 family_map）        → 需人工核验

【family_map.json 格式】
  {
    "version": 1,
    "updated": "2026-09-10",
    "groups": [
      {"id": "G001", "source": "OPD",
       "members": ["US8382008B1", "US20170066003A1", "US8177142B2"]}
    ]
  }
  成员号带不带文献种类代码都可以，载入时统一归一化。
"""

import json
import re
import unicodedata
from pathlib import Path

# 支持判定的国别/地区代码（按长度倒序匹配，避免 CN 被 C 抢先）
COUNTRY_CODES = [
    'WO', 'CN', 'US', 'JP', 'EP', 'KR', 'TW', 'DE', 'GB', 'FR', 'IT',
    'AU', 'CA', 'IN', 'NZ', 'IL', 'RU', 'BR', 'SG', 'MX', 'ID', 'PH',
    'VN', 'TH', 'MY', 'ES', 'SE', 'NL', 'CH', 'AT', 'PL',
]

# 文献种类代码（末尾）：A / A1 / A2 / B / B1 / B2 / C / C1 / U / Y / T5 / S1 / Z …
KIND_CODE_RE = re.compile(r'(?:[A-Z]\d{0,2})$')

# 仅数字部分的最大长度上限（防止把年份等误并入番号）
_NUM_RE = re.compile(r'\d+')


def to_halfwidth(s):
    """全角英数字 → 半角（日文 OA 中引例常写作 ＵＳ２０１７／００６６００３Ａ１）。"""
    if not s:
        return ''
    return unicodedata.normalize('NFKC', str(s))


def normalize_ref(ref):
    """归一化文献号 → (country, body)。

    >>> normalize_ref('US8382008B1')        -> ('US', '8382008')
    >>> normalize_ref('ＵＳ２０１７／００６６００３Ａ１') -> ('US', '20170066003')
    >>> normalize_ref('CN113412163A')       -> ('CN', '113412163')
    >>> normalize_ref('特開２０２１－１２３８９０')  -> ('', '2021123890')
    """
    s = to_halfwidth(ref).upper().strip()
    # 去掉常见中文/日文前缀
    s = re.sub(r'^(特開|特表|特許|実開|実公|登録実用新案)\s*', '', s)
    # 提取国别
    country = ''
    for cc in COUNTRY_CODES:
        if s.startswith(cc):
            country = cc
            s = s[len(cc):]
            break
    # 去掉「第…号」「／…」等
    s = re.sub(r'[^A-Z0-9]', '', s)
    # 去掉末尾文献种类代码（可能两级：A、A1、B2、T5）
    body = s
    for _ in range(2):
        stripped = KIND_CODE_RE.sub('', body)
        if stripped != body and _NUM_RE.search(stripped):
            body = stripped
        else:
            break
    # 只保留数字主体
    digits = ''.join(_NUM_RE.findall(body)) or body
    return country, digits


def ref_country(ref):
    return normalize_ref(ref)[0]


def ref_body(ref):
    return normalize_ref(ref)[1]


def family_key(ref):
    """同族マップのキー。'US8382008B1' → 'US:8382008'。

    ⚠ 必须带国别：不同国别可能出现相同的番号本体（如 JP2021123890 / US2021123890），
    只用数字做键会撞号误判。
    """
    c, b = normalize_ref(ref)
    if not b:
        return ''
    return f'{c}:{b}' if c else f'?:{b}'


def same_document(a, b):
    """L1：同国别 且 归一化番号全等（A1 与 B1/B2 视为同一文献）。"""
    ca, ba = normalize_ref(a)
    cb, bb = normalize_ref(b)
    if not ba or not bb or ba != bb:
        return False
    # 国别未知时，只有番号全等且长度足够才认（避免撞号误判）
    if ca and cb:
        return ca == cb
    return len(ba) >= 7


def load_family_map(path):
    """载入 family_map.json → {'by_ref': {body: group_id}, 'groups': {...}}。

    文件不存在或格式错误时返回空结构（不抛异常，调用方按 L1 降级处理）。
    """
    empty = {'by_ref': {}, 'groups': {}, 'source': None}
    if not path:
        return empty
    p = Path(path)
    if not p.exists():
        return empty
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        return empty

    by_ref, groups = {}, {}
    for g in data.get('groups', []):
        gid = str(g.get('id') or f'G{len(groups) + 1:03d}')
        members = list(g.get('members') or [])
        groups[gid] = {'members': members, 'source': g.get('source', '')}
        for m in members:
            k = family_key(m)
            if k and not k.startswith('?:'):
                by_ref[k] = gid
    return {'by_ref': by_ref, 'groups': groups, 'source': str(p)}


def family_group(ref, family_map):
    """返回该文献所属 family group id；不在映射中则 None。"""
    if not family_map:
        return None
    by_ref = family_map.get('by_ref', {})
    if not by_ref:
        return None
    k = family_key(ref)
    if k in by_ref:
        return by_ref[k]
    # 国别不明（如"特開２０２１－１２３８９０"未识别出 JP）时，
    # 仅在番号本体唯一匹配的情况下采用，避免跨国别撞号
    c, b = normalize_ref(ref)
    if not c and b:
        hits = {gid for kk, gid in by_ref.items() if kk.endswith(f':{b}')}
        if len(hits) == 1:
            return hits.pop()
    return None


def in_same_family(a, b, family_map):
    """L2：番号不同也能成立——二者同属一个 family group。"""
    if not family_map:
        return False
    ga = family_group(a, family_map)
    gb = family_group(b, family_map)
    return bool(ga) and ga == gb


def classify(a, b, family_map=None):
    """判定 a、b 的关系。

    返回 dict:
      verdict : 'same' | 'family' | 'different' | 'unknown'
      level   : 'L1' | 'L2' | 'L3' | '-'
      reason  : 判定依据（写入报告以便复核）
    """
    if same_document(a, b):
        ca, ba = normalize_ref(a)
        return {'verdict': 'same', 'level': 'L1',
                'reason': f'同一文献（{ca or "?"} {ba}）'}

    if in_same_family(a, b, family_map):
        gid = family_group(a, family_map)
        return {'verdict': 'family', 'level': 'L2',
                'reason': f'同一ファミリー（group {gid}）'}

    ga = family_group(a, family_map)
    gb = family_group(b, family_map)

    # L3：両方とも同族マップに登録済みで、かつ別 group → はじめて「別ファミリー」と言い切れる
    if ga and gb:
        return {'verdict': 'different', 'level': 'L3',
                'reason': f'同族マップ上で別ファミリー（{ga} vs {gb}）'}

    # 一方だけ登記済み → 他方の同族が未確認なので断定しない
    if ga or gb:
        return {'verdict': 'unknown', 'level': '-',
                'reason': '一方の同族のみ登記済み・他方の同族は未確認'}

    ca, cb = ref_country(a), ref_country(b)
    if ca and cb and ca != cb:
        # 跨国别但无同族映射：不能断言"不同"，需人工/OPD 确认
        return {'verdict': 'unknown', 'level': '-',
                'reason': f'国別が異なる（{ca} vs {cb}）ため同族の確認が必要'}

    return {'verdict': 'unknown', 'level': '-',
            'reason': '同族マップ未整備のため同族の確認が必要'}


# ========== 便捷自检 ==========
if __name__ == '__main__':
    import sys
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(0)
    fmap = load_family_map(sys.argv[3] if len(sys.argv) > 3 else None)
    print(json.dumps(classify(sys.argv[1], sys.argv[2], fmap),
                     ensure_ascii=False, indent=2))

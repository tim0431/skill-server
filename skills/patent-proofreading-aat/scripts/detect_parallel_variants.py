#!/usr/bin/env python3
"""detect_parallel_variants.py —— 同源异译（平行句型译法不一致）确定性检出（v4.6.3；v4.6.4 报告层去重/字级分歧）

## 为什么要有这个脚本

「同一句日文 / 同一句式在多处出现，中文却有两种以上写法」属于跨段项，逐对裁决看不到，
只能靠 A1 跨段汇总遍通读去找——实测（234989 两次运行）既不稳定（一次整类未跑），
也只抓到一两处，不会列全所有位置。本脚本把「找候选」交给脚本（客观、可复现、零费用），
「判要不要统一、统一成哪种」留给 A1 跨段汇总遍。

## 检出三类候选（只读分段全文，不调用模型）

  same_sentence  原文整句归一化后相同（编号/附记号/符号数字抹平），译文归一化后不同
  same_lead      原文句首分句（到第一个「、」）相同，译文句首分句（到第一个「，」）不同
                 —— 附记「付記Nに記載の…において、」、图说明「図Nは、…」这类模板句
  near_parallel  原文整句高度相似（默认 ≥0.80），但译文差异片段比原文多
                 —— 平行权项（权3/4/9/10）、方法权↔装置权、附记↔权项

## 用法

python3 scripts/detect_parallel_variants.py -w workspace/{案号}/
  # 读 原文/译文_{claims,spec}.txt + _para_align_{scope}.csv（缺对齐表则按同段号配对）
  # 写 _parallel_variants_{claims,spec}.json 与 .md（A1 跨段汇总遍的输入）

组按「含权项成员 → claims，否则 spec」分到一个 scope，每组只出现在一份文件里。
A1 跨段汇总遍须对每个 gid 给处置（见 SKILL.md「A1 跨段汇总遍」），verify_coverage.py 核对。
"""
import argparse
import csv
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path

CN_DIG = '〇零一二三四五六七八九十百'
LABEL_RE = re.compile(r'^[\s\u3000]*[（(\[【]?\s*(付記|附记|附記|請求項|权利要求)\s*\d+\s*[）)\]】]?[\s\u3000]*')
SEG_HEAD_RE = re.compile(r'^[\s\u3000]*[【\[]\s*\d{4}\s*[】\]][\s\u3000]*')
MIN_LEN = 8
MIN_LEAD = 6
NEAR_RATIO = 0.80
POS_TOL = 0.06
MAX_FRAG = 16
MAX_GROUPS = 80


def _base(s):
    s = unicodedata.normalize('NFKC', s or '')
    s = SEG_HEAD_RE.sub('', s)
    s = LABEL_RE.sub('', s)
    s = re.sub(r'^\d+\s*[、.．]\s*', '', s)
    return re.sub(r'\s+', '', s)


def norm_src(s):
    return re.sub(r'\d+(\.\d+)?[A-Za-z]?', '#', _base(s))


def norm_trans(s):
    s = _base(s)
    s = re.sub('第[%s]+' % CN_DIG, '第#', s)
    return re.sub(r'\d+(\.\d+)?[A-Za-z]?', '#', s)


def lead(s, seps):
    m = re.search('[%s]' % seps, s)
    return s[:m.start()] if m else ''


TRANS_SEP = '，,；;：:'
LEAD_FILLER_RE = re.compile(r'^(也可以是|另外|此外|并且|而且|进而|即)[，,]?')


def trans_lead(nt, src_lead):
    """取与原文句首分句对应的译文分句：原文分句含编号（#）时取第一个含 # 的译文分句，
    否则取第一个分句；句首「也可以是，」这类填充语先剥掉。"""
    t = LEAD_FILLER_RE.sub('', nt)
    parts = [x for x in re.split('[%s]' % TRANS_SEP, t) if x]
    if not parts:
        return ''
    if '#' in src_lead:
        for x in parts:
            if '#' in x:
                return x
    return parts[0]


def loc_label(scope, loc):
    try:
        n = int(str(loc).split('#')[0])
    except ValueError:
        return str(loc)
    return ('权%d' % n) if scope == 'claims' else ('【%04d】' % n)


def _read_pairs(ws: Path, scope):
    p = ws / f'_para_align_{scope}.csv'
    if not p.exists():
        return None
    out = []
    with p.open(encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            try:
                out.append((int(r['src_no']), int(r['trans_no'])))
            except (KeyError, TypeError, ValueError):
                continue
    return out


def _sentences(t, enders):
    parts = [x.strip() for x in re.split('(?<=[%s])' % enders, t or '') if x.strip()]
    return [x for x in parts if len(re.sub(r'\W', '', x)) >= 2]


def load_units(ws: Path):
    """读全文分段（原文_{scope}.txt / 译文_{scope}.txt）+ 段对齐表，段内按句号切句，
    两侧句数相同则逐句配对，否则整段作一个单位。（句索引文本截断为 80 字，不能用。）"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import claim_mark
    import para_mark
    units = []
    for scope in ('claims', 'spec'):
        fs, ft = ws / f'原文_{scope}.txt', ws / f'译文_{scope}.txt'
        if not (fs.exists() and ft.exists()):
            continue
        S, T = fs.read_text(encoding='utf-8'), ft.read_text(encoding='utf-8')
        if scope == 'claims':
            src, trans = claim_mark.split_claims(S), claim_mark.split_claims(T)
        else:
            src = para_mark.as_dict(para_mark.parse(S, autonumber=True), body=True)
            trans = para_mark.as_dict(para_mark.parse(T, autonumber=True), body=True)
        pairs = _read_pairs(ws, scope)
        if pairs is None:
            pairs = [(n, n) for n in sorted(set(src) & set(trans))]
        for sn, tn in pairs:
            st, tt = src.get(sn), trans.get(tn)
            if not st or not tt:
                continue
            ss, ts = _sentences(st, '。'), _sentences(tt, '。')
            if len(ss) != len(ts) or scope == 'claims':
                ss, ts = [st.strip()], [tt.strip()]
            for k, (a, b) in enumerate(zip(ss, ts), 1):
                units.append({'scope': scope, 'sid': f'{sn}#{k}', 'location': sn,
                              'loc': loc_label(scope, sn), 'src': a, 'trans': b,
                              'ns': norm_src(a), 'nt': norm_trans(b)})
    return units


def _diff_frags(a, b):
    out = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == 'equal':
            continue
        fa, fb = a[i1:i2], b[j1:j2]
        if re.fullmatch(r'[#\d\W_]*', fa + fb):
            continue
        out.append((fa[:MAX_FRAG], fb[:MAX_FRAG], (i1 + i2) / 2 / max(len(a), 1)))
    return out


def group_exact(units, key_fn, tkey_fn, kind, min_len):
    buckets = defaultdict(list)
    for u in units:
        k = key_fn(u)
        if k and len(k) >= min_len:
            buckets[k].append(u)
    groups = []
    for k, mem in buckets.items():
        if len({m['sid'] + m['scope'] for m in mem}) < 2:
            continue
        var = Counter(tkey_fn(m) for m in mem)
        var.pop('', None)
        if tkey_fn(mem[0]) != '' and len(var) < 2:
            continue
        groups.append({'kind': kind, 'src_key': k, 'members': mem, 'variants': var})
    return groups


def group_near(units):
    idx = [i for i, u in enumerate(units) if len(u['ns']) >= MIN_LEN]
    parent = {i: i for i in idx}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    edges = {}
    for a_i, i in enumerate(idx):
        ui = units[i]
        for j in idx[a_i + 1:]:
            uj = units[j]
            if ui['ns'] == uj['ns']:
                continue
            la, lb = len(ui['ns']), len(uj['ns'])
            if min(la, lb) / max(la, lb) < 0.7:
                continue
            sm = SequenceMatcher(None, ui['ns'], uj['ns'], autojunk=False)
            if sm.real_quick_ratio() < NEAR_RATIO or sm.quick_ratio() < NEAR_RATIO or sm.ratio() < NEAR_RATIO:
                continue
            sf = _diff_frags(ui['ns'], uj['ns'])
            spos = [p for _, _, p in sf]
            tf = [(fa, fb) for fa, fb, p in _diff_frags(ui['nt'], uj['nt'])
                  if all(abs(p - q) > POS_TOL for q in spos)]
            if not tf:
                continue
            edges[(i, j)] = tf
            parent[find(i)] = find(j)
    clusters = defaultdict(list)
    for (i, j), tf in edges.items():
        clusters[find(i)].append((i, j, tf))
    groups = []
    for root, es in clusters.items():
        mem_idx = sorted({x for e in es for x in e[:2]})
        frag = Counter()
        where = defaultdict(set)
        for i, j, tf in es:
            for fa, fb in tf:
                key = '「%s」⇄「%s」' % tuple(sorted((fa or '∅', fb or '∅')))
                frag[key] += 1
                where[key].update((units[i]['loc'], units[j]['loc']))
        groups.append({'kind': 'near_parallel', 'src_key': units[mem_idx[0]]['ns'][:40],
                       'members': [units[x] for x in mem_idx],
                       'fragments': [{'diff': k, 'pairs': n, 'locations': sorted(where[k])}
                                     for k, n in frag.most_common(8)]})
    return groups


def finalize(groups):
    out = []
    seen = set()
    for g in groups:
        locs = tuple(sorted({m['loc'] for m in g['members']}))
        sig = frozenset(m['scope'] + m['sid'] for m in g['members'])
        if any(sig <= x for x in seen):
            continue
        seen.add(sig)
        rec = {'kind': g['kind'],
               'scope': 'claims' if any(m['scope'] == 'claims' for m in g['members']) else 'spec',
               'locations': list(locs),
               'members': [{'loc': m['loc'], 'scope': m['scope'], 'sentence_id': m['sid'],
                            'src': m['src'][:300], 'trans': m['trans'][:300]} for m in g['members']]}
        if 'variants' in g:
            tk = {'same_sentence': lambda m: m['nt'],
                  'same_lead': lambda m: trans_lead(m['nt'], g['src_key'])}[g['kind']]
            vs = []
            for v, n in g['variants'].most_common():
                ls = [m['loc'] for m in g['members'] if tk(m) == v]
                vs.append({'text': v[:120], 'count': n, 'locations': ls})
            rec['variants'] = vs
            rec['majority'] = vs[0]['text'] if vs[0]['count'] > vs[1]['count'] else None
        else:
            rec['fragments'] = g['fragments']
        out.append(rec)
    out.sort(key=lambda r: (-len(r['locations']), r['kind']))
    return out[:MAX_GROUPS]


def to_md(groups, scope):
    lines = [f'# 同源异译候选（{scope}，{len(groups)} 组）', '',
             '> 脚本只列候选；A1 跨段汇总遍须对每个 gid 给处置（统一 / 不改 + 理由），写入 '
             f'`_cross_para_{scope}.json` 的 `parallel_dispositions`。', '']
    kn = {'same_sentence': '同句异译', 'same_lead': '同句首异译', 'near_parallel': '平行句差异'}
    for g in groups:
        lines.append(f"## {g['gid']} {kn[g['kind']]}（{len(g['locations'])} 处：{'、'.join(g['locations'])}）")
        for m in g['members'][:12]:
            lines.append(f"- {m['loc']}　原：{m['src'][:110]}")
            lines.append(f"  　　译：{m['trans'][:110]}")
        if g.get('variants'):
            lines.append('- 译法：' + ' ／ '.join(
                f"「{v['text'][:40]}」×{v['count']}（{'、'.join(v['locations'][:6])}）" for v in g['variants']))
        for f in g.get('fragments', []):
            lines.append(f"- 差异：{f['diff']}（{'、'.join(f['locations'][:8])}）")
        lines.append('')
    return '\n'.join(lines)


MICRO_SKIP = ({'方法', '装置'}, {'包括', '具备'}, {'包含', '具备'}, {'所述', ''}, {'该', ''},
              {'所述', '该'}, {'步骤', '部'}, {'工序', '部'})


MICRO_FUNC = set('的地得到了而来并和与以及至于在中将对把被所进行之其该且或及向从由为均都也还')


def claims_micro_variants(ws, flank=3, maxlen=4, min_ratio=0.45):
    """权利要求书内同一上下文（两侧各 flank 字相同）只差 1～4 字的写法分歧
    （拍摄的/拍摄到的、比较而得到的结果/比较的结果、…结果，来判定/…结果，判定）。
    平行组（near_parallel）只给整句级差异，这类字级分歧 A1 跨段遍常漏判，故报告层确定性补出。"""
    from difflib import SequenceMatcher
    try:
        units = [u for u in load_units(Path(ws)) if u.get('scope') == 'claims']
    except Exception:
        return []
    agg = {}
    for x in range(len(units)):
        for y in range(x + 1, len(units)):
            ua, ub = units[x], units[y]
            if ua['loc'] == ub['loc']:
                continue
            a, b = ua['trans'], ub['trans']
            sm = SequenceMatcher(None, a, b, autojunk=False)
            if sm.ratio() < min_ratio:
                continue
            for op, i1, i2, j1, j2 in sm.get_opcodes():
                if op == 'equal':
                    continue
                fa, fb = a[i1:i2], b[j1:j2]
                if len(fa) > maxlen or len(fb) > maxlen or {fa, fb} in MICRO_SKIP:
                    continue
                if re.search(r'[\d０-９A-Za-z，。、；：（）()\s「」]', fa + fb) or set(fa + fb) - MICRO_FUNC:
                    continue
                L, R = a[max(0, i1 - flank):i1], a[i2:i2 + flank]
                if len(L) < flank or len(R) < flank or b[max(0, j1 - flank):j1] != L or b[j2:j2 + flank] != R:
                    continue
                key = (L[-2:], R[:2], tuple(sorted((fa, fb))))
                d = agg.setdefault(key, {})
                d.setdefault(L[-3:] + fa + R[:3], set()).add(ua['loc'])
                d.setdefault(L[-3:] + fb + R[:3], set()).add(ub['loc'])
    out, seen = [], set()
    for (l, r, frs), d in agg.items():
        if len(d) < 2:
            continue
        sig = frozenset(d)
        if sig in seen:
            continue
        seen.add(sig)
        vs = sorted(d.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        out.append({'variants': [(v, sorted(ls, key=_pos_key)) for v, ls in vs],
                    'cores': [l[-2:] + f + r[:2] for f in frs]})
    return out


def _pos_key(p):
    m = re.search(r'\d+', str(p))
    return (0 if str(p).startswith('权') else 1, int(m.group()) if m else 0)


def _fmt_pos(p):
    s = str(p).strip()
    m = re.fullmatch(r'[【\[［]?\s*0*(\d{1,4})\s*[】\]］]?', s)
    if m:
        return '【%04d】' % int(m.group(1))
    m = re.fullmatch(r'(?:权利要求|权)\s*(\d{1,3})', s)
    return ('权%s' % m.group(1)) if m else s


def _core(s):
    return re.sub(r'[…\.。，、\s（）()]|权\d+|【\d+】', '', str(s))


def _same_problem(a, b):
    if a['scope'] != b['scope'] or not set(a['positions']) & set(b['positions']):
        return False
    for x in a['current']:
        for y in b['current']:
            cx, cy = _core(x), _core(y)
            if min(len(cx), len(cy)) >= 6 and (cx in cy or cy in cx):
                return True
    return False


def claims_intro_style(ws):
    """v4.6.4 #8：权利要求特征引出语体例（借 OA 二校 claims_style_check 判据）。
    只有「部分项用其特征在于、部分项用其中」才报；全篇统一的日式写法（其具有：/其中，）不报。"""
    import claim_mark
    p = Path(ws) / '译文_claims.txt'
    if not p.exists():
        return []
    try:
        cl = claim_mark.split_claims(p.read_text(encoding='utf-8-sig'))
    except Exception:
        return []
    out = []
    dep, ind = {'其特征在于': [], '其中': [], '直接限定': []}, {'有': [], '无': []}
    sp = Path(ws) / '原文_claims.txt'
    try:
        src = claim_mark.split_claims(sp.read_text(encoding='utf-8-sig')) if sp.exists() else {}
    except Exception:
        src = {}
    for no, t in sorted((cl or {}).items()):
        t = re.sub(r'\s+', '', str(t))
        m = re.match(r'^(?:\d+[\.．、])?(?:根据|如|按照)权利要求[^，,]{0,40}?所述的[^，,]{1,40}[，,]', t)
        is_dep = bool(m) or bool(re.search(r'权利要求\s*\d', t[:60])) or \
            bool(re.search(r'請求項\s*[0-9０-９]', re.sub(r'\s+', '', str(src.get(no, '')))[:80]))
        if is_dep and not m:
            continue  # 从属项但引用部分写法异常（如漏译引用部分）——不参与体例统计，由漏译条目处理
        if m:
            rest = t[m.end():]
            if rest.startswith(('其特征在于', '其特征是')):
                dep['其特征在于'].append(no)
            elif rest.startswith('其中'):
                dep['其中'].append(no)
            else:
                dep['直接限定'].append(no)
        else:
            ind['有' if '其特征在于' in t or '其特征是' in t else '无'].append(no)
    for label, d in (('从属项引出语', dep), ('独立项特征部分', ind)):
        ks = sorted((k for k in d if d[k]), key=lambda k: -len(d[k]))
        if len(ks) < 2:
            continue
        a, b = ks[0], ks[1]
        if label == '从属项引出语' and '其特征在于' not in (a, b) and len(d[b]) * 3 > len(d[a]):
            continue  # 「其中」与直接限定混用很常见，只在明显少数派时提示
        shown = {'有': '用「其特征在于」', '无': '不用「其特征在于」', '直接限定': '不用引出语、直接限定'}
        out.append({'gid': 'CS', 'scope': 'claims',
                    'positions': ['权%d' % n for n in sorted(d[a] + d[b])],
                    'current': ['%s（%s）' % (shown.get(k, '「%s」' % k), '、'.join('权%d' % n for n in d[k])) for k in (a, b)],
                    'unify_to': shown.get(a, '「%s」' % a) + '（多数）',
                    'reason': '%s在同一份权利要求书内混用（审查指南：同一权利要求书内应统一体例）' % label})
    return out


def load_style_items(ws):
    """报告「中文体例统一建议」栏（v4.6.4）：
    ① A1 跨段汇总遍判「统一」的组 + 处置里的 unify_items（「已报issue」组中未报成问题的分支）；
    ② 同 scope、位置相交且现状写法互相包含的组合并为一条（234989【0005】SP09/SP30/SP34 曾重复 3 组）；
    ③ 权利要求字级写法分歧（claims_micro_variants）未被任何处置/条目覆盖的，确定性补入；
    位置统一为【NNNN】/权N。"""
    ws = Path(ws)
    items, covered = [], {'claims': [], 'spec': []}
    rv = ws / '_final_issues_reviewed.json'
    if rv.exists():
        try:
            for i in json.loads(rv.read_text(encoding='utf-8')).get('issues') or []:
                _rv = str(i.get('review_verdict') or '')
                if i.get('display') == 'hidden' or '撤销' in _rv or '不成立' in _rv:
                    continue  # 复核撤销的条目不算已报（234989 权1/7「拍摄的/拍摄到」只在撤销条里）
                sc = 'claims' if str(i.get('scope') or '').startswith('claim') else 'spec'
                covered[sc].append(' '.join(str(i.get(k) or '') for k in ('description', 'trans_text', 'suggestion')))
        except (ValueError, AttributeError):
            pass
    for scope in ('claims', 'spec'):
        pv, cp = ws / f'_parallel_variants_{scope}.json', ws / f'_cross_para_{scope}.json'
        if not cp.exists():
            continue
        try:
            groups = ({g.get('gid'): g for g in json.loads(pv.read_text(encoding='utf-8')).get('groups', [])}
                      if pv.exists() else {})
            disp = json.loads(cp.read_text(encoding='utf-8')).get('parallel_dispositions') or []
        except (ValueError, AttributeError):
            continue
        for d in disp:
            if not isinstance(d, dict):
                continue
            covered[scope].append(json.dumps(d, ensure_ascii=False))
            subs = [u for u in (d.get('unify_items') or []) if isinstance(u, dict)]
            if str(d.get('verdict', '')).strip() == '统一':
                g = groups.get(d.get('gid')) or {}
                subs.insert(0, {'positions': d.get('positions') or g.get('locations') or [],
                                'variants': (d.get('variants') or [v.get('text') for v in g.get('variants', [])]
                                             or [f.get('diff') for f in g.get('fragments', [])]),
                                'unify_to': d.get('unify_to'), 'reason': d.get('reason')})
            for u in subs:
                items.append({'gid': d.get('gid'), 'scope': scope,
                              'positions': [_fmt_pos(x) for x in u.get('positions') or []],
                              'current': [str(x) for x in u.get('variants') or [] if x],
                              'unify_to': str(u.get('unify_to') or ''), 'reason': str(u.get('reason') or '')})
    for mv in claims_micro_variants(ws):
        if any(all(c in ch for c in mv['cores']) for ch in covered['claims']):
            continue
        (top, tl) = mv['variants'][0]
        majority = len(tl) > max(len(ls) for _, ls in mv['variants'][1:])
        items.append({'gid': 'CM', 'scope': 'claims',
                      'positions': sorted({_fmt_pos(p) for _, ls in mv['variants'] for p in ls}, key=_pos_key),
                      'current': ['「%s」（%s）' % (v, '、'.join(_fmt_pos(p) for p in ls)) for v, ls in mv['variants']],
                      'unify_to': top if majority else '二者取一',
                      'reason': '权利要求书内同一上下文写法不一（脚本字级比对；请核原文是否同源）'})
    items += claims_intro_style(ws)
    merged = []
    for it in items:
        tgt = next((m for m in merged if _same_problem(m, it)), None)
        if tgt is None:
            merged.append(it)
            continue
        tgt['gid'] = '+'.join(x for x in (tgt['gid'], it['gid']) if x)
        tgt['positions'] = sorted(set(tgt['positions']) | set(it['positions']), key=_pos_key)
        tgt['current'] += [c for c in it['current'] if c not in tgt['current']]
    return merged


def main():
    ap = argparse.ArgumentParser(description='同源异译候选检出')
    ap.add_argument('-w', '--workspace', required=True)
    ap.add_argument('-o', '--output', default=None, help='输出目录（默认同 -w）')
    args = ap.parse_args()
    ws = Path(args.workspace)
    out = Path(args.output) if args.output else ws
    out.mkdir(parents=True, exist_ok=True)
    units = load_units(ws)
    if not units:
        print(json.dumps({'ok': False, 'error': '未找到 原文_{scope}.txt / 译文_{scope}.txt'},
                         ensure_ascii=False))
        return 1
    g1 = group_exact(units, lambda u: u['ns'], lambda u: u['nt'], 'same_sentence', MIN_LEN)
    g2 = []
    for g in group_exact(units, lambda u: lead(u['ns'], '、'), lambda u: '', 'same_lead', MIN_LEAD):
        var = Counter(trans_lead(m['nt'], g['src_key']) for m in g['members'])
        var.pop('', None)
        if len(var) >= 2:
            g['variants'] = var
            g2.append(g)
    g3 = group_near(units)
    groups = finalize(g1 + g2 + g3)
    res = {}
    for scope in ('claims', 'spec'):
        gs = [g for g in groups if g['scope'] == scope]
        for n, g in enumerate(gs, 1):
            g['gid'] = f"{'C' if scope == 'claims' else 'S'}P{n:02d}"
        (out / f'_parallel_variants_{scope}.json').write_text(
            json.dumps({'scope': scope, 'groups': gs}, ensure_ascii=False, indent=1), encoding='utf-8')
        (out / f'_parallel_variants_{scope}.md').write_text(to_md(gs, scope), encoding='utf-8')
        if scope == 'spec' and __import__('os').environ.get('PP_TS_SCAN') != '0':
            # v4.6.4 #4（默认开启；PP_TS_SCAN=0 可关）：同型模板句「关系词顺序」候选（scan_template_sentences，借自新申请校对技能），
            # 追加进 A1 跨段汇总遍的输入；用词一致但介词/定语层次被挪位的句子，同源异译检测看不见。
            try:
                import subprocess
                _r = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / 'scan_template_sentences.py'),
                                     str(ws / '原文_spec.txt'), str(ws / '译文_spec.txt'), '--top', '10'],
                                    capture_output=True, text=True, timeout=300)
                _partial = 'PARTIAL' in _r.stdout
                if '同型句组' in _r.stdout or _partial:
                    with open(out / f'_parallel_variants_{scope}.md', 'a', encoding='utf-8') as _f:
                        _f.write('\n\n## 同型模板句断句层次候选（TS，关系词顺序与组内多数不同）\n'
                                 + ('> ⚠ 本节为部分结果：扫描超时，只比对了部分候选句对。\n' if _partial else '')
                                 +
                                 '> 每组逐句回读原文：定语/介词层次被压平或错置 → 报 issue（type=错译 或 病句）；'
                                 '原文本身句式不同 → 不报。\n\n```\n' + _r.stdout.strip() + '\n```\n')
            except Exception as _e:
                print(f'[WARN] scan_template_sentences 未执行：{_e}', file=sys.stderr)
        res[scope] = len(gs)
    print(json.dumps({'ok': True, 'units': len(units), 'groups': res,
                      'out': [str(out / f'_parallel_variants_{s}.md') for s in res]}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())

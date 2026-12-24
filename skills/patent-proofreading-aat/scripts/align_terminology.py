#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按本案译文的实际写法生成内部术语表（只生成一次，生成后锁定，任何步骤不得再改）。

流程：
  1. 候选：candidates.csv 去掉切词残片和附图号/编号，再加上「术语库→原文」反查命中的词
     （≥2 字的纯汉字或纯片假名词，只出现在更长术语里的不收）。
  2. 确定性对齐：术语库译法或汉字转简体写法，在该词所在段的译文里原样出现、只有一种写法、且次数覆盖原文全部出现的，直接定。
  3. 其余条目交模型逐段对齐：每次出现取译文里对应的原样子串，脚本核验必须逐字存在；按出现次数取最多。
  4. 对不上的不进表。少数写法写进 _term_variants_{scope}.json，作为「前后译法不一致」候选交 T 路 / B 复核。
  5. 写 internal_terminology.md（全部「确定」），并锁定：只读 + .internal_terminology.sha256。

模型调用由门户工具 build_terminology 注入（chat 回调）；单独运行且加 --no-llm 时只出确定性部分。
用法：python3 align_terminology.py --dir out [--candidates candidates.csv] [-o internal_terminology.md] [--no-llm]
"""
import argparse, collections, concurrent.futures as cf, csv, hashlib, json, os, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import para_mark as pm

KJ = r"[\u4e00-\u9fff々]"
LOCK = '.internal_terminology.sha256'
SYS = ("你是日中专利术语对齐工具。给你一段日文原文、它的中文译文、以及该段出现的日文术语和出现次数。"
       "对每个术语，按它在原文中的每一次出现，找出译文里对应的中文写法。写法必须是译文中原样存在的连续子串，逐字复制，不增不减；"
       "只取对应该术语本身的部分，不要带「所述」「该」「的」「进行」等前后成分。该次出现在译文里没有对应（漏译、或改写得无法切出对应部分）时写 null。"
       "只输出 JSON 对象：{\"术语\": [\"写法\", ...], ...}，数组长度等于该术语在原文中的出现次数。")


def _sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def lock(path):
    p = Path(path)
    (p.parent / LOCK).write_text(_sha(p) + '  ' + p.name + '\n', encoding='utf-8')
    os.chmod(p, 0o444)


def verify(path):
    """术语表被改过则返回错误说明；未锁定或一致返回 None。"""
    p = Path(path)
    lk = p.parent / LOCK
    if not lk.is_file() or not p.is_file():
        return None
    want = lk.read_text(encoding='utf-8').split()[0]
    if _sha(p) != want:
        return ('术语表 %s 在生成后被改动过（sha256 与 %s 不符）。术语表只能由 build_terminology 生成一次，'
                '不得手工增删改；请恢复原表后再继续。' % (p.name, LOCK))
    return None


def _frag(t):
    return bool(re.search(r'(又|及|等|中)$', t) or re.match(r'(前記|各|個)', t))


def _load_units(d):
    units = {}
    for sc in ('spec', 'claims'):
        fs, ft = d / ('原文_%s.txt' % sc), d / ('译文_%s.txt' % sc)
        if not (fs.is_file() and ft.is_file()):
            continue
        su = pm.as_dict(pm.parse(fs.read_text(encoding='utf-8')), body=True)
        tu = pm.as_dict(pm.parse(ft.read_text(encoding='utf-8')), body=True)
        for k in su:
            if k in tu:
                units[(sc, k)] = (su[k], tu[k])
    return units


def _termbase():
    tb = {}
    f = HERE.parent / 'references' / '术语库.csv'
    for r in csv.DictReader(open(f, encoding='utf-8-sig')):
        tb[r['原文']] = [x.strip() for x in re.split(r'[/|｜、]', r.get('译文') or '') if x.strip()]
    cm = collections.defaultdict(collections.Counter)
    for ja, zs in tb.items():
        if re.fullmatch(KJ + '+', ja) and zs and len(zs[0]) == len(ja) and re.fullmatch(KJ + '+', zs[0]):
            for a, b in zip(ja, zs[0]):
                cm[a][b] += 1
    charmap = {a: c.most_common(1)[0][0] for a, c in cm.items() if c.most_common(1)[0][1] >= 2}
    return tb, charmap


def _count(z, v, variants):
    n = z.count(v)
    for L in variants:
        if L != v and v in L:
            n -= z.count(L) * L.count(v)
    return max(n, 0)


def build(d, candidates=None, out=None, chat=None, workers=40, log=print):
    d = Path(d)
    out = Path(out) if out else d / 'internal_terminology.md'
    if (out.parent / LOCK).is_file():
        raise SystemExit('术语表已生成并锁定（%s），只能生成一次。' % LOCK)
    units = _load_units(d)
    if not units:
        raise SystemExit('缺 原文_spec.txt / 译文_spec.txt（或段号对不上），无法按译文对齐术语')
    S_all = '\n'.join(s for s, _ in units.values())
    T_all = '\n'.join(t for _, t in units.values())
    tb, charmap = _termbase()
    sim = lambda t: ''.join(charmap.get(ch, ch) for ch in t)

    cand_rows = list(csv.DictReader(open(candidates or d / 'candidates.csv', encoding='utf-8-sig')))
    terms, drop = {}, collections.Counter()
    for r in cand_rows:
        t = (r.get('original') or '').strip()
        if not t or t in terms:
            continue
        if (r.get('source') or '') == 'rule:alphanum':
            drop['附图号/编号'] += 1; continue
        if _frag(t):
            drop['切词残片'] += 1; continue
        terms[t] = {'from': '候选', 'cat': r.get('category') or ''}
    hits = [k for k in tb if len(k) >= 2 and k in S_all and re.fullmatch(r'(' + KJ + r'+|[ァ-ヿー・]+)', k)]
    allk = set(hits) | set(terms)
    for k in hits:
        if k in terms:
            continue
        n = S_all.count(k)
        if sum(S_all.count(L) * L.count(k) for L in allk if len(L) > len(k) and k in L) >= n:
            drop['术语库反查·只在长词内'] += 1; continue
        terms[k] = {'from': '术语库反查', 'cat': ''}

    occ = {t: [u for u, (s, _) in units.items() if t in s] for t in terms}
    decided, need = {}, []
    for t, info in terms.items():
        P = occ[t]
        if not P:
            continue
        opts = list(tb.get(t, []))
        if re.fullmatch(KJ + '+', t):
            opts.append(sim(t))
        opts = [o for o in dict.fromkeys(opts) if o]
        c = collections.Counter()
        for u in P:
            s, z = units[u]
            for v in opts:
                c[v] += min(_count(z, v, opts), s.count(t))
        live = [v for v in c if c[v] > 0]
        if len(live) == 1 and c[live[0]] >= sum(units[u][0].count(t) for u in P):
            decided[t] = {'zh': live[0], 'n': c[live[0]], 'by': '术语库' if live[0] in tb.get(t, []) else '简体转写', 'votes': {}}
        else:
            need.append(t)

    votes = collections.defaultdict(lambda: collections.defaultdict(list))
    nul = collections.Counter()
    if chat and need:
        need_set = set(need)
        jobs = []
        for u, (s, z) in units.items():
            ts = {t: s.count(t) for t in need_set if t in s}
            if ts:
                jobs.append((u, ts))

        def run(job):
            u, ts = job
            s, z = units[u]
            prompt = ('【日文原文】\n' + s + '\n\n【中文译文】\n' + z + '\n\n【术语及出现次数】\n' +
                      '\n'.join('%s\t%d' % (t, n) for t, n in ts.items()))
            err = None
            for _ in range(3):
                try:
                    txt = chat(SYS, prompt)
                    m = re.search(r'\{[\s\S]*\}', txt or '')
                    return u, json.loads(m.group(0)), None
                except Exception as e:
                    err = repr(e)[:200]
            return u, {}, err

        errs = 0
        with cf.ThreadPoolExecutor(max(1, int(workers))) as ex:
            for u, res, err in ex.map(run, jobs):
                errs += bool(err)
                z = units[u][1]
                for t, vs in (res or {}).items():
                    if t not in need_set or not isinstance(vs, list):
                        continue
                    for v in vs:
                        if isinstance(v, str) and v.strip() and v.strip() in z:
                            votes[t][v.strip()].append(u)
                        else:
                            nul[t] += 1
        log('模型对齐：%d 段，失败 %d 段' % (len(jobs), errs))
    unaligned = []
    for t in need:
        vs = votes.get(t)
        if not vs:
            unaligned.append(t); continue
        win = max(vs, key=lambda v: (len(vs[v]), T_all.count(v), len(v)))
        decided[t] = {'zh': win, 'n': len(vs[win]), 'by': '模型对齐',
                      'votes': {v: us for v, us in vs.items() if v != win}}

    rows = sorted(decided.items(), key=lambda x: (-x[1]['n'], x[0]))
    lines = ['| 原文 | 译文 | 状态 | 备注 |', '|------|------|------|------|']
    for t, r in rows:
        lines.append('| %s | %s | 确定 | 译文 %d 次（%s） |' % (t, r['zh'], r['n'], r['by']))
    out.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    var = collections.defaultdict(list)
    for t, r in decided.items():
        if re.search(r'[ぁ-ゟ]', t) or '法律' in (terms[t]['cat'] or ''):
            continue
        for v, us in r['votes'].items():
            if len(v) < 2 or v in r['zh'] or r['zh'] in v:
                continue
            for sc in ('spec', 'claims'):
                ks = sorted({k for (s2, k) in us if s2 == sc})
                if not ks:
                    continue
                s0, z0 = units[(sc, ks[0])]
                i = s0.find(t); j = z0.find(v)
                it = {'type': '术语不一致', 'source': 'translation', 'level': 'C', 'discovered_by': ['T'], 'origin': '术语表对齐',
                      'description': '「%s」全文多数译作「%s」（%d 次），%s处作「%s」（%d 次），同一原文前后译法不一致。' % (
                          t, r['zh'], r['n'], '、'.join(('【%04d】' % k) if sc == 'spec' else ('权%d' % k) for k in ks[:6]), v, len(us)),
                      'src_text': s0[max(0, i - 20):i + len(t) + 20], 'trans_text': z0[max(0, j - 20):j + len(v) + 20],
                      'suggestion': '「%s」统一为「%s」' % (v, r['zh'])}
                it['paragraph' if sc == 'spec' else 'claim_no'] = ks[0]
                var[sc].append(it)
    for sc in ('spec', 'claims'):
        (out.parent / ('_term_variants_%s.json' % sc)).write_text(
            json.dumps({'issues': var.get(sc, [])}, ensure_ascii=False, indent=1), encoding='utf-8')
    (out.parent / '_term_unaligned.json').write_text(json.dumps(unaligned, ensure_ascii=False), encoding='utf-8')
    lock(out)
    stat = {'ok': True, 'terms': len(rows), 'candidates': len(cand_rows), 'dropped': dict(drop),
            'by': dict(collections.Counter(r['by'] for _, r in rows)), 'unaligned': len(unaligned),
            'variants': {k: len(v) for k, v in var.items()}, 'model_terms': len(need), 'locked': True}
    log(json.dumps(stat, ensure_ascii=False))
    return stat


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dir', default='.')
    ap.add_argument('--candidates')
    ap.add_argument('-o', '--out')
    ap.add_argument('--no-llm', action='store_true')
    ap.add_argument('--verify', help='只校验术语表是否被改动')
    a = ap.parse_args()
    if a.verify:
        e = verify(a.verify)
        print(e or 'OK'); sys.exit(2 if e else 0)
    if not a.no_llm:
        raise SystemExit('模型对齐由门户工具 build_terminology 调用；单独运行请加 --no-llm（只出确定性部分）')
    build(a.dir, a.candidates, a.out, chat=None)


if __name__ == '__main__':
    main()

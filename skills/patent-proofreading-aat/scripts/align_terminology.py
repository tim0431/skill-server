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
import claim_mark as cm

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


def _frag(t, parent=''):
    if re.search(r'(又|及|等|中)$', t) or re.match(r'(前記|各|個)', t):
        return True
    if parent and t.startswith('性') and parent.endswith(t) and re.search(r'[ァ-ヿー]' + re.escape(t) + r'$', parent):
        return True
    return False


_COMPOUND_MASKS = {'請求': ('請求項', '請求の範囲'), '重合体': ('共重合体',)}
# 固定栏目或引用结构不计入单个词在正文中的出现次数。
_SYMBOL_HEADING_JA = re.compile(r'(?m)^[ \t　]*(?:[【［\[][ \t　]*符号の説明[ \t　]*[】］\]]|符号の説明)[ \t　]*$')
_SYMBOL_HEADING_ZH = re.compile(r'(?m)^[ \t　]*(?:[【［\[][ \t　]*附图(?:标记|标号)说明[ \t　]*[】］\]]|附图(?:标记|标号)说明)[ \t　]*$')
_REF_JA = re.compile(r'請求項[ \t　]*(?P<first>\d{1,4})(?P<rest>(?:[ \t　]*(?:、|，|,|若しくは|もしくは|ないし|乃至|又は|または|及び|および|から|～|〜|－|–|-)[ \t　]*(?:請求項[ \t　]*)?\d{1,4})*)(?:[ \t　]*(?:の)?(?:いずれか(?:一項)?|何れか(?:一項)?|のうちの一項))?[ \t　]*に記載(?:の|された|する|される|されている|[、。])')
_REF_ZH = re.compile(r'权利要求[ \t　]*\d{1,4}(?:[ \t　]*(?:、|，|,|或|及|和|至|到|～|〜|－|–|-)[ \t　]*(?:权利要求[ \t　]*)?\d{1,4})*(?:[ \t　]*(?:中)?(?:的)?(?:任意?一项|任一项|之一))?[ \t　]*(?:中)?[ \t　]*所述')
_REF_ZH_SINGLE = re.compile(r'权利要求[ \t　]*(?P<num>\d{1,4})[ \t　]*(?:中)?[ \t　]*所述')


def _without_fixed_context(text, term, target=False):
    if term == '符号':
        pattern = _SYMBOL_HEADING_ZH if target else _SYMBOL_HEADING_JA
        # 保持换行和 span 偏移，便于从未改写的原文/译文准确取引文。
        return pattern.sub(lambda m: ' ' * len(m[0]), text)
    if term == '記載':
        if target:
            return _REF_ZH.sub(lambda m: m[0][:-2] + '  ', text)
        return _REF_JA.sub(lambda m: m[0].replace('記載', '  '), text)
    return text


def fixed_phrase_preserves_translation(src, trans, suggestion):
    """只兜底两种已定位的误报，不豁免编号、术语本体或其他内容错误。"""
    words = re.findall(r'「([^」]+)」', suggestion or '')
    if len(words) != 2:
        return False
    a, b = words
    if _SYMBOL_HEADING_JA.fullmatch(src.strip()) and _SYMBOL_HEADING_ZH.fullmatch(trans.strip()):
        return (a, b) in {('标记', '标号'), ('标号', '标记'),
                          ('附图标记说明', '附图标号说明'), ('附图标号说明', '附图标记说明')} and a in trans
    if (a, b) not in {('所述', '记作'), ('所述', '记载')}:
        return False
    ja, zh = list(_REF_JA.finditer(src)), list(_REF_ZH_SINGLE.finditer(trans))
    return (len(ja) == len(zh) == 1 and not ja[0]['rest']
            and not re.search(r'いずれか|何れか|のうち', ja[0][0])
            and int(ja[0]['first']) == int(zh[0]['num']))


def _detect_trans_lang(text):
    try:
        import importlib.util as _ilu
        _pl = HERE.parents[2] / 'agentweb' / 'proofread_languages.py'
        if not _pl.is_file():
            _pl = Path('/opt/skill-server/agentweb/proofread_languages.py')
        if _pl.is_file():
            _sp = _ilu.spec_from_file_location('_pl_at', str(_pl))
            _m = _ilu.module_from_spec(_sp); _sp.loader.exec_module(_m)
            lg = _m.detect(text or '')
            if lg:
                return lg
    except Exception:
        pass
    t = text or ''
    kana = len(re.findall(r'[\u3041-\u3096\u30a1-\u30fa]', t))
    han = len(re.findall(r'[\u4e00-\u9fff]', t))
    lat = len(re.findall(r'[A-Za-z]', t))
    if kana >= 6 and (kana + han == 0 or kana >= 0.03 * (kana + han)):
        return 'ja'
    if lat >= 40 and lat > 2 * (kana + han):
        return 'en'
    return 'zh'


def _mask_src_text(s, t, allk, parent=''):
    """统计/匹配原文术语 t 前，先屏蔽含 t 的更长术语及已知复合词（如 請求項/共重合体），避免把子串当独立术语。"""
    masks = [L for L in allk if len(L) > len(t) and t in L]
    for m in _COMPOUND_MASKS.get(t, ()):
        if m not in masks:
            masks.append(m)
    if parent:
        p0 = parent.rstrip('等')
        if len(p0) > len(t) and t in p0 and p0 not in masks:
            masks.append(p0)
    if not masks:
        return s
    masks.sort(key=len, reverse=True)
    pat = '|'.join(re.escape(m) for m in masks)
    return re.sub(pat, lambda mm: '\u0000' * len(mm.group(0)), s)


def _src_matches(s, t, allk, parent=''):
    """返回原文 s 中属于 t 的独立匹配 span 列表；纯片假名按假名词界匹配（防 メタ 命中 サンクメタル）。"""
    ms = _mask_src_text(_without_fixed_context(s, t), t, allk, parent=parent)
    if re.fullmatch(r'[ァ-ヿー・]+', t):
        pat = re.compile(r'(?<![ァ-ヿー])' + re.escape(t) + r'(?![ァ-ヿー])')
        return [m.span() for m in pat.finditer(ms)]
    return [m.span() for m in re.finditer(re.escape(t), ms)]


def _valid_target_occ(z, v, r_zh, t, s, allk, parent=''):
    """校验译文段落 z 中对 v 的命中不是子串假阳性（Met/Meta in Thank-Metal、要求 in 权利要求、聚物 in 共聚物）。"""
    z = _without_fixed_context(z, t, target=True) if _without_fixed_context(s, t) != s else z
    if re.search(r'[A-Za-z]', v):
        pat = re.compile(r'(?<![A-Za-z0-9])' + re.escape(v) + r'(?![A-Za-z0-9])')
        spans = [m.span() for m in pat.finditer(z)]
    else:
        spans = [m.span() for m in re.finditer(re.escape(v), z)]
    if not spans:
        return []
    # 原文侧在该段根本没有独立命中（如 メタ 只出现在 サンクメタル 里，却对齐到 Metal）
    if not _src_matches(s, t, allk, parent=parent):
        return []
    # 纯 ASCII 译法配中文主译法时，多为公司名/型号误对齐
    if re.fullmatch(r'[A-Za-z0-9\-_]+', v) and re.search(r'[\u4e00-\u9fff]', r_zh) and len(v) <= 6:
        if re.search(r'(?<![A-Za-z0-9])' + re.escape(v) + r'(?![A-Za-z0-9])', s):
            pass  # 原文也原样出现该 ASCII 词则放行
        elif '-' in z[max(0, spans[0][0] - 8):min(len(z), spans[0][1] + 8)]:
            return []
    kept = []
    for a, b in spans:
        win = z[max(0, a - 4):min(len(z), b + 4)]
        # 1) v 与主译法 r_zh 同属一个更长中文词的子串（如「权利」+「要求」同在「权利要求」内）
        if re.search(r'[\u4e00-\u9fff]', v) and re.search(r'[\u4e00-\u9fff]', r_zh):
            # 取涵盖 [a, b) 的连续汉字块
            lo, hi = a, b
            while lo > 0 and re.match(r'[\u4e00-\u9fff]', z[lo - 1]):
                lo -= 1
            while hi < len(z) and re.match(r'[\u4e00-\u9fff]', z[hi]):
                hi += 1
            tok = z[lo:hi]
            if r_zh in tok and v in tok:
                continue
        # 2) 「共聚物」之于「聚物」（主译法为「聚合物」且原文含「共重合体」）
        if a > 0 and z[a - 1] == '共' and v.startswith('聚') and r_zh.startswith('聚') and ('共' + t) in s:
            continue
        kept.append((a, b))
    return kept


def _clean_quote(text, span, max_pad=22):
    """按单行/整句边界截取干净引文，不跨换行与【請求項N】前缀，不截断英文单词。"""
    a, b = span
    # 限制在所属单行内，避免跨段/跨附图标题换行
    ls = text.rfind('\n', 0, a) + 1
    le = text.find('\n', b)
    if le < 0:
        le = len(text)
    # 若单行里有句号，再收紧到单句内
    p0 = text.rfind('。', ls, a)
    if p0 >= ls:
        ls = p0 + 1
    p1 = text.find('。', b, le)
    if p1 >= b:
        le = p1 + 1
    # 剥掉行首的【請求項N】/ N、标记
    head = text[ls:a]
    hm = re.match(r'^\s*(?:[【\[［]\s*(?:請求項|权利要求)?\s*\d{1,4}\s*[】\]］]|\d{1,3}\s*[、.．])\s*', head)
    if hm:
        ls += hm.end()
    seg_a = max(ls, a - max_pad)
    seg_b = min(le, b + max_pad)
    # 向外微调到英文单词/数字边界，避免半词截断
    while seg_a > ls and text[seg_a - 1].isascii() and text[seg_a - 1].isalnum() and text[seg_a].isascii() and text[seg_a].isalnum():
        seg_a -= 1
    while seg_b < le and text[seg_b - 1].isascii() and text[seg_b - 1].isalnum() and text[seg_b].isascii() and text[seg_b].isalnum():
        seg_b += 1
    return text[seg_a:seg_b].strip()


_OKURI = set('りきちみびひけめれじぎげ')
_OKURI_WEAK = set('いうえくつるむぶぐね')  # 也常接在名词后（状況いかん），只出现一次时不足为凭


def _verb_stem(t, s_all):
    """汉字结尾、在原文里每次出现后面都紧跟送假名（繰り／離れ／通り…），且去掉末字后的前半段在原文里单独出现过 → 是从动词中间截断的残片。
    后接助词（の／に／を…）或「し／さ／す／せ」（サ变：固定し）的不算。"""
    if not re.search(KJ + '$', t):
        return False
    nxt = [s_all[m.end()] if m.end() < len(s_all) else '' for m in re.finditer(re.escape(t), s_all)]
    if not nxt or not all(c in _OKURI or c in _OKURI_WEAK for c in nxt):
        return False
    if not (any(c in _OKURI for c in nxt) or len(nxt) >= 2):
        return False
    # 只截掉「独立词 + 动词首字」这种跨词残片（周期的繰／以上離／形状通）；
    # 仕上・焼入・巻取・筋交 这类省略送假名的复合词，前半段本身不单独成词，保留。
    head = t[:-1]
    if len(head) < 2:
        return False
    return any(s_all[m.end():m.end() + 1] != t[-1] for m in re.finditer(re.escape(head), s_all))


def _load_units(d):
    units = {}
    for sc in ('spec', 'claims'):
        fs, ft = d / ('原文_%s.txt' % sc), d / ('译文_%s.txt' % sc)
        if not (fs.is_file() and ft.is_file()):
            continue
        stxt = fs.read_text(encoding='utf-8-sig')
        ttxt = ft.read_text(encoding='utf-8-sig')
        if sc == 'claims':
            su = cm.split_claims(stxt, keep_mark=False)
            tu = cm.split_claims(ttxt, keep_mark=False)
        else:
            su = pm.as_dict(pm.parse(stxt), body=True)
            tu = pm.as_dict(pm.parse(ttxt), body=True)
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


def _is_head_of(t, t2):
    """t 是复合词 t2 的中心词（日文中心词在词尾）：励磁コア ← コア；スコア 不算（コア 前接片假名）。"""
    if t == t2 or len(t) < 2 or not t2.endswith(t):
        return False
    prev = t2[-len(t) - 1]
    return not (re.fullmatch(r'[ァ-ヿ]', t[0]) and re.fullmatch(r'[ァ-ヿー]', prev))


def review_flags(decided, trans_lang='zh'):
    """不该直接标「确定」的条目 -> 原因。
    1e05：模型对齐只有 1 处、没有第二处印证，可能是误译本身（カタストロフィック→过氧化氢）。
    6d26：复合词译法不含上位词的译法（コア→铁芯 与 励磁コア→励磁芯），各路会按两条方向相反地改。"""
    flags = {}
    for t, r in decided.items():
        if r.get('by') == '模型对齐' and r.get('n', 0) <= 1:
            flags[t] = ('仅1处', '只出现 1 次，表内译法就是本案译文的写法，没有第二处印证，不代表译法已确认，按原文核对')
        elif trans_lang != 'zh' and r.get('by') == '模型对齐' and r.get('n', 0) <= 2:
            # 5514：外译方向（如 zh>ja）无外部术语表印证时，仅 2 次模型对齐易把偶发误译（如「向专利局提交的→特許庁」）锁死为确定术语
            flags[t] = ('待核', '外译方向仅模型对齐 %d 次且无术语表印证，可能含语境差异或偶发误译，按原文核对，不作锁定术语' % r.get('n', 0))
    for t2, r2 in decided.items():
        for t, r in decided.items():
            # 上位词限片假名词或 3 字以上（「可能」「方向」「以降」这类两字后缀在中文里常改写，不比）；
            # 复合词只出现 1 次的已按「仅1处」提示
            if not (re.fullmatch(r'[ァ-ヿー・]+', t) or len(t) >= 3) or r2.get('n', 0) < 2:
                continue
            if _is_head_of(t, t2) and r['zh'] not in r2['zh']:
                flags[t2] = ('待核', '与上位词「%s→%s」译法不一致，须人工确认用哪一种' % (t, r['zh']))
    return flags


def _user_gloss(d):
    """客户随任务上传的术语表（门户 file3、AAT 术语表 in/file2.csv/.tsv）与 用户术语表.md：原文 → [译法]。"""
    fs = [d / '用户术语表.md']
    for p in (d, d.parent, d.parent.parent):
        if (p / 'in').is_dir():
            fs += sorted((p / 'in').glob('file3.*'))
            for ext in ('csv', 'tsv'):
                f2 = p / 'in' / f'file2.{ext}'
                if f2.is_file() and f2 not in fs:
                    fs.append(f2)
    _HDR = {'原文', '日文', '术语', 'source', 'src', 'ja', 'jp', 'term', 'source_term'}
    ug = {}
    for f in fs:
        if not f.is_file() or f.suffix.lower() not in ('.md', '.csv', '.txt', '.tsv'):
            continue
        if f.suffix.lower() == '.csv':
            try:
                rows_iter = list(csv.reader(f.read_text(encoding='utf-8-sig', errors='ignore').splitlines()))
            except Exception:
                rows_iter = []
        else:
            rows_iter = [
                (ln.strip().strip('|').split('|') if ln.strip().startswith('|') else re.split(r'[,\t]', ln.strip()))
                for ln in f.read_text(encoding='utf-8-sig', errors='ignore').splitlines()
                if ln.strip()
            ]
        for raw_cells in rows_iter:
            cells = [str(c).strip() for c in raw_cells]
            if len(cells) < 2 or not cells[0] or not cells[1] or not set(cells[0]) - set('-: ') or cells[0].lower() in _HDR:
                continue
            zs = ug.setdefault(cells[0], [])
            for z in re.split(r'[/｜、；;]', cells[1]):
                z = z.strip()
                if z and z not in zs:
                    zs.append(z)
    return ug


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
    ug = _user_gloss(d)
    sim = lambda t: ''.join(charmap.get(ch, ch) for ch in t)

    trans_lang = _detect_trans_lang(T_all)
    cand_rows = list(csv.DictReader(open(candidates or d / 'candidates.csv', encoding='utf-8-sig')))
    terms, drop = {}, collections.Counter()
    for r in cand_rows:
        t = (r.get('original') or '').strip()
        if not t or t in terms:
            continue
        if (r.get('source') or '') == 'rule:alphanum':
            drop['附图号/编号'] += 1; continue
        par = (r.get('parent') or '').strip()
        if _frag(t, par) or _verb_stem(t, S_all):
            drop['切词残片'] += 1; continue
        terms[t] = {'from': '候选', 'cat': r.get('category') or '', 'parent': par, 'conf': (r.get('confidence') or '').strip()}
    hits = [k for k in tb if len(k) >= 2 and k in S_all and re.fullmatch(r'(' + KJ + r'+|[ァ-ヿー・]+)', k)]
    allk = set(hits) | set(terms)
    for k in hits:
        if k in terms:
            continue
        if not _src_matches(S_all, k, allk):
            drop['术语库反查·只在长词内'] += 1; continue
        terms[k] = {'from': '术语库反查', 'cat': '', 'parent': '', 'conf': ''}

    occ = {t: [u for u, (s, _) in units.items() if _src_matches(s, t, allk, parent=terms[t].get('parent', ''))] for t in terms}
    decided, need = {}, []
    for t, info in terms.items():
        P = occ[t]
        if not P:
            continue
        opts = list(ug.get(t, [])) + list(tb.get(t, []))
        if trans_lang == 'zh' and re.fullmatch(KJ + '+', t):
            opts.append(sim(t))
        opts = [o for o in dict.fromkeys(opts) if o]
        c = collections.Counter()
        for u in P:
            s, z = units[u]
            n_src = len(_src_matches(s, t, allk, parent=info.get('parent', '')))
            zz = _without_fixed_context(z, t, target=True) if _without_fixed_context(s, t) != s else z
            for v in opts:
                c[v] += min(_count(zz, v, opts), n_src)
        live = [v for v in c if c[v] > 0]
        total_src = sum(len(_src_matches(units[u][0], t, allk, parent=info.get('parent', ''))) for u in P)
        if len(live) == 1 and c[live[0]] >= total_src:
            decided[t] = {'zh': live[0], 'n': c[live[0]], 'by': '用户术语表' if live[0] in ug.get(t, []) else '术语库' if live[0] in tb.get(t, []) else '简体转写', 'votes': {}}
        else:
            need.append(t)

    votes = collections.defaultdict(lambda: collections.defaultdict(list))
    nul = collections.Counter()
    if chat and need:
        need_set = set(need)
        jobs = []
        for u, (s, z) in units.items():
            ts = {}
            for t in need_set:
                n_s = len(_src_matches(s, t, allk, parent=terms[t].get('parent', '')))
                if n_s:
                    ts[t] = n_s
            if ts:
                jobs.append((u, ts))

        def run(job):
            u, ts = job
            s, z = units[u]
            prompt = ('【日文原文】\n' + s + '\n\n【中文译文】\n' + z + '\n\n【术语及出现次数】\n' +
                      '\n'.join('%s\t%d' % (t, n) for t, n in ts.items()))
            if any(_without_fixed_context(s, t) != s for t in ts):
                prompt += '\n只对齐正文独立用法；不要计入栏目标题「符号の説明」内的「符号」，也不要计入「請求項…に記載」引用套语内的「記載」。'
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
                    s = units[u][0]
                    spans = _src_matches(s, t, allk, parent=terms[t].get('parent', ''))
                    if not spans:
                        continue
                    zz = _without_fixed_context(z, t, target=True) if _without_fixed_context(s, t) != s else z
                    for v in vs[:len(spans)]:
                        if isinstance(v, str) and v.strip() and v.strip() in zz:
                            votes[t][v.strip()].append(u)
                        else:
                            nul[t] += 1
        log('模型对齐：%d 段，失败 %d 段' % (len(jobs), errs))
    unaligned = []
    for t in need:
        vs = votes.get(t)
        if not vs:
            unaligned.append(t); continue
        # 客户术语表的译法优先；票数打平时术语库/简体转写优先，最后才看全文出现次数
        # （「上述」两处各译「上述」「所述」，旧版按全文次数选了「所述」，把译对的一处报成要改）
        pref = set(ug.get(t, []))
        known = set(tb.get(t, [])) | ({sim(t)} if re.fullmatch(KJ + '+', t) else set())
        win = max(vs, key=lambda v: (v in pref, len(vs[v]), v in known, T_all.count(v), len(v)))
        decided[t] = {'zh': win, 'n': len(vs[win]), 'by': '用户术语表' if win in pref else '模型对齐',
                      'votes': {v: us for v, us in vs.items() if v != win}}

    flags = review_flags(decided, trans_lang=trans_lang)
    rows = sorted(decided.items(), key=lambda x: (-x[1]['n'], x[0]))
    lines = ['| 原文 | 译文 | 状态 | 备注 |', '|------|------|------|------|']
    for t, r in rows:
        note = '译文 %d 次（%s）' % (r['n'], r['by'])
        if t in flags:
            lines.append('| %s | %s | %s | %s；%s |' % (t, r['zh'], flags[t][0], note, flags[t][1]))
        else:
            lines.append('| %s | %s | 确定 | %s |' % (t, r['zh'], note))
    if flags:
        log('术语表待核 %d 条（单次模型对齐或与上位词译法不一致）' % len(flags))
    out.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    var = collections.defaultdict(list)
    if trans_lang == 'zh':
        for t, r in decided.items():
            if re.search(r'[ぁ-ゟ]', t) or '法律' in (terms[t]['cat'] or ''):
                continue
            par = terms[t].get('parent', '')
            for v, us in r['votes'].items():
                if len(v) < 2 or v in r['zh'] or r['zh'] in v or v in ug.get(t, []):
                    continue
                for sc in ('spec', 'claims'):
                    ks_all = sorted({k for (s2, k) in us if s2 == sc})
                    if not ks_all:
                        continue
                    valid_hits = []
                    for k in ks_all:
                        s_k, z_k = units[(sc, k)]
                        s_spans = _src_matches(s_k, t, allk, parent=par)
                        z_spans = _valid_target_occ(z_k, v, r['zh'], t, s_k, allk, parent=par)
                        if s_spans and z_spans:
                            valid_hits.append((k, s_k, z_k, s_spans[0], z_spans[0]))
                    if not valid_hits:
                        continue
                    k0, s0, z0, sp_s, sp_z = valid_hits[0]
                    ks = [h[0] for h in valid_hits]
                    it = {'type': '术语不一致', 'source': 'translation', 'level': 'C', 'discovered_by': ['T'], 'origin': '术语表对齐',
                          'description': ('「%s」客户术语表译作「%s」（本案 %d 次），%s处作「%s」（%d 次），与术语表不一致。'
                                          if r['by'] == '用户术语表' else
                                          '「%s」全文多数译作「%s」（%d 次），%s处作「%s」（%d 次），同一原文前后译法不一致。') % (
                              t, r['zh'], r['n'], '、'.join(('【%04d】' % k) if sc == 'spec' else ('权%d' % k) for k in ks[:6]), v, len(ks)),
                          'src_text': _clean_quote(s0, sp_s), 'trans_text': _clean_quote(z0, sp_z),
                          'suggestion': '「%s」统一为「%s」' % (v, r['zh'])}
                    it['paragraph' if sc == 'spec' else 'claim_no'] = k0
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

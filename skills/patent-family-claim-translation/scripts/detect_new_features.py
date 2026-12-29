#!/usr/bin/env python3
"""
新增特征检测脚本

将翻译后的中文权利要求与母案中文文本（说明书，可含权利要求书）逐要素比对，
检测外文权利要求中有、但母案中不存在的新增技术特征。

判据（按权利要求要素逐条，而不是整项关键词比例）：
  - 要素里的数值限定（5nm～100nm、1.5N/15mm 以上、40°～50° 等）在母案里找不到 → Type A
  - 要素原样（归一「所述/该/上述」等措辞后）在母案权利要求书里 → Type C（不输出）
  - 只在母案说明书里有、母案权利要求书没有（母案文本含权利要求书时）→ Type B（说明书记载、权利要求未记载）
  - 母案里没有原句：按汉字二元组覆盖率判 C / B / A
母案文本含权利要求书时，还输出母案独立权利要求里有、外文权利要求里找不到的要素（element_removed）。

用法：
  python3 detect_new_features.py \
    --claims-cn 译文.txt \
    --parent-cn 母案中文.txt \
    -o new_features.csv
"""

import argparse
import csv
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path


_REF_NUM_RE = re.compile(r'[（(]\s*[0-9A-Za-z]+(?:\s*[、,，\-～~]\s*[0-9A-Za-z]+)*\s*[）)]')


def _strip_ref_nums(s):
    """6a7d：剥掉括号附图标记，如 (110)、（100a）、(10、20)，避免干扰母案比对。"""
    return _REF_NUM_RE.sub('', s)


def norm(s):
    """措辞归一：全半角、附图标记、空白、「所述/该/上述/前述」、常见量词与连接词、标点、波浪号写法。"""
    s = unicodedata.normalize('NFKC', str(s or ''))
    s = _strip_ref_nums(s)
    s = re.sub(r'\s+', '', s)
    s = re.sub(r'[〜~∼]', '～', s)
    s = re.sub(r'(所述|上述|前述|该|其中|并且|而且|以及|其还具备|还具备|其具备|具备|包括|包含|一个以上的|1个以上的|各自的|各自|多个|各个|各|一种)(?!此)', '', s)
    s = re.sub(r'[，,；;：:。、]', '', s)
    return s


def _clause_match(n, sentences_n):
    """检查要素 n 是否在母案某单句（或句内分句）中实质一致（含定语语序微调）。"""
    if not n or len(n) < 4:
        return False
    fb = {n[i:i + 2] for i in range(len(n) - 1)}
    if not fb:
        return False
    core_n = re.sub(r'[的中内上在于与及并而向沿为有]', '', n)
    cb = {core_n[i:i + 2] for i in range(len(core_n) - 1)} if len(core_n) >= 4 else set()
    for sent in sentences_n:
        if n in sent:
            return True
        if len(sent) < len(n) * 0.7:
            continue
        sb = {sent[i:i + 2] for i in range(len(sent) - 1)}
        if len(fb & sb) / len(fb) >= 0.80:
            return True
        if cb:
            core_s = re.sub(r'[的中内上在于与及并而向沿为有]', '', sent)
            csb = {core_s[i:i + 2] for i in range(len(core_s) - 1)}
            if len(cb & csb) / len(cb) >= 0.85:
                return True
    return False


_UNIT = r'(?:[A-Za-zμΩ°%‰℃]+(?:/[0-9]*[A-Za-z]+)?(?:\^?[-−]?\d)?)'
_NUM = r'[-−]?\d+(?:\.\d+)?'
_NUMTOK = re.compile(r'%s\s*%s?(?:\s*～\s*%s\s*%s?)?(?:以上|以下|未満|以内|超)?' % (_NUM, _UNIT, _NUM, _UNIT))


def num_tokens(s):
    """要素里的数值限定：只取带单位、带范围或带小数的数值（权项引用号、Re(550) 里的 550 不算）。"""
    s = unicodedata.normalize('NFKC', str(s or ''))
    s = re.sub(r'[〜~∼]', '～', s)
    s = re.sub(r'权利要求\s*\d+(?:\s*[至或和、~～-]\s*\d+)*', '', s)
    s = re.sub(r'第\s*\d+', '', s)
    s = _strip_ref_nums(s)
    s = re.sub(r'[A-Za-z]+\(\d+\)', '', s)
    out = []
    for m in _NUMTOK.finditer(s):
        t = re.sub(r'\s+', '', m.group(0))
        t = re.sub(r'(以上|以下|未満|以内|超)$', '', t)
        if re.search(r'[A-Za-zμΩ°%‰℃]', t) or '～' in t or '.' in t:
            out.append(t)
    return out


_HDR_CLAIMS = re.compile(r'^[ \t\u3000═=\-*#]*权\s*利\s*要\s*求\s*书[ \t\u3000═=\-*#]*$', re.MULTILINE)
_PAGE_HDR = re.compile(r'^[ \t\u3000═=\-*#]*(?:权\s*利\s*要\s*求\s*书|说\s*明\s*书(?:\s*附\s*图)?|\d+\s*/\s*\d+\s*页)[ \t\u3000═=\-*#]*$', re.MULTILINE)


def _has_num(hay, tok):
    """数值限定按完整数值找：15nm～100nm 里不算有 5nm～100nm。"""
    return re.search(r'(?<![\d.])' + re.escape(norm(tok)) + r'(?![\d])', hay) is not None


def split_parent(text):
    """母案文本拆成（权利要求书, 说明书）。
    有「权利要求书」标题时按行首 1、2、3… 编号找权项所在区间（公开文本的页眉
    「权利要求书」「说明书」会夹在权项中间，不能按标题切）。
    6f73：没有标题也要认——公开文本常直接以「1.一种…」开头，后接发明名称/技术领域/[0001]。
    旧版无标题就整篇算说明书，母案权项里的原句全被判 Type B「权利要求未记载」。
    无标题时要求：权项串在文首（只容页眉/空行）、至少 2 项，且其后确有说明书正文
    标记或权项措辞，才切分；否则仍整篇算说明书。"""
    span = _claim_run(text)
    if not span:
        return '', text
    a, b = span
    if _HDR_CLAIMS.search(text):
        return _PAGE_HDR.sub('', text[a:b]), text[:a] + '\n' + text[b:]
    if _PAGE_HDR.sub('', text[:a]).strip():
        return '', text                      # 编号串不在文首，不敢认作权利要求书
    claims = _PAGE_HDR.sub('', text[a:b])
    if max(len(_best_run(p, claims)) for p in _CLAIM_PATS) < 2:
        return '', text                      # 只有一项，不足以判定
    tail = text[b:]
    if not (_DESC_BOUNDARY.search(tail) or _CLAIM_HINT.search(claims)):
        return '', text
    # 权项串与说明书之间常夹一行发明名称（无标点、短），不属于权利要求书
    lines = claims.rstrip().split('\n')
    if len(lines) >= 2 and _DESC_BOUNDARY.match(tail.lstrip()):
        last = lines[-1].strip()
        if last and len(last) <= 40 and not re.search(r'[。；;，,、：:]', last):
            claims = '\n'.join(lines[:-1]).rstrip() + '\n'
    return claims, tail


_CLAIM_PATS = [
    re.compile(r'^[ \t\u3000]*[\[【［]\s*权利要求\s*(\d+)\s*[\]】］][ \t\u3000]*', re.MULTILINE),
    re.compile(r'^[ \t\u3000]*(\d+)\s*[\.\、．\)）][ \t\u3000]*', re.MULTILINE),
    re.compile(r'^[ \t\u3000]*权利要求\s*(\d+)\s*[\.\、．:：][ \t\u3000]*', re.MULTILINE),
]


# 说明书正文的起点标记：权项串编号遇到它就停，避免把说明书里的编号列表接进权项
_DESC_BOUNDARY = re.compile(
    r'^[ \t\u3000]*(?:[\[【［]\s*)?'
    r'(?:说\s*明\s*书\s*摘\s*要|摘\s*要|技\s*术\s*领\s*域|背\s*景\s*技\s*术'
    r'|发\s*明\s*内\s*容|附\s*图\s*说\s*明|具\s*体\s*实\s*施\s*方\s*式'
    r'|发明名称|说\s*明\s*书\s*附\s*图)'
    r'|^[ \t\u3000]*[\[【]\d{4}[\]】]', re.MULTILINE)
# 权项措辞（无标题时用来确认文首那串编号确实是权利要求，而不是说明书编号段落）
_CLAIM_HINT = re.compile(r'其特征在于|如权利要求|根据权利要求|按照权利要求|所述的|一种')


def _best_run(pat, text):
    """编号从 1 起递增的最长一串行首编号。

    6f73：允许缺号。权利要求修改时会删除权项（如 196616 删了权3，译文编号为
    1,2,4,5…13），旧版要求严格 +1 连续，遇缺号即断在 2，权4~13 全被并进权2，
    导致 claim_no 错乱、把「12. 一种旋转电机」这类编号串当成特征。
    改为只要求严格递增；但两项之间若出现说明书正文标记则停止，防止跨 section 串接。
    """
    seqs, cur = [], []
    for m in pat.finditer(text):
        n = int(m.group(1))
        if n == 1:
            cur = [m]
            seqs.append(cur)
        elif cur and n > int(cur[-1].group(1)):
            if _DESC_BOUNDARY.search(text[cur[-1].end():m.start()]):
                cur = []          # 已进说明书，本串到此为止
            else:
                cur.append(m)
    return max(seqs, key=len) if seqs else []


def _run_tail(text, last):
    t = re.search(r'^[ \t\u3000]*(?:[\[【［]\s*)?(?:说\s*明\s*书\s*摘\s*要|摘\s*要|技\s*术\s*领\s*域|发明名称|说\s*明\s*书\s*附\s*图)|^[ \t\u3000]*【?(?:\d{4}|[０-９]{4})】|^[ \t\u3000]*\[\d{4}\]', text[last.end():], re.MULTILINE)
    return last.end() + t.start() if t else len(text)


def _claim_run(text):
    for pat in _CLAIM_PATS:
        best = _best_run(pat, text)
        if len(best) >= 1:
            return best[0].start(), _run_tail(text, best[-1])
    return None


def split_claims(text):
    """分割中文权利要求文本"""
    # 只认行首的权项起点；正文里的「如权利要求1所述」是引用，不是新的一项。
    # 编号须从 1 起逐项递增（取最长的一串），说明书里别的编号列表不会被当成权项。
    patterns = _CLAIM_PATS

    for pat in patterns:
        best = _best_run(pat, text)
        if best:
            ends = [mm.start() for mm in best[1:]]
            ends.append(_run_tail(text, best[-1]))
            claims = []
            for mm, e in zip(best, ends):
                claim_text = _PAGE_HDR.sub('', text[mm.end():e]).strip()
                claims.append({
                    'claim_no': int(mm.group(1)),
                    'text': claim_text,
                    # 从属项以引用其他权项开头（「如权利要求1所述的…」）；
                    # 独立项正文里也可引用（「权利要求1～10中任一项所述的传感器」作为部件），
                    # 故只看开头，不用「前60字含引用」判（6f73：母案权11 会被误判从属）。
                    'is_independent': not re.match(
                        r'^[ \t\u3000]*(?:根据|如|按照|依据)?权利要求\s*\d+', claim_text),
                })
            return claims

    return [{'claim_no': 1, 'text': text, 'is_independent': True}]


def extract_features(claim_text):
    """权利要求 → 要素（按逗号、分号、句号、换行切；避免把独立短部件并入相邻技术特征）。"""
    parts = [p.strip() for p in re.split(r'[，,；;。\n]', claim_text)]
    out = []
    for p in parts:
        if not p:
            continue
        p = re.sub(r'^(其中|并且|而且|且|以及|并|所述|该|上述|其特征在于|其还具备|还具备|其具备|具备|包括|包含|及)[：:]?', '', p).strip()
        if not p:
            continue
        if out and len(norm(p)) < 4 and not num_tokens(p):
            out[-1] = out[-1] + '，' + p
        else:
            out.append(p)
    _FUNC_FRAG = re.compile(r'^(?:也|还|均|都|已|被|可|可以|能够)?(?:得到|被)?(?:满足|成立|实现|完成|限定|设置|配置|如上所述|如下所示|由此|从而|进而|因此|并且|而且)+$')
    return [f for f in out if len(norm(f)) >= 5 and not _FUNC_FRAG.match(norm(f)) and not re.match(r'^(根据|如|按照)?权利要求\s*\d+', f)]


def bigrams(s):
    s = re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]', '', s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def classify(feature, parent_claims_n, parent_desc_n, parent_bi,
             parent_claims_sents=None, parent_desc_sents=None):
    """返回 (类型, 母案状态说明)。"""
    n = norm(feature)
    has_claims = bool(parent_claims_n)
    all_n = parent_claims_n + parent_desc_n
    nums = num_tokens(feature)
    miss = [t for t in nums if not _has_num(all_n, t)]
    if miss:
        return 'Type A', '数值限定 %s 母案未记载' % '、'.join(miss[:3])
    if has_claims and (n in parent_claims_n or (parent_claims_sents and _clause_match(n, parent_claims_sents))):
        return 'Type C', '母案权利要求书有记载'
    if n in parent_desc_n or (parent_desc_sents and _clause_match(n, parent_desc_sents)):
        if has_claims:
            return 'Type B', '母案说明书有记载，母案权利要求书未记载'
        return 'Type C', '母案说明书有记载'
    if has_claims and nums and not any(_has_num(parent_claims_n, t) for t in nums):
        return 'Type B', '数值限定 %s 仅见于母案说明书' % '、'.join(nums[:3])
    fb = bigrams(n)
    ratio = len(fb & parent_bi) / len(fb) if fb else 1.0
    if ratio >= 0.9:
        return 'Type C', '措辞差异（二元组覆盖 %.0f%%）' % (ratio * 100)
    if ratio >= 0.6:
        return 'Type B', '母案部分记载（二元组覆盖 %.0f%%）' % (ratio * 100)
    return 'Type A', '母案未见（二元组覆盖 %.0f%%）' % (ratio * 100)


def analyze_scope_change(claims, parent_claims):
    """保护范围变化：从属项数、母案独立权利要求要素在外文权利要求里找不到。"""
    changes = []
    if not parent_claims:
        return changes
    foreign_dep = len([c for c in claims if not c['is_independent']])
    parent_dep = len([c for c in parent_claims if not c.get('is_independent')])
    if foreign_dep > parent_dep:
        changes.append({'type': 'more_dependent', 'claim_no': '-',
                        'desc': f'外文权利要求比母案多 {foreign_dep - parent_dep} 项从属权利要求'})
    elif foreign_dep < parent_dep:
        changes.append({'type': 'fewer_dependent', 'claim_no': '-',
                        'desc': f'外文权利要求比母案少 {parent_dep - foreign_dep} 项从属权利要求'})
    foreign_n = norm(''.join(c['text'] for c in claims))
    foreign_sents = [norm(s) for c in claims for s in re.split(r'[，,；;。\n]', c['text']) if len(norm(s)) >= 4]
    foreign_ind_n = norm(''.join(c['text'] for c in claims if c.get('is_independent')))
    foreign_ind_sents = [norm(s) for c in claims if c.get('is_independent') for s in re.split(r'[，,；;。\n]', c['text']) if len(norm(s)) >= 4]
    foreign_bi = bigrams(foreign_n)
    seen = set()
    for pc in parent_claims:
        if not pc.get('is_independent'):
            continue
        for f in extract_features(pc['text']):
            n = norm(f)
            if n in seen or n in foreign_ind_n or _clause_match(n, foreign_ind_sents):
                continue
            # 若已在从属权利要求中出现，降为从属限缩提醒而非整篇未见
            if n in foreign_n or _clause_match(n, foreign_sents):
                continue
            nums = num_tokens(f)
            fb = bigrams(n)
            ratio = len(fb & foreign_bi) / len(fb) if fb else 1.0
            if any(not _has_num(foreign_n, t) for t in nums) or ratio < 0.6:
                seen.add(n)
                changes.append({'type': 'element_removed', 'claim_no': f'母案权{pc["claim_no"]}',
                                'desc': f'母案独立权利要求要素在外文权利要求中未见（保护范围可能更宽）：{f[:80]}'})
    return changes


def main():
    parser = argparse.ArgumentParser(description='译文 vs 母案 新增特征检测')
    parser.add_argument('--claims-cn', required=True, help='翻译后的中文权利要求')
    parser.add_argument('--parent-cn', required=True, help='母案中文文本（说明书，可含权利要求书）')
    parser.add_argument('-o', '--output', default='new_features.csv', help='输出 CSV 文件路径')
    args = parser.parse_args()

    claims_text = Path(args.claims_cn).read_text(encoding='utf-8')
    parent_text = Path(args.parent_cn).read_text(encoding='utf-8')

    claims = split_claims(claims_text)
    p_claims_text, p_desc_text = split_parent(parent_text)
    parent_claims = split_claims(p_claims_text) if p_claims_text.strip() else []
    pc_n, pd_n = norm(p_claims_text), norm(p_desc_text)
    pc_sents = [norm(s) for s in re.split(r'[。；;\n]', p_claims_text) if len(norm(s)) >= 4]
    pd_sents = [norm(s) for s in re.split(r'[。；;\n]', p_desc_text) if len(norm(s)) >= 4]
    parent_bi = bigrams(pc_n + pd_n)

    results = []
    counts = defaultdict(int)
    for claim in claims:
        for feature in extract_features(claim['text']):
            ftype, status = classify(feature, pc_n, pd_n, parent_bi, pc_sents, pd_sents)
            counts[ftype] += 1
            if ftype not in ('Type A', 'Type B'):
                continue
            if ftype == 'Type A':
                impact = '独立权利要求新增特征 → 保护范围缩小' if claim['is_independent'] else '新增从属特征'
            else:
                impact = '保护范围限缩（上位→下位/取自说明书）'
            results.append({'claim_no': claim['claim_no'], 'feature': feature[:100], 'feature_type': ftype,
                            'parent_status': status, 'impact': impact})

    scope_changes = analyze_scope_change(claims, parent_claims)

    print("新增特征检测完成:", file=sys.stderr)
    print(f"  母案文本：{'含权利要求书（%d 项）' % len(parent_claims) if parent_claims else '仅说明书'}", file=sys.stderr)
    print(f"  Type A (纯新增):  {counts.get('Type A', 0)}", file=sys.stderr)
    print(f"  Type B (上位→下位/取自说明书): {counts.get('Type B', 0)}", file=sys.stderr)
    print(f"  Type C (母案已有):  {counts.get('Type C', 0)}", file=sys.stderr)
    print(f"  total features:    {sum(counts.values())}", file=sys.stderr)
    if scope_changes:
        print("\n保护范围变化:", file=sys.stderr)
        for sc in scope_changes:
            print(f"  [{sc['type']}] {sc['desc']}", file=sys.stderr)

    with open(args.output, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['claim_no', 'feature', 'feature_type', 'parent_status', 'impact'])
        for r in results:
            writer.writerow([r['claim_no'], r['feature'], r['feature_type'], r['parent_status'], r['impact']])
        if scope_changes:
            writer.writerow([])
            writer.writerow(['# 保护范围变化提示'])
            for sc in scope_changes:
                writer.writerow([sc['claim_no'], sc['type'], sc['desc']])

    print(f"\n输出: {args.output}", file=sys.stderr)


if __name__ == '__main__':
    main()

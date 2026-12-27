#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scan_template_sentences.py —— 同型模板句的「断句层次」一致性扫描

为什么需要这个检查
------------------
同一句日语模板在全文复用多次时（剖视图说明「～を含む…に平行な仮想平面」、
「～に設けられた…」、「～場合に、…する」等），中文必须使用**同一套断句与定语
层次**。译者逐句翻译时，很容易在个别句子上把介词/助词挪个位置：每句单独看都通顺，
但那一句的定语层次已被压平，语义已经变了。

典型案例（233853 【0070】剖面图说明，同一句模出现 6 次）：
  多数句：図５は、…切断線Ｌ１を含むＹＺ平面に平行な仮想平面における…
          → …观察「与〔包含图1所示的切断线L1的YZ平面〕平行」的假想平面中…
  离群句：図１４の右図は、…切断線Ｌ４を含むＹＺ平面に平行な仮想平面…
          → …观察「包含图9所示的切断线L4的〔与YZ平面平行〕」的假想平面中…
  后者把「与」从包住「包含…的YZ平面」的位置挪到了「平行」前面，两个「与」并成
  一个，语义由"与该平面平行的面"变成"该平面本身包含L4"。句句通顺，层级全错。

判据：关系词的出现顺序，而不是整体相似度
----------------------------------------
先按原文把「同一句模」的句子聚成组，再在组内比较**关系词序列**（与／包含／平行／
沿／位于／设置／相对／所…）。整体相似度无法分辨这类错误——图号、图名、部件名的
差异（「分解斜視図」vs「斜視図」、「图6、图7及图8」vs「图14及图15」）会淹没层次
差异，实测同一句模内 0.89–0.97 全都混在一起。关系词序列则对内容词不敏感：
  · 只是多了/少了内容词（分解、图号个数）→ 关系词顺序不变，不报；
  · 关系词前后位置被挪动 → 逆序数上升，报为候选。

还要加一道门限：只与**原文本身高度同型**（骨架相似度≥0.90）的句子比。原文自己换了
句子结构时（如 232838【0016】「…に形成された…ラックギヤ部ＲＧ３は、…とかみ合う」，
主语从齿轮变成齿条），译文理应跟着变，那不是断句不一致，比了只会误报。

用法
----
    python scripts/scan_template_sentences.py 原文.txt 译文.txt
    python scripts/scan_template_sentences.py jp.txt cn.txt --top 12
    python scripts/scan_template_sentences.py jp.txt cn.txt --min-inv 1 --show-all

输出为候选清单，须回读原文确认，不能直接当结论。--show-all 会连"关系词顺序一致"
的同型组也打印出来，用于人工通读。

输入为纯文本（先用 scripts/extract_text.py 从 docx 抽出），段号形如「【０００１】」。
"""
import argparse
import re
import sys
import unicodedata
import time
from collections import Counter, defaultdict
from itertools import combinations

NUM_OR_MARK = re.compile(
    r'[０-９0-9]+|[Ａ-ＺA-Z]{1,3}[０-９0-9]{0,3}[Ａ-ＺA-Z]?'
)
P_MARK = re.compile(r'^\[P\d+\]\s*')
SENT_END = re.compile(r'(?<=[。．！？!?])')

# 关系词：决定定语/介词层次的那几个字眼。长词优先，避免「相对于」被切成「相对」+「于」。
REL_TOKENS = re.compile(
    r'相对于|关于|对于|以及|包含|平行|位于|设置|形成|相对|沿|与|被|将|所'
)


def norm(s: str) -> str:
    return unicodedata.normalize('NFKC', s)


def ablate(s: str) -> str:
    """把数字与附图标记换成 #，得到与内容无关的骨架。"""
    s = NUM_OR_MARK.sub('#', norm(s))
    return re.sub(r'\s+', '', s)


def rel_seq(s: str):
    """抽出关系词序列。内容词、图号、部件名一律不参与。"""
    return REL_TOKENS.findall(ablate(s))


def split_blocks(text: str):
    """按段号切块，返回 [(段号, 正文)]。

    兼容两种来源：extract_text.py 输出的「[P12] 【０００１】本文」，
    以及「【０００１】」独立成行、正文另起一段的排版。
    """
    out, cur, buf = [], 'PRE', []
    for line in text.splitlines():
        t = P_MARK.sub('', norm(line)).strip()
        if not t:
            continue
        m = re.match(r'^[\s\u3000]*[【\[](\d{4})[】\]]\s*(.*)$', t)
        if m:
            if buf:
                out.append((cur, ''.join(buf)))
            cur, buf = m.group(1), [m.group(2)]
        else:
            buf.append(t)
    if buf:
        out.append((cur, ''.join(buf)))
    return out


def split_sent(block: str):
    return [p.strip() for p in SENT_END.split(block) if p.strip()]


def align_sentences(src_blocks, dst_blocks):
    """按段号配对；块内句数相等则逐句配对，否则整块配对。"""
    dmap = dict(dst_blocks)
    pairs = []          # (段号, 句序, 原文句, 译文句)
    for no, sblock in src_blocks:
        if no not in dmap:
            continue
        dblock = dmap[no]
        ss, ds = split_sent(sblock), split_sent(dblock)
        if ss and len(ss) == len(ds):
            for i, (a, b) in enumerate(zip(ss, ds), 1):
                pairs.append((no, i, a, b))
        else:
            pairs.append((no, 0, sblock, dblock))
    return pairs


def has_marks(blocks):
    """块号是否真的带段号（首个块号既非 PRE 也非纯数字以外的东西）。"""
    return any(re.fullmatch(r'\d{4}', no) for no, _ in blocks)


def align_by_order(src_blocks, dst_blocks, gap=0.7):
    """译文无段号时的兜底：把两侧都拆成句子，按句序做单调对齐。

    中文撰写稿常常整篇不带【０００１】，此时按段号配对会一句都配不上，
    而且会**静默返回"未发现"**（假阴性，比报错更危险）。故以句为单位重新对齐：
    代价 = 长度比偏离 + 附图标记差距，允许少量相互跳过（跳一句 0.7）。
    """
    src = [(no, s) for no, blk in src_blocks for s in split_sent(blk)]
    dst = [(None, s) for _, blk in dst_blocks for s in split_sent(blk)]
    n, m = len(src), len(dst)
    if not n or not m:
        return []
    INF = float('inf')
    D = [[INF] * (m + 1) for _ in range(n + 1)]
    B = [[None] * (m + 1) for _ in range(n + 1)]
    D[0][0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            d = D[i][j]
            if d == INF:
                continue
            if i < n and j < m:
                ta = set(re.findall(r'\d+', ablate(src[i][1])))
                tb = set(re.findall(r'\d+', ablate(dst[j][1])))
                # 两句都没数字时无法比较附图标记，按"同型"处理，只靠长度比定距离
                jac = len(ta & tb) / len(ta | tb) if (ta | tb) else 1.0
                r = len(dst[j][1]) / max(len(src[i][1]), 1)
                cost = 1.2 * abs(r - 0.72) + 0.3 * (1.0 - jac)
                if d + cost < D[i + 1][j + 1]:
                    D[i + 1][j + 1] = d + cost
                    B[i + 1][j + 1] = 'M'
            if i < n and d + gap < D[i + 1][j]:
                D[i + 1][j] = d + gap
                B[i + 1][j] = 'U'
            if j < m and d + gap < D[i][j + 1]:
                D[i][j + 1] = d + gap
                B[i][j + 1] = 'L'
    pairs = []
    i, j = n, m
    while i > 0 and j > 0:
        if B[i][j] == 'M':
            pairs.append((src[i - 1][0], 0, src[i - 1][1], dst[j - 1][1]))
            i -= 1
            j -= 1
        elif B[i][j] == 'U':
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return pairs


def lcs_len(a: str, b: str) -> int:
    """真·最长公共子序列长度（句子短，DP 足够快；不用 find_longest_match 的单块近似）。"""
    if not a or not b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0]
        for j, cb in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if ca == cb else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return 2.0 * lcs_len(a, b) / (len(a) + len(b))


def _matched_positions(xs, ys):
    """把 xs 的关系词按 xs 的顺序贪心匹配到 ys 的位置上，返回 ys 中的下标序列。"""
    used = [False] * len(ys)
    pos = []
    for t in xs:
        for k, u in enumerate(ys):
            if not used[k] and u == t:
                used[k] = True
                pos.append(k)
                break
    return pos


def inversions(xs, ys) -> int:
    """两个关系词序列的逆序数：0 = 顺序一致（允许增删），>0 = 关系词被挪了位置。"""
    pos = _matched_positions(xs, ys)
    return sum(1 for i in range(len(pos)) for j in range(i + 1, len(pos)) if pos[i] > pos[j])


MAX_LCS = 400
PARTIAL = [False]


def find_groups(sk_src, n=12, min_group=3, max_ratio=0.30,
                min_shared=25, min_cover=0.45, max_size=12, budget=240):
    """按原文骨架把"同一句模"的句子聚成组。

    预筛用 n-gram 倒排（避免全量 O(N²)），复核用「公共片段既够长、又占短句一定比例」。
    句模复用时句首常有「また、」「具体的には、」「図１４の右図は、」这类差异，
    所以比例阈值不能取太严（默认 0.45），否则整组都聚不起来。
    """
    idx = defaultdict(set)
    for k, s in enumerate(sk_src):
        for g in {s[i:i + n] for i in range(len(s) - n + 1)}:
            if '#' not in g:
                idx[g].add(k)

    total, parent = max(len(sk_src), 1), list(range(len(sk_src)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    cand = set()
    for ids in idx.values():
        if not 2 <= len(ids) <= total * max_ratio:
            continue
        for i, j in combinations(sorted(ids), 2):
            cand.add((i, j))

    cnts = [Counter(s) for s in sk_src]
    t_end = time.monotonic() + budget if budget else None
    for i, j in sorted(cand):
        if t_end and time.monotonic() > t_end:
            print('[WARN] 同型句成组超过 %d 秒，只用已比对的部分输出（部分结果）' % budget, file=sys.stderr)
            PARTIAL[0] = True
            break
        a, b = sk_src[i], sk_src[j]
        short = min(len(a), len(b))
        if short < min_shared:
            continue
        # 公共子序列长度不超过字符多重集交集：交集都不够时不必跑 O(len²) 的 LCS（7af5：序列表长句拖到 500 秒）
        ub = sum((cnts[i] & cnts[j]).values())
        if ub < min_shared or ub / short < min_cover:
            continue
        l = lcs_len(a[:MAX_LCS], b[:MAX_LCS])
        if l >= min_shared and l / min(short, MAX_LCS) >= min_cover:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri

    buckets = defaultdict(list)
    for k in range(len(sk_src)):
        buckets[find(k)].append(k)

    groups = []
    for ids in buckets.values():
        if len(ids) < min_group:
            continue
        # 并查集有传递性：用 medoid 收敛回真正的同型组
        if len(ids) > 60:
            continue
        medoid = max(ids, key=lambda a: sum(ratio(sk_src[a][:MAX_LCS], sk_src[b][:MAX_LCS]) for b in ids))
        keep = [k for k in ids
                if k == medoid or lcs_len(sk_src[medoid][:MAX_LCS], sk_src[k][:MAX_LCS]) >= min_shared]
        if min_group <= len(keep) <= max_size:
            groups.append(sorted(keep))
    return groups


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('src', help='原文纯文本（含段号）')
    ap.add_argument('dst', help='译文纯文本（含段号）')
    ap.add_argument('--ngram', type=int, default=12, help='候选对预筛 n-gram 长度，默认 12')
    ap.add_argument('--min-group', type=int, default=3, help='组内最少句数，默认 3')
    ap.add_argument('--min-shared', type=int, default=25,
                    help='判同型的公共片段最小长度，默认 25')
    ap.add_argument('--min-cover', type=float, default=0.45,
                    help='公共片段占短句的最小比例，默认 0.45')
    ap.add_argument('--max-ratio', type=float, default=0.30,
                    help='n-gram 最多覆盖全文句数的比例，默认 0.30（滤掉"所述"这类高频片段）')
    ap.add_argument('--min-inv', type=int, default=1,
                    help='关系词逆序数达到多少才报，默认 1')
    ap.add_argument('--margin', type=float, default=0.5,
                    help='逆序数要高出多数派中心多少才算候选，默认 0.5')
    ap.add_argument('--src-hi', type=float, default=0.90,
                    help='只与"原文高度同型"的句子比关系词顺序，默认 0.90；'
                         '原文自身换了句子结构（主宾倒置、从句次序不同）时不应比')
    ap.add_argument('--show-all', action='store_true',
                    help='连关系词顺序一致的同型组也打印（人工通读用）')
    ap.add_argument('--top', type=int, default=10, help='最多输出多少组，默认 10')
    args = ap.parse_args()

    src = open(args.src, encoding='utf-8').read()
    dst = open(args.dst, encoding='utf-8').read()
    sb, db = split_blocks(src), split_blocks(dst)
    if has_marks(sb) and has_marks(db):
        pairs = align_sentences(sb, db)
    else:
        pairs = align_by_order(sb, db)
        print('※ 有一侧未带段号【０００１】，已改为按句序整体对齐（配对 %d 句）。' % len(pairs))
    if not pairs:
        print('未能配对上任何句子，请检查两份文本的段号格式。')
        return 1

    sk_src = [ablate(p[2]) for p in pairs]
    rel = [rel_seq(p[3]) for p in pairs]
    groups = find_groups(sk_src, args.ngram, args.min_group, args.max_ratio,
                         args.min_shared, args.min_cover)
    if PARTIAL[0]:
        print('※ 部分结果（PARTIAL）：同型句成组超时，只比对了部分候选句对；未列出的不代表全文没有。')

    rows = []
    for g in groups:
        n = len(g)
        if n < args.min_group:
            continue
        # 只在"原文近乎逐字相同"的句对之间比关系词顺序：原文自身换了句子结构
        # （如主语、从句次序不同）时译文理应不同，不属于"同句模断句不一致"。
        gate = [[a != b and ratio(sk_src[a], sk_src[b]) >= args.src_hi for b in g] for a in g]
        inv = [[inversions(rel[a], rel[b]) if gate[i][j] else 0 for j, b in enumerate(g)]
               for i, a in enumerate(g)]
        score, npair = [], []
        for i in range(n):
            peers = [j for j in range(n) if gate[i][j]]
            npair.append(len(peers))
            score.append(sum(inv[i][j] for j in peers) / len(peers) if peers else 0.0)
        live = [i for i in range(n) if npair[i]]
        if not live:
            continue
        # 多数派中心 = 到各句平均逆序最小的那句（只与"原文同型"的伙伴算距离）
        center = min(score[i] for i in live)
        minority = [i for i in live
                    if score[i] >= args.min_inv and score[i] >= center + args.margin]
        if not minority and not args.show_all:
            continue
        if minority and len(minority) * 2 > n:
            continue
        rows.append((max(score), n, g, rel, score, set(minority)))

    if not rows:
        print('未发现关系词顺序与组内多数不一致的同型句（可用 --min-group 2 放宽，'
              '或 --show-all 通读全部同型组）。')
        return 0

    rows.sort(key=lambda r: (-r[0], -r[1]))
    for idx, (top_score, n, g, rel, score, minority) in enumerate(rows[:args.top], 1):
        print('=' * 78)
        if minority:
            print('同型句组 #%d　%d 句，其中 %d 句关系词顺序与多数不同'
                  % (idx, n, len(minority)))
        else:
            print('同型句组 #%d　%d 句（关系词顺序一致，仅供通读）' % (idx, n))
        print('　原文句模：%s' % sk_src[g[0]][:76])
        for i, k in enumerate(g):
            no, si = pairs[k][0], pairs[k][1]
            tag = '　★候选' if i in minority else ''
            print('　【%s】%s 逆序%.1f%s' % (no, ('第%d句' % si) if si else '', score[i], tag))
            print('　　原文　%s' % re.sub(r'\s+', ' ', pairs[k][2])[:140])
            print('　　译文　%s' % re.sub(r'\s+', ' ', pairs[k][3])[:140])
            if i in minority:
                major = max(range(n), key=lambda i2: -score[i2])
                print('　　关系词　本句：%s' % ''.join(rel[k]))
                print('　　　　　　多数：%s' % ''.join(rel[g[major]]))
        print()

    print('-' * 78)
    print('提示：★ 只是候选。回读原文，确认该句的定语/介词层次是否被压缩或错置；')
    print('　　　确认后用同一套断句改齐，并检查组内其余各句是否也该跟着统一。')
    return 0


if __name__ == '__main__':
    sys.exit(main())

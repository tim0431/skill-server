#!/usr/bin/env python3
"""align_paragraphs.py —— 段落按**内容**对齐（段号只作辅助）

## 为什么必须改（2026-11-20 案号 232921 实证）

旧流程按**段号**配段（`src_map[n]` ↔ `trans_map[n]`），但两侧段号体系本就不同：
该案日文原文把伪代码排成独立段落、各占一个段号（全文 25 段纯代码），
中文译文删掉/合并了这些段，于是译文 [0601] 实际是原文 [0602] 的内容。

后果：按号硬配 → 原文有代码段、译文该号是叙述句 → 判「整块漏译」→ 因涉参数公式升到 A 级。
一份 773 段的稿子凭空多出多条 A 级噪声。用户指出：「译文段号本身就会与原文段号不一致，
应该根据内容做对齐和切分，段号可以辅助」。

## 做法

复用 `para_mark.align_by_anchor()`：锚点＝数字集／拉丁词集／汉字二元组，
单调 DP（Needleman-Wunsch），允许两侧各自跳段。这是**跨语言**可用的信号：
数字与型号两侧基本一致，汉字二元组在日中之间有大量同形词。

## 输出

- `_para_align.csv`：src_no, trans_no, score, kind, src_head, trans_head
  kind ∈ `matched`（1:1）/ `src_only`（原文段未配对→漏译候选）/ `trans_only`（译文多出→多译候选）
- `_para_align.json`：同上 + 统计 + 代码段清单

用法：
    python3 scripts/align_paragraphs.py \
        --src 原文_spec.txt --trans 译文_spec.txt --scope spec -o .
"""
import argparse
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import para_mark  # noqa: E402


def cjk_ratio(t):
    body = [c for c in str(t or "") if not c.isspace()]
    if not body:
        return 0.0
    cjk = sum(1 for c in body if '\u3040' <= c <= '\u30ff' or '\u4e00' <= c <= '\u9fff')
    return cjk / len(body)


def load_units(path, scope='spec'):
    """[(no, 正文)] —— 去掉段号标记与标题行，只留正文用于对齐。"""
    raw = Path(path).read_text(encoding='utf-8-sig')
    if scope == 'claims':
        # v4.6.4 E8：权利要求按权项切（claim_mark），不能按段切——权项内（i）～（vi）列表行
        # 会被 para_mark 拆成独立单位，权项号错位后整项标 src_only（6ed98859 权13/14/18/19）。
        import claim_mark
        c = claim_mark.split_claims(raw)
        if isinstance(c, dict) and c:
            return [(n, ' '.join(l.strip() for l in str(t).splitlines() if l.strip()))
                    for n, t in sorted(c.items())]
    out = []
    for no, unit in para_mark.parse(raw, autonumber=True).units:
        body = []
        lead = True
        for ln in unit.splitlines():
            s = ln.strip()
            if not s:
                continue
            # 同上：段号与正文同行时只剥标记、保留正文（v4.0.16）；只剥本段开头的段号，
            # 段内行首的「[8]根据[7]所述…」是方案编号，属于正文
            m = re.match(r'^[【\[]\s*([0-9０-９]{1,4})\s*[】\]]\s*', s) if lead else None
            lead = False
            if m and (len(m.group(1)) == 4 or int(m.group(1)) == no):
                s = s[m.end():].strip()
                if not s:
                    continue
            body.append(s)
        out.append((no, ' '.join(body)))
    return out


def main():
    ap = argparse.ArgumentParser(description='段落内容对齐（段号仅辅助）')
    ap.add_argument('--src', required=True)
    ap.add_argument('--trans', required=True)
    ap.add_argument('--scope', default='spec')
    ap.add_argument('--code-cjk-max', type=float, default=0.05,
                    help='CJK 占比低于此值且长度达标 → 视为代码/公式段')
    ap.add_argument('--code-min-len', type=int, default=40)
    ap.add_argument('-o', '--out-dir', required=True)
    args = ap.parse_args()

    A = load_units(args.src, args.scope)
    B = load_units(args.trans, args.scope)
    a_texts = [t for _, t in A]
    b_texts = [t for _, t in B]
    a_no = {i: A[i][0] for i in range(len(A))}
    b_no = {j: B[j][0] for j in range(len(B))}

    ancA = [para_mark._anchor(t) for t in a_texts]
    ancB = [para_mark._anchor(t) for t in b_texts]

    numbering_identical = [n for n, _ in A] == [n for n, _ in B]
    # 权项号是法定编号：两侧编号完全一致时按号配对。跨语言（en>zh）锚点只剩数字，
    # 内容 DP 会错配（196385：原文权16 配到译文权14，权14/15 落空）。
    by_number = args.scope == 'claims' and numbering_identical and bool(A)
    pairs = [(i, i) for i in range(len(A))] if by_number else para_mark.align_by_anchor(a_texts, b_texts)
    # 代码段判据靠「CJK 占比低」，只在原文本身是中日文时成立；英文等拉丁文原文整篇 CJK 占比都≈0
    src_is_cjk = cjk_ratio(' '.join(a_texts)) >= 0.3

    rows, json_rows = [], []
    code_blocks, src_only, trans_only, matched = [], [], [], 0
    weak = []
    for i, j in pairs:
        if i is not None and j is not None:
            score = round(para_mark._sim_anchored(ancA[i], ancB[j]), 3)
            # v4.0.16：任一侧正文为空 → 无任何证据，不得配对。
            # 旧逻辑下「空 vs 文本」sim=0，配对得 -0.30 仍优于两侧各跳空 -0.32，
            # 于是 DP 会把空段 confidently 配上，静默产出整批无效配对。
            if not a_texts[i].strip() or not b_texts[j].strip():
                src_only.append(a_no[i]); trans_only.append(b_no[j])
                rows.append([a_no[i], b_no[j], 0.0, 'empty_side', '', ''])
                json_rows.append({'src_no': a_no[i], 'trans_no': b_no[j],
                                  'score': 0.0, 'kind': 'empty_side'})
                continue
            # v4.0.12：区分「有辨识度」的配对与「模板化」的伪配对。
            # 专利段落句式高度同构（本処理により…向上する），锚点的汉字二元组几乎全重合，
            # 于是 sim 稳定在 0.4~0.6，任何两段都能「配上」。实测把译文整体倒序后，
            # 12 段照样全部 1:1 配对——即「自信地配错」。
            # 判据：数字与拉丁词的**辨识性交集**为零且 sim<0.5 → 判 weak，按未配对处理。
            na, la, _ = ancA[i]
            nb, lb, _ = ancB[j]
            # 数字是专利文本里最稳的辨识信号（値10／図1／符号100 译后不变），
            # 而拉丁词常是全场共用的材质式（Zn-Al-Mg），不能当辨识性依据。
            # 只用「数字冲突」这一条硬证据：数字在日中之间几乎不会被改写，
            # 两侧都有数字却毫无交集，说明配错。**不能用「无数字/无拉丁词 + 低相似度」**——
            # 日中散文段落本就无数字，跨语言相似度天然偏低（简体与日文汉字不同形），
            # 实测会把 233078 的 13 段正常配对（如「本発明は、めっき鋼材に関する。」）
            # 全部误降级为漏译候选。
            num_conflict = bool(na) and bool(nb) and not (na & nb)
            if num_conflict and score < 0.75 and not by_number:
                weak.append((a_no[i], b_no[j], score))
                src_only.append(a_no[i])
                trans_only.append(b_no[j])
                rows.append([a_no[i], b_no[j], score, 'weak_match',
                             a_texts[i][:36].replace('\n', ' '),
                             b_texts[j][:36].replace('\n', ' ')])
                json_rows.append({'src_no': a_no[i], 'trans_no': b_no[j],
                                  'score': score, 'kind': 'weak_match'})
                continue
            matched += 1
            rows.append([a_no[i], b_no[j], score, 'matched',
                         a_texts[i][:36].replace('\n', ' '),
                         b_texts[j][:36].replace('\n', ' ')])
            json_rows.append({'src_no': a_no[i], 'trans_no': b_no[j],
                              'score': score, 'kind': 'matched'})
        elif i is not None:
            t = a_texts[i]
            is_code = src_is_cjk and cjk_ratio(t) < args.code_cjk_max and len(t) >= args.code_min_len
            kind = 'code_block' if is_code else 'src_only'
            (code_blocks if is_code else src_only).append(a_no[i])
            rows.append([a_no[i], '', '', kind, t[:36].replace('\n', ' '), ''])
            json_rows.append({'src_no': a_no[i], 'trans_no': None,
                              'score': 0.0, 'kind': kind})
        else:
            trans_only.append(b_no[j])
            rows.append(['', b_no[j], '', 'trans_only', '', b_texts[j][:36].replace('\n', ' ')])
            json_rows.append({'src_no': None, 'trans_no': b_no[j],
                              'score': 0.0, 'kind': 'trans_only'})

    # ── 合并识别（v4.0.13）
    # 译文把相邻两段并成一段是常态（短段落尤多），此时被并掉的原文段会落进 src_only，
    # 被当成「漏译候选」。判据：该段的数字/拉丁锚点**全部出现在**前一个已配对段的译文里，
    # 且汉字二元组有实质重合 → 记为 merged（并入），不作为漏译。
    src2tr = {a_no[i]: b_no[j] for i, j in pairs if i is not None and j is not None}
    tr_text = {b_no[j]: b_texts[j] for j in range(len(B))}
    src_text_by_no = {a_no[i]: a_texts[i] for i in range(len(A))}
    merged = []
    new_rows, new_json = [], []
    for row, jr in zip(rows, json_rows):
        if jr.get('kind') != 'src_only':
            new_rows.append(row); new_json.append(jr); continue
        n = jr['src_no']
        # v4.1.0：并入**前一段**与**后一段**两种方向都要看。
        # 旧版只看「最近的、段号更小的已配对段」，于是「小标题+正文并进下一段译文」
        # （改写稿常态）漏判成 src_only＝漏译候选。233763 实测：7 条 src_only 中 5 条的
        # 内容确实在**下一段**译文里（图 1A/2A/3A/5 的段落）。
        prev = [k for k in src2tr if k is not None and k < n]
        nxt = [k for k in src2tr if k is not None and k > n]
        cands = []
        if prev:
            cands.append(('prev', src2tr[max(prev)]))
        if nxt:
            cands.append(('next', src2tr[min(nxt)]))
        na, la, ba = para_mark._anchor(src_text_by_no.get(n, ''))
        done = False
        for direction, tno in cands:
            tb = tr_text.get(tno, '')
            nb, lb, bb = para_mark._anchor(tb)
            num_ok = (not na) or (na <= nb)
            # 汉字二元组在短段上不可靠：日文「段落６は、値60」与中文「段落6，包含值60」
            # 只共享 1~3 个二元组（助词与标点完全不同形）。故短段以**数字包含**为主证据。
            han_ratio = len(ba & bb) / max(len(ba), 1)
            han_ok = (not ba) or han_ratio >= 0.3
            short_with_nums = bool(na) and (na <= nb) and len(src_text_by_no.get(n, '')) < 120
            if num_ok and (han_ok or short_with_nums) and (na or ba):
                merged.append({'src_no': n, 'merged_into': tno, 'direction': direction})
                row = [row[0], tno, row[2], 'merged', row[4], tb[:36].replace('\n', ' ')]
                jr = dict(jr, kind='merged', trans_no=tno, merged_direction=direction)
                if n in src_only:
                    src_only.remove(n)
                done = True
                break
        if not done:
            pass
        new_rows.append(row); new_json.append(jr)
    rows, json_rows = new_rows, new_json

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / f'_para_align_{args.scope}.csv'
    with open(csv_path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['src_no', 'trans_no', 'score', 'kind', 'src_head', 'trans_head'])
        w.writerows(rows)

    payload = {
        'scope': args.scope,
        'src_total': len(A), 'trans_total': len(B),
        'matched': matched, 'src_only': src_only,
        'trans_only': trans_only, 'code_blocks': code_blocks,
        'weak_match': [{'src_no': a, 'trans_no': b, 'score': sc} for a, b, sc in weak],
        'merged': merged,
        'numbering_identical': numbering_identical,
        'paired_by_number': by_number,
        'pairs': json_rows,
    }
    (out / f'_para_align_{args.scope}.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')

    print(f'✓ 段落内容对齐：原文 {len(A)} 段 / 译文 {len(B)} 段')
    print(f'   1:1 配对 {matched}；原文未配对 {len(src_only)}（其中代码段 {len(code_blocks)}）；'
          f'译文多出 {len(trans_only)}；弱配对 {len(weak)}；合并 {len(merged)}')
    if weak:
        print('   ⚠️ 弱配对（无辨识性锚点且相似度<0.5，已按未配对处理）：'
              + ', '.join(f'[{a}]↔[{b}]' for a, b, _ in weak[:6])
              + (' …' if len(weak) > 6 else ''))
    if not payload['numbering_identical']:
        print('   ℹ️ 两侧段号体系不同（属常态，不再作为问题上报；对齐以内容为准）')
    if src_only[:10]:
        print(f'   漏译候选段：{src_only[:10]}')
    print(f'→ {csv_path}')


if __name__ == '__main__':
    main()

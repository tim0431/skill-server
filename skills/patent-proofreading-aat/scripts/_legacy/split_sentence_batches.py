#!/usr/bin/env python3
"""split_sentence_batches.py —— 逐句语义校对：把句对切成送审批

## 为什么要这个脚本（2026-11-19 案号 233078 实证）

现有 `align_sentences.py` 产出 `_sentence_index_*.csv`，但它判定「这句没问题」的依据是
**锚点重合**（`auto_cleared shared=3/3`），不是语义比对。实测后果：

- 「40~450μmの範囲**がよい**」→「**可以为**40~450μm的范围」：数字与术语锚点 3/3 命中 → 放行
- 「Ca**や**Si」→「Ca**和**Si」：Ca、Si 都在 → 放行
- 「目標値よりも1.2倍高くした」→「比…**高1.2倍**」：1.2 在 → 放行

即**语气词、副助词、倍数关系不在锚点集合里，对探针完全透明**。本案 1277 行句级索引中
`needs_review=0`，等于告诉六路 agent「没有需要逐句判的东西」，逐句流程形同虚设。

本脚本把句对**实体化为送审批**（每批 N 对，带上下文），交 AI 逐句裁决语义是否等价；
配套 `merge_sentence_verdicts.py` 回收。它不替代 align_sentences（那是漏译/多译探针），
两者互补：一个查「有没有」、「对不对」。

## 输入
- `--index` 优先：`_sentence_index_{scope}.csv`（已配对，直接用）
- 无索引时退化为按段内句序配对，并在批内标注 `count_mismatch`

## 输出
- `{out}/_sent_batches/{scope}_bNN.md`：送审批（含指令、句对、上下文、答复模板）
- `{out}/_sent_batch_index.json`：批号 → 条目 id 映射（回收时对齐用）

用法：
    python3 scripts/split_sentence_batches.py \
        --src 原文_spec.txt --trans 译文_spec.txt --scope spec \
        --index _sentence_index_spec.csv --batch-size 50 -o .
"""
import argparse
import csv
import json
import re
import sys
from pathlib import Path

# v4.1.0 归档至 scripts/_legacy/：para_mark 等公共模块在上一级目录，两级都要入 path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import para_mark  # noqa: E402

SENT_SPLIT_JA = re.compile(r'(?<=[。！？])')
SENT_SPLIT_ZH = re.compile(r'(?<=[。！？；])')

# 候选定位标记 —— **只用于挑出值得逐句看的句子，不用于判定**。
# 判定靠上面五个关系维度的问句；这里加词不会提高准确率，只会改变候选集，故刻意保持克制。
PATTERN_WORDS = [
    'がよい', 'が好ましい', '好ましく', 'より好ましく', '特に好ましく',
    'てもよい', 'でもよい', '場合がある', 'ことなく', 'ことによって',
    '必要に応じ', 'や、', 'やＳ', 'やＣ', 'やＮ', 'やＭ', 'など', 'または',
    '倍', '割合', '程度', '以下までは', 'に応じて', 'によって形成',
]


def split_sent(text, is_ja):
    rx = SENT_SPLIT_JA if is_ja else SENT_SPLIT_ZH
    parts = [p.strip() for p in rx.split(text) if p and p.strip()]
    return parts


def load_paragraphs(path):
    """返回 {段号: 正文}（去掉段号行与标题行）"""
    raw = Path(path).read_text(encoding='utf-8')
    res = {}
    for no, unit in para_mark.parse(raw, autonumber=True).units:
        lines = [ln for ln in unit.splitlines()]
        body = []
        for ln in lines:
            s = ln.strip()
            if not s:
                continue
            # v4.0.16：段号可能与正文**同行**（中文稿常见：【0001】本发明…）。
            # 旧写法「行首有段号就跳过整行」把正文一并丢掉，导致该段正文为空，
            # 逐句批次随之塌陷（2026-11-20 案号 233897：90 段里 82 段为空、
            # 只生成 8 对，而脚本毫无报错）。改为剥掉段号标记、保留余下正文。
            m = re.match(r'^[【\[]\s*[0-9０-９]{1,4}\s*[】\]]\s*', s)
            if m:
                rest = s[m.end():].strip()
                if rest:
                    body.append(rest)
                continue
            body.append(s)
        res[no] = ' '.join(body)
    return res


def pairs_from_index(index_path):
    """从 _sentence_index_*.csv 取已配对句对"""
    rows = list(csv.DictReader(open(index_path, encoding='utf-8-sig')))
    by_pair = {}
    for r in rows:
        pid = (r.get('pair_id') or '').strip()
        if not pid:
            continue
        by_pair.setdefault(pid, {})[r['side']] = r
    out = []
    for pid, d in by_pair.items():
        src, tr = d.get('src'), d.get('trans')
        if not src or not tr:
            continue
        out.append({
            'pair_id': pid,
            'location': int(src.get('location') or 0),
            'sent_no': src.get('sent_no'),
            'src': src.get('text', ''),
            'trans': tr.get('text', ''),
            'evidence': src.get('evidence', ''),
        })
    out.sort(key=lambda x: (x['location'], int(x['sent_no'] or 0)))
    return out


def pairs_positional(src_paras, trans_paras, max_no):
    """段内配对。

    ⚠️ 句数不等时**不按序硬配**——一侧把长句拆成数句（或反之）时，按序配对会产生
    「原文整段 vs 译文第一分句」这种伪句对，判定必然误报（2026-11-19 案号 233078
    实测：段[0101] 原文 3 句、译文 5 句，按序配对后 agent 判出两条「严重漏译」，
    实为配对错位）。句数不等的段落改为**整段成对**，并标注 para_mode。
    """
    out = []
    n_para = n_sent = 0
    for no in range(1, max_no + 1):
        s = split_sent(src_paras.get(no, ''), True)
        t = split_sent(trans_paras.get(no, ''), False)
        if not s or not t:
            continue
        if len(s) != len(t):
            n_para += 1
            out.append({
                'pair_id': f'{no}@para',
                'location': no,
                'sent_no': '整段',
                'src': ' '.join(s),
                'trans': ' '.join(t),
                'evidence': f'para_mode {len(s)}vs{len(t)}',
            })
            continue
        n_sent += len(s)
        for i in range(len(s)):
            out.append({
                'pair_id': f'{no}@{i+1}',
                'location': no,
                'sent_no': str(i + 1),
                'src': s[i],
                'trans': t[i],
                'evidence': 'positional 1:1',
            })
    print(f'[INFO] 段内配对：逐句 {n_sent} 对；句数不等改整段 {n_para} 对')
    return out


def ctx_of(paras, no, sent, radius=1):
    """同段内前后句作为上下文"""
    sents = split_sent(paras.get(no, ''), True)
    try:
        i = sents.index(sent)
    except ValueError:
        return '', ''
    prev = sents[i - 1] if i - 1 >= 0 else ''
    nxt = sents[i + 1] if i + 1 < len(sents) else ''
    return prev, nxt


def main():
    ap = argparse.ArgumentParser(description='逐句语义校对：切送审批')
    ap.add_argument('--src', required=True)
    ap.add_argument('--trans', required=True)
    ap.add_argument('--scope', required=True, choices=['spec', 'claims'])
    ap.add_argument('--index', default=None, help='_sentence_index_{scope}.csv')
    ap.add_argument('--batch-size', type=int, default=50)
    ap.add_argument('--max-items', type=int, default=0, help='只取前 N 对（试跑用）')
    ap.add_argument('--align', default=None,
                    help='_para_align_{scope}.json：按**内容对齐**结果配对（段号仅辅助）')
    ap.add_argument('--filter', choices=['none', 'candidates'], default='none',
                    help='candidates = 只送含关系标记的句子（试跑/时间受限时用）')
    ap.add_argument('-o', '--out-dir', required=True)
    args = ap.parse_args()

    out = Path(args.out_dir)
    bdir = out / '_sent_batches'
    bdir.mkdir(parents=True, exist_ok=True)

    src_paras = load_paragraphs(args.src)
    trans_paras = load_paragraphs(args.trans)

    if args.align and Path(args.align).exists():
        # v4.0.11：按内容对齐结果配对。段号在两侧本就不一致（译文删/并段是常态），
        # 按号硬配会把「结构性错位」读成「整块漏译」。对齐由 align_paragraphs.py 产出。
        align = json.loads(Path(args.align).read_text(encoding='utf-8'))
        items, orphans = [], []
        for pair in align.get('pairs', []):
            k = pair.get('kind')
            sno, tno = pair.get('src_no'), pair.get('trans_no')
            if k == 'matched' and sno is not None and tno is not None:
                s_txt = src_paras.get(int(sno), '')
                t_txt = trans_paras.get(int(tno), '')
                if not s_txt or not t_txt:
                    continue
                ss, tt = split_sent(s_txt, True), split_sent(t_txt, False)
                if len(ss) != len(tt):
                    items.append({'pair_id': f'{sno}@para', 'location': int(sno),
                                  'sent_no': '整段', 'src': ' '.join(ss),
                                  'trans': ' '.join(tt),
                                  'evidence': f'aligned para_mode {len(ss)}vs{len(tt)}'})
                else:
                    for i in range(len(ss)):
                        items.append({'pair_id': f'{sno}@{i+1}', 'location': int(sno),
                                      'sent_no': str(i + 1), 'src': ss[i],
                                      'trans': tt[i], 'evidence': f'aligned 1:1 →[{tno}]'})
            elif k in ('code_block', 'src_only'):
                orphans.append({'src_no': sno, 'kind': k,
                                'src': src_paras.get(int(sno), '')[:400]})
        mode = f'content({Path(args.align).name})：配对 {len(items)}，原文未配对 {len(orphans)}'
        if orphans:
            (out / f'_sent_orphans_{args.scope}.md').write_text(
                '# 原文段无对应译文（候选漏译，须按类型分别处理）\n\n'
                '> `code_block` = 该段为纯代码/公式，**不得据此判段落漏译 A 级**，'
                '只提示「原文此段为代码块，译文未呈现」。\n\n'
                + '\n\n'.join(f"## [{o['src_no']}] {o['kind']}\n\n{o['src'][:300]}"
                               for o in orphans), encoding='utf-8')
            print(f'[INFO] 原文未配对 {len(orphans)} 段（代码段 '
                  f'{sum(1 for o in orphans if o["kind"] == "code_block")}）'
                  f'→ _sent_orphans_{args.scope}.md')
    elif args.index and Path(args.index).exists():
        items = pairs_from_index(args.index)
        # 索引只对「低置信/待复核」句记录显式 pair_id；auto_cleared 句的 pair_id 为空
        # （锚点重合即放行，不留配对痕迹）。故索引配对通常只覆盖极小比例，此时退化为段内句序配对。
        n_para_sents = sum(len(split_sent(v, True)) for k, v in src_paras.items())
        if len(items) < max(50, n_para_sents * 0.3):
            print(f'[INFO] 索引仅给出 {len(items)} 对显式配对（原文共约 {n_para_sents} 句），'
                  f'退化为段内句序配对')
            items = pairs_positional(src_paras, trans_paras,
                                     max(src_paras) if src_paras else 0)
            mode = 'positional(索引配对不足)'
        else:
            mode = f'index({Path(args.index).name})'
    else:
        items = pairs_positional(src_paras, trans_paras, max(src_paras) if src_paras else 0)
        mode = 'positional'

    # 去掉任一侧为空的（那是漏译探针的活，不归逐句语义校对）
    items = [it for it in items if it['src'].strip() and it['trans'].strip()]

    if args.filter == 'candidates':
        def hit(it):
            s = it['src']
            return any(w in s for w in PATTERN_WORDS)
        items = [it for it in items if hit(it)]

    if args.max_items:
        items = items[:args.max_items]

    batches = [items[i:i + args.batch_size] for i in range(0, len(items), args.batch_size)]
    index = {'scope': args.scope, 'mode': mode, 'total_items': len(items), 'batches': {}}

    for bi, batch in enumerate(batches, 1):
        name = f'{args.scope}_b{bi:02d}'
        ids = []
        lines = [
            f'# 逐句语义校对送审批 {name}（{len(batch)} 对）',
            '',
            '**任务**：逐对判断中文译文与日文原文**语义是否等价**。不要复述句子，只给裁决。',
            '',
            '判据：依次问五个问题，任一答「否」即判 偏差／严重（详见 references/sentence-semantic-agent.md）：',
            '',
            '1. **限定强度**——原文是「必须／优选／可以」哪一档？译文是否同档？（优选→可以 是典型弱化）',
            '2. **集合性质**——列举是穷尽还是举例？成分是封闭（からなる）还是开放（含有）？',
            '   `や`≠`と`、`など／等` 不可省、`からなる` 与 `含有` 不可互换。',
            '3. **管辖范围**——这个修饰语／状语／并列项管到哪一段？`またはＢによって形成されたＣ` 中，'
            '`によって` 管 Ｂ 还是 Ａ＋Ｂ？`必要に応じて` 修饰谁？边界扩大或缩小都算。',
            '4. **量化框架**——这个数字是倍数、增量、占比还是上下限？基准点是谁？'
            '`Ａよりも1.2倍高い`＝为Ａ的1.2倍（高20%），不是「比Ａ高1.2倍」。数字对不代表框架对。',
            '5. **专业义项**——该词在本领域取哪个义项？`格子点`＝网格点（非晶格点）、'
            '`スキャンステップ`＝步长（非步骤）；`地鉄` 译「基底」丢了「铁」这一材质限定。',
            '',
            '⚠️ 这类错误的中文往往比原文更通顺（「可以为」比「优选为」顺），'
            '不能用「读着别扭才可疑」筛；也别因为「只是语气」就判 一致。',
            '',
            'verdict 取值（只用这三个）：`一致` / `偏差` / `严重`',
            '- `一致`：语义等价（含句式调整、语序调整、同义表达）',
            '- `偏差`：语义基本保留但程度/优选/列举/修饰有偏移（可改可不改以外的实质偏移）',
            '- `严重`：范围、条件、因果、主体或数值含义被改变',
            '',
            '对 `偏差`/`严重` 必须给：`relation`（强度／集合／管辖／量化／义项／其他）、'
            '`reason`（一句话说清差在哪）、`src_quote`（原文逐字片段，≥6 字）、'
            '`trans_quote`（译文逐字片段）、`suggest`（最小改法）。`一致` 只需 verdict。',
            '',
            '输出 JSON（只输出 JSON，不要解释）：',
            '```json',
            '{"batch":"' + name + '","verdicts":[{"id":"S09-01","verdict":"一致"},'
            '{"id":"S09-02","verdict":"偏差","relation":"强度","reason":"…",'
            '"src_quote":"…","trans_quote":"…","suggest":"…"}]}',
            '```',
            '',
            '---',
            '',
        ]
        for k, it in enumerate(batch, 1):
            iid = f'S{bi:02d}-{k:02d}'
            ids.append(iid)
            prev, nxt = ctx_of(src_paras, it['location'], it['src'])
            lines += [
                f'## {iid} ｜ 段[{it["location"]:04d}] ｜ 句{it["sent_no"]}',
                '',
                f'**原文**：{it["src"]}',
                '',
                f'**译文**：{it["trans"]}',
                '',
            ]
            if prev:
                lines += [f'上句（原文）：{prev}', '']
            if nxt:
                lines += [f'下句（原文）：{nxt}', '']
            lines += ['---', '']
        (bdir / f'{name}.md').write_text('\n'.join(lines), encoding='utf-8')
        index['batches'][name] = ids

    (out / '_sent_batch_index.json').write_text(
        json.dumps(index, ensure_ascii=False, indent=1), encoding='utf-8')

    print(f'✓ 送审批已生成：{len(batches)} 批 / {len(items)} 对（配对方式 {mode}）')
    for name, ids in index['batches'].items():
        print(f'   {name}.md  {len(ids)} 对')
    print(f'→ {bdir}')


if __name__ == '__main__':
    main()

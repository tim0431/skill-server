#!/usr/bin/env python3
"""split_pair_batches.py —— 段对切批：把「原文段 ↔ 译文段」实体化为送审批

## 为什么要有这个脚本（v4.1.0）

v4.1.0 把 A1 的读法由「通读全文、发现不对就报」改为「先成对、再逐对一个不漏地裁决」，
并把原 S 路的五个关系维度并入 A1 的判据。理由（233078 实证）：A1 的清单里本来就写着
限定词作用域、格助词管辖、否定范围，但通读式检索一条也没报 —— 缺的不是清单，是
「不回答就不算完成」的闸门。

闸门要落地，前提是把每一对**实体化**成可编号、可回收、可核销的单元：

- 段号两侧本就不同（译文删段/并段是常态），故配对走 `align_paragraphs.py` 的内容对齐，
  段号只作地址；
- 每对给一个稳定 ID（`P0001`，全局递增），台账与覆盖率都以它为准；
- 未配对段（src_only / trans_only / code_block / merged / weak_match）**各有处置**，
  不得靠「凑一对」蒙过去。

## 输入

- `--align`：`_para_align_{scope}.json`（`align_paragraphs.py` 产物）
- `--src` / `--trans`：原文 / 译文文本（取段落全文）
- `--sentence-index`：可选，`_sentence_index_{scope}.csv`；把各段的 `needs_review=1`
  待判句挂到所属段对下，供 A1 在批内一并销号

## 输出

- `_pair_batches/{scope}_pNN.md`：送审批（判据 + 逐对原文/译文 + 答复模板）
- `_pair_batch_index_{scope}.json`：批号 → pair_id 映射 + 每对的 kind/段号/score/suspect

用法：
    python3 scripts/split_pair_batches.py \
        --align _para_align_spec.json --src 原文_spec.txt --trans 译文_spec.txt \
        --scope spec --sentence-index _sentence_index_spec.csv --batch-size 60 -o .
    （索引输出 `_pair_batch_index_{scope}.json`，spec/claims 各自一份）
"""
import argparse
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import para_mark  # noqa: E402


SUSPECT_SCORE = 0.15


def load_units(path):
    """[(no, 正文)] —— 与 align_paragraphs 同口径：剥段号标记与标题行。"""
    raw = Path(path).read_text(encoding='utf-8')
    out = []
    for no, unit in para_mark.parse(raw, autonumber=True).units:
        body = []
        for ln in unit.splitlines():
            s = ln.strip()
            if not s:
                continue
            m = re.match(r'^[【\[]\s*[0-9０-９]{1,4}\s*[】\]]\s*', s)
            if m:
                s = s[m.end():].strip()
            if s:
                body.append(s)
        out.append((no, '\n'.join(body)))
    return out


def as_int(v):
    try:
        n = int(str(v).strip())
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def load_sentence_requests(path):
    """location → [{id, status}]，只收 needs_review=1。"""
    if not path or not Path(path).exists():
        return {}
    req = {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            if str(row.get('needs_review', '')).strip() not in ('1', '1.0', 'true', 'True'):
                continue
            loc = as_int(row.get('location'))
            if loc is None:
                continue
            req.setdefault(loc, []).append({
                'id': (row.get('sentence_id') or '').strip() or f"{loc}#?",
                'status': (row.get('status') or '').strip(),
            })
    return req


def build_pairs(align_json, src_map, trans_map):
    """按 pairs 列表顺序生成实体化段对（含非 1:1 五类）。"""
    pairs = []
    for r in align_json.get('pairs', []):
        kind = (r.get('kind') or '').strip()
        src_no = as_int(r.get('src_no'))
        trans_no = as_int(r.get('trans_no'))
        if kind == 'matched' and (src_no is None or trans_no is None):
            kind = 'src_only' if src_no else 'trans_only'
        score = r.get('score')
        # 配对存疑 = 锚点弱 **且** 长度严重失衡。
        # 只用 score 会误伤（228381 实测：5/118 对正确配对的 score<0.15，日文汉字与简体不同形，
        # 二元组几乎不重合，而译文长度比为 0.63~0.77，全部正常）；真错配的特征是长度比离谱
        # （合成件里「薄膜トランジスタ…」66 字 ↔ 「各所述像素包含开关元件」13 字 = 0.2）。
        sus = False
        if kind == 'matched' and (score is None or float(score) < SUSPECT_SCORE):
            a = len(src_map.get(src_no, '')) if src_no else 0
            b = len(trans_map.get(trans_no, '')) if trans_no else 0
            ratio = (b / a) if a else 0.0
            sus = ratio < 0.45 or ratio > 2.2
        pairs.append({
            'kind': kind,
            'suspect': sus,
            'src_no': src_no,
            'trans_no': trans_no,
            'score': r.get('score'),
            'src': src_map.get(src_no, '') if src_no else '',
            'trans': trans_map.get(trans_no, '') if trans_no else '',
        })
    # 译文多出的段（trans_only）在 pairs 里已带 kind，无需补；此处只保证顺序稳定
    for i, p in enumerate(pairs, 1):
        p['id'] = f'P{i:04d}'
    return pairs


def _neighbor_src(pair, pairs):
    """同批内前后最近的、带段号的匹配对（跨批时可能取不到，返回 None）。"""
    i = pairs.index(pair)
    prev = next((x for x in reversed(pairs[:i]) if x.get('src_no')), None)
    nxt = next((x for x in pairs[i + 1:] if x.get('src_no')), None)
    return (prev or {}).get('src_no'), (nxt or {}).get('src_no')


def _neighbor_trans(pair, pairs):
    i = pairs.index(pair)
    prev = next((x for x in reversed(pairs[:i]) if x.get('trans_no')), None)
    nxt = next((x for x in pairs[i + 1:] if x.get('trans_no')), None)
    return (prev or {}).get('trans_no'), (nxt or {}).get('trans_no')


INSTRUCTION = """# 段对逐对校对送审批 {name}（{n} 对）

**任务**：对下面每一个段对（pair）给出**裁决**。不是通读找错，是逐对一个不漏地判。
每个 pair 都必须出现在输出的 `pairs` 数组里，`verdict` 只有两种取值：`没问题` / `有问题`。
漏判的 pair 会被脚本记为未核销，本轮不算完成。

**本批判定范围**：{span}（{n} 对）。
标【上下文·不判】的段对是相邻批次的**重叠段**，只用于理解前后衔接（是否并入、是否移位、
术语是否漂移），**不要给 verdict，也不要写进 pairs 数组**。

## 先看 kind，再决定怎么判

| kind | 含义 | 怎么判 |
|------|------|--------|
| `matched` | 1:1 段对 | 原文段全文 ↔ 译文段全文，段内逐句对照 |
| `merged` | 原文该段被并入右侧译文段 | 判**是否完整并入**：并入后原有信息无遗漏、无错位 |
| `src_only` | 原文段在译文中找不到 | **先查邻段**：改写稿常把 2~3 段原文并进 1 段译文（本对已附「上一对/下一对原文·译文」）。能在邻段找到 → 判 `没问题` 并注明「并入 Pxxxx」/「并入译文[XXXX]」；确认整段内容无处可寻 → 判**漏译** |
| `trans_only` | 译文多出原文没有的段 | 同样先查邻段（附记/改写新增常见）。属新增、非缺陷 → 判 `没问题` 并说明来源；确为无据多译 → 判**多译** |
| `code_block` | 纯代码/公式段 | **不得判段落漏译 A 级**；只判代码内容是否错 |
| `weak_match` | 锚点弱、疑似错配 | 先判**配对是否成立**；不成立则按两侧实际内容判漏译/多译 |
| （附：非 1:1 对自带邻域证据） | `src_only`/`trans_only`/`weak_match` 三类的段对，正文后附「上一对/下一对」的原文与译文各至多 600 字 | 这是判断「并入/移位/新增」的唯一依据；不要凭本对单独内容就下漏译结论 |
| 配对存疑 | `matched`、锚点弱**且**译文/原文长度比 <0.45 或 >2.2 | 先判配对是否成立再判内容。这是**真错配的形态**（长度严重失衡）；锚点弱但长度比正常（0.6~0.9）的，通常是对的，不必怀疑 |

## 判据 A：段级完整性（**只判本段内可见的**）

漏译 / 错译 ｜ 术语是否合术语表 ｜ 编号笔误（段号·附图标记·公式编号）｜ 格式 ｜
技术方案完整性 ｜ 原文缺陷（`source: original`，只建议向客户确认）

⚠️ 跨段项（全文术语一致性、跨段落术语漂移、附图标记首现说明、平行句型译法）**不在批内判**：
逐对看不到全文，硬判必出假阳性。它们由跨段汇总遍处理；这里只报「本段内就能坐实」的问题。

「所述」与原文（前記/該/当該）一致性、「所述」引用基础（须先定义后引用）按 A 级判；
定语后置拆句的句内回指除外。

## 判据 B：段内逐句五个关系维度（原 S 路判据，v4.1.0 并入）

依次问，任一答「否」即为问题：

1. **限定强度**——原文「必须／优选／可以」哪一档？译文同档吗？（优选→可以 是典型弱化）
2. **集合性质**——穷尽还是举例？封闭（からなる）还是开放（含有）？`や`≠`と`、`など／等` 不可省。
3. **管辖范围**——该修饰语／状语／并列项管到哪一段？`またはＢによって形成されたＣ` 中
   `によって` 管 Ｂ 还是 Ａ＋Ｂ？边界扩大或缩小都算。
4. **量化框架**——这个数字是倍数／增量／占比／上下限？基准点是谁？
   `Ａよりも1.2倍高い`＝为Ａ的1.2倍（高 20%），不是「比Ａ高1.2倍」。数字对不代表框架对。
5. **专业义项**——该词在本领域取哪个义项？是否丢了承载限定的语素？（`格子点`＝网格点，
   非晶格点；`地鉄` 译「基底」丢了「铁」这一材质限定）

⚠️ 这类错误的中文往往**比原文更通顺**（「可以为」比「优选为」顺），故「读着别扭才可疑」
对其反向失效；也不要因为「只是语气」就判没问题。

## 判据 C：日→中 13 类结构错误（段内逐句过）

格助词管辖 / 长定语误挂 / 并列断句 / 主省略致施受颠倒 / 从句嵌套 / 否定范围 /
による 修饰方向 / 多重并列嵌套归属 / 被动使役连锁 / 限定词作用域 / 同格断句 /
平行句型不一致 / 上下标丢失错位（上下标须回原始 docx 查 `vertAlign`，不得只看转出的 txt）

## 输出格式（只输出 JSON）

```json
{{"batch":"{name}","pairs":[
  {{"id":"P0001","kind":"matched","verdict":"没问题","dims":"①②③④⑤ 全过","anchor":"数字3/3 术语2/2"}},
  {{"id":"P0002","kind":"matched","verdict":"有问题","dims":"①③",
    "issues":[{{"type":"限定强度","src_text":"…原文逐字…","trans_text":"…译文逐字…",
               "reason":"优选被译为可以，强度降一档","suggest":"改为「优选为」"}}]}},
  {{"id":"P0003","kind":"src_only","verdict":"有问题",
    "issues":[{{"type":"漏译","src_text":"…","trans_text":"","reason":"…","suggest":"补译"}}]}}
],
"sentence_review":{{"reviewed":[],"dismissed":[{{"id":"23@4-4","reason":"…"}}]}}}}
```

**硬约束**

- `verdict="没问题"` 必须给 `dims`（matched/merged：五维逐项结论）或 `reason`（其余 kind）；
  只有结论没有依据的，视为未判。
- `issues[].src_text` / `trans_text` 必须是**本段内**的逐字片段（≥6 字）；脚本会回原文/译文核对，
  不实者标 `unverified`，条目作废。
- 术语、格式标点：`type` 写实际类别即可；`level` 不用你填，由 `build_review_data.py` 统一算。
- 若本批附有「待判句」（源自 `_sentence_index`，`needs_review=1`），必须逐条销号填入
  `sentence_review`：成立的进 `reviewed`，驳回的进 `dismissed` 并附理由。

---
"""

KIND_NOTE = {
    'src_only': '**译文**：（本段在译文中无对应段 → 判漏译或说明并入何处）',
    'trans_only': '**原文**：（本段为译文多出 → 判多译或说明对应原文何处）',
    'code_block': '**提示**：纯代码/公式段，不得判段落漏译 A 级。',
    'merged': '**提示**：本段原文已并入下方译文段，判是否完整并入。',
    'weak_match': '**提示**：锚点弱、疑似错配，先判配对是否成立。',
}


def main():
    ap = argparse.ArgumentParser(description='段对切批（A1 逐对校对的送审批）')
    ap.add_argument('--align', required=True, help='_para_align_{scope}.json')
    ap.add_argument('--src', required=True, help='原文文本')
    ap.add_argument('--trans', required=True, help='译文文本')
    ap.add_argument('--scope', default='spec')
    ap.add_argument('--sentence-index', help='_sentence_index_{scope}.csv（可选，附待判句）')
    ap.add_argument('--batch-size', type=int, default=80, help='每批最多段对数（默认 80；v4.5.8 由 60 提高以减少批次与模型往返）')
    ap.add_argument('--max-chars', type=int, default=24000,
                    help='每批正文字符上限（默认 24000，超限即断批）')
    ap.add_argument('--overlap', type=int, default=10,
                    help='相邻批次的重叠段对数（默认 10）：每批除判定区外，另附上一批尾部/下一批头部各 N 对作上下文，只读不判')
    ap.add_argument('-o', '--out-dir', required=True)
    args = ap.parse_args()

    align_path = Path(args.align)
    if not align_path.exists():
        print(f'错误：找不到对齐文件 {align_path}', file=sys.stderr)
        sys.exit(1)
    align_json = json.loads(align_path.read_text(encoding='utf-8'))
    src_map = dict(load_units(args.src))
    trans_map = dict(load_units(args.trans))
    req = load_sentence_requests(args.sentence_index)

    pairs = build_pairs(align_json, src_map, trans_map)
    if not pairs:
        print('错误：对齐结果为空，先检查 align_paragraphs 的输入是否带段号', file=sys.stderr)
        sys.exit(2)

    out = Path(args.out_dir)
    bdir = out / '_pair_batches'
    bdir.mkdir(parents=True, exist_ok=True)

    batches, cur, cur_chars = [], [], 0
    for p in pairs:
        size = len(p['src']) + len(p['trans'])
        if cur and (len(cur) >= args.batch_size or cur_chars + size > args.max_chars):
            batches.append(cur)
            cur, cur_chars = [], 0
        cur.append(p)
        cur_chars += size
    if cur:
        batches.append(cur)

    # 尾巴再平衡：max-chars 断批常在末尾留 1~2 对，白跑一个 agent 往返。
    # 做法是「从前一批尾部挪过来」而不是合并 —— 合并会顶破 max-chars。
    floor = max(4, args.batch_size * 0.25)
    while len(batches) > 1 and len(batches[-1]) < floor \
            and len(batches[-2]) > len(batches[-1]) + 1:
        batches[-1].insert(0, batches[-2].pop())

    index = {'scope': args.scope, 'mode': 'para_align', 'total_pairs': len(pairs),
             'batch_size': args.batch_size, 'batches': {}, 'pairs': []}

    ov = max(0, int(args.overlap or 0))
    for bi, batch in enumerate(batches, 1):
        name = f'{args.scope}_p{bi:02d}'
        ctx_before = batches[bi-2][-ov:] if (bi >= 2 and ov) else []
        ctx_after = batches[bi][:ov] if (bi < len(batches) and ov) else []
        span = f"{batch[0]['id']}–{batch[-1]['id']}" if batch else '（空）'
        lines = [INSTRUCTION.format(name=name, n=len(batch), span=span), '']
        if ctx_before:
            lines += [f'> 以下 {len(ctx_before)} 对为**上一批尾部**，仅作衔接上下文，不判。', '']
        material = [(p, False) for p in ctx_before] + [(p, True) for p in batch] + [(p, False) for p in ctx_after]
        for p, is_core in material:
            src_no_prev, src_no_next = _neighbor_src(p, pairs)
            trans_no_prev, trans_no_next = _neighbor_trans(p, pairs)
            loc = []
            if p['src_no']:
                loc.append(f"原文[{p['src_no']:04d}]")
            if p['trans_no']:
                loc.append(f"译文[{p['trans_no']:04d}]")
            _mark = '' if is_core else ' ｜【上下文·不判】'
            lines += [f"## {p['id']} ｜ {' ↔ '.join(loc) or '（无段号）'} ｜ kind={p['kind']}{_mark}", '']
            if p['src']:
                lines += ['**原文**：', '', p['src'], '']
            if p['trans']:
                lines += ['**译文**：', '', p['trans'], '']
            note = KIND_NOTE.get(p['kind'])
            if note:
                lines += [note, '']
            # 非 1:1 的段必须带邻域证据：改写稿常见的合段是「多段原文并进一段译文」，
            # 锚点在跨语言改写后会失效，脚本判不出，只能让 A1 对照邻段一眼确认。
            if p['kind'] in ('src_only', 'trans_only', 'weak_match'):
                for tag, nb in (('上一对', src_map.get(src_no_prev) if src_no_prev else None),
                                ('下一对', src_map.get(src_no_next) if src_no_next else None)):
                    if nb:
                        lines += [f'（{tag}原文，仅供判断是否并入/移位）', '', nb[:600], '']
                for tag, nb in (('上一对', trans_map.get(trans_no_prev) if trans_no_prev else None),
                                ('下一对', trans_map.get(trans_no_next) if trans_no_next else None)):
                    if nb:
                        lines += [f'（{tag}译文，仅供判断是否并入/移位）', '', nb[:600], '']
            if p.get('suspect'):
                lines += [f"**配对存疑**：score={p.get('score')}（无共享锚点）——"
                          "先判配对是否成立；不成立则按两侧实际内容判漏译/多译。", '']
            for s in req.get(p['src_no'], []) + req.get(p['trans_no'], []):
                lines.append(f"- 待判句 `{s['id']}`（{s['status']}）")
            lines += ['---', '']
            index['pairs'].append({'id': p['id'], 'kind': p['kind'],
                                   'src_no': p['src_no'], 'trans_no': p['trans_no'],
                                   'score': p.get('score'), 'suspect': p.get('suspect'),
                                   'batch': name})
        (bdir / f'{name}.md').write_text('\n'.join(lines), encoding='utf-8')
        index['batches'][name] = [p['id'] for p in batch]
        index.setdefault('overlap', ov)
        index.setdefault('batch_detail', {})[name] = {
            'core': [p['id'] for p in batch],
            'context_before': [p['id'] for p in ctx_before],
            'context_after': [p['id'] for p in ctx_after],
            'span': span}

    # v4.1.0：索引必须带 scope——spec 与 claims 各跑一次，不带 scope 时后者会覆盖前者，
    # 回收阶段就会拿 spec 的索引去回收 claims 的裁决（静默配错，最坏情况整批判成未裁决）。
    (out / f'_pair_batch_index_{args.scope}.json').write_text(
        json.dumps(index, ensure_ascii=False, indent=1), encoding='utf-8')

    kinds = {}
    for p in pairs:
        kinds[p['kind']] = kinds.get(p['kind'], 0) + 1
    print(f'✓ 段对送审批已生成：{len(batches)} 批 / {len(pairs)} 对（相邻重叠 {ov} 对，仅上下文不判）')
    print('   类型分布：' + '，'.join(f'{k} {v}' for k, v in sorted(kinds.items())))
    if req:
        print(f'   附带待判句 {sum(len(v) for v in req.values())} 条')
    for name, ids in index['batches'].items():
        print(f'   {name}.md  {len(ids)} 对')
    print(f'→ {bdir}')


if __name__ == '__main__':
    main()

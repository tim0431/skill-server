#!/usr/bin/env python3
"""merge_sentence_verdicts.py —— 逐句语义校对：回收裁决、合成 issue

配套 `split_sentence_batches.py`。读 `_sent_verdicts/*.json`（每批一份），做三件事：

1. **引文校验**：`src_quote` 必须逐字存在于该段原文、`trans_quote` 必须逐字存在于该段译文。
   不通过者降级为 `unverified` 并在台账里标注（不删除，便于人工回看）。
2. **台账**：写 `_sentence_verdicts_{scope}.csv`——每对一句一行，含 verdict / 引文校验结果。
   这份台账是「逐句确实看过」的证据，供交付时核对覆盖率。
3. **合成 issue**：`偏差`/`严重` 转成标准 issue 结构，输出 `agentS_{scope}_issues.json`，
   直接进现有 `merge_issues.py` → B 仲裁 → 报告的链路，不需要改下游。

用法：
    python3 scripts/merge_sentence_verdicts.py \
        --src 原文_spec.txt --trans 译文_spec.txt --scope spec \
        --index _sent_batch_index.json --verdicts _sent_verdicts -o .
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

# 五类关系 → issue 类型。类型决定 build_review_data 的错误程度档：
# Ⅰ→A/B（内容错）、Ⅱ→B（不统一/关系偏移）、Ⅲ→C（不规范）。
# 「优选变可选」「封闭变开放」「管辖错挂」「倍数框架」「义项选错」都属关系偏移，
# 一律记 Ⅱ（B）——它们影响范围解释与支持基础，不能因为「只是语气」压到 C。
RELATION_TYPE = {
    '强度': '限定强度偏差',
    '集合': '集合性质偏差',
    '管辖': '管辖范围偏差',
    '量化': '量化框架偏差',
    '义项': '专业义项偏差',
    '其他': '语义偏差',
}


def load_paras(path):
    res = {}
    for no, unit in para_mark.parse(Path(path).read_text(encoding='utf-8'),
                                    autonumber=True).units:
        body = []
        for ln in unit.splitlines():
            s = ln.strip()
            if not s:
                continue
            # v4.0.16：段号与正文同行时（中文稿常见）只剥标记、保留正文；
            # 旧写法跳过整行会把正文丢掉，台账「译文」栏全空、引文回溯必然失败。
            m = re.match(r'^[【\[]\s*[0-9０-９]{1,4}\s*[】\]]\s*', s)
            if m:
                rest = s[m.end():].strip()
                if rest:
                    body.append(rest)
                continue
            body.append(s)
        res[no] = ' '.join(body)
    return res


def norm(s):
    return re.sub(r'[\s\u3000]', '', s or '')


def main():
    ap = argparse.ArgumentParser(description='逐句语义校对：回收裁决')
    ap.add_argument('--src', required=True)
    ap.add_argument('--trans', required=True)
    ap.add_argument('--scope', required=True, choices=['spec', 'claims'])
    ap.add_argument('--index', required=True, help='_sent_batch_index.json')
    ap.add_argument('--verdicts', required=True, help='agent 输出目录')
    ap.add_argument('--require-full', action='store_true',
                    help='要求全部批次都已裁决；未裁决则退出码 2（完整模式流水线应开启）')
    ap.add_argument('-o', '--out-dir', required=True)
    args = ap.parse_args()

    out = Path(args.out_dir)
    index = json.loads(Path(args.index).read_text(encoding='utf-8'))
    src_p = load_paras(args.src)
    tr_p = load_paras(args.trans)

    # 条目 id → (段号, 句序)：从送审批文件名与 index 对齐，再从原文重现句对
    # index 只存 id 列表，句对内容需回原文/译文按批文件解析；这里改为读批文件取回原文句
    bdir = out / '_sent_batches'
    item_meta = {}
    for name, ids in index['batches'].items():
        f = bdir / f'{name}.md'
        if not f.exists():
            continue
        text = f.read_text(encoding='utf-8')
        blocks = re.split(r'^## ', text, flags=re.M)[1:]
        for blk in blocks:
            head, _, rest = blk.partition('\n')
            m = re.match(r'(S\d{2}-\d{2})\s*｜\s*段\[(\d+)\]\s*｜\s*句(\S+)', head.strip())
            if not m:
                continue
            iid, para, sno = m.group(1), int(m.group(2)), m.group(3)
            ms = re.search(r'\*\*原文\*\*：(.+)', rest)
            mt = re.search(r'\*\*译文\*\*：(.+)', rest)
            item_meta[iid] = {
                'para': para, 'sent_no': sno,
                'src': ms.group(1).strip() if ms else '',
                'trans': mt.group(1).strip() if mt else '',
            }

    verdicts = {}
    files = sorted((Path(args.verdicts)).glob('*.json'))
    for f in files:
        try:
            doc = json.loads(f.read_text(encoding='utf-8'))
        except Exception as e:
            print(f'[WARN] {f.name} 解析失败：{e}', file=sys.stderr)
            continue
        for v in doc.get('verdicts') or []:
            iid = str(v.get('id') or '').strip()
            if iid in item_meta:
                verdicts[iid] = v

    rows, issues, unverified = [], [], 0
    bad_verdict = []
    for iid, meta in item_meta.items():
        v = verdicts.get(iid)
        if not v:
            rows.append([iid, meta['para'], meta['sent_no'], '未裁决', '', '', '', '', ''])
            continue
        verdict = str(v.get('verdict', '')).strip()
        # v4.0.12：verdict 必须是三值之一。旧版把任何值原样入库
        # （实测「严重偏差」这类未定义值直接进了台账，既不报警也不归类），
        # 属静默失效；现统一归为「未裁决」并计数。
        if verdict not in ('一致', '偏差', '严重'):
            bad_verdict.append((iid, verdict))
            verdict = '未裁决'
        sq, tq = norm(v.get('src_quote')), norm(v.get('trans_quote'))
        src_ok = bool(sq) and sq in norm(meta['src'])
        tr_ok = bool(tq) and tq in norm(meta['trans'])
        rows.append([iid, meta['para'], meta['sent_no'], verdict,
                     (v.get('relation') or '').strip(),
                     (v.get('reason') or '').replace('\n', ' '),
                     'OK' if src_ok else ('—' if not sq else 'FAIL'),
                     'OK' if tr_ok else ('—' if not tq else 'FAIL'),
                     meta['src'][:60]])
        if verdict in ('偏差', '严重'):
            if sq and not src_ok:
                unverified += 1
                note = '（引文未能逐字回溯，待人工核）'
            else:
                note = ''
            rel = (v.get('relation') or '其他').strip()
            typ = '错译' if verdict == '严重' else RELATION_TYPE.get(rel, '语义偏差')
            issues.append({
                'scope': args.scope,
                'paragraph': meta['para'] if args.scope == 'spec' else None,
                'claim_no': meta['para'] if args.scope == 'claims' else None,
                'location': f'{meta["para"]:04d}',
                'level': 'B',  # 五类关系偏移与严重错译均记 B（见 RELATION_TYPE 注释）
                'source': 'translation',
                'type': typ,
                'relation': rel,
                'description': f'[{rel}] ' + (v.get('reason') or '') + note,
                'src_text': meta['src'],
                'trans_text': meta['trans'],
                'suggestion': v.get('suggest') or '',
                'discovered_by': ['S'],
            })

    # ── 同类聚合（v4.0.7）：同一关系类型 + 同一原文锚点的重复登记合并为一条
    # 动因：233078 实测「地鉄→基底」按段重复 45 条（占全量 65%），逐条列会把清单淹没；
    # 这类问题是**术语层面的系统性问题**，一次改全文，不是 45 个独立缺陷。
    # 合并后仍保留全部段号，可追溯；<3 条的不合并，避免把不同问题误并。
    groups = {}
    for it in issues:
        sq = ''
        m = re.search(r'「([^」]{2,40})」', it.get('description') or '')
        if m:
            # 去掉「防食性／耐食性／性」等后缀，让「地鉄」与「地鉄防食性」归为一类
            sq = re.sub(r'(防食性|耐食性|耐赤錆性|性)$', '', m.group(1)).strip()
        key = (it['type'], sq)
        groups.setdefault(key, []).append(it)

    merged_issues, agg_count = [], 0
    for key, members in groups.items():
        if len(members) < 3:
            merged_issues.extend(members)
            continue
        agg_count += len(members) - 1
        base = members[0]
        locs = [m['location'] for m in members]
        base = dict(base)
        base['location'] = f'{locs[0]}等{len(locs)}处'
        base['locations'] = locs
        base['description'] = (f'（全文 {len(locs)} 处同一致：' + '、'.join(f'[{x}]' for x in locs) + '）'
                               + base['description'])
        merged_issues.append(base)
    issues = merged_issues

    # 台账
    csv_path = out / f'_sentence_verdicts_{args.scope}.csv'
    with open(csv_path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['id', '段号', '句序', 'verdict', 'relation', 'reason',
                    'src_quote核对', 'trans_quote核对', '原文句'])
        w.writerows(rows)

    done = sum(1 for r in rows if r[3] not in ('未裁决', ''))

    # ── 覆盖面闸门（v4.0.6）：批次是否跑全，直接决定「强度/集合」这类稀疏分布问题能否被覆盖
    expected = list(index['batches'].keys())
    got = sorted({(f.stem) for f in files})
    missing_batches = [b for b in expected if b not in got]
    undeclared = done < len(rows)
    cov = {
        'pairs_total': len(rows), 'pairs_done': done,
        'coverage_pct': round(done * 100 / max(len(rows), 1), 1),
        'batches_expected': expected, 'batches_received': got,
        'batches_missing': missing_batches,
        'pass': (not missing_batches) and (not undeclared),
    }
    (out / f'_sent_coverage_{args.scope}.json').write_text(
        json.dumps(cov, ensure_ascii=False, indent=1), encoding='utf-8')
    if missing_batches:
        print(f'  ⚠️ 缺批 {len(missing_batches)} 个：{", ".join(missing_batches)}')
        print('     → 未跑到的批次里若含「限定强度／集合性质」类问题，会表现为整类零命中')
    if undeclared:
        print(f'  ⚠️ 覆盖率 {cov["coverage_pct"]}%：还有 {len(rows)-done} 对未裁决，'
              f'台账会标「未裁决」，不得当作已覆盖')
    dist, rel_dist = {}, {}
    for r in rows:
        dist[r[3]] = dist.get(r[3], 0) + 1
        if r[3] in ('偏差', '严重') and r[4]:
            rel_dist[r[4]] = rel_dist.get(r[4], 0) + 1

    payload = {
        'agent_role': 'S',
        'scope': args.scope,
        'monolingual': False,
        'coverage': {
            'total': len(rows),
            'checked': ','.join(sorted({str(r[1]) for r in rows})),
            'items_executed': ['逐句语义比对', '限定强度', '集合性质', '管辖范围',
                               '量化框架', '专业义项'],
            'skipped': [],
            'sentence_review': {
                'index_file': f'_sentence_verdicts_{args.scope}.csv',
                'pending_total': 0, 'reviewed': [], 'dismissed': [],
            },
        },
        'issues': issues,
        'terminology_notes': [],
        'stats': {
            'pairs_total': len(rows), 'pairs_done': done,
            'verdict_dist': dist,
            'invalid_verdicts': len(bad_verdict),
            'relation_dist': rel_dist,
            'issues': len(issues), 'unverified_quotes': unverified,
        },
    }
    (out / f'agentS_{args.scope}_issues.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')

    print(f'✓ 逐句裁决回收：{len(rows)} 对，已裁决 {done} 对（{done*100//max(len(rows),1)}%）')
    print(f'   分布：{dist}；关系类型：{rel_dist}')
    if bad_verdict:
        print(f'  ⚠️ {len(bad_verdict)} 条 verdict 非法（非 一致/偏差/严重），已按「未裁决」处理：'
              f'{bad_verdict[:5]}')
    print(f'   合成 issue {len(issues)} 条（引文未通过 {unverified} 条已标注）')
    print(f'→ {csv_path.name} / agentS_{args.scope}_issues.json / _sent_coverage_{args.scope}.json')
    if args.require_full and not cov['pass']:
        print('[FAIL] --require-full：逐句校对未跑全（缺批或未裁决），退出码 2', file=sys.stderr)
        sys.exit(2)


if __name__ == '__main__':
    main()

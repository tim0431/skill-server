#!/usr/bin/env python3
"""merge_pair_verdicts.py —— 段对裁决回收：台账 + 缺判清单 + 合成 A1 输出

## 配套关系

`split_pair_batches.py` 出批 → A1 逐批裁决（`_pair_verdicts/{scope}_pNN.json`）→ 本脚本回收。

## 为什么不能直接让 A1 写最终 json

v4.1.0 的 A1 是**多批 spawn 的同一角色**。若每批各写一个 `agentA1_{scope}_issues.json`，
下游（`verify_src_text` / `verify_coverage` / `merge_issues` / B）会看到多份互相覆盖；
若让某一批代写全集，其余批的结论就无从核对。故批次只写裁决，**由本脚本合成唯一交付文件**，
同时把「哪些 pair 没有结论」变成可数的缺口，而不是靠读报告时的印象。

## 回收做四件事

1. **覆盖率**：索引里的每个 pair 必须恰好被裁决一次；缺判 → 列出，`--require-full` 时 exit 2。
2. **台账**：`_pair_ledger_{scope}.csv`，逐对一行（kind / verdict / dims / issue 数）。
3. **引文核验**：`src_text` 是否真在该段原文里、`trans_text` 是否真在该段译文里；
   不实者标 `unverified` 并把条目移出（与 `verify_src_text.py` 同口径，但按**段对**定位）。
4. **合成** `agentA1_{scope}_issues.json`：`coverage` 兼容 `verify_coverage.py`
   （`total` 仍填**原文段数**，不要填 pair 数——那会让 coverage 全量误判）。

用法：
    python3 scripts/merge_pair_verdicts.py \
        --index _pair_batch_index_spec.json --verdicts _pair_verdicts \
        --src 原文_spec.txt --trans 译文_spec.txt --scope spec --require-full -o .
"""
import argparse
import csv
import json
import time
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import para_mark  # noqa: E402

SPEC_ITEMS = ["漏译", "术语一致性", "所述一致性", "所述引用基础", "结构错误",
              "编号/附图标记", "格式", "原文缺陷",
              "限定强度", "集合性质", "管辖范围", "量化框架", "专业义项"]
CLAIM_ITEMS = ["漏译", "术语一致性", "保护范围", "所述一致性", "所述引用基础",
               "编号引用", "原文缺陷",
               "限定强度", "集合性质", "管辖范围", "量化框架", "专业义项"]

MIN_QUOTE = 6


def load_units(path, scope=None):
    raw = Path(path).read_text(encoding='utf-8')
    if scope is None:
        scope = 'claims' if '_claims' in Path(path).name else 'spec'
    if scope == 'claims':
        # 与 split_pair_batches 同口径按权项号切；para_mark 会把权项内的分行当成段
        import claim_mark
        c = claim_mark.split_claims(raw)
        if isinstance(c, dict) and c:
            return [(int(n), '\n'.join(l.strip() for l in str(t).splitlines() if l.strip()))
                    for n, t in sorted(c.items(), key=lambda kv: int(kv[0]))]
    out = []
    for no, unit in para_mark.parse(raw, autonumber=True).units:
        body = []
        lead = True
        for ln in unit.splitlines():
            s = ln.strip()
            if not s:
                continue
            # 只剥本段开头的段号；段内行首的「[8]根据[7]所述…」是方案编号，属于正文
            m = re.match(r'^[【\[]\s*([0-9０-９]{1,4})\s*[】\]]\s*', s) if lead else None
            lead = False
            if m and (len(m.group(1)) == 4 or int(m.group(1)) == no):
                s = s[m.end():].strip()
            if s:
                body.append(s)
        out.append((no, '\n'.join(body)))
    return out


def norm(t):
    """引文比对：去空白与全半角差异，避免排版差异造成假 unverified。"""
    t = str(t or '')
    t = t.replace('\u3000', ' ')
    return re.sub(r'\s+', '', t)


def as_int(v):
    try:
        n = int(str(v).strip())
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def ranges(nums):
    """[1,2,3,7] → '1-3,7'（verify_coverage 可解析的形式）。"""
    nums = sorted(set(n for n in nums if n))
    if not nums:
        return ''
    out, start, prev = [], nums[0], nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        out.append(str(start) if start == prev else f'{start}-{prev}')
        start = prev = n
    out.append(str(start) if start == prev else f'{start}-{prev}')
    return ','.join(out)


def main():
    ap = argparse.ArgumentParser(description='段对裁决回收（A1）')
    ap.add_argument('--index', help='_pair_batch_index_{scope}.json（缺省按 --scope 自动取）')
    ap.add_argument('--verdicts', required=True, help='裁决目录（含 {scope}_pNN.json）')
    ap.add_argument('--src', required=True)
    ap.add_argument('--trans', required=True)
    ap.add_argument('--scope', default='spec')
    ap.add_argument('--cross', help='跨段汇总遍输出 _cross_para_{scope}.json（可选）')
    ap.add_argument('--require-full', action='store_true', help='有缺判即 exit 2')
    ap.add_argument('-o', '--out-dir', required=True)
    args = ap.parse_args()

    idx_path = Path(args.index) if args.index else Path(args.out_dir) / f'_pair_batch_index_{args.scope}.json'
    if not idx_path.exists():
        print(f'错误：找不到批索引 {idx_path}', file=sys.stderr)
        sys.exit(1)
    index = json.loads(idx_path.read_text(encoding='utf-8'))
    pairs = {p['id']: p for p in index.get('pairs', [])}
    src_map = dict(load_units(args.src, args.scope))
    trans_map = dict(load_units(args.trans, args.scope))

    vdir = Path(args.verdicts)
    files = sorted(vdir.glob(f'{args.scope}_p*.json'))
    if not files:
        print(f'错误：{vdir} 下没有 {args.scope}_p*.json（A1 未产出裁决）', file=sys.stderr)
        sys.exit(1)

    seen, dup, kind_mismatch = {}, [], []
    for f in files:
        data = None
        # v4.6.12：裁决文件由子代理写盘，无原子写保证——读到半截 JSON 不代表失败，
        # 可能只是「还在写」。最多等 30 秒（20×1.5s）再判真错，避免把「正在跑」误判成「跑挂了」。
        for _attempt in range(20):
            try:
                data = json.loads(f.read_text(encoding='utf-8'))
                break
            except json.JSONDecodeError as e:
                if _attempt == 19:
                    print(f'错误：{f.name} 不是合法 JSON（{e}）；已等待 30 秒仍不可解析', file=sys.stderr)
                    sys.exit(1)
                time.sleep(1.5)
        for v in data.get('pairs', []):
            pid = (v.get('id') or '').strip()
            if pid not in pairs:
                print(f'[WARN] {f.name} 出现未知 pair id {pid}，已忽略', file=sys.stderr)
                continue
            if pid in seen:
                dup.append(pid)
                continue
            k_decl = (v.get('kind') or '').strip()
            if k_decl and k_decl != pairs[pid]['kind']:
                kind_mismatch.append({'pair': pid, 'declared': k_decl,
                                      'actual': pairs[pid]['kind']})
            seen[pid] = v

    missing = [pid for pid in pairs if pid not in seen]
    issues, ledger, unverified = [], [], []
    covered_src, reviewed, dismissed = set(), [], []

    for pid, meta in pairs.items():
        v = seen.get(pid)
        if v is None:
            ledger.append([pid, meta['kind'], meta.get('src_no') or '',
                           meta.get('trans_no') or '', '未裁决', '', 0, ''])
            continue
        verdict = (v.get('verdict') or '').strip()
        if verdict not in ('没问题', '有问题'):
            ledger.append([pid, meta['kind'], meta.get('src_no') or '',
                           meta.get('trans_no') or '', f'非法:{verdict}', '', 0, ''])
            missing.append(pid)
            continue
        if meta.get('src_no'):
            covered_src.add(meta['src_no'])
        dims = v.get('dims') or ''
        n_issue = 0
        for it in (v.get('issues') or []):
            sq, tq = norm(it.get('src_text')), norm(it.get('trans_text'))
            src_body = norm(src_map.get(meta.get('src_no'), ''))
            trans_body = norm(trans_map.get(meta.get('trans_no'), ''))
            ok_src = (not sq) or (len(sq) >= MIN_QUOTE and sq in src_body)
            ok_trans = (not tq) or (len(tq) >= MIN_QUOTE and tq in trans_body)
            if not (ok_src and ok_trans):
                unverified.append({'pair': pid, 'type': it.get('type'),
                                   'src_ok': ok_src, 'trans_ok': ok_trans})
                continue
            n_issue += 1
            typ = (it.get('type') or '其他').strip()
            source = 'original' if ('原文' in typ) else 'translation'
            rec = {
                # v4.1.0：必须有稳定 id —— `flag_single_source` 以 id 建索引、
                # `apply_single_source_review` 以 id 回填复核结论；缺 id 时前者退化成
                # 「权N」这类标签，后者按 id 找不到 → 复核对不上（实测「已复核 0 / 未复核 2」）。
                'id': f"{pid}-{n_issue}",
                'type': typ,
                'source': source,
                'description': str(it.get('reason') or it.get('description') or '').strip(),
                'src_text': it.get('src_text') or '',
                'trans_text': it.get('trans_text') or '',
                'suggestion': str(it.get('suggest') or it.get('suggestion') or '').strip(),
                'pair_id': pid,
                'pair_kind': meta['kind'],
                # 引文本脚本已按「所属段」核验通过（不通过的根本没进来），
                # 故直接写标记，供 build_review_data 的证据门槛使用——
                # 否则 trans_only 的「多译」永远拿不到段对级证据，被压在 B 级。
                'src_verified': True if sq else None,
                'trans_verified': True if tq else None,
                'discovered_by': 'A1-pair',
            }
            target = meta.get('src_no') or meta.get('trans_no')
            if target:
                if args.scope == 'claims':
                    rec['claim_no'] = target
                else:
                    rec['paragraph'] = target
            # v4.1.0：`scope` + `location` 必须显式带上 ——
            # `apply_single_source_review` 的重复登记判据是 (scope, location, 类型粗类)，
            # 两者皆缺时多 scope 的条目会塌成同一个键（实测「spec 段2 / claims 权1」被判重复）。
            rec['scope'] = args.scope
            rec['location'] = target
            if it.get('level'):
                rec['level'] = it['level']
            issues.append(rec)
        ledger.append([pid, meta['kind'], meta.get('src_no') or '',
                       meta.get('trans_no') or '', verdict, dims, n_issue,
                       (v.get('reason') or '')[:60]])

    for f in files:
        d = json.loads(f.read_text(encoding='utf-8'))
        sr = d.get('sentence_review') or {}
        for x in sr.get('reviewed', []):
            reviewed.append(x if isinstance(x, str) else x.get('id'))
        for x in sr.get('dismissed', []):
            if isinstance(x, dict):
                dismissed.append({'id': x.get('id'), 'reason': x.get('reason', '')})
            else:
                dismissed.append({'id': x, 'reason': ''})

    # 跨段汇总遍：术语漂移 / 附图标记首现 / 所述引用基础 / 平行句型 —— 不属于任何单一段对，
    # 逐对校对天然覆盖不到，故单独一遍回收。引文同样按「所属段落」核验。
    cross_path = Path(args.cross) if args.cross else None
    cross_in = cross_out = 0
    if cross_path and cross_path.exists():
        cdata = json.loads(cross_path.read_text(encoding='utf-8'))
        for it in cdata.get('issues', []):
            cross_in += 1
            pno = as_int(it.get('paragraph') if it.get('paragraph') not in (None, '') else it.get('claim_no'))
            sq, tq = norm(it.get('src_text')), norm(it.get('trans_text'))
            ok_src = (not sq) or (len(sq) >= MIN_QUOTE and sq in norm(src_map.get(pno, '')))
            ok_trans = (not tq) or (len(tq) >= MIN_QUOTE and tq in norm(trans_map.get(pno, '')))
            if not (ok_src and ok_trans):
                unverified.append({'pair': f'X{pno}', 'type': it.get('type'),
                                   'src_ok': ok_src, 'trans_ok': ok_trans})
                continue
            cross_out += 1
            typ = (it.get('type') or '其他').strip()
            rec = {'id': f"X{pno}-{cross_out}",
                   'type': typ,
                   'source': 'original' if '原文' in typ else 'translation',
                   'description': str(it.get('reason') or it.get('description') or '').strip(),
                   'src_text': it.get('src_text') or '',
                   'trans_text': it.get('trans_text') or '',
                   'suggestion': str(it.get('suggest') or it.get('suggestion') or '').strip(),
                   'discovered_by': 'A1-cross'}
            if args.scope == 'claims':
                rec['claim_no'] = pno
            else:
                rec['paragraph'] = pno
            rec['scope'] = args.scope
            rec['location'] = pno
            issues.append(rec)

    missing = sorted(set(missing), key=lambda s: pairs[s]['id'] if s in pairs else s)
    by_kind = {}
    for pid, meta in pairs.items():
        by_kind.setdefault(meta['kind'], [0, 0])
        by_kind[meta['kind']][0] += 1
        if pid in seen and (seen[pid].get('verdict') or '').strip() == '有问题':
            by_kind[meta['kind']][1] += 1

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / f'_pair_ledger_{args.scope}.csv', 'w',
              encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['pair_id', 'kind', 'src_no', 'trans_no', 'verdict', 'dims',
                    'issue_count', 'note'])
        w.writerows(ledger)

    total_src = max([n for n, _ in load_units(args.src, args.scope)] or [0])
    payload = {
        'agent_role': 'A1',
        'scope': args.scope,
        'coverage': {
            'total': total_src,
            'checked': ranges(covered_src) or '0',
            'items_executed': SPEC_ITEMS if args.scope != 'claims' else CLAIM_ITEMS,
            'skipped': [{'id': pid, 'reason': '未裁决'} for pid in missing],
            'pair_review': {
                'total': len(pairs),
                'reviewed': len(pairs) - len(missing),
                'missing': missing,
                'by_kind': {k: {'total': t, 'with_issue': i} for k, (t, i) in by_kind.items()},
                'ledger': f'_pair_ledger_{args.scope}.csv',
            },
            'sentence_review': {
                'index_file': f'_sentence_index_{args.scope}.csv',
                'pending_total': len(reviewed) + len(dismissed),
                'reviewed': [r for r in reviewed if r],
                'dismissed': [d for d in dismissed if d.get('id')],
                # v4.6.4 E2：待判句 ≥10 却全部驳回、0 条成立 → 多为句索引错配（235440：101 句整批驳回）
                'alarm': ('整批驳回' if len(dismissed) >= 10 and not [r for r in reviewed if r] else None),
            },
        },
        'issues': issues,
        'terminology_notes': [],
        'unverified': unverified,
        'kind_mismatch': kind_mismatch,
        'stats': {
            'total': len(issues),
            'A_count': sum(1 for i in issues if i.get('level') == 'A'),
            'B_count': sum(1 for i in issues if i.get('level') == 'B'),
            'C_count': sum(1 for i in issues if i.get('level') == 'C'),
        },
    }
    if payload['coverage']['sentence_review']['alarm']:
        print(f'[WARN] 句级核销：{len(dismissed)} 句待判全部驳回、0 句成立——请核对 _sentence_index_{args.scope}.csv 是否与段对错配', file=sys.stderr)
    dst = out / f'agentA1_{args.scope}_issues.json'
    dst.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')

    cov = {
        'scope': args.scope,
        'pairs_total': len(pairs),
        'pairs_reviewed': len(pairs) - len(missing),
        'missing': missing,
        'missing_count': len(missing),
        'issues': len(issues),
        'unverified': len(unverified),
        'by_kind': payload['coverage']['pair_review']['by_kind'],
    }
    (out / f'_pair_coverage_{args.scope}.json').write_text(
        json.dumps(cov, ensure_ascii=False, indent=1), encoding='utf-8')

    print(f'✓ 段对裁决回收：{len(pairs)} 对，已裁决 {len(pairs) - len(missing)}')
    print(f'   问题条目 {len(issues)}（引文不实被剔除 {len(unverified)}）')
    if cross_path:
        print(f'   跨段汇总遍：{cross_in} 条候选，采纳 {cross_out}（{"缺文件，视为未做" if not cross_path.exists() else "已核验"}）')
    if kind_mismatch:
        print(f'   ⚠️ kind 声明与实际不符 {len(kind_mismatch)} 处（以实际为准）：'
              + '，'.join(f"{m['pair']}={m['declared']}" for m in kind_mismatch[:5]))
    if dup:
        print(f'   ⚠️ 重复裁决 {len(set(dup))} 个 pair（取首个）：{"，".join(sorted(set(dup))[:5])}')
    print('   类型分布：' + '，'.join(
        f'{k} {v["with_issue"]}/{v["total"]}' for k, v in sorted(cov['by_kind'].items())))
    if missing:
        print(f'   🔴 缺判 {len(missing)} 对：{"，".join(missing[:12])}'
              + (' …' if len(missing) > 12 else ''))
        print(f'      → 补齐后重跑；清单见 _pair_coverage_{args.scope}.json')
    print(f'→ {dst}')
    if missing and args.require_full:
        sys.exit(2)


if __name__ == '__main__':
    main()

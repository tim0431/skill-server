#!/usr/bin/env python3
"""selftest_pipeline.py —— 回归自测（不调 AI，只测脚本与闸门）

覆盖 2026-11-20 之后新增/改动的关键行为：
  1 段落内容对齐：等比 / 删段 / 多段 / 合并段 / 无段号
  2 逐句送审批：按对齐成对 + 孤儿段（代码段）落盘
  3 逐句回收：覆盖率闸门、同类聚合、引文回溯
  4 复核回填：关系类撤销→降级留档、段号类→archive、缺包闸门
  5 报告数据：claim_no 为 null 的兼容、archive/hidden 过滤
  6 引文校验：纯代码驳回、公式放行、段号错挂驳回
  7 段对逐对（v4.1.0 A1）：切批覆盖、缺判闸门、coverage 口径、伪引文剔除、src_only 判漏译

用法：python3 scripts/selftest_pipeline.py [-v]
"""
import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TMP = Path('/tmp/pp_selftest')
TMP.mkdir(parents=True, exist_ok=True)
PY = sys.executable
PASS, FAIL = [], []


def run(script, *args, expect=0):
    cmd = [PY, str(HERE / script)] + [str(a) for a in args]
    p = subprocess.run(cmd, capture_output=True, text=True)
    # v4.2.6：expect=None 表示「本用例不断言具体退出码」，但不等于「任何码都算过」。
    # 脚本约定只有 0/1/2/3（成功/输入错/阻断/跳过），出现 4+ 或负值必是崩溃；
    # 旧写法下这类退出码只要没打 traceback 就会被记成通过。
    if expect is None and p.returncode not in (0, 1, 2, 3):
        raise SystemExit(
            f"{script} 退出码 {p.returncode}（非约定值 0/1/2/3，疑似崩溃）\n"
            f"stdout:\n{p.stdout[-800:]}\nstderr:\n{p.stderr[-800:]}")
    if expect is not None and p.returncode != expect:
        raise AssertionError(
            f"{script} 退出码 {p.returncode}（期望 {expect}）\n"
            f"STDOUT:\n{p.stdout[-800:]}\nSTDERR:\n{p.stderr[-500:]}")
    return p


def case(name):
    def deco(fn):
        try:
            fn()
            PASS.append(name)
            print(f'  ✓ {name}')
        except Exception as e:
            FAIL.append((name, str(e)))
            print(f'  ✗ {name}\n     {str(e)[:400]}')
        return fn
    return deco


def make_pair(dirname, n=12, drop=(), merge=None, extra=0, labels=True):
    """造日中段落对：数字/拉丁/汉字锚点共享。drop=删除的原文段；merge=(i,) 把 i 与 i+1 并为一段。"""
    d = TMP / dirname
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    jp, cn = [], []
    for i in range(1, n + 1):
        jp.append(f'【{i:04d}】\n　段落{i}は、値{i * 10}及びZn-Al-Mg成分を含む。topic{i}の説明である。')
        cn.append(f'【{i:04d}】\n　段落{i}，包含值{i * 10}及Zn-Al-Mg成分。topic{i}的说明。')
    if merge:
        for i in merge:
            j = i - 1
            cn[j] = cn[j] + '\n' + re.sub(r'^【\d+】\n', '', cn[j + 1])
            cn.pop(j + 1)
    for i in sorted(drop, reverse=True):
        if labels:
            cn.pop(i - 1)
    for k in range(extra):
        cn.append(f'【{n + k + 1:04d}】\n　追加段{k}，值{n * 10 + k}。')
    (d / '原文_spec.txt').write_text('\n'.join(jp), encoding='utf-8')
    (d / '译文_spec.txt').write_text('\n'.join(cn), encoding='utf-8')
    return d


# ── 1 对齐 ────────────────────────────────────────────────
@case('对齐：等比 12 段全 1:1')
def _():
    d = make_pair('align_same')
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    j = json.loads((d / '_para_align_spec.json').read_text())
    assert j['matched'] == 12, j
    assert not j['src_only'] and not j['trans_only'], j


@case('对齐：删 3 段 → src_only 3，其余不漂移')
def _():
    d = make_pair('align_drop', drop=(3, 7, 9))
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    j = json.loads((d / '_para_align_spec.json').read_text())
    assert j['matched'] == 9, j['matched']
    assert j['src_only'] == [3, 7, 9], j['src_only']
    assert not j['trans_only'], j['trans_only']


@case('对齐：译文多 2 段 → trans_only 2')
def _():
    d = make_pair('align_extra', extra=2)
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    j = json.loads((d / '_para_align_spec.json').read_text())
    assert len(j['trans_only']) == 2, j['trans_only']


@case('对齐：译文合并 2 段 → 不崩、配对不塌')
def _():
    d = make_pair('align_merge', merge=(5,))
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    j = json.loads((d / '_para_align_spec.json').read_text())
    assert j['matched'] >= 9, f"合并后配对仅 {j['matched']}，疑似整体漂移"


@case('对齐：纯代码段识别为 code_block 而非漏译')
def _():
    d = make_pair('align_code')
    p = d / '原文_spec.txt'
    t = p.read_text(encoding='utf-8').replace(
        '【0006】\n　段落6は、値60及びZn-Al-Mg成分を含む。topic6の説明である。',
        '【0006】\nif (shiftBits >= n) {\npredUV0 >>= (shiftBits - n)\n}')
    p.write_text(t, encoding='utf-8')
    cn = d / '译文_spec.txt'
    lines = cn.read_text(encoding='utf-8').split('\n')
    lines = [l for l in lines if l.strip() not in ('【0006】',)]
    idx = next(i for i, l in enumerate(lines) if '段落7' in l)
    cn.write_text('\n'.join(lines[:idx - 1] + lines[idx:]), encoding='utf-8')
    run('align_paragraphs.py', '--src', p, '--trans', cn, '--scope', 'spec', '-o', d)
    j = json.loads((d / '_para_align_spec.json').read_text())
    assert 6 in j['code_blocks'], j['code_blocks']
    assert 6 not in j['src_only'], j['src_only']


# ── 2 送审批 ──────────────────────────────────────────────
@case('送审批：--align 生成批次与孤儿段文件')
def _():
    d = make_pair('split_align', drop=(4,))
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    run('_legacy/split_sentence_batches.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '--align', d / '_para_align_spec.json',
        '--batch-size', 5, '-o', d)
    assert (d / '_sent_orphans_spec.md').exists(), '未生成孤儿段文件'
    txt = (d / '_sent_orphans_spec.md').read_text()
    assert '[4]' in txt, txt[:200]
    assert len(list((d / '_sent_batches').glob('*.md'))) >= 2


# ── 3 回收 ────────────────────────────────────────────────
def _verdict_fixture(name, n_pairs=6, verdicts=None, batches=2):
    d = TMP / name
    if d.exists():
        shutil.rmtree(d)
    (d / '_sent_batches').mkdir(parents=True)
    (d / '_sent_verdicts').mkdir()
    index = {'scope': 'spec', 'batches': {}}
    for b in range(1, batches + 1):
        ids = [f'S{b:02d}-{k:02d}' for k in range(1, 4)]
        index['batches'][f'spec_b{b:02d}'] = ids
    (d / '_sent_batch_index.json').write_text(json.dumps(index, ensure_ascii=False))
    for b in range(1, batches + 1):
        name_b = f'spec_b{b:02d}'
        blocks = []
        for k in range(1, 4):
            blocks.append(f"## S{b:02d}-{k:02d} ｜ 段[000{k}] ｜ 句1\n\n"
                          f"**原文**：段落{k}は、値{k * 10}を含む。\n\n**译文**：段落{k}，包含值{k * 10}。\n\n---\n")
        (d / '_sent_batches' / f'{name_b}.md').write_text(
            '\n'.join(blocks), encoding='utf-8')
    (d / '原文_spec.txt').write_text('\n'.join(
        f'【000{k}】\n　段落{k}は、値{k * 10}を含む。' for k in range(1, 7)), encoding='utf-8')
    (d / '译文_spec.txt').write_text('\n'.join(
        f'【000{k}】\n　段落{k}，包含值{k * 10}。' for k in range(1, 7)), encoding='utf-8')
    v = verdicts or {}
    for b in range(1, batches + 1):
        vs = [v.get(f'S{b:02d}-{k:02d}', {'verdict': '一致'}) for k in range(1, 4)]
        payload = {'batch': f'spec_b{b:02d}', 'verdicts': [dict(id=f'S{b:02d}-{k:02d}', **vs[k - 1])
                                                           for k in range(1, 4)]}
        (d / '_sent_verdicts' / f'spec_b{b:02d}.json').write_text(
            json.dumps(payload, ensure_ascii=False))
    return d


@case('回收：覆盖率不足 → --require-full 退出码 2')
def _():
    d = _verdict_fixture('merge_partial')
    (d / '_sent_verdicts' / 'spec_b02.json').unlink()
    p = run('_legacy/merge_sentence_verdicts.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
            '--scope', 'spec', '--index', d / '_sent_batch_index.json',
            '--verdicts', d / '_sent_verdicts', '--require-full', '-o', d, expect=2)
    cov = json.loads((d / '_sent_coverage_spec.json').read_text())
    assert cov['batches_missing'] == ['spec_b02'], cov['batches_missing']
    assert not cov['pass']


@case('回收：同锚点 3 条以上聚合成一条')
def _():
    bad = {'verdict': '偏差', 'relation': '强度', 'reason': '「がよい」优选降格',
           'src_quote': '段落1は', 'trans_quote': '段落1', 'suggest': '优选为'}
    d = _verdict_fixture('merge_agg', verdicts={
        'S01-01': bad, 'S01-02': bad, 'S01-03': bad})
    run('_legacy/merge_sentence_verdicts.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '--index', d / '_sent_batch_index.json',
        '--verdicts', d / '_sent_verdicts', '-o', d)
    j = json.loads((d / 'agentS_spec_issues.json').read_text())
    assert j['stats']['issues'] == 1, j['stats']
    assert '3 处' in j['issues'][0]['description'], j['issues'][0]['description']


@case('回收：编造引文被标 unverified')
def _():
    d = _verdict_fixture('merge_fake', verdicts={'S01-01': {
        'verdict': '偏差', 'relation': '集合', 'reason': 'x',
        'src_quote': '完全不存在的字串', 'trans_quote': '也不存在', 'suggest': 'y'}})
    run('_legacy/merge_sentence_verdicts.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '--index', d / '_sent_batch_index.json',
        '--verdicts', d / '_sent_verdicts', '-o', d)
    j = json.loads((d / 'agentS_spec_issues.json').read_text())
    assert j['stats']['unverified_quotes'] >= 1, j['stats']
    assert '待人工核' in j['issues'][0]['description']


# ── 4 复核回填 ────────────────────────────────────────────
def _apply_fixture(name, issues, index, review):
    d = TMP / name
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / 'issues.json').write_text(json.dumps({'issues': issues}, ensure_ascii=False))
    (d / 'index.json').write_text(json.dumps(index, ensure_ascii=False))
    for k, v in review.items():
        (d / f'rev_{k}.json').write_text(json.dumps({'reviewer': k, 'reviews': v}, ensure_ascii=False))
    return d


@case('回填：关系类「撤销」→ 降级留档（不消失）')
def _():
    d = _apply_fixture('apply_rel',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 5, 'level': 'B',
                         'source': 'translation', 'type': '限定强度偏差', 'description': '优选降格',
                         'src_text': '', 'trans_text': '', 'discovered_by': ['S'], 'route_class': 'main'}],
                       {'bundle_C': ['X1'], 'bundle_A': [], 'bundle_B': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'C': [{'seq': 1, 'verdict': '撤销', 'reason': '只是语气',
                               'quote_check': '—', 'src_check': '—'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'C={d / "rev_C.json"}', '-o', d)
    j = json.loads((d / '_final_issues_reviewed.json').read_text())
    it = j['issues'][0]
    # 关系类条目被判撤销 → 降级留档（tier=单源·复核降级），原文保留在正文
    assert it['tier'] == '单源·复核降级', it['tier']
    assert it.get('relation_overridden') is True, it
    assert it.get('display') == 'main', it


@case('回填：段号类问题 → archive（不作问题）')
def _():
    d = _apply_fixture('apply_num',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 7, 'level': 'C',
                         'source': 'translation', 'type': '格式规范',
                         'description': '段落编号不连续：【0005】之后直接跳到【0007】',
                         'src_text': '', 'trans_text': '', 'discovered_by': ['A1'],
                         'route_class': 'main'}],
                       {'bundle_C': ['X1'], 'bundle_A': [], 'bundle_B': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'C': [{'seq': 1, 'verdict': '维持', 'reason': 'x'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'C={d / "rev_C.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['display'] == 'archive', it


@case('回填：缺包 + --require-all-reviews → 退出码 2')
def _():
    d = _apply_fixture('apply_missing',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 5, 'level': 'B',
                         'source': 'translation', 'type': '错译', 'description': 'x',
                         'src_text': '', 'trans_text': '', 'discovered_by': ['S'],
                         'route_class': 'main'}],
                       {'bundle_B': ['X1'], 'bundle_A': [], 'bundle_C': [],
                        'bundle_original': [], 'bundle_claims': []}, {})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--require-all-reviews', '-o', d, expect=2)


# ── 5 报告数据 ────────────────────────────────────────────
@case('报告：claim_no 在 paragraph=null 时仍能取到')
def _():
    d = TMP / 'build_claim'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / 'src.txt').write_text('【0001】\n原文。\n', encoding='utf-8')
    (d / 'tr.txt').write_text('[0001]\n译文。\n', encoding='utf-8')
    issues = {'agent_role': 'A1', 'scope': 'claims', 'issues': [
        {'paragraph': None, 'claim_no': 5, 'level': 'C', 'source': 'translation',
         'type': '中文语体', 'description': 'a', 'src_text': '', 'trans_text': ''},
        {'paragraph': None, 'claim_no': 7, 'level': 'C', 'source': 'translation',
         'type': '中文语体', 'description': 'b', 'src_text': '', 'trans_text': ''}]}
    (d / 'cl.json').write_text(json.dumps(issues, ensure_ascii=False))
    run('build_review_data.py', '--case-no', 'T', '--src', d / 'src.txt', '--trans', d / 'tr.txt',
        '--claim-issues', d / 'cl.json', '-o', d / 'data.json')
    data = json.loads((d / 'data.json').read_text())
    claims = [s for s in data['sections'] if s['id'] == 'claim'][0]['claims']
    nos = sorted(c['claim_no'] for c in claims)
    assert nos == [5, 7], nos


@case('报告：archive/hidden 不进正文，统计口径一致')
def _():
    d = TMP / 'build_filter'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / 'src.txt').write_text('【0001】\n原文一。\n\n【0002】\n原文二。\n', encoding='utf-8')
    (d / 'tr.txt').write_text('[0001]\n译文一。\n\n[0002]\n译文二。\n', encoding='utf-8')
    issues = {'agent_role': 'B', 'scope': 'spec', 'issues': [
        {'paragraph': 1, 'level': 'B', 'source': 'translation', 'type': '错译',
         'description': '真问题', 'src_text': '原文一', 'trans_text': '译文一'},
        {'paragraph': 2, 'level': 'C', 'source': 'translation', 'type': '错译',
         'description': '被判撤销', 'src_text': '原文二', 'trans_text': '译文二',
         'display': 'hidden'},
        {'paragraph': 2, 'level': 'C', 'source': 'translation', 'type': '错译',
         'description': '留档', 'src_text': '原文二', 'trans_text': '译文二',
         'display': 'archive'}]}
    (d / 'sp.json').write_text(json.dumps(issues, ensure_ascii=False))
    p = run('build_review_data.py', '--case-no', 'T', '--src', d / 'src.txt', '--trans', d / 'tr.txt',
            '--spec-issues', d / 'sp.json', '-o', d / 'data.json')
    data = json.loads((d / 'data.json').read_text())
    n = sum(len(x['issues']) for s in data['sections'] for x in s.get('paragraphs', []))
    assert n == 1, f'正文应为 1 条，实际 {n}'
    assert '另有 2 条留档未列入' in p.stdout, p.stdout[-300:]


# ── 6 引文校验 ────────────────────────────────────────────
@case('引文：纯代码驳回、公式放行、段号错挂驳回')
def _():
    d = TMP / 'verify'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / 'jp.txt').write_text(
        '【0001】\n　装置は、値10を含む。\n\n'
        '【0002】\n（L－L₀）／L₀×100≧2.0（％）　…（1）\n\n'
        '【0003】\nif (shiftBits >= n) {\npredUV0 >>= (shiftBits - n)\n}\n', encoding='utf-8')
    issues = {'agent_role': 'A1', 'scope': 'spec', 'issues': [
        {'paragraph': 1, 'type': '漏译', 'src_text': 'if (shiftBits >= n) {\npredUV0 >>= (shiftBits - n)\n}'},
        {'paragraph': 2, 'type': '漏译', 'src_text': '（L－L₀）／L₀×100≧2.0（％）　…（1）'},
        {'paragraph': 3, 'type': '漏译', 'src_text': '装置は、値10を含む。'}]}
    (d / 'agentA1_spec_issues.json').write_text(json.dumps(issues, ensure_ascii=False))
    # 有驳回时脚本以 2 退出（阻断下游），故此处不求 0
    run('verify_src_text.py', '-w', d, '-s', d / 'jp.txt', '--no-trans-check', expect=None)
    res = json.loads((d / '_src_verify.json').read_text())
    rej = res.get('rejected_issues') or []
    reasons = ' '.join(str(r.get('reason', '')) for r in rej)
    assert '非日文原文' in reasons, reasons[:300]
    assert '不在所引段落' in reasons, reasons[:300]
    assert not any('公式' in str(r.get('src_text', '')) for r in rej), '公式引文被误驳'


# ── 第二轮：对抗性边界 ─────────────────────────────────────
@case('R2 对齐：两侧完全无段号（纯文本行）')
def _():
    d = TMP / 'r2_nolabel'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / '原文_spec.txt').write_text(
        '\n\n'.join(f'段落{i}は、値{i * 10}を含む。' for i in range(1, 9)), encoding='utf-8')
    (d / '译文_spec.txt').write_text(
        '\n\n'.join(f'段落{i}，包含值{i * 10}。' for i in range(1, 9)), encoding='utf-8')
    p = run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
            '--scope', 'spec', '-o', d, expect=None)
    j = json.loads((d / '_para_align_spec.json').read_text())
    assert j['matched'] >= 6, f'无段号时配对仅 {j["matched"]}'
    assert 'Traceback' not in p.stdout and 'Traceback' not in p.stderr


@case('R2 对齐：译文为空文件 → 不崩，全部 src_only')
def _():
    d = make_pair('r2_empty')
    (d / '译文_spec.txt').write_text('', encoding='utf-8')
    p = run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
            '--scope', 'spec', '-o', d, expect=None)
    assert 'Traceback' not in (p.stdout + p.stderr), (p.stdout + p.stderr)[-400:]
    j = json.loads((d / '_para_align_spec.json').read_text())
    assert len(j['src_only']) + len(j['code_blocks']) == 12, j['src_only']


@case('R2 对齐：译文顺序完全颠倒 → 不乱配（matched 应很低）')
def _():
    d = make_pair('r2_reverse')
    # 段落以「单个换行 + 段号」分隔，按行首段号切分后倒序（旧写法按空行切，实际没倒过来）
    body = (d / '译文_spec.txt').read_text(encoding='utf-8')
    parts = [x for x in re.split(r'\n(?=【)', body) if x.strip()]
    assert len(parts) == 12, f'切分失败：{len(parts)}'
    (d / '译文_spec.txt').write_text('\n'.join(reversed(parts)), encoding='utf-8')
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    j = json.loads((d / '_para_align_spec.json').read_text())
    # 单调对齐下乱序不应被「全配上」，全配说明相似度判据失效
    assert j['matched'] <= 6, f'乱序仍配了 {j["matched"]} 段，疑似乱配'


@case('R2 对齐：重复段落（同文多段）→ 一对一，不重复消费')
def _():
    d = TMP / 'r2_dup'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    body = 'この処理により、精度が向上する。'
    (d / '原文_spec.txt').write_text(
        '\n\n'.join(f'【{i:04d}】\n　{body}' for i in range(1, 7)), encoding='utf-8')
    (d / '译文_spec.txt').write_text(
        '\n\n'.join(f'【{i:04d}】\n　由此，精度提高。' for i in range(1, 7)), encoding='utf-8')
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    rows = list(csv.DictReader(open(d / '_para_align_spec.csv', encoding='utf-8-sig')))
    tr = [r['trans_no'] for r in rows if r['trans_no']]
    assert len(tr) == len(set(tr)), f'同一译段被重复配对：{tr}'


@case('R2 送审批：align json 缺 pairs 字段 → 不崩')
def _():
    d = make_pair('r2_badalign')
    (d / 'broken.json').write_text('{"scope":"spec"}', encoding='utf-8')
    p = run('_legacy/split_sentence_batches.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
            '--scope', 'spec', '--align', d / 'broken.json', '-o', d, expect=None)
    assert 'Traceback' not in (p.stdout + p.stderr), (p.stdout + p.stderr)[-300:]


@case('R2 送审批：batch-size 大于总数 → 单批')
def _():
    d = make_pair('r2_bigbatch')
    run('_legacy/split_sentence_batches.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '--batch-size', 999, '-o', d)
    assert len(list((d / '_sent_batches').glob('*.md'))) == 1


@case('R2 回收：两批出现同 id → 不互相覆盖')
def _():
    d = _verdict_fixture('r2_dup_id')
    for b in (1, 2):
        f = d / '_sent_verdicts' / f'spec_b{b:02d}.json'
        doc = json.loads(f.read_text())
        for v in doc['verdicts']:
            v['id'] = 'SAME-01'
        doc['verdicts'] = [doc['verdicts'][0]]
        f.write_text(json.dumps(doc, ensure_ascii=False))
    p = run('_legacy/merge_sentence_verdicts.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
            '--scope', 'spec', '--index', d / '_sent_batch_index.json',
            '--verdicts', d / '_sent_verdicts', '-o', d, expect=None)
    assert 'Traceback' not in (p.stdout + p.stderr)
    cov = json.loads((d / '_sent_coverage_spec.json').read_text())
    assert cov['coverage_pct'] < 100, '异常 id 不应被算作已裁决'


@case('R2 回收：未知 verdict 值 → 不静默当一致')
def _():
    d = _verdict_fixture('r2_badverdict', verdicts={'S01-01': {'verdict': '严重偏差'}})
    run('_legacy/merge_sentence_verdicts.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '--index', d / '_sent_batch_index.json',
        '--verdicts', d / '_sent_verdicts', '-o', d, expect=None)
    rows = list(csv.DictReader(open(d / '_sentence_verdicts_spec.csv', encoding='utf-8-sig')))
    v = [r['verdict'] for r in rows if r['id'] == 'S01-01'][0]
    assert v in ('一致', '偏差', '严重', '未裁决'), f'未校验的 verdict 直接入库：{v}'


@case('R2 报告：paragraph 为字符串 "12" → 不崩')
def _():
    d = TMP / 'r2_strloc'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / 'src.txt').write_text('【0012】\n原文十二。\n', encoding='utf-8')
    (d / 'tr.txt').write_text('[0012]\n译文十二。\n', encoding='utf-8')
    (d / 'sp.json').write_text(json.dumps({'agent_role': 'B', 'scope': 'spec', 'issues': [
        {'paragraph': '12', 'level': 'C', 'source': 'translation', 'type': '中文语体',
         'description': 'x', 'src_text': '原文十二', 'trans_text': '译文十二'}]}, ensure_ascii=False))
    run('build_review_data.py', '--case-no', 'T', '--src', d / 'src.txt', '--trans', d / 'tr.txt',
        '--spec-issues', d / 'sp.json', '-o', d / 'data.json')
    data = json.loads((d / 'data.json').read_text())
    p = [x for s in data['sections'] for x in s.get('paragraphs', [])]
    assert p and p[0]['para_no'] == 12, p


@case('R2 回填：index 缺失 → 明确报错而非静默全 C')
def _():
    d = TMP / 'r2_noindex'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / 'issues.json').write_text(json.dumps({'issues': []}))
    p = run('apply_single_source_review.py', '--issues', d / 'issues.json',
            '--index', d / 'nope.json', '-o', d, expect=None)
    assert p.returncode != 0, '索引缺失竟成功退出'
    assert ('nope.json' in (p.stdout + p.stderr)) or ('不存在' in (p.stdout + p.stderr)), (p.stdout + p.stderr)[-200:]


@case('R3 对齐：译文合并短段 → 记为 merged，不当漏译')
def _():
    d = TMP / 'r3_merge_short'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    jp = [f'【{i:04d}】\n　段落{i}は、値{i * 10}及びZn-Al-Mg成分を含む。topic{i}の説明である。'
          for i in range(1, 13)]
    cn = [f'【{i:04d}】\n　段落{i}，包含值{i * 10}及Zn-Al-Mg成分。topic{i}的说明。'
          for i in range(1, 13)]
    cn[4] = cn[4] + '\n' + re.sub(r'^【\d+】\n', '', cn[5])
    cn.pop(5)  # 第 6 段并入第 5 段
    (d / '原文_spec.txt').write_text('\n'.join(jp), encoding='utf-8')
    (d / '译文_spec.txt').write_text('\n'.join(cn), encoding='utf-8')
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    j = json.loads((d / '_para_align_spec.json').read_text())
    assert not j['src_only'], f'合并段被当成漏译候选：{j["src_only"]}'
    assert j['merged'] and j['merged'][0]['src_no'] == 6, j['merged']


@case('R4 解析：段号与正文同行 → 正文不被丢弃')
def _():
    d = TMP / 'r4_inline'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    jp = '\n'.join(f'【{i:04d}】\n　段落{i}は、値{i * 10}を含む。' for i in range(1, 9))
    cn = '\n'.join(f'【{i:04d}】段落{i}，包含值{i * 10}。' for i in range(1, 9))
    (d / '原文_spec.txt').write_text(jp, encoding='utf-8')
    (d / '译文_spec.txt').write_text(cn, encoding='utf-8')
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    run('_legacy/split_sentence_batches.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '--align', d / '_para_align_spec.json', '--batch-size', 100, '-o', d)
    txt = (d / '_sent_batches' / 'spec_b01.md').read_text(encoding='utf-8')
    assert txt.count('## S') == 8, f'应生成 8 对，实际 {txt.count("## S")}'
    assert '包含值10' in txt, '译文正文被丢弃（同行段号未被剥离）'


@case('R4 对齐：任一侧正文为空 → 标 empty_side，不静默配对')
def _():
    d = TMP / 'r4_empty_side'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / '原文_spec.txt').write_text(
        '\n'.join(f'【{i:04d}】\n　段落{i}は、値{i * 10}を含む。' for i in range(1, 7)), encoding='utf-8')
    (d / '译文_spec.txt').write_text(
        '\n\n'.join(['【0001】', '', '【0002】段落2，包含值20。']), encoding='utf-8')
    p = run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
            '--scope', 'spec', '-o', d, expect=None)
    j = json.loads((d / '_para_align_spec.json').read_text())
    kinds = {x['kind'] for x in j['pairs']}
    assert 'empty_side' in kinds or j['matched'] < 6, f'空段被静默配对：matched={j["matched"]}'


# ── 7 段对逐对（v4.1.0 A1 新流程）────────────────────────────
def _pair_setup(name, **kw):
    """造数据 → 对齐 → 切批；返回 (目录, 批索引)。"""
    d = make_pair(name, **kw)
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    run('split_pair_batches.py', '--align', d / '_para_align_spec.json',
        '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '--batch-size', 3, '--max-chars', 100000, '-o', d)
    return d, json.loads((d / '_pair_batch_index_spec.json').read_text())


def _write_verdicts(d, index, skip=(), extra_issue=None):
    vdir = d / '_pair_verdicts'
    if vdir.exists():
        shutil.rmtree(vdir)
    vdir.mkdir()
    for bname, ids in index['batches'].items():
        rows = []
        for pid in ids:
            if pid in skip:
                continue
            meta = next(x for x in index['pairs'] if x['id'] == pid)
            item = {'id': pid, 'kind': meta['kind'], 'verdict': '没问题', 'dims': '①②③④⑤ 全过'}
            if meta['kind'] != 'matched':
                item = {'id': pid, 'kind': meta['kind'], 'verdict': '没问题', 'reason': '测试：并入邻段'}
            if extra_issue and pid == extra_issue[0]:
                item = {'id': pid, 'kind': meta['kind'], 'verdict': '有问题',
                        'issues': [extra_issue[1]]}
            rows.append(item)
        (vdir / f'{bname}.json').write_text(
            json.dumps({'batch': bname, 'pairs': rows}, ensure_ascii=False), encoding='utf-8')
    return vdir


@case('段对：切批覆盖全部 pair，批次含原文与译文')
def _():
    d, index = _pair_setup('pair_split')
    assert index['total_pairs'] == 12, index['total_pairs']
    ids = [i for b in index['batches'].values() for i in b]
    assert len(ids) == 12 and len(set(ids)) == 12, ids
    md = (d / '_pair_batches' / 'spec_p01.md').read_text()
    assert '**原文**' in md and '**译文**' in md, '批次缺段对正文'


@case('段对：缺判 → --require-full 退出码 2')
def _():
    d, index = _pair_setup('pair_missing')
    first = index['batches']['spec_p01'][0]
    _write_verdicts(d, index, skip={first})
    p = run('merge_pair_verdicts.py', '--index', d / '_pair_batch_index_spec.json',
            '--verdicts', d / '_pair_verdicts', '--src', d / '原文_spec.txt',
            '--trans', d / '译文_spec.txt', '--scope', 'spec',
            '--require-full', '-o', d, expect=None)
    assert p.returncode == 2, p.returncode
    cov = json.loads((d / '_pair_coverage_spec.json').read_text())
    assert cov['missing_count'] == 1 and cov['missing'][0] == first, cov


@case('段对：全判 → coverage.total 填原文段数而非 pair 数')
def _():
    d, index = _pair_setup('pair_full')
    _write_verdicts(d, index)
    run('merge_pair_verdicts.py', '--index', d / '_pair_batch_index_spec.json',
        '--verdicts', d / '_pair_verdicts', '--src', d / '原文_spec.txt',
        '--trans', d / '译文_spec.txt', '--scope', 'spec', '--require-full', '-o', d)
    j = json.loads((d / 'agentA1_spec_issues.json').read_text())
    assert j['coverage']['total'] == 12, j['coverage']['total']
    assert j['coverage']['checked'] == '1-12', j['coverage']['checked']
    assert j['coverage']['pair_review']['reviewed'] == 12, j['coverage']['pair_review']
    assert not j['coverage']['sentence_review']['pending_total'], j['coverage']


@case('段对：引文不在所属段 → 剔除并记 unverified')
def _():
    d, index = _pair_setup('pair_bad_quote')
    target = next(x['id'] for x in index['pairs'] if x['kind'] == 'matched')
    _write_verdicts(d, index, extra_issue=(target, {
        'type': '漏译', 'src_text': '这句话原文里并不存在', 'trans_text': '',
        'reason': '测试用伪引文', 'suggest': '-'}))
    run('merge_pair_verdicts.py', '--index', d / '_pair_batch_index_spec.json',
        '--verdicts', d / '_pair_verdicts', '--src', d / '原文_spec.txt',
        '--trans', d / '译文_spec.txt', '--scope', 'spec', '-o', d)
    j = json.loads((d / 'agentA1_spec_issues.json').read_text())
    assert not j['issues'], j['issues']
    assert j['unverified'], '伪引文未被剔除'


@case('段对：src_only 段可判漏译且能落地')
def _():
    d, index = _pair_setup('pair_srconly', drop=(5,))
    so = next(x for x in index['pairs'] if x['kind'] == 'src_only')
    _write_verdicts(d, index, extra_issue=(so['id'], {
        'type': '漏译', 'src_text': '段落5は、値50及びZn-Al-Mg成分を含む',
        'trans_text': '', 'reason': '整段漏译', 'suggest': '补译'}))
    run('merge_pair_verdicts.py', '--index', d / '_pair_batch_index_spec.json',
        '--verdicts', d / '_pair_verdicts', '--src', d / '原文_spec.txt',
        '--trans', d / '译文_spec.txt', '--scope', 'spec', '-o', d)
    j = json.loads((d / 'agentA1_spec_issues.json').read_text())
    assert len(j['issues']) == 1, j['issues']
    assert j['issues'][0]['type'] == '漏译' and j['issues'][0]['paragraph'] == 5, j['issues'][0]


@case('对齐：小标题并入下一段（改写稿）→ 记 merged，不冤判漏译')
def _():
    d = TMP / 'align_merge_next'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / '原文_spec.txt').write_text(
        '【0001】本発明は、装置に関する。\n'
        '【0002】＜実施形態＞ 図１は、装置の構成を示す図である。\n'
        '【0003】装置は、基板10を備える。\n', encoding='utf-8')
    (d / '译文_spec.txt').write_text(
        '【0001】本发明涉及一种装置。\n'
        '【0002】<实施方式> 图1是表示装置的构成的图。装置包括基板10。\n', encoding='utf-8')
    run('align_paragraphs.py', '--src', d / '原文_spec.txt', '--trans', d / '译文_spec.txt',
        '--scope', 'spec', '-o', d)
    j = json.loads((d / '_para_align_spec.json').read_text())
    assert not j['src_only'], f'原文段内容在中2里却被判漏译候选：{j["src_only"]}'
    assert any(p['kind'] == 'merged' for p in j['pairs']), j['pairs']


@case('段对：非 1:1 对带邻域证据（供判断并入/移位）')
def _():
    d, index = _pair_setup('pair_neighbor', drop=(4,))
    so = next(x for x in index['pairs'] if x['kind'] == 'src_only')
    md = (d / '_pair_batches' / f"{so['batch']}.md").read_text()
    i = md.index(f"## {so['id']}")
    block = md[i:i + 2000]
    assert '上一对译文' in block or '下一对译文' in block, '非 1:1 段对缺邻域证据'


@case('解析：CRLF / BOM / 乱序 / 摘录起号 / 同行两段 均不丢段不丢号')
def _():
    sys.path.insert(0, str(HERE))
    import para_mark as pm
    cases = {
        'CRLF': ('【0001】A\n【0002】B\r\n', [1, 2]),
        'BOM': ('\ufeff【0001】A\n【0002】B', [1, 2]),
        '乱序': ('【0003】C\n【0001】A\n【0002】B', [3, 1, 2]),
        '摘录起号5x': ('【0050】X\n【0051】Y', [50, 51]),
        '同行两段': ('【0001】甲。【0002】乙。', [1, 2]),
    }
    for name, (txt, want) in cases.items():
        r = pm.parse(txt, autonumber=True)
        got = [no for no, _ in r.units]
        assert got == want, f'{name}: 段号 {got} != {want}（0 段即静默失败）'
        # 正文不得残留段号标记（否则段号数字会混进锚点，压低低置信召回）
        for _no, body in r.bodies:
            assert not body.startswith('【'), f'{name}: 正文残留标记 {body[:12]}'


@case('驳回审计：三要素齐备判定 + 未完成者回流待确认（不删除条目）')
def _():
    sys.path.insert(0, str(HERE))
    import audit_rejections as A
    merged = {
        "issues": [],
        "rejected": [
            {"reason": "引文虚构：src_text 相似度 4.3%（权2「前記制御電極」）", "paragraph": 2},
            {"reason": "无明确依据"},
        ],
    }
    recs = A.collect(merged)
    assert len(recs) == 2, f'应收集 2 条，实际 {len(recs)}'
    ok = [r for r in recs if r["complete"]]
    bad = [r for r in recs if not r["complete"]]
    assert len(ok) == 1, f'应 1 条齐备，实际 {len(ok)}'
    assert bad and "位置" in bad[0]["missing"] and "依据" in bad[0]["missing"], \
        f'未完成判定错：{bad[0]["missing"]}'
    # 齐备那条的要素应能取出
    assert ok[0]["loc"] and ok[0]["kind"] and ok[0]["evidence"], ok[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('-v', '--verbose', action='store_true')
    ap.parse_args()
    TMP.mkdir(parents=True, exist_ok=True)
    print(f'自测目录：{TMP}\n' + '=' * 56)
    # v4.2.6：用例被整段删掉或装饰器未生效时，旧版会打印「通过 0 / 失败 0」并 exit 0。
    _total = len(PASS) + len(FAIL)
    if _total < 37:
        print(f'[FAIL] 用例数 {_total} < 37：用例被删除或未注册', file=__import__('sys').stderr)
        sys.exit(1)   # v4.2.7：入口是 main() 而非 sys.exit(main())，return 1 会被丢弃 → rc=0
    print(f'\n通过 {len(PASS)} / 失败 {len(FAIL)}')
    if FAIL:
        print('\n失败详情：')
        for n, e in FAIL:
            print(f'  · {n}\n    {e[:500]}')
        sys.exit(1)


if __name__ == '__main__':
    main()

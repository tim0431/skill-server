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
import tempfile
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


@case('回填：关系类「撤销」+原文不支持 → 整条不报（同档/忠实误报）')
def _():
    d = _apply_fixture('apply_rel_ok',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 5, 'level': 'B',
                         'source': 'translation', 'type': '限定强度', 'description': 'がよい→可以为 判弱化',
                         'src_text': '', 'trans_text': '', 'discovered_by': ['A1-pair'], 'route_class': 'main'}],
                       {'bundle_C': ['X1'], 'bundle_A': [], 'bundle_B': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'C': [{'seq': 1, 'verdict': '撤销', 'reason': '原文がよい为软性推荐，可以为同档，未改限定关系',
                               'quote_check': '是', 'src_check': '不支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'C={d / "rev_C.json"}', '-o', d)
    j = json.loads((d / '_final_issues_reviewed.json').read_text())
    it = j['issues'][0]
    # 复核给出原文依据（src_check 不支持）→ 整条不报，进「建议不改」留档，不再降 C 混在正文
    assert it['tier'] == '单源·建议不改', it['tier']
    assert it.get('relation_overridden') is not True, it
    assert it.get('display') == 'archive', it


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


@case('回填：兜底A·同档情态互换（标错译+复核维持也核销）')
def _():
    d = _apply_fixture('apply_ff_a',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 78, 'level': 'B',
                         'source': 'translation', 'type': '错译',
                         'description': '原文「S含有量は、0．0005％以上がよい」现译为「S含量可以为0.0005%以上」，应为「S含量宜为0.0005%以上」',
                         'suggestion': '将「S含量可以为0.0005%以上」改为「S含量宜为0.0005%以上」',
                         'src_text': 'S含有量は、0．0005％以上がよい。',
                         'trans_text': 'S含量可以为0.0005%以上。',
                         'discovered_by': ['C-audit'], 'route_class': 'main'}],
                       {'bundle_C': ['X1'], 'bundle_A': [], 'bundle_B': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'C': [{'seq': 1, 'verdict': '维持', 'reason': '推荐被弱化为许可',
                               'quote_check': '是', 'src_check': '支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'C={d / "rev_C.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['tier'] == '单源·建议不改', it['tier']
    assert it.get('display') == 'archive', it
    assert '确定性核销' in str(it.get('review_verdict')), it


@case('回填：兜底B·拆原文并列（句子不成立+维持也核销）')
def _():
    d = _apply_fixture('apply_ff_b',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 16, 'level': 'B',
                         'source': 'translation', 'type': '句子不成立',
                         'description': '主谓搭配不成立',
                         'suggestion': '将「作为合金成分和化合物成分而含有氧化物」改为「含有合金成分及作为化合物成分的氧化物」',
                         'src_text': '合金成分及び化合物成分として酸化物を含む',
                         'trans_text': '作为合金成分和化合物成分而含有氧化物。',
                         'discovered_by': ['M'], 'route_class': 'mono_hint',
                         'b_review': {'verdict': '成立'}}],
                       {'bundle_B': ['X1'], 'bundle_A': [], 'bundle_C': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'B': [{'seq': 1, 'verdict': '维持', 'reason': '主谓不成立',
                               'quote_check': '是', 'src_check': '支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'B={d / "rev_B.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['tier'] == '单源·建议不改', it['tier']
    assert it.get('display') == 'archive', it


@case('回填：兜底C·清晰化括号重排（修饰关系错误+维持也核销）')
def _():
    d = _apply_fixture('apply_ff_c',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 16, 'level': 'B',
                         'source': 'translation', 'type': '修饰关系错误',
                         'description': '连续名词易误读',
                         'suggestion': '将「合金成分等焊剂的一部分」改为「焊剂的一部分（合金成分等）」',
                         'src_text': '合金成分等のフラックスの一部',
                         'trans_text': '合金成分等焊剂的一部分',
                         'discovered_by': ['G'], 'route_class': 'main'}],
                       {'bundle_C': ['X1'], 'bundle_A': [], 'bundle_B': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'C': [{'seq': 1, 'verdict': '维持', 'reason': '修饰关系不清',
                               'quote_check': '是', 'src_check': '支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'C={d / "rev_C.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['tier'] == '单源·建议不改', it['tier']
    assert it.get('display') == 'archive', it


@case('回填：兜底不误杀·情态辖域真错（多路维持仍报）')
def _():
    d = _apply_fixture('apply_ff_keep1',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 10, 'level': 'B',
                         'source': 'translation', 'type': '错译',
                         'description': '「含み」必须含有，情态不得前置统摄两项',
                         'suggestion': '将「可以含有0.050%~5.000%的C、且含有20.0%以下的Cr」改为「含有0.050%~5.000%的C、且可以含有20.0%以下的Cr」',
                         'src_text': 'Cを0．050％～5．000％含み、Crを20．0％以下含んでもよい。',
                         'trans_text': '可以含有0.050%~5.000%的C、且含有20.0%以下的Cr。',
                         'discovered_by': ['A2', 'P'], 'route_class': 'main'}],
                       {'bundle_C': ['X1'], 'bundle_A': [], 'bundle_B': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'C': [{'seq': 1, 'verdict': '维持', 'reason': '辖域改变',
                               'quote_check': '是', 'src_check': '支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'C={d / "rev_C.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['tier'] == '建议改', it['tier']
    assert it.get('display') != 'archive', it
    assert not it.get('deterministic_suppressed'), it


@case('回填：兜底不误杀·漏译增补真错（单源维持仍报）')
def _():
    d = _apply_fixture('apply_ff_keep2',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 111, 'level': 'B',
                         'source': 'translation', 'type': '漏译',
                         'description': '原文「ことがある」漏译「有时会」',
                         'suggestion': '将「含有氧化物」改为「有时会含有氧化物」',
                         'src_text': '酸化物を含むことがある。',
                         'trans_text': '含有氧化物。',
                         'discovered_by': ['G'], 'route_class': 'main'}],
                       {'bundle_C': ['X1'], 'bundle_A': [], 'bundle_B': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'C': [{'seq': 1, 'verdict': '维持', 'reason': '漏译',
                               'quote_check': '是', 'src_check': '支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'C={d / "rev_C.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['tier'] == '单源·复核维持', it['tier']
    assert it.get('display') == 'main', it
    assert not it.get('deterministic_suppressed'), it


@case('回填：兜底不误杀·跨档强制→许可（必须不核销）')
def _():
    d = _apply_fixture('apply_ff_keep3',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 5, 'level': 'B',
                         'source': 'translation', 'type': '限定强度偏差',
                         'description': '原文软性推荐被译成强制',
                         'suggestion': '将「必须含有C」改为「可以含有C」',
                         'src_text': 'Cを含むことが好ましい。',
                         'trans_text': '必须含有C。',
                         'discovered_by': ['A1-pair'], 'route_class': 'main'}],
                       {'bundle_C': ['X1'], 'bundle_A': [], 'bundle_B': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'C': [{'seq': 1, 'verdict': '维持', 'reason': '跨档',
                               'quote_check': '是', 'src_check': '支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'C={d / "rev_C.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['tier'] == '单源·复核维持', it['tier']
    assert not it.get('deterministic_suppressed'), it


@case('回填：兜底不误杀·补为修语病（优选→优选为不核销）')
def _():
    d = _apply_fixture('apply_ff_keep4',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 61, 'level': 'B',
                         'source': 'translation', 'type': '结构',
                         'description': '主宾搭配不当，缺「为」',
                         'suggestion': '将「所使用的碳材料优选具有较多边缘位点的材料」改为「所使用的碳材料优选为具有较多边缘位点的材料」',
                         'src_text': '用いる炭素材料はエッジサイトを多く有する材料が好ましい',
                         'trans_text': '所使用的碳材料优选具有较多边缘位点的材料。',
                         'discovered_by': ['M'], 'route_class': 'mono_hint',
                         'b_review': {'verdict': '成立'}}],
                       {'bundle_B': ['X1'], 'bundle_A': [], 'bundle_C': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'B': [{'seq': 1, 'verdict': '维持', 'reason': '客观语病',
                               'quote_check': '是', 'src_check': '支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'B={d / "rev_B.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['tier'] == '单源·复核维持', it['tier']
    assert it.get('display') == 'main', it
    assert not it.get('deterministic_suppressed'), it


@case('回填：原文类客观错误不被兜底核销（术语混用仍原文待确认）')
def _():
    d = _apply_fixture('apply_og_keep1',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 56, 'level': 'B',
                         'source': 'original', 'type': '术语',
                         'description': '原文「ナノ分子分散液」疑有误，依据：同篇【0045】作「ナノ粒子分散液」，同一概念用词不一致，宜统一。',
                         'suggestion': '译文照译；向客户确认原文用词',
                         'src_text': 'ナノ分子分散液', 'trans_text': '纳米分子分散液',
                         'discovered_by': ['A2'], 'route_class': 'main',
                         'b_review': {'verdict': '成立'}}],
                       {'bundle_original': ['X1'], 'bundle_A': [], 'bundle_B': [], 'bundle_C': [],
                        'bundle_claims': []},
                       {'original': [{'seq': 1, 'verdict': '维持', 'reason': '术语混用',
                                      'quote_check': '是', 'src_check': '支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'original={d / "rev_original.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['tier'] == '原文待确认', it['tier']
    assert not it.get('deterministic_suppressed'), it


@case('回填：原文类数值矛盾仍原文待确认（No.35/No.36）')
def _():
    d = _apply_fixture('apply_og_keep2',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 124, 'level': 'B',
                         'source': 'original', 'type': '数字不一致',
                         'description': '原文「No．1～No．35のフラックス」疑有误，依据：【0124】【0135】均称No.1~No.35，【0141】却出现No．36，编号上限矛盾。',
                         'suggestion': '译文照译；向客户确认编号上限',
                         'src_text': 'No．1～No．35のフラックス', 'trans_text': 'No.1~No.35的焊剂',
                         'discovered_by': ['M'], 'route_class': 'mono_hint',
                         'b_review': {'verdict': '成立'}}],
                       {'bundle_original': ['X1'], 'bundle_A': [], 'bundle_B': [], 'bundle_C': [],
                        'bundle_claims': []},
                       {'original': [{'seq': 1, 'verdict': '维持', 'reason': '编号矛盾',
                                      'quote_check': '是', 'src_check': '支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'original={d / "rev_original.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['tier'] == '原文待确认', it['tier']
    assert not it.get('deterministic_suppressed'), it


@case('回填：兜底C2·例示清晰化重排（病句+、即也核销）')
def _():
    d = _apply_fixture('apply_ff_c2',
                       [{'id': 'X1', 'issue_id': 'X1', 'scope': 'spec', 'paragraph': 16, 'level': 'B',
                         'source': 'translation', 'type': '病句',
                         'description': '连续名词易误读',
                         'suggestion': '将「合金成分等焊剂的一部分」改为「焊剂的一部分、即合金成分等」',
                         'src_text': '合金成分等のフラックスの一部',
                         'trans_text': '合金成分等焊剂的一部分',
                         'discovered_by': ['G'], 'route_class': 'main'}],
                       {'bundle_C': ['X1'], 'bundle_A': [], 'bundle_B': [],
                        'bundle_original': [], 'bundle_claims': []},
                       {'C': [{'seq': 1, 'verdict': '维持', 'reason': '读着不顺',
                               'quote_check': '是', 'src_check': '支持'}]})
    run('apply_single_source_review.py', '--issues', d / 'issues.json', '--index', d / 'index.json',
        '--review', f'C={d / "rev_C.json"}', '-o', d)
    it = json.loads((d / '_final_issues_reviewed.json').read_text())['issues'][0]
    assert it['tier'] == '单源·建议不改', it['tier']
    assert it.get('display') == 'archive', it
    assert it.get('deterministic_suppressed') == '清晰化重排', it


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
    shown = [i for s in data['sections'] for x in s.get('paragraphs', []) for i in x['issues']]
    live = [i for i in shown if i.get('bucket_title') != '已被否定']
    rej = [i for i in shown if i.get('bucket_title') == '已被否定']
    assert len(live) == 1, f'正文应为 1 条，实际 {len(live)}'
    # 缺 _ranking.json 时 archive 也归「已被否定」栏，hidden 才出列
    assert len(rej) == 1 and rej[0]['text'] == '留档', rej
    assert json.loads(p.stdout.strip().splitlines()[-1])['hidden'] == 1, p.stdout[-300:]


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



@case('文档健康：check_skill_doc --strict 零报错零警告')
def _():
    run('check_skill_doc.py', '--strict')


@case('核销自动探测：无 -s 时自动探测原文段数')
def _():
    d = TMP / 'cov_autodetect'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / '原文_spec.txt').write_text(
        '【0001】第一段正文内容足够长超过二十个字以参与核销校验。\n'
        '【0002】第二段正文内容足够长超过二十个字以参与核销校验。\n', encoding='utf-8')
    (d / 'agentA1_spec_issues.json').write_text(json.dumps({
        'agent_role': 'A1', 'scope': 'spec',
        'coverage': {'total': 2, 'checked': '1',
                     'items_executed': ['漏译', '术语', '所述', '结构', '编号', '附图标记', '格式', '原文'], 'skipped': []},
        'issues': []}, ensure_ascii=False), encoding='utf-8')
    p = run('verify_coverage.py', '-w', d, expect=None)
    assert p.returncode > 0, '缺第2段应非零退出'
    cv = json.loads((d / '_coverage_verify.json').read_text(encoding='utf-8'))
    assert any(v['violation'] == 'paragraphs_unchecked' for v in cv['violations']), cv


@case('诊断 gaps：正确读取 summary.sentence_check 与 det_check')
def _():
    d = TMP / 'diag_gaps_st'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / '_coverage_verify.json').write_text(json.dumps({
        'summary': {'sentence_check': {'unreviewed_pairs': 5}, 'det_check': {'undisposed': 2}},
        'violations': []}, ensure_ascii=False), encoding='utf-8')
    p = run('diagnose.py', 'gaps', '-w', d)
    o = json.loads(p.stdout.strip())
    assert o['sentence_unreviewed'] == 5 and o['det_undisposed'] == 2, o


@case('--no-dedup：同位置同类型重复条目不折叠')
def _():
    d = TMP / 'nodedup_st'
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / '_final_issues_all.json').write_text(json.dumps({'issues': [
        {'id': 'I1', 'scope': 'spec', 'paragraph': 1, 'level': 'A', 'source': 'translation',
         'type': '错译', 'description': '同错译描述一', 'src_text': '原文甲', 'trans_text': '译文甲', 'discovered_by': ['A1']},
        {'id': 'I2', 'scope': 'spec', 'paragraph': 1, 'level': 'A', 'source': 'translation',
         'type': '错译', 'description': '同错译描述一', 'src_text': '原文甲', 'trans_text': '译文甲', 'discovered_by': ['A2']},
    ]}, ensure_ascii=False), encoding='utf-8')
    (d / '_verify_index.json').write_text('{}', encoding='utf-8')
    run('apply_single_source_review.py', '--issues', d / '_final_issues_all.json',
        '--index', d / '_verify_index.json', '--no-dedup', '-o', d)
    rev = json.loads((d / '_final_issues_reviewed.json').read_text(encoding='utf-8'))['issues']
    assert len(rev) == 2 and all(not i.get('dup_of') for i in rev), rev


@case('术语对齐：栏目固定标题和权项引用不与同形正文术语混比')
def _():
    import align_terminology as at
    p = make_pair('term_fixed_context', n=4)
    source = ['同一の符号を付す。', '符号を表示する。',
              '説明文の内容を記載する。\n【符号の説明】', '説明文を次のように記載する。']
    trans = ['赋予相同的标号。', '显示代号。', '记载说明文的内容。\n附图标记说明', '如下记载说明文。']
    (p / '原文_spec.txt').write_text('\n'.join(f'【{n:04d}】{b}' for n, b in enumerate(source, 1)), encoding='utf-8')
    (p / '译文_spec.txt').write_text('\n'.join(f'【{n:04d}】{b}' for n, b in enumerate(trans, 1)), encoding='utf-8')
    (p / '原文_claims.txt').write_text('【請求項1】\n装置を備える。\n【請求項2】\n請求項１に記載の装置。\n', encoding='utf-8')
    (p / '译文_claims.txt').write_text('1、具备装置。\n2、如权利要求1所述的装置。\n', encoding='utf-8')
    (p / 'candidates.csv').write_text('original\n符号\n記載\n', encoding='utf-8')
    seen = []
    def chat(_, prompt):
        req = prompt.split('【术语及出现次数】\n')[1].splitlines()
        req = {line.split('\t')[0] for line in req if '\t' in line}
        seen.append((req, prompt))
        # 刻意给出原文该段里没有独立出现的「符号」词条，脚本也不能采纳。
        return json.dumps({'符号': ['标号' if '标号' in prompt else '代号' if '代号' in prompt else '标记'],
                           '記載': ['所述' if '权利要求1所述' in prompt else '记载']}, ensure_ascii=False)
    at.build(p, chat=chat, workers=1, log=lambda _: None)
    spec = json.loads((p / '_term_variants_spec.json').read_text())['issues']
    claims = json.loads((p / '_term_variants_claims.json').read_text())['issues']
    assert not claims, claims
    assert not any(i.get('paragraph') == 3 for i in spec), spec
    assert any(i.get('paragraph') in (1, 2) and '符号' in i['description'] for i in spec), spec
    assert not any('符号' in req and '附图标记说明' in prompt for req, prompt in seen), seen
    assert not any('記載' in req and '权利要求1所述' in prompt for req, prompt in seen), seen
    assert at.verify(p / 'internal_terminology.md') is None


@case('固定套语兜底：只去虚假改法，不掩盖错引编号和正文真实差异')
def _():
    import align_terminology as at
    check = at.fixed_phrase_preserves_translation
    assert check('【符号の説明】', '附图标记说明', '「标记」统一为「标号」')
    assert not check('同一の符号', '相同的标记', '「标记」统一为「标号」')
    assert not check('【符号の説明】', '装置说明', '「装置说明」改为「附图标记说明」')
    assert check('請求項１に記載の装置。', '如权利要求1所述的装置', '「所述」统一为「记作」')
    assert not check('請求項２に記載の装置。', '如权利要求1所述的装置', '「所述」统一为「记作」')
    assert not check('請求項１又は２に記載の装置。', '如权利要求1所述的装置', '「所述」统一为「记作」')
    src = '請求項１〜３のいずれか一項に記載の装置。説明を記載する。'
    offset = src.rindex('記載')
    assert at._src_matches(src, '記載', ()) == [(offset, offset + 2)]


@case('编号防串栏：同权项两条相近问题按 issue_id 精确分栏（含 B2 关联）')
def _():
    p = TMP / 'issue_id_bucket'
    p.mkdir(parents=True, exist_ok=True)
    (p / '原文_claims.txt').write_text('【請求項１】部材Ａと部材Ｂとを備える装置。\n', encoding='utf-8')
    (p / '译文_claims.txt').write_text('1. 一种具备部件A和部件B的装置。\n', encoding='utf-8')
    same_desc = '术语不一致：同一技术部件在权利要求与说明书中译法存在差异，建议按全文主流译法统一以确保保护范围一致，请核对原文并修正该处表述。'
    issues_data = {'issues': [
        {'id': 'CL001', 'scope': 'claims', 'claim_no': 1, 'location': 1, 'source': 'translation',
         'type': '术语不一致', 'level': 'B', 'description': same_desc + '（A）',
         'src_text': '部材Ａ', 'trans_text': '部件A', 'suggestion': '将「部件A」改为「构件A」',
         'discovered_by': ['A1', 'T'], 'review_verdict': '维持', 'display': 'show'},
        {'id': 'CL002', 'scope': 'claims', 'claim_no': 1, 'location': 1, 'source': 'translation',
         'type': '术语不一致', 'level': 'B', 'description': same_desc + '（B）',
         'src_text': '部材Ｂ', 'trans_text': '部件B', 'suggestion': '将「部件B」改为「构件B」',
         'discovered_by': ['A1'], 'review_verdict': '撤销', 'display': 'archive'},
    ]}
    (p / '_final_issues_reviewed.json').write_text(json.dumps(issues_data, ensure_ascii=False), encoding='utf-8')
    b2_data = {'passed': [
        {'issue_id': 'CL001', 'scope': 'claims', 'location': 1, 'verdict': 'source_original'},
        {'issue_id': 'CL002', 'scope': 'claims', 'location': 1, 'verdict': 'translation_confirmed'},
    ]}
    (p / '_b2_verified.json').write_text(json.dumps(b2_data, ensure_ascii=False), encoding='utf-8')
    r1 = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / 'rank_issues.py'),
                         '--issues', str(p / '_final_issues_reviewed.json'),
                         '--src-claims', str(p / '原文_claims.txt'),
                         '--b2', str(p / '_b2_verified.json'), '-o', str(p)],
                        capture_output=True, text=True)
    assert r1.returncode == 0, r1.stderr
    rk = json.loads((p / '_ranking.json').read_text(encoding='utf-8'))
    by_id = {x['id']: x for x in rk['items']}
    assert by_id['CL001']['b2_ambiguous'] is False and by_id['CL002']['b2_ambiguous'] is False, by_id
    assert '已被否定' not in by_id['CL001']['bucket'] and '已被否定' in by_id['CL002']['bucket'], by_id
    (p / '_cl_only.json').write_text(json.dumps({'agent_role': 'B', 'scope': 'claims', 'issues': issues_data['issues']}, ensure_ascii=False), encoding='utf-8')
    r2 = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / 'build_review_data.py'), '--case-no', 'UT-ID',
                         '--src', str(p / '原文_claims.txt'), '--trans', str(p / '译文_claims.txt'),
                         '--claim-issues', str(p / '_cl_only.json'), '--ranking', str(p / '_ranking.json'),
                         '-o', str(p / '_review_data.json')], capture_output=True, text=True)
    assert r2.returncode == 0, r2.stderr
    rd = json.loads((p / '_review_data.json').read_text(encoding='utf-8'))
    cl_sec = next(s for s in rd['sections'] if 'claims' in s)
    cl_iss = cl_sec['claims'][0]['issues']
    bmap = {x['text'][-3:]: x['bucket'] for x in cl_iss}
    assert len(cl_iss) == 2 and bmap['（A）'] == by_id['CL001']['bucket'] and bmap['（B）'] == by_id['CL002']['bucket'], bmap


@case('打分器v2：零依赖纯Python推理 + 严格二值 + 硬护栏禁捞硬驳回与原文缺陷')
def _():
    import apply_scorer_v2 as sv2
    m = sv2.ScorerV2()
    assert len(m.trees) == 300 and 0.1 <= m.default_threshold <= 0.3
    issues = [
        # 1) 原文缺陷永不被打分器修改
        {'id': 'OR001', 'scope': 'spec', 'paragraph': 1, 'source': 'original', 'type': '原文笔误',
         'discovered_by': ['A1'], 'trans_text': '测试', 'display': 'show', 'review_verdict': '维持'},
        # 2) 硬驳回（固定套语）绝不捞回，即使给高分特征
        {'id': 'CL001', 'scope': 'claims', 'claim_no': 1, 'source': 'translation', 'type': '术语不一致',
         'discovered_by': ['A1', 'T'], 'trans_text': '如权利要求1所述', 'suggestion': '将「所述」改为「记作」',
         'b_review': '驳回', 'b_reason': '固定套语译法正确，不与正文独立用法强行统一',
         'display': 'archive', 'review_verdict': '撤销', 'tier': '不成立（复核撤销）'},
        # 3) 引文不存在绝不捞回
        {'id': 'SP001', 'scope': 'spec', 'paragraph': 2, 'source': 'translation', 'type': '错译',
         'discovered_by': ['A1', 'G'], 'trans_text': '不存在文本', 'review_quote_check': '否',
         'b_review': '驳回', 'b_reason': '引文在译文中不存在',
         'display': 'archive', 'review_verdict': '撤销', 'tier': '不成立（复核撤销）'},
        # 4) 常规正常条目（带有效改法）正常打分，且输出只能为 show/维持 或 archive/撤销
        {'id': 'SP002', 'scope': 'spec', 'paragraph': 3, 'source': 'translation', 'type': '漏译',
         'discovered_by': ['A1', 'A2'], 'src_text': '制御部', 'trans_text': '装置', 'suggestion': '将「装置」改为「控制部装置」',
         'b_review': '成立', 'review_quote_check': '是', 'review_src_check': '支持',
         'display': 'show', 'review_verdict': '维持', 'tier': '建议改'},
    ]
    st = sv2.apply_to_issues(issues, src_norm='制御部', threshold=0.175)
    assert st['eligible'] == 3, st
    assert issues[0]['display'] == 'show' and 'scorer_v2_prob' not in issues[0]
    assert issues[1]['display'] == 'archive' and issues[1]['review_verdict'] == '撤销'
    assert issues[2]['display'] == 'archive' and issues[2]['review_verdict'] == '撤销'
    assert 0.0 <= issues[3]['scorer_v2_prob'] <= 1.0
    assert issues[3]['display'] in ('show', 'main', 'archive')
    assert issues[3]['review_verdict'] in ('维持', '撤销')
    # 5) 验证降档/捞回字段与 apply_single_source_review 口径完全一致
    dm_it = [{'id': 'DM1', 'scope': 'spec', 'paragraph': 4, 'source': 'translation', 'type': '语体',
              'discovered_by': ['M'], 'trans_text': '测试文本', 'display': 'main',
              'verdict': '成立', 'b_verdict': '成立', 'review_verdict': '维持', 'tier': '单源·复核维持'}]
    sv2.apply_to_issues(dm_it, threshold=0.9999)
    assert dm_it[0]['display'] == 'archive' and dm_it[0]['verdict'] == '驳回' and dm_it[0]['b_verdict'] == '驳回'
    assert dm_it[0]['review_verdict'] == '撤销' and dm_it[0]['tier'] == '不成立（复核撤销）'
    rs_it = [{'id': 'RS1', 'scope': 'spec', 'paragraph': 5, 'source': 'translation', 'type': '错译',
              'discovered_by': ['A1'], 'trans_text': '测试文本', 'suggestion': '将「测试」改为「检验」',
              'display': 'archive', 'verdict': '驳回', 'b_verdict': '驳回', 'review_verdict': '撤销',
              'b_reason': '轻微语感差异', 'tier': '不成立（复核撤销）'}]
    sv2.apply_to_issues(rs_it, threshold=0.0001)
    assert rs_it[0]['display'] == 'archive'  # 默认禁反向捞回
    sv2.apply_to_issues(rs_it, threshold=0.0001, allow_rescue=True)
    assert rs_it[0]['display'] == 'main' and rs_it[0]['verdict'] == '成立' and rs_it[0]['b_verdict'] == '成立'
    assert rs_it[0]['review_verdict'] == '维持' and rs_it[0]['tier'] == '单源·复核维持' 



@case('反向修改冲突拦截：同报告 A→B 与 B→A 按全文多数派/术语表只留一方')
def _():
    import apply_scorer_v2 as sv2
    # 1) 精确短语反向冲突（模拟 783dfe10183d49c3）
    iss1 = [
        {'id': 'CL001', 'scope': 'claims', 'location': 1, 'source': 'translation', 'type': '术语漂移',
         'src_text': '発泡成形品とする', 'trans_text': '成为发泡成型品',
         'suggestion': '将「成为发泡成型品」改为「形成发泡成型品」',
         'display': 'main', 'verdict': '成立', 'b_verdict': '成立', 'review_verdict': '维持', 'tier': '单源·复核维持'},
        {'id': 'CL002', 'scope': 'claims', 'location': 6, 'source': 'translation', 'type': '术语漂移',
         'src_text': '発泡成形品とする', 'trans_text': '形成发泡成型品',
         'suggestion': '将权利要求6中的「形成发泡成型品」改为「成为发泡成型品」或「制成发泡成型品」，并与权利要求1统一。',
         'display': 'main', 'verdict': '成立', 'b_verdict': '成立', 'review_verdict': '维持', 'tier': '单源·复核维持'},
    ]
    full_zh1 = '形成发泡成型品 ' * 6 + '成为发泡成型品 ' * 2
    st1 = sv2.resolve_contradictions(iss1, full_zh=full_zh1)
    assert st1['contradiction_excluded'] == 1, st1
    assert iss1[0]['display'] == 'main' and iss1[1]['display'] == 'archive' and iss1[1]['verdict'] == '驳回'
    # 2) 核心术语冲突：长句 1 vs 2 但核心词 存储(50) vs 储存(3)，应按核心词保留 储存→存储
    iss2 = [
        {'id': 'SP1', 'scope': 'spec', 'location': 10, 'source': 'translation', 'type': '术语不一致',
         'src_text': '記憶する', 'trans_text': '存储于第一页的数据',
         'suggestion': '将「存储于第一页的数据」改为「储存于第一页的数据」',
         'display': 'main', 'verdict': '成立', 'b_verdict': '成立', 'review_verdict': '维持', 'tier': '单源·复核维持'},
        {'id': 'SP2', 'scope': 'spec', 'location': 20, 'source': 'translation', 'type': '术语不一致',
         'src_text': '記憶する', 'trans_text': '储存于第二页的数据',
         'suggestion': '将「储存于第二页的数据」改为「存储于第二页的数据」',
         'display': 'main', 'verdict': '成立', 'b_verdict': '成立', 'review_verdict': '维持', 'tier': '单源·复核维持'},
    ]
    full_zh2 = '存储 ' * 50 + '储存于第一页的数据 储存于第一页的数据 存储于第一页的数据'
    st2 = sv2.resolve_contradictions(iss2, full_zh=full_zh2)
    assert st2['contradiction_excluded'] == 1, st2
    assert iss2[0]['display'] == 'archive' and iss2[1]['display'] == 'main'



@case('15e1：权项编号译错（含「不连续」）不被误归档为段号体系差异')
def _():
    import apply_single_source_review as asr
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        issues = [
            {'id': 'CL010', 'scope': 'claims', 'claim_no': 10, 'location': 10, 'type': '编号错误',
             'level': 'A', 'source': 'translation', 'discovered_by': ['A1'],
             'src_text': '【請求項10】', 'trans_text': '12、一种方法',
             'description': '权项编号不连续：原文第10项译文错标为第12项'},
            {'id': 'SP001', 'scope': 'spec', 'paragraph': 1, 'location': 1, 'type': '格式规范',
             'level': 'C', 'source': 'translation', 'discovered_by': ['A2'],
             'src_text': '【0001】', 'trans_text': '本发明',
             'description': '译文未标注段落号，存在段落编号体系差异'},
        ]
        idx = {'bundle_all': ['CL010', 'SP001']}
        rev = [{'seq': 1, 'verdict': '维持', 'reason': '权项号确有误译'},
               {'seq': 2, 'verdict': '维持', 'reason': '未标段号'}]
        (td / 'all.json').write_text(json.dumps({'issues': issues}, ensure_ascii=False), encoding='utf-8')
        (td / 'idx.json').write_text(json.dumps(idx, ensure_ascii=False), encoding='utf-8')
        (td / 'rev.json').write_text(json.dumps({'reviews': rev}, ensure_ascii=False), encoding='utf-8')
        r = subprocess.run([sys.executable, str(HERE / 'apply_single_source_review.py'),
                            '--issues', str(td / 'all.json'), '--index', str(td / 'idx.json'),
                            '--review', f'all={td / "rev.json"}', '-o', str(td)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        out = {x['id']: x for x in json.loads((td / '_final_issues_reviewed.json').read_text(encoding='utf-8'))['issues']}
        assert out['CL010']['display'] != 'archive' and out['CL010'].get('review_status') != '编号体系差异（不作问题）', out['CL010']
        assert out['SP001']['display'] == 'archive' and out['SP001'].get('review_status') == '编号体系差异（不作问题）', out['SP001']


@case('ffca：覆盖核销支持区间写法（1-5 / 1～5）与处置登记区间展开')
def _():
    import verify_coverage as vc
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / '_deterministic_checks_spec.csv').write_text(
            'check_type,scope,location,severity,detail\n'
            'num_parity,spec,1-3,B,test1\n'
            'num_parity,spec,10～12,B,test2\n'
            'num_parity,spec,25,B,test3\n',
            encoding='utf-8',
        )
        (td / '_det_dispositions.json').write_text(
            json.dumps([{'scope': 'spec', 'location': '20-30', 'check_type': 'num_parity', 'reason': '已核'}], ensure_ascii=False),
            encoding='utf-8',
        )
        agents = [{'file': 'agentA1_spec_issues.json', 'issues': [{'paragraph': 2, 'type': '数字/编号'}, {'paragraph': 11, 'type': '数字/编号'}]}]
        viols = []
        st = vc.check_deterministic_disposition(td, agents, viols)
        assert st['undisposed'] == 0 and not viols, (st, viols)


@case('3edf：数字对账归一化零填充整数（００５０ ↔ 50）且真缺漏仍报警')
def _():
    import deterministic_checks as dc
    rows_ok = []
    dc.check_num_parity('spec', {1: '段落００５０に記載の図０１を参照。'}, {1: '参照第50段记载的图1。'}, rows_ok)
    assert not rows_ok, rows_ok
    rows_bad = []
    dc.check_num_parity('spec', {1: '温度は５０℃である。'}, {1: '温度为60℃。'}, rows_bad)
    assert len(rows_bad) == 1 and '50' in rows_bad[0]['detail'], rows_bad


@case('9708 & 49ef：无标题权项文件预扫描不空跑 + 简报保留权1（含全角/空行）')
def _():
    import generate_briefing as gb
    # 49ef: 空编号行 + 全角权项标记
    c1 = gb.parse_claims('1、\n1、一种装置，其特征在于包括主控部。\n2、根据权利要求1所述的装置。')
    assert 1 in c1 and '一种装置' in c1[1] and 2 in c1, c1
    c2 = gb.parse_claims('【請求項１】第１の部材を備える装置。\n【請求項２】請求項１に記載の装置。')
    assert 1 in c2 and 2 in c2 and '第１の部材' in c2[1], c2
    # 9708: 无「权利要求」分节标题的独立 claims 文件跑 pre_scan & detect_structure_risks
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / 'src_c.txt').write_text('1. 制御部を備える装置。\n2. 請求項1に記載の装置。\n', encoding='utf-8')
        (td / 'tr_c.txt').write_text('1、一种具备控制部的装置。\n2、根据权利要求1所述的装置。\n', encoding='utf-8')
        r1 = subprocess.run([sys.executable, str(HERE / 'pre_scan.py'), '--src', str(td / 'src_c.txt'),
                             '--trans', str(td / 'tr_c.txt'), '--scope', 'claims', '-o', str(td / 'ps.csv')],
                            capture_output=True, text=True)
        assert r1.returncode == 0 and (td / 'ps.csv').is_file(), (r1.returncode, r1.stderr)
        r2 = subprocess.run([sys.executable, str(HERE / 'detect_structure_risks.py'), '--src', str(td / 'src_c.txt'),
                             '--scope', 'claims', '-o', str(td / 'sr.csv')],
                            capture_output=True, text=True)
        assert r2.returncode == 0 and (td / 'sr.csv').is_file(), (r2.returncode, r2.stderr)



@case('efbd：无段号译文逐行重挂严格保持原文行序单调递增（附图说明不乱序）')
def _():
    import para_mark
    import realign_spec_numbering as rsn
    src = (
        '【0001】本発明は継電器装置に関する。\n'
        '【0002】図１は立体図、図２は分解図、図３は第１致動器、図４は支持部、'
        '図５は断面図、図６は第２致動器、図７は可動接点、図８は主視図、'
        '図９は図１の断面図、図１０は図１の断面図、図１１は図１の断面図、'
        '図１２は別形態の立体図、図１３は図１２の断面図、図１４は内側滑動部の立体図、'
        '図１５はさらに別形態の分解図、図１６は図１５の運動を示す図である。\n'
        '【0003】以下、図面を参照して本開示の継電器装置１００を説明する。図１は立体図である。\n'
    )
    trans = (
        '本发明涉及继电器装置。\n'
        '图1是立体图。\n图2是分解图。\n图3是第一致动器。\n图4是支承部。\n'
        '图5是剖面图。\n图6是第二致动器。\n图7是可动触点。\n图8是主视图。\n'
        '图9是图1的剖面图。\n图10是图1的剖面图。\n图11是图1的剖面图。\n'
        '图12是另一形态的立体图。\n图13是图12的剖面图。\n图14是内侧滑动部的立体图。\n'
        '图15是又一形态的分解图。\n图16是图15的运动图。\n'
        '以下，参照附图对本公开的继电器装置100进行说明。图1是立体图。\n'
    )
    r = para_mark.realign_numbered(src, trans)
    assert r['adopted'], r
    assert rsn._ordered_chars(r['trans_text']) == rsn._ordered_chars(trans), '行序被打乱'
    P = para_mark.parse(r['trans_text'])
    p2 = dict(P.bodies).get(2, '')
    pos = [p2.find(f'图{k}是') for k in range(1, 17)]
    assert all(x >= 0 for x in pos) and pos == sorted(pos), (pos, p2)


@case('ee6d：跨段/平行句条目引文不在组首段时自动归位到实际所在段')
def _():
    import build_review_data as brd
    src_map = {10: '【0010】原文甲', 20: '【0020】原文乙', 30: '【0030】原文丙'}
    trans_map = {
        10: '【0010】本发明采用标准写法A。',
        20: '【0020】本段采用不同写法B需要统一。',
        30: '【0030】本段同样采用标准写法A。',
    }
    issues = [{
        'id': 'P001', 'scope': 'spec', 'paragraph': 10, 'location': 10,
        'type': '平行句不一致', 'discovered_by': ['P'], 'source': 'translation',
        'trans_text': '不同写法B需要统一',
        'description': '平行句（【0010】、【0020】、【0030】）：同源原文在译文中有多种写法',
        'display': 'main', 'review_verdict': '维持', 'tier': '单源·复核维持',
    }]
    sec = brd.build_section('spec', '说明书', issues, src_map, trans_map, is_claim=False)
    by_p = {u['para_no']: u['issues'] for u in sec['paragraphs']}
    assert len(by_p.get(10, [])) == 0 and len(by_p.get(20, [])) == 1, by_p



@case('batch3-1：无段号稿「图1是表示…的图。」完整句正常分段，不吞成巨段')
def _():
    import para_mark
    txt = (
        '附图说明\n'
        '图1是表示本发明第一实施方式的立体图。\n'
        '图2是表示本发明第二实施方式的剖面图。\n'
        '图3\n'
        '图3表示另一示例的平面图。\n'
    )
    u = para_mark.autonumber_units(txt)
    # 完整句 图1/图2 各成一段；无句末标点的短标题行「图3」与下一行合并
    assert len(u) == 3, u
    assert '图1是' in u[0] and '图2是' not in u[0], u
    assert '图2是' in u[1] and '图3' not in u[1], u
    assert '图3' in u[2] and '另一示例' in u[2], u


@case('batch3-2：日文术语提取保留字母前缀（X線診断装置/X線管不截成残片）')
def _():
    import extract_candidates_ja as ecj
    txt = '【0001】本実施形態のX線診断装置10は、X線管11とLED素子20とを備える。'
    cands = ecj.extract_from_japanese(txt)
    terms = {c['original'] for c in cands}
    assert 'X線診断装置' in terms and 'X線管' in terms and 'LED素子' in terms, terms
    assert '線診断装置' not in terms, terms


@case('batch3-3：覆盖核销支持整篇级位置「-」（family_seq）按范围与类型匹配')
def _():
    import verify_coverage as vc
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / '_deterministic_checks_spec.csv').write_text(
            'check_type,scope,location,severity,detail\n'
            'family_seq,spec,-,B,图号序列跳号\n',
            encoding='utf-8',
        )
        (td / '_det_dispositions.json').write_text(
            json.dumps([{'scope': 'spec', 'location': '63-84', 'check_type': 'family_seq', 'reason': '原文即如此'}], ensure_ascii=False),
            encoding='utf-8',
        )
        viols = []
        st = vc.check_deterministic_disposition(td, [], viols)
        assert st['undisposed'] == 0 and not viols, (st, viols)



@case('hard-rules-1：全角字母数字与双横线不等号检测（跳过段号标记与全角＋－＝）')
def _():
    import deterministic_checks as dc
    rows = []
    trans = {
        1: '【０００１】多项式A（ｃ，Ｌ）（x）满足h≧1且n≦2，系数为a＋b＝c。',
        2: '【０００２】纯半角正文A(c, L)满足h≥1且a＋b＝c。',
    }
    dc.check_fullwidth_alnum('spec', trans, rows)
    dc.check_jp_math_symbols('spec', trans, rows)
    fw = [r for r in rows if r['check_type'] == 'fullwidth_alnum']
    jm = [r for r in rows if r['check_type'] == 'jp_math_symbol']
    assert len(fw) == 1 and fw[0]['location'] == '1', fw
    assert len(jm) == 1 and jm[0]['location'] == '1', jm


@case('hard-rules-2：日文平假名残留检测与（日文：...）显式注释豁免')
def _():
    import detect_jp_chars as djp
    units = {
        1: '向量B0およびB1（チェンサーチ）的基。',
        2: '电路（日文：バンバン位相検出回路）用于检测。',
        3: '1・・・罩部件；2・・・基座部件。',
    }
    rows = djp.scan(units, 'spec')
    assert len(rows) == 1 and rows[0]['check_type'] == 'jp_kana_residual' and rows[0]['location'] == 1, rows


@case('hard-rules-3：括号未闭合原文同段公式残缺降为C，译文独有错误保持B')
def _():
    import deterministic_checks as dc
    src = {
        1: '式（ａ＋（ｂ）は成立する。',
        2: 'RAM（Random Access Memory）24とROM26。',
        3: 'スイッチ（構成）を示す。',
    }
    trans = {
        1: '式（a+（b）成立。',
        2: 'RAM（Random Access Memory（24）和ROM26。',
        3: '示出开关(结构）。',
    }
    rows = []
    dc.check_pair_symbols('spec', trans, rows, src_paras=src)
    by_loc = {r['location']: r for r in rows}
    assert by_loc['1']['severity'] == 'C', by_loc
    assert by_loc['2']['severity'] == 'B', by_loc
    assert by_loc['3']['severity'] == 'B', by_loc


@case('hard-rules-4：客观硬错直通主表（注入/救回误拒/锁定去重/幂等）与排序直达高影响强')
def _():
    import apply_hard_rules as ahr
    import rank_issues as rk
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / '译文_spec.txt').write_text(
            '【0001】多项式A（ｃ，Ｌ）满足h≧1。\n'
            '【0002】RAM（Random Access Memory（24）和ROM。\n'
            '【0003】向量B0およびB1。\n'
            '【0004】式（a+（b）成立。\n',
            encoding='utf-8',
        )
        (td / '_deterministic_checks_spec.csv').write_text(
            'check_type,scope,location,severity,detail,src_snippet,trans_snippet\n'
            'fullwidth_alnum,spec,1,B,译文残留全角字母 2 处（ｃ、Ｌ）,,A（ｃ，Ｌ）\n'
            'jp_math_symbol,spec,1,B,日文双横线不等号残留 1 处（≧→≥）,,h≧1\n'
            'pair_symbol,spec,2,B,未闭合的左括号「（」（位置 24）,,RAM（Random Access Memory（24）\n'
            'pair_symbol,spec,4,C,未闭合的左括号「（」（原文同段亦不闭合）,,式（a+（b）\n',
            encoding='utf-8',
        )
        (td / '_jp_chars_spec.csv').write_text(
            'check_type,scope,location,severity,detail,src_snippet,trans_snippet\n'
            'jp_kana_residual,spec,3,B,日文平假名残留: 「および」,,B0およびB1\n',
            encoding='utf-8',
        )
        issues = [
            {
                'id': 'SP02', 'scope': 'spec', 'paragraph': 2, 'type': '括号未闭合',
                'description': 'RAM（Random Access Memory（24）缺右括号',
                'display': 'archive', 'verdict': '驳回', 'b_verdict': '驳回',
                'review_verdict': '撤销', 'discovered_by': ['A1'],
            }
        ]
        st1 = ahr.apply_to_issues(td, issues)
        assert st1['hard_rule_injected'] == 3 and st1['hard_rule_promoted'] == 1, st1
        assert len(issues) == 4, issues
        # 2号误拒条目被救回主表，4号 severity=C 未注入
        sp2 = next(x for x in issues if x['id'] == 'SP02')
        assert sp2['display'] == 'main' and sp2['hard_rule_direct'] is True, sp2
        assert not any(x.get('paragraph') == 4 for x in issues), issues
        # 1号全角字母自动生成了有效 after_text
        fw = next(x for x in issues if x.get('check_type') == 'fullwidth_alnum')
        assert 'A（c，L）' in fw.get('after_text', ''), fw
        # 幂等性：再跑一次不新增条目
        st2 = ahr.apply_to_issues(td, issues)
        assert st2['hard_rule_injected'] == 0 and len(issues) == 4, (st2, len(issues))
        # 排序直接落入高影响·强
        rec = rk.score_issue(fw, '', {})
        rec['issue'] = fw
        assert rk.bucket_of(rec) == '高影响·强', rec


@case('hard-rules-5：覆盖核销严按同类型匹配（num_parity不代销subsup_parity）且自动闭环硬错不卡死')
def _():
    import verify_coverage as vc
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / '_deterministic_checks_spec.csv').write_text(
            'check_type,scope,location,severity,detail\n'
            'fullwidth_alnum,spec,10,B,全角字母\n'
            'subsup_parity,spec,20,B,上下标不一致\n',
            encoding='utf-8',
        )
        (td / '_det_dispositions.json').write_text(
            json.dumps([{'scope': 'spec', 'location': '15-25', 'check_type': 'num_parity', 'reason': '数字已核'}], ensure_ascii=False),
            encoding='utf-8',
        )
        viols = []
        st = vc.check_deterministic_disposition(td, [], viols)
        assert st['by_auto_close'] == 1 and st['undisposed'] == 1, (st, viols)
        assert viols and 'spec:20:subsup_parity' in viols[0]['detail'], viols



@case('fp-fix-1：同段相同改后结果自动去重合并（A1施受与主语 + G漏译 合并为一条）')
def _():
    import apply_scorer_v2 as sv2
    issues = [
        {
            'id': 'SP001', 'scope': 'spec', 'paragraph': 24, 'type': '施受与主语',
            'discovered_by': ['A1-pair'], 'display': 'main', 'verdict': '成立',
            'after_text': '垂直扫描电路323使像素电路321向像素信号处理电路325输出电压信号。',
            'description': '使役表明输出主体为像素电路',
        },
        {
            'id': 'SP021', 'scope': 'spec', 'paragraph': 24, 'type': '漏译',
            'discovered_by': ['G'], 'display': 'main', 'verdict': '成立',
            'after_text': '垂直扫描电路323使像素电路321向像素信号处理电路325输出电压信号。',
            'description': '使役被删',
        },
    ]
    st = sv2.dedup_same_revision(issues)
    assert st['same_revision_merged'] == 1, st
    act = [x for x in issues if x['display'] == 'main']
    assert len(act) == 1 and set(act[0]['discovered_by']) == {'A1-pair', 'G'}, act


@case('fp-fix-2：原文第Xの前記／N以上の前記直译语序护栏自动排除误报，不伤真错')
def _():
    import apply_scorer_v2 as sv2
    issues = [
        {
            'id': 'CL008', 'scope': 'claims', 'claim_no': 6, 'type': '中文语体与格式',
            'display': 'main', 'verdict': '成立',
            'src_text': '第1の前記光パルスを照射させ、第1の前記光パルスの照射後に',
            'suggestion': '将「照射第一所述光脉冲，在第一所述光脉冲的照射之后」改为「照射所述第一光脉冲，在所述第一光脉冲的照射之后」',
            'replacements': [{'old': '第一所述光脉冲', 'new': '所述第一光脉冲'}],
        },
        {
            'id': 'CL001', 'scope': 'claims', 'claim_no': 10, 'type': '格式/符号不一致',
            'display': 'main', 'verdict': '成立',
            'src_text': '請求項1～9のいずれか一項に記載の',
            'suggestion': '将「权利要求1~9」改为「权利要求1至9」',
            'replacements': [{'old': '权利要求1~9', 'new': '权利要求1至9'}],
        },
    ]
    st = sv2.guard_faithful_ordinal_said(issues)
    assert st['faithful_order_excluded'] == 1, st
    assert issues[0]['display'] == 'archive' and issues[1]['display'] == 'main', issues



@case('bugfix-5351：术语对齐 _user_gloss 自动读取 AAT in/file2.csv（source/target 列）')
def _():
    import align_terminology as at
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / 'in').mkdir()
        (td / 'out').mkdir()
        (td / 'in' / 'file2.csv').write_text('source,target\n絶縁伝達部,绝缘传递部\n"導通,経路",导通路径\n', encoding='utf-8-sig')
        ug = at._user_gloss(td / 'out')
        assert ug.get('絶縁伝達部') == ['绝缘传递部'], ug
        assert ug.get('導通,経路') == ['导通路径'], ug


@case('bugfix-c9e5：局部替换与改后文本自动剥离 new 开头误带的【N】段号前缀')
def _():
    import fill_revisions as fr
    rv = fr.resolve_revision('说明书', replacements=[{'old': '说明书', 'new': '【1】 【书类名】说明书'}])
    assert rv and rv['after_text'] == '【书类名】说明书', rv
    rv2 = fr.resolve_revision('一种装置。', after_text='【0001】一种改进装置。')
    assert rv2 and rv2['after_text'] == '一种改进装置。', rv2


@case('bugfix-19fe：编号家族「数」加词边界，不把アミノ酸数100個误判为公式编号数100')
def _():
    import deterministic_checks as dc
    rows = []
    dc.check_family_seq('spec', {1: 'アミノ酸数100個のペプチド。'}, {1: '氨基酸数100个的肽。'}, rows)
    assert not rows, rows
    rows2 = []
    dc.check_family_seq('spec', {1: '【数1】式と【数3】式と【数4】式。'}, {1: '【数1】式和【数3】式和【数4】式。'}, rows2)
    assert any(r['check_type'] == 'family_seq' and '缺 [2]' in r['detail'] for r in rows2), rows2


@case('bugfix-57f5：仅 M 路发现但已回原文补齐 src_text 的条目不再被 build_review_data 隐藏为单语提示')
def _():
    import build_review_data as brd
    issues = [
        {'id': 'CL1', 'scope': 'claims', 'claim_no': 1, 'type': '病句', 'discovered_by': ['M'],
         'src_text': 'について規定する', 'trans_text': '关于规定', 'description': '介词悬空', 'display': 'main'},
        {'id': 'CL2', 'scope': 'claims', 'claim_no': 1, 'type': '语体', 'discovered_by': ['M'],
         'src_text': '', 'trans_text': '规定', 'description': '措辞可更顺', 'display': 'main'},
    ]
    sec = brd.build_section('claims', '权利要求书', issues, {1: 'について規定する'}, {1: '关于规定'}, is_claim=True)
    its = sec['claims'][0]['issues']
    by_t = {x['type']: x for x in its}
    assert by_t['病句']['src_verified'] is True and by_t['语体']['src_verified'] is False, by_t



@case('det-by-issue-typed：同段无关术语条目不再代销上下标/数字候选，同类型条目才放行')
def _():
    import verify_coverage as vc
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / '_deterministic_checks_spec.csv').write_text(
            'check_type,scope,location,severity,detail\n'
            'subsup_parity,spec,30,B,上下标数量不一致\n'
            'num_parity,spec,30,B,译文缺少: [50]\n'
            'subsup_parity,spec,31,B,上下标数量不一致\n',
            encoding='utf-8',
        )
        agents = [{
            '_file': 'agentA1_spec_issues.json',
            'issues': [
                {'paragraph': 30, 'type': '术语不一致', 'description': '将「装置10」改为「设备10」'},
                {'paragraph': 31, 'type': '格式/上下标', 'description': '角标 m² 漏了上标 2'},
            ],
        }]
        viols = []
        st_r = vc.check_deterministic_disposition(td, agents, viols)
        assert st_r['by_issue'] == 1 and st_r['undisposed'] == 2, (st_r, viols)
        assert viols and 'spec:30:subsup_parity' in viols[0]['detail'] and 'spec:30:num_parity' in viols[0]['detail'], viols



@case('fewshot-1：动态贴例检索严格排除同案（LOCO）且按类型+2-gram返回3正3反')
def _():
    import fewshot_retriever as fsr
    pool = fsr.load_pool()
    if not pool:
        return  # 无外部判例库文件时优雅跳过（如离线沙盒）
    assert len(pool) >= 100, len(pool)
    bt = [{
        'by': 'A1', 'loc': 12,
        'raw': {
            'scope': 'spec', 'type': '术语不一致', 'discovered_by': ['A1'],
            'suggestion': '将「绝缘传输部」统一改为「绝缘传递部」',
            'description': '同一日文术语全文译法前后不一致',
        },
    }]
    pos, neg = fsr.retrieve_for_batch(bt, pool, scope='spec', exclude_case='SB-235243-TEST', k_pos=3, k_neg=3)
    assert len(pos) == 3 and len(neg) == 3, (len(pos), len(neg))
    assert all(x['case'] != '235243' for x in pos + neg), '同案泄漏'
    blk = fsr.format_fewshot_block(pos, neg)
    assert '【本所资深二校真实判例参考' in blk and '终审：成立' in blk and '终审：驳回' in blk, blk[:120]


@case('hard-rules-6：中文紧邻半角分号/逗号直通主表并生成精确全角替换，不伤正常英文冒号')
def _():
    import deterministic_checks as dc
    import apply_hard_rules as ahr
    rows = []
    trans = {
        1: '【0001】将多项式而得到的结果作为元素;以及p个以上的评价部。',
        2: '【0002】如图1所示(CPU):频率为10MHz。',
    }
    dc.check_fullwidth_halfwidth('spec', trans, rows)
    hp = [r for r in rows if r['check_type'] == 'halfwidth_cjk_punct']
    assert len(hp) == 1 and hp[0]['location'] == '1', rows
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / '译文_spec.txt').write_text('【0001】将多项式而得到的结果作为元素;以及p个以上的评价部。\n', encoding='utf-8')
        (td / '_deterministic_checks_spec.csv').write_text(
            'check_type,scope,location,severity,detail,src_snippet,trans_snippet\n'
            'halfwidth_cjk_punct,spec,1,B,中文紧邻半角标点 1 处（素;、;以）,,作为元素;以及\n',
            encoding='utf-8',
        )
        issues = []
        st = ahr.apply_to_issues(td, issues)
        assert st['hard_rule_injected'] == 1 and len(issues) == 1, (st, issues)
        assert '作为元素；以及' in issues[0].get('after_text', ''), issues[0]



@case('oa-fixes-v484：OA规范抽取不粘X/Y/A、L路与后置护栏拦截分段错位与国知局页脚、短词换整句与重复子串拒拼')
def _():
    import copy as _cp
    import importlib.util as _ilu

    def _load(name):
        sp = _ilu.spec_from_file_location(name, str(HERE / f"{name}.py"))
        m = _ilu.module_from_spec(sp)
        sp.loader.exec_module(m)
        return m

    oa_mod = _load("oa_numbering")
    cpa_mod = _load("check_para_alignment")
    sc2_mod = _load("apply_scorer_v2")
    fr_mod = _load("fill_revisions")

    d = TMP / "oa_fixes_v484"
    d.mkdir(parents=True, exist_ok=True)

    # 1) extract_from_parsed: Word 不粘 X/Y/A；PDF 不跨 X：/Y： 粘连，但合并普通句中折行
    p_word = d / "file2-parsed.json"
    p_word.write_text(json.dumps({
        "format": "docx",
        "segments": [
            {"id": "s1", "locator": "p103", "text": "Ｘ：単独で請求項の新規性又は進歩性がないと考えられるもの"},
            {"id": "s2", "locator": "p104", "text": "Ｙ：本調査報告における他のＹ類文献と組合せた後に請求項の進歩性がないと考えられるもの"},
            {"id": "s3", "locator": "p105", "text": "Ａ：一般的技術水準を示すもの。"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    wp = oa_mod.extract_from_parsed(p_word)
    assert len(wp) == 3 and wp[0].startswith("Ｘ：") and wp[1].startswith("Ｙ：") and wp[2].startswith("Ａ："), f"Word 被错粘: {wp}"

    p_pdf = d / "file1-parsed.json"
    p_pdf.write_text(json.dumps({
        "format": "pdf",
        "segments": [
            {"id": "s1", "locator": "p6:L22", "text": "X：单独影响权利要求的新颖性或创造性的文件；"},
            {"id": "s2", "locator": "p6:L23", "text": "Y：与本检索报告中其他Y类文件组合后影响权利要求的创造性的文件；"},
            {"id": "s3", "locator": "p6:L24", "text": "这是一句跨越两行的普通长说明文字没有任何标点符号结尾的"},
            {"id": "s4", "locator": "p6:L25", "text": "后半句内容在此结束。"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    pp = oa_mod.extract_from_parsed(p_pdf)
    assert len(pp) == 3 and pp[0].startswith("X：") and pp[1].startswith("Y：") and "后半句内容在此结束。" in pp[2], f"PDF 分段异常: {pp}"

    # 2) check_para_alignment: OA 模式下跳过译者并段/移段 & 国知局页脚，但保留正文真漏译
    oa_ws = d / "oa_ws"
    oa_ws.mkdir(parents=True, exist_ok=True)
    (oa_ws / "原文_oa.txt").write_text("国家知识产权局\n\n第一次审查意见通知书\n\n申请号：202380064192X", encoding="utf-8")
    cpa_mod._cards(oa_ws, "spec", {
        "paras": 10,
        "suspects": [
            {"no": 2, "verdict": "漏译", "src": "纸件申请，回函请寄：100088 北京市海淀区蓟门桥西土城路6号", "trans": "", "trans_prev": "", "trans_next": "", "reason": "页脚"},
            {"no": 5, "verdict": "译者并段", "src": "审查员姓名：李俊祺", "trans": "審査官：李俊祺（30083418）", "trans_prev": "", "trans_next": "", "reason": "与代码合并"},
            {"no": 8, "verdict": "漏译", "src": "权利要求11要求保护一种墨水组，引用文献1未公开该质量比率。", "trans": "", "trans_prev": "", "trans_next": "", "reason": "正文整段漏译"},
        ],
    })
    l_doc = json.loads((oa_ws / "agentL_spec_issues.json").read_text(encoding="utf-8"))
    l_iss = l_doc.get("issues") or []
    assert len(l_iss) == 1 and l_iss[0]["para_no"] == 8 and l_iss[0]["type"] == "漏译" and "按原文分段" not in l_iss[0]["suggestion"], f"OA L卡过滤异常: {l_iss}"

    # 3) guard_oa_layout_and_boilerplate: OA 模式拦排版+页脚，普通说明书不误伤
    sample_iss = [
        {"id": "SP1", "type": "分段错位", "description": "原文【0185】仅X条，译文并入Y和A", "suggestion": "移入【0186】", "src_text": "X：单独影响", "display": "main", "b_verdict": "成立", "review_verdict": "降级", "discovered_by": ["A1-pair"]},
        {"id": "SP2", "type": "漏译", "description": "译文无「国家知识产权局」", "suggestion": "补译", "src_text": "国家知识产权局", "display": "main", "b_verdict": "成立", "review_verdict": "维持", "discovered_by": ["L"]},
        {"id": "SP3", "type": "错译", "description": "将「对比文件1」误译为「对比文件2」", "suggestion": "改为「引例1」", "src_text": "对比文件1", "display": "main", "b_verdict": "成立", "review_verdict": "维持", "discovered_by": ["A1-pair"]},
    ]
    non_oa = _cp.deepcopy(sample_iss)
    st0 = sc2_mod.guard_oa_layout_and_boilerplate(non_oa, is_oa=False)
    assert st0["oa_guard_layout_demoted"] == 0 and st0["oa_guard_boilerplate_demoted"] == 0
    assert all(x["display"] == "main" for x in non_oa)

    oa_res = _cp.deepcopy(sample_iss)
    st1 = sc2_mod.guard_oa_layout_and_boilerplate(oa_res, is_oa=True)
    assert st1["oa_guard_layout_demoted"] == 1 and st1["oa_guard_boilerplate_demoted"] == 1, st1
    assert oa_res[0]["display"] == "archive" and oa_res[1]["display"] == "archive" and oa_res[2]["display"] == "main"

    # 4) fill_revisions: 拒绝 2 字「番号」换 43 字整句 & 新引入连续重复
    trg = "５、本通知書は下記引例を引用する（その番号は今後の審査過程においても継続して使用する）。"
    app1, errs1 = fr_mod.apply_replacements(trg, [{"old": "番号", "new": "\n本通知書は下記引例を引用する（その番号は今後の審査過程においても継続して使用する）。"}])
    assert app1 is None and any("tiny_old_huge_new" in e for e in errs1), f"应拦极短词换整句: {app1} {errs1}"
    app2, errs2 = fr_mod.apply_replacements(
        "単独で請求項の新規性がないと考えられるもの",
        [{"old": "と考えられるもの", "new": "単独で請求項の新規性がないと考えられるもの"}],
    )
    assert app2 is None and any("dup_intro" in e for e in errs2), f"应拦新引入重复子串: {app2} {errs2}"



@case('oa-zh-only-hardrules：中译日OA译文跳过中文专属全半角/日文残留硬规则，中文译文照常直出')
def _():
    import importlib.util as _ilu

    def _load(name):
        sp = _ilu.spec_from_file_location(name, str(HERE / f"{name}.py"))
        m = _ilu.module_from_spec(sp)
        sp.loader.exec_module(m)
        return m

    dc_mod = _load("deterministic_checks")
    ahr_mod = _load("apply_hard_rules")

    ja_oa = "【0001】本願の請求項１は特許法第２２条第３項に規定する進歩性を有しない。ＩＰＣ分類：Ｂ６５Ｇ１／０４。"
    zh_tr = "【0001】本发明包括元素;以及第１驱动部（Ｄ＝１０ｍｍ），其中および其余部分相同。"
    assert dc_mod.is_zh_target(ja_oa) is False, "日文 OA 译文不应判为中文目标"
    assert dc_mod.is_zh_target(zh_tr) is True, "中文译文含少量残留假名仍应判为中文目标"

    d = TMP / "oa_zh_only_hr"
    d.mkdir(parents=True, exist_ok=True)
    (d / "原文_spec.txt").write_text("【0001】本申请的权利要求1不具备创造性。", encoding="utf-8")
    (d / "译文_spec.txt").write_text(ja_oa, encoding="utf-8")
    (d / "_deterministic_checks_spec.csv").write_text(
        "check_type,scope,location,severity,detail,src_snippet,trans_snippet\n"
        "fullwidth_alnum,spec,1,B,全角数字残留,,請求項１\n"
        "halfwidth_cjk_punct,spec,1,B,中文半角标点,,分類;\n",
        encoding="utf-8",
    )
    issues = [{"id": "SP1", "scope": "spec", "location": 1, "paragraph": 1, "type": "错译",
               "description": "原文写权利要求1，现译請求項１误对应他段", "display": "archive", "b_verdict": "驳回"}]
    st_r = ahr_mod.apply_to_issues(d, issues)
    assert st_r["hard_rule_injected"] == 0 and st_r["hard_rule_promoted"] == 0, st_r
    assert len(issues) == 1 and issues[0]["display"] == "archive"



@case('img-table-align-v485：表格占位段[表1-1]不抢吸前段拆段正文 + 嵌入图片表格免误报整表/表注漏译')
def _():
    import importlib.util as _ilu

    def _load(name):
        sp = _ilu.spec_from_file_location(name, str(HERE / f"{name}.py"))
        m = _ilu.module_from_spec(sp)
        sp.loader.exec_module(m)
        return m

    pm_mod = _load("para_mark")
    sc2_mod = _load("apply_scorer_v2")

    # 1) 原文 [0092] 含表1-1/表2-1，[0093] 为 FFF-ICP 分析，[0094]/[0096] 为表格占位；
    #    译文无段号且把 [0092] 拆成多行 → 重挂不得把 [0092] 正文塞进 [0094]/[0096] 并把 [0093] 挤空
    src = (
        "[0091] 以下、実施例によって本発明を説明する。\n"
        "[0092] <実施例1> 表1-1、表1-2に示す化学組成を有する鋼を溶製し、スラブを得た。表2-1に示す条件で熱間圧延し、一部の冷延鋼板に表2-1の条件で焼鈍を施した。\n"
        "[0093] 得られた鋼板から試験片を切り出し、FFF-ICP装置を用いた分析を行い、V系析出物のV含有量を求めた。マルテンサイトの体積分率は50%未満であった。\n"
        "[0094] [表1-1] [表1-2]\n"
        "[0096] [表2-1] 圧延開始までの時間 -印は焼鈍を行っていないことを示す。\n"
        "[0098] 表1-1~表2-2に示すとおり、発明例B1~B16は所定特性を得た。\n"
    )
    trans = (
        "以下，通过实施例对本发明进行说明。\n"
        "<实施例1>\n"
        "将具有表1-1、表1-2中所示的化学组成的钢进行熔炼，得到板坯。\n"
        "对于一部分冷轧钢板，以表2-1中所示的条件实施退火而制成退火钢板。\n"
        "从所得到的钢板中切出试验片，进行使用FFF-ICP装置的分析，求出V系析出物的V含量。马氏体的体积分率低于50%。\n"
        "如表1-1～表2-2中所示的那样，发明例B1～B16得到规定特性。\n"
    )
    r = pm_mod.realign_numbered(src, trans)
    assert r["adopted"], r
    parsed_t = dict(pm_mod.parse(r["trans_text"]).bodies)
    assert "FFF-ICP" in parsed_t.get(93, ""), f"0093 应保留 FFF-ICP 分析段，而非被挤空: {parsed_t}"
    assert "熔炼" not in parsed_t.get(94, "") and "退火" not in parsed_t.get(96, ""), f"表格段号不应吸入前段正文: {parsed_t}"

    # 2) guard_embedded_image_table_omission：有嵌入图片时拦整表/表注漏译，不伤普通正文漏译
    issues = [
        {"id": "SP7", "type": "漏译", "src_text": "[表1-1] [表1-2]", "description": "原文「[表1-1] [表1-2]」等六张表格整体未译入", "suggestion": "补入表1-1~表3-2", "display": "main", "b_verdict": "成立", "review_verdict": "维持"},
        {"id": "SP8", "type": "漏译", "src_text": "[表2-1] -印は焼鈍を行っていないことを示す。", "description": "表2-1表注「-印は焼鈍を行っていない」整句未译", "suggestion": "补译表注", "display": "main", "b_verdict": "成立", "review_verdict": "维持"},
        {"id": "SP6", "type": "漏译", "src_text": "本発明は、鋼部材及び鋼板に関する。", "description": "原文首句「本発明は、鋼部材及び鋼板に関する。」漏译", "suggestion": "句首补译本发明涉及钢构件及钢板。", "display": "main", "b_verdict": "成立", "review_verdict": "维持"},
    ]
    st_img = sc2_mod.guard_embedded_image_table_omission(issues, has_images=True)
    assert st_img["img_table_guard_demoted"] == 2, st_img
    assert issues[0]["display"] == "archive" and issues[1]["display"] == "archive" and issues[2]["display"] == "main"



@case('defects-batch-v486：34ca/25c2正文引用段号不炸切段、70c2首句不漏前言、5720上下标归一、6a6e三相两极与U+3000、f20c段号归位、5514外译2次待核')
def _():
    import importlib.util as _ilu

    def _load(name):
        sp = _ilu.spec_from_file_location(name, str(HERE / f"{name}.py"))
        m = _ilu.module_from_spec(sp)
        sp.loader.exec_module(m)
        return m

    oa_mod = _load("oa_numbering")
    pm_mod = _load("para_mark")
    dc_mod = _load("deterministic_checks")
    brd_mod = _load("build_review_data")
    at_mod = _load("align_terminology")

    d = TMP / "defects_v486"
    d.mkdir(parents=True, exist_ok=True)

    # 1) 25c2 + 34ca: 无段号文稿含 12 处行中引用【００５９】/[0014] → oa_numbering 不拒跑 & para_mark 不当本文段号切崩
    cite_doc = "\n\n".join(
        [f"第{i}段正文说明，参照对比文件1的说明书[00{10+i}]）及明細書【００{50+i}】に記載的特征进行对比。" for i in range(1, 13)]
    )
    f_src = d / "cite_oa.txt"
    f_src.write_text(cite_doc, encoding="utf-8")
    out_p = oa_mod.process(f_src, d, "_numbered")
    assert out_p.is_file() and "【0012】" in out_p.read_text(encoding="utf-8"), "25c2: oa_numbering 不应拒跑"
    pr = pm_mod.parse(cite_doc, autonumber=True)
    assert (not pr.numbered) and len(pr.bodies) == 12, f"34ca: 不应把正文引用段号切崩: numbered={pr.numbered} len={len(pr.bodies)}"

    # 2) 70c2: 译文把【0001】拆成两段，第一句不得留在无段号前言里
    src70 = (
        "発明の名称:接合構造体\n技術分野\n"
        "[0001]本開示は、接合構造体、及び接合構造体の製造方法に関する。本願は、2024年10月10日に、日本に出願された特願2024-177841号に基づき優先権を主張する。\n"
        "背景技術\n"
        "[0002]近年は、種々の機械構造部品へのアルミダイカスト（Al-Si合金）の適用が進められている。\n"
        "[0003]例えば温度300℃で10分間加熱し、引張強度250MPa以上を達成する。\n"
        "[0004]また図1に示す接合部10の厚さは2.5mm〜5.0mmの範囲とする。\n"
    )
    tr70 = (
        "接合结构体\n技术领域\n"
        "本公开涉及接合结构体及接合结构体的制造方法。\n"
        "本申请基于2024年10月10日在日本提出申请的日本特愿2024-177841号主张优先权。\n"
        "背景技术\n"
        "近年来，铝压铸件（Al-Si合金）向各种机械结构部件的应用正在推进。\n"
        "例如在温度300℃下加热10分钟，达成250MPa以上的拉伸强度。\n"
        "另外，图1所示的接合部10的厚度设为2.5mm～5.0mm的范围。\n"
    )
    r70 = pm_mod.realign_numbered(src70, tr70)
    assert r70["adopted"], r70
    b70 = dict(pm_mod.parse(r70["trans_text"]).bodies)
    assert "本公开涉及接合结构体" in b70.get(1, "") and "2024-177841" in b70.get(1, ""), f"70c2 首句漏留在前言: {b70}"

    # 3) 5720: KH₂PO₄ vs KH_{2}PO_{4} 上下标互认零误报
    assert dc_mod.subsup_marks("KH₂PO₄ 与 10⁻³ m²") == dc_mod.subsup_marks("KH_{2}PO_{4} 与 10^{-3} m^{2}"), (
        dc_mod.subsup_marks("KH₂PO₄ 与 10⁻³ m²"), dc_mod.subsup_marks("KH_{2}PO_{4} 与 10^{-3} m^{2}")
    )

    # 4) 6a6e: 3相→三相、2相→两相、2極間→两极间 不报 num_parity；原文带 U+3000 时不报全角空格残留
    rows6 = []
    dc_mod.check_num_parity("spec", {8: "3相フルブリッジ回路5と少なくとも2相の2極間"}, {8: "三相全桥电路5和至少两相的两极间"}, rows6)
    assert not rows6, f"6a6e 不应报三相/两相/两极漏数字: {rows6}"
    rows_sp = []
    dc_mod.check_fullwidth_halfwidth("spec", {95: "1\u3000断路器"}, rows_sp, src_paras={95: "1\u3000遮断器"})
    assert not rows_sp, f"6a6e 原文自带 U+3000 不应误报: {rows_sp}"

    # 5) f20c: 「译文第36段」及 M 路错挂的段号 48→54 自动归位
    assert brd_mod._loc_key({"paragraph": "译文第36段"}) == 36
    sec_res = brd_mod.build_section(
        section_id="spec",
        title="说明书",
        issues=[
            {"id": "SP79", "scope": "spec", "paragraph": 48, "type": "句子不成立", "discovered_by": ["M"],
             "trans_text": "規定を満たす鋼板を全く得ることができなないことが分かります", "description": "笔误", "display": "main"},
            {"id": "SP99", "scope": "spec", "paragraph": "译文第36段", "type": "术语", "discovered_by": ["A2"],
             "trans_text": "对蚀刻区实施表面处理以降低粗糙度", "description": "术语", "display": "main"},
        ],
        src_map={25: "エッチング領域に表面処理を施す", 48: "引例1の目的", 54: "全く得ることができない"},
        trans_map={25: "对蚀刻区实施表面处理以降低粗糙度。", 48: "引例１の目的です。", 54: "規定を満たす鋼板を全く得ることができなないことが分かります。"},
    )
    got_nos = {p["para_no"] for p in sec_res.get("paragraphs", []) if p.get("issues")}
    assert got_nos == {25, 54}, f"f20c 应归位到 25 与 54: {got_nos}"

    # 6) 5514: zh>ja 无术语表且仅 2 次模型对齐标待核（不锁死为确定）
    fl_ja = at_mod.review_flags({"专利局": {"zh": "特許庁", "n": 2, "by": "模型对齐"}}, trans_lang="ja")
    assert "专利局" in fl_ja and fl_ja["专利局"][0] == "待核", fl_ja
    fl_zh = at_mod.review_flags({"特許庁": {"zh": "专利局", "n": 2, "by": "模型对齐"}}, trans_lang="zh")
    assert "特許庁" not in fl_zh, fl_zh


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

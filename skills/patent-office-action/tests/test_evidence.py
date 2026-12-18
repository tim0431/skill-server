#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_evidence.py — 四个证据链脚本的 stdlib unittest 回归测试。

覆盖已确定缺陷：
  verify_citations : 严格段落内完整摘录 / 无前缀回退 / 行首段号 / 精确 doc / src-dir 白名单 / --scan 文档归属
  split_claims     : 保留正文符号 / 结构异常非 0 / 引用关系定独从权 / 严格 JSON 核销
  scan_relevant_paras : 行首段号切分 / L 编号警示 / 严格 JSON 核销 / 纯数字关键词忽略
  diff_claims      : 严格解析 / ratio 非严格不判 same / 人工版本确认

运行：
  PYTHONDONTWRITEBYTECODE=1 /path/to/python3 tests/test_evidence.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
VERIFY = SCRIPTS / 'verify_citations.py'
SPLIT = SCRIPTS / 'split_claims.py'
SCAN = SCRIPTS / 'scan_relevant_paras.py'
DIFF = SCRIPTS / 'diff_claims.py'

APP_DOC = 'CN115842053A_说明书.md'
D1_DOC = 'D1_CN000000001A_说明书.md'

LONG_PARA = '本实施例中，所述传感器检测试剂容器的位置由控制单元根据温度信号和压力信号共同确定，以提高检测精度'

APP_TEXT = (
    '【0001】本发明提供一种传感器检测装置，包括壳体。\n'
    '【0002】所述传感器检测试剂容器的位置由控制单元确定。\n'
    '【0003】参见[0002]所述的检测方法，温度传感器采集温度数据。\n'
    '【0004】如[0099]所述，可采用替代方案。\n'
    f'【0005】{LONG_PARA}。\n'
)

D1_TEXT = (
    '# 【0001】对比文件公开了一种温度检测方法。\n'
    '### 【0002】所述温度传感器检测试剂容器的位置。\n'
    '［0003］全角段号段落，温度补偿单元。\n'
)

CLAIMS_TEXT = (
    '1. 一种传感器检测装置，其特征在于，包括壳体；所述壳体上设置有>5个通孔。\n'
    '2. 根据权利要求1所述的装置，其中|所述壳体为金属材质。\n'
)


def run(script, *args, cwd=None):
    env = dict(os.environ)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return subprocess.run([sys.executable, str(script), *args],
                          capture_output=True, text=True, cwd=cwd, env=env)


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


class EvidenceTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, text):
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8')
        return p

    def write_json(self, name, obj):
        return self.write(name, json.dumps(obj, ensure_ascii=False, indent=2))


class TestVerifyCitations(EvidenceTestBase):
    def setUp(self):
        super().setUp()
        self.app = self.write(APP_DOC, APP_TEXT)
        self.d1 = self.write(D1_DOC, D1_TEXT)
        self.out = self.dir / 'citations_verify.json'

    def verify(self, rows, *extra):
        cit = self.write_json('citations.json', rows)
        return run(VERIFY, str(cit), '--src-dir', str(self.dir), '--out', str(self.out), *extra)

    def one(self, doc, para, quote, *extra):
        return self.verify([{'doc': doc, 'para': para, 'quote': quote}], *extra)

    def status(self):
        return load(self.out)['results'][0]['status']

    def test_strict_full_quote_ok(self):
        r = self.one('CN115842053A_说明书', '0002',
                     '所述传感器检测试剂容器的位置由控制单元确定')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.status(), 'OK')

    def test_prefix_only_quote_fails(self):
        # 旧实现取前 25 字命中即放行；严格模式必须失败
        quote = LONG_PARA[:25] + '以及审查员从未记载的内容'
        r = self.one('CN115842053A_说明书', '0005', quote)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertEqual(self.status(), 'FAIL')
        self.assertIn('未完整出现', load(self.out)['results'][0]['reason'])

    def test_full_quote_in_para_ok_even_when_long(self):
        r = self.one('CN115842053A_说明书', '0005', LONG_PARA)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_empty_quote_fails(self):
        r = self.one('CN115842053A_说明书', '0002', '')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.status(), 'EMPTY_QUOTE')

    def test_missing_para_fails(self):
        r = self.one('CN115842053A_说明书', '', '所述传感器检测试剂容器的位置由控制单元确定')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.status(), 'PARA_MISSING_INPUT')

    def test_wrong_para_fails(self):
        r = self.one('CN115842053A_说明书', '0001',
                     '所述传感器检测试剂容器的位置由控制单元确定')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.status(), 'FAIL')

    def test_para_not_existing_fails(self):
        r = self.one('CN115842053A_说明书', '0077', '本发明提供一种传感器检测装置')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.status(), 'PARA_MISSING')

    def test_inline_crossref_is_not_a_paragraph(self):
        # [0099] 只出现在正文交叉引用中，不得被当作段落
        r = self.one('CN115842053A_说明书', '0099', '可采用替代方案')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.status(), 'PARA_MISSING')

    def test_cross_document_quote_fails(self):
        r = self.one('CN115842053A_说明书', '0002', '所述温度传感器检测试剂容器的位置')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.status(), 'FAIL')
        self.assertIn('hint', load(self.out)['results'][0])

    def test_doc_not_found_fails(self):
        r = self.one('CN999999999X_说明书', '0002', '本发明提供一种传感器检测装置')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.status(), 'DOC_NOT_FOUND')

    def test_fuzzy_doc_prefix_not_accepted(self):
        # 旧实现会包含匹配到 CN115842053A_说明书
        r = self.one('CN115842053', '0002', '所述传感器检测试剂容器的位置由控制单元确定')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.status(), 'DOC_NOT_FOUND')

    def test_doc_by_stem_accepted(self):
        r = self.one('CN115842053A_说明书', '0002',
                     '所述传感器检测试剂容器的位置由控制单元确定')
        self.assertEqual(r.returncode, 0)

    def test_doc_by_full_filename_accepted(self):
        r = self.one(APP_DOC, '0002', '所述传感器检测试剂容器的位置由控制单元确定')
        self.assertEqual(r.returncode, 0)

    def test_ambiguous_stem_rejected(self):
        self.write('dup.md', '【0001】内容甲。')
        self.write('dup.txt', '【0001】内容甲。')
        r = run(VERIFY, str(self.write_json('c2.json', [
            {'doc': 'dup', 'para': '0001', 'quote': '内容甲'}])),
            '--src', str(self.dir / 'dup.md'), '--src', str(self.dir / 'dup.txt'),
            '--out', str(self.out))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertEqual(self.status(), 'DOC_AMBIGUOUS')

    def test_md_heading_para_recognized(self):
        r = self.one('D1_CN000000001A_说明书', '0002', '所述温度传感器检测试剂容器的位置')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_fullwidth_para_recognized(self):
        r = self.one('D1_CN000000001A_说明书', '0003', '全角段号段落，温度补偿单元')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_duplicate_para_in_source_rejected(self):
        self.write('CN111111111A_说明书.md', '【0001】甲。\n【0001】乙。\n')
        r = self.one('CN111111111A_说明书', '0001', '甲')
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('段号重复', r.stderr)

    def test_src_dir_excludes_draft_sources(self):
        # 摘录只存在于本次起草的草稿里：草稿不是源文档，必须 FAIL
        self.write('草稿_分析.md', '【0002】本发明提供一种传感器检测装置，包括壳体。\n')
        r = self.one('CN115842053A_说明书', '0009', '本发明提供一种传感器检测装置，包括壳体')
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        rep = load(self.out)
        self.assertIn('草稿_分析.md', rep['summary']['src_dir_excluded'])
        self.assertEqual(rep['results'][0]['status'], 'PARA_MISSING')

    def test_src_dir_without_public_number_source_errors(self):
        d = self.dir / 'only_draft'
        d.mkdir()
        (d / '草稿.md').write_text('【0001】甲。', encoding='utf-8')
        cit = self.write_json('c3.json', [{'doc': '草稿', 'para': '0001', 'quote': '甲'}])
        r = run(VERIFY, str(cit), '--src-dir', str(d), '--out', str(self.out))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)

    def test_src_missing_file_errors(self):
        cit = self.write_json('c4.json', [{'doc': 'x', 'para': '0001', 'quote': '甲'}])
        r = run(VERIFY, str(cit), '--src', str(self.dir / 'nope.md'), '--out', str(self.out))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)

    def test_out_same_as_input_rejected(self):
        cit = self.write_json('c5.json', [{'doc': 'CN115842053A_说明书', 'para': '0001',
                                           'quote': '本发明提供一种传感器检测装置，包括壳体'}])
        r = run(VERIFY, str(cit), '--src-dir', str(self.dir), '--out', str(cit))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('拒绝覆盖输入', r.stderr)

    def test_bad_json_errors(self):
        bad = self.write('bad.json', '{not json')
        r = run(VERIFY, str(bad), '--src-dir', str(self.dir), '--out', str(self.out))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertNotIn('Traceback', r.stderr)

    def test_report_has_disclaimer(self):
        self.one('CN115842053A_说明书', '0002', '所述传感器检测试剂容器的位置由控制单元确定')
        rep = load(self.out)
        self.assertIn('不代表该引用在法律上支持待证事实', rep['disclaimer'])
        self.assertTrue(rep['strict'])

    def test_scan_plus_positional_rejected(self):
        cit = self.write_json('c6.json', [{'doc': 'x', 'para': '0001', 'quote': '甲'}])
        r = run(VERIFY, str(cit), '--scan', str(self.app), '--src-dir', str(self.dir),
                '--out', str(self.out))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)

    # ---- --scan 模式 ----

    def scan(self, text, *extra):
        p = self.write('分析.md', text)
        return run(VERIFY, '--scan', str(p), '--out', str(self.out), *extra)

    def test_scan_with_doc_token_ok(self):
        r = self.scan('## D1\nD1 [0002]：“所述温度传感器检测试剂容器的位置”\n',
                      '--src-dir', str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(load(self.out)['results'][0]['status'], 'OK')

    def test_scan_chinese_quotes_and_fullwidth_parens(self):
        r = self.scan('## D1\nD1 [0002]（说明书）：「所述温度传感器检测试剂容器的位置」\n',
                      '--src-dir', str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_scan_short_quote_ok(self):
        r = self.scan('D1 [0003]：“温度补偿单元”\n', '--src-dir', str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_scan_without_doc_token_multiple_sources_fails(self):
        r = self.scan('[0002]：“所述温度传感器检测试剂容器的位置”\n',
                      '--src-dir', str(self.dir))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertEqual(load(self.out)['results'][0]['status'], 'DOC_UNKNOWN')

    def test_scan_without_doc_token_single_source_ok(self):
        r = self.scan('[0002]：“所述温度传感器检测试剂容器的位置”\n', '--src', str(self.d1))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_scan_does_not_hunt_quote_in_other_doc(self):
        # 声明为 D1，但摘录只在 CN 文档里 → 必须失败，不得跨文档命中
        r = self.scan('D1 [0002]：“所述传感器检测试剂容器的位置由控制单元确定”\n',
                      '--src-dir', str(self.dir))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertEqual(load(self.out)['results'][0]['status'], 'FAIL')

    def test_scan_unparsed_citation_diagnosed(self):
        r = self.scan('D1 [0002]：“所述温度传感器检测试剂容器的位置”\n'
                      'D1 [0001]：「温度传感器\n检测温度」\n', '--src-dir', str(self.dir))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        rep = load(self.out)
        self.assertEqual(len(rep['diagnostics']), 1)
        self.assertEqual(rep['summary']['unparsed_citations'], 1)

    def test_scan_no_citation_errors(self):
        r = self.scan('本文件不含任何引用指纹。\n', '--src-dir', str(self.dir))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)

    def test_scan_ambiguous_public_number_fails(self):
        self.write('CN222222222B_说明书.md', '【0001】甲内容。\n')
        self.write('CN222222222B_权利要求.md', '1. 甲内容。\n')
        r = self.scan('CN222222222B [0001]：“甲内容”\n', '--src-dir', str(self.dir))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertEqual(load(self.out)['results'][0]['status'], 'DOC_AMBIGUOUS')

    # ---- 中文正文的文档标识（对比文件N / 原说明书）与 --alias / --default-doc ----

    def test_scan_cjk_token_resolved_by_d_prefix(self):
        # 「对比文件1」规范化为 D1，命中既有 D1_ 前缀约定，无需 --alias
        r = self.scan('对比文件1第[0002]段记载：“所述温度传感器检测试剂容器的位置”\n',
                      '--src-dir', str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rep = load(self.out)
        self.assertEqual(rep['results'][0]['status'], 'OK')
        self.assertEqual(rep['results'][0]['src'], D1_DOC)

    def test_scan_cjk_token_without_prefix_or_alias_refused(self):
        # 「对比文件2」既无 D2_ 源文件也未给 --alias → 拒绝，不得乱猜
        r = self.scan('对比文件2第[0002]段记载：“所述温度传感器检测试剂容器的位置”\n',
                      '--src-dir', str(self.dir))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertEqual(load(self.out)['results'][0]['status'], 'DOC_NOT_FOUND')

    def test_scan_cjk_token_unmatched_number_resolved_by_alias(self):
        self.write('CN555555555E_说明书.md', '【0042】甲内容。\n')
        r = self.scan('对比文件2第[0042]段记载：“甲内容”\n',
                      '--src-dir', str(self.dir), '--alias', 'D2=CN555555555E')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(load(self.out)['results'][0]['src'], 'CN555555555E_说明书.md')

    def test_scan_cjk_self_token_resolved_by_alias(self):
        r = self.scan('原说明书第[0002]段记载：“所述传感器检测试剂容器的位置由控制单元确定”\n',
                      '--src-dir', str(self.dir), '--alias', '本申请说明书=CN115842053A')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(load(self.out)['results'][0]['src'], APP_DOC)

    def test_scan_alias_narrows_family_by_para(self):
        # 同一公开号下并存 说明书/权利要求：四位数段号只落在说明书里，可据此收窄
        self.write('CN333333333C_说明书.md', '【0042】甲内容。\n')
        self.write('CN333333333C_权利要求.md', '1. 甲内容。\n')
        r = self.scan('对比文件1第[0042]段记载：“甲内容”\n',
                      '--src-dir', str(self.dir), '--alias', 'D1=CN333333333C')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(load(self.out)['results'][0]['src'], 'CN333333333C_说明书.md')

    def test_scan_alias_still_ambiguous_when_para_in_both(self):
        # 段号在两份同族文件里都存在 → 无法客观收窄，仍判歧义
        self.write('CN444444444D_说明书.md', '【0042】甲内容。\n')
        self.write('CN444444444D_权利要求.md', '【0042】甲内容。\n')
        r = self.scan('对比文件1第[0042]段记载：“甲内容”\n',
                      '--src-dir', str(self.dir), '--alias', 'D1=CN444444444D')
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertEqual(load(self.out)['results'][0]['status'], 'DOC_AMBIGUOUS')

    def test_scan_default_doc_only_when_no_token_and_recorded(self):
        # 无标识时用 --default-doc 兜底，且使用情况必须记入报告（不静默生效）
        r = self.scan('[0002]：“所述传感器检测试剂容器的位置由控制单元确定”\n',
                      '--src-dir', str(self.dir),
                      '--default-doc', 'CN115842053A_说明书')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rep = load(self.out)
        self.assertEqual(rep['results'][0]['src'], APP_DOC)
        self.assertEqual(rep['summary']['default_doc_used_for'], [1])

    def test_scan_default_doc_not_applied_when_token_present(self):
        # 正文已写「对比文件1」时，--default-doc 不得越权顶替（否则会把引证误判成本申请）
        r = self.scan('对比文件1第[0042]段记载：“甲内容”\n',
                      '--src-dir', str(self.dir),
                      '--alias', 'D1=CN1466709A',
                      '--default-doc', 'CN115842053A_说明书')
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        rep = load(self.out)
        self.assertEqual(rep['results'][0]['status'], 'DOC_NOT_FOUND')
        self.assertEqual(rep['summary']['default_doc_used_for'], [])

    def test_alias_bad_format_errors(self):
        r = self.scan('对比文件1 [0002]：“所述温度传感器检测试剂容器的位置”\n',
                      '--src-dir', str(self.dir), '--alias', 'NOPE')
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('--alias 格式', r.stderr)


class TestSplitClaims(EvidenceTestBase):
    def setUp(self):
        super().setUp()
        self.claims = self.write('CN115842053A_权利要求.md', CLAIMS_TEXT)

    def split(self, *extra, claims_path=None):
        return run(SPLIT, str(claims_path or self.claims), '--outdir', str(self.dir), *extra)

    def features(self):
        p = self.dir / 'CN115842053A_权利要求_features.json'
        if not p.exists():
            self.split()
        return load(p)

    def all_ids(self):
        return [f['id'] for c in self.features() for f in c['features']]

    def full_check(self):
        rows = []
        for c in self.features():
            for f in c['features']:
                rows.append({'id': f['id'], 'status': 'mapped',
                             'reason': '已比对', 'location': '<分析>①特征对比表'})
        return rows

    def test_body_symbols_preserved(self):
        r = self.split()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        texts = [f['text'] for c in self.features() for f in c['features']]
        self.assertTrue(any('>5个通孔' in t for t in texts), texts)
        self.assertTrue(any('其中|所述壳体' in t for t in texts), texts)

    def test_first_claim_independent_no_characterizing_heuristic(self):
        self.split()
        c1 = self.features()[0]
        self.assertEqual(c1['role'], 'independent')
        self.assertIn('机械判定', c1['role_basis'])

    def test_dependent_detected_by_reference(self):
        self.split()
        c2 = self.features()[1]
        self.assertEqual(c2['role'], 'dependent')
        self.assertEqual(c2['refs'], [1])

    def test_characterizing_feature_no_longer_means_independent(self):
        self.write('X_权利要求.md', '1. 一种装置，其特征在于包括A。\n'
                                    '2. 一种装置，其特征在于包括B。\n')
        r = self.split(claims_path=self.dir / 'X_权利要求.md')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        feats = load(self.dir / 'X_权利要求_features.json')
        self.assertEqual(feats[0]['role'], 'independent')
        self.assertEqual(feats[1]['role'], 'unknown')
        self.assertIn('人工确认', feats[1]['role_basis'])

    def test_range_reference_expanded(self):
        self.write('Y_权利要求.md',
                   '1. 一种方法，包括A。\n'
                   '2. 一种方法，包括B。\n'
                   '3. 根据权利要求1或2所述的方法，包括C。\n')
        r = self.split(claims_path=self.dir / 'Y_权利要求.md')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        feats = load(self.dir / 'Y_权利要求_features.json')
        self.assertEqual(feats[2]['refs'], [1, 2])
        self.assertEqual(feats[2]['role'], 'dependent')

    def test_duplicate_claim_number_errors(self):
        self.write('X_权利要求.md', '1. 一种装置，包括A。\n1. 另一种装置，包括B。\n')
        r = self.split(claims_path=self.dir / 'X_权利要求.md')
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('重复', r.stderr)

    def test_descending_order_errors(self):
        self.write('X_权利要求.md', '2. 根据权利要求1所述的装置。\n1. 一种装置。\n')
        r = self.split(claims_path=self.dir / 'X_权利要求.md')
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('倒序', r.stderr)

    def test_unbalanced_open_bracket_errors(self):
        self.write('X_权利要求.md', '1. 一种装置（包括壳体；\n')
        r = self.split(claims_path=self.dir / 'X_权利要求.md')
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('未闭合', r.stderr)

    def test_unbalanced_close_bracket_errors(self):
        self.write('X_权利要求.md', '1. 一种装置）包括壳体。\n')
        r = self.split(claims_path=self.dir / 'X_权利要求.md')
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('未配对', r.stderr)

    def test_reference_to_missing_claim_errors(self):
        self.write('X_权利要求.md', '1. 根据权利要求9所述的装置。\n')
        r = self.split(claims_path=self.dir / 'X_权利要求.md')
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('不存在的权项', r.stderr)

    def test_self_reference_errors(self):
        self.write('X_权利要求.md', '1. 一种装置。\n2. 根据权利要求2所述的装置。\n')
        r = self.split(claims_path=self.dir / 'X_权利要求.md')
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('引用自身', r.stderr)

    def test_ledger_has_no_emoji_and_states_limits(self):
        self.split()
        ledger = (self.dir / 'CN115842053A_权利要求_ledger.md').read_text(encoding='utf-8')
        for ch in ('\u2705', '\u274c'):
            self.assertNotIn(ch, ledger)
        self.assertIn('不等于实质论证充分', ledger)
        self.assertIn('不自动免除比较', ledger)

    def test_check_mapped_all_ok(self):
        chk = self.write_json('cov.json', self.full_check())
        r = self.split('--check', str(chk))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_check_missing_feature_exit1(self):
        rows = self.full_check()[:-1]
        chk = self.write_json('cov.json', rows)
        r = self.split('--check', str(chk))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertIn('UNCOVERED', r.stdout)

    def test_check_empty_array_exit1(self):
        chk = self.write_json('cov.json', [])
        r = self.split('--check', str(chk))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)

    def test_check_excluded_is_recorded_but_not_exempt(self):
        rows = self.full_check()
        rows[1] = {'id': rows[1]['id'], 'status': 'excluded',
                   'reason': '与本案争议特征无关（待人工确认）', 'location': ''}
        chk = self.write_json('cov.json', rows)
        r = self.split('--check', str(chk))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertIn('未自动免除比较', r.stdout)

    def test_check_duplicate_id_errors(self):
        rows = self.full_check()
        rows.append(dict(rows[0]))
        r = self.split('--check', str(self.write_json('cov.json', rows)))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('重复', r.stderr)

    def test_check_unknown_id_errors(self):
        rows = self.full_check() + [{'id': 'C9-F9', 'status': 'mapped',
                                     'reason': 'r', 'location': 'l'}]
        r = self.split('--check', str(self.write_json('cov.json', rows)))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('未知特征 id', r.stderr)

    def test_check_missing_reason_errors(self):
        rows = self.full_check()
        rows[0] = {'id': rows[0]['id'], 'status': 'mapped', 'location': 'l'}
        r = self.split('--check', str(self.write_json('cov.json', rows)))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('reason', r.stderr)

    def test_check_mapped_missing_location_errors(self):
        rows = self.full_check()
        rows[0] = {'id': rows[0]['id'], 'status': 'mapped', 'reason': 'r'}
        r = self.split('--check', str(self.write_json('cov.json', rows)))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('location', r.stderr)

    def test_check_bad_status_errors(self):
        rows = self.full_check()
        rows[0]['status'] = 'done'
        r = self.split('--check', str(self.write_json('cov.json', rows)))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('status 非法', r.stderr)

    def test_check_empty_id_errors(self):
        rows = self.full_check() + [{'id': '', 'status': 'mapped',
                                     'reason': 'r', 'location': 'l'}]
        r = self.split('--check', str(self.write_json('cov.json', rows)))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)

    def test_check_markdown_input_rejected(self):
        chk = self.write('cov.md', '[0001] 已比对\n')
        r = self.split('--check', str(chk))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('JSON', r.stderr)

    def test_check_output_path_collision_rejected(self):
        chk = self.write('CN115842053A_权利要求_ledger.md', '[]')
        r = self.split('--check', str(chk))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('拒绝覆盖输入', r.stderr)

    def test_missing_input_file_errors(self):
        r = self.split(claims_path=self.dir / 'nope.md')
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertNotIn('Traceback', r.stderr)

    def test_unparsable_claims_errors(self):
        self.write('X_权利要求.md', '这里没有任何权项标记。\n')
        r = self.split(claims_path=self.dir / 'X_权利要求.md')
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)


class TestScanRelevantParas(EvidenceTestBase):
    def setUp(self):
        super().setUp()
        self.doc = self.write('D1_CN000000001A_说明书.md',
                              '【0001】温度传感器检测温度。\n'
                              '【0002】参见[0001]，壳体为金属。\n'
                              '【0003】温度补偿单元与控制器连接。\n')

    def scan(self, *extra, doc=None):
        return run(SCAN, str(doc or self.doc), '--keywords', '温度',
                   '--outdir', str(self.dir), *extra)

    def hits(self):
        return load(self.dir / 'D1_CN000000001A_说明书_relevant_paras.json')

    def test_line_start_split_ignores_inline_crossref(self):
        r = self.scan()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rep = self.hits()
        self.assertEqual(rep['paragraphs'], 3)
        self.assertEqual([h['para'] for h in rep['hits']], ['0001', '0003'])
        self.assertEqual(rep['numbering'], 'para')

    def test_no_para_number_uses_l_numbering_with_warning(self):
        doc = self.write('D2_CN000000002A_说明书.md', '温度传感器检测温度。\n\n另一段内容。\n')
        r = self.scan(doc=doc)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rep = load(self.dir / 'D2_CN000000002A_说明书_relevant_paras.json')
        self.assertEqual(rep['numbering'], 'L')
        self.assertTrue(rep['warnings'])
        self.assertEqual([h['para'] for h in rep['hits']], ['L0001'])
        self.assertIn('警示', r.stderr)

    def test_numeric_keyword_ignored(self):
        r = run(SCAN, str(self.doc), '--keywords', '123', '--outdir', str(self.dir))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)

    def test_numeric_keyword_dropped_but_cjk_kept(self):
        r = run(SCAN, str(self.doc), '--keywords', '123,温度', '--outdir', str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.hits()['keywords'], ['温度'])

    def test_katakana_keyword_not_dropped(self):
        # 片假名关键词（如「タッチパネル」）曾被误判纯符号而忽略——189734 案实测发现
        r = run(SCAN, str(self.doc), '--keywords', 'タッチパネル,温度',
                '--outdir', str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.hits()['keywords'], ['タッチパネル', '温度'])
        self.assertNotIn('忽略纯数字/纯符号关键词', r.stderr)

    def test_hiragana_keyword_not_dropped(self):
        r = run(SCAN, str(self.doc), '--keywords', 'たいおう',
                '--outdir', str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.hits()['keywords'], ['たいおう'])

    def test_duplicate_para_in_source_errors(self):
        doc = self.write('D3_CN000000003A_说明书.md', '【0001】甲。\n【0001】乙。\n')
        r = self.scan(doc=doc)
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('段号重复', r.stderr)

    def test_disclaimer_present(self):
        self.scan()
        rep = self.hits()
        self.assertIn('不等于该段落与争议无关', rep['disclaimer'])
        self.assertIn('不证明阅读/检索充分性', rep['disclaimer'])

    def test_ledger_has_no_emoji(self):
        self.scan()
        ledger = (self.dir / 'D1_CN000000001A_说明书_relevant_paras.md').read_text(encoding='utf-8')
        for ch in ('\u2705', '\u274c'):
            self.assertNotIn(ch, ledger)

    def check(self, rows, *extra, doc=None):
        chk = self.write_json('coverage.json', rows)
        return run(SCAN, str(doc or self.doc), '--keywords', '温度',
                   '--outdir', str(self.dir), '--check', str(chk), *extra)

    def test_check_all_handled_ok(self):
        r = self.check([
            {'doc': 'D1_CN000000001A_说明书', 'para': '0001', 'status': 'cited',
             'reason': '用作反向教导论证', 'location': '<分析>②'},
            {'doc': 'D1_CN000000001A_说明书.md', 'para': '0003', 'status': 'irrelevant',
             'reason': '仅提及温度补偿，与技术问题无关', 'location': '<分析>②备注'},
        ])
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_check_missing_hit_exit1(self):
        r = self.check([
            {'doc': 'D1_CN000000001A_说明书', 'para': '0001', 'status': 'cited',
             'reason': 'r', 'location': 'l'},
        ])
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertIn('UNCOVERED', r.stdout)

    def test_check_wrong_doc_errors(self):
        r = self.check([
            {'doc': 'D9_其他文件', 'para': '0001', 'status': 'cited',
             'reason': 'r', 'location': 'l'},
        ])
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('与本次扫描文档不符', r.stderr)

    def test_check_duplicate_para_errors(self):
        r = self.check([
            {'doc': 'D1_CN000000001A_说明书', 'para': '0001', 'status': 'cited',
             'reason': 'r', 'location': 'l'},
            {'doc': 'D1_CN000000001A_说明书', 'para': '0001', 'status': 'irrelevant',
             'reason': 'r', 'location': 'l'},
        ])
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('重复', r.stderr)

    def test_check_para_not_hit_errors(self):
        r = self.check([
            {'doc': 'D1_CN000000001A_说明书', 'para': '0002', 'status': 'cited',
             'reason': 'r', 'location': 'l'},
        ])
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('未命中本次扫描结果', r.stderr)

    def test_check_missing_reason_errors(self):
        r = self.check([
            {'doc': 'D1_CN000000001A_说明书', 'para': '0001', 'status': 'cited',
             'location': 'l'},
        ])
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('reason', r.stderr)

    def test_check_missing_location_errors(self):
        r = self.check([
            {'doc': 'D1_CN000000001A_说明书', 'para': '0001', 'status': 'cited',
             'reason': 'r'},
        ])
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('location', r.stderr)

    def test_check_bad_status_errors(self):
        r = self.check([
            {'doc': 'D1_CN000000001A_说明书', 'para': '0001', 'status': 'ok',
             'reason': 'r', 'location': 'l'},
        ])
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('status 非法', r.stderr)

    def test_check_bare_para_number_text_rejected(self):
        chk = self.write('coverage.md', '[0001] 已处理\n[0003] 已处理\n')
        r = run(SCAN, str(self.doc), '--keywords', '温度', '--outdir', str(self.dir),
                '--check', str(chk))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('JSON', r.stderr)

    def test_check_output_path_collision_rejected(self):
        chk = self.write('D1_CN000000001A_说明书_relevant_paras.md', '[]')
        r = run(SCAN, str(self.doc), '--keywords', '温度', '--outdir', str(self.dir),
                '--check', str(chk))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('拒绝覆盖输入', r.stderr)

    def test_missing_input_errors(self):
        r = run(SCAN, str(self.dir / 'nope.md'), '--keywords', '温度',
                '--outdir', str(self.dir))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertNotIn('Traceback', r.stderr)


class TestDiffClaims(EvidenceTestBase):
    def setUp(self):
        super().setUp()
        self.a = self.write('patsnap.md', '1. 一种传感器检测装置，包括壳体。\n'
                                          '2. 根据权利要求1所述的装置，其中壳体为金属。\n')
        self.b = self.write('user.md', '1. 一种传感器检测装置，包括壳体。\n'
                                       '2. 根据权利要求1所述的装置，其中壳体为金属。\n')
        self.out = self.dir / 'claims_diff.json'

    def diff(self, *extra, a=None, b=None):
        return run(DIFF, str(a or self.a), str(b or self.b),
                   '--out', str(self.out), *extra)

    def test_identical_is_verified(self):
        r = self.diff()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rep = load(self.out)
        self.assertTrue(rep['summary']['verified'])
        self.assertTrue(rep['summary']['strict_mode'])
        self.assertFalse(rep['summary']['manual_confirmation_required'])
        self.assertTrue(all(x['verdict'] == 'same' for x in rep['results']))

    def test_difference_exits_1_with_manual_confirmation(self):
        b = self.write('user2.md', '1. 一种传感器检测装置，包括外壳。\n'
                                   '2. 根据权利要求1所述的装置，其中壳体为金属。\n')
        r = self.diff(b=b)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        rep = load(self.out)
        self.assertEqual(rep['results'][0]['verdict'], 'diff')
        self.assertTrue(rep['summary']['manual_confirmation_required'])
        self.assertIn('人工版本确认', rep['rule'])

    def test_missing_claim_only_in_user(self):
        b = self.write('user3.md', '1. 一种传感器检测装置，包括壳体。\n'
                                   '2. 根据权利要求1所述的装置，其中壳体为金属。\n'
                                   '3. 根据权利要求1所述的装置，其中壳体为塑料。\n')
        r = self.diff(b=b)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        verdicts = {x['claim']: x['verdict'] for x in load(self.out)['results']}
        self.assertEqual(verdicts[3], 'only_in_user')

    def test_nonstrict_ratio_never_returns_same(self):
        b = self.write('user4.md', '1. 一种传感器检测装置，包括壳体和盖板。\n'
                                   '2. 根据权利要求1所述的装置，其中壳体为金属。\n')
        r = self.diff('--ratio', '0.8', b=b)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        rep = load(self.out)
        self.assertFalse(rep['summary']['verified'])
        self.assertFalse(rep['summary']['strict_mode'])
        self.assertNotIn('same', {x['verdict'] for x in rep['results']})
        self.assertIn('near_same', {x['verdict'] for x in rep['results']})

    def test_nonstrict_ratio_on_identical_still_not_verified(self):
        r = self.diff('--ratio', '0.98')
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        rep = load(self.out)
        self.assertNotIn('same', {x['verdict'] for x in rep['results']})
        self.assertIn('same_unverified', {x['verdict'] for x in rep['results']})
        self.assertFalse(rep['summary']['verified'])

    def test_invalid_ratio_errors(self):
        for bad in ('1.5', '0', '-0.2'):
            r = self.diff('--ratio', bad)
            self.assertEqual(r.returncode, 2, r.stderr + r.stdout)

    def test_structural_anomaly_errors(self):
        a = self.write('bad_patsnap.md', '1. 一种装置。\n1. 另一种装置。\n')
        r = self.diff(a=a)
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('结构异常', r.stderr)

    def test_same_file_rejected(self):
        r = run(DIFF, str(self.a), str(self.a), '--out', str(self.out))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)

    def test_out_same_as_input_rejected(self):
        r = run(DIFF, str(self.a), str(self.b), '--out', str(self.a))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn('拒绝覆盖输入', r.stderr)

    def test_missing_file_errors(self):
        r = run(DIFF, str(self.a), str(self.dir / 'nope.md'), '--out', str(self.out))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertNotIn('Traceback', r.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)

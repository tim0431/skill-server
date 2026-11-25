#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_regressions_20261122.py — 2026-11-22 代码审查（Blocker B1–B5 / Should S1–S6）回归测试。

每条用例对应审查报告中的一个已确证缺陷，用「改前必红、改后必绿」的最小输入锁定行为：

  B1 patent_api.strip_html  正文交叉引用（参见[0023]）不产生段落、不切断所在段
  B2 verify_citations       行首段号识别全角空格 U+3000 / NBSP 缩进
  B3 split_claims           带 BOM 的权利要求书不丢权项
  B4 split_claims           「权利要求1、3」不被展开成区间；「1、2或3」不丢号
  B5 map_paragraphs         零相似度段落不被强行配对（unmapped 安全网保留）
  S1 verify_citations       引文正文里的「本申请」不抢下一个引用的归属
  S2 verify_citations       绝对/相对路径指向同一文件时去重，不报 DOC_AMBIGUOUS
  S3 patent_api             同族 schema 异常抛 ApiError，不降级为「无同族」
  S4 split_claims           ledger 单元格折叠换行并转义竖线
  S5 extract_numbers        号码标准化后再做双源比对
  S6 extract_numbers        连字符书写式公开号（JP2015-173787A）不漏抽

运行：
  PYTHONDONTWRITEBYTECODE=1 python3 tests/test_regressions_20261122.py
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import patent_api  # noqa: E402
import extract_numbers  # noqa: E402
import map_paragraphs  # noqa: E402
import split_claims  # noqa: E402
import verify_citations  # noqa: E402


class StripHtmlTests(unittest.TestCase):
    """B1：段号断行只发生在行首或句读之后。"""

    def test_inline_cross_reference_does_not_split_paragraph(self):
        md = patent_api.strip_html('\n[0002] 如上述段落[0001]所述，壳体为金属。')
        paras, dups = verify_citations.parse_source(md)
        self.assertEqual(dups, [])
        self.assertIn('段落[0001]所述', paras[2]['norm'])

    def test_no_duplicate_para_number_created(self):
        md = patent_api.strip_html('[0001] 甲。参见[0001]。')
        _, dups = verify_citations.parse_source(md)
        self.assertEqual(dups, [])

    def test_block_tags_still_split_paragraphs(self):
        md = patent_api.strip_html('<div>[0001] 甲为铝。</div><p>[0002] 乙为铜。</p>')
        paras, dups = verify_citations.parse_source(md)
        self.assertEqual(sorted(paras), [1, 2])
        self.assertEqual(dups, [])


class FullWidthIndentTests(unittest.TestCase):
    """B2：全角空格 / NBSP 缩进的段号必须被识别为真实段落。"""

    SRC = '[0022] 甲。\n\u3000[0023] 乙为铝合金。\n[0024] 丙。'

    def test_full_width_indented_marker_is_paragraph_start(self):
        paras, dups = verify_citations.parse_source(self.SRC)
        self.assertEqual(sorted(paras), [22, 23, 24])
        self.assertEqual(dups, [])

    def test_quote_not_attributed_to_previous_paragraph(self):
        paras, _ = verify_citations.parse_source(self.SRC)
        self.assertFalse(verify_citations.quote_in_para('乙为铝合金', paras[22]))
        self.assertTrue(verify_citations.quote_in_para('乙为铝合金', paras[23]))

    def test_nbsp_indent_also_recognized(self):
        paras, _ = verify_citations.parse_source('[0001] 甲。\n\u00a0[0002] 乙。')
        self.assertEqual(sorted(paras), [1, 2])


class BomClaimsTests(unittest.TestCase):
    """B3：带 BOM 的稿件不得少解析独权。"""

    TEXT = ('1. 一种装置，包括壳体。\n\n2. 一种方法，包括步骤A。\n\n'
            '3. 一种设备，包括权利要求1的装置。')

    def _claims(self, encoding):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'claims.md'
            path.write_text(self.TEXT, encoding=encoding)
            return [n for n, _ in split_claims.parse_claims(split_claims.read_text(path))]

    def test_bom_and_plain_parse_identically(self):
        self.assertEqual(self._claims('utf-8'), [1, 2, 3])
        self.assertEqual(self._claims('utf-8-sig'), [1, 2, 3])


class RefParsingTests(unittest.TestCase):
    """B4：区间符与列举符语义分离。"""

    def test_enumeration_not_expanded_to_range(self):
        self.assertEqual(split_claims.extract_refs('如权利要求1、3所述')[0], [1, 3])

    def test_multi_level_enumeration_keeps_last(self):
        self.assertEqual(split_claims.extract_refs('根据权利要求1、2或3所述')[0], [1, 2, 3])

    def test_range_still_expands(self):
        self.assertEqual(split_claims.extract_refs('如权利要求1-3任一项所述')[0], [1, 2, 3])

    def test_no_phantom_missing_claim(self):
        """权项只有 1/3/4 时，旧逻辑把「1、3」展开成 1,2,3，会凭虚造的「2」报错。"""
        claims = [(1, '一种装置，其特征在于包括壳体。'),
                  (3, '根据权利要求1所述的装置，其特征在于…'),
                  (4, '根据权利要求1、3所述的装置，其特征在于…')]
        built = split_claims.build(claims)
        self.assertEqual(built[2]['refs'], [1, 3])
        for c in built:
            self.assertEqual(c['issues'], [], c)


class ZeroSimilarityAlignTests(unittest.TestCase):
    """B5：无任何锚点证据的两段不得被配对。"""

    def test_zero_shared_anchors_leaves_unmapped(self):
        cn = [(f'000{i}', t) for i, t in enumerate(
            ['甲乙丙', '丁戊己', '庚辛壬', '癸子丑', '寅卯辰'], 1)]
        jp = [('0001', 'かきく'), ('0002', 'けこさ')]
        cn_to_jp, _, records, _, unmapped_jp = map_paragraphs.build_map(
            cn, jp, map_paragraphs.align(cn, jp))
        self.assertEqual(records, [])
        self.assertEqual(cn_to_jp, {})
        self.assertEqual(unmapped_jp, ['0001', '0002'])


class DocAttributionTests(unittest.TestCase):
    """S1：引号内的文字不参与归属判断。"""

    TEXT = ('对比文件1（CN111111A）第[0054]段记载："本申请说明书中所称的装置包括壳体"。'
            '第[0060]段记载："壳体为铝合金"。')
    SRCS = [Path('CN111111A_说明书.md'), Path('CN222222A_说明书.md')]

    def test_quote_body_does_not_hijack_next_citation(self):
        cache = {}
        cites, _ = verify_citations.scan_citations(self.TEXT)
        self.assertEqual([c['para'] for c in cites], ['0054', '0060'])
        for c in cites:
            token = verify_citations.infer_doc_token(self.TEXT, c['start'], self.SRCS)
            self.assertNotEqual(token, '本申请说明书')
            path, _, why = verify_citations.resolve_token(token, self.SRCS,
                                                          c['para'], cache)
            self.assertEqual(why, '')  # '' = 唯一解析成功
            self.assertEqual(path.name, 'CN111111A_说明书.md')


class SourceDedupeTests(unittest.TestCase):
    """S2：同一文件的绝对/相对路径只收录一次。"""

    def test_abs_and_rel_path_not_duplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'CN1234567A_说明书.md'
            path.write_text('[0001] 甲。', encoding='utf-8')
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                files, _ = verify_citations.collect_sources(
                    mock.Mock(src=[str(path)], src_dir='.'))
            finally:
                os.chdir(cwd)
        self.assertEqual(len(files), 1)


class FamilySchemaTests(unittest.TestCase):
    """S3：schema 异常必须报错，不得静默降级为「无同族」。"""

    def _fetch(self, payload):
        with mock.patch.object(patent_api, '_request', return_value=payload):
            return patent_api.fetch_family_members('p1')

    def test_multiple_entries_rejected(self):
        payload = {'data': [{'patent_family': {'simple_family': []}},
                            {'patent_family': {'simple_family': []}}]}
        with self.assertRaises(patent_api.ApiError):
            self._fetch(payload)

    def test_unknown_schema_rejected(self):
        with self.assertRaises(patent_api.ApiError):
            self._fetch({'data': [{'patent_family': {'family_simple': []}}]})

    def test_wrong_field_type_rejected(self):
        with self.assertRaises(patent_api.ApiError):
            self._fetch({'data': [{'patent_family': {'simple_family': 'x'}}]})

    def test_genuinely_empty_family_returns_empty_list(self):
        self.assertEqual(
            self._fetch({'data': [{'patent_family': {'simple_family': []}}]}), [])


class LedgerCellTests(unittest.TestCase):
    """S4：ledger 单元格不得撑破表体。"""

    def test_newline_and_pipe_do_not_break_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'claims.md'
            src.write_text('1. 一种装置，包括壳体，\n所述壳体为金属。\n'
                           '2. 根据权利要求1所述的装置，其特征在于|分隔|符号。',
                           encoding='utf-8')
            proc = subprocess.run([sys.executable, str(SCRIPTS / 'split_claims.py'), str(src)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            ledger = (Path(tmp) / 'claims_ledger.md').read_text(encoding='utf-8')
        for line in ledger.splitlines():
            if line.startswith('| C'):
                # 只按未转义的竖线切列；转义的 \| 属于单元格内容
                cells = re.split(r'(?<!\\)\|', line)
                self.assertEqual(len(cells), 10, line)
        self.assertIn(r'\|分隔\|', ledger)  # 单元格内竖线已转义，未撑破列


class NumberNormalizationTests(unittest.TestCase):
    """S5/S6：书写式公开号的抽取与标准化比对。"""

    OA = ('申请号：202211064502.1\n引用下列对比文件\n'
          '| 编号 | 对比文件 |\n|---|---|\n| 1 | US2019372306A1 |\n| 2 | JP2015-173787A |\n'
          '审查的结论性意见\n对比文件1（US20190372306A1）、对比文件2（JP2015173787A）公开了…')

    def test_hyphen_written_number_extracted(self):
        refs = extract_numbers.analyze(self.OA)['references']
        self.assertIn('JP2015173787A', refs['from_table'])
        self.assertIn('JP2015-173787A -> JP2015173787A', refs['jp_written_normalized'])

    def test_same_number_in_two_forms_cross_verified(self):
        refs = extract_numbers.analyze(self.OA)['references']
        self.assertTrue(refs['cross_verified'])
        self.assertEqual(refs['only_in_table'], [])
        self.assertEqual(refs['only_in_body'], [])


if __name__ == '__main__':
    unittest.main(verbosity=1)

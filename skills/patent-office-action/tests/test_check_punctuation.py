#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_check_punctuation.py — 标点合规检查器（GB/T 15834—2011）回归测试。

覆盖 H1–H10 硬伤规则、W1–W3 提示规则、自动放行例外（小数点／时刻／文献号／判例号）、
退出码、--only 过滤、--out 拒绝覆盖、JSON 结构。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'scripts' / 'check_punctuation.py'


def run(text, *args):
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / 'draft.md'
        p.write_text(text, encoding='utf-8')
        proc = subprocess.run([sys.executable, str(SCRIPT), str(p), *args],
                              capture_output=True, text=True)
    return proc.returncode, proc.stdout, proc.stderr


def rules(text, *args):
    code, out, _ = run(text, '--json', *args)
    return code, {f['rule'] for f in json.loads(out)['findings']}


class HardRuleTests(unittest.TestCase):
    def test_h1_half_width_comma(self):
        code, rs = rules('对比文件1公开了壳体,以及载置部。\n')
        self.assertIn('H1', rs)
        self.assertEqual(code, 1)

    def test_h1_half_width_period(self):
        _, rs = rules('对比文件1公开了壳体。\n申请人认为该段公开了载置部.\n')
        self.assertIn('H1', rs)

    def test_h2_half_width_paren_with_chinese(self):
        _, rs = rules('申请人(以下简称申请人)认为该段未公开。\n')
        self.assertIn('H2', rs)

    def test_h3_duplicated_period(self):
        _, rs = rules('该段未公开载置部。。\n')
        self.assertIn('H3', rs)

    def test_h3_mixed_terminators(self):
        _, rs = rules('该段未公开载置部，。\n')
        self.assertIn('H3', rs)

    def test_h4_three_dots(self):
        _, rs = rules('对比文件1记载了壳体...以及载置部。\n')
        self.assertIn('H4', rs)

    def test_h4_single_ellipsis_char(self):
        _, rs = rules('对比文件1记载了壳体…以及载置部。\n')
        self.assertIn('H4', rs)

    def test_h5_numeric_range(self):
        _, rs = rules('含量为3-5年，理由是……。\n')
        self.assertIn('H5', rs)

    def test_h5_year_range(self):
        _, rs = rules('行动计划（2013-2015年）已经完成……。\n')
        self.assertIn('H5', rs)

    def test_h5_year_range_reported_once(self):
        code, out, _ = run('行动计划（2013-2015年）已经完成……。\n', '--json')
        hits = [f for f in json.loads(out)['findings'] if f['rule'] == 'H5']
        self.assertEqual(len(hits), 1)

    def test_h6_enumeration_between_book_titles(self):
        _, rs = rules('《专利法》、《专利法实施细则》均有规定。\n')
        self.assertIn('H6', rs)

    def test_h6_enumeration_between_quotes(self):
        _, rs = rules('所谓“载置”、“固定”两个用语含义不同。\n')
        self.assertIn('H6', rs)

    def test_h7_arabic_ordinal_with_dunhao(self):
        _, rs = rules('1、本申请权利要求1具备创造性。\n')
        self.assertIn('H7', rs)

    def test_h8_chinese_ordinal_with_comma(self):
        _, rs = rules('一，关于对比文件1的认定。\n')
        self.assertIn('H8', rs)

    def test_h9_same_form_nested_paren(self):
        _, rs = rules('（责任单位：各镇（街道））\n')
        self.assertIn('H9', rs)

    def test_h10_unbalanced_quote(self):
        _, rs = rules('申请人认为“载置部未公开。\n')
        self.assertIn('H10', rs)


class ExemptionTests(unittest.TestCase):
    """标准允许或行业惯例的写法不得误报。"""

    def test_decimal_point_allowed(self):
        _, rs = rules('含量为3.5重量份，温度为25.0℃。\n')
        self.assertNotIn('H1', rs)

    def test_clock_time_allowed(self):
        _, rs = rules('会议定于9:30开始，请准时参加。\n')
        self.assertNotIn('H1', rs)

    def test_patent_number_allowed(self):
        _, rs = rules('对比文件1为US2019/0372306A1，公开日为2019年。\n')
        self.assertNotIn('H1', rs)

    def test_case_number_paren_allowed(self):
        _, rs = rules('参见(2021)最高法知行终83号判决。\n')
        self.assertNotIn('H2', rs)

    def test_full_ellipsis_allowed(self):
        _, rs = rules('对比文件1记载了「载置部」……等内容。\n')
        self.assertNotIn('H4', rs)

    def test_correct_ordinals_allowed(self):
        _, rs = rules('一、关于对比文件1\n\n（一）区别特征\n\n1.第一项限定\n\n（1）具体而言\n')
        self.assertFalse({'H7', 'H8'} & rs)

    def test_arabic_ordinal_foot_dot_not_half_width_period(self):
        """「1.」是标准要求的序次语下脚点，不得按半角句号误报。"""
        _, rs = rules('1.第一项限定为载置部。\n')
        self.assertNotIn('H1', rs)

    def test_latin_ordinal_foot_dot_not_half_width_period(self):
        _, rs = rules('A.基于说明书第[0031]段对权利要求1进行限定。\n')
        self.assertNotIn('H1', rs)

    def test_indented_continuation_not_flagged_w1(self):
        """缩进的续行不是新段落，不该要求句号。"""
        _, rs = rules('申请人认为，对比文件1未公开载置部，\n          亦未公开相应的固定关系。\n')
        self.assertNotIn('W1', rs)


class WarnRuleTests(unittest.TestCase):
    def test_w1_missing_period(self):
        code, rs = rules('对比文件1公开了壳体以及载置部\n')
        self.assertIn('W1', rs)
        self.assertEqual(code, 0)  # 提示不改变退出码

    def test_w2_space_between_han_and_digit(self):
        _, rs = rules('第 0054 段记载了上述内容。\n')
        self.assertIn('W2', rs)

    def test_w3_latin_ordinal_with_dunhao(self):
        _, rs = rules('A、基于说明书第[0031]段对权利要求1进行限定。\n')
        self.assertIn('W3', rs)


class CliTests(unittest.TestCase):
    def test_clean_draft_exit_zero(self):
        code, out, _ = run('# 意见陈述书\n\n申请人认为，对比文件1未公开载置部。\n')
        self.assertEqual(code, 0)
        self.assertIn('未发现标点形式问题', out)

    def test_missing_file_exit_two(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), '/nonexistent/x.md'],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn('不存在', proc.stderr)

    def test_only_filter(self):
        text = '对比文件1公开了壳体,以及载置部...\n'
        _, out, _ = run(text, '--json', '--only', 'H4')
        findings = json.loads(out)['findings']
        self.assertTrue(findings)
        self.assertEqual({f['rule'] for f in findings}, {'H4'})

    def test_out_refuses_overwrite_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'draft.md'
            p.write_text('对比文件1公开了壳体,以及载置部。\n', encoding='utf-8')
            proc = subprocess.run([sys.executable, str(SCRIPT), str(p), '--out', str(p)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertIn('拒绝覆盖', proc.stderr)

    def test_json_structure(self):
        code, out, _ = run('对比文件1公开了壳体,以及载置部。\n', '--json')
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertIn('hard', data)
        self.assertTrue(data['findings'][0]['basis'])


if __name__ == '__main__':
    unittest.main(verbosity=1)

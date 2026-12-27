#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_check_amendments.py — 权利要求修改防呆与审漏从权检查器回归测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'scripts' / 'check_amendments.py'


def run_cli(claims_text, oa_text=None, stmt_text=None, extra_args=()):
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        cf = tp / 'claims.md'
        cf.write_text(claims_text, encoding='utf-8')
        cmd = [sys.executable, str(SCRIPT), str(cf)]
        if oa_text is not None:
            of = tp / 'oa.md'
            of.write_text(oa_text, encoding='utf-8')
            cmd += ['--oa', str(of)]
        if stmt_text is not None:
            sf = tp / 'stmt.md'
            sf.write_text(stmt_text, encoding='utf-8')
            cmd += ['--statement', str(sf)]
        cmd += list(extra_args)
        proc = subprocess.run(cmd, capture_output=True, text=True)
        return proc.returncode, proc.stdout, proc.stderr


class TestCheckAmendments(unittest.TestCase):
    def test_clean_claims_pass(self):
        claims = (
            '1. 一种密封阀，包括阀体、阀芯和密封圈。\n'
            '2. 根据权利要求1所述的密封阀，其特征在于，所述密封圈为氟橡胶圈。\n'
            '3. 根据权利要求1或2中任一项所述的密封阀，其特征在于，所述阀体设有导流槽。\n'
        )
        code, out, _ = run_cli(claims, extra_args=['--json'])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data['summary']['hard'], 0)
        self.assertEqual(data['summary']['warn'], 0)

    def test_multi_dep_citing_multi_dep(self):
        claims = (
            '1. 一种装置，包括底座。\n'
            '2. 根据权利要求1所述的装置，还包括支架。\n'
            '3. 根据权利要求1或2所述的装置，还包括盖板。\n'
            '4. 根据权利要求2或3中任一项所述的装置，还包括锁扣。\n'
        )
        code, out, _ = run_cli(claims, extra_args=['--json'])
        self.assertEqual(code, 1)
        data = json.loads(out)
        rules = {f['rule'] for f in data['findings']}
        self.assertIn('A1', rules)

    def test_non_alternative_citation(self):
        claims = (
            '1. 一种方法，包括步骤S1。\n'
            '2. 根据权利要求1所述的方法，还包括步骤S2。\n'
            '3. 根据权利要求1和2所述的方法，还包括步骤S3。\n'
        )
        code, out, _ = run_cli(claims, extra_args=['--json'])
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertTrue(any(f['rule'] == 'A1' and f['name'] == '非择一引用' for f in data['findings']))

    def test_bad_or_forward_reference(self):
        claims = (
            '1. 一种装置，包括壳体。\n'
            '2. 根据权利要求5所述的装置，还包括按钮。\n'
        )
        code, out, _ = run_cli(claims, extra_args=['--json'])
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertTrue(any(f['rule'] == 'A2_BAD_REF' for f in data['findings']))

    def test_antecedent_warning(self):
        claims = (
            '1. 一种装置，包括壳体。\n'
            '2. 根据权利要求1所述的装置，其特征在于，所述压力传感器位于壳体顶部。\n'
        )
        code, out, _ = run_cli(claims, extra_args=['--json'])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(any(f['rule'] == 'A2_ANTECEDENT' and '压力传感器' in f['snippet'] for f in data['findings']))

    def test_long_chemical_term_drift(self):
        claims = (
            '1. 一种涂料，包括二乙基膦酸酯化合物。\n'
            '2. 根据权利要求1所述的涂料，其特征在于，所述二乙基膦酯化合物占5%。\n'
        )
        code, out, _ = run_cli(claims, extra_args=['--json'])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(any(f['rule'] == 'A3_TERM_DRIFT' for f in data['findings']))

    def test_unsynced_amendment_hard(self):
        claims = (
            '1. 一种泵，包括泵壳和叶轮。\n'
            '2. 根据权利要求1所述的泵，其特征在于，还包括止回阀。\n'
        )
        stmt = '本次修改中，申请人已在权利要求1中新增了「双层隔热衬套」特征。'
        code, out, _ = run_cli(claims, stmt_text=stmt, extra_args=['--json'])
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertTrue(any(f['rule'] == 'A4_UNSYNCED_AMEND' and f['level'] == 'hard' for f in data['findings']))

    def test_synced_amendment_passes(self):
        claims = (
            '1. 一种泵，包括泵壳、叶轮和双层隔热衬套。\n'
        )
        stmt = '本次修改中，申请人已在权利要求1中新增了「双层隔热衬套」特征。'
        code, out, _ = run_cli(claims, stmt_text=stmt, extra_args=['--json'])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertFalse(any(f['rule'] == 'A4_UNSYNCED_AMEND' for f in data['findings']))

    def test_unreviewed_claims_scan(self):
        claims = (
            '1. 一种阀，包括阀体。\n'
            '2. 根据权利要求1所述的阀，还包括弹簧。\n'
            '3. 根据权利要求1所述的阀，还包括传感器。\n'
            '4. 根据权利要求3所述的阀，还包括报警灯。\n'
        )
        oa = '审查意见指出：权利要求1-3不具备专利法第22条第3款规定的创造性。'
        code, out, _ = run_cli(claims, oa_text=oa, extra_args=['--json'])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data['unreviewed_claims'], [4])
        self.assertTrue(any(f['rule'] == 'U1_UNREVIEWED' for f in data['findings']))

    def test_refuse_overwrite_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            cf = Path(tmp) / 'claims.md'
            cf.write_text('1. 一种装置。\n', encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), str(cf), '--out', str(cf)],
                capture_output=True, text=True
            )
            self.assertEqual(proc.returncode, 2)


if __name__ == '__main__':
    unittest.main()

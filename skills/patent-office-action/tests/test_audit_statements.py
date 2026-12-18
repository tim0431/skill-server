#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_audit_statements.py — 陈述层审计器（audit_statements.py）回归测试。

覆盖：超载词三硬类、推理步、主体错位、段号缺失、主体未声明、换词（同长度同位置
一字之差）、自行扩展（修饰词＋原文术语）、术语锁定表、跨词拼接与陈述语汇的抑制、
退出码与 JSON 结构、拒绝覆盖源文件。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
SCRIPT = SCRIPTS / 'audit_statements.py'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import audit_statements as audit_mod  # noqa: E402

D1 = """[0054] 壳体上设有载置部，所述载置部支承基板。所述壳体为矩形箱体。
[0055] 所述载置部相对于所述壳体固定。
[0060] 控制部检测温度信号。控制部调节风量。
"""

APP = """[0031] 本申请通过一个传感器同时实现三种功能。
[0032] 所述传感器检测试剂容器的位置。
"""


def run(args, cwd=None):
    proc = subprocess.run([sys.executable, str(SCRIPT)] + args,
                          capture_output=True, text=True, cwd=cwd)
    return proc.returncode, proc.stdout, proc.stderr


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.d1 = self.dir / 'd1.md'
        self.app = self.dir / 'app.md'
        self.d1.write_text(D1, encoding='utf-8')
        self.app.write_text(APP, encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def statements(self, *lines, name='stmt.md'):
        p = self.dir / name
        p.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return str(p)

    def audit(self, *lines, extra=()):
        path = self.statements(*lines)
        return run(['--statements', path,
                    '--src', f'D1={self.d1}', '--src', f'本申请={self.app}',
                    '--json', *extra])


class TriggerTests(Base):
    def test_overreach_exclusive_word(self):
        code, out, _ = self.audit('- [D1|0054] 对比文件1仅公开了壳体。')
        data = json.loads(out)
        kinds = [f['kind'] for f in data['rows'][0]['findings']]
        self.assertIn('OVERREACH', kinds)
        self.assertEqual(code, 1)

    def test_no_overreach_when_word_in_paragraph(self):
        code, out, _ = self.audit(
            '- [本申请|0031] 本申请通过一个传感器同时实现三种功能。')
        data = json.loads(out)
        kinds = [f['kind'] for f in data['rows'][0]['findings']]
        self.assertNotIn('OVERREACH', kinds)
        self.assertEqual(code, 0)

    def test_quantity_word_from_other_document_flagged(self):
        """「三种」只有本申请有，却写进对 D1 的陈述——必须报。"""
        code, out, _ = self.audit('- [D1|0054] 对比文件1通过三种方式载置基板。')
        data = json.loads(out)
        kinds = [f['kind'] for f in data['rows'][0]['findings']]
        self.assertIn('OVERREACH', kinds)
        detail = ' '.join(f['detail'] for f in data['rows'][0]['findings'])
        self.assertIn('本申请', detail)
        self.assertEqual(code, 1)

    def test_reason_step_required_not_hard(self):
        code, out, _ = self.audit('- [D1|0060] 控制部响应于温度信号调节风量。')
        data = json.loads(out)
        kinds = [f['kind'] for f in data['rows'][0]['findings']]
        self.assertIn('REASON_STEP_REQUIRED', kinds)
        self.assertEqual(code, 0)

    def test_subject_mismatch_when_word_elsewhere_in_same_doc(self):
        code, out, _ = self.audit('- [D1|0054] 载置部仅设于箱体上，只承载一件基板。')
        data = json.loads(out)
        rows = data['rows'][0]['findings']
        self.assertTrue(rows)
        self.assertIn('仅', [f['trigger'] for f in rows])


class StructureTests(Base):
    def test_para_missing_is_hard(self):
        code, out, _ = self.audit('- [D1|0057] 对比文件1记载了风机。')
        data = json.loads(out)
        self.assertEqual(data['rows'][0]['findings'][0]['kind'], 'PARA_MISSING')
        self.assertEqual(code, 1)

    def test_subject_unknown_is_hard(self):
        code, out, _ = self.audit('- [D2|0054] 对比文件2记载了壳体。')
        data = json.loads(out)
        self.assertEqual(data['rows'][0]['findings'][0]['kind'], 'SUBJECT_UNKNOWN')
        self.assertEqual(code, 1)

    def test_full_width_para_number(self):
        code, out, _ = self.audit('- [D1|００５４] 所述载置部相对于所述壳体固定。')
        data = json.loads(out)
        self.assertEqual(data['rows'][0]['findings'], [])
        self.assertEqual(code, 0)

    def test_inline_marker_in_draft_mode(self):
        path = self.dir / 'draft.md'
        path.write_text('申请人认为，[D1|0054] 所述壳体为矩形箱体。另见下文。\n',
                        encoding='utf-8')
        code, out, _ = run(['--draft', str(path), '--src', f'D1={self.d1}', '--json'])
        data = json.loads(out)
        self.assertEqual(data['statements'], 1)
        self.assertEqual(code, 0)


class TermTests(Base):
    def test_swap_two_char_term_flagged(self):
        """原文稳定用「载置」，草稿系统性写成「放置」——必须报换词。"""
        code, out, _ = self.audit(
            '- [D1|0054] 壳体上放置基板。',
            '- [D1|0055] 所述放置部固定于所述壳体。')
        data = json.loads(out)
        kinds = [f['kind'] for f in data['rows'][0]['findings']]
        self.assertIn('TERM_SUSPECT', kinds)
        detail = ' '.join(f['detail'] for f in data['rows'][0]['findings'])
        self.assertIn('载置', detail)
        self.assertEqual(code, 1)

    def test_single_two_char_occurrence_not_flagged_as_swap(self):
        code, out, _ = self.audit('- [D1|0054] 壳体上放置基板。')
        data = json.loads(out)
        kinds = [f['kind'] for f in data['rows'][0]['findings']]
        self.assertNotIn('TERM_SUSPECT', kinds)

    def test_expansion_with_modifier(self):
        code, out, _ = self.audit('- [D1|0054] 对比文件1的金属壳体上设有载置部。')
        data = json.loads(out)
        kinds = [f['kind'] for f in data['rows'][0]['findings']]
        self.assertIn('EXPAND', kinds)
        detail = ' '.join(f['detail'] for f in data['rows'][0]['findings'])
        self.assertIn('金属', detail)

    def test_plain_paraphrase_without_new_terms_is_clean(self):
        code, out, _ = self.audit('- [D1|0054] 所述载置部支承基板，所述壳体为矩形箱体。')
        data = json.loads(out)
        self.assertEqual(data['rows'][0]['findings'], [])
        self.assertEqual(code, 0)

    def test_meta_words_not_reported(self):
        """「对比文件」「记载」等陈述语汇在对比文件正文中不存在，也不该报换词。"""
        code, out, _ = self.audit('- [D1|0054] 对比文件1记载了载置部支承基板。')
        data = json.loads(out)
        triggers = [f['trigger'] for f in data['rows'][0]['findings']]
        for meta in ('对比文件', '记载', '文件', '对比'):
            self.assertNotIn(meta, triggers)

    def test_syllable_splice_not_reported(self):
        """「了壳」「体的」这类跨词拼接不得进入报告。"""
        code, out, _ = self.audit('- [D1|0054] 对比文件1记载了壳体的载置结构。')
        data = json.loads(out)
        triggers = [f['trigger'] for f in data['rows'][0]['findings']]
        for bad in ('了壳', '体的', '壳体的', '了壳体', '的载'):
            self.assertNotIn(bad, triggers)

    def test_lock_violation(self):
        terms = self.dir / 'terms.json'
        terms.write_text(json.dumps([{'source': '载置', 'forbid': ['放置']}],
                                    ensure_ascii=False), encoding='utf-8')
        path = self.statements('- [D1|0054] 壳体上放置基板。')
        code, out, _ = run(['--statements', path, '--src', f'D1={self.d1}',
                            '--src', f'本申请={self.app}', '--terms', str(terms), '--json'])
        data = json.loads(out)
        kinds = [f['kind'] for f in data['rows'][0]['findings']]
        self.assertIn('LOCK_VIOLATION', kinds)
        self.assertEqual(code, 1)

    def test_systematic_three_char_swap_flagged(self):
        """系统性换词（原文「注塑成型」→ 草稿「注射成型」×2）必须报。"""
        src = self.dir / 'd2.md'
        src.write_text('[0010] 所述风扇通过注塑成型制造。所述注塑成型为常见工艺。\n',
                       encoding='utf-8')
        path = self.statements('- [D2|0010] 该部件通过注射成型制造。',
                               '- [D2|0010] 注射成型为常见工艺。', name='s2.md')
        code, out, _ = run(['--statements', path, '--src', f'D2={src}', '--json'])
        data = json.loads(out)
        kinds = [f['kind'] for f in data['rows'][0]['findings']]
        self.assertIn('TERM_SUSPECT', kinds)
        self.assertIn('注塑成型',
                      ' '.join(f['detail'] for f in data['rows'][0]['findings']))
        self.assertEqual(code, 1)

    def test_single_occurrence_three_char_swap_not_flagged(self):
        """单次出现多为跨词拼接，不判换词（单次漂移由锁定表与角色C 兜）。"""
        src = self.dir / 'd2.md'
        src.write_text('[0010] 所述风扇通过注塑成型制造。所述注塑成型为常见工艺。\n',
                       encoding='utf-8')
        path = self.statements('- [D2|0010] 该部件通过注射成型制造。', name='s3.md')
        code, out, _ = run(['--statements', path, '--src', f'D2={src}', '--json'])
        data = json.loads(out)
        kinds = [f['kind'] for f in data['rows'][0]['findings']]
        self.assertNotIn('TERM_SUSPECT', kinds)

    def test_duplicate_findings_merged(self):
        """同一触发词重复出现只报一次，避免同一问题铺满全篇。"""
        path = self.statements('- [D1|0054] 对比文件1仅公开了壳体。',
                               '- [D1|0055] 对比文件1仅公开了载置部。')
        code, out, _ = run(['--statements', path, '--src', f'D1={self.d1}', '--json'])
        data = json.loads(out)
        hits = [f for r in data['rows'] for f in r['findings'] if f['trigger'] == '仅']
        self.assertEqual(len(hits), 1)
        self.assertEqual(data['duplicate_occurrrences'], 1)

    def test_japanese_source_rejected(self):
        """日文原文上与中文草稿比对会整篇误报，须直接拒绝并提示改用中文译本。"""
        jp = self.dir / 'jp.md'
        jp.write_text('[0001] 本発明は、軸流ファンに関するものである。\n'
                      '[0002] 前記ファンはシュラウドに取り付けられる。\n', encoding='utf-8')
        path = self.statements('- [D1|0001] 对比文件1公开了一种轴流风扇。')
        code, out, err = run(['--statements', path, '--src', f'D1={jp}'])
        self.assertEqual(code, 2)
        self.assertIn('日文', err)
        self.assertIn('中文译文', err)


class CliTests(Base):
    def test_missing_statements_returns_2(self):
        code, out, err = run(['--src', f'D1={self.d1}'])
        self.assertEqual(code, 2)
        self.assertIn('--statements', err)

    def test_bad_src_format_returns_2(self):
        path = self.statements('- [D1|0054] 甲。')
        code, out, err = run(['--statements', path, '--src', 'no-equals-sign'])
        self.assertEqual(code, 2)
        self.assertIn('标签=路径', err)

    def test_missing_src_file_returns_2(self):
        path = self.statements('- [D1|0054] 甲。')
        code, out, err = run(['--statements', path, '--src', f'D1={self.dir}/nope.md'])
        self.assertEqual(code, 2)
        self.assertIn('不存在', err)

    def test_no_statement_parsed_returns_2(self):
        p = self.dir / 'empty.md'
        p.write_text('# 只有标题\n', encoding='utf-8')
        code, out, err = run(['--statements', str(p), '--src', f'D1={self.d1}'])
        self.assertEqual(code, 2)
        self.assertIn('未解析到任何陈述', err)

    def test_out_written_and_refuses_source_overwrite(self):
        path = self.statements('- [D1|0054] 仅公开了壳体。')
        outpath = self.dir / 'audit.md'
        code, out, err = run(['--statements', path, '--src', f'D1={self.d1}',
                              '--out', str(outpath)])
        self.assertEqual(code, 1)
        self.assertTrue(outpath.is_file())
        self.assertIn('陈述层审计报告', outpath.read_text(encoding='utf-8'))

        code2, out2, err2 = run(['--statements', path, '--src', f'D1={self.d1}',
                                 '--out', str(self.d1)])
        self.assertEqual(code2, 2)
        self.assertIn('拒绝覆盖', err2)

    def test_unseen_off_by_default_on(self):
        stmt = '- [D1|0054] 对比文件1记载了载置部支承基板。'
        path = self.statements(stmt)
        _, out1, _ = run(['--statements', path, '--src', f'D1={self.d1}'])
        self.assertNotIn('未登录术语候选', out1)
        _, out2, _ = run(['--statements', path, '--src', f'D1={self.d1}', '--unseen'])
        self.assertIn('未登录术语候选', out2)


class UnitTests(unittest.TestCase):
    def test_termish_filters_meta_and_function_chars(self):
        self.assertFalse(audit_mod.termish('了壳'))
        self.assertFalse(audit_mod.termish('体的载'))
        self.assertFalse(audit_mod.termish('对比文件'))
        self.assertFalse(audit_mod.termish('记载'))
        self.assertTrue(audit_mod.termish('载置部'))
        self.assertTrue(audit_mod.termish('壳体'))

    def test_variant_index_finds_one_char_difference(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'd.md'
            p.write_text('[0001] 载置部支承基板，所述载置部固定。\n', encoding='utf-8')
            doc = audit_mod.SourceDoc('D1', p)
        self.assertIn('载置部', doc.variants('放置部'))
        self.assertNotIn('载置部', doc.variants('载置板板'))

    def test_ngrams_normalize_full_width(self):
        grams = audit_mod.all_ngrams('载置部')
        self.assertIn('载置', grams)
        self.assertEqual(grams, audit_mod.all_ngrams('载置部'))


if __name__ == '__main__':
    unittest.main(verbosity=1)

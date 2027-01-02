#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for proofread_editor.py."""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
import zipfile
from xml.etree import ElementTree as ET

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import proofread_editor as pe  # noqa: E402


def _build_rich_docx(path: pathlib.Path) -> None:
    """Build a DOCX with split runs, standalone 【0024】 heading, subscripts (Si3N4),
    an embedded drawing node, a table, and claims.
    """
    doc_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{pe.W_NS}">
  <w:body>
    <w:p><w:r><w:t>[文件名]说明书</w:t></w:r></w:p>
    <w:p><w:r><w:t>[发明名称]半导体存储装置</w:t></w:r></w:p>
    <w:p><w:r><w:t>技术领域</w:t></w:r></w:p>
    <w:p><w:r><w:t>【0001】</w:t></w:r></w:p>
    <w:p>
      <w:r><w:t>本公开涉及包含Si</w:t></w:r>
      <w:r><w:rPr><w:vertAlign w:val="subscript"/></w:rPr><w:t>3</w:t></w:r>
      <w:r><w:t>N</w:t></w:r>
      <w:r><w:rPr><w:vertAlign w:val="subscript"/></w:rPr><w:t>4</w:t></w:r>
      <w:r><w:t>绝缘膜的</w:t></w:r>
      <w:r><w:t>成为</w:t></w:r>
      <w:r><w:t>发泡成型品的装置。</w:t></w:r>
      <w:r><w:drawing><w:blipMock id="img1"/></w:drawing></w:r>
    </w:p>
    <w:p><w:r><w:t>具体实施方式</w:t></w:r></w:p>
    <w:p><w:r><w:t>【0024】</w:t></w:r></w:p>
    <w:p>
      <w:r><w:t>垂直扫描电</w:t></w:r>
      <w:r><w:t>路323向像素信号处理电路325输出电压信号。</w:t></w:r>
    </w:p>
    <w:p><w:r><w:t>[文件名]权利要求书</w:t></w:r></w:p>
    <w:p><w:r><w:t>[权利要求1]</w:t></w:r></w:p>
    <w:p><w:r><w:t>一种半导体存储装置，包括照射第一所述光脉冲的光源。</w:t></w:r></w:p>
    <w:p><w:r><w:t>[文件名]摘要</w:t></w:r></w:p>
    <w:p><w:r><w:t>提供一种半导体存储装置。</w:t></w:r></w:p>
  </w:body>
</w:document>"""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", rels_xml.encode("utf-8"))
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))


class TestProofreadEditor(unittest.TestCase):
    def test_run_preserving_patch_keeps_subscripts_and_drawings(self):
        review_data = {
            "case_no": "235999",
            "sections": [
                {
                    "id": "spec",
                    "title": "说明书校对",
                    "paragraphs": [
                        {
                            "para_no": 1,
                            "original": "【0001】本開示は…発泡成形品とする。",
                            "translation": "【0001】本公开涉及包含Si₃N₄绝缘膜的成为发泡成型品的装置。",
                            "issues": [
                                {
                                    "issue_id": "SP001",
                                    "type": "术语漂移",
                                    "bucket_title": "高影响 · 高确信",
                                    "src_text": "発泡成形品とする",
                                    "src_hl": ["とする"],
                                    "trans_text": "成为发泡成型品",
                                    "replacements": [{"old": "成为", "new": "形成"}],
                                    "suggestion": "「成为」改为「形成」",
                                }
                            ],
                        },
                        {
                            "para_no": 24,
                            "original": "【0024】垂直走査回路323は…出力させる。",
                            "translation": "【0024】垂直扫描电路323向像素信号处理电路325输出电压信号。",
                            "issues": [
                                {
                                    "issue_id": "SP024",
                                    "type": "漏译",
                                    "bucket_title": "高影响 · 高确信",
                                    "src_text": "出力させる",
                                    "trans_text": "垂直扫描电路323向像素信号处理电路325输出电压信号。",
                                    "replacements": [{"old": "垂直扫描电路323向", "new": "垂直扫描电路323使像素电路321向"}],
                                }
                            ],
                        },
                    ],
                },
                {
                    "id": "claims",
                    "title": "权利要求书校对",
                    "claims": [
                        {
                            "claim_no": 1,
                            "text": "1. 半導体記憶装置…",
                            "translation": "1. 一种半导体存储装置，包括照射第一所述光脉冲的光源。",
                            "issues": [
                                {
                                    "issue_id": "CL001",
                                    "type": "中文语体与格式",
                                    "bucket_title": "高影响 · 中确信",
                                    "trans_text": "照射第一所述光脉冲",
                                    "replacements": [{"old": "第一所述", "new": "所述第一"}],
                                }
                            ],
                        }
                    ],
                },
            ],
        }
        state = {
            "decisions": {
                "id:SP001": "adopted",
                "id:SP024": "adopted",
                "id:CL001": "adopted",
            },
            "custom_texts": {},
            "para_overrides": {},
        }

        mod_blocks, adopted_recs = pe.apply_decisions_to_review_data(review_data, state)
        self.assertEqual(len(mod_blocks), 3)
        self.assertEqual(len(adopted_recs), 3)

        with tempfile.TemporaryDirectory() as td:
            src_docx = pathlib.Path(td) / "src.docx"
            dst_docx = pathlib.Path(td) / "dst.docx"
            _build_rich_docx(src_docx)
            stats = pe.patch_docx_preserving_runs(src_docx, dst_docx, mod_blocks)
            self.assertEqual(stats["unmatched"], [])
            self.assertEqual(stats["applied_hunks"], 3)

            with zipfile.ZipFile(dst_docx, "r") as zf:
                xml_out = zf.read("word/document.xml").decode("utf-8")

            root = ET.fromstring(xml_out)
            full_plain = "\n".join(pe._build_p_views(p)[0] for p in root.iter(f"{pe._W}p"))
            full_subsup = "\n".join(pe._build_p_views(p)[2] for p in root.iter(f"{pe._W}p"))

            # Verify all 3 edits applied across split runs & separate 【NNNN】 paragraphs
            self.assertIn("形成发泡成型品", full_plain)
            self.assertNotIn("成为发泡成型品", full_plain)
            self.assertIn("垂直扫描电路323使像素电路321向像素信号处理电路325", full_plain)
            self.assertIn("照射所述第一光脉冲", full_plain)

            # Verify Si₃N₄ subscript runs AND embedded <w:drawing> survived untouched!
            self.assertIn("Si₃N₄", full_subsup)
            self.assertIn("blipMock", xml_out)

        # Verify memory extraction
        mem_items = pe.extract_memory_items_from_adopted(adopted_recs, mod_blocks, has_case=True, feedback_mod=None)
        term_items = [m for m in mem_items if m["kind"] == "term"]
        self.assertTrue(any(m["source"] == "とする" and m["target"] == "形成" for m in term_items))

    def test_global_replaces_compose_with_cards_and_scopes(self):
        review_data = {
            "case_no": "236001",
            "sections": [
                {
                    "id": "spec",
                    "title": "说明书校对",
                    "paragraphs": [
                        {
                            "para_no": 1,
                            "original": "【0001】…",
                            "translation": "【0001】本公开涉及包含Si₃N₄绝缘膜的成为发泡成型品的半导体存储装置。",
                            "issues": [
                                {
                                    "issue_id": "SP001",
                                    "type": "术语漂移",
                                    "bucket_title": "高影响 · 高确信",
                                    "trans_text": "成为发泡成型品",
                                    "replacements": [{"old": "成为", "new": "形成"}],
                                }
                            ],
                        },
                        {
                            "para_no": 24,
                            "original": "【0024】垂直走査回路…",
                            "translation": "【0024】垂直扫描电路323向像素信号处理电路325输出电压信号。",
                            "issues": [],
                        },
                        {
                            "para_no": 25,
                            "original": "【0025】座席に配置…",
                            "translation": "【0025】配置于座椅，而非片材。",
                            "issues": [],
                        },
                        {
                            "para_no": 26,
                            "original": "【0026】シートに配置…",
                            "translation": "【0026】配置于座椅以及靠垫。",
                            "issues": [],
                        },
                    ],
                },
                {
                    "id": "claims",
                    "title": "权利要求书校对",
                    "claims": [
                        {
                            "claim_no": 1,
                            "text": "1. …",
                            "translation": "1. 一种半导体存储装置，包括照射第一所述光脉冲的光源。",
                            "issues": [],
                        }
                    ],
                },
            ],
        }
        state = {
            "decisions": {"id:SP001": "adopted"},
            "custom_texts": {},
            "para_overrides": {},
            "global_replaces": [
                {"find": "半导体存储装置", "replace": "半导体存储器", "scope": "all"},
                {"src_terms": ["シート"], "trg_terms": ["座椅"], "mode": "replace", "replace": "片材"},
                {"trg_terms": ["电压信号"], "mode": "prepend", "replace": "检测"},
                {"find": "光源", "replace": "激光光源", "scope": "claim"},
            ],
        }
        mod_blocks, adopted_recs = pe.apply_decisions_to_review_data(review_data, state)
        by_key = {b["loc_key"]: b["final_trans"] for b in mod_blocks}
        self.assertIn("形成发泡成型品的半导体存储器", by_key["spec:1"])
        self.assertIn("输出检测电压信号", by_key["spec:24"])
        self.assertNotIn("spec:25", by_key)  # 【0025】 original has 座席 (not シート), so 座椅 stays untouched!
        self.assertEqual("【0026】配置于片材以及靠垫。", by_key["spec:26"])  # 【0026】 original has シート, so 座椅 -> 片材!
        self.assertIn("一种半导体存储器，包括照射第一所述光脉冲的激光光源", by_key["claim:1"])

        mem_items = pe.extract_memory_items_from_adopted(
            adopted_recs, mod_blocks, has_case=True, feedback_mod=None, global_replaces=state["global_replaces"]
        )
        self.assertTrue(any("「半导体存储装置」统一改为「半导体存储器」" in m.get("text", "") for m in mem_items))
        self.assertTrue(any(m.get("kind") == "term" and m.get("source") == "シート" and m.get("target") == "片材" for m in mem_items))

        # Also test DOCX patching with dense adjacent terms + title/abstract + superstring replacement ("装置" -> "微型装置")
        with tempfile.TemporaryDirectory() as td:
            src_docx = pathlib.Path(td) / "src.docx"
            dst_docx = pathlib.Path(td) / "dst.docx"
            _build_rich_docx(src_docx)
            gr_super = [
                {"find": "半导体存储装置", "replace": "半导体存储器", "scope": "all"},
                {"find": "电路", "replace": "控制电路", "scope": "spec"},
            ]
            pe.patch_docx_preserving_runs(src_docx, dst_docx, mod_blocks, global_replaces=gr_super)
            with zipfile.ZipFile(dst_docx, "r") as zf:
                xml_out = zf.read("word/document.xml").decode("utf-8")
            root = ET.fromstring(xml_out)
            full_plain = "\n".join(pe._build_p_views(p)[0] for p in root.iter(f"{pe._W}p"))
            full_subsup = "\n".join(pe._build_p_views(p)[2] for p in root.iter(f"{pe._W}p"))
            self.assertNotIn("半导体存储装置", full_plain)  # replaced even in [发明名称] and 摘要!
            self.assertIn("[发明名称]半导体存储器", full_plain)
            self.assertIn("垂直扫描控制电路323向像素信号处理控制电路325", full_plain)
            self.assertIn("Si₃N₄", full_subsup)


if __name__ == "__main__":
    unittest.main()

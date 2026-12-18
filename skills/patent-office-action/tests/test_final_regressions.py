"""Final review regressions. All fixtures are synthetic; no network access."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_citations as vc
import patent_api as api
import map_paragraphs as mapping


class FinalRegressions(unittest.TestCase):
    def test_inline_reference_is_not_erased_to_create_false_quote(self):
        paras, _ = vc.parse_source("[0001]甲参见[0023]乙")
        self.assertFalse(vc.quote_in_para("甲参见乙", paras[1]))
        self.assertTrue(vc.quote_in_para("甲参见[0023]乙", paras[1]))

    def test_bad_first_search_item_is_rejected(self):
        with self.assertRaises(api.ApiError):
            api._select_single([None, {"pn": "CN123456789A", "patent_id": "p1"}])

    def test_same_id_with_different_publication_is_ambiguous(self):
        with self.assertRaises(api.InputError):
            api._select_single([
                {"pn": "CN123456789A", "patent_id": "p1"},
                {"pn": "CN123456789B", "patent_id": "p1"},
            ])

    def test_ref_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(api.InputError):
                api.validate_ref(d)

    def test_multiple_fulltext_blocks_not_silently_truncated(self):
        response = {"data": [{"description": [{"text": "first"}, {"text": "second"}]}]}
        with patch.object(api, "_request", return_value=response):
            with self.assertRaises(api.ApiError):
                api.fetch_description("p1")

    def test_multiple_documents_rejected(self):
        with patch.object(api, "_request", return_value={"data": [{}, {}]}):
            with self.assertRaises(api.ApiError):
                api.fetch_description("p1")

    def test_language_on_inner_entry_preserved(self):
        response = {"data": [{"description": [{"text": "正文", "language": "zh"}]}]}
        with patch.object(api, "_request", return_value=response):
            self.assertEqual(api.fetch_description("p1"), ("正文", "zh"))

    def test_mapping_does_not_overwrite_source(self):
        with tempfile.TemporaryDirectory() as d:
            cn = Path(d) / "paragraph_map.md"
            jp = Path(d) / "jp.md"
            cn.write_text("[0001] alpha 12", encoding="utf-8")
            jp.write_text("【0001】 alpha 12", encoding="utf-8")
            before = cn.read_bytes()
            self.assertNotEqual(mapping.main([str(cn), str(jp), "--outdir", d]), 0)
            self.assertEqual(cn.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

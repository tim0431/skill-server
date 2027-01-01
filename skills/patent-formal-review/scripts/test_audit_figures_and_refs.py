#!/usr/bin/env python3
"""Unit tests for audit_figures_and_refs.py."""

from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_figures_and_refs as afr  # noqa: E402


def _make_minimal_docx(path: Path, paragraphs: list[str]) -> None:
    body_xml = "".join(
        f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))


class TestAuditFiguresAndRefs(unittest.TestCase):
    def test_d13_similar_modifier_caught_and_benign_abbrev_suppressed(self):
        text = """
【附图说明】
【0010】图1是整体结构图。
【0011】图2是判断部示意图。
【具体实施方式】
【0020】数据包接收部10接收外部数据包，并将数据送至同车判断部40。
【0021】接收部10还连接至驱动装置20，该装置20输出驱动力。
【0022】重合度判断部41计算重合度，但在异常情况下重合度判断部40输出结果。
【附图标记说明】
【0090】10：数据包接收部；20：驱动装置；40：同车判断部；41：重合度判断部
"""
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "spec.txt"
            fp.write_text(text, encoding="utf-8")
            rep = afr.audit_files([fp])

        d13 = {x["numeral"]: x for x in rep["references"]["d13_same_num_diff_names"]}
        # 40 -> 同车判断部 vs 重合度判断部 MUST be caught
        self.assertIn("40", d13)
        part_names_40 = {p["name"] for p in d13["40"]["distinct_parts"]}
        self.assertIn("同车判断部", part_names_40)
        self.assertIn("重合度判断部", part_names_40)
        # 10 (数据包接收部 vs 接收部) and 20 (驱动装置 vs 装置) are benign abbreviations
        self.assertNotIn("10", d13)
        self.assertNotIn("20", d13)

        # D12: 重合度判断部 -> {41, 40} MUST be caught
        d12 = {x["part_name"]: x for x in rep["references"]["d12_same_name_diff_nums"]}
        self.assertIn("重合度判断部", d12)
        nums = {n["numeral"] for n in d12["重合度判断部"]["numerals"]}
        self.assertEqual(nums, {"40", "41"})

    def test_d12_island_typo_and_subnumeral_family(self):
        text = """
【附图说明】
【0005】图1是示意图。
【具体实施方式】
【0010】冷却基板30设置在底座上。冷却基板30具有散热槽。
【0011】冷却基板30连接散热片50a和散热片50b，散热片50覆盖顶部。
【0012】冷却基板30固定于外壳，且冷却基板31与底板接触。
【附图标记说明】
【0030】30：冷却基板；50：散热片
"""
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "spec.txt"
            fp.write_text(text, encoding="utf-8")
            rep = afr.audit_files([fp])

        d12 = {x["part_name"]: x for x in rep["references"]["d12_same_name_diff_nums"]}
        self.assertIn("冷却基板", d12)
        self.assertTrue(d12["冷却基板"]["is_island_typo_suspect"])
        # 散热片 -> {50, 50a, 50b} shares base family 50 -> NOT D12 conflict
        self.assertNotIn("散热片", d12)

    def test_figure_reconciliation_and_subfig_parent(self):
        text = """
【附图说明】
【0010】图1是正视图。
【0011】图2是侧视图。
【0012】图3是俯视图。
【0013】图5是局部放大图。
【0014】图8A是第一状态图。
【0015】图8B是第二状态图。
【具体实施方式】
【0020】如图1～图2所示，系统包括主机10。
【0021】如图6所示，执行控制逻辑。
【0022】参见图8，说明两种状态切换。
"""
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "spec.txt"
            fp.write_text(text, encoding="utf-8")
            rep = afr.audit_files([fp])

        fig = rep["figures"]
        body_only = {x["figure"] for x in fig["body_only_figures"]}
        list_only = {x["figure"] for x in fig["list_only_figures"]}
        self.assertEqual(body_only, {"图6"})
        self.assertEqual(list_only, {"图3", "图5"})
        self.assertIn("图4", fig["sequence_gaps"])
        self.assertIn("图7", fig["sequence_gaps"])
        # 图8 is parent of 图8A/图8B -> goes to subfig_parent_notes, NOT body_only
        self.assertNotIn("图8", body_only)
        self.assertTrue(any(n["figure"] == "图8" for n in fig["subfig_parent_notes"]))

    def test_non_ref_noise_filtered_out(self):
        text = """
【背景技术】
【0002】如专利文献1、非专利文献2所示，温度为300℃，浓度为50%，厚度为12mm，采用SiO2和CO2材料。
【具体实施方式】
【0010】按实施例1、比较例2和附记10执行步骤S10，符合特征12与权利要求1的要求。
【0011】在2024年进行3次测试，持续15分钟，阀杆140正常运动，但芯柱140卡滞。
"""
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "spec.txt"
            fp.write_text(text, encoding="utf-8")
            rep = afr.audit_files([fp])

        nums = {x["numeral"] for x in rep["references"]["forward_map"]}
        self.assertIn("140", nums)
        for bad in ("1", "2", "3", "10", "12", "15", "50", "300", "2024"):
            self.assertNotIn(bad, nums, f"Noise number {bad} leaked into forward_map")

        d13 = {x["numeral"]: x for x in rep["references"]["d13_same_num_diff_names"]}
        self.assertIn("140", d13)

    def test_d11_d14_and_bounded_sign_list_in_docx(self):
        paras = [
            "附图说明",
            "【0010】图1是结构图。",
            "具体实施方式",
            "【0020】导流板10a与导流板10A连接，并安装过滤器25。",
            "【0021】外壳１０ｂ固定于底部。",
            "附图标记说明",
            "【0050】10a：导流板；30：未用垫片",
            "权利要求书",
            "1. 一种装置，其特征在于，包括导流板。",
        ]
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "case.docx"
            _make_minimal_docx(fp, paras)
            rep = afr.audit_files([fp])

        ref = rep["references"]
        # Sign list must stop before 权利要求书 (so claim 1 is NOT parsed as sign_list)
        self.assertEqual(ref["sign_list_count"], 2)
        undef = {x["numeral"] for x in ref["d11_undef_in_sign_list"]}
        unused = {x["numeral"] for x in ref["d11_unused_from_sign_list"]}
        self.assertIn("25", undef)
        self.assertIn("30", unused)
        # 10b shares family with 10a -> not flagged as undef
        self.assertNotIn("10b", undef)
        # D14 catches 10a vs 10A and fullwidth １０ｂ
        d14_nums = {x["numeral"] for x in ref["d14_format_inconsistencies"]}
        self.assertIn("10a", d14_nums)
        self.assertIn("10b", d14_nums)

        md = afr.render_markdown(rep)
        self.assertIn("正向映射：标记 → 部件名称集合", md)
        self.assertIn("反向映射：部件名称 → 标记集合", md)
        self.assertIn("附图标记说明中的定义对照", md)

    def test_alnum_subcodes_and_jp_sign_list_formats(self):
        text = """
【附图说明】
图1是外壳立体图。
【详细的说明】
外周壁部2A具有第一侧板部2A1、第二侧板部2A2和第三侧板部2A3。
存储器控制器20连接主机I/F控制器22和NAND存储器40。
【附图标记说明】
2A・・・外周壁部；2A1・・・第一侧板部；2A2・・・第二侧板部；2A3・・・第三侧板部；
20…存储器控制器、22…主机I/F控制器、40…NAND存储器
[文件名]权利要求书
1. 一种装置，包括外周壁部。
"""
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "jp_style.txt"
            fp.write_text(text, encoding="utf-8")
            rep = afr.audit_files([fp])

        ref = rep["references"]
        self.assertEqual(ref["sign_list_count"], 7)
        # 2A1/2A2/2A3 must NOT be truncated to 2A -> zero D13 false positives!
        self.assertEqual(ref["d13_same_num_diff_names"], [])
        self.assertEqual(ref["d12_same_name_diff_nums"], [])

    def test_shifted_bare_numeral_sign_list(self):
        text = """
【附图说明】
图1是座椅结构图。
【具体实施方式】
座椅10包括座部11、LED150和MCU170。
【附图标记说明】
【0119】10
座椅11
座部150
LED170
MCU
"""
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "shifted.txt"
            fp.write_text(text, encoding="utf-8")
            rep = afr.audit_files([fp])

        ref = rep["references"]
        self.assertEqual(ref["sign_list_count"], 4)
        self.assertEqual(ref["d13_same_num_diff_names"], [])
        self.assertEqual(ref["d12_same_name_diff_nums"], [])


if __name__ == "__main__":
    unittest.main()

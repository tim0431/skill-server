#!/usr/bin/env python3
"""
generate_html_report.py — 将专利校对结果注入 HTML 报告模板，生成交互式报告

Usage:
    python3 scripts/generate_html_report.py review_data.json \
        --case-no JP-CN-2026-001 \
        --output workspace/JP-CN-2026-001-report.html \
        [--template assets/report_template.html]

输入: review_data.json — 校对结果 JSON（由校对流程产生）
输出: 单个自包含 HTML 文件，可直接在浏览器中打开

JSON 格式参见 generate_sample_data() 函数中的示例结构。
"""

import argparse
import html
import json
import os
import sys
from datetime import datetime


def load_template(template_path):
    """加载 HTML 模板"""
    skill_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not template_path:
        template_path = os.path.join(skill_dir, 'assets', 'report_template.html')

    with open(template_path, 'r', encoding='utf-8') as f:
        return f.read()


def inject_data(template, review_data, case_no, note='', view='list'):
    """将校对数据注入模板

    note：可选的口径说明（如「路权重与展示门槛」）。写进报告头部，
    用于说明本报告收纳了哪些条目、哪些被移出，避免读者误把展示口径当成问题总量。
    view：默认视图。`list` = 修订清单（卡片·三色高亮，v3.4.5 起的默认交付形态）；
          `table` = 段落对照（4 列逐段比对）。两个视图共用同一份数据，页内可切换。
    """
    now = datetime.now().strftime('%Y-%m-%d %H:%M')

    # 交付报告不展示内部统计/过程口径说明（保留 --note 参数兼容）
    note_html = ''

    template = template.replace('{{REPORT_TITLE}}', f'{case_no} 校对报告')
    template = template.replace('{{CASE_NO}}', case_no)
    template = template.replace('{{GENERATED_AT}}', now)
    template = template.replace('{{REVIEW_NOTE}}', note_html)
    template = template.replace('{{DEFAULT_VIEW}}', 'table' if view == 'table' else 'list')
    template = template.replace('{{REVIEW_DATA_JSON}}', json.dumps(review_data, ensure_ascii=False, indent=2))

    return template


def generate_sample_data():
    """生成示例数据，用于测试"""
    return {
        "case_no": "JP-CN-TEST-001",
        "sections": [
            {
                "id": "spec",
                "title": "说明书校对",
                "summary": "说明书共 213 段，分 5 块校对。发现问题：A级 3 个，B级 8 个，C级 14 个",
                "paragraphs": [
                    {
                        "para_no": 12,
                        "original": "本発明は、電子機器の表示画面を制御する技術に関する。",
                        "translation": "本发明涉及一种控制电子设备的显示屏的技术。",
                        "issues": [
                            {
                                "level": "B",
                                "text": "「表示画面」译为「显示屏」偏下位概念，应译为「显示画面」以保持上位概念",
                                "suggestion": "「显示屏」→「显示画面」",
                                "highlight": "显示屏"
                            }
                        ]
                    },
                    {
                        "para_no": 15,
                        "original": "制御部102は、入力信号に応じて駆動信号を生成する。",
                        "translation": "控制部102根据输入信号生成驱动信号。",
                        "issues": [
                            {
                                "level": "A",
                                "text": "「入力信号に応じて」漏译了「に応じて」的「响应于」语义，仅是「根据」不足以表达因果关系",
                                "suggestion": "「根据」→「响应于」",
                                "highlight": "根据"
                            }
                        ]
                    },
                    {
                        "para_no": 23,
                        "original": "図３に示すように、センサ103は、使用者の操作を検出する。",
                        "translation": "如图3所示，传感器103检测使用者的操作。",
                        "issues": [
                            {
                                "level": "C",
                                "text": "「操作を検出する」建议统一译为「检测操作」，全文其他地方译为「探测操作」",
                                "suggestion": "「检测操作」「探测操作」→ 统一用「检测操作」",
                                "highlight": "检测使用者的操作"
                            }
                        ]
                    }
                ]
            },
            {
                "id": "claim",
                "title": "权利要求校对",
                "summary": "共 10 条权利要求，发现问题：A级 2 个，B级 4 个，C级 3 个",
                "claims": [
                    {
                        "claim_no": 1,
                        "text": "一种显示控制装置，其特征在于，具备：检测单元，其检测用户的视线方向；以及控制单元，其根据检测到的所述视线方向来变更显示画面的显示内容。",
                        "issues": [
                            {
                                "level": "A",
                                "text": "原文「表示画面」应统一译为「显示画面」，当前译为「显示画面」但下方权2译为「显示屏」，前后不一致",
                                "suggestion": "权2中「显示屏」→「显示画面」",
                                "highlight": ""
                            }
                        ]
                    },
                    {
                        "claim_no": 5,
                        "text": "根据权利要求1所述的显示控制装置，其中所述控制单元根据式1计算校正值，根据式2确定显示位置。",
                        "issues": [
                            {
                                "level": "B",
                                "text": "编号引用检查：原文定义「数2」，引用列表含「数2」但定义列表中「数2」出现两次（段落40和62重复定义）",
                                "suggestion": "检查并删除重复定义，保留首次定义",
                                "highlight": "式2"
                            }
                        ]
                    }
                ]
            },
            {
                "id": "cross",
                "title": "交叉一致性检查",
                "summary": "说明书与权利要求交叉比对：发现 2 处术语不一致",
                "consistency_items": [
                    {
                        "term_pair": "検出手段 vs 检测单元",
                        "description": "说明书译为「检测手段」，权利要求译为「检测单元」。建议统一为「检测单元」，说明书同步修改。",
                        "issues": [
                            {
                                "level": "B",
                                "text": "同一日文词「検出手段」在说明书和权利要求中用不同译法",
                                "suggestion": "统一为「检测单元」"
                            }
                        ]
                    }
                ]
            }
        ]
    }


def main():
    parser = argparse.ArgumentParser(
        description='生成专利校对 HTML 交互式报告'
    )
    parser.add_argument('review_data', nargs='?', default=None,
                        help='校对结果 JSON 文件路径（不传则生成示例数据）')
    parser.add_argument('--case-no', type=str, default='UNKNOWN',
                        help='案号（如 JP-CN-2026-001）')
    parser.add_argument('--output', '-o', type=str, required=True,
                        help='输出 HTML 文件路径')
    parser.add_argument('--template', type=str, default=None,
                        help='自定义模板路径（默认使用 assets/report_template.html）')
    parser.add_argument('--sample', action='store_true',
                        help='生成示例 HTML 报告用于预览')
    parser.add_argument('--note', type=str, default='',
                        help='报告头部口径说明（如「路权重与展示门槛」）。'
                             '说明本报告收纳哪些条目、哪些被移出，避免把展示口径误当问题总量')
    parser.add_argument('--view', choices=['list', 'table'], default='list',
                        help='默认视图：list=修订清单（卡片·三色高亮，默认）／table=段落对照')

    args = parser.parse_args()

    # 加载模板
    template = load_template(args.template)

    # 加载或生成数据
    if args.sample or args.review_data is None:
        review_data = generate_sample_data()
        if args.case_no == 'UNKNOWN':
            args.case_no = 'JP-CN-TEST-001'
    else:
        with open(args.review_data, 'r', encoding='utf-8') as f:
            review_data = json.load(f)

    # 注入数据
    html_out = inject_data(template, review_data, args.case_no, args.note, args.view)

    # 写入文件
    out_dir = os.path.dirname(args.output)
    if out_dir and not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    with open(args.output, 'w', encoding='utf-8') as f:
        f.write(html_out)

    def count_issues():
        """统计各档数量。

        v3.5.0：按 `tier`（A / B / C / orig）计数，与前端 renderStats() 同源 ——
        此前按 `level` 计，而原文类条目也有 level，于是「A 的合计」把原文缺陷
        算进了 ABC 名额里（233489 实测侧栏 A 7 与卡片 A 5 对不上）。
        """
        n = {'A': 0, 'B': 0, 'C': 0, 'orig': 0}
        bk = {}
        orig = 0
        tiered = 0
        def _tally(i):
            nonlocal orig, tiered
            if i.get('bucket') or i.get('bucket_title'):
                k = i.get('bucket_title') or i.get('bucket')
                bk[k] = bk.get(k, 0) + 1
            t = i.get('tier') or i.get('level')
            if t:
                tiered += 1
            t = t if i.get('source') != 'original' else 'orig'
            n[t or 'C'] = n.get(t or 'C', 0) + 1
            if i.get('source') == 'original':
                orig += 1
        for s in review_data.get('sections', []):
            for key in ('paragraphs', 'claims', 'consistency_items'):
                for unit in (s.get(key) or []):
                    for i in (unit.get('issues') or []):
                        _tally(i)
        return sum(n.values()), n['A'], n['B'], n['C'], n['orig'], orig, bk, tiered

    total, a_count, b_count, c_count, o_count, orig_count, buckets, tiered = count_issues()

    print(f'✅ HTML 报告生成完成')
    print(f'   输出：{args.output}')
    print(f'   问题总计：{total}')
    if buckets:
        print('   六栏（影响×确信度）：' + ' / '.join(f'{k} {v}' for k, v in buckets.items()))
    if tiered or not buckets:
        print(f'   分档（v3.5.0）：A 内容错 {a_count} / B 不统一·待取证 {b_count} / '
              f'C 不规范 {c_count} / 原文缺陷 {o_count}')
    print(f'   来源分布：译文问题 {total - orig_count} / 原文问题（待客户确认）{orig_count}')
    print(f'   可直接用浏览器打开查看，统计面板可按档位/来源筛选')

    return 0


if __name__ == '__main__':
    sys.exit(main())

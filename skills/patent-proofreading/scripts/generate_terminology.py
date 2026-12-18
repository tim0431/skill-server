#!/usr/bin/env python3
"""
术语表生成工具
为新案创建空术语表模板（Markdown格式），包含标准表头和结构化章节
"""

import argparse
from pathlib import Path
from datetime import datetime


TEMPLATE = """# 术语表：{case_no}

> 语言对：{lang_pair}　生成时间：{timestamp}

## 使用说明

本术语表由 patent-terminology-manager skill 管理。
- **原文**：{src_desc}
- **译文**：{tgt_desc}
- **类别**：技术主体 / 部件结构 / 动作操作 / 参数属性 / 法律用语
- **首次出现**：说明书[段落号] 或 权利要求N
- **备注**：特殊译法说明，禁止译法标注

## 待确认

| 原文 | 译文 | 类别 | 首次出现 | 备注 |
|------|------|------|---------|------|
| （暂无待确认术语） | | | | |

## 技术主体

| 原文 | 译文 | 类别 | 首次出现 | 备注 |
|------|------|------|---------|------|
| （请在此处补充） | | 技术主体 | | |

## 部件结构

| 原文 | 译文 | 类别 | 首次出现 | 备注 |
|------|------|------|---------|------|
| （请在此处补充） | | 部件结构 | | |

## 动作操作

| 原文 | 译文 | 类别 | 首次出现 | 备注 |
|------|------|------|---------|------|
| （请在此处补充） | | 动作操作 | | |

## 参数属性

| 原文 | 译文 | 类别 | 首次出现 | 备注 |
|------|------|------|---------|------|
| （请在此处补充） | | 参数属性 | | |

## 法律用语

| 原文 | 译文 | 类别 | 首次出现 | 备注 |
|------|------|------|---------|------|
{legal_rows}
"""

# 语言对元信息：显示名 / 原文说明 / 译文说明 / 法律用语示例行 / 候选提取脚本 / 一致性规则文件
LANG_META = {
    'ja-zh': {
        'display': '日文→中文',
        'src_desc': '日文专利原文',
        'tgt_desc': '标准中文译法（参考 ja-zh-consistency.md）',
        'legal_rows': (
            '| 特許請求の範囲 | 权利要求书 | 法律用语 | — | 固定译法 |\n'
            '| 発明の詳細な説明 | 发明的详细说明 | 法律用语 | — | 固定译法 |\n'
            '| 前記 | 前述 / 所述 | 法律用语 | — | 权利要求中优先"所述" |\n'
            '| 当該 | 该 / 相应的 | 法律用语 | — | 权利要求中优先"该" |\n'
            '| ことを特徴とする | 其特征在于 | 法律用语 | — | 固定译法 |'
        ),
        'extractor': 'extract_candidates_ja.py',
        'consistency': 'ja-zh-consistency.md',
    },
    'en-zh': {
        'display': '英文→中文',
        'src_desc': '英文专利原文',
        'tgt_desc': '标准中文译法（参考 ja-zh-consistency.md 的术语风格）',
        'legal_rows': (
            '| consisting of | 由...组成（封闭式） | 法律用语 | — | 固定译法 |\n'
            '| comprising | 包括 / 包含（开放式） | 法律用语 | — | 固定译法 |\n'
            '| wherein | 其中 | 法律用语 | — | 固定译法 |\n'
            '| a plurality of | 多个 | 法律用语 | — | 固定译法 |\n'
            '| characterized in that | 其特征在于 | 法律用语 | — | 固定译法 |'
        ),
        'extractor': 'extract_candidates_en.py',
        'consistency': 'ja-zh-consistency.md',
    },
    'zh-en': {
        'display': '中文→英文',
        'src_desc': '中文专利原稿（**原文侧**，最高术语基准）',
        'tgt_desc': '英文译法（**译文侧**），以原稿既有中文用语为准',
        'legal_rows': (
            '| 其特征在于 | characterized in that | 法律用语 | — | 固定译法 |\n'
            '| 权利要求 | claim | 法律用语 | — | 「权利要求书」作 claims |\n'
            '| 所述 | said / the | 法律用语 | — | 英文优先定冠词，勿一律 said |\n'
            '| 包括 | comprising / including | 法律用语 | — | comprising＝开放式，不得换成 consisting of |\n'
            '| 一种 | a / an | 法律用语 | — | 开门语 |'
        ),
        'extractor': 'extract_candidates_zh.py（产出中文→英文方向表）',
        'consistency': 'translation-rules.md（5.1/5.2/5.6/5.7）',
    },
    'zh-de': {
        'display': '中文→德文',
        'src_desc': '中文专利原稿（**原文侧**，最高术语基准）',
        'tgt_desc': '德文译法（**译文侧**），复合名词整体对应，不拆解改义',
        'legal_rows': (
            '| 其特征在于 | dadurch gekennzeichnet, dass | 法律用语 | — | 固定译法 |\n'
            '| 权利要求 | Anspruch | 法律用语 | — | 「权利要求书」作 Patentansprüche |\n'
            '| 所述 | der/die/das genannte | 法律用语 | — | 优先定冠词，勿一律 genannte |\n'
            '| 包括 | umfassend / aufweisend | 法律用语 | — | umfassend＝开放式，不得换成 bestehend aus |\n'
            '| 优选 | vorzugsweise | 法律用语 | — | 强度档：muss＞vorzugsweise＞kann |'
        ),
        'extractor': 'extract_candidates_llm.py --src-lang de（德文无正则提取器）',
        'consistency': 'translation-rules.md（德文专项：复合名词/变元音/套话）',
    },
    'en-de': {
        'display': '英文→德文',
        'src_desc': '英文专利原文',
        'tgt_desc': '德文译法（**译文侧**），按德文专利惯用表达，不逐词直译',
        'legal_rows': (
            '| characterized in that | dadurch gekennzeichnet, dass | 法律用语 | — | 固定译法 |\n'
            '| claim | Anspruch | 法律用语 | — | — |\n'
            '| comprising | umfassend | 法律用语 | — | 开放式；不得换 bestehend aus |\n'
            '| consisting of | bestehend aus | 法律用语 | — | 封闭式 |\n'
            '| a plurality of | eine Vielzahl von | 法律用语 | — | 固定译法 |'
        ),
        'extractor': 'extract_candidates_llm.py --src-lang en（术语基准随原文走英文）',
        'consistency': 'translation-rules.md（德文专项）',
    },
    'zh-ja': {
        'display': '中文→日文',
        'src_desc': '中文专利原稿（**原文侧**，最高术语基准）',
        'tgt_desc': '日文译法（**译文侧**），以原稿既有中文用语为准，不因日文字面而改动原稿',
        'legal_rows': (
            '| 其特征在于 | ことを特徴とする | 法律用语 | — | 固定译法 |\n'
            '| 权利要求 | 請求項 | 法律用语 | — | ⚠️不用「特許請求の範囲」；仅"权利要求书"这一书类才用 |\n'
            '| 所述 | 前記 | 法律用语 | — | 权利要求中优先"前記" |\n'
            '| 该 / 上述 | 当該 / 上記 | 法律用语 | — | 按原稿用词对应 |\n'
            '| 一种 | 〜に係る／〜であって | 法律用语 | — | 开门语，随句式调整 |\n'
            '| 包括 | 備える／含む | 法律用语 | — | 区分"具备"与"包含" |'
        ),
        'extractor': 'extract_candidates_zh.py',
        'consistency': 'zh-ja-consistency.md（若缺则沿用 translation-rules.md）',
    },
}


def main():
    parser = argparse.ArgumentParser(description='术语表生成工具')
    parser.add_argument('case_no', help='案号（例如：CN2024-001）')
    parser.add_argument('-l', '--lang', default='ja-zh',
                        choices=['ja-zh', 'en-zh', 'zh-ja', 'zh-en', 'zh-de', 'en-de'],
                        help='语言对（默认：ja-zh；zh-* = 中文原稿→目标语言；en-de = 英文原文→德文译文）')
    parser.add_argument('-o', '--output', default=None,
                        help='输出文件路径（默认：当前目录/{案号}-terminology.md）')
    args = parser.parse_args()

    meta = LANG_META[args.lang]

    # 生成内容
    content = TEMPLATE.format(
        case_no=args.case_no,
        lang_pair=meta['display'],
        timestamp=datetime.now().strftime('%Y-%m-%d'),
        src_desc=meta['src_desc'],
        tgt_desc=meta['tgt_desc'],
        legal_rows=meta['legal_rows'],
    )

    # 输出路径
    output_path = args.output
    if not output_path:
        output_path = f'{args.case_no}-terminology.md'

    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')

    print(f'✓ 术语表模板已生成: {path.resolve()}')
    print(f'  语言对：{meta["display"]}')
    print(f'  下一步：运行 {meta["extractor"]} 提取术语候选')


if __name__ == '__main__':
    main()

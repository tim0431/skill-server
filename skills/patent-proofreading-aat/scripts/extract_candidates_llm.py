#!/usr/bin/env python3
"""
LLM 独立术语发现工具（并行通路）

绕过正则规则，让 LLM 像人类术语专家一样直接阅读专利原文，独立输出术语列表。
与 extract_candidates_ja.py / extract_candidates_zh.py 的正则结果取并集，
覆盖正则盲区（描述性术语、跨词术语、非片假名技术词、从句中的名词短语）。

v4.0.0：提示词按语种分派（--src-lang ja|zh|en）；v4.2.0 增 de（德文原文无正则提取器，只能走本脚本）。
原先只写「日文专利术语专家 / 阅读以下日文专利说明书」，中文/英文原文会拿到
错误的角色设定与排除项说明（例：对中文原文强调「不要把日语助词当术语」毫无意义，
而真正该防的中文虚词、从句残片、括注缩写对却一条没提）。机制本与语言无关，
只需让提示词跟着语种走。

工作模式：
  1. --prompt：生成 LLM 提示词，包含原文和结构化指令
  2. --merge：合并正则候选 CSV + LLM 输出 JSON，去重

完整流程：
  # Step 1: 生成 prompt（日文原文）
  python3 extract_candidates_llm.py 原文.txt --prompt > llm_prompt.txt
  # Step 1': 生成 prompt（中文原文）
  python3 extract_candidates_llm.py 原文.txt --src-lang zh --prompt > llm_prompt.txt
  # Step 2: 将 prompt 发给 LLM，保存 LLM 输出为 llm_output.json
  # Step 3: 合并
  python3 extract_candidates_llm.py --merge regex_candidates.csv llm_output.json -o merged.csv

或通过 AI 助手一步完成：
  python3 extract_candidates_llm.py 原文.txt --merge-ai regex_candidates.csv -o merged.csv
  # 输出 JSON 供 AI 直接处理
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError

import argparse
import csv
import json
import re
import sys
from pathlib import Path
from collections import OrderedDict


# ── Prompt 模板（按原文语种分派）───────────────────────────────

# 各语种共用的输出格式段
_OUTPUT_SPEC = """

4. **输出格式**：严格按以下 JSON 格式输出，不要包含任何其他文字：

```json
{{"terms": [{{"original": "...", "category": "...", "frequency_estimate": 1, "is_compound": false, "rationale": "..."}}]}}
```

## 原文

{source_text}

## 输出

现在请输出术语列表（仅 JSON，不要其他文字）："""

PROMPT_TEMPLATE_JA = """你是一位日文专利术语专家。请阅读以下日文专利说明书，独立提取所有专业术语。

## 提取要求

1. **术语范围**：包括但不限于：
   - 技术主体：装置/电路/单元/模块名称
   - 部件结构：组件/材料/零件名称
   - 动作操作：处理方法/工艺流程
   - 参数属性：物理量/状态/条件
   - 附图标记：编号对应的部件

2. **提取粒度**：
   - 复合术语优先：如「通信制御部」比「制御部」更优先
   - 混合词必须提取：如「操作パネル」「パネル部材」
   - 描述性术语也需提取：如「前記第1の端子を介して接続されるスイッチ」（开关，通过所述第一端子连接）
   - 固定搭配：如「電源を投入する」（接通电源）

3. **注意**：
   - 不要把常见的日语功能词（助词/助动词）当作术语
   - 不要重复列出已经在正则规则中被格式化为标记的附图编号（如图1、式2）
   - 如果原文中出现了英文缩写（如LED、CPU、ROM），也作为术语提取
   - 关注"通过...来..."、"基于..."等描述性结构中的名词部分""" + _OUTPUT_SPEC

PROMPT_TEMPLATE_ZH = """你是一位中文专利术语专家。请阅读以下中文专利说明书，独立提取所有专业术语。

## 提取要求

1. **术语范围**：包括但不限于：
   - 技术主体：装置/电路/单元/模块名称
   - 部件结构：组件/材料/零件名称
   - 动作操作：处理方法/工艺流程
   - 参数属性：物理量/状态/条件
   - 附图标记：编号对应的部件

2. **提取粒度**：
   - 复合术语优先：如「发射磁场强度图取得部」比「取得部」更优先
   - 括注缩写必须成对提取：如「磁共振成像（MRI）」「实际翻转角法（AFI）」
     「磁共振成像（以下，称为MRI）」——全称与缩写各列一条，并在 rationale 中注明对应关系
   - 拉丁+汉字混合词必须提取：如「MRI图像」「T1加权图像」「B1映射」「k空间」
   - 描述性术语也需提取：如「对由全身线圈取得的图像进行强度校正的处理」（强度校正处理）
   - 名词性最小完整形式：如「发射磁场不均匀性」而非「发射磁场的不均匀性」

3. **注意**：
   - 不要把中文虚词与高频功能词当作术语（的/了/是/在/为/由/与/及/或/至/上述/所述/本发明/因此/从而/例如/包括/进行/能够/可以/需要）
   - 不要把从句片段当作术语（如「并将转换后的数字信号供给至处理电路」「来推定相控阵线圈」这类跨词残片）
   - 不要重复列出已经被格式化为标记的附图编号（如图1、式2）
   - 如果原文中出现了英文缩写（如MRI、AFI、RF、SNR、WBC、PAC），也作为术语提取
   - 关注"通过...来..."、"基于..."、"对...进行..."等描述性结构中的名词部分""" + _OUTPUT_SPEC

PROMPT_TEMPLATE_EN = """You are an expert in English patent terminology. Read the following English patent specification and independently extract all technical terms.

## Requirements

1. **Scope** — including but not limited to:
   - Technical subject: apparatus / circuit / unit / module names
   - Structural parts: components / materials / parts
   - Operations: processing methods / process flows
   - Parameters: physical quantities / states / conditions
   - Reference signs: the parts denoted by numerals

2. **Granularity**:
   - Prefer compound terms: "communication control unit" over "control unit"
   - Extract hyphenated/compound nouns: "high-frequency switch", "field-effect transistor"
   - Extract descriptive terms: "a switch connected via the first terminal" -> "switch"
   - Extract fixed collocations: "apply a voltage", "supply power"

3. **Notes**:
   - Do NOT treat common English function words (the / a / of / to / and / wherein) as terms
   - Do NOT repeat reference numerals already formatted as markers (FIG. 1, Formula 2)
   - Extract acronyms appearing in the text (LED, CPU, ROM, CMOS)
   - Focus on the noun phrases inside "by ...", "based on ...", "configured to ..." structures""" + _OUTPUT_SPEC

PROMPT_TEMPLATE_DE = """Du bist Experte für deutsche Patentterminologie. Lies die folgende deutsche Patentbeschreibung und extrahiere alle technischen Fachbegriffe.

## Anforderungen

1. **Umfang** — einschließlich, aber nicht beschränkt auf:
   - Technischer Gegenstand: Vorrichtung / Schaltung / Einheit / Modul
   - Bauteile: Komponenten / Werkstoffe / Teile
   - Vorgänge: Verfahrensschritte / Abläufe
   - Parameter: physikalische Größen / Zustände / Bedingungen
   - Bezugszeichen: die mit Ziffern bezeichneten Teile

2. **Granularität**:
   - Zusammengesetzte Substantive als Ganzes übernehmen: "Kommunikationssteuereinheit" statt "Steuereinheit"
   - Bindestrich-Komposita übernehmen: "Hochfrequenzschalter", "Feldeffekttransistor"
   - Beschreibende Wendungen auf den Kern reduzieren: "ein über den ersten Anschluss verbundener Schalter" -> "Schalter"

3. **Hinweise**:
   - Funktionswörter NICHT als Fachbegriff behandeln (der / die / das / und / eines / wird / durch / gemäß / wobei / dadurch)
   - Bereits als Marker formatierte Bezugszeichen nicht wiederholen (FIG. 1, Formel 2)
   - Abkürzungen übernehmen (LED, CPU, ROM, CMOS)
   - Umlaute und ß unverändert lassen (ä ö ü ß) — nicht in ae/oe/ue/ss umschreiben
   - Typische Patentformeln nicht als Begriff extrahieren ("dadurch gekennzeichnet, dass", "wobei")""" + _OUTPUT_SPEC

PROMPT_TEMPLATES = {
    'ja': PROMPT_TEMPLATE_JA,
    'zh': PROMPT_TEMPLATE_ZH,
    'en': PROMPT_TEMPLATE_EN,
    'de': PROMPT_TEMPLATE_DE,
}

# 向后兼容：老代码可能直接引用 PROMPT_TEMPLATE
PROMPT_TEMPLATE = PROMPT_TEMPLATE_JA


def generate_prompt(source_text: str, src_lang: str = 'ja') -> str:
    """生成 LLM 提示词（src_lang: ja / zh / en）"""
    template = PROMPT_TEMPLATES.get(src_lang, PROMPT_TEMPLATE_JA)
    # 截断过长的原文（保留前 10000 字符，对超长文档分段处理）
    if len(source_text) > 12000:
        truncated = source_text[:12000]
        truncated += f"\n\n[... 原文共 {len(source_text)} 字符，已截断至前 12000 字符 ...]"
        # v4.2.6：截断必须让人看见。旧版只把说明拼进 prompt（模型看得到、人看不到），
        # 用户以为全文都过了 LLM，后半篇（常含实施例与从属权项）的术语静默缺失。
        print(f"[WARN] 原文 {len(source_text)} 字符，仅前 12000 字符送入 LLM；"
              f"后半部分术语不会被提取（需分段处理请手工切片后分次运行）", file=sys.stderr)
    else:
        truncated = source_text

    return template.format(source_text=truncated)


def parse_llm_output(llm_text: str) -> list[dict]:
    """
    解析 LLM 输出的 JSON，提取术语列表。
    兼容多种 LLM 输出格式：
    - 纯 JSON
    - Markdown 代码块包裹的 JSON
    - 带前缀文字的 JSON
    """
    # 尝试提取 JSON 块
    json_str = llm_text
    
    # 匹配 ```json ... ``` 代码块
    m = re.search(r'```(?:json)?\s*\n?(.*?)\n?```', llm_text, re.DOTALL)
    if m:
        json_str = m.group(1)
    
    # 匹配第一个 { ... } 块
    m = re.search(r'\{[\s\S]*\}', json_str)
    if m:
        json_str = m.group()
    
    try:
        data = json.loads(json_str)
        if 'terms' in data:
            return data['terms']
        elif isinstance(data, list):
            return data
        else:
            # 如果 data 是包含术语信息的 dict，尝试提取
            return [data]
    except json.JSONDecodeError as e:
        print(f'警告：LLM 输出 JSON 解析失败: {e}', file=sys.stderr)
        print(f'原始输出前 500 字符：{llm_text[:500]}', file=sys.stderr)
        return []


def load_regex_candidates(csv_path: str) -> dict:
    """加载正则提取的候选，返回 {term: candidate_dict}"""
    path = Path(csv_path)
    if not path.exists():
        print(f'错误：找不到文件 {csv_path}', file=sys.stderr)
        sys.exit(1)
    
    with open(path, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        result = OrderedDict()
        for row in reader:
            term = row.get('original', '').strip()
            if term:
                result[term] = row
        return result


def merge_candidates(regex_dict: dict, llm_terms: list[dict]) -> list[dict]:
    """
    合并正则候选和 LLM 候选，取并集。
    
    去重规则：
    - 同一原文术语 → 保留正则的 category/confidence/source
    - 仅 LLM 发现的 → 标记 source=llm:discovery
    - LLM 的子串术语（如只提取了"制御部"但正则提取了"通信制御部"）
      → 保留正则的更具体版本，LLM 的子串版本标记 parent
    """
    merged = OrderedDict()
    
    # 先放入正则候选（作为基准）
    for term, cand in regex_dict.items():
        merged[term] = dict(cand)
        merged[term]['llm_discovered'] = 'NO'  # 正则已发现
    
    # 合并 LLM 候选
    new_from_llm = 0
    supplemented = 0
    
    for lt in llm_terms:
        term = lt.get('original', '').strip()
        if not term:
            continue
        
        if term in merged:
            # 已存在，补充 LLM 的判断信息
            existing = merged[term]
            existing['llm_discovered'] = 'YES'
            existing['llm_category'] = lt.get('category', '')
            existing['llm_rationale'] = lt.get('rationale', '')
            supplemented += 1
        else:
            # LLM 新发现的术语
            lc = lt.get('category', '')
            # 移除 LLM 特有字段，准备输出
            merged[term] = {
                'original': term,
                'zh_hint': '',
                'category': lc,
                'confidence': 'MED',  # LLM 发现的默认 MED
                'source': 'llm:discovery',
                'parent': '',
                'is_new': 'YES',
                'llm_discovered': 'YES',
                'llm_category': lc,
                'llm_rationale': lt.get('rationale', ''),
            }
            new_from_llm += 1
    
    print(f'合并结果：正则={len(regex_dict)}  LLM={len(llm_terms)}  '
          f'合并后={len(merged)}（新增{new_from_llm}、补充{supplemented}）')
    
    return list(merged.values())


def write_merged_csv(candidates: list[dict], output_path: str):
    """写出合并后的 CSV"""
    if not candidates:
        print('警告：没有可输出的候选', file=sys.stderr)
        return
    
    # 动态字段名（含可能的新字段）
    # v4.1.0 修：不能只取 candidates[0] 的键 —— 合并时 LLM 侧会新增
    # llm_category / llm_rationale 等字段，而首行往往来自正则侧（没有这些键），
    # DictWriter 随即抛 "dict contains fields not in fieldnames" 整脚本崩。
    # 改为按「首次出现顺序」求全部键的并集。
    fieldnames = []
    for c in candidates:
        for k in c.keys():
            if k not in fieldnames:
                fieldnames.append(k)
    
    with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(candidates)
    
    # 统计
    llm_only = sum(1 for c in candidates if c.get('source') == 'llm:discovery')
    both = sum(1 for c in candidates if c.get('llm_discovered') == 'YES' and c.get('source') != 'llm:discovery')
    regex_only = sum(1 for c in candidates if c.get('llm_discovered') != 'YES' and c.get('source') != 'llm:discovery')
    
    print(f'✓ 合并候选列表: {output_path}')
    print(f'  正则+LLM共同发现: {both}')
    print(f'  仅有正则发现: {regex_only}')
    print(f'  仅有LLM发现（补盲区）: {llm_only}')
    
    # 列出 LLM 独有发现
    if llm_only > 0:
        print(f'\n  LLM 独有发现（正则盲区）：')
        for c in candidates:
            if c.get('source') == 'llm:discovery':
                orig = c.get('original', '')
                cat = c.get('category', '')
                rationale = c.get('llm_rationale', '')
                print(f'    {orig:<25s}  [{cat}]  {rationale}')


def generate_json_for_ai(source_text: str, regex_csv_path: str, src_lang: str = 'ja') -> dict:
    """
    生成供 AI 助手处理的结构化数据。
    
    返回包含原文摘要和合并指令的 JSON，
    AI 助手可以直接用 LLM 处理并调用 --merge 合并。
    """
    regex_candidates = load_regex_candidates(regex_csv_path)
    
    # 截断长文本
    text_preview = source_text[:8000]
    if len(source_text) > 8000:
        text_preview += f'\n\n[... 共 {len(source_text)} 字符，已截断 ...]'
    
    return {
        'mode': 'ai_analysis',
        'src_lang': src_lang,
        'source_length': len(source_text),
        'regex_candidate_count': len(regex_candidates),
        'regex_top_terms': [t for t in list(regex_candidates.keys())[:10]],
        'prompt': generate_prompt(text_preview, src_lang),
        'regex_csv_path': regex_csv_path,
        'instruction': (
            '请将上述 prompt 发送给 LLM，获取 JSON 格式的术语列表响应。'
            '然后运行: python3 extract_candidates_llm.py --merge regex_candidates.csv llm_response.json -o merged.csv'
        ),
    }


def main():
    parser = argparse.ArgumentParser(
        description='LLM 独立术语发现工具（并行通路）',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
工作模式：
  1. 生成提示词：
     python3 extract_candidates_llm.py 原文.txt --prompt > prompt.txt
     将 prompt.txt 发给 LLM，保存 LLM 响应为 llm_response.json
     中文原文：加 --src-lang zh（提示词按语种分派，排除项与提取粒度随之切换）
     
  2. 合并正则+LLM：
     python3 extract_candidates_llm.py --merge regex_candidates.csv llm_response.json -o merged.csv
     
  3. AI 一体模式（生成 JSON 供 AI 处理）：
     python3 extract_candidates_llm.py 原文.txt 正则.csv --ai-ready > ai_input.json
"""
    )
    
    parser.add_argument('source', nargs='?', default=None,
                        help='专利原文文件路径（语种由 --src-lang 指定）')
    parser.add_argument('regex_csv', nargs='?', default=None,
                        help='正则提取的候选 CSV（--ai-ready 模式）')
    
    parser.add_argument('--src-lang', default='ja', choices=['ja', 'zh', 'en', 'de'],
                        help='原文语种：ja 日文（默认）/ zh 中文 / en 英文。'
                             '决定提示词的角色设定、提取粒度与排除项说明')
    parser.add_argument('--prompt', action='store_true',
                        help='生成 LLM 提示词输出到 stdout')
    parser.add_argument('--merge', nargs=2, metavar=('REGEX_CSV', 'LLM_JSON'),
                        help='合并正则候选和 LLM 输出')
    parser.add_argument('-o', '--output', default=None,
                        help='合并模式输出 CSV 路径')
    parser.add_argument('--ai-ready', action='store_true',
                        help='生成供 AI 直接处理的 JSON')
    
    args = parser.parse_args()
    
    if args.prompt:
        if not args.source:
            print('错误：--prompt 需要提供原文路径', file=sys.stderr)
            sys.exit(1)
        src_path = Path(args.source)
        if not src_path.exists():
            print(f'错误：找不到文件 {args.source}', file=sys.stderr)
            sys.exit(1)
        text = src_path.read_text(encoding='utf-8')
        print(generate_prompt(text, args.src_lang))
        return
    
    if args.merge:
        regex_path, llm_path = args.merge
        llm = Path(llm_path)
        if not llm.exists():
            print(f'错误：找不到 LLM 输出文件 {llm_path}', file=sys.stderr)
            sys.exit(1)
        
        llm_text = llm.read_text(encoding='utf-8')
        llm_terms = parse_llm_output(llm_text)
        
        if not llm_terms:
            print('错误：LLM 输出为空或格式不正确', file=sys.stderr)
            sys.exit(1)
        
        print(f'LLM 提取了 {len(llm_terms)} 条术语')
        
        regex_dict = load_regex_candidates(regex_path)
        merged = merge_candidates(regex_dict, llm_terms)
        
        output = args.output or 'merged_candidates.csv'
        write_merged_csv(merged, output)
        return
    
    if args.ai_ready:
        if not args.source or not args.regex_csv:
            print('错误：--ai-ready 需要原文和正则 CSV 两个参数', file=sys.stderr)
            sys.exit(1)
        src_path = Path(args.source)
        if not src_path.exists():
            print(f'错误：找不到 {args.source}', file=sys.stderr)
            sys.exit(1)
        text = src_path.read_text(encoding='utf-8')
        result = generate_json_for_ai(text, args.regex_csv, args.src_lang)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    
    # 无有效参数
    parser.print_help()


if __name__ == '__main__':
    main()

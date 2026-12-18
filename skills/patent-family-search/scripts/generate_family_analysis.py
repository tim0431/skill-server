#!/usr/bin/env python3
"""
同族审查经过分析脚本 (Complex Mode)

读取 OPD 下载的审查文件 + CN OA 文件，生成日文「本願の対応する外国出願の審査経緯について」报告。

用法:
  python3 generate_family_analysis.py \
    --report download_report.json \
    --oa-file CN_OA.docx \
    --output ./OPD_download

输出:
  - examination_history_report.txt  # 日文审查经过报告
  - 同时更新 download_report.json 的 familyAnalysis 字段
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from datetime import datetime

# 同一文献 / 同族文献 判定模块（v2.1.0）
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import ref_match
except ImportError:  # 降级：ref_match.py 缺失时仅做 L1 号比对
    ref_match = None

# ========== CN OA 解析 ==========

def extract_oa_info_from_docx(oa_path):
    """
    从 CN OA docx 中提取引例信息。

    返回:
      cited_refs: list of {id, number, country}
      rejected_claims: str 被驳回的权利要求范围
      rejection_grounds: str 驳回理由
    """
    from docx import Document
    doc = Document(oa_path)
    full_text = '\n'.join([p.text for p in doc.paragraphs])

    cited_refs = _extract_cited_refs(full_text)
    rejected_claims = _extract_rejected_claims(full_text)
    rejection_grounds = _extract_rejection_grounds(full_text)

    return {
        'cited_refs': cited_refs,
        'rejected_claims': rejected_claims,
        'rejection_grounds': rejection_grounds
    }

def _extract_cited_refs(text):
    """从OA文本中提取引例专利号"""
    refs = []
    # 匹配 "对比文件1：CN1234567A" 或 "引例１：ＷＯ２０２１／０７０５２５Ａ１" 等
    patterns = [
        # 中文格式：对比文件1：CN1234567A
        r'对比文件\s*(\d+)[：:]\s*([A-Z]{2}\s*[\d/\-A-Z]+)',
        # 日文格式：引例１：ＪＰ２０１６１３９０５８Ａ
        r'引例\s*(\d+)[：:]\s*([A-Z]{2}\s*[\d/\-A-Z]+)',
        # D1 D2 格式
        r'\b(D\d+)[：:\s]+([A-Z]{2}\s*[\d/\-A-Z]+)',
    ]
    for pattern in patterns:
        matches = re.findall(pattern, text, re.IGNORECASE)
        for m in matches:
            ref_id = m[0].strip()
            ref_num = m[1].strip()
            # 判断国家
            country = 'XX'
            if ref_num.upper().startswith('CN'):
                country = 'CN'
            elif ref_num.upper().startswith('JP') or ('ＪＰ' in ref_num):
                country = 'JP'
            elif ref_num.upper().startswith('US'):
                country = 'US'
            elif ref_num.upper().startswith('WO') or ('ＷＯ' in ref_num):
                country = 'WO'
            elif ref_num.upper().startswith('EP'):
                country = 'EP'
            elif ref_num.upper().startswith('KR'):
                country = 'KR'
            # 避免重复
            if not any(r['number'] == ref_num for r in refs):
                refs.append({'id': ref_id, 'number': ref_num, 'country': country})
    return refs

def _extract_rejected_claims(text):
    """提取被驳回的权利要求范围"""
    patterns = [
        r'请求(?:项|求)\s*(\d+)[～~\-]\s*(\d+).{0,10}?(?:不|未).{0,10}?(?:具备|具有).{0,5}?(?:新颖性|创造性|进歩性)',
        r'請求項\s*(\d+)[～~\-]\s*(\d+).{0,10}?(?:不|未).{0,5}?(?:新規性|進歩性)',
        r'claims?\s*(\d+)\s*[-–]\s*(\d+)',
    ]
    for pattern in patterns:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            return f'請求項{m.group(1)}～{m.group(2)}'
    return '請求項不詳'

def _extract_rejection_grounds(text):
    """提取驳回理由"""
    grounds = []
    if re.search(r'新颖性|新規性|novelty', text, re.IGNORECASE):
        grounds.append('新規性')
    if re.search(r'创造性|進歩性|创造|inventive\s*step|obvious', text, re.IGNORECASE):
        grounds.append('進歩性')
    if re.search(r'サポート要件|支持|support\s*requirement', text, re.IGNORECASE):
        grounds.append('サポート要件')
    if re.search(r'明確性|clarity|不明', text, re.IGNORECASE):
        grounds.append('明確性要件')
    return '・'.join(grounds) if grounds else '不詳'

# ========== 外国审查文件分析 ==========

def analyze_foreign_examination(output_dir, report_data):
    """
    分析下载的外国审查文件。

    参数:
      output_dir: OPD 下载目录
      report_data: download_report.json 内容

    返回:
      { family_code: { events, final_outcome, response_strategy } }
    """
    families_analysis = {}
    families_meta = report_data.get('familyMetadata', {})

    # 从 documents 数组重建按同族+时间线的事件列表
    family_events = {}
    for doc_entry in report_data.get('documents', []):
        family = doc_entry.get('family', 'XX')
        if family not in family_events:
            family_events[family] = []
        family_events[family].append(doc_entry)

    for family_code, events in family_events.items():
        # 按日期排序
        events_sorted = sorted(events, key=lambda e: e.get('date', '9999-99-99'))

        # 分类事件
        oa_events = []
        response_events = []
        final_outcome = report_data.get('finalOutcomes', {}).get(family_code)

        for evt in events_sorted:
            name = evt.get('name', '')
            date = evt.get('date', '')
            if not name:
                continue

            if evt.get('skipped') and evt.get('reason') == 'final-disposition':
                # 最终处分已在 finalOutcomes 中
                continue

            if evt.get('downloaded') or evt.get('success'):
                doc_type = _classify_document(name, family_code)
                if doc_type == 'office_action':
                    # 尝试从PDF提取引用文献
                    filename = evt.get('filename', '')
                    cited_from_pdf = None
                    if filename:
                        pdf_path = os.path.join(output_dir, filename)
                        if os.path.exists(pdf_path):
                            cited_from_pdf = _extract_cited_refs_from_pdf(pdf_path, family_code)
                    oa_events.append({
                        'date': date,
                        'name': name,
                        'filename': filename,
                        'cited_refs': cited_from_pdf
                    })
                elif doc_type == 'response':
                    response_events.append({
                        'date': date,
                        'name': name,
                        'strategy': _infer_response_strategy(name, family_code)
                    })
            elif evt.get('skipped'):
                # 被跳过的文件
                pass
            else:
                # dry-run 记录
                doc_type = _classify_document(name, family_code)
                if doc_type == 'office_action':
                    oa_events.append({'date': date, 'name': name, 'filename': None, 'cited_refs': None})
                elif doc_type == 'response':
                    response_events.append({'date': date, 'name': name, 'strategy': _infer_response_strategy(name, family_code)})

        # 整合应对策略
        response_strategy = _summarize_response(response_events, family_code)

        families_analysis[family_code] = {
            'meta': families_meta.get(family_code, {}),
            'oa_events': oa_events,
            'response_events': response_events,
            'response_strategy': response_strategy,
            'final_outcome': final_outcome
        }

    return families_analysis

def _classify_document(doc_name, country):
    """将文档分类为 office_action / response / other"""
    oa_patterns = [
        r'拒絶理由通知', r'rejection', r'search\s*report', r'search\s*opinion',
        r'office\s*action', r'审查意见', r'驳回决定',
        r'communication\s*(pursuant|under)', r'summons',
        r'restriction\s*requirement', r'ex\s*parte',
        r'advisory\s*action',
    ]
    response_patterns = [
        r'意見書', r'補正書', r'補正', r'amendment', r'response',
        r'意见陈述', r'修改', r'argument', r'審判請求', r'審決',
        r'grounds\s*of\s*appeal', r'notice\s*of\s*appeal',
        r'appeal\s*brief',
    ]

    for pat in oa_patterns:
        if re.search(pat, doc_name, re.IGNORECASE):
            return 'office_action'
    for pat in response_patterns:
        if re.search(pat, doc_name, re.IGNORECASE):
            return 'response'
    return 'other'

def _infer_response_strategy(doc_name, country):
    """从文件名推断应对策略"""
    if re.search(r'補正|amendment|修改|补正', doc_name, re.IGNORECASE):
        return '補正（請求範囲限定）'
    if re.search(r'意見書|argument|appeal|審判|反論', doc_name, re.IGNORECASE):
        if re.search(r'補正|amendment', doc_name, re.IGNORECASE):
            return '補正＋反論'
        return '補正せず反論'
    return '応答'

def _summarize_response(response_events, country):
    """汇总应对策略"""
    if not response_events:
        return '応答なし'
    strategies = set()
    for evt in response_events:
        strategies.add(evt.get('strategy', ''))
    if '補正（請求範囲限定）' in strategies:
        return '請求項を限定補正して対応'
    if '補正＋反論' in strategies:
        return '補正＋反論で対応'
    if '補正せず反論' in strategies:
        return '請求項を補正せず反論することで対応'
    return '応答'

def _fix_sjis_mojibake(t):
    """JP 庁 PDF（RKSJ / 90ms-RKSJ-H の CMap）で化けたテキストを cp932 で復元する。

    pypdf は当該 CMap 未実装のため 1 バイトずつ latin-1 として返すことがある
    （'拒絶理由通知書' → '\\x8b\\x91\\x90\\xa2...'）。pymupdf でも同様の化けが
    出る環境があるため、仮名が増える場合のみ復元結果を採用する（誤爆防止）。
    """
    if not t:
        return t

    def kana(s):
        return sum(1 for ch in s if '\u3040' <= ch <= '\u30ff')

    try:
        fixed = t.encode('latin-1', 'ignore').decode('cp932', 'replace')
    except Exception:
        return t
    if kana(fixed) > kana(t) and kana(fixed) >= 5:
        return fixed
    return t


def _extract_cited_refs_from_pdf(pdf_path, country):
    """从PDF中提取引用文献的专利号。

    使用简易方法：搜索文本中的专利号模式。
    JP文档搜索日文引用文献区域，US/EP搜索 References Cited 区域。
    """
    try:
        import fitz  # pymupdf
    except ImportError:
        return None

    try:
        doc = fitz.open(pdf_path)
        full_text = ''
        for page in doc:
            full_text += page.get_text()
        full_text = _fix_sjis_mojibake(full_text)

        # 搜索引用文献区域
        ref_section = _extract_reference_section(full_text, country)

        # 在引用区域中搜索专利号
        patent_numbers = _find_patent_numbers(ref_section or full_text)

        return patent_numbers[:20]  # 最多20个
    except Exception:
        return None

def _extract_reference_section(text, country):
    """提取引用文献区域"""
    if country == 'JP':
        # 日文：引用文献等 / 引用文献
        patterns = [r'【引用文献等】(.*?)(?:【|$)', r'引用文献等\n(.*?)(?:\n\n|$)']
    elif country == 'US':
        patterns = [r'References?\s*Cited(.*?)(?:\n\n|CLAIMS|$)']
    elif country == 'EP':
        patterns = [r'Documents?\s*cited(.*?)(?:\n\n|CLAIMS|$)']
    else:
        return None

    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE | re.DOTALL)
        if m:
            return m.group(1)
    return None

def _find_patent_numbers(text):
    """在文本中查找专利号"""
    numbers = []
    # 常见专利号格式
    patterns = [
        r'\b([A-Z]{2})\s*(\d{2,4})[\s\-/]*(\d{4,10})\b',  # CN 1234567 A
        r'\b(JP|US|EP|WO|CN|KR)\s*(\d{4})[\s\-]*(\d{4,7})\b',
        r'([A-Z]{2})\s*(\d{2,4})[\-/](\d{4,6})',
    ]
    for pat in patterns:
        matches = re.findall(pat, text, re.IGNORECASE)
        for m in matches:
            num = ''.join(m).upper()
            if num not in numbers and len(num) >= 8:
                numbers.append(num)
    return numbers

# ========== 报告生成 ==========

def generate_report(cn_oa_info, families_analysis, report_data,
                    family_map=None, ref_match_detail=None):
    """
    生成日文「本願の対応する外国出願の審査経緯について」报告。

    family_map:        ref_match.load_family_map() 的返回值（同族映射，可 None）
    ref_match_detail:  可选 list，用于回收逐件引例的判定明细（写入 familyAnalysis）
    """
    lines = []
    lines.append('')
    lines.append('■本願の対応外国出願の審査経緯について')
    lines.append('')

    # 提取 CN OA 的引例信息
    cited_refs = cn_oa_info.get('cited_refs', []) if cn_oa_info else []
    ref_ids = [r['id'] for r in cited_refs]
    ref_nums = [r['number'] for r in cited_refs]
    # v2.1.0：以 (引例id, 番号) 成对传入，报告才能写出「引例1」「引例2」
    ref_items = [(r.get('id', ''), r.get('number', '')) for r in cited_refs]

    # 按国别顺序输出
    country_order = ['JP', 'US', 'EP', 'KR', 'CN', 'WO', 'AU', 'CA', 'IN', 'TW']
    item_num = 0

    for country in country_order:
        if country not in families_analysis:
            continue
        item_num += 1
        analysis = families_analysis[country]
        final = analysis.get('final_outcome')
        oa_events = analysis.get('oa_events', [])
        response_strategy = analysis.get('response_strategy', '')
        meta = analysis.get('meta', {})

        country_name = _country_jp_name(country)

        # 判断是否有实审记录
        has_examination = len(oa_events) > 0
        has_response = len(analysis.get('response_events', [])) > 0

        lines.append(f'（４-{item_num}）対応する{country_name}出願では、')

        if not has_examination:
            # 无实审记录
            lines.append(f'実体審査がまだ開始されておりません。')
            lines.append('')
            continue

        # 构建引例描述
        ref_desc = _build_reference_description(
            oa_events, ref_items, country,
            family_map=family_map, detail_sink=ref_match_detail)
        lines.append(ref_desc)

        # 构建被驳回权利要求的描述
        rejected_claims = cn_oa_info.get('rejected_claims', '') if cn_oa_info else ''
        rejection_grounds = cn_oa_info.get('rejection_grounds', '') if cn_oa_info else ''

        # 构建应对描述
        if has_response:
            lines.append(f'これに対して、{response_strategy}、')
            lines.append(f'{_outcome_text(final, country)}となりました。')
        else:
            lines.append('')

        # 最终结果
        if has_response:
            pass  # already covered above
        elif final:
            lines.append(f'{_outcome_text(final, country)}となりました。')
        else:
            lines.append('審査継続中です。')

        lines.append('')

    # 如果没有任何外国出願有实审信息
    if item_num == 0:
        lines.append('現時点では、対応外国出願の審査経緯に関する情報はありません。')
        lines.append('')

    return '\n'.join(lines)

def _country_jp_name(code):
    """国别代码 → 日文名称"""
    names = {
        'JP': '日本', 'US': '米国', 'EP': '欧州', 'KR': '韓国',
        'CN': '中国', 'WO': '国際', 'AU': 'オーストラリア',
        'CA': 'カナダ', 'IN': 'インド', 'TW': '台湾',
        'NZ': 'ニュージーランド', 'IL': 'イスラエル',
    }
    return names.get(code, code)

def _outcome_text(final, country):
    """最终处分 → 日文描述"""
    if not final:
        return '審査継続中'
    status = final.get('status', '')
    if status in ('granted', 'allowed', 'issued', 'intended-to-grant'):
        return '特許査定'
    if status in ('rejected', 'refused'):
        return '拒絶査定'
    return final.get('label', status)

def _classify_pair(cn_ref, foreign_ref, family_map):
    """调用 ref_match 判定 CN 引例与外国引用文献的关系（v2.1.0）。

    ref_match 模块缺失时降级为 L1 号比对（仅同国别完全一致才算同一文献）。
    """
    if ref_match is not None:
        return ref_match.classify(cn_ref, foreign_ref, family_map)
    a = re.sub(r'[^A-Z0-9]', '', str(cn_ref).upper())
    b = re.sub(r'[^A-Z0-9]', '', str(foreign_ref).upper())
    if a and a == b:
        return {'verdict': 'same', 'level': 'L1', 'reason': '号一致（降级判定）'}
    return {'verdict': 'unknown', 'level': '-', 'reason': 'ref_match 未導入'}

def _build_reference_description(oa_events, cn_ref_nums, country,
                                 family_map=None, detail_sink=None):
    """构建引例描述文本。

    v2.1.0 要点（取代旧的「番号子串包含」判定，避免 205612 案那类误判）：
      L1 same     同国别・番号全等            → 「今回の引例Xが引用されて、」
      L2 family   番号不同但同一ファミリー    → 「今回の引例Xに対応する文献（Y）が引用されて、」
      L3 different 已确认属不同ファミリー      → 「今回の引例とは別のNつの文献が引用されて、」
      未確認       同族マップが無く判定不能    → 断定を避けた中立表現
    判定明细写入 detail_sink（逐件记录 cn_ref / foreign_ref / verdict / level / reason）。
    """
    # 从 OA 事件中提取外国引用文献（去重保序）
    foreign_refs = []
    for oa in oa_events:
        for ref in (oa.get('cited_refs') or []):
            if ref not in foreign_refs:
                foreign_refs.append(ref)

    if not oa_events:
        return '実体審査はまだ行われておりません。'

    oa_count = len(oa_events)

    # 归一化入参：支持 [(引例id, 番号), ...] 或 [番号, ...]
    norm_items = []
    for item in cn_ref_nums:
        if isinstance(item, (tuple, list)) and len(item) == 2:
            norm_items.append((str(item[0]), str(item[1])))
        else:
            norm_items.append((str(item), str(item)))

    # ===== 逐件判定 =====
    pairs = []
    for ref_id, cn_ref in norm_items:
        for fr in foreign_refs:
            v = _classify_pair(cn_ref, fr, family_map)
            pairs.append({'family': country, 'cn_ref_id': ref_id,
                          'cn_ref': cn_ref, 'foreign_ref': fr, **v})
    if detail_sink is not None:
        detail_sink.extend(pairs)

    matched_same = [p for p in pairs if p['verdict'] == 'same']
    matched_family = [p for p in pairs if p['verdict'] == 'family']

    # ===== L1：同一文献 =====
    if matched_same:
        labels = []
        for p in matched_same:
            lab = f'引例{match_ref_id(p["cn_ref_id"])}'
            if lab not in labels:
                labels.append(lab)
        return f'今回の{"、".join(labels)}が引用されて、'

    # ===== L2：同一ファミリーの文献（番号不同） =====
    if matched_family:
        items = []
        seen = set()
        for p in matched_family:
            lab = f'引例{match_ref_id(p["cn_ref_id"])}'
            if lab in seen:
                continue
            seen.add(lab)
            items.append((lab, p['foreign_ref']))
        desc = '、'.join(f'{lab}に対応する文献（{fr}）' for lab, fr in items)
        return f'今回の{desc}が引用されて、'

    # ===== 未命中 =====
    num_other = len(foreign_refs)
    if num_other:
        has_definite = any(p['verdict'] == 'different' for p in pairs)
        has_unknown = any(p['verdict'] == 'unknown' for p in pairs)
        if has_unknown and not has_definite:
            # 同族確認が済んでいない → 断定を避ける（family_map を用意して再実行）
            return (f'今回の引例とは別の{num_other}つの文献が引用されており、'
                    f'本願引例との同族関係は未確認です。')
        if num_other == 1:
            return '今回の引例とは別の1つの文献が引用されて、'
        return f'今回の引例とは別の{num_other}つの文献が引用されて、'

    return f'{oa_count}回の拒絶理由通知が発行され、'

def match_ref_id(ref_id):
    """CN OA 的引例标识 → 报告用「引例N」的数字部分。

    'D1' / '1' / '对比文件1' / '引例１' 均归一到 '1'。
    无法提取数字时返回原字符串（保底）。
    """
    s = str(ref_id).strip()
    m = re.search(r'\d+', s)
    return m.group(0) if m else s

# ========== 主入口 ==========

def main():
    parser = argparse.ArgumentParser(
        description='同族审查经过分析 — 生成日文「審査経緯」报告'
    )
    parser.add_argument('--report', required=True,
                        help='Path to download_report.json')
    parser.add_argument('--oa-file', default='',
                        help='Path to CN office action file (.docx)')
    parser.add_argument('--output', required=True,
                        help='Output directory (same as OPD download dir)')
    parser.add_argument('--family-map', default='',
                        help='Path to family_map.json（同族映射；缺省时自动查找 '
                             '<output>/family_map.json）。用于判定「同一文献／同一ファミリー」')
    args = parser.parse_args()

    report_path = Path(args.report)
    output_dir = Path(args.output)

    if not report_path.exists():
        print(f'ERROR: report file not found: {report_path}')
        sys.exit(1)

    with open(report_path, 'r') as f:
        report_data = json.load(f)

    # 0. 载入同族映射（family_map）
    family_map = None
    fm_path = args.family_map or (output_dir / 'family_map.json')
    if ref_match is not None:
        family_map = ref_match.load_family_map(fm_path)
        if family_map.get('by_ref'):
            print(f'Loaded family map: {fm_path} '
                  f'({len(family_map["groups"])} groups, '
                  f'{len(family_map["by_ref"])} refs)')
        else:
            family_map = None
            print(f'WARNING: family_map が見つかりません（{fm_path}）。'
                  f'同一文献判定は L1（番号一致）のみとなり、'
                  f'同族文献は「未確認」扱いになります。'
                  f'build_family_map.py で作成してください。')
    else:
        print('WARNING: ref_match モジュール未導入。L1 判定のみで動作します。')

    # 1. 解析 CN OA 文件
    cn_oa_info = None
    if args.oa_file and os.path.exists(args.oa_file):
        print(f'Parsing CN OA file: {args.oa_file}')
        try:
            cn_oa_info = extract_oa_info_from_docx(args.oa_file)
            print(f'  Cited references: {cn_oa_info["cited_refs"]}')
            print(f'  Rejected claims: {cn_oa_info["rejected_claims"]}')
            print(f'  Rejection grounds: {cn_oa_info["rejection_grounds"]}')
        except Exception as e:
            print(f'  WARNING: Failed to parse OA file: {e}')
            cn_oa_info = None
    else:
        if args.oa_file:
            print(f'WARNING: OA file not found: {args.oa_file}')
        print('No OA file provided. Complex mode report will be limited.')

    # 如果 OA 文件不可用，提供默认值
    if cn_oa_info is None:
        cn_oa_info = {
            'cited_refs': [],
            'rejected_claims': '',
            'rejection_grounds': '',
        }

    # 2. 分析外国审查文件
    print('Analyzing foreign examination documents...')
    families_analysis = analyze_foreign_examination(str(output_dir), report_data)

    for family, analysis in families_analysis.items():
        oa_count = len(analysis.get('oa_events', []))
        resp_count = len(analysis.get('response_events', []))
        final = analysis.get('final_outcome', {})
        print(f'  {family}: {oa_count} OA(s), {resp_count} response(s), outcome={final.get("status", "pending") if final else "pending"}')

    # 3. 生成报告
    print('Generating examination history report...')
    ref_match_detail = []
    report_text = generate_report(cn_oa_info, families_analysis, report_data,
                                  family_map=family_map,
                                  ref_match_detail=ref_match_detail)

    # 判定明细：把 L2／未確認 的組み合わせ提示出来，便于人工复核
    confirmed = [d for d in ref_match_detail
                 if d.get('verdict') in ('same', 'family')]
    unresolved = [d for d in ref_match_detail
                  if d.get('verdict') == 'unknown']
    for d in confirmed:
        print(f'  [引例{d.get("cn_ref_id")}] {d.get("cn_ref")} ⇔ '
              f'{d.get("foreign_ref")}: {d.get("verdict").upper()}'
              f'（{d.get("level")} / {d.get("reason")}）')
    if unresolved:
        print(f'  WARNING: 同族確認できなかった組み合わせが {len(unresolved)} 件あります：')
        for d in unresolved[:10]:
            print(f'    [引例{d.get("cn_ref_id")}] {d.get("cn_ref")} ⇔ '
                  f'{d.get("foreign_ref")} — {d.get("reason")}')

    # 写入 .txt 文件
    report_file = output_dir / 'examination_history_report.txt'
    with open(report_file, 'w', encoding='utf-8') as f:
        f.write(report_text)
    print(f'Report saved to: {report_file}')

    # 同时更新 download_report.json
    report_data['familyAnalysis'] = {
        'cn_oa': cn_oa_info,
        'families': families_analysis,
        'refMatchDetail': ref_match_detail,
        'familyMapSource': (family_map or {}).get('source'),
        'report_text': report_text
    }
    with open(report_path, 'w', encoding='utf-8') as f:
        json.dump(report_data, f, ensure_ascii=False, indent=2)
    print(f'Updated {report_path} with familyAnalysis.')

    # 输出报告内容到 stdout
    print('')
    print('=' * 60)
    print(report_text)
    print('=' * 60)

    return 0

if __name__ == '__main__':
    sys.exit(main())


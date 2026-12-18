#!/usr/bin/env python3
"""
新增特征检测脚本

将翻译后的中文权利要求与母案中文说明书进行比对，
检测外文权利要求中有、但母案中不存在的新增技术特征。

用法：
  python3 detect_new_features.py \
    --claims-cn 译文.txt \
    --parent-cn 母案中文.txt \
    -o new_features.csv
"""

import argparse
import csv
import re
import sys
from collections import defaultdict
from pathlib import Path


# 非技术虚词列表（中文）
CN_FUNCTION_WORDS = {
    '所述', '前述', '该', '上述', '一种', '其特征', '在于',
    '其中', '并且', '以及', '或者', '和', '与', '及',
    '至少', '能够', '用于', '基于', '根据', '通过',
    '具有', '包括', '包含', '构成', '设置', '配置',
    '连接', '安装', '固定', '支撑', '保持',
    '形成', '设置于', '配置于', '安装在',
    '其特征在于', '包括以下', '由以下',
    '第一', '第二', '第三', '第四', '第五',
    '第1', '第2', '第3',
}


def split_claims(text):
    """分割中文权利要求文本"""
    # 匹配 "权利要求X" 或 "权X" 或 独立行数字
    # 只认行首的权项起点；正文里的「如权利要求1所述」是引用，不是新的一项。
    # 编号须从 1 起逐项递增（取最长的一串），说明书里别的编号列表不会被当成权项。
    patterns = [
        re.compile(r'^[ \t\u3000]*[\[【［]\s*权利要求\s*(\d+)\s*[\]】］][ \t\u3000]*', re.MULTILINE),
        re.compile(r'^[ \t\u3000]*(\d+)\s*[\.\、．\)）][ \t\u3000]*', re.MULTILINE),
        re.compile(r'^[ \t\u3000]*权利要求\s*(\d+)\s*[\.\、．:：][ \t\u3000]*', re.MULTILINE),
    ]

    for pat in patterns:
        seqs, cur = [], []
        for m in pat.finditer(text):
            n = int(m.group(1))
            if n == 1:
                cur = [m]
                seqs.append(cur)
            elif cur and n == int(cur[-1].group(1)) + 1:
                cur.append(m)
        best = max(seqs, key=len) if seqs else []
        if best:
            ends = [mm.start() for mm in best[1:]]
            _tail = re.search(r'^[ \t\u3000]*(?:[\[【［]\s*)?(?:说明书|技术领域|摘要|说明书摘要)', text[best[-1].end():], re.MULTILINE)
            ends.append(best[-1].end() + _tail.start() if _tail else len(text))
            parts = ['']
            for mm, e in zip(best, ends):
                parts += [mm.group(1), text[mm.end():e]]
            claims = []
            # parts: [前导, num1, text1, num2, text2, ...]
            for i in range(1, len(parts), 2):
                num = parts[i]
                claim_text = parts[i+1] if i+1 < len(parts) else ''
                is_ind = '其特征在于' in claim_text
                claims.append({
                    'claim_no': int(num),
                    'text': claim_text.strip(),
                    'is_independent': is_ind,
                })
            return claims

    # 无法分割，整篇当一条
    return [{'claim_no': 1, 'text': text, 'is_independent': True}]


def extract_features(claim_text):
    """从权利要求文本中提取技术特征短语"""
    features = []

    # 按分句分割（；。；，）
    clauses = re.split(r'[；。;]', claim_text)
    if len(clauses) <= 1:
        clauses = re.split(r'[，,]', claim_text)

    for clause in clauses:
        clause = clause.strip()
        if not clause or len(clause) < 4:
            continue

        # 去掉开头虚词
        clause = re.sub(r'^(所述|前述|该|上述|其中[，,]?)\s*', '', clause)
        clause = re.sub(r'^(其特征在于[，,]?|包括[：:]?|包含[：:]?)\s*', '', clause)

        if len(clause) >= 4:
            # 提取名词短语作为特征标识
            # 保留核心名词+修饰语
            feature = clause[:80] if len(clause) > 80 else clause
            features.append(feature.strip())

    return features


def extract_key_terms(text):
    """从文本中提取关键技术词（2-6字的技术词汇）"""
    terms = set()

    # 匹配中文技术词（2-6连续汉字，不含虚词）
    words = re.findall(r'[\u4e00-\u9fff]{2,6}', text)
    for w in words:
        if w not in CN_FUNCTION_WORDS and len(w) >= 2:
            terms.add(w)

    # 匹配含数字/字母的技术标记
    alphanum = re.findall(r'[A-Za-z0-9\u4e00-\u9fff]+(?:[部器构件单元组块片板轴杆臂框体壳座架台面][\u4e00-\u9fff]*)', text)
    for a in alphanum:
        if len(a) >= 2:
            terms.add(a)

    return terms


def search_in_parent(feature, parent_text, parent_terms):
    """在母案说明书中搜索特征"""
    feature_terms = extract_key_terms(feature)
    if not feature_terms:
        return None, ''

    # 统计在母案中出现的术语比例
    found = 0
    found_terms = []
    total = len(feature_terms)

    for ft in feature_terms:
        # 在母案全文中搜索
        if ft in parent_text:
            found += 1
            found_terms.append(ft)
        elif ft in parent_terms:
            found += 0.8  # 部分匹配
            found_terms.append(f"{ft}(部分)")

    ratio = found / total if total > 0 else 0

    # 在母案中搜索完整短语
    exact_match = feature[:40] in parent_text if len(feature) >= 6 else False
    if exact_match:
        ratio = 1.0

    return ratio, ', '.join(found_terms[:5])


def classify_feature(ratio, feature, parent_text):
    """分类新增特征"""
    if ratio >= 0.8:
        return 'Type C'  # 基本存在，可能表述差异
    elif ratio >= 0.3:
        # 部分存在 → 可能是上位→下位
        return 'Type B'
    else:
        return 'Type A'  # 几乎不存在 → 纯新增


def analyze_scope_change(claims, parent_text, parent_claims):
    """分析保护范围变化"""
    changes = []

    # 比较独立权利要求特征数
    parent_ind = []
    for c in parent_claims:
        if c.get('is_independent'):
            parent_ind.append(c)

    foreign_ind = [c for c in claims if c['is_independent']]

    for i, fc in enumerate(foreign_ind):
        fc_features = extract_features(fc['text'])
        if i < len(parent_ind):
            pc_features = extract_features(parent_ind[i]['text'])
            if len(fc_features) < len(pc_features) - 1:
                changes.append({
                    'type': 'scope_wider',
                    'claim_no': fc['claim_no'],
                    'desc': f'外文独立权利要求特征数({len(fc_features)})少于母案({len(pc_features)})，保护范围可能更宽',
                })
            elif len(fc_features) > len(pc_features) + 2:
                changes.append({
                    'type': 'scope_narrower',
                    'claim_no': fc['claim_no'],
                    'desc': f'外文独立权利要求特征数({len(fc_features)})多于母案({len(pc_features)})，保护范围可能更窄',
                })

    # 比较从属权利要求数量
    foreign_dep = len([c for c in claims if not c['is_independent']])
    parent_dep = len([c for c in parent_claims if not c.get('is_independent')])

    if foreign_dep > parent_dep:
        changes.append({
            'type': 'more_dependent',
            'claim_no': '-',
            'desc': f'外文权利要求新增 {foreign_dep - parent_dep} 项从属权利要求，扩大了从属保护范围',
        })
    elif foreign_dep < parent_dep:
        changes.append({
            'type': 'fewer_dependent',
            'claim_no': '-',
            'desc': f'外文权利要求删除了 {parent_dep - foreign_dep} 项从属权利要求，保护范围可能缩小',
        })

    return changes


def main():
    parser = argparse.ArgumentParser(
        description='译文 vs 母案 新增特征检测')
    parser.add_argument('--claims-cn', required=True, help='翻译后的中文权利要求')
    parser.add_argument('--parent-cn', required=True, help='母案中文说明书')
    parser.add_argument('-o', '--output', default='new_features.csv',
                        help='输出 CSV 文件路径')

    args = parser.parse_args()

    # 读取
    claims_text = Path(args.claims_cn).read_text(encoding='utf-8')
    parent_text = Path(args.parent_cn).read_text(encoding='utf-8')

    # 解析
    claims = split_claims(claims_text)
    parent_claims = split_claims(parent_text)

    # 提取母案术语全集（用于快速匹配）
    parent_all_terms = extract_key_terms(parent_text)

    # 逐权项检测
    results = []
    for claim in claims:
        features = extract_features(claim['text'])
        for feature in features:
            ratio, found_terms = search_in_parent(feature, parent_text, parent_all_terms)
            feature_type = classify_feature(ratio, feature, parent_text)

            if feature_type in ('Type A', 'Type B'):
                # 评估影响
                if claim['is_independent'] and feature_type == 'Type A':
                    impact = '独占新增 → 缩小了独立权利要求保护范围'
                elif feature_type == 'Type A':
                    impact = '新增从属特征'
                elif feature_type == 'Type B':
                    impact = '保护范围限缩（上位→下位）'
                else:
                    impact = ''

                results.append({
                    'claim_no': claim['claim_no'],
                    'feature': feature[:100],
                    'feature_type': feature_type,
                    'parent_status': f"匹配度 {ratio:.0%}" + (f" ({found_terms})" if found_terms else ''),
                    'impact': impact,
                })

    # 保护范围变化分析
    scope_changes = analyze_scope_change(claims, parent_text, parent_claims)

    # 统计
    type_counts = defaultdict(int)
    for r in results:
        type_counts[r['feature_type']] += 1

    print("新增特征检测完成:", file=sys.stderr)
    print(f"  Type A (纯新增):  {type_counts.get('Type A', 0)}", file=sys.stderr)
    print(f"  Type B (上位→下位): {type_counts.get('Type B', 0)}", file=sys.stderr)
    print(f"  total features:    {len(results)}", file=sys.stderr)

    if scope_changes:
        print("\n保护范围变化:", file=sys.stderr)
        for sc in scope_changes:
            print(f"  [{sc['type']}] {sc['desc']}", file=sys.stderr)

    # 写入 CSV
    with open(args.output, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['claim_no', 'feature', 'feature_type',
                         'parent_status', 'impact'])
        for r in results:
            writer.writerow([r['claim_no'], r['feature'], r['feature_type'],
                            r['parent_status'], r['impact']])

        # 追加保护范围变化
        if scope_changes:
            writer.writerow([])
            writer.writerow(['# 保护范围变化提示'])
            for sc in scope_changes:
                writer.writerow([sc['claim_no'], sc['type'], sc['desc']])

    print(f"\n输出: {args.output}", file=sys.stderr)


if __name__ == '__main__':
    main()

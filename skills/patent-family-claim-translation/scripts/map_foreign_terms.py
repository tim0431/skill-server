#!/usr/bin/env python3
"""
同族/分案权利要求 术语映射脚本

将外文权利要求中的技术术语映射到母案中文术语。

两种模式：
  exact:   有母案外文原文 → 精确对照映射
  reverse: 无母案外文原文 → 从中文反向推理（准确度 80-90%）

用法：
  # 精确模式（有母案外文原文）
  python3 map_foreign_terms.py \
    --parent-cn 母案中文.txt \
    --parent-foreign 母案外文.txt \
    --foreign-claims 外文权利要求.txt \
    --lang JP \
    -o term_mapping.csv

  # 反向模式（无母案外文原文）
  python3 map_foreign_terms.py \
    --parent-cn 母案中文.txt \
    --foreign-claims 外文权利要求.txt \
    --mode reverse \
    --lang JP \
    -o term_mapping.csv
"""

import argparse
import csv
import re
import sys
from collections import defaultdict
from pathlib import Path


# ========== 日文术语提取 ==========

# 日文助词/虚词过滤（非技术术语）
JP_FUNCTION_WORDS = {
    'こと', 'もの', 'ため', 'よう', 'ところ', 'わけ', 'はず',
    'これ', 'それ', 'あれ', 'どれ', 'ここ', 'そこ', 'どこ',
    'この', 'その', 'あの', 'どの', 'こんな', 'そんな', 'あんな',
    'これら', 'それら', 'あれら',
    'さらに', 'また', 'そして', 'しかし', 'ただし', 'または',
    'あるいは', 'もしくは', 'ない', 'する', 'できる',
    'なる', 'いる', 'ある', 'おく', 'くる', 'いく',
    'もつ', '備える', '含む', '有する', '設ける', '構成する',
    '記載する', '対応する', '接続する', '接する', '当接する',
    '対向する', '配置する', '位置する',
    '備え', '含み', '有し', '設け', '構成され',
    '記載され', '対応し', '接続され',
    # 权利要求结构词（非技术术语）
    '請求項', '請求', '特許', '記載', '特徴', '発明',
    '一項', 'いずれか', '何れか', 'さらに', '少なくとも',
}

# 日文前缀（在搜索母案原文时剥离，以提高匹配率）
JP_PREFIXES = ['前記', '該', '当該', '上記', '同']

# 高频非技术片假名
JP_COMMON_KATAKANA = {
    'データ', 'ユーザー', 'システム', 'プログラム',
    'メモリ', 'バッファ', 'インターフェース', 'アプリケーション',
    'コンピュータ', 'サーバ', 'ネットワーク', 'ファイル',
}

# 片假名→中文 常见映射（高频词，用于反向模式）
KATAKANA_CN_MAP = {
    'ユニット': '单元',
    'モジュール': '模块',
    'センサ': '传感器',
    'デバイス': '器件',
    'レンズ': '透镜',
    'モータ': '马达',
    'アクチュエータ': '致动器',
    'コントローラ': '控制器',
    'プロセッサ': '处理器',
    'カメラ': '相机',
    'フレーム': '框体',
    'パネル': '面板',
    'ブラケット': '支架',
    'シャフト': '轴',
    'スプリング': '弹簧',
    'ギア': '齿轮',
    'ベアリング': '轴承',
    'バルブ': '阀',
    'ポンプ': '泵',
    'フィルタ': '滤波器',
    'アンテナ': '天线',
    'ケーブル': '线缆',
    'コネクタ': '连接器',
    'スイッチ': '开关',
    'ボタン': '按钮',
    'ディスプレイ': '显示器',
    'スクリーン': '屏幕',
    'バッテリ': '电池',
    'ヒータ': '加热器',
    'クーラ': '冷却器',
    'ライト': '灯',
    'ランプ': '灯',
    'レーザ': '激光',
    'イメージ': '图像',
    'パターン': '图案',
    'エリア': '区域',
    'ゾーン': '区域',
    'セクション': '部分',
    'コンポーネント': '组件',
    'エレメント': '元件',
    'アセンブリ': '组件',
    'ステージ': '台',
    'テーブル': '台',
    'プレート': '板',
    'シート': '片',
    'フィルム': '膜',
    'チューブ': '管',
    'パイプ': '管',
    'ロッド': '杆',
    'バー': '杆',
    'アーム': '臂',
    'レバー': '杆',
    'ハンドル': '手柄',
    'グリップ': '握把',
    'クランプ': '夹具',
    'ホルダ': '保持件',
    'ガイド': '引导件',
    'レール': '导轨',
    'スライダ': '滑块',
    'ローラ': '辊',
    'ベルト': '带',
    'チェーン': '链',
    'ワイヤ': '线',
    'ピン': '销',
    'ネジ': '螺钉',
    'ボルト': '螺栓',
    'ナット': '螺母',
    'ワッシャ': '垫圈',
    'シール': '密封件',
    'パッキン': '密封件',
    'ガスケット': '垫片',
    'オイル': '油',
    'グリース': '润滑脂',
    'フランジ': '凸缘',
    'リブ': '肋',
    'ボス': '凸台',
    'グルーブ': '槽',
    'スリット': '狭缝',
    'ノッチ': '切口',
    'ホール': '孔',
    'スロット': '槽',
    'チャネル': '通道',
    'パッセージ': '通路',
    'キャビティ': '腔',
    'チャンバ': '室',
    'ハウジング': '壳体',
    'ケース': '壳体',
    'カバー': '盖',
    'リッド': '盖',
    'キャップ': '帽',
    'ベース': '基座',
    'サポート': '支撑件',
    'マウント': '安装件',
}


def extract_jp_terms(text, min_len=2):
    """从日文文本中提取技术术语候选"""
    terms = []

    # 1. 汉字复合词（2+连续汉字，可能含数字/字母）
    kanji_compound = re.compile(r'[\u4e00-\u9fff\u3400-\u4dbf]{2,}')
    for m in kanji_compound.finditer(text):
        term = m.group()
        if term not in JP_FUNCTION_WORDS and len(term) >= min_len:
            terms.append(('kanji', term, m.start()))

    # 2. 片假名词（2+连续片假名，去长音符号）
    katakana_word = re.compile(r'[\u30a0-\u30ff]{2,}')
    for m in katakana_word.finditer(text):
        term = m.group().rstrip('ー')
        if term not in JP_COMMON_KATAKANA and len(term) >= 2:
            terms.append(('katakana', term, m.start()))

    # 3. 混合词：汉字+片假名 / 片假名+汉字
    mixed_ja = re.compile(r'[\u30a0-\u30ff\u4e00-\u9fff]{3,}')
    seen = {t[1] for t in terms}
    for m in mixed_ja.finditer(text):
        term = m.group()
        has_kana = bool(re.search(r'[\u30a0-\u30ff]', term))
        has_kanji = bool(re.search(r'[\u4e00-\u9fff]', term))
        if has_kana and has_kanji and term not in seen and len(term) >= 3:
            terms.append(('mixed', term, m.start()))

    # 4. 大写英文缩写/术语（含数字）
    eng_term = re.compile(r'[A-Z][A-Za-z0-9]{1,}(?:[-\s][A-Za-z0-9]+)?')
    for m in eng_term.finditer(text):
        term = m.group().strip()
        if len(term) >= 2 and term.upper() != term:  # 不全大写才可能是术语
            if not re.match(r'^[A-Z][a-z]+$', term) or len(term) > 3:
                continue
        if term not in seen and len(term) >= 2:
            terms.append(('eng', term, m.start()))

    # 去重 + 优先保留长词
    term_map = {}
    for typ, term, pos in terms:
        # 子串去重：如果已存在更长的词包含当前词，跳过
        is_substring = False
        for existing in list(term_map.keys()):
            if term in existing and term != existing:
                is_substring = True
                break
            if existing in term and existing != term:
                del term_map[existing]
        if not is_substring:
            if term not in term_map:
                term_map[term] = (typ, pos)

    return [(typ, term, pos) for term, (typ, pos) in sorted(term_map.items(), key=lambda x: x[1][1])]


# ========== 英文术语提取 ==========

# 英文高频非技术词
EN_COMMON_WORDS = {
    'the', 'a', 'an', 'is', 'are', 'was', 'were', 'be', 'been',
    'has', 'have', 'had', 'do', 'does', 'did', 'will', 'would',
    'can', 'could', 'may', 'might', 'shall', 'should', 'must',
    'it', 'its', 'they', 'them', 'their', 'this', 'that', 'these', 'those',
    'to', 'of', 'in', 'for', 'on', 'with', 'at', 'by', 'from',
    'as', 'or', 'and', 'not', 'but', 'if', 'so', 'than', 'then',
    'when', 'where', 'which', 'who', 'whom', 'whose',
    'said', 'such', 'each', 'all', 'any', 'some', 'both',
    'one', 'two', 'first', 'second', 'comprising', 'comprises',
    'including', 'includes', 'having', 'wherein', 'thereof',
    'configured', 'adapted', 'arranged', 'provided',
    'characterized', 'consisting', 'consists',
}


def extract_en_terms(text):
    """从英文文本中提取技术术语候选"""
    terms = []

    # 1. 大写开头的复合词（专有名词类）
    cap_compound = re.compile(
        r'(?:[A-Z][a-z]+\s+){0,2}[A-Z][a-z]+\s+(?:unit|device|apparatus|'
        r'system|module|member|element|component|section|portion|part|'
        r'means|mechanism|assembly|structure|circuit|processor|controller|'
        r'sensor|detector|actuator|motor|valve|switch)'
    )
    for m in cap_compound.finditer(text):
        term = m.group()
        terms.append(('compound', term, m.start()))

    # 2. 2-gram / 3-gram 技术术语候选
    words = re.findall(r'[A-Za-z][a-z]+', text)
    for i in range(len(words) - 1):
        bigram = f"{words[i]} {words[i+1]}"
        if (words[i][0].isupper() or words[i+1] not in EN_COMMON_WORDS):
            if all(w not in EN_COMMON_WORDS for w in bigram.split()):
                terms.append(('bigram', bigram.lower(), 0))

    # 3. 单个大写名词
    for m in re.finditer(r'\b([A-Z][a-z]{2,}(?:\s+(?:unit|device|apparatus|system|module|member|element|component|section|portion|part|means|mechanism|assembly|structure))?)\b', text):
        term = m.group()
        low = term.lower()
        if low not in EN_COMMON_WORDS:
            terms.append(('noun', term, m.start()))

    # 去重
    seen = set()
    unique = []
    for typ, term, pos in terms:
        low = term.lower()
        if low not in seen:
            seen.add(low)
            unique.append((typ, term, pos))

    return unique


# ========== 段落解析 ==========

def split_paragraphs(text, is_japanese=False):
    """将文本按段落拆分，返回 {段落号: 段落文本}"""
    if is_japanese:
        # 日文：匹配 【０００１】 或 【0001】
        pattern = re.compile(r'【([０-９0-9]+)】\s*')
    else:
        # 中文/英文：匹配 【0001】，以及 EP/US 说明书的 [0001]（方括号只认 4 位，免得吃掉 [1] 之类引用）
        pattern = re.compile(r'(?:【([0-9０-９]+)】|[\[［]([0-9０-９]{4})[\]］])\s*')

    paras = {}
    if not is_japanese:
        parts = [text[:0]]
        _ms = list(pattern.finditer(text))
        if _ms:
            parts = [text[:_ms[0].start()]]
            for _i, _m in enumerate(_ms):
                _end = _ms[_i + 1].start() if _i + 1 < len(_ms) else len(text)
                parts += [_m.group(1) or _m.group(2), text[_m.end():_end]]
    else:
        parts = pattern.split(text)
    # parts[0] = 标题前的文本，parts[1]=段落号, parts[2]=段落内容, ...
    for i in range(1, len(parts), 2):
        para_num = parts[i]
        para_text = parts[i+1] if i+1 < len(parts) else ''
        # 日文全角数字转换
        if True:
            para_num = para_num.translate(str.maketrans(
                '０１２３４５６７８９', '0123456789'))
        para_num = str(int(para_num)).zfill(4)
        paras[para_num] = para_text.strip()
    return paras


def split_claims(text):
    """分割权利要求文本，返回 [{claim_no, text, is_independent}]"""
    # 日文
    jp_pattern = re.compile(r'(?:【請求項(\d+)】|【請求項([０-９]+)】|請求項(\d+)[\.\s])')
    # 中文
    cn_pattern = re.compile(r'(?:权利要求\s*(\d+)|(?<!\d)(\d+)[\.\、]\s)')
    # 英文
    en_pattern = re.compile(r'(?:Claim\s+(\d+)|(\d+)\.\s)')

    claims = []
    # 尝试日文匹配
    matches = list(jp_pattern.finditer(text))
    if matches:
        for i, m in enumerate(matches):
            num = m.group(1) or m.group(2) or m.group(3)
            if num:
                num = num.translate(str.maketrans('０１２３４５６７８９', '0123456789'))
            start = m.end()
            end = matches[i+1].start() if i+1 < len(matches) else len(text)
            claim_text = text[start:end].strip()
            is_ind = 'を特徴とする' in claim_text or '特徴とする' in claim_text
            claims.append({'claim_no': int(num), 'text': claim_text, 'is_independent': is_ind})
        return claims

    # 尝试中文匹配
    matches = list(cn_pattern.finditer(text))
    if matches:
        for i, m in enumerate(matches):
            num = m.group(1) or m.group(2)
            start = m.end()
            end = matches[i+1].start() if i+1 < len(matches) else len(text)
            claim_text = text[start:end].strip()
            is_ind = '其特征在于' in claim_text
            claims.append({'claim_no': int(num), 'text': claim_text, 'is_independent': is_ind})
        return claims

    # 尝试英文匹配
    matches = list(en_pattern.finditer(text))
    if matches:
        for i, m in enumerate(matches):
            num = m.group(1) or m.group(2)
            start = m.end()
            end = matches[i+1].start() if i+1 < len(matches) else len(text)
            claim_text = text[start:end].strip()
            is_ind = 'characterized' in claim_text.lower()
            claims.append({'claim_no': int(num), 'text': claim_text, 'is_independent': is_ind})
        return claims

    # 无法分割，整个当一条
    return [{'claim_no': 1, 'text': text, 'is_independent': True}]


# ========== 术语映射 ==========

def map_exact_mode(parent_cn_text, parent_foreign_text, foreign_claims_text, lang):
    """精确模式：利用母案外文原文做术语对照"""
    results = []

    # 提取外文权利要求术语
    if lang == 'JP':
        claim_terms = extract_jp_terms(foreign_claims_text)
        parent_paras = split_paragraphs(parent_foreign_text, is_japanese=True)
        cn_paras = split_paragraphs(parent_cn_text, is_japanese=False)
    else:
        claim_terms = extract_en_terms(foreign_claims_text)
        parent_paras = split_paragraphs(parent_foreign_text, is_japanese=False)
        cn_paras = split_paragraphs(parent_cn_text, is_japanese=False)

    for typ, term, _ in claim_terms:
        if lang == 'JP' and term in JP_FUNCTION_WORDS:
            continue
        if lang == 'EN' and term.lower() in EN_COMMON_WORDS:
            continue

        # 搜索用术语：剥离日文前缀（前記/該/当該/上記/同）
        search_term = term
        if lang == 'JP':
            for prefix in JP_PREFIXES:
                if search_term.startswith(prefix) and len(search_term) > len(prefix):
                    search_term = search_term[len(prefix):]
                    break

        # 在母案外文原文中搜索该术语
        found_paras = []
        for para_num, para_text in parent_paras.items():
            # 搜索原始术语和剥前缀后的术语
            if term in para_text or (search_term != term and search_term in para_text):
                found_paras.append(para_num)

        if found_paras:
            # 取首次出现的段落号
            first_para = found_paras[0]
            # 获取对应的中文段落
            cn_text = cn_paras.get(first_para, '')
            target_cn = ''
            match_type = 'exact'

            if cn_text:
                # 在中文段落中查找可能的对应译词
                # 策略：取日文术语前后的上下文，在中文中找对应位置
                if lang == 'JP' and re.search(r'[\u4e00-\u9fff]', term):
                    # 漢字词 → 在中文段落中找相同漢字
                    # 先尝试在所有 cn_paras 中找更精确的匹配
                    best_match = ''
                    for pn in found_paras[:3]:
                        cn = cn_paras.get(pn, '')
                        if term in cn:
                            best_match = term
                            break
                        # 部分匹配
                        for ch in term:
                            if ch not in cn:
                                break
                        else:
                            best_match = term
                            break

                    target_cn = best_match if best_match else term
                elif lang == 'JP':
                    # 片假名 → 从 KATAKANA_CN_MAP 找
                    target_cn = KATAKANA_CN_MAP.get(term, term)
                elif lang == 'EN':
                    # 英文 → 在中文中搜索
                    # 简单策略：看中文段落是否包含可能的译词
                    target_cn = term  # 保留原词让 AI 确认

                match_type = 'exact' if target_cn else 'partial'
        else:
            # 母案外文中找不到 → not_found
            # （精确模式下找不到就是找不到，不做二次推测）
            if lang == 'JP':
                # 纯片假名 → 尝试从 KATAKANA_CN_MAP 找概念映射
                target_cn = KATAKANA_CN_MAP.get(search_term, '')
                match_type = 'concept' if target_cn else 'not_found'
            else:
                target_cn = ''
                match_type = 'not_found'
            first_para = ''

        results.append({
            'source_term': term,
            'source_lang': lang,
            'target_cn': target_cn,
            'parent_para': first_para,
            'match_type': match_type,
            'term_type': typ,
        })

    return results


def map_reverse_mode(parent_cn_text, foreign_claims_text, lang):
    """反向模式：无母案外文原文，从中文反向推理"""
    results = []
    cn_paras = split_paragraphs(parent_cn_text, is_japanese=False)

    if lang == 'JP':
        claim_terms = extract_jp_terms(foreign_claims_text)
    else:
        claim_terms = extract_en_terms(foreign_claims_text)

    for typ, term, _ in claim_terms:
        if lang == 'JP' and term in JP_FUNCTION_WORDS:
            continue
        if lang == 'EN' and term.lower() in EN_COMMON_WORDS:
            continue

        target_cn = ''
        match_type = 'not_found'
        found_para = ''

        if lang == 'JP':
            # 策略1：漢字词 → 在中文中直接搜索相同漢字
            if re.search(r'[\u4e00-\u9fff]', term):
                for para_num, para_text in cn_paras.items():
                    if term in para_text:
                        target_cn = term
                        found_para = para_num
                        match_type = 'partial'  # 汉日同形但需AI确认
                        break
                # 策略1b：部分漢字匹配
                if not target_cn:
                    kanji_chars = re.findall(r'[\u4e00-\u9fff]', term)
                    if len(kanji_chars) >= 2:
                        for para_num, para_text in cn_paras.items():
                            if all(c in para_text for c in kanji_chars):
                                target_cn = term  # 保留为候选
                                found_para = para_num
                                match_type = 'partial'
                                break

            # 策略2：片假名 → 查映射表
            if not target_cn and typ == 'katakana':
                target_cn = KATAKANA_CN_MAP.get(term, '')
                if target_cn:
                    # 验证映射的中文是否在母案中出现
                    for para_num, para_text in cn_paras.items():
                        if target_cn in para_text:
                            found_para = para_num
                            match_type = 'concept'
                            break
                    if not found_para:
                        match_type = 'concept'  # 映射词存在但母案用词不同

        elif lang == 'EN':
            # 英文 → 在中文中搜索可能对应
            # 简单关键词搜索
            search_terms = [term.lower()]
            # 拆分复合词
            if ' ' in term:
                search_terms.extend(term.lower().split())

            for st in search_terms:
                if len(st) <= 2:
                    continue
                for para_num, para_text in cn_paras.items():
                    if st.lower() in para_text.lower():
                        target_cn = st  # 保留候选
                        found_para = para_num
                        match_type = 'concept'
                        break
                if found_para:
                    break

        if not target_cn:
            target_cn = ''
            match_type = 'not_found'

        results.append({
            'source_term': term,
            'source_lang': lang,
            'target_cn': target_cn,
            'parent_para': found_para,
            'match_type': match_type,
            'term_type': typ,
        })

    return results


def main():
    parser = argparse.ArgumentParser(
        description='外文权利要求术语 → 母案中文术语 映射')
    parser.add_argument('--parent-cn', required=True, help='母案中文说明书 (纯文本)')
    parser.add_argument('--parent-foreign', help='母案外文原文 (纯文本)')
    parser.add_argument('--foreign-claims', required=True, help='外文权利要求 (纯文本)')
    parser.add_argument('--lang', required=True, choices=['JP', 'EN'],
                        help='外文权利要求语言')
    parser.add_argument('--mode', default='exact', choices=['exact', 'reverse'],
                        help='映射模式: exact(有外文原文) / reverse(无外文原文)')
    parser.add_argument('-o', '--output', default='term_mapping.csv',
                        help='输出 CSV 文件路径')

    args = parser.parse_args()

    # 读取文件
    parent_cn = Path(args.parent_cn).read_text(encoding='utf-8')
    foreign_claims = Path(args.foreign_claims).read_text(encoding='utf-8')

    # 模式判断
    if args.mode == 'exact' and not args.parent_foreign:
        print("⚠️  未提供 --parent-foreign，自动切换到 reverse 模式", file=sys.stderr)
        args.mode = 'reverse'

    if args.mode == 'exact':
        parent_foreign = Path(args.parent_foreign).read_text(encoding='utf-8')
        results = map_exact_mode(parent_cn, parent_foreign, foreign_claims, args.lang)
    else:
        results = map_reverse_mode(parent_cn, foreign_claims, args.lang)

    # 统计
    stats = defaultdict(int)
    for r in results:
        stats[r['match_type']] += 1

    print(f"术语映射完成:", file=sys.stderr)
    print(f"  exact:     {stats.get('exact', 0)}", file=sys.stderr)
    print(f"  partial:   {stats.get('partial', 0)}", file=sys.stderr)
    print(f"  concept:   {stats.get('concept', 0)}", file=sys.stderr)
    print(f"  not_found: {stats.get('not_found', 0)}", file=sys.stderr)
    print(f"  total:     {len(results)}", file=sys.stderr)

    # 写入 CSV
    with open(args.output, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['source_term', 'source_lang', 'target_cn',
                         'parent_para', 'match_type', 'term_type'])
        for r in results:
            writer.writerow([r['source_term'], r['source_lang'], r['target_cn'],
                            r['parent_para'], r['match_type'], r['term_type']])

    print(f"输出: {args.output}", file=sys.stderr)


if __name__ == '__main__':
    main()

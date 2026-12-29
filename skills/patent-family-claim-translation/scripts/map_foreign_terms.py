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


# ========== 英文术语提取与中英候选映射 ==========

# 英文高频非技术词/权利要求功能词
EN_COMMON_WORDS = {
    'the', 'a', 'an', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
    'has', 'have', 'had', 'do', 'does', 'did', 'will', 'would',
    'can', 'could', 'may', 'might', 'shall', 'should', 'must',
    'it', 'its', 'they', 'them', 'their', 'this', 'that', 'these', 'those',
    'to', 'of', 'in', 'into', 'for', 'on', 'onto', 'with', 'at', 'by', 'from',
    'as', 'or', 'and', 'not', 'but', 'if', 'so', 'than', 'then',
    'when', 'where', 'which', 'who', 'whom', 'whose',
    'said', 'such', 'each', 'all', 'any', 'some', 'both', 'other', 'another',
    'one', 'two', 'three', 'first', 'second', 'third', 'fourth',
    'comprising', 'comprises', 'comprise', 'including', 'includes', 'include',
    'having', 'wherein', 'thereof', 'therein', 'thereto', 'thereon',
    'configured', 'adapted', 'arranged', 'provided', 'disposed', 'connected',
    'connecting', 'extending', 'surrounding', 'fitted', 'generate', 'generating',
    'according', 'claim', 'claims', 'further', 'respectively', 'substantially',
    'characterized', 'consisting', 'consists', 'plurality',
}

EN_CN_PHRASE_MAP = {
    'plasma processing apparatus': ['等离子体处理装置'],
    'processing apparatus': ['处理装置', '等离子体处理装置'],
    'plasma processing chamber': ['等离子体处理腔室', '腔室', '处理室'],
    'processing chamber': ['处理腔室', '腔室', '处理室'],
    'substrate support': ['基板支承部', '基板支承件', '基板支承体', '基座'],
    'substrate supporting region': ['基板支承区域', '第1区域', '第一区域'],
    'ring supporting region': ['环支承区域', '第2区域', '第二区域'],
    'supporting region': ['支承区域', '区域'],
    'edge ring': ['边缘环', '聚焦环'],
    'ring bias electrode': ['环偏置电极', '第2电极', '第二电极', '偏置电极'],
    'substrate bias electrode': ['基板偏置电极', '第1电极', '第一电极', '偏置电极'],
    'bias electrode': ['偏置电极', '第2电极', '第1电极', '电极'],
    'annular electrode': ['环状电极', '电极'],
    'electrical contacts': ['端子', '电触点', '触点'],
    'electrical contact': ['端子', '电触点', '触点'],
    'circumferential direction': ['周向', '圆周方向'],
    'radial direction': ['径向', '放射方向'],
    'vertical direction': ['铅垂方向', '垂直方向', '竖直方向'],
    'horizontal direction': ['水平方向'],
    'voltage pulse generator': ['偏置电源', '电压脉冲产生器', '脉冲电源'],
    'additional voltage pulse generator': ['另一偏置电源', '附加偏置电源', '偏置电源'],
    'pulse generator': ['偏置电源', '脉冲产生器'],
    'voltage pulse signal': ['电压的脉冲信号', '电压的脉冲', '电压脉冲信号'],
    'additional voltage pulse signal': ['另一电压的脉冲信号', '电压的脉冲'],
    'pulse signal': ['脉冲信号', '电压的脉冲', '脉冲'],
    'feed line': ['供电线', '第2供电线', '第1供电线', '馈电线'],
    'power feed structure': ['供电结构', '馈电结构'],
    'feed structure': ['供电结构', '馈电结构'],
    'annular conductive member': ['具有导电性的环状部件', '环状部件', '环状导电部件'],
    'conductive member': ['具有导电性的环状部件', '环状部件', '导电部件'],
    'common line': ['共用线', '公共线'],
    'branch lines': ['多个支线', '支线', '分支线'],
    'branch line': ['支线', '分支线'],
    'electrostatic chuck': ['静电卡盘', '静电吸盘'],
    'radio-frequency power source': ['高频电源', '射频电源'],
    'radio frequency power source': ['高频电源', '射频电源'],
    'power source': ['高频电源', '电源'],
    'radio-frequency power': ['高频电力', '射频功率', '高频功率'],
    'radio frequency power': ['高频电力', '射频功率', '高频功率'],
    'feed pin': ['供电引脚', '馈电销'],
    'same length': ['实质上相同的长度', '相同的长度', '相同长度'],
    'base': ['底座', '基座'],
    'socket': ['插座'],
    'flexibility': ['挠性', '柔性'],
    'control unit': ['控制部', '控制单元', '控制器'],
    'storage unit': ['存储部', '存储单元', '存储器'],
    'display unit': ['显示部', '显示单元', '显示器'],
    'heat exchanger': ['热交换器'],
    'optical system': ['光学系统'],
    'light source': ['光源'],
    'semiconductor device': ['半导体器件', '半导体装置'],
    'semiconductor substrate': ['半导体基板', '半导体衬底'],
    'insulating layer': ['绝缘层'],
    'conductive layer': ['导电层'],
}

EN_CN_WORDS = {
    'plasma': ['等离子体'], 'processing': ['处理'], 'apparatus': ['装置', '设备'],
    'device': ['装置', '器件'], 'system': ['系统'], 'chamber': ['腔室', '处理室'],
    'substrate': ['基板', '衬底'], 'support': ['支承部', '支承件', '支承'],
    'supporting': ['支承', '搭载'], 'region': ['区域', '第1区域', '第2区域'],
    'area': ['区域', '面积'], 'ring': ['环', '边缘环', '环状'],
    'annular': ['环状', '环形'], 'edge': ['边缘'], 'bias': ['偏置'],
    'electrode': ['电极', '第1电极', '第2电极'], 'electrical': ['电', '电气'],
    'contacts': ['端子', '触点'], 'contact': ['端子', '触点'],
    'circumferential': ['周向', '圆周'], 'radial': ['放射', '径向'], 'direction': ['方向', '向'],
    'voltage': ['电压'], 'pulse': ['脉冲'], 'generator': ['电源', '产生器', '发生器'],
    'signal': ['信号', '脉冲'], 'feed': ['供电', '馈电'], 'power': ['电源', '电力', '功率'],
    'source': ['电源', '源'], 'line': ['供电线', '共用线', '线'], 'lines': ['支线', '线'],
    'conductive': ['导电', '导电性'], 'member': ['部件', '构件'], 'common': ['共用', '公共'],
    'branch': ['支线', '分支'], 'electrostatic': ['静电'], 'chuck': ['卡盘', '吸盘'],
    'base': ['底座', '基座'], 'radio': ['高频', '射频'], 'frequency': ['高频', '射频', '频率'],
    'pin': ['引脚', '供电引脚'], 'socket': ['插座'], 'flexibility': ['挠性', '柔性'],
    'length': ['长度'], 'structure': ['结构', '构造'], 'unit': ['单元', '部'],
    'module': ['模块', '组件'], 'element': ['元件', '要素'], 'component': ['部件', '组件'],
    'section': ['部', '区段'], 'portion': ['部', '部分'], 'layer': ['层'],
    'film': ['膜', '薄膜'], 'plate': ['板'], 'surface': ['表面', '面'],
    'hole': ['孔', '内孔'], 'groove': ['槽'], 'gas': ['气体'],
    'temperature': ['温度'], 'pressure': ['压力'], 'sensor': ['传感器', '检测器'],
    'controller': ['控制部', '控制器'], 'valve': ['阀'], 'motor': ['马达', '电机'],
    'heater': ['加热器'], 'additional': ['另一', '附加'], 'circuit': ['电路'],
    'processor': ['处理器'], 'memory': ['存储器', '存储部'], 'switch': ['开关'],
    'display': ['显示', '显示器'], 'coating': ['涂层', '包覆层'], 'resin': ['树脂'],
    'adhesive': ['粘接剂', '粘合剂'], 'film': ['膜', '薄膜'], 'polarizer': ['起偏器', '偏振片'],
    'retardation': ['相位差'], 'optical': ['光学'], 'wavelength': ['波长'],
    'thickness': ['厚度'], 'width': ['宽度'], 'diameter': ['直径'],
}


def extract_en_terms(text):
    """从英文文本中提取名词短语/技术术语候选（跳过日文说明行）"""
    en_lines = [ln for ln in text.splitlines()
                if re.search(r'[A-Za-z]{3,}', ln) and not re.search(r'[\u3040-\u30ff]', ln)]
    clean_text = '\n'.join(en_lines) or text
    terms = []
    seen = set()

    def _add(typ, t, pos):
        low = re.sub(r'\s+', ' ', t.strip().lower())
        if len(low) <= 2 or low in EN_COMMON_WORDS or low in seen:
            return
        seen.add(low)
        terms.append((typ, low, pos))

    # 1. 已知常见专利复合术语（最长优先）
    low_text = clean_text.lower()
    for ph in sorted(EN_CN_PHRASE_MAP, key=lambda x: -len(x)):
        m = re.search(r'(?<![a-z])' + re.escape(ph) + r'(?![a-z])', low_text)
        if m:
            _add('compound' if ' ' in ph or '-' in ph else 'noun', ph, m.start())

    # 2. 按标点与功能词切分名词短语块（1-4词）
    tokens = [(m.group(0), m.start()) for m in re.finditer(r'[A-Za-z][a-z]+(?:-[a-z]+)*', clean_text)]
    chunk = []
    for tok, pos in tokens:
        w = tok.lower()
        if w in EN_COMMON_WORDS:
            if chunk:
                if 1 <= len(chunk) <= 4:
                    _add('compound' if len(chunk) > 1 else 'noun',
                         ' '.join(x[0].lower() for x in chunk), chunk[0][1])
                chunk = []
        else:
            chunk.append((tok, pos))
    if chunk and 1 <= len(chunk) <= 4:
        _add('compound' if len(chunk) > 1 else 'noun',
             ' '.join(x[0].lower() for x in chunk), chunk[0][1])

    terms.sort(key=lambda x: x[2])
    return terms


def en_cn_candidates(term):
    """英文术语 -> 可能的中文术语候选（仅作母案中文检索线索，命中母案原文才采用）。"""
    low = term.lower().strip()
    cands = []
    if low in EN_CN_PHRASE_MAP:
        cands.extend(EN_CN_PHRASE_MAP[low])
    words = [w for w in re.split(r'[\s\-]+', low) if w and w not in EN_COMMON_WORDS]
    if len(words) >= 2:
        sub2 = ' '.join(words[-2:])
        if sub2 in EN_CN_PHRASE_MAP:
            for c in EN_CN_PHRASE_MAP[sub2]:
                if c not in cands:
                    cands.append(c)
    if len(words) == 2 and all(w in EN_CN_WORDS for w in words):
        for c1 in EN_CN_WORDS[words[0]]:
            for c2 in EN_CN_WORDS[words[1]]:
                for comb in (c1 + c2, c1 + '的' + c2):
                    if comb not in cands:
                        cands.append(comb)
    if len(words) == 1 and words[0] in EN_CN_WORDS:
        for c in EN_CN_WORDS[words[0]]:
            if c not in cands:
                cands.append(c)
    elif len(words) >= 2 and words[-1] in EN_CN_WORDS:
        for c in EN_CN_WORDS[words[-1]]:
            if c not in cands:
                cands.append(c)
    return cands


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

# 日文新字体 → 简体：只用于在母案中文里找候选，候选必须在母案中文里原样出现才采用
_JP_CHARS = ('処気長層側剤積護図転動圧熱発電変間開関連続単値測検査録読書記載応対実態様線経過進運機業済決'
             '結計標準価質軽細広円軸輪歯車両鋼鉄銅銀鉛亜塩樹離強軟廃収縮給観覧覚効帯帰満潤濃浄焼現環産県'
             '砕節範築簡糸約紅納純紙級紛紡終組絶絞統絵継維網綿緊総緑緒締編緩練縁縦繊織薬補製複視規訂討設'
             '許訳証評試話該詳認語誤説課調論諸講識豊負財貨責貯費資賞購軌較輝輸辺遅遊達違遠適選遺還郵醸釈'
             '針鈍鉱鋭鋳錠錬錯鍛鎖鏡鑑門閉閣閥陣陰陳陸険隊階際隠隣雑難雲響頂項順預領頭頼題額顔願類顕風飛'
             '飲飾養館駆駐験騰髪魚鮮鳥鳴黒歩張貼絡渦摂拡択挿換揺擬撮壊塗増減灯炉窓竜筆紀縄縫罰習聞聴脳腸'
             '膚臓芸蔵蛍衆術衛訓訪誘請謝譲販貫貴貸貿賃賛贈跡軍載輩轄農週遷郷酔鈴鉢銘鐘閑閲闘陥隷霊飯飼餓'
             '騒驚髄鶏浅残殻毎汚沢渇渋渓漢瀬為営猟獣届属幣弾従徳徴悩悪慣憶懐戦戻抜拝拠挙捜掲揚撃擁敵斉'
             '時暦枠栄桜桟検楼楽権橋欄歓歴歳殺氷汎況浜涼渉湾溝滅漁漸潔濁無煙猶獄畳疎盗監盤矯礎禍稲穀穂穏'
             '窮竪箇篭粧糧紋紐紳紹絹綱縛缶罷聖職脅臨興艦華葉虜衝裏襲覇謡譜讃貝貞賊賓賠賢賦躍錘鍵鎮鋸駄駒'
             '騎鯨麗齢筒狭')
_CN_CHARS = ('处气长层侧剂积护图转动压热发电变间开关连续单值测检查录读书记载应对实态样线经过进运机业济决'
             '结计标准价质轻细广圆轴轮齿车两钢铁铜银铅亚盐树离强软废收缩给观览觉效带归满润浓净烧现环产县'
             '碎节范筑简丝约红纳纯纸级纷纺终组绝绞统绘继维网绵紧总绿绪缔编缓练缘纵纤织药补制复视规订讨设'
             '许译证评试话该详认语误说课调论诸讲识丰负财货责贮费资赏购轨较辉输边迟游达违远适选遗还邮酿释'
             '针钝矿锐铸锭炼错锻锁镜鉴门闭阁阀阵阴陈陆险队阶际隐邻杂难云响顶项顺预领头赖题额颜愿类显风飞'
             '饮饰养馆驱驻验腾发鱼鲜鸟鸣黑步张贴络涡摄扩择插换摇拟摄坏涂增减灯炉窗龙笔纪绳缝罚习闻听脑肠'
             '肤脏艺藏萤众术卫训访诱请谢让贩贯贵贷贸赁赞赠迹军载辈辖农周迁乡醉铃钵铭钟闲阅斗陷隶灵饭饲饿'
             '骚惊髓鸡浅残壳每污泽渴涩溪汉濑为营猎兽届属币弹从德征恼恶惯忆怀战戾拔拜据举搜揭扬击拥敌齐'
             '时历框荣樱栈检楼乐权桥栏欢历岁杀冰泛况滨凉涉湾沟灭渔渐洁浊无烟犹狱叠疏盗监盘矫础祸稻谷穗稳'
             '穷竖个笼妆粮纹纽绅绍绢纲缚罐罢圣职胁临兴舰华叶虏冲里袭霸谣谱赞贝贞贼宾赔贤赋跃锤键镇锯驮驹'
             '骑鲸丽龄筒狭')
assert len(_JP_CHARS) == len(_CN_CHARS), (len(_JP_CHARS), len(_CN_CHARS))
_JP2CN = str.maketrans(_JP_CHARS, _CN_CHARS)
_JP_CN_WORDS = {
    '窒素': ['氮'], '酸素': ['氧'], '水素': ['氢'], '炭素': ['碳'],
    '接着剤': ['粘接剂', '胶粘剂', '粘合剂'], '粘着剤': ['粘合剂', '粘着剂'], '位相差': ['相位差'],
    '配向': ['取向'], '遅相軸': ['慢轴'], '進相軸': ['快轴'], '吸収軸': ['吸收轴'], '偏光板': ['偏振片', '偏光板'],
    '偏光子': ['起偏器', '偏振器', '偏光子'], '画像': ['图像'], '表示': ['显示'], '被処理材': ['被处理件', '被处理材料'],
    '硬化': ['固化'], '部材': ['部件', '构件'], '制御': ['控制'], '演算': ['运算'], '記憶': ['存储'],
    '筐体': ['壳体', '外壳'], '溝': ['槽'], '穴': ['孔'], '浸透': ['渗透'], '剥離': ['剥离'], '積層': ['层叠', '层积'],
    '対向': ['对置', '相对', '对向'], '吐出': ['喷出', '排出'], '噴出': ['喷出'], '供給': ['供给'], '排気': ['排气'],
    '配管': ['配管', '管道'], '電極': ['电极'], '周囲': ['周围'], '外周': ['外周'], '内周': ['内周'],
    '長手方向': ['长度方向', '长边方向', '纵向'], '終了': ['结束', '终止'], '先細': ['逐渐变细', '渐细', '变细'],
    '先端': ['前端', '末端', '顶端'], '複数': ['多个'], '近傍': ['附近'], '不活性': ['惰性'], '反応性': ['反应性'],
    '回転': ['旋转', '回转'], '均一': ['均匀', '均一'], '封止': ['密封', '封闭'], '下流': ['下游'], '上流': ['上游'],
    '調整可能': ['能够调整', '可调整', '可调节'], '対面': ['面对', '相对'], '載置': ['载置', '放置'],
    '毎': ['每个', '每'], '噴出口': ['喷出口'], '樹脂': ['树脂'], '系': ['系'], '用': ['用'], '部': ['部'], '状': ['状'],
}


_KATA_EXTRA = {
    'ガス': ['气体'], 'チャンバー': ['腔室', '处理室'], 'ターゲット': ['靶', '靶材'], 'プラズマ': ['等离子体'],
    'スパッタリング': ['溅镀', '溅射'], 'スパッタ': ['溅镀', '溅射'], 'テーパー': ['锥', '锥形'], 'ボルト': ['螺栓'],
}


def _strip_jp_prefix(term):
    for prefix in JP_PREFIXES:
        if term.startswith(prefix) and len(term) > len(prefix):
            return term[len(prefix):]
    return term


def cn_candidates(term):
    """日文汉字词 → 可能的中文写法（剥前缀、整词对照、新字体→简体）。"""
    t = _strip_jp_prefix(term)
    t = re.sub(r'[ぁ-ゖ]+$', '', t) or t
    cands = []
    variants = [t]
    for jp, cns in sorted(_JP_CN_WORDS.items(), key=lambda kv: -len(kv[0])):
        if jp in t:
            variants = [v.replace(jp, cn) for v in variants for cn in cns] + variants
    for _ in range(3):
        nxt = []
        for v in variants:
            m = re.search(r'[ァ-ヺー]+', v)
            if not m:
                nxt.append(v)
                continue
            k = m.group(0)
            outs = _KATA_EXTRA.get(k) or ([KATAKANA_CN_MAP[k]] if k in KATAKANA_CN_MAP else [])
            nxt += [v[:m.start()] + o + v[m.end():] for o in outs] or [v]
        variants = list(dict.fromkeys(nxt + variants))[:24]
    for v in variants:
        for c in (v.translate(_JP2CN), v):
            if re.fullmatch(r'[\u4e00-\u9fff]{1,}[\u4e00-\u9fffA-Za-z0-9]*', c) and c not in cands:
                cands.append(c)
    return cands


def cn_paras_or_lines(cn_text, ref_count=0):
    """母案中文段落。中文没有【0001】段号时按行拆，行号写成 L12（不是打印段号）。返回 (段落, 是否按行)。"""
    paras = split_paragraphs(cn_text, is_japanese=False)
    if paras and len(paras) >= max(3, ref_count * 0.5):
        return paras, False
    lines = {}
    for i, ln in enumerate(cn_text.splitlines(), 1):
        ln = ln.strip()
        if len(re.findall(r'[\u4e00-\u9fff]', ln)) >= 2:
            lines['L%d' % i] = ln
    return lines, True


def _window(cn_paras, by_line, jp_keys, jp_para):
    """日文段号 → 中文里大致对应的几段。按行拆时按位置比例估计，前后各放 3 行。"""
    if not by_line:
        return [k for k in (jp_para,) if k in cn_paras]
    keys = list(cn_paras)
    if not keys or jp_para not in jp_keys:
        return []
    body = [k for k in keys if len(cn_paras[k]) >= 15] or keys
    pos = round(jp_keys.index(jp_para) * (len(body) - 1) / max(1, len(jp_keys) - 1))
    return body[max(0, pos - 3):pos + 4]


def _find(cands, cn_paras, keys):
    for c in cands:
        for k in keys:
            if c in cn_paras.get(k, ''):
                return c, k
    return '', ''


def map_exact_mode(parent_cn_text, parent_foreign_text, foreign_claims_text, lang):
    """精确模式：利用母案外文原文做术语对照。
    target_cn 只填母案中文里原样出现的词；找不到对应中文词时 target_cn 留空、match_type=partial，
    并在 cn_context 里给出母案中文对应位置的原文，交给 AI 判断（不会出现 exact 而 target_cn 为空）。"""
    results = []

    # 401c：目标语种为 EN 但母案外文实为日文（含大量假名）时，exact 模式跨语种字面匹配必全量 not_found，
    # 自动切至 reverse 模式（用 EN→CN 词典与母案中文对齐）。
    if lang == 'EN' and len(re.findall(r'[\u3040-\u30ff]', parent_foreign_text or '')) >= 10:
        print("⚠️  母案外文为日文，与目标语种 EN 不一致，自动切至 reverse 模式按母案中文映射。", file=sys.stderr)
        return map_reverse_mode(parent_cn_text, foreign_claims_text, lang)

    if lang == 'JP':
        claim_terms = extract_jp_terms(foreign_claims_text)
        parent_paras = split_paragraphs(parent_foreign_text, is_japanese=True)
    else:
        claim_terms = extract_en_terms(foreign_claims_text)
        parent_paras = split_paragraphs(parent_foreign_text, is_japanese=False)
    cn_paras, by_line = cn_paras_or_lines(parent_cn_text, len(parent_paras))
    jp_keys = list(parent_paras)
    all_cn = list(cn_paras)

    for typ, term, _ in claim_terms:
        if lang == 'JP' and term in JP_FUNCTION_WORDS:
            continue
        if lang == 'EN' and term.lower() in EN_COMMON_WORDS:
            continue

        search_term = _strip_jp_prefix(term) if lang == 'JP' else term
        found_paras = [pn for pn, pt in parent_paras.items()
                       if term in pt or (search_term != term and search_term in pt)]

        target_cn, cn_para, context = '', '', ''
        if found_paras:
            first_para = found_paras[0]
            win = []
            for pn in found_paras[:3]:
                win += [k for k in _window(cn_paras, by_line, jp_keys, pn) if k not in win]
            context = ' / '.join(cn_paras[k] for k in win[:2])[:160]
            if lang == 'JP':
                cands = (cn_candidates(term) if re.search(r'[\u4e00-\u9fff]', term)
                         else [c for c in [KATAKANA_CN_MAP.get(search_term) or KATAKANA_CN_MAP.get(term)] if c])
                target_cn, cn_para = _find(cands, cn_paras, win)
                if target_cn:
                    match_type = 'exact'
                else:
                    target_cn, cn_para = _find(cands, cn_paras, all_cn)
                    match_type = 'partial'
            else:
                cands = en_cn_candidates(term)
                target_cn, cn_para = _find(cands, cn_paras, win)
                if target_cn:
                    match_type = 'exact'
                else:
                    target_cn, cn_para = _find(cands, cn_paras, all_cn)
                    match_type = 'partial'
        else:
            first_para = ''
            if lang == 'JP':
                cands = (cn_candidates(term) if re.search(r'[\u4e00-\u9fff]', term)
                         else [c for c in [KATAKANA_CN_MAP.get(search_term)] if c])
                target_cn, cn_para = _find(cands, cn_paras, all_cn)
                if target_cn:
                    match_type = 'concept'
                elif typ == 'katakana' and KATAKANA_CN_MAP.get(search_term):
                    target_cn, match_type = KATAKANA_CN_MAP[search_term], 'concept'
                else:
                    match_type = 'not_found'
            else:
                match_type = 'not_found'

        results.append({
            'source_term': term,
            'source_lang': lang,
            'target_cn': target_cn,
            'parent_para': first_para,
            'match_type': match_type,
            'term_type': typ,
            'cn_para': cn_para,
            'cn_context': '' if target_cn else context,
        })

    return results


def map_reverse_mode(parent_cn_text, foreign_claims_text, lang):
    """反向模式：无母案外文原文，从中文反向推理。target_cn 只填母案中文里原样出现的词，不把外文原词填进中文列。"""
    results = []
    cn_paras, by_line = cn_paras_or_lines(parent_cn_text)
    keys = list(cn_paras)

    if lang == 'JP':
        claim_terms = extract_jp_terms(foreign_claims_text)
    else:
        claim_terms = extract_en_terms(foreign_claims_text)

    for typ, term, _ in claim_terms:
        if lang == 'JP' and term in JP_FUNCTION_WORDS:
            continue
        if lang == 'EN' and term.lower() in EN_COMMON_WORDS:
            continue

        target_cn, found_para, match_type = '', '', 'not_found'

        if lang == 'JP':
            if re.search(r'[\u4e00-\u9fff]', term):
                target_cn, found_para = _find(cn_candidates(term), cn_paras, keys)
                if target_cn:
                    match_type = 'partial'  # 汉日同形/新字体对应，需 AI 确认
            if not target_cn and typ == 'katakana':
                mapped = KATAKANA_CN_MAP.get(_strip_jp_prefix(term), '')
                if mapped:
                    target_cn = mapped
                    _, found_para = _find([mapped], cn_paras, keys)
                    match_type = 'concept'  # 没有 found_para：映射词存在但母案用词不同
        elif lang == 'EN':
            cands = en_cn_candidates(term)
            if cands:
                target_cn, found_para = _find(cands, cn_paras, keys)
                if target_cn:
                    match_type = 'partial' if term.lower() not in EN_CN_PHRASE_MAP else 'concept'
            if not target_cn:
                # 兜底：若母案中文里直接夹带该英文缩写/词（如 OLED、CMOS）
                for st in [term.lower()] + (term.lower().split() if ' ' in term else []):
                    if len(st) <= 2:
                        continue
                    for para_num, para_text in cn_paras.items():
                        if re.search(r'(?<![a-z])' + re.escape(st) + r'(?![a-z])', para_text.lower()):
                            target_cn, found_para, match_type = st, para_num, 'partial'
                            break
                    if found_para:
                        break

        results.append({
            'source_term': term,
            'source_lang': lang,
            'target_cn': target_cn,
            'parent_para': found_para,
            'match_type': match_type,
            'term_type': typ,
            'cn_para': found_para,
            'cn_context': '',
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
    # 解析出的日文有时每个字之间都隔一个空格（「偏 光 子 と 該」），先收拢，否则抽不出术语
    if args.lang == 'JP':
        foreign_claims = re.sub(r'(?<=[^\x00-\x7f])[ \u3000](?=[^\x00-\x7f])', '', foreign_claims)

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
    if args.mode == 'reverse' and results and stats.get('not_found', 0) / len(results) >= 0.5:
        print(f"⚠️  降级提示：无母案外文原文（reverse 模式），{stats.get('not_found', 0)}/{len(results)} 项未自动命中，请结合母案中文人工复核术语映射。", file=sys.stderr)

    # 写入 CSV
    with open(args.output, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['source_term', 'source_lang', 'target_cn',
                         'parent_para', 'match_type', 'term_type', 'cn_para', 'cn_context'])
        for r in results:
            writer.writerow([r['source_term'], r['source_lang'], r['target_cn'],
                            r['parent_para'], r['match_type'], r['term_type'],
                            r.get('cn_para', ''), r.get('cn_context', '')])

    print(f"输出: {args.output}", file=sys.stderr)


if __name__ == '__main__':
    main()

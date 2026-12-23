#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
同族一覧レポート自動生成  —  patent-family-search v2.2.0 新增

【为什么需要】
OPD 照会之后，光有 document_list_expanded.txt / download_report.json 这两个原始产物，
每次都要人工再整理一遍：同族構成表、各国審査経過、拒絶理由の引用関係、審査書類の要旨、
フォルダ内の引例ファイルとの対応……。本脚本把它们一次性固化成一份 Markdown
`同族一覧.md`，供直接对外/对内引用。

【输入】
  --report     download_report.json            （必须；families / documents / finalOutcomes）
  --expanded   document_list_expanded.txt      （推奨；同族構成表の出願番号・公開番号・登録番号）
  --docs-dir   下载済み PDF の置き場          （任意；既定は --report と同じディレクトリ）
  --case-dir   案件フォルダ                   （任意；`*-D1-*.pdf` 等の引例ファイルと突き合わせ）
  --cn-pdf     CN 公開公報 PDF                （任意；発明名称・出願人・発明者等の著録事項）
  --case-id    案件識別子（例 183380-JPHOM）  （任意；表題に使用）
  --output     出力 Markdown                  （必須）

【输出章节】
  1. 照会情報（著録事項があれば併記）
  2. 同族構成（ファミリー件数＋国別の出願/公開/登録番号）
  3. 各国の審査経過（書類タイムライン＋最終処分）
  4. 審査書類の要旨（拒絶理由通知書＝適用条文・審査官・請求項ごとの引用文献・引用文献等一覧／
     意見書・補正書＝提出日・頁数・補正の説明・相違点の見出し）
  5. 引例対応（案件フォルダの D 番号ファイル ↔ 拒絶理由の引用文献番号）
  6. 出典ファイル

【設計上の約束】
  ・「別の文献」とは書かない。引用文献の同一性判定は ref_match.py に委ね、
    判定できないものは「同族関係は未確認」と明示する（v2.1.0 の判定規則に準拠）。
  ・日文 OA は全角数字で書かれるため、比較用の正規化（jp_doc_numbers）を必ず通す。
    元号（昭/平/令）は西暦に換算する：特開昭５９－１４４３５２ → 1984144352
  ・取れなかった項目は空欄にせず「（未取得）」と明示し、勝手に推測しない。
"""

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import ref_match
except Exception:  # pragma: no cover
    ref_match = None

if ref_match is not None:
    to_halfwidth = ref_match.to_halfwidth
else:  # 単体でも動くようにする最小フォールバック
    import unicodedata

    def to_halfwidth(s):
        return unicodedata.normalize('NFKC', str(s or ''))


COUNTRY_CODES = ['WO', 'CN', 'US', 'JP', 'EP', 'KR', 'TW', 'DE', 'GB', 'FR',
                 'IT', 'AU', 'CA', 'IN', 'NZ', 'IL', 'RU', 'BR', 'SG', 'MX',
                 'ID', 'PH', 'VN', 'TH', 'MY', 'ES', 'SE', 'NL', 'CH', 'AT', 'PL']
_CC_ALT = '|'.join(sorted(COUNTRY_CODES, key=len, reverse=True))

ERA_BASE = {'昭': 1925, '平': 1988, '令': 2018}

JP_PREFIX_RE = re.compile(
    r'^(特開|特表|特許|実開|実公|実願|公表|登録実用新案|登録|再公表)\s*')

# 文書種別（日文）
JP_DOC_KINDS = ['拒絶理由通知書', '意見書', '手続補正書', '特許査定',
                '検索報告書', '出願審査請求書', '国内書面', '明細書']

# OPD の書類グループ「最終処分」は各国局ファイルの区分タグで、実際には最終処分でない
# 書類にも付く（実測例：EP の "Annex to the communication"）。同タグだけで最終処分と
# 断定すると誤りになるため、書類名が最終処分に当たるものだけを採る。
_FINAL_DOC_RE = re.compile(
    r'Notice of Allowance|Issue Notification|eGrant|Patent Issued|'
    r'Decision to grant|Decision to refuse|Decision of Rejection|'
    r'Final Rejection|'
    r'Decision on Registration|Decision to Reject|Decision of Refusal|Notification to Grant|'
    r'特許査定|拒絶査定|審決|'
    r'International Preliminary Report|国際予備報告')


# ============================================================
# 1. 番号の正規化
# ============================================================
def jp_doc_number(token):
    """日文の文献表現 1 件 → 比較用番号（半角数字列）。取れなければ None。

    特開２０００－２３７４９４   → 2000237494
    特開昭５９－１４４３５２     → 1984144352
    実開昭５６－０３５３９１     → 1981035391
    JP2000237494A              → 2000237494
    US8382008B1                → 8382008
    """
    t = to_halfwidth(token).strip()
    if not t:
        return None
    t = JP_PREFIX_RE.sub('', t)

    era_year = None
    m = re.match(r'^(昭|平|令)\s*(\d{1,2})', t)
    if m:
        era_year = ERA_BASE[m.group(1)] + int(m.group(2))
        t = t[m.end():]

    # 国別コードが頭に付いている場合（JP2000237494A / US8382008B1）
    cm = re.match(r'^(?:' + _CC_ALT + r')', t)
    if cm:
        t = t[cm.end():]

    if era_year is not None:
        d = re.search(r'\d+', t)
        return f'{era_year}{d.group(0)}' if d else None

    # 西暦4桁＋番号（2000-237494）の形
    m = re.search(r'(\d{4})\D{0,3}(\d+)', t)
    if m:
        return m.group(1) + m.group(2)

    digits = re.findall(r'\d+', t)
    if not digits:
        return None
    return max(digits, key=len)


def jp_doc_numbers(text):
    """文献表現を含む文字列 → 比較用番号のリスト（重複除去・順序維持）。

    "実願昭５４－１１８１４９号（実開昭５６－０３５３９１号）のマイクロフィルム"
      → ['1979118149', '1981035391']
    """
    s = to_halfwidth(text)
    # 括弧内も候補として残す（実願…（実開…）のように両方を比較対象にしたい）
    s = re.sub(r'[（(]([^）)]*)[）)]', r'、\1、', s)
    # ⚠ '/' は分割しない：米国特許出願公開第2017/0066003号 のような表記で
    #   年と番号が分断され、2017 と 0066003 に割れてしまうため。
    parts = [p for p in re.split(r'[、,・]', s) if p.strip()] or [s]
    out = []
    for p in parts:
        n = jp_doc_number(p)
        if n and n not in out:
            out.append(n)
    return out


def norm_body(ref):
    """国別コード付き文献号 → 番号本体（比較用）。'JP2000237494A' → '2000237494'"""
    if ref_match is not None:
        return ref_match.ref_body(ref)
    return jp_doc_number(ref) or ''


# ファイル名から文献番号を拾うためのパターン
_DOCNUM_IN_NAME_RE = re.compile(
    r'(?<![A-Z0-9])(' + _CC_ALT + r')\s*\d{6,}\s*[A-Z]?\d?')
_JPKIND_IN_NAME_RE = re.compile(
    r'(?:特開|特表|特許|実開|実公|実願|公表|再公表)\s*(?:昭|平|令)?\s*\d{2,4}\s*[-－ー]?\s*\d+')


def doc_numbers_from_name(name):
    """ファイル名に埋め込まれた文献番号 → 比較用番号のリスト。

    '183380-D1-JP2000237494A.pdf'                 → ['2000237494']
    '183380-D4-US20150229193A1.pdf'               → ['20150229193']
    '183380-D4-...-JP2015528682A.pdf'             → ['2015528682']
    案件番号(183380)や D 番号は拾わない。
    """
    s = to_halfwidth(name)
    out = []
    for m in _DOCNUM_IN_NAME_RE.finditer(s):
        n = jp_doc_number(m.group(0))
        if n and n not in out:
            out.append(n)
    for m in _JPKIND_IN_NAME_RE.finditer(s):
        n = jp_doc_number(m.group(0))
        if n and n not in out:
            out.append(n)
    return out


def _ja(s):
    """日本語フィールドの余分な空白（PDF の改行・全角スペース由来）を除去。"""
    return re.sub(r'\s+', '', s) if isinstance(s, str) else s


def _flow(s):
    """段落向け：PDF の改行だけを除去し、行内の空白は保持する（_ja より緩い）。"""
    return re.sub(r'[ \t]*\n[ \t]*', '', s) if isinstance(s, str) else s


def pretty_docnum(raw, cc, role=None):
    """OPD の 'JP.2021071730.A' 形式 → 記号なしの「国コード＋番号＋種別コード」表記。

    ⚠️ v2.2.10 より、出力は**ハイフン・スラッシュ・カンマ・ピリオドを一切含めない**
    （特願2021-071730 / US18/712,484 / WO2024/084545 といった従来表記は廃止）。

    JP  : app→JP2021071730A / pub→JP2022166490A / reg→JP7561084B2
          PCT: 'JP.2022038553.W' → JP2022038553W
          日本語国際公開: 'JP.WO2024084545.A1' → WO2024084545A1
    US  : 'US.202218712484.A' → US202218712484A ／ 'US.20250001370.A1' → US20250001370A1
          'US.12510096.B2' → US12510096B2
          ※ 公開番号は流水号を 7 桁左ゼロ詰めしたうえで記号を除く（'US.2023299039.A1' → US20230299039A1）
    KR  : 'KR.20247015463.A' → KR20247015463A
    WO  : 'WO.2024084545.A1' → WO2024084545A1
    CN  : 'CN.118234957.A' → CN118234957A ／ 'CN.202280072643.A' → CN202280072643A
    解釈できない場合は原表記をそのまま返す（推測しない）。
    """
    if not raw:
        return '—'
    s = str(raw).strip()
    if s in ('-', '—', ''):
        return '—'
    m = re.match(r'^([A-Z]{2})\.(.+?)\.([A-Z]\d?)$', s)
    if not m:
        return s
    ccd, body, kind = m.group(1), m.group(2).replace('.', ''), m.group(3)
    d = re.sub(r'\D', '', body)

    # PCT 出願（kind=W）: 'JP.2022038553.W' → JP2022038553W
    if kind == 'W' and len(d) >= 8:
        return f'{ccd}{d}{kind}'
    # 日本語国際公開: 'JP.WO2024084545.A1' → WO2024084545A1
    if ccd == 'JP' and body.startswith('WO') and len(d) >= 8:
        return f'WO{d}{kind}'
    if not d:
        return s
    # TW の公開・登録番号は I/M/D 等の英字接頭辞を含む（'TW.I853542.B' → TWI853542B）
    if ccd == 'TW':
        lead = re.match(r'^([A-Z]+)', body)
        if lead:
            return f'TW{lead.group(1)}{d}{kind}'
    # US 公開番号：流水号 7 桁左ゼロ詰めを保ったまま記号を除く
    if ccd == 'US' and role == 'pub' and len(d) >= 10:
        return f'US{d[:4]}{d[4:].zfill(7)}{kind}'
    return f'{ccd}{d}{kind}'


# ============================================================
# 2. document_list_expanded.txt → 同族構成表
# ============================================================
def parse_family_table(text):
    """展開テキストから同族構成表を抽出。"""
    info = {'count': None, 'queried': None, 'rows': []}

    m = re.search(r'ファミリー件数\s*\n\s*(\d+)', text)
    if m:
        info['count'] = int(m.group(1))
    m = re.search(r'公開・登録番号\t(\d+)\s*\n([A-Z]{2}\.[^\n*]+)', text)
    if m:
        info['queried'] = m.group(2).strip()

    lines = text.split('\n')
    row_re = re.compile(r'^(' + _CC_ALT + r')\t(.+)$')
    for i, line in enumerate(lines):
        m = row_re.match(line)
        if not m:
            continue
        cc, rest = m.group(1), m.group(2)
        parts = [p.strip() for p in rest.split('\t')]
        if not parts or not re.search(r'\d', parts[0]):
            continue  # 書類行などを除外
        if not re.match(r'^[A-Z]{2}\.', parts[0]) and not re.search(r'\d{6,}', parts[0]):
            continue
        app_no = parts[0]
        app_date = parts[1] if len(parts) > 1 else ''
        pub_no = parts[2] if len(parts) > 2 else ''
        # 同族行の直後 1〜2 行に、追加の公開番号または登録番号が現れる。
        #   (a) JP.7725396.B6     ← タブ無しで先に来ることがある（JP の登録番号）
        #   (b) \tUS.12354993.B2  ← タブ付き（US/EP の登録番号）
        #   (c) EP.4659957.A4     ← A 種別は「検索報告」等の追加公開番号。登録番号ではない。
        # 種別コードで振り分ける：A 系→公開番号に追加／B・C 系→登録番号／U・Y 系→番号が
        # 公開番号と別のときだけ登録番号。タブ付きを優先し、次の同族行（^[A-Z]{2}\t）で打ち切る。
        reg_no, fallback_reg, extra_pubs = '', '', []
        for j in range(i + 1, min(i + 3, len(lines))):
            raw = lines[j]
            if re.match(r'^[A-Z]{2}\t', raw):
                break  # 次の同族行に到達
            cand = raw.strip()
            if not cand or cand == '-':
                continue
            # 本文は数字のみとは限らない（TW は 'TW.I853542.B' のように英字接頭辞を含む）
            m2 = re.match(r'^[A-Z]{2}\.[0-9A-Z]+\.([A-Z]\d*)$', cand)
            if not m2:
                continue
            kind = m2.group(1)
            if kind.startswith('A'):
                extra_pubs.append(cand)   # 追加公開番号（例 EP…A4＝検索報告）
                continue
            if kind.startswith(('U', 'Y')):
                # U/Y は「公開番号＝登録番号」の国があるため、公開番号と同一なら採らない
                if re.sub(r'\D', '', cand) == re.sub(r'\D', '', pub_no):
                    continue
            if raw.startswith('\t'):
                reg_no = reg_no or cand
            else:
                fallback_reg = fallback_reg or cand
        reg_no = reg_no or fallback_reg
        # 分割出願・継続出願で同一国が複数回出るため、国別の去重はしない。
        # 同一出願番号の重複行のみ排除する（CN107533923B で JP3件・US4件・
        # CN2件あるのに 5 行しか出なかった不具合の修正）。
        if not any(r['cc'] == cc and r['app_no'] == app_no for r in info['rows']):
            info['rows'].append({'cc': cc, 'app_no': app_no,
                                 'app_date': app_date, 'pub_no': pub_no,
                                 'extra_pubs': extra_pubs, 'reg_no': reg_no})
    if info['count'] is None:
        info['count'] = len(info['rows'])
    return info


# ============================================================
# 3. document_list_expanded.txt → 国別書類一覧（全同族分）
# ============================================================
_SECTION_WORDS = {
    '経過情報', '書類一覧 閉じる', '書類情報', '別画面で表示', '原文PDF一括',
    '英訳PDF一括', '分類･引用情報', '分類・引用情報', 'TOP', 'Original', 'English',
}
_DOC_LINE_RE = re.compile(r'^\t(\d{4}-\d{2}-\d{2})\t(.+?)\t(.*)$')


def parse_document_lists(text):
    """展開テキスト → {国コード: [{date, name, group}, ...]}

    同族表の国コード行を区切りとして、その後に続く書類行を集める。
    `--families` で絞った download_report.json より網羅的（全同族分が載る）。
    """
    lines = text.split('\n')
    row_re = re.compile(r'^(' + _CC_ALT + r')\t(.+)$')
    out, cur = {}, None
    i = 0
    while i < len(lines):
        line = lines[i]
        m = row_re.match(line)
        if m and re.search(r'\d', m.group(2).split('\t')[0]):
            cur = m.group(1)
            out.setdefault(cur, [])
            i += 1
            continue
        m = _DOC_LINE_RE.match(line)
        if m and cur:
            dt, name, grp = m.group(1), m.group(2).strip(), m.group(3).strip()
            groups = [grp] if grp else []
            j = i + 1
            while j < len(lines) and lines[j] and not lines[j].startswith('\t'):
                w = lines[j].strip()
                if w in _SECTION_WORDS or w.startswith('Copyright'):
                    break
                if len(w) <= 20 and not w.startswith('（'):
                    groups.append(w)
                j += 1
            out[cur].append({'date': dt, 'name': name,
                             'group': '・'.join([g for g in groups if g])})
            i = j
            continue
        i += 1
    return out


# ============================================================
# 3.5 PDF テキスト抽出（Shift-JIS 文字化け対策）
# ============================================================
def _kana_count(s):
    return sum(1 for ch in s if '\u3040' <= ch <= '\u30ff')


def _fix_sjis_mojibake(t):
    """pypdf が CMap（RKSJ）非対応で化けた日本語テキストを復元する。

    症状：JP 庁の通知書 PDF は `90ms-RKSJ-H` を使うことがあり、pypdf は
    `Advanced encoding /90ms-RKSJ-H not implemented yet` を出して
    1 バイトずつ latin-1 として返す → 「拒絶理由通知書」が
    `\\x8b\\x91\\x90\\xa2\\x97\\x9d\\x97R\\x92\\xca\\x92m\\x8f\\x91` になる。

    対処：latin-1 でバイト列に戻して cp932 で読み直す。
    復元後に仮名が増えていれば文字化けと確定して採用（誤爆防止）。
    """
    if not t:
        return t
    try:
        fixed = t.encode('latin-1', 'ignore').decode('cp932', 'replace')
    except Exception:
        return t
    if _kana_count(fixed) > _kana_count(t) and _kana_count(fixed) >= 5:
        return fixed
    return t


def _pdf_text(path, max_pages=None):
    """PDF → テキスト。Shift-JIS 文字化けを自動復元する。"""
    try:
        import pypdf
    except ImportError:
        return ''
    try:
        r = pypdf.PdfReader(str(path))
        pages = r.pages if max_pages is None else list(r.pages)[:max_pages]
        t = '\n'.join((p.extract_text() or '') for p in pages)
    except Exception as e:
        sys.stderr.write(f'[warn] PDF 読み取り失敗 {path}: {e}\n')
        return ''
    return _fix_sjis_mojibake(t)


# ============================================================
# 4. CN 公開公報 PDF → 著録事項
# ============================================================
def parse_cn_pub(path):
    out = {}
    if not path or not Path(path).exists():
        return out
    try:
        import pypdf
    except ImportError:
        sys.stderr.write(
            '[warn] pypdf 未安装 → 无法从 --cn-pdf 提取著録事項。'
            '请用装有 pypdf 的解释器运行（pip install pypdf），例如 '
            '/Users/work/.workbuddy/binaries/python/envs/default/bin/python\n')
        return out
    t = _pdf_text(path, max_pages=1)
    if not t.strip():
        sys.stderr.write('[warn] --cn-pdf の1ページ目にテキスト層がありません（スキャン画像の可能性）。'
                         'OCR 後に再実行してください。\n')
        return out
    pats = {
        'app_no': r'\(21\)\s*申请号\s*([^\n]+)',
        'app_date': r'\(22\)\s*申请日\s*([^\n]+)',
        'applicant': r'\(71\)\s*申请人\s*([^\n]+)',
        'inventor': r'\(72\)\s*发明人\s*([^\n]+)',
        'title': r'\(54\)\s*发明名称\s*\n?\s*([^\n]+)',
    }
    for k, p in pats.items():
        m = re.search(p, t)
        if m:
            out[k] = m.group(1).strip()
    m = re.search(r'\(30\)\s*优先权数据\s*\n?\s*([^\n]+)', t)
    if m:
        out['priority'] = m.group(1).strip()
    m = re.search(r'\(74\)\s*专利代理机构\s*([^\n]+)', t)
    if m:
        out['agency'] = m.group(1).strip()
    return out


# ============================================================
# 5. 拒絶理由通知書 PDF → 要旨
# ============================================================
def parse_refusal_notice(text):
    """日文拒絶理由通知書テキスト → 要旨 dict。"""
    d = {'claims': [], 'cited': [], 'prior_search': [], 'field': None}
    t = to_halfwidth(text)

    def grab(pat):
        m = re.search(pat, t)
        return _ja(m.group(1).strip()) if m else None

    d['app_no'] = grab(r'特許出願の番号\s*(特願[^\n]+)')
    d['draft_date'] = grab(r'起案日\s*([^\n]+)')
    examiner = grab(r'特許庁審査官\s*([^\n]+)')
    if examiner:
        examiner = re.sub(r'\d{3,4}[0-9A-Z]{3,4}$', '', examiner).strip()
    d['examiner'] = examiner

    # 適用条文（複数行対応）：1 行目は「適用条文」＋条文、2 行目以降はインデントのみで
    #   さらに条文が続く（例：第29条第1項第3号（新規性）／第29条第2項（進歩性））
    arts = []
    m_art = re.search(r'適用条文\s*([^\n]*)', t)
    if m_art:
        if m_art.group(1).strip():
            arts.append(m_art.group(1).strip())
        for ln in t[m_art.end():].split('\n')[1:6]:
            s = ln.strip()
            if not s:
                break
            if re.match(r'^第\s*[0-9]+\s*条', s):
                arts.append(s)
            else:
                break
    d['articles'] = '／'.join(_ja(a) for a in arts) if arts else None

    # 請求項ごと： 「・請求項 1-2、4」の直後に「・引用文献 1、5」が並ぶ
    #   表記ゆれ対応： 請求項１ ／ 請求項 1-2、4 ／ 引用文献１，２ ／ 引用文献 1、5(主引用文献は1又は2)
    #   ⚠️ PDF は行折返しで「・引用文献３(周知技術を示す」＋「文献)」に割れる。
    #     またページ跨ぎで「P.2」ヘッダ行が挟まるので、行スキャン方式で組にする。
    lines = [ln for ln in t.split('\n')
             if not re.match(r'^\s*P\.\d+\s*$', ln)]
    cur_claims = None
    for i, ln in enumerate(lines):
        s = ln.strip()
        mc = re.match(r'^・請求項\s*([0-9][0-9、,，\-~〜～ー]*)\s*$', s)
        if mc:
            cur_claims = mc.group(1).strip()
            continue
        mr = re.match(r'^・引用文献等?\s*(.*)$', s)
        if mr and cur_claims is not None:
            raw = mr.group(1)
            # 折返し行の結合：PDF は「引用文献３(周知技術を示す」＋「文献)」に割れる。
            #   節見出し（＜引用文献等一覧＞ 等）を巻き込まないよう、
            #   括弧が閉じていないときだけ継続行と見なす。
            j = i + 1
            while j < len(lines):
                nxt = lines[j].strip()
                if not nxt or nxt.startswith('・') or nxt.startswith('●'):
                    break
                if (raw.count('(') + raw.count('（')
                        <= raw.count(')') + raw.count('）')):
                    break
                raw += nxt
                j += 1
            note = ''
            mm = re.search(r'[（(]([^）)]*)[）)]', to_halfwidth(raw))
            if mm:
                note = _ja(mm.group(1))
            # 「引用文献1、引用文献2(…)」→ 数字列だけにして展開
            refs_src = re.sub(r'引用文献\s*', '', to_halfwidth(raw))
            d['claims'].append({
                'expr': cur_claims,
                'claims': _expand_num_list(cur_claims),
                'refs': _expand_num_list(refs_src),
                'note': note,
            })
            cur_claims = None

    # 引用文献等一覧（＜＞ は NFKC で <> に正規化される点に注意）
    m = re.search(r'[＜<]引用文献等一覧[＞>]\s*\n(.*?)(?:\n\s*-{5,}|\n\s*[＜<]|\Z)',
                  t, re.S)
    if m:
        buf = None
        for line in m.group(1).split('\n'):
            line2 = to_halfwidth(line).strip()
            if re.match(r'^-+$', line2):
                break
            mm = re.match(r'^([0-9]+)\s*[.．]\s*(.+)$', line2)
            if mm:
                if buf:
                    d['cited'].append(buf)
                buf = {'no': int(mm.group(1)), 'text': mm.group(2).strip()}
            elif buf and line2 and '先行技術' not in line2:
                buf['text'] += line2  # PDF の折返しを結合
        if buf:
            d['cited'].append(buf)
        for c in d['cited']:
            c['text'] = _ja(c['text'])
            c['nums'] = jp_doc_numbers(c['text'])

    # 先行技術文献調査結果の記録
    m = re.search(r'先行技術文献\s*\n?\s*([^\n]+)', t)
    if m and '調査結果' not in m.group(1):
        d['prior_search'].append(_ja(m.group(1).strip()))
    # 調査した分野：「(Int.Cl.)」等の見出し表記を飛ばして分類記号だけを取る。
    #   同業形式： 調査した分野：IPCH01L23/23/04
    #   別行形式： 調査した分野(Int.Cl.) → 次行に H01L 23/00
    m = re.search(r'調査した分野[^\n]*', t)
    if m:
        v = re.sub(r'^調査した分野', '', m.group(0))
        v = re.sub(r'[（(]\s*Int\.?\s*Cl\.?\s*[）)]', '', v)
        v = v.strip(' 　:：')
        if not v:
            for ln in t[m.end():].split('\n')[1:4]:
                s = ln.strip()
                if s:
                    v = s
                    break
        if v and not re.match(r'^[（(]?\s*Int', v):
            d['field'] = _ja(v)
    return d


# ============================================================
# 6. 意見書 / 補正書 → 要旨
# ============================================================
_AMEND_START_RE = re.compile(
    r'^[ 　]*(?:補正事項\s*[（(][a-zA-ZＡ-Ｚ][）)]|[（(]\s*[A-ZＡ-Ｚ]\s*[）)])')
_SECTION_START_RE = re.compile(
    r'^[ 　]*(?:[（(]?\d+[）)]|補正事項'
    r'|[（(]\s*請求項\s*[0-9]+\s*について\s*[）)]'   # (請求項1について) で補正説明を打ち切る
    r'|[\[［]\s*相違点\s*[\]］]'
    r'|<|【|-{3,}|[（(]\s*[a-zA-Z]\s*[）)]\s*[.．]{2,})')


def _collect_amendment_notes(t):
    """「補正の説明」ブロック／意見書全文から補正事項の箇条書きを抽出。

    対応する表記ゆれ：
      183380 型：（Ａ）請求項１には、…／（Ｂ）請求項７は、…
      205612 型：補正事項(a)...前記原料溶液供給動作及び…／補正事項(b)...前記原料溶液用配管は…
    PDF の折返しは空白を除去して結合する（日本語は語中改行が入るため）。
    """
    notes, cur = [], None
    for raw in t.split('\n'):
        line = to_halfwidth(raw).strip()
        if not line:
            if cur:
                notes.append(cur)
                cur = None
            continue
        if _AMEND_START_RE.match(line):
            if cur:
                notes.append(cur)
            cur = line
            continue
        if cur is not None:
            if _SECTION_START_RE.match(line):
                notes.append(cur)
                cur = None
                continue
            cur += line
    if cur:
        notes.append(cur)

    out, seen = [], set()
    for n in notes:
        n = _ja(n)
        n = re.sub(r'^[（(]\s*([A-Za-zＡ-Ｚ])\s*[）)]\s*[.．]{0,3}\s*', '', n)
        # 「補正事項(a)...本文」のラベル化は省略記号がある場合のみ（「補正事項(a)による…」は本文なので触らない）
        n = re.sub(r'^補正事項\s*[（(]([a-zA-Z])\s*[）)]\s*[.．]{2,}\s*', r'補正事項(\1)：', n)
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def parse_response_docs(texts):
    """{'意見書': text, '手続補正書': text} → 要旨。"""
    out = {'submitted': None, 'amendment_notes': [], 'differences': [],
           'deleted': [], 'added': [], 'headings': [], 'diff_details': [],
           'amendment_map': [], 'arguments': []}

    for kind, t in texts.items():
        t = to_halfwidth(t)
        m = re.search(r'【提出日】\s*([^\n]+)', t)
        if m and not out['submitted']:
            out['submitted'] = _ja(m.group(1).strip())

        # 補正の説明ブロックがあればそこだけ、無ければ全文から補正事項を拾う
        m = re.search(r'補正の説明\s*\n(.*?)(?:\n\s*[0-9]\.|\Z)', t, re.S)
        out['amendment_notes'].extend(
            _collect_amendment_notes(m.group(1) if m else t))

        # ---- 叙述型（東芝型）意見書 ----
        # このタイプは「(A)請求項１には…」の箇条書きでも「補正事項(a)…」でもなく、
        # 「２．補正について」節に「請求項１←…補正前請求項１＋６＋８」形式で書く。
        m = re.search(r'[0-9]\.\s*補正について\s*\n(.*?)(?=\n\s*[0-9]\.\s*[^\s]|\Z)',
                      t, re.S)
        if m:
            for ln in m.group(1).split('\n'):
                s = _ja(ln)
                mm = re.match(r'^請求項([0-9][0-9、,，\-]*)\s*←\s*(.+)$', s)
                if mm:
                    note = f'請求項{mm.group(1)} ← {mm.group(2)}'
                    if note not in out['amendment_map']:
                        out['amendment_map'].append(note)

        # 同型の「３．補正後の本願発明について」節：引例に対する反論の原文を拾う
        m = re.search(r'[0-9]\.\s*補正後の[^\n]{0,20}について\s*\n(.*?)'
                      r'(?=\n\s*[0-9]\.\s*[^\s]|\Z)', t, re.S)
        if m:
            body = _flow(m.group(1))
            for sent in re.split(r'(?<=。)', body):
                s = sent.strip()
                if not s:
                    continue
                if any(k in s for k in ('引用文献', '記載も示唆も', '開示も示唆も',
                                        '想到する', '容易に想到')):
                    if s not in out['arguments']:
                        out['arguments'].append(s)

        # 相違点の見出し（どの請求項について述べているか）
        for mm in re.finditer(r'[（(]請求項([0-9]+)について[）)]', t):
            if mm.group(1) not in out['differences']:
                out['differences'].append(mm.group(1))

        # ［相違点］に続く引用文（183380 型の意見書）
        #   ※ ＮＦＫＣ で ［］ は [] になるため両方を受ける
        sec = re.split(r'[（(]請求項([0-9]+)について[）)]', t)
        for i in range(1, len(sec) - 1, 2):
            claim, body = sec[i], sec[i + 1]
            m = re.search(
                r'[\[［]\s*相違点\s*[\]］]\s*[「『]?(.+?)(?:[」』]|[\[［]|\n\s*\n)',
                body, re.S)
            if not m:
                continue
            txt = _ja(m.group(1))
            if txt and not any(x['claim'] == claim and x['diff'] == txt
                               for x in out['diff_details']):
                out['diff_details'].append({'claim': claim, 'diff': txt[:400]})

        # 主張の見出し（例：(3)(本願発明について)）
        for mm in re.finditer(r'[（(]\s*[0-9]+\s*[）)]\s*[（(]([^）)]{2,30})[）)]', t):
            h = _ja(mm.group(1))
            if h not in out['headings']:
                out['headings'].append(h)
        m = re.search(r'出願当初の請求項([0-9]+).{0,6}(?:および請求項([0-9]+))?\s*は?、?\s*削除', t)
        if m:
            out['deleted'].extend([x for x in m.groups() if x])
        for mm in re.finditer(r'請求項([0-9]+)は、新たな請求項', t):
            out['added'].append(mm.group(1))
    return out


# ============================================================
# 7. 案件フォルダの引例ファイル ↔ 引用文献
# ============================================================
D_FILE_RE = re.compile(r'[-_ ]D(\d{1,2})[-_ ]', re.I)


def scan_case_dir(case_dir):
    """`*-D1-*.pdf` 形式の引例ファイルを拾い、埋め込まれた文献番号を取り出す。"""
    found = []
    if not case_dir:
        return found
    p = Path(case_dir)
    if not p.is_dir():
        return found
    for f in sorted(p.glob('*.pdf')):
        m = D_FILE_RE.search(f.name)
        if not m:
            continue
        d_no = int(m.group(1))
        nums = doc_numbers_from_name(f.name)
        found.append({'d_no': d_no, 'file': f.name, 'nums': nums})
    return found


def match_case_refs(case_files, notice):
    """引例ファイル ↔ 拒絶理由通知書の引用文献番号 を突き合わせる。"""
    cite_by_no = {}
    for c in notice.get('cited', []):
        cite_by_no[c['no']] = c
    # 番号 → 引用文献番号 の索引（引用文献一覧の nums をそのまま使う）
    body_index = {}
    for c in notice.get('cited', []):
        for n in c['nums']:
            body_index.setdefault(n, c['no'])

    rows = []
    for cf in case_files:
        hit = None
        for n in cf['nums']:
            if n in body_index:
                hit = body_index[n]
                break
        rows.append({'d_no': cf['d_no'], 'file': cf['file'],
                     'ref_no': hit, 'nums': cf['nums']})
    return rows


def _expand_num_list(s):
    """'1-2、4' → ['1','2','4'] ／ '1' → ['1']（請求項番号・引用文献番号の共通展開）"""
    s = to_halfwidth(s)
    s = re.sub(r'\([^)]*\)', '', s)  # (主引用文献は1又は2) などの注記を除去
    out = []
    for seg in re.split(r'[、,，]', s):
        seg = seg.strip()
        if not seg:
            continue
        m = re.match(r'^(\d+)\s*[-~〜～ー]\s*(\d+)$', seg)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a <= b:
                out.extend(str(x) for x in range(a, b + 1))
            continue
        m = re.match(r'^(\d+)$', seg)
        if m:
            out.append(m.group(1))
    return out


# ============================================================
# 8. レポート生成
# ============================================================
def _fmt_outcome(fo):
    if not fo:
        return '（未取得）'
    label = fo.get('label') or fo.get('status') or '?'
    dt = fo.get('date') or ''
    return f"**{label}**" + (f"（{dt}）" if dt else '')


def _fw(text):
    """号码 → 全角、且不含任何符号（SKILL.md：国代码＋号码＋文献种类代码，无连字符/斜杠/点）。"""
    cleaned = re.sub(r'[^A-Za-z0-9]', '', str(text or ''))
    return ''.join(chr(ord(ch) + 0xFEE0) if '!' <= ch <= '~' else ch for ch in cleaned)


_SUMMARY_LABEL = {'JP': '日本', 'US': '米国', 'EP': '欧州'}
_OA_HINTS = ('拒絶理由通知書', 'Non-Final', 'Final Rejection', 'Office Action',
             '審査意見通知書', 'First notice of examination', 'Communication pursuant')


def _jp_exam_deadline_missed(app, docs):
    """JP：OPD 書類に出願審査請求書が無く、請求期限（出願日＋3年。3年経過後の分割等は提出日＋30日）を過ぎていれば期限日を返す。"""
    from datetime import timedelta
    if not docs or any('審査請求' in (d.get('name') or '') or any(h in (d.get('name') or '') for h in _OA_HINTS) for d in docs):
        return ''
    try:
        ad = date.fromisoformat(str(app.get('app_date') or '')[:10])
    except ValueError:
        return ''
    try:
        deadline = ad.replace(year=ad.year + 3)
    except ValueError:
        deadline = ad.replace(year=ad.year + 3, day=28)
    for d in docs:
        try:
            fd = date.fromisoformat(str(d.get('date') or '')[:10])
        except ValueError:
            continue
        if fd > deadline:
            deadline = max(deadline, fd + timedelta(days=30))
    return deadline.isoformat() if date.today() > deadline else ''


def _norm_pn(x):
    return re.sub(r'[^A-Za-z0-9]', '', str(x or '')).upper()


def load_patsnap_legal(out_dir):
    """out/patsnap-legal-status-*.json → {公開番号(無記号): {'simple': [...], 'legal': [...]}}"""
    res = {}
    for f in sorted(Path(out_dir).glob('patsnap-legal-status-*.json')) if out_dir else []:
        try:
            d = json.loads(f.read_text(encoding='utf-8'))
        except Exception:
            continue
        for x in d.get('data') or []:
            pl = x.get('patent_legal') or {}
            pn = _norm_pn(x.get('pn'))
            if pn:
                res[pn] = {'simple': [str(v) for v in pl.get('simple_legal_status') or []],
                           'legal': [str(v) for v in pl.get('legal_status') or []]}
    return res


def _legal_for(cc, app, legal):
    """小結対象の出願に対応する智慧芽法律状態。番号一致を優先し、無ければ同じ国の 1 件だけのときに採る。"""
    if not legal:
        return None
    keys = {_norm_pn(app.get('pub_no')), _norm_pn(app.get('reg_no'))} | {_norm_pn(p) for p in app.get('extra_pubs') or []}
    keys.discard('')
    for k in keys:
        if k in legal:
            return legal[k]
    same = [v for k, v in legal.items() if k.startswith(cc)]
    return same[0] if len(same) == 1 else None


def legal_status_todo(rows_by_cc, legal):
    """小結に載る JP/US/EP 出願のうち、智慧芽法律状態がまだ無い公開番号。"""
    todo = []
    for cc in ('JP', 'US', 'EP'):
        apps = rows_by_cc.get(cc) or []
        if apps and apps[0].get('pub_no') and _legal_for(cc, apps[0], legal) is None:
            todo.append(_norm_pn(apps[0]['pub_no']))
    return todo


_PS_NOTE = '（智慧芽の法律状態による）'


def _legal_dead(lg):
    """智慧芽で撤回・放棄・拒絶・消滅を示すときの小結本文。審査中・有効・不明は ''。"""
    if not lg:
        return ''
    t = '／'.join(lg['legal'])
    if '视为撤回' in t:
        return '取り下げられたものとされています' + _PS_NOTE + '。'
    if '撤回' in t:
        return '取り下げられています' + _PS_NOTE + '。'
    if '视为放弃' in t:
        return '放棄されたものとされています' + _PS_NOTE + '。'
    if '放弃' in t:
        return '放棄されています' + _PS_NOTE + '。'
    if '驳回' in t:
        return '拒絶されています' + _PS_NOTE + '。'
    return ''


def _legal_lapse(lg):
    """登録済みの出願について、智慧芽で権利消滅を示すときの付記。"""
    if not lg or '失效' not in ''.join(lg['simple']):
        return ''
    t = '／'.join(lg['legal'])
    for k, why in (('未缴年费', '年金不納により'), ('期限届满', '存続期間満了により'),
                   ('全部无效', '無効審判等により'), ('放弃', '権利放棄により')):
        if k in t:
            return f'ただし、{why}権利は消滅しています' + _PS_NOTE + '。'
    return 'ただし、権利は消滅しています' + _PS_NOTE + '。'


def _revived_after(docs, dt):
    """放棄・みなし取下げの後に回復（US Petition to Revive／EP Further processing・Re-establishment）の書類があるか。"""
    return any((d.get('date') or '') >= (dt or '9') and
               re.search(r'revive|revival|further\s+processing|re-?establishment', d.get('name') or '', re.I)
               for d in docs)


def summary_lines(rows_by_cc, fo, docs_by_fam, unavailable=(), legal=None):
    """同族状態小結（SKILL.md 模板）：本願の対応〜出願（全角号）は、…。

    优先用 OPD 的最终处分（granted/issued＝登録，allowed＝Notice of Allowance，intended-to-grant＝EP 付与予定，
    rejected/refused＝拒絶，abandoned/withdrawn/deemed-withdrawn＝放棄・取下げ）；
    没有时依次看智慧芽法律状态（撤回/放弃/驳回）、同族表的登録番号、JP 审查请求期限，最后按是否有 OA 写「審査中」。
    登録済みで智慧芽が失效なら権利消滅を付記。不臆测「XX 起」之类的日期定性。
    """
    legal = legal or {}
    lines = []
    for cc in ('JP', 'US', 'EP'):
        apps = rows_by_cc.get(cc) or []
        if not apps:
            continue
        pub = apps[0].get('pub_no') or ''
        if not pub:
            continue
        docs = docs_by_fam.get(cc) or []
        outcome = fo.get(cc) or {}
        status = str(outcome.get('status') or '').lower()
        date = outcome.get('date') or ''
        label = outcome.get('label') or '登録'
        reg = apps[0].get('reg_no') or ''
        lg = _legal_for(cc, apps[0], legal)
        if status in ('abandoned', 'withdrawn', 'deemed-withdrawn') and _revived_after(docs, date):
            status = ''
        jp_deadline = ''
        if status in ('granted', 'grant', 'egrant', 'issued'):
            if reg:
                body = f'既に{label}（{date}）により登録されています（{_fw(reg)}）。'
            else:
                body = f'既に{label}（{date}）を受けています（{_fw(pub)}）。'
            body += _legal_lapse(lg)
        elif status == 'allowed':
            body = f'既に{label}（{date}）を受けています。'
        elif status == 'intended-to-grant':
            body = f'既に特許付与予定の通知（{label}、{date}）を受けています。'
        elif status in ('rejected', 'refused'):
            appeal = [d.get('date') for d in docs
                      if '審判請求' in (d.get('name') or '') and (d.get('date') or '') >= date]
            if cc == 'JP' and appeal:
                body = f'拒絶査定（{date}）を受け、拒絶査定不服審判を請求しています（{min(appeal)}）。'
            elif cc == 'JP':
                body = '拒絶査定されています。'
            else:
                body = f'既に拒絶決定（{label}、{date}）を受けています。'
        elif status == 'abandoned':
            body = f'{label}（{date}）により放棄されたものとされています。'
        elif status == 'withdrawn':
            body = f'取り下げられています（{label}、{date}）。'
        elif status == 'deemed-withdrawn':
            body = f'取り下げられたものとされています（{label}、{date}）。'
        elif _legal_dead(lg):
            body = _legal_dead(lg)
            if cc == 'JP' and '视为撤回' in '／'.join(lg['legal']) and \
                    (jp_deadline := _jp_exam_deadline_missed(apps[0], docs)):
                body = (f'出願審査請求期限（{jp_deadline}）までに審査請求がされなかったため、'
                        '取り下げられたものとされています' + _PS_NOTE + '。')
        elif reg:
            # OPD に最終処分の書類が無くても、同族リストに B/C 系の登録番号があれば登録済み
            body = f'既に登録されています（{_fw(reg)}）。' + _legal_lapse(lg)
        elif lg and '授权' in '／'.join(lg['legal']) and '有效' in ''.join(lg['simple']):
            body = '既に登録されています' + _PS_NOTE + '。'
        elif cc in unavailable:
            body = 'OPD から書類情報を取得できなかったため、審査状況は未確認です。'
        elif cc == 'JP' and not (lg and '实质审查' in '／'.join(lg['legal'])) and \
                (jp_deadline := _jp_exam_deadline_missed(apps[0], docs)):
            body = (f'出願審査請求期限（{jp_deadline}）までに'
                    '審査請求がされなかったため、取り下げられたものとされています。')
        else:
            oa_dates = [d.get('date') or '' for d in docs
                        if any(h in (d.get('name') or '') for h in _OA_HINTS)]
            oa_dates = [d for d in oa_dates if d]
            if oa_dates:
                body = f'現在審査中です（{max(oa_dates)}に拒絶理由通知書あり）。'
            else:
                body = '現在審査中です。'
        lines.append(f'本願の対応{_SUMMARY_LABEL[cc]}出願（{_fw(pub)}）は、{body}')
    return lines


def build_report(report, families, cn_pub, notices, responses,
                 case_rows, case_id, doc_lists=None, docs_dir=None):
    doc_lists = doc_lists or {}
    docs_dir = Path(docs_dir) if docs_dir else None
    L = []
    fam_count = families.get('count')
    query = report.get('country', '') + report.get('number', '')

    # ---- 表題 ----
    title = f"{case_id} 同族一覧" if case_id else "同族一覧"
    L.append(f"# {title}")
    L.append('')
    L.append(f"- 作成日：{date.today().isoformat()}")
    # 照会元の括弧内は OPD の生表記（CN.117178451.A）なので、無記号表記に正規化して載せる（v2.2.10）
    _queried = families.get('queried')
    if _queried:
        _queried = pretty_docnum(_queried, report.get('country') or '', 'pub')
    L.append(f"- 照会元：{report.get('country')}{report.get('number')}"
             + (f"（表記：{_queried}）" if _queried else ''))
    if cn_pub.get('title'):
        L.append(f"- 発明名称：{cn_pub['title']}")
    if cn_pub.get('applicant'):
        L.append(f"- 出願人：{cn_pub['applicant']}")
    if cn_pub.get('inventor'):
        L.append(f"- 発明者：{cn_pub['inventor']}")
    if cn_pub.get('app_no'):
        L.append(f"- 出願番号：{cn_pub['app_no']}"
                 + (f"／出願日 {cn_pub['app_date']}" if cn_pub.get('app_date') else ''))
    if cn_pub.get('priority'):
        L.append(f"- 優先権：{cn_pub['priority']}")
    if cn_pub.get('agency'):
        L.append(f"- 代理機構：{cn_pub['agency']}")
    L.append("- 照会手段：J-PlatPat OPD（remote skill `patent-family-search`）")
    L.append(f"- **ファミリー件数：{fam_count}**")
    L.append('')

    # ---- 0. 同族状態小結（v2.4.5：门户直接展示这一段，不再依赖对话里的文本） ----
    _fo = report.get('finalOutcomes') or {}
    _rows_by_cc = {}
    for r in families.get('rows', []):
        _rows_by_cc.setdefault(r['cc'], []).append(r)
    _docs_by_cc = {}
    for cc, docs in (doc_lists or {}).items():
        _docs_by_cc[cc] = docs
    _sum = summary_lines(_rows_by_cc, _fo, _docs_by_cc, report.get('unavailableFamilies') or (),
                         report.get('_patsnap_legal') or {})
    if _sum:
        L.append('## 0. 同族状態小結')
        L.append('')
        L.extend(_sum)
        L.append('')

    # ---- 同族構成 ----
    L.append('## 1. 同族構成')
    L.append('')
    if families.get('rows'):
        L.append('| # | 国・地域 | 出願番号 | 出願日 | 公開番号 | 登録番号 |')
        L.append('|---|----------|----------|--------|----------|----------|')
        for i, r in enumerate(families['rows'], 1):
            mark = ' ✅' if r['reg_no'] else ''
            pub_cell = pretty_docnum(r['pub_no'], r['cc'], 'pub')
            for e in (r.get('extra_pubs') or []):
                pub_cell += '／' + pretty_docnum(e, r['cc'], 'pub')
            L.append('| %d | %s | %s | %s | %s | %s%s |'
                     % (i, r['cc'],
                        pretty_docnum(r['app_no'], r['cc'], 'app'),
                        r['app_date'],
                        pub_cell,
                        pretty_docnum(r['reg_no'], r['cc'], 'reg'),
                        mark))
    else:
        L.append('（同族構成表を抽出できませんでした。'
                 '`document_list_expanded.txt` を指定してください）')
    L.append('')

    # ---- 各国の審査経過 ----
    L.append('## 2. 各国の審査経過')
    L.append('')
    docs_by_fam = {}
    for d in report.get('documents', []):
        docs_by_fam.setdefault(d.get('family'), []).append(
            {'date': d.get('date', ''), 'name': d.get('name', ''),
             'group': d.get('docGroup') or ''})
    # 展開テキストの書類一覧のほうが網羅的（--families で絞られていない）なので優先
    for cc, docs in doc_lists.items():
        if docs:
            docs_by_fam[cc] = docs
    fo = report.get('finalOutcomes') or {}
    # 同一国に分割・継続出願が複数あるため、国コードは出現順に一度だけ並べる
    order = []
    for r in families.get('rows', []):
        if r['cc'] not in order:
            order.append(r['cc'])
    if not order:
        order = sorted(docs_by_fam)
    rows_by_cc = {}
    for r in families.get('rows', []):
        rows_by_cc.setdefault(r['cc'], []).append(r)
    for cc in order:
        docs = docs_by_fam.get(cc, [])
        L.append(f'### {cc}')
        L.append('')
        apps = rows_by_cc.get(cc) or []
        if len(apps) > 1:
            # 分割・継続出願がある国は、書類一覧が OPD の表示順（母案→分割/継続）に
            # 連結されて出るため、対象出願を明示しておく
            lst = '／'.join(pretty_docnum(a['app_no'], cc, 'app') for a in apps)
            L.append(f'- 対象出願（{len(apps)} 件、書類一覧はこの順に連結）：{lst}')
        outcome = fo.get(cc)
        if outcome:
            L.append(f"- 最終処分：{_fmt_outcome(outcome)}")
        else:
            fin = [d for d in docs
                   if '最終処分' in (d.get('group') or '')
                   and _FINAL_DOC_RE.search(d.get('name') or '')]
            if fin:
                L.append(f"- 最終処分：**{fin[-1]['name'].split('（')[0]}**"
                         f"（{fin[-1]['date']}）")
            else:
                L.append('- 最終処分：（最終処分に当たる書類なし）')
        if docs:
            L.append('')
            L.append('| 提出日 | 書類名 | 区分 |')
            L.append('|--------|--------|------|')
            for d in docs:
                L.append('| %s | %s | %s |'
                         % (d.get('date', ''), d.get('name', ''), d.get('group', '')))
        else:
            L.append('')
            L.append('（OPD 上の書類情報なし）')
        L.append('')

    # ---- 審査書類の要旨 ----
    L.append('## 3. 審査書類の要旨')
    L.append('')
    if not notices and not responses:
        _pdfs = sorted(p.name for p in docs_dir.glob('*.pdf')) if docs_dir and docs_dir.is_dir() else []
        try:
            import pypdf  # noqa: F401
            _have_pypdf = True
        except Exception:
            _have_pypdf = False
        if not _pdfs:
            L.append('（審査書類 PDF 未取得。`--docs-dir` にダウンロード済み PDF を置くと自動解析されます）')
        elif not _have_pypdf:
            L.append('（審査書類 PDF %d 件はダウンロード済みだが、実行環境に pypdf が無く解析できませんでした。pypdf のある python3 で再実行してください）' % len(_pdfs))
        else:
            L.append('（ダウンロード済み PDF は自動解析の対象外の書類のみ（自動解析は JP 拒絶理由通知書・意見書・手続補正書）。以下は原文を直接確認してください）')
            L.append('')
            for _n in _pdfs:
                L.append('- %s' % _n)
        L.append('')
    for cc, notice_list in notices.items():
        # 同一国に複数の拒絶理由通知書（一次審査・中間処理…）があり得るため、全件を列挙する
        for idx, n in enumerate(notice_list, 1):
            title = f'### {cc} 拒絶理由通知書'
            if len(notice_list) > 1:
                title += f'（第{idx}回）'
            if n.get('notice_date'):
                title += f'（通知日：{n["notice_date"]}）'
            L.append(title)
            L.append('')
            for k, lab in [('app_no', '出願番号'), ('draft_date', '起案日'),
                           ('examiner', '審査官'), ('articles', '適用条文')]:
                if n.get(k):
                    L.append(f'- {lab}：{n[k]}')
            L.append('')
            if n.get('claims'):
                n_claims = len({c for e in n['claims'] for c in e['claims']})
                L.append(f'**請求項ごとの引用関係**（記載 {len(n["claims"])} 件／'
                         f'請求項 {n_claims} 項）')
                L.append('')
                L.append('| 請求項 | 引用文献 | 備考 |')
                L.append('|--------|----------|------|')
                for c in n['claims']:
                    refs = '、'.join(f'引{r}' for r in c['refs']) or '（記載なし）'
                    L.append('| %s | %s | %s |' % (c['expr'], refs, c.get('note', '')))
                L.append('')
            if n.get('cited'):
                L.append('**引用文献等一覧**')
                L.append('')
                for c in n['cited']:
                    num = ','.join(c['nums']) if c['nums'] else '-'
                    L.append(f"{c['no']}. {c['text']}　`[{num}]`")
                L.append('')
            if n.get('prior_search'):
                L.append('- 先行技術文献調査結果の記録：' + '／'.join(n['prior_search'])
                         + '（※拒絶理由を構成しない）')
            if n.get('field'):
                L.append(f"- 調査した分野：{n['field']}")
            L.append('')

    for cc, r in responses.items():
        L.append(f'### {cc} 意見書・手続補正書')
        L.append('')
        if r.get('submitted'):
            L.append(f"- 提出日：{r['submitted']}")
        if r.get('deleted'):
            L.append('- 削除された請求項：' + '、'.join(r['deleted']))
        if r.get('added'):
            L.append('- 新設された請求項：' + '、'.join(r['added']))
        if r.get('amendment_notes'):
            L.append('')
            L.append('**補正の説明**')
            L.append('')
            for note in r['amendment_notes'][:8]:
                L.append(f'- {note[:400]}')
            if len(r['amendment_notes']) > 8:
                L.append(f"- （ほか {len(r['amendment_notes']) - 8} 件）")
        if r.get('amendment_map'):
            L.append('')
            L.append('**補正の説明（請求項の対応関係）**')
            L.append('')
            for x in r['amendment_map'][:12]:
                L.append(f'- {x}')
            if len(r['amendment_map']) > 12:
                L.append(f"- （ほか {len(r['amendment_map']) - 12} 件）")
        if r.get('diff_details'):
            L.append('')
            L.append('**相違点の主張（請求項ごと）**')
            L.append('')
            for dd in r['diff_details']:
                L.append(f"- 請求項{dd['claim']}：{dd['diff']}")
        if r.get('arguments'):
            L.append('')
            L.append('**相違点の主張（原文引用）**')
            L.append('')
            for arg in r['arguments'][:6]:
                txt = arg if len(arg) <= 600 else arg[:600] + '…'
                L.append(f'- {txt}')
            if len(r['arguments']) > 6:
                L.append(f"- （ほか {len(r['arguments']) - 6} 文）")
        if r.get('headings'):
            L.append('')
            L.append('**主張の見出し**：' + '／'.join(r['headings'][:8]))
        if r.get('differences'):
            L.append('')
            L.append('**進歩性の主張で相違点を述べた請求項**：'
                     + '、'.join(f'請求項{d}' for d in r['differences']))
        L.append('')

    # ---- 引例対応 ----
    L.append('## 4. 引例対応（案件フォルダの D 番号ファイル ↔ 引用文献）')
    L.append('')
    if case_rows and notices:
        L.append('| ファイル | 抽出番号 | 拒絶理由の引用文献 | 対応 |')
        L.append('|----------|----------|--------------------|------|')
        for row in case_rows:
            nums = ', '.join(row['nums']) or '-'
            ref = f"引用文献{row['ref_no']}" if row['ref_no'] else '—'
            mark = '✅ 一致' if row['ref_no'] else '⚠️ 本通知書には無し'
            L.append('| D%d %s | %s | %s | %s |'
                     % (row['d_no'], row['file'], nums, ref, mark))
        L.append('')
        L.append('> ⚠️ フォルダ名の D 番号は、拒絶理由通知書の引用文献番号と**一致しないことがある**。'
                 '必ず本表で突き合わせること。')
        L.append('> ⚠️ 本通知書に引用の無い D ファイルは、他国庁（CN 等）の OA 引例である可能性がある。')
        L.append('')
    elif case_rows:
        L.append('拒絶理由通知書を解析できていないため、対応判定は未実施。'
                 '（引例ファイルのみ検出）')
        L.append('')
        for row in case_rows:
            L.append(f"- D{row['d_no']} {row['file']}　`{','.join(row['nums']) or '-'}`")
        L.append('')
    else:
        L.append('（`--case-dir` 未指定、または `*-D<n>-*.pdf` 形式の引例ファイルが見つかりません）')
        L.append('')

    # ---- 出典 ----
    L.append('## 5. 出典ファイル')
    L.append('')
    L.append('- `document_list_expanded.txt` — 同族一覧＋書類一覧の展開テキスト')
    L.append('- `download_report.json` — 照会结果（finalOutcomes 含む）')
    actual = sorted(p.name for p in docs_dir.glob('*.pdf')) if docs_dir.is_dir() else []
    if actual:
        for name in actual:
            L.append(f'- `{name}`')
    else:
        for cc, r in responses.items():
            L.append(f'- `{cc}_*_拒絶理由通知書.pdf` / `_意見書.pdf` / `_手続補正書.pdf`（未ダウンロード）')
    if case_rows:
        L.append('')
        L.append('引例ファイル（案件フォルダ側）：')
        for row in sorted({(r['d_no'], r['file']) for r in case_rows}):
            L.append(f"- `{row[1]}`")
    L.append('')
    L.append('---')
    L.append('')
    L.append('> 本書は `scripts/build_family_report.py` による自動生成。'
             '引用文献の同一性判定は `scripts/ref_match.py` の規則'
             '（L1 同一文献／L2 同一ファミリー／L3 別文献／unknown）に従う。'
             '判定できない場合は「別の文献」と断定せず「同族関係は未確認」と記載すること。')
    return '\n'.join(L) + '\n'


# ============================================================
# main
# ============================================================
def main():
    ap = argparse.ArgumentParser(description='同族一覧レポートを生成')
    ap.add_argument('--report', required=True, help='download_report.json')
    ap.add_argument('--expanded', help='document_list_expanded.txt')
    ap.add_argument('--docs-dir', help='ダウンロード済み PDF のディレクトリ')
    ap.add_argument('--case-dir', help='案件フォルダ（引例ファイルの探索先）')
    ap.add_argument('--cn-pdf', help='CN 公開公報 PDF（著録事項の取得元）')
    ap.add_argument('--case-id', help='案件識別子（例 183380-JPHOM）')
    ap.add_argument('--output', required=True, help='出力 Markdown')
    args = ap.parse_args()

    rep_path = Path(args.report)
    if not rep_path.exists():
        sys.exit(f'ERROR: report not found: {rep_path}')
    report = json.loads(rep_path.read_text(encoding='utf-8'))
    # 旧版下载脚本在「已存在跳过」时把文件大小（整数）写进 documents，这类非对象记录一律丢弃
    report['documents'] = [d for d in (report.get('documents') or []) if isinstance(d, dict)]
    docs_dir = Path(args.docs_dir) if args.docs_dir else rep_path.parent

    families = {'count': None, 'queried': None, 'rows': []}
    doc_lists = {}
    exp = args.expanded
    if not exp:
        cand = docs_dir / 'document_list_expanded.txt'
        exp = str(cand) if cand.exists() else None
    if exp and Path(exp).exists():
        exp_text = Path(exp).read_text(encoding='utf-8')
        families = parse_family_table(exp_text)
        doc_lists = parse_document_lists(exp_text)
    if not families['rows']:
        for d in report.get('documents', []):
            cc = d.get('family')
            if cc and not any(r['cc'] == cc for r in families['rows']):
                families['rows'].append({'cc': cc, 'app_no': '', 'app_date': '',
                                         'pub_no': '', 'reg_no': ''})
        if families['count'] is None:
            families['count'] = len(families['rows'])

    cn_pub = parse_cn_pub(args.cn_pdf)

    # 審査書類 PDF を走査
    notices, responses = {}, {}
    doc_texts = {}
    if docs_dir.is_dir():
        try:
            import pypdf  # noqa: F401
            have_pypdf = True
        except Exception:
            have_pypdf = False
        if have_pypdf:
            for f in sorted(docs_dir.glob('*.pdf')):
                m = re.match(r'^([A-Z]{2})_(\d{8})_(.+?)\.pdf$', f.name)
                if not m:
                    continue
                cc, doc_date, kind = m.group(1), m.group(2), m.group(3)
                txt = _pdf_text(f)
                if not txt.strip():
                    continue
                if '拒絶理由' in kind:
                    parsed = parse_refusal_notice(txt)
                    parsed['notice_date'] = doc_date
                    notices.setdefault(cc, []).append(parsed)
                elif kind in ('意見書', '手続補正書'):
                    doc_texts.setdefault(cc, {})[kind] = txt
    # 同一国に複数の拒絶理由通知書（一次審査→中間処理）がある場合は通知日順に並べる
    for cc, lst in notices.items():
        lst.sort(key=lambda x: x.get('notice_date', ''))
    for cc, texts in doc_texts.items():
        responses[cc] = parse_response_docs(texts)

    # 引例突き合わせには JP の全通知書の引用文献を統合して使う
    jp_merged = {}
    for n in notices.get('JP', []):
        for c in n.get('cited', []):
            jp_merged.setdefault(c['no'], c)

    case_rows = match_case_refs(scan_case_dir(args.case_dir),
                                {'cited': list(jp_merged.values())}) \
        if args.case_dir else []
    # 引例ファイルは JP 通知書が無くても列挙する
    if args.case_dir and not notices.get('JP'):
        case_rows = [{'d_no': c['d_no'], 'file': c['file'],
                      'ref_no': None, 'nums': c['nums']}
                     for c in scan_case_dir(args.case_dir)]

    report['_patsnap_legal'] = load_patsnap_legal(rep_path.parent)
    md = build_report(report, families, cn_pub, notices, responses,
                      case_rows, args.case_id, doc_lists, docs_dir)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding='utf-8')
    print(f'OK: {out}  ({len(md)} chars)')
    print(f'  families={families["count"]} rows={len(families["rows"])} '
          f'doc_lists={ {k: len(v) for k, v in doc_lists.items()} } '
          f'notices={ {k: len(v) for k, v in notices.items()} } responses={list(responses)} '
          f'case_files={len(case_rows)}')
    _rows = {}
    for r in families.get('rows', []):
        _rows.setdefault(r['cc'], []).append(r)
    _todo = legal_status_todo(_rows, report['_patsnap_legal'])
    if _todo:
        print('LEGAL_STATUS_TODO: ' + ' '.join(_todo))


if __name__ == '__main__':
    main()

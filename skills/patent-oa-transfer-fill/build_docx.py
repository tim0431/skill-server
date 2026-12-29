#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
转OA意见 - docx 生成脚本
把「OA通知书 + 案件信息列表」提取的字段 JSON，加上 AI 撰写的正文 Markdown，
组合成一份符合「转OA意见」模板格式的 .docx。

用法：
    python3 build_docx.py --fields _oa_fields.json --body body.md \
        --config config.json --out 输出.docx

依赖：pip install python-docx
"""
import os
import re
import sys
import json
import datetime

try:
    from docx import Document
    from docx.shared import Pt, Cm, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
except ImportError:
    print("缺少依赖 python-docx，正在尝试安装……")
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "python-docx"])
    from docx import Document
    from docx.shared import Pt, Cm, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

if sys.platform == 'win32':
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass


# ---------------------------------------------------------------
# 文本转换工具
# ---------------------------------------------------------------
def to_fullwidth(s):
    """半角字母数字 → 全角（用于标题、对比文件号、权利要求号等）。"""
    if not s:
        return s
    out = []
    for ch in s:
        o = ord(ch)
        if 0x30 <= o <= 0x39 or 0x41 <= o <= 0x5A or 0x61 <= o <= 0x7A:
            out.append(chr(o + 0xFEE0))
        else:
            out.append(ch)
    return ''.join(out)


def claims_fw(s):
    """权利要求范围转全角：1-7 → １〜７；1,2 → １、２"""
    s = s.replace('～', '〜').replace('~', '〜').replace('-', '〜')
    s = s.replace(',', '、').replace('，', '、').replace('、', '、')
    return to_fullwidth(s)


_ORDINAL = {1: 'ｓｔ', 2: 'ｎｄ', 3: 'ｒｄ', 4: 'ｔｈ', 5: 'ｔｈ',
            6: 'ｔｈ', 7: 'ｔｈ', 8: 'ｔｈ'}


def oa_order_label(n):
    """第几次 OA → 标题序数（1→１ｓｔ，2→２ｎｄ，3→３ｒｄ）。"""
    n = int(n) if n else 1
    return to_fullwidth(str(n)) + _ORDINAL.get(n, 'ｔｈ')


_REASON_MAP = {
    '创造性': '進歩性欠如',
    '新颖性': '新規性欠如',
    '不清楚': '不明瞭',
    '不明確': '不明瞭',
    '实用性': '実用性欠如',
    '多重引用': 'マルチ-マルチ',
    '不支持': '明細書による支持なし',
}


def reason_to_jp(s):
    return _REASON_MAP.get(s, s)


def law_to_jp(s):
    """法条直译（不转换日本法条号）：专利法第22条第3款 → 特許法第２２条第３項"""
    s = s.replace('专利法实施细则', '特許法実施細則')
    s = s.replace('实施细则', '実施細則')
    s = s.replace('专利法', '特許法')
    s = re.sub(r'\d+', lambda m: to_fullwidth(m.group(0)), s)
    s = s.replace('款', '項')
    return s


# ---------------------------------------------------------------
# docx 构建辅助
# ---------------------------------------------------------------
def set_font(run, size=12, bold=False, ascii_font='Times New Roman',
             eastasia_font='MS Mincho', underline=False):
    """underline: False | True（单线）| 'thick'（粗线，对应模板「弊社の見解及び提案」）"""
    run.font.name = ascii_font
    run.font.size = Pt(size)
    run.font.bold = bold
    if underline:
        run.font.underline = True
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.get_or_add_rFonts()
    rFonts.set(qn('w:ascii'), ascii_font)
    rFonts.set(qn('w:hAnsi'), ascii_font)
    rFonts.set(qn('w:eastAsia'), eastasia_font)
    if underline == 'thick':
        u = rPr.find(qn('w:u'))
        if u is None:
            u = OxmlElement('w:u')
            rPr.append(u)
        u.set(qn('w:val'), 'thick')


def add_para(doc, line_pt=16):
    """新建段落，并设置精确行距（默认 16pt，与真实模板一致）。"""
    p = doc.add_paragraph()
    if line_pt:
        p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        p.paragraph_format.line_spacing = Pt(line_pt)
    # 模板默认样式自带 after=200(10pt) / line=276(1.15倍)。
    # 不显式清零，表格单元格、引例等未单独设段距的段落会凭空多出 10pt 段后距，
    # 表现为「表格行偏高、引例两行间距过大」。
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    return p


def add_md_runs(p, text, size=12, bold=False, ascii_font='Times New Roman',
                eastasia_font='MS Mincho'):
    """按 **加粗** 标记分段写入 run。"""
    parts = re.split(r'(\*\*.+?\*\*)', text)
    for part in parts:
        if not part:
            continue
        if part.startswith('**') and part.endswith('**') and len(part) > 4:
            r = p.add_run(part[2:-2])
            set_font(r, size, True, ascii_font, eastasia_font)
        else:
            r = p.add_run(part)
            set_font(r, size, bold, ascii_font, eastasia_font)
    return p


def set_cell_borders(cell):
    """给单元格加黑色单线边框。"""
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = tcPr.find(qn('w:tcBorders'))
    if tcBorders is None:
        tcBorders = OxmlElement('w:tcBorders')
        tcPr.append(tcBorders)
    for edge in ('top', 'left', 'bottom', 'right'):
        tag = 'w:' + edge
        el = tcBorders.find(qn(tag))
        if el is None:
            el = OxmlElement(tag)
            tcBorders.append(el)
        el.set(qn('w:val'), 'single')
        el.set(qn('w:sz'), '8')      # 1pt（原文档 brdrw20 = 20 twips）
        el.set(qn('w:space'), '0')
        el.set(qn('w:color'), '000000')


def set_table_indent(table, twips=-108):
    """表格整体左偏移（原文档 \\trleft-108，让表格左边与正文对齐）。"""
    tblPr = table._tbl.tblPr
    ind = tblPr.find(qn('w:tblInd'))
    if ind is None:
        ind = OxmlElement('w:tblInd')
        tblPr.append(ind)
    ind.set(qn('w:w'), str(twips))
    ind.set(qn('w:type'), 'dxa')


def set_cell_margins(cell, left=100, right=100, top=0, bottom=0):
    """单元格内边距（原文档 \\clpadl100 \\clpadr100 = 5pt，上下为 0）。"""
    tcPr = cell._tc.get_or_add_tcPr()
    mar = tcPr.find(qn('w:tcMar'))
    if mar is None:
        mar = OxmlElement('w:tcMar')
        tcPr.append(mar)
    for tag, val in (('w:top', top), ('w:left', left),
                     ('w:bottom', bottom), ('w:right', right)):
        el = mar.find(qn(tag))
        if el is None:
            el = OxmlElement(tag)
            mar.append(el)
        el.set(qn('w:w'), str(val))
        el.set(qn('w:type'), 'dxa')


def add_page_field(paragraph, size=9, ascii_font='Times New Roman'):
    """在段落中插入 PAGE 域（含 separate 与缓存结果，Word 打开即显示页码）。"""
    def _mk_run():
        r = paragraph.add_run()
        set_font(r, size, False, ascii_font)
        return r

    r1 = _mk_run()
    fld1 = OxmlElement('w:fldChar')
    fld1.set(qn('w:fldCharType'), 'begin')
    instr = OxmlElement('w:instrText')
    instr.set(qn('xml:space'), 'preserve')
    instr.text = ' PAGE   \\* MERGEFORMAT '
    r1._r.append(fld1)
    r1._r.append(instr)

    r2 = _mk_run()
    fld2 = OxmlElement('w:fldChar')
    fld2.set(qn('w:fldCharType'), 'separate')
    r2._r.append(fld2)

    r3 = _mk_run()
    t = OxmlElement('w:t')
    t.text = '1'
    r3._r.append(t)

    r4 = _mk_run()
    fld3 = OxmlElement('w:fldChar')
    fld3.set(qn('w:fldCharType'), 'end')
    r4._r.append(fld3)


# ---------------------------------------------------------------
# 主构建流程
# ---------------------------------------------------------------
def add_body_paras(doc, text, ascii_font, east_font):
    """正文段：li=17.75 / fi=12 / 精确行距 16pt / 段后距 15.6pt；空行分段，段内换行为软换行。"""
    for para in re.split(r'\n\s*\n', (text or '').strip()):
        para = para.strip()
        if not para:
            continue
        p = add_para(doc)
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.left_indent = Pt(17.75)
        p.paragraph_format.first_line_indent = Pt(12)
        p.paragraph_format.space_after = Pt(15.6)
        for idx, line in enumerate(para.split('\n')):
            line = line.strip()
            if not line:
                continue
            if idx > 0:
                p.add_run().add_break()
            add_md_runs(p, line, 12, False, ascii_font, east_font)


_OPINION_HEAD = re.compile(
    r'^\s*(?:(?:#+\s*)?\[\[\s*([234２３４])\s*\]\]'
    r'|#+\s*([234２３４])、[^\n]*'
    r'|([234２３４])、[^\n]*(?:方針|意見|補正|検討|指示|進め方|対応|所見|コメント|まとめ|その他|今後|結び)[^\n]*)\s*$'
)


def parse_opinion(text):
    """opinion.md → {'2': ..., '3': ..., '4': ...}。节标记为单独一行的 [[2]] / [[3]] / [[4]]
    （也接受「２、弊社の応答方針案」这类小标题行）；标记前的内容归入第 2 节。"""
    out, cur = {'2': [], '3': [], '4': []}, '2'
    for line in (text or '').splitlines():
        m = _OPINION_HEAD.match(line)
        if m:
            cur = (m.group(1) or m.group(2) or m.group(3)).translate(str.maketrans('２３４', '234'))
            continue
        out[cur].append(line)
    return {k: '\n'.join(v).strip() for k, v in out.items()}


def build(fields, config, body_text, out_path, opinion=None):
    oa = fields.get('oa', {})
    info = fields.get('info', {})
    agent = config.get('agent', {})
    doc_cfg = config.get('doc', {})

    ascii_font = doc_cfg.get('font_ascii', 'Times New Roman')
    east_font = doc_cfg.get('font_eastasia', 'MS Mincho')

    doc = Document()

    # 页面：与原文档一致取 Letter（21.59×27.94cm），版心 15.24cm。
    # 注意：若改成 A4，版心只剩 14.66cm，落款 li=225.65pt + 公司名 204pt 会折行。
    page = (doc_cfg.get('page') or 'Letter').upper()
    sec = doc.sections[0]
    sec.page_width = Cm(21.0 if page == 'A4' else 21.59)
    sec.page_height = Cm(29.7 if page == 'A4' else 27.94)
    sec.left_margin = Cm(3.17)
    sec.right_margin = Cm(3.17)
    sec.top_margin = Cm(2.54)
    sec.bottom_margin = Cm(2.54)

    # ---- 1. 标题（居中 加粗 下划线 14pt，左缩进 5.25 + 首行缩进 14.05）----
    order = oa.get('oa_order', 1) or 1
    title = f"{oa_order_label(order)}ＯＡに対する弊社のコメント"
    p = add_para(doc)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.left_indent = Pt(5.25)
    p.paragraph_format.first_line_indent = Pt(14.05)
    r = p.add_run(title)
    set_font(r, 14, True, ascii_font, east_font, underline=True)

    # 空行
    add_para(doc)

    # ---- 2. 拒絶理由の概要（加粗 下划线 12pt，左缩进 5.25 + 首行缩进 12.45）+ 三列表格 ----
    p = add_para(doc)
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p.paragraph_format.left_indent = Pt(5.25)
    p.paragraph_format.first_line_indent = Pt(12.45)
    r = p.add_run('拒絶理由の概要')
    set_font(r, 12, True, ascii_font, east_font, underline=True)

    rows = oa.get('结论性意见', []) or oa.get('結論性意見', []) or []
    table = doc.add_table(rows=1 + len(rows), cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = False
    set_table_indent(table)

    headers = ['対応請求項', '関連規定', '拒絶理由の内容']
    # 原文档表格为三等分铺满版心（2880 twips ×3 = 15.24cm），非 4.3/5.4/4.5
    usable_cm = sec.page_width.cm - sec.left_margin.cm - sec.right_margin.cm
    col_w = Cm(round(usable_cm / 3, 3))
    widths = [col_w, col_w, col_w]

    def fill_cell(cell, text, size=12, bold=False):
        cell.text = ''
        p = cell.paragraphs[0]
        pf = p.paragraph_format
        pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        pf.line_spacing = Pt(16)
        pf.space_before = Pt(0)
        pf.space_after = Pt(0)
        pf.first_line_indent = Pt(0)
        # 原文档单元格文字为左对齐（RTF 中无 qc），非居中
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        r = p.add_run(text)
        set_font(r, size, bold, ascii_font, east_font)
        set_cell_borders(cell)
        set_cell_margins(cell)

    # 表头
    for j, h in enumerate(headers):
        fill_cell(table.rows[0].cells[j], h, 12, False)
    # 数据行
    for i, row in enumerate(rows, start=1):
        claims = claims_fw(row.get('权利要求', ''))
        law = law_to_jp(row.get('法条', ''))
        reason = reason_to_jp(row.get('理由', ''))
        fill_cell(table.rows[i].cells[0], claims)
        fill_cell(table.rows[i].cells[1], law)
        fill_cell(table.rows[i].cells[2], reason)

    # 设置列宽
    for row in table.rows:
        for j, w in enumerate(widths):
            row.cells[j].width = w

    # 空行
    add_para(doc)

    # ---- 3. 引例 ----
    for d in oa.get('对比文件', []) or []:
        num = d.get('编号', '')
        doc_no = d.get('文件号', '')
        jp_fam = d.get('对应日文同族', '')
        line = f"引例{to_fullwidth(str(num))}：{to_fullwidth(doc_no)}"
        if jp_fam:
            line += f"（{to_fullwidth(jp_fam)}に対応）"
        p = add_para(doc)
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.left_indent = Pt(17.75)
        p.paragraph_format.first_line_indent = Pt(12)
        r = p.add_run(line)
        set_font(r, 12, False, ascii_font, east_font)

    # 空行
    add_para(doc)

    # ---- 4. 弊社の見解及び提案（加粗 下划线 12pt，左缩进 5.25 + 首行缩进 12.45 + 段后距 15.6）----
    p = add_para(doc)
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p.paragraph_format.left_indent = Pt(5.25)
    p.paragraph_format.first_line_indent = Pt(12.45)
    p.paragraph_format.space_after = Pt(15.6)
    r = p.add_run('弊社の見解及び提案')
    set_font(r, 12, True, ascii_font, east_font, underline='thick')

    # ---- 5. 正文骨架（固定结构：一、/１、/２、/３、/４、）----
    # 5.1 「一、拒絶理由について」与「１、拒絶理由の内容」为两个独立段落
    #     （模板中各自 li=17.7pt、sa=15.6pt，不是同段软换行）
    for h in ('一、拒絶理由について', '１、拒絶理由の内容'):
        p = add_para(doc)
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.left_indent = Pt(17.7)
        p.paragraph_format.space_after = Pt(15.6)
        r = p.add_run(h)
        set_font(r, 12, False, ascii_font, east_font)

    # 5.2 AI 撰写内容（body.md = 「１、拒絶理由の内容」的分析正文）
    #     模板正文段：li=17.75 / fi=12 / 精确行距 16pt / 段后距 15.6pt
    add_body_paras(doc, body_text, ascii_font, east_font)

    # 空行（内容与小标题之间）
    add_para(doc)

    # 5.3 ２、３、４：用户提供具体意见时按节填入（opinion.md），否则只输出小标题
    opinion = opinion or {}
    for key, h in (('2', '２、弊社の応答方針案'), ('3', '３、拒絶理由の妥当性検討及び対応案'),
                   ('4', '４、パテントファミリーの審査経緯')):
        p = add_para(doc)
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.left_indent = Pt(17.7)
        p.paragraph_format.space_after = Pt(15.6)
        r = p.add_run(h)
        set_font(r, 12, False, ascii_font, east_font)
        add_body_paras(doc, opinion.get(key, ''), ascii_font, east_font)
        if opinion.get(key, '').strip():
            add_para(doc)

    # ---- 6. 落款（左缩进 225.7pt ≈ 7.96cm）----
    add_para(doc)
    today = datetime.date.today()
    date_str = agent.get('date', '') or f"{today.year}年{today.month}月{today.day}日"

    sign_lines = [
        agent.get('company', ''),
        f"{agent.get('title', '')}　{agent.get('name_cn', '')}（{agent.get('name_pinyin', '')}）",
        f"TEL：{agent.get('tel', '')}",
        f"EMAIL：{agent.get('email', '')}",
        date_str,
    ]
    for line in sign_lines:
        p = add_para(doc)
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.left_indent = Pt(225.65)
        r = p.add_run(line)
        set_font(r, 12, False, ascii_font, east_font)

    # ---- 7. 页眉：案号 ----
    header = sec.header
    header.is_linked_to_previous = False
    # 清空默认空段落
    for hp in header.paragraphs:
        hp.text = ''

    suffix = agent.get('case_suffix', '')
    my_case_no = info.get('我方案号', '')
    if suffix and my_case_no and not my_case_no.lower().endswith(f"-{suffix.lower()}"):
        our_case_no = f"{my_case_no}-{suffix}"
    else:
        our_case_no = my_case_no
    their_case_no = info.get('对方案号', '')

    p1 = header.paragraphs[0]
    p1.alignment = WD_ALIGN_PARAGRAPH.LEFT
    r = p1.add_run(f"貴社整理番号：{their_case_no}")
    set_font(r, 10.5, False, ascii_font, east_font)

    p2 = header.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.LEFT
    r = p2.add_run(f"弊社整理番号：{our_case_no}")
    set_font(r, 10.5, False, ascii_font, east_font)

    # ---- 8. 页脚：页码 ----
    footer = sec.footer
    footer.is_linked_to_previous = False
    for fp in footer.paragraphs:
        fp.text = ''
    pf = footer.paragraphs[0]
    pf.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_page_field(pf, 9, ascii_font)

    doc.save(out_path)
    return out_path


def main():
    import argparse
    ap = argparse.ArgumentParser(description='生成转OA意见 docx')
    ap.add_argument('--fields', required=True, help='extract_fields.py 输出的 JSON')
    ap.add_argument('--body', required=True, help='正文 Markdown（弊社の見解及び提案 之后的内容）')
    ap.add_argument('--config', required=False, help='代理人配置文件 config.json')
    ap.add_argument('--agent', required=False, help='代理人姓名（从 agents.json 取，如「张楠」；也接受拼音/邮箱前缀）')
    ap.add_argument('--out', required=False, help='输出 docx 路径')
    ap.add_argument('--opinion', required=False, help='具体意见（日文 Markdown，[[2]]/[[3]]/[[4]] 分节）；不传则２〜４节留空')
    args = ap.parse_args()

    skill_dir = os.path.dirname(os.path.abspath(__file__))
    config_path = args.config or os.path.join(skill_dir, 'config.json')
    with open(config_path, encoding='utf-8') as f:
        config = json.load(f)
    # 2026-12-04：支持按姓名选代理人（agents.json 由 NTD 电话表生成，529 人）。
    # 门户上多人共用同一份技能，落款不能固定写死一个人。
    if getattr(args, 'agent', None):
        ap_path = os.path.join(skill_dir, 'agents.json')
        try:
            with open(ap_path, encoding='utf-8') as f:
                agents = json.load(f)
        except OSError:
            agents = {}
        key = str(args.agent).strip()
        hit = agents.get(key)
        if not hit:
            low = key.lower().replace(' ', '')
            for name, info in agents.items():
                if (info.get('name_pinyin', '').lower().replace(' ', '') == low
                        or info.get('email', '').split('@')[0].lower() == low
                        or info.get('case_suffix', '').lower() == low
                        or info.get('name_jp', '').replace('　', '') == key.replace('　', '').replace(' ', '')):
                    hit = info
                    break
        if not hit:
            raise SystemExit('未在 agents.json 中找到代理人「%s」；可用姓名、拼音或邮箱前缀。' % key)
        config['agent'] = dict(hit)
        # 落款统一用日文写法：「孫　鵬宇（Sun　Pengyu）」
        if hit.get('name_jp'):
            config['agent']['name_cn'] = hit['name_jp']
        if hit.get('pinyin_jp'):
            config['agent']['name_pinyin'] = hit['pinyin_jp']

    with open(args.fields, encoding='utf-8') as f:
        fields = json.load(f)

    with open(args.body, encoding='utf-8') as f:
        body = f.read()

    out = args.out or os.path.splitext(args.fields)[0] + '_弊社コメント.docx'
    opinion = None
    if args.opinion:
        with open(args.opinion, encoding='utf-8') as f:
            opinion = parse_opinion(f.read())
    build(fields, config, body, out, opinion)
    print(f"[已生成] {out}")


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
"""
docx → 纯文本（保留上下标）转换器

解决 markitdown 转纯文本时丢失上下标格式的问题（m₁→m1、tan⁻¹→tan-1、1/2⁸→1/28），
导致校对 pipeline 误报「未作上下标格式」或「原文上标丢失」。

原理：用 python-docx 读取 run 的 vertAlign 属性（run.font.subscript / run.font.superscript），
把上下标字符渲染为 Unicode 上下标字符，从而在纯文本中保留上下标语义。

用法（需在已安装 python-docx 的 venv 下运行）：
  /Users/work/.workbuddy/binaries/python/envs/default/bin/python3 \
      docx_to_text_subsup.py input.docx -o output.txt [--halfwidth]

参数：
  input.docx        输入 docx 文件
  -o/--output       输出 txt 路径（默认 stdout）
  --halfwidth       全角数字/字母 → 半角（默认关闭，保留原文全角）

依赖：python-docx（default venv 已装：pip install python-docx）
"""

import argparse
import re
import sys
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.oxml.ns import qn

# Unicode 上下标字符映射（数字 + 常见符号 + 字母）
# 注：Unicode 字母下标不完整（b/c/d/f/g/q/w/y/z 无标准下标字符），上标缺 q。
# v2.20.3 修复：① 全角字母（ｄｐ／ａｌｌ）也纳入归一化，避免原文全角字母下标被抹平；
# ② 无 Unicode 下标的字母不再"保留原样"（会被误判为无下标），改用 _{x} / ^{x} 标记保留下标语义。
# 专利中附图标记常带字母下标（如 10a、12b），故字母映射必需。
_FW = str.maketrans(
    '０１２３４５６７８９＋－＝（）'
    'ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ'
    'ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ',
    '0123456789+-=()'
    'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
    'abcdefghijklmnopqrstuvwxyz',
)
_SUB = str.maketrans(
    '0123456789+-=()' + 'aehijklmnoprstuvx',
    '₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎' + 'ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ',
)
_SUP = str.maketrans(
    '0123456789+-=()' + 'abcdefghijklmnoprstuvwxyz',
    '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾' + 'ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ',
)

# 有 Unicode 字形的小写字母（下标缺 b/c/d/f/g/q/w/y/z 及所有大写；上标缺 q 及所有大写）
_SUB_SUPPORTED = set('aehijklmnoprstuvx')
_SUP_SUPPORTED = set('abcdefghijklmnoprstuvwxyz')


def _render_vertical(text: str, mapping, supported: set, mark: str) -> str:
    """把 run 文本渲染为 Unicode 上下标。

    全角字母先归一为半角；若整段字符均可映射到 Unicode 上下标则直接输出；
    若含无 Unicode 字形的字母，则整段包成一个 _{...}/^{...} 标记（而非逐字拆成
    ^{P}^{R}^{E}），避免下游把整词上标/下标误判为「符号被拆分」。
    """
    text = text.translate(_FW)
    has_unmapped = any(ch.isalpha() and ch not in supported and ch.translate(mapping) == ch for ch in text)
    if has_unmapped:
        stripped = text.strip()
        if not stripped:
            return text
        lead = text[:len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()):]
        return f'{lead}{mark}{{{stripped}}}{trail}'
    out = []
    for ch in text:
        m = ch.translate(mapping)
        out.append(m if m != ch else ch)
    return ''.join(out)


def to_sub(text: str) -> str:
    """把普通字符渲染为 Unicode 下标（含全角归一；无 Unicode 字形字母用 _{x} 标记）"""
    return _render_vertical(text, _SUB, _SUB_SUPPORTED, '_')


def to_sup(text: str) -> str:
    """把普通字符渲染为 Unicode 上标（含全角归一；无 Unicode 字形字母用 ^{x} 标记）"""
    return _render_vertical(text, _SUP, _SUP_SUPPORTED, '^')


def _run_text(run) -> str:
    """同 run.text，但分页符/分栏符（w:br type=page/column）按换行处理：run.text 把它们转成空串，前后文字会被拼成一行。"""
    out = []
    for e in run._r.xpath("w:br | w:cr | w:noBreakHyphen | w:ptab | w:t | w:tab"):
        if e.tag == qn("w:br") and e.get(qn("w:type")) in ("page", "column"):
            out.append("\n")
        else:
            out.append(str(e))
    return "".join(out)


def render_run(run) -> str:
    """把一个 run 渲染为带 Unicode 上下标的文本"""
    text = _run_text(run)
    if text == '':
        return ''
    if run.font.subscript:
        return to_sub(text)
    if run.font.superscript:
        return to_sup(text)
    return text


def _para_runs_incl_tracked(para: Paragraph):
    """按文档顺序遍历段落内全部 w:r（含修订插入 w:ins 内的 run，排除 w:del 内的删除文字）。

    v2.20.5 修复（177068-HOM 实证）：python-docx 的 para.runs 只取 w:p 直接子级的 w:r，
    嵌在 w:ins（修订插入）里的 run 会被静默丢弃——补正案/修订标记版 docx 会提取出
    残缺文本（如权利要求整句缺失），下游校对基于残缺文本必然误判。
    语义＝「接受所有修订」后的最终文本：w:ins 内容保留，w:delText 丢弃。
    """
    from docx.oxml.ns import qn
    from docx.text.run import Run
    for r in para._p.iter(qn('w:r')):
        # 排除 w:del 祖先内的 run（w:del 中的文字为 w:delText，本就不应出现，双保险）
        anc = r.getparent()
        in_del = False
        while anc is not None:
            if anc.tag == qn('w:del'):
                in_del = True
                break
            anc = anc.getparent()
        if in_del:
            continue
        yield Run(r, para)


def render_paragraph(para: Paragraph) -> str:
    """段文本（含文本框内的 run）。连续同向（同为上标或同为下标）的 run 先合并再渲染，
    避免把被 Word 拆开的 'A'+'·'+'C' 上标渲染成 ^{A}·^{C}。
    """
    groups = []
    for r in _para_runs_incl_tracked(para):
        t = _run_text(r)
        if t == '':
            continue
        v = 'sub' if r.font.subscript else ('sup' if r.font.superscript else None)
        if groups and groups[-1][0] == v:
            groups[-1][1].append(t)
        else:
            groups.append([v, [t]])
    out = []
    for v, parts in groups:
        s = ''.join(parts)
        if v == 'sub':
            out.append(to_sub(s))
        elif v == 'sup':
            out.append(to_sup(s))
        else:
            out.append(s)
    return ''.join(out)


def iter_block_items(parent):
    """按文档顺序遍历段落和表格（穿透内容控件 w:sdt）。

    v4.2.7：Word 内容控件把块包在 w:sdt/w:sdtContent/w:p 里，旧实现只看 body 的直接
    子节点 → 整块内容**不报错、不告警地消失**。新申请套模板与分案翻译恰恰是 sdt
    最密集的场景（编号栏、申请人栏、权项区常被包进去），丢的往往是权项正文，
    下游 claim_mark 会切出 0 项。
    """
    from docx.oxml.ns import qn

    def _walk(node):
        for child in node.iterchildren():
            if child.tag == qn('w:p'):
                yield Paragraph(child, parent)
            elif child.tag == qn('w:tbl'):
                yield Table(child, parent)
            elif child.tag in (qn('w:sdt'), qn('w:sdtContent'),
                               qn('w:customXml'), qn('w:smartTag')):
                yield from _walk(child)      # 递归下探容器

    yield from _walk(parent.element.body)


def fw_to_hw(s: str) -> str:
    """全角数字/字母 → 半角（保留全角标点与全角空格）"""
    out = []
    for c in s:
        o = ord(c)
        if 0xFF10 <= o <= 0xFF19 or 0xFF21 <= o <= 0xFF3A or 0xFF41 <= o <= 0xFF5A:
            out.append(chr(o - 0xFEE0))
        else:
            out.append(c)
    return ''.join(out)


# ── Word 自动编号补全 ────────────────────────────────────────
# Word 把「1.」「（1）」这类列表编号存在 w:numPr + word/numbering.xml 里，
# 段落文本本身没有编号。python-docx 的 run.text / paragraph.text 都不含编号，
# 于是「新申请套模板」「分案权利要求翻译」这类文稿转出来的权项完全没有编号，
# 下游按编号切权项只能切出 0 项。
# 实测：FP21-0729-00CN_分案权利要求_中文翻译.docx 的 13 条权项全部靠 numId=2
# （decimal，%1.）自动编号，文本里一个编号都没有。
_W_NS = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
# 只补数字型编号。bullet 等符号型不补：补进去会让文本凭空多出「●」，
# 改变所有下游检查看到的原文，而权项不可能用项目符号编号。
_NUMERIC_FMTS = {'decimal', 'decimalZero', 'japaneseCounting', 'chineseCounting',
                 'chineseCountingThousand', 'koreanCounting', 'ideographDigital'}


def numbering_defs(docx_path: str) -> dict:
    """读取 word/numbering.xml，返回 {(numId, ilvl): (start, numFmt, lvlText)}。

    只用标准库 zipfile + ElementTree，不引入 python-docx 之外的依赖。
    """
    import zipfile
    from xml.etree import ElementTree as ET
    try:
        with zipfile.ZipFile(docx_path) as z:
            raw = z.read('word/numbering.xml')
    except Exception:
        return {}
    try:
        root = ET.fromstring(raw)
    except Exception:
        return {}

    abstract = {}
    for a in root.findall(_W_NS + 'abstractNum'):
        lvls = {}
        for l in a.findall(_W_NS + 'lvl'):
            il = l.get(_W_NS + 'ilvl') or '0'
            st = l.find(_W_NS + 'start')
            nf = l.find(_W_NS + 'numFmt')
            lt = l.find(_W_NS + 'lvlText')
            lvls[il] = (st.get(_W_NS + 'val') if st is not None else '1',
                        nf.get(_W_NS + 'val') if nf is not None else '',
                        lt.get(_W_NS + 'val') if lt is not None else '')
        abstract[a.get(_W_NS + 'abstractNumId')] = lvls

    out = {}
    for n in root.findall(_W_NS + 'num'):
        ref = n.find(_W_NS + 'abstractNumId')
        if ref is None:
            continue
        base = dict(abstract.get(ref.get(_W_NS + 'val'), {}))
        # lvlOverride/startOverride 会重启编号，必须认，否则续编的正文列表会污染权项号
        for ov in n.findall(_W_NS + 'lvlOverride'):
            il = ov.get(_W_NS + 'ilvl') or '0'
            st = ov.find(_W_NS + 'startOverride')
            if st is not None and il in base:
                base[il] = (st.get(_W_NS + 'val'), base[il][1], base[il][2])
        for il, v in base.items():
            out[(n.get(_W_NS + 'numId'), il)] = v
    return out


def auto_num_prefix(para: Paragraph, ndefs: dict, counter: dict) -> str:
    """返回该段落应补的自动编号前缀（不需要补时返回 ''）。

    counter 按 (numId, ilvl) 计数，调用方需在同一份文档内复用同一个 dict。
    """
    pPr = para._p.pPr
    if pPr is None or pPr.numPr is None:
        return ''
    numId = pPr.numPr.numId
    ilvl = pPr.numPr.ilvl
    if numId is None:
        return ''
    key = (str(numId.val), str(ilvl.val) if ilvl is not None else '0')
    spec = ndefs.get(key)
    if not spec:
        return ''
    start, fmt, lvl_text = spec
    try:
        cur = counter.get(key, int(start or '1') - 1) + 1
    except ValueError:
        cur = counter.get(key, 0) + 1
    counter[key] = cur
    if fmt not in _NUMERIC_FMTS or not lvl_text:
        return ''
    # v4.2.1：多级编号的 lvlText 形如「%1.%2」，只替换 %1 会把「%2」原样留在正文
    # （实测出现「1.%2、」这类残码）。按 %N 逐级取该级当前计数，取不到时用 start。
    return _render_lvl_text(lvl_text, key[0], counter)


def _render_lvl_text(lvl_text: str, num_id: str, counter: dict) -> str:
    def _rep(m):
        lvl = int(m.group(1)) - 1
        return str(counter.get((num_id, str(lvl)), 1))
    return re.sub(r'%([1-9])', _rep, lvl_text)



def _table_lines(table) -> list[str]:
    """表格 → 文本行。单元格内的嵌套表格递归展开（v4.2.1）。

    旧实现只取 `cell.paragraphs`，单元格里再嵌一层表格的内容整块丢失——
    专利稿的「参数表 / 附图标记表」常这样排，丢了就是无告警的内容缺失。
    """
    lines = []
    for row in table.rows:
        cells = []
        for cell in row.cells:
            parts = [render_paragraph(p) for p in cell.paragraphs]
            for sub in cell.tables:
                parts.extend(_table_lines(sub))
            cells.append('\n'.join(x for x in parts if x))
        lines.append('\t'.join(cells))
    return lines


def convert(docx_path: str, halfwidth: bool = False) -> str:
    doc = Document(docx_path)
    ndefs = numbering_defs(docx_path)
    counter = {}
    lines = []
    def _has_embedded_graphic(para_obj) -> bool:
        for _tag in (qn('w:drawing'), qn('w:pict'), qn('w:object')):
            for _ in para_obj._p.iter(_tag):
                return True
        return False

    for block in iter_block_items(doc):
        if isinstance(block, Paragraph):
            body = render_paragraph(block)
            pref = auto_num_prefix(block, ndefs, counter)
            # 段落自己已写字面编号时不再补，否则会出现「2.2、根据权利要求1所述」
            if pref and re.match(r'^\s*[0-9]{1,3}\s*[、.．](?![0-9])', body):
                pref = ''
            if not body.strip() and not pref and _has_embedded_graphic(block):
                # v4.8.5 (3f404e40)：纯图片/对象段落留显式占位，避免图片表格抽成空白导致段号顺延错挂及整表漏译误报
                lines.append('[嵌入图片/对象（可能为表格或公式，未做文字识别）]')
            else:
                lines.append(pref + body if pref else body)
        elif isinstance(block, Table):
            lines.extend(_table_lines(block))
    text = '\n'.join(lines)
    if halfwidth:
        text = fw_to_hw(text)
    return text


def main():
    ap = argparse.ArgumentParser(description='docx → 纯文本（保留上下标）')
    ap.add_argument('input', help='输入 docx 文件路径')
    ap.add_argument('-o', '--output', default=None, help='输出 txt 路径（默认 stdout）')
    ap.add_argument('--halfwidth', action='store_true', help='全角数字/字母转半角')
    args = ap.parse_args()

    text = convert(args.input, args.halfwidth)
    if args.output:
        with open(args.output, 'w', encoding='utf-8') as f:
            f.write(text)
        print(f'✓ 已输出: {args.output}（保留上下标）', file=sys.stderr)
    else:
        sys.stdout.write(text)


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一个 docx 里装了多件申请的 AI 翻译稿，拆成 N 个单件源文件。

背景：委托方（如虎之门）常把同批次的 2 件（或更多）新申请放在同一个
「和文明細書」文件里；AI 翻译稿也照抄成一份文件。套模板一件一份，
必须先按件切分，否则权利要求/摘要会互相串味（第一件的摘要区会吞掉
后面整件）。

用法：
    python3 split_apps.py <源文件.docx> [输出目录]

输出：输出目录下 `01_<发明名称>.docx`、`02_<发明名称>.docx` …（默认
输出目录为源文件同目录下的 `_split`）。控制台同时打印切分点供人工核对。

分件边界判定（保守，宁可少切不可切错）：
  1) 已出现过 `摘要` / `要約` 标记；
  2) 该段是短段（≤40 字）且不是结构标记/一级标题；
  3) 其【下一个非空段】是前置标记（参照关联申请 / 关联申请 / 相关申请的参照）
     或一级标题（技术领域 等）——即「发明名称 + 前置/正文标题」的标准开头；
     或者其【上一个非空段】是「选择图…」行——即上一件摘要刚结束。
仅在 3) 成立处切分，因此摘要区里的重复发明名称不会误判为新的一件。

依赖：lxml（随 python-docx 一起安装）。
"""
import os
import re
import sys
import zipfile
from docx import Document

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'

LEVEL1 = {
    '技术领域', '背景技术', '发明内容', '附图说明', '具体实施方式',
    '详细的说明', '实施方式', '概要', '発明の名称',
    '[技术领域]', '[背景技术]', '[发明内容]', '[附图说明]',
    '[具体实施方式]', '[详细的说明]', '[实施方式]', '[概要]',
}
PRE_MARKERS = {'参照关联申请', '关联申请', '相关申请的参照', '関連出願の参照'}
ABSTRACT_MARKERS = {'摘要', '说明书摘要', '[摘要]', '[文件名]摘要', '要約'}
FIG_RE = re.compile(r'^\[?\s*选择图(\s*[、,，:：]\s*|\s*)')
TITLE_MAX_LEN = 40
# 发明名称段通常会直接跟「参照关联申请」或首个一级标题「技术领域」
FIRST_HEADINGS = {'技术领域', '[技术领域]'}


def get_text(el):
    return ''.join(t.text or '' for t in el.findall('.//' + W + 't'))


def locate_boundaries(children, texts):
    """返回各件申请起始段的索引（0-based），首件恒为 0。"""
    starts = []
    seen_abstract = False
    for i, t in enumerate(texts):
        if not t:
            continue
        if t in ABSTRACT_MARKERS:
            seen_abstract = True
            continue
        if not seen_abstract:
            continue
        if len(t) > TITLE_MAX_LEN or t in LEVEL1 or t in PRE_MARKERS:
            continue
        # 正文句（以句号收尾）不是发明名称
        if t.endswith(('。', '.', '．')):
            continue

        j = i + 1
        while j < len(texts) and not texts[j]:
            j += 1
        nxt = texts[j] if j < len(texts) else ''

        k = i - 1
        while k >= 0 and not texts[k]:
            k -= 1
        prev = texts[k] if k >= 0 else ''

        # 依据必须是「发明名称 + 前置/首个标题」或「上一件摘要刚以选择图收尾」
        by_head = nxt in PRE_MARKERS or nxt in FIRST_HEADINGS
        by_fig = bool(FIG_RE.match(prev))
        if by_head or by_fig:
            starts.append((i, t, '后续标题' if by_head else '前有选择图'))

    result = [0]
    reasons = []
    for idx, title, why in starts:
        result.append(idx)
        reasons.append((idx, title, why))
    result = sorted(set(result))
    return result, reasons


def split_docx(src, out_dir):
    doc = Document(src)
    body = doc.element.body
    children = list(body.iterchildren())
    texts = []
    for c in children:
        tag = c.tag.split('}')[-1]
        texts.append(get_text(c).strip() if tag == 'p' else '')

    # sectPr 必须保留在每个输出文件末尾
    sect_pr = None
    content = []
    for c in children:
        if c.tag.split('}')[-1] == 'sectPr':
            sect_pr = c
        else:
            content.append(c)
    texts = texts[:len(content)]

    starts, reasons = locate_boundaries(content, texts)
    print(f'检测到 {len(starts)} 件申请')
    for n, s in enumerate(starts):
        title = texts[s] if texts[s] else '(无标题)'
        print(f'  第{n + 1}件: 段{s + 1}  {title}')
    for idx, title, why in reasons:
        print(f'  切分点 段{idx + 1}  「{title}」  依据: {why}')

    os.makedirs(out_dir, exist_ok=True)
    outs = []
    for n, s in enumerate(starts):
        e = starts[n + 1] if n + 1 < len(starts) else len(content)
        seg = [k for k in range(s, e)]
        title = texts[s] if texts[s] else f'app{n + 1:02d}'
        safe = re.sub(r'[\\/:*?"<>|\s]+', '', title)[:30]
        out = os.path.join(out_dir, f'{n + 1:02d}_{safe}.docx')
        write_subset(src, out, set(seg), sect_pr)
        outs.append(out)
        print(f'  已生成: {out}')
    return outs


def write_subset(src, out, keep_idx, sect_pr):
    """按「内容段序号集合」重建 document.xml，其余部件原样复制。"""
    from lxml import etree
    with zipfile.ZipFile(src) as zin:
        docxml = zin.read('word/document.xml')
        root = etree.fromstring(docxml)
        body = root.find(W + 'body')

        new_children = []
        idx = 0
        for c in list(body):
            if c.tag.split('}')[-1] == 'sectPr':
                continue
            if idx in keep_idx:
                new_children.append(c)
            idx += 1
        for c in list(body):
            body.remove(c)
        for c in new_children:
            body.append(c)
        if sect_pr is not None:
            body.append(etree.fromstring(etree.tostring(sect_pr)))
        new_doc = etree.tostring(root, xml_declaration=True,
                                 encoding='UTF-8', standalone=True)

        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == 'word/document.xml':
                    data = new_doc
                zout.writestr(item, data)


def main():
    if len(sys.argv) < 2:
        print('用法: python3 split_apps.py <源文件.docx> [输出目录]')
        sys.exit(1)
    src = sys.argv[1]
    if not os.path.exists(src):
        print(f'[错误] 源文件不存在: {src}')
        sys.exit(1)
    out_dir = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
        os.path.dirname(os.path.abspath(src)), '_split')
    outs = split_docx(src, out_dir)
    if len(outs) < 2:
        print('[提示] 只检测到 1 件申请。若源文件确实含多件，'
              '请人工确认发明名称段后是否紧跟「参照关联申请」或一级标题。')


if __name__ == '__main__':
    main()

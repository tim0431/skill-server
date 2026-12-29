#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
专利新申请套模板脚本：把 AI 翻译的依頼原稿（日→中专利明细书）填入「新申请」模板。

用法：
    python3 fill_template.py <源文件.docx> [模板.docx] [输出.docx]

模板可选：不传模板时，自动使用 skill 内置的「【模版】新申请.docx」。
输出可选：默认写到源文件同目录「新申请_套模板.docx」。

规则（经用户确认）：
  1. 段落号【NNNN】与正文保持分两行（不合并），各自套正文样式
  2. 软换行 <w:br/> 拆成硬换行（独立段落）
  3. 二级标题/括号子标题不加粗（只有模板一级标题加粗）
  4. 不填附图（正文里的插图、表格会保留）
  5. 行距全文固定 23pt（正文 + 标题）
  6. 首行缩进 fallback 28pt（firstLine=560）
  7. 权利要求序号：从源文件 [权利要求N]/[技术方案N] 标记提取，逐条补"N、"前缀（无标记时第一条补"1、"）；引用基础修正见 CLAIM_FIXES
  8. 删除模板示例优先权声明，源文件优先权声明保留原位
  9. 上下标保留（superscript/subscript）
  10. 正文表格/插图保留：表格深拷贝、段落内图片深拷贝并重映射关系
  11. 技术领域之前的正文（关联申请/优先权声明等）作为前置段，插入到「技术领域」标题之前；源文件无 [发明名称]/发明的名称 标记时，首个非空段落视为发明名称
  12. 段落号【全角数字】与权利要求序号前导全角数字自动转半角（【０００１】→【0001】、「１、」→「1、」）

依赖：pip install python-docx
"""
import re
import os
import sys
import io
import copy
import html
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

# Windows 控制台 UTF-8 编码兼容（避免中文乱码）
if sys.platform == 'win32':
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass

BODY_STYLE = "afff"  # 专利正文：14pt 两端对齐 固定行距23pt 首行缩进2字符
LONG_TOKEN_RE = re.compile(r"[A-Za-z0-9]{30,}")  # 序列等不可断长串
JC_AFTER = ("textDirection", "textAlignment", "textboxTightWrap", "outlineLvl",
            "divId", "cnfStyle", "rPr", "sectPr", "pPrChange")

# 一级标题映射（源文件 -> 章节名）
# 兼容纯文本、方括号 [xxx] 两种写法；日文习惯标题（概要/详细的说明）映射到对应章节
LEVEL1_TARGET = {
    "技术领域": "技术领域", "[技术领域]": "技术领域",
    "背景技术": "背景技术", "[背景技术]": "背景技术",
    "发明内容": "发明内容", "[发明内容]": "发明内容",
    "概要": "发明内容", "[概要]": "发明内容",
    "附图说明": "附图说明", "[附图说明]": "附图说明",
    "具体实施方式": "具体实施方式", "[具体实施方式]": "具体实施方式",
    "详细的说明": "具体实施方式", "[详细的说明]": "具体实施方式",
    "实施方式": "具体实施方式", "[实施方式]": "具体实施方式",
    "发明概要": "发明内容", "[发明概要]": "发明内容",
    "附图的简单说明": "附图说明", "[附图的简单说明]": "附图说明",
    "用于实施发明的方式": "具体实施方式", "[用于实施发明的方式]": "具体实施方式",
    "附图简要说明": "附图说明", "[附图简要说明]": "附图说明",
    "附图的简要说明": "附图说明", "[附图的简要说明]": "附图说明",
    "实施发明的方式": "具体实施方式", "[实施发明的方式]": "具体实施方式",
    # 8395：台湾体例
    "先前技术": "背景技术", "[先前技术]": "背景技术",
    "图式简单说明": "附图说明", "[图式简单说明]": "附图说明",
}


def _level1_key(ts):
    """全角【技术领域】按半角 [技术领域] 查 LEVEL1_TARGET；兼容「[技术领域] FIELD」「附图的简单说明：BRIEF ...」中英双语标题。"""
    m = re.match(r'^【([^】]{1,16})】$', ts)
    k = '[' + m.group(1) + ']' if m else ts
    if k not in LEVEL1_TARGET:
        # 中英双语标题：如「[技术领域] FIELD」「[具体实施方式]DETAILED DESCRIPTION」「附图的简单说明：BRIEF DESCRIPTION ...」
        mb = re.match(r'^([\[【][^\]】]{1,16}[\]】])\s*[A-Za-z][A-Za-z\s,./-]*$', ts)
        if mb:
            inner = mb.group(1)
            k = '[' + inner[1:-1] + ']' if inner.startswith('【') else inner
        else:
            mc = re.match(r'^([\u4e00-\u9fff]{2,12})\s*[:：]?\s*[A-Za-z][A-Za-z\s,./-]*$', ts)
            if mc:
                k = mc.group(1)
    if k not in LEVEL1_TARGET:
        # 71e8：「用于实施本发明的方式」「用于实施本发明の方式」按「用于实施发明的方式」查
        k2 = k.replace('本发明', '发明').replace('の', '的')
        if k2 in LEVEL1_TARGET:
            return k2
    return k
LEVEL1_ORDER = ["技术领域", "背景技术", "发明内容", "附图说明", "具体实施方式"]

# 二级标题（正文不加粗，仅作识别）
LEVEL2 = ["现有技术文献", "专利文献", "发明所要解决的课题",
          "用于解决课题的手段", "发明效果", "附图标记说明"]

# 二级标题别名（AI 稿不同译法）+ 方括号写法归一：「[现有技术文献]」→「现有技术文献」
LEVEL2_ALIAS = set(LEVEL2) | {"发明要解决的课题", "用于解决问题的手段", "非专利文献"}
_L2_BRACKET_RE = re.compile(r'^[\[【]([^\]】]{1,30})[\]】]$')


def norm_level2_heading(s):
    """整段为方括号/全角括号包住的二级标题时，去括号返回纯文本；否则返回 None。
    只认 LEVEL2_ALIAS 内的标题，正文里的「[表1]」等方括号段不受影响。"""
    m = _L2_BRACKET_RE.match(s.strip())
    if not m:
        return None
    inner = re.sub(r'\s+', '', m.group(1))
    return inner if inner in LEVEL2_ALIAS else None

# 权利要求内容修正（案件特定：源文件原文 -> 目标）。默认空，按需填写。
# 例：{"10、根据权利要求1所述的按压开关": "10、根据权利要求1至9中任一项所述的按压开关"}
CLAIM_FIXES = {}




_BRACKET_PREFIX = re.compile(r'^(?:\[[^\]]{1,16}\]|【[^】]{1,16}】)\s*')


def _strip_bracket_prefix(text):
    t = (text or '').replace('\u3000', ' ')
    t = re.sub(r'\s+', '', t)
    return _BRACKET_PREFIX.sub('', t).strip()

def _norm_head(text):
    """标题归一：去全角/半角空白与括号，便于识别「权 利 要 求 书」等变体。"""
    t = (text or '').replace('\u3000', ' ')
    t = re.sub(r'\s+', '', t)
    return t.strip('[]【】')


def _is_claims_heading(text):
    t = _norm_head(text)
    t = t.replace('文件名]', '').replace('文件名的', '')
    t = t.strip(']')
    return t in ('权利要求书', '权利要求', '权利请求书', '权利要求の範囲', '权利要求书（续）', '权利要求书(续)')


def _claims_heading_inline(text):
    """「权利要求书 1、…」这类标题与正文同段：返回正文部分，否则 None。"""
    raw = text or ''
    m = re.match(r'^\s*(?:(?:\[[^\]]{1,16}\]|【[^】]{1,16}】)\s*)?(?:权\s*利\s*要\s*求\s*书|权利请求书)\s*[：:]?\s*(.+)$', raw)
    if not m:
        return None
    body = m.group(1).strip()
    if not body or _is_claims_heading(body):
        return None
    return body

def get_text(p):
    return ''.join(t.text or '' for t in p.findall('.//' + qn('w:t')))


def has_image(el):
    """判断元素（段落/表格）是否含图片"""
    if el.find('.//' + qn('a:blip')) is not None:
        return True
    # VML 老式图片（v:imagedata），用 local-name 匹配避免命名空间问题
    for node in el.iter():
        if node.tag.split('}')[-1] == 'imagedata':
            return True
    return False


def extract_parts(p):
    """提取纯文本段落内容，保留软换行和上下标。
    返回 [(kind, text, va)]，kind ∈ {'t','br'}，va ∈ {None,'superscript','subscript'}。"""
    parts = []
    cur_va = None
    for node in p.iter():
        tag = node.tag.split('}')[-1]
        if tag == 'r':
            rPr = node.find(qn('w:rPr'))
            cur_va = None
            if rPr is not None:
                va_el = rPr.find(qn('w:vertAlign'))
                if va_el is not None:
                    cur_va = va_el.get(qn('w:val'))
        elif tag == 't':
            if node.text:
                parts.append(('t', node.text, cur_va))
        elif tag == 'br':
            parts.append(('br', None, None))
    return parts


def norm_parts(parts):
    """去掉段落开头及每个软换行 w:br 之后新行开头的前导全角/半角空格"""
    if not parts:
        return parts
    at_line_start = True
    for idx, item in enumerate(parts):
        if item[0] == 'br':
            at_line_start = True
            continue
        if item[0] == 't' and at_line_start:
            parts[idx] = ('t', item[1].lstrip(), item[2])  # 只去行首空白；run 尾部的 preserve 空格（「1 雾化容器」）要保留
            at_line_start = False
    return parts


def split_parts_by_br(parts):
    """把含软换行的 parts 拆成多个无 br 的 parts 列表（软换行→硬换行）"""
    result = []
    current = []
    for item in parts:
        if item[0] == 'br':
            if current:
                result.append(current)
                current = []
        else:
            current.append(item)
    if current:
        result.append(current)
    return result


def _is_soft_br(el):
    return (el.tag == qn('w:br')
            and el.get(qn('w:type')) in (None, 'textWrapping', 'page', 'column'))


def split_para_at_br(p_el):
    """按软换行把段落拆成多个段落（br 与文本同 run 时把 run 也拆开）。
    每段沿用原 pPr；空行保留为空段。无软换行返回 [p_el]。"""
    if not any(_is_soft_br(el) for el in p_el.iter(qn('w:br'))):
        return [p_el]
    pPr = p_el.find(qn('w:pPr'))
    segs = [[]]
    for child in p_el:
        if child is pPr:
            continue
        if child.tag == qn('w:r') and any(_is_soft_br(c) for c in child):
            rPr = child.find(qn('w:rPr'))
            cur = None
            for c in child:
                if c is rPr:
                    continue
                if _is_soft_br(c):
                    if cur is not None:
                        segs[-1].append(cur)
                    cur = None
                    segs.append([])
                    continue
                if cur is None:
                    cur = copy.deepcopy(child)
                    for x in list(cur):
                        cur.remove(x)
                    if rPr is not None:
                        cur.append(copy.deepcopy(rPr))
                cur.append(copy.deepcopy(c))
            if cur is not None:
                segs[-1].append(cur)
        else:
            segs[-1].append(copy.deepcopy(child))
    result = []
    for seg in segs:
        new_p = copy.deepcopy(p_el)
        for c in list(new_p):
            if c.tag != qn('w:pPr'):
                new_p.remove(c)
        for c in seg:
            new_p.append(copy.deepcopy(c))
        result.append(new_p)
    return result


_TITLE_MARK_RE = re.compile(r'^[\[【]\s*(?:中文)?(?:发明|発明)(?:的|の)?名称')
_CLAIM_MARK_RE = re.compile(r'^[\[【](?:权利要求|技术方案)\s*(\d*)\s*[\]】]\s*(\d*)$')
_ZONE_HEADS = ('说明书', '权利要求书', '权利要求', '权利请求书', '权利要求の範囲',
               '摘要', '摘要书', '说明书摘要', '说明书摘要书', 'ABSTRACT', 'Abstract', '附图', '说明书附图')


def _is_structural_line(ts):
    if not ts:
        return False
    _h = _strip_bracket_prefix(ts) or _norm_head(ts)
    return (_h in _ZONE_HEADS or _is_claims_heading(ts)
            or _level1_key(ts) in LEVEL1_TARGET
            or bool(_TITLE_MARK_RE.match(ts)) or bool(_CLAIM_MARK_RE.match(ts)))


def _claim_run(lines):
    """软换行段里同时有「1、一种…」与「2、根据/如…」：整组权利要求塞在一个段落里。"""
    return (any(re.match(r'^[1１]\s*[、.．]\s*(一种|一个|一款)', x) for x in lines)
            and any(re.match(r'^[2２]\s*[、.．]\s*(根据|如|按照|一种|一个|一款)', x) for x in lines))


def expand_soft_break_paras(body):
    """整篇（或整节）塞在一个段落里、行间全是软换行的源稿：
    只要某段按软换行拆出的某一行是章节/标题标记，就把该段按软换行拆成多段再解析。
    普通段落里的软换行（如权利要求续行）不在此处拆。"""
    out = []
    for child in body.iterchildren():
        if child.tag == qn('w:p') and child.find('.//' + qn('w:br')) is not None:
            segs = split_para_at_br(child)
            _lines = [get_text(sp).strip() for sp in segs]
            if len(segs) > 1 and (any(_is_structural_line(x) for x in _lines) or _claim_run(_lines)):
                out.extend(segs)
                continue
        out.append(child)
    return out


def split_copy_para_by_br(p_el):
    """把含图段落按软换行 w:br 拆成多个段落（软换行→硬换行）。
    适用于「[表1] 文本 + br + 图片」这类结构：br 视为段分隔符，
    br 所在 run 若无文本则丢弃该 run，其余子元素按 br 分组各自成段。
    若 br 与文本同 run（混排），保守起见不改动，返回原段。"""
    runs = p_el.findall(qn('w:r'))
    if not runs:
        return [p_el]
    br_runs = [r for r in runs if r.find(qn('w:br')) is not None]
    if not br_runs:
        return [p_el]
    # br 与文本同 run（run 内有非空 w:t）→ 连 run 一起拆，丢弃空行
    for r in br_runs:
        if any(t.text and t.text.strip() for t in r.findall(qn('w:t'))):
            segs = [sp for sp in split_para_at_br(p_el)
                    if sp.find('.//' + qn('w:t')) is not None and get_text(sp).strip()
                    or has_image(sp)]
            return segs if segs else [p_el]

    # 按 br run 分段（br run 本身丢弃）
    segs = [[]]
    for child in list(p_el):
        if child.tag == qn('w:pPr'):
            continue  # 段落属性每个新段都从 deepcopy 继承，不能随第一段搬走
        if child.tag == qn('w:r') and child.find(qn('w:br')) is not None:
            segs.append([])
            continue
        segs[-1].append(child)

    # 段内至少含一个文本或图片 run 才算有效段
    def seg_has_content(seg):
        for child in seg:
            if child.tag != qn('w:r'):
                continue
            if (child.find('.//' + qn('w:t')) is not None
                    or child.find('.//' + qn('w:drawing')) is not None
                    or child.find('.//' + qn('a:blip')) is not None):
                return True
        return False

    result = []
    for seg in segs:
        if not seg_has_content(seg):
            continue
        new_p = copy.deepcopy(p_el)
        for c in list(new_p):
            if c.tag == qn('w:pPr'):
                continue
            new_p.remove(c)
        for c in seg:
            new_p.append(copy.deepcopy(c))
        result.append(new_p)
    return result if result else [p_el]


_SELECT_FIG_RE = re.compile(r'^\[?\s*选择图\s*[、,，:：]?\s*\]?\s*(?:图\s*)?([0-9０-９]+)\s*\]?$')


def norm_select_fig(s):
    """摘要末尾「选择图」标记规范化。
    AI 稿常把日文【選択図】図２译成「[选择图、图2」（缺右括号、误用顿号），
    或直接写成「选择图1」（省「图」字）。
    统一为成品惯用写法「[选择图]图N」，数字转半角。非该标记则原样返回。"""
    m = _SELECT_FIG_RE.match(s.strip())
    if not m:
        return s
    return '[选择图]图' + fullwidth_digits_to_halfwidth(m.group(1))


def is_para_no(s):
    return bool(re.match(r'^【\d+】\s*$', s.strip()))


def fullwidth_digits_to_halfwidth(s):
    """全角数字０-９ → 半角 0-9（其余字符保持不动）"""
    return s.translate(str.maketrans('０１２３４５６７８９', '0123456789'))


def is_bracket_heading(s):
    return len(s) <= 40 and s.startswith('（') and s.endswith('）')


# ============================================================
# 1. 解析源文件
# 块结构：('para', parts) 纯文本段落 / ('copy', p_el) 含图段落 / ('tbl', tbl_el) 表格
# ============================================================
UNREF_IMAGES = []


def collect_image_map(doc):
    """收集正文实际引用的图片 rId -> blob。
    9c90：rels 里登记了、正文却没有引用的图片不计入、也不带入成品，单独记在 UNREF_IMAGES。"""
    body = doc.element.body
    refs = {b.get(qn('r:embed')) for b in body.iter(qn('a:blip'))}
    refs |= {n.get(qn('r:id')) for n in body.iter() if n.tag.split('}')[-1] == 'imagedata'}
    img_map = {}
    del UNREF_IMAGES[:]
    for rid, rel in doc.part.rels.items():
        # 外链图片（TargetMode=External）没有 target_part，读取会抛 ValueError；跳过
        if 'image' in rel.reltype and not rel.is_external:
            if rid in refs:
                img_map[rid] = rel.target_part.blob
            else:
                UNREF_IMAGES.append(rid)
    return img_map



def _block_text(block):
    kind = block[0]
    if kind == 'para':
        return ''.join(t for k, t, _ in block[1] if k == 't').strip()
    if kind == 'copy':
        return get_text(block[1]).strip()
    return ''


def _is_ref_signs_block(txt):
    """判断是否为无标题的附图标记说明块（如「1、1A・・・第一支承部件；\n1B・・・基部；...」）。"""
    if not txt:
        return False
    lines = [ln.strip() for ln in re.split(r'[\n；;]+', txt) if ln.strip()]
    if len(lines) < 2:
        return False
    pat = re.compile(r'^[0-9０-９A-Za-z]+(?:[、,，.．~～\-][0-9０-９A-Za-z]+)*\s*[：:・·\-—]+')
    hits = sum(1 for ln in lines[:10] if pat.match(ln))
    return hits >= 2


def _split_unheaded_body(preamble, sections):
    """源稿完全没有任何一级标题（如 WO 全文译稿 / patent-wo-fulltext-export 导出件）时，
    按专利说明书固有行文顺序兜底切分：技术领域 → 背景技术 → 发明内容 → 附图说明 → 具体实施方式。
    若源稿已有任一级标题，直接跳过（零影响现有案件）。"""
    if any(sections[k] for k in LEVEL1_ORDER) or len(preamble) < 3:
        return

    texts = [_block_text(b) for b in preamble]

    # 1) 分离开头真正前置段（公开号、关联申请/优先权、孤立表标记等）
    real_preamble = []
    start = 0
    _pre_pat = re.compile(
        r'^(?:[A-Z]{2}\d+[A-Z0-9]*$'
        r'|[\[【]\s*(?:表|表格)\s*\d+\s*[\]】]$'
        r'|(?:相关申请|参照关联申请|关联申请|优先权))'
    )
    _prio_pat = re.compile(r'^本申请.*?(?:主张|要求).*?优先权')
    while start < len(preamble):
        t = texts[start]
        if preamble[start][0] == 'tbl':
            break
        if _pre_pat.match(t) or _prio_pat.match(t):
            real_preamble.append(preamble[start])
            start += 1
        else:
            break

    body_list = list(preamble[start:])
    body_texts = list(texts[start:])
    if len(body_list) < 2:
        return

    # 2) 末尾独立的优先权声明按模板惯例提取到前置段（常见于 WO 全文末尾）
    tail_preamble = []
    for k in range(len(body_list) - 1, max(-1, len(body_list) - 4), -1):
        t = body_texts[k]
        if _prio_pat.match(t) and len(t) <= 400:
            tail_preamble.insert(0, body_list.pop(k))
            body_texts.pop(k)
            break

    if len(body_list) < 2:
        return

    # 3) 定位具体实施方式起点 imp_idx 与附图说明起点 fig_idx
    _imp_pat = re.compile(
        r'^(?:(?:以下|下面|接下来|现在)[，,、\s]*(?:参照附图|结合附图|参考附图|对本(?:发明|公开|申请|实施方式))'
        r'|(?:以下|下面)[，,、\s]*对.*?(?:实施方式|实施例).*?(?:进行说明|说明如下)'
        r'|[【\[]?\s*实施(?:方式|例)\s*[1一]?\s*[】\]]?'
        r'|（第[一1]实施(?:方式|例)）)'
    )
    _fig_line_pat = re.compile(r'^图\s*[1-9０-９]')
    _fig_multi_pat = re.compile(r'图\s*[1-9０-９][^。\n]{0,60}(?:是|为|示出|表示)')

    imp_idx = next((i for i, t in enumerate(body_texts) if _imp_pat.match(t)), None)
    search_end = imp_idx if imp_idx is not None else len(body_texts)
    fig_idx = next((i for i in range(search_end) if _fig_line_pat.match(body_texts[i])), None)

    if imp_idx is None and fig_idx is not None:
        j = fig_idx + 1
        while j < len(body_texts):
            tj = body_texts[j]
            if _fig_line_pat.match(tj) or (len(_fig_multi_pat.findall(tj)) >= 2 and len(tj) <= 300):
                j += 1
            else:
                break
        if j < len(body_texts) and (len(body_texts) - j) >= 2:
            imp_idx = j

    pre_fig_end = fig_idx if fig_idx is not None else imp_idx
    # 守卫：至少识别出具体实施方式起点，才确认是完整无标题说明书
    if imp_idx is None:
        return

    # 4) 在 [0, pre_fig_end) 定位背景技术起点 bg_idx 与发明内容起点 inv_idx
    _bg_pat = re.compile(
        r'^(?:以往|过去|传统上|现有技术|背景技术|近年来|至今为止|已知|通常[，,])'
        r'|^(?:专利文献|非专利文献)\s*[1-9０-９]'
    )
    bg_idx = next((i for i in range(pre_fig_end) if _bg_pat.match(body_texts[i])), None)

    _bg_cont_pat = re.compile(
        r'^(?:专利文献|非专利文献)\s*\d*'
        r'|^(?:然而|但是|不过|可是|因此[，,]\s*(?:期望|希望)|为此[，,]\s*(?:期望|希望))'
    )
    _bg_problem_pat = re.compile(r'(?:期望提供|希望提供|课题在于|问题在于)')
    _inv_pat = re.compile(
        r'^(?:发明所要解决的(?:课题|问题)|用于解决(?:课题|问题)的手段|发明内容'
        r'|为了解决|为解决|鉴于上述|针对上述|一种|根据本(?:发明|公开|申请)'
        r'|本(?:发明|公开|申请)(?:的(?:一|另一)?(?:实施方式|实施例|方面|目的))?[^。\n]{0,30}?(?:提供|具有|包括|具备|在于|旨在|目的在于|实现)'
        r'|上述(?:的)?.*?(?:能够|可以|在产生了))'
    )
    inv_start_search = (bg_idx + 1) if bg_idx is not None else 0
    inv_idx = None
    for i in range(inv_start_search, pre_fig_end):
        t = body_texts[i]
        if _bg_cont_pat.match(t):
            continue
        if _bg_problem_pat.search(t) and not re.match(r'^(?:为了解决|为解决|本(?:发明|公开)的(?:实施方式)?.*?(?:具有|包括|具备))', t):
            continue
        if _inv_pat.match(t):
            inv_idx = i
            break

    tech_end = bg_idx if bg_idx is not None else (inv_idx if inv_idx is not None else pre_fig_end)
    if tech_end > 0:
        sections['技术领域'].extend(body_list[:tech_end])
    if bg_idx is not None:
        bg_end = inv_idx if inv_idx is not None else pre_fig_end
        sections['背景技术'].extend(body_list[bg_idx:bg_end])
    if inv_idx is not None:
        sections['发明内容'].extend(body_list[inv_idx:pre_fig_end])
    if fig_idx is not None:
        sections['附图说明'].extend(body_list[fig_idx:imp_idx])
    sections['具体实施方式'].extend(body_list[imp_idx:])

    # 5) 具体实施方式末尾若为无标题的附图标记说明，补入二级标题「附图标记说明」
    imp_list = sections['具体实施方式']
    if imp_list:
        last_txt = _block_text(imp_list[-1])
        prev_txt = _block_text(imp_list[-2]) if len(imp_list) >= 2 else ''
        if _is_ref_signs_block(last_txt) and prev_txt not in ('附图标记说明', '符号说明', '附图标记的说明'):
            imp_list.insert(-1, ('para', [('t', '附图标记说明', None)]))

    preamble[:] = real_preamble + tail_preamble


def parse_source(src):
    doc = Document(src)
    body = doc.element.body
    img_map = collect_image_map(doc)

    sections = {k: [] for k in LEVEL1_ORDER}
    claims = []
    abstract = []
    preamble = []        # 技术领域之前的正文（关联申请/优先权声明等）

    inv_title = ""
    zone = 'body'        # body / claims / abstract / figures
    current = None       # 一级标题名
    pending_claim_no = None  # 待加序号的权利要求编号
    claim_seq = 0
    blank_run = 0            # 连续空段计数（claims 内识别摘要边界）
    abs_seen_before_claims = False  # 摘要是否在权利要求之前已出现过（如 WO 全文体例）

    # 有显式摘要标记时，不再用「空段后正文」猜摘要边界（权利要求内的公式图前后常有空段）
    children = expand_soft_break_paras(body)

    # f0ec：章节标记也可能在浮动单格表格（w:tbl + tblpPr）里，预扫描须一并看表格
    _has_abs_mark = any(
        (_strip_bracket_prefix(get_text(c).strip()) or _norm_head(get_text(c).strip())) in ('摘要', '摘要书', '说明书摘要', '说明书摘要书', 'ABSTRACT', 'Abstract')
        for c in children if c.tag.split('}')[-1] in ('p', 'tbl'))

    # 源稿无「权利要求书」标记时：取最后一个「1、一种…」（或独占一段的「1、」+ 下段「一种…」）作为权利要求区起点
    _has_claims_mark = any(
        _is_claims_heading(get_text(c).strip()) or _claims_heading_inline(get_text(c).strip())
        or (_strip_bracket_prefix(get_text(c).strip()) or _norm_head(get_text(c).strip())) in ('权利要求书', '权利要求', '权利请求书', '权利要求の範囲')
        for c in children if c.tag.split('}')[-1] in ('p', 'tbl'))
    _fb_claim_el = None
    if not _has_claims_mark:
        _ps = [c for c in children if c.tag.split('}')[-1] == 'p']
        for _i, _c in enumerate(_ps):
            _m = re.match(r'^[1１]\s*[、.．]\s*(.*)$', get_text(_c).strip())
            if not _m:
                continue
            _rest = _m.group(1)
            if not _rest:
                _rest = next((get_text(x).strip() for x in _ps[_i + 1:] if get_text(x).strip()), '')
            if re.match(r'^(一种|一个|一款)', _rest):
                _fb_claim_el = _c
        if _fb_claim_el is None:
            # 1ca9：「1.火力发电系统」不以「一种」开头：取第一条「N.根据/如权利要求1…」之前最后一个「1.」段
            # c2ab：也兼容从属权项引用句在末尾/段中（如「根据权利要求1所述的…，其中，」）及「1、」独占一段
            _dep = next((_i for _i, _c in enumerate(_ps) if re.match(
                r'^[0-9０-９]+\s*[、.．]\s*(?:根据|如|按照|依据)?\s*权利要求\s*[1１](?![0-9０-９])',
                get_text(_c).strip())), None)
            if _dep is None:
                _dep = next((_i for _i, _c in enumerate(_ps) if re.search(
                    r'(?:根据|如|按照|依据)\s*权利要求\s*[1１](?![0-9０-９])',
                    get_text(_c).strip())), None)
            if _dep is not None:
                _one = [_i for _i in range(_dep)
                        if re.match(r'^[1１]\s*[、.．](?![0-9０-９])', get_text(_ps[_i]).strip())]
                if _one:
                    _fb_claim_el = _ps[_one[-1]]

    for _cidx, child in enumerate(children):
        tag = child.tag.split('}')[-1]

        if child is _fb_claim_el and (zone == 'body' or (zone == 'abstract' and current is None)):
            # 权利要求排在正文之前、又没有摘要标记：此前收集的前置段落（摘要正文、选择图说明）归入摘要
            if zone == 'body' and current is None and not _has_abs_mark and not abstract and preamble:
                abstract.extend(preamble); del preamble[:]
            abs_seen_before_claims = (zone == 'abstract') or bool(abstract)
            zone = 'claims'; pending_claim_no = None; blank_run = 0

        if tag == 'tbl':
            # f0ec：章节标题可能放在浮动单格表格（w:tbl + tblpPr）里而非段落中
            # （b2ed298edb904a73：「说 明 书 摘 要」「权 利 要 求 书」「说 明 书」都在表格里，
            #  旧版只认 w:p，整份稿被当 body，摘要 245 块、发明名称取到摘要正文）。
            # 整表文本去空白后等于章节标记时按标记切 zone，不当内容块。
            _tt = get_text(child).strip()
            _tn = _norm_head(_tt)
            if not _tn:
                continue                      # 纯空表格跳过，不带进摘要/正文
            _th = _strip_bracket_prefix(_tt) or _tn
            if _th in ('说明书',):
                zone = 'body'; continue
            if _is_claims_heading(_tt) or _th in ('权利要求书', '权利要求', '权利请求书', '权利要求の範囲'):
                abs_seen_before_claims = (zone == 'abstract') or bool(abstract)
                zone = 'claims'; pending_claim_no = None; continue
            if _th in ('摘要', '摘要书', '说明书摘要', '说明书摘要书', 'ABSTRACT', 'Abstract'):
                zone = 'abstract'; continue
            if _th in ('附图', '说明书附图'):
                zone = 'figures'; continue
            if _level1_key(_tt) in LEVEL1_TARGET:
                zone = 'body'; current = LEVEL1_TARGET[_level1_key(_tt)]; continue
            # 表格块（保留到对应 zone）
            if zone == 'figures':
                continue
            tbl_block = ('tbl', copy.deepcopy(child))
            if zone == 'claims':
                claims.append(tbl_block)
            elif zone == 'abstract':
                abstract.append(tbl_block)
            elif current is not None:
                sections[current].append(tbl_block)
            elif zone == 'body':
                preamble.append(tbl_block)
            continue

        if tag != 'p':
            continue

        p = child
        txt = get_text(p)
        ts = txt.strip()

        # 结构标记（兼容 [文件名]xxx、文件名]xxx（缺左括号）、[xxx]、纯中文、以及「权利请求书」变体）
        # 修正：AI 翻译稿常缺开头 '['（如「文件名]说明书」），且可能把「权利要求书」写作「权利请求书」
        # ⚠️ _strip_bracket_prefix 会把整个方括号段吃掉（'[摘要]' → ''），
        #    故为空时回退 _norm_head（去首尾括号），否则 [摘要]/[说明书]/[附图] 全都识别不到
        _h = _strip_bracket_prefix(ts) or _norm_head(ts)
        if _h in ('说明书',):
            zone = 'body'; continue
        if _is_claims_heading(ts) or _h in ('权利要求书', '权利要求', '权利请求书', '权利要求の範囲'):
            abs_seen_before_claims = (zone == 'abstract') or bool(abstract)
            zone = 'claims'; pending_claim_no = None; continue
        _inline = _claims_heading_inline(ts)
        if _inline and zone != 'claims':
            # 标题与正文同段：以正文内容作为权利要求区首段
            abs_seen_before_claims = (zone == 'abstract') or bool(abstract)
            zone = 'claims'; pending_claim_no = None
            claims.append(('para', [('t', _inline, None)]))
            continue
        if _h in ('摘要', '摘要书', '说明书摘要', '说明书摘要书', 'ABSTRACT', 'Abstract'):
            zone = 'abstract'; continue
        if _h in ('附图', '说明书附图'):
            zone = 'figures'; continue
        # 发明名称：兼容 [发明名称]xxx / [发明的名称：xxx] / 发明的名称：xxx / 【発明の名称】xxx
        # （此前只认 '[发明名称]' 与「发明的名称：」，带方括号的「[发明的名称：…]」整串被当正文带入标题位）
        _t = re.match(r'^[\[【]?\s*(?:中文)?(?:发明|発明)(?:的|の)?名称\s*[\]】、，,:：]?\s*(.+)$', ts)
        if _t:
            # e25f：摘要排在文首、又没有摘要标记：发明名称标记之前收集的段落归入摘要
            if zone == 'body' and current is None and preamble and not abstract and not _has_abs_mark:
                abstract.extend(preamble); del preamble[:]
            inv_title = re.sub(r'^[、，,:：\]】\s]+', '', _t.group(1)).strip('[]【】 ').strip() or inv_title
            continue
        if ts.strip('[]【】 ') in ('发明名称', '发明的名称', '発明の名称', '中文发明名称'):
            continue        # 只有标记无名称，丢弃该段

        # 一级标题
        if _level1_key(ts) in LEVEL1_TARGET:
            zone = 'body'
            current = LEVEL1_TARGET[_level1_key(ts)]
            continue

        # 权利要求序号标记：[权利要求N] / [技术方案N]
        # 全角【权利要求】常不带编号：按出现顺序续编
        # 编号可能在括号内（[权利要求1]）或括号后（【权利要求】１，Word 域结果）
        m = re.match(r'^[\[【](?:权利要求|技术方案)\s*(\d*)\s*[\]】]\s*(\d*)$', ts)
        if m:
            if zone == 'claims':
                _no = m.group(1) or m.group(2)
                claim_seq = int(fullwidth_digits_to_halfwidth(_no)) if _no else claim_seq + 1
                pending_claim_no = str(claim_seq)
            continue

        # 按 zone 分类
        if zone == 'figures':
            continue

        # 含图片段落（公式/插图）优先深拷贝——纯图片段无文本，绝不能当空段跳过
        if has_image(p):
            blank_run = 0
            block = ('copy', copy.deepcopy(p))
            if zone == 'claims':
                # 含公式图的权项段整段深拷贝，也要把「1.」统一成「1、」
                for _t in block[1].iter(qn('w:t')):
                    if (_t.text or '').strip():
                        _m1 = re.match(r'^(\s*[0-9]+)\s*[.．](?![0-9０-９])\s*', _t.text)
                        if _m1:
                            _t.text = _m1.group(1) + '、' + _t.text[_m1.end():]
                        break
                claims.append(block)
            elif zone == 'abstract':
                abstract.append(block)
            elif current is not None:
                sections[current].append(block)
            elif zone == 'body':
                if not inv_title:
                    inv_title = ts
                else:
                    preamble.append(block)
            continue

        if not ts:
            blank_run += 1
            continue

        # claims 内识别摘要边界（两种情形）：
        # (a) 连续空段之后出现正文、且无待加序号、且非数字序号开头 → 摘要
        # (b) 无空段直接衔接（摘要紧跟在最后一条权利要求之后）→ 正文以摘要惯用语开头（本发明/本申请/本公开）
        # ⚠️ 例外：若该段自带数字序号（"1、"开头），说明仍是权利要求（源文件可能用空段分隔权利要求），不切摘要
        # 独占一段的「N、」：编号并入下一段
        if zone == 'claims' and pending_claim_no is None:
            _mn = re.match(r'^([0-9０-９]+)\s*[、.．]$', ts)
            if _mn:
                pending_claim_no = fullwidth_digits_to_halfwidth(_mn.group(1))
                blank_run = 0
                continue
        # 「根据权利要求1所述的…」「如权利要求…」开头、或用 Word 自动编号（numPr）的段仍是权利要求（序号另起一段/自动编号时正文不以数字开头）
        _pPr = p.find(qn('w:pPr'))
        _auto_num = _pPr is not None and _pPr.find(qn('w:numPr')) is not None
        # 若摘要已在文首出现过，claims 结束后的重复发明名称或说明书正文开篇应切回 body（不能滞留在 claims）
        _is_claim_like = (
            pending_claim_no is not None
            or _auto_num
            or bool(re.match(r'^[0-9０-９]+\s*[、.．]', ts))
            or bool(re.match(r'^(?:根据|如|按照|依据)\s*(?:权利要求|权项)\s*[0-9０-９]', ts))
            or bool(re.match(r'^(?:其中|其特征在于|所述|并且|而且|此外|另外|或者|优选地|更优选地)[，,、\s]', ts))
        )
        if zone == 'claims' and abs_seen_before_claims and claims and not _is_claim_like:
            if inv_title and ts == inv_title:
                zone = 'body'
                blank_run = 0
                continue
            _body_open_re = re.compile(
                r'^(?:(?:本公开|本发明|本申请|本实施方式)(?:的实施方式)?(?:一般)?(?:涉及|关于)'
                r'|(?:以下|下面)[，,、\s]*(?:参照|结合|参考)附图)'
            )
            if _body_open_re.match(ts):
                zone = 'body'
            elif re.match(r'^[\[【]\s*(?:表|表格)\s*\d+\s*[\]】]$', ts):
                _nxt = ''
                for _nc in children[_cidx + 1:]:
                    if _nc.tag.split('}')[-1] == 'p':
                        _nt = get_text(_nc).strip()
                        if _nt:
                            _nxt = _nt
                            break
                if (_nxt and inv_title and _nxt == inv_title) or (_nxt and _body_open_re.match(_nxt)):
                    zone = 'body'
        # 在 body 前置区跳过重复出现的发明名称（常见于 WO 全文权利要求之后的说明书标题行）
        if zone == 'body' and current is None and inv_title and ts == inv_title and (claims or abstract):
            blank_run = 0
            continue

        if (zone == 'claims' and not _has_abs_mark and pending_claim_no is None and not re.match(r'^\d+\s*[、.．]', ts)
                and not _auto_num and not re.match(r'^(根据|如|按照|依据)\s*(权利要求|权项)\s*[0-9０-９]', ts)):
            is_abstract = (blank_run > 0) or bool(re.match(r'^(本发明|本申请|本公开|本实施方式|实施方式涉及)', ts))
            if is_abstract:
                zone = 'abstract'
        blank_run = 0

        # 构造块（此时必为纯文本段：含图段已在上方处理）
        parts = norm_parts(extract_parts(p))
        # 「选择图」标记规范化（AI 稿常写作「[选择图、图2」，缺右括号）
        # 二级标题方括号去除（AI 稿常写作「[现有技术文献]」「【专利文献】」，成品不带括号）
        if not any(k == 'br' for k, _, _ in parts):
            joined = ''.join(t for k, t, _ in parts if k == 't')
            fixed = norm_select_fig(joined)
            if fixed != joined:
                parts = [('t', fixed, None)]
            else:
                l2 = norm_level2_heading(joined)
                if l2 is not None:
                    parts = [('t', l2, None)]
        # 段落号【全角数字】转半角（【０００１】→【0001】）
        if is_para_no(ts):
            parts = [(k, fullwidth_digits_to_halfwidth(t), v) for k, t, v in parts]
        block = ('para', parts)

        if zone == 'claims':
            # 【全角数字转半角】（含空格 run 跳过）——首 run 可能为全角空格，取首个非空文本 run 判断
            if block[0] == 'para':
                parts = block[1]
                for pi, item in enumerate(parts):
                    if item[0] == 't':
                        t = item[1]
                        mm = re.match(r'^[０-９]+', t)
                        if mm:
                            parts[pi] = ('t', fullwidth_digits_to_halfwidth(mm.group(0)) + t[mm.end():], item[2])
                        break
            # 「1.一种…」「1. 一种…」与其余条的「N、」统一（「1.5mm」这类小数不动）
            if block[0] == 'para':
                parts = block[1]
                for pi, item in enumerate(parts):
                    if item[0] == 't' and item[1].strip():
                        _m1 = re.match(r'^(\s*[0-9]+)\s*[.．](?![0-9０-９])\s*', item[1])
                        if _m1:
                            parts[pi] = ('t', _m1.group(1) + '、' + item[1][_m1.end():], item[2])
                        break
            # 加权利要求序号：由 [权利要求N]/[技术方案N] 标记带入
            # 已有序号判断：首文本可能被拆成多个 run（如「1」+「、一种…」），只取首个**非空**文本判断是否以数字开头
            if block[0] == 'para' and pending_claim_no is not None:
                parts = block[1]
                first = ''
                for item in parts:
                    if item[0] == 't' and item[1]:
                        first = item[1]
                        break
                if not re.match(r'^[0-9０-９]+\s*[、.．]', first):
                    for pi, item in enumerate(parts):
                        if item[0] == 't':
                            parts[pi] = ('t', pending_claim_no + '、' + item[1], item[2])
                            break
                pending_claim_no = None
            claims.append(block)
        elif zone == 'abstract':
            abstract.append(block)
        elif current is not None:
            sections[current].append(block)
        elif zone == 'body':
            # 技术领域之前的正文：若无 [发明名称]/发明的名称 标记，首个非空段落视为纯文本发明名称；
            # 其余（关联申请/优先权声明等）收集为前置内容，填充时置于「技术领域」之前
            # 句子（以句号结尾）、超长段落、结尾带冒号的标签行（如「符号说明：」）或符号说明条目不是发明名称
            if (not inv_title and len(ts) <= 60
                    and not ts.endswith(('。', '.', '．', '：', ':'))
                    and not re.match(r'^[0-9０-９A-Za-z]+(?:[、,，.．~～\-][0-9０-９A-Za-z]+)*\s*[:：]', ts)):
                # ff0d：摘要排在文首、又没有摘要标记且发明名称无 [发明名称] 前缀：纯文本发明名称之前的段落归入摘要
                if current is None and preamble and not abstract and not _has_abs_mark:
                    abstract.extend(preamble); del preamble[:]
                inv_title = ts
            else:
                preamble.append(block)

    _split_unheaded_body(preamble, sections)

    return inv_title, sections, claims, abstract, img_map, preamble


# ============================================================
# 2. XML 段落构造
# ============================================================
def esc(s):
    return html.escape(s, quote=False)


def runs_xml_from_parts(parts):
    out = []
    for item in parts:
        kind, txt, va = item
        if kind == 'br':
            out.append('<w:r><w:br/></w:r>')
        else:
            va_xml = f'<w:vertAlign w:val="{va}"/>' if va in ('superscript', 'subscript') else ''
            out.append(f'<w:r><w:rPr>{va_xml}</w:rPr>'
                       f'<w:t xml:space="preserve">{esc(txt)}</w:t></w:r>')
    return ''.join(out)


def make_body_para(parts):
    """正文段落：专利正文样式"""
    xml = (f'<w:p {nsdecls("w")}>'
           f'<w:pPr><w:pStyle w:val="{BODY_STYLE}"/></w:pPr>'
           f'{runs_xml_from_parts(parts)}'
           f'</w:p>')
    return parse_xml(xml)


def apply_body_style(p_el):
    """把段落套 afff 正文样式（替换 pPr）"""
    old = p_el.find(qn('w:pPr'))
    new = parse_xml(f'<w:pPr {nsdecls("w")}><w:pStyle w:val="{BODY_STYLE}"/></w:pPr>')
    if old is not None:
        p_el.replace(old, new)
    else:
        p_el.insert(0, new)


def clean_text_run_rpr(p_el):
    """清含图段落里文本 run 的 rPr（继承样式 14pt），保留上下标；图片 run 不动"""
    for r in p_el.findall(qn('w:r')):
        if (r.find('.//' + qn('a:blip')) is not None
                or r.find(qn('w:drawing')) is not None
                or r.find(qn('w:pict')) is not None):
            continue
        rPr = r.find(qn('w:rPr'))
        if rPr is None:
            continue
        va = rPr.find(qn('w:vertAlign'))
        for c in list(rPr):
            rPr.remove(c)
        if va is not None:
            rPr.append(va)


# ============================================================
# 3. 图片关系重映射
# ============================================================
IMG_FAILED = []


def _raw_image_type(blob):
    if len(blob) > 44 and blob[:4] == b'\x01\x00\x00\x00' and blob[40:44] == b' EMF':
        return 'image/x-emf', 'emf'
    if blob[:4] in (b'\xd7\xcd\xc6\x9a', b'\x01\x00\x09\x00', b'\x02\x00\x09\x00'):
        return 'image/x-wmf', 'wmf'
    return None


def _add_raw_image(dst_doc, blob):
    kind = _raw_image_type(blob)
    if kind is None:
        return None
    from docx.opc.part import Part
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    pkg = dst_doc.part.package
    part = Part(pkg.next_partname('/word/media/image%d.' + kind[1]), kind[0], blob, pkg)
    return dst_doc.part.relate_to(part, RT.IMAGE)


def remap_rids(el, dst_doc, img_map, rid_map):
    """把元素里图片引用的旧 rId 替换成新 rId（按需复制图片到目标文档）"""
    def get_new(rid):
        if rid in rid_map:
            return rid_map[rid]
        blob = img_map.get(rid)
        if blob is None:
            return rid
        try:
            res = dst_doc.part.get_or_add_image(io.BytesIO(blob))
            # python-docx >= 1.0 返回 (rId, image) 元组；旧版本返回 ImagePart 对象（含 .rId）
            new_rid = res[0] if isinstance(res, tuple) else getattr(res, 'rId', None)
            if new_rid is None:
                return rid
            rid_map[rid] = new_rid
            return rid_map[rid]
        except Exception:
            # python-docx 不认 EMF/WMF（UnrecognizedImageError）：按原格式直接建图片关系
            new_rid = _add_raw_image(dst_doc, blob)
            if new_rid is None:
                IMG_FAILED.append(rid)
                return rid
            rid_map[rid] = new_rid
            return new_rid

    for blip in el.iter(qn('a:blip')):
        rid = blip.get(qn('r:embed'))
        if rid:
            blip.set(qn('r:embed'), get_new(rid))
        # 外链引用在目标文档里没有对应关系，留着会让 Word 报文件损坏
        if blip.get(qn('r:link')) and blip.get(qn('r:link')) not in img_map:
            del blip.attrib[qn('r:link')]
    for node in el.iter():
        if node.tag.split('}')[-1] == 'imagedata':
            rid = node.get(qn('r:id'))
            if rid:
                node.set(qn('r:id'), get_new(rid))


# ============================================================
# 4. 填充模板
# ============================================================
def fill_template(inv_title, sections, claims, abstract, preamble, img_map, tpl, out, no_bg=False):
    doc = Document(tpl)
    body = doc.element.body

    # 图片 rId 重映射缓存（按需复制）
    rid_map = {}

    # afff 正文：行距 23pt、首行缩进 fallback 28pt（firstLine=560，与2字符匹配）
    for st_el in doc.styles.element.findall(qn('w:style')):
        if st_el.get(qn('w:styleId')) == 'afff':
            pPr = st_el.find(qn('w:pPr'))
            if pPr is not None:
                spacing = pPr.find(qn('w:spacing'))
                if spacing is not None:
                    spacing.set(qn('w:line'), '460')       # 23pt
                    spacing.set(qn('w:lineRule'), 'exact')
                ind = pPr.find(qn('w:ind'))
                if ind is not None:
                    ind.set(qn('w:firstLine'), '560')      # 28pt

    ps = [c for c in body.iterchildren() if c.tag == qn('w:p')]

    heading_anchor = {}
    start_els = {}
    end_els = {}
    inv_el = None
    priority_el = None
    claim_start = None
    claim_end = None
    abstract_start = None
    abstract_end = None

    last_heading = None
    for p in ps:
        txt = get_text(p).strip()
        if txt in LEVEL1_TARGET and txt != '[具体实施方式]':
            last_heading = LEVEL1_TARGET[txt]
            heading_anchor[last_heading] = p
            continue
        if txt == '[具体实施方式]':
            last_heading = '具体实施方式'
            heading_anchor['具体实施方式'] = p
            continue
        if txt == '开始（删除）':
            if last_heading in LEVEL1_ORDER:
                start_els[last_heading] = p
            elif last_heading == 'claim':
                claim_start = p
            elif last_heading == 'abstract':
                abstract_start = p
            continue
        if txt == '结束（删除）':
            if last_heading in LEVEL1_ORDER:
                end_els[last_heading] = p
            elif last_heading == 'claim':
                claim_end = p
            elif last_heading == 'abstract':
                abstract_end = p
            continue
        if txt == '半导体装置' and inv_el is None:
            inv_el = p
            continue
        if txt.startswith('本申请以日本专利申请'):
            priority_el = p
            continue
        if _is_claims_heading(txt):
            last_heading = 'claim'
            continue
        if txt in ('说  明  书  摘  要', '说明书摘要'):
            last_heading = 'abstract'
            continue

    # 替换发明名称
    if inv_el is not None:
        for t_el in inv_el.findall('.//' + qn('w:t')):
            if t_el.text:
                t_el.text = inv_title
                break

    # 删除示例优先权声明
    if priority_el is not None:
        priority_el.getparent().remove(priority_el)

    # 给所有加粗标题（一级标题、大标题、发明名称）加固定 23pt 行距
    for p in ps:
        rPr = p.find(qn('w:r') + '/' + qn('w:rPr'))
        if rPr is None:
            continue
        b = rPr.find(qn('w:b'))
        if b is None or b.get(qn('w:val')) == '0':
            continue
        if not get_text(p).strip():
            continue
        pPr = p.find(qn('w:pPr'))
        if pPr is None:
            pPr = p.makeelement(qn('w:pPr'), {})
            p.insert(0, pPr)
        spacing = pPr.find(qn('w:spacing'))
        if spacing is None:
            spacing = pPr.makeelement(qn('w:spacing'), {})
            pPr.append(spacing)
        spacing.set(qn('w:line'), '460')
        spacing.set(qn('w:lineRule'), 'exact')

    # 把一个块构造成段落元素列表（para 可能拆成多段）
    def build_els(block):
        kind = block[0]
        els = []
        if kind == 'para':
            for sub in split_parts_by_br(block[1]):
                els.append(make_body_para(sub))
        elif kind == 'copy':
            el = copy.deepcopy(block[1])
            apply_body_style(el)
            clean_text_run_rpr(el)
            remap_rids(el, doc, img_map, rid_map)
            els.extend(split_copy_para_by_br(el))
        elif kind == 'tbl':
            el = copy.deepcopy(block[1])
            remap_rids(el, doc, img_map, rid_map)
            els.append(el)
        return els

    # 把一个块插入到锚点之后，返回新的 cur
    def insert_block(cur, block):
        for el in build_els(block):
            cur.addnext(el)
            cur = el
        return cur

    # 在「技术领域」标题之前插入前置内容（关联申请/优先权声明等）
    tech_el = heading_anchor.get('技术领域')
    if tech_el is not None and preamble:
        for block in preamble:
            for el in build_els(block):
                tech_el.addprevious(el)

    # 填充各章节
    for sec in LEVEL1_ORDER:
        start = start_els.get(sec)
        end = end_els.get(sec)
        items = sections.get(sec, [])
        if start is None:
            continue
        cur = start
        for block in items:
            cur = insert_block(cur, block)
        start.getparent().remove(start)
        if end is not None:
            end.getparent().remove(end)

    # 权利要求（序号由 parse_source 从 [权利要求N]/[技术方案N] 标记提取；软换行拆硬换行，应用内容修正）
    if claim_start is not None:
        cur = claim_start
        for idx, block in enumerate(claims):
            if block[0] == 'para':
                parts = block[1]
                # fallback：第一条若无序号前缀，补"1、"（兼容无 [权利要求N] 标记的源文件）
                # 已有序号判断：首 run 可能只含数字（「1」+「、…」分拆），以数字开头即视为已有序号
                if idx == 0:
                    first = ''
                    for item in parts:
                        if item[0] == 't' and item[1]:
                            first = item[1]
                            break
                    if not re.match(r'^[0-9０-９]+', first):
                        for pi, item in enumerate(parts):
                            if item[0] == 't':
                                parts[pi] = ('t', '1、' + item[1], item[2])
                                break
                # 应用权利要求内容修正（如引用基础）
                for pi, item in enumerate(parts):
                    if item[0] == 't':
                        for src, dst in CLAIM_FIXES.items():
                            if src in item[1]:
                                parts[pi] = ('t', item[1].replace(src, dst), item[2])
            cur = insert_block(cur, block)
        claim_start.getparent().remove(claim_start)
        if claim_end is not None:
            claim_end.getparent().remove(claim_end)

    # 摘要
    if abstract_start is not None:
        cur = abstract_start
        for block in abstract:
            cur = insert_block(cur, block)
        abstract_start.getparent().remove(abstract_start)
        if abstract_end is not None:
            abstract_end.getparent().remove(abstract_end)

    # 清理残留红色空 run 与段落标记
    for p in body.iter(qn('w:p')):
        for r in p.findall(qn('w:r')):
            rPr = r.find(qn('w:rPr'))
            if rPr is not None:
                color = rPr.find(qn('w:color'))
                if color is not None and color.get(qn('w:val')) == 'FF0000':
                    txt = ''.join(t.text or '' for t in r.findall(qn('w:t')))
                    if not txt.strip():
                        p.remove(r)
        pPr = p.find(qn('w:pPr'))
        if pPr is not None:
            rPr = pPr.find(qn('w:rPr'))
            if rPr is not None:
                color = rPr.find(qn('w:color'))
                if color is not None and color.get(qn('w:val')) == 'FF0000':
                    rPr.remove(color)

    # 含不可断长串（序列等）的正文段改左对齐：两端对齐会把长串前的短行字距撑开
    for p in body.iter(qn('w:p')):
        pPr = p.find(qn('w:pPr'))
        if pPr is None or pPr.find(qn('w:jc')) is not None:
            continue
        ps = pPr.find(qn('w:pStyle'))
        if ps is None or ps.get(qn('w:val')) != BODY_STYLE:
            continue
        if not LONG_TOKEN_RE.search(''.join(t.text or '' for t in p.iter(qn('w:t')))):
            continue
        jc = parse_xml(f'<w:jc {nsdecls("w")} w:val="left"/>')
        nxt = next((c for c in pPr if c.tag in {qn('w:' + n) for n in JC_AFTER}), None)
        if nxt is not None:
            nxt.addprevious(jc)
        else:
            pPr.append(jc)

    # 最后一个分节符（摘要→附图）用「下一页」，附图另起一页
    final_sect = body.find(qn('w:sectPr'))
    if final_sect is not None:
        sect_type = final_sect.find(qn('w:type'))
        if sect_type is not None:
            sect_type.set(qn('w:val'), 'nextPage')

    # 可选：去除页面底色（模板自带浅绿 D6E3BC）。no_bg=True 时删 w:background
    # 与 settings 里的 displayBackgroundShape，成品背景为无色；模板文件本身不改。
    if no_bg:
        bg = doc.element.find(qn('w:background'))
        if bg is not None:
            doc.element.remove(bg)
        settings = doc.settings.element
        dbs = settings.find(qn('w:displayBackgroundShape'))
        if dbs is not None:
            settings.remove(dbs)

    doc.save(out)
    return out


if __name__ == '__main__':
    # skill 内置模板（无需用户提供）
    SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
    BUILTIN_TPL = os.path.join(SKILL_DIR, '【模版】新申请.docx')

    # 可选开关：--no-bg 去除页面底色（模板默认浅绿），成品背景无色
    NO_BG = '--no-bg' in sys.argv
    args = [a for a in sys.argv[1:] if a != '--no-bg']

    if len(args) < 1:
        print("用法: python3 fill_template.py <源文件.docx> [模板.docx] [输出.docx] [--no-bg]")
        print("      模板可选：不传时使用 skill 内置的「【模版】新申请.docx」")
        print("      --no-bg：去除页面底色，成品背景无色（默认保留模板底色）")
        sys.exit(1)

    SRC = args[0]
    TPL = args[1] if len(args) > 1 else BUILTIN_TPL
    OUT = args[2] if len(args) > 2 else os.path.join(
        os.path.dirname(os.path.abspath(SRC)), "新申请_套模板.docx")

    # 校验源文件与模板存在
    for path, label in ((SRC, '源文件'), (TPL, '模板')):
        if not os.path.exists(path):
            print(f"[错误] {label}不存在: {path}")
            sys.exit(1)

    inv_title, sections, claims, abstract, img_map, preamble = parse_source(SRC)
    print("发明名称:", inv_title)
    print("前置内容(技术领域之前):", len(preamble), "块")
    for k, v in sections.items():
        print(f"  {k}: {len(v)} 块")
    print("权利要求:", len(claims), "块")
    print("摘要块数:", len(abstract))
    print("图片数:", len(img_map))
    if UNREF_IMAGES:
        print("[提示] 源文件包里另有 %d 张图片正文没有引用（%s），未带入成品" % (len(UNREF_IMAGES), ', '.join(UNREF_IMAGES)))
    out = fill_template(inv_title, sections, claims, abstract, preamble, img_map, TPL, OUT, no_bg=NO_BG)
    if IMG_FAILED:
        print("[警告] %d 张图片未能复制（%s），成品对应位置需人工补图" % (len(IMG_FAILED), ', '.join(sorted(set(IMG_FAILED)))))
    print("已生成:", out)

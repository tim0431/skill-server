#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
转OA意见 - 字段提取脚本
从 OA 通知书 PDF + 案件信息列表 PDF 中提取确定性字段，输出 JSON。

用法：
    python3 extract_fields.py <OA通知书.pdf> <案件信息列表.pdf> [输出.json]

输出字段（均为脚本可直接确定的确定性信息）：
  oa.申请号 / 发文日 / 申请人 / 发明名称 / 审查意见类型 / 第几次OA
  oa.对比文件: [{编号, 文件号, 公开日期}]
  oa.结论性意见: [{权利要求, 法条, 理由, 类别}]
  info.我方案号 / 对方案号 / 代理人 / 客户名称 / 日文发明名称

依赖：pip install pypdf
"""
import os
import re
import sys
import json

try:
    from pypdf import PdfReader
except ImportError:
    try:
        from PyPDF2 import PdfReader
    except ImportError:
        print("缺少依赖 pypdf，正在尝试安装……")
        import subprocess
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pypdf"])
        from pypdf import PdfReader

# Windows 控制台 UTF-8 编码兼容
if sys.platform == 'win32':
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass


def pdf_text(path):
    """提取 PDF 全文，返回整串 + 分页列表"""
    r = PdfReader(path)
    pages = [(pg.extract_text() or '') for pg in r.pages]
    return '\n'.join(pages), pages


def strip_spaces(s):
    """去掉审查意见通知书中因排版插入的空格（如 '第 22 条' -> '第22条'）"""
    return re.sub(r'\s+', '', s) if s else s


# 康熙部首（U+2F00–U+2FDF）→ 对应 CJK 字映射。
# 部分老系统生成的 PDF（如案件信息列表）会把某些汉字以康熙部首字符输出，
# 导致「我方/方案/文/日/人」等无法正则匹配。此处按部首序号还原。
_KANGXI_RADICALS = (
    "一丨丶丿乙亅二亠人儿入八冂冖冫几凵刀力勹匕匚匸十卜卩厂厶又口囗土士夂夊夕大女子宀寸小尢尸屮山巛工己巾干幺广廴廾弋弓彐彡彳心戈户手支攴文斗斤方无日曰月木欠止歹殳毋比毛氏气水火爪父爻爿片牙牛犬玄玉瓜瓦甘生用田疋疒癶白皮皿目矛矢石示禸禾穴立竹米糸缶网羊羽老而耒耳聿肉臣自至臼舌舛舟艮色艸虍虫血行衣襾見角言谷豆豕豸貝赤走足身車辛辰辵邑酉釆里金長門阜隶隹雨靑非面革韋韭音頁風飛食首香馬骨高髟鬥鬯鬲鬼魚鳥鹵鹿麥麻黃黍黑黹黽鼎鼓鼠鼻齊齒龍龜龠"
)


def normalize_kangxi(s):
    """把康熙部首字符还原为对应 CJK 汉字（如 ⽅→方、⼈→人、⽂→文）。"""
    if not s:
        return s
    out = []
    for ch in s:
        o = ord(ch)
        if 0x2F00 <= o <= 0x2FD5:
            idx = o - 0x2F00
            out.append(_KANGXI_RADICALS[idx] if idx < len(_KANGXI_RADICALS) else ch)
        else:
            out.append(ch)
    return ''.join(out)


# ---------------------------------------------------------------
# OA 通知书字段
# ---------------------------------------------------------------
# 26条4款含「清楚」与「支持」两要件，理由须从正文判，不能一律「不清楚」
# （ac2c：199834 正文为「得不到说明书的支持」，属支持要件，旧硬编码会误输出「不明瞭」）
_R264_SUP = re.compile(r'得不到说明书的?支持|得不到支持|未以说明书为依据|没有以说明书为依据|无法得到说明书的?支持|得不到说明书支持|得不到说明书的有效支持|不支持')
_R264_CLA = re.compile(r'不清楚|不明确|保护范围.{0,8}不清|含义.{0,8}不确定')


def _claim_nums(text):
    """把「1-3、6、8」「1至9」这类权项串展开成号集合；无法解析返回空集。"""
    out = set()
    for a, b in re.findall(r'(\d+)\s*(?:[-～~至到]\s*(\d+))?', text or ''):
        a = int(a)
        b = int(b) if b else a
        out.update(range(a, b + 1) if 0 <= b - a < 500 else (a, b))
    return out


# 句中「权利要求N…」的号串（含区间/顿号/和及或），用于判断该句在评述哪些权项
_R_CLAIM_REF = re.compile(r'权利要求\s*([\d\-～~至到,，、和及或\s]*)')
# 其他法条的评述句不参与 26条4款 的理由判定，避免跨法条串味
_R_OTHER_LAW = re.compile(r'22条|26条第3款|实施细则|2条第2款|33条')


def _reason_26_4(claims_str, full):
    """按本组权项号在正文找 26条4款 的评述，判「支持」还是「清楚」要件。

    26条4款含两个要件，旧版一律硬编码「不清楚」→ 日文「不明瞭」，
    支持要件的案子（ac2c/199834「得不到说明书的支持」）会被写错。
    判定顺序：①法条句自身 ②法条句前后窗口内明确评述本组权项的句子
    ③窗口内未点名权项的通用句。全都无信号时沿用旧默认「不清楚」，不借用别组理由。
    """
    nums = _claim_nums(claims_str)
    sentences = [x for x in re.split(r'[。；;]|\n', full or '') if x]
    anchors = [k for k, x in enumerate(sentences) if '26条第4款' in x]
    for k in anchors:
        # 理由常写在法条句之前（「…得不到说明书的支持。因此，权利要求1不符合…」）
        window = sentences[max(0, k - 4):k + 2]
        specific, generic = [], []
        for x in window:
            if _R_OTHER_LAW.search(x):
                continue
            ref = set()
            for g in _R_CLAIM_REF.findall(x):
                ref |= _claim_nums(g)
            if ref & nums:
                specific.append(x)
            elif not ref:
                generic.append(x)
        for bucket in (specific, generic):
            blob = ''.join(bucket)
            if _R264_SUP.search(blob):
                return '不支持'
            if _R264_CLA.search(blob):
                return '不清楚'
    return '不清楚'


def extract_oa(oa_path):
    full, pages = pdf_text(oa_path)
    oa = {}
    joined = strip_spaces(full)  # 去空格便于正则

    # 申请号（通知书头：申请号：202210960573.3）
    # 5a7d：校验位可能是 X（202311570235.X），也可能不带点（202311570235X）
    m = re.search(r'申请号[：:](\d{8,}(?:[.．][0-9Xx]|[Xx])?)', joined)
    oa['申请号'] = m.group(1).replace('．', '.').upper() if m else ''

    # 发文日
    m = re.search(r'发文日[：:](\d{4})年(\d{1,2})月(\d{1,2})日', joined)
    if m:
        oa['发文日'] = f"{m.group(1)}年{int(m.group(2)):02d}月{int(m.group(3)):02d}日"
    else:
        oa['发文日'] = ''

    # 申请人
    m = re.search(r'申请人[：:]([^发]+?)发明创造名称', joined)
    oa['申请人'] = m.group(1).strip() if m else ''

    # 发明名称
    m = re.search(r'发明创造名称[：:](.+?)(?:第一次|第二次|第三次|第四次|第[一二三四]次|审查意见|$)', joined)
    oa['发明名称'] = m.group(1).strip() if m else ''

    # 审查意见类型 + 第几次
    oa['审查意见类型'] = ''
    oa['oa_order'] = 0
    # 取通知书自己的标题：「针对第一次审查意见通知书提交了意见陈述书」这类回顾性提法不算
    _cn = '一二三四五六'
    _hits = []
    for m in re.finditer(r'第([一二三四五六])次审查意见通知书', joined):
        _pre = joined[max(0, m.start() - 8):m.start()]
        _retro = bool(re.search(r'(针对|对于|对|根据|答复|回复|就|与)$', _pre))
        _hits.append((_retro, m.start(), m.group(1)))
    if _hits:
        _hits.sort()
        n = _cn.index(_hits[0][2]) + 1
        oa['审查意见类型'] = '第%s次审查意见通知书' % _hits[0][2]
        oa['oa_order'] = n
    else:
        m = re.search(r'第([一二三四五六])次', joined)
        if m:
            oa['审查意见类型'] = '第%s次审查意见通知书' % m.group(1)
            oa['oa_order'] = _cn.index(m.group(1)) + 1

    # 对比文件（本通知书引用下列对比文件 段）
    oa['对比文件'] = []
    # 编号 文件号 公开日期
    for m in re.finditer(
            r'(\d{1,2})\s*((?:JP|CN|US|EP|WO|KR|DE|GB|FR|TW|PCT)[A-Z0-9]{3,})\s*(\d{4}-\d{2}-\d{2}|\d{4}\.\d{2}\.\d{2})',
            joined):
        num = m.group(1)
        doc_no = m.group(2)
        date = m.group(3)
        # 仅取编号 1..n 的正序对比文件（避免检索报告里重复命中）
        if doc_no not in [d['文件号'] for d in oa['对比文件']]:
            oa['对比文件'].append({'编号': num, '文件号': doc_no, '公开日期': date})

    # 结论性意见：只取「6.审查的结论性意见」段（避免与正文逐项分析重复）
    oa['结论性意见'] = []
    seg = ''
    # 6090：序号后可能是半角「.」或全角「．」
    mseg = re.search(r'6[.．]?审查的结论性意见(.+?)7[.．]?基于上述结论性意见', joined)
    if mseg:
        seg = mseg.group(1)
    else:
        seg = joined  # 兜底：整篇
    # 创造性/新颖性/实用性（第22条第2/3/4款）
    for m in re.finditer(
            r'权利要求\s*([\d\-～,，、]+)\s*不具备专利法第\s*(\d+)\s*条第\s*(\d+)\s*款规定的\s*(创造性|新颖性|实用性)',
            seg):
        oa['结论性意见'].append({
            '权利要求': m.group(1),
            '法条': f"专利法第{m.group(2)}条第{m.group(3)}款",
            '理由': m.group(4),
            '类别': '22条',
        })
    # 专利法第26条第4款（清楚/支持两要件，理由从正文判）
    for m in re.finditer(
            r'权利要求\s*([\d\-～,，、]+)\s*不符合专利法第\s*(\d+)\s*条第\s*(\d+)\s*款的规定',
            seg):
        if m.group(2) == '26' and m.group(3) == '4':
            oa['结论性意见'].append({
                '权利要求': m.group(1),
                '法条': f"专利法第{m.group(2)}条第{m.group(3)}款",
                '理由': _reason_26_4(m.group(1), joined),
                '类别': '26条4款',
            })
    # 实施细则（如第22条 多重引用）
    for m in re.finditer(
            r'权利要求\s*([\d\-～,，、]+)\s*不符合专利法实施细则第\s*(\d+)\s*条的规定',
            seg):
        oa['结论性意见'].append({
            '权利要求': m.group(1),
            '法条': f"专利法实施细则第{m.group(2)}条",
            '理由': '多重引用',
            '类别': '细则',
        })

    # 6090：同一法条、同一理由、权利要求集合相同（「1-3、6、8」与「1、2、3、6、8」）只留一条
    def _claim_set(x):
        out = set()
        for a, b in re.findall(r'(\d+)\s*(?:[-～~至到]\s*(\d+))?', x or ''):
            a = int(a); b = int(b) if b else a
            out.update(range(a, b + 1) if 0 <= b - a < 500 else (a, b))
        return frozenset(out)
    _seen = set(); _uniq = []
    for it in oa['结论性意见']:
        k = (it['法条'], it['理由'], _claim_set(it['权利要求']))
        if k not in _seen:
            _seen.add(k); _uniq.append(it)
    # 950c：同一法条+同一理由下，正文分项小标题（如权1、权2-3）若为总述（如权1-3）的真子集，去掉重复子集行
    _by_lr = {}
    for it in _uniq:
        cs = _claim_set(it['权利要求'])
        if cs:
            _by_lr.setdefault((it['法条'], it['理由']), []).append(cs)
    _filtered = []
    for it in _uniq:
        cs = _claim_set(it['权利要求'])
        others = _by_lr.get((it['法条'], it['理由']), [])
        if cs and any(cs < o for o in others):
            continue
        _filtered.append(it)
    oa['结论性意见'] = _filtered

    # 审查员（中文姓名 2-3 字）
    m = re.search(r'审查员[：:]([\u4e00-\u9fa5]{2,4}?)(?=联系电话|电话|审查部门|[^\u4e00-\u9fa5]|$)', joined)
    oa['审查员'] = m.group(1) if m else ''

    return oa


# ---------------------------------------------------------------
# 案件信息列表字段
# ---------------------------------------------------------------
def docx_text(path):
    """docx 案件信息：段落 + 表格（同一行合并单元格去重，用制表符分隔）。"""
    from docx import Document
    d = Document(path)
    lines = [p.text for p in d.paragraphs]
    for t in d.tables:
        for r in t.rows:
            cells = []
            for c in r.cells:
                if not cells or c.text != cells[-1]:
                    cells.append(c.text)
            lines.append('\t'.join(cells))
    return '\n'.join(lines)


def extract_info(info_path):
    if str(info_path).lower().endswith('.docx'):
        full = docx_text(info_path)
    else:
        full, pages = pdf_text(info_path)
    joined = normalize_kangxi(full)  # 还原康熙部首乱码
    info = {}

    def field(*labels):
        # 只匹配同一行（不跨行）；[ \t]* 不吞换行，避免字段为空时误取下一行
        # 多个标签依次尝试：中文案件信息列表 / 日文 docx（弊社整理番号、貴社整理番号…）
        for label in labels:
            m = re.search(re.escape(label) + r'[ \t]*[：:][ \t]*([^\n]*)', joined)
            if m and m.group(1).strip():
                return m.group(1).strip()
        return ''

    info['我方案号'] = field('我方案号', '弊社整理番号', '当所整理番号')
    info['对方案号'] = field('对方案号', '貴社整理番号', '贵方案号')
    # 代理人姓名后同一行常紧跟「完成日:…」，只取姓名部分（非空白/冒号）
    m = re.search(r'代理人[：:][ \t]*([^\s\n:：]+)', joined) or \
        re.search(r'(?m)^[ \t\u3000]*弁理士[ \t\u3000]+([^\s\n:：]+)', joined)
    info['代理人'] = m.group(1) if m else ''

    # 客户名称可能跨两行（如 "… CORPORATION\nIntellectual Property Dept."），合并到行尾
    # 080a：下一行是「街区地址:」「电话:」这类标签行时不并入
    m = re.search(r'客户名称[：:][ \t]*([^\n]+(?:\n(?![ \t\u3000]*(?:[\u4e00-\u9fa5]{2,6}|TEL|FAX|Tel|Fax|E-?mail)[ \t]*[：:])[^\n]+)?)', joined)
    info['客户名称'] = re.sub(r'\s*\n\s*', ' ', m.group(1)).strip() if m else ''

    info['日文发明名称'] = field('日文发明名称')
    info['中文发明名称'] = field('中文发明名称')
    info['英文发明名称'] = field('英文发明名称')

    return info


if __name__ == '__main__':
    if len(sys.argv) < 3:
        print("用法: python3 extract_fields.py <OA通知书.pdf> <案件信息列表.pdf|.docx> [输出.json]")
        sys.exit(1)

    OA_PATH = sys.argv[1]
    INFO_PATH = sys.argv[2]
    OUT = sys.argv[3] if len(sys.argv) > 3 else os.path.join(
        os.path.dirname(os.path.abspath(OA_PATH)), "_oa_fields.json")

    oa = extract_oa(OA_PATH)
    # 案件信息列表可选：传 - 或文件不存在时 info 留空，案号等由调用方另行提供
    info = extract_info(INFO_PATH) if INFO_PATH not in ('', '-') and os.path.exists(INFO_PATH) else {}
    result = {'oa': oa, 'info': info}

    print(json.dumps(result, ensure_ascii=False, indent=2))
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"\n[已保存] {OUT}")

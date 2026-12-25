#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""skillflow_parse.py — 服务端任务解析组件（TXT/MD/DOCX/文本型 PDF）

固定以 ``/usr/bin/python3 -B`` 运行：只依赖标准库；PDF 可选依赖 PyMuPDF(fitz)，
DOCX 不依赖 python-docx（用 zipfile + ElementTree 只读 word/document.xml）。

职责边界：
  - 只读 work/in/ 下的输入，只写 work/out/ 下的结果，绝不修改原文件；
  - 拒绝绝对路径、``..``、反斜杠、NUL、符号链接与解析后越界；
  - 不做 OCR：扫描页/空文本页 fail closed（needs_ocr=true），明确标注 OCR 未实现；
  - 不执行宏、不解析外部实体（拒绝 DOCTYPE/ENTITY）、不解压不可信的超大条目；
  - sections/claims 为标题行启发式识别，不宣称语义正确。

用法：
  /usr/bin/python3 -B skillflow_parse.py --work /abs/work --file in/name --out out/parsed-name.json

退出码：0 成功；1 解析失败（ok=false，结果仍写入 out/）；2 参数/路径/完整性错误（不写结果）。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import stat
import sys
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

try:  # PyMuPDF 为可选依赖，venv 中可能缺失
    import fitz
except Exception:  # noqa: BLE001 - 任何导入失败都按不可用处理
    fitz = None

# ---------------------------------------------------------------------------
# 限制常量
# ---------------------------------------------------------------------------
MAX_INPUT_BYTES = 20 * 1024 * 1024          # 20 MiB
MAX_PDF_PAGES = 200                         # PDF 页数上限
MAX_DOCX_UNCOMPRESSED = 50 * 1024 * 1024    # DOCX 解压总量上限
MAX_DOCX_ENTRIES = 2000                     # DOCX 条目数上限
MAX_DOCX_RATIO = 200                        # 单条目压缩比上限
_DOCX_RATIO_MIN_SIZE = 64 * 1024            # 小条目不做压缩比判定，避免误报

_EXIT_OK, _EXIT_PARSE_FAIL, _EXIT_INPUT = 0, 1, 2

_EXT_FORMAT = {
    '.txt': 'txt', '.md': 'md', '.markdown': 'md',
    '.docx': 'docx', '.pdf': 'pdf',
}

_UNSAFE_XML_RE = re.compile(rb'<!\s*(?:DOCTYPE|ENTITY)', re.IGNORECASE)

W_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
W = '{%s}' % W_NS


class ParseInputError(ValueError):
    """路径/参数/完整性错误：不产生结果，CLI 退出 2。"""


class ParseFailure(Exception):
    """解析业务失败：结果 ok=false，CLI 退出 1。可携带 partial 结果。"""

    def __init__(self, code, message, partial=None):
        super().__init__(message)
        self.code = code
        self.partial = partial or {}


# ---------------------------------------------------------------------------
# 路径与文件系统校验
# ---------------------------------------------------------------------------
def _work_root(work):
    p = Path(work)
    if not p.is_absolute():
        raise ParseInputError('--work 必须是绝对路径: %s' % work)
    try:
        root = p.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ParseInputError('--work 不可解析: %s (%s)' % (work, exc))
    if not root.is_dir():
        raise ParseInputError('--work 不是目录: %s' % root)
    return root


def _split_relative(relative, expect_root):
    """严格拆分相对路径：只接受 expect_root/... 形式。"""
    if not isinstance(relative, str):
        raise ParseInputError('relative 必须是字符串')
    if not relative:
        raise ParseInputError('relative 不能为空')
    if '\x00' in relative:
        raise ParseInputError('relative 含 NUL 字节')
    if '\\' in relative:
        raise ParseInputError('relative 含反斜杠（只接受 / 分隔）: %r' % relative)
    if relative.startswith('/') or re.match(r'^[A-Za-z]:', relative):
        raise ParseInputError('relative 不能是绝对路径: %r' % relative)
    parts = relative.split('/')
    for part in parts:
        if part in ('', '.', '..'):
            raise ParseInputError('relative 含非法路径段 %r: %r' % (part, relative))
    if parts[0] != expect_root:
        raise ParseInputError('relative 必须以 %s/ 开头: %r' % (expect_root, relative))
    if len(parts) < 2:
        raise ParseInputError('relative 缺少文件名: %r' % relative)
    return parts


def _lstat(path, label='路径'):
    try:
        return os.lstat(str(path))
    except FileNotFoundError:
        raise ParseInputError('%s 不存在: %s' % (label, path))
    except OSError as exc:
        raise ParseInputError('%s 无法访问: %s (%s)' % (label, path, exc))


def _require_dir(path, label):
    st = _lstat(path, label)
    if stat.S_ISLNK(st.st_mode):
        raise ParseInputError('%s 不能是符号链接: %s' % (label, path))
    if not stat.S_ISDIR(st.st_mode):
        raise ParseInputError('%s 不是目录: %s' % (label, path))


def _is_within(path, parent):
    try:
        Path(path).relative_to(parent)
        return True
    except ValueError:
        return False


def _resolve_input(root, parts):
    """逐段 lstat 拒绝符号链接，并确保 realpath 仍在 work/in 内。"""
    in_dir = root / parts[0]
    _require_dir(in_dir, '输入根目录')
    cur = root
    st = None
    for part in parts:
        cur = cur / part
        st = _lstat(cur, '输入路径')
        if stat.S_ISLNK(st.st_mode):
            raise ParseInputError('拒绝符号链接: %s' % cur)
    if st is None or not stat.S_ISREG(st.st_mode):
        raise ParseInputError('输入不是普通文件: %s' % cur)
    real = cur.resolve()
    if not _is_within(real, in_dir.resolve()):
        raise ParseInputError('输入解析后越出 in/: %s' % real)
    return cur


def _resolve_output(root, out_relative, input_path=None):
    """输出只允许 out/ 下，逐段拒绝符号链接，禁止覆盖输入。"""
    parts = _split_relative(out_relative, 'out')
    out_dir = root / parts[0]
    _require_dir(out_dir, '输出根目录')
    cur = root
    for part in parts[:-1]:
        cur = cur / part
        st = _lstat(cur, '输出目录')
        if stat.S_ISLNK(st.st_mode):
            raise ParseInputError('输出目录不能是符号链接: %s' % cur)
        if not stat.S_ISDIR(st.st_mode):
            raise ParseInputError('输出路径段不是目录: %s' % cur)
    final = cur / parts[-1]
    if os.path.lexists(str(final)):
        st = os.lstat(str(final))
        if stat.S_ISLNK(st.st_mode):
            raise ParseInputError('拒绝写入符号链接: %s' % final)
        if not stat.S_ISREG(st.st_mode):
            raise ParseInputError('输出目标不是普通文件: %s' % final)
    if input_path is not None:
        if os.path.realpath(str(final)) == os.path.realpath(str(input_path)):
            raise ParseInputError('输出路径与输入相同，拒绝覆盖: %s' % final)
    return final


# ---------------------------------------------------------------------------
# 读取与哈希
# ---------------------------------------------------------------------------
def _sha256_file(path):
    h = hashlib.sha256()
    with open(str(path), 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _read_source(path):
    """只读打开，限制大小，读取前后 hash 必须一致。"""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise ParseInputError('无法打开输入 %s (%s)' % (path, exc))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ParseInputError('输入不是普通文件: %s' % path)
        if st.st_size > MAX_INPUT_BYTES:
            raise ParseInputError('输入 %d 字节超过 20 MiB 上限: %s' % (st.st_size, path))
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_INPUT_BYTES:
                raise ParseInputError('输入读取超过 20 MiB 上限: %s' % path)
            chunks.append(chunk)
    finally:
        os.close(fd)
    data = b''.join(chunks)
    digest = hashlib.sha256(data).hexdigest()
    if _sha256_file(path) != digest:
        raise ParseInputError('源文件在读取期间发生变化（hash 不一致），拒绝解析: %s' % path)
    return data, digest


def _write_json(path, result):
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(str(path), flags, 0o644)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())


# ---------------------------------------------------------------------------
# 编码
# ---------------------------------------------------------------------------
def _decode_text(data):
    """严格解码，返回 (text, encoding, warnings)。解码失败绝不忽略。"""
    warnings = []
    if data.startswith(b'\xff\xfe\x00\x00') or data.startswith(b'\x00\x00\xfe\xff'):
        raise ParseFailure('unsupported_encoding', '不支持 UTF-32 文本，请转换为 UTF-8/UTF-16')
    if data.startswith(b'\xef\xbb\xbf'):
        enc, payload = 'utf-8-sig', data[3:]
        warnings.append('检测到 UTF-8 BOM，已剥离并记录 encoding=utf-8-sig')
    elif data.startswith(b'\xff\xfe'):
        enc, payload = 'utf-16-le', data[2:]
        warnings.append('检测到 UTF-16LE BOM，encoding=utf-16-le')
    elif data.startswith(b'\xfe\xff'):
        enc, payload = 'utf-16-be', data[2:]
        warnings.append('检测到 UTF-16BE BOM，encoding=utf-16-be')
    else:
        enc, payload = None, data
        if len(data) >= 4:
            even_nul = data[0::2].count(0)
            odd_nul = data[1::2].count(0)
            half = max(1, len(data) // 2)
            if odd_nul > half * 0.6 and even_nul < half * 0.1:
                enc, payload = 'utf-16-le', data
                warnings.append('按无 BOM UTF-16LE 解码（高字节大量为 0），encoding=utf-16-le')
            elif even_nul > half * 0.6 and odd_nul < half * 0.1:
                enc, payload = 'utf-16-be', data
                warnings.append('按无 BOM UTF-16BE 解码（低字节大量为 0），encoding=utf-16-be')
        if enc is None:
            enc = 'utf-8'
    try:
        text = payload.decode(enc)
    except UnicodeDecodeError as exc:
        raise ParseFailure(
            'decode_error',
            '按 %s 解码失败（字节偏移 %d）：不忽略解码错误，请确认文件编码' % (enc, exc.start),
        )
    return text, enc, warnings


# ---------------------------------------------------------------------------
# 通用结果结构
# ---------------------------------------------------------------------------
def _pdf_running_lines(page_texts):
    """页眉页脚：≥3 页且 ≥60% 有文本页的首尾 5 行内反复出现的行（数字归一后比较）；【…】标记行不算。"""
    pages = [[(i, l) for i, l in enumerate(t.splitlines(), 1) if l.strip()] for t in page_texts]
    textp = [p for p in pages if p]
    if len(textp) < 3:
        return set()
    key = lambda s: re.sub(r'[0-9０-９]+', '#', re.sub(r'\s+', '', s))
    cnt = {}
    for p in textp:
        for k in {key(l) for _, l in p[:5] + p[-5:]}:
            cnt[k] = cnt.get(k, 0) + 1
    need = max(3, -(-len(textp) * 6 // 10))
    hot = {k for k, v in cnt.items() if v >= need and not k.startswith('【') and len(k) <= 40}
    return {(pno, i) for pno, p in enumerate(pages, 1) for i, l in p[:5] + p[-5:] if key(l) in hot}


def _seg(index, locator, text):
    return {'id': 's%04d' % index, 'locator': locator, 'text': text}


def _limits(input_bytes=None, pdf_pages=None, docx_entries=None,
            docx_uncompressed_bytes=None, docx_entry_ratio=None):
    return {
        'input_bytes': {'limit': MAX_INPUT_BYTES, 'value': input_bytes},
        'pdf_pages': {'limit': MAX_PDF_PAGES, 'value': pdf_pages},
        'docx_entries': {'limit': MAX_DOCX_ENTRIES, 'value': docx_entries},
        'docx_uncompressed_bytes': {'limit': MAX_DOCX_UNCOMPRESSED,
                                    'value': docx_uncompressed_bytes},
        'docx_entry_ratio': {'limit': MAX_DOCX_RATIO, 'value': docx_entry_ratio},
        'segments': {'limit': None, 'value': None},
        'ocr_implemented': False,
    }


def _empty_result(relative, sha, fmt, input_bytes):
    return {
        'ok': False,
        'error': None,
        'source_sha256': sha,
        'source_file': relative,
        'format': fmt,
        'encoding': None,
        'segments': [],
        'text': '',
        'warnings': [],
        'needs_ocr': False,
        'extraction_limits': _limits(input_bytes=input_bytes),
        'sections': [],
        'claims': [],
        'conversions': [],
    }


# ---------------------------------------------------------------------------
# TXT / MD
# ---------------------------------------------------------------------------
def _parse_text(data):
    text, enc, warnings = _decode_text(data)
    if '\x00' in text:
        raise ParseFailure('nul_in_text', '文本内容含 NUL 字节，拒绝按文本解析')
    segments = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.strip():
            segments.append(_seg(len(segments) + 1, 'L%d' % lineno, line))
    if not text.strip():
        warnings.append('文本为空，未提取到任何文本行')
    return {
        'encoding': enc,
        'segments': segments,
        'text': text,
        'warnings': warnings,
        'conversions': [],
        'needs_ocr': False,
        'extraction_limits': _limits(input_bytes=len(data)),
    }


# ---------------------------------------------------------------------------
# PDF（可选 fitz）
# ---------------------------------------------------------------------------
def _parse_pdf(data):
    if fitz is None:
        raise ParseFailure(
            'pdf_backend_missing',
            '未安装 PyMuPDF(fitz)，无法解析 PDF；OCR 未实现，需在运行环境提供 fitz',
            {'needs_ocr': True, 'warnings': ['PDF 解析后端缺失，无法判断是否为扫描件']},
        )
    if b'%PDF-' not in data[:1024]:
        raise ParseFailure('format_mismatch', 'PDF 缺少 %PDF- 文件头')
    try:
        doc = fitz.open(stream=data, filetype='pdf')
    except Exception as exc:  # noqa: BLE001 - fitz 抛出的类型不稳定
        raise ParseFailure('pdf_invalid', 'PDF 打开失败: %s' % exc)
    try:
        if doc.needs_pass:
            raise ParseFailure('pdf_encrypted', 'PDF 已加密，拒绝解析')
        pages = doc.page_count
        if pages <= 0:
            raise ParseFailure('pdf_empty', 'PDF 没有页面')
        if pages > MAX_PDF_PAGES:
            raise ParseFailure('pdf_page_limit',
                               'PDF 页数 %d 超过上限 %d' % (pages, MAX_PDF_PAGES))
        page_texts = []
        for idx in range(pages):
            try:
                page_texts.append(doc.load_page(idx).get_text('text') or '')
            except Exception as exc:  # noqa: BLE001
                raise ParseFailure('pdf_page_extract_failed',
                                   '第 %d 页文本提取失败: %s' % (idx + 1, exc))
    finally:
        doc.close()

    empty_pages = [i + 1 for i, t in enumerate(page_texts) if not t.strip()]
    running = _pdf_running_lines(page_texts)
    segments = []
    for pno, page_text in enumerate(page_texts, 1):
        if pno in empty_pages:
            continue
        for lno, line in enumerate(page_text.splitlines(), 1):
            if line.strip() and (pno, lno) not in running:
                segments.append(_seg(len(segments) + 1, 'p%d:L%d' % (pno, lno), line))

    warnings = ['PDF 文本按页提取，locator 形如 p{页}:L{行}']
    if running:
        warnings.append('已去除 %d 行页眉页脚（各页首尾重复出现的行）' % len(running))
    limits = _limits(input_bytes=len(data), pdf_pages=pages)
    payload = {
        'encoding': 'pdf-text',
        'segments': segments,
        'warnings': warnings,
        'conversions': [],
        'needs_ocr': bool(empty_pages),
        'extraction_limits': limits,
    }
    if empty_pages:
        if len(empty_pages) == pages:
            warnings.append('全部 %d 页无可提取文本，疑似扫描件；OCR 未实现，fail closed' % pages)
            raise ParseFailure(
                'needs_ocr',
                'PDF 全部 %d 页无可提取文本（疑似扫描件）；OCR 未实现，fail closed' % pages,
                payload,
            )
        warnings.append('第 %s 页无可提取文本，与文本页混合；OCR 未实现，保守阻断'
                        % '、'.join(str(p) for p in empty_pages[:20]))
        raise ParseFailure(
            'mixed_empty_text_pages',
            'PDF 存在无可提取文本页（第 %s 页），与文本页混合；OCR 未实现，保守阻断'
            % '、'.join(str(p) for p in empty_pages[:20]),
            payload,
        )
    return payload


# ---------------------------------------------------------------------------
# DOCX（zipfile + ElementTree）
# ---------------------------------------------------------------------------
def _check_docx_zip(zf):
    infos = zf.infolist()
    if len(infos) > MAX_DOCX_ENTRIES:
        raise ParseFailure('docx_entry_limit',
                           'DOCX 条目数 %d 超过上限 %d' % (len(infos), MAX_DOCX_ENTRIES))
    total = 0
    max_ratio = 0.0
    for info in infos:
        if info.flag_bits & 0x1:
            raise ParseFailure('docx_encrypted', 'DOCX 含加密条目，拒绝解析: %s' % info.filename)
        total += info.file_size
        if total > MAX_DOCX_UNCOMPRESSED:
            raise ParseFailure('docx_uncompressed_limit',
                               'DOCX 解压总量超过 %d 字节上限' % MAX_DOCX_UNCOMPRESSED)
        if info.compress_size > 0 and info.file_size > 0:
            ratio = info.file_size / info.compress_size
            if ratio > max_ratio:
                max_ratio = ratio
            if (info.file_size >= _DOCX_RATIO_MIN_SIZE and ratio > MAX_DOCX_RATIO
                    and not info.filename.startswith('word/media/')):
                raise ParseFailure(
                    'docx_zip_bomb',
                    'DOCX 条目 %s 压缩比 %.0f 超过上限 %d（疑似炸包）'
                    % (info.filename, ratio, MAX_DOCX_RATIO),
                )
    return len(infos), total, max_ratio


def _check_xml_safe(xml_bytes, name):
    if b'\x00' in xml_bytes:
        raise ParseFailure('docx_xml_encoding_unsupported', 'DOCX XML NUL/UTF-16 encoding rejected before entity scanning')
    if _UNSAFE_XML_RE.search(xml_bytes):
        raise ParseFailure(
            'xml_unsafe',
            '%s 含 DOCTYPE/ENTITY 声明，拒绝解析（防外部实体与实体膨胀）' % name,
        )


def _iter_runs(node):
    """按文档顺序产出 w:r，跳过删除修订 w:del，不跨段落/表格。"""
    for child in node:
        tag = child.tag
        if tag == W + 'del':
            continue
        if tag == W + 'r':
            yield child
        elif tag in (W + 'p', W + 'tbl'):
            continue
        else:
            for run in _iter_runs(child):
                yield run


def _run_vert(run):
    rpr = run.find(W + 'rPr')
    if rpr is None:
        return None
    va = rpr.find(W + 'vertAlign')
    if va is None:
        return None
    return va.get(W + 'val')


def _run_text(run):
    """run 内文本；软换行 w:br / w:cr 记为换行，否则「comprising:」与下一行正文会粘连。"""
    out = []
    for el in run.iter():
        if el.tag == W + 't':
            out.append(el.text or '')
        elif el.tag in (W + 'br', W + 'cr'):
            out.append('\n')
    return ''.join(out)


def _para_text(paragraph, locator, conversions):
    """段落文本；上下标转换为 ^{x} / _{x} 并记录转换。"""
    out, buf, mode = [], [], None

    def flush():
        if not buf:
            return
        text = ''.join(buf)
        if mode == 'superscript':
            out.append('^{' + text + '}')
            conversions.append({'locator': locator, 'kind': 'superscript', 'text': text})
        elif mode == 'subscript':
            out.append('_{' + text + '}')
            conversions.append({'locator': locator, 'kind': 'subscript', 'text': text})
        else:
            out.append(text)
        del buf[:]

    for run in _iter_runs(paragraph):
        text = _run_text(run)
        if not text:
            continue
        vert = _run_vert(run)
        cur = vert if vert in ('superscript', 'subscript') else None
        if cur != mode:
            flush()
            mode = cur
        buf.append(text)
    flush()
    return ''.join(out)


def _has_graphic(node):
    for tag in (W + 'drawing', W + 'pict', W + 'object'):
        for _ in node.iter(tag):
            return True
    return False


def _walk_table(table, table_index, add_segment, conversions, image_locs, warnings):
    for row_index, row in enumerate(table.findall(W + 'tr'), 1):
        for cell_index, cell in enumerate(row.findall(W + 'tc'), 1):
            locator = 't%d:r%d:c%d' % (table_index, row_index, cell_index)
            if cell.findall(W + 'tbl'):
                warnings.append('嵌套表格未展开（仅提取外层单元格文本）: %s' % locator)
            if _has_graphic(cell):
                image_locs.append(locator)
            parts = []
            for paragraph in cell.findall(W + 'p'):
                text = _para_text(paragraph, locator, conversions)
                if text.strip():
                    parts.append(text)
            add_segment(locator, '\n'.join(parts))


def _walk_body(body, warnings):
    segments, conversions, image_locs = [], [], []
    para_index = 0
    table_index = 0

    def add(locator, text):
        if text.strip():
            segments.append(_seg(len(segments) + 1, locator, text))

    for child in body:
        if child.tag == W + 'p':
            para_index += 1
            locator = 'p%d' % para_index
            text = _para_text(child, locator, conversions)
            if _has_graphic(child):
                image_locs.append(locator)
            add(locator, text)
        elif child.tag == W + 'tbl':
            table_index += 1
            _walk_table(child, table_index, add, conversions, image_locs, warnings)
    return segments, conversions, image_locs


def _parse_docx(data):
    if not data.startswith(b'PK\x03\x04'):
        raise ParseFailure('format_mismatch', 'DOCX 缺少 ZIP 魔数（PK\\x03\\x04）')
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ParseFailure('docx_invalid_zip', 'DOCX ZIP 结构无效: %s' % exc)

    warnings = []
    with zf:
        entries, total, max_ratio = _check_docx_zip(zf)
        names = set(zf.namelist())
        if 'word/vbaProject.bin' in names:
            warnings.append('检测到 VBA 宏部件 word/vbaProject.bin；组件不执行任何宏')
        if 'word/document.xml' not in names:
            raise ParseFailure('docx_missing_document', 'DOCX 缺少 word/document.xml')
        try:
            xml_bytes = zf.read('word/document.xml')
        except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
            raise ParseFailure('docx_read_failed', '读取 word/document.xml 失败: %s' % exc)

    _check_xml_safe(xml_bytes, 'word/document.xml')
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ParseFailure('docx_xml_invalid', 'word/document.xml 解析失败: %s' % exc)
    body = root.find(W + 'body')
    if body is None:
        raise ParseFailure('docx_missing_body', 'word/document.xml 缺少 w:body')

    segments, conversions, image_locs = _walk_body(body, warnings)
    if image_locs:
        shown = '、'.join(image_locs[:5]) + ('…' if len(image_locs) > 5 else '')
        warnings.append('DOCX 含 %d 处嵌入图片/对象（%s）；未做图像文本提取（OCR 未实现）'
                        % (len(image_locs), shown))
    warnings.append('DOCX 无稳定页码：locator 为正文顺序（p 段落 / t 表格单元格），不是页码')

    payload = {
        'encoding': 'xml',
        'segments': segments,
        'warnings': warnings,
        'conversions': conversions,
        'needs_ocr': False,
        'extraction_limits': _limits(
            input_bytes=len(data),
            docx_entries=entries,
            docx_uncompressed_bytes=total,
            docx_entry_ratio=max_ratio,
        ),
    }
    if not segments:
        if image_locs:
            payload['needs_ocr'] = True
            warnings.append('DOCX 正文无文本但含图片/对象；OCR 未实现，fail closed')
            raise ParseFailure(
                'needs_ocr',
                'DOCX 正文无文本但含 %d 处图片/对象；OCR 未实现，fail closed' % len(image_locs),
                payload,
            )
        warnings.append('DOCX 正文未提取到文本')
    return payload


# ---------------------------------------------------------------------------
# 结构识别（sections / claims）
# ---------------------------------------------------------------------------
TITLE_KINDS = {
    'abstract': {'摘要', '说明书摘要', '概要', '要約', '要約書', 'abstract', '摘要书'},
    'claims': {'权利要求书', '請求の範囲', '特許請求の範囲', 'claims', 'claim'},
    'description': {'说明书', '明細書', 'description', 'specification'},
    'technical_field': {'技术领域', '技術分野', 'technicalfield'},
    'background': {'背景技术', '背景技術', 'background', 'backgroundart'},
    'summary': {'发明内容', '発明の概要', 'summary', 'summaryoftheinvention'},
    'drawings': {'附图说明', '図面の簡単な説明', '図面', 'briefdescriptionofthedrawings'},
    'embodiments': {'具体实施方式', '発明を実施するための形態', 'detaileddescription'},
}

_CN = '0-9０-９'
CLAIM_HEAD_RE = re.compile(
    r'^\s*(?:'
    r'【\s*(?:請求項|权利要求)\s*(?P<a>[%s]{1,3})\s*】'
    r'|\[\s*(?:請求項|权利要求)\s*(?P<b>[%s]{1,3})\s*\]'
    # 裸「請求項N」只认权项头：编号须在行尾或后接标点。引用续行
    # （「請求項１から５のいずれかに記載の…」「請求項２または請求項３に記載の…」
    #  「权利要求1~5中任一项所述的…」）后面接的是助词/正文，不算新权项，
    # 否则会把一项切成多项、编号重复（4282 回归样本 4228794c639a46d4）。
    r'|(?:請求項|权利要求)\s*(?P<c>[%s]{1,3})\s*(?=$|[.．、:：】\]）)])'
    r'|(?P<d>[%s]{1,3})\s*[.．、](?![%s])'
    r')' % ((_CN,) * 5)
)


def _norm_title(line):
    s = line.strip()
    s = re.sub(r'^#{1,6}\s*', '', s)
    # JPO 公开文本用「【書類名】特許請求の範囲」这类文书名标题（4282：旧版不认，
    # 日文侧识别不到权利要求书节，claims 恒为 0，与中文侧口径不一致）
    s = re.sub(r'^[【\[]\s*書\s*類\s*名\s*[】\]]\s*', '', s)
    s = re.sub(r'^[%s]{1,3}\s*[.．、]\s*' % _CN, '', s)
    s = s.strip('【】[]［］「」『』 \t:：')
    s = unicodedata.normalize('NFKC', s)
    s = re.sub(r'\s+', '', s).lower()
    return s


def _title_kind(line):
    normalized = _norm_title(line)
    if not normalized:
        return None
    for kind, names in TITLE_KINDS.items():
        if normalized in names:
            return kind
    return None


def _flatten_lines(segments):
    lines = []
    for seg in segments:
        parts = seg['text'].split('\n')
        if len(parts) == 1:
            lines.append({'text': seg['text'], 'locator': seg['locator'],
                          'segment_id': seg['id']})
        else:
            for idx, part in enumerate(parts, 1):
                lines.append({'text': part, 'locator': '%s:L%d' % (seg['locator'], idx),
                              'segment_id': seg['id']})
    return lines


def _claim_number(match):
    for group in ('a', 'b', 'c', 'd'):
        value = match.group(group)
        if value:
            return int(unicodedata.normalize('NFKC', value))
    return None


def _extract_claims(lines, start, end):
    claims, warnings = [], []
    current = None
    last_no = 0
    for line in lines[start:end]:
        text = line['text']
        match = CLAIM_HEAD_RE.match(text)
        if match:
            number = _claim_number(match)
            if number is None:
                continue
            if number <= last_no:
                warnings.append('权项编号未递增（%d ≤ %d），保留原始权项，需核查编号缺陷'
                                % (number, last_no))
            if current is not None:
                claims.append(current)
            current = {
                'id': 'C%d' % number,
                'number': number,
                'locator': line['locator'],
                'text': text[match.end():].strip(),
                'segment_ids': [line['segment_id']],
            }
            last_no = number
        elif current is not None:
            tail = text.strip()
            if tail:
                current['text'] = (current['text'] + '\n' + tail).strip()
            if current['segment_ids'][-1] != line['segment_id']:
                current['segment_ids'].append(line['segment_id'])
    if current is not None:
        claims.append(current)
    return [c for c in claims if c['text'].strip()], warnings


def _analyze_structure(segments):
    lines = _flatten_lines(segments)
    sections = []
    for index, line in enumerate(lines):
        kind = _title_kind(line['text'])
        if kind:
            sections.append({
                'id': 'sec%02d' % (len(sections) + 1),
                'kind': kind,
                'title': line['text'].strip(),
                'locator': line['locator'],
                'line_start': index,
                'line_end': len(lines),
            })
    for current, following in zip(sections, sections[1:]):
        current['line_end'] = following['line_start']

    warnings = []
    claims = []
    claims_section = next((s for s in sections if s['kind'] == 'claims'), None)
    if claims_section is not None:
        claims, claim_warnings = _extract_claims(
            lines, claims_section['line_start'] + 1, claims_section['line_end'])
        warnings.extend(claim_warnings)
        if not claims:
            warnings.append('识别到权利要求书标题，但区域内未解析到权项'
                            '（需行首 N./１．/【請求項N】）')
    else:
        warnings.append('未识别到权利要求书标题；claims 为空'
                        '（不在说明书正文中猜测权项）')
    return sections, claims, warnings


def _finish_structure(result):
    sections, claims, warnings = _analyze_structure(result['segments'])
    result['sections'] = sections
    result['claims'] = claims
    result['warnings'].extend(warnings)
    result['warnings'].append('sections/claims 为标题行启发式识别，不保证语义正确')


# ---------------------------------------------------------------------------
# 公共 API
# ---------------------------------------------------------------------------
def _detect_format(name):
    ext = os.path.splitext(name)[1].lower()
    fmt = _EXT_FORMAT.get(ext)
    if not fmt:
        raise ParseInputError('不支持的文件类型 %r（仅 txt/md/docx/pdf）: %s' % (ext, name))
    return fmt


def parse(work, relative):
    """解析 work/in/relative 指向的文件，返回结果 dict（不写文件）。"""
    root = _work_root(work)
    parts = _split_relative(relative, 'in')
    source = _resolve_input(root, parts)
    data, digest = _read_source(source)
    fmt = _detect_format(source.name)
    result = _empty_result(relative, digest, fmt, len(data))

    try:
        if fmt in ('txt', 'md'):
            payload = _parse_text(data)
        elif fmt == 'pdf':
            payload = _parse_pdf(data)
        else:
            payload = _parse_docx(data)
    except ParseFailure as exc:
        result.update(exc.partial)
        result['ok'] = False
        result['error'] = {'code': exc.code, 'message': str(exc)}
        result['text'] = '\n'.join(seg['text'] for seg in result['segments'])
        result['extraction_limits']['segments']['value'] = len(result['segments'])
        return result

    result.update(payload)
    result['ok'] = True
    result['error'] = None
    result['text'] = payload.get('text') or '\n'.join(
        seg['text'] for seg in result['segments'])
    result['extraction_limits']['segments']['value'] = len(result['segments'])
    _finish_structure(result)
    return result


def write_result(work, out_relative, result, input_relative=None):
    """把结果写到 work/out/，返回写入路径。"""
    root = _work_root(work)
    source = None
    if input_relative is not None:
        source = _resolve_input(root, _split_relative(input_relative, 'in'))
    path = _resolve_output(root, out_relative, source)
    _write_json(path, result)
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def run_cli(argv=None):
    parser = argparse.ArgumentParser(
        prog='skillflow_parse.py',
        description='服务端任务解析组件：TXT/MD/DOCX/文本型 PDF（只读 in/，只写 out/）',
    )
    parser.add_argument('--work', required=True, help='项目根目录（绝对路径）')
    parser.add_argument('--file', required=True, help='输入相对路径，必须以 in/ 开头')
    parser.add_argument('--out', required=True, help='输出相对路径，必须以 out/ 开头')
    args = parser.parse_args(argv)

    root = _work_root(args.work)
    source = _resolve_input(root, _split_relative(args.file, 'in'))
    result = parse(root, args.file)
    out_path = _resolve_output(root, args.out, source)
    _write_json(out_path, result)

    if result['ok']:
        print('ok format=%s segments=%d claims=%d encoding=%s'
              % (result['format'], len(result['segments']),
                 len(result['claims']), result['encoding']))
        print('结果: %s' % out_path)
        return _EXIT_OK
    error = result['error'] or {'code': 'unknown', 'message': ''}
    print('解析失败 [%s] %s' % (error['code'], error['message']), file=sys.stderr)
    print('结果已写入: %s' % out_path, file=sys.stderr)
    return _EXIT_PARSE_FAIL


def main(argv=None):
    try:
        return run_cli(argv)
    except ParseInputError as exc:
        print('输入错误: %s' % exc, file=sys.stderr)
        return _EXIT_INPUT
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print('内部错误: %s: %s' % (type(exc).__name__, exc), file=sys.stderr)
        return _EXIT_INPUT


if __name__ == '__main__':
    sys.exit(main())

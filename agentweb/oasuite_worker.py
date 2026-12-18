"""一站式 OA · S1 解析（受限进程，nobody 身份运行）。

stdin: {"oa": "in/oa.pdf", "info": "in/info.pdf", "extract_src": "<extract_fields.py 源码>"}
只读 work/in，写 work/out/suite-parse.json。文字层不足时调用 MinerU flash OCR。
"""
import json, pathlib, re, subprocess, sys, types

WORK = pathlib.Path.cwd()
OCR = pathlib.Path('/opt/docparse/pdf_ocr.py')


def safe(rel):
    p = (WORK / rel).resolve()
    p.relative_to((WORK / 'in').resolve())
    if not p.is_file() or p.is_symlink():
        raise ValueError('输入文件不存在')
    return p


def pdf_pages(path):
    try:
        import fitz
        with fitz.open(str(path)) as doc:
            return [doc.load_page(i).get_text('text') or '' for i in range(doc.page_count)]
    except ImportError:
        from pypdf import PdfReader
        return [(pg.extract_text() or '') for pg in PdfReader(str(path)).pages]


def docx_text(path):
    import zipfile
    with zipfile.ZipFile(path) as z:
        xml = z.read('word/document.xml').decode('utf-8', 'replace')
    xml = re.sub(r'</w:p>', '\n', xml)
    return re.sub(r'<[^>]+>', '', xml)


def text_of(path, warnings, label, allow_ocr):
    suffix = path.suffix.lower()
    if suffix == '.pdf':
        pages = pdf_pages(path)
        joined = '\n'.join(pages)
        if len(re.sub(r'\s', '', joined)) >= 200 or not allow_ocr:
            return joined, pages, False
        if not OCR.exists():
            warnings.append(label + '为扫描件且服务器未安装 OCR，字段需手工填写')
            return joined, pages, False
        out = WORK / 'out' / ('_s1-' + path.stem + '.md')
        done = subprocess.run([str(OCR), str(path), str(out), str(WORK / 'out' / '_s1_ocr'), ''],
                              capture_output=True, text=True, timeout=900,
                              env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}, cwd=WORK)
        if done.returncode or not out.is_file():
            warnings.append(label + '文字识别失败，字段需手工填写')
            return joined, pages, False
        text = out.read_text(encoding='utf-8')
        return text, [text], True
    if suffix == '.docx':
        text = docx_text(path)
        return text, [text], False
    text = path.read_bytes().decode('utf-8', 'replace')
    return text, [text], False


def main():
    payload = json.loads(sys.stdin.read())
    mod = types.ModuleType('extract_fields')
    exec(compile(payload['extract_src'], 'extract_fields.py', 'exec'), mod.__dict__)
    warnings, res = [], {'ok': True}
    oa_path = safe(payload['oa'])
    text, pages, ocr = text_of(oa_path, warnings, 'OA 通知书', True)
    mod.pdf_text = lambda _p: (text, pages)
    res['oa'] = mod.extract_oa(str(oa_path))
    res['ocr'] = ocr
    # 驳回权项：结论性意见里出现的权利要求号
    res['oa_text_chars'] = len(re.sub(r'\s', '', text))
    if payload.get('info'):
        ipath = safe(payload['info'])
        itext, ipages, _ = text_of(ipath, warnings, '案件信息列表', False)
        mod.pdf_text = lambda _p: (itext, ipages)
        res['info'] = mod.extract_info(str(ipath))
    else:
        res['info'] = {}
    if not res['oa'].get('对比文件'):
        warnings.append('未识别到对比文件，请在下方手工补充')
    if not res['oa'].get('申请号'):
        warnings.append('未识别到申请号，请手工填写')
    res['warnings'] = warnings
    (WORK / 'out' / 'suite-parse.json').write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding='utf-8')


if __name__ == '__main__':
    try:
        main()
    except Exception as e:  # noqa: BLE001
        (WORK / 'out' / 'suite-parse.json').write_text(
            json.dumps({'ok': False, 'error': type(e).__name__ + ': ' + str(e)[:300]}, ensure_ascii=False), encoding='utf-8')
        sys.exit(1)

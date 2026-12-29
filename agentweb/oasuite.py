"""一站式 OA 面板（kind='oasuite'）。

S1：受限进程解析 OA 通知书/案件信息列表 → 任务停在 paused（pending.kind=oasuite_confirm）。
确认：用户核对后的字段写 out/suite.json，按勾选步骤建子任务（kind='skill'）：
  S4 同族照会 patent-family-search（只照会）
  S5 答复分析 patent-office-action（全文模式，智慧芽取正文）
  S6 Comment  patent-oa-transfer-fill（具体意见可选，中/日）
父任务随即 done；面板按子任务状态汇总，交付件可一键打包。
"""
import base64, io, json, os, re, shutil, signal, subprocess, time, uuid, zipfile
from pathlib import Path

import db
import skill_runtime

HERE = Path(__file__).resolve().parent
STEPS = {
    'S4': ('patent-family-search', '同族审查文件照会'),
    'S5': ('patent-office-action', 'OA 答复分析'),
    'S6': ('patent-oa-transfer-fill', 'Comment 模版'),
}
FILE_SLOTS = {'oa': True, 'info': False, 'claims': False, 'opinion': False}
DOC_RE = re.compile(r'^[A-Z]{2}[A-Z0-9./\-]{3,30}$')
SAFE_NAME = re.compile(r'^[^/\\\x00-\x1f]{1,180}$')


class SuiteError(ValueError):
    pass


def _skills_dir(cfg):
    return Path(cfg.get('skills_dir') or '/opt/skill-server/skills')


def _chown(p):
    try:
        os.chown(p, 65534, 65534)
    except OSError:
        pass


# ----------------------------------------------------------------- S1 解析
def run(tid, params, workdir, log, cfg):
    out = workdir / 'out'
    out.mkdir(exist_ok=True)
    out.chmod(0o700)
    _chown(out)
    in_dir = workdir / 'in'
    in_dir.mkdir(exist_ok=True)
    files = params.setdefault('files', {})
    names = params.setdefault('names', {})
    if not files.get('oa') and params.get('mode') == 'intranet':
        import intranet_bridge
        res = intranet_bridge.fetch_case(params.get('case_no'), log=log, timeout=90)
        if not res.get('ok'):
            err = res.get('error') or '内网拉取失败'
            log('内网拉取失败：' + err)
            return {'status': 'failed', 'files': [], 'error': err}
        oa_f = res['oa']
        oa_name = 'oa' + oa_f['suffix']
        (in_dir / oa_name).write_bytes(oa_f['raw'])
        _chown(in_dir / oa_name)
        files['oa'] = oa_name
        names['oa'] = oa_f['name']
        info = {
            'case_no': params.get('case_no'),
            'total_files': res.get('total_files') or 0,
            'oa': {k: oa_f[k] for k in ('name', 'desc', 'category', 'date')},
            'claims': None,
            'case_meta': res.get('case_meta') or {},
            'warnings': res.get('warnings') or [],
        }
        cl_f = res.get('claims')
        if cl_f:
            cl_name = 'claims' + cl_f['suffix']
            (in_dir / cl_name).write_bytes(cl_f['raw'])
            _chown(in_dir / cl_name)
            files['claims'] = cl_name
            names['claims'] = cl_f['name']
            info['claims'] = {k: cl_f[k] for k in ('name', 'desc', 'category', 'date')}
            log('已获取 OA（%s %s）和权利要求（%s %s）' % (oa_f['desc'], oa_f['date'], cl_f['desc'], cl_f['date']))
        else:
            log('已获取 OA（%s %s）；未找到权利要求书' % (oa_f['desc'], oa_f['date']))
        params['intranet_info'] = info
        db.task_update(tid, params=json.dumps(params, ensure_ascii=False))
    payload = {'oa': 'in/' + files['oa'], 'info': ('in/' + files['info']) if files.get('info') else '',
               'extract_src': (_skills_dir(cfg) / 'patent-oa-transfer-fill' / 'extract_fields.py').read_text(encoding='utf-8')}
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': str(out), 'TMPDIR': str(out), 'PYTHONDONTWRITEBYTECODE': '1'}
    argv = ['/usr/bin/setpriv', '--reuid=65534', '--regid=65534', '--clear-groups', '--no-new-privs',
            '/usr/bin/python3', '-I', '-B', str(HERE / 'oasuite_worker.py')]
    log('S1 解析 OA 通知书（不调用模型）')
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            cwd=workdir, env=env, start_new_session=True, text=True)
    proc.stdin.write(json.dumps(payload, ensure_ascii=False))
    proc.stdin.close()
    deadline = time.monotonic() + 1000
    while proc.poll() is None:
        row = db.task_get(tid)
        if not row or row['status'] == 'canceled' or time.monotonic() > deadline:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            if row and row['status'] == 'canceled':
                return {'status': 'canceled', 'files': []}
            break
        time.sleep(1)
    try:
        parsed = json.loads((out / 'suite-parse.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        parsed = {'ok': False, 'error': '解析超时或失败'}
    cm = (params.get('intranet_info') or {}).get('case_meta') or {}
    if cm:
        info_d = parsed.setdefault('info', {})
        for k in ('我方案号', '对方案号', '申请人案号', '中文发明名称', '客户名称', '代理人', '事务所名称', '案件状态'):
            if cm.get(k) and not info_d.get(k):
                info_d[k] = cm[k]
        oa_d = parsed.setdefault('oa', {})
        if cm.get('申请号') and not oa_d.get('申请号'):
            oa_d['申请号'] = cm['申请号']
        if cm.get('中文发明名称') and not oa_d.get('发明名称'):
            oa_d['发明名称'] = cm['中文发明名称']
        if cm.get('客户名称') and not oa_d.get('申请人'):
            oa_d['申请人'] = cm['客户名称']
        (out / 'suite-parse.json').write_text(json.dumps(parsed, ensure_ascii=False, indent=1), encoding='utf-8')
        _chown(out / 'suite-parse.json')
    log('S1 解析%s：对比文件 %d 件' % ('完成' if parsed.get('ok') else '失败', len((parsed.get('oa') or {}).get('对比文件') or [])))
    return {'status': 'paused', 'files': [],
            'pending': {'kind': 'oasuite_confirm', 'question': '请在一站式 OA 面板核对解析结果并确认对比文件。'}}


# ----------------------------------------------------------------- 视图
def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None



def _clean_s4_html(raw_h, out_dir):
    """S4 同族照会：只保留同族状态小结与同族表格，去掉换号依据/候选计数/补充说明等过程文字。"""
    summary_text = ''
    m_tbl = re.search(r'(<div class="table-wrap">.*?</table></div>)', raw_h, re.S)
    table_html = m_tbl.group(1) if m_tbl else ''
    if m_tbl:
        before = raw_h[:m_tbl.start()]
        m_pre = re.search(r'<pre class="content">(.*?)</pre>', before, re.S)
        if m_pre:
            paras = [p.strip() for p in re.split(r'\n\s*\n', m_pre.group(1)) if p.strip()]
            keep = [
                p for p in paras
                if not any(k in p for k in ('换号依据', 'J-PlatPat OPD', 'out/同族一覧', 'out/download_report', '候选文件数', '补充说明', '智慧芽 search', '检索对象'))
            ]
            if keep:
                summary_text = '\n\n'.join(keep)
    if not summary_text:
        mp = Path(out_dir) / '同族一覧.md'
        if mp.is_file() and not mp.is_symlink():
            mt = mp.read_text(encoding='utf-8', errors='replace')
            ms = re.search(r'##\s*0\.\s*[^\n]*小[結结][^\n]*\n+(.*?)(?=\n##\s|\Z)', mt, re.S)
            if ms:
                import html as _h
                summary_text = _h.escape(ms.group(1).strip())
    summary_text = summary_text.replace('**', '').replace('`', '')
    css = (
        '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<style>'
        'body{background:#fff;color:#26354a;margin:0;padding:4px 0;font:14px/1.75 system-ui,-apple-system,sans-serif}'
        '.summary{white-space:pre-wrap;overflow-wrap:anywhere;margin:0 0 16px;color:#1f2d45}'
        '.table-wrap{overflow:auto;margin:0;background:#fff;border:1px solid #dce4ef;border-radius:10px}'
        'table.result-table{width:100%;border-collapse:collapse;min-width:560px}'
        'table.result-table th,table.result-table td{border-bottom:1px solid #e7edf4;padding:10px 12px;text-align:left;vertical-align:top;overflow-wrap:anywhere}'
        'table.result-table th{background:#f0f4ff;color:#344b75;font-weight:600;white-space:nowrap}'
        'table.result-table th:nth-child(1),table.result-table td:nth-child(1),'
        'table.result-table th:nth-child(2),table.result-table td:nth-child(2),'
        'table.result-table th:nth-child(3),table.result-table td:nth-child(3){white-space:nowrap}'
        'table.result-table tr:last-child td{border-bottom:0}'
        '</style>'
    )
    parts = [css]
    if summary_text:
        parts.append(f'<div class="summary">{summary_text}</div>')
    if table_html:
        parts.append(table_html)
    return '<!DOCTYPE html><html lang="zh-CN">' + ''.join(parts) + '</html>'


def view(row, cfg, product_files, tail_fn=None):
    wd = Path(cfg['work_root']) / row['id']
    params = json.loads(row['params'] or '{}')
    parsed = _read_json(wd / 'out' / 'suite-parse.json') or {}
    confirmed = _read_json(wd / 'out' / 'suite.json')
    children = []
    for step, cid in (params.get('children') or {}).items():
        sid, label = STEPS.get(step, ('', step))
        item = {'step': step, 'label': label, 'skill_id': sid, 'id': cid if DOC_ID(cid) else ''}
        c = db.task_get(cid) if item['id'] else None
        if not c:
            item.update(status='failed', error=(params.get('child_errors') or {}).get(step) or '子任务未创建')
        else:
            try:
                res = json.loads(c['result'] or '{}')
            except ValueError:
                res = {}
            c_files = product_files(res.get('files') or [], 'skill', sid)
            r_html = ''
            if c['status'] in ('done', 'paused') and step != 'S6':
                out_dir = Path(cfg['work_root']) / cid / 'out'
                hp = out_dir / 'result.html'
                try:
                    if hp.is_file() and not hp.is_symlink():
                        raw_h = hp.read_text(encoding='utf-8', errors='replace')
                        if len(raw_h) <= 300_000:
                            if step == 'S4':
                                r_html = _clean_s4_html(raw_h, out_dir)
                            else:
                                raw_h = raw_h.replace('<h1>技能运行结果</h1>', '')
                                inject = '<style>body{background:#fff!important;max-width:none!important;margin:0!important;padding:4px 0!important;font-size:14px!important;line-height:1.7!important}.content{border:0!important;padding:4px 0!important;margin:0 0 12px!important;background:#fff!important}.table-wrap{margin:12px 0!important}</style>'
                                r_html = raw_h.replace('</style>', '</style>' + inject, 1) if '</style>' in raw_h else inject + raw_h
                except OSError:
                    r_html = ''
            log_tail = ''
            if tail_fn and c['status'] in ('running', 'queued', 'failed', 'paused', 'blocked'):
                try:
                    tlines = tail_fn(cid, 16)
                    log_tail = '\n'.join(tlines) if isinstance(tlines, list) else str(tlines or '')
                except Exception:
                    log_tail = ''
            item.update(status=c['status'], error=c['error'] or '', started=c['started'], finished=c['finished'],
                        cost=c['cost'], files=c_files, result_html=r_html, log_tail=log_tail,
                        question=((res.get('pending') or {}).get('question') or '') if c['status'] == 'paused' else '')
        children.append(item)
    return {'parsed': parsed, 'confirmed': confirmed, 'children': children,
            'uploads': {k: v for k, v in (params.get('names') or {}).items()},
            'agent': params.get('agent') or '', 'case_no': params.get('case_no') or '',
            'has_opinion': bool((params.get('files') or {}).get('opinion') or params.get('opinion_text')),
            'mode': params.get('mode') or 'upload',
            'intranet_info': params.get('intranet_info') or None}


def DOC_ID(x):
    return isinstance(x, str) and re.fullmatch(r'[0-9a-f]{16}', x) is not None


# ----------------------------------------------------------------- 确认 → 子任务
def _clean(s, n):
    s = str(s or '').strip()
    if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', s):
        raise SuiteError('字段含不支持的控制字符')
    return s[:n]


def normalize_confirm(body):
    f = body.get('fields') if isinstance(body.get('fields'), dict) else {}
    out = {
        '申请号': _clean(f.get('申请号'), 20),
        '我方案号': _clean(f.get('我方案号'), 40),
        '对方案号': _clean(f.get('对方案号'), 60),
        '发明名称': _clean(f.get('发明名称'), 200),
        '申请人': _clean(f.get('申请人'), 200),
        '发文日': _clean(f.get('发文日'), 20),
        'oa_order': 0,
        '对比文件': [],
        '结论性意见': [],
        '指名代理人': _clean(f.get('指名代理人'), 40),
    }
    try:
        out['oa_order'] = max(0, min(9, int(f.get('oa_order') or 0)))
    except (TypeError, ValueError):
        raise SuiteError('OA 次数须为数字')
    if not re.fullmatch(r'\d{8,13}(\.[\dX])?', out['申请号']):
        raise SuiteError('申请号格式不对（如 202410091928.9）')
    cited = f.get('对比文件') if isinstance(f.get('对比文件'), list) else []
    if len(cited) > 20:
        raise SuiteError('对比文件最多 20 件')
    seen = set()
    for i, c in enumerate(cited, 1):
        if not isinstance(c, dict):
            raise SuiteError('对比文件格式错误')
        doc = re.sub(r'\s', '', _clean(c.get('文件号'), 40)).upper()
        if not doc:
            continue
        if not DOC_RE.fullmatch(doc):
            raise SuiteError('对比文件号格式不对：%s（如 CN102253611A、JP2007121425A）' % doc)
        if doc in seen:
            raise SuiteError('对比文件重复：%s' % doc)
        seen.add(doc)
        out['对比文件'].append({'编号': re.sub(r'\D', '', str(c.get('编号') or '')) or str(i),
                              '文件号': doc, '公开日期': _clean(c.get('公开日期'), 12)})
    for r in (f.get('结论性意见') if isinstance(f.get('结论性意见'), list) else [])[:30]:
        if isinstance(r, dict):
            out['结论性意见'].append({k: _clean(r.get(k), 60) for k in ('权利要求', '法条', '理由', '类别')})
    steps = [s for s in (body.get('steps') or []) if s in STEPS]
    if not steps:
        raise SuiteError('请至少勾选一个步骤')
    return out, sorted(set(steps))


def _request(step, fields, has_claims, opinion_file, has_info=True):
    cited = '、'.join('D%s %s' % (c['编号'], c['文件号']) for c in fields['对比文件']) or '（无）'
    app = fields['申请号']
    if step == 'S4':
        number = app.split('.')[0]
        return ('按本技能 SKILL.md 查询同族（本次只照会，不下载审查文件）。检索对象：CN ' + number +
                '\n\n执行约定：按 SKILL.md「门户执行速查」执行。检索对象是申请号，不能直接照会——必须先用工具 patsnap_call 的 search 动作，'
                'query_text 写「APN:(' + number + ')」并给齐 offset:0 与 limit（三者缺一会被拒），查出公开号（pn）后再执行；'
                '多个候选时取同国最早的公开文本，并在回复开头写明「申请号 → 公开号」的换号依据。'
                '然后写 out/query.txt，首行写「CN 公开号」，用工具动作 family_opd 照会（file 填 out/query.txt，不传 keywords＝只查文书清单、不下载，产出 out/download_report.json）；'
                '再 family_report 生成 out/同族一覧.md，按速查里的格式回复同族表、候选文件数和日语小结后直接结束。'
                'OPD 照会 0 件时，按速查「照会 0 件时」一行用智慧芽（patsnap_call 的 family、legal_status）兜底。'
                '不要下载、不要 OCR、不要做複雑模式审查经过分析，也不要用 request_input 询问是否下载——'
                '用户在结果页勾选地区点「确认下载」后会另发消息。脚本都是技能自带，不要自行重写抓取流程。')
    if step == 'S5':
        return ('按 patent-office-action 技能全文模式分析上传的 OA 通知书（oa 附件）。'
                '\n一站式 OA 面板 S1 已由用户确认：申请号 %s，第 %s 次 OA，对比文件 %s。案件字段见 suite-fields.json，以其为准，不要再另行识别对比文件。'
                '\n申请文件和上述全部对比文件的正文按技能「正文获取」规则优先通过智慧芽获取（run_checked_script 的 fetch_fulltext 等），不要使用对比文件下载技能。'
                % (app, fields['oa_order'] or '?', cited) +
                ('\n当前权利要求以上传的权利要求文件为准。' if has_claims else
                 '\n未上传当前权利要求：用智慧芽取本申请公开文本权利要求作为底本，并在「待核实」中写明权利要求可能已修改、需代理人核对当前版本。') +
                '\n最后输出特征对比、争议焦点、论证要点（含建议答复方向）、待核实四节。未记载的事实标待核实，不提交答复。'
                '材料齐全时不逐项确认，直接执行；只有缺关键材料时才暂停。')
    lines = ['请按 /skills/patent-oa-transfer-fill/SKILL.md 把 OA 审查意见通知书（oa 附件）的内容填入「转OA意见」模板，'
             + ('结合案件信息列表（info 附件）的案号等信息，' if has_info else
                '用户未上传案件信息列表：extract_fields/run.sh 的第二个参数传 -，页眉案号只用 suite-fields.json 里的值（空则留空），不要因此暂停，')
             + '生成「ＯＡに対する弊社のコメント」docx。',
             '一站式 OA 面板 S1 已由用户确认字段，见 suite-fields.json：对比文件、结论性意见、OA 次数、案号以其为准'
             '（写入 _oa_fields.json 时覆盖脚本提取结果中的对应字段）。']
    if fields.get('指名代理人'):
        lines.append('指名代理人：' + fields['指名代理人'])
    if opinion_file:
        lines.append('具体意见：见附件 %s（中文或日文）。按 SKILL.md「具体意见」一节写 out/opinion.md 并加 --opinion 生成；中文忠实译成日文，日文原样整理，不扩写。' % opinion_file)
    else:
        lines.append('用户未提供具体意见：２、３、４节留空，不传 --opinion，不要自行编写意见。')
    lines.append('角色与路径：只处理上传的材料；落款按【当前门户账号】，填写了指名代理人的按指名；引例不补日文同族；'
                 '字段齐全时直接生成 docx，不逐项确认，仅在材料明显不符（如通知书与案件信息不是同一案）时暂停确认。')
    return '\n'.join(lines)


def _create_child(parent, username, step, fields, cfg, attachments, apply_chat, jobs_submit, log_line):
    sid, label = STEPS[step]
    has_claims = any(a[0] == 'claims' for a in attachments)
    opinion = next((a[2] for a in attachments if a[0] == 'opinion'), '')
    has_info = any(a[0] == 'info' for a in attachments)
    params = skill_runtime.validate_request({'skill_id': sid, 'request': _request(step, fields, has_claims, opinion, has_info)}, cfg)
    params = apply_chat(params)
    tid = uuid.uuid4().hex[:16]
    wd = Path(cfg['work_root']) / tid
    (wd / 'in').mkdir(parents=True)
    params['attachments'] = []
    wanted = {'S4': (), 'S5': ('oa', 'claims', 'fields'), 'S6': ('oa', 'info', 'opinion', 'fields')}[step]
    for slot, src, name in attachments:
        if slot not in wanted:
            continue
        target = wd / 'in' / src.name
        shutil.copyfile(src, target)
        params['attachments'].append({'file': target.name, 'name': name})
    params['case_no'] = fields.get('我方案号') or parent['title'] or ''
    params['suite_parent'] = parent['id']
    params['suite_step'] = step
    title = '%s · %s' % (fields.get('我方案号') or fields['申请号'], label)
    try:
        db.task_add(tid, username, 'skill', title[:80], params, admission_skill_id=sid)
    except ValueError:
        shutil.rmtree(wd, ignore_errors=True)
        raise
    jobs_submit(tid, 'skill')
    log_line('TASK-NEW user=%s kind=skill id=%s suite=%s step=%s' % (username, tid, parent['id'], step))
    return tid


OPINION_EXTS = ('.pdf', '.docx', '.txt', '.md')


def _save_opinion(body, wd, params, files, names):
    """确认时可选附带具体意见：文件（name+b64）或粘贴文本，二选一。"""
    text = str(body.get('opinion_text') or '').strip()
    if len(text) > 20000:
        raise SuiteError('具体意见最多 20000 字')
    f = body.get('opinion')
    if f and text:
        raise SuiteError('具体意见请二选一：上传文件或粘贴文本')
    if f:
        if not isinstance(f, dict):
            raise SuiteError('具体意见附件格式错误')
        name = f.get('name') or ''
        if not isinstance(name, str) or not SAFE_NAME.fullmatch(name) or name in ('.', '..'):
            raise SuiteError('具体意见文件名非法')
        suffix = Path(name).suffix.lower()
        if suffix not in OPINION_EXTS:
            raise SuiteError('具体意见只支持 ' + '/'.join(OPINION_EXTS))
        try:
            raw = base64.b64decode(f.get('b64') or '', validate=True)
        except (ValueError, TypeError):
            raise SuiteError('具体意见附件损坏')
        if not raw:
            raise SuiteError('不能上传空文件：' + name)
        if len(raw) > 20 * 1024 * 1024:
            raise SuiteError('具体意见文件最多 20MB')
        (wd / 'in' / ('opinion' + suffix)).write_bytes(raw)
        files['opinion'] = 'opinion' + suffix
        names['opinion'] = name
        params['opinion_text'] = ''
    elif text:
        params['opinion_text'] = text


def confirm(row, body, cfg, apply_chat, jobs_submit, log_line):
    if row['status'] != 'paused':
        raise SuiteError('任务当前不在待确认状态')
    fields, steps = normalize_confirm(body)
    wd = Path(cfg['work_root']) / row['id']
    params = json.loads(row['params'] or '{}')
    files = params.setdefault('files', {})
    names = params.setdefault('names', {})
    _save_opinion(body, wd, params, files, names)
    suite = {'fields': fields, 'steps': steps, 'confirmed_at': db.now()}
    (wd / 'out' / 'suite.json').write_text(json.dumps(suite, ensure_ascii=False, indent=1), encoding='utf-8')
    fields_file = wd / 'in' / 'suite-fields.json'
    fields_file.write_text(json.dumps({'oa': {k: fields[k] for k in ('申请号', '发文日', '申请人', '发明名称', 'oa_order', '对比文件', '结论性意见')},
                                       'info': {'我方案号': fields['我方案号'], '对方案号': fields['对方案号']}},
                                      ensure_ascii=False, indent=1), encoding='utf-8')
    attachments = [(slot, wd / 'in' / fn, names.get(slot) or fn) for slot, fn in files.items() if fn]
    attachments.append(('fields', fields_file, 'suite-fields.json'))
    if params.get('opinion_text') and not files.get('opinion'):
        op = wd / 'in' / 'opinion.txt'
        op.write_text(params['opinion_text'], encoding='utf-8')
        attachments.append(('opinion', op, 'opinion.txt'))
    # 先占住状态，避免重复点击建两套子任务
    if not db.task_transition(row['id'], 'paused', 'running', params=json.dumps(params, ensure_ascii=False)):
        raise SuiteError('状态已变化，请刷新后重试')
    children, errors = {}, {}
    for step in steps:
        try:
            children[step] = _create_child(row, row['username'], step, fields, cfg, attachments, apply_chat, jobs_submit, log_line)
        except ValueError as e:
            errors[step] = str(e)[:200]
        except Exception as e:  # noqa: BLE001
            errors[step] = '子任务创建失败：' + type(e).__name__
    params['children'] = children
    params['child_errors'] = errors
    params['confirmed'] = True
    title = fields.get('我方案号') or fields['申请号']
    db.task_transition(row['id'], 'running', 'done', finished=db.now(), title=('一站式OA · ' + title)[:80],
                       params=json.dumps(params, ensure_ascii=False),
                       result=json.dumps({'files': [], 'suite': {'children': children, 'errors': errors}}, ensure_ascii=False))
    return children, errors


# ----------------------------------------------------------------- 打包
def bundle(row, cfg, product_files):
    params = json.loads(row['params'] or '{}')
    buf = io.BytesIO()
    count = 0
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for step, cid in (params.get('children') or {}).items():
            c = db.task_get(cid) if DOC_ID(cid) else None
            if not c or c['username'] != row['username']:
                continue
            sid, label = STEPS.get(step, ('', step))
            try:
                res = json.loads(c['result'] or '{}')
            except ValueError:
                continue
            base = (Path(cfg['work_root']) / cid / 'out').resolve()
            for f in product_files(res.get('files') or [], 'skill', sid):
                name = str(f.get('name') or '')
                if not SAFE_NAME.fullmatch(name) or name.startswith('.'):
                    continue
                p = (base / name).resolve()
                try:
                    p.relative_to(base)
                except ValueError:
                    continue
                if p.is_file() and not (base / name).is_symlink():
                    z.write(p, '%s-%s/%s' % (step, label.replace(' ', ''), name))
                    count += 1
    if not count:
        raise SuiteError('暂无可打包的交付件')
    return buf.getvalue()

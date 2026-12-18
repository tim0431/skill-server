"""Portal bridge for confirmed cited download. Only fixed immutable script is used."""
import sys
sys.dont_write_bytecode=True
import hashlib,json,os,pathlib,re,secrets,signal,stat,subprocess,threading,time,zipfile
from cited_worker import SafeError,validate_cited,confirmed,normalize_pn,canonical_pn,archive_prefix
HERE=pathlib.Path(__file__).resolve().parent
SID='patent-cited-docs-patsnap'
CONFIG=pathlib.Path('/opt/skill-server/skills')/SID/'config.json'

def validate_options(body):
    if set(body)-{'kind','skill_id','workflow','request','case_no','cited_options','files'}:raise ValueError('下载请求有不支持的字段')
    options=body.get('cited_options')
    if not isinstance(options,dict) or set(options)!={'case_number','cited'}:raise ValueError('需要case_number和cited清单')
    case=options['case_number']
    if not isinstance(case,str) or (case and not re.fullmatch(r'[0-9]{6}',case)):raise ValueError('案号须为空或6位数字')
    if body.get('case_no','')!=case:raise ValueError('案号字段不一致')
    try:cited=validate_cited(options['cited'],True)
    except SafeError as e:raise ValueError(str(e))
    files=body.get('files') or {}
    if not isinstance(files,dict) or set(files)-{'file1'} or bool(cited)==bool(files):raise ValueError('上传通知书与手动号码须二选一')
    if files:
        source=files.get('file1')
        if not isinstance(source,dict) or set(source)!={'name','b64'} or not isinstance(source['name'],str) or pathlib.Path(source['name']).suffix.lower() not in ('.docx','.pdf','.txt','.md'):raise ValueError('通知书支持DOCX/PDF/TXT/MD')
    return {'case_number':case,'cited':cited}

def read_regular(path,limit):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_size>limit:raise ValueError('结果文件无效或过大')
        return f.read(limit+1)

def store(path,value):
    temp=path.with_name(path.name+'-'+secrets.token_hex(8)+'.tmp')
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:json.dump(value,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
        os.chown(temp,65534,65534,follow_symlinks=False);os.replace(temp,path)
    finally:
        if temp.exists():temp.unlink()

def verify_outputs(work,outcome,params):
    names=set();declared=[];total=0
    for row in outcome.get('files',[]):
        name=row.get('name') if isinstance(row,dict) else None
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_\-\u4e00-\u9fff.]{1,160}',name) or name in names or name.startswith('.') or pathlib.Path(name).suffix not in ('.pdf','.json','.html','.zip'):raise ValueError('产物文件名无效')
        names.add(name);p=work/'out'/name;size=p.lstat().st_size
        if p.is_symlink() or not p.is_file() or size>70*1024*1024:raise ValueError('产物无效')
        total+=size
        if total>130*1024*1024:raise ValueError('产物总量超过上限')
        if p.suffix=='.pdf':
            with p.open('rb') as f:
                if f.read(5)!=b'%PDF-':raise ValueError('PDF文件头无效')
        declared.append({'name':name,'size':size})
    if params.get('resume') and outcome.get('status') in ('done','failed') and 'download_report.json' in names:
        report=json.loads(read_regular(work/'out/download_report.json',1024*1024))
        case,cited=confirmed(params['resume']['response']);expected={r['label']:canonical_pn(r['pn']) for r in cited}
        prefix=archive_prefix(case,work.name)
        if report.get('case_number')!=case or report.get('total_cited')!=len(cited):raise ValueError('下载报告身份不一致')
        reported=report.get('archive_prefix')
        # 历史带案号报告未写入 archive_prefix 键，当时前缀即案号本身，可回退兼容；
        # 空案号或报告中显式带键时一律严格匹配，绝不对空号任意回退。
        if case and 'archive_prefix' not in report:reported=case
        if reported!=prefix:raise ValueError('下载报告归档前缀不一致')
        rows=report.get('results',[])
        if not isinstance(rows,list) or len(rows)!=len(cited) or {r.get('label') for r in rows}!=set(expected):raise ValueError('下载报告清单不完整')
        allowed_pdf=set()
        for row in rows:
            if canonical_pn(row['pn'])!=expected[row['label']]:raise ValueError('报告公开号错配')
            file=row.get('file')
            if row.get('status')=='success':
                if file not in names or not file.startswith(prefix+'-'+row['label']+'-') or canonical_pn(file[len(prefix+'-'+row['label']+'-'):-4])!=expected[row['label']]:raise ValueError('本体文件公开号不一致')
                allowed_pdf.add(file)
            for jp in row.get('jp_family',[]):
                if not re.fullmatch(r'(?:JP|JPWO|WO)\d{4,14}A[12]?',jp.get('pn','')) or jp.get('file')!=prefix+'-'+row['label']+'-日文同族-'+jp['pn']+'.pdf' or jp['file'] not in names:raise ValueError('日文同族产物无效')
                allowed_pdf.add(jp['file'])
        if {n for n in names if n.endswith('.pdf')}!=allowed_pdf:raise ValueError('存在未核验PDF')
        if {n for n in names if n.endswith('.zip')}!={prefix+'_cited_docs.zip'}:raise ValueError('压缩包名称不一致')
        for name in names:
            if not name.endswith('.zip'):continue
            with zipfile.ZipFile(work/'out'/name) as archive:
                members=archive.infolist()
                expected_zip={n for n in names if n.endswith(('.pdf','.html','.json')) and n!='identified_refs.json'}
                if len(members)!=len(expected_zip) or {m.filename for m in members}!=expected_zip or any(m.flag_bits&1 for m in members):raise ValueError('压缩包清单无效')
                for item in members:
                    p=work/'out'/item.filename
                    if item.file_size!=p.stat().st_size:raise ValueError('压缩包大小不一致')
                    h=hashlib.sha256()
                    with archive.open(item) as f:
                        while True:
                            chunk=f.read(65536)
                            if not chunk:break
                            h.update(chunk)
                    with p.open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
                    if h.hexdigest()!=actual:raise ValueError('压缩包内容不一致')
    elif params.get('resume'):
        if outcome.get('status')=='done' or any(n.endswith(('.pdf','.zip')) for n in names):raise ValueError('缺少下载报告，未核验文件不能交付')
    outcome['files']=declared
    return outcome

def run(tid,params,work,cfg,log):
    import db,skill_runtime
    work=pathlib.Path(work).resolve()
    if params.get('skill_id')!=SID or params.get('workflow')!='cited_download':raise ValueError('下载执行契约无效')
    skill=next((r for r in skill_runtime.catalog(cfg,True,apply_portal_state=False) if r['id']==SID),None)
    if not skill:raise ValueError('下载技能在上游不可用')
    if work.parent!=pathlib.Path(cfg['work_root']).resolve() or work.name!=tid or not re.fullmatch(r'[0-9a-f]{16}',tid):raise ValueError('任务目录无效')
    if (work/'in').is_symlink() or not (work/'in').is_dir():raise ValueError('输入目录无效')
    attachments=params.get('attachments',[])
    for p in (work/'in').iterdir():
        if p.is_symlink() or not p.is_file():raise ValueError('输入文件无效')
        p.chmod(0o444)
    (work/'in').chmod(0o555);work.chmod(0o755)
    for folder in ('out','state'):
        p=work/folder
        if p.is_symlink():raise ValueError('任务目录无效')
        p.mkdir(exist_ok=True);p.chmod(0o700);os.chown(p,65534,65534)
    attempt=secrets.token_hex(12)
    payload={'attempt':attempt,'work':str(work),'source':attachments[0]['file'] if attachments else None,'options':params['cited_options'],'resume':params.get('resume')}
    if payload['resume']:
        confirmed(payload['resume']['response'])
        saved=json.loads(read_regular(work/'state/outcome.json',512*1024));pending=saved.get('pending',{})
        if pending.get('digest')!=payload['resume'].get('digest') or pending.get('interrupt_id')!=payload['resume'].get('interrupt_id'):raise ValueError('确认已失效')
        config=json.loads(read_regular(CONFIG,64*1024))
        if config.get('base_url','https://connect.zhihuiya.com').rstrip('/')!='https://connect.zhihuiya.com' or not isinstance(config.get('api_key'),str) or not config['api_key']:raise ValueError('智慧芽服务配置无效')
        payload['api_key']=config['api_key']
    env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','HOME':str(work),'TMPDIR':str(work/'state'),'PYTHONDONTWRITEBYTECODE':'1'}
    argv=['/usr/bin/setpriv','--reuid=65534','--regid=65534','--clear-groups','--no-new-privs','/usr/bin/python3','-I','-B',str(HERE/'cited_worker.py')]
    log('启动对比文件'+('下载' if payload['resume'] else '识别')+'进程；不调用模型')
    proc=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,cwd=work,env=env,start_new_session=True,text=True)
    proc.stdin.write(json.dumps(payload,ensure_ascii=False));proc.stdin.close();payload.pop('api_key',None)
    deadline=time.monotonic()+(900 if params.get('resume') else 90);terminated=None
    while proc.poll() is None:
        row=db.task_get(tid)
        if not row or row['status']=='canceled':terminated='canceled'
        elif time.monotonic()>deadline:terminated='failed'
        if terminated:
            os.killpg(proc.pid,signal.SIGTERM)
            try:proc.wait(timeout=3)
            except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait()
            break
        threading.Event().wait(.2)
    if terminated:return {'status':terminated,'error':'任务已取消' if terminated=='canceled' else '下载执行超时，未完成产物不交付','files':[],'tokens_in':0,'tokens_out':0,'cost':0}
    try:outcome=json.loads(read_regular(work/'state/outcome.json',512*1024))
    except (OSError,ValueError):outcome={}
    if outcome.get('attempt')!=attempt or outcome.get('status') not in ('done','failed','paused'):raise ValueError('下载进程结果无效')
    outcome=verify_outputs(work,outcome,params)
    if outcome['status']=='paused':
        if params.get('resume'):raise ValueError('下载进程不允许再次自行确认')
        pending=outcome.get('pending')
        if not isinstance(pending,dict) or pending.get('interrupt_id')!='cited-confirm-v1' or not isinstance(pending.get('question'),str):raise ValueError('下载确认无效')
        pending['digest']=skill_runtime.pending_digest({'interrupt_id':pending['interrupt_id'],'question':pending['question']},work)
        store(work/'state/outcome.json',outcome)
    outcome.update(skill_id=SID,tokens_in=0,tokens_out=0,cost=0,note='deterministic-cited-download; provider cost unknown')
    current=db.task_get(tid)
    if not current or current['status']=='canceled':outcome.update(status='canceled',files=[],error='任务已取消');outcome.pop('pending',None)
    log('对比文件进程结束：'+outcome['status'])
    return outcome


# ---- 单件下载（2026-12：上传后只列清单，点哪篇下载哪篇）
_ITEM_LOCKS={};_ITEM_GUARD=threading.Lock();_RUNNING={}
_ITEM_STATUS=('success','not_found','download_failed','no_pdf','failed')

def list_mode(row):
    try:params=json.loads(row['params'] or '{}')
    except (ValueError,TypeError):return False
    return params.get('skill_id')==SID and params.get('workflow')=='cited_download' and not params.get('resume') and row['status']=='done'

def _list_state(work):
    try:ident=json.loads(read_regular(work/'state/identification.json',512*1024))
    except (OSError,ValueError):return None
    if not isinstance(ident,dict) or ident.get('mode')!='list' or not isinstance(ident.get('cited'),list):return None
    try:items=json.loads(read_regular(work/'state/items.json',512*1024))
    except (OSError,ValueError):items={}
    return ident,(items if isinstance(items,dict) else {})

def _work(row,cfg):
    root=pathlib.Path(cfg['work_root']).resolve();work=(root/row['id']).resolve()
    if work.parent!=root or not re.fullmatch(r'[0-9a-f]{16}',row['id']):raise SafeError('任务目录无效')
    return work

def items_view(row,cfg):
    if not row or not list_mode(row):return {'list':False}
    st=_list_state(_work(row,cfg))
    if not st:return {'list':False}
    ident,items=st;rows=[]
    for c in ident['cited']:
        if not isinstance(c,dict):continue
        it=items.get(c.get('label')) or {}
        rows.append({'label':c.get('label',''),'pn':c.get('pn',''),'country':str(c.get('pn',''))[:2],'source':c.get('source',''),
                     'status':it.get('status','pending'),'file':it.get('file',''),'jp_family':it.get('jp_family',[]),
                     'no_jp':it.get('no_jp',''),'error':it.get('error',''),'at':it.get('at','')})
    return {'list':True,'case_number':ident.get('case_number',''),'cited':rows,
            'non_patent_refs':ident.get('non_patent_refs',[]),'busy':_RUNNING.get(row['id'],'')}

def _pdf_ok(p):
    try:
        if p.is_symlink() or not p.is_file() or p.stat().st_size>25*1024*1024:return False
        with p.open('rb') as f:return f.read(5)==b'%PDF-'
    except OSError:return False

def _tlog(work,msg):
    try:
        with (work/'run.log').open('a',encoding='utf-8') as f:f.write('['+time.strftime('%H:%M:%S')+'] '+msg+'\n')
    except OSError:pass

def _register(tid,work,items):
    import db
    row=db.task_get(tid)
    try:res=json.loads(row['result'] or '{}')
    except (ValueError,TypeError):res={}
    keep=[f for f in res.get('files',[]) if isinstance(f,dict) and not str(f.get('name','')).endswith('.pdf')]
    pdfs=[]
    for label in sorted(items,key=lambda x:int(x[1:]) if x[1:].isdigit() else 999):
        it=items[label]
        for name in ([it['file']] if it.get('file') else [])+[j['file'] for j in it.get('jp_family',[])]:
            p=work/'out'/name
            if _pdf_ok(p):pdfs.append({'name':name,'size':p.stat().st_size})
    res['files']=keep+pdfs
    db.task_update(tid,result=json.dumps(res,ensure_ascii=False))

def _download_locked(row,label,want,ident,cfg):
    import db
    tid=row['id'];work=_work(row,cfg);case=ident.get('case_number','')
    prefix=archive_prefix(case,tid);head=prefix+'-'+label+'-';expected=canonical_pn(want['pn'])
    config=json.loads(read_regular(CONFIG,64*1024))
    if config.get('base_url','https://connect.zhihuiya.com').rstrip('/')!='https://connect.zhihuiya.com' or not isinstance(config.get('api_key'),str) or not config['api_key']:raise SafeError('智慧芽服务配置无效')
    attempt=secrets.token_hex(12)
    payload={'attempt':attempt,'work':str(work),'source':None,'options':{'case_number':case,'cited':[]},'resume':None,'item':{'label':label},'api_key':config['api_key']}
    (work/'state/item_outcome.json').unlink(missing_ok=True)
    env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','HOME':str(work),'TMPDIR':str(work/'state'),'PYTHONDONTWRITEBYTECODE':'1'}
    argv=['/usr/bin/setpriv','--reuid=65534','--regid=65534','--clear-groups','--no-new-privs','/usr/bin/python3','-I','-B',str(HERE/'cited_worker.py')]
    _tlog(work,'单件下载 '+label+' '+want['pn']+'：开始（只调用智慧芽，不调用模型）')
    proc=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,cwd=work,env=env,start_new_session=True,text=True)
    proc.stdin.write(json.dumps(payload,ensure_ascii=False));proc.stdin.close();payload.pop('api_key',None)
    try:proc.wait(timeout=300)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid,signal.SIGTERM)
        try:proc.wait(timeout=3)
        except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait()
        raise SafeError('下载超时，可稍后重试')
    try:outcome=json.loads(read_regular(work/'state/item_outcome.json',512*1024))
    except (OSError,ValueError):raise SafeError('下载进程结果无效')
    if outcome.get('attempt')!=attempt:raise SafeError('下载进程结果无效')
    entry=outcome.get('item') if isinstance(outcome.get('item'),dict) else {}
    rec={'status':'failed','file':'','jp_family':[],'no_jp':'','error':str(outcome.get('error') or '')[:200],'at':time.strftime('%Y-%m-%d %H:%M:%S'),'api_calls':outcome.get('api_calls',0)}
    if entry.get('label')==label:
        try:same=canonical_pn(entry.get('pn',''))==expected
        except SafeError:same=False
        if not same:raise SafeError('下载结果公开号错配')
        st=entry.get('status');rec['status']=st if st in _ITEM_STATUS else 'failed'
        if st=='success':
            f=entry.get('file','')
            try:ok=isinstance(f,str) and f.startswith(head) and f.endswith('.pdf') and canonical_pn(f[len(head):-4])==expected and _pdf_ok(work/'out'/f)
            except SafeError:ok=False
            if not ok:rec.update(status='failed',error='本体文件未通过核验')
            else:rec['file']=f
        for jp in entry.get('jp_family') or []:
            pn=jp.get('pn','') if isinstance(jp,dict) else ''
            if isinstance(pn,str) and re.fullmatch(r'(?:JP|JPWO|WO)\d{4,14}A[12]?',pn) and jp.get('file')==head+'日文同族-'+pn+'.pdf' and _pdf_ok(work/'out'/jp['file']):
                rec['jp_family'].append({'pn':pn,'file':jp['file']})
        nj=[x.get('reason','') for x in outcome.get('no_jp_family') or [] if isinstance(x,dict)]
        rec['no_jp']=str(nj[0])[:200] if nj else ''
        if not rec['error'] and rec['status']!='success':
            rec['error']={'not_found':'智慧芽未检索到该公开号','download_failed':'本体下载失败','no_pdf':'智慧芽没有该文献的PDF'}.get(rec['status'],'下载失败')
    verified={rec['file']}|{j['file'] for j in rec['jp_family']}
    for p in (work/'out').glob(head+'*.pdf'):
        if p.name not in verified:p.unlink(missing_ok=True)
    st=_list_state(work);items=st[1] if st else {}
    items[label]=rec;store(work/'state/items.json',items)
    _register(tid,work,items)
    _tlog(work,'单件下载 '+label+'：'+rec['status']+('；日文同族 '+'、'.join(j['pn'] for j in rec['jp_family']) if rec['jp_family'] else '')+('；'+rec['error'] if rec['error'] else '')+'；API调用 '+str(rec['api_calls'])+' 次')
    return rec

def start_item(row,label,cfg):
    if not isinstance(label,str) or not re.fullmatch(r'D[1-9][0-9]?',label):raise SafeError('编号无效')
    if not row or not list_mode(row):raise SafeError('该任务不支持单件下载')
    work=_work(row,cfg);st=_list_state(work)
    if not st:raise SafeError('识别清单缺失')
    ident,items=st
    want=next((c for c in ident['cited'] if isinstance(c,dict) and c.get('label')==label),None)
    if not want:raise SafeError('清单中没有该对比文件')
    prev=items.get(label) or {}
    if prev.get('status')=='success' and _pdf_ok(work/'out'/prev.get('file','')):raise SafeError('这篇已经下载过，直接点文件链接即可')
    tid=row['id']
    with _ITEM_GUARD:lock=_ITEM_LOCKS.setdefault(tid,threading.Lock())
    if not lock.acquire(blocking=False):raise SafeError('这件任务有一篇正在下载，请稍候再点')
    _RUNNING[tid]=label
    def go():
        try:_download_locked(row,label,want,ident,cfg)
        except Exception as e:
            msg=str(e) if isinstance(e,SafeError) else '下载失败，请稍后重试'
            try:
                cur=_list_state(work);its=cur[1] if cur else {}
                its[label]={'status':'failed','file':'','jp_family':[],'no_jp':'','error':msg[:200],'at':time.strftime('%Y-%m-%d %H:%M:%S')}
                store(work/'state/items.json',its);_tlog(work,'单件下载 '+label+'：失败；'+msg)
            except Exception:pass
        finally:
            _RUNNING.pop(tid,None);lock.release()
    threading.Thread(target=go,daemon=True,name='cited-item-'+tid).start()

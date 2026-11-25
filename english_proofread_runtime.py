"""52742 English-only bridge. JA keeps the existing upstream route unchanged."""
import sys
sys.dont_write_bytecode=True
import base64,hashlib,json,os,pathlib,re,secrets,shutil,signal,stat,subprocess,tempfile,time
HERE=pathlib.Path(__file__).resolve().parent
OVERLAY=HERE/'vendor/proofread-en'
MAX_REPORT=40*1024*1024


def regular(path,limit):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as f:
        meta=os.fstat(f.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_size>limit:raise ValueError('结果无效或超过大小限制')
        return f.read(limit+1)


def run(tid,params,workdir,log,source,translation,term=None,*,offline=False):
    import db
    if not re.fullmatch('[0-9a-f]{16}',tid):raise ValueError('任务编号无效')
    if not OVERLAY.is_dir() or OVERLAY.is_symlink():raise ValueError('英文校对兼容组件未安装')
    mode=params.get('mode','full')
    if mode not in ('full','fast'):raise ValueError('校对模式无效')
    uid=1_000_000_000+secrets.randbelow(1_000_000_000)
    work=pathlib.Path(tempfile.mkdtemp(prefix='proofread-en-'))
    current=lambda:db.task_get(tid)
    def canceled():
        row=current();return not row or row['status']=='canceled'
    def terminate(p):
        try:os.killpg(p.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        p.wait()
    proc=None
    try:
        os.chown(work,0,uid);work.chmod(0o710)
        inbox=work/'in';inbox.mkdir(mode=0o755)
        for name,raw in (('src.docx',source),('trans.docx',translation)):
            p=inbox/name;p.write_bytes(raw);p.chmod(0o444)
        term_name=None
        if term:
            suffix=pathlib.Path(term).suffix.lower()
            if suffix not in ('.csv','.tsv','.txt','.md','.json','.xlsx','.docx'):raise ValueError('术语文件格式无效')
            term_name='terms'+suffix;p=inbox/term_name;p.write_bytes(regular(term,5*1024*1024));p.chmod(0o444)
        inbox.chmod(0o555)
        for name in ('result','state'):
            p=work/name;p.mkdir(mode=0o700);os.chown(p,uid,uid)
        attempt=secrets.token_hex(12)
        payload={'attempt':attempt,'work':str(work),'case_no':params.get('case_no') or '任务-'+tid,'mode':mode,'term_name':term_name,'offline':offline}
        if not offline:
            sys.path.insert(0,'/opt/skill-server');import llm
            payload['llm']={k:llm.config()[k] for k in ('key','base','model')}
            if not payload['llm']['key']:raise ValueError('校对模型未配置')
        env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','HOME':str(work),'TMPDIR':str(work/'state'),'PYTHONDONTWRITEBYTECODE':'1','LANGSMITH_TRACING':'false','LANGCHAIN_TRACING_V2':'false'}
        argv=['/usr/bin/setpriv',f'--reuid={uid}',f'--regid={uid}','--clear-groups','--no-new-privs','/usr/bin/python3','-I','-B',str(HERE/'english_proofread_worker.py')]
        if offline:argv=['/usr/bin/unshare','--net',*argv]
        if canceled():raise ValueError('任务已取消，未启动英文校对')
        log('启动英文→中文校对；保持完整审阅及独立核验流程')
        proc=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,cwd=work,env=env,start_new_session=True,text=True)
        raw=json.dumps(payload,ensure_ascii=False);payload.pop('llm',None)
        proc.stdin.write(raw);proc.stdin.close();raw=None
        deadline=time.monotonic()+5410
        while proc.poll() is None:
            if canceled():raise ValueError('任务已取消，英文校对结果未交付')
            if time.monotonic()>deadline:raise ValueError('英文校对超时，结果未交付')
            time.sleep(.25)
        terminate(proc)
        obj=json.loads(regular(work/'state/outcome.json',256*1024))
        if obj.get('attempt')!=attempt:raise ValueError('英文校对结果不属于本次任务')
        u=obj.get('usage') or {};ti=int(u.get('prompt_tokens',0));to=int(u.get('completion_tokens',0))
        import pipes
        outcome={'tokens_in':ti,'tokens_out':to,'cost':pipes._cost(ti,to),'note':'english-proofread-'+mode,'files':[],'status':obj.get('status','failed'),'error':obj.get('error','')}
        if obj.get('status')!='done':return outcome
        name=obj.get('report')
        if not isinstance(name,str) or '/' in name or '\\' in name or not name.endswith('.html'):raise ValueError('英文报告文件名无效')
        report=regular(work/'result'/name,MAX_REPORT)
        if b'<html' not in report[:2048].lower() and b'<!doctype html' not in report[:2048].lower():raise ValueError('英文报告无效')
        if canceled():raise ValueError('任务已取消，英文校对结果未交付')
        out=pathlib.Path(workdir)/'out';out.mkdir(exist_ok=True)
        dest=out/(tid+'-report.html')
        fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'wb') as f:f.write(report)
        outcome['files']=[{'name':dest.name,'size':len(report)}]
        outcome.update(direction='en>zh',pipeline=obj.get('pipeline'),mode=mode)
        log('英文校对完成，报告已通过方向及完整性核验')
        return outcome
    finally:
        if proc and proc.poll() is None:terminate(proc)
        # Only the known fresh, root-owned private execution directory is removed.
        shutil.rmtree(work)

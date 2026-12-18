"""Fixed, unprivileged DOCX template process; no model or shared-key use."""
import sys
sys.dont_write_bytecode=True
import json,os,pathlib,secrets,signal,stat,subprocess,time,threading
HERE=pathlib.Path(__file__).resolve().parent

def run(tid,params,work,cfg,log):
    import db,skill_runtime
    work=pathlib.Path(work).resolve()
    skill=next((r for r in skill_runtime.catalog(cfg,True,apply_portal_state=False) if r['id']=='patent-new-application-template'),None)
    if not skill:raise ValueError('套模板技能在上游不可用')
    if params.get('skill_id')!='patent-new-application-template' or params.get('workflow')!='template':raise ValueError('套模板执行契约无效')
    attachments=params.get('attachments',[])
    if not any(a.get('file')=='file1.docx' for a in attachments):raise ValueError('套模板需要中文源稿文档')
    if (work/'in').is_symlink() or not (work/'in').is_dir():raise ValueError('任务输入目录无效')
    for folder in ('out','state'):
        path=work/folder
        if path.is_symlink():raise ValueError('任务输出目录无效')
        path.mkdir(exist_ok=True)
        if path.is_symlink():raise ValueError('任务输出目录无效')
        path.chmod(0o700);os.chown(path,65534,65534)
    for p in (work/'in').iterdir():
        if p.is_symlink() or not p.is_file():raise ValueError('任务输入目录无效')
        p.chmod(0o444)
    (work/'in').chmod(0o555);work.chmod(0o755)
    attempt=secrets.token_hex(12)
    payload={'attempt':attempt,'work':str(work),'source':'file1.docx','options':params['template_options'],'resume':params.get('resume'),'reference_names':[a.get('name','') for a in attachments if a.get('file')!='file1.docx']}
    env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','HOME':str(work),'TMPDIR':str(work/'state'),'PYTHONDONTWRITEBYTECODE':'1'}
    argv=['/usr/bin/unshare','--net','/usr/bin/setpriv','--reuid=65534','--regid=65534','--clear-groups','--no-new-privs','/usr/bin/python3','-I','-B',str(HERE/'template_worker.py')]
    log('启动受控套模板进程（不调用模型）')
    proc=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,cwd=work,env=env,start_new_session=True,text=True)
    proc.stdin.write(json.dumps(payload,ensure_ascii=False));proc.stdin.close()
    deadline=time.monotonic()+190;terminated=None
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
    target=work/'state/outcome.json'
    try:
        fd=os.open(target,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'r',encoding='utf-8') as f:
            meta=os.fstat(f.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_size>256*1024:raise ValueError('结果文件无效或过大')
            outcome=json.load(f)
        if not isinstance(outcome,dict):outcome={}
    except (OSError,ValueError):outcome={}
    if outcome.get('attempt')!=attempt:outcome={'status':'failed','error':'套模板进程未生成本次结果（依赖、超时或进程异常）','files':[]}
    if terminated:outcome={'status':terminated,'error':'任务已取消' if terminated=='canceled' else '套模板运行超时','files':[]}
    if outcome.get('status') not in ('done','failed','paused','canceled'):outcome={'status':'failed','error':'套模板结果状态无效','files':[]}
    # Parent revalidates every declared artifact before the HTTP download gate can expose it.
    declared=[]
    for file in outcome.get('files',[]):
        name=file.get('name') if isinstance(file,dict) else None
        if not isinstance(name,str) or pathlib.Path(name).name!=name or '/' in name or '\\' in name or len(name)>160:raise ValueError('套模板产物名称无效')
        p=work/'out'/name
        if p.is_symlink() or not p.is_file() or p.suffix not in ('.docx','.html','.json') or p.stat().st_size>80*1024*1024:raise ValueError('套模板产物无效')
        declared.append({'name':name,'size':p.stat().st_size})
    outcome['files']=declared
    if outcome.get('status')=='paused':
        p=outcome.get('pending')
        if not isinstance(p,dict) or any(not isinstance(p.get(k),str) or not p[k] for k in ('interrupt_id','question')):raise ValueError('套模板确认状态无效')
        p['digest']=skill_runtime.pending_digest({'interrupt_id':p['interrupt_id'],'question':p['question']},work)
        stage=work/'state'/('outcome-parent-'+secrets.token_hex(12)+'.tmp')
        fd=os.open(stage,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as f:
                json.dump(outcome,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
            os.chown(stage,65534,65534,follow_symlinks=False);os.replace(stage,target)
        finally:
            if stage.exists():stage.unlink()
    current=db.task_get(tid)
    if current and current['status']=='canceled':outcome.update(status='canceled',files=[],error='任务已取消');outcome.pop('pending',None)
    outcome.update(tokens_in=0,tokens_out=0,cost=0,note='deterministic-template',skill_id=params['skill_id'])
    log('套模板进程结束：'+outcome['status'])
    return outcome

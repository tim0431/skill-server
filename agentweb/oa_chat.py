"""Read-only public OA conversation projection. Never deserialize executable objects.
Only request_input questions/replies and plain assistant answers are public; tools,
system prompts, reasoning blocks, document extracts and audit trace stay private.
"""
import sys
sys.dont_write_bytecode = True
import hashlib, json, os, pathlib, re, sqlite3, subprocess, threading, resource
WORK_ROOT = (pathlib.Path(__file__).resolve().parent / 'work').resolve()
SDK = pathlib.Path('/opt/skill-server/experiments/deepagents-0.7.39-v1/venv/bin/python')
MAX_BYTES = 96 * 1024 * 1024
_CACHE = {}; _LOCK = threading.Lock()


def is_oa(row, params):
    """哪些任务有对话窗口。OA 辅助与**全部技能任务**统一使用同一套对话数据；
    译文校对（kind=proofread）没有确认/补充环节，同族任务是内嵌页面，均不在此列。"""
    return row.get('kind') in ('oa', 'skill')


def decode(kind, raw):
    if kind == 'json': return json.loads(raw)
    if kind != 'msgpack': raise ValueError('unsupported serialization')
    import ormsgpack
    def ext(code, data):
        # The installed serializer uses ext 4/5 for message kwargs. No imports,
        # constructors, pickle, numpy reconstruction or eval are allowed here.
        if code not in (4, 5): return None
        value = ormsgpack.unpackb(data, ext_hook=ext, option=ormsgpack.OPT_NON_STR_KEYS)
        if not isinstance(value, (list, tuple)) or len(value) < 3: return None
        module, name, kw = value[:3]
        if (module not in ('langchain_core.messages.ai','langchain_core.messages.human','langchain_core.messages.tool','langchain_core.messages.system')
                or name not in ('AIMessage','HumanMessage','ToolMessage','SystemMessage') or not isinstance(kw, dict)): return None
        return dict(kw, type={'AIMessage':'ai','HumanMessage':'human','ToolMessage':'tool','SystemMessage':'system'}[name])
    return ormsgpack.unpackb(raw, ext_hook=ext, option=ormsgpack.OPT_NON_STR_KEYS)


def text_content(value):
    if isinstance(value, str): return value
    if isinstance(value, list):
        return '\n'.join(v['text'] for v in value if isinstance(v,dict) and v.get('type') in ('text','output_text') and isinstance(v.get('text'),str))
    return ''


def project(messages):
    rows=[]; asked={}; seen=set()
    def add(key, role, text, **extra):
        if text.strip() and key not in seen:
            seen.add(key); rows.append({'id':key,'role':role,'text':text,**extra})
    for i,m in enumerate(messages):
        if not isinstance(m,dict): continue
        mid=str(m.get('id') or ('snapshot-message-'+str(i)))
        if m.get('type') == 'ai':
            calls=m.get('tool_calls') or []
            if calls:
                for call in calls:
                    if not isinstance(call,dict) or call.get('name')!='request_input': continue
                    args=call.get('args');cid=call.get('id')
                    if not isinstance(args,dict) or not isinstance(cid,str) or not isinstance(args.get('question'),str): continue
                    asked[cid]=args['question'];add('question:'+cid,'assistant',args['question'],kind='question')
            elif not m.get('invalid_tool_calls') and not (m.get('additional_kwargs') or {}).get('tool_calls'):
                add('assistant:'+mid,'assistant',text_content(m.get('content')))
        elif m.get('type') == 'tool' and m.get('tool_call_id') in asked:
            # request_input returns the user's response. All other tool payloads
            # (including document contents) are excluded regardless of name.
            cid=m['tool_call_id'];add('reply:'+cid,'user',text_content(m.get('content')),question=asked[cid])
    return rows


def read_checkpoint(path, tid):
    path=pathlib.Path(path)
    if not path.is_file(): return []
    if path.is_symlink() or path.stat().st_size > MAX_BYTES: raise ValueError('unsafe checkpoint')
    con=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1)
    try:
        con.execute('PRAGMA query_only=ON')
        rows=con.execute("SELECT type,checkpoint FROM checkpoints WHERE thread_id=? AND checkpoint_ns='' ORDER BY checkpoint_id",(tid,))
        ordered={}; size=0
        def collect(messages):
            if not isinstance(messages,list): return
            for m in messages:
                if not isinstance(m,dict): continue
                mid=m.get('id')
                key=str(mid) if mid else hashlib.sha256(json.dumps(m,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()
                ordered[key]=m
        for kind,raw in rows:
            size+=len(raw)
            if size > MAX_BYTES: raise ValueError('history exceeds read guard')
            state=decode(kind,raw)
            values=state.get('channel_values',{}) if isinstance(state,dict) else {}
            messages=values.get('messages',[]) if isinstance(values,dict) else []
            collect(messages)
        # Installed SDK uses delta message channels: snapshots omit messages
        # while writes retains durable per-step message updates. Read only this
        # thread's root namespace and messages channel, never tool namespaces.
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='writes'").fetchone():
            for kind,raw in con.execute("SELECT type,value FROM writes WHERE thread_id=? AND checkpoint_ns='' AND channel='messages' ORDER BY checkpoint_id,task_id,idx",(tid,)):
                size+=len(raw)
                if size>MAX_BYTES:raise ValueError('history exceeds read guard')
                decoded=decode(kind,raw)
                collect(decoded if isinstance(decoded,list) else [decoded])
        return project(list(ordered.values()))
    finally: con.close()


def initial_message(row, params):
    if row['kind']=='oa':
        text='请分析本次审查意见通知书与当前权利要求。'
        attachments=[{'name':params.get('oa_file',''),'label':'审查意见通知书'},{'name':params.get('claims_file',''),'label':'当前权利要求'}]
    else:
        text=params.get('request','');attachments=[{'name':a.get('name',''),'label':'附件'} for a in params.get('attachments',[]) if isinstance(a,dict)]
    if params.get('case_no'): text+='\n案件编号：'+str(params['case_no'])
    return {'id':'initial','role':'user','text':text,'time':row.get('created',''),'attachments':attachments}


def merge(row, params, history):
    result=[initial_message(row,params),*history]
    # Accepted replies remain visible during queuing, before the SDK consumes
    # Command(resume). Storing in task params is atomic with paused -> queued.
    # 带附件的回复：交给模型的文本含 /in/ 文件说明（entry['sent']），聊天里只显示「[附件] 原文件名」。
    sent={e['sent']:e.get('response') for e in params.get('_oa_chat_replies',[])
          if isinstance(e,dict) and isinstance(e.get('sent'),str) and isinstance(e.get('response'),str)}
    for r in result:
        if r['role']=='user' and r.get('text') in sent:r['text']=sent[r['text']]
    cursor=0
    for entry in params.get('_oa_chat_replies',[]):
        if not isinstance(entry,dict): continue
        question=entry.get('question');response=entry.get('response')
        if not isinstance(question,str) or not isinstance(response,str): continue
        match=next((i for i in range(cursor+1,len(result)) if result[i]['role']=='assistant' and result[i].get('kind')=='question' and result[i]['text']==question),None)
        if match is None:
            result.append({'id':'accepted-question:'+str(entry.get('interrupt_id','')),'role':'assistant','text':question,'kind':'question'});match=len(result)-1
        end=next((i for i in range(match+1,len(result)) if result[i]['role']=='assistant' and result[i].get('kind')=='question'),len(result))
        if not any(r['role']=='user' and r.get('question')==question and r['text']==response for r in result[match+1:end]):
            result.insert(match+1,{'id':'accepted-reply:'+str(entry.get('interrupt_id','')),'role':'user','text':response,'question':question})
        cursor=match
    # Older tasks retain the last accepted response in params, even without the
    # new display-only list. Never fabricate older turns not actually saved.
    resume=params.get('resume') or {}
    if not params.get('_oa_chat_replies') and isinstance(resume.get('response'),str):
        response=resume['response']
        if not any(r['role']=='user' and r['text']==response for r in result[1:]):
            result.append({'id':'legacy-reply:'+str(resume.get('interrupt_id','')),'role':'user','text':response})
    res=json.loads(row.get('result') or '{}');pending=res.get('pending') if row.get('status')=='paused' else None
    if isinstance(pending,dict) and isinstance(pending.get('question'),str):
        question=pending['question']
        if not result or result[-1]['role']!='assistant' or result[-1]['text']!=question:
            result.append({'id':'pending:'+str(pending.get('interrupt_id','')),'role':'assistant','kind':'question','text':question})
    return result


def limited():
    resource.setrlimit(resource.RLIMIT_AS,(512*1024*1024,512*1024*1024))
    resource.setrlimit(resource.RLIMIT_CPU,(8,8))


def conversation(row, cfg):
    params=json.loads(row.get('params') or '{}')
    if not is_oa(row,params): return None
    tid=row['id'];root=pathlib.Path(cfg['work_root']).resolve();work=root/tid
    if not re.fullmatch('[0-9a-f]{16}',tid): raise ValueError('invalid task')
    path=work/'state/checkpoints.sqlite'
    if work.is_symlink() or (work/'state').is_symlink() or path.is_symlink():
        return {'messages':merge(row,params,[]),'error':'历史记录路径异常，未读取。'}
    def signature():
        return tuple((p.stat().st_size,p.stat().st_mtime_ns) if p.exists() else None for p in (path,path.with_name(path.name+'-wal')))
    error='';history=[]
    if path.is_file():
        key=(str(path),signature())
        with _LOCK: cached=_CACHE.get(key)
        if cached is not None: history=cached
        else:
            try:
                if root!=WORK_ROOT or not SDK.is_file(): raise ValueError('reader unavailable')
                command=['/usr/bin/unshare','--net','/usr/bin/setpriv','--reuid=65534','--regid=65534','--clear-groups','--no-new-privs',str(SDK),'-B',str(pathlib.Path(__file__).resolve()),'--checkpoint',str(path),tid]
                proc=subprocess.run(command,check=True,capture_output=True,text=True,timeout=10,env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','PYTHONDONTWRITEBYTECODE':'1'})
                data=json.loads(proc.stdout)
                if not isinstance(data,list) or any(not isinstance(r,dict) or r.get('role') not in ('user','assistant') or not isinstance(r.get('text'),str) for r in data): raise ValueError('bad public rows')
                history=data
                with _LOCK:
                    if len(_CACHE)>64:_CACHE.clear()
                    _CACHE[key]=history
            except Exception: error='聊天历史暂时读取失败，请刷新重试；未将日志代替聊天。'
    return {'messages':merge(row,params,history),'error':error}

if __name__=='__main__':
    if len(sys.argv)!=4 or sys.argv[1]!='--checkpoint':raise SystemExit(2)
    p=pathlib.Path(sys.argv[2]);tid=sys.argv[3]
    if not re.fullmatch('[0-9a-f]{16}',tid) or p!=WORK_ROOT/tid/'state/checkpoints.sqlite':raise SystemExit(2)
    limited()
    print(json.dumps(read_checkpoint(p,tid),ensure_ascii=False))

"""Execute the reviewed full English overlay under the task's unique low UID.
No provider or model key is written to files, environment, arguments or reports.
"""
import sys
sys.dont_write_bytecode=True
import hashlib,importlib.util,json,os,pathlib,resource,secrets,signal,threading,time
ROOT=pathlib.Path('/opt/skill-server/agentweb/vendor/proofread-en')


def store(path,value):
    temp=path.with_name(path.name+'-'+secrets.token_hex(8))
    with temp.open('x') as f:json.dump(value,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    os.replace(temp,path)


def load(path,name):
    spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec)
    sys.modules[name]=m;spec.loader.exec_module(m);return m


def main():
    data=json.load(sys.stdin);work=pathlib.Path(data['work']);attempt=data['attempt']
    usage={'calls':0,'prompt_tokens':0,'completion_tokens':0,'total_tokens':0};lock=threading.Lock()
    result={'attempt':attempt,'status':'failed','error':'英文校对工作进程未完成'}
    try:
        if not work.name.startswith('proofread-en-') or work.is_symlink() or work.stat().st_uid!=0:raise ValueError('invalid workspace')
        resource.setrlimit(resource.RLIMIT_AS,(1536*1024*1024,1536*1024*1024));resource.setrlimit(resource.RLIMIT_FSIZE,(80*1024*1024,80*1024*1024));resource.setrlimit(resource.RLIMIT_CPU,(5400,5400))
        signal.signal(signal.SIGALRM,lambda *a: (_ for _ in ()).throw(TimeoutError()));signal.alarm(5400)
        manifest=json.loads((ROOT/'manifest.json').read_text())
        for name,h in manifest['output_hashes'].items():
            p=ROOT/name
            if p.is_symlink() or hashlib.sha256(p.read_bytes()).hexdigest()!=h:raise ValueError('overlay changed')
        # Import original model transport only. config() is replaced before any
        # health/chat call, so the low-UID worker never reads the global key file.
        model=load(pathlib.Path('/opt/skill-server/llm.py'),'llm')
        cfg=data.get('llm') or {}
        model.config=lambda:{'key':'','base':'','model':'',**cfg,'source':'stdin-private'}
        original_chat=model.chat
        start=time.monotonic()
        def chat(*args,**kwargs):
            with lock:
                if usage['calls']>=120 or time.monotonic()-start>5300:raise model.LLMError('英文校对运行预算耗尽')
                usage['calls']+=1;store(work/'state/usage.json',usage)
            kwargs['retries']=0
            try:res=original_chat(*args,**kwargs)
            except Exception:raise model.LLMError('模型请求失败，请重试；未泄露原文、响应正文或凭据') from None
            with lock:
                u=res.get('usage') or {}
                for k in ('prompt_tokens','completion_tokens','total_tokens'):usage[k]+=int(u.get(k,0))
                store(work/'state/usage.json',usage)
            return res
        model.chat=chat
        sys.path.insert(0,str(ROOT))
        runner=load(ROOT/'runner.py','english_runner')
        src=work/'in/src.docx';trans=work/'in/trans.docx';term=work/'in'/data['term_name'] if data.get('term_name') else None
        use_ai=not data.get('offline',False)
        report,stats=runner.run_task(src,trans,work/'result',term,data['case_no'],use_ai=use_ai,mode=data['mode'],keep_work=False)
        if not stats.get('report_ok') or not report.is_file() or report.is_symlink():raise ValueError('no verified report')
        if stats.get('preflight',{}).get('pair')!='en>zh':raise ValueError('unexpected direction')
        if use_ai and stats.get('pipeline')!='agent':raise ValueError('AI degraded')
        # No hidden reasoning, source snippets or stack traces enter global logs.
        result={'attempt':attempt,'status':'done','error':'','report':report.name,'mode':data['mode'],'direction':'en>zh','pipeline':stats.get('pipeline'),'offline':not use_ai,'usage':dict(usage),'failed_scripts':len(stats.get('failed') or []),'c_ran':stats.get('ai',{}).get('c_ran')}
    except Exception:
        result={'attempt':attempt,'status':'failed','error':'英文校对未通过执行或完整性核验；未交付降级报告。','usage':dict(usage)}
    finally:
        store(work/'state/outcome.json',result)
        signal.alarm(0)


if __name__=='__main__':main()

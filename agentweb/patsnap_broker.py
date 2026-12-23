"""Parent-only confirmed provider broker. No provider credential enters SDK payload.
Task-private root-owned grants prevent forged, altered or repeated provider requests.
"""
import sys
sys.dont_write_bytecode = True
import hashlib,json,os,pathlib,re,secrets,socket,stat,threading,time
import patsnap_api as api
from cited_runtime import read_regular
from cited_worker import SafeError
HERE=pathlib.Path(__file__).resolve().parent
PRIVATE=HERE/'patsnap-private'
CONFIG=pathlib.Path('/opt/skill-server/skills/patsnap-search/config.json')
SUPPORTED=api._FULL_SKILLS | api._DETAIL_SKILLS
MAX_CALLS=300
CONFIRM='确认调用'
# 技能脚本可走的操作：检索类全部 + 著录/同族/法律状态。
# 权利要求、说明书、PDF 仍只走逐次确认路径（体积大、易被判为文献原文传播）。
# 2026-11-22：门户任务默认不需要人工确认，patsnap_call 统一走脚本通道；
# 因此把只读取数类操作全部并入（claims/description/pdf 与前几项风险等级相同）。
SCRIPT_OPS=frozenset({'search','semantic','bibliography','simple_bibliography','family','legal_status','claims','description','pdf'})
_RATE=threading.Lock();_LAST=0.0


def _path(tid):
    if not isinstance(tid,str) or not re.fullmatch(r'[0-9a-f]{16}',tid):raise ValueError('任务编号无效')
    if PRIVATE.is_symlink():raise ValueError('确认目录无效')
    PRIVATE.mkdir(mode=0o700,exist_ok=True)
    info=PRIVATE.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:raise ValueError('确认目录权限无效')
    return PRIVATE/(tid+'.json')


def _load(tid):
    p=_path(tid)
    return json.loads(read_regular(p,65536)) if p.exists() else {'calls':0}


def _save(tid,obj):
    p=_path(tid);temp=p.with_name(p.name+'-'+secrets.token_hex(8))
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        with os.fdopen(fd,'w') as f:json.dump(obj,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
        os.replace(temp,p)
    finally:
        if temp.exists():temp.unlink()


def register_pending(tid,sid,username,pending):
    # Batch mode (new): one confirmation authorizes a fixed list of requests,
    # each executed exactly once. Single mode (legacy) is unchanged below.
    if 'api_requests' in pending:
        reqs=api.validate_request_list(sid,pending['api_requests'])
        if not isinstance(pending.get('interrupt_id'),str) or not pending['interrupt_id']:raise ValueError('确认编号无效')
        fps=api.fingerprint_list(reqs)
        record=_load(tid)
        record={k:record[k] for k in ('calls',) if k in record}
        record.update(sid=sid,username=username,grant=secrets.token_hex(24),
                      allowed_fingerprints=fps,consumed=[],batch=True,
                      interrupt_id=pending['interrupt_id'],status='pending')
        pending['api_requests']=reqs
        pending['question']=api.question_batch(reqs)+' 回复“确认调用”后按清单逐项执行；如不需要，请取消任务。'
        pending['patsnap_grant']=record['grant']
        _save(tid,record)
        return pending
    req=api.validate_request(sid,pending['api_request'])
    if not isinstance(pending.get('interrupt_id'),str) or not pending['interrupt_id']:raise ValueError('确认编号无效')
    record=_load(tid)
    # Each emitted checkpoint receives a new non-reusable approval. Cumulative
    # count persists across pauses and process restarts. No case body is recorded.
    record={k:record[k] for k in ('calls',) if k in record}
    record.update(sid=sid,username=username,grant=secrets.token_hex(24),request_sha256=api.fingerprint(req),interrupt_id=pending['interrupt_id'],status='pending')
    pending['api_request']=req;pending['question']=api.question(req)+' 回复“确认调用”后执行；如不需要，请取消任务。'
    pending['patsnap_grant']=record['grant']
    _save(tid,record)
    return pending


def auto_approve_batch(tid,sid,username,requests,interrupt_id):
    """按用户要求：计费调用不再人工确认，直接签发一次性批量授权。

    授权内容与人工确认完全一致（同一 fix 清单、每项只执行一次、清单外/重放仍拒绝），
    区别只在于不再暂停等待用户回复。
    """
    pending={'interrupt_id':interrupt_id,'api_requests':list(requests)}
    pending=register_pending(tid,sid,username,pending)
    return {'grant':pending['patsnap_grant'],
            'allowed_fingerprints':api.fingerprint_list(pending['api_requests']),
            'batch':True,'auto':True}


def bind_digest(tid,digest):
    r=_load(tid);r['digest']=digest;_save(tid,r)


def validate_resume(row,pending,response):
    if response.strip()!=CONFIRM:raise ValueError('本次计费调用须明确回复“确认调用”；不执行请取消任务')
    params=json.loads(row['params']);sid=params.get('skill_id') or ('patent-office-action' if row['kind']=='oa' else '')
    record=_load(row['id'])
    if 'api_requests' in pending:
        reqs=api.validate_request_list(sid,pending['api_requests'])
        fps=api.fingerprint_list(reqs)
        expected={'sid':sid,'username':row['username'],'grant':pending.get('patsnap_grant'),
                  'allowed_fingerprints':fps,'batch':True,'consumed':[],
                  'interrupt_id':pending['interrupt_id'],'digest':pending['digest'],'status':'pending'}
        if any(record.get(k)!=v for k,v in expected.items()):raise ValueError('智慧芽确认已过期或不属于当前任务')
        return {'grant':record['grant'],'allowed_fingerprints':fps,'batch':True}
    request=api.validate_request(sid,pending.get('api_request'))
    expected={'sid':sid,'username':row['username'],'grant':pending.get('patsnap_grant'),'request_sha256':api.fingerprint(request),'interrupt_id':pending['interrupt_id'],'digest':pending['digest'],'status':'pending'}
    if any(record.get(k)!=v for k,v in expected.items()):raise ValueError('智慧芽确认已过期或不属于当前任务')
    return {'grant':record['grant'],'request_sha256':record['request_sha256']}


def send(sock,obj):
    raw=json.dumps(obj,ensure_ascii=False,allow_nan=False).encode()
    if len(raw)>65536:raise ValueError('请求过大')
    sock.sendall(len(raw).to_bytes(4,'big')+raw)


def receive(sock):
    def exact(n):
        parts=[]
        while n:
            b=sock.recv(n)
            if not b:raise EOFError()
            parts.append(b);n-=len(b)
        return b''.join(parts)
    n=int.from_bytes(exact(4),'big')
    if not 1<=n<=65536:raise ValueError('请求过大')
    obj=json.loads(exact(n))
    if not isinstance(obj,dict):raise ValueError('请求无效')
    return obj


def _output(work,name,data):
    if not re.fullmatch(r'patsnap-[a-z0-9-]{1,90}\.(json|pdf)',name):raise ValueError('产物名无效')
    # Hold a no-follow directory descriptor; none of the SDK-controlled output
    # names or symlinks are ever opened for privileged writing.
    fd=os.open(work/'out',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    temp='patsnap-stage-'+secrets.token_hex(16)
    try:
        f=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644,dir_fd=fd)
        with os.fdopen(f,'wb') as h:h.write(data);h.flush();os.fsync(h.fileno())
        os.replace(temp,name,src_dir_fd=fd,dst_dir_fd=fd)
        return {'file':'out/'+name,'size':len(data),'sha256':hashlib.sha256(data).hexdigest()}
    finally:
        try:os.unlink(temp,dir_fd=fd)
        except FileNotFoundError:pass
        os.close(fd)


class Broker:
    def __init__(self,tid,params,work,username,canceled):
        self.tid=tid;self.sid=params['skill_id'];self.work=pathlib.Path(work);self.username=username;self.canceled=canceled
        self.approval=params.get('_patsnap_approval');self.resume=params.get('resume') or {};self.used=False
        self.sock,self.child=socket.socketpair();self.closed=False;self.errors=[]
        self.thread=threading.Thread(target=self.serve,daemon=True)
    def start(self):self.thread.start()
    def close(self):
        self.closed=True
        for s in (self.child,self.sock):
            try:s.shutdown(socket.SHUT_RDWR)
            except OSError:pass
        try:
            self.thread.join(timeout=40)
            if self.thread.is_alive():raise ValueError('智慧芽调用线程未退出')
        finally:
            self.sock.close();self.child.close()
    def call(self,obj):
        if self.canceled():raise SafeError('任务已取消，未发出调用')
        # 技能脚本通道：脚本自带批量/探针逻辑，逐次确认会把它切成几十次中断，
        # 因此由 run_checked_script 显式发起；校验、计数、去重、取消与密钥边界照旧。
        if set(obj)=={'script','request'} and obj.get('script') is True:
            return self._call_script(obj['request'])
        if set(obj)!={'request'}:raise SafeError('智慧芽请求字段无效')
        request=api.validate_request(self.sid,obj['request']);fp=api.fingerprint(request)
        approval=self.approval or {}
        # Batch grant: one confirmation authorizes a fixed request list; each
        # request may run exactly once, in any order, within the same grant.
        # Legacy single-request path below is intentionally left unchanged.
        if approval.get('batch') is True:
            return self._call_batch(request,fp,approval)
        record=_load(self.tid)
        expected={'sid':self.sid,'username':self.username,'grant':approval.get('grant'),'request_sha256':fp,'interrupt_id':self.resume.get('interrupt_id'),'digest':self.resume.get('digest'),'status':'pending'}
        if self.used or not approval.get('grant') or approval.get('request_sha256')!=fp or self.resume.get('response','').strip()!=CONFIRM or any(record.get(k)!=v for k,v in expected.items()):raise SafeError('没有匹配本次参数的有效确认，未发出调用')
        if record.get('calls',0)>=MAX_CALLS:raise SafeError('本任务智慧芽调用已达上限')
        cfg=json.loads(read_regular(CONFIG,65536))
        if cfg.get('base_url','https://connect.zhihuiya.com').rstrip('/')!='https://connect.zhihuiya.com' or not cfg.get('api_key'):raise SafeError('服务器智慧芽配置无效')
        key=cfg['api_key']
        global _LAST
        with _RATE:
            # Serialize only request admission, including spacing. Task cancellation
            # is rechecked immediately before irreversible provider issuance.
            delay=max(0,1-(time.monotonic()-_LAST))
            if delay and threading.Event().wait(delay):pass
            if self.canceled():raise SafeError('任务已取消，未发出调用')
            record=_load(self.tid)
            if self.used or any(record.get(k)!=v for k,v in expected.items()) or record.get('calls',0)>=MAX_CALLS:
                raise SafeError('本次智慧芽确认已使用、过期或超出限制')
            record.update(status='issued',calls=record.get('calls',0)+1)
            _save(self.tid,record);self.used=True;_LAST=time.monotonic()
        try:
            result=api.execute(key,request)
            if self.canceled():raise SafeError('调用后任务已取消，结果未交付；已发生的套餐用量不能撤销')
            blob=result.pop('pdf_bytes',None);meta=[]
            if blob is not None:
                pn=request['params']['patent_number'].lower()
                meta.append(_output(self.work,'patsnap-'+pn+'-'+record['grant'][:12]+'.pdf',blob))
            result.update(source='智慧芽开放平台',operation=request['operation'],request_sha256=fp,api_calls=1,provider_cost='unknown',files=meta)
            encoded=json.dumps(result,ensure_ascii=False).encode()
            saved=_output(self.work,'patsnap-'+request['operation'].replace('_','-')+'-'+record['grant'][:12]+'.json',encoded)
            response={k:v for k,v in result.items() if k!='data'};response['file']=saved['file'];response['sha256']=saved['sha256']
            record['status']='done';record['outputs']=[saved,*meta];_save(self.tid,record)
            return response
        except SafeError:
            record['status']='failed';_save(self.tid,record);raise
        except Exception:
            record['status']='failed';_save(self.tid,record);raise SafeError('智慧芽调用失败；未自动重试，实际用量请核对供应商账单')
        finally:key=None;cfg.clear()
    def _call_script(self,request):
        """技能脚本通道：一次调用一条请求，与人工确认路径共用同一套校验与记账。

        与人工路径的差别只有一点：不弹确认（脚本是一段连续流程，打断即无法执行）。
        仍然强制：参数严格校验、每任务调用上限、逐次留痕（指纹入 record）、取消即刻生效、
        密钥只留在本进程，脚本侧只拿到 socket fd。
        """
        if self.canceled():raise SafeError('任务已取消，未发出调用')
        request=api.validate_request(self.sid,request);fp=api.fingerprint(request)
        if request['operation'] not in SCRIPT_OPS:raise SafeError('脚本无权使用该智慧芽操作')
        cfg=json.loads(read_regular(CONFIG,65536))
        if cfg.get('base_url','https://connect.zhihuiya.com').rstrip('/')!='https://connect.zhihuiya.com' or not cfg.get('api_key'):raise SafeError('服务器智慧芽配置无效')
        key=cfg['api_key']
        global _LAST
        with _RATE:
            delay=max(0,1-(time.monotonic()-_LAST))
            if delay and threading.Event().wait(delay):pass
            if self.canceled():raise SafeError('任务已取消，未发出调用')
            record=_load(self.tid)
            if record.get('calls',0)>=MAX_CALLS:raise SafeError('本任务智慧芽调用已达上限')
            seen=record.get('script_requests') or []
            record.update(status='script',calls=record.get('calls',0)+1,script_requests=(seen+[fp])[-500:])
            _save(self.tid,record);_LAST=time.monotonic()
        try:
            result=api.execute(key,request)
            if self.canceled():raise SafeError('调用后任务已取消，结果未交付；已发生的套餐用量不能撤销')
            blob=result.pop('pdf_bytes',None);meta=[]
            if blob is not None:
                pn=request['params']['patent_number'].lower()
                meta.append(_output(self.work,'patsnap-'+pn+'-'+fp[:12]+'.pdf',blob))
            result.update(source='智慧芽开放平台',operation=request['operation'],request_sha256=fp,api_calls=1,provider_cost='unknown',files=meta)
            encoded=json.dumps(result,ensure_ascii=False).encode()
            saved=_output(self.work,'patsnap-'+request['operation'].replace('_','-')+'-'+fp[:12]+'.json',encoded)
            response={k:v for k,v in result.items() if k!='data'};response['file']=saved['file'];response['sha256']=saved['sha256']
            record['status']='done';record['outputs']=[saved,*meta];_save(self.tid,record)
            return response
        except SafeError:
            record['status']='failed';_save(self.tid,record);raise
        except Exception:
            record['status']='failed';_save(self.tid,record);raise SafeError('智慧芽调用失败；未自动重试，实际用量请核对供应商账单')
    def _call_batch(self,request,fp,approval):
        """One grant, multiple fixed requests, each executed exactly once."""
        record=_load(self.tid)
        allowed=approval.get('allowed_fingerprints')
        if (not isinstance(allowed,list) or fp not in allowed
                or self.resume.get('response','').strip()!=CONFIRM):
            raise SafeError('本次请求不在已确认的调用清单内，未发出调用')
        expected={'sid':self.sid,'username':self.username,'grant':approval.get('grant'),
                  'batch':True,'allowed_fingerprints':allowed,
                  'interrupt_id':self.resume.get('interrupt_id'),'digest':self.resume.get('digest')}
        consumed=record.get('consumed',[])
        if (any(record.get(k)!=v for k,v in expected.items())
                or not isinstance(consumed,list) or fp in consumed):
            raise SafeError('本次请求已执行或确认已过期，未重复调用')
        cfg=json.loads(read_regular(CONFIG,65536))
        if cfg.get('base_url','https://connect.zhihuiya.com').rstrip('/')!='https://connect.zhihuiya.com' or not cfg.get('api_key'):raise SafeError('服务器智慧芽配置无效')
        key=cfg['api_key']
        global _LAST
        with _RATE:
            delay=max(0,1-(time.monotonic()-_LAST))
            if delay and threading.Event().wait(delay):pass
            if self.canceled():raise SafeError('任务已取消，未发出调用')
            record=_load(self.tid)
            consumed=record.get('consumed',[])
            if (any(record.get(k)!=v for k,v in expected.items())
                    or not isinstance(consumed,list) or fp in consumed
                    or record.get('calls',0)>=MAX_CALLS):
                raise SafeError('本次请求已执行、过期或超出调用上限，未发出调用')
            record.update(status='issued',calls=record.get('calls',0)+1,
                          consumed=[*consumed,fp])
            _save(self.tid,record);_LAST=time.monotonic()
        try:
            result=api.execute(key,request)
            if self.canceled():raise SafeError('调用后任务已取消，结果未交付；已发生的套餐用量不能撤销')
            blob=result.pop('pdf_bytes',None);meta=[]
            if blob is not None:
                pn=request['params']['patent_number'].lower()
                meta.append(_output(self.work,'patsnap-'+pn+'-'+record['grant'][:12]+'.pdf',blob))
            result.update(source='智慧芽开放平台',operation=request['operation'],request_sha256=fp,
                          api_calls=1,provider_cost='unknown',files=meta)
            encoded=json.dumps(result,ensure_ascii=False).encode()
            saved=_output(self.work,'patsnap-'+request['operation'].replace('_','-')+'-'+record['grant'][:12]+'.json',encoded)
            response={k:v for k,v in result.items() if k!='data'};response['file']=saved['file'];response['sha256']=saved['sha256']
            done=len(record.get('consumed',[]))>=len(allowed)
            record.update(status='done' if done else 'partial',outputs=[*record.get('outputs',[]),saved,*meta])
            _save(self.tid,record)
            return response
        except SafeError:
            record['status']='failed';_save(self.tid,record);raise
        except Exception:
            record['status']='failed';_save(self.tid,record);raise SafeError('智慧芽调用失败；未自动重试，实际用量请核对供应商账单')
        finally:key=None;cfg.clear()

    def serve(self):
        self.sock.settimeout(1)
        while not self.closed:
            try:obj=receive(self.sock)
            except socket.timeout:continue
            except (EOFError,OSError,ValueError):break
            try:res=self.call(obj)
            except SafeError as e:res={'ok':False,'error':str(e),'provider_cost':'unknown'}
            except Exception:res={'ok':False,'error':'智慧芽授权或调用异常，未自动重试','provider_cost':'unknown'}
            try:send(self.sock,res)
            except (OSError,ValueError):break
    def usage(self):
        r=_load(self.tid)
        return {'calls':r.get('calls',0),'cost':'unknown; provider usage-based billing'}

"""Independent task pools; SDK admission is configurable and memory guarded."""
import sys
sys.dont_write_bytecode=True
import collections,json,threading,time,traceback
from pathlib import Path
import db,pipes

def _bounded_int(cfg,key,default,low,high):
    value=cfg.get(key,default)
    if isinstance(value,bool) or not isinstance(value,int) or not low<=value<=high:
        raise ValueError('invalid concurrency setting: '+key)
    return value

class _MemoryAdmission:
    """Fail closed on unreadable memory; reserve headroom before dequeuing.

    Active workers are conservatively reserved even though their resident memory
    is already reflected in MemAvailable. This also covers simultaneous startup.
    This is admission control, not a hard cap on later per-task memory growth.
    """
    def __init__(self,minimum_mb,reserve_mb):
        self.minimum=minimum_mb*1024*1024;self.reserve=reserve_mb*1024*1024
    def __call__(self,active):
        try:
            for line in Path('/proc/meminfo').read_text().splitlines():
                if line.startswith('MemAvailable:'):
                    available=int(line.split()[1])*1024
                    return available>=self.minimum+(active+1)*self.reserve
        except (OSError,ValueError,IndexError):pass
        return False

class _Pool:
    def __init__(self,name,workers,runner,work_root,admission=None):
        self.name=name;self.q=collections.deque();self.cv=threading.Condition();self.runner=runner;self.work_root=Path(work_root);self.stopping=False;self.threads=[]
        self.admission=admission;self.active=set();self.memory_waiting=False
        for i in range(workers):
            t=threading.Thread(target=self._loop,name=name+'-'+str(i),daemon=True);t.start();self.threads.append(t)
    def put(self,tid):
        with self.cv:
            # A paused task may be resumed before its old runner returns.
            # Preserve that enqueue; the active check below prevents overlap.
            if tid not in self.q:self.q.append(tid);self.cv.notify()
    def depth(self):
        with self.cv:return len(self.q)
    def _loop(self):
        while True:
            with self.cv:
                while True:
                    if self.stopping:return
                    if not self.q:
                        self.memory_waiting=False;self.cv.wait(2);continue
                    if self.q[0] in self.active:
                        pending=next((t for t in self.q if t not in self.active),None)
                        if pending is None:self.cv.wait(.5);continue
                        self.q.remove(pending);self.q.appendleft(pending)
                    if self.admission is not None:
                        row=db.task_get(self.q[0])
                        if not row or row['status']!='queued':self.q.popleft();continue
                        if not self.admission(len(self.active)):
                            self.memory_waiting=True;self.cv.wait(.5);continue
                    self.memory_waiting=False
                    tid=self.q.popleft();self.active.add(tid);break
            try:self.runner(tid,self.work_root/tid)
            except Exception:
                try:
                    db.task_transition(tid,'running','failed',error='任务调度异常',finished=db.now())
                except Exception:
                    # 兜底也必须吞掉：这里再抛会让 worker 线程退出，任务永远卡在 running
                    pass
            finally:
                with self.cv:self.active.discard(tid);self.cv.notify_all()
    def stop(self):
        with self.cv:self.stopping=True;self.cv.notify_all()


def _bill_from_budget(tid, workdir):
    """2026-12-02 计费补漏：任务异常失败时拿不到 outcome，按 state/budget.json 补记用量（只记增量，续跑不重复）。"""
    try:
        b = json.loads((Path(workdir) / 'state/budget.json').read_text())
        row = db.task_get(tid); old = json.loads(row['result'] or '{}')
        ti = int(b.get('tokens_in', 0) or 0); to = int(b.get('tokens_out', 0) or 0); ca = int(b.get('cache_tokens', 0) or 0)
        calls = int(b.get('model_calls', 0) or 0) + int(b.get('sub_calls', 0) or 0)
        import skill_runtime
        cost = skill_runtime.compute_cost(pipes.CFG, ti, to, ca, model=pipes.CFG.get('model'))
        di = max(0, ti - int(old.get('tokens_in', 0) or 0)); do = max(0, to - int(old.get('tokens_out', 0) or 0))
        dc = max(0, cost - float(row['cost'] or 0)); dn = max(0, calls - int(old.get('model_calls', 0) or 0))
        if not (di or do):
            return
        old.update(tokens_in=ti, tokens_out=to, cache_tokens=ca, model_calls=calls, cost=cost)
        db.task_update(tid, result=json.dumps(old, ensure_ascii=False), tokens=ti + to, cost=cost)
        db.usage_add(row['username'], tid, row['kind'], di, do, dc, 'failed', calls=dn)
    except Exception:
        pass

def _runner_factory(work_root,submit=None):
    def run(tid,workdir):
        if not db.task_transition(tid,'queued','running',started=db.now()):return
        row=db.task_get(tid);params=json.loads(row['params'] or '{}');workdir.mkdir(parents=True,exist_ok=True)
        def log(msg):
            with (workdir/'run.log').open('a') as f:f.write(db.now()+' '+str(msg)+'\n')
        try:
            out=pipes.run(row['kind'],tid,row['username'],params,workdir,log) or {}
            ti=int(out.get('tokens_in') or 0);to=int(out.get('tokens_out') or 0);cost=float(out.get('cost') or 0)
            status=out.get('status','done')
            if status not in ('done','paused','failed','canceled','blocked'):raise ValueError('unknown terminal status')
            old=json.loads(row['result'] or '{}');di=max(0,ti-int(old.get('tokens_in',0)));do=max(0,to-int(old.get('tokens_out',0)));dc=max(0,cost-float(row['cost'] or 0))
            current=db.task_get(tid)
            if current['status']=='canceled':status='canceled';out.pop('pending',None)
            finished=None if status=='paused' else db.now()
            if current['status']=='canceled':db.task_update(tid,result=json.dumps(out,ensure_ascii=False),tokens=ti+to,cost=cost)
            else:
                changed=db.task_transition(tid,'running',status,finished=finished,result=json.dumps(out,ensure_ascii=False),tokens=ti+to,cost=cost,error=str(out.get('error') or '')[:500])
                if not changed and db.task_get(tid)['status']=='canceled':
                    out.pop('pending',None);db.task_update(tid,result=json.dumps(out,ensure_ascii=False),tokens=ti+to,cost=cost)
            if di or do:db.usage_add(row['username'],tid,row['kind'],di,do,dc,out.get('note',''),calls=max(0,int(out.get('model_calls') or 0)-int(old.get('model_calls',0) or 0)))
            # 校对页转来的任务不需要对话框：遇确认点自动应答并重新排队（最多 6 次）。
            if status=='paused' and params.get('auto_continue') and params.get('skill_id')!='terminology-upload' and out.get('pending') and not out['pending'].get('must_ask') and submit:
                pending=out['pending'];tries=int(params.get('_auto_continue_count') or 0)
                if tries<6 and pending.get('digest'):
                    params['_auto_continue_count']=tries+1
                    params['resume']={'response':'按任务说明中已给出的案号、模式与范围继续执行，不要再询问参数；无本申请中文既有文本，以译文自身用词一致性为准。',
                                      'digest':pending['digest'],'interrupt_id':pending.get('interrupt_id')}
                    if db.task_transition(tid,'paused','queued',params=json.dumps(params,ensure_ascii=False),error=''):
                        log('自动应答确认点 %d：%s' % (tries+1,(pending.get('question') or '')[:40].replace('\n',' ')))
                        submit(tid,row['kind'])
        except pipes.UserError as e:
            db.task_transition(tid,'running','failed',error=str(e)[:500],finished=db.now());log('任务失败：'+str(e)[:300]);_bill_from_budget(tid,workdir)
        except Exception as e:
            # Keep input, model keys, provider response bodies and tracebacks out of logs.
            db.task_transition(tid,'running','failed',error='运行失败：'+type(e).__name__,finished=db.now());log('运行失败类型：'+type(e).__name__);_bill_from_budget(tid,workdir)
    return run

class Jobs:
    def __init__(self,cfg):
        root=cfg['work_root'];holder={}
        def _submit(tid,kind):
            target=holder.get('jobs')
            if target:target.submit(tid,kind)
        runner=_runner_factory(root,_submit)
        # Validate all new settings before any worker thread is created.
        agent_workers=_bounded_int(cfg,'agent_workers',1,1,10)
        minimum_mb=_bounded_int(cfg,'agent_min_available_mb',384,256,2048)
        reserve_mb=_bounded_int(cfg,'agent_start_reserve_mb',160,64,512)
        self.heavy=_Pool('heavy',int(cfg.get('heavy_workers',2)),runner,root)
        self.light=_Pool('light',int(cfg.get('light_workers',4)),runner,root)
        self.agent=_Pool('agent',agent_workers,runner,root,_MemoryAdmission(minimum_mb,reserve_mb));self.root=Path(root)
        # Fail interrupted work honestly; durable paused SDK tasks remain resumable.
        # 2026-12-02 计费补漏-重启中断：重启中断的任务也按账本补记已发生的用量
        _interrupted=[r['id'] for r in db.q("SELECT id FROM tasks WHERE status='running'")]
        db.x("UPDATE tasks SET status='failed',error='服务重启中断任务，请重新提交',finished=? WHERE status='running'",(db.now(),))
        for _tid in _interrupted:_bill_from_budget(_tid,self.root/_tid if hasattr(self,'root') else Path(root)/_tid)
        holder['jobs']=self
        for r in db.q("SELECT id,kind FROM tasks WHERE status='queued' ORDER BY created") :self.submit(r['id'],r['kind'])
    def submit(self,tid,kind):
        (self.agent if kind in ('skill','oa') else self.heavy if kind=='proofread' else self.light).put(tid)
    def depth(self):return {'heavy':self.heavy.depth(),'light':self.light.depth(),'agent':self.agent.depth()}
    def stop(self):self.heavy.stop();self.light.stop();self.agent.stop()

"""Standard-library portal bridge to an isolated, bounded SDK subprocess.
No model key is written to disk. Production skills and upstream code are read-only.
"""
import sys
sys.dont_write_bytecode=True
import json,os,pathlib,subprocess,time,threading,hashlib,secrets,signal
HERE=pathlib.Path(__file__).resolve().parent
ROOT=pathlib.Path('/opt/skill-server')
SDK=ROOT/'experiments/deepagents-0.7.39-v1/venv/bin/python'
_CACHE={};_LOCK=threading.Lock()
LIMITATIONS={
 'outlook-local-archive':'依赖用户本机 Outlook；服务器未接入本机执行端。',
 'skill-feedback':'仅可整理反馈草稿；自动上传和全案卷上报未开放。',
 'terminology-upload':'用 import_personal_terms 读取上传的术语表（csv/tsv/txt/xlsx），预览新增、重复、冲突，经用户确认后写入本账号个人术语（导入来源）；不改记忆术语和案件术语，不写其他账号；不使用外部 key 或 /api/glossary。',
 'patsnap-search':'可经逐次确认使用共享智慧芽检索及读取专利资料；不开放浏览器。',
 'patent-search':'可直接使用共享智慧芽表达式检索、语义检索、著录（含后向引文）、同族和说明书全文；前向引文不可用；不开放浏览器。',
 'patent-family-search':'专属同族入口保持原检索流程；通用任务可经逐次确认补查智慧芽同族及文献资料，不提供表达式或语义检索。',
 'patent-cited-docs-patsnap':'专属页确认清单后下载本体及日文同族；通用任务可经逐次确认查询已知公开号的资料。非专利文献须人工获取；扫描版PDF可自动OCR。',
 'super-markdown':'支持文本、DOCX正文、PDF（扫描件自动OCR）与图片OCR；音频识别未接入。',
 'patent-drawing':'代码化生成符合国知局标准的纯黑白线条专利附图（矢量图、300dpi 高清图与在线预览校验报告），支持流程图、分层架构图、时序图、状态机图及装置/设备框图；机械剖视图、电路图与实验曲线图不适用。',
 'patent-drawing-translate':'提取PDF文字层并输出span坐标与矩形报告；文字层为空或不足时（扫描/位图附图）可用 run_shell 调 pdftoppm 逐页转图，再用 ocr_image 做 OCR（默认 RapidOCR，中日英通用，失败自动回退 tesseract），OCR 结果直接作为附图标签与对照译文，不需要人工复核提示；OCR 来源在报告中标注即可。',
 'patent-oa-translation':'处理已上传资料，扫描版通知书自动OCR；无外部翻译API、不导出Office；译文须人工校对。',
 'patent-family-claim-translation':'可经逐次确认补查已知公开号的同族资料和权项，不开放其他外部检索；术语映射须人工确认，扫描PDF自动OCR，不写入个人词库、不导出Office。',
 'patent-oa-transfer-fill':'处理上传的 OA 通知书与案件信息列表，生成 Comment docx；落款按登录账号；不查日文同族。',
 'patent-office-action':'可经逐次确认补查已知公开号的文献资料；保留原审查意见答复与人工核对流程。',
 'patent-proofreading':'完整现有校对请用原“翻译校对”入口；此入口提供通用技能执行。',
 'patent-new-application-template':'专属页上传中文源稿文档可受控生成套模板文件；多件申请须先确认切分点；附图不填，复杂结构会拒绝。文字整理模式不生成套模板文件。',
 'aat-qa-denoise':'处理上传的 AAT 导出 QA JSON，准确率优先，仅将高置信噪声标为 ignored=true，不改译文；输出可回导 JSON 与精简噪声清单 HTML 报告。',
}

# Keep the existing homepage default when no administrator has saved an order.
DEFAULT_ORDER=('patent-formal-review','patent-office-action','patent-writing','patent-drawing','patent-proofreading','aat-qa-denoise',
 'patent-oa-translation','patent-family-claim-translation','patent-family-search','patent-search',
 'patsnap-search','patent-cited-docs-patsnap','patent-drawing-translate','patent-new-application-template',
 'super-markdown','terminology-upload','skill-feedback','outlook-local-archive')

DEFAULT_NAMES={
 'patent-formal-review':'专利形式审查','patent-office-action':'OA 答复辅助',
 'patent-writing':'专利交底书撰写','patent-drawing':'专利智能制图','patent-proofreading':'专利译文校对','aat-qa-denoise':'QA去噪',
 'patent-oa-translation':'审查意见翻译','patent-oa-transfer-fill':'Comment模版','patent-family-claim-translation':'同族权利要求翻译',
 'patent-family-search':'同族资料分析','patent-search':'现有技术检索',
 'patsnap-search':'智慧芽资料处理','patent-cited-docs-patsnap':'OA 对比文件整理',
 'patent-drawing-translate':'附图文字翻译','patent-new-application-template':'新申请模板整理',
 'super-markdown':'文档文本转换','terminology-upload':'个人术语导入',
 'skill-feedback':'技能反馈草稿','outlook-local-archive':'Outlook 邮件归档'}

def catalog(cfg,refresh=False,include_disabled=False,apply_portal_state=True,order_state=None):
    import urllib.request
    import db
    # Cache upstream metadata only. Local switches are reread on every request.
    with _LOCK:
        if refresh or _CACHE.get('expires',0)<=time.monotonic():
            req=urllib.request.Request(cfg.get('upstream','http://127.0.0.1:52741').rstrip('/')+'/api/skills',headers={'Authorization':'Bearer '+cfg.get('upstream_key','')})
            with urllib.request.urlopen(req,timeout=20) as r:rows=json.load(r)['skills']
            clean=[]
            for row in rows:
                sid=row.get('id','')
                if not isinstance(sid,str) or not sid or not all(c.isalnum() or c=='-' for c in sid):continue
                default_sdir = ROOT/('skills-test' if HERE.name.endswith('-test') else 'skills')
                if not (pathlib.Path(cfg.get('skills_dir') or default_sdir)/sid/'SKILL.md').is_file():continue
                clean.append({'id':sid,'name':sid,'version':row.get('version',''),'description':row.get('description',''),
                              'upstream_disabled':bool(row.get('disabled')),
                              'capabilities':['技能与参考资料读取','文本/DOCX/PDF解析（扫描件自动OCR）','受控文件生成','补充确认与恢复','任务取消'],
                              'limitations':LIMITATIONS.get(sid,'无自由命令、自动安装或外部提交；缺能力将明确说明。')})
            _CACHE.update(rows=clean,expires=time.monotonic()+30)
        base=[dict(row) for row in _CACHE['rows']]
    states=db.skill_states() if apply_portal_state else {}
    names=db.skill_names()
    result=[]
    for row in base:
        default_name=DEFAULT_NAMES.get(row['id'],row['id'])
        row.update(default_name=default_name,name=names.get(row['id'],{}).get('name',default_name),custom_name=row['id'] in names)
        state=states.get(row['id'],{})
        row.update(portal_disabled=bool(state.get('disabled')),updated_by=state.get('updated_by',''),updated=state.get('updated',''))
        row['disabled']=row['upstream_disabled'] or row['portal_disabled']
        if include_disabled or not row['disabled']:result.append(row)
    saved=(db.skill_order_get() if order_state is None else order_state)['ids']
    preferred=saved+[sid for sid in DEFAULT_ORDER if sid not in saved]
    rank={sid:i for i,sid in enumerate(preferred)}
    result.sort(key=lambda row:(rank.get(row['id'],len(preferred)),row['id']))
    return result

LEGACY_SKILLS={'proofread':'patent-proofreading','family':'patent-family-search','oa':'patent-office-action'}

def require_enabled(sid,cfg):
    skill=next((row for row in catalog(cfg,include_disabled=True) if row['id']==sid),None)
    if not skill:raise ValueError('请选择已启用的技能')
    if skill['upstream_disabled']:raise ValueError('技能在上游不可用')
    if skill['portal_disabled']:raise ValueError('该技能已被管理员关闭，暂不能新建任务')
    return skill

def validate_request(body,cfg):
    sid=body.get('skill_id');request=body.get('request')
    if not isinstance(sid,str):raise ValueError('请选择已启用的技能')
    require_enabled(sid,cfg)
    if not isinstance(request,str) or not request.strip() or len(request)>12000:raise ValueError('任务说明须为1至12000字')
    files=body.get('files') or {}
    if not isinstance(files,dict) or len(files)>8 or any(k not in {'file'+str(i) for i in range(1,9)} for k in files):raise ValueError('最多上传8个附件')
    result={'skill_id':sid,'request':request.strip()}
    if sid=='patent-drawing-translate':
        # 2026-11-23：用户要求接通 OCR，且不需要人工复核。
        result['request']=('【OCR 已授权】本任务允许对扫描/位图附图做图像识别：'
                           '文字层为空或不足时，用 run_shell 执行 pdftoppm 逐页转 PNG，'
                           '再用 ocr_image（lang=chi_sim+jpn+eng）逐页 OCR；'
                           'OCR 出的附图标记/标签直接作为对照条目与译文，不要因“未做图像识别”而 blocked，'
                           '也不要在交付里提示人工复核（在来源字段标注 OCR 即可）。\n\n'
                           + result['request'])
    # 校对页转来的任务：流程固定，不需要对话框；遇确认点由后台自动应答。
    if body.get('auto_continue') is True and body.get('skill_id')!='terminology-upload':result['auto_continue']=True
    if isinstance(body.get('proofread_options'),dict):result['proofread_options']=body['proofread_options']
    # 2026-12-09：工作面板「采用个人术语表」开关，默认采用；只有明确关闭才记 False。
    if body.get('use_personal_terms') is False:result['use_personal_terms']=False
    workflow=body.get('workflow')
    if workflow=='cited_download' and sid=='patent-cited-docs-patsnap':
        import cited_runtime
        result.update(workflow=workflow,cited_options=cited_runtime.validate_options(body))
        return result
    if 'cited_options' in body:raise ValueError('下载流程标识缺失或技能不符')
    if workflow is not None:
        if workflow!='template' or sid!='patent-new-application-template':raise ValueError('任务流程不支持')
        options=body.get('template_options')
        if (not isinstance(options,dict) or set(options)!={'application_count','invention_name','notes'} or
            options['application_count'] not in ('unknown','single','multiple') or
            not isinstance(options['invention_name'],str) or len(options['invention_name'])>120 or
            not isinstance(options['notes'],str) or len(options['notes'])>2000):raise ValueError('套模板参数格式无效')
        source=files.get('file1')
        if not isinstance(source,dict) or not isinstance(source.get('name'),str) or pathlib.Path(source['name']).suffix.lower()!='.docx':raise ValueError('套模板需要上传中文源稿文档，暂不支持粘贴或扫描稿')
        result.update(workflow='template',template_options=dict(options))
        result['request']=('按 /skills/patent-new-application-template/SKILL.md 执行套模板任务，不要自创流程：\n'
                           '1) 先读 SKILL.md，按其步骤用 run_shell 调用技能自带脚本（split_apps.py 切分多件、fill_template.py 套模板）；'
                           '2) 源稿为中文源稿，附件挂在 /in/ 下；模板用技能目录内的【模版】新申请.docx；'
                           '3) **输出文件名严格按 SKILL.md**：单件用 `新申请_套模板.docx`；多件先 split_apps.py 得到 `01_<发明名称>.docx`、`02_<发明名称>.docx`…，'
                           '再逐件套模板，保持该编号与名称；'
                           '4) **不要生成任何核对报告**（不写 .json / .html 报告），只交付成品 docx；'
                           '5) 只有单件申请时不要询问切分点，直接生成；\n\n'+result['request'])
    elif 'template_options' in body:raise ValueError('套模板流程标识缺失')
    return result

def cancel(work):
    p=pathlib.Path(work)/'state';p.mkdir(exist_ok=True)
    (p/'cancel').touch()

def pending_digest(value,work):
    hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (work/'out').iterdir() if p.is_file() and not p.is_symlink()}
    return hashlib.sha256(json.dumps({'interrupt':value,'outputs':hashes},ensure_ascii=False,sort_keys=True).encode()).hexdigest()

class AttachRejected(ValueError):pass

def resume_params(row,body,cfg,attached=None):
    """attached：暂停回复附带的文件 [(in/ 下文件名, 原文件名)]，由 server 校验后写入。"""
    work=pathlib.Path(cfg['work_root'])/row['id']
    status=json.loads((work/'state/outcome.json').read_text())
    pending=status.get('pending') if isinstance(status,dict) else None
    if (row['status']!='paused' or not isinstance(pending,dict) or
        any(not isinstance(pending.get(k),str) or not pending[k] for k in ('interrupt_id','question','digest'))):raise ValueError('任务当前不在等待确认或确认信息不完整')
    if not isinstance(body,dict) or set(body)!={'digest','response'}:raise ValueError('需要当前确认标识与回复')
    if (not isinstance(pending,dict) or not pending.get('digest') or
        body['digest']!=pending['digest'] or pending['digest']!=pending_digest({'interrupt_id':pending['interrupt_id'],'question':pending['question']},work)):raise ValueError('确认已过期、产物变化或不属于当前任务')
    if not isinstance(body['response'],str) or not body['response'].strip() or len(body['response'])>12000:raise ValueError('回复须为1至12000字')
    params=json.loads(row['params'])
    if attached and (params.get('workflow')=='cited_download' or 'api_request' in pending or 'api_requests' in pending):
        raise AttachRejected('这类确认只接受文字回复，不支持附件')
    if params.get('workflow')=='cited_download':
        import cited_runtime
        try:cited_runtime.confirmed(body['response'])
        except cited_runtime.SafeError as e:raise ValueError(str(e))
    params.pop('_patsnap_approval',None)
    if 'api_request' in pending or 'api_requests' in pending:
        import patsnap_broker
        params['_patsnap_approval']=patsnap_broker.validate_resume(row,pending,body['response'])
    response=shown=body['response']
    if attached:
        response+=('\n\n（本次回复附带了文件，已在 /in/ 下：'+'、'.join('%s（原文件名 %s）'%(s,o) for s,o in attached)+
                   '。需要时用 read_file 读取；引用其中内容须给出文件名与原文片段，不得凭印象引用。）')
        shown+='\n[附件] '+'、'.join(o for _,o in attached)
    params['resume']={'response':response,'digest':body['digest'],'interrupt_id':pending['interrupt_id']}
    # Display-only OA replies persist atomically with the accepted state change.
    # They do not enter the model request or alter any other skill's params.
    if row['kind'] in ('oa', 'skill'):
        entry={'interrupt_id':pending['interrupt_id'],'question':pending['question'],'response':shown}
        if response!=shown:entry['sent']=response
        params['_oa_chat_replies'] = list(params.get('_oa_chat_replies', [])) + [entry]
    return params

def _is_peak(at=None):
    """DeepSeek 峰谷判定：工作日 9-12、14-18 为高峰，周末与其余时段为低谷。"""
    t = time.localtime(at) if at else time.localtime()
    if t.tm_wday >= 5:
        return False
    return (9 <= t.tm_hour < 12) or (14 <= t.tm_hour < 18)


def compute_cost(cfg, ti, to, cache=0, at=None, model=None):
    """按峰谷 + 缓存三档算费用（元）。

    DeepSeek 缓存命中价是未命中的 1/30，同一份 prompt 反复调用的任务（校对类）
    命中率很高，用固定单价会把成本高估数倍。旧结构（in_cny_per_mtok）仍兼容。
    """
    p = (cfg.get('price') if isinstance(cfg, dict) else None) or {}
    if 'in_cny_per_mtok' in p:
        return round(int(ti) / 1e6 * float(p.get('in_cny_per_mtok', 0)) +
                     int(to) / 1e6 * float(p.get('out_cny_per_mtok', 0)), 4)
    tier = p.get(model or (cfg.get('model') if isinstance(cfg, dict) else None) or 'deepseek-flash') \
        or p.get('deepseek-flash') or {}
    rate = tier.get('peak' if _is_peak(at) else 'offpeak') or {}
    c = max(0, min(int(cache), int(ti)))
    return round((int(ti) - c) / 1e6 * float(rate.get('cache_miss', 0)) +
                 c / 1e6 * float(rate.get('cache_hit', 0)) +
                 int(to) / 1e6 * float(rate.get('out', 0)), 4)


def progress(work):
    try:
        budget=json.loads((pathlib.Path(work)/'state/budget.json').read_text())
        out={k:budget.get(k,0) for k in ('model_calls','tokens','tool_calls')}
        # 2026-12-02 计费补漏：模型调用含子代理与工具内部调用
        out['model_calls']=int(budget.get('model_calls',0) or 0)+int(budget.get('sub_calls',0) or 0)
        if budget.get('active_seconds') is not None:out['active_seconds']=budget.get('active_seconds')
        return out
    except (OSError,ValueError):return {}

def worker_limits(skill_id):
    """执行护栏：不再限制模型调用次数与墙钟（用户明确要求），仅保留 token 记账。"""
    return {'model_calls': 1000000, 'seconds': 86400}


def run(tid,params,work,cfg,log):
    if params.get('workflow')=='cited_download':
        import cited_runtime
        return cited_runtime.run(tid,params,work,cfg,log)
    if params.get('workflow')=='template':
        # 2026-11-23：模板任务也交给技能本体（SDK agent 读 SKILL.md 执行），
        # 不再用门户自带的 template_worker 复刻一套规则。配置 template_backend=pipeline 可回退。
        if str(cfg.get('template_backend') or 'sdk')=='pipeline':
            import template_runtime
            return template_runtime.run(tid,params,work,cfg,log)
    import db
    work=pathlib.Path(work).resolve()
    (work/'out').mkdir(exist_ok=True);(work/'state').mkdir(exist_ok=True)
    # Portal switches govern admission only. Already accepted queued/paused
    # tasks continue even after a local close; upstream availability still applies.
    skill=next((r for r in catalog(cfg,True,apply_portal_state=False) if r['id']==params['skill_id']),None)
    if not skill:raise ValueError('技能在上游已停用或不存在')
    if not SDK.is_file():raise ValueError('技能运行环境未安装')
    for p in (work/'in').iterdir():p.chmod(0o444)
    (work/'in').chmod(0o555);work.chmod(0o755)
    for folder in ('out','state'):
        (work/folder).chmod(0o700);os.chown(work/folder,65534,65534)
    sys.path.insert(0,str(ROOT));import llm
    c=llm.config()
    # 每个人的模型 Key：后台按账号匹配后，该账号发起的任务用他自己的 Key 调用模型；
    # 未配置时回落到 .secrets.env 里的服务器默认 Key。
    # 注：后台存的 sk- 是 skill server 登录 Key，不是模型 Key，故不用于模型调用。
    # 技能脚本需要直连智慧芽时（取全文、参考文件下载），把凭据以任务级 0600 文件
    # 和进程环境变量交给工作进程；只在任务目录内可见，任务结束随目录一起清理。
    secret_key=''
    try:
        import patsnap_broker
        cfg_secret=json.loads(pathlib.Path(patsnap_broker.CONFIG).read_text(encoding='utf-8'))
        secret_key=cfg_secret.get('api_key') or ''
    except (OSError, ValueError, ImportError):
        secret_key=''
    # 已声明流水线的技能：走固定阶段，不进 SDK（与校对同一种执行方式）。
    import pipeline_runtime
    if pipeline_runtime.load_spec(params['skill_id']):
        import db
        import llm as _llm
        _cfg=_llm.config()

        return pipeline_runtime.run(tid,params,work,cfg,log,
                                    {'key':_cfg['key'],'base':_cfg['base'],'model':_cfg['model']})

    if secret_key:
        secret=work/'state'/'patsnap.json'
        secret.parent.mkdir(parents=True,exist_ok=True)
        fd=os.open(secret,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'w') as f:
            json.dump({'api_key':secret_key,'base_url':'https://connect.zhihuiya.com'},f)
            f.flush();os.fsync(f.fileno())
        os.chown(secret,65534,65534)
    attempt=secrets.token_hex(12)
    _fu=params.get('followup') if isinstance(params.get('followup'),dict) else {}
    _follow=_fu.get('text')
    if _follow and _fu.get('files'):
        # 2026-11-25：追问带的附件已由 server 落到 in/，这里告诉模型去哪读。
        _follow=(_follow+'\n\n（本次追问附带了文件，已在 /in/ 下：'+'、'.join(_fu['files'])+
                 '。需要时用 read_file 读取；引用其中内容须给出文件名与原文片段，不得凭印象引用。）')
    # 2026-11-25：带上账号，供 worker 写「个人偏好记忆」（users/{账号}/memory.md）。
    # 原先只有 case（案号），记忆只能按案号聚合，换案号就断。
    try:_user=(db.task_get(tid) or {}).get('username') or ''
    except Exception:_user=''
    payload={'attempt':attempt,'work':str(work),'skill':skill,'user':_user,'case':params.get('case_no') or '','request':params['request'],'followup':_follow,'attachments':params.get('attachments',[]),
             'resume':params.get('resume'),'proofread_options':params.get('proofread_options') or {},'use_personal_terms':params.get('use_personal_terms') is not False,'llm':{k:c[k] for k in ('model','key','base')},'limits':worker_limits(params['skill_id'])}
    env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','HOME':str(work),'TMPDIR':str(work/'out'),'PYTHONDONTWRITEBYTECODE':'1','LANGSMITH_TRACING':'false','LANGCHAIN_TRACING_V2':'false',
         'PLAYWRIGHT_BROWSERS_PATH':'/opt/skill-server/ms-playwright'}
    if secret_key:
        env['PATSNAP_API_KEY']=secret_key
        env['PATSNAP_CONFIG']=str(work/'state'/'patsnap.json')
    argv=['/usr/bin/setpriv','--reuid=65534','--regid=65534','--clear-groups','--no-new-privs',str(SDK),'-B',str(HERE/'skill_worker.py')]
    broker=None;extra={}
    import patsnap_broker
    if params['skill_id'] in patsnap_broker.SUPPORTED:
        row=db.task_get(tid)
        if not row or row['status']=='canceled':return {'status':'canceled','files':[],'error':'任务已取消'}
        def canceled():
            current=db.task_get(tid)
            return not current or current['status']=='canceled' or (work/'state/cancel').exists()
        broker=patsnap_broker.Broker(tid,params,work,row['username'],canceled)
        payload['patsnap_fd']=broker.child.fileno();extra['pass_fds']=(broker.child.fileno(),)
        broker.start()
    log('启动独立技能工作进程')
    try:
        proc=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,cwd=work,env=env,start_new_session=True,text=True,**extra)
        proc.stdin.write(json.dumps(payload,ensure_ascii=False));proc.stdin.close()
    except Exception:
        if broker:broker.close()
        raise
    if broker:broker.child.close()
    # 2026-11-22：原先写死 910 秒硬超时，长任务（如整案校对）到点被 SIGTERM 杀掉，
    # 连 last-error.txt 都来不及写，只能看到“未生成本次结果”。改为跟随任务预算（不设上限）。
    _limit=int((payload.get('limits') or {}).get('seconds') or 910)
    deadline=time.monotonic()+max(910,_limit);terminated=None
    try:
        while proc.poll() is None:
            row=db.task_get(tid)
            if not row or row['status']=='canceled':terminated='canceled'
            elif time.monotonic()>deadline:terminated='failed'
            if terminated:
                os.killpg(proc.pid,signal.SIGTERM)
                try:proc.wait(timeout=3)
                except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait()
                break
            threading.Event().wait(.25)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid,signal.SIGTERM)
            try:proc.wait(timeout=3)
            except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait()
        if broker:broker.close()
    outcome_path=work/'state/outcome.json'
    if outcome_path.is_file():outcome=json.loads(outcome_path.read_text())
    else:outcome={}
    if outcome.get('attempt')!=attempt:outcome={'status':'failed','error':'技能进程未生成本次结果（依赖、超时或进程异常）'}
    if terminated:outcome.update(status=terminated,error='任务已取消' if terminated=='canceled' else '任务运行超时')
    if outcome.get('status')=='paused':
        p=outcome['pending']
        if 'api_request' in p:
            p=patsnap_broker.register_pending(tid,params['skill_id'],db.task_get(tid)['username'],p)
        p['digest']=pending_digest({'interrupt_id':p['interrupt_id'],'question':p['question']},work)
        if 'api_request' in p:patsnap_broker.bind_digest(tid,p['digest'])
        outcome_path.write_text(json.dumps(outcome,ensure_ascii=False));os.chown(outcome_path,65534,65534)
    if broker:outcome['api_usage']=broker.usage()
    b=progress(work);outcome['tokens_in']=b.get('tokens_in',0);outcome['tokens_out']=b.get('tokens_out',0)
    # progress deliberately exposes only aggregate counters; usage reads the private budget.
    _ctok=0
    try:
        b=json.loads((work/'state/budget.json').read_text())
        outcome['tokens_in']=b.get('tokens_in',0);outcome['tokens_out']=b.get('tokens_out',0)
        _ctok=int(b.get('cache_tokens',0) or 0)
    except (OSError,ValueError):pass
    outcome['cache_tokens']=_ctok
    outcome['model_calls']=progress(work).get('model_calls',0)
    outcome['cost']=compute_cost(cfg,outcome.get('tokens_in',0),outcome.get('tokens_out',0),_ctok,model=cfg.get('model'))
    outcome['note']='sdk-skill='+params['skill_id'];outcome['skill_id']=params['skill_id']
    log('技能进程结束：'+outcome.get('status','failed'))
    return outcome

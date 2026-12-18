"""Immutable cited skill adapter. No shell, model, keys-on-disk or private-network fetch."""
import sys
sys.dont_write_bytecode=True
import contextlib,hashlib,html,http.client,importlib.util,ipaddress,json,os,pathlib,re,resource,socket,ssl,time,types,urllib.parse,zipfile
HERE=pathlib.Path(__file__).resolve().parent
SKILL=pathlib.Path('/opt/skill-server/skills/patent-cited-docs-patsnap')
SCRIPT_HASH='e40b6348f0f966d1e21fff1e39b1ce480575a7ade23023ca3cc3086d1c81c53a'
API_HOST='connect.zhihuiya.com'
MAX_PDF=25*1024*1024
MAX_TOTAL=60*1024*1024
COUNTRIES={'CN','US','JP','WO','EP','KR','DE','GB','FR','CA','AU','RU','TW','HK','IN','BR','IT','ES','SE','CH','NL','AT','BE','DK','FI','NO','PL','SG','IL','MX','ZA','NZ','EA'}
class SafeError(Exception):pass

def archive_prefix(case,tid):
    """Return the shared archive filename prefix for a download task.

    An empty case number must never be fabricated into a real-looking case;
    archive under 任务-<16 hex tid> instead. A filled case number is kept as-is.
    """
    if case:
        return case
    if not isinstance(tid,str) or not re.fullmatch(r'[0-9a-f]{16}',tid):
        raise SafeError('任务编号无效')
    return '任务-'+tid

def normalize_pn(value):
    if not isinstance(value,str) or len(value)>60:raise SafeError('公开号格式无效')
    pn=re.sub(r'[\s\-/,\.，、]','',value).upper()
    # 种类代码不只 A/B：实用新型（CN…U / JP…U）、旧实用新型（Y）与外观设计（S）
    # 同样是有效公开号。此前只认 [AB]，导致实用新型在检索结果里被判「公开号错配」，
    # 也无法查其著录项目（2026-11-22 JP3165840U 实例）。
    if not re.fullmatch(r'(?:[A-Z]{2}|JPWO)\d{4,14}[A-Z][0-9]?',pn) or pn[:2] not in COUNTRIES:raise SafeError('公开号格式无效')
    return pn

def canonical_pn(value):
    pn=normalize_pn(value)
    # Documented US publication spelling with one omitted leading serial zero.
    m=re.fullmatch(r'US(\d{4})(\d{6})(A[12]?)',pn)
    if m:pn='US'+m.group(1)+'0'+m.group(2)+m.group(3)
    return pn

def validate_cited(rows,allow_empty=False):
    if not isinstance(rows,list) or len(rows)>12 or (not rows and not allow_empty):raise SafeError('请提供1至12篇对比文件')
    labels=set();numbers=set();out=[]
    for row in rows:
        if not isinstance(row,dict) or set(row)-{'label','pn','source'}:raise SafeError('清单结构无效')
        label=row.get('label')
        if not isinstance(label,str) or not re.fullmatch(r'D[1-9][0-9]?',label):raise SafeError('编号须为D1至D99')
        pn=normalize_pn(row.get('pn'));identity=canonical_pn(pn)
        if label in labels or identity in numbers:raise SafeError('编号与公开号不能重复')
        labels.add(label);numbers.add(identity)
        out.append({'label':label,'pn':pn,'source':row.get('source','manual')})
    return out

def confirmed(response):
    try:value=json.loads(response)
    except (ValueError,TypeError):raise SafeError('请通过清单确认区提交')
    if not isinstance(value,dict) or set(value)!={'case_number','cited'}:raise SafeError('确认内容格式无效')
    case=value['case_number']
    if not isinstance(case,str) or (case and not re.fullmatch(r'[0-9]{6}',case)):raise SafeError('案号须为空或6位数字')
    return case,validate_cited(value['cited'])

def dump(path,value):
    temp=path.with_name(path.name+'.tmp')
    with temp.open('x',encoding='utf-8') as f:json.dump(value,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    os.replace(temp,path)

def load_skill():
    script=SKILL/'scripts/oa_cited_download.py'
    if script.is_symlink() or hashlib.sha256(script.read_bytes()).hexdigest()!=SCRIPT_HASH:raise SafeError('原下载脚本已变化，拒绝未经复核的执行')
    spec=importlib.util.spec_from_file_location('immutable_cited_skill',script);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module

def safe_url(url,api=False):
    if not isinstance(url,str) or len(url)>8192:raise SafeError('下载地址无效')
    parsed=urllib.parse.urlsplit(url)
    try:port=parsed.port
    except ValueError:raise SafeError('下载地址无效')
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or port not in (None,443) or parsed.fragment:raise SafeError('仅允许安全公网HTTPS下载')
    host=parsed.hostname.encode('idna').decode('ascii')
    if api and host!=API_HOST:raise SafeError('不允许非官方API地址')
    addresses=socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
    ips={r[4][0] for r in addresses}
    if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):raise SafeError('拒绝非公网下载地址')
    return parsed,host,next(iter(sorted(ips)))

class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self,host,ip):
        super().__init__(host,443,timeout=35,context=ssl.create_default_context());self.pinned_ip=ip
    def connect(self):
        raw=socket.create_connection((self.pinned_ip,443),self.timeout)
        self.sock=self._context.wrap_socket(raw,server_hostname=self.host)

def fetch(url,method='GET',body=None,key=None,limit=2*1024*1024,to_file=None):
    api=key is not None
    for turn in range(4):
        parsed,host,ip=safe_url(url,api)
        conn=PinnedHTTPS(host,ip)
        headers={'Accept':'application/json' if api else 'application/pdf','User-Agent':'NTD-CitedDownload/1.0'}
        if api:headers['Authorization']='Bearer '+key
        if body is not None:headers['Content-Type']='application/json'
        try:
            target=parsed.path or '/'
            if parsed.query:target+='?'+parsed.query
            conn.request(method,target,body=body,headers=headers);response=conn.getresponse()
            if response.status in (301,302,303,307,308):
                location=response.getheader('Location')
                if api or not location or turn==3:raise SafeError('下载重定向被拒绝')
                url=urllib.parse.urljoin(url,location);continue
            if response.status!=200:raise SafeError('下载接口返回HTTP '+str(response.status))
            length=response.getheader('Content-Length')
            if length and (not length.isdigit() or int(length)>limit):raise SafeError('下载文件超过大小限制')
            total=0;parts=[]
            handle=to_file.open('xb') if to_file else None
            try:
                while True:
                    chunk=response.read(min(65536,limit-total+1))
                    if not chunk:break
                    total+=len(chunk)
                    if total>limit:raise SafeError('下载文件超过大小限制')
                    if handle:handle.write(chunk)
                    else:parts.append(chunk)
            finally:
                if handle:handle.close()
            return b''.join(parts) if not to_file else total
        except SafeError:raise
        except Exception:raise SafeError('网络或证书校验失败')
        finally:conn.close()
    raise SafeError('下载重定向次数过多')

class Response:
    def __init__(self,data):self.data=data
    def json(self):return self.data

class SafeSession:
    def __init__(self,key):self.key=key;self.headers={};self.calls=0;self.last=0
    def call(self,method,url,json_body=None,params=None):
        parsed=urllib.parse.urlsplit(url)
        allowed={'/search/patent/query-search-patent/v2':'POST','/basic-patent-data/pdf-data':'GET','/basic-patent-data/patent-family':'GET'}
        if parsed.hostname!=API_HOST or allowed.get(parsed.path)!=method or parsed.query:raise SafeError('API调用不在白名单')
        delay=.8-(time.monotonic()-self.last)
        if delay>0:time.sleep(delay)
        self.last=time.monotonic();self.calls+=1
        if self.calls>100:raise SafeError('已达本次API调用上限')
        if params:url+='?'+urllib.parse.urlencode(params)
        try:data=json.loads(fetch(url,method,json.dumps(json_body).encode() if json_body is not None else None,self.key))
        except ValueError:raise SafeError('接口响应格式无效')
        if not isinstance(data,dict):raise SafeError('接口响应格式无效')
        if not data.get('status'):
            code=data.get('error_code');raise SafeError('智慧芽API错误 '+str(code if isinstance(code,(str,int)) else 'unknown'))
        return Response(data)
    def get(self,url,params=None,timeout=None):return self.call('GET',url,params=params)
    def post(self,url,json=None,timeout=None):return self.call('POST',url,json_body=json)

def configure(module,key,out,report):
    session=SafeSession(key)
    module.requests=types.SimpleNamespace(Session=lambda:session)
    original_pick=module.pick_jp_family
    def pick(members):
        if not isinstance(members,list):raise SafeError('同族响应格式无效')
        return [p for p in original_pick(members) if re.fullmatch(r'(?:JP|JPWO|WO)\d{4,14}A[12]?',p[0])]
    module.pick_jp_family=pick
    def exact(self,pn):
        requested=canonical_pn(pn)
        res=self.s.post(self.base+'/search/patent/query-search-patent/v2',json={'query_text':'PN: '+normalize_pn(pn),'offset':0},timeout=30)
        results=self._check(res).get('data',{}).get('results',[])
        if not isinstance(results,list):raise SafeError('检索返回格式无效')
        for item in results:
            try:match=canonical_pn(item.get('pn',''))==requested
            except SafeError:match=False
            if match and item.get('authority')==pn[:2] and isinstance(item.get('patent_id'),str) and re.fullmatch(r'[A-Za-z0-9_-]{1,100}',item['patent_id']):
                std=normalize_pn(item['pn']);report['identity_checks'].append({'requested':pn,'resolved':std,'exact':True});return item['patent_id'],std
        return None,None
    module.PatSnap.search_patent_id=exact
    def download(url,path,retries=3):
        path=pathlib.Path(path)
        if path.parent!=out or path.name!=str(path.name) or not re.fullmatch(r'(?:[0-9]{6}|任务-[0-9a-f]{16})-D[1-9][0-9]?-(?:日文同族-)?(?:[A-Z]{2}|JPWO)\d{4,14}[A-Z][0-9]?\.pdf',path.name):raise SafeError('下载文件名非法')
        existing=sum(p.stat().st_size for p in out.glob('*.pdf'))
        if existing>=MAX_TOTAL:raise SafeError('本次下载总量已达上限')
        stage=path.with_suffix('.partial')
        try:
            size=fetch(url,limit=min(MAX_PDF,MAX_TOTAL-existing),to_file=stage)
            with stage.open('rb') as f:header=f.read(5)
            if header!=b'%PDF-' or size<20:raise SafeError('下载内容不是有效PDF')
            os.replace(stage,path);return True
        except SafeError as e:
            # Do not put signed URLs, secrets or response bodies in report/log.
            report['download_errors'].append({'file':path.name,'error':str(e)})
            return False
        finally:
            if stage.exists():stage.unlink()
    module.download_pdf=download
    # Use installed constrained PDF parser instead of missing pdfplumber.
    def japanese_pdf(path):
        try:
            import fitz
            with fitz.open(path) as doc:text=doc[0].get_text() if len(doc) else ''
            return len(re.findall(r'[ぁ-んァ-ン]',text))>=5
        except Exception:return False
    module.is_japanese_pdf=japanese_pdf
    return session

def main():
    data=json.load(sys.stdin);attempt=data['attempt'];work=pathlib.Path(data['work']).resolve();out=work/'out';state=work/'state'
    result={'status':'failed','error':'下载进程未完成','files':[]}
    try:
        if work.parent!=HERE/'work' or not re.fullmatch(r'[0-9a-f]{16}',work.name):raise SafeError('任务目录无效')
        resource.setrlimit(resource.RLIMIT_AS,(768*1024*1024,768*1024*1024));resource.setrlimit(resource.RLIMIT_CPU,(180,180));resource.setrlimit(resource.RLIMIT_FSIZE,(70*1024*1024,70*1024*1024))
        module=load_skill();options=data['options'];resume=data.get('resume');item=data.get('item')
        if item:
            # 单件下载：只为清单中的这一篇调用智慧芽（本体＋日文同族）。
            ident=json.loads((state/'identification.json').read_text(encoding='utf-8'))
            want=item.get('label') if isinstance(item,dict) else None
            row=next((r for r in ident.get('cited',[]) if isinstance(r,dict) and r.get('label')==want),None)
            if not row:raise SafeError('清单中没有该对比文件')
            row=validate_cited([row])[0];case=ident.get('case_number','')
            if not isinstance(case,str) or (case and not re.fullmatch(r'[0-9]{6}',case)):raise SafeError('案号无效')
            prefix=archive_prefix(case,work.name);key=data.get('api_key')
            if not isinstance(key,str) or not key:raise SafeError('服务器智慧芽配置缺失')
            report={'results':[],'no_jp_family':[],'identity_checks':[],'download_errors':[]}
            session=configure(module,key,out,report);ps=module.PatSnap(key);err=''
            with open(os.devnull,'w') as sink,contextlib.redirect_stdout(sink),contextlib.redirect_stderr(sink):
                try:module.process_one(ps,row['label'],row['pn'],prefix,out,True,report,row.get('source','manual'))
                except SafeError as e:err=str(e)
                except Exception:err='原下载脚本异常'
            entry=next((r for r in report['results'] if r.get('label')==row['label']),None) or {'label':row['label'],'pn':row['pn'],'status':'failed','file':'','jp_family':[]}
            result={'status':'done' if entry.get('status')=='success' and not err else 'failed','item':entry,'error':err,
                    'no_jp_family':[x for x in report.get('no_jp_family',[]) if isinstance(x,dict) and x.get('label')==row['label']],
                    'download_errors':report['download_errors'],'api_calls':session.calls}
        elif not resume:
            cited=validate_cited(options.get('cited',[]),True);nonpatent=[]
            if data.get('source'):
                spec=importlib.util.spec_from_file_location('portal_parse',HERE/'skillflow_parse.py');parser=importlib.util.module_from_spec(spec);spec.loader.exec_module(parser)
                parsed=parser.parse(work,'in/'+data['source'])
                if not parsed.get('ok'):raise SafeError('通知书无法提取完整文字，请改用文字稿或手动清单')
                identified,nonpatent=module.identify_cited_docs(parsed['text']);cited=validate_cited(identified,True)
            if not cited and not nonpatent:raise SafeError('未识别到对比文件，请使用手动清单')
            case=options.get('case_number','')
            question='请核对对比文件编号和公开号；案号可留空（填写须为6位数字），可增删清单。确认后才使用共享智慧芽套餐下载本体及日文同族。非专利文献需人工获取。'
            pending={'interrupt_id':'cited-confirm-v1','question':question,'cited':cited,'non_patent_refs':nonpatent,'case_number':case}
            pending['mode']='list'
            dump(state/'identification.json',pending)
            dump(out/'identified_refs.json',pending)
            result={'status':'done','error':''}
        else:
            if resume.get('interrupt_id')!='cited-confirm-v1':raise SafeError('确认标识无效')
            case,cited=confirmed(resume['response']);original=json.loads((state/'identification.json').read_text())
            prefix=archive_prefix(case,work.name)
            key=data.get('api_key')
            if not isinstance(key,str) or not key:raise SafeError('服务器智慧芽配置缺失')
            report={'case_number':case,'archive_prefix':prefix,'source':'智慧芽开放平台','total_cited':len(cited),'results':[],'no_jp_family':[],'non_patent_refs':original.get('non_patent_refs',[]),'identity_checks':[],'download_errors':[],'api_usage':{'calls':0,'cost':'unknown; provider usage-based billing'}}
            session=configure(module,key,out,report);ps=module.PatSnap(key)
            with open(os.devnull,'w') as sink,contextlib.redirect_stdout(sink),contextlib.redirect_stderr(sink):
                for row in cited:
                    before=len(report['results'])
                    try:module.process_one(ps,row['label'],row['pn'],prefix,out,True,report,row.get('source','manual'))
                    except SafeError as e:
                        report['aborted']=str(e)
                        if len(report['results'])==before:report['results'].append({'label':row['label'],'pn':row['pn'],'status':'failed','error':str(e),'jp_family':[]})
                        break
                    except Exception:
                        report['aborted']='原下载脚本异常'
                        if len(report['results'])==before:report['results'].append({'label':row['label'],'pn':row['pn'],'status':'failed','error':'原下载脚本异常','jp_family':[]})
                        break
            done={r['label'] for r in report['results']}
            for row in cited:
                if row['label'] not in done:report['results'].append({**row,'status':'not_attempted','jp_family':[]})
            report['api_usage']['calls']=session.calls
            report['downloaded']=sum(r.get('status')=='success' for r in report['results'])
            report['failed']=len(cited)-report['downloaded']
            report['jp_downloaded']=sum(bool(r.get('jp_family')) for r in report['results'])
            if report['downloaded']!=len(cited):report['completion']='partial_or_failed'
            else:report['completion']='all_originals_downloaded'
            dump(out/'download_report.json',report)
            rows=''.join('<tr><td>'+html.escape(str(r['label']))+'</td><td>'+html.escape(str(r['pn']))+'</td><td>'+html.escape(str(r['status']))+'</td><td>'+html.escape(', '.join(j['pn'] for j in r.get('jp_family',[])) or '无另行下载日文同族（见清单）')+'</td></tr>' for r in report['results'])
            warnings=html.escape(json.dumps({'no_jp_family':report['no_jp_family'],'non_patent_refs':report['non_patent_refs'],'aborted':report.get('aborted','')},ensure_ascii=False,indent=2))
            (out/'download_report.html').write_text('<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>对比文件下载报告</title><style>body{background:#f5f7fb;color:#28364d;font:15px/1.8 system-ui;max-width:1000px;margin:30px auto;padding:24px}table{border-collapse:collapse;width:100%;background:white}td,th{border:1px solid #dae2ed;padding:10px;text-align:left}pre{white-space:pre-wrap;overflow-wrap:anywhere}th{background:#eef3ff}</style><h1>OA 对比文件下载报告</h1><p>本体成功 '+str(report['downloaded'])+'/'+str(len(cited))+'；日文同族另行下载 '+str(report['jp_downloaded'])+'。API调用 '+str(session.calls)+' 次，实际费用由智慧芽按套餐计费，本页不提供未核实金额。</p><table><tr><th>D编号</th><th>公开号</th><th>本体状态</th><th>日文同族</th></tr>'+rows+'</table><h2>未下载／缺失与需人工获取</h2><pre>'+warnings+'</pre></html>')
            with zipfile.ZipFile(out/(prefix+'_cited_docs.zip'),'w',zipfile.ZIP_DEFLATED) as archive:
                for p in sorted(out.iterdir()):
                    if p.suffix in ('.pdf','.json','.html') and p.name!='identified_refs.json':archive.write(p,p.name)
            result={'status':'done' if report['failed']==0 and not report.get('aborted') else 'failed','error':'' if report['failed']==0 and not report.get('aborted') else '部分对比文件未下载成功，详见报告；已核验的文件保留。','api_usage':report['api_usage']}
        if item:result['files']=[]
        else:result['files']=[{'name':p.name,'size':p.stat().st_size} for p in sorted(out.iterdir()) if p.is_file() and not p.is_symlink() and p.suffix in ('.pdf','.json','.html','.zip')]
    except SafeError as e:result={'status':'failed','error':str(e),'files':[]}
    except Exception:result={'status':'failed','error':'下载执行失败，未核验产物不会交付','files':[]}
    finally:
        result.update(attempt=attempt,tokens_in=0,tokens_out=0,cost=0,note='deterministic-cited-download; provider cost unknown')
        dump(state/('item_outcome.json' if data.get('item') else 'outcome.json'),result)
if __name__=='__main__':main()

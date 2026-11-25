(() => {
  'use strict';
  const id = /^\/tasks\/family\/([0-9a-f]{16})\/?$/.exec(location.pathname)?.[1];
  const $ = name => document.getElementById(name);
  const apiRoot = '/api/tasks/' + id;
  const labels = {queued:'排队中',running:'处理中',done:'已完成',failed:'失败',canceled:'已取消',blocked:'受阻'};
  const regions = {CN:'中国',JP:'日本',US:'美国',EP:'欧洲',WO:'国际申请',KR:'韩国'};
  const flags = () => [...$('choices').querySelectorAll('input:checked')].map(x=>x.value);
  const active = status => status==='queued' || status==='running';
  let task=null, analysis=null, currentLang='ja', timer=0, busy=false, loading=false;
  const make = (tag, text, cls) => { const n=document.createElement(tag); if(text)n.textContent=text; if(cls)n.className=cls; return n; };
  function err(text,retry=false) { $('error').textContent=text; $('error').hidden=!text; $('reload').hidden=!retry; }
  async function api(path, body) {
    const r=await fetch(path,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json','X-CSRF':'1'},body:JSON.stringify(body)});
    if(r.status===401){location.replace('/login');throw new Error('请重新登录');}
    const j=await r.json();
    if(j.password_change_required){location.replace('/password');throw new Error('请先修改初始密码');}
    if(!r.ok || j.ok!==true)throw new Error(j.error || '请求失败');
    return j;
  }
  function showSummary(data, lang='ja') {
    // 日语小结按技能模板；中/英/德是同一段日语的逐句对照，切换不改数据。
    const text=data.summaries?.[lang];
    if(typeof text!=='string'||!text)return;
    currentLang=lang;
    $('summary-card').hidden=false; $('summary').textContent=text;
    $('summary').lang=lang==='zh'?'zh-CN':lang;
    document.querySelectorAll('[data-lang]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.lang===lang)));
    const note=data.summary_note;
    $('summary-note').hidden=!note; $('summary-note').textContent=note||'';
  }
  function cell(row,text) { row.append(make('td',text || '—')); }
  function showAnalysis(data) {
    if(analysis)return; analysis=data;
    showSummary(data, currentLang);
    $('members-card').hidden=false; $('member-total').textContent=data.members.length+' 条申请记录';
    for(const m of data.members){
      const row=make('tr');cell(row,m.region);cell(row,m.app_no);cell(row,m.app_date);
      cell(row,[m.pub_no,...(m.other_publications||[])].filter(Boolean).join('、'));cell(row,m.reg_no);$('members').append(row);
    }
    const names=new Map(data.members.map(m=>[m.code,m.region]));
    const docs=Object.entries(data.documents||{});
    $('documents-card').hidden=false;
    if(!docs.length)$('documents').append(make('p','未返回可展示的审查文书清单。','quiet'));
    if(data.truncated)$('documents').append(make('p','部分地区仅展示前 200 条文书元数据。','quiet'));
    for(const [code,items] of docs){
      const d=make('details');d.append(make('summary',`${names.get(code)||code} · ${items.length} 条`));
      const wrap=make('div','','table-wrap');wrap.tabIndex=0;wrap.setAttribute('aria-label','文书清单');
      const table=make('table'),head=make('thead'),r=make('tr'),body=make('tbody');
      ['日期','文书类别','原文名称'].forEach(v=>{const t=make('th',v);t.scope='col';r.append(t);});head.append(r);table.append(head,body);
      for(const doc of items){const tr=make('tr');cell(tr,doc.date);cell(tr,doc.category);cell(tr,doc.original_name);body.append(tr);}
      wrap.append(table);d.append(wrap);$('documents').append(d);
    }
  }
  function fileLink(taskId,f){ const link=make('a','下载 '+f.name);link.href='/api/tasks/'+encodeURIComponent(taskId)+'/file/'+encodeURIComponent(f.name);return link; }
  function downloads(t) {
    const el=$('download-items');el.replaceChildren();
    if(t.family_phase!=='analysis') {
      // v4.6.16：先说明状态与数量，再列文件（避免空白区被当成故障）
      const n=(t.files||[]).length;
      const stMsg=t.status==='done' ? ('已完成 · 共 '+n+' 个文件') : ((labels[t.status]||'进行中')+' · 当前 '+n+' 个文件，可能继续增加');
      el.append(make('p', stMsg+'（若应有产物未出现，请稍后刷新一次）', 'quiet'));
      for(const file of t.files||[]){const box=make('div','','download-row');box.append(fileLink(t.id,file));el.append(box);}
      if(t.family_parent && /^[0-9a-f]{16}$/.test(t.family_parent)) {const a=make('a','返回同族分析结果');a.href='/tasks/family/'+t.family_parent;el.append(a);}
      if(t.family_missing?.length)el.append(make('p','以下地区未获取到文书：'+t.family_missing.map(x=>regions[x]||x).join('、'),'quiet'));
      return;
    }
    for(const d of t.family_downloads||[]) {
      const row=make('div','','download-row');
      row.append(make('span',d.regions.map(r=>regions[r]||r).join('、')+' · '+(labels[d.status]||'状态未知')));
      for(const f of d.files||[])row.append(fileLink(d.id,f));
      if(d.missing?.length)row.append(make('small','未获取：'+d.missing.map(r=>regions[r]||r).join('、'),'quiet'));
      if(d.error)row.append(make('small',d.error,'quiet'));
      el.append(row);
    }
    if(!Object.keys(analysis?.eligible||{}).length)el.append(make('p','当前清单没有可按需下载的地区。','quiet'));
  }
  function render(t) {
    task=t;$('task-number').textContent=t.title||'同族分析';
    $('task-meta').textContent=[regions[t.family_country]||t.family_country,t.created].filter(Boolean).join(' · ');
    $('task-status').textContent=labels[t.status]||'状态未知';$('task-status').dataset.status=t.status;
    const notice=$('family-notice');
    const down=t.family_notice==='jplatpat-maintenance';
    notice.hidden=!down;
    notice.textContent=down?'J-PlatPat OPD 当前不可用（服务维护），本次同族数据来自智慧芽 P014／P012 同源互核，未经独立第三方核对；审查文书清单无法提供。J-PlatPat 恢复后请重新查询。':'';
    $('cancel').hidden=!active(t.status);
    const pnd=(t.status==='paused' && t.pending)?t.pending:null;
    $('fallback-card').hidden=!pnd;
    if(pnd){
      $('fallback-question').textContent=pnd.question||'';
      const batchSize=Array.isArray(pnd.api_requests)?pnd.api_requests.length:0;
      $('fallback-hint').textContent=batchSize
        ? '本次确认将执行 '+batchSize+' 项智慧芽计费调用：同族信息（P014）与完整著录信息（P012），每项各一次；确认后不再二次询问。'
        : '确认后执行本次智慧芽调用，可能消耗共享套餐额度；如不需要，请取消任务。';
      $('fallback-approve').disabled=busy||!pnd.digest;
    }
    if(t.family_analysis)showAnalysis(t.family_analysis);
    const hasDownloads=!!analysis||t.family_phase!=='analysis'||t.status==='done';
    $('download-card').hidden=!hasDownloads;
    $('download').hidden=!(analysis && t.status==='done' && Object.keys(analysis.eligible||{}).length);
    $('download').disabled=busy;
    if(hasDownloads)downloads(t);
    $('logs').hidden=!t.log?.length;$('log-text').textContent=Array.isArray(t.log)?t.log.join('\n'):(t.log||'');
    if(t.error)err(t.error);
  }
  async function load() {
    clearTimeout(timer);if(loading)return;loading=true;
    try {
      if(!id)throw new Error('任务编号无效');
      const t=(await api(apiRoot)).task;if(t.kind!=='family')throw new Error('任务不存在');
      err('');render(t);
      if(active(t.status)||(t.family_downloads||[]).some(d=>active(d.status)))timer=setTimeout(load,2200);
    }catch(e){err(e.message||'任务加载失败',true);}finally{loading=false;}
  }
  $('reload').onclick=load;
  $('fallback-approve').onclick=async()=>{
    const pnd=task?.pending;if(!pnd?.digest||busy)return;
    busy=true;$('fallback-approve').disabled=true;
    try{await api(apiRoot+'/resume',{digest:pnd.digest,response:'确认调用'});await load();}
    catch(e){err(e.message||'确认失败');}
    finally{busy=false;if(task&&task.pending)$('fallback-approve').disabled=false;}
  };
  document.querySelectorAll('[data-lang]').forEach(b=>b.onclick=()=>{ if(analysis)showSummary(analysis,b.dataset.lang); });
  $('download').onclick=()=>{
    if(!analysis || busy)return;
    $('choices').querySelectorAll('label').forEach(x=>x.remove());
    for(const [code,count] of Object.entries(analysis.eligible||{})) {
      const l=make('label'),i=make('input');i.type='checkbox';i.value=code;l.append(i,make('span',`${regions[code]||code} · ${count} 件候选`));$('choices').append(l);
    }
    $('approve').disabled=true;$('confirm').showModal();
  };
  $('choices').onchange=()=>{$('approve').disabled=busy||!flags().length;};
  $('dismiss').onclick=()=>$('confirm').close();
  $('download-form').onsubmit=async event=>{
    event.preventDefault();const requested=flags();if(!requested.length||busy)return;
    busy=true;$('approve').disabled=true;$('dismiss').disabled=true;
    try{await api(apiRoot+'/family-download',{regions:requested,confirm:true});$('confirm').close();await load();}
    catch(e){$('confirm').close();err(e.message||'下载请求失败');}
    finally{busy=false;$('dismiss').disabled=false;$('download').disabled=false;}
  };
  $('cancel').onclick=async()=>{
    if(!task || !active(task.status) || !window.confirm('确定取消本次同族任务？'))return;
    $('cancel').disabled=true;
    try{await api(apiRoot+'/cancel',{});await load();}catch(e){err(e.message||'取消失败');}finally{$('cancel').disabled=false;}
  };
  load();
})();

(() => {
  'use strict';
  const themes = [
    {id:'blue', name:'星际蓝', detail:'清爽利落 · 默认'},
    {id:'jade', name:'松石绿', detail:'清润沉静'},
    {id:'violet', name:'雾霭紫', detail:'柔和雅致'},
    {id:'amber', name:'琥珀棕', detail:'温暖纸感'},
    {id:'slate', name:'石墨灰', detail:'克制专注'}
  ];
  const key = 'patent-portal-appearance-v1';
  const root = document.documentElement;
  const valid = id => themes.some(theme => theme.id === id) ? id : 'blue';
  let selected = 'blue';
  try { selected = valid(localStorage.getItem(key)); } catch (_) {}
  root.dataset.portalTheme = selected;
  const icon = '<svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="m10 3-.6 2.1-1.7 1-2.2-.5-2 3.4L5 10.7v2.6l-1.5 1.7 2 3.4 2.2-.5 1.7 1 .6 2.1h4l.6-2.1 1.7-1 2.2.5 2-3.4-1.5-1.7v-2.6l1.5-1.7-2-3.4-2.2.5-1.7-1L14 3z"/></svg>';
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  };
  function mount() {
    const top = document.querySelector('body > header');
    if (!top || document.getElementById('portal-appearance')) return;
    const open = el('button','portal-theme-trigger');
    open.type = 'button'; open.setAttribute('aria-label','设置'); open.setAttribute('aria-haspopup','dialog');
    open.setAttribute('aria-controls','portal-appearance'); open.title = '设置';
    open.innerHTML = icon; open.append(el('span','','设置'));
    const anchor = top.querySelector('#out,#logout,.back');
    if (anchor) anchor.before(open); else top.append(open);
    const dialog = el('dialog','portal-theme-dialog');
    dialog.id = 'portal-appearance'; dialog.setAttribute('aria-labelledby','portal-theme-heading');
    const panel = el('div','portal-theme-panel');
    const head = el('div','portal-theme-head');
    const headings = el('div'); headings.append(el('div','portal-theme-kicker','设置'));
    const title = el('h2','','页面主题'); title.id = 'portal-theme-heading'; headings.append(title);
    head.append(headings);
    const x = el('button','portal-theme-x','×'); x.type='button'; x.setAttribute('aria-label','关闭设置');
    head.append(x); panel.append(head);
    const group = el('fieldset','portal-theme-grid');
    group.append(el('legend','portal-theme-sr','选择页面主题'));
    const radios = new Map();
    for (const t of themes) {
      const card = el('label','portal-theme-option'); card.dataset.swatch = t.id;
      const radio = el('input','portal-theme-sr'); radio.type='radio'; radio.name='portal-theme'; radio.value=t.id;
      radio.setAttribute('aria-label',t.name); radios.set(t.id,radio);
      const inner = el('span','portal-theme-option-inner');
      const preview = el('span','portal-theme-preview'); preview.setAttribute('aria-hidden','true');
      preview.append(el('i','portal-theme-p-rail'),el('i','portal-theme-p-lines'),el('i','portal-theme-p-button'));
      const copy=el('span','portal-theme-copy'); copy.append(el('strong','',t.name),el('small','',t.detail));
      const check=el('span','portal-theme-check','✓'); check.setAttribute('aria-hidden','true');
      inner.append(preview,copy,check); card.append(radio,inner); group.append(card);
    }
    panel.append(group);
    const foot=el('div','portal-theme-foot');
    foot.append(el('span','','选择后立即生效，仅保存在此浏览器。'));
    const done=el('button','portal-theme-done','完成'); done.type='button'; foot.append(done);
    panel.append(foot); dialog.append(panel); document.body.append(dialog);
    const sync = id => { selected=valid(id); root.dataset.portalTheme=selected; radios.get(selected).checked=true; };
    function close() { dialog.close(); }
    open.addEventListener('click',() => { if (!dialog.open) { dialog.showModal(); radios.get(selected).focus(); } });
    x.addEventListener('click',close); done.addEventListener('click',close);
    dialog.addEventListener('close',() => open.focus());
    let outside = false;
    dialog.addEventListener('pointerdown',e => { outside=e.target===dialog; });
    dialog.addEventListener('click',e => { if (outside && e.target===dialog) close(); });
    group.addEventListener('change',e => {
      if (e.target.name!=='portal-theme') return;
      sync(e.target.value);
      try { localStorage.setItem(key,selected); } catch (_) {}
    });
    window.addEventListener('storage',e => { if (e.key===key || e.key===null) sync(e.newValue); });
    sync(selected);
  }
  if (document.readyState==='loading') document.addEventListener('DOMContentLoaded',mount,{once:true}); else mount();
})();

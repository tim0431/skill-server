(() => {
  'use strict';
  const rail = document.querySelector('body > aside.rail');
  const top = document.querySelector('body > header');
  if (!rail || !top || rail.id) return;
  const root = document.documentElement;
  const phone = matchMedia('(max-width: 650px)');
  const key = 'patent-portal-left-navigation';
  let desktopOpen = true, mobileOpen = false;
  try { desktopOpen = localStorage.getItem(key) !== 'closed'; } catch (_) {}
  rail.id = 'portal-left-navigation';
  const button = document.createElement('button');
  button.type = 'button'; button.className = 'portal-rail-toggle';
  button.setAttribute('aria-controls', rail.id);
  button.innerHTML = '<svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16M13 9h4m-4 6h4"/></svg>';
  top.prepend(button);
  const close = document.createElement('button');
  close.type = 'button'; close.className = 'portal-rail-close'; close.setAttribute('aria-label', '隐藏左侧导航');
  close.innerHTML = '<svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>';
  rail.prepend(close);
  const backdrop = document.createElement('div');
  backdrop.className = 'portal-rail-backdrop'; backdrop.hidden = true; backdrop.setAttribute('aria-hidden', 'true');
  top.after(backdrop);
  function sync() {
    root.dataset.portalRailDesktop = desktopOpen ? 'open' : 'closed';
    root.dataset.portalRailMobile = phone.matches && mobileOpen ? 'open' : 'closed';
    const expanded = phone.matches ? mobileOpen : desktopOpen;
    const modal = phone.matches && mobileOpen;
    backdrop.hidden = !modal;
    if (modal) { rail.setAttribute('role','dialog'); rail.setAttribute('aria-modal','true'); }
    else { rail.removeAttribute('role'); rail.removeAttribute('aria-modal'); }
    for (const outside of document.querySelectorAll('body > header, body > main')) outside.inert = modal;
    button.setAttribute('aria-expanded', String(expanded));
    button.setAttribute('aria-label', (expanded ? '隐藏' : '展开') + '左侧导航');
    button.title = button.getAttribute('aria-label');
  }
  function hideMobile(returnFocus) {
    if (!mobileOpen) return;
    mobileOpen = false; sync();
    if (returnFocus) button.focus();
  }
  button.addEventListener('click', () => {
    if (phone.matches) {
      if (mobileOpen) hideMobile(true);
      else { mobileOpen = true; sync(); close.focus(); }
    } else {
      desktopOpen = !desktopOpen;
      try { localStorage.setItem(key, desktopOpen ? 'open' : 'closed'); } catch (_) {}
      sync();
    }
  });
  close.addEventListener('click', () => hideMobile(true));
  backdrop.addEventListener('click', () => hideMobile(true));
  rail.addEventListener('click', e => { if (e.target.closest('a')) hideMobile(true); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && mobileOpen) { e.preventDefault(); hideMobile(true); }
    if (e.key === 'Tab' && mobileOpen) {
      const controls = Array.from(rail.querySelectorAll('button,a[href]')).filter(el => el.getClientRects().length);
      const pos = controls.indexOf(document.activeElement);
      if (pos < 0 || (e.shiftKey ? pos === 0 : pos === controls.length-1)) {
        e.preventDefault(); controls[e.shiftKey ? controls.length-1 : 0]?.focus();
      }
    }
  });
  phone.addEventListener('change', () => { const hadFocus = rail.contains(document.activeElement); mobileOpen = false; sync(); if (hadFocus && phone.matches) button.focus(); });
  window.addEventListener('storage', e => { if (e.key === key) { desktopOpen = e.newValue !== 'closed'; sync(); } });
  // 「我的任务」常驻：把任务列表挂到当前页面的左侧栏。工作台首页 index.html 自带同款实现
  // （有 #rail-tasks 时跳过，避免重复注入）。点击条目统一回工作台详情页打开。
  if (!document.getElementById('rail-tasks')) {
    const box = document.createElement('div');
    box.className = 'rail-tasks';
    box.id = 'rail-tasks';
    box.innerHTML = '<div class="rail-tasks-head"><b>我的任务</b><span></span></div><div class="rail-task-list"></div>';
    rail.appendChild(box);
    const list = box.querySelector('.rail-task-list');
    const counter = box.querySelector('.rail-tasks-head span');
    const esc = v => String(v == null ? '' : v).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
    const stateOf = s => ['queued', 'running', 'done', 'failed', 'paused', 'blocked', 'canceled'].indexOf(String(s || '')) >= 0 ? String(s) : 'other';
    const timeOf = v => String(v || '').slice(5, 16);
    const inPath = location.pathname.match(/\/tasks\/family\/([0-9a-f]{16})/);
    const current = new URLSearchParams(location.search).get('task') || (inPath ? inPath[1] : '');
    fetch('/api/tasks', {credentials: 'same-origin'}).then(r => r.ok ? r.json() : {tasks: []}).then(j => {
      const rows = (Array.isArray(j.tasks) ? j.tasks : []).filter(t => t && /^[0-9a-f]{16}$/.test(String(t.id)));
      counter.textContent = rows.length ? rows.length + ' 项' : '';
      list.innerHTML = rows.map(t => {
        const id = String(t.id);
        const name = t.title || '未命名';
        return '<button type="button" class="rail-task' + (id === current ? ' on' : '') + '" data-rail-task="' + id +
          '" data-status="' + stateOf(t.status) + '" title="' + esc(name + ' · ' + (t.status || '')) + '">' +
          '<span class="rt-dot" aria-hidden="true"></span><span class="rt-name">' + esc(name) + '</span>' +
          '<span class="rt-time">' + esc(timeOf(t.created)) + '</span></button>';
      }).join('') || '<p class="rail-task-empty">还没有任务。</p>';
    }).catch(() => {});
    list.addEventListener('click', e => {
      const btn = e.target.closest('[data-rail-task]');
      if (btn) location.href = '/?task=' + encodeURIComponent(btn.getAttribute('data-rail-task'));
    });
  }
  sync();
})();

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
  // 桌面宽屏：拖侧栏右边缘调宽度，宽度记在本浏览器里，所有带左边栏的页面通用；双击恢复默认
  const widthKey = 'patent-portal-left-navigation-width';
  const wide = matchMedia('(min-width: 851px)');
  const MIN_W = 180, MAX_W = 420;
  let railWidth = 0;
  try { railWidth = parseInt(localStorage.getItem(widthKey), 10) || 0; } catch (_) {}
  const grip = document.createElement('div');
  grip.className = 'portal-rail-resizer';
  grip.tabIndex = 0;
  grip.setAttribute('role', 'separator'); grip.setAttribute('aria-orientation', 'vertical');
  grip.setAttribute('aria-label', '拖动调整左侧导航宽度');
  grip.title = '拖动调整宽度，双击恢复默认';
  rail.appendChild(grip);
  const clampW = w => Math.max(MIN_W, Math.min(MAX_W, Math.round(w)));
  const currentW = () => railWidth || parseFloat(getComputedStyle(root).getPropertyValue('--rail')) || 212;
  function applyWidth() {
    if (railWidth && desktopOpen && wide.matches) root.style.setProperty('--rail', railWidth + 'px');
    else root.style.removeProperty('--rail');
  }
  function saveWidth() {
    try { railWidth ? localStorage.setItem(widthKey, String(railWidth)) : localStorage.removeItem(widthKey); } catch (_) {}
  }
  grip.addEventListener('pointerdown', e => {
    if (!wide.matches || e.button !== 0) return;
    e.preventDefault();
    const startX = e.clientX, startW = currentW();
    grip.setPointerCapture(e.pointerId);
    root.classList.add('portal-rail-resizing');
    const move = ev => { railWidth = clampW(startW + ev.clientX - startX); applyWidth(); };
    const up = () => {
      grip.removeEventListener('pointermove', move); grip.removeEventListener('pointerup', up); grip.removeEventListener('pointercancel', up);
      root.classList.remove('portal-rail-resizing'); saveWidth();
    };
    grip.addEventListener('pointermove', move); grip.addEventListener('pointerup', up); grip.addEventListener('pointercancel', up);
  });
  grip.addEventListener('dblclick', () => { railWidth = 0; saveWidth(); applyWidth(); });
  grip.addEventListener('keydown', e => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    railWidth = clampW(currentW() + (e.key === 'ArrowRight' ? 16 : -16)); applyWidth(); saveWidth();
  });
  wide.addEventListener('change', applyWidth);
  window.addEventListener('storage', e => { if (e.key === widthKey) { railWidth = parseInt(e.newValue, 10) || 0; applyWidth(); } });
  function sync() {
    applyWidth();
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
    box.innerHTML = '<div class="rail-tasks-head"><b>最近任务</b><span></span></div><div class="rail-task-list"></div>';
    rail.appendChild(box);
    const list = box.querySelector('.rail-task-list');
    const counter = box.querySelector('.rail-tasks-head span');
    const esc = v => String(v == null ? '' : v).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
    const stateOf = s => ['queued', 'running', 'done', 'failed', 'paused', 'blocked', 'canceled'].indexOf(String(s || '')) >= 0 ? String(s) : 'other';
    const timeOf = v => String(v || '').slice(5, 16);
    const inPath = location.pathname.match(/\/tasks\/family\/([0-9a-f]{16})/);
    const current = new URLSearchParams(location.search).get('task') || (inPath ? inPath[1] : '');
    const KIND_NAME = {proofread: '翻译校对', family: '检索同族', oa: '审查意见答复', skill: '技能工作台', oasuite: '一站式 OA'};
    const getJson = u => fetch(u, {credentials: 'same-origin'}).then(r => r.ok ? r.json() : {}).catch(() => ({}));
    Promise.all([getJson('/api/tasks'), getJson('/api/skills')]).then(([j, sj]) => {
      const names = {};
      (Array.isArray(sj.skills) ? sj.skills : []).forEach(s => { if (s && s.id) names[s.id] = String(s.name || s.id).replace(/\bOA *意见/g, '审查意见').replace(/\bOA +(?=[\u4e00-\u9fff])/g, '审查意见').replace(/\bOA\b/g, '审查意见'); });
      const skillOf = t => t.skill_id ? (names[t.skill_id] || String(t.skill_id)) : (KIND_NAME[t.kind] || String(t.kind || '未知技能'));
      const caseOf = t => { const v = String(t.title || '').trim(); return (!v || v === '未命名' || v === String(t.skill_id || '') || v === String(t.kind || '')) ? '' : v; };
      const rows = (Array.isArray(j.tasks) ? j.tasks : []).filter(t => t && /^[0-9a-f]{16}$/.test(String(t.id)));
      counter.textContent = rows.length ? rows.length + ' 项' : '';
      list.innerHTML = rows.map(t => {
        const id = String(t.id);
        const name = skillOf(t), caseNo = caseOf(t);
        return '<button type="button" class="rail-task' + (id === current ? ' on' : '') + '" data-rail-task="' + id +
          '" data-status="' + stateOf(t.status) + '" title="' + esc((caseNo ? caseNo + ' · ' : '') + name + ' · ' + (t.status || '')) + '">' +
          '<span class="rt-dot" aria-hidden="true"></span><span class="rt-main"><span class="rt-name">' + esc(caseNo || '未填案号') + '</span>' +
          '<span class="rt-case">' + esc(name) + '</span></span>' +
          '<span class="rt-time">' + esc(timeOf(t.created)) + '</span></button>';
      }).join('') || '<p class="rail-task-empty">还没有任务。</p>';
    }).catch(() => {});
    list.addEventListener('click', e => {
      const btn = e.target.closest('[data-rail-task]');
      if (btn) location.href = '/?task=' + encodeURIComponent(btn.getAttribute('data-rail-task'));
    });
  }
  // 「个人术语」入口：所有带左边栏的页面共用这一处，插在「我的记忆」之后
  (() => {
    const nav = rail.querySelector('.rail-nav');
    if (!nav || nav.querySelector('[data-rail-terms]')) return;
    const home = !!document.getElementById('terms-view');
    const t = document.createElement('a');
    t.className = 'rail-link'; t.href = home ? '#terms' : '/#terms'; t.setAttribute('data-rail-terms', '');
    if (home) t.id = 'termsNav';
    t.innerHTML = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M5 4.5A1.5 1.5 0 0 1 6.5 3H19v15H6.5A1.5 1.5 0 0 0 5 19.5v-15Z"/><path d="M5 19.5A1.5 1.5 0 0 0 6.5 21H19M9 7.5h6M9 11h4"/></svg><span>个人术语</span>';
    const mem = nav.querySelector('a[href="#memory"], a[href="/#memory"]');
    if (mem) mem.after(t); else nav.appendChild(t);
  })();
  // 管理员账号常驻「管理控制台」：按上次识别的角色先同步插入，避免加载后侧栏下移；再用 /api/me 校正。
  const railNav = rail.querySelector('.rail-nav');
  const adminKey = 'portal-rail-admin';
  const adminLink = () => railNav && railNav.querySelector('a[href="/admin"]');
  const ownAdmin = !!adminLink();
  const addAdmin = () => {
    if (!railNav || adminLink()) return;
    const a = document.createElement('a');
    a.className = 'rail-link';
    a.href = '/admin';
    a.setAttribute('data-rail-admin', '');
    a.innerHTML = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/></svg><span>管理控制台</span>';
    railNav.appendChild(a);
  };
  if (railNav && !ownAdmin) {
    let cached = '';
    try { cached = localStorage.getItem(adminKey) || ''; } catch (e) {}
    if (cached === '1') addAdmin();
  }
  // 站内提醒：一次弹一条，点「知道了」或「查看任务」后标为已读
  const showNotices = (list) => {
    if (!Array.isArray(list) || !list.length || document.querySelector('.rail-notice')) return;
    const n = list[0];
    const wrap = document.createElement('div');
    wrap.className = 'rail-notice';
    const box = document.createElement('div');
    box.className = 'rail-notice-box';
    box.setAttribute('role', 'dialog'); box.setAttribute('aria-modal', 'true');
    const h = document.createElement('h3'); h.textContent = n.title || '提醒';
    const p = document.createElement('p'); p.textContent = n.body || '';
    const act = document.createElement('div'); act.className = 'rail-notice-act';
    const close = (go) => {
      fetch('/api/me/notices/read', {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRF': '1'}, body: JSON.stringify({id: n.id})})
        .catch(() => {}).finally(() => {
          wrap.remove();
          if (go) location.href = '/?task=' + encodeURIComponent(n.task_id);
          else showNotices(list.slice(1));
        });
    };
    const ok = document.createElement('button'); ok.type = 'button'; ok.textContent = '知道了'; ok.onclick = () => close(false);
    act.appendChild(ok);
    if (n.task_id) {
      const go = document.createElement('button'); go.type = 'button'; go.className = 'rail-notice-primary';
      go.textContent = '查看任务'; go.onclick = () => close(true); act.appendChild(go);
    }
    box.append(h, p, act); wrap.appendChild(box); document.body.appendChild(wrap);
    (n.task_id ? act.lastChild : ok).focus();
  };
  fetch('/api/me', {credentials: 'same-origin'}).then(r => r.ok ? r.json() : null).then(j => {
    if (!j) return;
    showNotices(j.notices);
    const isAdmin = j.role === 'admin';
    try { localStorage.setItem(adminKey, isAdmin ? '1' : '0'); } catch (e) {}
    if (ownAdmin) return;
    if (isAdmin) addAdmin();
    else { const a = railNav && railNav.querySelector('a[data-rail-admin]'); if (a) a.remove(); }
  }).catch(() => {});
  sync();
})();

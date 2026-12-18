(() => {
  'use strict';
  const root = document.documentElement;
  const caret = '<svg class="pp-caret" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
  const ico = {
    pw: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>',
    admin: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/></svg>',
    home: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/></svg>',
    out: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 17l5-5-5-5M15 12H4"/></svg>'
  };
  const kind = n => {
    const t = (n.textContent || '').trim(), id = n.id || '', href = n.getAttribute('href') || '';
    if (/^(out|logout|admin-logout)$/.test(id) || t === '退出') return 'out';
    if (n.classList.contains('portal-theme-trigger')) return 'set';
    if (href === '/password' || t === '修改密码') return 'pw';
    if (href === '/admin' || t === '管理') return 'admin';
    if (t === '返回工作台') return 'home';
    return 'x';
  };
  const order = {pw: 1, admin: 2, home: 3, x: 4, set: 5, out: 9};

  function buildMenu() {
    const top = document.querySelector('body > header');
    if (!top || top.querySelector('.pp-user')) return;
    const avatar = top.querySelector(':scope > .avatar'), who = top.querySelector(':scope > .who');
    if (!avatar && !who) return;
    const wrap = document.createElement('div'); wrap.className = 'pp-user';
    const btn = document.createElement('button'); btn.type = 'button'; btn.className = 'pp-user-btn';
    btn.setAttribute('aria-haspopup', 'menu'); btn.setAttribute('aria-expanded', 'false'); btn.title = '账号菜单';
    const menu = document.createElement('div'); menu.className = 'pp-menu'; menu.setAttribute('role', 'menu');
    const head = document.createElement('div'); head.className = 'pp-menu-head';
    menu.append(head);
    (avatar || who).before(wrap);
    if (avatar) btn.append(avatar);
    if (who) btn.append(who);
    btn.insertAdjacentHTML('beforeend', caret);
    wrap.append(btn, menu);

    const adopt = () => {
      const items = [...top.children].filter(n => n !== wrap && !n.matches('.breadcrumb,.grow,.rail-toggle,[data-rail-toggle],.portal-rail-toggle,.mobile-only') && n.matches('a,button,.header-divider') && !n.closest('.breadcrumb'));
      for (const n of items) {
        if (n.classList.contains('header-divider')) { n.remove(); continue; }
        const k = kind(n);
        n.dataset.ppOrder = order[k];
        n.setAttribute('role', 'menuitem');
        if (k === 'out') n.classList.add('pp-logout');
        if (ico[k] && !n.querySelector('svg')) n.insertAdjacentHTML('afterbegin', ico[k]);
        if (k === 'admin') { const s = n.querySelector('svg'); n.textContent = '管理控制台'; if (s) n.prepend(s); }
        menu.append(n);
      }
      if (!menu.querySelector('a[href="/password"]')) {
        const a = document.createElement('a'); a.href = '/password'; a.setAttribute('role', 'menuitem');
        a.dataset.ppOrder = order.pw; a.innerHTML = ico.pw + '修改密码'; menu.append(a);
      }
      [...menu.children].filter(n => n !== head).sort((a, b) => (+a.dataset.ppOrder || 4) - (+b.dataset.ppOrder || 4)).forEach(n => menu.append(n));
    };
    adopt();
    new MutationObserver(adopt).observe(top, {childList: true});

    const syncWho = () => {
      const t = (who && who.textContent || '').trim();
      head.textContent = t && t !== '加载中' ? '当前账号：' + t : '当前账号';
      const ch = t && t !== '加载中' ? t.replace(/^[\s（(]+/, '')[0] : '';
      if (avatar && ch) avatar.textContent = /[a-z]/i.test(ch) ? ch.toUpperCase() : ch;
    };
    syncWho();
    if (who) new MutationObserver(syncWho).observe(who, {childList: true, characterData: true, subtree: true});

    const close = () => { wrap.classList.remove('open'); btn.setAttribute('aria-expanded', 'false'); };
    btn.addEventListener('click', e => { e.stopPropagation(); const o = wrap.classList.toggle('open'); btn.setAttribute('aria-expanded', String(o)); });
    menu.addEventListener('click', e => { if (e.target.closest('a,button')) setTimeout(close, 0); });
    document.addEventListener('click', e => { if (!wrap.contains(e.target)) close(); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && wrap.classList.contains('open')) { close(); btn.focus(); } });
  }

  const cards = n => '<div class="pp-skel-card"><i></i><i></i><i></i><i></i></div>'.repeat(n);
  const rows = n => '<div class="pp-skel-row"><i></i><i></i><i></i><i></i></div>'.repeat(n);
  function skeletons() {
    const grid = document.getElementById('skill-grid');
    if (grid) {
      const fix = () => { const g = grid.querySelector('.gallery-empty'); if (g && !g.classList.contains('pp-skel') && /正在加载/.test(g.textContent)) { g.classList.add('pp-skel'); g.setAttribute('aria-label', '正在加载技能'); g.innerHTML = cards(8); } };
      fix(); new MutationObserver(fix).observe(grid, {childList: true});
    }
    const empty = document.getElementById('empty');
    if (empty) {
      const fix = () => {
        const t = empty.textContent.trim();
        if (/^加载中/.test(t)) { if (!empty.classList.contains('pp-skel-rows')) { empty.classList.add('pp-skel-rows'); empty.setAttribute('aria-label', '加载中'); empty.innerHTML = rows(4); } }
        else if (empty.classList.contains('pp-skel-rows') && empty.querySelector('.pp-skel-row') == null) empty.classList.remove('pp-skel-rows');
      };
      fix(); new MutationObserver(() => { if (empty.classList.contains('pp-skel-rows') && !empty.querySelector('.pp-skel-row')) empty.classList.remove('pp-skel-rows'); fix(); }).observe(empty, {childList: true, characterData: true, subtree: true});
    }
  }

  const start = () => { buildMenu(); skeletons(); setTimeout(() => root.classList.add('pp-ready'), 1200); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => setTimeout(start, 0)); else setTimeout(start, 0);
})();

(() => {
  'use strict';
  const themes = [
    {id:'blue', name:'星际蓝', detail:'清爽利落 · 默认'},
    {id:'jade', name:'松石绿', detail:'清润沉静'},
    {id:'violet', name:'雾霭紫', detail:'柔和雅致'},
    {id:'amber', name:'琥珀棕', detail:'温暖纸感'},
    {id:'slate', name:'石墨灰', detail:'克制专注'},
    {id:'navy', name:'专业藏青', detail:'深色侧栏 · 稳重'},
    {id:'celadon', name:'青瓷', detail:'深青侧栏 · 护眼'},
    {id:'sand', name:'暖砂', detail:'深棕侧栏 · 质感'},
    {id:'night', name:'暗夜', detail:'深色模式'},
    {id:'indigo', name:'和风靛蓝', detail:'靛蓝侧栏 · 和风'},
    {id:'apple', name:'苹果', detail:'毛玻璃 · 系统字体'}
  ];
  const backgrounds = [
    {id:'none', name:'无背景', detail:'纯色'},
    {id:'dots', name:'点阵网格', detail:'静态'},
    {id:'grid', name:'制图方格纸', detail:'静态'},
    {id:'paper', name:'纸张颗粒', detail:'静态'},
    {id:'glow', name:'柔光晕染', detail:'静态'},
    {id:'seigaiha', name:'青海波', detail:'静态 · 和风'},
    {id:'fuji', name:'富士山', detail:'静态 · 和风'},
    {id:'sakura', name:'樱花纹', detail:'静态 · 和风'},
    {id:'torii', name:'鸟居', detail:'静态 · 和风'},
    {id:'flow', name:'流光渐变', detail:'动态'},
    {id:'blobs', name:'漂浮光斑', detail:'动态'},
    {id:'scan', name:'制图扫描线', detail:'动态'},
    {id:'net', name:'星点连线', detail:'动态'},
    {id:'waves', name:'海浪', detail:'动态'},
    {id:'petals', name:'樱花飘落', detail:'动态 · 和风'},
    {id:'clouds', name:'富士云海', detail:'动态 · 和风'},
    {id:'moon', name:'鸟居月夜', detail:'动态 · 和风'}
  ];
  const key = 'patent-portal-appearance-v1';
  const bgKey = 'patent-portal-background-v1';
  const root = document.documentElement;
  const valid = id => themes.some(theme => theme.id === id) ? id : 'blue';
  const validBg = id => backgrounds.some(bg => bg.id === id) ? id : 'none';
  let selected = 'blue', selectedBg = 'none';
  try { selected = valid(localStorage.getItem(key)); selectedBg = validBg(localStorage.getItem(bgKey)); } catch (_) {}
  root.dataset.portalTheme = selected;
  root.dataset.portalBg = selectedBg;
  const still = () => window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;

  const mountain = '<path class="pb-fill" d="M0 400V318c120-6 236-30 352-88l150-118c26-20 70-20 96 0l150 118c116 58 232 82 452 88v82z"/><path class="pb-snow" d="M502 112c26-20 70-20 96 0l54 43-26-7-22 19-24-17-25 21-26-21-23 17-22-19-27 8z"/><path class="pb-fill2" d="M0 400v-40c180-26 330-14 520 6s420 22 680-14v48z"/>';
  const fuji = (cls) => '<svg class="pb-art ' + cls + '" viewBox="0 0 1200 400" preserveAspectRatio="xMidYMax slice" aria-hidden="true"><circle class="pb-sun" cx="880" cy="120" r="54"/>' + mountain + '</svg>';
  const torii = '<svg class="pb-art pb-torii" viewBox="0 0 400 320" preserveAspectRatio="xMaxYMax meet" aria-hidden="true"><circle class="pb-sun" cx="200" cy="150" r="96"/><g class="pb-gate"><path d="M24 58q176-34 352 0l8-16q-184-38-368 0z"/><rect x="52" y="62" width="296" height="12"/><rect x="62" y="112" width="276" height="13"/><rect x="190" y="74" width="20" height="38"/><path d="M104 74h22l6 230h-34zM274 74h22l6 230h-34z"/></g><path class="pb-line" d="M0 306h400M40 314h320"/></svg>';
  const seigaiha = '<svg class="pb-tile" aria-hidden="true"><defs><pattern id="pb-sgh" width="40" height="20" patternUnits="userSpaceOnUse">' +
    [[20,-10],[0,0],[40,0],[20,10],[0,20],[40,20],[20,30]].map(([x,y]) => [19,14,9,4].map(r => '<circle cx="'+x+'" cy="'+y+'" r="'+r+'"/>').join('')).join('') +
    '</pattern></defs><rect width="100%" height="100%" fill="url(#pb-sgh)"/></svg>';
  const flower = (x,y,s,o) => '<g transform="translate('+x+' '+y+') scale('+s+')" opacity="'+o+'">' + [0,72,144,216,288].map(a => '<path transform="rotate('+a+')" d="M0 0C-5-4-6-11-2-15L0-13 2-15C6-11 5-4 0 0z"/>').join('') + '<circle r="1.6" class="pb-core"/></g>';
  const sakura = '<svg class="pb-tile" aria-hidden="true"><defs><pattern id="pb-skr" width="120" height="120" patternUnits="userSpaceOnUse">' + flower(26,30,1.1,.9) + flower(86,78,.8,.7) + flower(70,18,.55,.55) + flower(20,96,.6,.6) + '</pattern></defs><rect width="100%" height="100%" fill="url(#pb-skr)"/></svg>';
  const cloudBand = '<svg class="pb-clouds" viewBox="0 0 2400 200" preserveAspectRatio="none" aria-hidden="true">' +
    [0,1200].map(o => '<g transform="translate('+o+' 0)"><ellipse cx="120" cy="140" rx="180" ry="34"/><ellipse cx="420" cy="120" rx="220" ry="40"/><ellipse cx="760" cy="150" rx="200" ry="30"/><ellipse cx="1040" cy="125" rx="190" ry="36"/></g>').join('') + '</svg>';
  const wave = (amp, base, period, phase) => { let d = 'M0 200'; for (let x = 0; x <= 2400; x += 20) d += 'L' + x + ' ' + (base + amp * Math.sin(2 * Math.PI * x / period + phase)).toFixed(1); return d + 'L2400 200z'; };
  const waves = '<svg class="pb-waves" viewBox="0 0 2400 200" preserveAspectRatio="none" aria-hidden="true"><path d="'+wave(18,90,1200,0)+'"/><path d="'+wave(14,120,600,1)+'"/><path d="'+wave(10,150,400,2)+'"/></svg>';
  const stars = '<i class="pb-star" style="left:12%;top:14%"></i><i class="pb-star" style="left:28%;top:8%;animation-delay:1.2s"></i><i class="pb-star" style="left:46%;top:20%;animation-delay:2.1s"></i><i class="pb-star" style="left:63%;top:10%;animation-delay:.6s"></i><i class="pb-star" style="left:78%;top:24%;animation-delay:1.8s"></i><i class="pb-star" style="left:90%;top:12%;animation-delay:2.7s"></i>';
  const netThumb = '<svg class="pb-tile" viewBox="0 0 120 60" aria-hidden="true"><g class="pb-netl"><path d="M14 14L40 30L70 12L96 34L60 48L40 30M70 12L60 48"/></g><g class="pb-netd"><circle cx="14" cy="14" r="2"/><circle cx="40" cy="30" r="2"/><circle cx="70" cy="12" r="2"/><circle cx="96" cy="34" r="2"/><circle cx="60" cy="48" r="2"/></g></svg>';
  const petalThumb = '<svg class="pb-tile" viewBox="0 0 120 60" aria-hidden="true"><g class="pb-petal"><ellipse cx="20" cy="14" rx="5" ry="3" transform="rotate(30 20 14)"/><ellipse cx="58" cy="36" rx="4" ry="2.5" transform="rotate(-20 58 36)"/><ellipse cx="92" cy="18" rx="5" ry="3" transform="rotate(60 92 18)"/><ellipse cx="36" cy="48" rx="3.5" ry="2" transform="rotate(10 36 48)"/><ellipse cx="104" cy="46" rx="4" ry="2.5"/></g></svg>';
  const layerHtml = id => ({
    seigaiha, sakura, fuji: fuji('pb-fuji'), torii,
    blobs: '<i class="pb-blob"></i><i class="pb-blob"></i><i class="pb-blob"></i>',
    net: '<canvas class="pb-canvas"></canvas>', petals: '<canvas class="pb-canvas"></canvas>',
    waves, clouds: fuji('pb-fuji') + cloudBand,
    moon: stars + '<i class="pb-moon"></i>' + torii
  })[id] || '';
  const thumbHtml = id => id === 'net' ? netThumb : id === 'petals' ? petalThumb : layerHtml(id);

  let layer = null, anim = 0, animFn = null;
  function cssVar(name, fallback) { const v = getComputedStyle(root).getPropertyValue(name).trim(); return v || fallback; }
  function stopAnim() { if (anim) cancelAnimationFrame(anim); anim = 0; animFn = null; }
  function startCanvas(kind) {
    const cv = layer.querySelector('canvas'); if (!cv) return;
    const ctx = cv.getContext('2d'); let W = 0, H = 0, pts = [];
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    function size() {
      W = innerWidth; H = innerHeight; cv.width = W * dpr; cv.height = H * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const n = kind === 'net' ? Math.min(70, Math.round(W * H / 22000)) : Math.min(46, Math.round(W / 34));
      pts = Array.from({length:n}, () => kind === 'net'
        ? {x:Math.random()*W, y:Math.random()*H, vx:(Math.random()-.5)*.3, vy:(Math.random()-.5)*.3}
        : {x:Math.random()*W, y:Math.random()*H, r:3+Math.random()*4, vy:.35+Math.random()*.6, sw:Math.random()*6.28, rot:Math.random()*6.28, vr:(Math.random()-.5)*.02, c:Math.random()});
    }
    const lineC = cssVar('--pt-main', '#4059df'), dotC = cssVar('--pt-focus', '#8496f5');
    function frame() {
      ctx.clearRect(0, 0, W, H);
      const move = !still();
      if (kind === 'net') {
        ctx.lineWidth = 1;
        for (let i = 0; i < pts.length; i++) {
          const p = pts[i];
          if (move) { p.x += p.vx; p.y += p.vy; if (p.x < 0 || p.x > W) p.vx *= -1; if (p.y < 0 || p.y > H) p.vy *= -1; }
          for (let j = i + 1; j < pts.length; j++) {
            const q = pts[j], d = Math.hypot(p.x - q.x, p.y - q.y);
            if (d < 140) { ctx.globalAlpha = .28 * (1 - d / 140); ctx.strokeStyle = lineC; ctx.beginPath(); ctx.moveTo(p.x, p.y); ctx.lineTo(q.x, q.y); ctx.stroke(); }
          }
          ctx.globalAlpha = .6; ctx.fillStyle = dotC; ctx.beginPath(); ctx.arc(p.x, p.y, 1.8, 0, 7); ctx.fill();
        }
      } else {
        for (const p of pts) {
          if (move) { p.y += p.vy; p.sw += .012; p.x += Math.sin(p.sw) * .5 + .15; p.rot += p.vr; if (p.y > H + 10) { p.y = -10; p.x = Math.random() * W; } if (p.x > W + 10) p.x = -10; }
          ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(p.rot); ctx.globalAlpha = .55;
          ctx.fillStyle = p.c < .5 ? '#F4B6C6' : p.c < .8 ? '#F8CDD8' : '#EFA0B5';
          ctx.beginPath(); ctx.ellipse(0, 0, p.r, p.r * .62, 0, 0, 7); ctx.fill(); ctx.restore();
        }
      }
      ctx.globalAlpha = 1;
      if (move && !document.hidden) anim = requestAnimationFrame(frame); else anim = 0;
    }
    size(); animFn = () => { if (!anim) anim = requestAnimationFrame(frame); };
    layer._resize = () => { size(); if (!anim) frame(); };
    frame();
  }
  function applyBg() {
    root.dataset.portalBg = selectedBg;
    if (!document.body) return;
    if (!layer) { layer = document.createElement('div'); layer.id = 'portal-bg'; layer.setAttribute('aria-hidden', 'true'); document.body.prepend(layer); }
    stopAnim(); layer.innerHTML = layerHtml(selectedBg);
    if (selectedBg === 'net' || selectedBg === 'petals') startCanvas(selectedBg);
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden && animFn) animFn(); });
  window.addEventListener('resize', () => { if (layer && layer._resize && layer.querySelector('canvas')) layer._resize(); });

  const icon = '<svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="m10 3-.6 2.1-1.7 1-2.2-.5-2 3.4L5 10.7v2.6l-1.5 1.7 2 3.4 2.2-.5 1.7 1 .6 2.1h4l.6-2.1 1.7-1 2.2.5 2-3.4-1.5-1.7v-2.6l1.5-1.7-2-3.4-2.2.5-1.7-1L14 3z"/></svg>';
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  };
  function mount() {
    applyBg();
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
    group.append(el('legend','portal-theme-section','配色'));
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
    const bgGroup = el('fieldset','portal-theme-grid portal-bg-grid');
    bgGroup.append(el('legend','portal-theme-section','背景'));
    const bgRadios = new Map();
    for (const b of backgrounds) {
      const card = el('label','portal-theme-option');
      const radio = el('input','portal-theme-sr'); radio.type='radio'; radio.name='portal-bg'; radio.value=b.id;
      radio.setAttribute('aria-label',b.name); bgRadios.set(b.id,radio);
      const inner = el('span','portal-theme-option-inner');
      const preview = el('span','portal-bg-thumb'); preview.dataset.bgThumb = b.id; preview.setAttribute('aria-hidden','true');
      preview.innerHTML = thumbHtml(b.id);
      const copy=el('span','portal-theme-copy'); copy.append(el('strong','',b.name),el('small','',b.detail));
      const check=el('span','portal-theme-check','✓'); check.setAttribute('aria-hidden','true');
      inner.append(preview,copy,check); card.append(radio,inner); bgGroup.append(card);
    }
    panel.append(bgGroup);
    const foot=el('div','portal-theme-foot');
    foot.append(el('span','','选择后立即生效，仅保存在此浏览器。'));
    const done=el('button','portal-theme-done','完成'); done.type='button'; foot.append(done);
    panel.append(foot); dialog.append(panel); document.body.append(dialog);
    const sync = id => { selected=valid(id); root.dataset.portalTheme=selected; radios.get(selected).checked=true; if (layer && layer.querySelector('canvas')) applyBg(); };
    const syncBg = id => { const v = validBg(id); bgRadios.get(v).checked = true; if (v !== selectedBg || !layer) { selectedBg = v; applyBg(); } };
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
    bgGroup.addEventListener('change',e => {
      if (e.target.name!=='portal-bg') return;
      syncBg(e.target.value);
      try { localStorage.setItem(bgKey,selectedBg); } catch (_) {}
    });
    window.addEventListener('storage',e => {
      if (e.key===key || e.key===null) sync(e.key===null ? null : e.newValue);
      if (e.key===bgKey || e.key===null) syncBg(e.key===null ? null : e.newValue);
    });
    sync(selected); bgRadios.get(selectedBg).checked = true;
  }
  if (document.readyState==='loading') document.addEventListener('DOMContentLoaded',mount,{once:true}); else mount();
})();

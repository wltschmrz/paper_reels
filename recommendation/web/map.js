// Scholar Map renderer: canvas 2D, pan/zoom, level-of-detail labels, relevance colouring.
export function mountMap(main, M, mine, ctx) {
  const { esc, api, paperCard, onPaperClick, focus, isDark } = ctx;
  const P = M.points, N = P.x.length;
  const scores = mine.scores && mine.scores.length === N ? mine.scores : null;
  const votes = mine.votes || {};
  const idIndex = new Map(P.id.map((id, i) => [id, i]));
  main.innerHTML = `<div class="mapwrap">
    <div class="mappanel">
      <input class="input" id="mq" placeholder="Search paper titles"/>
      <div id="mres"></div>
      <div><div class="small muted" style="margin-bottom:4px">Map hierarchy</div><input class="input" id="hq" placeholder="Search fields…" style="width:100%"/></div>
      <div class="hier" id="hier"></div>
      <label class="toggle"><span>Show voted papers</span><input type="checkbox" id="tv" checked/></label>
      <label class="toggle"><span>Colour by my relevance</span><input type="checkbox" id="tr" ${scores ? '' : 'disabled'}/></label>
      <div class="small faint" style="margin-top:auto">${N.toLocaleString()} papers · t-SNE of GTE-Large embeddings · labels by Qwen3.5-9B (field › subfield › sub-subfield)</div>
    </div>
    <div class="mapcanvas" id="mc"><canvas id="cv"></canvas><div class="maptip hidden" id="tip"></div>
      <div class="mappop hidden" id="pop"></div>
      <div class="mapctl"><button id="zh" title="Reset view">⌂</button><button id="zi" title="Zoom in">+</button><button id="zo" title="Zoom out">−</button></div>
      <div class="legend" id="lg"></div></div></div>`;
  const wrap = main.querySelector('#mc'), cv = main.querySelector('#cv'), g = cv.getContext('2d');
  const tip = main.querySelector('#tip'), pop = main.querySelector('#pop');
  pop.addEventListener('click', onPaperClick);
  let W = 0, H = 0, dpr = window.devicePixelRatio || 1;
  // world bounds
  let minx = Infinity, maxx = -Infinity, miny = Infinity, maxy = -Infinity;
  for (let i = 0; i < N; i++) { minx = Math.min(minx, P.x[i]); maxx = Math.max(maxx, P.x[i]); miny = Math.min(miny, P.y[i]); maxy = Math.max(maxy, P.y[i]); }
  const view = { cx: (minx + maxx) / 2, cy: (miny + maxy) / 2, k: 1 };
  let baseK = 1;
  // reopen where the user left the map (pan + zoom relative to the fitted scale)
  let savedView = null;
  try { savedView = JSON.parse(localStorage.getItem('ss-map-view') || 'null'); } catch { /* ignore */ }
  let hiField = null, hiSub = null, colorRel = false, showVotes = true, selected = -1;
  // spatial grid for hover
  const G = 64, gw = (maxx - minx) / G || 1, gh = (maxy - miny) / G || 1;
  const grid = Array.from({ length: G * G }, () => []);
  for (let i = 0; i < N; i++) { const gx = Math.min(G - 1, Math.floor((P.x[i] - minx) / gw)), gy = Math.min(G - 1, Math.floor((P.y[i] - miny) / gh)); grid[gy * G + gx].push(i); }
  const rgbDark = M.colors.map((c) => [parseInt(c.slice(1, 3), 16), parseInt(c.slice(3, 5), 16), parseInt(c.slice(5, 7), 16)]);
  const rgbLight = rgbDark.map((c) => c.map((v) => Math.round(v * 0.72)));  // deeper tones for light backgrounds
  const dark = () => isDark();
  const rgbOf = (f) => (dark() ? rgbDark : rgbLight)[f];
  const fieldCss = (f) => { const c = rgbOf(f); return `rgb(${c[0]},${c[1]},${c[2]})`; };

  function resize() {
    const r = wrap.getBoundingClientRect(); W = r.width; H = r.height; dpr = window.devicePixelRatio || 1;
    cv.width = W * dpr; cv.height = H * dpr; g.setTransform(dpr, 0, 0, dpr, 0, 0);
    baseK = 0.92 * Math.min(W / (maxx - minx), H / (maxy - miny));
    if (view.k === 1) {
      view.k = baseK;
      if (savedView && !focus) { view.cx = savedView.cx; view.cy = savedView.cy; view.k = baseK * savedView.z; }
    }
    draw();
  }
  // Snapshot of the rendered map (+ view) for the next visit's loading placeholder (see skeletonMap in app.js)
  let snapTimer = null;
  function snapshot() {
    try {
      localStorage.setItem('ss-map-view', JSON.stringify({ cx: view.cx, cy: view.cy, z: view.k / baseK }));
      if (!W || !H) return;
      const sc = Math.min(1, 1100 / W), c = document.createElement('canvas');
      c.width = Math.round(W * sc); c.height = Math.round(H * sc);
      const cg = c.getContext('2d');
      cg.fillStyle = getComputedStyle(wrap).backgroundColor || (dark() ? '#0f1514' : '#f7f8fa');
      cg.fillRect(0, 0, c.width, c.height);
      cg.setTransform(sc, 0, 0, sc, 0, 0);
      drawPoints(cg);  // dots only: labels and green/red vote markers are left out of the placeholder
      localStorage.setItem('ss-map-snap', JSON.stringify({ img: c.toDataURL('image/jpeg', 0.72), dark: dark() }));
    } catch { /* storage full or unavailable */ }
  }
  const scheduleSnap = () => { clearTimeout(snapTimer); snapTimer = setTimeout(snapshot, 1200); };
  const sx = (x) => (x - view.cx) * view.k + W / 2, sy = (y) => (y - view.cy) * view.k + H / 2;
  const wx = (px) => (px - W / 2) / view.k + view.cx, wy = (py) => (py - H / 2) / view.k + view.cy;
  // grey (irrelevant) -> teal (relevant), matching the ScholarShorts accent
  function relColor(s) { const t = Math.max(0, Math.min(1, (s + 20) / 120)); return dark() ? [Math.round(70 - 7 * t), Math.round(80 + 101 * t), Math.round(80 + 83 * t)] : [Math.round(185 - 165 * t), Math.round(190 - 65 * t), Math.round(190 - 75 * t)]; }

  // the dots only (no labels, vote markers or selection) — also used for the loading snapshot
  function drawPoints(g) {
    const z = view.k / baseK;
    const r = Math.max(1.1, Math.min(4.5, 1.0 * Math.sqrt(z)));
    g.globalCompositeOperation = dark() ? 'lighter' : 'source-over';
    const order = colorRel && scores ? [...Array(N).keys()].sort((a, b) => scores[a] - scores[b]) : null;
    for (let j = 0; j < N; j++) {
      const i = order ? order[j] : j;
      const x = sx(P.x[i]), y = sy(P.y[i]);
      if (x < -5 || y < -5 || x > W + 5 || y > H + 5) continue;
      let c, a = dark() ? 0.55 : 0.7;
      if (colorRel && scores) { c = relColor(scores[i]); a = scores[i] > 0 ? 0.95 : 0.35; }
      else c = rgbOf(P.f[i]);
      if ((hiField !== null && P.f[i] !== hiField) || (hiSub !== null && P.s[i] !== hiSub)) a = 0.06;
      g.fillStyle = `rgba(${c[0]},${c[1]},${c[2]},${a})`;
      g.fillRect(x - r / 2, y - r / 2, r, r);
    }
    g.globalCompositeOperation = 'source-over';
  }
  function draw() {
    scheduleSnap();
    g.clearRect(0, 0, W, H);
    const z = view.k / baseK;
    drawPoints(g);
    if (showVotes) {
      for (const [id, v] of Object.entries(votes)) {
        const i = idIndex.get(id); if (i === undefined) continue;
        const x = sx(P.x[i]), y = sy(P.y[i]);
        g.beginPath(); g.arc(x, y, 4.5, 0, 7); g.fillStyle = v > 0 ? '#22c55e' : '#ef4444'; g.fill(); g.lineWidth = 1.5; g.strokeStyle = dark() ? '#0b0b0b' : '#ffffff'; g.stroke();
      }
    }
    if (selected >= 0) { g.beginPath(); g.arc(sx(P.x[selected]), sy(P.y[selected]), 9, 0, 7); g.lineWidth = 2.5; g.strokeStyle = dark() ? '#fff' : '#133e3b'; g.stroke(); }
    drawLabels(z);
    main.querySelector('#lg').innerHTML = colorRel ? 'colour: my relevance (grey ≤ 0 → orange 100)' : `zoom ×${z.toFixed(1)}${z < 2.5 ? ' · zoom in for subfields' : z < 7 ? ' · zoom in for topics' : z < 16 ? ' · zoom in for paper titles' : ''}`;
  }
  function drawLabels(z) {
    const boxes = [];
    const fits = (x, y, w, h) => { for (const b of boxes) if (x < b[0] + b[2] && x + w > b[0] && y < b[1] + b[3] && y + h > b[1]) return false; boxes.push([x, y, w, h]); return true; };
    const lv = z < 2.5 ? [0] : z < 7 ? [1, 0] : z < 16 ? [2, 1] : [2];
    const labels = M.labels.filter((l) => lv.includes(l.level)).sort((a, b) => (lv.indexOf(a.level) - lv.indexOf(b.level)) || b.n - a.n);
    g.textAlign = 'center'; g.textBaseline = 'middle';
    for (const l of labels) {
      const x = sx(l.x), y = sy(l.y);
      if (x < 0 || y < 0 || x > W || y > H) continue;
      if (hiField !== null && M.fields[hiField] !== l.field) continue;
      const size = l.level === 0 ? 24 : l.level === 1 ? 16 : 13;
      g.font = `${l.level === 0 ? 700 : 600} ${size}px Inter, system-ui, sans-serif`;
      const w = g.measureText(l.text).width + 10;
      if (!fits(x - w / 2, y - size / 2 - 2, w, size + 4)) continue;
      const col = fieldCss(Math.max(0, M.fields.indexOf(l.field)));
      g.lineWidth = 4; g.strokeStyle = dark() ? 'rgba(12,18,17,.85)' : 'rgba(255,255,255,.92)'; g.strokeText(l.text, x, y);
      g.fillStyle = l.level === 0 ? col : (dark() ? '#e3efec' : '#133e3b'); g.fillText(l.text, x, y);
    }
    if (z >= 16) {
      g.font = '12px Inter, system-ui, sans-serif'; g.textAlign = 'left';
      let n = 0;
      const vis = [];
      for (let i = 0; i < N; i++) { const x = sx(P.x[i]), y = sy(P.y[i]); if (x > 0 && y > 0 && x < W && y < H) vis.push(i); }
      if (scores) vis.sort((a, b) => scores[b] - scores[a]);
      for (const i of vis) {
        if (n > 60) break;
        const x = sx(P.x[i]) + 6, y = sy(P.y[i]);
        const t = P.t[i].length > 70 ? P.t[i].slice(0, 68) + '…' : P.t[i];
        const w = g.measureText(t).width;
        if (!fits(x, y - 7, w, 14)) continue;
        g.lineWidth = 3; g.strokeStyle = dark() ? 'rgba(12,18,17,.9)' : 'rgba(255,255,255,.92)'; g.strokeText(t, x, y);
        g.fillStyle = dark() ? '#dbe5e2' : '#28343a'; g.fillText(t, x, y); n++;
      }
    }
  }
  function nearest(px, py, rad = 7) {
    const x = wx(px), y = wy(py), R = rad / view.k;
    const gx0 = Math.max(0, Math.floor((x - R - minx) / gw)), gx1 = Math.min(G - 1, Math.floor((x + R - minx) / gw));
    const gy0 = Math.max(0, Math.floor((y - R - miny) / gh)), gy1 = Math.min(G - 1, Math.floor((y + R - miny) / gh));
    let best = -1, bd = R * R;
    for (let gy = gy0; gy <= gy1; gy++) for (let gx = gx0; gx <= gx1; gx++) for (const i of grid[gy * G + gx]) {
      if (hiField !== null && P.f[i] !== hiField) continue;
      const d = (P.x[i] - x) ** 2 + (P.y[i] - y) ** 2; if (d < bd) { bd = d; best = i; }
    }
    return best;
  }
  function zoomTo(x0, y0, x1, y1) { view.cx = (x0 + x1) / 2; view.cy = (y0 + y1) / 2; view.k = Math.min(baseK * 60, 0.85 * Math.min(W / Math.max(1e-6, x1 - x0), H / Math.max(1e-6, y1 - y0))); draw(); }
  function zoomToSet(idx) {
    if (!idx.length) return;
    const xs = idx.map((i) => P.x[i]).sort((a, b) => a - b), ys = idx.map((i) => P.y[i]).sort((a, b) => a - b);
    const q = (a, p) => a[Math.floor(p * (a.length - 1))];
    zoomTo(q(xs, 0.05), q(ys, 0.05), q(xs, 0.95), q(ys, 0.95));
  }
  async function openPaper(i) {
    selected = i; draw();
    pop.classList.remove('hidden'); pop.innerHTML = '<div class="spinner"></div>';
    const d = await api('/paper/' + encodeURIComponent(P.id[i]));
    pop.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center"><span class="small muted">${esc(P.id[i])}</span><button class="iconbtn" id="pclose">✕</button></div>
      <div class="mappaper">${paperCard(d.paper, { noBottom: true, clamp: true })}</div>
      <div class="small muted" style="margin:8px 0 4px">Nearest neighbours</div>
      ${d.similar.slice(0, 5).map((s) => `<div class="small" style="padding:4px 0;cursor:pointer" data-goto="${esc(s.id)}">• ${esc(s.title)} <span class="faint">(${s.score ?? '—'})</span></div>`).join('')}`;
    pop.querySelector('#pclose').onclick = () => { pop.classList.add('hidden'); selected = -1; draw(); };
    pop.querySelectorAll('[data-goto]').forEach((el) => (el.onclick = () => { const j = idIndex.get(el.dataset.goto); if (j !== undefined) { centerOn(j); openPaper(j); } }));
  }
  function centerOn(i) { view.cx = P.x[i]; view.cy = P.y[i]; view.k = Math.max(view.k, baseK * 18); draw(); }

  // hierarchy panel
  function drawHier(filter = '') {
    const f = filter.toLowerCase();
    main.querySelector('#hier').innerHTML = M.hierarchy.filter((h) => h.n >= 5).map((h) => {
      const fi = M.fields.indexOf(h.field);
      const subs = h.subfields.filter((s) => !f || s.name.toLowerCase().includes(f) || h.field.toLowerCase().includes(f) || s.children.some((c) => c.name.toLowerCase().includes(f)));
      if (f && !subs.length && !h.field.toLowerCase().includes(f)) return '';
      const open = hiField === fi || (f && subs.length);
      return `<div class="f ${hiField !== null && hiField !== fi ? 'dim' : ''}" data-f="${fi}" style="border-color:${fieldCss(fi)};color:${fieldCss(fi)}"><span>${esc(h.field)}</span><span class="faint small">${h.n} ›</span></div>
        ${open ? subs.slice(0, 40).map((s) => `<div class="s" data-sub="${esc(s.name)}" data-fi="${fi}"><span>${esc(s.name)}</span><span>${s.n}</span></div>${hiSub !== null && M.subfields[hiSub] === s.name ? s.children.slice(0, 25).map((c) => `<div class="ss" data-ss="${esc(c.name)}" data-fi="${fi}"><span>${esc(c.name)}</span><span>${c.n}</span></div>`).join('') : ''}`).join('') : ''}`;
    }).join('');
  }
  main.querySelector('#hier').addEventListener('click', (e) => {
    const fEl = e.target.closest('[data-f]'), sEl = e.target.closest('[data-sub]'), ssEl = e.target.closest('[data-ss]');
    if (ssEl) {
      const l = M.labels.find((x) => x.level === 2 && x.text === ssEl.dataset.ss);
      if (l) { view.cx = l.x; view.cy = l.y; view.k = baseK * 9; draw(); }
      return;
    }
    if (sEl) {
      const si = M.subfields.indexOf(sEl.dataset.sub);
      hiField = +sEl.dataset.fi; hiSub = hiSub === si ? null : si;
      const idx = []; for (let i = 0; i < N; i++) if (P.s[i] === si && P.f[i] === hiField) idx.push(i);
      if (hiSub !== null) zoomToSet(idx); else draw();
    } else if (fEl) {
      const fi = +fEl.dataset.f; hiSub = null;
      if (hiField === fi) { hiField = null; resetView(); } else { hiField = fi; const idx = []; for (let i = 0; i < N; i++) if (P.f[i] === fi) idx.push(i); zoomToSet(idx); }
    }
    drawHier(main.querySelector('#hq').value);
  });
  main.querySelector('#hq').oninput = (e) => drawHier(e.target.value);
  main.querySelector('#mq').oninput = (e) => {
    const q = e.target.value.trim().toLowerCase(); const out = main.querySelector('#mres');
    if (q.length < 3) { out.innerHTML = ''; return; }
    const hits = []; for (let i = 0; i < N && hits.length < 12; i++) if (P.t[i].toLowerCase().includes(q)) hits.push(i);
    out.innerHTML = hits.map((i) => `<div class="small" style="padding:5px 4px;cursor:pointer;border-bottom:1px solid var(--line)" data-hit="${i}">${esc(P.t[i])}</div>`).join('') || '<div class="small muted">no match</div>';
    out.querySelectorAll('[data-hit]').forEach((el) => (el.onclick = () => { const i = +el.dataset.hit; centerOn(i); openPaper(i); }));
  };
  main.querySelector('#tv').onchange = (e) => { showVotes = e.target.checked; draw(); };
  main.querySelector('#tr').onchange = (e) => { colorRel = e.target.checked; draw(); };
  function resetView() { view.cx = (minx + maxx) / 2; view.cy = (miny + maxy) / 2; view.k = baseK; draw(); }
  main.querySelector('#zh').onclick = () => { hiField = null; hiSub = null; drawHier(); resetView(); };
  const zoomAt = (f, px = W / 2, py = H / 2) => { const x = wx(px), y = wy(py); view.k = Math.max(baseK * 0.5, Math.min(baseK * 80, view.k * f)); view.cx = x - (px - W / 2) / view.k; view.cy = y - (py - H / 2) / view.k; draw(); };
  main.querySelector('#zi').onclick = () => zoomAt(1.6);
  main.querySelector('#zo').onclick = () => zoomAt(1 / 1.6);
  cv.addEventListener('wheel', (e) => { e.preventDefault(); const r = cv.getBoundingClientRect(); zoomAt(Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top); }, { passive: false });
  let drag = null, moved = false;
  cv.addEventListener('mousedown', (e) => { drag = { x: e.clientX, y: e.clientY, cx: view.cx, cy: view.cy }; moved = false; cv.classList.add('drag'); });
  const mm = (e) => {
    const r = cv.getBoundingClientRect();
    if (drag) { const dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (Math.abs(dx) + Math.abs(dy) > 3) moved = true; view.cx = drag.cx - dx / view.k; view.cy = drag.cy - dy / view.k; draw(); return; }
    if (e.target !== cv) return;
    const i = nearest(e.clientX - r.left, e.clientY - r.top);
    if (i >= 0) { tip.classList.remove('hidden'); tip.style.left = Math.min(W - 370, e.clientX - r.left + 14) + 'px'; tip.style.top = e.clientY - r.top + 14 + 'px'; tip.innerHTML = `<b>${esc(P.t[i])}</b><div class="faint">${esc(M.fields[P.f[i]])}${P.s[i] >= 0 ? ' › ' + esc(M.subfields[P.s[i]]) : ''} · ${esc(P.y0[i])}${scores ? ' · relevance ' + scores[i] : ''}</div>`; cv.style.cursor = 'pointer'; }
    else { tip.classList.add('hidden'); cv.style.cursor = ''; }
  };
  const mu = (e) => {
    if (drag && !moved && e.target === cv) { const r = cv.getBoundingClientRect(); const i = nearest(e.clientX - r.left, e.clientY - r.top); if (i >= 0) openPaper(i); }
    drag = null; cv.classList.remove('drag');
  };
  window.addEventListener('mousemove', mm); window.addEventListener('mouseup', mu);
  const ro = new ResizeObserver(resize); ro.observe(wrap);
  const onTheme = () => { drawHier(main.querySelector('#hq').value); draw(); };
  window.addEventListener('themechange', onTheme);
  drawHier(); resize();
  if (focus && idIndex.has(focus)) { const i = idIndex.get(focus); setTimeout(() => { centerOn(i); openPaper(i); }, 50); }
  return () => { clearTimeout(snapTimer); snapshot(); window.removeEventListener('themechange', onTheme); window.removeEventListener('mousemove', mm); window.removeEventListener('mouseup', mu); ro.disconnect(); };
}

// Trending reels.
//  * Desktop: video | (summary over QA), both dividers draggable (sizes remembered per browser).
//  * Phones: full-screen vertical feed like YouTube Shorts (scroll-snap, swipe up/down), with a bottom
//    sheet for the summary and the QA.
// Questions can refer to a moment of the reel (seconds), sent to the QA backend with the narration around it.
// Reel videos and QA answers come from pluggable backends (scholar_rec/reels.py, scholar_rec/qa.py).

const svg = (p, s = 18) => `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${p}</svg>`;
const R = {
  bot: svg('<path d="M12 8V4H8"/><rect width="16" height="12" x="4" y="8" rx="2"/><path d="M2 14h2M20 14h2M15 13v2M9 13v2"/>', 16),
  send: svg('<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>', 16),
  film: svg('<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M7 3v18M3 7.5h4M3 12h18M3 16.5h4M17 3v18M17 7.5h4M17 16.5h4"/>', 14),
  doc: svg('<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>', 14),
  chat: svg('<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>'),
  clock: svg('<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>', 14),
  info: svg('<circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/>'),
  upArrow: svg('<path d="m18 15-6-6-6 6"/>'), downArrow: svg('<path d="m6 9 6 6 6-6"/>'),
  menu: svg('<path d="M4 6h16M4 12h16M4 18h16"/>', 20),
  vol: svg('<path d="M11 5 6 9H2v6h4l5 4V5Z"/><path d="M15.5 8.5a5 5 0 0 1 0 7M19 5a10 10 0 0 1 0 14"/>', 18),
  mute: svg('<path d="M11 5 6 9H2v6h4l5 4V5Z"/><path d="m22 9-6 6M16 9l6 6"/>', 18),
  map: svg('<path d="M14.1 6.2 9.9 4.1a2 2 0 0 0-1.8 0L3.6 6.3A1 1 0 0 0 3 7.2v12.2a1 1 0 0 0 1.4.9l3.7-1.8a2 2 0 0 1 1.8 0l4.2 2.1a2 2 0 0 0 1.8 0l4.5-2.2a1 1 0 0 0 .6-.9V4.6a1 1 0 0 0-1.4-.9l-3.7 1.8a2 2 0 0 1-1.8 0Z"/><path d="M15 5.8v15M9 3.2v15"/>', 14),
  spark: svg('<path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/>', 13),
};
const SUGGEST = ['What is the main contribution?', 'How does the method work, step by step?', 'What are the limitations?', 'Explain this part of the reel in simpler terms'];
const REASON = { reel: 'Reel', trending: 'Trending', 'for you': 'For you', digest: 'Daily Digest', weekly: 'Weekly Digest', selected: 'Selected' };
const LAYOUT_KEY = 'ss-reels-layout';
const fmtT = (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`;
export const isPhone = () => matchMedia('(max-width: 760px)').matches || (matchMedia('(pointer: coarse)').matches && innerWidth < 1000);

// --- QA answers: light Markdown + LaTeX (KaTeX, vendored in /static/vendor/katex, loaded on first use) ---
let katexLoad = null;
function loadKatex() {
  if (!katexLoad) katexLoad = new Promise((ok) => {
    const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = '/static/vendor/katex/katex.min.css'; document.head.appendChild(l);
    const s = document.createElement('script'); s.src = '/static/vendor/katex/katex.min.js'; s.onload = () => ok(true); s.onerror = () => ok(false); document.head.appendChild(s);
  });
  return katexLoad;
}
const escH = (t) => String(t).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
function tex(src, display) {
  src = src.trim();
  if (!src) return '';
  if (window.katex) { try { return window.katex.renderToString(src, { displayMode: display, throwOnError: false, strict: 'ignore', output: 'html' }); } catch (e) { /* fall through */ } }
  return `<code class="qa-tex">${escH(src)}</code>`;
}
export function richAnswer(text) {
  const math = [];
  const keep = (src, display) => { math.push(tex(src, display)); return `\u0000${math.length - 1}\u0000`; };
  let t = String(text ?? '').replace(/\r/g, '')
    .replace(/\$\$([\s\S]+?)\$\$/g, (m, x) => keep(x, true))
    .replace(/\\\[([\s\S]+?)\\\]/g, (m, x) => keep(x, true))
    .replace(/\\\(([\s\S]+?)\\\)/g, (m, x) => keep(x, false))
    .replace(/\$([^$\n]{1,160}?)\$/g, (m, x) => (/^\s*\d[\d,.]*\s*$/.test(x) ? m : keep(x, false)));
  // a model sometimes leaves a lone "$" behind ("$ v_t $ $ is noise"); money like "$5" is kept
  t = t.replace(/\$(?!\d)/g, '').replace(/[ \t]{2,}/g, ' ');
  const inline = (s) => escH(s)
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`\n]+)`/g, '<code>$1</code>')
    .replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,;:!?]|$)/g, '$1<em>$2</em>');
  const out = []; let list = null, para = [];
  const flush = () => { if (para.length) out.push(`<p>${para.join('<br>')}</p>`); para = []; if (list) out.push(`<${list.tag}>${list.items.map((i) => `<li>${i}</li>`).join('')}</${list.tag}>`); list = null; };
  for (const raw of t.split('\n')) {
    const line = raw.trim();
    const b = line.match(/^(?:[-*•]|(\d+)[.)])\s+(.*)$/), hd = line.match(/^#{1,4}\s+(.*)$/);
    if (!line) flush();
    else if (hd) { flush(); out.push(`<p><strong>${inline(hd[1])}</strong></p>`); }
    else if (b) { const tag = b[1] ? 'ol' : 'ul'; if (para.length || (list && list.tag !== tag)) flush(); list = list || { tag, items: [] }; list.items.push(inline(b[2])); }
    else if (list) list.items[list.items.length - 1] += ' ' + inline(line);
    else para.push(inline(line));
  }
  flush();
  return out.join('').replace(/\u0000(\d+)\u0000/g, (m, i) => math[+i]);
}

export function mountReels(main, feed, h) {
  const { api, esc, toast, I, detex, highlight, scoreBadge, scoreCls, sourceLine, authorsHtml } = h;
  const items = feed.items;
  const st = { idx: Math.min(feed.start || 0, Math.max(0, items.length - 1)), reel: 0, readTimer: null };
  const qaCache = new Map();
  const cur = () => items[st.idx];
  const reelOf = (p, k = st.reel) => p.reels[k] || null;
  const path = (p) => [p.field, p.subfield, p.sub_subfield].filter(Boolean);
  const scoreTag = (p) => `<span class="reel-score ${scoreCls(p.score)}" title="Relevance from your personal model (-100 … 100)"><b>${p.score ?? '—'}</b>Relevance</span>`;
  const markRead = (id) => { clearTimeout(st.readTimer); st.readTimer = setTimeout(() => { if (cur().id === id) api('/read', { method: 'POST', body: { paper_id: id } }).catch(() => {}); }, 4000); };

  // ---------------------------------------------------------------- shared pieces
  function infoHtml(p) {
    const ps = path(p), r = reelOf(p);
    const kws = [...(p.method ? [p.method] : []), ...(p.keywords || [])].filter((v, i, a) => a.indexOf(v) === i);
    const others = p.reels.map((x, i) => [x, i]).filter(([, i]) => i !== st.reel);
    const nb = Object.keys(p.notable_authors || {});
    return `<span class="eyebrow">Summary</span>
      <div class="ri-meta">${scoreBadge(p.score)}<span class="small muted">${sourceLine(p)}${p.citations ? ` · <b>${p.citations.toLocaleString()}</b> citations` : ''}</span></div>
      <h2><a href="#/paper/${encodeURIComponent(p.id)}">${esc(detex(p.title))}</a></h2>
      <div class="authors">${authorsHtml(p, 10)}</div>
      ${nb.length ? `<div class="small" style="margin-top:4px"><span class="notable">Highly cited</span> <span class="muted">≥10k citations: ${nb.map(esc).join(', ')}</span></div>` : ''}
      <div class="ri-sec"><h4>Field</h4>${ps.length ? `<div class="crumbs">${ps.map((x, i) => `<span class="chip ${i === ps.length - 1 ? 'on' : ''}">${esc(x)}</span>`).join('<span class="sep">›</span>')}</div>` : '<span class="small muted">not labelled yet</span>'}</div>
      ${kws.length ? `<div class="ri-sec"><h4>Keywords</h4><div class="crumbs">${kws.map((k) => `<span class="chip">${esc(k)}</span>`).join('')}</div></div>` : ''}
      <div class="ri-sec"><h4>Abstract${p.key_sentence ? ' <span class="ri-hint">· highlighted: key sentence</span>' : ''}</h4><p class="abstract">${highlight(p.abstract, p.key_sentence)}</p></div>
      <div class="ri-links"><a class="btn sm" href="#/paper/${encodeURIComponent(p.id)}">Paper page</a>
        ${p.url ? `<a class="btn sm" href="${esc(p.url)}" target="_blank" rel="noopener">${p.source === 'arxiv' ? 'arXiv' : 'Source'} ${I.ext}</a>` : ''}
        ${p.pdf_url ? `<a class="btn sm" href="${esc(p.pdf_url)}" target="_blank" rel="noopener">PDF ${I.ext}</a>` : ''}
        ${p.on_map ? `<a class="btn sm" href="#/maps?focus=${encodeURIComponent(p.id)}">${R.map} On the map</a>` : ''}</div>
      ${others.length ? `<div class="ri-sec"><h4>Other reels of this paper</h4>${others.map(([x, i]) => `<button class="related-reel" data-ver="${i}">${R.film}<span>${esc(x.title || 'Reel')}</span><small>${esc(x.style || '')}</small></button>`).join('')}</div>` : ''}
      ${r ? '' : '<p class="small muted" style="margin-top:18px">No reel for this paper yet — its key sentence is shown instead.</p>'}`;
  }

  const qaError = (m) => m.error || m.meta?.error || null;
  // QA panel. getVideo() returns the <video> of the current reel (or null).
  async function mountQA(box, p, getVideo, onSeek) {
    const r = reelOf(p), pid = p.id;
    const moment = { on: !!r, t: null };
    box.innerHTML = `<div class="qa-head"><h3>${R.bot} Ask about this paper</h3>
        <span class="qa-status ${feed.qa_connected ? 'on' : ''}">${feed.qa_connected ? 'Model connected' : 'Model not connected'}</span>
        <button class="linkbtn qa-clear" type="button" data-clear hidden title="Delete all questions and answers on this paper">Clear chat</button></div>
      <div class="qa-context"><span class="chip">${R.doc} Paper</span>${r ? `<span class="chip">${R.film} Reel${r.has_transcript ? ' + narration' : ''}</span>` : ''}</div>
      <div class="qa-thread"><div class="small muted"><span class="spinner" style="width:14px;height:14px"></span></div></div>
      <div class="qa-suggest">${SUGGEST.filter((s, i) => r || i < 3).map((s) => `<button class="chip" data-q="${esc(s)}">${R.spark} ${esc(s)}</button>`).join('')}</div>
      ${r ? `<div class="qa-moment"><button class="moment-chip" type="button" aria-pressed="true">${R.clock} <span>Ask about the reel at <b>0:00</b></span></button>
        <button class="linkbtn" type="button" data-now>use current time</button></div>` : ''}
      <form class="qa-form"><textarea name="q" rows="2" placeholder="${r ? 'Ask about this moment of the reel, or anything about the paper…' : 'Ask anything about this paper…'}"></textarea>
        <button class="btn primary" title="Send">${R.send}</button></form>`;
    const thread = box.querySelector('.qa-thread'), form = box.querySelector('form'), ta = form.q;
    const clearBtn = box.querySelector('[data-clear]');
    const chip = box.querySelector('.moment-chip');
    const drawMoment = () => {
      if (!chip) return;
      const v = getVideo(), t = moment.t ?? (v ? v.currentTime : 0);
      chip.setAttribute('aria-pressed', String(moment.on));
      chip.querySelector('span').innerHTML = moment.on ? `Ask about the reel at <b>${fmtT(t)}</b>` : 'Question not tied to a moment';
    };
    const freeze = () => { const v = getVideo(); if (v && moment.on) { if (!v.paused) v.pause(); moment.t = v.currentTime; drawMoment(); } };
    const v0 = getVideo();
    const onTime = () => { if (moment.t == null) drawMoment(); };
    if (v0) v0.addEventListener('timeupdate', onTime);
    if (chip) {
      chip.onclick = () => { moment.on = !moment.on; drawMoment(); };
      box.querySelector('[data-now]').onclick = () => { moment.t = null; moment.on = true; freeze(); };
    }
    drawMoment();
    let shown = [];
    loadKatex().then((ok) => { if (ok && shown.some((m) => m.answer)) render(shown); });  // re-draw once KaTeX is there
    const render = (msgs) => {
      shown = msgs;
      clearBtn.hidden = !msgs.some((m) => m.id);
      thread.innerHTML = msgs.length ? msgs.map((m) => `<div class="qa-q">${m.id ? `<button class="qa-del" type="button" data-del="${m.id}" title="Delete this question and its answer" aria-label="Delete">×</button>` : ''}${m.t_sec != null ? `<button class="tbadge" data-seek="${m.t_sec}">${R.clock} ${fmtT(m.t_sec)}</button>` : ''}<p>${esc(m.question)}</p></div>
        <div class="qa-a ${m.answer ? '' : 'pending'}${!m.answer && qaError(m) ? ' failed' : ''}"><b>${R.bot} ScholarShorts AI</b>${m.answer ? `<div class="qa-rich">${richAnswer(m.answer)}</div>` : ''}<p>${m.answer ? '' : m.pendingReply ? 'Reading the paper… the first question on a paper can take a minute.' : qaError(m) ? `Could not answer: ${esc(qaError(m))} The question is saved and will be retried.` : 'Saved — this question will be answered once the QA model is connected.'}</p>${m.answer && m.meta?.model ? `<small class="muted">${esc(m.meta.model)}${m.meta.seconds ? ` · ${Math.round(m.meta.seconds)} s` : ''}${m.meta.unverified_removed ? ' · unverifiable claims removed' : ''}</small>` : ''}</div>`).join('')
        : `<div class="qa-empty">${R.bot}<p>${r ? 'Pause the reel at any moment and ask about it — or ask anything about the paper.' : 'Ask a question about the method, results or limitations.'}</p></div>`;
      thread.scrollTop = thread.scrollHeight;
      thread.querySelectorAll('[data-seek]').forEach((b) => (b.onclick = () => onSeek(+b.dataset.seek)));
      thread.querySelectorAll('[data-del]').forEach((b) => (b.onclick = () => remove(+b.dataset.del)));
    };
    // chat history: delete one question (with its answer) or everything on this paper; questions still being answered stay
    const remove = async (id) => {
      const msgs = qaCache.get(pid);
      try { await api(`/qa?paper_id=${encodeURIComponent(pid)}&id=${id}`, { method: 'DELETE' }); }
      catch (e) { toast('Could not delete the message.'); return; }
      const i = msgs.findIndex((m) => m.id === id); if (i >= 0) msgs.splice(i, 1);
      if (box.isConnected) render(msgs);
    };
    clearBtn.onclick = async () => {
      const msgs = qaCache.get(pid) || [];
      if (!msgs.some((m) => m.id) || !confirm('Delete all your questions and answers on this paper?')) return;
      try { await api(`/qa?paper_id=${encodeURIComponent(pid)}`, { method: 'DELETE' }); }
      catch (e) { toast('Could not clear the chat.'); return; }
      const waiting = msgs.filter((m) => !m.id && m.pendingReply);  // in flight: its answer will still arrive
      msgs.length = 0; msgs.push(...waiting);
      if (box.isConnected) render(msgs);
    };
    if (!qaCache.has(pid)) qaCache.set(pid, (await api('/qa?paper_id=' + encodeURIComponent(pid))).messages);
    if (!box.isConnected) return;
    render(qaCache.get(pid));
    const send = async (text) => {
      const q = text.trim(); if (!q) return;
      const v = getVideo();
      const t = r && moment.on ? (moment.t ?? (v ? v.currentTime : null)) : null;
      ta.value = ''; moment.t = null; drawMoment();
      const msgs = qaCache.get(pid);
      const mine = { question: q, answer: null, t_sec: t, pendingReply: feed.qa_connected };
      msgs.push(mine); render(msgs);
      let res;
      try { res = await api('/qa', { method: 'POST', body: { paper_id: pid, reel_id: r?.id || null, question: q, t } }); }
      catch (e) { res = { question: q, answer: null, t_sec: t, error: 'the server did not respond.' }; }
      const i = msgs.indexOf(mine); if (i >= 0) msgs[i] = res; else msgs.push(res);
      if (box.isConnected) render(msgs);
    };
    ta.addEventListener('focus', freeze);
    form.onsubmit = (e) => { e.preventDefault(); send(ta.value); };
    ta.onkeydown = (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(ta.value); } };
    box.querySelectorAll('[data-q]').forEach((b) => (b.onclick = () => { freeze(); send(b.dataset.q); }));
    return { focus: () => { freeze(); ta.focus(); }, cleanup: () => v0 && v0.removeEventListener('timeupdate', onTime) };
  }

  async function rate(p, want) {
    const r = p.rating === want ? 0 : want;
    await api('/rate', { method: 'POST', body: { paper_id: p.id, rating: r, origin: 'trending' } });
    p.rating = r;
    toast(r === 0 ? 'Rating removed' : r > 0 ? 'Liked · your model was retrained' : 'Disliked · your model was retrained');
  }
  async function save(p) { const r = await api('/bookmarks', { method: 'POST', body: { paper_id: p.id } }); p.bookmarked = r.bookmarked; }
  async function requestReel(p, btn) {
    btn.disabled = true;
    const res = await api('/reels/request', { method: 'POST', body: { paper_id: p.id } });
    p.reel_request = { status: res.status, error: res.error }; btn.textContent = reqLabel(p.reel_request);
    toast(res.message || (res.status === 'pending' ? 'Reel generation queued' : 'Request saved'));
  }
  // Generation states (scholar_rec/reels.py): requested, pending, running, review, done, failed.
  const reqLabel = (req) => !req ? (feed.can_generate ? 'Generate a reel' : 'Request a reel')
    : ({ requested: 'Reel requested', pending: 'Queued for generation', running: `Generating…${req.progress ? ` ${Math.round(req.progress * 100)}%` : ''}`,
         review: 'Generated · awaiting review', failed: 'Generation failed', done: 'Reel ready — reload', exists: 'Reel ready — reload' })[req.status] || 'Reel requested';
  const coverHtml = (p) => {
    const req = p.reel_request;
    const retry = req && req.status === 'failed' && feed.can_generate;
    return `<div class="reel-cover"><div class="reel-cover-in">
      <span class="eyebrow">${esc(path(p).join(' › ') || p.primary_category || 'Paper')}</span>
      <h2>${esc(detex(p.title))}</h2>
      ${p.key_sentence ? `<blockquote>“${esc(detex(p.key_sentence))}”</blockquote>` : ''}
      <div class="reel-cover-foot"><span class="pill">${R.film} No reel yet</span>
      <button class="btn sm" data-reqreel ${req && !retry ? 'disabled' : ''} ${req?.error ? `title="${esc(req.error)}"` : ''}>${retry ? 'Generation failed · retry' : reqLabel(req)}</button></div></div></div>`;
  };

  const playlistHtml = () => items.map((p, i) => `<button class="pl-item ${i === st.idx ? 'on' : ''}" data-jump="${i}" title="${esc(detex(p.title))}">
      <span class="mini ${scoreCls(p.score)}">${p.score ?? '—'}</span><span class="pl-t">${esc(detex(p.title))}</span>${p.reels.length ? `<span class="pl-film" title="has a reel">${R.film}</span>` : ''}</button>`).join('');
  const toggleHtml = (cur) => `<div class="viewtoggle sm"><a href="${h.listHref}" class="${cur === 'list' ? 'on' : ''}">${I.listIc} List</a><a class="${cur === 'reels' ? 'on' : ''}" aria-current="page">${I.play} Reels</a></div>`;

  if (!items.length) {
    main.innerHTML = '<div class="empty">No reels or trending papers yet — rate a few papers or come back after the next daily update.</div>';
    return () => {};
  }
  return isPhone() ? mountPhone() : mountDesktop();

  // ---------------------------------------------------------------- desktop
  function mountDesktop() {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || '{}'); } catch { /* storage unavailable */ }
    main.innerHTML = `<div class="reels" id="reels">
      <aside class="reel-list" aria-label="Papers"><div class="pl-head"><b>${esc(h.title || 'Trending')}</b><small>${items.length} papers</small></div>
        <div class="pl-items" id="plitems">${playlistHtml()}</div></aside>
      <div class="gutter gl" role="separator" aria-orientation="vertical" aria-label="Resize paper list" tabindex="0" title="Drag to resize · double-click to reset"></div>
      <section class="reel-col" id="reelcol"><div class="reel-stage"><div class="reel-shell" id="shell" tabindex="0" aria-label="Reel — ↑/↓ to move"></div></div>
        <div class="reel-controls" id="ctrls"></div></section>
      <div class="gutter gx" role="separator" aria-orientation="vertical" aria-label="Resize video" tabindex="0" title="Drag to resize · double-click to reset"></div>
      <section class="reel-side" id="side">
        <aside class="reel-info" id="rinfo" aria-label="Summary"></aside>
        <div class="gutter gy" role="separator" aria-orientation="horizontal" aria-label="Resize summary and QA" tabindex="0" title="Drag to resize · double-click to reset"></div>
        <aside class="reel-qa" id="rqa" aria-label="Ask about this paper"></aside></section></div>`;
    const root = main.querySelector('#reels'), shell = main.querySelector('#shell'), ctrls = main.querySelector('#ctrls');
    const info = main.querySelector('#rinfo'), qa = main.querySelector('#rqa'), side = main.querySelector('#side');
    // draggable dividers: paper list | video | (summary / QA); sizes remembered per browser
    const reelcol = main.querySelector('#reelcol');
    const AX = {
      l: { el: root, prop: '--list-w', key: 'l', vertical: true, origin: () => root.getBoundingClientRect().left,
        lim: () => [140, Math.min(460, root.getBoundingClientRect().width - 700)] },
      x: { el: root, prop: '--reel-w', key: 'w', vertical: true, origin: () => reelcol.getBoundingClientRect().left,
        lim: () => [280, root.getBoundingClientRect().right - reelcol.getBoundingClientRect().left - 360] },
      y: { el: side, prop: '--info-h', key: 'h', vertical: false, origin: () => side.getBoundingClientRect().top,
        lim: () => [110, side.getBoundingClientRect().height - 180] },
    };
    for (const a of Object.values(AX)) if (saved[a.key]) a.el.style.setProperty(a.prop, saved[a.key] + 'px');
    let qaCtl = null;
    const video = () => shell.querySelector('video');
    const seek = (t) => { const v = video(); if (v) { v.currentTime = t; v.play().catch(() => {}); } };
    const persist = () => { try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(saved)); } catch { /* ignore */ } };
    const drag = (g, a) => {
      const apply = (px) => { const [lo, hi] = a.lim(); saved[a.key] = Math.round(Math.max(lo, Math.min(hi, px))); a.el.style.setProperty(a.prop, saved[a.key] + 'px'); };
      const cls = a.vertical ? 'resizing-x' : 'resizing-y';
      g.addEventListener('pointerdown', (e) => {
        e.preventDefault(); g.setPointerCapture(e.pointerId); g.classList.add('active'); document.body.classList.add(cls);
        const o = a.origin();
        const move = (ev) => apply((a.vertical ? ev.clientX : ev.clientY) - o);
        const up = () => { g.removeEventListener('pointermove', move); g.removeEventListener('pointerup', up); g.classList.remove('active'); document.body.classList.remove(cls); persist(); };
        g.addEventListener('pointermove', move); g.addEventListener('pointerup', up);
      });
      g.addEventListener('dblclick', () => { delete saved[a.key]; a.el.style.removeProperty(a.prop); persist(); });
      g.addEventListener('keydown', (e) => {
        const d = { ArrowLeft: -24, ArrowRight: 24, ArrowUp: -24, ArrowDown: 24 }[e.key]; if (!d) return;
        e.preventDefault(); e.stopPropagation();
        const prev = g.previousElementSibling.getBoundingClientRect();
        apply((saved[a.key] || (a.vertical ? prev.width : prev.height)) + d); persist();
      });
    };
    drag(main.querySelector('.gl'), AX.l); drag(main.querySelector('.gx'), AX.x); drag(main.querySelector('.gy'), AX.y);

    function drawShell() {
      const p = cur(), r = reelOf(p);
      const caption = `<div class="reel-caption"><span class="reel-reason">${esc(REASON[p.reason] || p.reason)}</span>
          <h3>${esc(detex(r?.title || p.title))}</h3>
          <span>${r ? `${esc(r.style || 'Reel')}${r.duration ? ` · ${Math.round(r.duration)}s` : ''}` : esc(path(p).slice(-1)[0] || p.primary_category || '')}</span></div>`;
      const versions = p.reels.length > 1 ? `<div class="reel-versions">${p.reels.map((x, i) => `<button class="${i === st.reel ? 'on' : ''}" data-ver="${i}" title="${esc(x.style || x.title || '')}">${i + 1}</button>`).join('')}</div>` : '';
      shell.innerHTML = (r ? `<video src="${esc(r.video_url)}" ${r.thumbnail_url ? `poster="${esc(r.thumbnail_url)}"` : ''} autoplay muted loop playsinline controls preload="metadata"></video>` : coverHtml(p))
        + `<div class="reel-topleft">${scoreTag(p)}</div>${versions}${caption}`;
      const b = shell.querySelector('[data-reqreel]'); if (b) b.onclick = () => requestReel(p, b);
    }
    function drawCtrls() {
      const p = cur();
      ctrls.innerHTML = `<button class="${p.rating > 0 ? 'on like' : ''}" data-c="like" title="Relevant — trains your model">${I.up}<small>Like</small></button>
        <button class="${p.rating < 0 ? 'on dislike' : ''}" data-c="dislike" title="Not relevant — trains your model">${I.down}<small>Dislike</small></button>
        <button class="${p.bookmarked ? 'on' : ''}" data-c="save" title="Bookmark">${p.bookmarked ? I.bmOn : I.bm}<small>Save</small></button>
        <button data-c="ask" title="Pause and ask about this moment">${R.chat}<small>Ask AI</small></button>
        <div class="reel-pager"><button data-c="prev" ${st.idx === 0 ? 'disabled' : ''} title="Previous (↑)">${R.upArrow}</button>
          <small>${st.idx + 1} / ${items.length}</small>
          <button data-c="next" ${st.idx >= items.length - 1 ? 'disabled' : ''} title="Next (↓)">${R.downArrow}</button></div>`;
    }
    async function drawSide() {
      info.scrollTop = 0; info.innerHTML = infoHtml(cur());
      qaCtl?.cleanup?.();
      qaCtl = await mountQA(qa, cur(), video, seek);
    }
    const plist = main.querySelector('#plitems');
    const drawList = () => {
      plist.querySelectorAll('.pl-item').forEach((b) => b.classList.toggle('on', +b.dataset.jump === st.idx));
      plist.querySelector('.pl-item.on')?.scrollIntoView({ block: 'nearest' });
    };
    plist.addEventListener('click', (e) => { const b = e.target.closest('[data-jump]'); if (b) show(+b.dataset.jump); });
    const redraw = () => { drawShell(); drawCtrls(); drawSide(); drawList(); };
    main.addEventListener('click', (e) => { const v = e.target.closest('[data-ver]'); if (v) { st.reel = +v.dataset.ver; redraw(); } });
    // Shorts-like transition: the current reel slides out, the next one slides in from the other side.
    const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
    let animating = false;
    async function show(i, animate = true) {
      const next = Math.max(0, Math.min(items.length - 1, i));
      if (animating || (next === st.idx && shell.childElementCount)) return;
      const dir = next > st.idx ? 1 : -1;
      video()?.pause();
      if (animate && !reduceMotion && shell.childElementCount) {
        animating = true;
        await shell.animate([{ transform: 'translateY(0)', opacity: 1 }, { transform: `translateY(${-dir * 38}%)`, opacity: 0 }],
          { duration: 200, easing: 'cubic-bezier(.4,0,1,1)' }).finished.catch(() => {});
        st.idx = next; st.reel = 0; redraw();
        await shell.animate([{ transform: `translateY(${dir * 38}%)`, opacity: 0 }, { transform: 'translateY(0)', opacity: 1 }],
          { duration: 260, easing: 'cubic-bezier(0,0,.2,1)' }).finished.catch(() => {});
        animating = false;
      } else { st.idx = next; st.reel = 0; redraw(); }
      markRead(cur().id);
    }
    ctrls.onclick = async (e) => {
      const b = e.target.closest('[data-c]'); if (!b) return;
      const p = cur(), c = b.dataset.c;
      if (c === 'prev') return show(st.idx - 1);
      if (c === 'next') return show(st.idx + 1);
      if (c === 'ask') return qaCtl?.focus();
      if (c === 'save') { await save(p); return drawCtrls(); }
      await rate(p, c === 'like' ? 1 : -1); drawCtrls();
    };
    const typing = (t) => t && (t.tagName === 'TEXTAREA' || t.tagName === 'INPUT' || t.getAttribute?.('role') === 'separator');
    const onKey = (e) => {
      if (typing(e.target)) return;
      if (e.key === 'ArrowDown') { e.preventDefault(); show(st.idx + 1); } else if (e.key === 'ArrowUp') { e.preventDefault(); show(st.idx - 1); }
    };
    // One deliberate scroll = one reel: wheel deltas are accumulated until they pass a threshold, then the
    // rest of that gesture (incl. trackpad inertia) is ignored until the wheel has been quiet for 250 ms.
    let acc = 0, lastEvt = 0, locked = false;
    const onWheel = (e) => {
      if (e.ctrlKey) return;
      e.preventDefault();
      const now = performance.now();
      const dy = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? innerHeight : 1);
      if (now - lastEvt > 250) { acc = 0; locked = false; }  // a new gesture
      lastEvt = now;
      if (locked || animating) return;
      acc += dy;
      if (Math.abs(acc) >= 98) { locked = true; show(st.idx + (acc > 0 ? 1 : -1)); acc = 0; }  // threshold: ~70 % of the first 140
    };
    document.addEventListener('keydown', onKey);
    main.querySelector('#reelcol').addEventListener('wheel', onWheel, { passive: false });
    show(st.idx, false);
    return () => { document.removeEventListener('keydown', onKey); clearTimeout(st.readTimer); video()?.pause(); qaCtl?.cleanup?.(); };
  }

  // ---------------------------------------------------------------- phone: full-screen shorts
  function mountPhone() {
    const host = h.app;
    host.innerHTML = `<div class="shorts" id="shorts">${items.map((p, i) => `<section class="short ${p.reels.length ? '' : 'no-reel'}" data-i="${i}">
        <div class="short-media"></div>
        <div class="short-top">${toggleHtml('reels')}<button class="short-menu" data-c="list" title="Paper list">${R.menu}</button><span class="grow"></span>${scoreTag(p)}</div>
        <div class="short-side">
          <button data-c="like" class="${p.rating > 0 ? 'on' : ''}">${I.up}<small>Like</small></button>
          <button data-c="dislike" class="${p.rating < 0 ? 'on bad' : ''}">${I.down}<small>Dislike</small></button>
          <button data-c="save" class="${p.bookmarked ? 'on' : ''}">${p.bookmarked ? I.bmOn : I.bm}<small>Save</small></button>
          <button data-c="info">${R.info}<small>Summary</small></button>
          <button data-c="ask">${R.chat}<small>Ask</small></button></div>
        <div class="short-bottom"><span class="reel-reason">${esc(REASON[p.reason] || p.reason)}</span>
          <div class="short-path">${esc(path(p).join(' › ') || p.primary_category || '')}</div>
          <h3>${esc(detex(p.title))}</h3>
          <div class="short-authors">${authorsHtml(p, 4)}</div></div></section>`).join('')}</div>
      <div class="sheet-backdrop" hidden></div>
      <div class="sheet" hidden role="dialog" aria-label="Paper"><div class="sheet-grab"></div>
        <div class="sheet-tabs"><button data-tab="list">List</button><button data-tab="sum" class="on">Summary</button><button data-tab="qa">Ask AI</button><span class="grow"></span><button class="sheet-close" aria-label="Close">✕</button></div>
        <div class="sheet-body"></div></div>`;
    document.body.classList.add('phone-shorts');
    const feedEl = host.querySelector('#shorts'), sheet = host.querySelector('.sheet'), backdrop = host.querySelector('.sheet-backdrop');
    const secs = [...feedEl.querySelectorAll('.short')];
    let muted = true, qaCtl = null;
    const videoAt = (i) => secs[i]?.querySelector('video');
    const load = (i) => {
      const s = secs[i]; if (!s || s.dataset.loaded) return;
      const p = items[i], r = reelOf(p, 0);
      s.querySelector('.short-media').innerHTML = r
        ? `<video src="${esc(r.video_url)}" ${r.thumbnail_url ? `poster="${esc(r.thumbnail_url)}"` : ''} muted loop playsinline preload="metadata"></video><button class="short-sound" aria-label="Sound">${R.mute}</button>`
        : coverHtml(p);
      s.dataset.loaded = '1';
      const b = s.querySelector('[data-reqreel]'); if (b) b.onclick = () => requestReel(p, b);
      const v = s.querySelector('video');
      if (v) {
        v.onclick = () => (v.paused ? v.play() : v.pause());
        s.querySelector('.short-sound').onclick = (e) => { e.stopPropagation(); muted = !muted; secs.forEach((x) => { const vv = x.querySelector('video'); if (vv) vv.muted = muted; x.querySelector('.short-sound') && (x.querySelector('.short-sound').innerHTML = muted ? R.mute : R.vol); }); };
      }
    };
    const activate = (i) => {
      st.idx = i; st.reel = 0;
      [i - 1, i, i + 1, i + 2].forEach(load);
      secs.forEach((s, k) => { const v = s.querySelector('video'); if (!v) return; if (k === i) { v.muted = muted; v.play().catch(() => {}); } else v.pause(); });
      markRead(items[i].id);
    };
    const io = new IntersectionObserver((ents) => ents.forEach((en) => { if (en.isIntersecting && en.intersectionRatio > 0.6) activate(+en.target.dataset.i); }), { root: feedEl, threshold: [0.6] });
    secs.forEach((s) => io.observe(s));
    const openSheet = async (tab) => {
      sheet.hidden = false; backdrop.hidden = false; requestAnimationFrame(() => sheet.classList.add('open'));
      sheet.querySelectorAll('[data-tab]').forEach((b) => b.classList.toggle('on', b.dataset.tab === tab));
      const body = sheet.querySelector('.sheet-body'), p = cur();
      qaCtl?.cleanup?.(); qaCtl = null;
      if (tab === 'list') {
        body.className = 'sheet-body reel-list';
        body.innerHTML = `<div class="pl-head"><b>${esc(h.title || 'Trending')}</b><small>${items.length} papers</small></div><div class="pl-items">${playlistHtml()}</div>`;
        body.querySelectorAll('[data-jump]').forEach((b) => (b.onclick = () => { closeSheet(); secs[+b.dataset.jump].scrollIntoView(); }));
        body.querySelector('.pl-item.on')?.scrollIntoView({ block: 'center' });
      } else if (tab === 'sum') { body.className = 'sheet-body reel-info'; body.innerHTML = infoHtml(p); }
      else {
        body.className = 'sheet-body reel-qa';
        const v = videoAt(st.idx); if (v && !v.paused) v.pause();
        qaCtl = await mountQA(body, p, () => videoAt(st.idx), (t) => { const vv = videoAt(st.idx); if (vv) { vv.currentTime = t; closeSheet(); vv.play().catch(() => {}); } });
      }
    };
    const closeSheet = () => { sheet.classList.remove('open'); backdrop.hidden = true; qaCtl?.cleanup?.(); setTimeout(() => { sheet.hidden = true; }, 220); };
    sheet.querySelectorAll('[data-tab]').forEach((b) => (b.onclick = () => openSheet(b.dataset.tab)));
    sheet.querySelector('.sheet-close').onclick = closeSheet; backdrop.onclick = closeSheet;
    let y0 = null;
    sheet.querySelector('.sheet-grab').addEventListener('touchstart', (e) => { y0 = e.touches[0].clientY; }, { passive: true });
    sheet.querySelector('.sheet-grab').addEventListener('touchend', (e) => { if (y0 != null && e.changedTouches[0].clientY - y0 > 60) closeSheet(); y0 = null; });
    feedEl.addEventListener('click', async (e) => {
      const b = e.target.closest('[data-c]'); if (!b) return;
      const i = +b.closest('.short').dataset.i, p = items[i], c = b.dataset.c;
      if (c === 'list') return openSheet('list');
      if (c === 'info') return openSheet('sum');
      if (c === 'ask') return openSheet('qa');
      if (c === 'save') { await save(p); b.classList.toggle('on', p.bookmarked); b.innerHTML = `${p.bookmarked ? I.bmOn : I.bm}<small>Save</small>`; return; }
      await rate(p, c === 'like' ? 1 : -1);
      const s = secs[i];
      s.querySelector('[data-c="like"]').classList.toggle('on', p.rating > 0);
      s.querySelector('[data-c="dislike"]').classList.toggle('on', p.rating < 0); s.querySelector('[data-c="dislike"]').classList.toggle('bad', p.rating < 0);
    });
    activate(st.idx);
    if (st.idx) requestAnimationFrame(() => secs[st.idx].scrollIntoView());
    return () => { io.disconnect(); clearTimeout(st.readTimer); secs.forEach((s) => s.querySelector('video')?.pause()); document.body.classList.remove('phone-shorts'); qaCtl?.cleanup?.(); };
  }
}

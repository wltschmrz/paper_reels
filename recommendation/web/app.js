// ScholarShorts · Recommendation — single-page app (no build step). Talks to the FastAPI backend under /api.
import { mountMap } from '/static/map.js';
import { mountReels, isPhone } from '/static/reels.js';

const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const app = $('#app');
let ME = null;
let unmount = null;
let MAP_CACHE = null; // promise of the /api/map payload, shared across visits of the map page
let NAV = 0; // incremented on every navigation; async pages stop rendering when stale
class Stale extends Error {}
const guard = (nav) => (x) => { if (nav !== NAV) throw new Stale(); return x; };

// ------------------------------------------------------------------ theme (system default, manual override)
export const isDark = () => { const t = document.documentElement.dataset.theme; return t ? t === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches; };
function toggleTheme() {
  const t = isDark() ? 'light' : 'dark';
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem('ss-rec-theme', t); } catch {}
  window.dispatchEvent(new Event('themechange'));
  const b = $('#themebtn'); if (b) b.innerHTML = isDark() ? I.sun : I.moon;
}
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => window.dispatchEvent(new Event('themechange')));

// ------------------------------------------------------------------ icons (lucide-style, 16px)
const ic = (d, s = 16, extra = '') => `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" ${extra}>${d}</svg>`;
const I = {
  up: ic('<path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/>'),
  down: ic('<path d="M17 14V2"/><path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z"/>'),
  bm: ic('<path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z"/>'),
  bmOn: ic('<path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z" fill="currentColor"/>'),
  ext: ic('<path d="M7 17 17 7M7 7h10v10"/>', 13),
  pdf: ic('<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>'),
  share: ic('<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8.6 13.5 6.8 4M15.4 6.5l-6.8 4"/>'),
  mail: ic('<rect width="20" height="16" x="2" y="4" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/>', 17),
  trend: ic('<path d="M22 7 13.5 15.5 8.5 10.5 2 17"/><path d="M16 7h6v6"/>', 17),
  hand: ic('<path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/>', 17),
  map: ic('<path d="M14.1 6.2 9.9 4.1a2 2 0 0 0-1.8 0L3.6 6.3A1 1 0 0 0 3 7.2v12.2a1 1 0 0 0 1.4.9l3.7-1.8a2 2 0 0 1 1.8 0l4.2 2.1a2 2 0 0 0 1.8 0l4.5-2.2a1 1 0 0 0 .6-.9V4.6a1 1 0 0 0-1.4-.9l-3.7 1.8a2 2 0 0 1-1.8 0Z"/><path d="M15 6v15M9 3v15"/>', 17),
  book: ic('<path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z"/>', 17),
  inbox: ic('<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>', 17),
  chart: ic('<path d="M3 3v18h18"/><path d="M18 17V9M13 17V5M8 17v-3"/>', 17),
  gear: ic('<path d="M20 7h-9M14 17H5"/><circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/>', 16),
  search: ic('<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>', 15),
  sim: ic('<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/>'),
  sun: ic('<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2m-7.07-14.07 1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>'),
  moon: ic('<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>'),
  eye: ic('<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>', 13),
  logout: ic('<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>', 15),
  left: ic('<path d="m15 18-6-6 6-6"/>'), right: ic('<path d="m9 18 6-6-6-6"/>'),
  play: ic('<polygon points="6 4 20 12 6 20 6 4"/>', 13),
  cal: ic('<rect width="18" height="18" x="3" y="4" rx="2"/><path d="M16 2v4M8 2v4M3 10h18M8 14h.01M12 14h.01M16 14h.01M8 18h.01M12 18h.01"/>', 17),
  tune: ic('<path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/><path d="m9 12 2 2 4-4"/>', 17), listIc: ic('<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>', 14),
  home: ic('<path d="m3 9 9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>'),
  brand: ic('<path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/>', 23, 'stroke-width="2"'),
};
const brand = () => `<a class="brand" href="#/digest"><span class="brand-icon"><img src="/static/img/icon-64.png" width="30" height="30" alt=""/></span><span>Scholar</span><span>Shorts</span></a>`;

// ------------------------------------------------------------------ api
async function api(path, opts = {}) {
  const o = { credentials: 'same-origin', headers: {}, ...opts };
  if (o.body && typeof o.body !== 'string') { o.body = JSON.stringify(o.body); o.headers['Content-Type'] = 'application/json'; }
  const r = await fetch('/api' + path, o);
  if (r.status === 401) {
    ME = null;
    if (!/^#\/(login|register)/.test(location.hash)) { try { sessionStorage.setItem('ss-next', location.hash); } catch { /* ignore */ } location.hash = '#/login'; }
    throw new Error('login required');
  }
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && data.detail) || r.statusText);
  return data;
}
function toast(msg, ms = 2200) {
  const t = $('#toast'); t.textContent = msg; t.classList.remove('hidden'); t.style.opacity = 1;
  clearTimeout(toast._h); toast._h = setTimeout(() => { t.style.opacity = 0; setTimeout(() => t.classList.add('hidden'), 300); }, ms);
}

// ------------------------------------------------------------------ paper rendering
const scoreCls = (s) => (s == null ? '' : s >= 50 ? 's-hi' : s >= 0 ? 's-mid' : s >= -50 ? '' : 's-neg');
const fmtDate = (iso) => { if (!iso) return ''; const d = new Date(iso.length <= 10 ? iso + 'T00:00:00' : iso); return d.toLocaleDateString('en-GB', { weekday: 'short', day: '2-digit', month: 'short', year: 'numeric' }); };
const fmtMonthDay = (iso) => (iso ? new Date(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) : '');

const TEX = { times: '×', sim: '∼', approx: '≈', leq: '≤', geq: '≥', le: '≤', ge: '≥', pm: '±', to: '→', rightarrow: '→', alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', epsilon: 'ε', lambda: 'λ', mu: 'μ', sigma: 'σ', ell: 'ℓ', infty: '∞', cdot: '·', ldots: '…', dots: '…', '%': '%' };
// light clean-up of inline LaTeX in abstracts ($\times$, 1.55\,dB, \textbf{..}); display only
function detex(t) {
  return String(t ?? '')
    .replace(/\\(?:textbf|textit|emph|mathrm|mathbf|text|mathcal)\{([^{}]*)\}/g, '$1')
    .replace(/\\([a-zA-Z]+|%)/g, (m, w) => TEX[w] ?? m)
    .replace(/\\[,;:! ]/g, ' ')
    .replace(/\$([^$]{1,40})\$/g, '$1')
    .replace(/([\^_])\{([^{}]{1,12})\}/g, '$1$2')
    .replace(/[{}]/g, '');
}
function highlight(abs, key) {
  let h = esc(detex(abs));
  key = key && detex(key);
  if (key) { const k = esc(key.trim().replace(/\.$/, '')); const i = h.indexOf(k); if (i >= 0) h = h.slice(0, i) + '<mark>' + h.slice(i, i + k.length) + '</mark>' + h.slice(i + k.length); }
  return h.replace(/(https?:\/\/[^\s<]+[^\s<.,;)])/g, '<a href="$1" target="_blank" rel="noopener">$1</a>');
}
function authorsHtml(p, max = 8) {
  const a = p.authors || [], nb = p.notable_authors || {};
  // authors with >= 10k total citations (OpenAlex author profile of this paper's authorship) are shown in green
  const fmt = (x) => (nb[x] ? `<span class="notable" title="${esc(x)} · ${nb[x].toLocaleString()} citations (OpenAlex)">${esc(x)}</span>` : esc(x));
  if (a.length <= max) return a.map(fmt).join(', ');
  const hidden = a.slice(max - 1, -1).filter((x) => nb[x]);
  return a.slice(0, max - 1).map(fmt).join(', ') + ', … ' + (hidden.length ? hidden.map(fmt).join(', ') + ', … ' : '') + fmt(a[a.length - 1]);
}
function crumbs(p) {
  const parts = [p.field, p.subfield, p.sub_subfield].filter(Boolean);
  const k = [...(p.method ? [p.method] : []), ...(p.keywords || [])].filter((v, i, a) => a.indexOf(v) === i);
  if (!parts.length && !k.length) return '';
  return `<div class="crumbs">${parts.map((x, i) => `<span class="chip ${i === parts.length - 1 ? 'on' : ''}">${esc(x)}</span>`).join('<span class="sep">›</span>')}
    ${k.length ? `<span class="sep" style="margin:0 4px">·</span>${k.map((x) => `<span class="chip">${esc(x)}</span>`).join('')}` : ''}</div>`;
}
function sourceLine(p) {
  const src = p.source === 'arxiv' ? 'arXiv' : esc(p.venue || p.source);
  return `${src} · ${esc((p.published || '').slice(0, 10))}`;
}
function scoreBadge(s) { return `<span class="score" title="Relevance from your personal model (-100 … 100)"><b class="${scoreCls(s)}">${s == null ? '—' : s}</b>Relevance</span>`; }
// List / Reels view per page: reels by default, ?view=list for the list
const viewPref = (page, q) => (q.get('view') === 'list' ? 'list' : 'reels'); // reels is the default
const viewToggle = (base, cur) => `<div class="viewtoggle" role="tablist" aria-label="View">
  <a role="tab" class="${cur === 'list' ? 'on' : ''}" aria-selected="${cur === 'list'}" href="${base}?view=list">${I.listIc} List</a>
  <a role="tab" class="${cur === 'reels' ? 'on' : ''}" aria-selected="${cur === 'reels'}" href="${base}?view=reels">${I.play} Reels</a></div>`;
// where "Watch as reel" on a paper card goes (set by the digest / trending list pages)
let reelLinkFor = (id) => `#/trending?view=reels&paper=${encodeURIComponent(id)}`;

function paperCard(p, opts = {}) {
  return `<article class="paper-card" data-id="${esc(p.id)}">
    <div class="paper-meta">${scoreBadge(p.score)}
      ${p.subfield ? `<span class="chip topic">${esc(p.subfield)}</span>` : p.primary_category ? `<span class="chip topic">${esc(p.primary_category)}</span>` : ''}
      <span>${sourceLine(p)}</span>
      ${p.citations ? `<span class="stat" title="citations (OpenAlex)"><b>${p.citations.toLocaleString()}</b>&nbsp;citations</span>` : ''}
      <span class="stat" title="likes">${I.up.replace(/16/g, '12')} ${p.likes || 0}</span><span class="stat" title="reads">${I.eye} ${p.reads || 0}</span>
      ${opts.badge || ''}<span class="grow"></span>
      ${opts.noReel ? '' : `<a class="reel-link" href="${reelLinkFor(p.id)}" title="Open this paper in the reels view">${I.play} ${p.n_reels ? `Watch reel${p.n_reels > 1 ? 's' : ''}` : 'View as reel'}</a>`}</div>
    <h3><a href="#/paper/${encodeURIComponent(p.id)}">${esc(detex(p.title))}</a></h3>
    <div class="authors">${authorsHtml(p)}</div>
    ${crumbs(p)}
    <div class="abstract ${opts.clamp ? 'clamp' : ''}">${highlight(p.abstract, p.key_sentence)}</div>
    <div class="paper-foot">
      ${opts.noVotes ? '' : `<button class="iconbtn vote up ${p.rating > 0 ? 'on' : ''}" data-act="like" title="Like">${I.up}</button>
      <button class="iconbtn vote down ${p.rating < 0 ? 'on' : ''}" data-act="dislike" title="Dislike">${I.down}</button><span class="sep"></span>`}
      <button class="iconbtn ${p.bookmarked ? 'on' : ''}" data-act="bookmark" title="Bookmark">${p.bookmarked ? I.bmOn : I.bm}</button>
      ${opts.noSimilar ? '' : `<button class="iconbtn" data-act="similar">${I.sim} Similar papers</button>`}
      <button class="iconbtn" data-act="onmap" ${p.on_map ? '' : 'disabled title="not placed on the map yet"'}>${I.map.replace(/17/g, '16')} Scholar Map</button>
      <span class="grow"></span>
      <a class="iconbtn" href="${esc(p.url)}" target="_blank" rel="noopener" data-act="read">Original paper ${I.ext}</a>
      <a class="iconbtn" href="${esc(p.pdf_url)}" target="_blank" rel="noopener" data-act="read">PDF ${I.ext}</a>
      <button class="iconbtn" data-act="share" title="Copy link">${I.share}</button>
    </div><div class="simlist hidden"></div></article>`;
}

async function onPaperClick(e) {
  const btn = e.target.closest('[data-act]');
  if (!btn) return;
  const card = btn.closest('[data-id]');
  if (!card) return;
  const id = card.dataset.id, act = btn.dataset.act;
  if (act === 'read') { api('/read', { method: 'POST', body: { paper_id: id } }).catch(() => {}); return; }
  e.preventDefault();
  if (act === 'like' || act === 'dislike') {
    const want = act === 'like' ? 1 : -1;
    const r = btn.classList.contains('on') ? 0 : want;
    await api('/rate', { method: 'POST', body: { paper_id: id, rating: r, origin: currentOrigin() } });
    card.querySelectorAll(':scope > .paper-foot .vote, :scope > .votes .vote, :scope .vote').forEach((v) => { if (v.closest('[data-id]') === card) v.classList.remove('on'); });
    if (r) btn.classList.add('on');
    toast(r === 0 ? 'Rating removed' : r > 0 ? 'Liked · your model was retrained' : 'Disliked · your model was retrained');
  } else if (act === 'bookmark') {
    const r = await api('/bookmarks', { method: 'POST', body: { paper_id: id } });
    btn.innerHTML = r.bookmarked ? I.bmOn : I.bm; btn.classList.toggle('on', r.bookmarked);
  } else if (act === 'share') {
    const url = `${location.origin}/#/paper/${encodeURIComponent(id)}`;
    try { await navigator.clipboard.writeText(url); toast('Link copied'); } catch { prompt('Copy link', url); }
  } else if (act === 'similar') {
    const box = card.querySelector('.simlist');
    if (!box.classList.contains('hidden')) { box.classList.add('hidden'); return; }
    box.classList.remove('hidden'); box.innerHTML = '<div class="spinner"></div>';
    const d = await api('/paper/' + encodeURIComponent(id));
    box.innerHTML = d.similar.map((s) => `<div class="simrow" data-id="${esc(s.id)}">
      <span class="mini ${scoreCls(s.score)}">${s.score ?? '—'}</span>
      <div><a href="#/paper/${encodeURIComponent(s.id)}">${esc(s.title)}</a>
      <div class="small muted">${esc((s.authors || []).slice(0, 4).join(', '))} · ${esc((s.published || '').slice(0, 10))} · cosine ${s.similarity}</div></div>
      <div><button class="iconbtn vote up ${s.rating > 0 ? 'on' : ''}" data-act="like">${I.up}</button><button class="iconbtn vote down ${s.rating < 0 ? 'on' : ''}" data-act="dislike">${I.down}</button></div></div>`).join('');
  } else if (act === 'onmap') {
    location.hash = '#/maps?focus=' + encodeURIComponent(id);
  }
}
function currentOrigin() { const r = (location.hash.split('/')[1] || '').split('?')[0]; return ({ digest: 'digest', search: 'search', paper: 'similar', maps: 'map', trending: 'trending', onboarding: 'seed' })[r] || 'digest'; }

// ------------------------------------------------------------------ shell
const CRUMB = { weekly: 'Weekly Digest', relevance: 'Update relevance', digest: 'Daily Digest', trending: 'Trending', interactions: 'Interactions', maps: 'Scholar Maps', bookmarks: 'Bookmarks', mailbox: 'Mailbox', eval: 'Evaluation', settings: 'Settings', search: 'Search', paper: 'Paper' };
function shell(active, inner, { wide = false, view = null } = {}) {
  reelLinkFor = (id) => `#/trending?view=reels&paper=${encodeURIComponent(id)}`;
  const nav = [['digest', 'Daily Digest', I.mail], ['trending', 'Trending', I.trend], ['weekly', 'Weekly Digest', I.cal], ['interactions', 'Interactions', I.hand], ['maps', 'Scholar Maps', I.map], ['relevance', 'Update relevance', I.tune]];
  const lib = [['bookmarks', 'Bookmarks', I.book]];
  const dev = [['mailbox', 'Mailbox', I.inbox], ['eval', 'Evaluation', I.chart]];
  const link = ([k, l, icon]) => `<a href="#/${k}" class="nav-item ${active === k ? 'active' : ''}">${icon}<span>${l}</span></a>`;
  const page = (location.hash.slice(2).split(/[/?]/)[0]) || 'digest';
  app.innerHTML = `<aside class="sidebar">${brand()}<div class="workspace-label">YOUR RESEARCH, REIMAGINED</div>
      <nav>${nav.map(link).join('')}</nav><div class="nav-label">YOUR LIBRARY</div><nav>${lib.map(link).join('')}</nav>
      <div class="nav-label">DEVELOPER</div><nav>${dev.map(link).join('')}</nav>
      <div class="sidebar-bottom"><div class="user-profile"><span class="avatar">${esc((ME?.name || '?').slice(0, 1).toUpperCase())}</span>
        <div><strong>${esc(ME?.name || '')}</strong><small>${esc(ME?.email || '')}</small></div><button id="logout" title="Log out">${I.logout}</button></div></div></aside>
    <div class="app-body"><header class="topbar">
      <div class="breadcrumb">Workspace <span>/</span> <strong>${CRUMB[page] || 'Recommendation'}</strong></div>
      ${view ? viewToggle(view.base, view.cur) : ''}<span class="grow"></span>
      <span class="demo-badge"><span></span>Recommendation prototype</span>
      <form class="search-box" id="searchform">${I.search}<input name="q" placeholder="Search papers, authors, keywords or arXiv ID…" value="${esc(searchQ())}" autocomplete="off"/></form>
      <button class="btn" id="themebtn" title="Toggle dark mode">${isDark() ? I.sun : I.moon}</button>
      <a class="btn" href="#/settings">${I.gear} Settings</a></header>
      <main class="main ${wide ? 'wide' : ''}" id="main">${inner}</main></div>
    <nav class="mobile-tabs">${[['digest', 'Daily', I.mail], ['weekly', 'Weekly', I.cal], ['trending', 'Trending', I.trend], ['maps', 'Map', I.map], ['settings', 'Settings', I.gear]]
      .map(([k, l, icon]) => `<a href="#/${k}" class="${active === k ? 'on' : ''}">${icon}<span>${l}</span></a>`).join('')}</nav>`;
  $('#searchform').onsubmit = (e) => { e.preventDefault(); const q = e.target.q.value.trim(); if (q) location.hash = '#/search?q=' + encodeURIComponent(q); };
  $('#themebtn').onclick = toggleTheme;
  $('#logout').onclick = async () => { await api('/auth/logout', { method: 'POST' }); ME = null; location.hash = '#/login'; };
  $('#main').addEventListener('click', onPaperClick);
  return $('#main');
}
function searchQ() { const m = location.hash.match(/[?&]q=([^&]*)/); return m && location.hash.startsWith('#/search') ? decodeURIComponent(m[1]) : ''; }
const loading = '<div class="empty"><div class="spinner"></div></div>';
// Feed-style placeholders shown while a digest is computed (same geometry as paperCard).
function skeletonCard(i = 0) {
  const w = [[92, 64], [78, 0], [86, 52], [70, 0]][i % 4];
  return `<article class="paper-card skeleton sk-card-fade" aria-hidden="true">
    <div class="sk-row" style="margin-bottom:12px"><span class="sk sk-badge"></span><span class="sk sk-pill" style="width:110px"></span><span class="sk sk-pill" style="width:84px"></span></div>
    <span class="sk sk-title" style="width:${w[0]}%"></span>${w[1] ? `<span class="sk sk-title" style="width:${w[1]}%"></span>` : ''}
    <span class="sk sk-line" style="width:48%;margin-bottom:12px"></span>
    <div class="sk-row" style="margin-bottom:14px"><span class="sk sk-pill" style="width:96px"></span><span class="sk sk-pill" style="width:120px"></span><span class="sk sk-pill" style="width:72px"></span></div>
    <span class="sk sk-line" style="width:100%"></span><span class="sk sk-line" style="width:97%"></span><span class="sk sk-line" style="width:88%"></span><span class="sk sk-line" style="width:62%;margin-bottom:16px"></span>
    <div class="paper-foot"><span class="sk sk-pill" style="width:28px"></span><span class="sk sk-pill" style="width:28px"></span><span class="grow"></span><span class="sk sk-pill" style="width:70px"></span><span class="sk sk-pill" style="width:70px"></span></div>
  </article>`;
}
function skeletonDigest(msg) {
  return `<div class="page-head"><div style="flex:1"><span class="sk sk-line" style="width:120px"></span><span class="sk sk-title" style="width:260px;height:26px"></span></div></div>
    <div class="daybar" style="margin-top:16px"><span class="sk sk-pill" style="width:30px;height:30px;border-radius:8px"></span><span class="sk sk-pill" style="width:150px"></span><span class="grow"></span><span class="sk sk-pill" style="width:180px"></span></div>
    ${msg ? `<div class="sk-status" style="margin-top:16px"><span class="spinner" style="width:16px;height:16px;margin:0"></span>${msg}</div>` : '<div style="height:16px"></div>'}
    ${[0, 1, 2, 3].map(skeletonCard).join('')}`;
}

// ------------------------------------------------------------------ account creation & onboarding (resumable)
const STEPS = ['Account', 'Your profile', 'Rate papers', 'Daily digest'];
const stepper = (cur) => `<div class="stepper">${STEPS.map((s, i) => `<div class="${i < cur ? 'done' : i === cur ? 'on' : ''}"><b>Step ${i + 1}</b>${s}</div>`).join('')}</div>`;
const stepIndex = (st) => ({ seeds: 1, rating: 2, done: 3 })[st] ?? 1;

// Page-shaped placeholders shown immediately on every navigation (no blank screen / lone spinner).
const skLines = (ws) => ws.map((w) => `<span class="sk sk-line" style="width:${w}%"></span>`).join('');
function skeletonList(n = 3) {
  return `<div class="page-head"><div style="flex:1"><span class="sk sk-title" style="width:200px;height:26px"></span>${skLines([38])}</div>
      <span class="sk sk-pill" style="width:150px;height:34px;border-radius:9px"></span></div>
    <div style="height:18px"></div>${Array.from({ length: n }, (_, i) => skeletonCard(i)).join('')}`;
}
function skeletonReels() {
  const rows = Array.from({ length: 9 }, () => `<div class="sk-pl"><span class="sk sk-pill" style="width:34px;height:20px;border-radius:6px"></span><div style="flex:1">${skLines([92, 64])}</div></div>`).join('');
  return `<div class="reels sk-reels" aria-hidden="true"><aside class="reel-list"><div class="pl-head">${skLines([70, 30])}</div><div class="pl-items">${rows}</div></aside><div class="gutter"></div>
      <section class="reel-col"><div class="reel-stage"><span class="sk reel-shell" style="box-shadow:none"></span></div>
        <div class="reel-controls">${'<span class="sk" style="width:54px;height:52px;border-radius:12px"></span>'.repeat(4)}</div></section><div class="gutter"></div>
      <section class="reel-side"><aside class="reel-info">${skLines([20])}<span class="sk sk-title" style="width:80%;height:22px"></span>${skLines([60, 30, 100, 97, 94, 100, 70])}</aside><div class="gutter"></div>
        <aside class="reel-qa">${skLines([40])}<div style="flex:1"></div><span class="sk" style="height:44px;border-radius:10px"></span></aside></section></div>`;
}
function skeletonMap() {
  // same layout as the map page (panel left, canvas right); the canvas shows a faded snapshot of the
  // map as the user last saw it (stored by map.js), so the page appears immediately
  let snap = null;
  try { snap = JSON.parse(localStorage.getItem('ss-map-snap') || 'null'); } catch { /* ignore */ }
  const img = snap && snap.dark === isDark() ? `<img class="sk-map-snap" src="${snap.img}" alt=""/>` : '';
  return `<div class="mapwrap sk-mapwrap" aria-hidden="true"><div class="mappanel">${'<span class="sk" style="height:38px;border-radius:9px"></span>'}${skLines([40])}
      <span class="sk" style="height:38px;border-radius:9px"></span>${Array.from({ length: 9 }, () => skLines([85, 50])).join('')}</div>
    <div class="mapcanvas">${img}<span class="sk sk-map-shimmer ${img ? 'over' : ''}"></span></div></div>`;
}
function skeletonBoxes(n = 3) {
  return `<div class="page-head"><span class="sk sk-title" style="width:180px;height:26px"></span></div><div style="max-width:760px">${Array.from({ length: n }, () =>
    `<div class="box" style="margin-top:16px">${skLines([25])}<div style="height:8px"></div>${skLines([100, 96, 60])}</div>`).join('')}</div>`;
}
function skeletonPaper() {
  return `<div style="max-width:900px">${skeletonCard(0)}${skLines([30])}${Array.from({ length: 4 }, () => skLines([85, 50])).join('<div style="height:10px"></div>')}</div>`;
}

function authPage(mode) {
  const reg = mode === 'register';
  app.innerHTML = `<div class="authwrap"><form class="authcard" id="authform">
    <div style="display:flex;justify-content:space-between;align-items:center">${brand()}<button type="button" class="btn sm" id="themebtn">${isDark() ? I.sun : I.moon}</button></div>
    <h1>${reg ? 'Create your account' : 'Welcome back'}</h1>
    <p class="muted" style="margin:0">${reg ? 'Get a daily list of new arXiv / OpenReview papers ranked for you, with an e-mail when it is ready.' : 'Sign in to continue. If you have not finished the preference survey, you will pick up where you left off.'}</p>
    ${reg ? stepper(0) : '<div style="height:20px"></div>'}
    ${reg ? '<div class="field"><label>Name</label><input class="input" name="name" required autocomplete="name"/></div>' : ''}
    <div class="field"><label>E-mail ${reg ? '(daily digest notifications are sent here)' : ''}</label><input class="input" name="email" type="email" required autocomplete="email"/></div>
    <div class="field"><label>Password${reg ? ' (at least 6 characters)' : ''}</label><input class="input" name="password" type="password" required minlength="6" autocomplete="${reg ? 'new-password' : 'current-password'}"/></div>
    <div id="autherr" class="small" style="color:var(--bad);min-height:18px"></div>
    <button class="btn primary lg" style="width:100%">${reg ? 'Create account & continue' : 'Sign in'}</button>
    <p class="small muted" style="text-align:center;margin:16px 0 0">${reg ? 'Already have an account? <a href="#/login" style="color:var(--teal);font-weight:600">Sign in</a>' : 'New here? <a href="#/register" style="color:var(--teal);font-weight:600">Create an account</a>'}</p>
  </form></div>`;
  $('#themebtn').onclick = toggleTheme;
  $('#authform').onsubmit = async (e) => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target));
    try {
      await api(reg ? '/auth/register' : '/auth/login', { method: 'POST', body: f });
      ME = await api('/me');
      sessionStorage.setItem('ss-rec-resumed', reg ? '0' : '1');
      let next = null; try { next = sessionStorage.getItem('ss-next'); sessionStorage.removeItem('ss-next'); } catch { /* ignore */ }
      location.hash = ME.onboarding_step !== 'done' ? '#/onboarding' : next || (isPhone() ? '#/trending' : '#/digest');
    } catch (err) { $('#autherr').textContent = err.message; }
  };
}

async function onboardingPage() {
  ME = await api('/me');
  if (ME.onboarding_step === 'done') { location.hash = '#/digest'; return; }
  const resumed = sessionStorage.getItem('ss-rec-resumed') === '1';
  sessionStorage.removeItem('ss-rec-resumed');
  app.innerHTML = `<div class="obwrap"><div class="obhead">${brand()}<span class="grow"></span>
      <button class="btn sm" id="themebtn">${isDark() ? I.sun : I.moon}</button><span class="small muted">${esc(ME.email)}</span>
      <button class="btn sm" id="logout">${I.logout} Log out</button></div>
    ${resumed ? `<div class="notice"><b>Welcome back, ${esc(ME.name)}.</b> Your account is ready — continue your profile setup where you left off (step ${stepIndex(ME.onboarding_step) + 1} of 4).</div>` : ''}
    <div id="ob"></div></div>`;
  $('#themebtn').onclick = toggleTheme;
  $('#logout').onclick = async () => { await api('/auth/logout', { method: 'POST' }); ME = null; location.hash = '#/login'; };
  const ob = $('#ob');
  ob.addEventListener('click', onPaperClick);
  return ME.onboarding_step === 'rating' ? ratingStep(ob) : seedsStep(ob);
}

async function seedsStep(ob) {
  ob.innerHTML = `${stepper(1)}
    <h1 style="font-size:24px;margin:0 0 6px">Which papers do you like?</h1>
    <p class="muted" style="margin:0 0 18px">Add <b>papers you like</b> — your own, your group's, or ones you found useful — by title, keywords, arXiv ID or URL. These are the positive examples your personal model starts from.</p>
    <div class="box"><h3>Papers you like</h3>
      <form id="pf" style="display:flex;gap:8px;margin-top:10px"><input class="input" name="q" autocomplete="off" placeholder="Start typing a title, keywords or author — or paste an arXiv ID / URL"/><button class="btn">Search arXiv</button></form>
      <div id="phint" class="small muted" style="margin-top:6px">Results appear as you type (most-cited first). Not listed? Press Enter to search all of arXiv.</div>
      <div id="pres" class="list"></div></div>
    <div class="box" style="margin-top:18px;display:flex;align-items:center;gap:14px">
      <div style="flex:1;min-width:0"><b>Selected papers: <span id="nseed">0</span> / ${ME.min_seeds || 10}</b> <span class="muted small" id="seedhint"></span>
        <div id="seedchips" style="display:flex;flex-wrap:wrap;gap:6px;margin-top:8px"></div></div>
      <button class="btn primary lg" id="next" disabled>Continue to rating →</button></div>`;
  const seeds = new Map();
  (await api('/interactions?show=liked')).papers.forEach((p) => seeds.set(p.id, p));
  const cache = new Map();
  const drawSeeds = () => {
    const need = ME.min_seeds || 10, left = need - seeds.size;
    $('#nseed').textContent = seeds.size; $('#next').disabled = left > 0;
    $('#seedhint').textContent = left > 0 ? `(add ${left} more to continue)` : '(you can add more)';
    $('#seedchips').innerHTML = [...seeds.values()].map((p) => `<span class="chip on" title="${esc(p.title)}">${esc(p.title.slice(0, 56))}${p.title.length > 56 ? '…' : ''} <button data-unseed="${esc(p.id)}">✕</button></span>`).join('');
    ob.querySelectorAll('[data-seed]').forEach((b) => { const on = seeds.has(b.dataset.seed); b.textContent = on ? '✓ Added' : '+ Add'; b.classList.toggle('primary', on); });
  };
  const item = (p) => `<div class="item"><div><div class="ti">${esc(detex(p.title))}</div><div class="au">${esc((p.authors || []).slice(0, 6).join(', '))}${p.authors.length > 6 ? ' et al.' : ''} · ${esc((p.published || '').slice(0, 4))}${p.citations ? ` · <b style="color:var(--strong)">${p.citations.toLocaleString()}</b> citations` : ''}</div></div><button class="btn sm" data-seed="${esc(p.id)}">+ Add</button></div>`;
  const showList = (papers, empty) => {
    papers.forEach((p) => cache.set(p.id, p));
    $('#pres').innerHTML = papers.length ? papers.map(item).join('') : `<div class="muted small" style="padding:8px 0">${empty}</div>`;
    drawSeeds();
  };
  let liveSeq = 0, liveTimer = null;
  $('#pf').q.addEventListener('input', (e) => {
    const q = e.target.value.trim();
    clearTimeout(liveTimer);
    if (q.length < 2 || /arxiv\.org|^\d{4}\.\d{4,5}/.test(q)) { if (q.length < 2) $('#pres').innerHTML = ''; return; }
    liveTimer = setTimeout(async () => {
      const seq = ++liveSeq;
      const d = await api('/search/live?limit=15&q=' + encodeURIComponent(q));
      if (seq === liveSeq) showList(d.papers, 'No match in the local archive — press Enter to search arXiv.');
    }, 120);
  });
  const toggleSeed = async (id) => {
    if (seeds.has(id)) { seeds.delete(id); await api('/rate', { method: 'POST', body: { paper_id: id, rating: 0 } }); }
    else { seeds.set(id, cache.get(id)); await api('/rate', { method: 'POST', body: { paper_id: id, rating: 1, origin: 'seed' } }); }
    drawSeeds();
  };
  ob.addEventListener('click', async (e) => {
    const s = e.target.closest('[data-seed]'); if (s) { s.disabled = true; await toggleSeed(s.dataset.seed); s.disabled = false; return; }
    const u = e.target.closest('[data-unseed]'); if (u) return toggleSeed(u.dataset.unseed);
  });
  $('#pf').onsubmit = async (e) => {
    e.preventDefault(); const q = e.target.q.value.trim(); if (!q) return;
    clearTimeout(liveTimer); const seq = ++liveSeq;
    $('#pres').innerHTML = '<div class="muted small" style="padding:10px 0"><span class="spinner"></span> Searching arXiv…</div>';
    const d = await api('/search?remote=1&limit=15&q=' + encodeURIComponent(q));
    if (seq === liveSeq) showList(d.papers, 'No paper found.');
  };
  $('#next').onclick = () => ratingStep(ob);
  drawSeeds();
}

// Which papers the rating survey shows (remembered per browser)
const RATE_MODES = [['cited', 'Highly cited', 'well-known papers, easiest to judge'], ['recent', 'Recent & relevant', 'last 30 days, most relevant first']];
const rateMode = () => { try { return localStorage.getItem('ss-rate-mode') === 'recent' ? 'recent' : 'cited'; } catch { return 'cited'; } };
const rateModeToggle = (cur) => `<div class="viewtoggle" id="ratemode" role="tablist" aria-label="Papers to rate">${RATE_MODES.map(([k, l, t]) =>
  `<a role="tab" data-mode="${k}" class="${cur === k ? 'on' : ''}" title="${t}">${l}</a>`).join('')}</div>`;

// Rating survey. standalone = the "Update relevance" page (no stepper / minimum, ratings counted as "update").
async function ratingStep(ob, { standalone = false } = {}) {
  let d, session = 0;
  const origin = standalone ? 'update' : 'onboarding';
  const head = (n) => standalone ? '' : stepper(n);
  const draw = async () => {
    ob.innerHTML = head(2) + skeletonCard(0);
    const mode = rateMode();
    d = await api(`/onboarding/next?mode=${mode}&origin=${origin}`);
    const n = standalone ? session : d.n_rated, min = standalone ? 0 : d.min ?? 20;
    if (!d.paper) return !standalone && n >= min ? finish() : (ob.innerHTML = head(2) + rateModeToggle(mode) + '<div class="empty">No more papers to rate in this mode — try the other one.</div>', bindMode());
    ob.innerHTML = `${head(2)}
      <div class="page-head"><div><h1 style="font-size:24px">Is this paper relevant to you?</h1>
        <p class="muted" style="margin:6px 0 0">${standalone ? 'Every answer retrains your model right away, so tomorrow\'s digest and the Trending order follow your current interests.' : `Rate at least ${min} papers — more ratings make your digest better, so keep going as long as you like. Each answer retrains your model and picks the next most informative paper (active learning, stratified around the decision boundary).`}</p></div>
        <span class="grow"></span>${standalone ? '' : '<button class="btn sm" id="back">← Edit liked papers</button>'}</div>
      <div class="rate-modes"><span class="small muted">Papers to rate</span>${rateModeToggle(mode)}<span class="small faint">${esc(RATE_MODES.find(([k]) => k === mode)[2])}</span></div>
      <div class="box" style="display:flex;align-items:center;gap:16px;margin-top:14px"><div style="flex:1">
        <div style="display:flex;justify-content:space-between" class="small"><span><b>${n}</b> rated${standalone ? ' in this session' : ''} <span class="muted">${standalone ? '' : n >= min ? '(minimum reached — finish any time)' : `(${min - n} more to reach the minimum of ${min})`}</span></span><span class="muted">candidate stratum: <b>${esc(d.stratum)}</b></span></div>
        ${standalone ? '' : `<div class="progress" style="margin-top:8px"><div style="width:${Math.min(100, (100 * n) / min)}%"></div></div>`}</div>
        <button class="btn ${n >= min ? 'primary' : ''}" id="finish" ${n >= min ? '' : 'disabled'}>${standalone ? 'Done → my digest' : 'Finish → my digest'}</button></div>
      <div class="ratebar"><button class="btn lg dislike" data-r="-1">${I.down} Not relevant</button><button class="btn lg" data-r="0">Skip</button><button class="btn lg like" data-r="1">${I.up} Relevant</button></div>
      <div id="cand">${paperCard(d.paper, { noVotes: true, noSimilar: true, noReel: true })}</div>
      <p class="small muted" style="text-align:center">Keyboard: ← not relevant · ↓ skip · → relevant. Progress is saved — you can leave and continue later.</p>`;
    ob.querySelectorAll('[data-r]').forEach((b) => (b.onclick = () => answer(+b.dataset.r)));
    $('#finish').onclick = finish;
    const back = $('#back');
    if (back) back.onclick = async () => { document.removeEventListener('keydown', key); await api('/onboarding/restart', { method: 'POST' }); ME = await api('/me'); seedsStep(ob); };
    bindMode();
  };
  const bindMode = () => ob.querySelectorAll('#ratemode [data-mode]').forEach((a) => (a.onclick = () => {
    try { localStorage.setItem('ss-rate-mode', a.dataset.mode); } catch { /* ignore */ }
    draw();
  }));
  const answer = async (r) => {
    if (!d?.paper) return;
    const id = d.paper.id; d.paper = null;
    if (r === 0) await api('/onboarding/skip', { method: 'POST', body: { paper_id: id } });
    else { await api('/rate', { method: 'POST', body: { paper_id: id, rating: r, origin } }); session++; }
    draw();
  };
  const finish = async () => {
    document.removeEventListener('keydown', key);
    ob.innerHTML = head(3) + skeletonDigest(standalone ? 'Updating your digest with the new ratings…' : 'Building your first digest — scoring today’s papers with your new model…');
    const r = await api('/onboarding/finish', { method: 'POST' });
    ME = await api('/me');
    location.hash = '#/digest/' + (r.digest_date || 'latest');
  };
  const key = (e) => {
    if (!/^#\/(onboarding|relevance)/.test(location.hash)) return document.removeEventListener('keydown', key);
    if (e.target.closest?.('input,textarea')) return;
    if (e.key === 'ArrowRight') answer(1); else if (e.key === 'ArrowLeft') answer(-1); else if (e.key === 'ArrowDown') { e.preventDefault(); answer(0); }
  };
  document.addEventListener('keydown', key);
  await draw();
}

// "Update relevance": rate more papers at any time, or reset everything and start over
async function relevancePage() {
  const main = shell('relevance', skeletonBoxes(1) + skeletonCard(0));
  ME = guard(NAV)(await api('/me'));
  main.innerHTML = `<div class="page-head"><div><h1>Update relevance</h1>
      <p class="muted" style="margin:6px 0 0">Your model: <b>${ME.likes}</b> liked · <b>${ME.dislikes}</b> not relevant (incl. ${ME.seeds} papers you added). Rate more papers whenever your interests change.</p></div>
      <span class="grow"></span><button class="btn danger" id="reset">Reset &amp; start over</button></div>
    <div id="rate"></div>`;
  $('#reset').onclick = async () => {
    if (!confirm('Delete all your ratings (including liked papers) and set up your preferences from scratch?\nBookmarks and reading history are kept.')) return;
    const r = await api('/ratings/reset', { method: 'POST' });
    ME = await api('/me');
    toast(`${r.deleted} ratings deleted — let’s start again`);
    location.hash = '#/onboarding';
  };
  await ratingStep($('#rate'), { standalone: true });
}

// ------------------------------------------------------------------ digest
async function digestPage(date) {
  const q = new URLSearchParams(location.hash.split('?')[1] || '');
  if (viewPref('digest', q) === 'reels') return reelsPage({ kind: 'digest', date: date || 'latest', paper: q.get('paper') });
  const main = shell('digest', skeletonDigest(), { view: { base: '#/digest/' + (date || 'latest'), cur: 'list' } });
  const minScore = q.get('min');
  const g = guard(NAV);
  const [d, tr] = g(await Promise.all([
    api(`/digest/${date || 'latest'}` + (minScore != null ? `?min_score=${minScore}` : '')),
    api('/trending?days=7&limit=8').catch(() => ({ papers: [] })),
  ]));
  const ms = minScore ?? ME.min_score;
  reelLinkFor = (id) => `#/digest/${d.date}?view=reels&paper=${encodeURIComponent(id)}`;
  main.innerHTML = `<div class="page-head"><div><div class="caption" style="margin:0 0 6px"><span>Your daily digest</span></div><h1>Papers for ${esc(ME.name.split(' ')[0])}</h1></div><span class="grow"></span>
      <button class="btn" id="mailme">${I.mail} E-mail me this digest</button></div>
    <div class="daybar" style="margin-top:16px">
      <a class="iconbtn" href="#/digest?view=list" title="Latest digest">${I.home}</a>
      <button class="iconbtn" ${d.prev ? '' : 'disabled'} data-go="${d.prev || ''}">${I.left}</button><span class="date">${fmtDate(d.date)}</span>
      <button class="iconbtn" ${d.next ? '' : 'disabled'} data-go="${d.next || ''}">${I.right}</button><span class="grow"></span>
      <label class="small muted">min relevance <input id="minsc" type="range" min="-100" max="100" step="5" value="${ms}"/> <b id="minv">${ms}</b></label>
      <span class="small"><b>${d.shown}</b> / ${d.total} papers</span></div>
    ${d.sources?.includes('openreview') ? '<div class="notice"><b>New conference papers.</b> This digest contains papers from OpenReview.</div>' : ''}
    ${tr.papers.length ? `<div class="caption"><span>Trending papers</span><span>Most-read papers of the last week · <a href="#/trending" style="color:var(--teal)">all trending</a></span></div><div class="strip">${tr.papers.map((p) => `<div class="striprow" data-id="${esc(p.id)}">
        <button class="iconbtn vote up ${p.rating > 0 ? 'on' : ''}" data-act="like">${I.up}</button><span class="mini ${scoreCls(p.score)}">${p.score ?? '—'}</span>
        <button class="iconbtn vote down ${p.rating < 0 ? 'on' : ''}" data-act="dislike">${I.down}</button><span class="small muted">${esc(fmtMonthDay(p.published))}</span>
        <span class="t" data-open="${esc(p.id)}">${esc(p.title)} <span class="muted" style="font-weight:400">| ${esc((p.authors[0] || '').split(' ').slice(-1)[0])} et al.</span></span>
        <a class="reel-link sm" href="#/trending?view=reels&paper=${encodeURIComponent(p.id)}" title="View as reel">${I.play}</a>
        <span class="small muted stat">${I.up.replace(/16/g, '12')}${p.likes} ${I.eye}${p.reads}</span></div>`).join('')}</div>` : ''}
    <div class="caption"><span>Relevant papers</span><span>sorted by relevance · highlighted sentence = core contribution</span></div>
    ${d.error ? `<div class="empty">${esc(d.error)} — <a href="#/onboarding" style="color:var(--teal)">finish your profile</a></div>` : ''}
    ${d.papers.length ? d.papers.map((p) => paperCard(p)).join('') : `<div class="empty">No paper reached your relevance threshold for this day (${d.total} new papers). Lower “min relevance” to see more.</div>`}`;
  main.querySelectorAll('[data-go]').forEach((b) => (b.onclick = () => b.dataset.go && (location.hash = '#/digest/' + b.dataset.go + '?view=list')));
  main.querySelectorAll('[data-open]').forEach((b) => (b.onclick = () => (location.hash = '#/paper/' + encodeURIComponent(b.dataset.open))));
  const sl = $('#minsc');
  sl.oninput = () => ($('#minv').textContent = sl.value);
  sl.onchange = () => { location.hash = `#/digest/${d.date}?view=list&min=${sl.value}`; };
  $('#mailme').onclick = async () => { const r = await api(`/digest/${d.date}/send`, { method: 'POST' }); toast(r.status === 'sent' ? 'E-mail sent' : r.status === 'outbox' ? 'No SMTP configured — saved to the developer Mailbox' : 'Delivery failed — see Mailbox'); };
}

// ------------------------------------------------------------------ weekly digest
const fmtWeek = (a, b) => { const o = { day: '2-digit', month: 'short' }; const A = new Date(a + 'T00:00'), B = new Date(b + 'T00:00');
  return `${A.toLocaleDateString('en-GB', o)} – ${B.toLocaleDateString('en-GB', { ...o, year: 'numeric' })}`; };
async function weeklyPage(w) {
  const q = new URLSearchParams(location.hash.split('?')[1] || '');
  if (viewPref('weekly', q) === 'reels') return reelsPage({ kind: 'weekly', week: w || 'latest', paper: q.get('paper') });
  const main = shell('weekly', skeletonDigest(), { view: { base: '#/weekly/' + (w || 'latest'), cur: 'list' } });
  const minScore = q.get('min');
  const d = guard(NAV)(await api(`/weekly/${w || 'latest'}` + (minScore != null ? `?min_score=${minScore}` : '')));
  const ms = minScore ?? ME.min_score;
  reelLinkFor = (id) => `#/weekly/${d.week_start}?view=reels&paper=${encodeURIComponent(id)}`;
  main.innerHTML = `<div class="page-head"><div><div class="caption" style="margin:0 0 6px"><span>Your weekly digest</span></div><h1>Best of the week</h1>
      <p class="muted" style="margin:6px 0 0">Catching up? The most relevant papers posted during the whole week, in one list.</p></div></div>
    <div class="daybar" style="margin-top:16px">
      <a class="iconbtn" href="#/weekly?view=list" title="Latest week">${I.home}</a>
      <button class="iconbtn" ${d.prev ? '' : 'disabled'} data-go="${d.prev || ''}">${I.left}</button><span class="date">${fmtWeek(d.week_start, d.week_end)}</span>
      <button class="iconbtn" ${d.next ? '' : 'disabled'} data-go="${d.next || ''}">${I.right}</button><span class="grow"></span>
      <label class="small muted">min relevance <input id="minsc" type="range" min="-100" max="100" step="5" value="${ms}"/> <b id="minv">${ms}</b></label>
      <span class="small"><b>${d.shown}</b> / ${d.total.toLocaleString()} papers</span></div>
    <div class="caption"><span>Top papers of the week</span><span>sorted by relevance · up to ${d.papers.length} shown · e-mailed on Mondays ${String(ME.mail_hours?.weekly ?? 10).padStart(2, '0')}:00 KST</span></div>
    ${d.error ? `<div class="empty">${esc(d.error)}</div>` : ''}
    ${d.papers.length ? d.papers.map((p) => paperCard(p)).join('') : `<div class="empty">No paper of this week reached your relevance threshold (${d.total} papers).</div>`}`;
  main.querySelectorAll('[data-go]').forEach((b) => (b.onclick = () => b.dataset.go && (location.hash = '#/weekly/' + b.dataset.go + '?view=list')));
  const sl = $('#minsc');
  sl.oninput = () => ($('#minv').textContent = sl.value);
  sl.onchange = () => { location.hash = `#/weekly/${d.week_start}?view=list&min=${sl.value}`; };
}

// ------------------------------------------------------------------ lists
async function listPage(kind) {
  const nav = NAV;
  const titles = { trending: 'Trending', interactions: 'Your interactions', bookmarks: 'Bookmarks' };
  const subs = { trending: 'Papers read and liked most by all users.', interactions: 'Every paper you rated — these train your model.', bookmarks: 'Papers you saved for later.' };
  const main = shell(kind, skeletonList(), kind === 'trending' ? { view: { base: '#/trending', cur: 'list' } } : {});
  const q = new URLSearchParams(location.hash.split('?')[1] || '');
  let bar = '', path = '';
  const sel = (name, label, opts, val) => `<label class="select">${label}<select data-k="${name}">${opts.map(([v, l]) => `<option value="${v}" ${v == val ? 'selected' : ''}>${l}</option>`).join('')}</select></label>`;
  if (kind === 'trending') {
    const m = await api('/fields').catch(() => ({ fields: [] }));
    bar = sel('field', 'Category', [['', 'All'], ...m.fields.map((f) => [f, f])], q.get('field') || '') + sel('sort', 'Sort', [['reads', 'Reads'], ['likes', 'Likes']], q.get('sort') || 'reads') + sel('days', 'Period', [['7', '7 days'], ['30', '30 days'], ['365', '1 year']], q.get('days') || '7');
    path = `/trending?limit=50&field=${encodeURIComponent(q.get('field') || '')}&sort=${q.get('sort') || 'reads'}&days=${q.get('days') || 7}`;
  } else if (kind === 'interactions') {
    bar = sel('show', 'Show', [['all', 'All rated'], ['liked', 'Liked'], ['disliked', 'Disliked']], q.get('show') || 'all') + sel('sort', 'Sort', [['date', 'Date rated'], ['relevance', 'Relevance']], q.get('sort') || 'date');
    path = `/interactions?show=${q.get('show') || 'all'}&sort=${q.get('sort') || 'date'}`;
  } else path = '/bookmarks';
  const d = guard(nav)(await api(path));
  main.innerHTML = `<div class="page-head"><div><h1>${titles[kind]}</h1><p class="muted" style="margin:6px 0 0">${subs[kind]}</p></div><span class="grow"></span>${bar}</div>
    <div class="caption"><span>${d.papers.length} papers</span><span></span></div>
    ${d.papers.length ? d.papers.map((p) => paperCard(p, { clamp: true, badge: p.origin ? `<span class="chip">${esc(p.origin)}</span>` : '' })).join('') : '<div class="empty">Nothing here yet.</div>'}`;
  main.querySelectorAll('select[data-k]').forEach((s) => (s.onchange = () => { const p = new URLSearchParams(location.hash.split('?')[1] || ''); p.set(s.dataset.k, s.value); if (kind === 'trending') p.set('view', 'list'); location.hash = `#/${kind}?${p}`; }));
}

async function searchPage() {
  const main = shell('', skeletonList());
  const q = searchQ();
  const p = new URLSearchParams(location.hash.split('?')[1] || '');
  const sort = p.get('sort') || 'relevance', remote = p.get('remote') || '0';
  const nav = NAV;
  const d = guard(nav)(await api(`/search?q=${encodeURIComponent(q)}&sort=${sort}&remote=${remote}&limit=40`));
  main.innerHTML = `<div class="page-head"><div><h1>“${esc(q)}”</h1><p class="muted" style="margin:6px 0 0">${d.papers.length} results</p></div><span class="grow"></span>
      <div class="seg"><button class="${sort === 'relevance' ? 'on' : ''}" data-s="relevance">Text match</button><button class="${sort === 'score' ? 'on' : ''}" data-s="score">My relevance</button></div>
      <label class="small muted"><input type="checkbox" id="remote" ${remote === '1' ? 'checked' : ''} style="accent-color:var(--teal)"/> also search arXiv</label></div>
    <div style="margin-top:18px">${d.papers.length ? d.papers.map((x) => paperCard(x, { clamp: true })).join('') : '<div class="empty">No results. Try “also search arXiv”.</div>'}</div>`;
  main.querySelectorAll('[data-s]').forEach((b) => (b.onclick = () => { p.set('sort', b.dataset.s); location.hash = '#/search?' + p; }));
  $('#remote').onchange = (e) => { p.set('remote', e.target.checked ? '1' : '0'); location.hash = '#/search?' + p; };
}

async function paperPage(id) {
  const main = shell('', skeletonPaper());
  const d = guard(NAV)(await api('/paper/' + encodeURIComponent(id)));
  api('/read', { method: 'POST', body: { paper_id: id } }).catch(() => {});
  main.innerHTML = `<div class="page-head"><a class="btn sm" href="javascript:history.back()">← Back</a><span class="grow"></span><span class="muted small">${esc(d.paper.id)}${d.paper.digest_date ? ' · digest ' + esc(d.paper.digest_date) : ''}</span></div>
    <div style="margin-top:14px">${paperCard(d.paper, { noSimilar: true })}</div>
    ${d.paper.comment ? `<p class="small muted">Author comment: ${esc(d.paper.comment)}</p>` : ''}
    <div class="caption"><span>Similar papers</span><span>nearest neighbours in GTE-Large / PCA-256 space</span></div>
    ${d.similar.map((s) => paperCard(s, { clamp: true, noSimilar: true, badge: `<span class="chip">cosine ${s.similarity}</span>` })).join('')}`;
}

// ------------------------------------------------------------------ map
async function reelsPage(ctx = { kind: 'trending' }) {
  const base = ctx.kind === 'digest' ? '#/digest/' + (ctx.date || 'latest') : ctx.kind === 'weekly' ? '#/weekly/' + (ctx.week || 'latest') : '#/trending';
  const main = shell(ctx.kind, isPhone() ? '<div class="shorts sk-shorts"><span class="sk"></span></div>' : skeletonReels(), { wide: true, view: { base, cur: 'reels' } });
  main.classList.add('reels-main');
  const qs = new URLSearchParams({ limit: '40' });
  if (ctx.kind === 'digest') qs.set('digest', ctx.date || 'latest');
  if (ctx.kind === 'weekly') qs.set('week', ctx.week || 'latest');
  if (ctx.paper) qs.set('paper', ctx.paper);
  const feed = guard(NAV)(await api('/reels/feed?' + qs));
  const listHref = ctx.kind === 'digest' ? `#/digest/${feed.digest || ctx.date || ''}?view=list`
    : ctx.kind === 'weekly' ? `#/weekly/${feed.week || ctx.week || ''}?view=list` : '#/trending?view=list';
  const title = ctx.kind === 'digest' ? `Daily Digest · ${feed.digest ? fmtDate(feed.digest) : ''}`
    : ctx.kind === 'weekly' ? `Weekly Digest · ${feed.week ? fmtWeek(feed.week, feed.week_end) : ''}` : 'Trending';
  unmount = mountReels(main, feed, { api, esc, toast, I, detex, highlight, scoreBadge, scoreCls, sourceLine, authorsHtml, app, ME, listHref, title });
}

async function mapPage() {
  const main = shell('maps', skeletonMap(), { wide: true });
  // the map payload is large: keep it in memory for the session (the browser revalidates with ETag on reload)
  if (!MAP_CACHE) MAP_CACHE = api('/map').catch((e) => { MAP_CACHE = null; throw e; });
  const [m, mine] = guard(NAV)(await Promise.all([MAP_CACHE, api('/map/me')]));
  const focus = new URLSearchParams(location.hash.split('?')[1] || '').get('focus');
  unmount = mountMap(main, m, mine, { focus, api, paperCard, onPaperClick, toast, esc, isDark });
}

// ------------------------------------------------------------------ settings / mailbox / eval
async function settingsPage() {
  const nav = NAV;
  ME = guard(nav)(await api('/me'));
  const main = shell('settings', skeletonBoxes(3));
  const days = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const sel = new Set(ME.email_days);
  main.innerHTML = `<div class="page-head"><h1>Settings</h1></div><div style="max-width:760px">
    <div class="box" style="margin-top:16px"><h3>Profile</h3>
      <div class="field" style="margin-top:12px"><label>Name</label><input class="input" id="name" value="${esc(ME.name)}"/></div>
      <div class="field"><label>E-mail</label><input class="input" value="${esc(ME.email)}" disabled/></div>
      <p class="small muted" style="margin:0">Your model: ${ME.likes} likes · ${ME.dislikes} dislikes (${ME.seeds} seed papers) + 5,000 random archive papers as weak negatives.</p></div>
    <div class="box" style="margin-top:16px"><h3>Digest e-mail</h3>
      <label class="toggle" style="margin-top:12px"><span>E-mail me when my daily digest is ready</span><input type="checkbox" id="een" ${ME.email_enabled ? 'checked' : ''}/></label>
      <p class="small muted">Weekdays on which the daily e-mail is sent (at ${String(ME.mail_hours?.daily ?? 12).padStart(2, '0')}:00 KST, noon):</p>
      <div class="days">${days.map((x, i) => `<button data-d="${i}" class="${sel.has(i) ? 'on' : ''}">${x}</button>`).join('')}</div>
      <label class="toggle" style="margin-top:12px"><span>Weekly digest e-mail — Mondays ${String(ME.mail_hours?.weekly ?? 10).padStart(2, '0')}:00 KST, the best papers of the previous week</span><input type="checkbox" id="wen" ${ME.weekly_email !== false ? 'checked' : ''}/></label>
      <p class="small" style="color:${ME.smtp_configured ? 'var(--muted)' : 'var(--bad)'}">${ME.smtp_configured ? 'SMTP delivery is configured on this server.' : 'SMTP is not configured on this server: e-mails are kept in the developer Mailbox instead of being delivered.'}</p></div>
    <div class="box" style="margin-top:16px"><h3>Digest</h3>
      <div class="field" style="margin-top:12px"><label>Show papers with relevance ≥ <b id="msv">${ME.min_score}</b></label><input type="range" id="ms" min="-100" max="100" step="5" value="${ME.min_score}" style="accent-color:var(--teal)"/></div>
      <div class="field"><label>Maximum papers per digest</label><input class="input" id="mp" type="number" min="5" max="500" value="${ME.max_papers}" style="max-width:160px"/></div></div>
    <div class="box" style="margin-top:16px"><h3>Preferences</h3>
      <button class="btn" id="redo">Add liked papers & redo the survey</button></div>
    <div style="margin:18px 0"><button class="btn primary lg" id="save">Save settings</button></div></div>`;
  main.querySelectorAll('[data-d]').forEach((b) => (b.onclick = () => { const i = +b.dataset.d; sel.has(i) ? sel.delete(i) : sel.add(i); b.classList.toggle('on'); }));
  $('#ms').oninput = (e) => ($('#msv').textContent = e.target.value);
  $('#redo').onclick = async () => { await api('/onboarding/restart', { method: 'POST' }); location.hash = '#/onboarding'; };
  $('#save').onclick = async () => {
    await api('/settings', { method: 'PUT', body: { name: $('#name').value, email_days: [...sel], email_enabled: $('#een').checked, weekly_email: $('#wen').checked, min_score: +$('#ms').value, max_papers: +$('#mp').value } });
    ME = await api('/me'); toast('Saved');
  };
}

async function mailboxPage() {
  const main = shell('mailbox', skeletonBoxes(2));
  const d = guard(NAV)(await api('/mailbox'));
  main.innerHTML = `<div class="page-head"><div><h1>Mailbox</h1><p class="muted" style="margin:6px 0 0">E-mails generated for ${esc(ME.email)} — delivered via SMTP when configured, always archived here.</p></div></div>
    <div class="mailgrid" style="margin-top:18px"><div>${d.emails.map((e, i) => `<div class="mailitem ${i === 0 ? 'on' : ''}" data-e="${e.id}"><div style="font-weight:600;font-size:13px;color:var(--strong)">${esc(e.subject)}</div>
      <div class="small muted">${esc(e.created_at)} UTC · <span style="color:${e.status === 'sent' ? 'var(--good)' : e.status === 'failed' ? 'var(--bad)' : 'var(--teal)'}">${esc(e.status)}</span>${e.error ? ' · ' + esc(e.error) : ''}</div></div>`).join('') || '<div class="empty">No e-mails yet. Use “E-mail me this digest” on the Digest page or run the daily pipeline.</div>'}</div>
      <div>${d.emails.length ? `<iframe id="mailframe" src="/api/mailbox/${d.emails[0].id}"></iframe>` : ''}</div></div>`;
  main.querySelectorAll('[data-e]').forEach((el) => (el.onclick = () => { main.querySelectorAll('.mailitem').forEach((x) => x.classList.remove('on')); el.classList.add('on'); $('#mailframe').src = '/api/mailbox/' + el.dataset.e; }));
}

async function evalPage() {
  const main = shell('eval', skeletonBoxes(2));
  const [r, st] = guard(NAV)(await Promise.all([api('/eval'), api('/stats')]));
  const kpi = (v, l) => `<div class="kpi"><div class="v">${v}</div><div class="l">${l}</div></div>`;
  let body = `<div class="kpis">${kpi((st.papers || 0).toLocaleString(), 'papers in database')}${kpi((st.archive || 0).toLocaleString(), 'archive (map + negatives)')}${kpi((st.labelled || 0).toLocaleString(), 'LLM-labelled')}${kpi(st.digest_dates.length, 'digest days')}</div>`;
  body += r.personas ? evalHtml(r) : '<div class="empty">No simulation results yet. Run <code>python -m scholar_rec simulate</code>.</div>';
  main.innerHTML = `<div class="page-head"><div><h1>Evaluation with synthetic users</h1><p class="muted" style="margin:6px 0 0">${esc(r.generated_at || '')}</p></div></div>${body}`;
}
function evalHtml(r) {
  const pct = (x) => (x == null || Number.isNaN(x) ? '—' : (100 * x).toFixed(1));
  const methods = r.methods || [];
  const head = `<tr><th>Persona</th><th class="num">positives / day</th>${methods.map((m) => `<th class="num">${esc(m)}<br/><span class="faint">AUC · P@10 · nDCG@20</span></th>`).join('')}</tr>`;
  const row = (name, desc, extra, res, bold) => `<tr ${bold ? 'style="font-weight:700"' : ''}><td>${esc(name)}${desc ? `<div class="small muted" style="font-weight:400">${esc(desc)}</div>` : ''}</td><td class="num">${extra}</td>${methods.map((m) => { const x = res[m]; return `<td class="num">${pct(x.auc)} · ${pct(x.p10)} · ${pct(x.ndcg20)}</td>`; }).join('')}</tr>`;
  const rows = r.personas.map((p) => row(p.name, p.description, p.pos_rate_per_day, p.results)).join('') + row('Mean', '', '', r.mean, true);
  return `<p class="muted">${esc(r.protocol || '')}</p><div class="box" style="overflow-x:auto;padding:8px 12px"><table class="data">${head}${rows}</table></div>
    ${r.learning_curve ? `<div class="caption"><span>Learning curve</span><span>mean AUC on held-out digest days vs. number of survey ratings</span></div><div class="box">${lineChart(r.learning_curve)}</div>` : ''}
    ${r.notes ? `<div class="box" style="margin-top:16px"><ul style="margin:0;padding-left:18px">${r.notes.map((n) => `<li class="small muted" style="margin:4px 0">${esc(n)}</li>`).join('')}</ul></div>` : ''}`;
}
function lineChart(lc) {
  const W = 760, H = 260, P = 44;
  const xs = lc.x, series = lc.series;
  const all = Object.values(series).flat();
  const y0 = Math.max(0, Math.floor(Math.min(...all) * 20) / 20), y1 = Math.min(1, Math.ceil(Math.max(...all) * 20) / 20 + 0.05);
  const X = (i) => P + (i * (W - 2 * P)) / (xs.length - 1), Y = (v) => H - P + 10 - ((v - y0) / (y1 - y0)) * (H - 2 * P);
  const colors = ['var(--teal)', '#c08a2e', '#7c8fd6'];
  let s = `<svg viewBox="0 0 ${W} ${H}" width="100%" style="max-width:${W}px" role="img" aria-label="learning curve">`;
  for (let t = y0; t <= y1 + 1e-9; t += 0.05) s += `<line x1="${P}" x2="${W - P}" y1="${Y(t)}" y2="${Y(t)}" stroke="var(--border)"/><text x="${P - 6}" y="${Y(t) + 4}" text-anchor="end">${t.toFixed(2)}</text>`;
  xs.forEach((x, i) => (s += `<text x="${X(i)}" y="${H - 10}" text-anchor="middle">${x}</text>`));
  Object.entries(series).forEach(([k, v], j) => {
    s += `<polyline fill="none" stroke="${colors[j % 3]}" stroke-width="2.5" points="${v.map((y, i) => `${X(i)},${Y(y)}`).join(' ')}"/>`;
    v.forEach((y, i) => (s += `<circle cx="${X(i)}" cy="${Y(y)}" r="4" fill="${colors[j % 3]}"><title>${esc(k)} @${xs[i]}: ${y.toFixed(3)}</title></circle>`));
    s += `<rect x="${P + 10 + j * 190}" y="6" width="12" height="12" rx="2" fill="${colors[j % 3]}"/><text x="${P + 28 + j * 190}" y="16">${esc(k)}</text>`;
  });
  return s + '</svg>';
}

// ------------------------------------------------------------------ router
// Undo a leftover pinch/auto zoom on phones when the page changes (iOS keeps it across hash routes).
function resetZoom() {
  const m = document.querySelector('meta[name=viewport]'); if (!m || !isPhone()) return;
  const c = m.getAttribute('content');
  m.setAttribute('content', c + ', maximum-scale=1');
  setTimeout(() => m.setAttribute('content', c), 300);
}

async function route() {
  NAV++;
  resetZoom();
  if (unmount) { unmount(); unmount = null; }
  const h = location.hash || '#/digest';
  // phones: the bare home page opens the Trending reels
  if (isPhone() && (!location.hash || location.hash === '#/')) { location.hash = '#/trending'; return; }
  // phones: the digest e-mail link opens the reels (video) view of that day's digest
  const em = isPhone() && h.match(/^#\/(digest|weekly)\/([^?]*)\?(?:.*&)?src=email/);
  if (em) { location.hash = `#/${em[1]}/${em[2] || 'latest'}?view=reels`; return; }
  const [path] = h.slice(2).split('?');
  const parts = path.split('/');
  if (parts[0] === 'login' || parts[0] === 'register') return authPage(parts[0]);
  try { if (!ME) ME = await api('/me'); } catch { return; }
  if (ME.onboarding_step !== 'done' && !['onboarding', 'settings'].includes(parts[0])) { location.hash = '#/onboarding'; return; }
  try {
    switch (parts[0]) {
      case 'onboarding': return await onboardingPage();
      case '': case 'digest': return await digestPage(parts[1]);
      case 'trending': { const q = new URLSearchParams(location.hash.split('?')[1] || '');
        return viewPref('trending', q) === 'reels' ? await reelsPage({ kind: 'trending', paper: q.get('paper') }) : await listPage('trending'); }
      case 'popular': location.hash = '#/trending?view=list'; return;
      case 'interactions': case 'bookmarks': return await listPage(parts[0]);
      case 'maps': return await mapPage();
      case 'relevance': return await relevancePage();
      case 'weekly': return await weeklyPage(parts[1]);
      case 'search': return await searchPage();
      case 'paper': return await paperPage(decodeURIComponent(parts.slice(1).join('/')));
      case 'settings': return await settingsPage();
      case 'mailbox': return await mailboxPage();
      case 'eval': return await evalPage();
      default: location.hash = '#/digest';
    }
  } catch (e) { if (e instanceof Stale) return; const m = $('#main') || app; m.innerHTML = `<div class="empty">Error: ${esc(e.message)}</div>`; console.error(e); }
}
window.addEventListener('hashchange', route);
// switch between the desktop and the phone reels layout when the viewport crosses the breakpoint
matchMedia('(max-width: 760px)').addEventListener('change', () => { if (/view=reels/.test(location.hash)) route(); });
route();

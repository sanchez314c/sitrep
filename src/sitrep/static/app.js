/* SITREP — Main application (vanilla ES module, no framework)
   All untrusted text inserted via textContent / createElement.
   SSE via native EventSource. No external assets. */

import {
  REGIONS,
  relativeTime,
  isUrlSafe,
  labelText,
  labelClass,
  severityName,
  severityClass,
  filtersToHash,
  hashToFilters,
  defaultFilters,
  rankPillInfo,
  categoryDisplay,
} from './lib.js';

/* ------------------------------------------------------------------ */
/*  State                                                              */
/* ------------------------------------------------------------------ */
let clusters = new Map();        // id -> ClusterCard
let tickerItems = [];            // breaking items (last 60 min)
let alerts = new Map();          // type -> Alert[]
let brief = null;                // Brief | null
let appStatus = {};              // Status object
let filters = defaultFilters();
let expandedClusterId = null;
let pendingResort = 0;           // count of deferred reorder events
let boardLocked = false;         // true when mouse over board or card expanded
let currentView = 'dashboard';   // 'dashboard' | 'sources'
let sse = null;
let sseConnected = false;
let notificationsEnabled = false;
let searchActive = false;
let searchDebounceTimer = null;
let ageUpdateTimer = null;
let activeAlertTab = 'quake';
let sourcesData = null;
let sourcesSortCol = 'name';
let sourcesSortAsc = true;

/* ------------------------------------------------------------------ */
/*  DOM Refs                                                           */
/* ------------------------------------------------------------------ */
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

function dom(tag, cls, attrs) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'text') el.textContent = v;
      else if (k === 'html') { /* forbidden — never used */ }
      else el.setAttribute(k, v);
    }
  }
  return el;
}

/* ------------------------------------------------------------------ */
/*  Persistence (localStorage, try/catch)                              */
/* ------------------------------------------------------------------ */
function saveFilters(f) {
  try { localStorage.setItem('sitrep_filters', JSON.stringify(f)); } catch { /* ignore */ }
}

function loadFilters() {
  try {
    const raw = localStorage.getItem('sitrep_filters');
    if (raw) return JSON.parse(raw);
  } catch { /* ignore */ }
  return null;
}

function saveNotifyPref(enabled) {
  try { localStorage.setItem('sitrep_notify', enabled ? '1' : '0'); } catch { /* ignore */ }
}

function loadNotifyPref() {
  try { return localStorage.getItem('sitrep_notify') === '1'; } catch { return false; } }

/* ------------------------------------------------------------------ */
/*  Filter <-> Hash <-> UI sync                                        */
/* ------------------------------------------------------------------ */
function readFiltersFromUI() {
  const f = defaultFilters();
  f.regions = Array.from($$('#regionChips .chip.active')).map((el) => el.dataset.region);
  f.category = $('#categorySelect').value;
  f.minSources = parseInt($('#minSourcesInput').value, 10) || 0;
  f.minSev = parseInt($('#minSevSelect').value, 10) || 1;
  f.hideState = $('#hideStateCheck').checked;
  f.hideXOnly = $('#hideXCheck').checked;
  f.sort = ($('#sortButtons .sort-btn.active') || {}).dataset?.sort || 'rank';
  f.q = $('#searchInput').value.trim();
  return f;
}

function writeFiltersToUI(f) {
  $$('#regionChips .chip').forEach((el) => {
    el.classList.toggle('active', f.regions.includes(el.dataset.region));
  });
  $('#categorySelect').value = f.category || '';
  $('#minSourcesInput').value = f.minSources || 0;
  $('#minSevSelect').value = f.minSev || 1;
  $('#hideStateCheck').checked = !!f.hideState;
  $('#hideXCheck').checked = !!f.hideXOnly;
  $$('#sortButtons .sort-btn').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.sort === f.sort);
  });
  $('#searchInput').value = f.q || '';
}

function syncFiltersToHash() {
  const hash = currentView === 'sources' ? '#/sources' : filtersToHash(filters);
  if (window.location.hash !== hash) {
    history.replaceState(null, '', hash || window.location.pathname);
  }
}

function onHashChange() {
  const parsed = hashToFilters(window.location.hash);
  if (parsed.view === 'sources') {
    showSources();
  } else {
    showDashboard();
    filters = parsed;
    writeFiltersToUI(filters);
    saveFilters(filters);
    fetchAndRenderClusters();
  }
}

function onFilterChange() {
  filters = readFiltersFromUI();
  saveFilters(filters);
  syncFiltersToHash();
  if (filters.q) {
    doSearch(filters.q);
  } else {
    searchActive = false;
    fetchAndRenderClusters();
  }
}

/* ------------------------------------------------------------------ */
/*  API helpers                                                        */
/* ------------------------------------------------------------------ */
async function api(path, opts) {
  const resp = await fetch(path, opts);
  if (!resp.ok) throw new Error('API ' + resp.status);
  return resp.json();
}

function clusterQueryParams() {
  const p = new URLSearchParams();
  if (filters.regions.length) p.set('region', filters.regions.join(','));
  if (filters.category) p.set('category', filters.category);
  if (filters.minSources > 0) p.set('min_sources', String(filters.minSources));
  if (filters.minSev > 1) p.set('min_sev', String(filters.minSev));
  if (filters.hideState) p.set('hide_state', '1');
  if (filters.sort) p.set('sort', filters.sort);
  p.set('limit', '100');
  return p;
}

async function fetchAndRenderClusters() {
  const boardList = $('#boardList');
  const loading = $('#boardLoading');
  if (loading) loading.classList.remove('hidden');

  try {
    const p = clusterQueryParams();
    const data = await api('/api/clusters?' + p.toString());
    clusters.clear();
    const items = data.items || data || [];
    for (const c of items) clusters.set(c.id, c);
    renderBoard();
  } catch (err) {
    renderBoardError(err.message);
  }
}

async function fetchClusterDetail(id) {
  return api('/api/clusters/' + id);
}

async function fetchBrief() {
  try {
    brief = await api('/api/brief');
  } catch {
    brief = null;
  }
  renderBrief();
}

async function fetchAlerts(type) {
  try {
    const data = await api('/api/alerts?type=' + encodeURIComponent(type));
    alerts.set(type, data.items || data || []);
  } catch {
    alerts.set(type, []);
  }
  renderAlerts();
}

async function fetchStatus() {
  try {
    appStatus = await api('/api/status');
    renderStatus();
  } catch { /* silent */ }
}

async function fetchSources() {
  const loading = $('#sourcesLoading');
  const errEl = $('#sourcesError');
  if (loading) loading.classList.remove('hidden');
  if (errEl) errEl.classList.add('hidden');

  try {
    const data = await api('/api/sources');
    sourcesData = data.items || data || [];
    renderSources();
  } catch (err) {
    if (errEl) { errEl.classList.remove('hidden'); errEl.textContent = 'Failed to load sources: ' + err.message; }
  } finally {
    if (loading) loading.classList.add('hidden');
  }
}

async function doSearch(q) {
  searchActive = true;
  try {
    const data = await api('/api/search?q=' + encodeURIComponent(q) + '&limit=50');
    clusters.clear();
    const items = data.items || data || [];
    for (const c of items) clusters.set(c.id, c);
    renderBoard();
    $('#boardTitle').textContent = 'Search: "' + q + '"';
  } catch (err) {
    renderBoardError('Search failed: ' + err.message);
  }
}

async function forcePoll(feedId) {
  try { await api('/api/feeds/' + feedId + '/poll', { method: 'POST' }); }
  catch { /* ignore */ }
}

async function toggleFeed(feedId, enabled) {
  try {
    await api('/api/feeds/' + feedId, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    });
    if (currentView === 'sources') fetchSources();
  } catch { /* ignore */ }
}

/* ------------------------------------------------------------------ */
/*  SSE                                                                */
/* ------------------------------------------------------------------ */
function connectSSE() {
  if (sse) { sse.close(); sse = null; }

  const dot = $('#sseDot');
  const badge = $('#reconnectBadge');
  dot.className = 'sse-dot connecting';
  dot.title = 'SSE connection: connecting';

  sse = new EventSource('/api/stream');

  sse.onopen = () => {
    sseConnected = true;
    dot.className = 'sse-dot';
    dot.title = 'SSE connection: connected';
    badge.classList.add('hidden');
  };

  sse.onerror = () => {
    sseConnected = false;
    dot.className = 'sse-dot disconnected';
    dot.title = 'SSE connection: disconnected';
    badge.classList.remove('hidden');
    // EventSource auto-reconnects
  };

  sse.addEventListener('cluster_new', (e) => {
    try {
      const c = JSON.parse(e.data);
      clusters.set(c.id, c);
      if (boardLocked) {
        pendingResort++;
        showUpdatePill();
      } else {
        renderBoard();
      }
    } catch { /* malformed */ }
  });

  sse.addEventListener('cluster_update', (e) => {
    try {
      const patch = JSON.parse(e.data);
      const existing = clusters.get(patch.id);
      if (existing) {
        Object.assign(existing, patch);
        if (boardLocked) {
          updateCardInPlace(existing);
          pendingResort++;
          showUpdatePill();
        } else {
          renderBoard();
        }
      }
    } catch { /* malformed */ }
  });

  sse.addEventListener('cluster_merged', (e) => {
    try {
      const { from, into } = JSON.parse(e.data);
      clusters.delete(from);
      if (boardLocked) {
        pendingResort++;
        showUpdatePill();
      } else {
        renderBoard();
      }
      if (expandedClusterId === from) collapseCard();
    } catch { /* malformed */ }
  });

  sse.addEventListener('breaking', (e) => {
    try {
      const c = JSON.parse(e.data);
      clusters.set(c.id, c);
      addTickerItem(c);
      if (notificationsEnabled && c.severity >= 4) sendNotification(c);
      if (!boardLocked) renderBoard();
    } catch { /* malformed */ }
  });

  sse.addEventListener('alert', (e) => {
    try {
      const a = JSON.parse(e.data);
      const type = alertTabType(a.type);
      const list = alerts.get(type) || [];
      list.unshift(a);
      alerts.set(type, list);
      if (type === activeAlertTab) renderAlerts();
    } catch { /* malformed */ }
  });

  sse.addEventListener('brief', (e) => {
    try {
      brief = JSON.parse(e.data);
      renderBrief();
    } catch { /* malformed */ }
  });

  sse.addEventListener('feed_health', (e) => {
    try {
      if (currentView === 'sources') fetchSources();
    } catch { /* ignore */ }
  });

  sse.addEventListener('status', (e) => {
    try {
      appStatus = JSON.parse(e.data);
      renderStatus();
    } catch { /* malformed */ }
  });

  sse.addEventListener('resync', () => {
    fetchAndRenderClusters();
    fetchBrief();
    fetchAlerts(activeAlertTab);
    fetchStatus();
  });
}

function alertTabType(rawType) {
  if (['nws', 'quake', 'cyber', 'gdacs'].includes(rawType)) return rawType;
  if (rawType === 'earthquake') return 'quake';
  return 'other';
}

/* ------------------------------------------------------------------ */
/*  Notifications                                                      */
/* ------------------------------------------------------------------ */
function sendNotification(cluster) {
  if (!('Notification' in window)) return;
  if (Notification.permission !== 'granted') return;
  try {
    const sev = severityName(cluster.severity);
    new Notification('SITREP: ' + sev + ' (' + cluster.severity + ')', {
      body: cluster.title || cluster.rep_title || '',
      tag: 'sitrep-' + cluster.id,
    });
  } catch { /* ignore */ }
}

async function requestNotificationPermission() {
  if (!('Notification' in window)) return false;
  if (Notification.permission === 'granted') return true;
  if (Notification.permission === 'denied') return false;
  const result = await Notification.requestPermission();
  return result === 'granted';
}

/* ------------------------------------------------------------------ */
/*  Render: Status                                                     */
/* ------------------------------------------------------------------ */
function renderStatus() {
  const s = appStatus;

  const llmPill = $('#llmPill');
  const llmVal = $('#llmValue');
  if (llmVal) llmVal.textContent = s.llm_state || '--';
  if (llmPill) {
    llmPill.className = 'status-pill ' + (s.llm_state || '');
  }

  const feedsVal = $('#feedsValue');
  if (feedsVal) {
    feedsVal.textContent = (s.feeds_ok != null ? s.feeds_ok : '--') + '/' + (s.feeds_total != null ? s.feeds_total : '--');
  }

  const budgetVal = $('#budgetValue');
  if (budgetVal) {
    const pct = s.budget_used != null ? Math.round(s.budget_used * 100) : '--';
    budgetVal.textContent = pct + '%';
  }

  const xVal = $('#xValue');
  const xPill = $('#xPill');
  if (xVal) {
    xVal.textContent = (s.x_state || '--') + ' ' + (s.x_posts_today != null ? s.x_posts_today : '?') + '/' + (s.x_post_cap != null ? s.x_post_cap : '?');
  }
  if (xPill) xPill.className = 'status-pill ' + (s.x_state || '');

  const ver = $('#footerVersion');
  if (ver && s.version) ver.textContent = 'v' + s.version;
}

/* ------------------------------------------------------------------ */
/*  Render: Board                                                      */
/* ------------------------------------------------------------------ */
function renderBoard() {
  const boardList = $('#boardList');
  if (!boardList) return;

  const loading = $('#boardLoading');
  if (loading) loading.classList.add('hidden');

  // Sort clusters
  let sorted = Array.from(clusters.values());

  // Client-side filter for hide_state and hide_x (supplement server-side)
  if (filters.hideState) {
    sorted = sorted.filter((c) => c.label !== 'STATE_MEDIA_ONLY');
  }
  if (filters.hideXOnly) {
    sorted = sorted.filter((c) => c.label !== 'X_ONLY');
  }

  if (sorted.length === 0) {
    boardList.replaceChildren();
    const empty = dom('div', 'empty-state', { text: searchActive ? 'No results found.' : 'No clusters match your filters.' });
    boardList.appendChild(empty);
    if (!searchActive) {
      $('#boardTitle').textContent = 'Clusters';
    }
    return;
  }

  if (!searchActive) {
    $('#boardTitle').textContent = 'Clusters (' + sorted.length + ')';
  }

  const frag = document.createDocumentFragment();
  for (const c of sorted) {
    frag.appendChild(buildCard(c));
  }
  boardList.replaceChildren(frag);
  pendingResort = 0;
  hideUpdatePill();
}

function renderBoardError(msg) {
  const boardList = $('#boardList');
  if (!boardList) return;
  const loading = $('#boardLoading');
  if (loading) loading.classList.add('hidden');
  boardList.replaceChildren();
  const err = dom('div', 'error-state', { text: msg || 'Failed to load clusters.' });
  boardList.appendChild(err);
}

function buildCard(c) {
  const card = dom('article', 'cluster-card ' + severityClass(c.severity), {
    'data-cid': String(c.id),
    tabindex: '0',
    role: 'article',
    'aria-label': severityName(c.severity) + ': ' + (c.title || ''),
  });
  if (expandedClusterId === c.id) card.classList.add('expanded');

  // Header: severity badge + label chip + unverified badge
  const header = dom('div', 'card-header');

  const sevBadge = dom('span', 'severity-badge ' + severityClass(c.severity));
  sevBadge.textContent = c.severity + ' ' + severityName(c.severity);
  header.appendChild(sevBadge);

  const pill = rankPillInfo(c.label, c.unverified_high);
  const labelEl = dom('span', 'label-chip ' + pill.cls, { text: pill.text });
  header.appendChild(labelEl);

  if (pill.badge) {
    const badge = dom('span', pill.badgeCls, { text: pill.badge });
    header.appendChild(badge);
  }

  card.appendChild(header);

  // Title
  const title = dom('h3', 'card-title', { text: c.title || c.rep_title || '(untitled)' });
  card.appendChild(title);

  // Corroboration (visually prominent)
  const corrWrap = dom('div', 'card-corroboration');
  const corrIndep = dom('span', 'corr-independent');
  corrIndep.textContent = (c.independent_count || 0) + ' independent';
  corrWrap.appendChild(corrIndep);
  const corrTotal = dom('span', 'corr-total');
  corrTotal.textContent = '/ ' + (c.member_count || 0) + ' reports';
  corrWrap.appendChild(corrTotal);
  if (c.x_count > 0) {
    const corrX = dom('span', 'corr-x');
    corrX.textContent = 'X: ' + c.x_count;
    corrWrap.appendChild(corrX);
  }
  card.appendChild(corrWrap);

  // Meta: region, country, category
  const meta = dom('div', 'card-meta');
  if (c.region || c.country) {
    const regionSpan = dom('span', 'card-region');
    const parts = [];
    if (c.region) parts.push(c.region);
    if (c.country) parts.push(c.country);
    regionSpan.textContent = parts.join(' / ');
    meta.appendChild(regionSpan);
  }
  if (c.category) {
    const catSpan = dom('span', 'card-category');
    catSpan.textContent = categoryDisplay(c.category);
    meta.appendChild(catSpan);
  }
  card.appendChild(meta);

  // Summary
  if (c.summary) {
    const summary = dom('p', 'card-summary', { text: c.summary });
    card.appendChild(summary);
  }

  // Footer: age + claims
  const footer = dom('div', 'card-footer');
  const age = dom('time', 'card-age', {
    'data-epoch': String(c.last_update_at || c.first_seen_at || 0),
    text: relativeTime(c.last_update_at || c.first_seen_at || 0),
  });
  footer.appendChild(age);

  if (c.claims_note) {
    const claims = dom('span', 'card-claims', { text: c.claims_note });
    footer.appendChild(claims);
  }
  card.appendChild(footer);

  // Detail container (populated on expand)
  if (expandedClusterId === c.id) {
    const detail = dom('div', 'card-detail');
    const detailLoading = dom('div', 'loading-state', { text: 'Loading details...' });
    detail.appendChild(detailLoading);
    card.appendChild(detail);
    loadCardDetail(c.id, detail);
  }

  // Click handler
  card.addEventListener('click', () => toggleCardExpand(c.id));
  card.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      toggleCardExpand(c.id);
    }
  });

  return card;
}

function updateCardInPlace(c) {
  const card = document.querySelector('[data-cid="' + c.id + '"]');
  if (!card) return;

  // Flash
  card.classList.remove('flash');
  void card.offsetWidth; // force reflow
  card.classList.add('flash');

  // Update severity badge
  const sevBadge = card.querySelector('.severity-badge');
  if (sevBadge) {
    sevBadge.className = 'severity-badge ' + severityClass(c.severity);
    sevBadge.textContent = c.severity + ' ' + severityName(c.severity);
  }

  // Update label
  const pill = rankPillInfo(c.label, c.unverified_high);
  const labelEl = card.querySelector('.label-chip');
  if (labelEl) {
    labelEl.className = 'label-chip ' + pill.cls;
    labelEl.textContent = pill.text;
  }

  // Update corroboration
  const corrIndep = card.querySelector('.corr-independent');
  if (corrIndep) corrIndep.textContent = (c.independent_count || 0) + ' independent';
  const corrTotal = card.querySelector('.corr-total');
  if (corrTotal) corrTotal.textContent = '/ ' + (c.member_count || 0) + ' reports';

  // Update summary
  const summary = card.querySelector('.card-summary');
  if (summary && c.summary) summary.textContent = c.summary;

  // Update age
  const age = card.querySelector('.card-age');
  if (age) {
    age.dataset.epoch = String(c.last_update_at || c.first_seen_at || 0);
    age.textContent = relativeTime(c.last_update_at || c.first_seen_at || 0);
  }
}

function toggleCardExpand(id) {
  if (expandedClusterId === id) {
    collapseCard();
  } else {
    expandedClusterId = id;
    boardLocked = true;
    renderBoard();
  }
}

function collapseCard() {
  expandedClusterId = null;
  boardLocked = isMouseOverBoard();
  renderBoard();
}

function isMouseOverBoard() {
  // Check via CSS hover would need a flag; use a simple approach
  return document.querySelector('.board-list:hover') !== null;
}

async function loadCardDetail(id, container) {
  try {
    const detail = await fetchClusterDetail(id);
    container.replaceChildren();
    renderCardDetail(detail, container);
  } catch (err) {
    container.replaceChildren();
    const errEl = dom('div', 'error-state', { text: 'Failed to load detail: ' + err.message });
    container.appendChild(errEl);
  }
}

function renderCardDetail(detail, container) {
  const members = detail.members || [];

  // Group by origin_key
  const groups = new Map();
  for (const m of members) {
    const key = m.origin_key || 'unknown';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(m);
  }

  for (const [originKey, memberList] of groups) {
    const group = dom('div', 'origin-group');

    const header = dom('div', 'origin-header');
    const keySpan = dom('span', '', { text: originKey });
    header.appendChild(keySpan);

    // Show tier of first member
    const firstMember = memberList[0];
    if (firstMember.tier) {
      const tierTag = dom('span', 'tier-tag', { text: 'T' + firstMember.tier });
      header.appendChild(tierTag);
    }
    if (firstMember.state_affiliated) {
      const stateTag = dom('span', 'state-tag', { text: 'State media' });
      header.appendChild(stateTag);
    }
    if (firstMember.class === 'x' || firstMember.class === 'x_official') {
      const xTag = dom('span', 'x-tag', { text: 'X' });
      header.appendChild(xTag);
    }

    group.appendChild(header);

    const list = dom('ul', 'origin-members');
    for (const m of memberList) {
      const li = dom('li', 'origin-member');

      if (m.url && isUrlSafe(m.url)) {
        const a = dom('a', '', {
          href: m.url,
          target: '_blank',
          rel: 'noopener noreferrer',
          text: m.title || m.url,
        });
        li.appendChild(a);
      } else {
        const span = dom('span', '', { text: m.title || '(no link)' });
        li.appendChild(span);
      }

      if (m.published_at) {
        const time = dom('time', 'origin-member-time', {
          'data-epoch': String(m.published_at),
          text: relativeTime(m.published_at),
        });
        li.appendChild(time);
      }

      list.appendChild(li);
    }
    group.appendChild(list);
    container.appendChild(group);
  }

  // Entities
  if (detail.entities && detail.entities.length > 0) {
    const entWrap = dom('div', 'detail-entities');
    for (const ent of detail.entities) {
      const tag = dom('span', 'entity-tag', { text: ent });
      entWrap.appendChild(tag);
    }
    container.appendChild(entWrap);
  }
}

/* ------------------------------------------------------------------ */
/*  Render: Ticker                                                     */
/* ------------------------------------------------------------------ */
function addTickerItem(cluster) {
  const now = Date.now() / 1000;
  // Prune items older than 60 min
  tickerItems = tickerItems.filter((t) => (now - (t.last_update_at || t.first_seen_at || 0)) < 3600);
  // Avoid duplicates
  if (!tickerItems.find((t) => t.id === cluster.id)) {
    tickerItems.unshift(cluster);
  }
  renderTicker();
}

function renderTicker() {
  const track = $('#tickerTrack');
  if (!track) return;
  const empty = $('#tickerEmpty');

  if (tickerItems.length === 0) {
    track.replaceChildren();
    const emptyEl = dom('span', 'ticker-empty', { text: 'No breaking events' });
    track.appendChild(emptyEl);
    track.style.animation = 'none';
    return;
  }

  // Build items
  const frag = document.createDocumentFragment();
  for (const c of tickerItems) {
    const item = dom('span', 'ticker-item', { tabindex: '0', 'data-cid': String(c.id) });

    const sev = dom('span', 'ticker-sev ' + severityClass(c.severity));
    sev.textContent = String(c.severity);
    item.appendChild(sev);

    const text = dom('span', '', { text: c.title || '' });
    item.appendChild(text);

    item.addEventListener('click', () => scrollToCard(c.id));
    item.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') scrollToCard(c.id);
    });

    frag.appendChild(item);
  }

  // Duplicate for seamless loop
  const dupFrag = frag.cloneNode(true);

  track.replaceChildren(frag, dupFrag);
  track.style.animation = '';
}

function scrollToCard(id) {
  const card = document.querySelector('[data-cid="' + id + '"]');
  if (card) {
    card.scrollIntoView({ behavior: 'smooth', block: 'center' });
    card.classList.remove('flash');
    void card.offsetWidth;
    card.classList.add('flash');
    card.focus();
  }
}

/* ------------------------------------------------------------------ */
/*  Render: Brief                                                      */
/* ------------------------------------------------------------------ */
function renderBrief() {
  const container = $('#briefContent');
  if (!container) return;

  const loading = $('#briefLoading');

  if (!brief || brief === null) {
    container.replaceChildren();
    const empty = dom('div', 'empty-state', { text: 'No brief available yet.' });
    container.appendChild(empty);
    return;
  }

  container.replaceChildren();

  // Headline
  if (brief.headline) {
    const headline = dom('h3', 'brief-headline', { text: brief.headline });
    container.appendChild(headline);
  }

  // Bullets
  if (brief.bullets && brief.bullets.length > 0) {
    const list = dom('ul', 'brief-bullets');
    for (const b of brief.bullets) {
      const li = dom('li', 'brief-bullet');

      const statusCls = 'bullet-status bullet-status-' + (b.status || 'stable');
      const status = dom('span', statusCls, { text: b.status || 'stable' });
      li.appendChild(status);

      const text = dom('span', '', { text: b.text || '' });
      text.style.cursor = b.cid ? 'pointer' : 'default';
      if (b.cid) {
        text.addEventListener('click', () => scrollToCard(b.cid));
      }
      li.appendChild(text);

      list.appendChild(li);
    }
    container.appendChild(list);
  }

  // Watch list
  if (brief.watch && brief.watch.length > 0) {
    const watchSection = dom('div', 'brief-watch');
    const watchTitle = dom('div', 'brief-watch-title', { text: 'Watch' });
    watchSection.appendChild(watchTitle);
    const watchList = dom('ul', 'brief-watch-list');
    for (const w of brief.watch) {
      const li = dom('li', 'brief-watch-item', { text: w });
      watchList.appendChild(li);
    }
    watchSection.appendChild(watchList);
    container.appendChild(watchSection);
  }

  // Caveats
  if (brief.caveats) {
    const caveats = dom('p', 'brief-caveats', { text: brief.caveats });
    container.appendChild(caveats);
  }

  // Timestamp
  if (brief.created_at) {
    const ts = dom('div', 'brief-timestamp');
    const d = new Date(brief.created_at * 1000);
    ts.textContent = 'As of ' + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    container.appendChild(ts);
  }
}

/* ------------------------------------------------------------------ */
/*  Render: Alerts                                                     */
/* ------------------------------------------------------------------ */
function renderAlerts() {
  const container = $('#alertContent');
  if (!container) return;

  const loading = $('#alertLoading');
  if (loading) loading.classList.add('hidden');

  const items = alerts.get(activeAlertTab) || [];

  if (items.length === 0) {
    container.replaceChildren();
    const empty = dom('div', 'empty-state', { text: 'No ' + activeAlertTab + ' alerts.' });
    container.appendChild(empty);
    return;
  }

  const frag = document.createDocumentFragment();
  for (const a of items) {
    frag.appendChild(buildAlertItem(a));
  }
  container.replaceChildren(frag);
}

function buildAlertItem(a) {
  const item = dom('div', 'alert-item');

  const header = dom('div', 'alert-item-header');
  const sev = dom('span', 'alert-sev ' + severityClass(a.severity));
  sev.textContent = String(a.severity);
  header.appendChild(sev);

  const titleEl = dom('span', 'alert-item-title');
  if (a.url && isUrlSafe(a.url)) {
    const link = dom('a', '', {
      href: a.url,
      target: '_blank',
      rel: 'noopener noreferrer',
      text: a.title || '',
    });
    titleEl.appendChild(link);
  } else {
    titleEl.textContent = a.title || '';
  }
  header.appendChild(titleEl);
  item.appendChild(header);

  // Type-specific fields
  const fields = a.fields || {};
  const fieldParts = [];

  if (a.type === 'quake' || a.type === 'earthquake') {
    if (fields.magnitude) fieldParts.push('M' + fields.magnitude);
    if (fields.place) fieldParts.push(fields.place);
    if (fields.depth_km) fieldParts.push('Depth: ' + fields.depth_km + 'km');
  } else if (a.type === 'nws') {
    if (fields.event) fieldParts.push(fields.event);
    if (fields.area) fieldParts.push(fields.area);
    if (fields.expires) fieldParts.push('Exp: ' + fields.expires);
  } else if (a.type === 'cyber') {
    if (fields.cve) fieldParts.push(fields.cve);
    if (fields.vendor) fieldParts.push(fields.vendor);
    if (fields.due_date) fieldParts.push('Due: ' + fields.due_date);
  } else {
    // Generic: show all fields
    for (const [k, v] of Object.entries(fields)) {
      if (typeof v === 'string' || typeof v === 'number') {
        fieldParts.push(k + ': ' + v);
      }
    }
  }

  if (fieldParts.length > 0) {
    const fieldsEl = dom('div', 'alert-item-fields', { text: fieldParts.join(' · ') });
    item.appendChild(fieldsEl);
  }

  if (a.at) {
    const time = dom('div', 'alert-item-time', {
      'data-epoch': String(a.at),
      text: relativeTime(a.at),
    });
    item.appendChild(time);
  }

  return item;
}

/* ------------------------------------------------------------------ */
/*  Render: Sources Health                                             */
/* ------------------------------------------------------------------ */
function renderSources() {
  const body = $('#sourcesBody');
  if (!body || !sourcesData) return;

  const loading = $('#sourcesLoading');
  if (loading) loading.classList.add('hidden');

  let data = [...sourcesData];

  // Filter stale/dormant only
  const staleOnly = $('#sourcesStaleOnly');
  if (staleOnly && staleOnly.checked) {
    data = data.filter((s) =>
      s.state === 'dormant' || s.state === 'backoff' || s.stale
    );
  }

  // Sort
  data.sort((a, b) => {
    let va = a[sourcesSortCol];
    let vb = b[sourcesSortCol];
    if (va == null) va = '';
    if (vb == null) vb = '';
    if (typeof va === 'number' && typeof vb === 'number') {
      return sourcesSortAsc ? va - vb : vb - va;
    }
    const sa = String(va).toLowerCase();
    const sb = String(vb).toLowerCase();
    const cmp = sa < sb ? -1 : sa > sb ? 1 : 0;
    return sourcesSortAsc ? cmp : -cmp;
  });

  const frag = document.createDocumentFragment();
  for (const s of data) {
    const tr = dom('tr');

    const tdName = dom('td', '', { text: s.name || s.id || '' });
    tr.appendChild(tdName);

    const tdTier = dom('td', '', { text: String(s.tier || '') });
    tr.appendChild(tdTier);

    const tdState = dom('td');
    if (s.state_affiliated) {
      const dot = dom('span', 'state-flag');
      dot.title = 'State-affiliated';
      tdState.appendChild(dot);
    }
    tr.appendChild(tdState);

    const tdInterval = dom('td', '', { text: s.interval_s ? Math.round(s.interval_s) + 's' : '' });
    tr.appendChild(tdInterval);

    const tdLastOk = dom('td', '', { text: s.last_ok_at ? relativeTime(s.last_ok_at) : 'never' });
    tr.appendChild(tdLastOk);

    const tdUptime = dom('td', '', { text: s.uptime_7d != null ? Math.round(s.uptime_7d * 100) + '%' : '--' });
    tr.appendChild(tdUptime);

    const tdItems = dom('td', '', { text: s.items_per_day != null ? String(s.items_per_day) : '--' });
    tr.appendChild(tdItems);

    const tdP95 = dom('td', '', { text: s.p95_latency_ms != null ? String(s.p95_latency_ms) : '--' });
    tr.appendChild(tdP95);

    const tdFeedState = dom('td');
    const stateLabel = s.stale ? 'stale' : (s.state || 'active');
    const stateSpan = dom('span', 'source-state source-state-' + stateLabel, { text: stateLabel });
    tdFeedState.appendChild(stateSpan);
    tr.appendChild(tdFeedState);

    const tdActions = dom('td');
    if (s.feed_id) {
      const pollBtn = dom('button', 'source-action-btn', { text: 'Poll', type: 'button' });
      pollBtn.addEventListener('click', (e) => { e.stopPropagation(); forcePoll(s.feed_id); });
      tdActions.appendChild(pollBtn);

      const toggleBtn = dom('button', 'source-action-btn', {
        text: s.enabled === false ? 'Enable' : 'Disable',
        type: 'button',
      });
      toggleBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        toggleFeed(s.feed_id, s.enabled === false);
      });
      tdActions.appendChild(toggleBtn);
    }
    tr.appendChild(tdActions);

    frag.appendChild(tr);
  }

  body.replaceChildren(frag);
}

/* ------------------------------------------------------------------ */
/*  Update Pill                                                        */
/* ------------------------------------------------------------------ */
function showUpdatePill() {
  const pill = $('#updatePill');
  if (!pill) return;
  pill.textContent = pendingResort + ' update' + (pendingResort === 1 ? '' : 's') + ' — click to re-sort';
  pill.classList.remove('hidden');
}

function hideUpdatePill() {
  const pill = $('#updatePill');
  if (pill) pill.classList.add('hidden');
  pendingResort = 0;
}

/* ------------------------------------------------------------------ */
/*  View Switching                                                     */
/* ------------------------------------------------------------------ */
function showDashboard() {
  currentView = 'dashboard';
  $('#mainView').classList.remove('hidden');
  $('#sourcesView').classList.add('hidden');
}

function showSources() {
  currentView = 'sources';
  $('#mainView').classList.add('hidden');
  $('#sourcesView').classList.remove('hidden');
  fetchSources();
}

/* ------------------------------------------------------------------ */
/*  Live Age Updates                                                   */
/* ------------------------------------------------------------------ */
function updateAllAges() {
  const els = document.querySelectorAll('[data-epoch]');
  for (const el of els) {
    const epoch = parseInt(el.dataset.epoch, 10);
    if (epoch > 0) {
      el.textContent = relativeTime(epoch);
    }
  }
}

/* ------------------------------------------------------------------ */
/*  Region Chips Builder                                               */
/* ------------------------------------------------------------------ */
function buildRegionChips() {
  const container = $('#regionChips');
  if (!container) return;
  for (const r of REGIONS) {
    const chip = dom('button', 'chip', { 'data-region': r, type: 'button', text: r });
    chip.addEventListener('click', () => {
      chip.classList.toggle('active');
      onFilterChange();
    });
    container.appendChild(chip);
  }
}

/* ------------------------------------------------------------------ */
/*  Initialization                                                     */
/* ------------------------------------------------------------------ */
function init() {
  // Build region chips
  buildRegionChips();

  // Load saved filters, merge with hash
  const saved = loadFilters();
  const hashFilters = hashToFilters(window.location.hash);

  if (hashFilters.view === 'sources') {
    filters = saved || defaultFilters();
    showSources();
  } else {
    // Hash takes precedence if it has non-default values
    const hashHasValues = hashFilters.regions.length > 0 || hashFilters.category ||
      hashFilters.minSources > 0 || hashFilters.minSev > 1 ||
      hashFilters.hideState || hashFilters.hideXOnly ||
      hashFilters.sort !== 'rank' || hashFilters.q;
    filters = hashHasValues ? hashFilters : (saved || defaultFilters());
    writeFiltersToUI(filters);
    syncFiltersToHash();
    fetchAndRenderClusters();
  }

  // Notification pref
  notificationsEnabled = loadNotifyPref();
  const notifyCheck = $('#notifyCheck');
  if (notifyCheck) {
    notifyCheck.checked = notificationsEnabled;
  }

  // Fetch initial data
  fetchStatus();
  fetchBrief();
  fetchAlerts(activeAlertTab);

  // Connect SSE
  connectSSE();

  // Relative time updater (every 30s)
  ageUpdateTimer = setInterval(updateAllAges, 30000);

  // Event listeners: filters
  $('#categorySelect').addEventListener('change', onFilterChange);
  $('#minSourcesInput').addEventListener('change', onFilterChange);
  $('#minSevSelect').addEventListener('change', onFilterChange);
  $('#hideStateCheck').addEventListener('change', onFilterChange);
  $('#hideXCheck').addEventListener('change', onFilterChange);

  // Sort buttons
  $$('#sortButtons .sort-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      $$('#sortButtons .sort-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      onFilterChange();
    });
  });

  // Search: debounced
  $('#searchInput').addEventListener('input', (e) => {
    clearTimeout(searchDebounceTimer);
    searchDebounceTimer = setTimeout(() => {
      const q = e.target.value.trim();
      filters.q = q;
      saveFilters(filters);
      syncFiltersToHash();
      if (q) {
        doSearch(q);
      } else {
        searchActive = false;
        fetchAndRenderClusters();
      }
    }, 250);
  });

  // Escape to clear search or collapse card
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (expandedClusterId !== null) {
        collapseCard();
      } else if ($('#searchInput').value) {
        $('#searchInput').value = '';
        filters.q = '';
        searchActive = false;
        saveFilters(filters);
        syncFiltersToHash();
        fetchAndRenderClusters();
      }
    }
  });

  // Board hover tracking
  const boardList = $('#boardList');
  boardList.addEventListener('mouseenter', () => {
    boardLocked = true;
  });
  boardList.addEventListener('mouseleave', () => {
    if (expandedClusterId === null) {
      boardLocked = false;
      if (pendingResort > 0) renderBoard();
    }
  });

  // Update pill click
  $('#updatePill').addEventListener('click', () => {
    boardLocked = false;
    renderBoard();
  });

  // Alert tabs
  $$('.alert-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      $$('.alert-tab').forEach((t) => {
        t.classList.remove('active');
        t.setAttribute('aria-selected', 'false');
      });
      tab.classList.add('active');
      tab.setAttribute('aria-selected', 'true');
      activeAlertTab = tab.dataset.type;
      fetchAlerts(activeAlertTab);
    });
  });

  // Notification toggle
  if (notifyCheck) {
    notifyCheck.addEventListener('change', async () => {
      if (notifyCheck.checked) {
        const granted = await requestNotificationPermission();
        notificationsEnabled = granted;
        notifyCheck.checked = granted;
      } else {
        notificationsEnabled = false;
      }
      saveNotifyPref(notificationsEnabled);
    });
  }

  // Hash change (back/forward navigation)
  window.addEventListener('hashchange', onHashChange);

  // Sources view: sort headers
  $$('.sources-table th[data-col]').forEach((th) => {
    th.addEventListener('click', () => {
      const col = th.dataset.col;
      if (col === 'actions') return;
      if (sourcesSortCol === col) {
        sourcesSortAsc = !sourcesSortAsc;
      } else {
        sourcesSortCol = col;
        sourcesSortAsc = true;
      }
      $$('.sources-table th').forEach((h) => h.classList.remove('sorted'));
      th.classList.add('sorted');
      renderSources();
    });
  });

  // Sources stale filter
  const staleCheck = $('#sourcesStaleOnly');
  if (staleCheck) staleCheck.addEventListener('change', renderSources);

  // Sources back link
  const sourcesBack = $('#sourcesBack');
  if (sourcesBack) {
    sourcesBack.addEventListener('click', (e) => {
      e.preventDefault();
      window.location.hash = '';
      showDashboard();
    });
  }

  // Footer source health link
  const sourcesLink = $('#sourcesLink');
  if (sourcesLink) {
    sourcesLink.addEventListener('click', (e) => {
      e.preventDefault();
      window.location.hash = '#/sources';
    });
  }
}

document.addEventListener('DOMContentLoaded', init);

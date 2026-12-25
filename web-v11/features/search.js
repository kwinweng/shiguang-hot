'use strict';
(function () {
/**
 * 顶部搜索：纯前端匹配本期已上站的标题、摘要与来源（不含全文正文）。
 * 不为每条再写 AI 摘要。挂到 #search-panel。
 * 约定：window.Rebang.register('search', mount)。
 */
const HINT = '输入关键词，搜索本期标题、摘要与来源（不含全文正文）。';
const PLACEHOLDER = '搜索本期标题、摘要或来源';
const BATCH_SIZE = 20;
const INDEX_TIMEOUT_MS = 10000;

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function normalize(value) {
  return String(value || '').toLowerCase();
}

function fieldsOf(entry) {
  return [
    entry.title,
    entry.summary,
    entry.source_name,
    entry.display_title,
    entry.display_summary,
    entry.translation_title,
    entry.translation_summary,
    entry.original_title,
    entry.original_summary,
    entry.translation && entry.translation.title,
    entry.translation && entry.translation.summary,
  ].filter((value) => value != null && value !== '');
}

function match(entry, query) {
  const needle = normalize(query).trim();
  if (!needle) return false;
  return fieldsOf(entry).some((value) => normalize(value).includes(needle));
}

const L = typeof module !== 'undefined' && module.exports ? require('../lib.js') : window.RebangLib;
function getQW() {
  if (typeof module !== 'undefined' && module.exports) {
    try { return require('./quick_watch.js'); } catch { return null; }
  }
  return typeof window !== 'undefined' ? (window.RebangQuickWatch || null) : null;
}
function webSnapshot(entry) {
  if (!L || !L.isWebNews(entry) || entry.translation || !entry.translated) return entry;
  return {...entry, translation: {title: entry.translation_title, summary: entry.translation_summary, summary_source: entry.summary_source}};
}
function webCard(entry) {
  return L && L.isWebNews(entry) ? L.display(webSnapshot(entry)) : null;
}

function normalizeFilters(raw) {
  const f = raw && typeof raw === 'object' ? raw : {};
  const scope = typeof f.scope === 'string' ? f.scope.trim() : '';
  const source = typeof f.source === 'string' ? f.source.trim() : '';
  const dateRaw = typeof f.date === 'string' ? f.date.trim() : 'all';
  const date = (dateRaw === 'today' || dateRaw === '7d' || dateRaw === '30d') ? dateRaw : 'all';
  return { scope, source, date };
}

function hasActiveFilter(filters) {
  const f = normalizeFilters(filters);
  return Boolean(f.scope || f.source || f.date !== 'all');
}

function hasActiveQueryOrFilter(query, filters) {
  return Boolean(normalize(query).trim() || hasActiveFilter(filters));
}

function entrySourceKey(entry) {
  if (!entry || typeof entry !== 'object') return '';
  if (typeof entry.source_id === 'string' && entry.source_id.trim()) return entry.source_id.trim();
  if (typeof entry.source_name === 'string' && entry.source_name.trim()) return entry.source_name.trim();
  return '';
}

function entryPubMs(entry) {
  if (!entry || typeof entry !== 'object') return -Infinity;
  const ms = typeof entry._pubMs === 'number' ? entry._pubMs : (L ? L.parseUtcMs(entry.published_at) : NaN);
  return Number.isFinite(ms) ? ms : -Infinity;
}

function prepareEntry(entry) {
  const snap = webSnapshot(entry);
  if (!snap || typeof snap !== 'object') return snap;
  return {
    ...snap,
    _scope: L ? L.searchScopeOf(snap) : '',
    _sourceKey: entrySourceKey(snap),
    _bjDate: L ? L.beijingDateKey(snap.published_at) : '',
    _pubMs: L ? L.parseUtcMs(snap.published_at) : NaN,
  };
}

function scopeLabelOf(scope) {
  if (!scope) return '';
  const all = [
    ...((L && L.SEARCH_PLATFORM_SCOPES) || [
      { value: 'post:telegram', label: '电报' },
      { value: 'post:x', label: '推特' },
      { value: 'post:blog', label: '博客' },
      { value: 'post:jike', label: '即刻' },
      { value: 'post:weibo', label: '微博' },
      { value: 'post:wechat', label: '公众号' },
      { value: 'post:youtube', label: '油管' },
    ]),
    ...((L && L.SEARCH_CHANNEL_SCOPES) || [
      { value: 'news:current', label: '时事' },
      { value: 'news:finance', label: '财经' },
      { value: 'news:tech-ai', label: '科技与 AI' },
      { value: 'news:digital', label: '数码' },
      { value: 'news:tools', label: '工具与项目' },
    ]),
  ];
  const hit = all.find((x) => x.value === scope);
  return hit ? hit.label : '';
}

function collectSources(entries, scope) {
  const wantedScope = typeof scope === 'string' ? scope.trim() : '';
  const byId = new Map();
  for (const entry of entries || []) {
    if (!entry || webCard(entry)?.held) continue;
    const entryScope = entry._scope !== undefined ? entry._scope : (L ? L.searchScopeOf(entry) : '');
    if (wantedScope && entryScope !== wantedScope) continue;
    const id = entry._sourceKey !== undefined ? entry._sourceKey : entrySourceKey(entry);
    if (!id || byId.has(id)) continue;
    const baseLabel = (typeof entry.source_name === 'string' && entry.source_name.trim()) || id;
    byId.set(id, { id, baseLabel, scope: entryScope });
  }
  const nameCounts = new Map();
  for (const s of byId.values()) {
    const key = s.baseLabel.toLowerCase();
    nameCounts.set(key, (nameCounts.get(key) || 0) + 1);
  }
  return [...byId.values()]
    .map((s) => {
      const dup = (nameCounts.get(s.baseLabel.toLowerCase()) || 0) > 1;
      const suffix = dup ? scopeLabelOf(s.scope) : '';
      return { id: s.id, label: suffix ? `${s.baseLabel}（${suffix}）` : s.baseLabel };
    })
    .sort((a, b) => a.label.localeCompare(b.label, 'zh-CN'));
}

function search(entries, query, filters, now) {
  const needle = normalize(query).trim();
  const f = normalizeFilters(filters);
  const filtered = hasActiveFilter(f);
  if (!needle && !filtered) return [];
  const dateBounds = f.date !== 'all' && L ? L.beijingDateRangeBounds(f.date, now) : null;
  const matched = [];
  for (const entry of entries || []) {
    if (!entry || webCard(entry)?.held) continue;
    if (f.scope) {
      const entryScope = entry._scope !== undefined ? entry._scope : (L ? L.searchScopeOf(entry) : '');
      if (entryScope !== f.scope) continue;
    }
    if (f.source) {
      const sourceKey = entry._sourceKey !== undefined ? entry._sourceKey : entrySourceKey(entry);
      if (sourceKey !== f.source) continue;
    }
    if (f.date !== 'all') {
      const dayKey = entry._bjDate !== undefined ? entry._bjDate : (L ? L.beijingDateKey(entry.published_at) : '');
      if (!dayKey || !dateBounds || dayKey < dateBounds.min || dayKey > dateBounds.max) continue;
    }
    if (needle && !match(entry, needle)) continue;
    matched.push(entry);
  }
  // 纯筛选（无关键词）按 published_at 倒序展示；缺失或非法日期沉底，同时间保原序
  if (!needle && matched.length > 1) {
    matched.sort((a, b) => {
      const ma = entryPubMs(a);
      const mb = entryPubMs(b);
      if (ma === mb) return 0;
      return mb - ma;
    });
  }
  return matched;
}

function displayTitle(entry) {
  const card = webCard(entry);
  if (card) return card.title;
  return entry.display_title || (entry.translated && entry.translation && entry.translation.title)
    || entry.translation_title || entry.title || entry.summary || '';
}

function displaySummary(entry) {
  const card = webCard(entry);
  if (card) return card.summary;
  if (entry.display_summary) return entry.display_summary;
  if (entry.translated && entry.translation && entry.translation.summary) return entry.translation.summary;
  return entry.translation_summary || entry.summary || '';
}

/** 命中词品牌蓝加粗：先转义，再按不分大小写的原文位置包 <mark>，不改动文字本身 */
function highlight(text, query) {
  const raw = String(text || '');
  const needle = normalize(query).trim();
  if (!needle) return esc(raw);
  const lower = raw.toLowerCase();
  let out = '', at = 0;
  for (let i = lower.indexOf(needle); i >= 0; i = lower.indexOf(needle, at)) {
    out += esc(raw.slice(at, i)) + `<mark>${esc(raw.slice(i, i + needle.length))}</mark>`;
    at = i + needle.length;
  }
  return out + esc(raw.slice(at));
}

function sourceLine(entry) {
  const when = L && entry.published_at ? L.fmtWhen(entry.published_at) : '';
  return [entry.source_name, when].filter(Boolean).join(' · ');
}

function imageUrl(entry) {
  if (entry.image && typeof entry.image === 'object') return entry.image.url || '';
  return typeof entry.image === 'string' ? entry.image : '';
}

function register(name, mountFn) {
  const root = typeof window !== 'undefined' ? window : globalThis;
  root.Rebang = root.Rebang || {};
  if (typeof root.Rebang.register === 'function') {
    root.Rebang.register(name, mountFn);
    return;
  }
  root.Rebang._queue = root.Rebang._queue || [];
  root.Rebang._queue.push([name, mountFn]);
}

async function readIndexResult(ctx, publication) {
  if (ctx && Array.isArray(ctx.entries)) return { entries: ctx.entries, loaded: true, loadFailed: false };
  const dataBase = (ctx && ctx.dataBase) || 'data';
  const fn = (ctx && ctx.fetch) || fetch;
  if (ctx?.publicationId && !publication) return { entries: null, loaded: false, loadFailed: true };
  const url = `${dataBase}/search-index.json${publication ? '?publication=' + encodeURIComponent(publication) : ''}`;
  const explicitTimeout = Number(ctx?.indexTimeoutMs) > 0;
  const timeoutMs = explicitTimeout ? Number(ctx.indexTimeoutMs) : INDEX_TIMEOUT_MS;
  const ctl = typeof AbortController !== 'undefined' && timeoutMs > 0 ? new AbortController() : null;
  const fetchOpts = {};
  if (publication) fetchOpts.cache = 'no-store';
  if (ctl) fetchOpts.signal = ctl.signal;
  let timer = null;
  try {
    const req = Promise.resolve(fn(url, Object.keys(fetchOpts).length ? fetchOpts : undefined));
    const res = timeoutMs > 0
      ? await Promise.race([
          req,
          new Promise((_, reject) => {
            timer = setTimeout(() => {
              if (ctl) ctl.abort();
              const err = new Error('search-index timeout');
              err.name = 'TimeoutError';
              reject(err);
            }, timeoutMs);
            if (!explicitTimeout && timer && typeof timer.unref === 'function') timer.unref();
          }),
        ])
      : await req;
    if (!res || !res.ok) return { entries: null, loaded: false, loadFailed: true };
    const payload = await res.json();
    if (publication && (payload?.schema !== 'rebang.search-index/1' || payload.publication_id !== publication)) {
      return { entries: null, loaded: false, loadFailed: true };
    }
    return Array.isArray(payload?.entries)
      ? { entries: payload.entries, loaded: true, loadFailed: false }
      : { entries: null, loaded: false, loadFailed: true };
  } catch {
    return { entries: null, loaded: false, loadFailed: true };
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function readIndex(ctx, publication) {
  return (await readIndexResult(ctx, publication)).entries;
}

async function loadIndex(ctx) {
  return (await readIndex(ctx, ctx?.publicationId?.())) ?? [];
}

function scopeOptionsHTML() {
  const channels = (L && L.SEARCH_CHANNEL_SCOPES) || [
    { value: 'news:current', label: '时事' },
    { value: 'news:finance', label: '财经' },
    { value: 'news:tech-ai', label: '科技与 AI' },
    { value: 'news:digital', label: '数码' },
    { value: 'news:tools', label: '工具与项目' },
  ];
  const platforms = (L && L.SEARCH_PLATFORM_SCOPES) || [
    { value: 'post:telegram', label: '电报' },
    { value: 'post:x', label: '推特' },
    { value: 'post:blog', label: '博客' },
    { value: 'post:jike', label: '即刻' },
    { value: 'post:weibo', label: '微博' },
    { value: 'post:wechat', label: '公众号' },
    { value: 'post:youtube', label: '油管' },
  ];
  const chOpts = channels.map((c) => `<option value="${esc(c.value)}">${esc(c.label)}</option>`).join('');
  const plOpts = platforms.map((p) => `<option value="${esc(p.value)}">${esc(p.label)}</option>`).join('');
  return `<option value="">全部范围</option><optgroup label="新闻频道">${chOpts}</optgroup><optgroup label="博主平台">${plOpts}</optgroup>`;
}

function dateOptionsHTML() {
  const opts = (L && L.SEARCH_DATE_OPTIONS) || [
    { value: 'all', label: '全部日期' },
    { value: 'today', label: '今天' },
    { value: '7d', label: '近 7 天' },
    { value: '30d', label: '近 30 天' },
  ];
  return opts.map((o) => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join('');
}

function mount(el, ctx) {
  if (!el) return { query: async () => [] };
  const openItem = (ctx && ctx.openItem) || function () {};
  const storage = ctx && Object.prototype.hasOwnProperty.call(ctx, 'storage') ? ctx.storage : undefined;
  let entries = [];
  let entryIds = new Set();
  let filters = normalizeFilters();
  el.classList.add('overlay', 'rebang-search');
  el.innerHTML = `
    <div class="search-bar">
      <input id="q" data-search-input type="search" placeholder="${esc(PLACEHOLDER)}" autocomplete="off">
      <button class="cancel" type="button" data-search-close>取消</button>
    </div>
    <div class="search-filters" data-search-filters role="group" aria-label="筛选条件">
      <select class="sf-select" data-search-scope aria-label="范围">${scopeOptionsHTML()}</select>
      <select class="sf-select" data-search-source aria-label="来源"><option value="">全部来源</option></select>
      <select class="sf-select" data-search-date aria-label="日期">${dateOptionsHTML()}</select>
      <button class="sf-reset" type="button" data-search-reset hidden>重置筛选</button>
      <button class="sf-watch" type="button" data-search-watch hidden aria-pressed="false">+ 追后续</button>
    </div>
    <div class="sub">
      <div class="list" data-search-list></div>
      <div><button class="more-btn" type="button" data-search-more hidden></button></div>
    </div>`;
  const input = el.querySelector('[data-search-input]');
  const scopeSelect = el.querySelector('[data-search-scope]');
  const sourceSelect = el.querySelector('[data-search-source]');
  const dateSelect = el.querySelector('[data-search-date]');
  const resetBtn = el.querySelector('[data-search-reset]');
  const watchBtn = el.querySelector('[data-search-watch]');
  const listEl = el.querySelector('[data-search-list]');
  const closeBtn = el.querySelector('[data-search-close]');
  const moreBtn = el.querySelector('[data-search-more]');
  let hits = [];
  let shown = 0;
  let shownQuery = '';
  let index = null;

  function currentIndexState() {
    return {
      loading: Boolean(index && index.loading),
      loaded: Boolean(index && index.loaded),
      loadFailed: Boolean(index && index.loadFailed),
      entries,
    };
  }

  function syncWatchButton() {
    if (!watchBtn) return;
    const QW = getQW();
    const q = QW ? QW.normalizeTopicQuery(input.value) : String(input.value || '').trim();
    if (!QW || !q) {
      watchBtn.hidden = true;
      return;
    }
    const watched = QW.hasWatchTopic(q, filters.scope, storage);
    watchBtn.hidden = false;
    watchBtn.textContent = watched ? '已关注' : '+ 追后续';
    if (typeof watchBtn.setAttribute === 'function') watchBtn.setAttribute('aria-pressed', watched ? 'true' : 'false');
    if (watchBtn.classList && typeof watchBtn.classList.toggle === 'function') watchBtn.classList.toggle('is-watched', watched);
  }

  function syncFilterControls() {
    if (scopeSelect) {
      scopeSelect.value = filters.scope;
      if (scopeSelect.dataset) scopeSelect.dataset.active = filters.scope ? '1' : '0';
    }
    if (sourceSelect) {
      sourceSelect.value = filters.source;
      if (sourceSelect.dataset) sourceSelect.dataset.active = filters.source ? '1' : '0';
    }
    if (dateSelect) {
      dateSelect.value = filters.date;
      if (dateSelect.dataset) dateSelect.dataset.active = filters.date !== 'all' ? '1' : '0';
    }
    if (resetBtn) resetBtn.hidden = !hasActiveFilter(filters);
    syncWatchButton();
  }

  function populateSources({ resetMissing = false } = {}) {
    const sources = collectSources(entries, filters.scope);
    const hasSelected = Boolean(filters.source) && sources.some((s) => s.id === filters.source);
    if (filters.source && !hasSelected && resetMissing) {
      filters.source = '';
    }
    if (sourceSelect) {
      let opts = '<option value="">全部来源</option>' +
        sources.map((s) => `<option value="${esc(s.id)}">${esc(s.label)}</option>`).join('');
      if (filters.source && !hasSelected) {
        opts += `<option value="${esc(filters.source)}">${esc(filters.source)}</option>`;
      }
      sourceSelect.innerHTML = opts;
      sourceSelect.value = filters.source;
    }
  }

  function resetFiltersState() {
    filters = normalizeFilters();
    populateSources({ resetMissing: true });
    syncFilterControls();
  }

  function setFilters(nextFilters, { runAfter = true } = {}) {
    const next = normalizeFilters({ ...filters, ...(nextFilters || {}) });
    const scopeChanged = next.scope !== filters.scope;
    filters = next;
    populateSources({ resetMissing: scopeChanged && !(nextFilters && Object.prototype.hasOwnProperty.call(nextFilters, 'source') && nextFilters.source) });
    syncFilterControls();
    if (!index && hasActiveQueryOrFilter(input.value, filters)) ensureIndex();
    return runAfter ? run() : hits;
  }

  function resolveNow() {
    return typeof ctx?.now === 'function' ? ctx.now() : ctx?.now;
  }

  function recentStateOf(id) {
    if (index && index.loadFailed) return 'network_error';
    if (!index || index.loading || !index.loaded) return 'unknown';
    return entryIds.has(id) ? 'live' : 'archived';
  }

  function recentItemState(state, previewOnly) {
    if (state === 'network_error') return 'network_error';
    if (state === 'unknown') return 'checking';
    if (state === 'archived') return 'off_shelf';
    if (previewOnly) return 'preview_only';
    return 'in_site';
  }

  function recentMetaLine(rec) {
    const when = L && (rec.viewed_at || rec.published_at) ? L.fmtWhen(rec.viewed_at || rec.published_at, ctx?.now) : '';
    return [rec.source_name, when].filter(Boolean).join(' · ');
  }

  function recentRowHTML(rec, state) {
    const safeUrl = L ? L.strictHttpUrl(rec.url) : '';
    const previewOnly = Boolean(rec.preview_only || (L && L.isPreviewBlog(rec)));
    const archived = state === 'archived';
    const netErr = state === 'network_error';
    const itemState = recentItemState(state, previewOnly);
    const unavail = archived && !safeUrl;
    const showExt = Boolean(safeUrl && (archived || previewOnly));
    const extLabel = archived ? '本期已下架 · 打开原文' : '仅预览 · 去原文';
    const showInSite = state === 'live' && !previewOnly;
    const titleText = rec.title || rec.source_name || rec.id;
    const metaText = recentMetaLine(rec);
    return `<div class="recent-row${archived ? ' is-archived' : ''}${unavail ? ' is-unavail' : ''}${netErr ? ' is-net-error' : ''}" data-recent-row="${esc(rec.id)}" data-recent-state="${esc(state)}" data-item-state="${esc(itemState)}" data-recent-preview="${previewOnly ? '1' : '0'}" data-recent-has-url="${safeUrl ? '1' : '0'}">` +
      `<button type="button" class="recent-open" data-recent-open="${esc(rec.id)}"${archived ? ' aria-disabled="true"' : ''}>` +
        `<span class="recent-title">${esc(titleText)}</span>` +
        `<span class="recent-meta">` +
          `${metaText ? `<span class="recent-src">${esc(metaText)}</span>` : ''}` +
          `<span class="tag recent-live-tag" data-recent-live-tag${showInSite ? '' : ' hidden'}>站内读</span>` +
          `${previewOnly ? '<span class="tag recent-tag">仅预览 · 去原文</span>' : ''}` +
          `<span class="tag recent-arch-tag" data-recent-archived-tag${archived ? '' : ' hidden'}>本期已下架</span>` +
          `<span class="recent-unavail" data-recent-unavail${unavail ? '' : ' hidden'}>链接不可用</span>` +
        `</span>` +
      `</button>` +
      `<div class="recent-acts">` +
        `<button type="button" class="recent-retry" data-recent-retry="${esc(rec.id)}"${netErr ? '' : ' hidden'}>暂时没连上 · 重试</button>` +
        `${safeUrl ? `<a class="recent-ext" data-recent-ext href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer"${showExt ? '' : ' hidden'}>${extLabel}</a>` : ''}` +
        `<button type="button" class="recent-del" data-recent-del="${esc(rec.id)}" aria-label="从最近看过删除：${esc(titleText)}">${L ? L.icon('close') : '×'}</button>` +
      `</div>` +
    `</div>`;
  }

  function renderRecent(records, {preserveScroll = false} = {}) {
    const prevScroll = preserveScroll && listEl.parentElement ? listEl.parentElement.scrollTop : 0;
    const maxN = L ? L.RECENT_MAX_ENTRIES : 50;
    const QW = getQW();
    const watchHtml = QW ? QW.watchSectionHTML(QW.loadWatchTopics(storage), currentIndexState()) : '';
    if (!records.length) {
      listEl.innerHTML = `${watchHtml}<div class="recent-empty" data-recent-empty><p class="muted" data-search-hint>${esc(HINT)}</p><p class="recent-empty-note">打开文章或博主帖后会记在这里（最多 ${maxN} 篇，只存本机）。</p></div>`;
    } else {
      const titleCls = L ? L.shClass('最近看过') : 'sh-off';
      listEl.innerHTML = `${watchHtml}<section class="recent-sec" data-recent-section aria-label="最近看过">` +
        `<div class="recent-head">` +
          `<div class="recent-head-l">${L ? L.icon('history', '', 'recent-ico') : ''}<h2 class="${titleCls}" data-recent-title>最近看过</h2><span class="recent-cnt" data-recent-count>（${records.length}/${maxN}）</span></div>` +
          `<button type="button" class="recent-clear" data-recent-clear aria-label="清空最近看过">${L ? L.icon('clear') : ''}<span>清空</span></button>` +
        `</div>` +
        `<div class="recent-list" data-recent-list>${records.map((rec) => recentRowHTML(rec, recentStateOf(rec.id))).join('')}</div>` +
      `</section>`;
    }
    if (listEl.parentElement) listEl.parentElement.scrollTop = preserveScroll ? prevScroll : 0;
  }

  function patchWatchCounts() {
    if (hasActiveQueryOrFilter(input.value, filters)) return;
    if (typeof listEl.querySelectorAll !== 'function') return;
    const QW = getQW();
    if (!QW) return;
    const topics = QW.loadWatchTopics(storage);
    if (!topics.length) return;
    const byId = new Map(topics.map((t) => [t.id, t]));
    const idxState = currentIndexState();
    const rows = listEl.querySelectorAll('[data-watch-row]');
    for (const row of rows) {
      const id = row.getAttribute('data-watch-row');
      const topic = byId.get(id);
      const badge = row.querySelector('[data-watch-new]');
      if (!topic || !badge) continue;
      if (idxState.loadFailed) {
        badge.className = 'watch-badge is-err';
        badge.textContent = '暂未连上';
        badge.removeAttribute('data-watch-new-count');
      } else if (idxState.loading || !idxState.loaded) {
        badge.className = 'watch-badge is-checking';
        badge.textContent = '检查中';
        badge.removeAttribute('data-watch-new-count');
      } else {
        const stat = QW.countWatchNew(topic, entries);
        badge.className = stat.newCount > 0 ? 'watch-badge is-has-new' : 'watch-badge';
        badge.textContent = stat.newCount > 0 ? `新增 ${stat.newCount} 条` : '0 新增';
        badge.setAttribute('data-watch-new-count', String(stat.newCount));
      }
    }
  }

  /** 索引异步加载完成时原地 patch 在架/已下架/网络异常标记与关注单新增计数：绝不重建列表、不归零滚动条、不抢走焦点 */
  function patchRecentAvailability() {
    if (hasActiveQueryOrFilter(input.value, filters)) return;
    patchWatchCounts();
    if (typeof listEl.querySelectorAll !== 'function') return;
    const rows = listEl.querySelectorAll('[data-recent-row]');
    for (const row of rows) {
      const id = row.getAttribute('data-recent-row');
      const state = recentStateOf(id);
      const archived = state === 'archived';
      const netErr = state === 'network_error';
      const hasUrl = row.getAttribute('data-recent-has-url') === '1';
      const previewOnly = row.getAttribute('data-recent-preview') === '1';
      const unavail = archived && !hasUrl;
      const itemState = recentItemState(state, previewOnly);
      row.setAttribute('data-recent-state', state);
      row.setAttribute('data-item-state', itemState);
      row.classList.toggle('is-archived', archived);
      row.classList.toggle('is-unavail', unavail);
      row.classList.toggle('is-net-error', netErr);
      const openBtn = row.querySelector('[data-recent-open]');
      if (openBtn) {
        if (archived) openBtn.setAttribute('aria-disabled', 'true');
        else openBtn.removeAttribute('aria-disabled');
      }
      const liveTag = row.querySelector('[data-recent-live-tag]');
      if (liveTag) liveTag.hidden = !(state === 'live' && !previewOnly);
      const archTag = row.querySelector('[data-recent-archived-tag]');
      if (archTag) archTag.hidden = !archived;
      const unavailEl = row.querySelector('[data-recent-unavail]');
      if (unavailEl) unavailEl.hidden = !unavail;
      const retryBtn = row.querySelector('[data-recent-retry]');
      if (retryBtn) retryBtn.hidden = !netErr;
      const extLink = row.querySelector('[data-recent-ext]');
      if (extLink) {
        extLink.hidden = !(hasUrl && (archived || previewOnly));
        extLink.textContent = archived ? '本期已下架 · 打开原文' : '仅预览 · 去原文';
      }
    }
  }

  function appendBatch() {
    if (shown >= hits.length) return;
    const next = Math.min(shown + BATCH_SIZE, hits.length);
    listEl.insertAdjacentHTML('beforeend', hits.slice(shown, next).map((entry) => {
      const img = imageUrl(entry);
      const summary = displaySummary(entry);
      // 结果卡：16/600 标题，命中词品牌蓝加粗，下面一行「来源 · 时间」（DESIGN 第 5 节）
      return `<article class="row-item search-hit${img ? '' : ' noimg'}" data-item-id="${esc(entry.id)}" data-search-hit="${esc(entry.id)}" role="button" tabindex="0">
        ${img ? `<img src="${esc(img)}" alt="" loading="lazy" decoding="async">` : ''}
        <div>
          <h3>${highlight(displayTitle(entry), shownQuery)}</h3>
          ${summary ? `<p class="excerpt">${highlight(summary, shownQuery)}</p>` : ''}
          <div class="src">${esc(sourceLine(entry))}</div>
        </div>
      </article>`;
    }).join(''));
    shown = next;
    const remaining = hits.length - shown;
    moreBtn.hidden = remaining === 0;
    moreBtn.textContent = remaining ? `显示更多（还有 ${remaining} 条）` : '';
  }

  function render(query, results, loading = false, loadFailed = false) {
    hits = results;
    shown = 0;
    shownQuery = query;
    moreBtn.hidden = true;
    const active = hasActiveQueryOrFilter(query, filters);
    const filtered = hasActiveFilter(filters);
    el.dataset.searchQuery = query;
    el.dataset.searchCount = String(hits.length);
    el.dataset.searchFiltered = filtered ? '1' : '0';
    syncFilterControls();
    if (!active) {
      const recent = L ? L.loadRecent(storage) : [];
      renderRecent(recent);
      return hits;
    } else if (loading) {
      listEl.innerHTML = '<p class="muted" data-search-loading>正在加载搜索索引…</p>';
    } else if (loadFailed) {
      const retryBtn = '<button type="button" class="btn-pri" data-search-retry>重试</button>';
      const resetFilterBtn = filtered ? '<button type="button" class="btn-sec" data-search-clear>重置筛选</button>' : '';
      const actions = resetFilterBtn ? `<div class="empty-acts">${retryBtn}${resetFilterBtn}</div>` : retryBtn;
      const empty = L ? L.emptyStateHTML('error', '搜索索引没加载出来', '请检查网络后点击重试，或稍后再试。',
        actions, 'data-search-empty data-search-error')
        : `<div class="empty-state" data-search-empty data-search-error><h3>搜索索引没加载出来</h3><p>请检查网络后点击重试，或稍后再试。</p>${actions}</div>`;
      listEl.innerHTML = `<p class="sr-only" role="status">搜索索引加载失败，请点击重试。</p>${empty}`;
    } else if (!hits.length) {
      const desc = filtered ? '换个关键词，或放宽筛选条件再试。' : '换个关键词，或者缩短一点再试。';
      const btnLabel = filtered ? '重置筛选' : '清空重新搜';
      const empty = L ? L.emptyStateHTML('search', '没找到相关内容', desc,
        `<button type="button" class="btn-sec" data-search-clear>${btnLabel}</button>`, 'data-search-empty') : '';
      const status = query ? `没有找到「${esc(query)}」。` : '当前筛选条件下没有找到内容。';
      listEl.innerHTML = `<p class="sr-only" role="status">${status}</p>${empty}`;
    } else {
      // 分区标题：数黑体 15「找到 N 条」，N 品牌蓝
      listEl.innerHTML = `<div class="search-sect"><h2 class="sh" data-search-count>找到 <b>${hits.length}</b> 条</h2><span class="rule" aria-hidden="true"></span></div>`;
      appendBatch();
    }
    if (listEl.parentElement) listEl.parentElement.scrollTop = 0;
    return hits;
  }

  function run() {
    const query = input.value.trim();
    if (!hasActiveQueryOrFilter(query, filters)) return render('', []);
    // 索引下载完成后会自动按当前关键词与筛选重新计算。
    if (index?.loading) return render(query, [], true, false);
    if (index && index.loadFailed) return render(query, [], false, true);
    return render(query, search(entries, query, filters, resolveNow()), false, false);
  }

  const canOpen = () => typeof ctx?.canOpenSearch !== 'function' || ctx.canOpenSearch();

  function focusInputIfUnfocused() {
    if (!el.classList.contains('on') || !canOpen()) return;
    if (typeof document !== 'undefined' && document.activeElement && typeof el.contains === 'function' && el.contains(document.activeElement)) return;
    input.focus();
  }

  function open() {
    if (!canOpen()) return;
    if (el.classList.contains('on')) { ensureIndex(); focusInputIfUnfocused(); return; }
    ctx?.cancelSearchOpen?.();
    el.classList.add('on');
    input.value = '';
    resetFiltersState();
    render('', []);
    ensureIndex();
    setTimeout(focusInputIfUnfocused, 50);
  }

  function close() {
    ctx?.cancelSearchOpen?.();
    el.classList.remove('on');
    input.value = '';
    resetFiltersState();
    render('', []);
  }

  function syncRecent() {
    if (!el.classList.contains('on') || hasActiveQueryOrFilter(input.value, filters)) return;
    const recent = L ? L.loadRecent(storage) : [];
    renderRecent(recent, {preserveScroll: true});
  }

  input.addEventListener('input', () => {
    ctx?.cancelSearchOpen?.();
    if (!index && hasActiveQueryOrFilter(input.value, filters)) ensureIndex();
    run();
  });
  if (scopeSelect) {
    scopeSelect.addEventListener('change', () => {
      ctx?.cancelSearchOpen?.();
      filters.scope = typeof scopeSelect.value === 'string' ? scopeSelect.value.trim() : '';
      populateSources({ resetMissing: true });
      syncFilterControls();
      if (!index && hasActiveQueryOrFilter(input.value, filters)) ensureIndex();
      run();
    });
  }
  if (sourceSelect) {
    sourceSelect.addEventListener('change', () => {
      ctx?.cancelSearchOpen?.();
      filters.source = typeof sourceSelect.value === 'string' ? sourceSelect.value.trim() : '';
      syncFilterControls();
      if (!index && hasActiveQueryOrFilter(input.value, filters)) ensureIndex();
      run();
    });
  }
  if (dateSelect) {
    dateSelect.addEventListener('change', () => {
      ctx?.cancelSearchOpen?.();
      filters.date = normalizeFilters({ date: dateSelect.value }).date;
      syncFilterControls();
      if (!index && hasActiveQueryOrFilter(input.value, filters)) ensureIndex();
      run();
    });
  }
  if (resetBtn) {
    resetBtn.addEventListener('click', () => {
      ctx?.cancelSearchOpen?.();
      resetFiltersState();
      run();
      input.focus();
    });
  }
  if (watchBtn) {
    watchBtn.addEventListener('click', () => {
      const QW = getQW();
      if (!QW) return;
      const q = QW.normalizeTopicQuery(input.value);
      if (!q) return;
      const scope = filters.scope || '';
      const id = QW.topicKey(q, scope);
      if (QW.hasWatchTopic(q, scope, storage)) {
        const res = QW.removeWatchTopic(id, storage);
        if (!res.ok) {
          ctx?.toast?.('没有保存成功');
          return;
        }
        syncWatchButton();
        ctx?.toast?.(`已移出关注单：${q}`);
        return;
      }
      const res = QW.addWatchTopic(q, {
        scope,
        entries: index && index.loaded ? entries : null,
        now: resolveNow(),
        storage,
      });
      if (!res.ok) {
        ctx?.toast?.(res.reason === 'limit' ? `关注单已满（最多 ${QW.WATCH_MAX_TOPICS} 个）` : '没有保存成功');
        return;
      }
      syncWatchButton();
      ctx?.toast?.(`已加入关注单：${res.item.q}`);
    });
  }
  closeBtn.addEventListener('click', close);
  moreBtn.addEventListener('click', appendBatch);
  listEl.addEventListener('click', (event) => {
    if (event.target.closest('[data-search-retry]')) { ensureIndex(); return; }
    if (event.target.closest('[data-search-clear]')) { input.value = ''; resetFiltersState(); run(); input.focus(); return; }
    const delWatchBtn = event.target.closest('[data-watch-del]');
    if (delWatchBtn) {
      const QW = getQW();
      if (!QW) return;
      const id = delWatchBtn.getAttribute('data-watch-del');
      const res = QW.removeWatchTopic(id, storage);
      if (!res.ok) {
        ctx?.toast?.('没有保存成功');
        return;
      }
      const recent = L ? L.loadRecent(storage) : [];
      renderRecent(recent, { preserveScroll: true });
      syncWatchButton();
      return;
    }
    const openWatchBtn = event.target.closest('[data-watch-open]');
    if (openWatchBtn) {
      const QW = getQW();
      if (!QW) return;
      const id = openWatchBtn.getAttribute('data-watch-open');
      const topic = QW.loadWatchTopics(storage).find((t) => t.id === id);
      if (!topic) return;
      if (index && index.loaded) {
        const seenRes = QW.markWatchTopicSeen(id, entries, { now: resolveNow(), storage });
        if (!seenRes.ok) ctx?.toast?.('没有保存成功');
      }
      input.value = topic.q;
      filters = normalizeFilters({ scope: topic.scope || '', source: '', date: 'all' });
      populateSources({ resetMissing: false });
      syncFilterControls();
      if (!index || (!index.loaded && !index.loading)) {
        const ready = ensureIndex();
        if (ready && typeof ready.then === 'function') {
          ready.then(() => {
            if (index && index.loaded) QW.markWatchTopicSeen(id, entries, { now: resolveNow(), storage });
          });
        }
      }
      run();
      return;
    }
    const clearRecentBtn = event.target.closest('[data-recent-clear]');
    if (clearRecentBtn) {
      if (!L) return;
      const res = L.clearRecent(storage);
      if (!res.ok) {
        ctx?.toast?.('没有保存成功');
        return;
      }
      renderRecent([], {preserveScroll: false});
      input.focus();
      return;
    }
    const delRecentBtn = event.target.closest('[data-recent-del]');
    if (delRecentBtn) {
      if (!L) return;
      const id = delRecentBtn.getAttribute('data-recent-del');
      const allDel = typeof listEl.querySelectorAll === 'function' ? [...listEl.querySelectorAll('[data-recent-del]')] : [];
      const prevIdx = allDel.indexOf(delRecentBtn);
      const res = L.deleteRecent(id, storage);
      if (!res.ok) {
        ctx?.toast?.('没有保存成功');
        return;
      }
      renderRecent(res.list, {preserveScroll: true});
      if (!res.list.length) {
        input.focus();
      } else if (typeof listEl.querySelectorAll === 'function') {
        const nextBtns = listEl.querySelectorAll('[data-recent-del]');
        const target = nextBtns[Math.min(Math.max(0, prevIdx), nextBtns.length - 1)];
        target?.focus?.();
      }
      return;
    }
    if (event.target.closest('[data-recent-retry]')) {
      ensureIndex();
      return;
    }
    if (event.target.closest('[data-recent-ext]')) return;
    const recentOpen = event.target.closest('[data-recent-open]');
    if (recentOpen) {
      if (recentOpen.getAttribute('aria-disabled') === 'true' || recentOpen.disabled) return;
      const id = recentOpen.getAttribute('data-recent-open');
      if (!id) return;
      // 沿用 search.js 原顺序：先 openItem(id, {fromSearch: true}) 再移除 .on，绝不先调 close()
      openItem(id, {fromSearch: true});
      el.classList.remove('on');
      return;
    }
    const row = event.target.closest('[data-item-id]');
    if (!row) return;
    const item = entries.find((it) => it.id === row.getAttribute('data-item-id'));
    if (item) {
      // 不清空搜索词和结果：详情里返回时外壳会把搜索层连同结果、滚动位置一起恢复
      const results = hits;
      const ids = [...new Set(results.map(entry => entry.id).filter(Boolean))];
      openItem(item, {fromSearch: true, searchNav: ids.length > 1 ? {ids, isCurrent: () => hits === results} : null});
      el.classList.remove('on');
    }
  });

  const button = (ctx && ctx.searchButton) || (typeof document !== 'undefined' && document.getElementById('btnSearch'));
  if (button && !button.dataset.rebangSearchBound) {
    button.dataset.rebangSearchBound = '1';
    button.addEventListener('click', open);
  }

  function ensureIndex() {
    const publication = ctx?.publicationId?.();
    const version = ctx?.searchVersion?.() ?? publication;
    if (index && index.version === version && (index.loading || index.loaded)) return index.ready;

    const current = index = {version, loading: true, loaded: false, loadFailed: false};
    entries = [];
    entryIds = new Set();
    if (hasActiveQueryOrFilter(input.value, filters)) run();
    else patchRecentAvailability();
    current.ready = readIndexResult(ctx, publication)
      .then((res) => ({ ...res, entries: res.entries ? res.entries.map(prepareEntry) : null }))
      .catch(() => ({ entries: null, loaded: false, loadFailed: true }))
      .then((res) => {
        if (index !== current) return [];
        current.loading = false;
        current.loaded = res.loaded;  // 合法空索引也算已加载；失败、缺文件与错版均可重试
        current.loadFailed = res.loadFailed;
        entries = res.entries ?? [];
        entryIds = new Set(entries.filter((entry) => entry && entry.id && !webCard(entry)?.held).map((entry) => entry.id));
        populateSources({ resetMissing: false });
        if (hasActiveQueryOrFilter(input.value, filters)) run();
        else patchRecentAvailability();
        return entries;
      });
    return current.ready;
  }

  render('', []);
  return {
    open, close, run, syncRecent, patchRecentAvailability, ensureIndex,
    getIndexState: () => currentIndexState(),
    refresh: () => index ? ensureIndex() : Promise.resolve([]),
    query: (text, nextFilters) => {
      input.value = text == null ? '' : String(text);
      if (nextFilters !== undefined) setFilters(nextFilters, { runAfter: false });
      if (hasActiveQueryOrFilter(input.value, filters)) ensureIndex();
      return run();
    },
    setFilters: (nextFilters) => setFilters(nextFilters, { runAfter: true }),
    resetFilters: () => { resetFiltersState(); return run(); },
    getFilters: () => ({ ...filters }),
    getItem: (id) => entries.find((it) => it.id === id) || null,
    get ready() { return index?.ready ?? Promise.resolve([]); },
    HINT, PLACEHOLDER,
  };
}

const api = {
  match, search, fieldsOf, normalize, normalizeFilters, hasActiveFilter, hasActiveQueryOrFilter,
  prepareEntry, collectSources, mount, loadIndex, HINT, PLACEHOLDER, displayTitle, highlight,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = api;
}
if (typeof window !== 'undefined') {
  window.RebangSearch = api;
  register('search', mount);
}

})();

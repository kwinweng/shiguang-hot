'use strict';
(function () {
/**
 * 顶部搜索：纯前端匹配已上站的标题、说明、来源名，以及推文/条目的译文和原文。
 * 不为每条再写 AI 摘要。挂到 #search-panel。
 * 约定：window.Rebang.register('search', mount)。
 */
const HINT = '输入关键词，搜索标题、说明、来源，或推文的译文和原文。';
const PLACEHOLDER = '搜索标题、说明或来源';
const BATCH_SIZE = 20;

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
function webSnapshot(entry) {
  if (!L || !L.isWebNews(entry) || entry.translation || !entry.translated) return entry;
  return {...entry, translation: {title: entry.translation_title, summary: entry.translation_summary, summary_source: entry.summary_source}};
}
function webCard(entry) {
  return L && L.isWebNews(entry) ? L.display(webSnapshot(entry)) : null;
}

function search(entries, query) {
  const needle = normalize(query).trim();
  if (!needle) return [];
  return (entries || []).filter((entry) => !webCard(entry)?.held && match(entry, needle));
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

async function readIndex(ctx, publication) {
  if (ctx && Array.isArray(ctx.entries)) return ctx.entries;
  const dataBase = (ctx && ctx.dataBase) || 'data';
  const fn = (ctx && ctx.fetch) || fetch;
  if (ctx?.publicationId && !publication) return null;
  const url = `${dataBase}/search-index.json${publication ? '?publication=' + encodeURIComponent(publication) : ''}`;
  const res = await fn(url, publication ? {cache: 'no-store'} : undefined);
  if (!res || !res.ok) return null;
  const payload = await res.json();
  if (publication && (payload?.schema !== 'rebang.search-index/1' || payload.publication_id !== publication)) return null;
  return Array.isArray(payload?.entries) ? payload.entries : null;
}

async function loadIndex(ctx) {
  return (await readIndex(ctx, ctx?.publicationId?.())) ?? [];
}

function mount(el, ctx) {
  if (!el) return { query: async () => [] };
  const openItem = (ctx && ctx.openItem) || function () {};
  let entries = [];
  el.classList.add('overlay', 'rebang-search');
  el.innerHTML = `
    <div class="search-bar">
      <input id="q" data-search-input type="search" placeholder="${esc(PLACEHOLDER)}" autocomplete="off">
      <button class="cancel" type="button" data-search-close>取消</button>
    </div>
    <div class="sub">
      <div class="list" data-search-list></div>
      <div><button class="more-btn" type="button" data-search-more hidden></button></div>
    </div>`;
  const input = el.querySelector('[data-search-input]');
  const listEl = el.querySelector('[data-search-list]');
  const closeBtn = el.querySelector('[data-search-close]');
  const moreBtn = el.querySelector('[data-search-more]');
  let hits = [];
  let shown = 0;

  function appendBatch() {
    if (shown >= hits.length) return;
    const next = Math.min(shown + BATCH_SIZE, hits.length);
    listEl.insertAdjacentHTML('beforeend', hits.slice(shown, next).map((entry) => {
      const img = imageUrl(entry);
      const summary = displaySummary(entry);
      return `<article class="row-item${img ? '' : ' noimg'}" data-item-id="${esc(entry.id)}" data-search-hit="${esc(entry.id)}" role="button" tabindex="0">
        ${img ? `<img src="${esc(img)}" alt="" loading="lazy" decoding="async">` : ''}
        <div>
          <div class="src">${esc(entry.source_name || '')}</div>
          <h3>${esc(displayTitle(entry))}</h3>
          ${summary ? `<p class="excerpt">${esc(summary)}</p>` : ''}
        </div>
      </article>`;
    }).join(''));
    shown = next;
    const remaining = hits.length - shown;
    moreBtn.hidden = remaining === 0;
    moreBtn.textContent = remaining ? `显示更多（还有 ${remaining} 条）` : '';
  }

  function render(query, results, loading = false) {
    hits = results;
    shown = 0;
    moreBtn.hidden = true;
    el.dataset.searchQuery = query;
    el.dataset.searchCount = String(hits.length);
    if (!query) {
      listEl.innerHTML = `<p class="muted" data-search-hint>${esc(HINT)}</p>`;
    } else if (loading) {
      listEl.innerHTML = '<p class="muted" data-search-loading>正在加载搜索索引…</p>';
    } else if (!hits.length) {
      listEl.innerHTML = `<p class="muted" data-search-empty>没有找到「${esc(query)}」。</p>`;
    } else {
      listEl.innerHTML = '';
      appendBatch();
    }
    listEl.parentElement.scrollTop = 0;
    return hits;
  }

  let index = null;

  function run() {
    const query = input.value.trim();
    // 索引下载完成后会自动按当前输入重新搜索。
    return index?.loading ? render(query, [], true) : render(query, search(entries, query));
  }

  const canOpen = () => typeof ctx?.canOpenSearch !== 'function' || ctx.canOpenSearch();

  function open() {
    if (!canOpen()) return;
    if (el.classList.contains('on')) { ensureIndex(); input.focus(); return; }
    ctx?.cancelSearchOpen?.();
    el.classList.add('on');
    input.value = '';
    ensureIndex();
    render('', []);
    setTimeout(() => { if (el.classList.contains('on') && canOpen()) input.focus(); }, 50);
  }

  function close() {
    ctx?.cancelSearchOpen?.();
    el.classList.remove('on');
    input.value = '';
    render('', []);
  }

  input.addEventListener('input', () => {
    ctx?.cancelSearchOpen?.();
    if (!index && input.value.trim()) ensureIndex();
    run();
  });
  closeBtn.addEventListener('click', close);
  moreBtn.addEventListener('click', appendBatch);
  listEl.addEventListener('click', (event) => {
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

    const current = index = {version, loading: true, loaded: false};
    entries = [];
    run();
    current.ready = readIndex(ctx, publication).then(list => list?.map(webSnapshot)).catch(() => null).then(list => {
      if (index !== current) return [];
      current.loading = false;
      current.loaded = list != null;  // 合法空索引也算已加载；失败和错版可以重试
      entries = list ?? [];
      run();
      return entries;
    });
    return current.ready;
  }

  render('', []);
  return {
    open, close, run,
    refresh: () => index ? ensureIndex() : Promise.resolve([]),
    query: (text) => { input.value = text; if (input.value.trim()) ensureIndex(); return run(); },
    getItem: (id) => entries.find((it) => it.id === id) || null,
    get ready() { return index?.ready ?? Promise.resolve([]); },
    HINT, PLACEHOLDER,
  };
}

const api = { match, search, fieldsOf, normalize, mount, loadIndex, HINT, PLACEHOLDER, displayTitle };

if (typeof module !== 'undefined' && module.exports) {
  module.exports = api;
}
if (typeof window !== 'undefined') {
  window.RebangSearch = api;
  register('search', mount);
}

})();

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
  const storage = ctx && Object.prototype.hasOwnProperty.call(ctx, 'storage') ? ctx.storage : undefined;
  let entries = [];
  let entryIds = new Set();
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
  let shownQuery = '';
  let index = null;

  function recentStateOf(id) {
    if (!index || index.loading || !index.loaded) return 'unknown';
    return entryIds.has(id) ? 'live' : 'archived';
  }

  function recentMetaLine(rec) {
    const when = L && (rec.viewed_at || rec.published_at) ? L.fmtWhen(rec.viewed_at || rec.published_at, ctx?.now) : '';
    return [rec.source_name, when].filter(Boolean).join(' · ');
  }

  function recentRowHTML(rec, state) {
    const safeUrl = L ? L.strictHttpUrl(rec.url) : '';
    const previewOnly = Boolean(rec.preview_only || (L && L.isPreviewBlog(rec)));
    const archived = state === 'archived';
    const unavail = archived && !safeUrl;
    const showExt = Boolean(safeUrl && (archived || previewOnly));
    const extLabel = archived ? '打开原文' : '读原文';
    const titleText = rec.title || rec.source_name || rec.id;
    const metaText = recentMetaLine(rec);
    return `<div class="recent-row${archived ? ' is-archived' : ''}${unavail ? ' is-unavail' : ''}" data-recent-row="${esc(rec.id)}" data-recent-state="${esc(state)}" data-recent-preview="${previewOnly ? '1' : '0'}" data-recent-has-url="${safeUrl ? '1' : '0'}">` +
      `<button type="button" class="recent-open" data-recent-open="${esc(rec.id)}"${archived ? ' aria-disabled="true"' : ''}>` +
        `<span class="recent-title">${esc(titleText)}</span>` +
        `<span class="recent-meta">` +
          `${metaText ? `<span class="recent-src">${esc(metaText)}</span>` : ''}` +
          `${previewOnly ? '<span class="tag recent-tag">仅预览</span>' : ''}` +
          `<span class="tag recent-arch-tag" data-recent-archived-tag${archived ? '' : ' hidden'}>已归档</span>` +
          `<span class="recent-unavail" data-recent-unavail${unavail ? '' : ' hidden'}>链接不可用</span>` +
        `</span>` +
      `</button>` +
      `<div class="recent-acts">` +
        `${safeUrl ? `<a class="recent-ext" data-recent-ext href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer"${showExt ? '' : ' hidden'}>${extLabel}</a>` : ''}` +
        `<button type="button" class="recent-del" data-recent-del="${esc(rec.id)}" aria-label="从最近看过删除：${esc(titleText)}">${L ? L.icon('close') : '×'}</button>` +
      `</div>` +
    `</div>`;
  }

  function renderRecent(records, {preserveScroll = false} = {}) {
    const prevScroll = preserveScroll && listEl.parentElement ? listEl.parentElement.scrollTop : 0;
    const maxN = L ? L.RECENT_MAX_ENTRIES : 50;
    if (!records.length) {
      listEl.innerHTML = `<div class="recent-empty" data-recent-empty><p class="muted" data-search-hint>${esc(HINT)}</p><p class="recent-empty-note">打开文章或博主帖后会记在这里（最多 ${maxN} 篇，只存本机）。</p></div>`;
    } else {
      const titleCls = L ? L.shClass('最近看过') : 'sh-off';
      listEl.innerHTML = `<section class="recent-sec" data-recent-section aria-label="最近看过">` +
        `<div class="recent-head">` +
          `<div class="recent-head-l">${L ? L.icon('history', '', 'recent-ico') : ''}<h2 class="${titleCls}" data-recent-title>最近看过</h2><span class="recent-cnt" data-recent-count>（${records.length}/${maxN}）</span></div>` +
          `<button type="button" class="recent-clear" data-recent-clear aria-label="清空最近看过">${L ? L.icon('clear') : ''}<span>清空</span></button>` +
        `</div>` +
        `<div class="recent-list" data-recent-list>${records.map((rec) => recentRowHTML(rec, recentStateOf(rec.id))).join('')}</div>` +
      `</section>`;
    }
    if (listEl.parentElement) listEl.parentElement.scrollTop = preserveScroll ? prevScroll : 0;
  }

  /** 索引异步加载完成时原地 patch 在架/已归档标记：绝不重建列表、不归零滚动条、不抢走焦点 */
  function patchRecentAvailability() {
    if (input.value.trim()) return;
    if (typeof listEl.querySelectorAll !== 'function') return;
    const rows = listEl.querySelectorAll('[data-recent-row]');
    for (const row of rows) {
      const id = row.getAttribute('data-recent-row');
      const state = recentStateOf(id);
      const archived = state === 'archived';
      const hasUrl = row.getAttribute('data-recent-has-url') === '1';
      const previewOnly = row.getAttribute('data-recent-preview') === '1';
      const unavail = archived && !hasUrl;
      row.setAttribute('data-recent-state', state);
      row.classList.toggle('is-archived', archived);
      row.classList.toggle('is-unavail', unavail);
      const openBtn = row.querySelector('[data-recent-open]');
      if (openBtn) {
        if (archived) openBtn.setAttribute('aria-disabled', 'true');
        else openBtn.removeAttribute('aria-disabled');
      }
      const archTag = row.querySelector('[data-recent-archived-tag]');
      if (archTag) archTag.hidden = !archived;
      const unavailEl = row.querySelector('[data-recent-unavail]');
      if (unavailEl) unavailEl.hidden = !unavail;
      const extLink = row.querySelector('[data-recent-ext]');
      if (extLink) {
        extLink.hidden = !(hasUrl && (archived || previewOnly));
        extLink.textContent = archived ? '打开原文' : '读原文';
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

  function render(query, results, loading = false) {
    hits = results;
    shown = 0;
    shownQuery = query;
    moreBtn.hidden = true;
    el.dataset.searchQuery = query;
    el.dataset.searchCount = String(hits.length);
    if (!query) {
      const recent = L ? L.loadRecent(storage) : [];
      renderRecent(recent);
      return hits;
    } else if (loading) {
      listEl.innerHTML = '<p class="muted" data-search-loading>正在加载搜索索引…</p>';
    } else if (!hits.length) {
      const empty = L ? L.emptyStateHTML('search', '没找到相关内容', '换个关键词，或者缩短一点再试。',
        '<button type="button" class="btn-sec" data-search-clear>清空重新搜</button>', 'data-search-empty') : '';
      listEl.innerHTML = `<p class="sr-only" role="status">没有找到「${esc(query)}」。</p>${empty}`;
    } else {
      // 分区标题：数黑体 15「找到 N 条」，N 品牌蓝
      listEl.innerHTML = `<div class="search-sect"><h2 class="sh" data-search-count>找到 <b>${hits.length}</b> 条</h2><span class="rule" aria-hidden="true"></span></div>`;
      appendBatch();
    }
    listEl.parentElement.scrollTop = 0;
    return hits;
  }

  function run() {
    const query = input.value.trim();
    // 索引下载完成后会自动按当前输入重新搜索。
    return index?.loading ? render(query, [], true) : render(query, search(entries, query));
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
    render('', []);
    ensureIndex();
    setTimeout(focusInputIfUnfocused, 50);
  }

  function close() {
    ctx?.cancelSearchOpen?.();
    el.classList.remove('on');
    input.value = '';
    render('', []);
  }

  function syncRecent() {
    if (!el.classList.contains('on') || input.value.trim()) return;
    const recent = L ? L.loadRecent(storage) : [];
    renderRecent(recent, {preserveScroll: true});
  }

  input.addEventListener('input', () => {
    ctx?.cancelSearchOpen?.();
    if (!index && input.value.trim()) ensureIndex();
    run();
  });
  closeBtn.addEventListener('click', close);
  moreBtn.addEventListener('click', appendBatch);
  listEl.addEventListener('click', (event) => {
    if (event.target.closest('[data-search-clear]')) { input.value = ''; run(); input.focus(); return; }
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

    const current = index = {version, loading: true, loaded: false};
    entries = [];
    entryIds = new Set();
    if (input.value.trim()) run();
    else patchRecentAvailability();
    current.ready = readIndex(ctx, publication).then(list => list?.map(webSnapshot)).catch(() => null).then(list => {
      if (index !== current) return [];
      current.loading = false;
      current.loaded = list != null;  // 合法空索引也算已加载；失败和错版可以重试
      entries = list ?? [];
      entryIds = new Set(entries.filter((entry) => entry && entry.id && !webCard(entry)?.held).map((entry) => entry.id));
      if (input.value.trim()) run();
      else patchRecentAvailability();
      return entries;
    });
    return current.ready;
  }

  render('', []);
  return {
    open, close, run, syncRecent, patchRecentAvailability,
    refresh: () => index ? ensureIndex() : Promise.resolve([]),
    query: (text) => { input.value = text; if (input.value.trim()) ensureIndex(); return run(); },
    getItem: (id) => entries.find((it) => it.id === id) || null,
    get ready() { return index?.ready ?? Promise.resolve([]); },
    HINT, PLACEHOLDER,
  };
}

const api = { match, search, fieldsOf, normalize, mount, loadIndex, HINT, PLACEHOLDER, displayTitle, highlight };

if (typeof module !== 'undefined' && module.exports) {
  module.exports = api;
}
if (typeof window !== 'undefined') {
  window.RebangSearch = api;
  register('search', mount);
}

})();

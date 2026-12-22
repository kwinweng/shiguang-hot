'use strict';
(function () {
/**
 * 收藏：只在详情页提供按钮，记录存在本机 localStorage，键为条目 id。
 * 挂到 #view-favorites。换设备或清理数据会消失。
 * 约定：window.Rebang.register('favorites', mount)；详情页调用 attachButton(slot, item, ctx)。
 */
const STORAGE_KEY = 'rebang.favorites.v1';
const DEVICE_NOTE = '在阅读页点收藏按钮（或按 S 键），也可长按列表卡片菜单收藏。记录只存在这台设备的浏览器里，换手机或清理数据会消失。';
const EMPTY_TITLE = '还没有收藏';
const EMPTY_TEXT = '打开任意文章点击收藏按钮（或按 S 键），也可长按列表卡片菜单收藏。记录只存在这台设备的浏览器里，换手机或清理数据会消失。';

function defaultStorage() {
  if (typeof localStorage !== 'undefined') return localStorage;
  throw new Error('没有可用的 localStorage');
}

function storageOf(ctx) {
  return (ctx && ctx.storage) || defaultStorage();
}

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function snapshot(item) {
  const trans = item.translation && typeof item.translation === 'object' ? {
    title: item.translation.title || '',
    summary: item.translation.summary || '',
    ...(typeof item.translation.summary_source === 'string' ? {summary_source: item.translation.summary_source} : {}),
    label: item.translation.label || '',
  } : null;
  const image = item.image && typeof item.image === 'object' && item.image.url
    ? { url: item.image.url } : (typeof item.image === 'string' && item.image ? { url: item.image } : null);
  return {
    id: item.id,
    kind: item.kind || 'news',
    channel: item.channel == null ? null : item.channel,
    source_id: item.source_id || '',
    source_name: item.source_name || '',
    title: item.title || '',
    summary: item.summary || '',
    url: item.url || '',
    published_at: item.published_at || '',
    lang: item.lang || '',
    translated: !!item.translated,
    translation: item.translated ? trans : null,
    image,
  };
}

function load(storage) {
  storage = storage || defaultStorage();   // v13：手势收藏（左滑 / 长按菜单）不传 storage 时用本机默认
  const raw = storage.getItem(STORAGE_KEY);
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      // 兼容只存了 id 列表的旧格式。
      return parsed.map((entry) => (typeof entry === 'string' ? { id: entry } : entry)).filter((e) => e && e.id);
    }
    if (parsed && Array.isArray(parsed.items)) return parsed.items.filter((e) => e && e.id);
  } catch (error) {
    return [];
  }
  return [];
}

function save(items, storage) {
  storage = storage || defaultStorage();
  storage.setItem(STORAGE_KEY, JSON.stringify({ version: 1, items }));
  return items;
}

function list(storage) {
  return load(storage);
}

function isFavorite(id, storage) {
  return load(storage).some((item) => item.id === id);
}

function add(item, storage) {
  if (!item || !item.id) return load(storage);
  const items = load(storage).filter((entry) => entry.id !== item.id);
  items.unshift(snapshot(item));
  return save(items, storage);
}

function remove(id, storage) {
  return save(load(storage).filter((entry) => entry.id !== id), storage);
}

function toggle(item, storage) {
  if (isFavorite(item.id, storage)) return { items: remove(item.id, storage), on: false };
  return { items: add(item, storage), on: true };
}

const L = typeof module !== 'undefined' && module.exports ? require('../lib.js') : window.RebangLib;
function displayTitle(item) {
  if (L && L.isWebNews(item)) return L.display(item).title;
  const trans = item.translated && item.translation;
  if (trans && trans.title) return trans.title;
  return item.title || item.summary || '';
}

function displaySummary(item) {
  if (L && L.isWebNews(item)) return L.display(item).summary;
  const trans = item.translated && item.translation;
  if (trans && trans.summary) return trans.summary;
  return item.summary || '';
}

function imageUrl(item) {
  if (item.image && typeof item.image === 'object') return item.image.url || '';
  return typeof item.image === 'string' ? item.image : '';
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

// lib.js 没加载（独立测试页）时也能显示到底提示
const endHint = () => (L ? L.endHintHTML('favorites') : '<div class="end-hint end-all" data-end="favorites"><span>没有更多了</span></div>');
const PAGE = 30;          // 一直往下刷：每次多放 30 条，到底写「没有更多了」

function normalizeAvailability(available, item) {
  if (available === null || available === 'checking') return 'checking';
  if (available === 'network_error') return 'network_error';
  if (available === false || available === 'off_shelf') return 'off_shelf';
  if (available === 'preview_only') return 'preview_only';
  if (L && typeof L.isPreviewOnlyPost === 'function' && L.isPreviewOnlyPost(item)) return 'preview_only';
  return 'in_site';
}

function rowHTML(item, available = true) {
    const state = normalizeAvailability(available, item);
    const safeUrl = L && typeof L.safeHttpUrl === 'function' ? L.safeHttpUrl(item && item.url) : '';
    if (state === 'checking') {
      return `<article class="row-item noimg" data-item-id="${esc(item.id)}" data-favorite-unavailable data-item-state="checking">
        <div><h3>已收藏的条目</h3><p class="muted">正在检查…</p>
        <button type="button" class="fav" data-remove-favorite>取消收藏</button></div>
      </article>`;
    }
    if (state === 'network_error') {
      return `<article class="row-item noimg" data-item-id="${esc(item.id)}" data-favorite-unavailable data-item-state="network_error">
        <div><h3>${esc(displayTitle(item) || '已收藏的条目')}</h3><p class="muted" data-fav-state-copy>暂时没连上 · 重试</p>
        <button type="button" class="fav" data-retry-favorite>重试</button>
        <button type="button" class="fav" data-remove-favorite>取消收藏</button></div>
      </article>`;
    }
    if (state === 'off_shelf') {
      const note = safeUrl ? '本期已下架 · 打开原文' : '本期已下架';
      const ext = safeUrl ? `<a class="fav" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer" data-fav-ext>打开原文</a>` : '';
      return `<article class="row-item noimg" data-item-id="${esc(item.id)}" data-favorite-unavailable data-item-state="off_shelf">
        <div><h3>已收藏的条目</h3><p class="muted" data-fav-state-copy>${note}</p>
        ${ext}<button type="button" class="fav" data-remove-favorite>取消收藏</button></div>
      </article>`;
    }
    const img = imageUrl(item);
    const stateCopy = state === 'preview_only' ? '仅预览 · 去原文' : '站内读';
    return `<article class="row-item${img ? '' : ' noimg'}" data-item-id="${esc(item.id)}" data-item-state="${esc(state)}" role="button" tabindex="0">
      ${img ? `<img src="${esc(img)}" alt="">` : ''}
      <div>
        <div class="src">${esc(item.source_name || '')} <span class="tag fav-state-tag" data-fav-state-copy>${stateCopy}</span></div>
        <h3>${esc(displayTitle(item))}</h3>
        ${displaySummary(item) ? `<p class="excerpt">${esc(displaySummary(item))}</p>` : ''}
      </div>
    </article>`;
}

function renderList(el, items, row, shown) {
  const listEl = el.querySelector('[data-favorites-list]');
  const footEl = el.querySelector('[data-favorites-foot]');
  // 空的时候说明写在空状态里，顶部那句先收起，同一件事只说一遍
  el.querySelector('[data-favorites-note]').hidden = !items.length;
  if (!items.length) {
    el.dataset.favoritesEmpty = 'true';
    const browse = '<button type="button" class="btn-pri" data-favorites-browse>去看看频道</button>';
    listEl.innerHTML = L ? L.emptyStateHTML('fav', EMPTY_TITLE, EMPTY_TEXT, browse, 'data-favorites-empty')
      : `<div class="empty-state" data-favorites-empty><h3>${esc(EMPTY_TITLE)}</h3><p>${esc(EMPTY_TEXT)}</p>${browse}</div>`;
    if (footEl) footEl.innerHTML = '';
    return 0;
  }
  el.dataset.favoritesEmpty = 'false';
  const n = Math.min(items.length, Math.max(PAGE, shown || 0));
  listEl.innerHTML = items.slice(0, n).map(row).join('');
  if (footEl) footEl.innerHTML = n < items.length ? '<div class="sentinel" data-favorites-more></div><div class="load-hint">正在加载…</div>' : endHint();
  return n;
}

function attachButton(host, item, ctx) {
  if (!host || !item) return null;
  const storage = storageOf(ctx);
  const onChange = ctx && ctx.onChange;
  const toast = ctx && ctx.toast;
  host.innerHTML = '';
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'rebang-fav-btn fav';
  btn.setAttribute('data-favorite-button', item.id);
  function sync() {
    const on = isFavorite(item.id, storage);
    btn.classList.toggle('on', on);
    btn.textContent = on ? '取消收藏' : '收藏这条';
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  }
  btn.addEventListener('click', (event) => {
    event.preventDefault();
    event.stopPropagation();
    const result = toggle(item, storage);
    sync();
    if (typeof onChange === 'function') onChange(result.items, result.on);
    if (typeof toast === 'function') {
      toast(result.on ? '已收藏，只存在这台设备的浏览器里，换手机或清理数据会消失' : '已取消收藏');
    }
  });
  sync();
  host.appendChild(btn);
  return btn;
}

function mount(el, ctx) {
  if (!el) return { refresh() {} };
  const storage = storageOf(ctx);
  const openItem = (ctx && ctx.openItem) || function () {};
  el.innerHTML = `
    <div class="rebang-favorites sub">
      <h2 class="ch sh">收藏</h2>
      <p class="desc" data-favorites-note>${esc(DEVICE_NOTE)}</p>
      <div class="list" data-favorites-list></div>
      <div data-favorites-foot></div>
    </div>`;
  let shown = 0, obs = null, revision = 0;
  const resolve = ctx?.resolveFavorite;
  const resolveState = ctx?.resolveFavoriteState;
  const hasResolver = Boolean(resolveState || resolve);
  const row = item => rowHTML(item, hasResolver ? null : true);
  function resolveItemStatus(id) {
    if (typeof resolveState === 'function') {
      return Promise.resolve(resolveState(id))
        .then((res) => {
          if (!res || typeof res !== 'object') return { state: 'off_shelf', item: null };
          if (res.status === 'network_error') return { state: 'network_error', item: null };
          if (res.status === 'ok' && res.item) {
            const preview = Boolean(L && typeof L.isPreviewOnlyPost === 'function' && L.isPreviewOnlyPost(res.item));
            return { state: preview ? 'preview_only' : 'in_site', item: res.item };
          }
          return { state: 'off_shelf', item: null };
        })
        .catch(() => ({ state: 'network_error', item: null }));
    }
    return Promise.resolve(resolve(id))
      .then((live) => {
        if (!live) return { state: 'off_shelf', item: null };
        const preview = Boolean(L && typeof L.isPreviewOnlyPost === 'function' && L.isPreviewOnlyPost(live));
        return { state: preview ? 'preview_only' : 'in_site', item: live };
      })
      .catch(() => ({ state: 'network_error', item: null }));
  }
  function checkSingleNode(node, item, current) {
    if (!hasResolver || !node || !item) return;
    node.dataset.checked = 'true';
    resolveItemStatus(item.id).then(({ state, item: live }) => {
      if (current === revision && node.isConnected) node.outerHTML = rowHTML(live || item, state);
    });
  }
  function checkRows() {
    if (!hasResolver) return;
    const current = revision;
    const saved = new Map(load(storage).map(item => [item.id, item]));
    for (const node of el.querySelectorAll('[data-favorite-unavailable]:not([data-checked])')) {
      const item = saved.get(node.dataset.itemId);
      if (!item) continue;
      checkSingleNode(node, item, current);
    }
  }
  const scroller = el.querySelector('.rebang-favorites');
  function watch() {
    if (obs) obs.disconnect();
    const s = el.querySelector('[data-favorites-more]');
    if (!s || typeof IntersectionObserver === 'undefined') return;
    obs = new IntersectionObserver((es) => es.forEach((e) => {
      if (!e.isIntersecting) return;
      const items = load(storage);
      const listEl = el.querySelector('[data-favorites-list]');
      const n = Math.min(items.length, shown + PAGE);
      listEl.insertAdjacentHTML('beforeend', items.slice(shown, n).map(row).join(''));
      shown = n;
      checkRows();
      el.querySelector('[data-favorites-foot]').innerHTML = n < items.length ? '<div class="sentinel" data-favorites-more></div><div class="load-hint">正在加载…</div>' : endHint();
      watch();
    }), { root: scroller, rootMargin: '0px 0px 800px 0px', threshold: 0 });
    obs.observe(s);
  }
  function refresh() {
    const items = load(storage);
    revision++;
    shown = renderList(el, items, row, shown);
    checkRows();
    watch();
    return items;
  }
  function notifyChange(items, on) {
    refresh();
    if (typeof ctx?.onFavoritesChange === 'function') ctx.onFavoritesChange(items, on);
  }
  el.querySelector('[data-favorites-list]').addEventListener('click', (event) => {
    if (event.target.closest('[data-favorites-browse]')) { ctx?.showChannels?.(); return; }
    if (event.target.closest('[data-fav-ext]')) return;
    const row = event.target.closest('[data-item-id]');
    if (!row) return;
    if (row.hasAttribute('data-favorite-unavailable')) {
      if (event.target.closest('[data-retry-favorite]')) {
        const item = load(storage).find((it) => it.id === row.dataset.itemId);
        if (item) {
          const current = revision;
          row.outerHTML = rowHTML(item, null);
          const freshNode = el.querySelector(`[data-favorites-list] [data-item-id="${item.id}"]`);
          if (freshNode) checkSingleNode(freshNode, item, current);
        }
        return;
      }
      if (event.target.closest('[data-remove-favorite]')) {
        const next = remove(row.dataset.itemId, storage);
        notifyChange(next, false);
      }
      return;
    }
    const item = load(storage).find((it) => it.id === row.getAttribute('data-item-id'));
    if (item) openItem(hasResolver ? item.id : item);
  });
  refresh();
  if (ctx) ctx.onChange = (function (prev) {
    return function () {
      notifyChange.apply(this, arguments);
      if (typeof prev === 'function') prev.apply(this, arguments);
    };
  }(ctx.onChange));
  return { refresh, attachButton: (host, item) => attachButton(host, item, { storage, onChange: notifyChange, toast: ctx && ctx.toast }) };
}

const api = {
  STORAGE_KEY, DEVICE_NOTE, EMPTY_TITLE, EMPTY_TEXT, snapshot, load, save, list, isFavorite, add, remove, toggle,
  attachButton, mount, displayTitle, rowHTML,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = api;
}
if (typeof window !== 'undefined') {
  window.RebangFavorites = api;
  register('favorites', mount);
}

})();

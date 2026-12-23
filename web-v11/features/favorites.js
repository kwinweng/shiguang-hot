'use strict';
(function () {
/**
 * 收藏：只在详情页提供按钮，记录存在本机 localStorage，键为条目 id。
 * 挂到 #view-favorites。换设备或清理数据会消失。
 * 约定：window.Rebang.register('favorites', mount)；详情页调用 attachButton(slot, item, ctx)。
 */
const STORAGE_KEY = 'rebang.favorites.v1';
const DEVICE_NOTE = '在阅读页点收藏按钮（或按 S 键），也可长按列表卡片菜单收藏。记录只存在这台设备的浏览器里，换手机或清理数据会消失。';
const LOCAL_EXPORT_NOTE = '仅导出当前浏览器本地记录，非云端备份';
const EMPTY_TITLE = '还没有收藏';
const EMPTY_TEXT = '打开任意文章点击收藏按钮（或按 S 键），也可长按列表卡片菜单收藏。记录只存在这台设备的浏览器里，换手机或清理数据会消失。';
const QUOTA_ERROR_MSG = '浏览器存储空间不足，未能保存';
const STORAGE_ERROR_MSG = '浏览器存储不可用，未能保存';
const CORRUPTED_WRITE_MSG = '收藏数据已损坏，已暂停写入以防覆盖原数据；请先到收藏页导出原始损坏数据或重置。';
const LEGACY_NO_TITLE = '旧版收藏记录（无本地标题）';
const UNTITLED_SNAPSHOT = '已收藏的条目（无本地标题）';
const UNTRANSLATED_SNAPSHOT = '已收藏的条目（本地快照未译）';

const L = typeof module !== 'undefined' && module.exports ? require('../lib.js') : window.RebangLib;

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

function safeUrl(value) {
  if (typeof value !== 'string') return '';
  const trimmed = value.trim();
  if (!trimmed) return '';
  if (L && typeof L.strictHttpUrl === 'function') return L.strictHttpUrl(trimmed);
  if (L && typeof L.safeHttpUrl === 'function') return L.safeHttpUrl(trimmed);
  if (/[\\\x00-\x1f\x7f]/.test(trimmed)) return '';
  if (!/^https?:\/\/[^\s/?#\\@]+[^\s\\]*$/i.test(trimmed)) return '';
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return '';
    if (!parsed.hostname || parsed.username || parsed.password || parsed.port === '0') return '';
    return trimmed;
  } catch {
    return '';
  }
}

function isHotItem(item) {
  if (!item || typeof item !== 'object') return false;
  if (item.hot === true) return true;
  return typeof item.id === 'string' && /^hot-[a-z0-9]+$/.test(item.id);
}

function isLinkOnlyLiveItem(item) {
  if (!item || typeof item !== 'object') return false;
  if (isHotItem(item)) return true;
  if (item.body_status === 'none') return true;
  const hasBody = typeof item.body === 'string' && item.body.trim().length > 0;
  const hasBlocks = Array.isArray(item.blocks) && item.blocks.length > 0;
  const tr = item.translated && item.translation && typeof item.translation === 'object' ? item.translation : null;
  const hasTrBody = Boolean(tr && ((typeof tr.body === 'string' && tr.body.trim()) || (Array.isArray(tr.blocks) && tr.blocks.length)));
  const hasSummary = typeof item.summary === 'string' && item.summary.trim().length > 0;
  const hasTrSummary = Boolean(tr && typeof tr.summary === 'string' && tr.summary.trim());
  const hasQuote = Boolean(item.quote && typeof item.quote === 'object' && item.quote.text);
  const hasMedia = Boolean(item.blogger && Array.isArray(item.blogger.media) && item.blogger.media.length);
  return Boolean(safeUrl(item.url) && !hasBody && !hasBlocks && !hasTrBody && !hasSummary && !hasTrSummary && !hasQuote && !hasMedia);
}

function isQuotaError(err) {
  if (!err) return false;
  const name = String(err.name || '');
  const msg = String(err.message || '');
  return name === 'QuotaExceededError'
    || name === 'NS_ERROR_DOM_QUOTA_REACHED'
    || err.code === 22
    || err.code === 1014
    || /quota/i.test(name)
    || /quota/i.test(msg);
}

function writeErrorInfo(err) {
  const quota = isQuotaError(err);
  return {
    errorCode: quota ? 'quota_exceeded' : 'storage_error',
    error: err,
    message: quota ? QUOTA_ERROR_MSG : STORAGE_ERROR_MSG,
  };
}

function snapshot(item, now) {
  const trans = item.translation && typeof item.translation === 'object' ? {
    title: item.translation.title || '',
    summary: item.translation.summary || '',
    ...(typeof item.translation.summary_source === 'string' ? { summary_source: item.translation.summary_source } : {}),
    label: item.translation.label || '',
  } : null;
  const image = item.image && typeof item.image === 'object' && item.image.url
    ? { url: item.image.url } : (typeof item.image === 'string' && item.image ? { url: item.image } : null);
  const savedAt = typeof item.saved_at === 'string' && item.saved_at.trim()
    ? item.saved_at.trim()
    : (now instanceof Date ? now.toISOString() : (typeof now === 'string' && now.trim() ? now.trim() : new Date().toISOString()));
  return {
    id: item.id,
    kind: item.kind || 'news',
    channel: item.channel == null ? null : item.channel,
    source_id: item.source_id || '',
    source_name: item.source_name || '',
    title: item.title || '',
    summary: item.summary || '',
    url: safeUrl(item.url),
    published_at: item.published_at || '',
    saved_at: savedAt,
    lang: item.lang || '',
    translated: !!item.translated,
    translation: item.translated ? trans : null,
    image,
    ...(isHotItem(item) ? { hot: true } : {}),
  };
}

function normalizeEntry(entry) {
  if (typeof entry === 'string') {
    const id = entry.trim();
    return id ? { id } : null;
  }
  if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return null;
  if (typeof entry.id !== 'string' || !entry.id.trim()) return null;
  return entry;
}

function inspect(storage) {
  let st;
  try {
    st = storage || defaultStorage();
  } catch (err) {
    return { ok: false, items: [], corrupted: false, raw: null, errorCode: 'storage_unavailable', error: err, message: STORAGE_ERROR_MSG };
  }
  let raw;
  try {
    raw = st.getItem(STORAGE_KEY);
  } catch (err) {
    return { ok: false, items: [], corrupted: false, raw: null, errorCode: 'storage_unavailable', error: err, message: STORAGE_ERROR_MSG };
  }
  if (raw == null || raw === '') {
    return { ok: true, items: [], corrupted: false, raw: null, errorCode: null, error: null, message: '' };
  }
  if (typeof raw !== 'string') {
    return { ok: false, items: [], corrupted: true, raw: String(raw), errorCode: 'corrupted', error: null, message: CORRUPTED_WRITE_MSG };
  }
  try {
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      return { ok: true, items: parsed.map(normalizeEntry).filter(Boolean), corrupted: false, raw: null, errorCode: null, error: null, message: '' };
    }
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && Array.isArray(parsed.items)) {
      return { ok: true, items: parsed.items.map(normalizeEntry).filter(Boolean), corrupted: false, raw: null, errorCode: null, error: null, message: '' };
    }
    return { ok: false, items: [], corrupted: true, raw, errorCode: 'corrupted', error: null, message: CORRUPTED_WRITE_MSG };
  } catch (err) {
    return { ok: false, items: [], corrupted: true, raw, errorCode: 'corrupted', error: err, message: CORRUPTED_WRITE_MSG };
  }
}

function load(storage) {
  return inspect(storage).items;
}

function save(items, storage, opts) {
  const options = opts && typeof opts === 'object' ? opts : {};
  let st;
  try {
    st = storage || defaultStorage();
  } catch (err) {
    const info = writeErrorInfo(err);
    return { ok: false, items: [], ...info };
  }
  const current = inspect(st);
  if (current.corrupted && !options.force) {
    return { ok: false, items: [], errorCode: 'corrupted', error: current.error || null, message: CORRUPTED_WRITE_MSG };
  }
  if (current.errorCode === 'storage_unavailable' && !options.force) {
    return { ok: false, items: [], errorCode: 'storage_error', error: current.error || null, message: STORAGE_ERROR_MSG };
  }
  const clean = Array.isArray(items) ? items.map(normalizeEntry).filter(Boolean) : [];
  try {
    st.setItem(STORAGE_KEY, JSON.stringify({ version: 1, items: clean }));
    return { ok: true, items: clean, errorCode: null, error: null, message: '' };
  } catch (err) {
    const info = writeErrorInfo(err);
    return { ok: false, items: current.items, ...info };
  }
}

function resetCorrupted(storage) {
  return save([], storage, { force: true });
}

function list(storage) {
  return load(storage);
}

function isFavorite(id, storage) {
  return load(storage).some((item) => item.id === id);
}

function add(item, storage, opts) {
  const current = inspect(storage);
  if (current.corrupted) {
    return { ok: false, items: [], added: null, errorCode: 'corrupted', error: current.error || null, message: CORRUPTED_WRITE_MSG };
  }
  if (current.errorCode === 'storage_unavailable') {
    return { ok: false, items: [], added: null, errorCode: 'storage_error', error: current.error || null, message: STORAGE_ERROR_MSG };
  }
  if (!item || !item.id) {
    return { ok: false, items: current.items, added: null, errorCode: 'invalid_item', error: null, message: '' };
  }
  const entry = snapshot(item, opts && opts.now);
  const next = current.items.filter((existing) => existing.id !== item.id);
  next.unshift(entry);
  const res = save(next, storage);
  return { ...res, added: res.ok ? entry : null };
}

function remove(id, storage) {
  const current = inspect(storage);
  if (current.corrupted) {
    return { ok: false, items: [], removed: null, index: -1, errorCode: 'corrupted', error: current.error || null, message: CORRUPTED_WRITE_MSG };
  }
  if (current.errorCode === 'storage_unavailable') {
    return { ok: false, items: [], removed: null, index: -1, errorCode: 'storage_error', error: current.error || null, message: STORAGE_ERROR_MSG };
  }
  const idx = current.items.findIndex((entry) => entry.id === id);
  if (idx < 0) {
    return { ok: true, items: current.items, removed: null, index: -1, errorCode: null, error: null, message: '' };
  }
  const removed = current.items[idx];
  const next = current.items.slice(0, idx).concat(current.items.slice(idx + 1));
  const res = save(next, storage);
  return { ...res, removed: res.ok ? removed : null, index: res.ok ? idx : -1 };
}

function restore(entry, index, storage) {
  const normalized = normalizeEntry(entry);
  const current = inspect(storage);
  if (current.corrupted) {
    return { ok: false, items: [], errorCode: 'corrupted', error: current.error || null, message: CORRUPTED_WRITE_MSG };
  }
  if (current.errorCode === 'storage_unavailable') {
    return { ok: false, items: [], errorCode: 'storage_error', error: current.error || null, message: STORAGE_ERROR_MSG };
  }
  if (!normalized) {
    return { ok: false, items: current.items, errorCode: 'invalid_item', error: null, message: '' };
  }
  const filtered = current.items.filter((it) => it.id !== normalized.id);
  const at = Number.isInteger(index) ? Math.min(Math.max(0, index), filtered.length) : 0;
  filtered.splice(at, 0, normalized);
  return save(filtered, storage);
}

function toggle(item, storage, opts) {
  const current = inspect(storage);
  if (current.corrupted) {
    return { ok: false, items: [], on: false, removed: null, index: -1, errorCode: 'corrupted', error: current.error || null, message: CORRUPTED_WRITE_MSG };
  }
  if (current.errorCode === 'storage_unavailable') {
    return { ok: false, items: [], on: false, removed: null, index: -1, errorCode: 'storage_error', error: current.error || null, message: STORAGE_ERROR_MSG };
  }
  if (!item || !item.id) {
    return { ok: false, items: current.items, on: false, removed: null, index: -1, errorCode: 'invalid_item', error: null, message: '' };
  }
  const already = current.items.some((entry) => entry.id === item.id);
  if (already) {
    const res = remove(item.id, storage);
    return {
      ok: res.ok,
      items: res.items,
      on: res.ok ? false : true,
      removed: res.removed,
      index: res.index,
      errorCode: res.errorCode,
      error: res.error,
      message: res.message,
    };
  }
  const res = add(item, storage, opts);
  return {
    ok: res.ok,
    items: res.items,
    on: res.ok ? true : false,
    added: res.added,
    removed: null,
    index: -1,
    errorCode: res.errorCode,
    error: res.error,
    message: res.message,
  };
}

function gateItemOf(item, { localSnapshot = false } = {}) {
  if (!item || typeof item !== 'object') return item;
  let sourceId = item.source_id || '';
  if (!sourceId && typeof item.id === 'string' && item.id.includes(':')) {
    sourceId = item.id.slice(0, item.id.indexOf(':'));
  }
  const kind = item.kind || 'news';
  const base = (sourceId !== item.source_id || kind !== item.kind)
    ? { ...item, kind, source_id: sourceId }
    : item;
  if (localSnapshot && base.chinese_release === true) {
    return { ...base, chinese_release: false };
  }
  return base;
}

function isLegacyIdOnly(item) {
  if (!item || typeof item !== 'object') return true;
  const trans = item.translation && typeof item.translation === 'object' ? item.translation : null;
  const hasTitle = Boolean(
    (typeof item.title === 'string' && item.title.trim())
    || (typeof item.summary === 'string' && item.summary.trim())
    || (trans && typeof trans.title === 'string' && trans.title.trim())
    || (trans && typeof trans.summary === 'string' && trans.summary.trim()),
  );
  const hasMeta = Boolean(
    (typeof item.source_name === 'string' && item.source_name.trim())
    || safeUrl(item.url),
  );
  return !hasTitle && !hasMeta;
}

function snapshotDisplay(item) {
  if (isLegacyIdOnly(item)) {
    return { title: LEGACY_NO_TITLE, summary: '', sourceName: '', held: false, legacyId: true, hasTitle: false };
  }
  const gated = gateItemOf(item, { localSnapshot: true });
  if (L && typeof L.isWebNews === 'function' && L.isWebNews(gated)) {
    const d = L.display(gated);
    if (d && d.held) {
      return { title: UNTRANSLATED_SNAPSHOT, summary: '', sourceName: '', held: true, legacyId: false, hasTitle: false };
    }
    const title = String((d && d.title) || '').trim();
    const rawSummary = String((d && d.summary) || '').trim();
    const summary = rawSummary && rawSummary !== title ? rawSummary : '';
    return {
      title: title || UNTITLED_SNAPSHOT,
      summary,
      sourceName: String(item.source_name || '').trim(),
      held: false,
      legacyId: false,
      hasTitle: Boolean(title),
    };
  }
  const trans = item.translated && item.translation && typeof item.translation === 'object' ? item.translation : null;
  const rawTitle = String((trans && trans.title) || item.title || item.summary || '').trim();
  const rawSummary = String((trans && trans.summary) || item.summary || '').trim();
  const cleanTitle = L && typeof L.cardText === 'function' ? L.cardText(rawTitle).trim() : rawTitle;
  const cleanSummary = L && typeof L.cardText === 'function' ? L.cardText(rawSummary).trim() : rawSummary;
  const title = cleanTitle || UNTITLED_SNAPSHOT;
  const summary = cleanSummary && cleanSummary !== title ? cleanSummary : '';
  return {
    title,
    summary,
    sourceName: String(item.source_name || '').trim(),
    held: false,
    legacyId: false,
    hasTitle: Boolean(cleanTitle),
  };
}

function displayTitle(item) {
  if (!item || typeof item !== 'object') return '';
  const gated = gateItemOf(item, { localSnapshot: false });
  if (L && L.isWebNews(gated)) return L.display(gated).title;
  const trans = item.translated && item.translation;
  if (trans && trans.title) return trans.title;
  return item.title || item.summary || '';
}

function displaySummary(item) {
  if (!item || typeof item !== 'object') return '';
  const gated = gateItemOf(item, { localSnapshot: false });
  if (L && L.isWebNews(gated)) return L.display(gated).summary;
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
  if (available === 'link_only') return 'link_only';
  if (L && typeof L.isPreviewOnlyPost === 'function' && L.isPreviewOnlyPost(item)) return 'preview_only';
  if (isHotItem(item)) return 'link_only';
  return 'in_site';
}

function rowHTML(item, available = true) {
  const state = normalizeAvailability(available, item);
  const safeExtUrl = safeUrl(item && item.url);
  if (state === 'checking') {
    const snap = snapshotDisplay(item);
    return `<article class="row-item noimg" data-item-id="${esc(item.id)}" data-favorite-unavailable data-item-state="checking">
      <div>
        ${snap.sourceName ? `<div class="src">${esc(snap.sourceName)}</div>` : ''}
        <h3>${esc(snap.title)}</h3>
        <p class="muted fav-checking-note">正在检查…</p>
        <div class="fav-row-acts"><button type="button" class="fav" data-remove-favorite>取消收藏</button></div>
      </div>
    </article>`;
  }
  if (state === 'network_error') {
    const snap = snapshotDisplay(item);
    return `<article class="row-item noimg" data-item-id="${esc(item.id)}" data-favorite-unavailable data-item-state="network_error">
      <div>
        <div class="src">${snap.sourceName ? `${esc(snap.sourceName)} ` : ''}<span class="tag fav-state-tag" data-fav-state-copy>暂时没连上 · 重试</span></div>
        <h3>${esc(snap.title)}</h3>
        ${snap.summary ? `<p class="excerpt">${esc(snap.summary)}</p>` : ''}
        <div class="fav-row-acts">
          <button type="button" class="fav" data-retry-favorite>重试</button>
          <button type="button" class="fav" data-remove-favorite>取消收藏</button>
        </div>
      </div>
    </article>`;
  }
  if (state === 'off_shelf') {
    const snap = snapshotDisplay(item);
    const note = safeExtUrl ? '本机旧快照 · 本期已下架 · 打开原文' : '本机旧快照 · 本期已下架';
    const ext = safeExtUrl
      ? `<a class="fav fav-ext" href="${esc(safeExtUrl)}" target="_blank" rel="noopener noreferrer" data-fav-ext>打开原文</a>`
      : '';
    return `<article class="row-item noimg is-off-shelf" data-item-id="${esc(item.id)}" data-favorite-unavailable data-favorite-snapshot="1" data-item-state="off_shelf">
      <div>
        <div class="src">${snap.sourceName ? `${esc(snap.sourceName)} ` : ''}<span class="tag fav-state-tag" data-fav-state-copy>${note}</span></div>
        <h3>${esc(snap.title)}</h3>
        ${snap.summary ? `<p class="excerpt">${esc(snap.summary)}</p>` : ''}
        <div class="fav-row-acts">${ext}<button type="button" class="fav" data-remove-favorite>取消收藏</button></div>
      </div>
    </article>`;
  }
  const img = imageUrl(item);
  const liveTitle = displayTitle(item) || UNTITLED_SNAPSHOT;
  const rawSummary = displaySummary(item);
  const liveSummary = rawSummary && rawSummary !== liveTitle ? rawSummary : '';
  if (state === 'link_only') {
    const ext = safeExtUrl
      ? `<div class="fav-row-acts"><a class="fav fav-ext" href="${esc(safeExtUrl)}" target="_blank" rel="noopener noreferrer" data-fav-ext>打开原文</a></div>`
      : '';
    return `<article class="row-item${img ? '' : ' noimg'}" data-item-id="${esc(item.id)}" data-item-state="link_only" role="button" tabindex="0">
      ${img ? `<img src="${esc(img)}" alt="">` : ''}
      <div>
        <div class="src">${esc(item.source_name || '')} <span class="tag fav-state-tag" data-fav-state-copy>仅存链接（热搜/无正文）</span></div>
        <h3>${esc(liveTitle)}</h3>
        ${liveSummary ? `<p class="excerpt">${esc(liveSummary)}</p>` : ''}
        ${ext}
      </div>
    </article>`;
  }
  const stateCopy = state === 'preview_only' ? '仅预览 · 去原文' : '站内读';
  return `<article class="row-item${img ? '' : ' noimg'}" data-item-id="${esc(item.id)}" data-item-state="${esc(state)}" role="button" tabindex="0">
    ${img ? `<img src="${esc(img)}" alt="">` : ''}
    <div>
      <div class="src">${esc(item.source_name || '')} <span class="tag fav-state-tag" data-fav-state-copy>${stateCopy}</span></div>
      <h3>${esc(liveTitle)}</h3>
      ${liveSummary ? `<p class="excerpt">${esc(liveSummary)}</p>` : ''}
    </div>
  </article>`;
}

function buildExportPayload(storage, opts) {
  const options = opts && typeof opts === 'object' ? opts : {};
  const state = inspect(storage);
  const nowIso = options.now instanceof Date
    ? options.now.toISOString()
    : (typeof options.now === 'string' && options.now.trim() ? options.now.trim() : new Date().toISOString());
  const getLiveItem = typeof options.getLiveItem === 'function' ? options.getLiveItem : null;
  const exportedItems = state.items.map((entry) => {
    const snap = snapshotDisplay(entry);
    const live = getLiveItem ? getLiveItem(entry.id) : null;
    const liveOk = Boolean(live && typeof live === 'object' && (!L || !L.isWebNews(live) || !L.display(live).held));
    const url = safeUrl((liveOk && live.url) || entry.url);
    const title = liveOk ? (displayTitle(live) || (snap.hasTitle ? snap.title : '')) : (snap.held || !snap.hasTitle ? '' : snap.title);
    const summary = liveOk ? displaySummary(live) : (snap.held ? '' : snap.summary);
    const sourceName = (liveOk && live.source_name) || snap.sourceName || '';
    return {
      id: entry.id,
      kind: entry.kind || (liveOk && live.kind) || 'news',
      channel: entry.channel != null ? entry.channel : (liveOk && live.channel != null ? live.channel : null),
      source_id: entry.source_id || (liveOk && live.source_id) || '',
      source_name: sourceName,
      title,
      summary,
      url,
      published_at: entry.published_at || (liveOk && live.published_at) || '',
      saved_at: typeof entry.saved_at === 'string' ? entry.saved_at : '',
      ...(liveOk ? { in_memory_enriched: true } : {}),
    };
  });
  return {
    schema: 'rebang.favorites-export/1',
    version: 1,
    exported_at: nowIso,
    local_only: true,
    note: LOCAL_EXPORT_NOTE,
    count: exportedItems.length,
    items: exportedItems,
  };
}

function buildCorruptedExportPayload(raw, now) {
  const nowIso = now instanceof Date
    ? now.toISOString()
    : (typeof now === 'string' && now.trim() ? now.trim() : new Date().toISOString());
  return {
    schema: 'rebang.favorites-corrupted-raw/1',
    version: 1,
    exported_at: nowIso,
    storage_key: STORAGE_KEY,
    local_only: true,
    note: '仅导出当前浏览器本地损坏原始数据，非云端备份',
    raw: typeof raw === 'string' ? raw : String(raw ?? ''),
  };
}

function downloadTextFile(filename, content, mimeType, ctx) {
  if (ctx && typeof ctx.downloadFile === 'function') {
    ctx.downloadFile(filename, content, mimeType);
    return true;
  }
  if (typeof document === 'undefined' || typeof Blob === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
    return false;
  }
  const blob = new Blob([content], { type: mimeType || 'application/json;charset=utf-8' });
  const blobUrl = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = blobUrl;
  link.download = filename;
  link.style.display = 'none';
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => { try { URL.revokeObjectURL(blobUrl); } catch {} }, 1000);
  return true;
}

function exportFilename(prefix, nowIso) {
  const stamp = String(nowIso || new Date().toISOString()).replace(/[-:]/g, '').replace(/\..*$/, '').replace('T', '-');
  return `${prefix}-${stamp}.json`;
}

function renderList(el, state, row, shown) {
  const listEl = el.querySelector('[data-favorites-list]');
  const footEl = el.querySelector('[data-favorites-foot]');
  const toolbarEl = el.querySelector('[data-favorites-toolbar]');
  const noteEl = el.querySelector('[data-favorites-note]');

  if (state.corrupted) {
    if (toolbarEl) toolbarEl.hidden = true;
    if (noteEl) noteEl.hidden = true;
    el.dataset.favoritesEmpty = 'false';
    el.dataset.favoritesCorrupted = 'true';
    listEl.innerHTML = `<section class="fav-corrupted" data-favorites-corrupted role="alert">
      <h3>本机收藏数据异常</h3>
      <p>浏览器里保存的收藏记录格式已损坏，已暂停写入以防覆盖原数据。可先导出原始损坏数据留存，再重置为空列表恢复使用（${esc(LOCAL_EXPORT_NOTE)}）。</p>
      <div class="fav-corrupted-acts">
        <button type="button" class="btn-sec" data-favorites-export-raw>导出原始损坏数据</button>
        <button type="button" class="btn-pri" data-favorites-reset-corrupted>重置收藏存储</button>
      </div>
    </section>`;
    if (footEl) footEl.innerHTML = '';
    return 0;
  }

  el.dataset.favoritesCorrupted = 'false';
  const items = state.items;
  // 空的时候说明写在空状态里，顶部工具条收起，同一件事只说一遍
  if (toolbarEl) toolbarEl.hidden = !items.length;
  if (noteEl) noteEl.hidden = !items.length;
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
    if (!result.ok) {
      if (typeof toast === 'function') toast(result.message || QUOTA_ERROR_MSG);
      return;
    }
    if (typeof onChange === 'function') onChange(result.items, result.on);
    if (typeof toast === 'function') {
      if (result.on) {
        toast('已收藏，只存在这台设备的浏览器里，换手机或清理数据会消失');
      } else if (result.removed) {
        const removedSnap = result.removed;
        const removedIdx = result.index;
        toast('已取消收藏', {
          duration: 6000,
          actionLabel: '撤销',
          onAction: () => {
            const restored = restore(removedSnap, removedIdx, storage);
            sync();
            if (restored.ok && typeof onChange === 'function') onChange(restored.items, true);
            toast(restored.ok ? '已恢复收藏' : (restored.message || QUOTA_ERROR_MSG));
          },
        });
      } else {
        toast('已取消收藏');
      }
    }
  });
  sync();
  host.appendChild(btn);
  return btn;
}

function findRowByItemId(listEl, id) {
  if (!listEl || typeof listEl.querySelectorAll !== 'function') return null;
  for (const node of listEl.querySelectorAll('[data-item-id]')) {
    if (node.getAttribute('data-item-id') === id) return node;
  }
  return null;
}

function mount(el, ctx) {
  if (!el) return { refresh() {} };
  const storage = storageOf(ctx);
  const openItem = (ctx && ctx.openItem) || function () {};
  el.innerHTML = `
    <div class="rebang-favorites sub">
      <h2 class="ch sh">收藏</h2>
      <div class="fav-toolbar" data-favorites-toolbar>
        <p class="desc" data-favorites-note>${esc(DEVICE_NOTE)} ${esc(LOCAL_EXPORT_NOTE)}。</p>
        <button type="button" class="fav-export-btn" data-favorites-export>导出本机记录</button>
      </div>
      <div class="list" data-favorites-list></div>
      <div data-favorites-foot></div>
    </div>`;
  let shown = 0, obs = null, revision = 0;
  const resolve = ctx?.resolveFavorite;
  const resolveState = ctx?.resolveFavoriteState;
  const hasResolver = Boolean(resolveState || resolve);
  const row = (item) => rowHTML(item, hasResolver ? null : true);

  function classifyLiveItem(live) {
    if (L && typeof L.isPreviewOnlyPost === 'function' && L.isPreviewOnlyPost(live)) return 'preview_only';
    if (isLinkOnlyLiveItem(live)) return 'link_only';
    return 'in_site';
  }

  function resolveItemStatus(id) {
    if (typeof resolveState === 'function') {
      return Promise.resolve(resolveState(id))
        .then((res) => {
          if (!res || typeof res !== 'object') return { state: 'off_shelf', item: null };
          if (res.status === 'network_error') return { state: 'network_error', item: null };
          if (res.status === 'ok' && res.item) {
            return { state: classifyLiveItem(res.item), item: res.item };
          }
          return { state: 'off_shelf', item: null };
        })
        .catch(() => ({ state: 'network_error', item: null }));
    }
    return Promise.resolve(resolve(id))
      .then((live) => {
        if (!live) return { state: 'off_shelf', item: null };
        return { state: classifyLiveItem(live), item: live };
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
    const saved = new Map(load(storage).map((item) => [item.id, item]));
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
    const state = inspect(storage);
    revision++;
    shown = renderList(el, state, row, shown);
    if (!state.corrupted) {
      checkRows();
      watch();
    } else if (obs) {
      obs.disconnect();
    }
    return state.items;
  }

  function notifyChange(items, on) {
    refresh();
    if (typeof ctx?.onFavoritesChange === 'function') ctx.onFavoritesChange(items, on);
  }

  function exportCurrent() {
    const payload = buildExportPayload(storage, {
      now: ctx?.now,
      getLiveItem: typeof ctx?.localItem === 'function' ? ctx.localItem : null,
    });
    const json = JSON.stringify(payload, null, 2);
    const filename = exportFilename('shiguang-favorites', payload.exported_at);
    const ok = downloadTextFile(filename, json, 'application/json;charset=utf-8', ctx);
    if (typeof ctx?.toast === 'function') {
      ctx.toast(ok ? `已导出本机记录（${LOCAL_EXPORT_NOTE}）` : '当前浏览器不支持直接下载导出文件');
    }
    return payload;
  }

  const exportBtn = el.querySelector('[data-favorites-export]');
  if (exportBtn) {
    exportBtn.addEventListener('click', exportCurrent);
  }

  el.querySelector('[data-favorites-list]').addEventListener('click', (event) => {
    if (event.target.closest('[data-favorites-browse]')) { ctx?.showChannels?.(); return; }
    if (event.target.closest('[data-favorites-export-raw]')) {
      const state = inspect(storage);
      const payload = buildCorruptedExportPayload(state.raw, ctx?.now);
      const ok = downloadTextFile(
        exportFilename('shiguang-favorites-corrupted', payload.exported_at),
        JSON.stringify(payload, null, 2),
        'application/json;charset=utf-8',
        ctx,
      );
      if (typeof ctx?.toast === 'function') {
        ctx.toast(ok ? '已导出原始损坏数据（仅当前浏览器本地数据）' : '当前浏览器不支持直接下载导出文件');
      }
      return;
    }
    if (event.target.closest('[data-favorites-reset-corrupted]')) {
      const res = resetCorrupted(storage);
      if (!res.ok) {
        ctx?.toast?.(res.message || QUOTA_ERROR_MSG);
        return;
      }
      notifyChange(res.items, false);
      ctx?.toast?.('已重置收藏存储，可以重新收藏');
      return;
    }
    if (event.target.closest('[data-fav-ext]')) return;
    const itemRow = event.target.closest('[data-item-id]');
    if (!itemRow) return;
    if (itemRow.hasAttribute('data-favorite-unavailable')) {
      if (event.target.closest('[data-retry-favorite]')) {
        const item = load(storage).find((it) => it.id === itemRow.dataset.itemId);
        if (item) {
          const current = revision;
          itemRow.outerHTML = rowHTML(item, null);
          const freshNode = findRowByItemId(el.querySelector('[data-favorites-list]'), item.id);
          if (freshNode) checkSingleNode(freshNode, item, current);
        }
        return;
      }
      if (event.target.closest('[data-remove-favorite]')) {
        const res = remove(itemRow.dataset.itemId, storage);
        if (!res.ok) {
          ctx?.toast?.(res.message || QUOTA_ERROR_MSG);
          refresh();
          return;
        }
        notifyChange(res.items, false);
        if (res.removed && typeof ctx?.toast === 'function') {
          const removedSnap = res.removed;
          const removedIdx = res.index;
          ctx.toast('已取消收藏', {
            duration: 6000,
            actionLabel: '撤销',
            onAction: () => {
              const restored = restore(removedSnap, removedIdx, storage);
              if (restored.ok) notifyChange(restored.items, true);
              ctx.toast(restored.ok ? '已恢复收藏' : (restored.message || QUOTA_ERROR_MSG));
            },
          });
        }
      }
      return;
    }
    const item = load(storage).find((it) => it.id === itemRow.getAttribute('data-item-id'));
    if (item) openItem(hasResolver ? item.id : item);
  });
  refresh();
  if (ctx) ctx.onChange = (function (prev) {
    return function () {
      notifyChange.apply(this, arguments);
      if (typeof prev === 'function') prev.apply(this, arguments);
    };
  }(ctx.onChange));
  return {
    refresh,
    exportFavorites: exportCurrent,
    attachButton: (host, item) => attachButton(host, item, { storage, onChange: notifyChange, toast: ctx && ctx.toast }),
  };
}

const api = {
  STORAGE_KEY, DEVICE_NOTE, LOCAL_EXPORT_NOTE, EMPTY_TITLE, EMPTY_TEXT,
  QUOTA_ERROR_MSG, STORAGE_ERROR_MSG, CORRUPTED_WRITE_MSG,
  LEGACY_NO_TITLE, UNTITLED_SNAPSHOT, UNTRANSLATED_SNAPSHOT,
  snapshot, inspect, load, save, resetCorrupted, list, isFavorite, add, remove, restore, toggle,
  attachButton, mount, displayTitle, displaySummary, snapshotDisplay, rowHTML,
  buildExportPayload, buildCorruptedExportPayload,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = api;
}
if (typeof window !== 'undefined') {
  window.RebangFavorites = api;
  register('favorites', mount);
}

})();

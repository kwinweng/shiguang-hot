'use strict';
(function () {
/**
 * 收藏：未登录时保留纯本机 localStorage（PR #266 零退化），登录后接入单用户持久收藏私库（/api/fav/v1）。
 * 挂到 #view-favorites。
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
const OFFLINE_ACTION_MSG = '没连上，联网后再点';
const RATE_LIMITED_MSG = '请求过于频繁，请稍后重试';
const SERVICE_UNREACHABLE_MSG = '暂时没连上 · 重试';
const DISK_GUARD_MSG = '私库容量/磁盘预留已达上限，暂不可新增（现有收藏可读可导出）';
const REV_CONFLICT_MSG = '状态已在其他设备更新，请确认后再操作';

const L = typeof module !== 'undefined' && module.exports ? require('../lib.js') : window.RebangLib;
const V = typeof module !== 'undefined' && module.exports ? require('./fav_vault.js') : window.RebangFavVault;

function defaultStorage() {
  if (typeof localStorage !== 'undefined') return localStorage;
  throw new Error('没有可用的 localStorage');
}

function storageOf(ctx) {
  return (ctx && ctx.storage) || defaultStorage();
}

function getVault(ctx) {
  if (ctx && ctx.vault) return ctx.vault;
  if (typeof window !== 'undefined' && V && typeof V.getSharedClient === 'function') {
    return V.getSharedClient();
  }
  return null;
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
  } catch (e) {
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

const endHint = () => (L ? L.endHintHTML('favorites') : '<div class="end-hint end-all" data-end="favorites"><span>没有更多了</span></div>');
const PAGE = 30;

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
        <div class="src">${snap.sourceName ? `${esc(snap.sourceName)} ` : ''}<span class="tag fav-state-tag" data-fav-state-copy>${esc(SERVICE_UNREACHABLE_MSG)}</span></div>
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

function vaultRowHTML(item, viewState) {
  if (!item || typeof item !== 'object') return '';
  const favId = String(item.favorite_id || '');
  const who = String(item.author_name || item.source_name || item.platform || '').trim() || '私人收藏';
  const title = String(item.title || '').trim() || (item.completeness === 'pending_reconcile' ? LEGACY_NO_TITLE : UNTITLED_SNAPSHOT);
  const summary = String(item.summary || '').trim();
  const showSummary = summary && summary !== title;
  const compCopy = V ? V.completenessLabel(item) : '';
  const savedTime = item.saved_at && V ? V.formatBeijingTime(item.saved_at) : '';
  const pubTime = item.published_at && V ? V.formatBeijingTime(item.published_at) : '';
  const timeText = savedTime ? `藏于 ${savedTime}` : (pubTime ? `原发 ${pubTime}` : '导入记录');
  const isTrashed = viewState === 'trashed' || item.state === 'trashed';
  const actHtml = isTrashed
    ? `<div class="fav-row-acts"><button type="button" class="fav vault-restore-btn" data-vault-row-restore="${esc(favId)}" data-vault-rev="${esc(item.rev || 1)}">恢复</button></div>`
    : `<div class="fav-row-acts"><button type="button" class="fav" data-vault-row-trash="${esc(favId)}" data-vault-rev="${esc(item.rev || 1)}">移入回收站</button></div>`;
  return `<article class="row-item noimg vault-row${isTrashed ? ' is-trashed' : ''}" data-vault-fav-id="${esc(favId)}" data-vault-item-id="${esc(item.item_id || '')}" data-vault-rev="${esc(item.rev || 1)}" data-vault-completeness="${esc(item.completeness || '')}" role="button" tabindex="0">
    <div>
      <div class="src"><span>${esc(who)}</span> · <span>${esc(timeText)}</span> <span class="tag fav-state-tag vault-comp-tag" data-fav-state-copy>${esc(compCopy)}</span></div>
      <h3>${esc(title)}</h3>
      ${showSummary ? `<p class="excerpt">${esc(summary)}</p>` : ''}
      ${actHtml}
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
  setTimeout(() => { try { URL.revokeObjectURL(blobUrl); } catch (e) {} }, 1000);
  return true;
}

function exportFilename(prefix, nowIso) {
  const stamp = String(nowIso || new Date().toISOString()).replace(/[-:]/g, '').replace(/\..*$/, '').replace('T', '-');
  return `${prefix}-${stamp}.json`;
}

function parseImportFileText(rawText) {
  if (typeof rawText !== 'string' || !rawText.trim()) {
    return { ok: false, items: [], message: '导入文件为空' };
  }
  let parsed;
  try {
    parsed = JSON.parse(rawText);
  } catch (e) {
    return { ok: false, items: [], message: '导入文件不是合法 JSON，请检查后重试' };
  }
  if (Array.isArray(parsed)) {
    return { ok: true, items: parsed, message: '' };
  }
  if (parsed && typeof parsed === 'object' && Array.isArray(parsed.items)) {
    return { ok: true, items: parsed.items, message: '' };
  }
  return { ok: false, items: [], message: '导入文件缺少有效的 items 列表' };
}

/* ---------- 全局轻量瑞士模态框（挂到 #app 或 body，保证任意视图下 401/410/登录/验密/导入都可见） ---------- */
let activeModalEl = null;
let activeModalEscHandler = null;

function closeVaultModal() {
  if (activeModalEscHandler && typeof document !== 'undefined') {
    document.removeEventListener('keydown', activeModalEscHandler, true);
    activeModalEscHandler = null;
  }
  if (activeModalEl) {
    const pwInputs = activeModalEl.querySelectorAll('input[type="password"]');
    pwInputs.forEach((inp) => { inp.value = ''; });
    activeModalEl.remove();
    activeModalEl = null;
  }
}

function openVaultModal(title, bodyHTML, onMount) {
  if (typeof document === 'undefined') return null;
  closeVaultModal();
  const root = document.getElementById('app') || document.body;
  if (!root) return null;
  const wrap = document.createElement('div');
  wrap.className = 'vault-modal-backdrop';
  wrap.setAttribute('data-vault-modal', '1');
  wrap.setAttribute('role', 'dialog');
  wrap.setAttribute('aria-modal', 'true');
  wrap.setAttribute('aria-label', title);
  wrap.innerHTML = `<div class="vault-modal-box">
    <div class="vault-modal-head">
      <h3 class="vault-modal-title">${esc(title)}</h3>
      <button type="button" class="vault-modal-close" data-vault-modal-close aria-label="关闭">✕</button>
    </div>
    <div class="vault-modal-body">${bodyHTML}</div>
  </div>`;
  wrap.addEventListener('click', (ev) => {
    if (ev.target === wrap || ev.target.closest('[data-vault-modal-close]')) {
      closeVaultModal();
    }
  });
  activeModalEscHandler = (ev) => {
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      closeVaultModal();
    }
  };
  document.addEventListener('keydown', activeModalEscHandler, true);
  root.appendChild(wrap);
  activeModalEl = wrap;
  if (typeof onMount === 'function') onMount(wrap, closeVaultModal);
  const firstInput = wrap.querySelector('input, button[type="submit"], [data-vault-primary]');
  if (firstInput && typeof firstInput.focus === 'function') {
    try { firstInput.focus({ preventScroll: true }); } catch (e) {}
  }
  return wrap;
}

function openLoginModal({ vault, toast, notice, onSuccess }) {
  const noteHtml = notice ? `<p class="vault-modal-alert" role="alert">${esc(notice)}</p>` : '';
  return openVaultModal('登录私人收藏', `${noteHtml}
    <p class="vault-modal-desc">输入单人长密码以同步跨设备持久收藏快照。密码仅用于本次鉴权，不会保存在浏览器本地。</p>
    <form class="vault-form" data-vault-login-form>
      <label class="vault-label" for="vaultLoginPw">密码</label>
      <input id="vaultLoginPw" class="vault-input" name="password" type="password" autocomplete="current-password" required minlength="1" maxlength="256" placeholder="请输入私人收藏密码">
      <p class="vault-form-err" data-vault-form-err hidden role="alert"></p>
      <div class="vault-modal-acts">
        <button type="button" class="btn-sec" data-vault-modal-close>取消</button>
        <button type="submit" class="btn-pri" data-vault-submit>登录</button>
      </div>
    </form>`, (wrap, close) => {
    const form = wrap.querySelector('[data-vault-login-form]');
    const pwInput = wrap.querySelector('#vaultLoginPw');
    const errEl = wrap.querySelector('[data-vault-form-err]');
    const submitBtn = wrap.querySelector('[data-vault-submit]');
    if (!form) return;
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const pw = pwInput ? pwInput.value : '';
      if (!pw) return;
      if (submitBtn) submitBtn.disabled = true;
      if (errEl) { errEl.hidden = true; errEl.textContent = ''; }
      const res = await vault.login(pw);
      if (pwInput) pwInput.value = '';
      if (submitBtn) submitBtn.disabled = false;
      if (res.ok) {
        close();
        if (typeof toast === 'function') toast('已登录私人收藏');
        if (typeof onSuccess === 'function') onSuccess(res);
        return;
      }
      let msg = '登录失败，请稍后重试';
      if (res.networkError || res.status >= 500) msg = '暂时没连上私人收藏服务，请稍后重试';
      else if (res.status === 429) msg = '尝试次数过多，请稍后再试';
      else if (res.status === 401) msg = '密码不正确，请重试';
      if (errEl) { errEl.textContent = msg; errEl.hidden = false; }
    });
  });
}

function openReauthModal({ title, desc, submitLabel, onSubmit }) {
  return openVaultModal(title, `
    <p class="vault-modal-desc">${esc(desc)}</p>
    <form class="vault-form" data-vault-reauth-form>
      <label class="vault-label" for="vaultReauthPw">再次输入密码确认</label>
      <input id="vaultReauthPw" class="vault-input" name="password" type="password" autocomplete="current-password" required minlength="1" maxlength="256" placeholder="请输入私人收藏密码">
      <p class="vault-form-err" data-vault-form-err hidden role="alert"></p>
      <div class="vault-modal-acts">
        <button type="button" class="btn-sec" data-vault-modal-close>取消</button>
        <button type="submit" class="btn-pri" data-vault-submit>${esc(submitLabel)}</button>
      </div>
    </form>`, (wrap, close) => {
    const form = wrap.querySelector('[data-vault-reauth-form]');
    const pwInput = wrap.querySelector('#vaultReauthPw');
    const errEl = wrap.querySelector('[data-vault-form-err]');
    const submitBtn = wrap.querySelector('[data-vault-submit]');
    if (!form) return;
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const pw = pwInput ? pwInput.value : '';
      if (!pw) return;
      if (submitBtn) submitBtn.disabled = true;
      if (errEl) { errEl.hidden = true; errEl.textContent = ''; }
      const outcome = await onSubmit(pw);
      if (pwInput) pwInput.value = '';
      if (submitBtn) submitBtn.disabled = false;
      if (outcome && outcome.expired) {
        return;
      }
      if (outcome && outcome.ok) {
        close();
        return;
      }
      if (errEl) {
        errEl.textContent = (outcome && outcome.message) || '操作失败，请重试';
        errEl.hidden = false;
      }
    });
  });
}

function openFallbackConfirmModal({ item, onConfirm }) {
  const title = displayTitle(item) || String((item && item.title) || '当前条目');
  return openVaultModal('本期已下架', `
    <p class="vault-modal-desc">「${esc(title)}」已不在当前公开站点目录中，无法抓取站内正文快照。是否仍将当前页面卡片信息保存到私人收藏（标为未核验本机卡片）？</p>
    <div class="vault-modal-acts">
      <button type="button" class="btn-sec" data-vault-modal-close>取消</button>
      <button type="button" class="btn-pri" data-vault-confirm-fallback data-vault-primary>仍保存本机卡片（未核验）</button>
    </div>`, (wrap, close) => {
    const btn = wrap.querySelector('[data-vault-confirm-fallback]');
    if (!btn) return;
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      const res = await onConfirm();
      if (!res || !res.unauthorized) close();
    });
  });
}

function renderReceiptHTML(summary) {
  const statusLine = summary.partial_commit
    ? '已触发磁盘预留保护，仅提交部分条目（其余已延后）'
    : summary.identity_ok
      ? '对账一致（原样保留本机记录，未自动清空）'
      : '已完成导入（原样保留本机记录，未自动清空）';
  const rows = [
    ['总计提交', summary.total_received],
    ['补存站内全文', summary.imported_backfilled],
    ['存为旧卡', summary.imported_legacy_card],
    ['待核对（纯 ID）', summary.imported_pending_reconcile],
    ['已在私人收藏跳过', summary.skipped_existing_active],
    ['在回收站跳过（未复活）', summary.skipped_existing_trashed],
    ['批内重复跳过', summary.duplicate_in_batch],
    ['无效 / 失败', summary.invalid_count],
  ];
  if (summary.deferred_disk_guard > 0) {
    rows.push(['磁盘守卫延后', summary.deferred_disk_guard]);
  }
  const listHtml = rows.map(([k, v]) => `<div class="vault-receipt-row"><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`).join('');
  return `<div class="vault-receipt" data-vault-import-receipt data-identity-ok="${summary.identity_ok ? 'true' : 'false'}">
    <p class="vault-receipt-status">${esc(statusLine)}</p>
    <div class="vault-receipt-grid">${listHtml}</div>
    <p class="vault-receipt-eq">恒等式核验：${esc(summary.total_received)} = ${esc(summary.imported_backfilled)} + ${esc(summary.imported_legacy_card)} + ${esc(summary.imported_pending_reconcile)} + ${esc(summary.skipped_existing_active)} + ${esc(summary.skipped_existing_trashed)} + ${esc(summary.duplicate_in_batch)} + ${esc(summary.invalid_count)}${summary.deferred_disk_guard > 0 ? ` + ${esc(summary.deferred_disk_guard)}` : ''}</p>
  </div>`;
}

function openImportModal({ vault, storage, toast, onImported }) {
  const localState = inspect(storage);
  const localDisabled = localState.corrupted || !localState.items.length;
  const localHint = localState.corrupted
    ? '当前浏览器本机收藏数据已损坏，已阻止直接导入以保护原数据；请先到「本机记录」导出原始损坏数据。'
    : localState.items.length
      ? `检测到当前浏览器有 ${localState.items.length} 条本机收藏。导入采用并集去重，不会复活回收站条目，且保持原本地记录不动。`
      : '当前浏览器暂无本机收藏记录，也可选择此前导出的 JSON 文件导入。';

  return openVaultModal('导入本机旧收藏至私库', `
    <p class="vault-modal-desc">${esc(localHint)}</p>
    <div class="vault-import-actions">
      <button type="button" class="btn-pri" data-vault-import-local${localDisabled ? ' disabled' : ''}>导入当前浏览器本机收藏（${esc(localState.items.length)} 条）</button>
      <label class="btn-sec vault-file-label">
        <span>选择导出 JSON 文件导入</span>
        <input type="file" accept=".json,application/json" data-vault-import-file hidden>
      </label>
    </div>
    <p class="vault-form-err" data-vault-form-err hidden role="alert"></p>
    <div data-vault-receipt-host></div>
    <div class="vault-modal-acts">
      <button type="button" class="btn-sec" data-vault-modal-close>关闭</button>
    </div>`, (wrap) => {
    const localBtn = wrap.querySelector('[data-vault-import-local]');
    const fileInput = wrap.querySelector('[data-vault-import-file]');
    const errEl = wrap.querySelector('[data-vault-form-err]');
    const receiptHost = wrap.querySelector('[data-vault-receipt-host]');

    async function runImport(rawItems) {
      if (errEl) { errEl.hidden = true; errEl.textContent = ''; }
      if (localBtn) localBtn.disabled = true;
      const res = await vault.importCommit(rawItems);
      if (localBtn && !localDisabled) localBtn.disabled = false;
      if (res.ok && res.data) {
        const summary = V.buildReconciliationSummary(res.data);
        if (receiptHost) receiptHost.innerHTML = renderReceiptHTML(summary);
        if (typeof toast === 'function') toast(`导入完成：新增 ${summary.imported_total} 条（本机原记录保持不变）`);
        if (typeof onImported === 'function') onImported(summary);
        return;
      }
      if (res.status === 507 && res.data) {
        const summary = V.buildReconciliationSummary(res.data);
        if (receiptHost) receiptHost.innerHTML = renderReceiptHTML(summary);
        if (errEl) { errEl.textContent = DISK_GUARD_MSG; errEl.hidden = false; }
        if (typeof onImported === 'function') onImported(summary);
        return;
      }
      const msg = res.networkError || res.status >= 500
        ? '暂时没连上私人收藏服务，未导入，请稍后重试'
        : ((res.data && res.data.message) || '导入失败，请检查文件格式');
      if (errEl) { errEl.textContent = msg; errEl.hidden = false; }
    }

    if (localBtn) {
      localBtn.addEventListener('click', () => {
        const latest = inspect(storage);
        if (latest.corrupted) {
          if (errEl) { errEl.textContent = CORRUPTED_WRITE_MSG; errEl.hidden = false; }
          return;
        }
        if (!latest.items.length) {
          if (errEl) { errEl.textContent = '当前浏览器没有可导入的本机收藏'; errEl.hidden = false; }
          return;
        }
        runImport(latest.items);
      });
    }

    if (fileInput) {
      fileInput.addEventListener('change', () => {
        const file = fileInput.files && fileInput.files[0];
        if (!file) return;
        const reader = new FileReader();
        reader.onload = () => {
          const parsed = parseImportFileText(String(reader.result || ''));
          fileInput.value = '';
          if (!parsed.ok) {
            if (errEl) { errEl.textContent = parsed.message; errEl.hidden = false; }
            return;
          }
          runImport(parsed.items);
        };
        reader.onerror = () => {
          fileInput.value = '';
          if (errEl) { errEl.textContent = '读取文件失败，请重试'; errEl.hidden = false; }
        };
        reader.readAsText(file);
      });
    }
  });
}

/**
 * 统一收藏动作：已登录走显式 /ops/save 或 /ops/trash（绝不远程 toggle，仅 200 后亮星）；
 * 未登录走 PR #266 纯本机同步 toggle。
 */
function performFavoriteAction(item, opts) {
  const options = opts && typeof opts === 'object' ? opts : {};
  const vault = options.vault || getVault(options);
  const storage = storageOf(options);
  const toast = typeof options.toast === 'function' ? options.toast : null;
  const onSync = typeof options.onSync === 'function' ? options.onSync : null;

  if (vault && vault.isPendingOrUnavailable) {
    const msg = vault.serviceErrorKind === 'rate_limited' ? RATE_LIMITED_MSG : OFFLINE_ACTION_MSG;
    if (toast) toast(msg);
    if (onSync) onSync({ mode: 'vault', action: 'blocked_offline', res: { ok: false, networkError: true } });
    return Promise.resolve({ ok: false, mode: 'vault', on: false, blocked: true });
  }

  if (!vault || !vault.authenticated) {
    const res = toggle(item, storage, { now: options.now });
    if (onSync) onSync({ mode: 'local', res });
    if (!res.ok) {
      if (toast) toast(res.message || QUOTA_ERROR_MSG);
      return Promise.resolve({ ok: false, mode: 'local', on: false, res });
    }
    if (toast) {
      if (res.on) {
        toast('已收藏，只存在这台设备的浏览器里，换手机或清理数据会消失');
      } else if (res.removed) {
        const removedSnap = res.removed;
        const removedIdx = res.index;
        toast('已取消收藏', {
          duration: 6000,
          actionLabel: '撤销',
          onAction: () => {
            const restored = restore(removedSnap, removedIdx, storage);
            if (onSync) onSync({ mode: 'local', res: restored });
            toast(restored.ok ? '已恢复收藏' : (restored.message || QUOTA_ERROR_MSG));
          },
        });
      } else {
        toast('已取消收藏');
      }
    }
    return Promise.resolve({ ok: true, mode: 'local', on: res.on, res });
  }

  return (async () => {
    const existing = vault.lookupEntry(item);
    if (existing && existing.state === 'active') {
      const res = await vault.trashFavorite(existing.favorite_id, existing.rev);
      if (res.inFlight) return { ok: false, mode: 'vault', inFlight: true, on: true };
      if (res.ok && res.data) {
        if (onSync) onSync({ mode: 'vault', action: 'trash', res });
        if (toast) {
          const favId = res.data.favorite_id;
          const rev = res.data.rev;
          toast('已移入回收站', {
            duration: 6000,
            actionLabel: '撤销',
            onAction: async () => {
              const undoRes = await vault.restoreFavorite(favId, rev);
              if (onSync) onSync({ mode: 'vault', action: 'restore', res: undoRes });
              if (undoRes.ok) toast('已从回收站恢复');
              else if (undoRes.status === 409) toast(REV_CONFLICT_MSG);
              else if (!undoRes.unauthorized) toast(OFFLINE_ACTION_MSG);
            },
          });
        }
        return { ok: true, mode: 'vault', on: false, res };
      }
      if (onSync) onSync({ mode: 'vault', action: 'trash_error', res });
      if (res.unauthorized) return { ok: false, mode: 'vault', on: false, unauthorized: true, res };
      if (res.status === 409 && res.errorCode === 'REV_CONFLICT') {
        if (toast) toast(REV_CONFLICT_MSG);
      } else if (res.status === 429) {
        if (toast) toast(RATE_LIMITED_MSG);
      } else if (toast) {
        toast(OFFLINE_ACTION_MSG);
      }
      return { ok: false, mode: 'vault', on: true, res };
    }

    const res = await vault.saveItem(item);
    if (res.inFlight) return { ok: false, mode: 'vault', inFlight: true, on: false };
    if (res.ok && res.data) {
      if (onSync) onSync({ mode: 'vault', action: 'save', res });
      if (toast) toast(V.completenessLabel(res.data));
      return { ok: true, mode: 'vault', on: true, res };
    }
    if (res.unauthorized || res.stale) {
      if (onSync) onSync({ mode: 'vault', action: 'unauthorized', res });
      return { ok: false, mode: 'vault', on: false, unauthorized: Boolean(res.unauthorized), stale: Boolean(res.stale), res };
    }
    if (res.status === 409 && res.data && res.data.error === 'IN_TRASH') {
      const favId = res.data.favorite_id;
      const rev = res.data.rev;
      if (onSync) onSync({ mode: 'vault', action: 'in_trash', res });
      if (toast) {
        toast('该条已在回收站中', {
          duration: 8000,
          actionLabel: '从回收站恢复',
          onAction: async () => {
            const restoreRes = await vault.restoreFavorite(favId, rev);
            if (onSync) onSync({ mode: 'vault', action: 'restore', res: restoreRes });
            if (restoreRes.ok) toast('已从回收站恢复');
            else if (restoreRes.status === 409) toast(REV_CONFLICT_MSG);
            else if (!restoreRes.unauthorized) toast(OFFLINE_ACTION_MSG);
          },
        });
      }
      return { ok: false, mode: 'vault', on: false, inTrash: true, res };
    }
    if (res.status === 410 && res.data && res.data.error === 'NOT_IN_SITE') {
      const confirmFallback = async () => {
        const fbRes = await vault.saveItem(item, { fallbackCard: V.buildFallbackCard(item) });
        if (onSync) onSync({ mode: 'vault', action: 'save_fallback', res: fbRes });
        if (fbRes.ok && fbRes.data) {
          if (toast) toast(V.completenessLabel(fbRes.data));
        } else if (fbRes.status === 507) {
          if (toast) toast(DISK_GUARD_MSG);
        } else if (!fbRes.unauthorized && toast) {
          toast(OFFLINE_ACTION_MSG);
        }
        return fbRes;
      };
      if (typeof options.onNotInSite === 'function') {
        options.onNotInSite(item, confirmFallback);
      } else if (typeof document !== 'undefined') {
        openFallbackConfirmModal({ item, onConfirm: confirmFallback });
      } else if (toast) {
        toast('本期已下架，无法抓取站内快照');
      }
      return { ok: false, mode: 'vault', on: false, notInSite: true, res };
    }
    if (res.status === 409 && res.data && res.data.error === 'REV_CONFLICT') {
      if (onSync) onSync({ mode: 'vault', action: 'rev_conflict', res });
      if (toast) toast(REV_CONFLICT_MSG);
      return { ok: false, mode: 'vault', on: false, res };
    }
    if (res.status === 507 || (res.data && res.data.error === 'DISK_GUARD_ACTIVE')) {
      if (toast) toast(DISK_GUARD_MSG);
      return { ok: false, mode: 'vault', on: false, diskGuard: true, res };
    }
    if (res.status === 429) {
      if (toast) toast(RATE_LIMITED_MSG);
      return { ok: false, mode: 'vault', on: false, rateLimited: true, res };
    }
    if (toast) toast(OFFLINE_ACTION_MSG);
    return { ok: false, mode: 'vault', on: false, res };
  })();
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
  const vault = getVault(ctx);
  const onChange = ctx && ctx.onChange;
  const toast = ctx && ctx.toast;
  host.innerHTML = '';
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'rebang-fav-btn fav';
  btn.setAttribute('data-favorite-button', item.id);
  function isNowOn() {
    if (vault && vault.authenticated) return vault.isActive(item);
    if (vault && vault.isPendingOrUnavailable) return false;
    return isFavorite(item.id, storage);
  }
  function sync() {
    const on = isNowOn();
    btn.classList.toggle('on', on);
    btn.textContent = on ? '取消收藏' : '收藏这条';
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  }
  btn.addEventListener('click', (event) => {
    event.preventDefault();
    event.stopPropagation();
    if (vault && (vault.authenticated || vault.isPendingOrUnavailable)) {
      btn.disabled = true;
      performFavoriteAction(item, {
        vault,
        storage,
        toast,
        onSync: () => {
          sync();
          if (typeof onChange === 'function') onChange([], isNowOn());
        },
      }).finally(() => {
        btn.disabled = false;
        sync();
      });
      return;
    }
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
  const vault = getVault(ctx);
  const openItem = (ctx && ctx.openItem) || function () {};
  const openVaultItem = (ctx && ctx.openVaultItem) || null;
  el.innerHTML = `
    <div class="rebang-favorites sub">
      <h2 class="ch sh">收藏</h2>
      <div class="vault-head" data-vault-head hidden></div>
      <div class="vault-meta-bar" data-vault-meta hidden></div>
      <div class="vault-panel" data-vault-panel hidden>
        <div class="list" data-vault-list></div>
        <div data-vault-foot></div>
      </div>
      <div class="local-fav-panel" data-local-panel>
        <div class="fav-toolbar" data-favorites-toolbar>
          <p class="desc" data-favorites-note>${esc(DEVICE_NOTE)} ${esc(LOCAL_EXPORT_NOTE)}。</p>
          <button type="button" class="fav-export-btn" data-favorites-export>导出本机记录</button>
        </div>
        <div class="list" data-favorites-list></div>
        <div data-favorites-foot></div>
      </div>
    </div>`;

  let shown = 0, obs = null, revision = 0;
  let localRendered = false;
  let justMounted = false;
  let pointerActive = false;
  let pointerWasTouch = false;
  let deferredFlushTimer = null;
  let pointerSafetyTimer = null;
  const deferredTasks = [];
  let activeTab = vault && (vault.authenticated || vault.isPendingOrUnavailable) ? 'active' : 'local'; // 'active' | 'trashed' | 'local'
  let sourceFilter = '';
  let vaultItems = [];
  let vaultNextCursor = null;
  let vaultLoading = false;
  let vaultError = false;
  let vaultErrorRateLimited = false;
  let vaultReqSeq = 0;
  const knownSources = new Map();

  function flushDeferred() {
    if (deferredFlushTimer) {
      clearTimeout(deferredFlushTimer);
      deferredFlushTimer = null;
    }
    if (pointerSafetyTimer) {
      clearTimeout(pointerSafetyTimer);
      pointerSafetyTimer = null;
    }
    pointerActive = false;
    pointerWasTouch = false;
    while (deferredTasks.length) {
      const fn = deferredTasks.shift();
      try { fn(); } catch (e) { /* 隔离单条延迟更新异常 */ }
    }
  }

  function scheduleFlush(delayMs) {
    if (deferredFlushTimer) clearTimeout(deferredFlushTimer);
    deferredFlushTimer = setTimeout(flushDeferred, delayMs);
  }

  function runWhenPointerIdle(fn) {
    if (!pointerActive) {
      fn();
      return;
    }
    deferredTasks.push(fn);
  }

  if (typeof el.addEventListener === 'function') {
    const onPointerBegin = (ev) => {
      if (deferredFlushTimer) {
        clearTimeout(deferredFlushTimer);
        deferredFlushTimer = null;
      }
      pointerActive = true;
      if (ev && (ev.type === 'touchstart' || ev.pointerType === 'touch')) {
        pointerWasTouch = true;
      }
      if (pointerSafetyTimer) clearTimeout(pointerSafetyTimer);
      pointerSafetyTimer = setTimeout(flushDeferred, 5000);
    };
    el.addEventListener('pointerdown', onPointerBegin, true);
    el.addEventListener('mousedown', onPointerBegin, true);
    el.addEventListener('touchstart', onPointerBegin, true);
    el.addEventListener('click', () => {
      if (pointerActive || deferredTasks.length) scheduleFlush(0);
    }, true);
  }
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    const onPointerRelease = (ev) => {
      if (!pointerActive) return;
      if (ev && ev.type === 'blur' && ev.target !== window) return;
      const isCancel = ev && (
        ev.type === 'pointercancel'
        || ev.type === 'touchcancel'
        || ev.type === 'blur'
        || ev.type === 'dragstart'
      );
      if (isCancel) {
        scheduleFlush(0);
        return;
      }
      const isTouchEnd = ev && (ev.type === 'touchend' || ev.pointerType === 'touch');
      // 鼠标 pointerup/mouseup 与 click 同一任务同步派发；触摸 touchend 到合成 click 可能跨任务
      scheduleFlush(isTouchEnd || pointerWasTouch ? 350 : 0);
    };
    window.addEventListener('pointerup', onPointerRelease, true);
    window.addEventListener('mouseup', onPointerRelease, true);
    window.addEventListener('touchend', onPointerRelease, true);
    window.addEventListener('pointercancel', onPointerRelease, true);
    window.addEventListener('touchcancel', onPointerRelease, true);
    window.addEventListener('dragstart', onPointerRelease, true);
    window.addEventListener('blur', onPointerRelease, false);
  }

  function clearVaultListDOM() {
    vaultReqSeq++;
    vaultItems = [];
    vaultNextCursor = null;
    vaultLoading = false;
    vaultError = false;
    vaultErrorRateLimited = false;
    knownSources.clear();
    sourceFilter = '';
    const listEl = el.querySelector('[data-vault-list]');
    const footEl = el.querySelector('[data-vault-foot]');
    const metaEl = el.querySelector('[data-vault-meta]');
    if (listEl) listEl.innerHTML = '';
    if (footEl) footEl.innerHTML = '';
    if (metaEl) { metaEl.innerHTML = ''; metaEl.hidden = true; }
  }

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
      runWhenPointerIdle(() => {
        if (current === revision && node.isConnected) node.outerHTML = rowHTML(live || item, state);
      });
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

  function renderVaultHeader() {
    const headEl = el.querySelector('[data-vault-head]');
    const metaEl = el.querySelector('[data-vault-meta]');
    const vaultPanel = el.querySelector('[data-vault-panel]');
    const localPanel = el.querySelector('[data-local-panel]');
    if (!headEl || !metaEl || !vaultPanel || !localPanel) return;

    if (!vault || vault.availability === 'unavailable') {
      headEl.hidden = true;
      metaEl.hidden = true;
      vaultPanel.hidden = true;
      localPanel.hidden = false;
      el.dataset.vaultMode = 'local';
      return;
    }

    const showVaultSession = vault.authenticated || (vault.serviceError && vault.hasHint());
    if (!showVaultSession) {
      if (vault.availability === 'available') {
        if (headEl.hidden || !headEl.querySelector('[data-vault-open-login]')) {
          headEl.hidden = false;
          headEl.innerHTML = `<div class="vault-anon-bar">
            <span class="vault-anon-label">当前为本机收藏</span>
            <button type="button" class="fav-export-btn vault-login-btn" data-vault-open-login>登录私人收藏</button>
          </div>`;
        }
      } else {
        headEl.hidden = true;
      }
      metaEl.hidden = true;
      vaultPanel.hidden = true;
      localPanel.hidden = false;
      el.dataset.vaultMode = 'local';
      return;
    }

    el.dataset.vaultMode = activeTab;
    headEl.hidden = false;
    const sourceOptions = ['<option value="">全部来源</option>']
      .concat([...knownSources.entries()].map(([sid, sname]) => (
        `<option value="${esc(sid)}"${sourceFilter === sid ? ' selected' : ''}>${esc(sname || sid)}</option>`
      ))).join('');

    const showFilters = activeTab === 'active' || activeTab === 'trashed';
    headEl.innerHTML = `
      <div class="vault-tabs" role="tablist" aria-label="收藏视图切换">
        <button type="button" class="vault-tab${activeTab === 'active' ? ' on' : ''}" role="tab" aria-selected="${activeTab === 'active'}" data-vault-tab="active">私人收藏</button>
        <button type="button" class="vault-tab${activeTab === 'trashed' ? ' on' : ''}" role="tab" aria-selected="${activeTab === 'trashed'}" data-vault-tab="trashed">回收站</button>
        <button type="button" class="vault-tab${activeTab === 'local' ? ' on' : ''}" role="tab" aria-selected="${activeTab === 'local'}" data-vault-tab="local">本机记录</button>
      </div>
      <div class="vault-controls">
        ${showFilters ? `<select class="sf-select vault-source-select" data-vault-source-filter aria-label="按来源筛选">${sourceOptions}</select>` : '<span class="vault-controls-spacer"></span>'}
        <div class="vault-actions">
          <button type="button" class="vault-act-btn" data-vault-open-import>导入本机</button>
          <button type="button" class="vault-act-btn" data-vault-open-export>导出 ZIP</button>
          <button type="button" class="vault-act-btn" data-vault-logout>登出</button>
          <button type="button" class="vault-act-btn is-danger" data-vault-open-revoke>全设备下线</button>
        </div>
      </div>`;

    if (showFilters) {
      const backupText = vault.lastLocalBackupAt && V
        ? `最近本地快照备份：${V.formatBeijingTime(vault.lastLocalBackupAt)}（DO 本地加密快照）`
        : '最近本地快照备份：尚未完成（DO 本地加密快照）';
      const diskWarn = vault.diskGuard && vault.diskGuard.active
        ? `<div class="vault-disk-warn" role="alert">${esc(DISK_GUARD_MSG)}</div>`
        : '';
      metaEl.hidden = false;
      metaEl.innerHTML = `<div class="vault-backup-line" data-vault-backup-line>${esc(backupText)}</div>${diskWarn}`;
      vaultPanel.hidden = false;
      localPanel.hidden = true;
    } else {
      metaEl.hidden = true;
      vaultPanel.hidden = true;
      localPanel.hidden = false;
    }
  }

  function renderVaultList() {
    const listEl = el.querySelector('[data-vault-list]');
    const footEl = el.querySelector('[data-vault-foot]');
    if (!listEl || !footEl) return;

    if (vaultError || (vault && vault.serviceError && !vaultItems.length)) {
      const isRateLimited = vaultErrorRateLimited || (vault && vault.serviceErrorKind === 'rate_limited');
      const heading = isRateLimited ? RATE_LIMITED_MSG : SERVICE_UNREACHABLE_MSG;
      const bodyCopy = isRateLimited
        ? '当前访问私人收藏服务频率较高，你的登录态和已保存收藏均正常保留，请稍后重试。'
        : '暂时无法连接私人收藏服务，已保存的收藏未被清空，请稍后重试。';
      listEl.innerHTML = `<section class="vault-error-box" data-vault-error${isRateLimited ? ' data-vault-rate-limited="1"' : ''} role="alert">
        <h3>${esc(heading)}</h3>
        <p>${esc(bodyCopy)}</p>
        <div class="fav-corrupted-acts">
          <button type="button" class="btn-pri" data-vault-retry>重试</button>
        </div>
      </section>`;
      footEl.innerHTML = '';
      return;
    }

    if (vaultLoading && !vaultItems.length) {
      listEl.innerHTML = '<p class="muted" data-vault-loading>正在加载私人收藏…</p>';
      footEl.innerHTML = '';
      return;
    }

    if (!vaultItems.length) {
      if (activeTab === 'trashed') {
        listEl.innerHTML = '<div class="empty-state" data-vault-empty><h3>回收站是空的</h3><p>取消收藏的条目会暂存在这里，随时可恢复。</p></div>';
      } else if (sourceFilter) {
        listEl.innerHTML = '<div class="empty-state" data-vault-empty><h3>当前来源暂无收藏</h3><p>切换为「全部来源」可查看其余收藏。</p></div>';
      } else {
        const browse = '<button type="button" class="btn-pri" data-favorites-browse>去看看频道</button>';
        listEl.innerHTML = L ? L.emptyStateHTML('fav', '私人收藏还是空的', '在文章或卡片点星标即可同步保存到私人收藏库。', browse, 'data-vault-empty')
          : `<div class="empty-state" data-vault-empty><h3>私人收藏还是空的</h3><p>在文章或卡片点星标即可同步保存到私人收藏库。</p>${browse}</div>`;
      }
      footEl.innerHTML = '';
      return;
    }

    listEl.innerHTML = vaultItems.map((it) => vaultRowHTML(it, activeTab)).join('');
    if (vaultNextCursor) {
      footEl.innerHTML = `<div class="vault-more-wrap"><button type="button" class="btn-sec" data-vault-load-more>${vaultLoading ? '正在加载…' : '加载更多'}</button></div>`;
    } else {
      footEl.innerHTML = endHint();
    }
  }

  async function loadVaultPage({ reset = true } = {}) {
    if (!vault || (!vault.authenticated && !vault.serviceError)) return;
    if (activeTab !== 'active' && activeTab !== 'trashed') return;
    const seq = ++vaultReqSeq;
    const reqEpoch = vault.sessionEpoch;
    vaultLoading = true;
    if (reset) {
      vaultError = false;
      vaultErrorRateLimited = false;
      vaultNextCursor = null;
    }
    renderVaultList();
    const res = await vault.listItems({
      state: activeTab,
      source: sourceFilter,
      cursor: reset ? '' : (vaultNextCursor || ''),
      limit: PAGE,
    });
    if (seq !== vaultReqSeq || res.stale || reqEpoch !== vault.sessionEpoch) return;
    vaultLoading = false;
    if (res.ok && res.data && Array.isArray(res.data.items)) {
      if (!vault.authenticated) return;
      vaultError = false;
      vaultErrorRateLimited = false;
      if (reset) vaultItems = res.data.items;
      else vaultItems = vaultItems.concat(res.data.items);
      vaultNextCursor = res.data.next_cursor || null;
      for (const it of res.data.items) {
        if (it && it.source_id) {
          knownSources.set(it.source_id, it.source_name || it.author_name || it.source_id);
        }
      }
      renderVaultHeader();
      renderVaultList();
      return;
    }
    if (res.unauthorized) {
      activeTab = 'local';
      clearVaultListDOM();
      renderVaultHeader();
      refreshLocal();
      return;
    }
    vaultError = true;
    vaultErrorRateLimited = res.status === 429;
    renderVaultHeader();
    renderVaultList();
  }

  function refreshLocal() {
    const state = inspect(storage);
    revision++;
    shown = renderList(el, state, row, shown);
    localRendered = true;
    if (!state.corrupted) {
      checkRows();
      watch();
    } else if (obs) {
      obs.disconnect();
    }
    return state.items;
  }

  function refresh(opts) {
    const probeVault = Boolean(opts && opts.probeVault);
    const skipLocalRender = Boolean(opts && opts.skipLocalRender);
    const localItems = skipLocalRender && localRendered ? load(storage) : refreshLocal();
    if (vault) {
      if ((vault.authenticated || (vault.serviceError && vault.hasHint())) && activeTab === 'local' && !el.dataset.userPickedLocal) {
        activeTab = 'active';
      } else if (!vault.authenticated && !vault.serviceError && activeTab !== 'local') {
        activeTab = 'local';
      }
      renderVaultHeader();
      if (probeVault && (vault.availability === 'unknown' || (vault.serviceError && vault.hasHint()))) {
        vault.probeStatus({ force: Boolean(vault.serviceError) }).then((st) => {
          if (!st || st.stale) return;
          runWhenPointerIdle(() => {
            if (vault.authenticated) {
              if (!el.dataset.userPickedLocal) activeTab = 'active';
              renderVaultHeader();
              if (vault.serviceError) {
                vaultError = true;
                vaultErrorRateLimited = vault.serviceErrorKind === 'rate_limited';
                renderVaultList();
              } else {
                loadVaultPage({ reset: true });
              }
            } else if (vault.serviceError && vault.hasHint()) {
              activeTab = 'active';
              vaultError = true;
              vaultErrorRateLimited = vault.serviceErrorKind === 'rate_limited';
              renderVaultHeader();
              renderVaultList();
            } else {
              renderVaultHeader();
            }
            if (typeof ctx?.onFavoritesChange === 'function') ctx.onFavoritesChange([], vault.authenticated);
          });
        });
      } else if (vault.authenticated && (activeTab === 'active' || activeTab === 'trashed')) {
        if (vault.serviceError) {
          vaultError = true;
          vaultErrorRateLimited = vault.serviceErrorKind === 'rate_limited';
          renderVaultList();
        } else {
          loadVaultPage({ reset: true });
        }
      } else if (vault.serviceError && vault.hasHint() && (activeTab === 'active' || activeTab === 'trashed')) {
        vaultError = true;
        vaultErrorRateLimited = vault.serviceErrorKind === 'rate_limited';
        renderVaultList();
      }
    }
    return localItems;
  }

  function onViewShown() {
    const skipLocal = justMounted;
    justMounted = false;
    refresh({ probeVault: true, skipLocalRender: skipLocal });
  }

  function notifyChange(items, on) {
    refreshLocal();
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

  const headEl = el.querySelector('[data-vault-head]');
  if (headEl) {
    headEl.addEventListener('click', async (event) => {
      const tabBtn = event.target.closest('[data-vault-tab]');
      if (tabBtn) {
        const nextTab = tabBtn.dataset.vaultTab;
        if (nextTab === 'local') el.dataset.userPickedLocal = '1';
        else delete el.dataset.userPickedLocal;
        activeTab = nextTab;
        vaultItems = [];
        vaultNextCursor = null;
        renderVaultHeader();
        if (nextTab === 'active' || nextTab === 'trashed') {
          loadVaultPage({ reset: true });
        } else {
          refreshLocal();
        }
        return;
      }
      if (event.target.closest('[data-vault-open-login]')) {
        openLoginModal({
          vault,
          toast: ctx?.toast,
          onSuccess: () => {
            delete el.dataset.userPickedLocal;
            activeTab = 'active';
            renderVaultHeader();
            loadVaultPage({ reset: true });
            if (typeof ctx?.onFavoritesChange === 'function') ctx.onFavoritesChange([], true);
          },
        });
        return;
      }
      if (event.target.closest('[data-vault-logout]')) {
        const res = await vault.logout();
        if (res.ok || res.unauthorized) {
          activeTab = 'local';
          clearVaultListDOM();
          renderVaultHeader();
          refreshLocal();
          ctx?.onVaultCloseReader?.();
          ctx?.onFavoritesChange?.([], false);
          ctx?.toast?.('已退出私人收藏');
        } else {
          ctx?.toast?.(res.status === 429 ? RATE_LIMITED_MSG : OFFLINE_ACTION_MSG);
        }
        return;
      }
      if (event.target.closest('[data-vault-open-revoke]')) {
        openReauthModal({
          title: '全部设备下线',
          desc: '确认密码后将立即撤销所有已登录设备的私人收藏会话（包括当前设备）。',
          submitLabel: '确认全部下线',
          onSubmit: async (pw) => {
            const res = await vault.revokeAll(pw);
            if (res.ok) {
              activeTab = 'local';
              clearVaultListDOM();
              renderVaultHeader();
              refreshLocal();
              ctx?.onVaultCloseReader?.();
              ctx?.onFavoritesChange?.([], false);
              ctx?.toast?.(`已将全部设备下线（共 ${res.data?.revoked_count ?? 0} 个会话）`);
              return { ok: true };
            }
            if (res.unauthorized) return { ok: false, expired: true };
            if (res.status === 429) return { ok: false, message: '尝试次数过多，请稍后再试' };
            if (res.status === 401) return { ok: false, message: '密码不正确，请重试' };
            return { ok: false, message: '暂时没连上服务，请稍后重试' };
          },
        });
        return;
      }
      if (event.target.closest('[data-vault-open-export]')) {
        openReauthModal({
          title: '导出私人收藏 ZIP',
          desc: '确认密码后将获取一次性 60 秒下载票据，由浏览器直接流式下载完整 ZIP（含 JSON、Markdown 与已存图片）。',
          submitLabel: '确认并下载 ZIP',
          onSubmit: async (pw) => {
            const res = await vault.issueExportTicket(pw);
            if (res.ok && res.data && res.data.download_url) {
              const started = vault.triggerNativeExportDownload(res.data.download_url, ctx?.triggerExportDownload);
              ctx?.toast?.(started ? '已开始下载私人收藏 ZIP' : '下载链接校验失败');
              return { ok: started, message: started ? '' : '下载链接无效' };
            }
            if (res.unauthorized) return { ok: false, expired: true };
            if (res.status === 429) return { ok: false, message: '尝试次数过多，请稍后再试' };
            if (res.status === 401) return { ok: false, message: '密码不正确，请重试' };
            return { ok: false, message: '暂时没连上服务，请稍后重试' };
          },
        });
        return;
      }
      if (event.target.closest('[data-vault-open-import]')) {
        openImportModal({
          vault,
          storage,
          toast: ctx?.toast,
          onImported: () => {
            if (activeTab === 'active') loadVaultPage({ reset: true });
            ctx?.onFavoritesChange?.([], true);
          },
        });
      }
    });

    headEl.addEventListener('change', (event) => {
      const sel = event.target.closest('[data-vault-source-filter]');
      if (!sel) return;
      sourceFilter = sel.value || '';
      vaultItems = [];
      vaultNextCursor = null;
      loadVaultPage({ reset: true });
    });
  }

  const vaultPanel = el.querySelector('[data-vault-panel]');
  if (vaultPanel) {
    vaultPanel.addEventListener('click', async (event) => {
      if (event.target.closest('[data-favorites-browse]')) { ctx?.showChannels?.(); return; }
      if (event.target.closest('[data-vault-retry]')) {
        vaultError = false;
        vaultErrorRateLimited = false;
        const st = await vault.probeStatus({ force: true });
        if (st && st.ok && vault.authenticated) {
          renderVaultHeader();
          loadVaultPage({ reset: true });
        } else {
          vaultError = true;
          vaultErrorRateLimited = Boolean((st && st.rateLimited) || vault.serviceErrorKind === 'rate_limited');
          renderVaultHeader();
          renderVaultList();
        }
        return;
      }
      if (event.target.closest('[data-vault-load-more]')) {
        if (!vaultLoading && vaultNextCursor) loadVaultPage({ reset: false });
        return;
      }
      const restoreBtn = event.target.closest('[data-vault-row-restore]');
      if (restoreBtn) {
        event.stopPropagation();
        const favId = restoreBtn.dataset.vaultRowRestore;
        const rev = Number(restoreBtn.dataset.vaultRev) || 1;
        restoreBtn.disabled = true;
        const res = await vault.restoreFavorite(favId, rev);
        restoreBtn.disabled = false;
        if (res.ok) {
          ctx?.toast?.('已从回收站恢复');
          ctx?.onFavoritesChange?.([], true);
          loadVaultPage({ reset: true });
        } else if (res.status === 409) {
          ctx?.toast?.(REV_CONFLICT_MSG);
          loadVaultPage({ reset: true });
        } else if (!res.unauthorized) {
          ctx?.toast?.(OFFLINE_ACTION_MSG);
        }
        return;
      }
      const trashBtn = event.target.closest('[data-vault-row-trash]');
      if (trashBtn) {
        event.stopPropagation();
        const favId = trashBtn.dataset.vaultRowTrash;
        const rev = Number(trashBtn.dataset.vaultRev) || 1;
        trashBtn.disabled = true;
        const res = await vault.trashFavorite(favId, rev);
        trashBtn.disabled = false;
        if (res.ok && res.data) {
          const nextRev = res.data.rev;
          ctx?.onFavoritesChange?.([], false);
          loadVaultPage({ reset: true });
          ctx?.toast?.('已移入回收站', {
            duration: 6000,
            actionLabel: '撤销',
            onAction: async () => {
              const undoRes = await vault.restoreFavorite(favId, nextRev);
              if (undoRes.ok) {
                ctx?.toast?.('已从回收站恢复');
                ctx?.onFavoritesChange?.([], true);
                loadVaultPage({ reset: true });
              } else if (!undoRes.unauthorized) {
                ctx?.toast?.(OFFLINE_ACTION_MSG);
              }
            },
          });
        } else if (res.status === 409) {
          ctx?.toast?.(REV_CONFLICT_MSG);
          loadVaultPage({ reset: true });
        } else if (!res.unauthorized) {
          ctx?.toast?.(OFFLINE_ACTION_MSG);
        }
        return;
      }
      const rowEl = event.target.closest('[data-vault-fav-id]');
      if (rowEl && openVaultItem) {
        openVaultItem(rowEl.dataset.vaultFavId);
      }
    });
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
          refreshLocal();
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

  if (vault && typeof vault.subscribe === 'function') {
    vault.subscribe((evType, detail) => {
      if (evType === 'session_expired') {
        const wasVaultTab = activeTab !== 'local';
        activeTab = 'local';
        clearVaultListDOM();
        renderVaultHeader();
        if (wasVaultTab || !localRendered) refreshLocal();
      } else if (evType === 'auth_changed') {
        if (!vault.authenticated) {
          const wasVaultTab = activeTab !== 'local';
          activeTab = 'local';
          clearVaultListDOM();
          if (wasVaultTab) {
            renderVaultHeader();
            refreshLocal();
          } else {
            runWhenPointerIdle(() => {
              renderVaultHeader();
              if (!localRendered) refreshLocal();
            });
          }
        } else {
          runWhenPointerIdle(renderVaultHeader);
        }
      } else if (evType === 'availability_changed') {
        const wasVaultTab = activeTab !== 'local';
        if (vault.availability === 'unavailable') {
          activeTab = 'local';
          clearVaultListDOM();
        }
        if (wasVaultTab) {
          renderVaultHeader();
          refreshLocal();
        } else {
          runWhenPointerIdle(() => {
            renderVaultHeader();
            if (!localRendered) refreshLocal();
          });
        }
      } else if (evType === 'service_error') {
        vaultReqSeq++;
        if (activeTab === 'active' || activeTab === 'trashed') {
          renderVaultHeader();
          vaultError = true;
          vaultErrorRateLimited = Boolean((detail && detail.rateLimited) || vault.serviceErrorKind === 'rate_limited');
          renderVaultList();
        } else {
          runWhenPointerIdle(renderVaultHeader);
        }
      }
    });
  }

  refresh();
  justMounted = true;
  Promise.resolve().then(() => { justMounted = false; });
  if (ctx) ctx.onChange = (function (prev) {
    return function () {
      notifyChange.apply(this, arguments);
      if (typeof prev === 'function') prev.apply(this, arguments);
    };
  }(ctx.onChange));

  return {
    refresh,
    onViewShown,
    reloadVaultList: () => loadVaultPage({ reset: true }),
    exportFavorites: exportCurrent,
    openLogin: (notice) => openLoginModal({
      vault,
      toast: ctx?.toast,
      notice,
      onSuccess: () => {
        delete el.dataset.userPickedLocal;
        activeTab = 'active';
        renderVaultHeader();
        loadVaultPage({ reset: true });
        ctx?.onFavoritesChange?.([], true);
      },
    }),
    attachButton: (host, item) => attachButton(host, item, { storage, vault, onChange: notifyChange, toast: ctx && ctx.toast }),
  };
}

const api = {
  STORAGE_KEY, DEVICE_NOTE, LOCAL_EXPORT_NOTE, EMPTY_TITLE, EMPTY_TEXT,
  QUOTA_ERROR_MSG, STORAGE_ERROR_MSG, CORRUPTED_WRITE_MSG,
  LEGACY_NO_TITLE, UNTITLED_SNAPSHOT, UNTRANSLATED_SNAPSHOT,
  OFFLINE_ACTION_MSG, RATE_LIMITED_MSG, SERVICE_UNREACHABLE_MSG, DISK_GUARD_MSG, REV_CONFLICT_MSG,
  snapshot, inspect, load, save, resetCorrupted, list, isFavorite, add, remove, restore, toggle,
  attachButton, mount, displayTitle, displaySummary, snapshotDisplay, rowHTML, vaultRowHTML,
  buildExportPayload, buildCorruptedExportPayload, parseImportFileText,
  performFavoriteAction, openLoginModal, openReauthModal, openFallbackConfirmModal,
  openImportModal, closeVaultModal, renderReceiptHTML,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = api;
}
if (typeof window !== 'undefined') {
  window.RebangFavorites = api;
  register('favorites', mount);
}

})();

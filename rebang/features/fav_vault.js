'use strict';
(function () {
/**
 * 拾光资讯 L2 单用户持久收藏私库前端客户端（item:925）。
 *
 * 严格对齐 L1 后端 rebang/fav_server/http_app.py 与 service.py：
 * - M11：匿名访客零 /api/fav/* 请求；仅打开收藏页或存在本机已登录提示时按需探测 /auth/status；
 *        遇 404 或非 JSON（未部署 HTML）静默回退本机模式，不弹报错干扰。
 * - M3：登录后拉取 /state 缓存于内存，驱动全部 5 处入口实时亮星与显式 save/trash/restore（禁止远程 toggle）。
 * - M13：导出 ZIP 走二次验密申请一次性票据 + 浏览器原生直链下载，严禁 fetch 吞全量 ZIP 进内存。
 * - 静态 XSS 门禁：零 eval / new Function / on*= / 内联 <script> / 正则 lookbehind。
 * - 隐私防追踪：外链图（remote_not_fetched）默认不自动发起外站图片请求。
 */
const API_PREFIX = '/api/fav/v1';
const HINT_STORAGE_KEY = 'sg_fav_vault_hint_v1';
const MEDIA_URL_RE = /^\/api\/fav\/v1\/media\/[0-9a-f]{64}$/;
const EXPORT_URL_RE = /^\/api\/fav\/v1\/export\/download\/[A-Za-z0-9_-]{8,128}$/;
const HOT_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

const L = typeof module !== 'undefined' && module.exports ? require('../lib.js') : window.RebangLib;

function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function safeHttpUrl(value) {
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

function safeVaultMediaUrl(value) {
  if (typeof value !== 'string') return '';
  const trimmed = value.trim();
  return MEDIA_URL_RE.test(trimmed) ? trimmed : '';
}

function safeExportDownloadUrl(value) {
  if (typeof value !== 'string') return '';
  const trimmed = value.trim();
  return EXPORT_URL_RE.test(trimmed) ? trimmed : '';
}

function generateOpId(prefix) {
  const tag = typeof prefix === 'string' && prefix ? prefix : 'op';
  if (typeof crypto !== 'undefined') {
    if (typeof crypto.randomUUID === 'function') {
      return `${tag}_${crypto.randomUUID()}`;
    }
    if (typeof crypto.getRandomValues === 'function') {
      const bytes = new Uint8Array(16);
      crypto.getRandomValues(bytes);
      const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
      return `${tag}_${hex}`;
    }
  }
  const ts = Date.now().toString(36);
  const r1 = Math.floor(Math.random() * 0x100000000).toString(16).padStart(8, '0');
  const r2 = Math.floor(Math.random() * 0x100000000).toString(16).padStart(8, '0');
  return `${tag}_${ts}_${r1}${r2}`;
}

function isHotItem(item) {
  if (!item || typeof item !== 'object') return false;
  if (item.hot === true || item.item_type === 'hot') return true;
  const id = typeof item.id === 'string' ? item.id : (typeof item.item_id === 'string' ? item.item_id : '');
  return /^hot(?:-|:[a-z0-9_-]+:)/i.test(id);
}

function resolveItemTarget(item) {
  if (!item || typeof item !== 'object') return null;
  const itemId = String(item.item_id || item.id || '').trim();
  if (!itemId) return null;
  const hot = isHotItem(item);
  const itemType = hot ? 'hot' : (item.item_type === 'post' || item.kind === 'post' ? 'post' : 'news');
  const canonicalUrl = safeHttpUrl(item.canonical_url || item.url || '');
  const hotDateRaw = typeof item.hot_date === 'string' ? item.hot_date.trim() : '';
  const hotDate = hot && HOT_DATE_RE.test(hotDateRaw) ? hotDateRaw : '';
  return {
    item_type: itemType,
    item_id: itemId,
    canonical_url: canonicalUrl,
    hot_date: hotDate,
  };
}

function stateKeyFor(itemType, itemId, canonicalUrl) {
  if (itemType === 'hot') {
    return `hot::${itemId}::${canonicalUrl || ''}`;
  }
  return `item::${itemId}`;
}

function completenessLabel(meta) {
  if (!meta || typeof meta !== 'object') return '已收藏';
  const comp = String(meta.completeness || '');
  const orig = String(meta.orig_status || '');
  const saved = Number.isFinite(Number(meta.media_saved_count)) ? Number(meta.media_saved_count) : 0;
  const total = Number.isFinite(Number(meta.media_total_count)) ? Number(meta.media_total_count) : 0;

  if (comp === 'full_body') {
    const parts = ['已存正文'];
    if (orig === 'saved') parts.push('原文已存');
    if (total > 0) parts.push(`图 ${saved}/${total}`);
    return parts.join(' · ');
  }
  if (comp === 'body_pending') return '正文待译，仅存摘要';
  if (comp === 'preview_only') return '仅存预览';
  if (comp === 'link_only') return '仅存链接';
  if (comp === 'media_only_missing') return '关键图未存，仅书签';
  if (comp === 'legacy_card') return '本机旧卡（未核验）';
  if (comp === 'pending_reconcile') return '待核对';
  return '已存快照';
}

function buildFallbackCard(item) {
  if (!item || typeof item !== 'object') return {};
  const card = {
    title: String(item.title || ''),
    summary: String(item.summary || ''),
    source_id: String(item.source_id || ''),
    source_name: String(item.source_name || ''),
    published_at: String(item.published_at || ''),
    channel: String(item.channel || ''),
    lang: String(item.lang || ''),
    url: safeHttpUrl(item.canonical_url || item.url || ''),
  };
  if (item.blogger && typeof item.blogger === 'object') {
    card.platform = String(item.blogger.platform || '');
    card.author_name = String(item.blogger.display_name || '');
    card.author_handle = String(item.blogger.handle || '');
  } else {
    if (item.platform) card.platform = String(item.platform);
    if (item.author_name) card.author_name = String(item.author_name);
    if (item.author_handle) card.author_handle = String(item.author_handle);
  }
  if (item.translated && item.translation && typeof item.translation === 'object') {
    card.translated = true;
    card.translation = {
      title: String(item.translation.title || ''),
      summary: String(item.translation.summary || ''),
      label: String(item.translation.label || ''),
    };
  }
  return card;
}

function buildReconciliationSummary(receipt) {
  const r = receipt && typeof receipt === 'object' ? receipt : {};
  const total = Number(r.total_received) || 0;
  const backfilled = Number(r.imported_backfilled) || 0;
  const legacyCard = Number(r.imported_legacy_card) || 0;
  const pendingReconcile = Number(r.imported_pending_reconcile) || 0;
  const existingActive = Number(r.skipped_existing_active) || 0;
  const existingTrashed = Number(r.skipped_existing_trashed) || 0;
  const dupInBatch = Number(r.duplicate_in_batch) || 0;
  const invalidCount = Number(r.invalid_count) || 0;
  const deferred = Number(r.deferred_disk_guard) || 0;
  const computedSum = backfilled + legacyCard + pendingReconcile + existingActive + existingTrashed + dupInBatch + invalidCount + deferred;
  return {
    total_received: total,
    imported_backfilled: backfilled,
    imported_legacy_card: legacyCard,
    imported_pending_reconcile: pendingReconcile,
    skipped_existing_active: existingActive,
    skipped_existing_trashed: existingTrashed,
    duplicate_in_batch: dupInBatch,
    invalid_count: invalidCount,
    deferred_disk_guard: deferred,
    imported_total: backfilled + legacyCard + pendingReconcile,
    computed_sum: computedSum,
    identity_ok: computedSum === total && r.identity_ok !== false,
    partial_commit: Boolean(r.partial_commit),
  };
}

function formatBeijingTime(iso) {
  if (!iso || typeof iso !== 'string') return '';
  if (L && typeof L.fmtFull === 'function') {
    const out = L.fmtFull(iso);
    if (out) return out;
  }
  return iso;
}

function renderMediaSlotHTML(mref, fallbackCanonicalUrl) {
  if (!mref || typeof mref !== 'object') return '';
  const status = String(mref.status || '');
  const caption = String(mref.caption || '').trim();
  const safeMedia = status === 'saved' ? safeVaultMediaUrl(mref.media_url || (mref.blob_sha256 ? `${API_PREFIX}/media/${mref.blob_sha256}` : '')) : '';
  if (safeMedia) {
    const w = Number.isInteger(mref.width) && mref.width > 0 ? ` width="${mref.width}"` : '';
    const h = Number.isInteger(mref.height) && mref.height > 0 ? ` height="${mref.height}"` : '';
    return `<figure class="b-img vault-img-fig" data-vault-media-saved="1"><img src="${esc(safeMedia)}" alt="${esc(caption)}"${w}${h} loading="lazy" decoding="async" data-zoom="${esc(safeMedia)}">${caption ? `<figcaption>${esc(caption)}</figcaption>` : ''}</figure>`;
  }
  const origLink = safeHttpUrl(mref.orig_safe_url || '') || safeHttpUrl(fallbackCanonicalUrl || '');
  let note = '图片未固化';
  if (status === 'remote_not_fetched') note = '外链图片未抓取（防追踪，默认不自动加载）';
  else if (status === 'over_limit') note = '图片超出单篇体积上限，未固化';
  else if (status === 'missing_in_site') note = '收藏时站内图片文件缺失，未固化';
  else if (status === 'invalid_format') note = '图片格式未通过安全校验，未固化';
  const linkHtml = origLink
    ? `<a class="vault-media-ext" href="${esc(origLink)}" target="_blank" rel="noopener noreferrer">去原文查看 ↗</a>`
    : '';
  return `<div class="vault-media-ph" data-vault-media-status="${esc(status)}" role="note"><span class="vault-media-note">${esc(note)}${caption ? ` · ${esc(caption)}` : ''}</span>${linkHtml}</div>`;
}

function renderVaultBlocksHTML(blocks, mediaList, canonicalUrl) {
  if (!Array.isArray(blocks) || !blocks.length) return '';
  const byOrd = new Map();
  if (Array.isArray(mediaList)) {
    for (const m of mediaList) {
      if (m && Number.isInteger(m.ord)) byOrd.set(m.ord, m);
    }
  }
  const parts = [];
  for (const blk of blocks) {
    if (!blk || typeof blk !== 'object') continue;
    const t = blk.type;
    if (t === 'p') {
      const txt = String(blk.text || '').trim();
      if (txt) parts.push(`<p class="b-p">${esc(txt)}</p>`);
    } else if (t === 'h') {
      const txt = String(blk.text || '').trim();
      if (txt) parts.push(`<h3 class="b-h l2">${esc(txt)}</h3>`);
    } else if (t === 'quote') {
      const txt = String(blk.text || '').trim();
      if (txt) parts.push(`<blockquote class="b-q">${esc(txt)}</blockquote>`);
    } else if (t === 'pre') {
      const txt = String(blk.text || '');
      if (txt) parts.push(`<pre class="b-pre"><code>${esc(txt)}</code></pre>`);
    } else if (t === 'hr') {
      parts.push('<hr class="b-hr">');
    } else if ((t === 'ul' || t === 'ol') && Array.isArray(blk.items) && blk.items.length) {
      const lis = blk.items.map((x) => `<li>${esc(String(x || ''))}</li>`).join('');
      parts.push(`<${t} class="b-list">${lis}</${t}>`);
    } else if (t === 'img') {
      const mref = Number.isInteger(blk.media_ord) && byOrd.has(blk.media_ord)
        ? byOrd.get(blk.media_ord)
        : {
          status: blk.status || 'missing_in_site',
          blob_sha256: blk.blob_sha256 || null,
          media_url: blk.blob_sha256 ? `${API_PREFIX}/media/${blk.blob_sha256}` : null,
          orig_safe_url: blk.orig_safe_url || '',
          caption: blk.alt || '',
        };
      parts.push(renderMediaSlotHTML(mref, canonicalUrl));
    }
  }
  return parts.join('');
}

function renderVaultOrigHTML(origDoc, blocks) {
  if (!origDoc || typeof origDoc !== 'object') return '';
  const parts = ['<div class="orig-kicker">原文快照（已存）</div>'];
  if (typeof origDoc.title === 'string' && origDoc.title.trim()) {
    parts.push(`<h4 class="orig-title">${esc(origDoc.title.trim())}</h4>`);
  }
  if (typeof origDoc.summary === 'string' && origDoc.summary.trim()) {
    parts.push(`<p class="orig-summary">${esc(origDoc.summary.trim())}</p>`);
  }
  if (Array.isArray(origDoc.texts) && origDoc.texts.length) {
    const textQueue = origDoc.texts.map((s) => String(s == null ? '' : s));
    const structured = [];
    let cursor = 0;
    if (Array.isArray(blocks) && blocks.length) {
      for (const blk of blocks) {
        if (!blk || typeof blk !== 'object') continue;
        if (blk.type === 'p' && cursor < textQueue.length) {
          structured.push(`<p class="b-p">${esc(textQueue[cursor++])}</p>`);
        } else if (blk.type === 'h' && cursor < textQueue.length) {
          structured.push(`<h4 class="b-h l2">${esc(textQueue[cursor++])}</h4>`);
        } else if (blk.type === 'quote' && cursor < textQueue.length) {
          structured.push(`<blockquote class="b-q">${esc(textQueue[cursor++])}</blockquote>`);
        } else if (blk.type === 'pre' && cursor < textQueue.length) {
          structured.push(`<pre class="b-pre"><code>${esc(textQueue[cursor++])}</code></pre>`);
        } else if ((blk.type === 'ul' || blk.type === 'ol') && Array.isArray(blk.items)) {
          const lis = [];
          for (let i = 0; i < blk.items.length && cursor < textQueue.length; i++) {
            lis.push(`<li>${esc(textQueue[cursor++])}</li>`);
          }
          if (lis.length) structured.push(`<${blk.type} class="b-list">${lis.join('')}</${blk.type}>`);
        }
      }
    }
    while (cursor < textQueue.length) {
      const t = textQueue[cursor++].trim();
      if (t) structured.push(`<p class="b-p">${esc(t)}</p>`);
    }
    if (structured.length) {
      parts.push(`<div class="art-blocks orig-blocks">${structured.join('')}</div>`);
    }
  } else if (typeof origDoc.body === 'string' && origDoc.body.trim()) {
    const paras = origDoc.body.split(/\n+/).map((s) => s.trim()).filter(Boolean);
    if (paras.length) {
      parts.push(`<div class="orig-body">${paras.map((p) => `<p>${esc(p)}</p>`).join('')}</div>`);
    }
  }
  return parts.join('');
}

function renderVaultSnapshotHTML(detail) {
  if (!detail || typeof detail !== 'object') return '<p class="muted">无法显示快照内容。</p>';
  const payload = detail.payload && typeof detail.payload === 'object' ? detail.payload : {};
  const mediaList = Array.isArray(detail.media) ? detail.media : [];
  const safeCanonical = safeHttpUrl(detail.canonical_url || payload.canonical_url || '');
  const title = String(detail.title || payload.title || '').trim() || '已存快照（无标题）';
  const summary = String(payload.summary || '').trim();
  const bodyText = String(payload.body || '').trim();
  const blocks = Array.isArray(payload.blocks) ? payload.blocks : [];
  const compText = completenessLabel(detail);
  const who = String(detail.author_name || detail.source_name || detail.platform || '').trim() || '私人收藏';
  const handle = String(detail.author_handle || '').trim();
  const savedAtText = detail.saved_at ? `收藏于 ${formatBeijingTime(detail.saved_at)}` : '导入旧收藏';
  const pubAtText = detail.published_at ? `原发 ${formatBeijingTime(detail.published_at)}` : '';
  const metaLine = [who + (handle ? ` @${handle}` : ''), pubAtText, savedAtText].filter(Boolean).join(' · ');

  const isTrashed = detail.state === 'trashed';
  const isBodyPending = detail.completeness === 'body_pending' && !isTrashed;
  const hasSavedOrig = detail.orig_status === 'saved' && payload.orig && typeof payload.orig === 'object';

  const statusBannerParts = [
    `<span class="vault-snap-badge" data-vault-completeness="${esc(detail.completeness || '')}">${esc(compText)}</span>`,
  ];
  if (detail.capture_source === 'client_card_unverified') {
    statusBannerParts.push('<span class="vault-snap-note">未核验本机卡片</span>');
  }
  if (isTrashed) {
    statusBannerParts.push(`<span class="vault-snap-note">位于回收站</span><button type="button" class="vault-inline-btn" data-vault-restore="${esc(detail.favorite_id)}" data-vault-rev="${esc(detail.rev)}">从回收站恢复</button>`);
  }
  if (isBodyPending) {
    statusBannerParts.push(`<button type="button" class="vault-inline-btn is-accent" data-vault-refill="${esc(detail.favorite_id)}" data-vault-rev="${esc(detail.rev)}">补存全文</button>`);
  }

  const origToggleRow = hasSavedOrig
    ? `<div class="mt-row art-tools"><span class="mt-badge">已存合规原文</span><button type="button" class="orig-btn" data-art-orig aria-expanded="false">看原文</button></div><div class="art-orig" data-art-orig-box data-vault-orig-box="1">${renderVaultOrigHTML(payload.orig, blocks)}</div>`
    : (payload.translated ? `<div class="mt-row art-tools"><span class="mt-badge">${esc((payload.translation && payload.translation.label) || '机器翻译')}</span></div>` : '');

  const coverMedia = mediaList.filter((m) => m && m.role === 'cover');
  const bloggerMedia = mediaList.filter((m) => m && m.role === 'blogger_media');
  const quoteMedia = mediaList.filter((m) => m && m.role === 'quote_media');

  const coverHtml = coverMedia.map((m) => renderMediaSlotHTML(m, safeCanonical)).join('');
  const galleryHtml = bloggerMedia.map((m) => renderMediaSlotHTML(m, safeCanonical)).join('');

  let mainContentHtml = '';
  if (blocks.length) {
    mainContentHtml = `<div class="art-blocks" data-blocks data-art-zh>${renderVaultBlocksHTML(blocks, mediaList, safeCanonical)}</div>`;
  } else if (bodyText) {
    const paras = bodyText.split(/\n+/).map((s) => s.trim()).filter(Boolean);
    mainContentHtml = `<div class="art-text" data-art-zh>${paras.map((p) => `<p>${esc(p)}</p>`).join('')}</div>`;
  } else if (summary) {
    const pendingNote = detail.completeness === 'body_pending'
      ? '<p class="art-pending">正文待译，当前仅保存摘要；待站内译完后可点上方「补存全文」。</p>'
      : detail.completeness === 'preview_only'
        ? '<p class="art-pending">该条仅存预览摘要，完整内容请去原文阅读。</p>'
        : '';
    mainContentHtml = `<div class="art-text" data-art-zh>${pendingNote}<p>${esc(summary)}</p></div>`;
  } else if (detail.completeness === 'link_only' || detail.completeness === 'media_only_missing' || detail.completeness === 'pending_reconcile') {
    const msg = detail.completeness === 'media_only_missing'
      ? '该条关键配图未能在站内固化，当前仅保存书签记录。'
      : detail.completeness === 'pending_reconcile'
        ? '该条来自旧版纯 ID 收藏导入，导入时已不在站内。'
        : '该条仅存链接快照，请点击下方「去原文」查看。';
    mainContentHtml = `<div class="art-text none" data-art-zh><p>${esc(msg)}</p></div>`;
  }

  let hotHtml = '';
  if (payload.hot && typeof payload.hot === 'object') {
    const h = payload.hot;
    const hotBits = [
      h.provider_name ? `榜单：${h.provider_name}` : '',
      Number.isInteger(h.rank) ? `第 ${h.rank} 位` : '',
      h.hot_metric ? `热度 ${h.hot_metric}` : '',
      h.hot_date ? `日期 ${h.hot_date}` : '',
    ].filter(Boolean);
    if (hotBits.length) {
      hotHtml = `<p class="vault-hot-meta">${esc(hotBits.join(' · '))}</p>`;
    }
  }

  let embedHtml = '';
  if (payload.blogger && Array.isArray(payload.blogger.embeds) && payload.blogger.embeds.length) {
    embedHtml = `<div class="vault-media-ph" data-vault-embed-placeholder="1"><span class="vault-media-note">外站视频（默认不自动加载外站播放器）</span>${safeCanonical ? `<a class="vault-media-ext" href="${esc(safeCanonical)}" target="_blank" rel="noopener noreferrer">去原文查看 ↗</a>` : ''}</div>`;
  }

  let quoteHtml = '';
  if (payload.quote && typeof payload.quote === 'object') {
    const q = payload.quote;
    const qAuthor = String(q.display_name || q.source_name || q.handle || '').trim();
    const qText = String(q.text || '').trim();
    const qMediaHtml = quoteMedia.map((m) => renderMediaSlotHTML(m, q.url || safeCanonical)).join('');
    if (qText || qMediaHtml) {
      quoteHtml = `<blockquote class="vault-quote">${qAuthor ? `<div class="vault-quote-who">${esc(qAuthor)}</div>` : ''}${qText ? `<p>${esc(qText)}</p>` : ''}${qMediaHtml}</blockquote>`;
    }
  }

  const canOpenLive = (detail.item_type === 'news' || detail.item_type === 'post') && Boolean(detail.item_id);
  const footLinks = [];
  if (canOpenLive) {
    footLinks.push(`<button type="button" class="btn-sec vault-foot-btn" data-vault-open-live="${esc(detail.item_id)}">查看当前站内版</button>`);
  }
  if (safeCanonical) {
    footLinks.push(`<a class="btn-pri vault-foot-btn" href="${esc(safeCanonical)}" target="_blank" rel="noopener noreferrer" data-vault-orig-link>去原文 ↗</a>`);
  }

  return `<article class="vault-snapshot-reader" data-vault-reader="${esc(detail.favorite_id)}" data-vault-state="${esc(detail.state || '')}">
    <div class="vault-snap-banner" data-vault-banner>${statusBannerParts.join('')}</div>
    <h3 class="art-title">${esc(title)}</h3>
    <div class="d-meta"><span class="av letter" aria-hidden="true">${esc(Array.from(who)[0] || '藏')}</span><div class="d-who"><div class="nm">${esc(who)}</div><div class="tm">${esc(metaLine)}</div></div></div>
    ${hotHtml}
    ${origToggleRow}
    <div class="art-body-zh" data-art-zh>
      ${coverHtml}
      ${mainContentHtml}
      ${galleryHtml}
      ${embedHtml}
      ${quoteHtml}
    </div>
    ${footLinks.length ? `<div class="vault-reader-foot">${footLinks.join('')}</div>` : ''}
  </article>`;
}

function createVaultClient(opts) {
  const options = opts && typeof opts === 'object' ? opts : {};
  const fetchFn = typeof options.fetch === 'function'
    ? options.fetch
    : (typeof fetch === 'function' ? (u, init) => fetch(u, init) : null);
  const storage = options.storage || (typeof localStorage !== 'undefined' ? localStorage : null);
  const apiPrefix = typeof options.apiPrefix === 'string' && options.apiPrefix ? options.apiPrefix : API_PREFIX;

  const listeners = new Set();
  const inFlightKeys = new Set();

  const state = {
    availability: 'unknown', // 'unknown' | 'available' | 'unavailable'
    authenticated: false,
    probing: false,
    serviceError: false,
    serviceErrorKind: '', // '' | 'rate_limited' | 'unreachable'
    sessionEpoch: 0,
    serverRev: 0,
    lastLocalBackupAt: null,
    diskGuard: null,
    byKey: new Map(),
    byFavoriteId: new Map(),
    byItemId: new Map(),
    items: [],
    statusProbePromise: null,
    stateSyncPromise: null,
  };

  function isTransientFailure(res) {
    return Boolean(res && (res.networkError || res.status === 429 || res.status >= 500 || res.status === 0));
  }

  function isUndeployedResponse(res) {
    if (!res || res.networkError) return false;
    if (res.status === 404) return true;
    if (res.status >= 200 && res.status < 300) {
      return Boolean(res.nonJson || !res.data || typeof res.data.authenticated !== 'boolean');
    }
    return false;
  }

  function isPendingOrUnavailable() {
    if (state.authenticated) return false;
    if (state.availability === 'unavailable') return false;
    if (!readHint()) return false;
    return Boolean(state.serviceError || state.probing || state.availability === 'unknown');
  }

  function readHint() {
    if (!storage) return false;
    try { return storage.getItem(HINT_STORAGE_KEY) === '1'; } catch (e) { return false; }
  }

  function writeHint(on) {
    if (!storage) return;
    try {
      if (on) storage.setItem(HINT_STORAGE_KEY, '1');
      else storage.removeItem(HINT_STORAGE_KEY);
    } catch (e) { /* 隐私模式忽略 */ }
  }

  function emit(eventType, detail) {
    for (const fn of listeners) {
      try { fn(eventType, detail); } catch (e) { /* 隔离监听异常 */ }
    }
  }

  function rebuildIndexes(rawItems) {
    state.byKey.clear();
    state.byFavoriteId.clear();
    state.byItemId.clear();
    const list = Array.isArray(rawItems) ? rawItems : [];
    state.items = list;
    for (const entry of list) {
      if (!entry || !entry.favorite_id || !entry.item_id) continue;
      const normalized = {
        favorite_id: String(entry.favorite_id),
        item_type: String(entry.item_type || 'news'),
        item_id: String(entry.item_id),
        canonical_url: String(entry.canonical_url || ''),
        state: String(entry.state || 'active'),
        rev: Number(entry.rev) || 1,
        completeness: String(entry.completeness || ''),
      };
      const k = stateKeyFor(normalized.item_type, normalized.item_id, normalized.canonical_url);
      state.byKey.set(k, normalized);
      state.byFavoriteId.set(normalized.favorite_id, normalized);
      if (normalized.item_type !== 'hot' || !state.byItemId.has(normalized.item_id) || normalized.state === 'active') {
        state.byItemId.set(normalized.item_id, normalized);
      }
    }
  }

  function upsertStateEntry(entry) {
    if (!entry || !entry.favorite_id) return;
    const prev = state.byFavoriteId.get(entry.favorite_id);
    const merged = {
      favorite_id: String(entry.favorite_id),
      item_type: String(entry.item_type || (prev && prev.item_type) || 'news'),
      item_id: String(entry.item_id || (prev && prev.item_id) || ''),
      canonical_url: String(entry.canonical_url !== undefined ? entry.canonical_url : ((prev && prev.canonical_url) || '')),
      state: String(entry.state || (prev && prev.state) || 'active'),
      rev: Number(entry.rev) || (prev ? prev.rev : 1),
      completeness: String(entry.completeness || (prev && prev.completeness) || ''),
    };
    if (!merged.item_id) return;
    const nextList = state.items.filter((x) => x.favorite_id !== merged.favorite_id);
    nextList.unshift(merged);
    rebuildIndexes(nextList);
    if (Number.isInteger(entry.server_rev) && entry.server_rev > state.serverRev) {
      state.serverRev = entry.server_rev;
    }
  }

  function clearAuthState({ clearHint = true, expired = false } = {}) {
    const wasAuth = state.authenticated;
    state.sessionEpoch += 1;
    state.authenticated = false;
    state.probing = false;
    state.serviceError = false;
    state.serviceErrorKind = '';
    state.serverRev = 0;
    state.lastLocalBackupAt = null;
    state.diskGuard = null;
    state.statusProbePromise = null;
    state.stateSyncPromise = null;
    rebuildIndexes([]);
    if (clearHint) writeHint(false);
    if (expired) emit('session_expired', { wasAuthenticated: wasAuth, sessionEpoch: state.sessionEpoch });
    else emit('auth_changed', { authenticated: false, sessionEpoch: state.sessionEpoch });
  }

  function isJsonResponse(res) {
    if (!res || !res.headers) return true;
    const ct = typeof res.headers.get === 'function' ? (res.headers.get('content-type') || '') : '';
    if (!ct) return false;
    return ct.toLowerCase().includes('application/json');
  }

  async function requestJSON(method, subPath, bodyObj) {
    if (!fetchFn) {
      return { ok: false, status: 0, networkError: true, data: null, errorCode: 'NO_FETCH' };
    }
    const reqEpoch = state.sessionEpoch;
    const url = `${apiPrefix}${subPath}`;
    const init = {
      method,
      credentials: 'same-origin',
      cache: 'no-store',
    };
    if (method === 'POST') {
      init.headers = { 'Content-Type': 'application/json' };
      init.body = JSON.stringify(bodyObj === undefined ? {} : bodyObj);
    }
    let res;
    try {
      res = await fetchFn(url, init);
    } catch (err) {
      return { ok: false, status: 0, networkError: true, data: null, errorCode: 'NETWORK_ERROR', error: err, reqEpoch };
    }
    const status = Number(res.status) || 0;
    const jsonLike = isJsonResponse(res);
    let data = null;
    if (jsonLike) {
      try {
        data = await res.json();
      } catch (e) {
        data = null;
      }
    }
    const nonJson = !jsonLike || data === null;
    const errCode = (data && typeof data.error === 'string') ? data.error : '';
    const isReauthWrongPassword =
      status === 401
      && (subPath === '/auth/revoke-all' || subPath === '/export/ticket')
      && (errCode === 'AUTH_FAILED' || errCode === 'INVALID_PASSWORD');
    if (status === 401 && subPath !== '/auth/login' && !isReauthWrongPassword) {
      if (reqEpoch === state.sessionEpoch) {
        clearAuthState({ clearHint: true, expired: true });
      }
      return {
        ok: false,
        status: 401,
        unauthorized: true,
        networkError: false,
        nonJson,
        data,
        errorCode: errCode || 'UNAUTHORIZED',
        reqEpoch,
      };
    }
    return {
      ok: Boolean(res.ok) && !nonJson,
      status,
      networkError: false,
      nonJson,
      data,
      errorCode: errCode || (status === 429 ? 'RATE_LIMITED' : status >= 500 ? 'SERVER_ERROR' : nonJson ? 'NON_JSON' : ''),
      reqEpoch,
    };
  }

  async function probeStatus({ force = false } = {}) {
    if (state.statusProbePromise && !force) return state.statusProbePromise;
    const reqEpoch = state.sessionEpoch;
    state.probing = true;
    const p = (async () => {
      const res = await requestJSON('GET', '/auth/status');
      if (reqEpoch !== state.sessionEpoch) {
        return { ok: false, stale: true, status: res.status, unavailable: false, authenticated: state.authenticated };
      }
      if (isTransientFailure(res)) {
        if (state.authenticated || readHint()) {
          state.serviceError = true;
          state.serviceErrorKind = res.status === 429 ? 'rate_limited' : 'unreachable';
          emit('service_error', { status: res.status, rateLimited: res.status === 429 });
        }
        return {
          ok: false,
          status: res.status,
          rateLimited: res.status === 429,
          networkError: res.networkError,
          unavailable: false,
          authenticated: state.authenticated,
        };
      }
      if (isUndeployedResponse(res)) {
        state.availability = 'unavailable';
        state.serviceError = false;
        state.serviceErrorKind = '';
        if (state.authenticated) clearAuthState({ clearHint: true, expired: false });
        else writeHint(false);
        emit('availability_changed', { availability: 'unavailable' });
        return { ok: false, status: res.status, unavailable: true, authenticated: false };
      }
      if (!res.ok || !res.data || typeof res.data.authenticated !== 'boolean') {
        if (state.authenticated || readHint()) {
          state.serviceError = true;
          state.serviceErrorKind = 'unreachable';
          emit('service_error', { status: res.status, rateLimited: false });
        }
        return { ok: false, status: res.status, networkError: false, unavailable: false, authenticated: state.authenticated };
      }
      state.availability = 'available';
      state.serviceError = false;
      state.serviceErrorKind = '';
      if (res.data.authenticated) {
        const prevRev = state.serverRev;
        state.authenticated = true;
        state.serverRev = Number(res.data.server_rev) || 0;
        state.lastLocalBackupAt = res.data.last_local_backup_at || null;
        state.diskGuard = res.data.disk_guard || null;
        writeHint(true);
        if (!state.items.length || state.serverRev !== prevRev || force) {
          await syncState({ force: true });
          if (reqEpoch !== state.sessionEpoch) {
            return { ok: false, stale: true, status: 200, unavailable: false, authenticated: state.authenticated };
          }
        }
        emit('auth_changed', { authenticated: true, sessionEpoch: state.sessionEpoch });
      } else {
        const wasAuth = state.authenticated;
        clearAuthState({ clearHint: true, expired: wasAuth });
      }
      return { ok: true, status: 200, unavailable: false, authenticated: state.authenticated, data: res.data };
    })();
    state.statusProbePromise = p;
    try {
      return await p;
    } finally {
      if (state.statusProbePromise === p) {
        state.statusProbePromise = null;
        state.probing = false;
      }
    }
  }

  async function initIfHinted() {
    if (!readHint()) return null;
    return probeStatus();
  }

  async function syncState({ force = false } = {}) {
    if (!state.authenticated && !force) return null;
    if (state.stateSyncPromise && !force) return state.stateSyncPromise;
    const reqEpoch = state.sessionEpoch;
    const p = (async () => {
      const res = await requestJSON('GET', '/state');
      if (reqEpoch !== state.sessionEpoch || !state.authenticated) {
        return { ok: false, stale: true, status: res.status, data: null, errorCode: 'STALE_SESSION' };
      }
      if (res.ok && res.data && Array.isArray(res.data.items)) {
        state.serviceError = false;
        state.serviceErrorKind = '';
        state.serverRev = Number(res.data.server_rev) || state.serverRev;
        rebuildIndexes(res.data.items);
        emit('state_changed', { serverRev: state.serverRev, count: activeCount() });
      } else if (isTransientFailure(res)) {
        state.serviceError = true;
        state.serviceErrorKind = res.status === 429 ? 'rate_limited' : 'unreachable';
        emit('service_error', { status: res.status, rateLimited: res.status === 429 });
      }
      return res;
    })();
    state.stateSyncPromise = p;
    try { return await p; } finally { if (state.stateSyncPromise === p) state.stateSyncPromise = null; }
  }

  async function refreshOnForeground() {
    if (!state.authenticated && !readHint()) return null;
    if (state.availability === 'unavailable') return null;
    const st = await probeStatus({ force: true });
    return st;
  }

  async function login(password, deviceLabel) {
    const label = typeof deviceLabel === 'string' && deviceLabel.trim()
      ? deviceLabel.trim().slice(0, 64)
      : (typeof navigator !== 'undefined' && /iPhone|iPad|Android|Mobile/i.test(navigator.userAgent || '') ? 'mobile-browser' : 'desktop-browser');
    const res = await requestJSON('POST', '/auth/login', {
      password: String(password == null ? '' : password),
      device_label: label,
    });
    if (res.ok && res.data && res.data.authenticated) {
      state.sessionEpoch += 1;
      state.availability = 'available';
      state.authenticated = true;
      state.probing = false;
      state.serviceError = false;
      state.serviceErrorKind = '';
      state.serverRev = Number(res.data.server_rev) || 0;
      writeHint(true);
      await probeStatus({ force: true });
    }
    return res;
  }

  async function logout() {
    const res = await requestJSON('POST', '/auth/logout', {});
    if (res.ok || res.unauthorized) {
      if (state.authenticated || readHint()) clearAuthState({ clearHint: true, expired: false });
    }
    return res;
  }

  async function revokeAll(password) {
    const res = await requestJSON('POST', '/auth/revoke-all', {
      password: String(password == null ? '' : password),
    });
    if (res.ok) {
      clearAuthState({ clearHint: true, expired: false });
    }
    return res;
  }

  function lookupEntry(itemOrId, canonicalUrl) {
    if (!state.authenticated) return null;
    if (itemOrId && typeof itemOrId === 'object' && itemOrId._vaultDetail && itemOrId._vaultDetail.favorite_id) {
      const byFav = state.byFavoriteId.get(String(itemOrId._vaultDetail.favorite_id));
      if (byFav) return byFav;
    }
    if (typeof itemOrId === 'string') {
      const id = itemOrId.trim();
      if (!id) return null;
      if (state.byFavoriteId.has(id)) return state.byFavoriteId.get(id);
      if (canonicalUrl) {
        const hotKey = stateKeyFor('hot', id, safeHttpUrl(canonicalUrl));
        if (state.byKey.has(hotKey)) return state.byKey.get(hotKey);
      }
      return state.byItemId.get(id) || null;
    }
    const target = resolveItemTarget(itemOrId);
    if (!target) return null;
    const exactKey = stateKeyFor(target.item_type, target.item_id, target.canonical_url);
    if (state.byKey.has(exactKey)) return state.byKey.get(exactKey);
    if (target.item_type !== 'hot') {
      return state.byItemId.get(target.item_id) || null;
    }
    return null;
  }

  function isActive(itemOrId, canonicalUrl) {
    const entry = lookupEntry(itemOrId, canonicalUrl);
    return Boolean(entry && entry.state === 'active');
  }

  function activeCount() {
    let n = 0;
    for (const entry of state.items) {
      if (entry && entry.state === 'active') n++;
    }
    return n;
  }

  async function saveItem(item, opts) {
    const target = resolveItemTarget(item);
    if (!target) {
      return { ok: false, status: 400, errorCode: 'INVALID_ITEM', data: null };
    }
    const lockKey = stateKeyFor(target.item_type, target.item_id, target.canonical_url);
    if (inFlightKeys.has(lockKey)) {
      return { ok: false, status: 0, inFlight: true, errorCode: 'IN_FLIGHT', data: null };
    }
    inFlightKeys.add(lockKey);
    const reqEpoch = state.sessionEpoch;
    try {
      const payload = {
        op_id: (opts && opts.opId) || generateOpId('save'),
        item_type: target.item_type,
        item_id: target.item_id,
      };
      if (target.canonical_url) payload.canonical_url = target.canonical_url;
      if (target.hot_date) payload.hot_date = target.hot_date;
      if (opts && opts.fallbackCard) payload.fallback_card = opts.fallbackCard;
      const res = await requestJSON('POST', '/ops/save', payload);
      if (reqEpoch !== state.sessionEpoch || !state.authenticated) {
        return res.unauthorized ? res : { ok: false, stale: true, status: res.status, data: null, errorCode: 'STALE_SESSION' };
      }
      if (res.ok && res.data && res.data.favorite_id) {
        upsertStateEntry(res.data);
        emit('state_changed', { serverRev: state.serverRev, count: activeCount() });
      } else if (res.status === 409 && res.data && res.data.error === 'IN_TRASH' && res.data.favorite_id) {
        upsertStateEntry({
          favorite_id: res.data.favorite_id,
          item_type: target.item_type,
          item_id: target.item_id,
          canonical_url: target.canonical_url,
          state: 'trashed',
          rev: res.data.rev,
        });
      } else if (res.status === 409 && res.data && res.data.error === 'REV_CONFLICT') {
        await syncState({ force: true });
      }
      return res;
    } finally {
      inFlightKeys.delete(lockKey);
    }
  }

  async function trashFavorite(favoriteId, expectedRev, opts) {
    if (!favoriteId) return { ok: false, status: 400, errorCode: 'INVALID_FAVORITE_ID', data: null };
    const lockKey = `fav::${favoriteId}`;
    if (inFlightKeys.has(lockKey)) {
      return { ok: false, status: 0, inFlight: true, errorCode: 'IN_FLIGHT', data: null };
    }
    inFlightKeys.add(lockKey);
    const reqEpoch = state.sessionEpoch;
    try {
      const res = await requestJSON('POST', '/ops/trash', {
        op_id: (opts && opts.opId) || generateOpId('trash'),
        favorite_id: favoriteId,
        expected_rev: Number(expectedRev) || 1,
      });
      if (reqEpoch !== state.sessionEpoch || !state.authenticated) {
        return res.unauthorized ? res : { ok: false, stale: true, status: res.status, data: null, errorCode: 'STALE_SESSION' };
      }
      if (res.ok && res.data) {
        upsertStateEntry(res.data);
        emit('state_changed', { serverRev: state.serverRev, count: activeCount() });
      } else if (res.status === 409 && res.data && res.data.error === 'REV_CONFLICT') {
        await syncState({ force: true });
      }
      return res;
    } finally {
      inFlightKeys.delete(lockKey);
    }
  }

  async function restoreFavorite(favoriteId, expectedRev, opts) {
    if (!favoriteId) return { ok: false, status: 400, errorCode: 'INVALID_FAVORITE_ID', data: null };
    const lockKey = `fav::${favoriteId}`;
    if (inFlightKeys.has(lockKey)) {
      return { ok: false, status: 0, inFlight: true, errorCode: 'IN_FLIGHT', data: null };
    }
    inFlightKeys.add(lockKey);
    const reqEpoch = state.sessionEpoch;
    try {
      const res = await requestJSON('POST', '/ops/restore', {
        op_id: (opts && opts.opId) || generateOpId('restore'),
        favorite_id: favoriteId,
        expected_rev: Number(expectedRev) || 1,
      });
      if (reqEpoch !== state.sessionEpoch || !state.authenticated) {
        return res.unauthorized ? res : { ok: false, stale: true, status: res.status, data: null, errorCode: 'STALE_SESSION' };
      }
      if (res.ok && res.data) {
        upsertStateEntry(res.data);
        emit('state_changed', { serverRev: state.serverRev, count: activeCount() });
      } else if (res.status === 409 && res.data && res.data.error === 'REV_CONFLICT') {
        await syncState({ force: true });
      }
      return res;
    } finally {
      inFlightKeys.delete(lockKey);
    }
  }

  async function refillFavorite(favoriteId, expectedRev, opts) {
    if (!favoriteId) return { ok: false, status: 400, errorCode: 'INVALID_FAVORITE_ID', data: null };
    const lockKey = `refill::${favoriteId}`;
    if (inFlightKeys.has(lockKey)) {
      return { ok: false, status: 0, inFlight: true, errorCode: 'IN_FLIGHT', data: null };
    }
    inFlightKeys.add(lockKey);
    const reqEpoch = state.sessionEpoch;
    try {
      const res = await requestJSON('POST', '/ops/refill', {
        op_id: (opts && opts.opId) || generateOpId('refill'),
        favorite_id: favoriteId,
        expected_rev: Number(expectedRev) || 1,
      });
      if (reqEpoch !== state.sessionEpoch || !state.authenticated) {
        return res.unauthorized ? res : { ok: false, stale: true, status: res.status, data: null, errorCode: 'STALE_SESSION' };
      }
      if (res.ok && res.data) {
        upsertStateEntry(res.data);
        emit('state_changed', { serverRev: state.serverRev, count: activeCount() });
      } else if (res.status === 409 && res.data && (res.data.error === 'REV_CONFLICT' || res.data.error === 'NOT_BODY_PENDING')) {
        await syncState({ force: true });
      }
      return res;
    } finally {
      inFlightKeys.delete(lockKey);
    }
  }

  async function listItems(params) {
    const p = params && typeof params === 'object' ? params : {};
    const qs = new URLSearchParams();
    qs.set('state', p.state === 'trashed' ? 'trashed' : 'active');
    if (typeof p.source === 'string' && p.source.trim()) qs.set('source', p.source.trim());
    if (typeof p.cursor === 'string' && p.cursor.trim()) qs.set('cursor', p.cursor.trim());
    const limit = Number.isInteger(p.limit) && p.limit >= 1 && p.limit <= 100 ? p.limit : 30;
    qs.set('limit', String(limit));
    const reqEpoch = state.sessionEpoch;
    const res = await requestJSON('GET', `/items?${qs.toString()}`);
    if (reqEpoch !== state.sessionEpoch || !state.authenticated) {
      return res.unauthorized ? res : { ok: false, stale: true, status: res.status, data: null, errorCode: 'STALE_SESSION' };
    }
    if (res.ok && res.data) {
      state.serviceError = false;
      state.serviceErrorKind = '';
      if (Number.isInteger(res.data.server_rev)) state.serverRev = res.data.server_rev;
    } else if (isTransientFailure(res)) {
      state.serviceError = true;
      state.serviceErrorKind = res.status === 429 ? 'rate_limited' : 'unreachable';
    }
    return res;
  }

  async function getItem(favoriteId) {
    if (!favoriteId || typeof favoriteId !== 'string') {
      return { ok: false, status: 400, errorCode: 'INVALID_FAVORITE_ID', data: null };
    }
    const reqEpoch = state.sessionEpoch;
    const res = await requestJSON('GET', `/items/${encodeURIComponent(favoriteId)}`);
    if (reqEpoch !== state.sessionEpoch || !state.authenticated) {
      return res.unauthorized ? res : { ok: false, stale: true, status: res.status, data: null, errorCode: 'STALE_SESSION' };
    }
    if (res.ok && res.data && res.data.favorite_id) {
      upsertStateEntry(res.data);
    }
    return res;
  }

  async function importCommit(itemsList, opts) {
    const reqEpoch = state.sessionEpoch;
    const payload = {
      op_id: (opts && opts.opId) || generateOpId('import'),
      items: Array.isArray(itemsList) ? itemsList : [],
    };
    const res = await requestJSON('POST', '/import/commit', payload);
    if (reqEpoch !== state.sessionEpoch || !state.authenticated) {
      return res.unauthorized ? res : { ok: false, stale: true, status: res.status, data: null, errorCode: 'STALE_SESSION' };
    }
    if (res.ok || (res.status === 507 && res.data && res.data.partial_commit)) {
      await syncState({ force: true });
    }
    return res;
  }

  async function issueExportTicket(password) {
    return requestJSON('POST', '/export/ticket', {
      password: String(password == null ? '' : password),
    });
  }

  function triggerNativeExportDownload(downloadUrl, triggerFn) {
    const safe = safeExportDownloadUrl(downloadUrl);
    if (!safe) return false;
    if (typeof triggerFn === 'function') {
      triggerFn(safe);
      return true;
    }
    if (typeof document === 'undefined' || !document.body) return false;
    const link = document.createElement('a');
    link.href = safe;
    link.download = 'shiguang-favorites-export.zip';
    link.rel = 'noopener';
    link.style.display = 'none';
    document.body.appendChild(link);
    link.click();
    link.remove();
    return true;
  }

  return {
    get availability() { return state.availability; },
    get authenticated() { return state.authenticated; },
    get probing() { return state.probing; },
    get serviceError() { return state.serviceError; },
    get serviceErrorKind() { return state.serviceErrorKind; },
    get sessionEpoch() { return state.sessionEpoch; },
    get isPendingOrUnavailable() { return isPendingOrUnavailable(); },
    get serverRev() { return state.serverRev; },
    get lastLocalBackupAt() { return state.lastLocalBackupAt; },
    get diskGuard() { return state.diskGuard; },
    hasHint: readHint,
    subscribe(fn) {
      if (typeof fn === 'function') listeners.add(fn);
      return () => listeners.delete(fn);
    },
    probeStatus,
    initIfHinted,
    syncState,
    refreshOnForeground,
    login,
    logout,
    revokeAll,
    lookupEntry,
    isActive,
    activeCount,
    saveItem,
    trashFavorite,
    restoreFavorite,
    refillFavorite,
    listItems,
    getItem,
    importCommit,
    issueExportTicket,
    triggerNativeExportDownload,
    clearAuthState,
  };
}

let sharedClient = null;
function getSharedClient() {
  if (!sharedClient) sharedClient = createVaultClient();
  return sharedClient;
}

const api = {
  API_PREFIX,
  HINT_STORAGE_KEY,
  esc,
  safeHttpUrl,
  safeVaultMediaUrl,
  safeExportDownloadUrl,
  generateOpId,
  isHotItem,
  resolveItemTarget,
  stateKeyFor,
  completenessLabel,
  buildFallbackCard,
  buildReconciliationSummary,
  formatBeijingTime,
  renderMediaSlotHTML,
  renderVaultBlocksHTML,
  renderVaultOrigHTML,
  renderVaultSnapshotHTML,
  createVaultClient,
  getSharedClient,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = api;
}
if (typeof window !== 'undefined') {
  window.RebangFavVault = api;
}
})();

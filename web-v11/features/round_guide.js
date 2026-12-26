'use strict';
(function () {
/**
 * v4.0 L3：本轮导读（≤5 条均衡导读）
 * - 消费构建期确定性生成的 data/round.json（rebang.round/1）。
 * - 独立维护本轮已读集合（sg_round_read_v1，按 publication_id|blogger_revision 隔离），
 *   绝不写入或批量污染主长流已读集合（sg_read_ids_v1）。
 * - 同版顺序严格固定；已读仅淡化不跳序；全部读完展示「本轮已看完」与直达频道/博主入口。
 */
const SCHEMA = 'rebang.round/1';
const STORAGE_KEY = 'sg_round_read_v1';
const DONE_LABEL = '本轮已看完';

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function versionKeyOf(roundDoc) {
  if (!roundDoc || typeof roundDoc !== 'object') return '';
  return `${roundDoc.publication_id || ''}|${roundDoc.blogger_revision || ''}`;
}

function isValidRound(roundDoc, expected = null) {
  if (!roundDoc || roundDoc.schema !== SCHEMA || !Array.isArray(roundDoc.items)) return false;
  if (expected) {
    if (expected.publication_id && roundDoc.publication_id && roundDoc.publication_id !== expected.publication_id) return false;
    if (expected.blogger_revision && roundDoc.blogger_revision && roundDoc.blogger_revision !== expected.blogger_revision) return false;
  }
  return true;
}

function loadRoundReadSet(versionKey, storage) {
  const out = new Set();
  if (!versionKey) return out;
  try {
    const store = storage || (typeof localStorage !== 'undefined' ? localStorage : null);
    if (!store) return out;
    const raw = store.getItem(STORAGE_KEY);
    if (!raw) return out;
    const parsed = JSON.parse(raw);
    if (!parsed || parsed.versionKey !== versionKey || !Array.isArray(parsed.ids)) return out;
    for (const id of parsed.ids) {
      if (typeof id === 'string' && id) out.add(id);
    }
  } catch (e) {
    return new Set();
  }
  return out;
}

function saveRoundReadSet(versionKey, readSet, storage) {
  if (!versionKey) return false;
  try {
    const store = storage || (typeof localStorage !== 'undefined' ? localStorage : null);
    if (!store) return false;
    const ids = [...readSet].filter((id) => typeof id === 'string' && id);
    store.setItem(STORAGE_KEY, JSON.stringify({ versionKey, ids }));
    return true;
  } catch (e) {
    return false;
  }
}

function markRoundItemRead(roundDoc, itemId, storage) {
  const vk = versionKeyOf(roundDoc);
  if (!vk || !itemId) return new Set();
  const validIds = new Set((roundDoc.items || []).map((it) => it && it.id).filter(Boolean));
  const set = loadRoundReadSet(vk, storage);
  if (validIds.has(itemId)) {
    set.add(itemId);
    saveRoundReadSet(vk, set, storage);
  }
  return set;
}

function resolveLib() {
  if (typeof window !== 'undefined' && window.RebangLib) return window.RebangLib;
  if (typeof module !== 'undefined' && module.exports) {
    try { return require('../lib.js'); } catch { return null; }
  }
  return null;
}

function roundSelfHandle(item) {
  if (!item || typeof item !== 'object') return '';
  const direct = String(item.handle || (item.blogger && item.blogger.handle) || '').trim().replace(/^@+/, '').toLowerCase();
  if (direct) return direct;
  const akey = String(item.author_key || '').trim();
  if (akey.indexOf(':') > 0) return akey.slice(akey.indexOf(':') + 1).trim().replace(/^@+/, '').toLowerCase();
  return '';
}

/** item:953 X 止噪防线：过滤推特纯转推与纯他评（严禁正则 lookbehind，兼容 Safari <16.4） */
function isXNoiseRoundItem(item, opts = {}) {
  if (!item || typeof item !== 'object' || item.kind !== 'post') return false;
  const plat = String(item.platform || (item.blogger && item.blogger.platform) || '').toLowerCase();
  if (plat !== 'x') return false;
  const L = resolveLib();
  if (typeof opts.localItem === 'function') {
    const local = opts.localItem(item.id);
    if (local && L && typeof L.isXNoisePost === 'function' && L.isXNoisePost(local)) return true;
  }
  if (item.is_retweet === true) return true;
  if (item.blogger && L && typeof L.isXNoisePost === 'function' && L.isXNoisePost(item)) return true;
  const selfHandle = roundSelfHandle(item);
  if (item.reply_to && typeof item.reply_to === 'object') {
    const target = String(item.reply_to.handle || '').trim().replace(/^@+/, '').toLowerCase();
    if (!selfHandle || !target || target !== selfHandle) return true;
  }
  const raw = String(item.title || item.summary || '').trim();
  if (/^RT\s+@[A-Za-z0-9_]+/i.test(raw)) return true;
  const leadMention = /^@([A-Za-z0-9_]+)(?:\s|$|[:：,，.。!！?？])/.exec(raw);
  if (leadMention) {
    const target = leadMention[1].toLowerCase();
    if (!selfHandle || target !== selfHandle) return true;
  }
  return false;
}

function filterRoundDoc(roundDoc, opts = {}) {
  if (!roundDoc || !Array.isArray(roundDoc.items)) return roundDoc;
  const filtered = roundDoc.items.filter((it) => it && it.id && !isXNoiseRoundItem(it, opts));
  return { ...roundDoc, items: filtered };
}

function roundProgress(roundDoc, readSet, opts = {}) {
  const effective = filterRoundDoc(roundDoc, opts);
  const items = Array.isArray(effective && effective.items) ? effective.items : [];
  const total = items.length;
  let readCount = 0;
  for (const it of items) {
    if (it && it.id && readSet && readSet.has(it.id)) readCount++;
  }
  return { total, readCount, done: total > 0 && readCount >= total };
}

function slotBadgeLabel(item) {
  if (!item) return '';
  if (item.kind === 'post') {
    const L = resolveLib();
    const plat = L && typeof L.bloggerPlatformLabel === 'function'
      ? L.bloggerPlatformLabel(item.platform, item.platform)
      : (item.platform || '');
    return ['博主', plat].filter(Boolean).join('·');
  }
  return item.channel_name ? `频道·${item.channel_name}` : '频道';
}

function doneBannerHTML(doneLabel) {
  return `<div class="round-done" data-round-done role="status">
    <div class="round-done-ttl">${esc(doneLabel || DONE_LABEL)}</div>
    <div class="round-done-acts">
      <button type="button" class="round-go-btn" data-round-go="channels">全部频道</button>
      <button type="button" class="round-go-btn" data-round-go="blogger">全部博主</button>
    </div>
  </div>`;
}

function roundRowsHTML(items, readSet, opts = {}) {
  const arrow = typeof opts.arrowIcon === 'string' ? opts.arrowIcon : '';
  return items.map((it, idx) => {
    const isRead = Boolean(readSet && readSet.has(it.id));
    const when = typeof opts.fmtWhen === 'function' && it.published_at
      ? opts.fmtWhen(it.published_at, it.time_kind)
      : '';
    const slotTag = slotBadgeLabel(it);
    const metaText = [slotTag, it.source, when].filter(Boolean).join(' · ');
    const num = String(idx + 1).padStart(2, '0');
    return `<button type="button" class="digest-row round-row${isRead ? ' is-round-read' : ''}" role="listitem" data-guide-id="${esc(it.id)}" data-round-id="${esc(it.id)}"${it.url ? ` data-guide-url="${esc(it.url)}"` : ''}>
      <span class="round-num" aria-hidden="true">${num}</span>
      <div class="dg-main">
        <div class="dg-meta"><span class="dg-dot" aria-hidden="true"></span><span>${esc(metaText)}</span></div>
        <div class="dg-ttl">${esc(it.title)}</div>
      </div>
      ${arrow}
    </button>`;
  }).join('');
}

/** 简报页「本轮导读」子视图完整 HTML（item:1006 方案 A，同版不跳序，已读仅淡化，严守 item:953 X 止噪） */
function briefPanelHTML(roundDoc, readSet, opts = {}) {
  const effective = filterRoundDoc(roundDoc, opts);
  const items = Array.isArray(effective && effective.items) ? effective.items : [];
  if (!items.length) {
    return `<section class="brief-round-panel" id="briefRoundPanel" data-round-panel aria-label="本轮导读">
      <div class="brief-empty" role="status" data-round-empty>
        <strong>本轮导读暂未生成</strong>
        <p>你可以直接前往频道或博主浏览最新内容。</p>
        <div class="round-done-acts">
          <button type="button" class="round-go-btn" data-round-go="channels">全部频道</button>
          <button type="button" class="round-go-btn" data-round-go="blogger">全部博主</button>
        </div>
      </div>
    </section>`;
  }
  const prog = roundProgress(effective, readSet);
  const statText = prog.done
    ? `${effective.done_label || DONE_LABEL} · ${prog.readCount}/${prog.total}`
    : `已读 ${prog.readCount}/${prog.total}`;
  return `<section class="brief-round-panel" id="briefRoundPanel" data-round-panel aria-label="本轮导读">
    <div class="brief-round-head">
      <span class="brief-round-sub">本轮精选 ${prog.total} 条 · 跨频道与博主均衡</span>
      <span class="brief-round-stat" data-round-stat>${esc(statText)}</span>
    </div>
    ${prog.done ? doneBannerHTML(effective.done_label || DONE_LABEL) : ''}
    <div class="brief-round-list" id="briefRoundList" data-guide-source="round" role="list" aria-label="本轮导读列表">${roundRowsHTML(items, readSet, opts)}</div>
  </section>`;
}

/** 列表 HTML（同版不跳序，已读仅淡化） */
function desktopListHTML(roundDoc, readSet, opts = {}) {
  const effective = filterRoundDoc(roundDoc, opts);
  const items = Array.isArray(effective && effective.items) ? effective.items : [];
  if (!items.length) return '';
  const prog = roundProgress(effective, readSet);
  return `${prog.done ? doneBannerHTML(effective.done_label || DONE_LABEL) : ''}${roundRowsHTML(items, readSet, opts)}`;
}

/** 手机/横屏矮屏紧凑本轮导读块 HTML（保留纯函数导出供历史单测兼容） */
function mobileBlockHTML(roundDoc, readSet, opts = {}) {
  const effective = filterRoundDoc(roundDoc, opts);
  const items = Array.isArray(effective && effective.items) ? effective.items : [];
  if (!items.length) return '';
  const prog = roundProgress(effective, readSet);
  const expanded = Boolean(opts.expanded);
  const statText = prog.done
    ? `${effective.done_label || DONE_LABEL} · ${prog.readCount}/${prog.total}`
    : `${prog.readCount}/${prog.total}`;
  const nextItem = items.find((it) => it && it.id && !(readSet && readSet.has(it.id))) || items[0];
  const preview = prog.done ? (effective.done_label || DONE_LABEL) : (nextItem ? nextItem.title : '');
  const rows = items.map((it, idx) => {
    const isRead = Boolean(readSet && readSet.has(it.id));
    const num = String(idx + 1).padStart(2, '0');
    const tag = slotBadgeLabel(it);
    return `<button type="button" class="sg-round-row${isRead ? ' is-round-read' : ''}" role="listitem" data-round-id="${esc(it.id)}"${it.url ? ` data-guide-url="${esc(it.url)}"` : ''}>
      <i class="sg-round-num" aria-hidden="true">${num}</i>
      <span class="sg-round-body">
        <span class="sg-round-meta">${esc([tag, it.source].filter(Boolean).join(' · '))}</span>
        <span class="sg-round-ttl">${esc(it.title)}</span>
      </span>
    </button>`;
  }).join('');
  return `<section class="sg-round-mobile" id="sgRoundBlock" data-round-mobile aria-label="本轮导读">
    <button type="button" class="sg-round-toggle" data-round-toggle aria-expanded="${expanded ? 'true' : 'false'}">
      <strong class="sg-round-k">本轮导读</strong>
      <span class="sg-round-preview">${esc(preview)}</span>
      <span class="sg-round-stat">${esc(statText)}</span>
      <span class="sg-round-act" aria-hidden="true">${expanded ? '收起' : '展开'}</span>
    </button>
    <div class="sg-round-panel" data-round-panel${expanded ? '' : ' hidden'}>
      ${prog.done ? doneBannerHTML(effective.done_label || DONE_LABEL) : ''}
      <div class="sg-round-list" role="list">${rows}</div>
    </div>
  </section>`;
}

const api = {
  SCHEMA,
  STORAGE_KEY,
  DONE_LABEL,
  versionKeyOf,
  isValidRound,
  isXNoiseRoundItem,
  filterRoundDoc,
  loadRoundReadSet,
  saveRoundReadSet,
  markRoundItemRead,
  roundProgress,
  slotBadgeLabel,
  doneBannerHTML,
  briefPanelHTML,
  desktopListHTML,
  mobileBlockHTML,
};

if (typeof window !== 'undefined') window.RebangRoundGuide = api;
if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();

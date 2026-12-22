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

function roundProgress(roundDoc, readSet) {
  const items = Array.isArray(roundDoc && roundDoc.items) ? roundDoc.items : [];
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
    const L = typeof window !== 'undefined' ? window.RebangLib : null;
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

/** 桌面/平板右栏导读列表 HTML（复用 #readerGuideList，同版不跳序，已读仅淡化） */
function desktopListHTML(roundDoc, readSet, opts = {}) {
  const items = Array.isArray(roundDoc && roundDoc.items) ? roundDoc.items : [];
  if (!items.length) return '';
  const prog = roundProgress(roundDoc, readSet);
  const arrow = typeof opts.arrowIcon === 'string' ? opts.arrowIcon : '';
  const rows = items.map((it, idx) => {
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
  return `${prog.done ? doneBannerHTML(roundDoc.done_label || DONE_LABEL) : ''}${rows}`;
}

/** 手机/横屏矮屏紧凑本轮导读块 HTML（默认折叠成单行高对比栏不挤占首屏，点击按需展开 5 条；复用 #sgBriefHost 不新增底栏） */
function mobileBlockHTML(roundDoc, readSet, opts = {}) {
  const items = Array.isArray(roundDoc && roundDoc.items) ? roundDoc.items : [];
  if (!items.length) return '';
  const prog = roundProgress(roundDoc, readSet);
  const expanded = Boolean(opts.expanded);
  const statText = prog.done
    ? `${roundDoc.done_label || DONE_LABEL} · ${prog.readCount}/${prog.total}`
    : `${prog.readCount}/${prog.total}`;
  const nextItem = items.find((it) => it && it.id && !(readSet && readSet.has(it.id))) || items[0];
  const preview = prog.done ? (roundDoc.done_label || DONE_LABEL) : (nextItem ? nextItem.title : '');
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
      ${prog.done ? doneBannerHTML(roundDoc.done_label || DONE_LABEL) : ''}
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
  loadRoundReadSet,
  saveRoundReadSet,
  markRoundItemRead,
  roundProgress,
  slotBadgeLabel,
  doneBannerHTML,
  desktopListHTML,
  mobileBlockHTML,
};

if (typeof window !== 'undefined') window.RebangRoundGuide = api;
if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();

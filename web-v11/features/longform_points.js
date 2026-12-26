'use strict';
(function () {
/**
 * Wave-2B 长文带段号导读（item:1005 PR-2）
 * - 纯前端按需懒加载消费 data/longform-points.json（受 meta.json longform_point_ids 白名单门禁，冷启动与未命中文章 0 请求）。
 * - N7 严格纯文本 DOM 构建：全模块零 innerHTML / insertAdjacentHTML，所有 AI 概括、原文引文与元信息均经 textContent 写入，免疫未闭合 HTML 标签与 XSS。
 * - A13 前端二次验真：仅在排除 .art-orig / .orig / .quote 的主正文 [data-blocks] 内校验 [data-orig-slot] 与去空白引文子串，有效 <2 条静默隐藏整张卡片。
 * - A11 / A12：卡片挂载在 [data-blocks] 外部上方，进入「看原文」自动隐藏、切回中文恢复，异步延迟插入时按高度差补偿 scrollTop 不跳位。
 * - 零 lookbehind 正则（兼容 Safari < 16.4）。
 */
const SCHEMA = 'rebang.longform-points/1';
const MIN_POINTS = 2;
const MAX_POINTS = 3;
const CARD_TITLE = '长文导读';
const AI_DISCLAIMER = 'AI 概括 · 以原文为准';
const EXCLUDE_SELECTOR = '.art-orig, .orig, .quote';
const HIGHLIGHT_CLASS = 'is-lp-highlight';
const HIGHLIGHT_MS = 2200;

let listIdSeq = 0;
let activeHighlightEl = null;
let activeHighlightTimer = 0;

function isPlainObject(v) {
  return Boolean(v) && typeof v === 'object' && !Array.isArray(v);
}

/** 去除空白字符（与 rebang/longform_points/verify.py:strip_ws 同口径，零 lookbehind，不做全半角归一） */
function stripWs(text) {
  if (typeof text !== 'string') return '';
  return text.replace(/[\s\u0085]+/g, '');
}

/** 白名单门禁（A16）：仅当文章 ID 命中 meta.json longform_point_ids 时才允许发起请求 */
function hasLongformPoints(meta, itemId) {
  if (!isPlainObject(meta) || typeof itemId !== 'string' || !itemId) return false;
  const ids = meta.longform_point_ids;
  if (!Array.isArray(ids) || !ids.length) return false;
  return ids.includes(itemId);
}

/** 校验 data/longform-points.json 结构与发布版本一致性 */
function isValidDoc(doc, meta) {
  if (!isPlainObject(doc)) return false;
  if (doc.schema !== SCHEMA) return false;
  if (!isPlainObject(doc.items)) return false;
  if (isPlainObject(meta) && meta.publication_id && doc.publication_id && doc.publication_id !== meta.publication_id) {
    return false;
  }
  return true;
}

/** 安全读取单篇文章条目（防原型链属性污染） */
function getEntryForItem(doc, itemId) {
  if (!isPlainObject(doc) || !isPlainObject(doc.items) || typeof itemId !== 'string' || !itemId) return null;
  if (!Object.prototype.hasOwnProperty.call(doc.items, itemId)) return null;
  const entry = doc.items[itemId];
  if (!isPlainObject(entry) || !Array.isArray(entry.points)) return null;
  return entry;
}

/** 查找主正文 [data-blocks]（严格排除 .art-orig, .orig, .quote，复用 app.js 口径） */
function findMainBlocks(body) {
  if (!body || typeof body.querySelectorAll !== 'function') return null;
  const list = body.querySelectorAll('[data-blocks]');
  for (let i = 0; i < list.length; i++) {
    const el = list[i];
    if (el && (typeof el.closest !== 'function' || !el.closest(EXCLUDE_SELECTOR))) {
      return el;
    }
  }
  return null;
}

/** 在主正文 [data-blocks] 内按槽号查找目标段落元素（A11：绝不命中隐藏英文原文） */
function findMainSlotElement(mainBlocks, slotIdx) {
  if (!mainBlocks || !Number.isInteger(slotIdx) || slotIdx < 0) return null;
  if (typeof mainBlocks.querySelectorAll !== 'function') return null;
  const list = mainBlocks.querySelectorAll('[data-orig-slot="' + slotIdx + '"]');
  for (let i = 0; i < list.length; i++) {
    const el = list[i];
    if (el && (typeof el.closest !== 'function' || !el.closest(EXCLUDE_SELECTOR))) {
      return el;
    }
  }
  return null;
}

/**
 * A13 纯逻辑二次验真：
 * - 验证 slot_idx 为非负整数且不重复；
 * - 验证 point / quote 为非空字符串；
 * - 验证去空白后的 quote 仍存在于目标段落文本内；
 * - 最多保留 3 条；最终有效条数 < 2 时返回空数组（静默隐藏整张卡片）。
 */
function verifyPointsAgainstSlots(entry, getSlotText) {
  if (!isPlainObject(entry) || !Array.isArray(entry.points) || typeof getSlotText !== 'function') return [];
  const verified = [];
  const usedSlots = new Set();
  for (let i = 0; i < entry.points.length; i++) {
    if (verified.length >= MAX_POINTS) break;
    const raw = entry.points[i];
    if (!isPlainObject(raw)) continue;
    const slotIdx = raw.slot_idx;
    if (!Number.isInteger(slotIdx) || slotIdx < 0 || usedSlots.has(slotIdx)) continue;
    if (typeof raw.point !== 'string' || typeof raw.quote !== 'string') continue;
    const point = raw.point.trim();
    const quote = raw.quote.trim();
    if (!point || !quote) continue;
    const cleanQuote = stripWs(quote);
    if (!cleanQuote) continue;
    const slotText = getSlotText(slotIdx);
    if (typeof slotText !== 'string' || !slotText) continue;
    if (!stripWs(slotText).includes(cleanQuote)) continue;
    usedSlots.add(slotIdx);
    verified.push({
      slot_idx: slotIdx,
      point,
      quote,
      ai_summary: true,
    });
  }
  return verified.length >= MIN_POINTS ? verified : [];
}

/** 在真实主正文 DOM 上执行 A13 二次验真 */
function verifyPointsAgainstDOM(entry, mainBlocks) {
  if (!mainBlocks) return [];
  return verifyPointsAgainstSlots(entry, (slotIdx) => {
    const el = findMainSlotElement(mainBlocks, slotIdx);
    return el ? String(el.textContent || '') : null;
  });
}

function clearSlotHighlight() {
  if (activeHighlightTimer) {
    clearTimeout(activeHighlightTimer);
    activeHighlightTimer = 0;
  }
  if (activeHighlightEl) {
    if (activeHighlightEl.classList) activeHighlightEl.classList.remove(HIGHLIGHT_CLASS);
    if (typeof activeHighlightEl.removeAttribute === 'function') {
      activeHighlightEl.removeAttribute('data-lp-highlighted');
    }
    activeHighlightEl = null;
  }
}

function highlightSlotElement(targetEl) {
  clearSlotHighlight();
  if (!targetEl) return;
  if (targetEl.classList) {
    targetEl.classList.remove(HIGHLIGHT_CLASS);
    // 触发一次布局读取，保证重复点击同一段落也能重放信号高亮
    void targetEl.offsetWidth;
    targetEl.classList.add(HIGHLIGHT_CLASS);
  }
  if (typeof targetEl.setAttribute === 'function') {
    targetEl.setAttribute('data-lp-highlighted', '1');
  }
  activeHighlightEl = targetEl;
  activeHighlightTimer = setTimeout(() => {
    activeHighlightTimer = 0;
    if (activeHighlightEl === targetEl) activeHighlightEl = null;
    if (targetEl.isConnected !== false) {
      if (targetEl.classList) targetEl.classList.remove(HIGHLIGHT_CLASS);
      if (typeof targetEl.removeAttribute === 'function') {
        targetEl.removeAttribute('data-lp-highlighted');
      }
    }
  }, HIGHLIGHT_MS);
}

function fallbackCalcScrollTop({scrollTop = 0, bodyTop = 0, bodyHeight = 0, targetTop = 0, maxScroll = Infinity, offsetPx = 0} = {}) {
  const sTop = Number(scrollTop);
  const bTop = Number(bodyTop);
  const tTop = Number(targetTop);
  const bH = Number(bodyHeight);
  const off = Number(offsetPx);
  if (!Number.isFinite(sTop) || !Number.isFinite(bTop) || !Number.isFinite(tTop)) return null;
  const safeOff = Number.isFinite(off) ? off : 0;
  let desiredOffset = safeOff;
  if (safeOff < 0) desiredOffset = 12;
  else if (Number.isFinite(bH) && bH > 0) desiredOffset = Math.min(safeOff, Math.max(12, Math.floor(bH * 0.45)));
  const raw = Math.round(sTop + (tTop - bTop) - desiredOffset);
  const hi = Number.isFinite(maxScroll) ? Math.max(0, Math.round(maxScroll)) : Infinity;
  return Math.max(0, Math.min(hi, raw));
}

/** A11 精准段号回跳：仅定位主正文中文段落，复用 calcOrigSlotScrollTop 平滑滚动并短暂信号高亮 */
function jumpToSlot(body, slotIdx, opts = {}) {
  if (!body || !Number.isInteger(slotIdx) || slotIdx < 0) return false;
  if (body.classList && body.classList.contains('is-orig-mode')) return false;
  const mainBlocks = findMainBlocks(body);
  const targetEl = findMainSlotElement(mainBlocks, slotIdx);
  if (!targetEl) return false;

  const calc = typeof opts.calcOrigSlotScrollTop === 'function'
    ? opts.calcOrigSlotScrollTop
    : (typeof window !== 'undefined' && window.RebangLib && typeof window.RebangLib.calcOrigSlotScrollTop === 'function'
      ? window.RebangLib.calcOrigSlotScrollTop
      : fallbackCalcScrollTop);

  let computed = null;
  if (typeof body.getBoundingClientRect === 'function' && typeof targetEl.getBoundingClientRect === 'function') {
    const bodyR = body.getBoundingClientRect();
    const barR = opts.barEl && typeof opts.barEl.getBoundingClientRect === 'function'
      ? opts.barEl.getBoundingClientRect()
      : null;
    const topEdge = barR ? Math.max(bodyR.top, barR.bottom) : bodyR.top;
    const targetR = targetEl.getBoundingClientRect();
    const maxScroll = Math.max(0, (Number(body.scrollHeight) || 0) - (Number(body.clientHeight) || 0));
    computed = calc({
      scrollTop: Number(body.scrollTop) || 0,
      bodyTop: topEdge,
      bodyHeight: Number(body.clientHeight) || 0,
      targetTop: targetR.top,
      maxScroll,
      offsetPx: 16,
    });
  }

  if (computed !== null) {
    if (typeof body.scrollTo === 'function') {
      body.scrollTo({top: computed, behavior: opts.reduceMotion ? 'auto' : 'smooth'});
    } else {
      body.scrollTop = computed;
    }
  } else if (typeof targetEl.scrollIntoView === 'function') {
    targetEl.scrollIntoView({behavior: opts.reduceMotion ? 'auto' : 'smooth', block: 'start'});
  }

  highlightSlotElement(targetEl);
  if (typeof opts.onJump === 'function') opts.onJump(targetEl, computed);
  return true;
}

/**
 * N7 严格纯文本 DOM 构建（零 innerHTML / insertAdjacentHTML）：
 * 所有 point、quote 与标识均经 textContent 写入纯文本节点。
 */
function buildCardElement(doc, points, opts = {}) {
  if (!doc || typeof doc.createElement !== 'function' || !Array.isArray(points) || points.length < MIN_POINTS) {
    return null;
  }
  const expanded = opts.expanded !== false;
  const listId = 'lpList-' + (++listIdSeq);

  const section = doc.createElement('section');
  section.className = expanded ? 'lp-card' : 'lp-card is-collapsed';
  section.setAttribute('data-lp-card', '1');
  section.setAttribute('data-art-zh', '');
  section.setAttribute('aria-label', CARD_TITLE);

  const toggle = doc.createElement('button');
  toggle.type = 'button';
  toggle.className = 'lp-toggle';
  toggle.setAttribute('data-lp-toggle', '1');
  toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
  toggle.setAttribute('aria-controls', listId);

  const headLeft = doc.createElement('span');
  headLeft.className = 'lp-head-l';

  const mark = doc.createElement('span');
  mark.className = 'lp-mark';
  mark.setAttribute('aria-hidden', 'true');
  headLeft.appendChild(mark);

  const titleEl = doc.createElement('strong');
  titleEl.className = 'lp-title';
  titleEl.textContent = CARD_TITLE;
  headLeft.appendChild(titleEl);

  const badge = doc.createElement('span');
  badge.className = 'lp-disclaimer';
  badge.setAttribute('data-lp-disclaimer', '1');
  badge.textContent = AI_DISCLAIMER;
  headLeft.appendChild(badge);

  const chevron = doc.createElement('span');
  chevron.className = 'lp-chevron';
  chevron.setAttribute('data-lp-chevron', '1');
  chevron.setAttribute('aria-hidden', 'true');
  chevron.textContent = expanded ? '收起' : '展开';

  toggle.appendChild(headLeft);
  toggle.appendChild(chevron);
  section.appendChild(toggle);

  const list = doc.createElement('div');
  list.className = 'lp-list';
  list.id = listId;
  list.setAttribute('data-lp-list', '1');
  list.setAttribute('role', 'list');
  list.setAttribute('aria-label', '长文导读要点列表');
  list.hidden = !expanded;

  const limit = Math.min(MAX_POINTS, points.length);
  for (let i = 0; i < limit; i++) {
    const p = points[i];
    const itemBtn = doc.createElement('button');
    itemBtn.type = 'button';
    itemBtn.className = 'lp-item';
    itemBtn.setAttribute('data-lp-item', '1');
    itemBtn.setAttribute('data-lp-slot', String(p.slot_idx));
    itemBtn.setAttribute('role', 'listitem');

    const idxEl = doc.createElement('span');
    idxEl.className = 'lp-idx';
    idxEl.setAttribute('aria-hidden', 'true');
    idxEl.textContent = '0' + (i + 1);

    const itemBody = doc.createElement('span');
    itemBody.className = 'lp-item-body';

    const pointEl = doc.createElement('span');
    pointEl.className = 'lp-point';
    pointEl.setAttribute('data-lp-point', '1');
    pointEl.textContent = p.point;

    const quoteWrap = doc.createElement('span');
    quoteWrap.className = 'lp-quote';
    quoteWrap.setAttribute('data-lp-quote', '1');

    const quoteLbl = doc.createElement('span');
    quoteLbl.className = 'lp-quote-lbl';
    quoteLbl.setAttribute('aria-hidden', 'true');
    quoteLbl.textContent = '原文';

    const quoteTxt = doc.createElement('span');
    quoteTxt.className = 'lp-quote-txt';
    quoteTxt.setAttribute('data-lp-quote-txt', '1');
    quoteTxt.textContent = p.quote;

    quoteWrap.appendChild(quoteLbl);
    quoteWrap.appendChild(quoteTxt);

    const jumpRow = doc.createElement('span');
    jumpRow.className = 'lp-jump-row';
    const jumpCue = doc.createElement('span');
    jumpCue.className = 'lp-jump-cue';
    jumpCue.setAttribute('aria-hidden', 'true');
    jumpCue.textContent = '跳至原段 →';
    jumpRow.appendChild(jumpCue);

    itemBody.appendChild(pointEl);
    itemBody.appendChild(quoteWrap);
    itemBody.appendChild(jumpRow);

    itemBtn.appendChild(idxEl);
    itemBtn.appendChild(itemBody);

    if (typeof itemBtn.addEventListener === 'function') {
      itemBtn.addEventListener('click', () => {
        const sel = typeof window !== 'undefined' && window.getSelection ? window.getSelection() : null;
        if (sel && !sel.isCollapsed && typeof itemBtn.contains === 'function' && itemBtn.contains(sel.anchorNode)) {
          return;
        }
        if (typeof opts.onSelectSlot === 'function') opts.onSelectSlot(p.slot_idx);
      });
    }

    list.appendChild(itemBtn);
  }

  if (typeof toggle.addEventListener === 'function') {
    toggle.addEventListener('click', () => {
      const nextExpanded = list.hidden;
      list.hidden = !nextExpanded;
      toggle.setAttribute('aria-expanded', nextExpanded ? 'true' : 'false');
      chevron.textContent = nextExpanded ? '收起' : '展开';
      if (section.classList) section.classList.toggle('is-collapsed', !nextExpanded);
    });
  }

  section.appendChild(list);
  return section;
}

/**
 * A12 挂载导读卡：
 * - 严格插入在主正文 [data-blocks] 外部上方，绝不改变 [data-blocks] 内块序号；
 * - 若插入时已处于滚动位置（scrollTop > 0），按插入前后 [data-blocks] 顶部位置差精确补偿 scrollTop，保持当前阅读行不跳动；
 * - 若插入时正处于「看原文」模式（is-orig-mode），标记 data-lp-pending-compensate="1" 不动原文 scrollTop，待返回中文时再精确补偿。
 */
function mountIntoArticle(body, entry, opts = {}) {
  clearSlotHighlight();
  if (!body) return null;
  const existing = typeof body.querySelector === 'function' ? body.querySelector('[data-lp-card]') : null;
  const mainBlocks = findMainBlocks(body);
  if (!mainBlocks || !mainBlocks.parentNode) {
    if (existing && typeof existing.remove === 'function') existing.remove();
    return null;
  }
  const verified = verifyPointsAgainstDOM(entry, mainBlocks);
  if (verified.length < MIN_POINTS) {
    if (existing && typeof existing.remove === 'function') existing.remove();
    return null;
  }
  if (existing && typeof existing.remove === 'function') existing.remove();

  const doc = body.ownerDocument || (typeof document !== 'undefined' ? document : null);
  const card = buildCardElement(doc, verified, {
    expanded: opts.expanded !== false,
    onSelectSlot: (slotIdx) => jumpToSlot(body, slotIdx, opts),
  });
  if (!card) return null;

  const inOrig = Boolean(opts.inOrigMode || (body.classList && body.classList.contains('is-orig-mode')));
  if (inOrig) {
    card.setAttribute('data-lp-pending-compensate', '1');
    mainBlocks.parentNode.insertBefore(card, mainBlocks);
    return card;
  }

  const beforeScrollTop = Number(body.scrollTop) || 0;
  const beforeTop = beforeScrollTop > 0 && typeof mainBlocks.getBoundingClientRect === 'function'
    ? mainBlocks.getBoundingClientRect().top
    : null;

  mainBlocks.parentNode.insertBefore(card, mainBlocks);

  if (beforeScrollTop > 0 && beforeTop !== null) {
    const afterTop = mainBlocks.getBoundingClientRect().top;
    const delta = afterTop - beforeTop;
    if (Number.isFinite(delta) && delta > 0) {
      const maxScroll = Math.max(0, (Number(body.scrollHeight) || 0) - (Number(body.clientHeight) || 0));
      const nextTop = Math.min(maxScroll, Math.max(0, Math.round(beforeScrollTop + delta)));
      body.scrollTop = nextTop;
      if (typeof opts.onScrollCompensated === 'function') {
        opts.onScrollCompensated(body.scrollTop, delta);
      }
    }
  }
  return card;
}

/** 若卡片是在「看原文」期间插入的，切回中文移除 is-orig-mode 后计算精确高度差 */
function measurePendingOrigCompensation(body) {
  if (!body || typeof body.querySelector !== 'function') return 0;
  const card = body.querySelector('[data-lp-card][data-lp-pending-compensate="1"]');
  if (!card) return 0;
  card.removeAttribute('data-lp-pending-compensate');
  const mainBlocks = findMainBlocks(body);
  if (!mainBlocks || typeof mainBlocks.getBoundingClientRect !== 'function') return 0;
  const prevHidden = card.hidden;
  card.hidden = true;
  const beforeTop = mainBlocks.getBoundingClientRect().top;
  card.hidden = prevHidden;
  const afterTop = mainBlocks.getBoundingClientRect().top;
  const delta = afterTop - beforeTop;
  return Number.isFinite(delta) && delta > 0 ? delta : 0;
}

const api = {
  SCHEMA,
  MIN_POINTS,
  MAX_POINTS,
  CARD_TITLE,
  AI_DISCLAIMER,
  EXCLUDE_SELECTOR,
  HIGHLIGHT_CLASS,
  stripWs,
  hasLongformPoints,
  isValidDoc,
  getEntryForItem,
  findMainBlocks,
  findMainSlotElement,
  verifyPointsAgainstSlots,
  verifyPointsAgainstDOM,
  buildCardElement,
  jumpToSlot,
  mountIntoArticle,
  measurePendingOrigCompensation,
  clearSlotHighlight,
};

if (typeof window !== 'undefined') window.RebangLongformPoints = api;
if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();

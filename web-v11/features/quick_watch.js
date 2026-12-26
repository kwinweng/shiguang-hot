'use strict';
(function () {
/**
 * Wave-1A：我有 5 分钟（预算阅读包）+ 关注单 / 追后续（纯前端零新增 AI 费用）
 * - 严守冷启动 search-index.json 请求 === 0（仅在用户主动点开后懒加载）。
 * - 零 lookbehind 正则、零内联 script/on*、100% try/catch 存储容错，绝不污染主已读 sg_read_ids_v1。
 * - 自动挂载至 window.RebangQuickWatch，同时导出 module.exports 供 Node 单测。
 */
const L = typeof module !== 'undefined' && module.exports ? require('../lib.js') : window.RebangLib;

const WATCH_STORAGE_KEY = 'sg_watch_topics_v1';
const FIVE_MIN_PREFS_KEY = 'sg_five_min_prefs_v1';
const WATCH_MAX_TOPICS = 30;
const WATCH_MAX_QUERY_CHARS = 40;
const WATCH_MAX_SEEN_IDS = 20;
const WATCH_MAX_BYTES = 12 * 1024;
const VALID_BUDGETS = [5, 10];
const DEFAULT_BUDGET = 5;
const CHARS_PER_MIN = (L && Number(L.READER_CHARS_PER_MIN) > 0) ? Number(L.READER_CHARS_PER_MIN) : 400;

const ALL_SCOPES = [
  ...((L && L.SEARCH_CHANNEL_SCOPES) || [
    { value: 'news:current', label: '时事' },
    { value: 'news:finance', label: '财经' },
    { value: 'news:tech-ai', label: '科技与 AI' },
    { value: 'news:digital', label: '数码' },
    { value: 'news:tools', label: '工具与项目' },
  ]),
  ...((L && L.SEARCH_PLATFORM_SCOPES) || [
    { value: 'post:telegram', label: '电报' },
    { value: 'post:x', label: '推特' },
    { value: 'post:blog', label: '博客' },
    { value: 'post:jike', label: '即刻' },
    { value: 'post:weibo', label: '微博' },
    { value: 'post:wechat', label: '公众号' },
    { value: 'post:youtube', label: '油管' },
  ]),
];
const SCOPE_LABEL_MAP = new Map(ALL_SCOPES.map((s) => [s.value, s.label]));

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function resolveStorage(storage) {
  if (storage !== undefined) return storage;
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null;
  } catch {
    return null;
  }
}

function nowIsoString(now) {
  let d;
  if (now instanceof Date) d = now;
  else if (typeof now === 'number' && Number.isFinite(now)) d = new Date(now);
  else if (typeof now === 'string' && now.trim()) {
    const ms = L && typeof L.parseUtcMs === 'function' ? L.parseUtcMs(now) : Date.parse(now);
    d = Number.isFinite(ms) ? new Date(ms) : new Date();
  } else {
    d = new Date();
  }
  return Number.isFinite(d.getTime()) ? d.toISOString() : new Date().toISOString();
}

function utf8ByteLength(str) {
  const text = String(str || '');
  if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(text).length;
  if (typeof Buffer !== 'undefined') return Buffer.byteLength(text, 'utf8');
  return text.length * 3;
}

function parseEntryMs(value) {
  if (L && typeof L.parseUtcMs === 'function') return L.parseUtcMs(value);
  if (typeof value === 'number') return Number.isFinite(value) ? value : NaN;
  if (typeof value !== 'string' || !value.trim()) return NaN;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? ms : NaN;
}

function webSnapshot(entry) {
  if (!L || !L.isWebNews || !L.isWebNews(entry) || entry.translation || !entry.translated) return entry;
  return {
    ...entry,
    translation: {
      title: entry.translation_title,
      summary: entry.translation_summary,
      summary_source: entry.summary_source,
    },
  };
}

function isHeldEntry(entry) {
  if (!entry || typeof entry !== 'object' || !entry.id) return true;
  if (L && typeof L.isWebNews === 'function' && L.isWebNews(entry)) {
    const card = L.display(webSnapshot(entry));
    return Boolean(card && card.held);
  }
  return false;
}

function scopeOf(entry) {
  if (!entry || typeof entry !== 'object') return '';
  if (typeof entry._scope === 'string' && entry._scope) return entry._scope;
  if (L && typeof L.searchScopeOf === 'function') return L.searchScopeOf(entry);
  return '';
}

function scopeLabel(scope) {
  return SCOPE_LABEL_MAP.get(scope) || '';
}

function displayTitleOf(entry) {
  if (!entry || typeof entry !== 'object') return '';
  if (L && typeof L.isWebNews === 'function' && L.isWebNews(entry)) {
    const card = L.display(webSnapshot(entry));
    if (card && card.title) return card.title;
  }
  return entry.display_title
    || (entry.translated && entry.translation && entry.translation.title)
    || entry.translation_title
    || entry.title
    || entry.summary
    || '';
}

function fmtVideoDuration(ms) {
  if (L && typeof L.fmtDur === 'function') return L.fmtDur(ms);
  const totalSec = Math.max(0, Math.round(Number(ms) / 1000));
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  return h > 0
    ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
    : `${m}:${String(s).padStart(2, '0')}`;
}

/* ==================== 一、我有 5 分钟（sg_five_min_prefs_v1） ==================== */

function sanitizeBudget(value) {
  const n = Number(value);
  return n === 10 ? 10 : DEFAULT_BUDGET;
}

function loadFiveMinPrefs(storage) {
  const fallback = { v: 1, budget: DEFAULT_BUDGET };
  const store = resolveStorage(storage);
  if (!store) return fallback;
  try {
    const raw = store.getItem(FIVE_MIN_PREFS_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return fallback;
    return { v: 1, budget: sanitizeBudget(parsed.budget) };
  } catch {
    return fallback;
  }
}

function saveFiveMinPrefs(budget, storage) {
  const prefs = { v: 1, budget: sanitizeBudget(budget) };
  const store = resolveStorage(storage);
  if (!store) return { ok: false, prefs };
  try {
    store.setItem(FIVE_MIN_PREFS_KEY, JSON.stringify(prefs));
    return { ok: true, prefs };
  } catch {
    return { ok: false, prefs };
  }
}

/** 单条预算成本估算：严格复用 L.READER_CHARS_PER_MIN=400；未知字数/无正文/无时长视频绝不硬估。 */
function estimateEntryCost(entry) {
  if (!entry || typeof entry !== 'object') {
    return { known: false, isVideo: false, wordCount: null, durationMs: null, minutes: null, costLabel: '字数未知', role: 'unknown' };
  }
  const sc = scopeOf(entry);
  const rawDur = entry.duration_ms;
  const hasDur = typeof rawDur === 'number' && Number.isFinite(rawDur) && rawDur > 0;
  const isVideo = sc === 'post:youtube' || hasDur;
  if (isVideo) {
    if (!hasDur) {
      return { known: false, isVideo: true, wordCount: 0, durationMs: null, minutes: null, costLabel: '时长未知', role: 'unknown' };
    }
    const durationMs = Math.round(rawDur);
    const minutes = Math.max(1, Math.round(durationMs / 60000));
    const durText = fmtVideoDuration(durationMs);
    return {
      known: true,
      isVideo: true,
      wordCount: 0,
      durationMs,
      minutes,
      costLabel: durText ? `视频 ${durText}` : `约 ${minutes} 分钟`,
      role: 'video',
    };
  }
  const rawWc = entry.word_count;
  if (typeof rawWc !== 'number' || !Number.isFinite(rawWc)) {
    return { known: false, isVideo: false, wordCount: null, durationMs: null, minutes: null, costLabel: '字数未知', role: 'unknown' };
  }
  const wordCount = Math.floor(rawWc);
  if (wordCount <= 0) {
    return { known: false, isVideo: false, wordCount: 0, durationMs: null, minutes: null, costLabel: '无正文', role: 'unknown' };
  }
  const minutes = Math.max(1, Math.round(wordCount / CHARS_PER_MIN));
  const role = minutes >= 2 ? 'deep' : 'quick';
  return {
    known: true,
    isVideo: false,
    wordCount,
    durationMs: null,
    minutes,
    costLabel: `约 ${minutes} 分钟`,
    role,
  };
}

function isLegacyIndex(entries) {
  const valid = (Array.isArray(entries) ? entries : []).filter((e) => !isHeldEntry(e));
  if (!valid.length) return false;
  return !valid.some((e) => typeof e.word_count === 'number' && Number.isFinite(e.word_count));
}

function normalizeIdSet(ids) {
  if (ids instanceof Set) return ids;
  if (Array.isArray(ids)) return new Set(ids.filter((id) => typeof id === 'string' && id));
  return new Set();
}

function toPackCard(entry, cost, readSet) {
  const sc = scopeOf(entry);
  const pubMs = parseEntryMs(entry.published_at);
  return {
    entry,
    id: entry.id,
    title: displayTitleOf(entry),
    sourceName: entry.source_name || '',
    scope: sc,
    scopeLabel: scopeLabel(sc),
    publishedAt: entry.published_at || '',
    _pubMs: Number.isFinite(pubMs) ? pubMs : -Infinity,
    isRead: readSet.has(entry.id),
    isVideo: cost.isVideo,
    wordCount: cost.wordCount,
    durationMs: cost.durationMs,
    minutes: cost.minutes,
    costLabel: cost.costLabel,
    role: cost.role,
  };
}

function compareCandidates(a, b) {
  if (a.isRead !== b.isRead) return a.isRead ? 1 : -1;
  if (a._pubMs !== b._pubMs) return b._pubMs - a._pubMs;
  return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
}

function pickBestCandidate(pool, predicate, usedIds, usedScopes, usedSources) {
  let best = null;
  let bestScore = -Infinity;
  for (let i = 0; i < pool.length; i++) {
    const c = pool[i];
    if (usedIds.has(c.id)) continue;
    if (!predicate(c)) continue;
    let score = 0;
    if (!c.isRead) score += 10000;
    if (c.scope && !usedScopes.has(c.scope)) score += 1000;
    if (c.sourceName && !usedSources.has(c.sourceName)) score += 200;
    // 保留时间先后作为细粒度排序（pool 已按未读 + published_at 降序）
    score -= i * 0.01;
    if (score > bestScore) {
      bestScore = score;
      best = c;
    }
  }
  return best;
}

function selectOneBudgetPack(pool, budget) {
  const maxItems = budget === 10 ? 7 : 5;
  const deepTarget = budget === 10 ? 2 : 1;
  const deepMaxMin = budget === 10 ? 5 : 3;
  const usedIds = new Set();
  const usedScopes = new Set();
  const usedSources = new Set();
  const picked = [];
  let remaining = budget;

  function take(cand) {
    if (!cand) return false;
    usedIds.add(cand.id);
    if (cand.scope) usedScopes.add(cand.scope);
    if (cand.sourceName) usedSources.add(cand.sourceName);
    picked.push(cand);
    remaining -= cand.minutes;
    return true;
  }

  // 1) 优先挑 1–2 篇 2–3(或 2–5) 分钟深度内容
  for (let k = 0; k < deepTarget && remaining >= 2 && picked.length < maxItems; k++) {
    const deep = pickBestCandidate(
      pool,
      (c) => !c.isVideo && c.role === 'deep' && c.minutes <= Math.min(remaining, deepMaxMin),
      usedIds,
      usedScopes,
      usedSources,
    );
    if (!take(deep)) break;
  }

  // 2) 若有 <= 预算且 <= 5 分钟的短视频，顺手选 1 条丰富节奏
  if (remaining >= 1 && picked.length < maxItems) {
    const vidCap = Math.min(remaining, 5);
    const vid = pickBestCandidate(
      pool,
      (c) => c.isVideo && c.minutes <= vidCap,
      usedIds,
      usedScopes,
      usedSources,
    );
    take(vid);
  }

  // 3) 用 1 分钟快讯/短帖及剩余可容纳条目跨频道/跨平台贪心填满预算
  while (remaining > 0 && picked.length < maxItems) {
    const quick = pickBestCandidate(
      pool,
      (c) => !c.isVideo && c.role === 'quick' && c.minutes <= remaining,
      usedIds,
      usedScopes,
      usedSources,
    );
    if (take(quick)) continue;
    const anyFit = pickBestCandidate(
      pool,
      (c) => c.minutes <= remaining,
      usedIds,
      usedScopes,
      usedSources,
    );
    if (!take(anyFit)) break;
  }

  // 4) 若全库都是 4–5 分钟长文导致首轮未命中 deepMaxMin，兜底选 1 条 <= budget 的最佳条目
  if (!picked.length) {
    const single = pickBestCandidate(pool, (c) => c.minutes <= budget, usedIds, usedScopes, usedSources);
    take(single);
  }

  return picked;
}

function selectOneDegradedPack(pool, budget) {
  const maxItems = budget === 10 ? 6 : 4;
  const usedIds = new Set();
  const usedScopes = new Set();
  const usedSources = new Set();
  const picked = [];
  while (picked.length < maxItems) {
    const cand = pickBestCandidate(pool, () => true, usedIds, usedScopes, usedSources);
    if (!cand) break;
    usedIds.add(cand.id);
    if (cand.scope) usedScopes.add(cand.scope);
    if (cand.sourceName) usedSources.add(cand.sourceName);
    picked.push(cand);
  }
  return picked;
}

/**
 * 构造「我有 5/10 分钟」组合包（确定性多批轮换，不修改输入，不读/写 localStorage）。
 * 严格排除已读（readIds）与外部排除集合（excludeIds，如当期简报全部条目），绝不拿已读或重样内容填充。
 */
function buildFiveMinPack(entries, opts = {}) {
  const budget = sanitizeBudget(opts.budget);
  const readSet = normalizeIdSet(opts.readIds);
  const excludeSet = normalizeIdSet(opts.excludeIds);
  const rawBatch = Number.isInteger(opts.batch) && opts.batch >= 0 ? opts.batch : 0;
  const nonHeld = (Array.isArray(entries) ? entries : []).filter((e) => !isHeldEntry(e));
  const legacy = isLegacyIndex(nonHeld);
  const valid = nonHeld.filter((e) => !readSet.has(e.id) && !excludeSet.has(e.id));

  if (!valid.length) {
    return {
      budget,
      batchIndex: 0,
      totalBatches: 0,
      degraded: legacy,
      totalMinutes: legacy ? null : 0,
      items: [],
      hasMoreBatches: false,
    };
  }

  if (legacy) {
    const pool = valid
      .map((entry) => toPackCard(entry, estimateEntryCost(entry), readSet))
      .sort(compareCandidates);
    const batches = [];
    let remainingPool = pool.slice();
    while (remainingPool.length && batches.length < 12) {
      const pack = selectOneDegradedPack(remainingPool, budget);
      if (!pack.length) break;
      batches.push(pack);
      const taken = new Set(pack.map((x) => x.id));
      remainingPool = remainingPool.filter((x) => !taken.has(x.id));
    }
    const totalBatches = batches.length;
    const batchIndex = totalBatches ? (rawBatch % totalBatches) : 0;
    const chosen = totalBatches ? batches[batchIndex] : [];
    return {
      budget,
      batchIndex,
      totalBatches,
      degraded: true,
      totalMinutes: null,
      items: chosen,
      hasMoreBatches: totalBatches > 1,
    };
  }

  const eligible = [];
  for (const entry of valid) {
    const cost = estimateEntryCost(entry);
    if (!cost.known || cost.minutes == null || cost.minutes > budget) continue;
    eligible.push(toPackCard(entry, cost, readSet));
  }
  eligible.sort(compareCandidates);

  const batches = [];
  let remainingPool = eligible.slice();
  while (remainingPool.length && batches.length < 12) {
    const pack = selectOneBudgetPack(remainingPool, budget);
    if (!pack.length) break;
    batches.push(pack);
    const taken = new Set(pack.map((x) => x.id));
    remainingPool = remainingPool.filter((x) => !taken.has(x.id));
  }

  const totalBatches = batches.length;
  const batchIndex = totalBatches ? (rawBatch % totalBatches) : 0;
  const chosen = totalBatches ? batches[batchIndex] : [];
  const totalMinutes = chosen.reduce((sum, item) => sum + (item.minutes || 0), 0);
  return {
    budget,
    batchIndex,
    totalBatches,
    degraded: false,
    totalMinutes,
    items: chosen,
    hasMoreBatches: totalBatches > 1,
  };
}

/* ==================== 二、关注单 / 追后续（sg_watch_topics_v1） ==================== */

function normalizeTopicQuery(raw) {
  const collapsed = String(raw ?? '').trim().replace(/\s+/g, ' ');
  if (!collapsed) return '';
  return Array.from(collapsed).slice(0, WATCH_MAX_QUERY_CHARS).join('').trim();
}

function normalizeTopicScope(raw) {
  const s = typeof raw === 'string' ? raw.trim() : '';
  return SCOPE_LABEL_MAP.has(s) ? s : '';
}

function topicKey(q, scope) {
  return `${normalizeTopicScope(scope)}|${normalizeTopicQuery(q).toLowerCase()}`;
}

function sanitizeSeenIds(raw) {
  if (!Array.isArray(raw)) return [];
  const out = [];
  const seen = new Set();
  for (const id of raw) {
    if (typeof id !== 'string') continue;
    const trimmed = id.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    out.push(trimmed);
    if (out.length >= WATCH_MAX_SEEN_IDS) break;
  }
  return out;
}

function sanitizeTopicRecord(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const q = normalizeTopicQuery(raw.q);
  if (!q) return null;
  const scope = normalizeTopicScope(raw.scope);
  const id = topicKey(q, scope);
  const created_at = typeof raw.created_at === 'string' && Number.isFinite(parseEntryMs(raw.created_at))
    ? raw.created_at
    : nowIsoString();
  const seen_at = typeof raw.seen_at === 'string' && Number.isFinite(parseEntryMs(raw.seen_at))
    ? raw.seen_at
    : created_at;
  const seen_ids = sanitizeSeenIds(raw.seen_ids);
  return {
    id,
    q,
    ...(scope ? { scope } : {}),
    created_at,
    seen_at,
    seen_ids,
  };
}

function loadWatchTopics(storage) {
  const store = resolveStorage(storage);
  if (!store) return [];
  try {
    const raw = store.getItem(WATCH_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    const list = Array.isArray(parsed) ? parsed : (parsed && Array.isArray(parsed.items) ? parsed.items : []);
    const out = [];
    const keys = new Set();
    for (const item of list) {
      const clean = sanitizeTopicRecord(item);
      if (!clean || keys.has(clean.id)) continue;
      keys.add(clean.id);
      out.push(clean);
      if (out.length >= WATCH_MAX_TOPICS) break;
    }
    return out;
  } catch {
    return [];
  }
}

function encodeWatchPayloadWithinBudget(items) {
  const clean = [];
  const keys = new Set();
  for (const raw of Array.isArray(items) ? items : []) {
    const rec = sanitizeTopicRecord(raw);
    if (!rec || keys.has(rec.id)) continue;
    keys.add(rec.id);
    clean.push(rec);
    if (clean.length >= WATCH_MAX_TOPICS) break;
  }
  let serialized = JSON.stringify({ v: 1, items: clean });
  let bytes = utf8ByteLength(serialized);
  // 若接近 12KB 上限，优先裁剪每条较旧的 seen_ids 以确保绝不超限
  let cap = WATCH_MAX_SEEN_IDS;
  while (bytes > WATCH_MAX_BYTES && cap > 0) {
    cap = Math.max(0, cap - 2);
    for (const rec of clean) {
      if (rec.seen_ids.length > cap) rec.seen_ids = rec.seen_ids.slice(0, cap);
    }
    serialized = JSON.stringify({ v: 1, items: clean });
    bytes = utf8ByteLength(serialized);
  }
  while (bytes > WATCH_MAX_BYTES && clean.length > 0) {
    clean.pop();
    serialized = JSON.stringify({ v: 1, items: clean });
    bytes = utf8ByteLength(serialized);
  }
  return { items: clean, serialized, bytes };
}

function saveWatchTopics(items, storage) {
  const encoded = encodeWatchPayloadWithinBudget(items);
  const store = resolveStorage(storage);
  if (!store) return { ok: false, items: encoded.items, bytes: encoded.bytes };
  try {
    store.setItem(WATCH_STORAGE_KEY, encoded.serialized);
    return { ok: true, items: encoded.items, bytes: encoded.bytes };
  } catch {
    return { ok: false, items: encoded.items, bytes: encoded.bytes };
  }
}

function entrySearchFields(entry) {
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

function matchWatchEntries(topic, entries) {
  const q = normalizeTopicQuery(topic && topic.q);
  if (!q) return [];
  const needle = q.toLowerCase();
  const wantedScope = normalizeTopicScope(topic && topic.scope);
  const matched = [];
  for (const entry of Array.isArray(entries) ? entries : []) {
    if (isHeldEntry(entry)) continue;
    if (wantedScope && scopeOf(entry) !== wantedScope) continue;
    const hit = entrySearchFields(entry).some((v) => String(v).toLowerCase().includes(needle));
    if (hit) matched.push(entry);
  }
  matched.sort((a, b) => {
    const ma = parseEntryMs(a.published_at);
    const mb = parseEntryMs(b.published_at);
    const fa = Number.isFinite(ma) ? ma : -Infinity;
    const fb = Number.isFinite(mb) ? mb : -Infinity;
    if (fa !== fb) return fb - fa;
    return String(a.id) < String(b.id) ? -1 : String(a.id) > String(b.id) ? 1 : 0;
  });
  return matched;
}

function countWatchNew(topic, entries) {
  const matched = matchWatchEntries(topic, entries);
  const seenMs = parseEntryMs(topic && topic.seen_at);
  const seenSet = new Set(Array.isArray(topic && topic.seen_ids) ? topic.seen_ids : []);
  let newCount = 0;
  let latestMs = -Infinity;
  let latestAt = (topic && topic.seen_at) || '';
  for (const entry of matched) {
    const pubMs = parseEntryMs(entry.published_at);
    if (Number.isFinite(pubMs) && pubMs > latestMs) {
      latestMs = pubMs;
      latestAt = entry.published_at;
    }
    if (entry.id && seenSet.has(entry.id)) continue;
    if (Number.isFinite(seenMs)) {
      if (Number.isFinite(pubMs) && pubMs > seenMs) newCount++;
    } else {
      newCount++;
    }
  }
  const latestIds = matched.slice(0, WATCH_MAX_SEEN_IDS).map((e) => e.id).filter(Boolean);
  return { total: matched.length, newCount, matched, latestAt, latestIds };
}

function hasWatchTopic(q, scope, storageOrItems) {
  const key = topicKey(q, scope);
  if (!normalizeTopicQuery(q)) return false;
  const list = Array.isArray(storageOrItems) ? storageOrItems : loadWatchTopics(storageOrItems);
  return list.some((it) => it && it.id === key);
}

function addWatchTopic(rawQuery, opts = {}) {
  const q = normalizeTopicQuery(rawQuery);
  const scope = normalizeTopicScope(opts.scope);
  const current = loadWatchTopics(opts.storage);
  if (!q) return { ok: false, reason: 'empty', items: current };

  const id = topicKey(q, scope);
  const existing = current.find((it) => it.id === id);
  if (existing) {
    return { ok: true, duplicate: true, item: existing, items: current };
  }
  if (current.length >= WATCH_MAX_TOPICS) {
    return { ok: false, reason: 'limit', max: WATCH_MAX_TOPICS, items: current };
  }

  const nowIso = nowIsoString(opts.now);
  let seenAt = nowIso;
  let seenIds = [];
  if (Array.isArray(opts.entries) && opts.entries.length) {
    const matched = matchWatchEntries({ q, scope }, opts.entries);
    if (matched.length && matched[0].published_at && Number.isFinite(parseEntryMs(matched[0].published_at))) {
      seenAt = matched[0].published_at;
    }
    seenIds = matched.slice(0, WATCH_MAX_SEEN_IDS).map((e) => e.id).filter(Boolean);
  } else if (typeof opts.currentItemId === 'string' && opts.currentItemId.trim()) {
    seenIds = [opts.currentItemId.trim()];
  }

  const created = sanitizeTopicRecord({
    id,
    q,
    scope,
    created_at: nowIso,
    seen_at: seenAt,
    seen_ids: seenIds,
  });
  const next = [created, ...current];
  const saved = saveWatchTopics(next, opts.storage);
  if (!saved.ok) return { ok: false, reason: 'storage', items: current };
  return { ok: true, duplicate: false, item: created, items: saved.items };
}

function removeWatchTopic(id, storage) {
  const current = loadWatchTopics(storage);
  const target = String(id || '');
  const next = current.filter((it) => it.id !== target);
  if (next.length === current.length) return { ok: true, removed: false, items: current };
  const saved = saveWatchTopics(next, storage);
  if (!saved.ok) return { ok: false, removed: false, items: current };
  return { ok: true, removed: true, items: saved.items };
}

function markWatchTopicSeen(id, entries, opts = {}) {
  const current = loadWatchTopics(opts.storage);
  const idx = current.findIndex((it) => it.id === id);
  if (idx < 0) return { ok: false, reason: 'missing', items: current };
  const topic = current[idx];
  const stat = countWatchNew(topic, entries);
  const oldMs = parseEntryMs(topic.seen_at);
  const latestMs = parseEntryMs(stat.latestAt);
  let nextSeenAt = topic.seen_at;
  if (Number.isFinite(latestMs) && (!Number.isFinite(oldMs) || latestMs > oldMs)) {
    nextSeenAt = stat.latestAt;
  } else if (!Number.isFinite(oldMs)) {
    nextSeenAt = nowIsoString(opts.now);
  }
  const mergedSeenIds = [];
  const uniq = new Set();
  for (const mid of [...stat.latestIds, ...(topic.seen_ids || [])]) {
    if (!mid || uniq.has(mid)) continue;
    uniq.add(mid);
    mergedSeenIds.push(mid);
    if (mergedSeenIds.length >= WATCH_MAX_SEEN_IDS) break;
  }
  const updated = sanitizeTopicRecord({
    ...topic,
    seen_at: nextSeenAt,
    seen_ids: mergedSeenIds,
  });
  const next = current.slice();
  next[idx] = updated;
  const saved = saveWatchTopics(next, opts.storage);
  if (!saved.ok) return { ok: false, reason: 'storage', item: topic, items: current };
  return { ok: true, item: updated, items: saved.items };
}

/* ==================== 三、瑞士锐报 v3.0 HTML 渲染器 ==================== */

function desktopSwitchHTML(activeTab, roundLabel) {
  const isFive = activeTab === 'five';
  const rLabel = roundLabel || '本轮导读';
  return `<button type="button" class="qw-sw-tab${isFive ? '' : ' is-active'}" data-qw-tab="round" role="tab" aria-selected="${isFive ? 'false' : 'true'}">${esc(rLabel)}</button>` +
    `<span class="qw-sw-sep" aria-hidden="true">｜</span>` +
    `<button type="button" class="qw-sw-tab${isFive ? ' is-active' : ''}" data-qw-tab="five" role="tab" aria-selected="${isFive ? 'true' : 'false'}">我有 5 分钟</button>`;
}

function packSummaryText(pack) {
  if (!pack || !pack.items.length) return '';
  if (pack.degraded) return `共 ${pack.items.length} 条 · 字数未知`;
  return `约 ${pack.totalMinutes} 分钟 · ${pack.items.length} 条`;
}

function fiveMinControlsHTML(state, opts = {}) {
  const budget = sanitizeBudget(state && state.budget);
  const started = opts.standbyMode ? Boolean(state && state.started) : true;
  const pack = state && state.pack;
  const summary = started && pack ? packSummaryText(pack) : '';
  const disableShuffle = Boolean(state && (state.loading || state.briefPending || !pack || !pack.hasMoreBatches));
  const rightHTML = !started
    ? `<button type="button" class="qw-start-btn" id="btnQwStart" data-qw-start>开始挑选</button>`
    : `${summary ? `<span class="qw-summary" data-qw-summary>${esc(summary)}</span>` : ''}` +
      `<button type="button" class="qw-shuffle-btn" data-qw-shuffle${disableShuffle ? ' disabled' : ''}>换一批</button>`;
  return `<div class="qw-ctrl-bar">` +
    `<div class="qw-budget-grp" role="group" aria-label="阅读预算">` +
      `<button type="button" class="qw-budget-btn${budget === 5 ? ' is-active' : ''}" data-qw-budget="5" aria-pressed="${budget === 5 ? 'true' : 'false'}">5 分钟</button>` +
      `<button type="button" class="qw-budget-btn${budget === 10 ? ' is-active' : ''}" data-qw-budget="10" aria-pressed="${budget === 10 ? 'true' : 'false'}">10 分钟</button>` +
    `</div>` +
    `<div class="qw-ctrl-r">${rightHTML}</div>` +
  `</div>`;
}

function desktopPackHTML(state, opts = {}) {
  const arrow = typeof opts.arrowIcon === 'string' ? opts.arrowIcon : (L && typeof L.icon === 'function' ? L.icon('arrowRight', '', 'dg-arr') : '');
  const standbyMode = Boolean(opts.standbyMode);
  const started = standbyMode ? Boolean(state && state.started) : true;
  const controls = fiveMinControlsHTML(state, { standbyMode });
  if (!started) {
    return `${controls}<p class="qw-standby" data-qw-standby>按当前在架未读挑选，自动避开本期简报与已读条目；点击「开始挑选」才按需加载索引。</p>`;
  }
  if (state && (state.loading || state.briefPending)) {
    return `${controls}<div class="qw-state" data-qw-loading role="status">正在按需加载索引并挑选未读条目…</div>`;
  }
  if (state && state.loadFailed) {
    return `${controls}<div class="qw-state qw-error" data-qw-error role="status">` +
      `<span>索引暂时没加载出来，请稍后重试。</span>` +
      `<button type="button" class="qw-retry-btn" data-qw-retry>重试</button>` +
    `</div>`;
  }
  const pack = state && state.pack;
  if (!pack || !pack.items.length) {
    const emptyMsg = state && state.hasBriefContext
      ? '这期简报之外暂无符合当前预算的未读条目，可切换 10 分钟或直接浏览频道与博主。'
      : '当前预算内暂无符合条件的未读条目，可切换 10 分钟或直接浏览频道与博主。';
    return `${controls}<p class="digest-empty" data-qw-empty>${emptyMsg}</p>`;
  }
  const briefNote = state && state.briefUnavailable
    ? `<div class="qw-degraded" data-qw-brief-note role="note">本期简报暂未连上，以下按当前在架未读挑选，暂无法与本期简报核对去重。</div>`
    : '';
  const degradedBanner = pack.degraded
    ? `<div class="qw-degraded" data-qw-degraded role="note">旧版索引不含字数与时长，以下仅按最新未读挑出，不估算耗时。</div>`
    : '';
  const rows = pack.items.map((item, idx) => {
    const num = String(idx + 1).padStart(2, '0');
    const meta = [item.scopeLabel, item.sourceName, item.costLabel].filter(Boolean).join(' · ');
    return `<button type="button" class="digest-row qw-row${item.isRead ? ' read' : ' unread'}" role="listitem" data-qw-item-id="${esc(item.id)}">` +
      `<span class="round-num" aria-hidden="true">${num}</span>` +
      `<div class="dg-main">` +
        `<div class="dg-meta"><span class="dg-dot" aria-hidden="true"></span><span>${esc(meta)}</span></div>` +
        `<div class="dg-ttl">${esc(item.title)}</div>` +
      `</div>` +
      `${arrow}` +
    `</button>`;
  }).join('');
  return `${controls}${briefNote}${degradedBanner}<div class="digest-list qw-list" data-qw-list role="list" aria-label="我有 5 分钟推荐队列">${rows}</div>`;
}

function mobileBlockHTML(state, opts = {}) {
  const expanded = Boolean(opts.expanded);
  const budget = sanitizeBudget(state && state.budget);
  const pack = state && state.pack;
  const statText = expanded && pack && pack.items.length
    ? packSummaryText(pack)
    : `${budget} 分钟预算`;
  let bodyHTML = '';
  if (expanded) {
    const controls = fiveMinControlsHTML(state);
    if (state && state.loading) {
      bodyHTML = `${controls}<div class="qw-mob-state" data-qw-loading role="status">正在按需加载索引…</div>`;
    } else if (state && state.loadFailed) {
      bodyHTML = `${controls}<div class="qw-mob-state" data-qw-error role="status"><span>索引没连上</span><button type="button" class="qw-retry-btn" data-qw-retry>重试</button></div>`;
    } else if (!pack || !pack.items.length) {
      bodyHTML = `${controls}<div class="qw-mob-state" data-qw-empty>当前预算内暂无可匹配条目</div>`;
    } else {
      const degraded = pack.degraded
        ? `<div class="qw-mob-degraded" data-qw-degraded>旧版索引不含字数，按最新未读列出（不估算耗时）</div>`
        : '';
      const rows = pack.items.map((item, idx) => {
        const num = String(idx + 1).padStart(2, '0');
        const meta = [item.scopeLabel, item.sourceName, item.costLabel].filter(Boolean).join(' · ');
        return `<button type="button" class="sg-five-row${item.isRead ? ' is-read' : ''}" role="listitem" data-qw-item-id="${esc(item.id)}">` +
          `<i class="sg-five-num" aria-hidden="true">${num}</i>` +
          `<span class="sg-five-body">` +
            `<span class="sg-five-meta">${esc(meta)}</span>` +
            `<span class="sg-five-ttl">${esc(item.title)}</span>` +
          `</span>` +
        `</button>`;
      }).join('');
      bodyHTML = `${controls}${degraded}<div class="sg-five-list" data-qw-list role="list">${rows}</div>`;
    }
  }
  return `<section class="sg-five-mobile" id="sgFiveMinBlock" data-qw-mobile aria-label="我有 5 分钟">` +
    `<button type="button" class="sg-five-toggle" data-qw-mobile-toggle aria-expanded="${expanded ? 'true' : 'false'}">` +
      `<strong class="sg-five-k">我有 5 分钟</strong>` +
      `<span class="sg-five-preview">按 ${budget} 分钟挑几条未读</span>` +
      `<span class="sg-five-stat">${esc(statText)}</span>` +
      `<span class="sg-five-act" aria-hidden="true">${expanded ? '收起' : '展开'}</span>` +
    `</button>` +
    `<div class="sg-five-panel" data-qw-mobile-panel${expanded ? '' : ' hidden'}>${bodyHTML}</div>` +
  `</section>`;
}

function watchBadgeHTML(topic, indexState) {
  if (indexState && indexState.loadFailed) {
    return `<span class="watch-badge is-err" data-watch-new>暂未连上</span>`;
  }
  if (!indexState || indexState.loading || !indexState.loaded) {
    return `<span class="watch-badge is-checking" data-watch-new>检查中</span>`;
  }
  const stat = countWatchNew(topic, indexState.entries || []);
  const cls = stat.newCount > 0 ? 'watch-badge is-has-new' : 'watch-badge';
  const label = stat.newCount > 0 ? `新增 ${stat.newCount} 条` : '0 新增';
  return `<span class="${cls}" data-watch-new data-watch-new-count="${stat.newCount}">${label}</span>`;
}

function watchSectionHTML(topics, indexState) {
  const list = Array.isArray(topics) ? topics : [];
  const head = `<div class="watch-head">` +
    `<div class="watch-head-l"><h2 class="sh-off" data-watch-title>关注单</h2><span class="watch-cnt" data-watch-count>（${list.length}/${WATCH_MAX_TOPICS}）</span></div>` +
  `</div>`;
  if (!list.length) {
    return `<section class="watch-sec is-empty" data-watch-section aria-label="关注单">` +
      `${head}` +
      `<p class="watch-empty-note" data-watch-empty>搜到想追的关键词点「+ 追后续」，或点文章底部实体标签加入（最多 ${WATCH_MAX_TOPICS} 个，只存本机）。</p>` +
    `</section>`;
  }
  const closeIcon = L && typeof L.icon === 'function' ? L.icon('close') : '×';
  const rows = list.map((topic) => {
    const scLabel = topic.scope ? scopeLabel(topic.scope) : '';
    return `<div class="watch-row" data-watch-row="${esc(topic.id)}">` +
      `<button type="button" class="watch-open" data-watch-open="${esc(topic.id)}">` +
        `<span class="watch-q">${esc(topic.q)}</span>` +
        `${scLabel ? `<span class="watch-scope">${esc(scLabel)}</span>` : ''}` +
        `${watchBadgeHTML(topic, indexState)}` +
      `</button>` +
      `<button type="button" class="watch-del" data-watch-del="${esc(topic.id)}" aria-label="从关注单删除：${esc(topic.q)}">${closeIcon}</button>` +
    `</div>`;
  }).join('');
  return `<section class="watch-sec" data-watch-section aria-label="关注单">` +
    `${head}` +
    `<div class="watch-list" data-watch-list role="list">${rows}</div>` +
  `</section>`;
}

function watchCrossMentionsBarHTML(tokens, watchedKeys) {
  const cleanTokens = Array.isArray(tokens)
    ? tokens.map((t) => normalizeTopicQuery(t)).filter(Boolean).slice(0, 4)
    : [];
  if (!cleanTokens.length) return '';
  const set = watchedKeys instanceof Set ? watchedKeys : new Set();
  const btns = cleanTokens.map((tok) => {
    const watched = set.has(topicKey(tok, ''));
    return `<button type="button" class="cm-tok cm-tok-btn${watched ? ' is-watched' : ''}" data-watch-token="${esc(tok)}" aria-pressed="${watched ? 'true' : 'false'}">${watched ? `已追 · ${esc(tok)}` : `+ 追 ${esc(tok)}`}</button>`;
  }).join('');
  return `<div class="cm-watch-bar" data-cm-watch-bar role="group" aria-label="顺手加入关注单">` +
    `<span class="cm-watch-lbl">追后续</span>` +
    `<span class="cm-toks">${btns}</span>` +
  `</div>`;
}

const api = {
  WATCH_STORAGE_KEY,
  FIVE_MIN_PREFS_KEY,
  WATCH_MAX_TOPICS,
  WATCH_MAX_QUERY_CHARS,
  WATCH_MAX_SEEN_IDS,
  WATCH_MAX_BYTES,
  VALID_BUDGETS,
  DEFAULT_BUDGET,
  CHARS_PER_MIN,
  sanitizeBudget,
  loadFiveMinPrefs,
  saveFiveMinPrefs,
  estimateEntryCost,
  isLegacyIndex,
  buildFiveMinPack,
  normalizeTopicQuery,
  normalizeTopicScope,
  topicKey,
  loadWatchTopics,
  saveWatchTopics,
  matchWatchEntries,
  countWatchNew,
  hasWatchTopic,
  addWatchTopic,
  removeWatchTopic,
  markWatchTopicSeen,
  desktopSwitchHTML,
  desktopPackHTML,
  mobileBlockHTML,
  watchBadgeHTML,
  watchSectionHTML,
  watchCrossMentionsBarHTML,
};

if (typeof window !== 'undefined') window.RebangQuickWatch = api;
if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();

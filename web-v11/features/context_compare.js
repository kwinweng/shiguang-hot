'use strict';
(function () {
/**
 * Wave-2A（item:1004）：详情页零 AI 找前情（三区回溯）与双源手动对照看
 * - 严守冷启动 search-index.json 与历史简报请求数严格 === 0（仅用户主动点击后按需懒加载并复用内存缓存）。
 * - 严禁污染 localStorage.sg_read_ids_v1 与 rebang_recent_v1；「+ 追后续」直接复用 quick_watch.js 存储与 30 条上限。
 * - 零 lookbehind 正则（Safari < 16.4 兼容）、零内联 script/on*、全文本转义与 http(s) 白名单校验。
 * - 挂载至 window.RebangContextCompare，同时支持 module.exports 供 Node 单测。
 */
const L = typeof module !== 'undefined' && module.exports ? require('../lib.js') : window.RebangLib;

function getCM() {
  if (typeof module !== 'undefined' && module.exports) {
    try { return require('./cross_mentions.js'); } catch { return null; }
  }
  return typeof window !== 'undefined' ? (window.RebangCrossMentions || null) : null;
}

function getQW() {
  if (typeof module !== 'undefined' && module.exports) {
    try { return require('./quick_watch.js'); } catch { return null; }
  }
  return typeof window !== 'undefined' ? (window.RebangQuickWatch || null) : null;
}

const MAX_CURRENT_RESULTS = 8;
const MAX_BRIEF_EDITIONS = 7;
const MAX_BRIEF_RESULTS = 10;
const MAX_HISTORY_RESULTS = 8;
const MAX_QUERY_CHARS = 40;
const COMPARE_DESKTOP_MIN_WIDTH = 900;
const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const TZ = 'Asia/Shanghai';

const EN_STOPWORDS = new Set([
  'the', 'and', 'for', 'with', 'from', 'that', 'this', 'new', 'how', 'why', 'what',
  'when', 'where', 'who', 'into', 'over', 'after', 'before', 'about', 'more', 'most',
  'will', 'have', 'has', 'had', 'are', 'was', 'were', 'been', 'being', 'not', 'but',
  'you', 'your', 'our', 'their', 'its', 'can', 'could', 'would', 'should', 'all', 'any',
  'one', 'two', 'three', 'via', 'top', 'best', 'first', 'last', 'next', 'now', 'today',
  'update', 'updates', 'updated', 'release', 'released', 'news', 'post', 'video', 'blog',
  'report', 'reports', 'review', 'guide', 'daily', 'weekly', 'live', 'watch', 'read',
  'http', 'https', 'www', 'com', 'org', 'net', 'html', 'amp', 'says', 'said', 'just',
  'here', 'there', 'than', 'then', 'out', 'off', 'too', 'very', 'much', 'many', 'using',
]);

const CN_STOPWORDS = new Set([
  '深度报道', '时事报道', '科技频道', '财经快讯', '数码快讯', '工具与项目', '重磅消息',
  '独家报道', '最新消息', '突发消息', '今日要闻', '深度解读', '详细评测', '全面评测',
  '深度分析', '行业观察', '市场观察', '季度观察', '年度报告', '最新进展', '生态动态',
  '快速了解', '一文读懂', '值得关注', '引发关注', '正式发布', '全面上线', '最新更新',
  '快讯', '独家', '重磅', '突发', '最新', '今日', '昨日', '日前', '近日', '刚刚', '正式',
  '全面', '深度', '专题', '观察', '解读', '评测', '实测', '速览', '报告', '分析', '动态',
  '进展', '消息', '报道', '回应', '表示', '宣布', '发布', '推出', '曝光', '升级', '更新',
  '上线', '开源', '影响', '变化', '趋势', '未来', '问题', '方案', '原因', '结果', '情况',
  '我们', '他们', '自己', '目前', '已经', '正在', '可以', '可能', '需要', '进行', '通过',
  '使用', '支持', '提供', '带来', '成为', '开始', '继续', '进一步', '如何', '为何', '什么',
  '为什么', '关于', '以及', '但是', '不过', '如果', '因为', '所以', '公司', '官方', '用户',
  '平台', '产品', '功能', '系统', '技术', '行业', '市场', '全球', '中国', '美国', '世界',
  '视频', '教程', '指南', '合集', '推荐', '分享', '总结', '讨论', '思考', '观点', '评论',
  '文章', '帖子', '内容', '全文', '预览', '原文', '补充', '说明', '细节', '部分', '全部',
]);

const CN_PREFIX_RE = /^(?:【[^】]{1,16}】|\[[^\]]{1,16}\]|(?:时事|财经|科技|科技与\s*AI|数码|工具与项目|快讯|独家|重磅|突发|深度|观察|解读|专栏|热评|视频|播客|转载|转|编译|早报|晚报|周报|日报)[^：:]{0,8}[：:])\s*/;
const CN_ACTION_TAIL_RE = /(?:正式发布|全面升级|重大更新|最新发布|最新进展|深度解读|全面评测|基准评测|季度观察|生态动态|架构变化|发布|推出|宣布|回应|表示|曝光|上线|更新|升级|进展|动态|观察|解读|评测|实测|速览|报告|分析|影响|重映|量产|获批|登场|亮相|来袭|揭晓|汇总|盘点|解读)+$/;
const CN_ACTION_HEAD_RE = /^(?:关于|实测|速览|解读|深度|详解|解析|聊聊|看看|如何看|为什么|为何|探讨|评测|体验|盘点|汇总|关注|聚焦|直击|曝光|传闻|消息称|据悉|曝|称)+/;
const CN_ORDINAL_PREFIX_RE = /^(?:第\s*\d+\s*[篇期条步章节集款代]|(?:\d+\s*分钟)(?:速览|读懂|看懂|了解)?)/;

const SCOPE_LABELS = new Map([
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
].map((x) => [x.value, x.label]));

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function safeHttpUrl(url) {
  if (typeof url !== 'string') return '';
  const trimmed = url.trim();
  if (!trimmed) return '';
  if (!/^https?:\/\/[^\s<>"']+$/i.test(trimmed)) return '';
  if (L && typeof L.safeHttpUrl === 'function') {
    const checked = L.safeHttpUrl(trimmed);
    return typeof checked === 'string' && /^https?:\/\//i.test(checked) ? checked : '';
  }
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return '';
    return parsed.href;
  } catch {
    return '';
  }
}

function normalizeQuery(raw) {
  const collapsed = String(raw ?? '').trim().replace(/\s+/g, ' ');
  if (!collapsed) return '';
  return Array.from(collapsed).slice(0, MAX_QUERY_CHARS).join('').trim();
}

function queryTokens(query) {
  const q = normalizeQuery(query);
  if (!q) return [];
  const out = [];
  const seen = new Set();
  for (const part of q.toLowerCase().split(' ')) {
    if (!part || seen.has(part)) continue;
    seen.add(part);
    out.push(part);
    if (out.length >= 4) break;
  }
  return out;
}

function textMatchesQuery(text, tokens) {
  if (!Array.isArray(tokens) || !tokens.length) return false;
  const hay = String(text || '').toLowerCase();
  if (!hay) return false;
  return tokens.every((tok) => hay.includes(tok));
}

/** 安全高亮：严格先定位原文区间、合并重叠区间，再分段 esc() 并包裹 <mark>，绝不拼接未转义原文。 */
function highlightText(text, query) {
  const raw = String(text ?? '');
  const tokens = queryTokens(query);
  if (!raw || !tokens.length) return esc(raw);
  const lower = raw.toLowerCase();
  const spans = [];
  for (const tok of tokens) {
    let at = 0;
    for (let idx = lower.indexOf(tok, at); idx >= 0; idx = lower.indexOf(tok, at)) {
      spans.push([idx, idx + tok.length]);
      at = idx + tok.length;
    }
  }
  if (!spans.length) return esc(raw);
  spans.sort((a, b) => (a[0] - b[0]) || (b[1] - a[1]));
  const merged = [];
  for (const span of spans) {
    const last = merged[merged.length - 1];
    if (!last || span[0] > last[1]) merged.push([span[0], span[1]]);
    else if (span[1] > last[1]) last[1] = span[1];
  }
  let out = '';
  let pos = 0;
  for (const [start, end] of merged) {
    if (start > pos) out += esc(raw.slice(pos, start));
    out += `<mark class="cc-hl">${esc(raw.slice(start, end))}</mark>`;
    pos = end;
  }
  if (pos < raw.length) out += esc(raw.slice(pos));
  return out;
}

function parseUtcMs(value) {
  if (L && typeof L.parseUtcMs === 'function') return L.parseUtcMs(value);
  if (typeof value === 'number') return Number.isFinite(value) ? value : NaN;
  if (typeof value !== 'string' || !value.trim()) return NaN;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? ms : NaN;
}

function webSnapshot(entry) {
  if (!L || typeof L.isWebNews !== 'function' || !L.isWebNews(entry) || entry.translation || !entry.translated) {
    return entry;
  }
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
  if (entry.kind === 'news' && entry.channel) return `news:${entry.channel}`;
  const plat = (entry.blogger && entry.blogger.platform) || entry.platform || '';
  if (entry.kind === 'post' && plat) return `post:${plat}`;
  return '';
}

function scopeLabel(scope) {
  return SCOPE_LABELS.get(scope) || '';
}

function displayTitleOf(entry) {
  if (!entry || typeof entry !== 'object') return '';
  if (L && typeof L.isWebNews === 'function' && L.isWebNews(entry)) {
    const card = L.display(webSnapshot(entry));
    if (card && card.held) return '';
    if (card && card.title) return card.title;
  }
  if (L && typeof L.display === 'function' && (entry.kind === 'news' || entry.kind === 'post')) {
    const d = L.display(webSnapshot(entry));
    if (d && d.held) return '';
    if (d && d.title) return d.title;
  }
  return String(
    entry.display_title
    || (entry.translated && entry.translation && entry.translation.title)
    || entry.translation_title
    || entry.title
    || entry.summary
    || ''
  ).trim();
}

function displaySummaryOf(entry) {
  if (!entry || typeof entry !== 'object') return '';
  if (L && typeof L.isWebNews === 'function' && L.isWebNews(entry)) {
    const card = L.display(webSnapshot(entry));
    if (card && card.held) return '';
    if (card && card.summary) return card.summary;
  }
  if (L && typeof L.display === 'function' && (entry.kind === 'news' || entry.kind === 'post')) {
    const d = L.display(webSnapshot(entry));
    if (d && d.held) return '';
    if (d && d.summary) return d.summary;
  }
  return String(
    entry.display_summary
    || (entry.translated && entry.translation && entry.translation.summary)
    || entry.translation_summary
    || entry.summary
    || ''
  ).trim();
}

function sourceNameOf(entry) {
  if (!entry || typeof entry !== 'object') return '';
  if (typeof entry.source_name === 'string' && entry.source_name.trim()) return entry.source_name.trim();
  if (entry.blogger && typeof entry.blogger.display_name === 'string' && entry.blogger.display_name.trim()) {
    return entry.blogger.display_name.trim();
  }
  if (entry.blogger && typeof entry.blogger.handle === 'string' && entry.blogger.handle.trim()) {
    return entry.blogger.handle.trim();
  }
  return '';
}

function entrySearchFields(entry) {
  return [
    displayTitleOf(entry),
    displaySummaryOf(entry),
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
    entry.blogger && entry.blogger.display_name,
  ].filter((v) => v != null && v !== '');
}

/* ==================== 一、零 AI 高区分度关键词提取（1–2 个） ==================== */

function cleanChineseSegment(raw) {
  let s = String(raw || '').trim();
  if (!s) return '';
  s = s.replace(CN_ORDINAL_PREFIX_RE, '').trim();
  s = s.replace(CN_ACTION_HEAD_RE, '').trim();
  s = s.replace(CN_ACTION_TAIL_RE, '').trim();
  s = s.replace(/^[的地得了与和及在对为从被将把或等中上下前后新]+/, '').trim();
  s = s.replace(/[的地得了与和及在对为从被将把或等中]+$/, '').trim();
  return s;
}

function isPureDigits(str) {
  return /^\d+(?:[.,:/-]\d+)*$/.test(str);
}

function extractFallbackLiteralTokens(text) {
  const out = [];
  const seen = new Set();
  const prose = String(text || '').replace(/https?:\/\/\S+/gi, ' ');
  const patterns = [
    /\b([A-Za-z][A-Za-z0-9_-]{1,30}\/[A-Za-z0-9][A-Za-z0-9._-]{1,48})\b/g,
    /\b([A-Za-z][A-Za-z0-9]{0,15}-(?:[A-Za-z]{0,4}\d+[A-Za-z0-9.]*|\d+[A-Za-z0-9.]*)(?:-[A-Za-z0-9.]+)?)\b/g,
    /\b([A-Z][A-Za-z0-9]{0,12}\d+(?:\.\d+)*)\b/g,
  ];
  for (const re of patterns) {
    let m;
    while ((m = re.exec(prose)) !== null) {
      const tok = m[1].trim();
      const key = tok.toLowerCase();
      if (!tok || seen.has(key) || EN_STOPWORDS.has(key)) continue;
      seen.add(key);
      out.push({ token: tok, kind: tok.includes('/') ? 'repo_slug' : 'model_version' });
    }
  }
  return out;
}

function collectKeywordCandidates(text, opts = {}) {
  const candidates = [];
  const raw = String(text || '').trim();
  if (!raw) return candidates;
  const baseBoost = Number(opts.baseBoost) || 0;
  const cleanedText = raw.replace(CN_PREFIX_RE, '').trim() || raw;

  function push(token, score) {
    const norm = normalizeQuery(token);
    if (!norm) return;
    const low = norm.toLowerCase();
    if (isPureDigits(norm)) return;
    if (EN_STOPWORDS.has(low) || CN_STOPWORDS.has(norm)) return;
    const chars = Array.from(norm);
    if (chars.length < 2) return;
    if (/^[a-z]+$/i.test(norm) && chars.length < 3) return;
    candidates.push({ token: norm, key: low, score: score + baseBoost });
  }

  // 1) 字面高置信实体（模型代号、版本号、owner/repo）
  const CM = opts.cm !== undefined ? opts.cm : getCM();
  const literal = CM && typeof CM.extractLiteralTokens === 'function'
    ? CM.extractLiteralTokens(raw)
    : extractFallbackLiteralTokens(raw);
  for (const item of literal) {
    const tok = item && item.token ? item.token : '';
    if (!tok) continue;
    const inMain = cleanedText.toLowerCase().includes(tok.toLowerCase());
    push(tok, inMain ? 105 : 88);
  }

  // 2) 书名号/引号内实体（「...」「『...』」「《...》」「“...”」）
  const quoteRe = /[「『《“]([^」』》”]{2,18})[」』》”]/g;
  let m;
  while ((m = quoteRe.exec(cleanedText)) !== null) {
    const inner = cleanChineseSegment(m[1]) || m[1].trim();
    if (inner && Array.from(inner).length >= 2 && Array.from(inner).length <= 16) {
      push(inner, 90);
    }
  }

  // 3) 英文/字母数字专名（如 OpenAI、DeepSeek、M5、Qwen3、Anthropic、CUDA）
  const prose = cleanedText.replace(/https?:\/\/\S+/gi, ' ');
  const latinRe = /[A-Za-z][A-Za-z0-9._+-]{1,28}/g;
  while ((m = latinRe.exec(prose)) !== null) {
    const tok = m[0].replace(/^[._+-]+|[._+-]+$/g, '');
    if (!tok || tok.length < 2) continue;
    const hasDigit = /\d/.test(tok);
    const hasUpper = /[A-Z]/.test(tok);
    if (tok.length === 2 && !hasDigit) continue;
    const score = hasDigit ? 86 : (hasUpper ? 76 : 64);
    push(tok, score);
  }

  // 4) 中文核心短语（先按标点与空白切片，再按连接虚词细分）
  const strippedLatin = prose.replace(/[A-Za-z][A-Za-z0-9._+/-]*/g, ' ');
  const chunks = strippedLatin.split(/[，。、：；！？（）()【】\[\]「」『』《》“”"'—–\-|/·…\s]+/);
  for (const rawChunk of chunks) {
    const chunk = rawChunk.trim();
    if (!chunk) continue;
    const parts = chunk.split(/(?:以及|关于|成为|已经|正在|可以|如何|为何|什么|为什么|[与和及在对为从被将把或的了中])/);
    for (const part of parts) {
      const seg = cleanChineseSegment(part);
      if (!seg) continue;
      if (!/[\u4e00-\u9fff]/.test(seg)) continue;
      const len = Array.from(seg).length;
      if (len < 2) continue;
      if (len <= 8) {
        const score = len >= 3 && len <= 6 ? 68 : (len === 2 ? 56 : 52);
        push(seg, score);
      } else {
        // 过长无标点短句截取前 6 字作为兜底主题词
        const head = Array.from(seg).slice(0, 6).join('');
        push(head, 44);
      }
    }
  }

  return candidates;
}

/** 从当前文章/帖子自动提取 1–2 个高区分度关键词（零 AI、确定性）。 */
function extractKeywords(item, opts = {}) {
  if (!item || typeof item !== 'object') {
    return { keywords: [], primary: '', query: '' };
  }
  const title = displayTitleOf(item);
  const summary = displaySummaryOf(item);
  const sourceName = sourceNameOf(item);

  const pool = [
    ...collectKeywordCandidates(title, { baseBoost: 20, cm: opts.cm }),
  ];
  if (pool.length < 2 && summary && summary !== title) {
    pool.push(...collectKeywordCandidates(summary.slice(0, 220), { baseBoost: 0, cm: opts.cm }));
  }

  // 同词取最高分
  const bestByKey = new Map();
  for (const cand of pool) {
    const prev = bestByKey.get(cand.key);
    if (!prev || cand.score > prev.score) {
      bestByKey.set(cand.key, cand);
    }
  }

  const ranked = [...bestByKey.values()].sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    const la = Array.from(a.token).length;
    const lb = Array.from(b.token).length;
    if (lb !== la) return lb - la;
    return a.key < b.key ? -1 : a.key > b.key ? 1 : 0;
  });

  const picked = [];
  for (const cand of ranked) {
    if (picked.length >= 2) break;
    const dupOrSub = picked.some((ex) => ex.key === cand.key || ex.key.includes(cand.key) || cand.key.includes(ex.key));
    if (dupOrSub) continue;
    picked.push(cand);
  }

  if (!picked.length && sourceName) {
    const cleanSrc = normalizeQuery(sourceName);
    if (cleanSrc && !CN_STOPWORDS.has(cleanSrc)) {
      picked.push({ token: cleanSrc, key: cleanSrc.toLowerCase(), score: 10 });
    }
  }

  const keywords = picked.map((x) => x.token);
  return {
    keywords,
    primary: keywords[0] || '',
    query: keywords[0] || '',
  };
}

/* ==================== 二、三区纯匹配检索（零编造、严格排己去重） ==================== */

/** (a) 「本期相关」：匹配 search-index.json，排除自身、按 published_at 倒序最多 8 条 */
function matchCurrentIssue(entries, query, opts = {}) {
  const tokens = queryTokens(query);
  if (!tokens.length || !Array.isArray(entries)) return [];
  const currentId = typeof opts.currentId === 'string' ? opts.currentId.trim() : '';
  const limit = Number.isInteger(opts.limit) && opts.limit > 0 ? opts.limit : MAX_CURRENT_RESULTS;

  const seen = new Set();
  const matched = [];
  for (const entry of entries) {
    if (!entry || typeof entry !== 'object' || !entry.id) continue;
    if (currentId && entry.id === currentId) continue;
    if (seen.has(entry.id)) continue;
    if (isHeldEntry(entry)) continue;
    const haystack = entrySearchFields(entry).join('\n');
    if (!textMatchesQuery(haystack, tokens)) continue;
    seen.add(entry.id);
    const sc = scopeOf(entry);
    const pubMs = parseUtcMs(entry.published_at);
    matched.push({
      id: entry.id,
      title: displayTitleOf(entry) || sourceNameOf(entry) || entry.id,
      summary: displaySummaryOf(entry),
      sourceName: sourceNameOf(entry),
      scope: sc,
      scopeLabel: scopeLabel(sc),
      publishedAt: typeof entry.published_at === 'string' ? entry.published_at : '',
      _pubMs: Number.isFinite(pubMs) ? pubMs : -Infinity,
      url: safeHttpUrl(entry.url),
      entry,
    });
  }

  matched.sort((a, b) => {
    if (a._pubMs !== b._pubMs) return b._pubMs - a._pubMs;
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  });

  return matched.slice(0, limit).map(({ _pubMs, ...rest }) => rest);
}

/** 从 data/brief/index.json 提取最近 7 期有数据的简报日期（倒序） */
function selectRecentBriefDates(briefIndex, maxCount = MAX_BRIEF_EDITIONS) {
  if (!briefIndex || typeof briefIndex !== 'object') return [];
  if (briefIndex.schema !== 'rebang.brief-index/1' || !Array.isArray(briefIndex.dates)) return [];
  const cap = Number.isInteger(maxCount) && maxCount > 0 ? maxCount : MAX_BRIEF_EDITIONS;
  const seen = new Set();
  const dates = [];
  for (const row of briefIndex.dates) {
    if (!row || typeof row !== 'object' || !row.has_data) continue;
    const d = typeof row.date === 'string' ? row.date.trim() : '';
    if (!DATE_RE.test(d) || seen.has(d)) continue;
    seen.add(d);
    dates.push(d);
  }
  dates.sort((a, b) => (a < b ? 1 : a > b ? -1 : 0));
  return dates.slice(0, cap);
}

function isValidBriefDoc(doc) {
  return Boolean(
    doc && typeof doc === 'object'
    && doc.schema === 'rebang.brief/1'
    && typeof doc.date === 'string' && DATE_RE.test(doc.date)
    && typeof doc.overview === 'string'
    && Array.isArray(doc.groups)
    && Array.isArray(doc.channels)
  );
}

/** (b) 「近期简报提及」：检索最近 7 期简报命中条目/总览，标注期号日期 */
function matchRecentBriefs(briefDocs, query, opts = {}) {
  const tokens = queryTokens(query);
  if (!tokens.length || !Array.isArray(briefDocs)) return [];
  const limit = Number.isInteger(opts.limit) && opts.limit > 0 ? opts.limit : MAX_BRIEF_RESULTS;

  const docs = briefDocs
    .filter(isValidBriefDoc)
    .slice()
    .sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0))
    .slice(0, MAX_BRIEF_EDITIONS);

  const hits = [];
  const seen = new Set();

  for (const doc of docs) {
    const date = doc.date;
    let dayItemHits = 0;

    for (const group of doc.groups) {
      if (!group || !Array.isArray(group.items)) continue;
      const gName = typeof group.name === 'string' ? group.name.trim() : '订阅博主';
      for (const it of group.items) {
        if (!it || typeof it !== 'object') continue;
        const key = `${date}|item|${it.item_id || it.title_zh || ''}`;
        if (seen.has(key)) continue;
        const hay = [it.title_zh, it.summary_zh, it.author, gName].filter(Boolean).join('\n');
        if (!textMatchesQuery(hay, tokens)) continue;
        seen.add(key);
        dayItemHits++;
        hits.push({
          date,
          kind: 'group',
          section: gName,
          itemId: typeof it.item_id === 'string' ? it.item_id : '',
          title: String(it.title_zh || it.summary_zh || '').trim(),
          snippet: String(it.summary_zh || '').trim(),
          sourceName: String(it.author || '').trim(),
          publishedAt: typeof it.published_at === 'string' ? it.published_at : '',
          url: safeHttpUrl(it.url),
        });
        if (hits.length >= limit) return hits;
      }
    }

    for (const ch of doc.channels) {
      if (!ch || typeof ch !== 'object') continue;
      const key = `${date}|ch|${ch.item_id || ch.title_zh || ''}`;
      if (seen.has(key)) continue;
      const chName = typeof ch.channel === 'string' ? ch.channel.trim() : '频道要闻';
      const hay = [ch.title_zh, ch.summary_zh, ch.source_name, ch.author, chName].filter(Boolean).join('\n');
      if (!textMatchesQuery(hay, tokens)) continue;
      seen.add(key);
      dayItemHits++;
      hits.push({
        date,
        kind: 'channel',
        section: chName || '频道要闻',
        itemId: typeof ch.item_id === 'string' ? ch.item_id : '',
        title: String(ch.title_zh || ch.summary_zh || '').trim(),
        snippet: String(ch.summary_zh || '').trim(),
        sourceName: String(ch.source_name || ch.author || '').trim(),
        publishedAt: typeof ch.published_at === 'string' ? ch.published_at : '',
        url: safeHttpUrl(ch.url),
      });
      if (hits.length >= limit) return hits;
    }

    // 若当日简报总览命中关键词且当日尚未收进总览，补充总览摘录
    if (dayItemHits === 0 && doc.overview && textMatchesQuery(doc.overview, tokens)) {
      const key = `${date}|overview`;
      if (!seen.has(key)) {
        seen.add(key);
        hits.push({
          date,
          kind: 'overview',
          section: '每日简报总览',
          itemId: '',
          title: `${date} 简报总览`,
          snippet: doc.overview.trim(),
          sourceName: '每日简报',
          publishedAt: typeof doc.generated_at === 'string' ? doc.generated_at : '',
          url: '',
        });
        if (hits.length >= limit) return hits;
      }
    }
  }

  return hits;
}

/** (c) 「本机曾看过」：只读匹配本机 rebang_recent_v1，绝不伪造、绝不污染 sg_read_ids_v1 */
function matchLocalHistory(recentList, query, opts = {}) {
  const tokens = queryTokens(query);
  if (!tokens.length || !Array.isArray(recentList)) return [];
  const currentId = typeof opts.currentId === 'string' ? opts.currentId.trim() : '';
  const limit = Number.isInteger(opts.limit) && opts.limit > 0 ? opts.limit : MAX_HISTORY_RESULTS;

  const seen = new Set();
  const matched = [];
  for (const row of recentList) {
    if (!row || typeof row !== 'object' || typeof row.id !== 'string' || !row.id) continue;
    if (currentId && row.id === currentId) continue;
    if (seen.has(row.id)) continue;
    const hay = [row.title, row.source_name].filter(Boolean).join('\n');
    if (!textMatchesQuery(hay, tokens)) continue;
    seen.add(row.id);
    const viewedAt = typeof row.viewed_at === 'number' && Number.isFinite(row.viewed_at) ? row.viewed_at : 0;
    matched.push({
      id: row.id,
      kind: row.kind === 'post' ? 'post' : 'news',
      title: String(row.title || row.source_name || row.id).trim(),
      sourceName: String(row.source_name || '').trim(),
      publishedAt: typeof row.published_at === 'string' ? row.published_at : '',
      viewedAt,
      url: safeHttpUrl(row.url),
      previewOnly: row.preview_only === true,
    });
  }

  matched.sort((a, b) => (b.viewedAt - a.viewedAt) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  return matched.slice(0, limit);
}

/* ==================== 三、时间格式化与安全 DOM 渲染（Swiss Signal Grid v3.0） ==================== */

function formatViewedTime(viewedAtMs) {
  if (typeof viewedAtMs !== 'number' || !Number.isFinite(viewedAtMs) || viewedAtMs <= 0) return '曾看过';
  const d = new Date(viewedAtMs);
  if (isNaN(d.getTime())) return '曾看过';
  try {
    const parts = {};
    for (const p of new Intl.DateTimeFormat('en-US', {
      timeZone: TZ,
      year: 'numeric',
      month: 'numeric',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    }).formatToParts(d)) {
      parts[p.type] = p.value;
    }
    return `${Number(parts.month)}月${Number(parts.day)}日 ${parts.hour}:${parts.minute}`;
  } catch {
    return d.toISOString().slice(0, 16).replace('T', ' ');
  }
}

function formatWhen(isoStr, now) {
  if (!isoStr) return '';
  if (L && typeof L.fmtWhen === 'function') return L.fmtWhen(isoStr, now);
  return String(isoStr).slice(0, 16).replace('T', ' ');
}

function renderZoneShell(zoneKey, title, countLabel, bodyHTML, opts = {}) {
  const expanded = Boolean(opts.expanded);
  const empty = Boolean(opts.empty);
  const loading = Boolean(opts.loading);
  return `<section class="cc-zone${empty ? ' is-empty' : ''}${loading ? ' is-loading' : ''}" data-cc-zone="${esc(zoneKey)}">` +
    `<button type="button" class="cc-zone-hd" data-cc-zone-toggle="${esc(zoneKey)}" aria-expanded="${expanded ? 'true' : 'false'}">` +
      `<span class="cc-zone-hd-l">` +
        `<strong class="cc-zone-title">${esc(title)}</strong>` +
        `<span class="cc-zone-cnt">${esc(countLabel)}</span>` +
      `</span>` +
      `<span class="cc-zone-chev" aria-hidden="true">${expanded ? '收起' : '展开'}</span>` +
    `</button>` +
    `<div class="cc-zone-body" data-cc-zone-body="${esc(zoneKey)}"${expanded ? '' : ' hidden'}>${bodyHTML}</div>` +
  `</section>`;
}

function renderContextPanelHTML(state, opts = {}) {
  const st = state && typeof state === 'object' ? state : {};
  const query = normalizeQuery(st.query);
  const keywords = Array.isArray(st.keywords) ? st.keywords.map(normalizeQuery).filter(Boolean).slice(0, 2) : [];
  const watched = Boolean(st.watched);
  const watchDisabled = !query;
  const now = opts.now;
  const collapsedMap = st.zoneOpen && typeof st.zoneOpen === 'object' ? st.zoneOpen : {};

  // 1) 「本期相关」
  const curHits = Array.isArray(st.currentHits) ? st.currentHits : [];
  let curCountLabel = '0 命中';
  let curBody = '<p class="cc-empty-note">本期索引中暂无同主题其他条目。</p>';
  let curEmpty = curHits.length === 0;
  if (st.currentLoading) {
    curCountLabel = '检索中…';
    curBody = '<p class="cc-status-note" role="status">正在按需加载本期索引…</p>';
    curEmpty = false;
  } else if (st.currentFailed) {
    curCountLabel = '暂未连上';
    curBody = '<div class="cc-status-note" role="status"><span>本期索引暂未加载出来。</span><button type="button" class="cc-retry-btn" data-cc-retry="current">重试</button></div>';
    curEmpty = true;
  } else if (curHits.length) {
    curCountLabel = `${curHits.length} 条`;
    const rows = curHits.map((hit) => {
      const meta = [hit.scopeLabel, hit.sourceName, formatWhen(hit.publishedAt, now)].filter(Boolean).join(' · ');
      return `<div class="cc-row cc-cur-row" role="listitem" data-cc-current-row="${esc(hit.id)}">` +
        `<button type="button" class="cc-row-main" data-cc-open-id="${esc(hit.id)}">` +
          `${meta ? `<span class="cc-row-meta">${esc(meta)}</span>` : ''}` +
          `<span class="cc-row-ttl">${highlightText(hit.title, query)}</span>` +
        `</button>` +
        `<button type="button" class="cc-cmp-btn" data-cc-compare-id="${esc(hit.id)}" aria-label="与「${esc(hit.title)}」对照看">对照看</button>` +
      `</div>`;
    }).join('');
    curBody = `<div class="cc-list" role="list" aria-label="本期相关列表">${rows}</div>`;
  }
  const curExpanded = collapsedMap.current !== undefined ? Boolean(collapsedMap.current) : (st.currentLoading || curHits.length > 0);

  // 2) 「近期简报提及」
  const briefHits = Array.isArray(st.briefHits) ? st.briefHits : [];
  let briefCountLabel = '0 命中';
  let briefBody = '<p class="cc-empty-note">最近 7 期简报未提及该关键词。</p>';
  let briefEmpty = briefHits.length === 0;
  if (st.briefLoading) {
    briefCountLabel = '检索中…';
    briefBody = '<p class="cc-status-note" role="status">正在按需检索近 7 期简报…</p>';
    briefEmpty = false;
  } else if (st.briefUnavailable) {
    briefCountLabel = '暂不可用';
    briefBody = '<p class="cc-empty-note">当前未获取到公开历史简报，已静默跳过。</p>';
    briefEmpty = true;
  } else if (briefHits.length) {
    briefCountLabel = `${briefHits.length} 条`;
    const rows = briefHits.map((hit) => {
      const metaParts = [hit.section, hit.sourceName].filter(Boolean).join(' · ');
      return `<button type="button" class="cc-row cc-brief-row" role="listitem" data-cc-brief-date="${esc(hit.date)}"${hit.itemId ? ` data-cc-brief-item="${esc(hit.itemId)}"` : ''}>` +
        `<span class="cc-row-meta"><span class="cc-issue-tag">${esc(hit.date)} 简报</span>${metaParts ? `<span>${esc(metaParts)}</span>` : ''}</span>` +
        `<span class="cc-row-ttl">${highlightText(hit.title, query)}</span>` +
        `${hit.snippet && hit.snippet !== hit.title ? `<span class="cc-row-snip">${highlightText(hit.snippet, query)}</span>` : ''}` +
      `</button>`;
    }).join('');
    briefBody = `<div class="cc-list" role="list" aria-label="近期简报提及列表">${rows}</div>`;
  }
  const briefExpanded = collapsedMap.brief !== undefined ? Boolean(collapsedMap.brief) : (st.briefLoading || briefHits.length > 0);

  // 3) 「本机曾看过」
  const histHits = Array.isArray(st.historyHits) ? st.historyHits : [];
  const histCountLabel = histHits.length ? `${histHits.length} 条` : '0 命中';
  const histEmpty = histHits.length === 0;
  const histBody = histHits.length
    ? `<div class="cc-list" role="list" aria-label="本机曾看过列表">${histHits.map((hit) => {
        const meta = [hit.sourceName, `看过于 ${formatViewedTime(hit.viewedAt)}`].filter(Boolean).join(' · ');
        const safeUrl = safeHttpUrl(hit.url);
        return `<button type="button" class="cc-row cc-hist-row" role="listitem" data-cc-history-id="${esc(hit.id)}"${safeUrl ? ` data-cc-history-url="${esc(safeUrl)}"` : ''}>` +
          `<span class="cc-row-meta">${esc(meta)}</span>` +
          `<span class="cc-row-ttl">${highlightText(hit.title, query)}</span>` +
        `</button>`;
      }).join('')}</div>`
    : '<p class="cc-empty-note">本机浏览记录中暂无相关条目。</p>';
  const histExpanded = collapsedMap.history !== undefined ? Boolean(collapsedMap.history) : histHits.length > 0;

  const chipsHTML = keywords.length
    ? `<div class="cc-kw-row" role="group" aria-label="提取的关键词">` +
        `<span class="cc-kw-lbl">关键词</span>` +
        keywords.map((kw) => {
          const active = kw.toLowerCase() === query.toLowerCase();
          return `<button type="button" class="cc-kw-chip${active ? ' is-active' : ''}" data-cc-kw-chip="${esc(kw)}" aria-pressed="${active ? 'true' : 'false'}">${esc(kw)}</button>`;
        }).join('') +
      `</div>`
    : '';

  const closeIcon = L && typeof L.icon === 'function' ? L.icon('close') : '×';

  return `<div class="cc-panel-inner">` +
    `<div class="cc-head">` +
      `<div class="cc-head-l">` +
        `<strong class="cc-title">找前情</strong>` +
        `<span class="cc-sub">三区回溯 · 纯本机零 AI</span>` +
      `</div>` +
      `<div class="cc-head-r">` +
        `<button type="button" class="cc-watch-btn${watched ? ' is-watched' : ''}" data-cc-watch aria-pressed="${watched ? 'true' : 'false'}"${watchDisabled ? ' disabled' : ''}>${watched ? '已关注' : '+ 追后续'}</button>` +
        `<button type="button" class="cc-close-btn" data-cc-close aria-label="收起找前情">${closeIcon}</button>` +
      `</div>` +
    `</div>` +
    `<form class="cc-search-form" data-cc-form>` +
      `<input type="search" class="cc-input" data-cc-input value="${esc(query)}" maxlength="${MAX_QUERY_CHARS}" placeholder="微调关键词重搜…" aria-label="找前情关键词" autocomplete="off">` +
      `<button type="submit" class="cc-submit">重搜</button>` +
    `</form>` +
    `${chipsHTML}` +
    `<div class="cc-zones">` +
      `${renderZoneShell('current', '本期相关', curCountLabel, curBody, { expanded: curExpanded, empty: curEmpty, loading: Boolean(st.currentLoading) })}` +
      `${renderZoneShell('brief', '近期简报提及', briefCountLabel, briefBody, { expanded: briefExpanded, empty: briefEmpty, loading: Boolean(st.briefLoading) })}` +
      `${renderZoneShell('history', '本机曾看过', histCountLabel, histBody, { expanded: histExpanded, empty: histEmpty, loading: false })}` +
    `</div>` +
  `</div>`;
}

/* ==================== 四、双源手动对照看安全渲染 ==================== */

function renderPlainParasHTML(text) {
  const raw = String(text || '').trim();
  if (!raw) return '';
  return raw
    .split(/\n{2,}|\r\n\r\n+/)
    .map((p) => p.trim())
    .filter(Boolean)
    .map((p) => `<p>${esc(p).replace(/\r?\n/g, '<br>')}</p>`)
    .join('');
}

function resolveItemOriginLabel(item) {
  if (!item || typeof item !== 'object') return '';
  const src = sourceNameOf(item);
  const sc = scopeOf(item);
  const scLbl = scopeLabel(sc);
  if (item.kind === 'post') {
    const plat = (item.blogger && item.blogger.platform) || item.platform || '';
    const platLbl = L && typeof L.bloggerPlatformLabel === 'function' ? L.bloggerPlatformLabel(plat, scLbl) : scLbl;
    return [src, platLbl].filter((v, i, arr) => v && arr.indexOf(v) === i).join(' · ');
  }
  const chLbl = L && typeof L.channelName === 'function' && item.channel ? L.channelName(item.channel) : scLbl;
  return [src, chLbl].filter((v, i, arr) => v && arr.indexOf(v) === i).join(' · ');
}

function renderComparePaneContentHTML(item, opts = {}) {
  const roleLabel = opts.role === 'compare' ? '对照篇' : '当前篇';
  const loading = Boolean(opts.loading);
  const fallbackOnly = Boolean(opts.fallbackOnly);
  const now = opts.now;
  if (!item || typeof item !== 'object') {
    return `<div class="cc-pane-head"><span class="cc-pane-role">${esc(roleLabel)}</span></div>` +
      `<div class="cc-pane-body"><p class="cc-empty-note">暂无可展示内容。</p></div>`;
  }

  const origin = resolveItemOriginLabel(item);
  const when = formatWhen(item.published_at || item.publishedAt, now);
  const held = isHeldEntry(item);
  const title = held ? '暂未完成中文发布' : (displayTitleOf(item) || origin || '无标题');
  const safeUrl = safeHttpUrl(item.url);

  let bodyHTML = '';
  if (loading) {
    const preview = !held ? displaySummaryOf(item) : '';
    bodyHTML = `<p class="cc-status-note" role="status">正在按需加载完整正文…</p>` +
      (preview ? `<div class="cc-pane-text">${renderPlainParasHTML(preview)}</div>` : '');
  } else if (held) {
    bodyHTML = `<p class="cc-empty-note">该条目暂未完成中文发布，正文暂不展示。</p>`;
  } else {
    const d = L && typeof L.display === 'function' && (item.kind === 'news' || item.kind === 'post')
      ? L.display(webSnapshot(item))
      : null;
    const blocks = d && L && typeof L.articleBlocks === 'function' ? L.articleBlocks(item, d) : (Array.isArray(item.blocks) ? item.blocks : null);
    if (blocks && blocks.length && L && typeof L.blocksHTML === 'function') {
      const financeTables = item.kind === 'news' && item.source_id === 'chattymoney'
        && item.chinese_release === true && !(d && d.translated);
      const displayBlocks = L.prepareDisplayBlocks
        ? L.prepareDisplayBlocks(blocks, { title, summary: d ? d.summary : displaySummaryOf(item) })
        : blocks;
      bodyHTML = `<div class="cc-pane-blocks art-blocks">${L.blocksHTML(displayBlocks, false, financeTables)}</div>`;
    } else {
      const bodyText = String((d && (d.body || d.summary)) || item.body || displaySummaryOf(item) || '').trim();
      const notice = fallbackOnly
        ? '<p class="cc-fallback-note" role="note">未获取到完整正文，以下如实展示索引摘要与原文链接。</p>'
        : (d && d.bodyPending ? '<p class="cc-fallback-note" role="note">全文译文尚未就绪，以下展示摘要。</p>' : '');
      bodyHTML = `${notice}<div class="cc-pane-text">${bodyText ? renderPlainParasHTML(bodyText) : '<p class="cc-empty-note">该条目暂无正文或摘要。</p>'}</div>`;
    }
  }

  const extIcon = L && typeof L.icon === 'function' ? L.icon('link') : '';
  const footActions = [
    safeUrl ? `<a class="cc-pane-link" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">${extIcon}<span>打开原文</span></a>` : '',
    opts.role === 'compare' && item.id && !fallbackOnly && !loading
      ? `<button type="button" class="cc-pane-promote" data-cc-promote="${esc(item.id)}">切为主阅读</button>`
      : '',
  ].filter(Boolean).join('');

  return `<header class="cc-pane-head">` +
      `<div class="cc-pane-badges">` +
        `<span class="cc-pane-role${opts.role === 'compare' ? ' is-compare' : ''}">${esc(roleLabel)}</span>` +
        `${origin ? `<span class="cc-pane-origin">${esc(origin)}</span>` : ''}` +
      `</div>` +
      `${when ? `<time class="cc-pane-time">${esc(when)}</time>` : ''}` +
    `</header>` +
    `<h3 class="cc-pane-title">${esc(title)}</h3>` +
    `<div class="cc-pane-body">${bodyHTML}</div>` +
    `${footActions ? `<footer class="cc-pane-foot">${footActions}</footer>` : ''}`;
}

function renderCompareViewHTML(compareState, opts = {}) {
  const st = compareState && typeof compareState === 'object' ? compareState : {};
  const activeTab = st.activeTab === 'compare' ? 'compare' : 'primary';
  const swapped = Boolean(st.swapped);
  const candidates = Array.isArray(st.candidates) ? st.candidates : [];
  const compareId = st.compareId || '';

  const primaryHTML = renderComparePaneContentHTML(st.primaryItem, {
    role: 'primary',
    loading: false,
    fallbackOnly: false,
    now: opts.now,
  });
  const compareHTML = renderComparePaneContentHTML(st.compareItem || st.compareFallback, {
    role: 'compare',
    loading: Boolean(st.loading),
    fallbackOnly: Boolean(!st.loading && !st.compareItem && st.compareFallback),
    now: opts.now,
  });

  const leftRole = swapped ? 'compare' : 'primary';
  const rightRole = swapped ? 'primary' : 'compare';
  const leftHTML = swapped ? compareHTML : primaryHTML;
  const rightHTML = swapped ? primaryHTML : compareHTML;

  const switcherHTML = candidates.length > 1
    ? `<select class="cc-cmp-select" data-cc-cmp-select aria-label="切换对照源">${candidates.map((c) => {
        const label = [c.sourceName, c.title].filter(Boolean).join(' · ');
        const shortLbl = Array.from(label).length > 34 ? `${Array.from(label).slice(0, 33).join('')}…` : label;
        return `<option value="${esc(c.id)}"${c.id === compareId ? ' selected' : ''}>${esc(shortLbl)}</option>`;
      }).join('')}</select>`
    : '';

  return `<div class="cc-cmp-bar">` +
      `<div class="cc-cmp-bar-l">` +
        `<span class="cc-cmp-heading">双源对照</span>` +
        `<div class="cc-cmp-tabs" role="tablist" aria-label="双源对照切换">` +
          `<button type="button" class="cc-cmp-tab${activeTab === 'primary' ? ' is-active' : ''}" role="tab" aria-selected="${activeTab === 'primary' ? 'true' : 'false'}" data-cc-cmp-tab="primary">当前篇</button>` +
          `<button type="button" class="cc-cmp-tab${activeTab === 'compare' ? ' is-active' : ''}" role="tab" aria-selected="${activeTab === 'compare' ? 'true' : 'false'}" data-cc-cmp-tab="compare">对照篇</button>` +
        `</div>` +
      `</div>` +
      `<div class="cc-cmp-bar-r">` +
        `${switcherHTML}` +
        `<button type="button" class="cc-cmp-swap" data-cc-cmp-swap aria-label="交换左右栏">交换左右</button>` +
        `<button type="button" class="cc-cmp-exit" data-cc-cmp-exit>退出对照</button>` +
      `</div>` +
    `</div>` +
    `<div class="cc-cmp-grid" data-cc-cmp-grid data-active-tab="${activeTab}" data-swapped="${swapped ? '1' : '0'}">` +
      `<article class="cc-cmp-pane cc-cmp-pane-left" data-cc-pane="left" data-cc-role="${leftRole}" tabindex="0" aria-label="${leftRole === 'primary' ? '当前篇正文' : '对照篇正文'}">${leftHTML}</article>` +
      `<article class="cc-cmp-pane cc-cmp-pane-right" data-cc-pane="right" data-cc-role="${rightRole}" tabindex="0" aria-label="${rightRole === 'primary' ? '当前篇正文' : '对照篇正文'}">${rightHTML}</article>` +
    `</div>`;
}

/* ==================== 五、运行时控制器（零冷启动请求、内存缓存复用） ==================== */

function createController(deps = {}) {
  let activeItem = null;
  let contextOpen = false;
  let compareOpen = false;
  let querySeq = 0;
  let compareSeq = 0;
  let briefIndexCache = null;
  let briefIndexPromise = null;
  const briefDocCache = new Map();
  let lastEpoch = null;

  let ctxState = {
    query: '',
    keywords: [],
    watched: false,
    currentLoading: false,
    currentFailed: false,
    currentHits: [],
    briefLoading: false,
    briefUnavailable: false,
    briefHits: [],
    historyHits: [],
    zoneOpen: {},
  };

  let cmpState = {
    primaryItem: null,
    compareId: '',
    compareItem: null,
    compareFallback: null,
    candidates: [],
    loading: false,
    swapped: false,
    activeTab: 'compare',
  };

  function clearBriefCacheIfNeeded() {
    const ep = typeof deps.getEpoch === 'function' ? deps.getEpoch() : 0;
    if (lastEpoch !== null && ep !== lastEpoch) {
      briefIndexCache = null;
      briefIndexPromise = null;
      briefDocCache.clear();
    }
    lastEpoch = ep;
  }

  function getHostContext() {
    return typeof deps.getContextHost === 'function' ? deps.getContextHost() : null;
  }

  function getHostCompare() {
    return typeof deps.getCompareHost === 'function' ? deps.getCompareHost() : null;
  }

  function getTriggerButton() {
    return typeof deps.getTriggerButton === 'function' ? deps.getTriggerButton() : null;
  }

  function getArticleView() {
    return typeof deps.getArticleView === 'function' ? deps.getArticleView() : null;
  }

  function syncTriggerUI() {
    const btn = getTriggerButton();
    if (!btn) return;
    btn.setAttribute('aria-expanded', contextOpen ? 'true' : 'false');
    btn.classList.toggle('is-open', contextOpen);
  }

  function paintContext() {
    const host = getHostContext();
    if (!host) return;
    syncTriggerUI();
    if (!contextOpen) {
      host.hidden = true;
      host.innerHTML = '';
      return;
    }
    const QW = getQW();
    ctxState.watched = Boolean(QW && ctxState.query && QW.hasWatchTopic(ctxState.query, ''));
    host.innerHTML = renderContextPanelHTML(ctxState, { now: typeof deps.now === 'function' ? deps.now() : undefined });
    host.hidden = false;
  }

  function paintCompare() {
    const host = getHostCompare();
    const av = getArticleView();
    if (av) av.classList.toggle('is-compare-mode', compareOpen);
    if (!host) return;
    if (!compareOpen) {
      host.hidden = true;
      host.innerHTML = '';
      return;
    }
    host.innerHTML = renderCompareViewHTML(cmpState, { now: typeof deps.now === 'function' ? deps.now() : undefined });
    host.hidden = false;
  }

  async function ensureBriefIndex() {
    clearBriefCacheIfNeeded();
    if (briefIndexCache) return briefIndexCache;
    if (typeof deps.getCachedBriefIndex === 'function') {
      const existing = await deps.getCachedBriefIndex();
      if (existing && existing.schema === 'rebang.brief-index/1') {
        briefIndexCache = existing;
        return briefIndexCache;
      }
      if (existing === null && deps.skipBriefFetchWhenCachedNull) {
        return null;
      }
    }
    if (briefIndexPromise) return briefIndexPromise;
    if (typeof deps.fetchJSON !== 'function') return null;
    const req = (async () => {
      try {
        const data = await deps.fetchJSON('brief/index.json');
        if (data && data.schema === 'rebang.brief-index/1') {
          briefIndexCache = data;
          return data;
        }
      } catch {
        // 静默降级
      }
      return null;
    })();
    briefIndexPromise = req;
    try { return await req; } finally { if (briefIndexPromise === req) briefIndexPromise = null; }
  }

  async function ensureRecentBriefDocs() {
    const idx = await ensureBriefIndex();
    const dates = selectRecentBriefDates(idx, MAX_BRIEF_EDITIONS);
    if (!dates.length) return { unavailable: true, docs: [] };
    const cachedToday = typeof deps.getCachedBriefDoc === 'function' ? deps.getCachedBriefDoc() : null;
    if (isValidBriefDoc(cachedToday) && !briefDocCache.has(cachedToday.date)) {
      briefDocCache.set(cachedToday.date, cachedToday);
    }
    await Promise.all(dates.map(async (date) => {
      if (briefDocCache.has(date)) return;
      if (typeof deps.fetchJSON !== 'function') return;
      try {
        const doc = await deps.fetchJSON(`brief/${date}.json`);
        if (isValidBriefDoc(doc)) briefDocCache.set(date, doc);
        else briefDocCache.set(date, null);
      } catch {
        briefDocCache.set(date, null);
      }
    }));
    const docs = dates.map((d) => briefDocCache.get(d)).filter(isValidBriefDoc);
    return { unavailable: docs.length === 0, docs };
  }

  async function runContextSearch(rawQuery, opts = {}) {
    const seq = ++querySeq;
    const query = normalizeQuery(rawQuery);
    const currentId = (activeItem && activeItem.id) || '';
    const recentList = typeof deps.loadRecent === 'function'
      ? deps.loadRecent()
      : (L && typeof L.loadRecent === 'function' ? L.loadRecent() : []);

    ctxState.query = query;
    ctxState.zoneOpen = {};
    ctxState.historyHits = query ? matchLocalHistory(recentList, query, { currentId }) : [];

    if (!query) {
      ctxState.currentLoading = false;
      ctxState.currentFailed = false;
      ctxState.currentHits = [];
      ctxState.briefLoading = false;
      ctxState.briefUnavailable = false;
      ctxState.briefHits = [];
      paintContext();
      return;
    }

    const searchState = typeof deps.getSearchIndexState === 'function' ? deps.getSearchIndexState() : null;
    if (searchState && searchState.loaded && !opts.retryCurrent) {
      ctxState.currentLoading = false;
      ctxState.currentFailed = false;
      ctxState.currentHits = matchCurrentIssue(searchState.entries, query, { currentId });
    } else {
      ctxState.currentLoading = true;
      ctxState.currentFailed = false;
      ctxState.currentHits = [];
    }

    ctxState.briefLoading = true;
    ctxState.briefUnavailable = false;
    ctxState.briefHits = [];
    paintContext();

    // 并行按需拉取本期索引与近 7 期简报
    const currentTask = (async () => {
      if (!ctxState.currentLoading) return;
      try {
        if (typeof deps.ensureSearchIndex === 'function') {
          await deps.ensureSearchIndex();
        }
        if (seq !== querySeq || !contextOpen) return;
        const after = typeof deps.getSearchIndexState === 'function' ? deps.getSearchIndexState() : null;
        if (after && after.loaded) {
          ctxState.currentLoading = false;
          ctxState.currentFailed = false;
          ctxState.currentHits = matchCurrentIssue(after.entries, query, { currentId });
        } else {
          ctxState.currentLoading = false;
          ctxState.currentFailed = true;
          ctxState.currentHits = [];
        }
      } catch {
        if (seq !== querySeq || !contextOpen) return;
        ctxState.currentLoading = false;
        ctxState.currentFailed = true;
        ctxState.currentHits = [];
      }
      paintContext();
    })();

    const briefTask = (async () => {
      try {
        const res = await ensureRecentBriefDocs();
        if (seq !== querySeq || !contextOpen) return;
        ctxState.briefLoading = false;
        ctxState.briefUnavailable = Boolean(res.unavailable);
        ctxState.briefHits = res.unavailable ? [] : matchRecentBriefs(res.docs, query);
      } catch {
        if (seq !== querySeq || !contextOpen) return;
        ctxState.briefLoading = false;
        ctxState.briefUnavailable = true;
        ctxState.briefHits = [];
      }
      paintContext();
    })();

    await Promise.all([currentTask, briefTask]);
  }

  function openContext(item) {
    if (!item || typeof item !== 'object') return;
    activeItem = item;
    if (compareOpen) {
      compareOpen = false;
      compareSeq++;
      paintCompare();
    }
    if (contextOpen) {
      closeContext({ restoreFocus: false });
      return;
    }
    const extracted = extractKeywords(item);
    ctxState = {
      query: extracted.query,
      keywords: extracted.keywords,
      watched: false,
      currentLoading: false,
      currentFailed: false,
      currentHits: [],
      briefLoading: false,
      briefUnavailable: false,
      briefHits: [],
      historyHits: [],
      zoneOpen: {},
    };
    contextOpen = true;
    paintContext();
    runContextSearch(extracted.query);
  }

  function closeContext(opts = {}) {
    if (!contextOpen) return;
    contextOpen = false;
    querySeq++;
    paintContext();
    if (opts.restoreFocus) {
      const btn = getTriggerButton();
      if (btn && typeof btn.focus === 'function') btn.focus();
    }
  }

  async function openCompare(compareId) {
    if (!activeItem || !compareId) return;
    const hit = ctxState.currentHits.find((h) => h.id === compareId) || null;
    const fallback = hit ? (hit.entry || {
      id: hit.id,
      title: hit.title,
      summary: hit.summary,
      source_name: hit.sourceName,
      published_at: hit.publishedAt,
      url: hit.url,
    }) : { id: compareId, title: compareId, summary: '' };

    const seq = ++compareSeq;
    contextOpen = false;
    querySeq++;
    paintContext();

    cmpState = {
      primaryItem: activeItem,
      compareId,
      compareItem: null,
      compareFallback: fallback,
      candidates: ctxState.currentHits.slice(),
      loading: true,
      swapped: false,
      activeTab: 'compare',
    };
    compareOpen = true;
    paintCompare();

    try {
      const resolved = typeof deps.findItemDetailed === 'function'
        ? await deps.findItemDetailed(compareId)
        : { status: 'off_shelf', item: null };
      if (seq !== compareSeq || !compareOpen) return;
      cmpState.loading = false;
      cmpState.compareItem = resolved && resolved.item ? resolved.item : null;
    } catch {
      if (seq !== compareSeq || !compareOpen) return;
      cmpState.loading = false;
      cmpState.compareItem = null;
    }
    paintCompare();
  }

  function exitCompare(opts = {}) {
    if (!compareOpen) return;
    compareOpen = false;
    compareSeq++;
    paintCompare();
    if (opts.restoreFocus) {
      const btn = getTriggerButton();
      if (btn && typeof btn.focus === 'function') btn.focus();
    }
  }

  function handleWatchClick() {
    const QW = getQW();
    const q = normalizeQuery(ctxState.query);
    if (!QW || !q) return;
    const toast = typeof deps.toast === 'function' ? deps.toast : () => {};
    if (QW.hasWatchTopic(q, '')) {
      ctxState.watched = true;
      paintContext();
      toast(`已关注：${q}`);
      return;
    }
    const searchState = typeof deps.getSearchIndexState === 'function' ? deps.getSearchIndexState() : null;
    const res = QW.addWatchTopic(q, {
      scope: '',
      entries: searchState && searchState.loaded ? searchState.entries : null,
      now: typeof deps.now === 'function' ? deps.now() : undefined,
      currentItemId: (activeItem && activeItem.id) || '',
    });
    if (!res.ok) {
      toast(res.reason === 'limit' ? `关注单已满（最多 ${QW.WATCH_MAX_TOPICS} 个）` : '没有保存成功');
      return;
    }
    ctxState.watched = true;
    paintContext();
    if (typeof deps.onWatchChanged === 'function') deps.onWatchChanged();
    toast(`已关注：${res.item.q}`);
  }

  function bindHosts() {
    const ctxHost = getHostContext();
    if (ctxHost && !ctxHost.dataset.ccBound) {
      ctxHost.dataset.ccBound = '1';
      ctxHost.addEventListener('submit', (ev) => {
        if (!ev.target || !ev.target.matches || !ev.target.matches('[data-cc-form]')) return;
        ev.preventDefault();
        const input = ctxHost.querySelector('[data-cc-input]');
        runContextSearch(input ? input.value : '');
      });
      ctxHost.addEventListener('click', (ev) => {
        const target = ev.target;
        if (!target || !target.closest) return;
        if (target.closest('[data-cc-close]')) {
          closeContext({ restoreFocus: true });
          return;
        }
        if (target.closest('[data-cc-watch]')) {
          handleWatchClick();
          return;
        }
        const chip = target.closest('[data-cc-kw-chip]');
        if (chip) {
          const kw = chip.getAttribute('data-cc-kw-chip') || '';
          if (kw) runContextSearch(kw);
          return;
        }
        const retry = target.closest('[data-cc-retry="current"]');
        if (retry) {
          runContextSearch(ctxState.query, { retryCurrent: true });
          return;
        }
        const zoneToggle = target.closest('[data-cc-zone-toggle]');
        if (zoneToggle) {
          const key = zoneToggle.getAttribute('data-cc-zone-toggle');
          if (key) {
            const body = ctxHost.querySelector(`[data-cc-zone-body="${key}"]`);
            const nextOpen = body ? body.hidden : false;
            ctxState.zoneOpen[key] = nextOpen;
            if (body) body.hidden = !nextOpen;
            zoneToggle.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
            const chev = zoneToggle.querySelector('.cc-zone-chev');
            if (chev) chev.textContent = nextOpen ? '收起' : '展开';
          }
          return;
        }
        const cmpBtn = target.closest('[data-cc-compare-id]');
        if (cmpBtn) {
          ev.stopPropagation();
          const id = cmpBtn.getAttribute('data-cc-compare-id');
          if (id) openCompare(id);
          return;
        }
        const openBtn = target.closest('[data-cc-open-id]');
        if (openBtn) {
          const id = openBtn.getAttribute('data-cc-open-id');
          if (id && typeof deps.openItem === 'function') {
            closeContext({ restoreFocus: false });
            deps.openItem(id, { pushReturnStack: true, list: null });
          }
          return;
        }
        const briefRow = target.closest('[data-cc-brief-date]');
        if (briefRow) {
          const date = briefRow.getAttribute('data-cc-brief-date');
          if (date && typeof deps.openBrief === 'function') {
            closeContext({ restoreFocus: false });
            deps.openBrief(date);
          }
          return;
        }
        const histRow = target.closest('[data-cc-history-id]');
        if (histRow) {
          const id = histRow.getAttribute('data-cc-history-id');
          const fallbackUrl = safeHttpUrl(histRow.getAttribute('data-cc-history-url'));
          if (id && typeof deps.openItem === 'function') {
            closeContext({ restoreFocus: false });
            Promise.resolve(deps.openItem(id, { pushReturnStack: true, silentMissing: Boolean(fallbackUrl) }))
              .then((opened) => {
                if (!opened && fallbackUrl && typeof window !== 'undefined' && typeof window.open === 'function') {
                  window.open(fallbackUrl, '_blank', 'noopener,noreferrer');
                  if (typeof deps.toast === 'function') deps.toast('本期已下架 · 打开原文');
                }
              });
          }
        }
      });
    }

    const cmpHost = getHostCompare();
    if (cmpHost && !cmpHost.dataset.ccBound) {
      cmpHost.dataset.ccBound = '1';
      cmpHost.addEventListener('click', (ev) => {
        const target = ev.target;
        if (!target || !target.closest) return;
        if (target.closest('[data-cc-cmp-exit]')) {
          exitCompare({ restoreFocus: true });
          return;
        }
        if (target.closest('[data-cc-cmp-swap]')) {
          cmpState.swapped = !cmpState.swapped;
          paintCompare();
          return;
        }
        const tab = target.closest('[data-cc-cmp-tab]');
        if (tab) {
          const next = tab.getAttribute('data-cc-cmp-tab') === 'compare' ? 'compare' : 'primary';
          if (next !== cmpState.activeTab) {
            cmpState.activeTab = next;
            paintCompare();
          }
          return;
        }
        const promote = target.closest('[data-cc-promote]');
        if (promote) {
          const id = promote.getAttribute('data-cc-promote');
          if (id && typeof deps.openItem === 'function') {
            exitCompare({ restoreFocus: false });
            deps.openItem(id, { pushReturnStack: true, list: null });
          }
        }
      });
      cmpHost.addEventListener('change', (ev) => {
        const sel = ev.target && ev.target.closest ? ev.target.closest('[data-cc-cmp-select]') : null;
        if (!sel) return;
        const nextId = sel.value;
        if (nextId && nextId !== cmpState.compareId) openCompare(nextId);
      });
    }
  }

  function reset() {
    activeItem = null;
    contextOpen = false;
    compareOpen = false;
    querySeq++;
    compareSeq++;
    paintContext();
    paintCompare();
  }

  return {
    bindHosts,
    setArticle(item) {
      activeItem = item || null;
      contextOpen = false;
      compareOpen = false;
      querySeq++;
      compareSeq++;
      paintContext();
      paintCompare();
    },
    toggleContext(item) {
      const target = item || activeItem;
      if (!target) return;
      bindHosts();
      openContext(target);
    },
    closeContext,
    openCompare,
    exitCompare,
    reset,
    isContextOpen: () => contextOpen,
    isCompareOpen: () => compareOpen,
    getState: () => ({ contextOpen, compareOpen, ctxState, cmpState }),
  };
}

const api = {
  MAX_CURRENT_RESULTS,
  MAX_BRIEF_EDITIONS,
  MAX_BRIEF_RESULTS,
  MAX_HISTORY_RESULTS,
  MAX_QUERY_CHARS,
  COMPARE_DESKTOP_MIN_WIDTH,
  esc,
  safeHttpUrl,
  normalizeQuery,
  queryTokens,
  textMatchesQuery,
  highlightText,
  extractKeywords,
  matchCurrentIssue,
  selectRecentBriefDates,
  isValidBriefDoc,
  matchRecentBriefs,
  matchLocalHistory,
  formatViewedTime,
  renderContextPanelHTML,
  renderComparePaneContentHTML,
  renderCompareViewHTML,
  createController,
};

if (typeof window !== 'undefined') window.RebangContextCompare = api;
if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();

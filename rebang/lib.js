/* 拾光资讯 v1 前端纯函数（无 DOM 依赖，node --test 可直接 require）。
   时间一律按北京时间（Asia/Shanghai）显示；文案「不编」：没有正文就如实说没有。 */
(function (root) {
  'use strict';
  const TZ = 'Asia/Shanghai';
  const WEEK = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  const NO_SUMMARY = '这条没有正文摘要。';
  const NO_BODY = '这条没有正文，可以点「打开原文」看原始内容。';
  const BODY_PENDING = '全文译文还在准备，下面先放摘要。可打开原文阅读。';
  const HOT_FAIL = '暂时取不到。抓到之前这里空着，不编排名。';

  function esc(s) {
    const text = typeof s === 'string' || typeof s === 'number' ? String(s) : '';
    return text.replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  }
  const parts = (date) => {
    const out = {};
    for (const p of new Intl.DateTimeFormat('en-US', {timeZone: TZ, year: 'numeric', month: 'numeric', day: 'numeric',
      hour: '2-digit', minute: '2-digit', hourCycle: 'h23', weekday: 'short'}).formatToParts(date)) out[p.type] = p.value;
    return out;
  };
  function toDate(v) { const d = v instanceof Date ? v : new Date(v); return isNaN(d) ? null : d; }
  /** 北京日期 YYYY-MM-DD */
  function beijingDate(v) {
    const d = toDate(v); if (!d) return '';
    const p = parts(d);
    return `${p.year}-${String(p.month).padStart(2, '0')}-${String(p.day).padStart(2, '0')}`;
  }
  /** 「11月15日 20:42」 */
  function fmtTime(v) {
    const d = toDate(v); if (!d) return '';
    const p = parts(d);
    return `${p.month}月${p.day}日 ${p.hour}:${p.minute}`;
  }
  /** 北京时间「HH:MM」（博主页左侧等宽时间轴用） */
  function fmtHHMM(v) {
    const d = toDate(v); if (!d) return '';
    const p = parts(d);
    return `${p.hour}:${p.minute}`;
  }
  /** 列表绝对时间（北京时间）：当年省略年份「11月15日 20:42」，跨年自动补齐「2025年12月31日 23:59」 */
  function fmtListTime(v, now) {
    const d = toDate(v); if (!d) return '';
    const ref = now ? toDate(now) : new Date();
    if (!ref) return fmtFull(d);
    return parts(d).year === parts(ref).year ? fmtTime(d) : fmtFull(d);
  }
  /** 顶栏「刷新于」：同一天只写时间（日期左上角已经写了），跨天才带日期 */
  function fmtRefreshed(v, now) {
    const d = toDate(v); if (!d) return '';
    const p = parts(d);
    return beijingDate(d) === beijingDate(now || new Date()) ? `${p.hour}:${p.minute}` : `${p.month}月${p.day}日 ${p.hour}:${p.minute}`;
  }
  /** 列表里的时间（v16）：1 小时内「N 分钟前」，24 小时内「N 小时前」，再早当年写「11月15日 20:42」、跨年写「2025年12月31日 23:59」 */
  function fmtWhen(v, now) {
    const d = toDate(v); if (!d) return '';
    const ref = now ? toDate(now) : new Date();
    if (!ref) return fmtFull(d);
    const m = Math.floor((ref - d) / 60000);
    if (m < 0 || m >= 24 * 60) return fmtListTime(d, ref);
    if (m < 1) return '刚刚';
    if (m < 60) return m + ' 分钟前';
    return Math.floor(m / 60) + ' 小时前';
  }
  /** 详情页时间「2026年11月16日 22:44」 */
  function fmtFull(v) {
    const d = toDate(v); if (!d) return '';
    const p = parts(d);
    return `${p.year}年${p.month}月${p.day}日 ${p.hour}:${p.minute}`;
  }
  /** v4 L1：按 time_kind 诚实标注「收录」前缀（仅 published / first_seen 二元） */
  function fmtItemWhen(item, now) {
    const w = fmtWhen(item && item.published_at, now);
    if (!w) return '';
    return item && item.time_kind === 'first_seen' ? `收录 ${w}` : w;
  }
  function fmtItemFullTime(item) {
    const w = fmtFull(item && item.published_at);
    if (!w) return '';
    return item && item.time_kind === 'first_seen' ? `收录 ${w}` : w;
  }
  const ITEM_AVAILABILITY_COPY = Object.freeze({
    in_site: '站内读',
    preview_only: '仅预览 · 去原文',
    off_shelf: '本期已下架 · 打开原文',
    network_error: '暂时没连上 · 重试',
  });
  function itemAvailabilityState({inIndex, indexFailed = false, previewOnly = false} = {}) {
    if (indexFailed) return 'network_error';
    if (inIndex === false) return 'off_shelf';
    if (previewOnly) return 'preview_only';
    return 'in_site';
  }
  function itemAvailabilityCopy(state) {
    return ITEM_AVAILABILITY_COPY[state] || ITEM_AVAILABILITY_COPY.in_site;
  }
  /** 博主日期分组标题「11.16 今天」「11.15 昨天」「11.12 周四」；today = 北京日期 YYYY-MM-DD */
  function dayLabel(day, today) {
    const [y, m, dd] = String(day).split('-').map(Number);
    if (!y) return '';
    const base = `${m}.${String(dd).padStart(2, '0')}`;
    const diff = Math.round((Date.parse(today + 'T00:00:00Z') - Date.UTC(y, m - 1, dd)) / 864e5);
    return base + ' ' + (diff === 0 ? '今天' : diff === 1 ? '昨天' : WEEK[new Date(Date.UTC(y, m - 1, dd)).getUTCDay()]);
  }
  /** 「11月15日 周日」 */
  function fmtDay(v) {
    const d = toDate(v); if (!d) return '';
    const p = parts(d);
    const [y, m, dd] = beijingDate(d).split('-').map(Number);
    return `${p.month}月${p.day}日 ${WEEK[new Date(Date.UTC(y, m - 1, dd)).getUTCDay()]}`;
  }
  function fmtN(n) {
    n = Number(n || 0);
    if (n >= 100000000) return (n / 100000000).toFixed(1).replace(/\.0$/, '') + '亿';
    if (n >= 10000) return (n / 10000).toFixed(1).replace(/\.0$/, '') + '万';
    return String(n);
  }
  /** 有译文先显示译文（标「机器翻译」），orig 保留原文供展开 */
  /** 卡片摘要：去掉开头裸露的链接（TG 频道常把原文链接放在第一行），正文页仍显示完整内容 */
  function cardText(t) { return String(t || '').replace(/^(?:\s*https?:\/\/\S+)+\s*/, ''); }
  // Stable source IDs also identify old browser snapshots. Contract parity is tested.
  const DEFAULT_WEB_SOURCES = Object.freeze('bbc-world guardian-world cna-world france24-en dw-world npr-world google-blog openai-blog claude-dev anthropic-official openai-dev-blog google-deepmind google-developers kimi-blog qwen-blog zhipu-research claude-cookbooks openai-cookbook github-blog apple-newsroom android-authority macrumors github-trending selfhst itsfoss of-dollars-and-data liberty-street-economics conversable-economist chattymoney pekingnology net-interest mit-news-ai ieee-spectrum nasa-earth'.split(' '));
  let WEB_SOURCES = new Set(DEFAULT_WEB_SOURCES);
  let SOURCE_GROUPS = Object.create(null);
  function setWebSources(list, {replace = false} = {}) {
    const next = replace ? new Set() : new Set(DEFAULT_WEB_SOURCES);
    if (Array.isArray(list)) {
      for (const id of list) {
        if (typeof id === 'string' && id.trim()) next.add(id.trim());
      }
    }
    WEB_SOURCES = next;
    return WEB_SOURCES;
  }
  function getWebSources() { return new Set(WEB_SOURCES); }
  function setSourceGroups(map) {
    const next = Object.create(null);
    if (map && typeof map === 'object' && !Array.isArray(map)) {
      for (const [sid, gid] of Object.entries(map)) {
        if (typeof sid === 'string' && sid.trim() && typeof gid === 'string' && gid.trim()) {
          next[sid.trim()] = gid.trim();
        }
      }
    }
    SOURCE_GROUPS = next;
    return SOURCE_GROUPS;
  }
  function sourceGroupOf(itemOrId, map) {
    const sid = typeof itemOrId === 'string' ? itemOrId : (itemOrId && itemOrId.source_id);
    if (!sid || typeof sid !== 'string') return '';
    const src = (map && typeof map === 'object' && !Array.isArray(map)) ? map : SOURCE_GROUPS;
    return typeof src[sid] === 'string' ? src[sid] : '';
  }
  const GROUP_ID_RE = /^[a-z0-9][a-z0-9-]{0,47}$/;
  function channelGroupsOf(chMeta) {
    const raw = chMeta && Array.isArray(chMeta.groups) ? chMeta.groups : [];
    const out = [];
    const seen = new Set();
    for (const g of raw) {
      if (!g || typeof g !== 'object') continue;
      const gid = typeof g.id === 'string' ? g.id.trim() : '';
      if (!gid || !GROUP_ID_RE.test(gid) || seen.has(gid)) continue;
      seen.add(gid);
      const count = Number.isInteger(g.count) && g.count >= 0 ? g.count : 0;
      const pages = Number.isInteger(g.pages) && g.pages >= 1 ? g.pages : 1;
      out.push({id: gid, name: String(g.name || gid), count, pages});
    }
    return out.length > 1 ? out : [];
  }
  function activeChannelGroup(chMeta, groupId) {
    const gid = typeof groupId === 'string' ? groupId.trim() : '';
    if (!gid || gid === 'all') return '';
    return channelGroupsOf(chMeta).some(g => g.id === gid) ? gid : '';
  }
  function channelPagePath(slug, page, group = '') {
    const n = Number.isInteger(page) && page >= 1 ? page : 1;
    const gid = typeof group === 'string' ? group.trim() : '';
    if (gid && gid !== 'all' && GROUP_ID_RE.test(gid)) {
      return `channel/${slug}/g-${gid}/page-${n}.json`;
    }
    return `channel/${slug}/page-${n}.json`;
  }
  function isWebNews(item) { return Boolean(item) && item.kind === 'news' && WEB_SOURCES.has(item.source_id); }
  // Keep the character classes in sync with rebang/chinese_news.py.
  const GATE_SPACE = '\t-\r\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff';
  const GATE_URL = new RegExp(`https?://[^${GATE_SPACE}《》「」“”‘’，。、；：！？（）【】<>]+`, 'g');
  const GATE_NON_SPACE = new RegExp(`[^${GATE_SPACE}]`);
  const WEB_CARD_URLS = new RegExp(`^(?:[${GATE_SPACE}]*${GATE_URL.source})+[${GATE_SPACE}]*`);
  function webCardText(text) { return (typeof text === 'string' ? text : '').replace(WEB_CARD_URLS, ''); }
  const LATIN_PROSE = new RegExp(`(?:^|[^A-Za-z])[A-Za-z]{2,}(?:[${GATE_SPACE}]+[A-Za-z]{2,}){2,}(?![A-Za-z])`);
  function withoutURLs(text) { return (typeof text === 'string' ? text : '').replace(GATE_URL, ''); }
  function chineseText(text) {
    const plain = withoutURLs(text);
    return /[㐀-鿿]/.test(plain) && plain.split('\n').every(line => {
      const latin = (line.match(/[A-Za-zÀ-ÖØ-öø-ÿ]+/g) || []).length;
      const han = (line.match(/[㐀-鿿]/g) || []).length;
      return !LATIN_PROSE.test(line) && (!latin || han) && latin <= Math.max(3, han);
    });
  }
  function repoTitle(item) {
    return item.source_id === 'github-trending' && /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(item.title || '');
  }
  function blockText(block, captions) {
    if (!block || typeof block !== 'object') return [];
    if (block.type === 'ul' || block.type === 'ol') return Array.isArray(block.items) ? block.items : [];
    if (['p', 'h', 'quote', 'pre'].includes(block.type)) return [block.text];
    if (captions && block.type === 'img') return [block.alt];
    return [];
  }
  function allChinese(parts) { return parts.every(t => !GATE_NON_SPACE.test(withoutURLs(t)) || chineseText(t)); }
  function displayWebNews(item) {
    const originalBlocks = Array.isArray(item.blocks) ? item.blocks : [];
    const originalBody = originalBlocks.length ? originalBlocks.flatMap(b => blockText(b, true)) : [item.body];
    const keepTitle = repoTitle(item) || ((/^zh/.test(item.lang || '') || item.lang === 'mul') && chineseText(item.title));
    const keepSummary = allChinese([item.summary]);
    const withheld = item.web_body_pending === true;
    const tr = item.translated === true ? (item.translation || {}) : {};
    const keepBody = !withheld && allChinese(originalBody) && (!tr.body || originalBody.some(chineseText));
    if (keepTitle && keepSummary && keepBody) {
      return {title: item.title, summary: webCardText(item.summary), body: item.body || '',
        blocks: item.blocks || null, bodyPending: false, translated: false, label: '', orig: null};
    }
    const title = keepTitle ? item.title : tr.title;
    const summary = webCardText(keepSummary ? item.summary : chineseText(tr.summary) ? tr.summary : '');
    if ((!keepTitle && !chineseText(title)) || (!keepSummary && (!summary || tr.summary_source !== item.summary))) {
      return {title: '中文译文尚未就绪', summary: '', body: '', blocks: null, bodyPending: true,
        translated: false, label: '', orig: null, held: true};
    }
    if (withheld) return {title, summary, body: '', blocks: null, bodyPending: true, bodyWithheld: true,
      translated: !keepTitle || !keepSummary, label: tr.label || '机器翻译', orig: null};
    const proposed = tr.blocks;
    const blocks = Array.isArray(proposed) && proposed.length && proposed.every(b => b &&
      ['p', 'h', 'quote', 'ul', 'ol', 'hr', 'img'].includes(b.type)) &&
      proposed.flatMap(b => blockText(b, false)).some(chineseText) &&
      allChinese(proposed.flatMap(b => blockText(b, true))) ? proposed : null;
    const projectedBody = !item.body && !originalBlocks.length && /[㐀-鿿]/.test(withoutURLs(tr.body));
    const body = keepBody ? item.body || '' : (projectedBody || chineseText(tr.body)) ? tr.body : '';
    const translated = item.translated === true && (!keepTitle || !keepSummary || !!(body || blocks));
    return {title, summary, body, blocks: keepBody ? item.blocks || null : blocks,
      bodyPending: !keepBody && !body && !blocks,
      translated, label: translated ? (tr.label || '机器翻译') : '',
      orig: {title: item.title || '', summary: item.summary || '', body: item.body || '', blocks: item.blocks || null}};
  }
  function display(item) {
    if (item.chinese_release === true) {
      return {title: item.title, summary: webCardText(item.summary), body: item.body || '',
        blocks: item.blocks || null, bodyPending: false, translated: item.translated === true,
        label: item.translated ? '机器翻译' : '', orig: null};
    }
    if (isWebNews(item)) return displayWebNews(item);
    const tr = item.translation || {};
    const hasTr = !!(item.translated && (tr.title || tr.summary || tr.body || tr.blocks));
    const title = (hasTr && tr.title) ? tr.title : (item.title || '');
    // 标题已译、摘要还在排队时，列表不回退到英文预览
    const summary = cardText((hasTr && tr.summary) ? tr.summary : ((hasTr && (item.summary || '').trim()) ? '' : item.summary));
    const hasBodyTr = !!(tr.body || tr.blocks);
    const hasOrigBody = !!(item.body || (item.blocks && item.blocks.length));
    const bodyPending = !!(hasTr && hasOrigBody && !hasBodyTr) || !!tr.body_pending;
    // 全文还没译好时，详情不要先铺英文长文；列表和详情都用已有的中文摘要
    const body = hasBodyTr ? (tr.body || '') : (bodyPending ? summary : (item.body || ''));
    const blocks = tr.blocks || null;
    return {title, summary, body, blocks, bodyPending, translated: hasTr,
      label: hasTr ? (tr.label || '机器翻译') : '',
      orig: hasTr ? {title: item.title || '', summary: item.summary || '', body: item.body || '', blocks: item.blocks || null} : null};
  }
  /** 列表小图：有地址就显示。宽高限制只用于挑 banner，不挡住信息流里的图。 */
  function thumbOk(image) {
    return !!(image && image.url);
  }
  /** 图片真实像素：数据里带宽高就用；没带的用浏览器量到的（app.js 量完记进来）。不从图片地址里猜，地址里的数字常和实际不符。 */
  const measuredSizes = new Map();
  function rememberImageSize(url, w, h) { if (url && w > 0 && h > 0) measuredSizes.set(url, [w, h]); }
  function imageSize(image) {
    const w = Number(image && image.width), h = Number(image && image.height);
    return w > 0 && h > 0 ? [w, h] : (image && measuredSizes.get(image.url)) || null;
  }
  /** 大图只给真实宽度铺得满 620px 主列（内容宽 578px）的配图；偏小的、还不知道尺寸的放右侧小图，不放大。 */
  const COVER_MIN_W = 580, COVER_MIN_H = 150, THUMB_W = 104, THUMB_H = 76;
  const LEAD_MIN_SHORT_EDGE = 240;
  function coverOk(image) {
    const size = thumbOk(image) && imageSize(image);
    return !!size && size[0] >= COVER_MIN_W && size[1] >= COVER_MIN_H;
  }
  /** 探针 2 护栏 6：01 头条大图要求短边 ≥ 240px；尺寸已知且短边 < 240px 直接降级纯排版瑞士头条，尺寸未知待 onload 二次校验。 */
  function leadImageOk(image) {
    if (!thumbOk(image)) return false;
    const size = imageSize(image);
    return !size || Math.min(size[0], size[1]) >= LEAD_MIN_SHORT_EDGE;
  }
  /** 比右侧小图框还小（头像、图标）：按原大小居中，不拉大 */
  function tinyImage(image) {
    const size = imageSize(image);
    return !!size && (size[0] < THUMB_W || size[1] < THUMB_H);
  }
  /** 5 个频道用内联 Lucide 1.6px 线性图标（单色，颜色跟文字走）；扩展频道兜底用「工具与项目」 */
  const CHANNEL_ICONS = {news: 'world', finance: 'fin', ai: 'ai', gadgets: 'digital', tools: 'tools'};
  const CHANNEL_KEY_MAP = {
    current: 'news', world: 'news', news: 'news',
    finance: 'finance',
    'tech-ai': 'ai', ai: 'ai',
    digital: 'gadgets', gadgets: 'gadgets',
    tools: 'tools',
  };
  const own = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
  function channelIconKey(id) {
    const raw = String(id || '').trim().toLowerCase();
    return own(CHANNEL_KEY_MAP, raw) ? CHANNEL_KEY_MAP[raw] : 'tools';
  }
  function channelIcon(id, cls = '') {
    const key = channelIconKey(id);
    return icon(CHANNEL_ICONS[key], `data-ch-icon="${esc(key)}"`, cls ? `ch-ico ${cls}` : 'ch-ico');
  }
  /** 10 个平台标志（DESIGN.md 4.1，品牌色块）。颜色只留在图标色块里；24 网格里图形已占 94%，放进色块时缩到 scale ÷ 0.94。 */
  const PLATFORM_ICONS = {
    telegram: {label: '电报', scale: 0.62, light: ['#1B8FCB', '#FFFFFF'], dark: ['#1B8FCB', '#FFFFFF'],
      svg: '<g transform="translate(-0.892 -1.160) scale(0.02518)"><path d="M883.626667 155.946667s82.858667-32.341333 75.946666 46.165333c-2.261333 32.298667-22.997333 145.408-39.125333 267.776l-55.253333 362.453333s-4.608 53.077333-46.08 62.293334c-41.386667 9.258667-103.552-32.298667-115.072-41.514667-9.216-6.912-172.672-110.805333-230.272-161.621333-16.085333-13.824-34.517333-41.557333 2.346666-73.856l241.749334-230.826667c27.605333-27.733333 55.253333-92.373333-59.861334-13.866667l-322.346666 219.306667s-36.864 23.04-105.898667 2.304l-149.674667-46.165333s-55.253333-34.645333 39.125334-69.248C349.482667 370.56 632.661333 259.84 883.626667 155.904z"/></g>'},
    x: {label: '推特', scale: 0.56, light: ['#14161A', '#FFFFFF'], dark: ['#F3F5F8', '#14161A'],
      svg: '<g transform="translate(-7.337 -7.337) scale(0.03777)"><path d="M683.776 256h91.605333l-200.106666 216.874667L810.666667 768h-184.32l-144.384-178.986667L316.8 768H225.109333l214.058667-231.978667L213.333333 256h189.013334l130.474666 163.584L683.776 256z m-32.170667 460.032h50.773334L374.741333 305.237333H320.298667l331.306666 410.794667z"/></g>'},
    blog: {label: '博客', scale: 0.5, light: ['#D4660A', '#FFFFFF'], dark: ['#D4660A', '#FFFFFF'],
      svg: '<g transform="translate(0.720 0.720) scale(0.02203)"><path d="M136.288 750.944A136.48 136.48 0 0 0 0 887.008a136 136 0 0 0 136.288 135.808 136 136 0 0 0 136.48-135.808 136.48 136.48 0 0 0-136.48-136.064zM0.16 347.936v196.256c127.776 0 247.968 49.984 338.464 140.512A476.704 476.704 0 0 1 478.912 1024h197.12c0-372.832-303.296-676.064-675.872-676.064zM0.384 0v196.352C456.16 196.352 827.136 567.68 827.136 1024H1024C1024 459.52 564.736 0 0.384 0z"/></g>'},
    jike: {label: '即刻', scale: 0.64, light: ['#FFE411', '#14161A'], dark: ['#FFE411', '#14161A'],
      svg: '<g transform="translate(-2.871 -2.871) scale(0.02904)"><path d="M660.39 123.63v463.59S645.04 726.4 558.98 771.43c-53.12 31.21-128.85 67.54-228.63 70.61l58.33 58.33s175-15.35 254.82-87.5 82.89-159.9 82.89-194.31V172.75l-66-49.12z" opacity=".45"/><path d="M660.39 123.63v463.58s-15.36 139.17-101.41 184.21c-53.12 31.22-128.85 67.54-228.62 70.62L297.6 702.85s70.62-13.31 117.71-28.64c47.07-15.36 72-95.19 72-95.19V123.63h173.08z"/></g>'},
    weibo: {label: '微博', scale: 0.72, light: ['#E0162B', '#FFFFFF'], dark: ['#E0162B', '#FFFFFF'],
      svg: '<g transform="translate(0.720 0.719) scale(0.02203)"><path d="M385.728 733.568C369.152 759.872 333.728 771.296 307.424 759.296 281.728 747.296 273.728 716.992 290.272 691.296 306.272 666.144 340.576 654.72 366.272 665.568 393.152 676.992 401.728 707.296 385.728 733.568ZM439.424 664.416C433.728 674.72 420.576 679.296 410.272 675.296 400 670.72 397.152 659.872 402.848 649.568 408.576 639.872 421.152 635.296 431.424 638.72 441.728 642.72 445.152 654.144 439.424 664.416ZM538.848 725.568C573.152 648.992 530.848 570.144 446.848 548.416 366.272 527.872 275.424 567.872 240 638.72 204.576 711.296 238.848 791.872 320.576 818.144 405.152 845.568 504.576 803.296 538.848 725.568ZM717.152 634.144C728 745.568 600 848.992 430.272 866.144 260.576 882.72 114.272 806.144 103.424 694.72 92.576 583.296 220.576 479.872 390.272 462.72 560 446.144 706.272 522.72 717.152 634.144ZM893.152 636.416C893.152 558.72 828 514.72 769.152 496.416 754.848 491.872 745.152 488.992 752.576 470.144 768.576 428.992 770.272 393.568 752.576 368.416 719.424 320.992 628.576 323.296 524.576 367.296 524.576 366.72 492 381.568 500 355.296 516 303.872 513.728 260.416 488.576 235.872 432 179.296 281.728 237.568 152.576 366.72 56 463.296 0 565.568 0 654.144 0 823.872 217.152 926.72 429.728 926.72 708 926.72 893.152 764.992 893.152 636.416ZM850.848 279.872C818.272 243.296 769.728 229.568 725.152 239.296 706.848 243.296 695.424 260.992 699.424 279.296 702.848 297.568 721.152 308.992 739.424 304.992 761.152 300.416 784.576 307.296 800.576 324.992 816.576 342.72 821.152 366.72 814.272 388.416 808.576 406.144 818.272 424.992 836 430.72 853.728 436.416 872.576 426.72 878.272 408.992 892.576 365.568 883.424 315.872 850.848 279.872ZM954.272 186.72C886.848 111.872 788 83.872 696 103.296 674.848 107.872 661.152 128.416 665.728 149.568 670.272 170.72 691.424 184.416 712.576 179.872 777.728 166.144 848 186.144 896 239.296 944 291.872 956.576 364.416 936 427.872 929.728 448.416 941.152 470.144 961.728 476.992 982.272 483.872 1004 472.416 1010.848 451.872 1039.424 362.72 1021.728 260.992 954.272 186.72Z"/></g>'},
    wechat: {label: '公众号', scale: 0.74, light: ['#069B4D', '#FFFFFF'], dark: ['#069B4D', '#FFFFFF'],
      svg: '<g transform="translate(0.720 1.356) scale(0.02189)"><path d="M697.6 275.2C620.8 179.2 499.2 121.6 371.2 128 166.4 128 0 256 0 422.4c0 83.2 44.8 160 115.2 211.2l-57.6 172.8L262.4 704c38.4 6.4 76.8 12.8 115.2 12.8h51.2c-32-38.4-44.8-89.6-51.2-140.8-6.4-160 134.4-281.6 320-300.8zM448 275.2c0-19.2 12.8-32 32-32h25.6c19.2 0 32 12.8 32 32v25.6c0 19.2-12.8 32-32 32h-25.6c-19.2 0-32-12.8-32-32v-25.6z m-166.4 12.8c0 19.2-12.8 32-32 32h-25.6c-19.2 0-32-12.8-32-32v-25.6c0-19.2 12.8-32 32-32h25.6c19.2 0 32 12.8 32 32v25.6z"/><path d="M1024 556.8c0-121.6-128-224-288-224S448 435.2 448 556.8c0 128 128 224 288 224 38.4 0 76.8-6.4 115.2-19.2l179.2 83.2-64-160c32-25.6 57.6-76.8 57.6-128z m-390.4-51.2c0 19.2-12.8 32-32 32H576c-19.2 0-32-12.8-32-32v-25.6c0-19.2 12.8-32 32-32h25.6c19.2 0 32 12.8 32 32v25.6z m268.8 0c0 19.2-12.8 32-32 32h-25.6c-19.2 0-32-12.8-32-32v-25.6c0-19.2 19.2-32 32-32h25.6c19.2 0 32 12.8 32 32v25.6z"/></g>'},
    youtube: {label: '油管', scale: 0.7, light: ['#F00000', '#FFFFFF'], dark: ['#F00000', '#FFFFFF'],
      svg: '<g transform="translate(0.716 0.722) scale(0.02203)"><path d="M1013.792 307.2s-10.016-70.592-40.8-101.6C933.984 164.8 890.4 164.608 870.4 162.208c-143.2-10.4-358.208-10.4-358.208-10.4h-0.384s-215.008 0-358.208 10.4c-20 2.4-63.584 2.592-102.592 43.392C20.192 236.608 10.4 307.2 10.4 307.2s-10.208 82.816-10.208 165.792v77.6c0 82.784 10.208 165.792 10.208 165.792s10.016 70.592 40.608 101.6c39.008 40.8 90.208 39.392 112.992 43.808 82.016 7.808 348.192 10.208 348.192 10.208s215.2-0.384 358.4-10.592c20-2.4 63.616-2.592 102.592-43.392 30.784-31.008 40.8-101.6 40.8-101.6s10.208-82.784 10.208-165.792v-77.6c-0.192-82.816-10.4-165.792-10.4-165.792zM406.208 644.8v-287.808l276.608 144.416-276.608 143.392z"/></g>'},
    baidu: {label: '百度', scale: 0.68, light: ['#2932E1', '#FFFFFF'], dark: ['#4650F0', '#FFFFFF'],
      svg: '<g transform="translate(-0.949 -0.949) scale(0.02529)"><path d="M226.522 536.053c96.993-20.839 83.792-136.761 80.878-162.089-4.758-39.065-50.691-107.346-113.075-101.952-78.499 7.036-89.957 120.445-89.957 120.445C93.748 444.857 129.764 556.857 226.522 536.053zM329.512 737.61c-2.848 8.175-9.18 29.014-3.686 47.173 10.822 40.707 46.168 42.55 46.168 42.55l50.792 0L422.786 703.169 368.41 703.169C343.952 710.473 332.159 729.468 329.512 737.61zM406.537 341.666c53.572 0 96.859-61.646 96.859-137.9 0-76.12-43.287-137.767-96.859-137.767-53.472 0-96.892 61.646-96.892 137.767C309.645 280.019 353.065 341.666 406.537 341.666zM637.241 350.779c71.598 9.281 117.632-67.141 126.777-125.035 9.349-57.827-36.854-125.036-87.544-136.561-50.791-11.659-114.213 69.688-119.976 122.757C549.597 276.803 565.779 341.566 637.241 350.779zM812.666 691.174c0 0-110.761-85.701-175.425-178.305-87.645-136.593-212.177-81.011-253.822-11.558-41.478 69.452-106.106 113.375-115.286 125-9.314 11.458-133.813 78.666-106.173 201.423 27.64 122.69 124.7 120.345 124.7 120.345s71.53 7.036 154.519-11.524c83.021-18.428 154.484 4.59 154.484 4.59s193.919 64.929 246.988-60.072C895.655 756.037 812.666 691.174 812.666 691.174zM480.881 877.253 354.807 877.253c-54.443-10.855-76.12-48.044-78.867-54.343-2.68-6.433-18.125-36.317-9.951-87.109 23.52-76.12 90.627-81.614 90.627-81.614l67.107 0 0-82.485 57.157 0.871L480.88 877.253zM715.674 876.382l-145.07 0c-56.219-14.508-58.866-54.444-58.866-54.444L511.738 661.49l58.866-0.938 0 144.199c3.586 15.345 22.682 18.159 22.682 18.159l59.771 0L653.057 661.49l62.618 0L715.675 876.382zM921.051 448.006c0-27.708-23.018-111.13-108.385-111.13-85.501 0-96.925 78.732-96.925 134.382 0 53.136 4.489 127.313 110.695 124.935C932.677 593.846 921.051 475.881 921.051 448.006z"/></g>'},
    zhihu: {label: '知乎', scale: 0.62, light: ['#1267E8', '#FFFFFF'], dark: ['#1772F6', '#FFFFFF'],
      svg: '<g transform="translate(-1.092 -1.106) scale(0.02557)"><path d="M544.949 561.422s0-71.387-34.779-75.050c-34.779-3.663-142.775 0-142.775 0v-219.654h161.078s-1.83-73.219-32.949-73.219h-261.755l43.93-117.148s-65.897 3.663-89.692 45.761-98.844 252.604-98.844 252.604 25.627 10.983 67.726-20.134c42.101-31.116 56.743-86.033 56.743-86.033l76.879-3.663 1.83 223.316s-133.621-1.83-161.078 0c-27.457 1.83-42.101 75.050-42.101 75.050h203.182s-18.307 124.47-69.557 214.164c-53.085 89.692-151.929 161.078-151.929 161.078s71.387 29.287 140.947-10.983c69.557-42.101 120.811-223.316 120.811-223.316l162.912 203.182s14.643-97.013-1.83-124.47c-18.307-27.457-113.49-137.283-113.49-137.283l-42.101 36.607 29.287-120.811h177.552zM587.050 188.010l-1.83 660.793h65.897l23.795 82.37 115.321-82.37h162.912v-660.793h-366.091zM879.92 775.584h-76.879l-97.013 75.050-21.965-75.050h-20.134v-512.527h215.991v512.527z"/></g>'},
    bilibili: {label: 'B 站', scale: 0.66, light: ['#E0467A', '#FFFFFF'], dark: ['#E0467A', '#FFFFFF'],
      svg: '<g transform="translate(-1.536 -1.376) scale(0.02644)"><path d="M777.514667 131.669333a53.333333 53.333333 0 0 1 0 75.434667L728.746667 255.829333h49.92A160 160 0 0 1 938.666667 415.872v320a160 160 0 0 1-160 160H245.333333A160 160 0 0 1 85.333333 735.872v-320a160 160 0 0 1 160-160h49.749334L246.4 207.146667a53.333333 53.333333 0 0 1 75.392-75.434667l113.152 113.152c3.370667 3.370667 6.186667 7.04 8.448 10.965333h137.088c2.261333-3.925333 5.12-7.68 8.490667-11.008l113.109333-113.152a53.333333 53.333333 0 0 1 75.434667 0z m1.152 231.253334H245.333333a53.333333 53.333333 0 0 0-53.205333 49.365333l-0.128 4.010667v320c0 28.117333 21.76 51.114667 49.365333 53.162666l3.968 0.170667h533.333334a53.333333 53.333333 0 0 0 53.205333-49.365333l0.128-3.968v-320c0-29.44-23.893333-53.333333-53.333333-53.333334z m-426.666667 106.666666c29.44 0 53.333333 23.893333 53.333333 53.333334v53.333333a53.333333 53.333333 0 1 1-106.666666 0v-53.333333c0-29.44 23.893333-53.333333 53.333333-53.333334z m320 0c29.44 0 53.333333 23.893333 53.333333 53.333334v53.333333a53.333333 53.333333 0 1 1-106.666666 0v-53.333333c0-29.44 23.893333-53.333333 53.333333-53.333334z"/></g>'},
  };
  const PLATFORM_ALIAS = {feed: 'blog', rss: 'blog'};
  /** 平台键：认识的返回键名，不认识的返回空串（没有图标的平台只显示文字，不拿别的图标顶替） */
  function platformKey(id) {
    const raw = String(id || '').trim().toLowerCase();
    return own(PLATFORM_ICONS, raw) ? raw : own(PLATFORM_ALIAS, raw) ? PLATFORM_ALIAS[raw] : '';
  }
  /** 平台图标组件：平台、尺寸、样式（tile 色块 / round 圆形色块 / mono 单色跟文字）。色块圆角 = 边长 × 28%（写在 app.css）。
   *  浅深两套底色和图形色都作为变量写进去，app.css 按主题取用；芯片选中时取另一套（底色反转）。 */
  function platformIcon(id, size = 20, style = 'tile', cls = '') {
    const key = platformKey(id);
    if (!key) return '';
    const p = PLATFORM_ICONS[key];
    const n = Number(size) > 0 ? Number(size) : 20;
    const shape = style === 'mono' || style === 'round' ? style : 'tile';
    const fill = shape === 'mono' ? 100 : Math.round(p.scale / 0.94 * 1000) / 10;
    const vars = shape === 'mono' ? '' : `;--pl-lb:${p.light[0]};--pl-lf:${p.light[1]};--pl-db:${p.dark[0]};--pl-df:${p.dark[1]}`;
    return `<span class="pl pl-${shape}${cls ? ' ' + esc(cls) : ''}" data-pl="${key}" style="width:${n}px;height:${n}px${vars}" aria-hidden="true">` +
      `<svg viewBox="0 0 24 24" fill="currentColor" style="width:${fill}%;height:${fill}%">${p.svg}</svg></span>`;
  }
  /** 空状态（DESIGN 第 6 节）：31828 灰白插画 210（暗色由 CSS 反相）、数黑体 20 标题（字库外整段系统粗体）、14 两行说明、最多一个按钮。
   *  kind：fav / search / offline / error；button 是已经拼好的按钮 HTML。 */
  const EMPTY_ART = {fav: 'empty', search: 'search', offline: 'offline', error: 'error'};
  function emptyStateHTML(kind, title, text, button = '', attrs = '') {
    const art = Object.prototype.hasOwnProperty.call(EMPTY_ART, kind) ? EMPTY_ART[kind] : 'empty';
    return `<div class="empty-state" data-empty="${esc(kind)}"${attrs ? ' ' + attrs : ''}><img class="empty-art" src="empty/${art}.png" alt="" width="210" height="210" decoding="async">` +
      `<h3 class="${shClass(title)}">${esc(title)}</h3><p>${esc(text)}</p>${button}</div>`;
  }
  /** 列表到底：插画缩小版 120 + 一行「没有更多了」，不放按钮 */
  const LIST_END = '没有更多了';
  function endHintHTML(where) {
    return `<div class="end-hint end-all" data-end="${esc(where)}"><img class="end-art" src="empty/end.png" alt="" width="120" height="120" decoding="async"><span>${LIST_END}</span></div>`;
  }
  /** 数黑体子集里的字（tools/build_shuhei_subset.py 生成字体时会核对这一行）。 */
  const SHUHEI_CHARS = '0123456789一三主了二五健光六关内出到加博周四容康开找报拾搜收断日最月有条来每没源热相简络网藏讯资载过近还';
  /** 标题能不能整段用数黑体：有一个字不在子集里，整段回退系统粗体，不在一个词里混排两种字体。 */
  function shuheiOk(text) {
    const chars = Array.from(String(text || '').replace(/\s+/g, ''));
    return chars.length > 0 && chars.every(c => SHUHEI_CHARS.includes(c));
  }
  function shClass(text) { return shuheiOk(text) ? 'sh' : 'sh-off'; }
  /** 6 组莫兰迪低饱和首字头像色盘（确定性哈希 1..6） */
  function avatarTone(name) {
    const s = String(name || '');
    let h = 0;
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return String((h % 6) + 1);
  }
  /** 来源平台：只认频道配置里的来源类型（建站写进 meta），不从来源 id 猜。 */
  const PLATFORM = {telegram: {label: '电报'}, feed: {label: 'RSS'}};
  const DEFAULT_CHANNEL_NAMES = {current: '时事', finance: '财经', 'tech-ai': '科技与 AI', digital: '数码', tools: '工具与项目'};
  let sourcePlatforms = {};
  let channelNames = {...DEFAULT_CHANNEL_NAMES};
  let sourceTones = {};
  /** 来源首字微标的颜色：同一来源固定；同频道 6 个来源以内互不重色（Google / GitHub、Apple / Android 首字相同也分得开） */
  function assignSourceTones(channels) {
    sourceTones = {};
    (channels || []).forEach(c => {
      const ids = Object.keys(c && c.source_platforms || {}).sort();
      const used = new Set(ids.map(id => sourceTones[id]).filter(Boolean));
      ids.filter(id => !sourceTones[id]).forEach(id => {
        let tone = Number(avatarTone(id));
        if (used.size < 6) while (used.has(String(tone))) tone = tone % 6 + 1;
        used.add(sourceTones[id] = String(tone));
      });
    });
  }
  function sourceTone(item) { return sourceTones[item.source_id] || avatarTone(item.source_name); }
  /** 频道显示名（文章详情顶栏用）；不认识的频道返回空串 */
  function channelName(slug) { return Object.prototype.hasOwnProperty.call(channelNames, slug) ? channelNames[slug] : ''; }
  function setSourcePlatforms(channels) {
    assignSourceTones(channels);
    sourcePlatforms = {};
    channelNames = {...DEFAULT_CHANNEL_NAMES};
    (channels || []).forEach(c => {
      if (c && c.slug && c.name) channelNames[c.slug] = c.name;
      Object.entries(c && c.source_platforms || {}).forEach(([id, type]) => { sourcePlatforms[id] = type; });
    });
  }
  function platformOf(item) { return PLATFORM[sourcePlatforms[item.source_id]] || null; }
  /** 列表摘要（A2）：短的整段显示；长的按句子取一个读得通的开头，后面接「继续读」；和标题完全一样才不显示。
      不用正则后行断言：iOS 16.4 以前的 Safari 解析不了，整个 lib.js 会加载失败。 */
  const EXCERPT_MAX = 140;
  const ZH_END = '。！？…', EN_END = '.!?', CLOSERS = '」”’"』）)』】';
  const ABBR = new Set(['mr', 'mrs', 'ms', 'dr', 'prof', 'st', 'jr', 'sr', 'vs', 'no', 'inc', 'ltd', 'co', 'corp', 'etc', 'eg', 'ie', 'us', 'uk', 'jan', 'feb', 'mar', 'apr', 'jun', 'jul', 'aug', 'sep', 'sept', 'oct', 'nov', 'dec', 'gov', 'gen', 'sen', 'rep', 'fig', 'approx']);
  function plainKey(s) { return String(s || '').replace(/[\s【】「」『』《》〈〉\[\]()（）"“”'‘’]/g, '').replace(/[。！？.!?…]+$/, '').toLowerCase(); }
  /** 句末位置（不含）列表：中文句末标点直接算；英文 .!? 要后接空白、下一个字不是小写、前面不是缩写或单个字母 */
  function sentenceEnds(chars) {
    const ends = [];
    for (let i = 0; i < chars.length; i++) {
      const c = chars[i];
      let j = i + 1;
      const zh = ZH_END.includes(c), en = EN_END.includes(c);
      if (!zh && !en) continue;
      while (j < chars.length && (ZH_END.includes(chars[j]) || EN_END.includes(chars[j]))) j++;
      while (j < chars.length && CLOSERS.includes(chars[j])) j++;
      if (en && !zh && !ZH_END.includes(chars[j - 1])) {
        if (j < chars.length && !/\s/.test(chars[j])) { i = j - 1; continue; }
        let k = j; while (k < chars.length && /\s/.test(chars[k])) k++;
        if (k < chars.length && /[a-z]/.test(chars[k])) { i = j - 1; continue; }
        if (c === '.') {
          let w = i - 1, word = '';
          while (w >= 0 && /[A-Za-z.]/.test(chars[w])) { word = chars[w] + word; w--; }
          const bare = word.replace(/\./g, '').toLowerCase();
          if (bare.length === 1 || ABBR.has(bare)) { i = j - 1; continue; }
        }
      }
      ends.push(j);
      i = j - 1;
    }
    return ends;
  }
  function excerpt(summary, title) {
    const s = String(summary || '').trim();
    if (!s) return {text: '', more: false};
    const k = plainKey(s);
    if (k && k === plainKey(title)) return {text: '', more: false};
    const chars = [...s];
    if (chars.length <= EXCERPT_MAX) return {text: s, more: false};
    const fit = sentenceEnds(chars).filter(e => e <= EXCERPT_MAX && e < chars.length);
    let out;
    if (fit.length) {
      out = chars.slice(0, fit[fit.length - 1]).join('').trim();
    } else {
      // 第一句就超过上限：在逗号一类停顿处收住；没有停顿就在空格处；都没有才硬截
      const head = chars.slice(0, EXCERPT_MAX);
      let cut = -1;
      for (let i = head.length - 1; i > 0 && cut < 0; i--) {
        if ('，、；：,;:\n'.includes(head[i])) cut = i;
      }
      if (cut < 0) for (let i = head.length - 1; i > 0 && cut < 0; i--) if (/\s/.test(head[i])) cut = i;
      out = head.slice(0, cut > 0 ? cut : head.length).join('').trim() + '…';
    }
    return {text: out, more: true};
  }
  function articleBlocks(item, d) {
    return d.blocks || ((d.bodyPending || (isWebNews(item) && d.translated)) ? null : item.blocks);
  }
  // JS 的 \s 不含 Unicode White_Space 中的 U+0085（NEL）。
  const COUNT_SPACE = /[\s\u0085]/g;
  function visibleLength(text) { return [...String(text == null ? '' : text).replace(COUNT_SPACE, '')].length; }
  function articleLength(title, parts) {
    const texts = parts.filter(text => typeof text === 'string' && /[^\s\u0085]/.test(text));
    if (!texts.length) return null;
    const norm = text => text.replace(/[【】\s\u0085]/g, '');
    const first = texts[0].replace(/^[\s\u0085]+/, '');
    const newline = first.indexOf('\n');
    const heading = newline < 0 ? first : first.slice(0, newline);
    const bracketed = first.match(/^【([^】]+)】/);
    if (norm(title) && norm(title) === norm(heading)) {
      texts[0] = newline < 0 ? '' : first.slice(newline + 1);
    } else if (bracketed && norm(title) === norm(bracketed[1])) {
      texts[0] = first.slice(bracketed[0].length);
    }
    return visibleLength(title) + texts.reduce((count, text) => count + visibleLength(text), 0);
  }
  function wordCountHTML(item, d) {
    const pending = d.bodyPending && !d.blocks?.length;
    const blocks = articleBlocks(item, d);
    const parts = pending ? [d.summary] : blocks?.length ? blocks.flatMap(b => blockText(b, false)) : [d.body || d.summary];
    const count = isBareForward(item) && !pending && !blocks?.length
      ? articleLength('', [item.quote.text]) : articleLength(d.title, parts);
    if (pending && d.orig) {
      const original = item.blocks?.length ? item.blocks.flatMap(b => blockText(b, false)) : [d.orig.body || d.orig.summary];
      const originalCount = articleLength(d.orig.title, original);
      if (originalCount !== null) {
        return `<span class="word-count pending">约 ${count ?? visibleLength(d.title)} 字 · 原文约 ${originalCount} 字，译文未好</span>`;
      }
    }
    return `<span class="word-count">${count === null ? '无正文' : `${count} 字`}</span>`;
  }
  /** 新闻卡顶部通栏眉标：20px 来源首字微标（6 组莫兰迪色；平台类型只写进悬停提示）+ 来源名 + 译/重点 ｜ 右对齐时间。
   *  浏览、评论数只在详情里看；译文未好时整行下方补一行字数说明。 */
  function metaLine(item, d) {
    const p = platformOf(item);
    const name = String(item.source_name || '');
    const mark = `<span class="src-mark" data-av-tone="${sourceTone(item)}"${p ? ` title="${esc(p.label)}"` : ''} aria-hidden="true">${esc((Array.from(name.trim())[0] || '·').toUpperCase())}</span>`;
    const hl = item.highlight ? '<span class="tag hl">重点</span>' : '';
    const mt = d.translated ? `<span class="tag mt-badge" title="${esc(d.label)}">译</span>` : '';
    // 字数单独跟在眉标后面：普通字数只给读屏和详情对照，不占眉标；译文未好的说明在眉标下方单独一行
    const tkAttr = item.time_kind === 'published' || item.time_kind === 'first_seen' ? ` data-time-kind="${esc(item.time_kind)}"` : '';
    return `<div class="f-meta">${mark}<span class="src">${esc(name)}</span>${mt}${hl}<span class="when"${tkAttr}>${esc(fmtItemWhen(item))}</span></div>${wordCountHTML(item, d)}`;
  }
  /** TG 互动：表情回应 + 浏览数（都来自 t.me 公开页面；没有就不显示，不编）。
   *  列表卡的评论入口唯一归口底部互动栏，这里不再重复评论数；详情（full）里照常列出评论总数。 */
  function tgStatsHTML(item, full) {
    const tg = item.tg; if (!tg) return '';
    const rs = (tg.reactions || []).slice().sort((a, b) => b.count - a.count);
    const show = full ? rs : rs.slice(0, 3);
    const parts = show.map(r => `<span class="rx" title="${esc(r.emoji)} ${esc(r.label || r.count)}">${esc(r.emoji)}<b>${esc(r.label || fmtN(r.count))}</b></span>`);
    if (!full && rs.length > 3) parts.push(`<span class="rx more">+${rs.length - 3}</span>`);
    const views = tg.views != null ? `<span class="tv" aria-label="浏览 ${esc(tg.views_label || tg.views)}">${icon('view')}${esc(tg.views_label || fmtN(tg.views))}</span>` : '';
    const cmt = full && tg.comments_total ? `<span class="tc" aria-label="评论 ${tg.comments_total} 条">${ICO.reply}${esc(fmtN(tg.comments_total))}</span>` : '';
    if (!parts.length && !views && !cmt) return '';
    return `<div class="tg-stats${full ? ' full' : ''}">${parts.join('')}${views}${cmt}</div>`;
  }
  /** 同类事件合并（第 5 步）：主条下折叠「另有 N 个来源」，点开列出其它来源，点某一条打开它的详情 */
  function dupHTML(item) {
    const list = Array.isArray(item.merged) ? item.merged.filter(m => m && m.id &&
      (!WEB_SOURCES.has(m.source_id) || (m.chinese_release === true && (chineseText(m.title_zh || m.title) || repoTitle(m))))) : [];
    if (!list.length) return '';
    // 按 source_id 数来源（同名不同号的来源分开数）；只是同来源同链接的折叠不算「来源」
    const others = new Set(list.map(m => m.source_id || m.source_name).filter(n => n && n !== (item.source_id || item.source_name)));
    const label = others.size ? `另有 ${others.size} 个来源` : `另有 ${list.length} 条相同链接`;
    const rows = list.map(m => `<button type="button" class="dup-row" data-dup-id="${esc(m.id)}"><span class="src">${esc(m.source_name || m.source_id || '')}</span><span class="t">${esc(m.title_zh || m.title || '')}</span></button>`).join('');
    return `<div class="dup" data-dup><button type="button" class="dup-btn" data-dup-toggle aria-expanded="false">${label}</button><div class="dup-list" hidden>${rows}</div></div>`;
  }
  function isBareForward(item) { return !!(item.quote && item.quote.kind === 'forward' && !String(item.summary || '').trim() && !String(item.body || '').trim()); }
  function cardActionButtonsHTML() {
    return `<div class="act-group-r"><button type="button" class="act-btn act-fav" data-card-fav aria-label="收藏" aria-pressed="false">${icon('fav')}</button><button type="button" class="act-btn act-share" data-card-share aria-label="分享">${icon('share')}</button></div>`;
  }
  function feedRowHTML(item, opts) {
    const d = display(item);
    const chSlug = item.channel || '';
    const chKey = channelIconKey(chSlug || 'news');
    const cfg = opts && typeof opts === 'object' ? opts : null;
    const rankNum = cfg && Number.isInteger(cfg.rank) && cfg.rank > 0 ? cfg.rank : 0;
    const rankStr = rankNum ? String(rankNum).padStart(2, '0') : '';
    const variant = cfg && ['lead', 'card', 'row'].includes(cfg.variant) ? cfg.variant : '';
    const rawHead = metaLine(item, d);
    const head = rankStr ? rawHead.replace('<div class="f-meta">', `<div class="f-meta"><span class="sg-no" aria-hidden="true">${rankStr}</span>`) : rawHead;
    let body;
    if (isBareForward(item)) {
      body = `<div class="fwd-tag">转发</div>${quoteCardHTML(item, false)}${dupHTML(item)}`;
    } else {
      const ex = excerpt(d.summary, d.title);
      const sum = ex.text ? `<p class="sum">${esc(ex.text)}${ex.more ? ' <span class="more">继续读 ›</span>' : ''}</p>` :
        (item.quote || thumbOk(item.image) || d.summary.trim() ? '' : `<p class="sum none">${NO_SUMMARY}</p>`);
      body = `<h3>${esc(d.title)}</h3>${sum}${quoteCardHTML(item, false)}${dupHTML(item)}`;
    }
    const varCls = variant === 'lead'
      ? (leadImageOk(item.image) ? ' is-lead has-lead-img' : ' is-lead lead-typographic')
      : variant === 'card' ? ' is-grid-card' : variant === 'row' ? ' is-num-row' : '';
    const rankAttr = rankStr ? ` data-rank="${rankStr}"` : '';
    if (thumbOk(item.image)) {
      // 视频：能内播的是 type video；只有封面时采集端记成 image 并标 video_unavailable，两种都标「视频」
      const tg = item.tg || {}, media = Array.isArray(tg.media) ? tg.media : [];
      const video = !!(tg.video_unavailable || media.some(m => m && m.type === 'video'));
      const badge = video ? '<span class="vid-badge">视频</span>' : '';
      const im = item.image, size = imageSize(im);
      const zoomAttr = variant === 'lead' ? '' : ` data-zoom="${esc(im.url)}"`;
      const img = `<img src="${esc(im.url)}" alt=""${size ? ` width="${size[0]}" height="${size[1]}"` : ''} loading="lazy" decoding="async"${zoomAttr}>`;
      return `<article class="feed-row${varCls}" data-id="${esc(item.id)}" data-ch="${esc(chKey)}"${rankAttr}>${head}<div class="f-body"><div class="f-main">${body}</div><div class="thumb${video ? ' video' : ''}${tinyImage(im) ? ' tiny' : ''}">${img}${badge}</div></div></article>`;
    }
    return `<article class="feed-row noimg${varCls}" data-id="${esc(item.id)}" data-ch="${esc(chKey)}"${rankAttr}>${head}<div class="f-main">${body}</div></article>`;
  }
  /** 瑞士锐报首屏高对比简报黑/浅块（数据来自 brief/index.json 与可选当日 briefDoc） */
  function swissBriefCardHTML(index, doc) {
    if (!index || typeof index !== 'object' || index.schema !== 'rebang.brief-index/1' || !index.latest) return '';
    const latest = index.latest;
    const lead = String((doc && doc.overview) || latest.short_lead || '').trim();
    if (!lead) return '';
    const mins = Number(latest.read_minutes || (doc && doc.read_minutes)) || 3;
    const dateStr = typeof latest.date === 'string' && latest.date ? fmtDay(latest.date + 'T00:00:00+08:00') : '';
    const today = typeof index.today === 'string' ? index.today : '';
    const degraded = Boolean(index.degraded || (today && latest.date && latest.date !== today));
    const kMeta = [dateStr, `${mins} 分钟`, degraded ? '06:00 后换新' : '今日已更新'].filter(Boolean).join(' · ');
    const rawGroups = (doc && Array.isArray(doc.groups) && doc.groups.map(g => g && g.name).filter(Boolean))
      || (Array.isArray(latest.group_names) ? latest.group_names.filter(Boolean) : []);
    const grid = rawGroups.length
      ? `<div class="sg-brief-grid">${rawGroups.slice(0, 4).map((g, i) => `<div><i>${String(i + 1).padStart(2, '0')}</i>${esc(g)}</div>`).join('')}</div>`
      : '';
    return `<button type="button" class="sg-brief" id="sgBriefBlock" data-sg-brief-open aria-label="阅读每日简报"><div class="sg-brief-k">简报<span>${esc(kMeta)}</span></div><h3 class="sg-brief-lead">${esc(lead)}</h3>${grid}</button>`;
  }
  function isValidFinanceTable(table) {
    if (!table || typeof table !== 'object') return false;
    const {caption, columns, rows, note} = table;
    return typeof caption === 'string' && typeof note === 'string'
      && Array.isArray(columns) && columns.length >= 2 && columns.every(t => typeof t === 'string')
      && Array.isArray(rows) && rows.length > 0 && rows.every(row =>
        Array.isArray(row) && row.length === columns.length && row.every(cell =>
          cell && typeof cell.text === 'string' && typeof cell.header === 'boolean'));
  }
  function financeTableHTML(table, index) {
    if (!isValidFinanceTable(table)) return '';
    const {caption, columns, rows, note} = table;
    const id = `b-table-${index}`;
    const captionHTML = caption ? `<caption>${esc(caption)}</caption>` : '';
    const heads = columns.map((text, col) => `<th id="${id}-c${col}" scope="col">${esc(text)}</th>`).join('');
    const body = rows.map((row, rowIndex) => {
      const rowId = `${id}-r${rowIndex}`;
      const rowHeaders = row.flatMap((cell, col) => cell.header ? [`${rowId}-c${col}`] : []);
      const cells = row.map((cell, col) => {
        const text = esc(cell.text);
        if (cell.header) return `<th id="${rowId}-c${col}" scope="row" headers="${id}-c${col}">${text}</th>`;
        return `<td headers="${[`${id}-c${col}`, ...rowHeaders].join(' ')}">${text}</td>`;
      }).join('');
      return `<tr>${cells}</tr>`;
    }).join('');
    const noteId = `${id}-note`;
    const description = note ? ` aria-describedby="${noteId}"` : '';
    const footnote = note ? `<figcaption id="${noteId}">${esc(note)}</figcaption>` : '';
    return `<figure class="b-table"><div class="b-table-scroll" role="region" aria-label="${esc(caption || '财经表格')}" tabindex="0"><table${description}>${captionHTML}<thead><tr>${heads}</tr></thead><tbody>${body}</tbody></table></div>${footnote}</figure>`;
  }

  /** 正文展示层无损去噪与降噪样式纯函数（不改底层存储数据，严守防误杀边界）。 */
  const BREADCRUMB_RE = /^(?:世界|亚洲|中国|国际|商业|财经|科技|数码|政治|社会|体育|文化|娱乐|观点|评论|专题|快讯|新闻|首页|移动端|可穿戴设备与健康|通用技术|音频|优惠|评测|World|Asia|China|Business|Tech|Technology|Science|Politics|Markets|News|Home|Singapore|Europe|US|UK|Africa|Americas|Middle East|Mobile|Deals|Audio|Reviews)$/i;
  const NOISE_LINE_RE = /^(?:↓\s*下载图片|下载图片|Download image|广告|Advertisement|Sponsored)$/i;
  const REL_UPDATE_TIME_RE = /^(?:(?:更新于|发布于|编辑于)\s*)?\d+\s*(?:秒|分钟|小时|天)前(?:更新|发布)?$|^(?:刚刚|刚才)更新$|^Updated\s+\d+\s*(?:sec(?:ond)?s?|min(?:ute)?s?|hours?|days?)\s+ago$/i;
  const BYLINE_PREFIX_RE = /^(?:作者[：:]|文[／/]|撰文[：:]|记者[：:]|编译[：:]|By\s+)/i;
  const REPORTER_TITLE_RE = /^(?:(?:BBC|CNN|CNA|DW|NPR|路透社|法新社|美联社|中央社)(?:驻[\u4e00-\u9fff]{1,6})?记者|[\u4e00-\u9fffA-Za-z·]{1,10}(?:特派记者|特约记者|驻外记者|记者|通讯员|特派员))$/;
  const CAPTION_PREFIX_RE = /^(?:图片来源[：:]?|图片说明[：:]?|图源[：:]?|图说[：:]?|摄影[：:]?|资料图[：:]?|示意图[：:]?|图[：:/]|▲\s*|Image source\b|Image caption\b|Photo(?:\s+by)?[：:\s]|Credit[：:\s]|[（(](?:资料照片|资料图|图[：:]|图片|法新社|路透社|美联社|中央社)|【图[：:])/i;
  const CAPTION_SUFFIX_RE = /(?:[（(](?:资料照|资料照片|资料图|图|法新社|路透社|美联社|中央社|欧新社|新华社)[）)]|\/\s*(?:Reuters|AFP|Getty Images|BBC|AP|CNA))$/i;
  const RELATED_TOPICS_HEAD_RE = /^(?:相关话题|相关主题|话题标签|Related topics|Topics)$/i;
  const ORPHAN_MORE_HEAD_RE = /^(?:更多相关报道|更多报道|相关阅读|延伸阅读|More on this story|Related stories|More from .+)$/i;

  function isSubstantiveBlock(b) {
    if (!b || typeof b !== 'object') return false;
    if (b.type === 'img') return !b.missing && Boolean(b.src);
    if (b.type === 'ul' || b.type === 'ol') return Array.isArray(b.items) && b.items.some(t => visibleLength(t) > 0);
    if (b.type === 'topics') return Array.isArray(b.items) && b.items.length > 0;
    if (['p', 'h', 'quote', 'pre'].includes(b.type)) return visibleLength(b.text) > 0;
    return false;
  }

  function isTitleMatch(text, titleKey) {
    if (!titleKey) return false;
    const k = plainKey(text);
    if (!k) return false;
    if (k === titleKey) return true;
    return titleKey.length >= 10 && k.length >= 10 && Math.abs(k.length - titleKey.length) <= 2 && (k.includes(titleKey) || titleKey.includes(k));
  }

  function isCaptionParagraph(text, prevIsImg) {
    const trimmed = String(text || '').trim();
    if (!trimmed) return false;
    const vlen = visibleLength(trimmed);
    if (vlen > 120) return false;
    if (CAPTION_PREFIX_RE.test(trimmed)) return true;
    if (prevIsImg && vlen <= 90) {
      if (CAPTION_SUFFIX_RE.test(trimmed)) return true;
      if (/^(?:Getty Images|Reuters|AFP|AP Photo|BBC|CNA|中央社|法新社|路透社|美联社)\b/i.test(trimmed) && vlen <= 48) return true;
    }
    return false;
  }

  function isLeadingMetaLine(text) {
    const trimmed = String(text || '').trim();
    if (!trimmed) return false;
    const vlen = visibleLength(trimmed);
    if (vlen > 48) return false;
    if (BYLINE_PREFIX_RE.test(trimmed)) {
      // 含多个完整中文句子不视为署名行，避免误伤正文
      if (/[。！？].+[。！？]/.test(trimmed)) return false;
      return true;
    }
    if (vlen <= 18 && !/[。！？.!?，,]/.test(trimmed) && REPORTER_TITLE_RE.test(trimmed)) return true;
    return false;
  }

  /** 在展示层清洗/去重前为原始正文块标注文本槽号（与后端 _block_texts 1:1 对齐：列表按项计数，图/分隔线/财经表不占槽）。 */
  function annotateBlockTextSlots(blocks, {financeTables = false} = {}) {
    if (!Array.isArray(blocks) || !blocks.length) return [];
    const out = [];
    let cursor = 0;
    for (const b of blocks) {
      if (!b || typeof b !== 'object') continue;
      if (b.type === 'p' || b.type === 'h' || b.type === 'quote') {
        out.push({...b, _origSlot: cursor});
        cursor += 1;
      } else if (b.type === 'pre') {
        if (financeTables && isValidFinanceTable(b.table)) {
          out.push({...b});
        } else {
          out.push({...b, _origSlot: cursor});
          cursor += 1;
        }
      } else if ((b.type === 'ul' || b.type === 'ol') && Array.isArray(b.items)) {
        out.push({...b, _origSlot: cursor, _origSlotCount: b.items.length});
        cursor += b.items.length;
      } else {
        out.push({...b});
      }
    }
    return out;
  }

  function prepareDisplayBlocks(blocks, {title = '', summary = ''} = {}) {
    if (!Array.isArray(blocks) || !blocks.length) return [];
    const titleKey = plainKey(title);
    const summaryKey = plainKey(summary);
    const raw = blocks.filter(Boolean);
    if (!raw.length) return [];

    // 预统计真实段落数，严防把唯一正文删空
    const totalTextBlocks = raw.filter(b => b && ['p', 'quote', 'ul', 'ol', 'pre'].includes(b.type) && isSubstantiveBlock(b)).length;
    const out = [];
    let droppedTitle = false;
    let bodySeen = 0;

    for (let i = 0; i < raw.length; i++) {
      const b = raw[i];
      const text = typeof b.text === 'string' ? b.text.trim() : '';
      const vlen = visibleLength(text);

      // 全局短噪音行（↓ 下载图片 / 广告）
      if (b.type === 'p' && vlen <= 20 && NOISE_LINE_RE.test(text)) continue;

      // 文首前 4 块重复清洗
      if (i < 4) {
        if ((b.type === 'h' || b.type === 'p') && isTitleMatch(text, titleKey)) {
          droppedTitle = true;
          continue;
        }
        if (bodySeen === 0 && (b.type === 'p' || b.type === 'h') && vlen <= 12 && !/[。！？.!?]/.test(text) && BREADCRUMB_RE.test(text)) {
          continue;
        }
        if (b.type === 'p' && summaryKey && summaryKey.length >= 12 && plainKey(text) === summaryKey && totalTextBlocks >= 2) {
          // 仅在紧跟重复标题、或后续块仍有相同导语/足够正文时去掉冗余摘要块
          const hasDupLater = raw.slice(i + 1, i + 5).some(nb => nb && nb.type === 'p' && plainKey(nb.text) === summaryKey);
          if (droppedTitle || hasDupLater) continue;
        }
      }

      // 文首前 6 块过时抓取相对时间与署名降噪
      if (i < 6 && bodySeen < 2 && b.type === 'p') {
        if (vlen <= 30 && REL_UPDATE_TIME_RE.test(text)) continue;
        if (isLeadingMetaLine(text)) {
          out.push({...b, _role: 'meta'});
          continue;
        }
      }

      // 相邻重复配图（含同资源不同尺寸参数 / 明暗主题双图）展示层去重，保留带描述的 alt
      const prev = out.length ? out[out.length - 1] : null;
      if (b.type === 'img' && !b.missing && prev && prev.type === 'img' && !prev.missing && areConsecutiveDuplicateImages(prev.src, b.src)) {
        if (!prev.alt && b.alt) prev.alt = b.alt;
        continue;
      }

      // 图注 / 图片来源降噪样式
      const prevIsImg = Boolean(prev && (prev.type === 'img' || (prev.type === 'p' && prev._role === 'caption')));
      if (b.type === 'p' && isCaptionParagraph(text, prevIsImg)) {
        out.push({...b, _role: 'caption'});
        continue;
      }

      if (b.type === 'p' && vlen >= 24) bodySeen++;
      else if (['quote', 'ul', 'ol', 'pre'].includes(b.type) && isSubstantiveBlock(b)) bodySeen++;
      out.push({...b});
    }

    // 文末区域（最多回看最后 8 块）：隐藏孤立「更多相关报道」、将「相关话题」芯片化
    if (out.length >= 2) {
      // 先去掉末尾孤立「更多相关报道」标题（后无实质内容）
      while (out.length >= 2) {
        const last = out[out.length - 1];
        const ltxt = typeof last.text === 'string' ? last.text.trim() : '';
        if ((last.type === 'h' || last.type === 'p') && visibleLength(ltxt) <= 32 && ORPHAN_MORE_HEAD_RE.test(ltxt)) {
          out.pop();
        } else {
          break;
        }
      }
      const scanStart = Math.max(1, out.length - 8);
      for (let i = out.length - 1; i >= scanStart; i--) {
        const cur = out[i];
        const ctxt = typeof cur.text === 'string' ? cur.text.trim() : '';
        if ((cur.type === 'h' || cur.type === 'p') && visibleLength(ctxt) <= 24 && RELATED_TOPICS_HEAD_RE.test(ctxt)) {
          const tail = out.slice(i + 1);
          const topics = [];
          let validTail = tail.length > 0;
          for (const tb of tail) {
            if (tb.type === 'ul' || tb.type === 'ol') {
              const items = (tb.items || []).map(x => String(x || '').replace(/^[·•\-–—#]\s*/, '').trim()).filter(Boolean);
              if (!items.length || items.some(x => visibleLength(x) > 30)) { validTail = false; break; }
              topics.push(...items);
            } else if (tb.type === 'p') {
              const cleaned = String(tb.text || '').replace(/^[·•\-–—#]\s*/, '').trim();
              if (!cleaned || visibleLength(cleaned) > 30 || /[。！？]/.test(cleaned)) { validTail = false; break; }
              topics.push(cleaned);
            } else {
              validTail = false;
              break;
            }
          }
          if (validTail && topics.length) {
            out.splice(i, out.length - i, {type: 'topics', label: '相关话题', items: topics});
            break;
          }
        }
      }
      // 再次剥离紧跟在相关话题之前的孤立「更多相关报道」
      if (out.length >= 2) {
        const last = out[out.length - 1];
        const ltxt = typeof last.text === 'string' ? last.text.trim() : '';
        if ((last.type === 'h' || last.type === 'p') && visibleLength(ltxt) <= 32 && ORPHAN_MORE_HEAD_RE.test(ltxt)) {
          out.pop();
        }
      }
    }

    // 最终兜底保护：绝不把整篇正文删空
    if (!out.some(isSubstantiveBlock)) return raw.map(b => ({...b}));
    return out;
  }

  function prepareDisplayParagraphs(text, {title = '', summary = ''} = {}) {
    const lines = String(text || '').replace(/\r\n?/g, '\n').split(/\n+/).map(x => x.trim()).filter(Boolean);
    if (!lines.length) return [];
    const blocks = lines.map(t => ({type: 'p', text: t}));
    return prepareDisplayBlocks(blocks, {title, summary});
  }

  function renderDisplayParagraphs(text, {title = '', summary = '', links = false} = {}) {
    const cleaned = prepareDisplayParagraphs(text, {title, summary});
    if (!cleaned.length) return '';
    const txt = links ? linkify : esc;
    return cleaned.map(b => {
      if (!b) return '';
      if (b.type === 'topics' && Array.isArray(b.items) && b.items.length) {
        return `<div class="b-topics" aria-label="相关话题"><span class="b-topics-lbl">${esc(b.label || '相关话题')}</span>${b.items.map(t => `<span class="b-topic-chip">${esc(t)}</span>`).join('')}</div>`;
      }
      if (b.type === 'p') {
        if (b._role === 'caption') return `<p class="b-caption">${txt(b.text)}</p>`;
        if (b._role === 'meta') return `<p class="b-meta-line">${txt(b.text)}</p>`;
        return `<p>${txt(b.text)}</p>`;
      }
      return '';
    }).join('');
  }

  function normalizeCodeLang(lang) {
    if (typeof lang !== 'string') return '';
    const cleaned = lang.trim().toLowerCase().replace(/^language-/, '');
    if (!cleaned || cleaned.length > 24) return '';
    return /^[a-z0-9_+#.-]+$/.test(cleaned) ? cleaned : '';
  }
  function preBlockHTML(b) {
    const lang = normalizeCodeLang(b && b.lang);
    const codeText = typeof (b && b.text) === 'string' ? b.text : '';
    const slotAttr = Number.isInteger(b && b._origSlot) && b._origSlot >= 0 ? ` data-orig-slot="${b._origSlot}"` : '';
    const langTag = lang ? `<span class="b-code-lang" data-code-lang="${esc(lang)}">${esc(lang)}</span>` : '';
    const aria = lang ? `复制 ${lang} 代码` : '复制代码';
    return `<div class="b-code" data-code-block${slotAttr}><div class="b-code-head">${langTag}<button type="button" class="b-code-copy" data-copy-code aria-label="${esc(aria)}">${icon('copy')}<span>复制</span></button></div><pre class="b-pre"${lang ? ` data-lang="${esc(lang)}"` : ''}><code>${esc(codeText)}</code></pre></div>`;
  }

  /** 正文块（公众号/博客）：严格按原文顺序；没存下的公众号图如实说，不顶替 */
  function blocksHTML(blocks, links = false, financeTables = false) {
    const txt = links ? linkify : esc;
    return (blocks || []).map((b, index) => {
      if (!b) return '';
      const hasSlot = Number.isInteger(b._origSlot) && b._origSlot >= 0;
      const slotAttr = hasSlot ? ` data-orig-slot="${b._origSlot}"` : '';
      if (b.type === 'p') {
        if (b._role === 'caption') return `<p class="b-caption"${slotAttr}>${txt(b.text)}</p>`;
        if (b._role === 'meta') return `<p class="b-meta-line"${slotAttr}>${txt(b.text)}</p>`;
        return `<p class="b-p"${slotAttr}>${txt(b.text)}</p>`;
      }
      if (b.type === 'h') {
        const level = Number.isInteger(b.level) && b.level >= 1 && b.level <= 6 ? b.level : 2;
        if (hasSlot) return `<h${level} class="b-h l${level}" data-orig-slot="${b._origSlot}">${esc(b.text)}</h${level}>`;
        return `<h${level} class="b-h l${level}">${esc(b.text)}</h${level}>`;
      }
      if (b.type === 'quote') return `<blockquote class="b-q"${slotAttr}>${txt(b.text)}</blockquote>`;
      if (b.type === 'pre') {
        const table = financeTables ? financeTableHTML(b.table, index) : '';
        return table || preBlockHTML(b);
      }
      if (b.type === 'hr') return '<hr class="b-hr">';
      if (b.type === 'ul' || b.type === 'ol') {
        return `<${b.type} class="b-list">${(b.items || []).map((t, j) => `<li${hasSlot ? ` data-orig-slot="${b._origSlot + j}"` : ''}>${txt(t)}</li>`).join('')}</${b.type}>`;
      }
      if (b.type === 'topics' && Array.isArray(b.items) && b.items.length) {
        return `<div class="b-topics" aria-label="相关话题"><span class="b-topics-lbl">${esc(b.label || '相关话题')}</span>${b.items.map(t => `<span class="b-topic-chip">${esc(t)}</span>`).join('')}</div>`;
      }
      if (b.type === 'img') {
        if (b.missing) return '<div class="b-img-missing" data-img-missing>这张图没存下来，点下方「打开原文」看。</div>';
        const dims = b.width && b.height ? ` width="${esc(b.width)}" height="${esc(b.height)}"` : '';
        return `<figure class="b-img"><img src="${esc(b.src)}" alt="${esc(b.alt || '')}" loading="lazy" decoding="async"${dims} data-zoom="${esc(b.src)}"></figure>`;
      }
      return '';
    }).join('');
  }
  function heroHTML(item) {
    const d = display(item);
    const ex = excerpt(d.summary, d.title);
    const kicker = item.highlight ? '<span class="hero-kicker">重点</span>' : '';
    const when = fmtItemWhen(item);
    const tkAttr = item.time_kind === 'published' || item.time_kind === 'first_seen' ? ` data-time-kind="${esc(item.time_kind)}"` : '';
    const sum = ex.text ? `<p class="hero-sum">${esc(ex.text)}</p>` : '';
    return `<article class="hero" data-id="${esc(item.id)}"><div class="hero-media" data-src="${esc(item.source_name || '')}"><img src="${esc(item.image.url)}" alt="" data-zoom="${esc(item.image.url)}"></div><div class="cap">${kicker}<div class="src">${esc(item.source_name)}${d.translated ? ' · ' + esc(d.label) : ''}</div><h3>${esc(d.title)}</h3>${sum}<div class="hero-foot"><span class="hero-src">${esc(item.source_name)}</span>${when ? `<span class="hero-when"${tkAttr}>${esc(when)}</span>` : ''}${wordCountHTML(item, d)}</div>${dupHTML(item)}</div></article>`;
  }
  function bannerHTML(slug, items) {
    if (!items || !items.length) return '';
    const slides = items.map(it => `<div class="banner-slide">${heroHTML(it)}</div>`).join('');
    return `<div class="banner-wrap" data-ch="${esc(slug)}"><div class="banner-rail" data-ch="${esc(slug)}">${slides}</div><div class="banner-pager" aria-label="第 1 屏，共 ${items.length} 条">1 / ${items.length}</div></div>`;
  }
  function hotLabel(entry) {
    if (entry.pinned) return '<span class="lbl pin">置顶</span>';
    if (entry.hot_label) return `<span class="lbl">${esc(entry.hot_label)}</span>`;
    if (entry.hot_score) return `<span class="lbl">${esc(fmtN(entry.hot_score))}</span>`;
    return '<span class="lbl"></span>';
  }
  /** 热搜家的短名：「百度热搜」→「百度」，「B 站热搜」→「B站」 */
  function hotShort(name) { return String(name || '').replace(/热搜|热榜/g, '').replace(/\s+/g, ''); }
  /** 热搜块（v16）：吸顶的「日期 + 三家分段」，下面是这家的榜单。status≠ok 的家显示「暂时取不到」；默认显示前 limit 条。
   *  opts.dates：日期一行的 HTML（放进吸顶区）；opts.note：替换默认的「百度 · 抓取于…」说明 */
  function hotsearchHTML(payload, activeId, expanded, limit = 10, opts = {}) {
    const providers = (payload && payload.providers) || [];
    if (!providers.length) return '';
    const active = providers.find(p => p.id === activeId) || providers.find(p => p.status === 'ok') || providers[0];
    const tabs = providers.map(p => {
      const n = p.status === 'ok' && (p.items || []).length ? `${p.items.length} 条` : '暂时取不到';
      return `<button type="button" role="tab" data-hot="${esc(p.id)}" aria-selected="${p.id === active.id}" class="${p.id === active.id ? 'on' : ''}${p.status === 'ok' ? '' : ' bad'}">${platformIcon(p.id, 18)}<b>${esc(hotShort(p.name))}</b><small>${esc(n)}</small></button>`;
    }).join('');
    let body;
    if (active.status !== 'ok' || !(active.items || []).length) {
      body = `<p class="hot-empty" data-state="${esc(active.status)}">${esc(active.name)}${HOT_FAIL}</p>`;
    } else {
      const rows = expanded ? active.items : active.items.slice(0, limit);
      body = `<ol class="hot-list">${rows.map(e => `<li><a href="${esc(e.url)}" target="_blank" rel="noopener"><span class="rk${e.pinned ? ' pin-rk' : ` ${shClass(String(e.rank))}${Number(e.rank) <= 3 ? ' hi' : ''}`}"${e.pinned ? ' aria-label="置顶"' : ''}>${e.pinned ? icon('top') : esc(e.rank)}</span><span class="t">${esc(e.title)}</span>${hotLabel(e)}</a></li>`).join('')}</ol>` +
        (active.items.length > limit ? `<button type="button" class="hot-more" data-hot-more="${expanded ? 0 : 1}">${expanded ? '收起' : `展开全部 ${active.items.length} 条`}</button>` : '');
    }
    const note = opts.note != null ? opts.note : (active.fetched_at ? `${hotShort(active.name)} · 抓取于 ${fmtWhen(active.fetched_at)}` : '');
    return `<section class="hot" aria-label="热搜"><div class="hot-top">${opts.dates || ''}<div class="hot-tabs" role="tablist">${tabs}<span class="tab-indicator" data-tab-indicator aria-hidden="true"></span></div></div>${note ? `<p class="hot-note">${esc(note)}</p>` : ''}${body}</section>`;
  }
  /** 全站功能图标：v2 内联 Lucide 线性图标（24×24、stroke-width="1.6"、round 端点，零外部 CDN 依赖）。 */
  const ICON_PATHS = {
    channel: '<path d="M4 22h16a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v16a2 2 0 0 1-2 2Zm0 0a2 2 0 0 1-2-2v-9c0-1.1.9-2 2-2h2"/><path d="M18 14h-8"/><path d="M15 18h-5"/><path d="M10 6h8v4h-8V6Z"/>',
    blogger: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    brief: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
    hot: '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
    fav: '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>',
    health: '<path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/><path d="M3.22 12H9.5l.5-1 2 4.5 2-7 1.5 3.5h5.27"/>',
    refresh: '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
    search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    more: '<circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/>',
    close: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    back: '<path d="m12 19-7-7 7-7"/><path d="M19 12H5"/>',
    left: '<path d="m15 18-6-6 6-6"/>',
    right: '<path d="m9 18 6-6-6-6"/>',
    down: '<path d="m6 9 6 6 6-6"/>',
    world: '<circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/>',
    fin: '<polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/><polyline points="16 7 22 7 22 13"/>',
    ai: '<rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9" rx="1"/><path d="M15 2v2"/><path d="M15 20v2"/><path d="M2 15h2"/><path d="M2 9h2"/><path d="M20 15h2"/><path d="M20 9h2"/><path d="M9 2v2"/><path d="M9 20v2"/>',
    digital: '<rect width="14" height="20" x="5" y="2" rx="2" ry="2"/><path d="M12 18h.01"/>',
    tools: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
    share: '<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" x2="15.42" y1="13.51" y2="17.49"/><line x1="15.41" x2="8.59" y1="6.51" y2="10.49"/>',
    link: '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
    ulink: '<path d="M9 17H7A5 5 0 0 1 7 7h2"/><path d="M15 7h2a5 5 0 1 1 0 10h-2"/><line x1="8" x2="16" y1="12" y2="12"/>',
    copy: '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
    comment: '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>',
    repost: '<path d="m2 9 3-3 3 3"/><path d="M13 18H7a2 2 0 0 1-2-2V6"/><path d="m22 15-3 3-3-3"/><path d="M11 6h6a2 2 0 0 1 2 2v10"/>',
    like: '<path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/>',
    view: '<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>',
    play: '<circle cx="12" cy="12" r="10"/><polygon points="10 8 16 12 10 16 10 8"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    filter: '<line x1="21" x2="14" y1="4" y2="4"/><line x1="10" x2="3" y1="4" y2="4"/><line x1="21" x2="12" y1="12" y2="12"/><line x1="8" x2="3" y1="12" y2="12"/><line x1="21" x2="16" y1="20" y2="20"/><line x1="12" x2="3" y1="20" y2="20"/><line x1="14" x2="14" y1="2" y2="6"/><line x1="8" x2="8" y1="10" y2="14"/><line x1="16" x2="16" y1="18" y2="22"/>',
    rows: '<line x1="8" x2="21" y1="6" y2="6"/><line x1="8" x2="21" y1="12" y2="12"/><line x1="8" x2="21" y1="18" y2="18"/><line x1="3" x2="3.01" y1="6" y2="6"/><line x1="3" x2="3.01" y1="12" y2="12"/><line x1="3" x2="3.01" y1="18" y2="18"/>',
    cols: '<rect width="7" height="7" x="3" y="3" rx="1"/><rect width="7" height="7" x="14" y="3" rx="1"/><rect width="7" height="7" x="14" y="14" rx="1"/><rect width="7" height="7" x="3" y="14" rx="1"/>',
    top: '<path d="M5 3h14"/><path d="m18 13-6-6-6 6"/><path d="M12 7v14"/>',
    history: '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
    clear: '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/>',
    calendar: '<path d="M8 2v4"/><path d="M16 2v4"/><rect width="18" height="18" x="3" y="4" rx="2"/><path d="M3 10h18"/>',
    ok: '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
    warn: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    fail: '<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>',
    settings: '<line x1="21" x2="14" y1="4" y2="4"/><line x1="10" x2="3" y1="4" y2="4"/><line x1="21" x2="12" y1="12" y2="12"/><line x1="8" x2="3" y1="12" y2="12"/><line x1="21" x2="16" y1="20" y2="20"/><line x1="12" x2="3" y1="20" y2="20"/><line x1="14" x2="14" y1="2" y2="6"/><line x1="8" x2="8" y1="10" y2="14"/><line x1="16" x2="16" y1="18" y2="22"/>',
    all: '<rect width="7" height="7" x="3" y="3" rx="1"/><rect width="7" height="7" x="14" y="3" rx="1"/><rect width="7" height="7" x="14" y="14" rx="1"/><rect width="7" height="7" x="3" y="14" rx="1"/>',
    moon: '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>',
    sepia: '<path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/>',
    system: '<rect width="20" height="14" x="2" y="3" rx="2"/><line x1="8" x2="16" y1="21" y2="21"/><line x1="12" x2="12" y1="17" y2="21"/>',
    panelLeft: '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/><path d="m16 15-3-3 3-3"/>',
    panelOpen: '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/><path d="m14 9 3 3-3 3"/>',
    checkAll: '<path d="M18 6 7 17l-5-5"/><path d="m22 10-7.5 7.5L13 16"/>',
    menu: '<line x1="4" x2="20" y1="6" y2="6"/><line x1="4" x2="20" y1="12" y2="12"/><line x1="4" x2="20" y1="18" y2="18"/>',
    coffee: '<path d="M10 2v2"/><path d="M14 2v2"/><path d="M16 8a1 1 0 0 1 1 1v8a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4V9a1 1 0 0 1 1-1h14a4 4 0 1 1 0 8h-1"/><path d="M6 2v2"/>',
    arrowRight: '<path d="M5 12h14"/><path d="m12 5 7 7-7 7"/>',
    maximize: '<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" x2="14" y1="3" y2="10"/><line x1="3" x2="10" y1="21" y2="14"/>',
    minimize: '<polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" x2="21" y1="10" y2="3"/><line x1="3" x2="10" y1="21" y2="14"/>',
    keyboard: '<rect width="20" height="16" x="2" y="4" rx="2"/><path d="M6 8h.01"/><path d="M10 8h.01"/><path d="M14 8h.01"/><path d="M18 8h.01"/><path d="M8 12h.01"/><path d="M12 12h.01"/><path d="M16 12h.01"/><path d="M7 16h10"/>',
    lhCompact: '<line x1="5" x2="19" y1="8" y2="8"/><line x1="5" x2="19" y1="12" y2="12"/><line x1="5" x2="19" y1="16" y2="16"/>',
    lhNormal: '<line x1="5" x2="19" y1="6" y2="6"/><line x1="5" x2="19" y1="12" y2="12"/><line x1="5" x2="19" y1="18" y2="18"/>',
    lhLoose: '<line x1="5" x2="19" y1="4" y2="4"/><line x1="5" x2="19" y1="12" y2="12"/><line x1="5" x2="19" y1="20" y2="20"/>',
  };
  function icon(name, attrs = '', cls = '') {
    const paths = own(ICON_PATHS, name) ? ICON_PATHS[name] : '';
    if (!paths) return '';
    return `<svg class="ico ico-${name}${cls ? ' ' + esc(cls) : ''}"${attrs ? ' ' + attrs : ''} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
  }
  const ICO = {
    reply: icon('comment'),
    repost: icon('repost'),
    like: icon('like'),
    play: icon('play'),
    check: icon('check')
  };
  function fmtDur(ms) {
    const t = Math.round(Number(ms) / 1000);
    if (!Number.isFinite(t) || t <= 0) return '';
    if (t >= 3600) {
      const h = Math.floor(t / 3600);
      const m = Math.floor((t % 3600) / 60);
      const s = t % 60;
      return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    }
    return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`;
  }
  /** 推文媒体九宫格（最多直接排布 9 格，超 9 张在第 9 格标 +N）。视频/GIF 显示封面 + 播放标；
   *  data-media-list 带完整媒体清单（类型、地址、封面），点开后在全屏查看器里可全量左右翻看与播放；data-origin 是原帖链接。 */
  function mediaGrid(media, origin, opts = {}) {
    if (!media || !media.length) return '';
    const list = media.filter(m => m && (m.url || m.preview_url));
    if (!list.length) return '';
    const show = list.slice(0, 9);
    const extra = list.length > 9 ? list.length - 9 : 0;
    const n = show.length;
    const all = list.map(m => m.preview_url || m.url);
    const items = list.map(m => {
      const vid = (m.type === 'video' || m.type === 'gif' || m.type === 'youtube') && m.url;
      const cap = String(m.alt || m.caption || '').trim();
      const base = vid ? {t: m.type, u: m.url, p: m.preview_url || ''} : {t: 'image', u: m.preview_url || m.url};
      return cap ? {...base, a: cap} : base;
    });
    const fallbackDur = opts && opts.duration_ms;
    return `<div class="media-grid n${n}" data-zoom-list="${esc(all.join('|'))}" data-media-list="${esc(JSON.stringify(items))}"${origin ? ` data-origin="${esc(origin)}"` : ''}>` + show.map((m, i) => {
      const vid = items[i].t !== 'image';
      const src = m.preview_url || m.url;
      const dur = vid && (m.type === 'video' || m.type === 'youtube') ? fmtDur(m.duration_ms || (i === 0 ? fallbackDur : 0)) : '';
      const mark = vid ? `<div class="vid-mark" aria-label="${m.type === 'gif' ? '播放动图' : '播放视频'}"><i>${ICO.play}</i>${m.type === 'gif' ? '<span class="vid-dur">GIF</span>' : dur ? `<span class="vid-dur">${esc(dur)}</span>` : ''}</div>` : '';
      const alt = String(m.alt || m.caption || '').trim();
      const img = vid && !m.preview_url ? `<video src="${esc(m.url)}#t=0.1" muted playsinline preload="metadata" data-media-i="${i}"></video>` : `<img src="${esc(src)}" alt="${esc(alt)}" loading="lazy" data-zoom="${esc(src)}" data-media-i="${i}">`;
      return `<div class="cell${vid ? ' is-vid' : ''}">${img}${mark}${i === show.length - 1 && extra ? `<div class="more-ph">+${extra}</div>` : ''}</div>`;
    }).join('') + '</div>';
  }
  function avatar(src, cls = '', name = '') {
    if (src) return `<img class="${cls}" src="${esc(src)}" alt="">`;
    const who = String(name || '').trim();
    if (!who) return `<span class="av ${cls}"></span>`;
    return `<span class="av letter${cls && cls !== 'av' ? ' ' + cls : ''}" data-av-tone="${avatarTone(who)}" aria-hidden="true">${esc(Array.from(who)[0])}</span>`;
  }
  /** 「@账号」只给 X、微博这类账号名可读的平台；即刻的账号是 UUID，YouTube 是频道 id，博客是站内 slug，微博的纯数字 uid 也不显示 */
  function atHandle(platform, handle) {
    if (!handle || !['x', 'weibo'].includes(platform || 'x')) return '';
    if (platform === 'weibo' && /^\d+$/.test(String(handle))) return '';
    return '@' + esc(handle);
  }
  /** X / 微博等的「热门回复」（详情页和评论抽屉共用）。按点赞排序，最多 10 条；没有就不出 */
  function xCommentsHTML(item, inSheet) {
    const b = item.blogger || {};
    const comments = (b.comments || []).slice(0, 10);
    if (!comments.length) return '';
    return `<div class="comments">${inSheet ? '' : `<h4>热门回复 <span class="meta">${comments.length}</span></h4>`}<p class="cmt-note">按点赞排序，最多 10 条${b.platform === 'weibo' ? '，不含楼中楼回复' : ''}。完整讨论请打开原文。</p>${comments.map((c, idx) => {
      const text = c.text_zh || c.text;
      const isHot = c.is_hot === true || ((inSheet || b.platform === 'weibo') && idx === 0 && Number.isInteger(c.like) && c.like > 0);
      const hotTag = isHot ? '<span class="hc-tag">热评</span>' : '';
      const like = Number.isInteger(c.like) && c.like > 0 ? `<span class="meta c-like">${ICO.like}${esc(fmtN(c.like))}</span>` : '';
      const mt = c.text_zh ? '<span class="mt-badge">机器翻译</span>' : '';
      const handleMeta = atHandle(b.platform, c.handle);
      const meta = [handleMeta, c.published_at ? esc(fmtListTime(c.published_at)) : ''].filter(Boolean).join(' · ');
      const safeHandle = b.platform === 'weibo' && /^\d+$/.test(String(c.handle || '')) ? '微博用户' : c.handle;
      const cName = c.display_name || c.author || safeHandle || '';
      return `<div class="comment${isHot ? ' is-hot' : ''}">${avatar(c.avatar, 'av', cName)}<div class="c-main"><div class="nm c-nm">${hotTag}${esc(cName)}${meta ? ` <span class="meta">${meta}</span>` : ''}${like}${mt}</div><div class="t-body">${linkify(text)}</div></div></div>`;
    }).join('')}</div>`;
  }
  /** 1B-2 微博热评高亮条基础样式：显式 hot_comment / is_hot，或微博平台带点赞的精选热评，兼容无评论诚实降级 */
  function hotCommentHTML(item) {
    const b = item.blogger || {}, tg = item.tg || {};
    const bComments = Array.isArray(b.comments) ? b.comments : [];
    const weiboTop = b.platform === 'weibo'
      ? bComments.filter(c => c && Number.isInteger(c.like) && c.like > 0 && (c.text_zh || c.text))
          .sort((x, y) => y.like - x.like)[0] || null
      : null;
    const hot = b.hot_comment ||
      bComments.find(c => c && c.is_hot === true) ||
      weiboTop ||
      tg.hot_comment ||
      (Array.isArray(tg.comments) ? tg.comments.find(c => c && c.is_hot === true) : null);
    if (!hot) return '';
    const text = String(hot.text_zh || hot.text || '').trim();
    if (!text) return '';
    const safeHandle = b.platform === 'weibo' && /^\d+$/.test(String(hot.handle || '')) ? '' : hot.handle;
    const who = hot.display_name || hot.author || safeHandle || '热门评论';
    const like = Number.isInteger(hot.like) && hot.like > 0 ? `<span class="hc-like">· ${esc(fmtN(hot.like))} 赞</span>` : '';
    const tgTotal = Math.max(Number(tg.comments_total) || 0, (tg.comments || []).length);
    const bTotal = Math.max(Number(b.metrics && b.metrics.reply) || 0, bComments.length);
    const total = tgTotal || bTotal || 0;
    // 平台总数比抓到的多时，写明这是原帖的数，不说「查看全部」
    const listed = (tg.comments || []).length || bComments.length;
    const more = total > 0 ? `${listed >= total ? '查看全部' : '原帖'} ${esc(fmtN(total))} 条评论 ›` : '查看评论 ›';
    return `<button type="button" class="hot-cmt" data-open-comments aria-label="查看评论"><span class="hc-top"><span class="hc-left"><span class="hc-tag">热评</span><span class="hc-who">${esc(who)}</span>${like}</span><span class="hc-more">${more}</span></span><span class="hc-body">${esc(text)}</span></button>`;
  }
  /** 博主列表里文章类帖子的封面缩略图（放在右边）；带媒体的帖子改在正文下面用 mediaGrid 多格显示（样页 A） */
  function postThumbHTML(item) {
    if (item.image && item.image.url) return `<div class="thumb"><img src="${esc(item.image.url)}" alt="" loading="lazy" decoding="async" data-zoom="${esc(item.image.url)}"></div>`;
    return '';
  }
  // 全平台先在建站端统一排序再切页；浏览器只合并队首，不再按毫秒重新解释时间。
  function comparePosts(a, b) { return a.feed_order - b.feed_order; }
  function bloggerAvatar(src) {
    return src ? `<img class="bl-avatar" src="${esc(src)}" alt="" loading="lazy">` : '<span class="bl-avatar" aria-hidden="true"></span>';
  }
  /** 只认带主机名的 http/https 地址；javascript:、data:、相对路径一律返回空串 */
  function safeHttpUrl(u) {
    if (typeof u !== 'string') return '';
    const s = u.trim();
    return /^https?:\/\/[^\s/?#\\]+[^\s]*$/i.test(s) ? s : '';
  }
  /** 严格外部链接校验（预览卡、最近看过写盘与渲染共用）：拒绝凭据、反斜杠、控制字符、非 http/https、空主机与 0 端口 */
  function strictHttpUrl(u) {
    if (typeof u !== 'string') return '';
    const url = safeHttpUrl(u);
    if (!url || url !== u || /[\\\x00-\x1f\x7f]/.test(url)) return '';
    const auth = url.slice(url.indexOf('://') + 3).split(/[/?#]/, 1)[0];
    if (!auth || auth.includes('@')) return '';
    try {
      const parsed = new URL(url);
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return '';
      if (!parsed.hostname || parsed.username || parsed.password || parsed.port === '0') return '';
      return url;
    } catch { return ''; }
  }
  /** 正文链接化：只把 http/https 地址做成链接，其余文字（含 javascript: 之类）一律转义成纯文本。
   *  链接尾部的英文标点、多出来的右括号不算进地址；汉字、中文标点和不可见控制符本来就不进地址。 */
  const LINK_URL = new RegExp(`https?://[^${GATE_SPACE}<>"'\`《》「」“”‘’，。、；：！？（）【】…㐀-鿿\\u200b-\\u200f\\u202a-\\u202e\\u2066-\\u2069]+`, 'gi');
  const count = (s, ch) => s.split(ch).length - 1;
  function trimUrl(url) {
    let u = url;
    for (;;) {
      const last = u.slice(-1);
      const pair = {')': '(', ']': '[', '}': '{'}[last];
      if (/[.,;:!?'"…*]/.test(last) || (pair && count(u, last) > count(u, pair))) u = u.slice(0, -1);
      else return u;
    }
  }
  function linkify(text) {
    const s = typeof text === 'string' ? text : '';
    let out = '', last = 0;
    for (const m of s.matchAll(LINK_URL)) {
      const url = trimUrl(m[0]);
      const href = safeHttpUrl(url);
      out += esc(s.slice(last, m.index));
      out += href ? `<a class="t-link" href="${esc(href)}" target="_blank" rel="noopener noreferrer nofollow">${esc(url)}</a>` : esc(url);
      last = m.index + url.length;
    }
    return out + esc(s.slice(last));
  }
  function quoteAvatar(src, name) {
    if (src) return `<img class="q-av" src="${esc(src)}" alt="" loading="lazy">`;
    const ch = Array.from(String(name || '?').trim())[0] || '?';
    return `<span class="q-av q-av-letter" aria-hidden="true">${esc(ch)}</span>`;
  }
  function isBloggerForward(b) {
    return !!(b && b.quote && b.quote.kind === 'forward');
  }
  /** 统一引用结构（前端兼容层，不改后端契约）：
   *  blogger.quote（推特 / 微博 / 即刻）、电报的 item.quote、以及预留的 blogger.reply_to（收件包 v2）
   *  都转成 {kind: quote|forward|reply, name, handle, avatar, text, text_zh, url, published_at, media, …}。
   *  被引用帖里再套的引用（quote.quote）不展开，只显示一层。 */
  const REF_KIND = {forward: '转发', reply: '回复', quote: '引用'};
  function refKind(k) { return k === 'forward' || k === 'reply' ? k : 'quote'; }
  function refFromBlogger(q, platform) {
    if (!q || typeof q !== 'object') return null;
    return {kind: refKind(q.kind), name: q.display_name || q.name || q.handle || '', handle: q.handle || '', platform,
      avatar: q.avatar || null, text: q.text || '', text_zh: q.text_zh || '', url: q.url, published_at: q.published_at,
      media: Array.isArray(q.media) ? q.media : [], pending: q.translation_pending === true};
  }
  function refsOf(item) {
    const b = item.blogger || {};
    const out = [];
    const reply = refFromBlogger(b.reply_to, b.platform);
    if (reply) out.push({...reply, kind: 'reply'});
    if (b.quote) out.push(refFromBlogger(b.quote, b.platform));
    else if (item.quote && typeof item.quote === 'object') {
      const q = item.quote;
      out.push({kind: refKind(q.kind), name: q.source_name || q.display_name || '', handle: '', platform: b.platform || 'telegram',
        avatar: q.avatar || null, text: q.text || '', text_zh: '', url: q.url, published_at: q.published_at, media: [], pending: false});
    }
    return out;
  }
  /** 即刻的 RSS 只给被转发人的主页，没有原帖地址：按钮老实写「看 TA 的主页」 */
  function isProfileUrl(url) { return /^https?:\/\/[^/]+\/(?:users|u)\/[^/?#]+\/?(?:[?#].*)?$/i.test(url); }
  /** 列表态引用/回复卡是否真实可原地展开（超 2 换行或 >55 字，避免对 1 行极短回复显示假展开提示） */
  function isRefExpandable(ref) {
    if (!ref || ref.pending) return false;
    const text = String(ref.text_zh || ref.text || '').trim();
    if (!text) return false;
    if (text.split(/\r?\n/).length > 2) return true;
    return Array.from(text).length > 55;
  }
  /** 唯一的引用卡组件：按 kind 显示「引用 / 转发 / 回复」。回复的头部是「回复 @某人」，不放头像。
   *  列表态（compact=true）与详情态均在右上角输出独立可点的「原帖 ↗」（即刻仅主页地址时写「看 TA 的主页 ↗」），
   *  正文统一链接化并在列表态支持真实超长引用点击原地展开。 */
  function refCardHTML(ref, compact = false) {
    if (!ref) return '';
    const reply = ref.kind === 'reply';
    const name = ref.name || '原帖';
    const at = atHandle(ref.platform, ref.handle);
    const when = postTime(ref.published_at, compact ? fmtListTime : fmtFull);
    const meta = [reply ? '' : at, esc(when)].filter(Boolean).join(' · ');
    const origin = safeHttpUrl(ref.url);
    const originLabel = origin ? (isProfileUrl(origin) ? '看 TA 的主页 ↗' : '原帖 ↗') : '';
    const headLink = origin
      ? `<a class="${ref.pending ? 'q-open-inline ' : 'q-open '}q-origin" href="${esc(origin)}" target="_blank" rel="noopener noreferrer" data-quote-link>${originLabel}</a>`
      : '';
    const head = `<div class="q-hd" data-av-tone="${avatarTone(name)}"><span class="q-kind">${REF_KIND[ref.kind]}</span>${reply ? '' : quoteAvatar(ref.avatar, name)}<div class="nm">${reply && at ? at : esc(name)}${meta ? ` <span class="meta">${meta}</span>` : ''}</div>${headLink}</div>`;
    if (ref.pending) {
      return `<div class="quote is-pending" data-ref="${ref.kind}">${head}<div class="q-pending"><div class="skel-lines" aria-hidden="true"><span class="skel-line w90"></span><span class="skel-line w65"></span></div><div class="skel-foot"><span>原帖翻译中</span></div></div></div>`;
    }
    const text = ref.text_zh || ref.text;
    const expandable = compact && isRefExpandable(ref);
    const mt = ref.text_zh ? '<span class="tag mt-badge" title="机器翻译">译</span>' : '';
    const body = text ? `<div class="t-body">${linkify(text)}</div>`
      : reply || ref.media.length ? '' : '<div class="t-body none">原帖没有文字（可能只有图片或视频）。</div>';
    const toggleBtn = expandable ? '<button type="button" class="q-toggle" data-ref-toggle aria-expanded="false">展开</button>' : '';
    return `<div class="quote${ref.kind === 'forward' ? ' is-fwd' : ''}${expandable ? ' is-ref-expandable' : ''}" data-ref="${ref.kind}"${expandable ? ' data-ref-expandable="1" aria-expanded="false"' : ''}>${head}${mt}${body}${mediaGrid(ref.media, origin)}${toggleBtn}</div>`;
  }
  function refsHTML(item, compact = false) { return refsOf(item).map(r => refCardHTML(r, compact)).join(''); }
  /** 旧入口保留给调用方和测试：推特 / 微博 / 即刻的 blogger.quote */
  function postQuote(b, compact = false) { return refsHTML({blogger: b}, compact); }
  /** 旧入口：电报和频道新闻的 item.quote，同样走统一组件 */
  function quoteCardHTML(item, inDetail) {
    if (!item || !item.quote) return '';
    return refsHTML({quote: item.quote, blogger: {platform: (item.blogger && item.blogger.platform) || 'telegram'}}, !inDetail);
  }
  /** 微博正文里拆出来的「回复@ / //@」转发链（后端可选字段 blogger.forward_chain，每段一行）：折叠成小字；没有就不出 */
  function forwardChainHTML(b) {
    const chain = b && typeof b.forward_chain === 'string' ? b.forward_chain.trim() : '';
    if (!chain) return '';
    const lines = chain.split('\n').map(x => x.trim()).filter(Boolean);
    return `<details class="fwd-chain"><summary>转发链 · ${lines.length} 段</summary>${lines.map(x => `<p>${linkify(x)}</p>`).join('')}</details>`;
  }
  /** 标题和正文去重（列表和详情共用）。
   *  推特 / 微博 / 即刻本来没有标题：标题只是正文开头时不出标题，只出正文。
   *  其余平台：正文就是标题 → 不重复正文；正文以标题这一句开头 → 正文去掉这一句；标题只是半句时两边都不动。
   *  电报的截断标题（末尾带省略号）也按「正文开头」处理。 */
  const UNTITLED = new Set(['x', 'weibo', 'jike']);
  const norm = x => String(x || '').replace(/[\s【】]/g, '');
  function splitTitleText(title, text, platform) {
    const t = norm(title), x = norm(text);
    if (!t || !x) return {title, text};
    const stem = t.replace(/(?:…|\.{3})$/, '');
    if ((UNTITLED.has(platform) || (platform === 'telegram' && stem !== t)) && stem && x.startsWith(stem)) return {title: '', text};
    if (x === t) return {title, text: ''};
    if (!x.startsWith(t)) return {title, text};
    let i = 0, seen = 0;
    while (seen < t.length) { if (!/[\s【】]/.test(text[i])) seen++; i++; }
    if (!/[。！？!?…]/.test(text[i - 1]) && !/[\s。！？!?…】]/.test(text[i])) return {title, text};
    return {title, text: text.slice(i).replace(/^[\s。！？!?…】]+/, '')};
  }
  /** 显示名：没有昵称时只用读得懂的账号名，否则用来源名（即刻账号是 UUID） */
  function bloggerName(item) {
    const b = item.blogger || {};
    return String(b.display_name || '').trim() || (atHandle(b.platform, b.handle) && b.handle) || item.source_name || b.handle || '';
  }
  /** 博主头像 + 右下角平台徽标（列表卡、简报卡共用）。没头像用首字头像；profile = 点头像进个人流的 data 属性 */
  function bloggerFaceHTML({name, avatar: src, platform, profile = ''} = {}) {
    const who = String(name || '').trim();
    const platKey = platformKey(platform);
    const av = src ? bloggerAvatar(src) : `<span class="bl-avatar bl-letter" aria-hidden="true">${esc(Array.from(who || '?')[0])}</span>`;
    const inner = profile ? `<button type="button" class="bl-face"${profile} aria-label="查看${esc(who)}的帖子">${av}</button>` : av;
    // 头像角标：18 圆形平台色块（DESIGN.md 4.1）；没有图标的平台不出角标
    const badge = platKey ? platformIcon(platKey, 18, 'round', 'ch-badge') : '';
    return `<div class="av-wrap"${platKey ? ` data-ch="${esc(platKey)}"` : ''}>${inner}${badge}</div>`;
  }
  /** 平台筛选条小字：健康数据显示停更（status 不是 ok/empty）且上次成功不是今天 → 「停更于 MM-DD」。
   *  当天偶发一轮失败不算停更；从没成功过的没有日期可写，也不显示 */
  function platformStaleNote(p, now = new Date()) {
    if (!p || !p.status || ['ok', 'empty'].includes(p.status)) return '';
    const day = p.last_ok_at ? beijingDate(p.last_ok_at) : '';
    return day && day !== beijingDate(now) ? `停更于 ${day.slice(5)}` : '';
  }
  const BLOGGER_PLATFORM_ORDER = ['x', 'telegram', 'weibo', 'jike', 'wechat', 'youtube', 'blog'];
  function orderBloggerPlatforms(platforms) {
    if (!Array.isArray(platforms)) return [];
    const rank = id => {
      const idx = BLOGGER_PLATFORM_ORDER.indexOf(id);
      return idx >= 0 ? idx : BLOGGER_PLATFORM_ORDER.length;
    };
    return platforms.slice().sort((a, b) => rank(a && a.id) - rank(b && b.id));
  }
  function bloggerPlatformLabel(platform, name) {
    const p = String(platform || '').trim().toLowerCase();
    const n = String(name || '').trim();
    const nl = n.toLowerCase();
    if (p === 'telegram' || nl === 'telegram') return '电报';
    if (p === 'x' || nl === 'x' || nl === 'twitter') return '推特';
    if (p === 'youtube' || nl === 'youtube') return '油管';
    return n || {weibo: '微博', jike: '即刻', wechat: '公众号', blog: '博客', zhihu: '知乎'}[p] || '';
  }
  // 不重新解释转发、引用或视频帖：整张卡继续用原布局和控件。
  function breathingCard(b) {
    return !b.quote && !b.reply_to && b.platform !== 'youtube' &&
      !(b.media || []).some(m => m && /^(video|gif|youtube)$/.test(m.type));
  }
  function postTime(value, format) {
    return typeof value === 'string' && value.trim() ? format(value) : '';
  }
  function hasMetric(v) { return Number.isInteger(v) && v >= 0; }
  const PREVIEW_BLOGS = new Set(['codingnow', '1q43', 'biaodianfu', 'sean-goedecke']);
  const PREVIEW_BLOG_SOURCE_IDS = new Set([...PREVIEW_BLOGS].map(h => `blog-${h}`));
  /** 单一 4 家仅预览博客判定：严格要求 kind==='post' 且 blog 平台且 handle 在名单（或快照完整 source_id==='blog-<handle>'），不误含 prusa-blog */
  function isPreviewBlog(item) {
    if (!item || typeof item !== 'object' || item.kind !== 'post') return false;
    const b = item.blogger && typeof item.blogger === 'object' ? item.blogger : null;
    const platform = b ? b.platform : item.platform;
    if (platform !== 'blog') return false;
    if (b && typeof b.handle === 'string') return PREVIEW_BLOGS.has(b.handle);
    if (typeof item.handle === 'string') return PREVIEW_BLOGS.has(item.handle);
    return typeof item.source_id === 'string' && PREVIEW_BLOG_SOURCE_IDS.has(item.source_id);
  }
  function isPreviewOnlyPost(item) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return false;
    if (isPreviewBlog(item) || item.subscription_preview === true || Boolean(item.preview_policy)) return true;
    if (item.kind != null && item.kind !== 'post') return false;
    const b = item.blogger && typeof item.blogger === 'object' ? item.blogger : null;
    const platform = b ? b.platform : item.platform;
    if (platform !== 'blog') return false;
    const body = typeof item.body === 'string' ? item.body.trim() : '';
    const trBody = item.translated === true && item.translation && typeof item.translation.body === 'string'
      ? item.translation.body.trim() : '';
    const hasBlocks = Array.isArray(item.blocks) && item.blocks.length > 0;
    const hasTrBlocks = item.translated === true && item.translation && Array.isArray(item.translation.blocks)
      && item.translation.blocks.length > 0;
    return !body && !trBody && !hasBlocks && !hasTrBlocks;
  }
  function previewSource(item, b) {
    if (!isPreviewBlog(b ? {...item, blogger: b} : item)) return '';
    const tag = '<span class="tag">仅预览</span>';
    const url = item.chinese_release === true ? strictHttpUrl(item.url) : '';
    if (!url) return tag;
    return tag + ' <a class="q-open" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">读原文</a>';
  }
  const MAX_SAFE_TITLE_CHARS = 120;
  const POST_DEDUP_WINDOW_MS = 5 * 60 * 1000;
  const SHORT_POST_MAX_CHARS = 280;
  /** 异常超长标题兜底（根治正文灌入 title 导致 863px 文字墙）：超过 120 字时拆出紧凑标题并将余下文本回填正文。 */
  function guardLongPostTitle(title, text, platform) {
    const t = String(title || '').trim();
    const x = String(text || '').trim();
    const chars = Array.from(t);
    if (chars.length <= MAX_SAFE_TITLE_CHARS) return {title: t, text: x};
    if (UNTITLED.has(platform)) return {title: '', text: x || t};
    let cut = -1;
    const scanMax = Math.min(100, chars.length);
    for (let i = 12; i < scanMax; i++) {
      const ch = chars[i];
      if (ch === '\n' || ch === '\r') { cut = i; break; }
      if (/[。！？!?；;]/.test(ch)) { cut = i + 1; break; }
    }
    const shortTitle = cut > 0 ? chars.slice(0, cut).join('').trim() : `${chars.slice(0, 80).join('').trim()}…`;
    const rest = cut > 0 ? chars.slice(cut).join('').trim() : chars.slice(80).join('').trim();
    return {title: shortTitle, text: x || rest};
  }
  function postMediaOf(item) {
    if (!item || typeof item !== 'object') return [];
    const b = item.blogger || {};
    const raw = b.platform === 'telegram' ? (item.tg && item.tg.media) : b.media;
    return Array.isArray(raw) ? raw : [];
  }
  function isVideoPost(item) {
    if (!item || typeof item !== 'object' || item.kind !== 'post') return false;
    const b = item.blogger || {};
    if (b.platform === 'youtube') return true;
    const media = postMediaOf(item);
    return media.length === 1 && Boolean(media[0] && (media[0].type === 'youtube' || media[0].type === 'video'));
  }
  function bloggerCardKind(item) {
    if (!item || typeof item !== 'object') return 'feed';
    if (item.card_kind === 'digest' || (Array.isArray(item.digest_items) && item.digest_items.length > 0)) return 'digest';
    if (isVideoPost(item)) return 'video';
    const b = item.blogger || {};
    const d = display(item);
    const blocks = articleBlocks(item, d);
    if (b.platform === 'wechat' || b.platform === 'blog') return 'longform';
    const media = postMediaOf(item);
    if (!UNTITLED.has(b.platform) && ((blocks && blocks.length > 0) || (String(d.title || '').trim() && Array.from(String(d.body || d.summary || '').trim()).length >= SHORT_POST_MAX_CHARS)) && media.length <= 1) {
      return 'longform';
    }
    return 'feed';
  }
  /** 详情解耦判定：短帖（<280 字且无正文块、非视频、非公众号/博客长文、非待译/仅预览、非按需原文长帖）在列表原地展开全文与评论，不进整页书页阅读器。 */
  function isShortBloggerPost(item) {
    if (!item || typeof item !== 'object' || item.kind !== 'post') return false;
    const d = display(item);
    if (d.bodyPending || d.held) return false;
    const blocks = articleBlocks(item, d);
    if (blocks && blocks.length > 0) return false;
    if (isVideoPost(item) || isPreviewOnlyPost(item)) return false;
    if (itemOrigRef(item)) return false;
    const b = item.blogger || {};
    if (b.platform === 'wechat' || b.platform === 'blog') return false;
    const bareFwd = b.platform === 'telegram' ? isBareForward(item) : isBloggerForward(b);
    if (bareFwd) return false;
    const full = [String(d.title || '').trim(), String(d.body || d.summary || '').trim()].filter(Boolean).join('\n');
    return Array.from(full).length < SHORT_POST_MAX_CHARS;
  }
  function normDedupText(s) {
    return String(s || '').toLowerCase().replace(/[\s【】《》「」『』（）()\[\]“”"'‘’：:，,。.！!？?、·\-—_|/]+/g, '');
  }
  function normAuthorBase(name) {
    return String(name || '').replace(/（[^）]*）|\([^)]*\)/g, '').toLowerCase().replace(/\s+/g, '');
  }
  function bloggerDedupSignature(item) {
    const b = item && item.blogger ? item.blogger : {};
    const d = display(item || {});
    const ms = Date.parse(item && item.published_at ? item.published_at : '');
    return {
      id: String((item && item.id) || ''),
      platform: String(b.platform || '').toLowerCase(),
      handle: String(b.handle || '').toLowerCase(),
      authorBase: normAuthorBase(bloggerName(item || {})),
      titleKey: normDedupText(d.title || ''),
      textKey: normDedupText(d.summary || d.body || ''),
      timeMs: Number.isFinite(ms) ? ms : NaN,
    };
  }
  function createBloggerDedupState() {
    return {ids: new Set(), byPlat: new Map()};
  }
  /** 同篇多 ID 前端渲染保护：规范化标题（≥6 字）+ 同平台 + ±5 分钟 + 同作者/括注变体或公众号异 ID 去重。 */
  function isDuplicateBloggerPost(item, state) {
    if (!item || typeof item !== 'object') return false;
    const st = state || createBloggerDedupState();
    const sig = bloggerDedupSignature(item);
    if (sig.id && st.ids.has(sig.id)) return true;
    const bucket = st.byPlat.get(sig.platform) || [];
    for (const prev of bucket) {
      const bothTimes = Number.isFinite(sig.timeMs) && Number.isFinite(prev.timeMs);
      if (bothTimes && Math.abs(sig.timeMs - prev.timeMs) > POST_DEDUP_WINDOW_MS) continue;
      const sameAuthor = Boolean(
        (sig.handle && prev.handle && sig.handle === prev.handle) ||
        (sig.authorBase && prev.authorBase && (sig.authorBase === prev.authorBase || sig.authorBase.startsWith(prev.authorBase) || prev.authorBase.startsWith(sig.authorBase)))
      );
      const authorOk = sameAuthor || sig.platform === 'wechat';
      if (!authorOk) continue;
      if (!bothTimes && (!sameAuthor || sig.titleKey.length < 12)) continue;
      if (sig.titleKey.length >= 6 && prev.titleKey.length >= 6) {
        if (sig.titleKey === prev.titleKey) return true;
        if (sig.platform === 'wechat' && sig.titleKey.length >= 12 && prev.titleKey.length >= 12 &&
            (sig.titleKey.startsWith(prev.titleKey) || prev.titleKey.startsWith(sig.titleKey))) return true;
      } else if (!sig.titleKey && !prev.titleKey && sameAuthor && sig.textKey.length >= 24 && sig.textKey === prev.textKey) {
        return true;
      }
    }
    if (sig.id) st.ids.add(sig.id);
    bucket.push(sig);
    st.byPlat.set(sig.platform, bucket);
    return false;
  }
  function dedupeBloggerPosts(list, state) {
    if (!Array.isArray(list)) return [];
    const st = state || createBloggerDedupState();
    const out = [];
    for (const it of list) {
      if (!isDuplicateBloggerPost(it, st)) out.push(it);
    }
    return out;
  }
  /** 统计行诚实口径：分页流标「已加载 X / 共 Y 条 · Z 未读」，全量已加载可简写「共 X 篇 · Z 未读」。 */
  function formatListStat({loaded = 0, total = 0, unread = 0, paginate = false} = {}) {
    const l = Math.max(0, Math.round(Number(loaded) || 0));
    const t = Math.max(l, Math.round(Number(total) || 0));
    const u = Math.max(0, Math.round(Number(unread) || 0));
    if (!l && !t) return '';
    if (paginate || t > l) return `已加载 ${l} / 共 ${t} 条 · ${u} 未读`;
    return `共 ${l} 篇 · ${u} 未读`;
  }
  function tgInlineSummaryHTML(item) {
    const tg = item && item.tg ? item.tg : {};
    const rx = (tg.reactions || []).filter(r => r && r.emoji && r.count > 0).slice(0, 2)
      .map(r => `${esc(r.emoji)} ${esc(r.label || fmtN(r.count))}`).join(' · ');
    const views = tg.views > 0 ? `<span class="bl-inline-views" aria-label="浏览 ${esc(tg.views_label || fmtN(tg.views))}">${icon('eye')}${esc(tg.views_label || fmtN(tg.views))}</span>` : '';
    const parts = [rx ? `<span class="bl-inline-rx">${rx}</span>` : '', views].filter(Boolean);
    return parts.length ? `<span class="bl-tg-meta">${parts.join('')}</span>` : '';
  }
  /** 渲染带 reply_to.handle 的 X 帖子正文时，剥离与 reply_to.handle 大小写一致的前导 @handle，避免与回复框重复。 */
  function stripLeadingReplyMention(text, item) {
    const s = String(text || '');
    if (!s) return s;
    const b = item && item.blogger ? item.blogger : null;
    if (!b || b.platform !== 'x' || !b.reply_to || typeof b.reply_to.handle !== 'string') return s;
    const handle = b.reply_to.handle.trim().replace(/^@+/, '');
    if (!handle || !/^[A-Za-z0-9_]+$/.test(handle)) return s;
    const trimmed = s.trimStart();
    if (!trimmed.startsWith('@')) return s;
    const rest = trimmed.slice(1);
    if (!rest.startsWith(handle)) return s;
    const after = rest.slice(handle.length);
    if (after && /^[A-Za-z0-9_]/.test(after)) return s;
    const stripped = after.replace(/^[\s:：,，]+/, '').trimStart();
    return stripped || s;
  }
  function postRowHTML(item, platformName, opts = {}) {
    const b = item.blogger || {};
    const telegram = b.platform === 'telegram';
    const tg = telegram ? item.tg || {} : {};
    const media = telegram ? (tg.media || []) : (b.media || []);
    const breathe = breathingCard({...b, media}) && !(telegram && (item.quote || tg.video_unavailable));
    const hidePlatform = Boolean(opts && opts.hidePlatform);
    const cardKind = bloggerCardKind(item);
    const shortPost = isShortBloggerPost(item);
    const d = display(item);
    let text = stripLeadingReplyMention(cardText(d.summary || d.body || '').replace(/\s+/g, ' ').trim(), item);
    const bareBloggerFwd = !telegram && isBloggerForward(b);
    if (!telegram && b.quote && !bareBloggerFwd) {
      const qText = cardText(b.quote.text_zh || b.quote.text || '').replace(/\s+/g, ' ').trim();
      const nText = norm(text), nQuote = norm(qText);
      const dupQuote = Boolean(nText && nQuote && (nText === nQuote || (text.endsWith('…') && nQuote.startsWith(norm(text.slice(0, -1))))));
      if (dupQuote) {
        const bodyText = cardText(d.body || '').replace(/\s+/g, ' ').trim();
        const nBody = norm(bodyText);
        text = bodyText && nBody !== nQuote ? bodyText : '';
      }
    }
    const split = splitTitleText(d.title, text, b.platform);
    const guarded = guardLongPostTitle(split.title, split.text, b.platform);
    const title = guarded.title;
    text = guarded.text;
    const link = label => `<a href="${esc(itemHash(item.id))}" data-bl-item>${esc(label)}</a>`;
    const name = bloggerName(item);
    const platKey = platformKey(b.platform);
    const profile = b.platform && b.handle ? ` data-plat-of="${esc(b.platform)}" data-person="${esc(b.handle)}"` : '';
    const face = bloggerFaceHTML({name, avatar: b.avatar, platform: b.platform, profile});
    const who = profile ? `<button type="button" class="bl-name"${profile}>${esc(name)}</button>` : `<span class="bl-name">${esc(name)}</span>`;
    const headMt = d.translated ? `<span class="tag mt-badge" title="${esc(d.label)}">译</span>` : '';
    const label = hidePlatform ? '' : ((telegram || platformName) && bloggerPlatformLabel(b.platform, platformName));
    const source = [esc(label), previewSource(item, b)].filter(Boolean).join(' · ');
    const when = postTime(item.published_at, fmtWhen);
    const whoRow = `<div class="bl-who"><div class="bl-who-l"><span class="bl-who-name">${who}${b.verified ? `<span class="blue" title="认证">${ICO.check}</span>` : ''}</span>${source ? `<span class="bl-platform">${source}</span>` : ''}</div><div class="bl-who-r">${headMt}${when ? `<time datetime="${esc(item.published_at)}">${esc(when)}</time>` : ''}<button type="button" class="bl-more" data-bl-menu aria-label="帖子菜单">${icon('more')}</button></div></div>`;

    // 形态 4：快讯聚合卡骨架（第二棒小时聚合启用，第一棒预留渲染模板）
    if (cardKind === 'digest') {
      const digestItems = Array.isArray(item.digest_items) ? item.digest_items : [];
      const shown = digestItems.slice(0, 3);
      const listHtml = shown.map(x => `<li>${esc(typeof x === 'string' ? x : (x && (x.title || x.summary)) || '')}</li>`).join('');
      const moreTxt = digestItems.length > 3 ? `<div class="bl-digest-more">展开全部 ${digestItems.length} 条 ›</div>` : '';
      return `<article class="tweet brow brow-digest noimg" data-id="${esc(item.id)}" data-card-kind="digest"${platKey ? ` data-ch="${esc(platKey)}"` : ''}>${face}<div class="b-main">${whoRow}<div class="bl-content"><div>${title ? `<h3 class="b-title">${link(title)}</h3>` : ''}${listHtml ? `<ul class="bl-digest-list">${listHtml}</ul>` : ''}${moreTxt}</div></div></div></article>`;
    }

    const m = b.metrics || {};
    const presentMetricPairs = [['reply', '回复'], ['repost', '转发'], ['like', '点赞']]
      .filter(([k]) => hasMetric(m[k]));
    const hideZeroMetrics = presentMetricPairs.length >= 2 && presentMetricPairs.every(([k]) => m[k] === 0);
    const hasPublicComments = Boolean(
      (Array.isArray(b.comments) && b.comments.length > 0) ||
      (b.hot_comment && (b.hot_comment.text_zh || b.hot_comment.text))
    );
    const metricItems = hideZeroMetrics ? '' : presentMetricPairs
      .map(([k, lbl]) => {
        if (k === 'reply') {
          const aria = hasPublicComments
            ? `查看评论 ${esc(fmtN(m[k]))}`
            : `回复 ${esc(fmtN(m[k]))}，点击查看评论或到原帖讨论`;
          return `<span class="n" data-metric="reply" role="button" tabindex="0" data-open-comments aria-label="${aria}">${ICO[k]}${fmtN(m[k])}</span>`;
        }
        return `<span class="n" data-metric="${k}" data-metric-readonly="1" aria-label="${lbl} ${esc(fmtN(m[k]))}">${ICO[k]}${fmtN(m[k])}</span>`;
      })
      .join('');
    const metrics = metricItems ? `<span class="metrics">${metricItems}</span>` : '';
    const tgCmt = tg.comments_total || (tg.comments || []).length || 0;
    const tgReplyBtn = `<button type="button" class="act-btn act-reply" data-open-comments aria-label="${tgCmt ? `评论 ${esc(fmtN(tgCmt))} 条` : '查看评论'}">${ICO.reply}${tgCmt ? `<span>${esc(fmtN(tgCmt))}</span>` : ''}</button>`;
    const extraReplyBtn = !telegram && !hasMetric(m.reply) && ((b.comments || []).length || b.hot_comment)
      ? `<button type="button" class="act-btn act-reply" data-open-comments aria-label="查看评论">${ICO.reply}${(b.comments || []).length ? `<span>${esc(fmtN(b.comments.length))}</span>` : ''}</button>`
      : '';

    // 形态 3：视频卡（16:9 缩略图 + 右下角 duration_ms 时长角标，不显示阅读时长）
    if (cardKind === 'video') {
      const vidMedia = media.length
        ? media.map((itM, idx) => idx === 0 && !itM.preview_url && item.image && item.image.url ? {...itM, preview_url: item.image.url} : itM)
        : (item.image && item.image.url ? [{type: b.platform === 'youtube' ? 'youtube' : 'video', url: item.url || item.image.url, preview_url: item.image.url, duration_ms: item.duration_ms}] : []);
      const vidGrid = vidMedia.length ? mediaGrid(vidMedia, item.url, {duration_ms: item.duration_ms})
        : (() => {
            const dur = fmtDur(item.duration_ms);
            const safeUrl = safeHttpUrl(item.url);
            return `<div class="media-grid n1"><div class="cell is-vid is-broken"><div class="media-fallback"><span>缩略图暂不可用</span>${safeUrl ? `<a href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">打开原视频 ↗</a>` : ''}</div>${dur ? `<span class="vid-dur">${esc(dur)}</span>` : ''}</div></div>`;
          })();
      const vidTitle = title || text || NO_SUMMARY;
      const vidFootLeft = telegram ? `${tgReplyBtn}${tgInlineSummaryHTML(item)}` : `${metrics}${extraReplyBtn}`;
      const actBar = `<div class="act-bar${vidFootLeft ? '' : ' slim'}"><div class="act-group-l">${vidFootLeft}</div>${cardActionButtonsHTML()}</div>`;
      return `<article class="tweet brow brow-video" data-id="${esc(item.id)}" data-card-kind="video"${platKey ? ` data-ch="${esc(platKey)}"` : ''}>${face}<div class="b-main">${whoRow}<div class="bl-video-layout"><div class="bl-video-thumb">${vidGrid}</div><div class="bl-video-meta"><h3 class="b-title">${link(vidTitle)}</h3>${title && text ? `<p class="b-sum">${esc(text.slice(0, 160))}</p>` : ''}</div></div>${actBar}</div></article>`;
    }

    // 形态 2：长文卡（标题 2 行 + 摘要 2 行 + 右侧 72×72 封面 + 阅读时长）
    if (cardKind === 'longform') {
      const coverUrl = (item.image && item.image.url) || firstMediaImageUrl(media) || '';
      const coverHtml = coverUrl ? `<div class="thumb bl-cover-72"><img src="${esc(coverUrl)}" alt="" loading="lazy" decoding="async" data-zoom="${esc(coverUrl)}"></div>` : '';
      const stats = readingStats(item, d);
      const readTimeHtml = stats.minutes > 0 ? `<span class="bl-read-time">约 ${stats.minutes} 分钟</span>` : '';
      const mainTitle = title || text || NO_SUMMARY;
      const sumText = title && text ? `<p class="b-sum">${esc(text.slice(0, 220))}</p>` : '';
      const quote = refsHTML(item, true);
      const lfLeft = telegram ? `${readTimeHtml}${tgReplyBtn}${tgInlineSummaryHTML(item)}` : `${readTimeHtml}${metrics}${extraReplyBtn}`;
      const actBar = `<div class="act-bar${lfLeft ? '' : ' slim'}"><div class="act-group-l">${lfLeft}</div>${cardActionButtonsHTML()}</div>`;
      return `<article class="tweet brow brow-longform${coverHtml ? '' : ' noimg'}${breathe ? ' breathing-card' : ''}${telegram ? ' tg-post' : ''}" data-id="${esc(item.id)}" data-card-kind="longform"${platKey ? ` data-ch="${esc(platKey)}"` : ''}>${face}<div class="b-main">${whoRow}<div class="bl-content bl-longform-body"><div><h3 class="b-title">${link(mainTitle)}</h3>${sumText}</div>${coverHtml}</div>${quote}${actBar}</div></article>`;
    }

    // 形态 1：动态卡（精简 1 行灰字互动；140–279 字短帖统一走原地展开，不再与 data-body-expand 重叠打架）
    const textLen = Array.from(text).length;
    const longBody = !shortPost && breathe && textLen > 140;
    const shortLongBody = shortPost && textLen > 140;
    const bodyExpand = longBody
      ? '<button type="button" class="body-expand" data-body-expand aria-expanded="false">展开全文</button>'
      : (shortLongBody ? '<button type="button" class="body-expand" data-inline-expand aria-expanded="false">展开全文</button>' : '');
    const main = (telegram && isBareForward(item)) || bareBloggerFwd ? `<div class="fwd-tag">${link('转发')}</div>` : title
      ? `<h3 class="b-title">${link(title)}</h3>${text ? `<p class="b-sum">${esc(longBody || shortLongBody ? text : text.slice(0, 300))}</p>${bodyExpand}` : ''}`
      : text ? `<p class="b-text">${link(longBody || shortLongBody ? text : text.slice(0, 400))}</p>${bodyExpand}`
      : (b.quote || b.reply_to ? '' : `<p class="b-text">${link(NO_SUMMARY)}</p>`);
    const cover = telegram && breathe && item.image?.url ? [{type: 'image', ...item.image}] : [];
    const grid = mediaGrid(media?.length ? media : cover, item.url);
    const hasQuoteMedia = !!(b.quote && Array.isArray(b.quote.media) && b.quote.media.length);
    const th = (grid || hasQuoteMedia) ? '' : postThumbHTML(item);
    const quote = refsHTML(item, true);
    const videoNote = tg.video_unavailable ? '<span class="bl-video-note">视频 · 前往电报观看</span>' : '';
    const tgInline = telegram ? tgInlineSummaryHTML(item) : '';
    const slim = !telegram && !metrics && !extraReplyBtn;
    const actBar = `<div class="act-bar${slim ? ' slim' : ''}">${telegram ? `<div class="act-group-l">${tgReplyBtn}${tgInline}</div>` : `<div class="act-group-l">${metrics}${extraReplyBtn}</div>`}${cardActionButtonsHTML()}</div>`;
    const hm = postTime(item.published_at, fmtHHMM);
    const tcol = `<div class="bl-tcol">${hm ? `<span class="bl-hm">${esc(hm)}</span>` : ''}${face}</div>`;
    return `<article class="tweet brow brow-feed${th || grid || hasQuoteMedia ? '' : ' noimg'}${breathe ? ' breathing-card' : ''}${telegram ? ' tg-post' : ''}" data-id="${esc(item.id)}" data-card-kind="feed"${shortPost ? ' data-short-post="1" aria-expanded="false"' : ''}${platKey ? ` data-ch="${esc(platKey)}"` : ''}>${tcol}<div class="b-main">${whoRow}<div class="bl-content"><div>${main}</div>${th}</div>${grid}${videoNote}${quote}${actBar}</div></article>`;
  }
  /** 短帖原地展开 · 博主正文原位槽（插在 .bl-content 处，严守「博主正文 → 媒体 → 引用/回复 → 脚部/操作栏」顺序） */
  function postInlineBodyHTML(item) {
    const b = item.blogger || {};
    const d = display(item);
    const raw = stripLeadingReplyMention(String(d.body || d.summary || (!d.bodyPending && !d.held ? (item.body || item.summary || '') : '')).trim(), item);
    const split = splitTitleText(d.title, raw, b.platform);
    const fullText = [split.title, split.text].filter(Boolean).join('\n');
    const bodyHtml = fullText ? `<div class="bl-inline-body t-body">${linkify(fullText)}</div>` : '';
    const origHtml = detailOriginalHTML(item, d);
    const chainHtml = forwardChainHTML(b);
    const inner = `${bodyHtml}${origHtml}${chainHtml}`;
    return inner ? `<div class="bl-inline-content" data-inline-content>${inner}</div>` : '';
  }
  /** 短帖原地展开面板（详情解耦）：默认含正文兼容直调；列表展开时正文走 postInlineBodyHTML 原位渲染，此面板落在 .quote 下方/.act-bar 上方承接统计、评论与脚部。 */
  function postInlineDetailHTML(item, opts = {}) {
    const b = item.blogger || {};
    const telegram = b.platform === 'telegram';
    const includeBody = opts.includeBody !== false;
    const bodyBlock = includeBody ? postInlineBodyHTML(item) : '';
    const tgStats = telegram ? tgStatsHTML(item, true) : '';
    const hotCmt = hotCommentHTML(item);
    const cmts = telegram ? (opts.comments || '') : xCommentsHTML(item, true);
    const cmtBlock = cmts || hotCmt || '';
    const safeUrl = safeHttpUrl(item && item.url);
    const readerBtn = '<button type="button" class="bl-inline-reader" data-inline-reader>在阅读器打开</button>';
    const origLink = safeUrl ? `<a class="bl-inline-origin" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">${telegram ? '在电报查看 ↗' : '打开原帖 ↗'}</a>` : '';
    const foot = `<div class="bl-inline-foot"><button type="button" class="bl-inline-collapse" data-inline-collapse>收起</button><div class="bl-inline-foot-r">${readerBtn}${origLink}</div></div>`;
    return `<div class="bl-inline-detail" data-inline-detail>${bodyBlock}${tgStats}${cmtBlock}${foot}</div>`;
  }
  function isPlayableMedia(m) {
    return !!(m && (m.type === 'video' || m.type === 'gif' || m.type === 'youtube') && m.url);
  }
  function firstMediaImageUrl(media) {
    if (!Array.isArray(media)) return '';
    for (const m of media) {
      if (!m || !(m.url || m.preview_url)) continue;
      if (isPlayableMedia(m) && !m.preview_url) continue;
      return m.preview_url || m.url;
    }
    return '';
  }
  function firstBlockImageUrl(blocks) {
    if (!Array.isArray(blocks)) return '';
    for (const b of blocks) {
      if (b && b.type === 'img' && !b.missing && b.src) return b.src;
    }
    return '';
  }
  const UUID_TOKEN_RE = /([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i;
  const LONG_HEX_TOKEN_RE = /(?:^|[^0-9a-f])([0-9a-f]{24,})(?:[^0-9a-f]|$)/i;
  const CLOUDINARY_TRANSFORM_RE = /^(?:s--[^/]+--|(?:[a-z]{1,3}_[^/]+))$/i;

  /** CDN 归一化图片键（纯函数，无正则后行断言）：
   *  剥离 query/hash、解包 Substack/Jetpack 代理、归一化 BBC ichef / CNA Cloudinary 变换段与 WordPress -WxH 尺寸后缀；
   *  严守安全边界：通用文件名（如裸 image.png / cover.jpg）始终保留完整 host + 规范化路径，绝不跨路径或跨站误判。 */
  function canonicalImageKey(url, depth = 0) {
    if (typeof url !== 'string' || depth > 3) return '';
    const trimmed = url.trim();
    if (!trimmed) return '';
    // 先剥离 Substack CDN 代理路径 /image/fetch/<transforms>/https%3A%2F%2F...
    const substackIdx = trimmed.indexOf('/image/fetch/');
    if (substackIdx > 0 && /substackcdn\.com/i.test(trimmed.slice(0, substackIdx))) {
      const rest = trimmed.slice(substackIdx + '/image/fetch/'.length);
      const httpEnc = rest.search(/https?%3A%2F%2F/i);
      if (httpEnc >= 0) {
        try {
          const decoded = decodeURIComponent(rest.slice(httpEnc));
          if (/^https?:\/\//i.test(decoded)) return canonicalImageKey(decoded, depth + 1);
        } catch (e) { /* 编码损坏则按原 URL 处理 */ }
      }
      const httpRaw = rest.search(/https?:\/\//i);
      if (httpRaw >= 0) return canonicalImageKey(rest.slice(httpRaw), depth + 1);
    }
    let host = '';
    let pathname = '';
    if (/^https?:\/\//i.test(trimmed)) {
      try {
        const parsed = new URL(trimmed);
        host = parsed.hostname.toLowerCase();
        pathname = parsed.pathname || '';
      } catch (e) {
        const noFrag = trimmed.split('#', 1)[0].split('?', 1)[0];
        return noFrag.toLowerCase();
      }
    } else {
      // 相对路径（站内图）：剥离 query/hash 并去 WordPress -WxH 后缀
      pathname = trimmed.split('#', 1)[0].split('?', 1)[0];
      pathname = pathname.replace(/\/{2,}/g, '/').replace(/-\d{2,5}x\d{2,5}(\.[a-z0-9]+)$/i, '$1').replace(/-scaled(\.[a-z0-9]+)$/i, '$1');
      return pathname;
    }
    // WordPress Jetpack Photon 代理：i[0-3].wp.com/<origin-host>/<path>
    if (/^i[0-3]\.wp\.com$/i.test(host)) {
      const stripped = pathname.replace(/^\/+/, '');
      const slash = stripped.indexOf('/');
      if (slash > 0) {
        return canonicalImageKey(`https://${stripped.slice(0, slash)}${stripped.slice(slash)}`, depth + 1);
      }
    }
    try { pathname = decodeURIComponent(pathname); } catch (e) { /* 保留原路径 */ }
    pathname = pathname.replace(/\/{2,}/g, '/');
    if (pathname.length > 1 && pathname.endsWith('/')) pathname = pathname.slice(0, -1);

    // 1. BBC ichef：统一 /ace/standard/<w>/、/ace/branded_news/<w>/、/ace/ws/<w>/、/news/<w>/ 与结尾 .jpg.webp -> .jpg
    if (host === 'ichef.bbci.co.uk' || host === 'ichef.bbc.co.uk') {
      host = 'ichef.bbci.co.uk';
      pathname = pathname
        .replace(/^\/(?:ace\/(?:standard|branded_news|ws)|news(?:\/branded_news)?)\/\d+\//i, '/_/')
        .replace(/\.(jpe?g|png)\.webp$/i, '.$1');
      return `${host}${pathname.toLowerCase()}`;
    }

    // 2. Cloudinary / CNA (dam.mediacorp.sg & *.cloudinary.com)：跳过签名与变换段及 /v<n>/
    const uploadIdx = pathname.indexOf('/image/upload/');
    if (uploadIdx >= 0) {
      const after = pathname.slice(uploadIdx + '/image/upload/'.length);
      const segs = after.split('/').filter(Boolean);
      let idx = 0;
      while (idx < segs.length) {
        const seg = segs[idx];
        if (seg.includes(',') || CLOUDINARY_TRANSFORM_RE.test(seg)) { idx++; continue; }
        if (/^v\d+$/i.test(seg)) { idx++; break; }
        break;
      }
      const corePath = ('/' + segs.slice(idx).join('/')
        .replace(/-\d{2,5}x\d{2,5}(\.[a-z0-9]+)$/i, '$1')
        .replace(/-scaled(\.[a-z0-9]+)$/i, '$1'))
        .replace(REUTERS_WIRE_REV_RE, '/$1');
      const canonHost = (host === 'dam.mediacorp.sg' || host.endsWith('.cloudinary.com')) && /^\/mediacorp\//i.test(corePath)
        ? 'mediacorp-cloudinary' : host;
      return `${canonHost}/image/upload${corePath.toLowerCase()}`;
    }

    // 3. 通用 WordPress / CDN 尺寸后缀归一化（-830x468.jpg / -1024x576.webp / -scaled.jpg）
    pathname = pathname
      .replace(/-\d{2,5}x\d{2,5}(\.[a-z0-9]+)$/i, '$1')
      .replace(/-scaled(\.[a-z0-9]+)$/i, '$1')
      .replace(/\.(jpe?g|png)\.webp$/i, '.$1');

    // 4. 同 host 唯一 UUID 或长十六进制哈希文件名归一化（通用名如 image.png / cover.jpg 绝不走此分支）
    const lastSlash = pathname.lastIndexOf('/');
    const file = lastSlash >= 0 ? pathname.slice(lastSlash + 1) : pathname;
    const extMatch = file.match(/(\.[a-z0-9]{2,5})$/i);
    const ext = extMatch ? extMatch[1].toLowerCase() : '';
    const stem = ext ? file.slice(0, -ext.length) : file;
    const uuidM = UUID_TOKEN_RE.exec(stem);
    if (uuidM) return `${host}/__uid__/${uuidM[1].toLowerCase()}${ext}`;
    const hexM = LONG_HEX_TOKEN_RE.exec(stem);
    if (hexM) return `${host}/__uid__/${hexM[1].toLowerCase()}${ext}`;

    return `${host}${pathname.toLowerCase()}`;
  }

  const THEME_VARIANT_FILE_RE = /^(.+?)(?:__|_|-)(light|dark)(?:\.[0-9a-f]{6,16})?(\.[a-z0-9]{2,5})$/i;
  const BBC_TINY_THUMB_PATH_RE = /^\/(?:ace\/(?:standard|branded_news|ws)|news(?:\/branded_news)?)\/240\//i;
  const REUTERS_WIRE_REV_RE = /\/\d{4}-\d{2}-\d{2}t\d{6}z_\d+_(lynx[a-z0-9]+_rtroptp_)/i;

  function areConsecutiveDuplicateImages(urlA, urlB) {
    if (typeof urlA !== 'string' || typeof urlB !== 'string') return false;
    const a = urlA.trim(), b = urlB.trim();
    if (!a || !b) return false;
    if (a === b) return true;
    const ka = canonicalImageKey(a), kb = canonicalImageKey(b);
    if (ka && ka === kb) return true;
    try {
      const pa = new URL(a), pb = new URL(b);
      if (pa.hostname.toLowerCase() !== pb.hostname.toLowerCase()) return false;
      const fa = (pa.pathname || '').split('/').pop() || '';
      const fb = (pb.pathname || '').split('/').pop() || '';
      const ma = THEME_VARIANT_FILE_RE.exec(fa);
      const mb = THEME_VARIANT_FILE_RE.exec(fb);
      if (!ma || !mb) return false;
      return ma[2].toLowerCase() !== mb[2].toLowerCase()
        && ma[1].toLowerCase() === mb[1].toLowerCase()
        && ma[3].toLowerCase() === mb[3].toLowerCase();
    } catch (e) {
      return false;
    }
  }

  function isBbcTinyThumbUrl(url) {
    if (typeof url !== 'string' || !url.trim()) return false;
    try {
      const parsed = new URL(url.trim());
      const host = parsed.hostname.toLowerCase();
      return (host === 'ichef.bbci.co.uk' || host === 'ichef.bbc.co.uk')
        && BBC_TINY_THUMB_PATH_RE.test(parsed.pathname || '');
    } catch (e) {
      return false;
    }
  }

  function isBbcHighResUrl(url) {
    if (typeof url !== 'string' || !url.trim()) return false;
    try {
      const parsed = new URL(url.trim());
      const host = parsed.hostname.toLowerCase();
      return (host === 'ichef.bbci.co.uk' || host === 'ichef.bbc.co.uk')
        && !BBC_TINY_THUMB_PATH_RE.test(parsed.pathname || '');
    } catch (e) {
      return false;
    }
  }

  /** 正文开头（跳过重复标题、面包屑、更新时间/署名）是否已自带高清 BBC 头图，从而使顶部 240px RSS 缩略图冗余。 */
  function hasRedundantBbcLeadingCover(coverUrl, blocks, title = '') {
    if (!isBbcTinyThumbUrl(coverUrl) || !Array.isArray(blocks) || !blocks.length) return false;
    const titleKey = plainKey(title);
    for (let i = 0; i < blocks.length; i++) {
      const b = blocks[i];
      if (!b || typeof b !== 'object') continue;
      if (b.type === 'img') {
        if (!b.missing && typeof b.src === 'string' && b.src) return isBbcHighResUrl(b.src);
        continue;
      }
      const text = typeof b.text === 'string' ? b.text.trim() : '';
      const vlen = visibleLength(text);
      if (i < 4) {
        if ((b.type === 'h' || b.type === 'p') && isTitleMatch(text, titleKey)) continue;
        if ((b.type === 'p' || b.type === 'h') && vlen <= 12 && !/[。！？.!?]/.test(text) && BREADCRUMB_RE.test(text)) continue;
        if (b.type === 'p' && vlen <= 30 && REL_UPDATE_TIME_RE.test(text)) continue;
        if (b.type === 'p' && isLeadingMetaLine(text)) continue;
      }
      if (isSubstantiveBlock(b)) return false;
    }
    return false;
  }

  function blockImageKeys(blocks) {
    const exact = new Set();
    const canon = new Set();
    if (!Array.isArray(blocks)) return {exact, canon};
    for (const b of blocks) {
      if (b && b.type === 'img' && !b.missing && typeof b.src === 'string' && b.src) {
        exact.add(b.src);
        const key = canonicalImageKey(b.src);
        if (key) canon.add(key);
      }
    }
    return {exact, canon};
  }
  function blockImageUrls(blocks) {
    return blockImageKeys(blocks).exact;
  }
  function hasImageInBlocks(blocks, url) {
    if (!url || typeof url !== 'string') return false;
    const {exact, canon} = blockImageKeys(blocks);
    if (exact.has(url)) return true;
    const key = canonicalImageKey(url);
    return Boolean(key && canon.has(key));
  }
  function hasMediaItems(media) {
    return Array.isArray(media) && media.some(m => m && (m.url || m.preview_url));
  }
  /** 博客详情顶部宫格去重：支持精确 URL 匹配与 CDN 归一化 canonicalImageKey 匹配 */
  function filterBlogDetailMedia(media, blocks) {
    if (!Array.isArray(media)) return [];
    const {exact, canon} = blockImageKeys(blocks);
    const isDup = u => {
      if (typeof u !== 'string' || !u) return false;
      if (exact.has(u)) return true;
      const k = canonicalImageKey(u);
      return Boolean(k && canon.has(k));
    };
    return media.filter(m => {
      if (!m || !(m.url || m.preview_url)) return false;
      if (isPlayableMedia(m)) return true;
      if (isDup(m.url) || isDup(m.preview_url)) return false;
      return true;
    });
  }
  /** 预取图片地址校验：仅允许 http/https 或站内相对路径（拒绝 javascript:/data:/blob:/协议相对 //） */
  function isPrefetchableImageUrl(u) {
    if (typeof u !== 'string') return false;
    const s = u.trim();
    if (!s || s.startsWith('//')) return false;
    if (safeHttpUrl(s)) return true;
    return /^[^:\s]+$/.test(s);
  }
  /** 博主详情媒体决策：detailMediaHTML 与 firstDetailImageUrl 同源共用 */
  function postDetailMediaPlan(item, blocks) {
    const b = item.blogger || {}, tg = item.tg || {};
    const telegram = b.platform === 'telegram';
    const im = item.image && item.image.url ? item.image : null;
    const cover = im && !hasImageInBlocks(blocks, im.url) ? im : null;
    if (!telegram) {
      if (hasMediaItems(b.media)) {
        if (b.platform === 'blog') {
          const remaining = filterBlogDetailMedia(b.media, blocks);
          if (!remaining.length) return {kind: 'none', media: null, cover: null};
          if (remaining.length === 1 && !isPlayableMedia(remaining[0])) {
            const single = remaining[0];
            return {kind: 'cover', media: null, cover: {url: single.preview_url || single.url, alt: single.alt || ''}};
          }
          return {kind: 'grid', media: remaining, cover: null};
        }
        return {kind: 'grid', media: b.media, cover: null};
      }
      if (['wechat', 'blog'].includes(b.platform) && cover) return {kind: 'cover', media: null, cover};
      return {kind: 'none', media: null, cover: null};
    }
    const media = Array.isArray(tg.media) ? tg.media : [];
    if (blocks && blocks.length && !media.length) return {kind: 'none', media: null, cover: null};
    if (media.length > 1 || media.some(m => m && m.type === 'video')) return {kind: 'grid', media, cover: null};
    return cover ? {kind: 'cover', media: null, cover} : {kind: 'none', media: null, cover: null};
  }
  /** 新闻详情主图决策：articleHTML 与 firstDetailImageUrl 同源共用 */
  function newsDetailMediaPlan(item, d, blocks) {
    const im = item.image && item.image.url ? item.image : null;
    const tgMedia = item.tg && item.tg.media;
    const useGallery = !!(tgMedia && (tgMedia.length > 1 || tgMedia.some(m => m && m.type === 'video')));
    const base = useGallery ? {kind: 'grid', media: tgMedia, cover: null}
      : (im ? {kind: 'cover', media: null, cover: im} : {kind: 'none', media: null, cover: null});
    if (d.bodyPending && !(d.blocks && d.blocks.length)) return base;
    if (blocks && blocks.length) {
      if (item.tg) return (tgMedia && tgMedia.length) ? base : {kind: 'none', media: null, cover: null};
      if (!im || hasImageInBlocks(blocks, im.url) || hasRedundantBbcLeadingCover(im.url, blocks, d && d.title)) {
        return {kind: 'none', media: null, cover: null};
      }
      return {kind: 'cover', media: null, cover: im};
    }
    return base;
  }
  /** 解析文章详情实际渲染的第 1 张正文/封面图 URL（与渲染完全同源） */
  function firstDetailImageUrl(item) {
    if (!item || typeof item !== 'object') return '';
    const d = display(item);
    if (d.held) return '';
    if (item.kind === 'post') {
      const b = item.blogger || {};
      const telegram = b.platform === 'telegram';
      let blocks = (articleBlocks(item, d) || []).filter(Boolean);
      const bareFwd = !blocks.length && (telegram ? isBareForward(item) : isBloggerForward(b));
      const raw = blocks.length || bareFwd ? '' : String(d.body || d.summary || '').trim();
      const {title} = splitTitleText(d.title, raw, b.platform);
      if (title && blocks.length && ['p', 'h'].includes(blocks[0].type) && norm(blocks[0].text) === norm(title)) blocks = blocks.slice(1);
      const plan = postDetailMediaPlan(item, blocks);
      const mediaUrl = plan.kind === 'grid' ? firstMediaImageUrl(plan.media) : plan.kind === 'cover' ? plan.cover.url : '';
      return mediaUrl || firstBlockImageUrl(blocks);
    }
    const blocks = (articleBlocks(item, d) || []).filter(Boolean);
    const plan = newsDetailMediaPlan(item, d, blocks);
    const mediaUrl = plan.kind === 'grid' ? firstMediaImageUrl(plan.media) : plan.kind === 'cover' ? plan.cover.url : '';
    if (d.bodyPending && !(d.blocks && d.blocks.length)) return mediaUrl;
    return mediaUrl || firstBlockImageUrl(blocks);
  }
  /** 详情插槽 · 媒体：视频帖在详情内嵌播放器（YouTube nocookie iframe 或 <video>）；推特等用 blogger.media，电报用 tg.media；文章类没有媒体时用封面。 */
  function youtubeEmbedUrl(rawUrl) {
    const safeU = safeHttpUrl(rawUrl);
    if (!safeU) return '';
    try {
      const u = new URL(safeU);
      const host = u.hostname.toLowerCase();
      let vid = '';
      if (host === 'youtu.be') {
        vid = (u.pathname || '').replace(/^\/+/, '').split('/')[0];
      } else if (host === 'youtube.com' || host === 'www.youtube.com' || host === 'm.youtube.com' || host === 'www.youtube-nocookie.com' || host === 'youtube-nocookie.com') {
        if (u.pathname === '/watch') vid = u.searchParams.get('v') || '';
        else {
          const m = /^\/(?:embed|shorts|live)\/([A-Za-z0-9_-]{6,20})(?:\/|$)/.exec(u.pathname || '');
          if (m) vid = m[1];
        }
      }
      return /^[A-Za-z0-9_-]{6,20}$/.test(vid) ? `https://www.youtube-nocookie.com/embed/${vid}` : '';
    } catch { return ''; }
  }
  const YT_VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;
  const YT_HOSTS = new Set(['youtu.be', 'youtube.com', 'www.youtube.com', 'm.youtube.com', 'www.youtube-nocookie.com', 'youtube-nocookie.com']);
  const YT_CHAPTERS_MIN = 2;
  const YT_CHAPTERS_COLLAPSE_LIMIT = 8;
  const YT_CHAPTERS_MAX = 100;
  const YT_CHAPTER_MAX_START_S = 359999;

  /** 白名单提取合法 11 位 YouTube video_id（拒绝 javascript:/非官方域名/非法字符与长度） */
  function extractYoutubeVideoId(rawUrl) {
    const safeU = safeHttpUrl(rawUrl);
    if (!safeU) return '';
    try {
      const u = new URL(safeU);
      const host = u.hostname.toLowerCase();
      if (!YT_HOSTS.has(host)) return '';
      let vid = '';
      if (host === 'youtu.be') {
        const m = /^\/([A-Za-z0-9_-]{11})\/?$/.exec(u.pathname || '');
        if (m) vid = m[1];
      } else if (u.pathname === '/watch') {
        vid = u.searchParams.get('v') || '';
      } else {
        const m = /^\/(?:embed|shorts|live)\/([A-Za-z0-9_-]{11})\/?$/.exec(u.pathname || '');
        if (m) vid = m[1];
      }
      return YT_VIDEO_ID_RE.test(vid) ? vid : '';
    } catch { return ''; }
  }
  /** 章节等宽时间戳格式化：MM:SS（<1h，补零）或 H:MM:SS（>=1h）；非法值返回空串 */
  function formatChapterTime(startS) {
    if (typeof startS !== 'number' || !Number.isInteger(startS) || startS < 0 || startS > YT_CHAPTER_MAX_START_S) return '';
    const h = Math.floor(startS / 3600);
    const m = Math.floor((startS % 3600) / 60);
    const s = startS % 60;
    const mm = String(m).padStart(2, '0');
    const ss = String(s).padStart(2, '0');
    return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
  }
  /** 白名单构造安全 YouTube 原片跳转链接：https://www.youtube.com/watch?v=<11位id>&t=<整数秒>s */
  function youtubeWatchUrl(videoIdOrUrl, startS) {
    if (typeof startS !== 'number' || !Number.isInteger(startS) || startS < 0 || startS > YT_CHAPTER_MAX_START_S) return '';
    const raw = typeof videoIdOrUrl === 'string' ? videoIdOrUrl.trim() : '';
    if (!raw) return '';
    const vid = YT_VIDEO_ID_RE.test(raw) ? raw : extractYoutubeVideoId(raw);
    return vid ? `https://www.youtube.com/watch?v=${vid}&t=${startS}s` : '';
  }
  /** 白名单构造安全 youtube-nocookie 内嵌定位地址（不自动播放，避免与新标签双声道冲突） */
  function youtubeEmbedAtUrl(videoIdOrUrl, startS) {
    if (typeof startS !== 'number' || !Number.isInteger(startS) || startS < 0 || startS > YT_CHAPTER_MAX_START_S) return '';
    const raw = typeof videoIdOrUrl === 'string' ? videoIdOrUrl.trim() : '';
    if (!raw) return '';
    const vid = YT_VIDEO_ID_RE.test(raw) ? raw : extractYoutubeVideoId(raw);
    return vid ? `https://www.youtube-nocookie.com/embed/${vid}?start=${startS}&rel=0` : '';
  }
  /** 严格规范化章节数组：仅保留整数 start_s>=0、严格单调递增、非空标题且至少 2 条 */
  function normalizeYoutubeChapters(rawChapters, opts = {}) {
    if (!Array.isArray(rawChapters)) return [];
    const rawDur = opts && opts.durationMs;
    const durMs = typeof rawDur === 'number' && Number.isFinite(rawDur) && rawDur > 0 ? rawDur : 0;
    const out = [];
    let prevStart = -1;
    for (const row of rawChapters) {
      if (!row || typeof row !== 'object') continue;
      const startS = row.start_s;
      if (typeof startS !== 'number' || !Number.isInteger(startS) || startS < 0 || startS > YT_CHAPTER_MAX_START_S) continue;
      if (startS <= prevStart) continue;
      if (durMs > 0 && startS * 1000 >= durMs) continue;
      if (typeof row.title !== 'string') continue;
      const title = row.title.replace(/[\x00-\x1f\x7f]+/g, ' ').replace(/\s+/g, ' ').trim();
      if (!title) continue;
      out.push({start_s: startS, title});
      prevStart = startS;
      if (out.length >= YT_CHAPTERS_MAX) break;
    }
    return out.length >= YT_CHAPTERS_MIN ? out : [];
  }
  /** 从 YouTube 条目读取有效结构化章节与合法 11 位 video_id */
  function extractYoutubeChapters(item) {
    if (!item || typeof item !== 'object') return {videoId: '', chapters: []};
    const b = item.blogger || {};
    const media = postMediaOf(item);
    const ytMedia = media.find(m => m && m.type === 'youtube') || null;
    if (b.platform !== 'youtube' && !ytMedia) return {videoId: '', chapters: []};
    const rawChapters = (ytMedia && Array.isArray(ytMedia.chapters) ? ytMedia.chapters : null)
      || (Array.isArray(item.chapters) ? item.chapters : null)
      || (Array.isArray(b.chapters) ? b.chapters : null);
    const durationMs = (ytMedia && ytMedia.duration_ms) || item.duration_ms || 0;
    const chapters = normalizeYoutubeChapters(rawChapters, {durationMs});
    const videoId = (ytMedia && extractYoutubeVideoId(ytMedia.url)) || extractYoutubeVideoId(item.url) || '';
    return {videoId, chapters};
  }
  /** YouTube 详情页章节目录 HTML（<2 条有效单调章节时零渲染；>8 章默认折叠并提供展开/收起按钮） */
  function youtubeChaptersHTML(item) {
    const {videoId, chapters} = extractYoutubeChapters(item);
    if (chapters.length < YT_CHAPTERS_MIN) return '';
    const collapsible = chapters.length > YT_CHAPTERS_COLLAPSE_LIMIT;
    const hasHours = chapters[chapters.length - 1].start_s >= 3600;
    const rows = chapters.map((ch, idx) => {
      const ts = formatChapterTime(ch.start_s);
      const watchHref = videoId ? youtubeWatchUrl(videoId, ch.start_s) : '';
      const extraAttr = collapsible && idx >= YT_CHAPTERS_COLLAPSE_LIMIT ? ' hidden data-yt-chapter-extra' : '';
      const inner = `<span class="yt-chapter-time">${esc(ts)}</span><span class="yt-chapter-title">${esc(ch.title)}</span>${watchHref ? '<span class="yt-chapter-ext" aria-hidden="true">↗</span>' : ''}`;
      const body = watchHref
        ? `<a class="yt-chapter-row" href="${esc(watchHref)}" target="_blank" rel="noopener noreferrer" data-yt-chapter data-yt-chapter-idx="${idx}" data-yt-start-s="${ch.start_s}" data-yt-video-id="${esc(videoId)}">${inner}</a>`
        : `<div class="yt-chapter-row is-static" data-yt-chapter-idx="${idx}" data-yt-start-s="${ch.start_s}">${inner}</div>`;
      return `<li class="yt-chapter-li"${extraAttr}>${body}</li>`;
    }).join('');
    const toggle = collapsible
      ? `<button type="button" class="yt-chapters-toggle" data-yt-chapters-toggle data-total="${chapters.length}" aria-expanded="false">展开全部 ${chapters.length} 章</button>`
      : '';
    return `<section class="yt-chapters${collapsible ? ' is-collapsed' : ''}${hasHours ? ' has-hours' : ''}" data-yt-chapters data-yt-chapters-count="${chapters.length}" aria-label="章节目录"><div class="yt-chapters-head"><h4 class="yt-chapters-heading">章节目录</h4><span class="yt-chapters-meta"><span class="yt-chapters-active" data-yt-chapters-active aria-live="polite"></span><span>${chapters.length} 章</span></span></div><ol class="yt-chapters-list" data-yt-chapters-list>${rows}</ol>${toggle}</section>`;
  }
  function detailMediaHTML(item, blocks) {
    const b = item.blogger || {}, tg = item.tg || {};
    const telegram = b.platform === 'telegram';
    const plan = postDetailMediaPlan(item, blocks);
    if (!telegram && plan.kind === 'grid' && Array.isArray(plan.media) && plan.media.length === 1 && isPlayableMedia(plan.media[0])) {
      const m = plan.media[0];
      const safeU = safeHttpUrl(m.url);
      const embedU = m.type === 'youtube' ? youtubeEmbedUrl(safeU || item.url) : '';
      if (embedU) {
        const d = display(item);
        const ttl = String(d.title || bloggerName(item) || '视频播放').trim();
        return `<div class="bl-vid-embed" data-vid-embed="youtube"><div class="bl-vid-frame-wrap yt-frame"><iframe class="bl-vid-frame" src="${esc(embedU)}" title="${esc(ttl)}" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowfullscreen referrerpolicy="strict-origin-when-cross-origin"></iframe></div><p class="bl-vid-embed-note">若当前网络无法加载内嵌播放器，可点下方「打开原文」观看原视频。</p></div>`;
      }
      if (m.type === 'video' && safeU) {
        const poster = safeHttpUrl(m.preview_url || (item.image && item.image.url) || '');
        return `<div class="bl-vid-embed" data-vid-embed="video"><div class="bl-vid-frame-wrap"><video class="bl-vid-frame" src="${esc(safeU)}"${poster ? ` poster="${esc(poster)}"` : ''} controls playsinline preload="metadata"></video></div></div>`;
      }
    }
    const gallery = plan.kind === 'grid' ? mediaGrid(plan.media, item.url)
      : plan.kind === 'cover' ? `<img class="cover art-cover" src="${esc(plan.cover.url)}" alt="${esc(plan.cover.alt || '')}" data-zoom="${esc(plan.cover.url)}">` : '';
    if (!telegram) return gallery;
    const url = safeHttpUrl(item.url);
    const note = tg.video_unavailable && url ? `<p class="muted"><a href="${esc(url)}" target="_blank" rel="noopener">在电报查看无法内播的视频</a></p>` : '';
    return gallery + note;
  }
  /** 详情插槽 · 互动：电报是表情 / 浏览 / 评论数，其余是回复 / 转发 / 点赞；拿不到的或全零噪音不显示 */
  function detailStatsHTML(item) {
    const b = item.blogger || {};
    if (b.platform === 'telegram') return tgStatsHTML(item, true);
    const m = b.metrics || {};
    const present = [['reply', '回复'], ['repost', '转发'], ['like', '点赞']].filter(([k]) => hasMetric(m[k]));
    const hideZero = present.length >= 2 && present.every(([k]) => m[k] === 0);
    const main = hideZero ? '' : present
      .map(([k, label]) => `<span data-metric="${k}">${ICO[k]}${fmtN(m[k])}<em>${label}</em></span>`).join('');
    const extra = [['view', '浏览'], ['bookmark', '收藏'], ['quote', '引用']].filter(([k]) => Number.isInteger(m[k]) && m[k])
      .map(([k, label]) => `${label} ${fmtN(m[k])}`).join(' · ');
    return `${main ? `<div class="metrics">${main}</div>` : ''}${extra ? `<div class="detail-meta">${esc(extra)}</div>` : ''}`;
  }
  function detailOriginalHTML(item, d) {
    const resolved = resolveStandaloneOriginal(item, d, {links: true});
    if (resolved) {
      const key = esc(`${item.id}-d`);
      return `<div class="t-tools"><span class="t-badge">${esc(d.label)}</span><button type="button" class="orig-btn" aria-expanded="false" data-orig="${key}">看原文</button></div><div class="orig" data-orig-box="${key}">${resolved.html}</div>`;
    }
    const origRef = itemOrigRef(item);
    if (!origRef) return '';
    return `<div class="t-tools">${d.translated ? `<span class="t-badge">${esc(d.label)}</span>` : ''}<button type="button" class="orig-btn" aria-expanded="false" data-art-orig>看原文</button></div><div class="art-orig" data-art-orig-box data-orig-ref="${esc(origRef)}"></div>`;
  }
  /** 博主详情唯一骨架（全平台）：头部 → 标题 → 正文或正文块 → 转发链 → 媒体 → 引用 → 互动 → 评论。
   *  渠道差异只在插槽里；有正文块的长文与电报平台帖子把媒体放在正文前。opts.comments = 电报评论楼（app.js 渲染）。 */
  function postDetailHTML(item, opts = {}) {
    const b = item.blogger || {};
    const telegram = b.platform === 'telegram';
    const d = display(item);
    const rawBlocks = (articleBlocks(item, d) || []).filter(Boolean);
    const bareFwd = !rawBlocks.length && (telegram ? isBareForward(item) : isBloggerForward(b));
    let blocks = rawBlocks.length ? annotateBlockTextSlots(rawBlocks) : [];
    if (d.title && blocks.length && ['p', 'h'].includes(blocks[0].type) && norm(blocks[0].text) === norm(d.title)) blocks = blocks.slice(1);
    const displayBlocks = blocks.length ? prepareDisplayBlocks(blocks, {title: d.title, summary: d.summary}) : [];
    const blocksMarkup = displayBlocks.length ? blocksHTML(displayBlocks, true) : '';
    const raw = (blocksMarkup || bareFwd) ? '' : stripLeadingReplyMention(String(d.body || d.summary || (!d.bodyPending && !d.held ? (item.body || item.summary || '') : '')).trim(), item);
    const split = splitTitleText(d.title, raw, b.platform);
    const {title, text} = blocksMarkup ? split : guardLongPostTitle(split.title, split.text, b.platform);
    const refs = refsHTML(item);
    const media = detailMediaHTML(item, blocks);
    const chapters = youtubeChaptersHTML(item);
    const mediaSlot = media + chapters;
    const name = bloggerName(item);
    const pt = postTime(item.published_at, fmtFull);
    const hideStats = isVideoPost(item) || isShortBloggerPost(item);
    const stats = pt && !hideStats ? readingStats(item, d) : {chars: 0, minutes: 0, text: ''};
    const meta = [esc(bloggerPlatformLabel(b.platform, opts.platformName)), atHandle(b.platform, b.handle), esc(pt), stats.text ? esc(stats.text) : ''].filter(Boolean).join(' · ');
    const badges = `${d.translated ? `<span class="tag mt-badge" title="${esc(d.label)}">译</span>` : ''}${item.highlight ? '<span class="mt-badge hlb">今日重点</span>' : ''}`;
    const head = `<div class="hd">${avatar(b.avatar, 'av', name || '?')}<div class="d-who"><div class="nm">${esc(name)} ${b.verified ? `<span class="blue" title="认证">${ICO.check}</span>` : ''}</div><div class="meta">${meta}</div></div>${badges}</div>`;
    const hasPostContent = Boolean(blocksMarkup || text || raw);
    const origSub = (!bareFwd && hasPostContent) ? originalSubtitleOf(item, d) : '';
    const titleEl = !bareFwd && title ? `<h3 class="b-title">${esc(title)}</h3>${origSub ? `<p class="art-sub">${esc(origSub)}</p>` : ''}` : '';
    const pending = d.bodyPending && !blocksMarkup ? `<p class="art-pending">${esc(BODY_PENDING)}</p>` : '';
    // 没正文就如实说；只有图、视频或引用的短帖不用说；只要有 blocks / text / raw 任一正文绝不误显 NO_BODY
    const needsBody = telegram || ['wechat', 'blog'].includes(b.platform) || !media;
    const body = bareFwd ? '<div class="fwd-tag">转发</div>'
      : blocksMarkup ? `<div class="art-blocks" data-blocks>${blocksMarkup}</div>`
      : text ? `<div class="t-body">${linkify(text)}</div>`
      : !raw && !refs && needsBody ? `<div class="t-body none">${esc(NO_BODY)}</div>` : '';
    const content = (blocksMarkup || telegram) ? mediaSlot + body + forwardChainHTML(b) : body + forwardChainHTML(b) + mediaSlot;
    const comments = telegram ? opts.comments || '' : xCommentsHTML(item, false);
    return `<article class="tweet breathing-detail${telegram ? ' tg-detail' : ''}" data-id="${esc(item.id)}">${head}${titleEl}${detailOriginalHTML(item, d)}<div class="art-body-zh" data-art-zh>${pending}${content}${refs}</div>${detailStatsHTML(item)}${comments}</article>`;
  }
  /** clamp = 列表卡；否则是详情 */
  function tweetCardHTML(item, clamp) { return clamp ? postRowHTML(item) : postDetailHTML(item); }
  /** 历史/收藏/搜索通用行 */
  function rowHTML(item) {
    const d = display(item);
    const real = item.image && item.image.url ? item.image.url : '';
    const img = real || (item.blogger && item.blogger.avatar) || '';
    const who = item.kind === 'post' ? (item.blogger.display_name || item.blogger.handle) : item.source_name;
    const title = d.title || d.summary;
    return `<article class="row-item${img ? '' : ' noimg'}" data-id="${esc(item.id)}">${img ? `<img src="${esc(img)}" alt="" loading="lazy"${real ? ` data-zoom="${esc(real)}"` : ''}>` : ''}<div><div class="src">${esc(who)} · ${esc(fmtListTime(item.published_at))}</div><h3>${esc(title)}</h3></div></article>`;
  }
  /** 深链：#/item/<urlencoded id>（push-0830 私聊稿）与旧式 #item-<id> */
  function parseItemHash(hash) {
    const h = String(hash || '');
    let m = h.match(/^#\/item\/(.+)$/);
    if (m) { try { return decodeURIComponent(m[1]); } catch (e) { return null; } }
    m = h.match(/^#item-(.+)$/);
    if (m) { try { return decodeURIComponent(m[1]); } catch (e) { return null; } }
    return null;
  }
  function itemHash(id) { return '#/item/' + encodeURIComponent(id); }
  /** iOS 主屏幕 web app（standalone）的外壳几何。
   *  iOS 26/27 的 standalone（Safari 或 Chrome「添加到主屏幕」，内核都是 WebKit）有个 bug（WebKit 313800）：
   *  innerHeight / 100dvh / inset:0 只到「屏幕高 − 状态栏高」（17 Pro：874 − 62 = 812），但网页实际铺满整屏，
   *  下面那 62px 照样画 html 背景。外壳按视口排版，底栏就停在 812，下面空一大截。
   *  修法：外壳高度直接用整屏高度（超出视口那段 WebKit 照画），底栏照常垫 env(safe-area-inset-bottom) 让图标落在 Home 条上方。
   *  返回 {appH, safeBot}：appH = 外壳高度 px（null = 不改，照常 inset:0），safeBot = 底部内边距 px（null = 照常 env()）；
   *  不是 iOS standalone 整屏 → null。m = {standalone, ios, insetTop, insetBottom, screenW, screenH, innerW, innerH} */
  /** 一组宽高能不能当「整屏」：按当前横竖屏取长短边，宽度要和窗口宽度对上（±2px），否则返回 0 */
  function fullHeightFrom(w, h, m, portrait) {
    const long = Math.max(w || 0, h || 0), short = Math.min(w || 0, h || 0);
    const fullH = portrait ? long : short, fullW = portrait ? short : long;
    return fullH && Math.abs(fullW - m.innerW) <= 2 ? fullH : 0;
  }
  function standaloneGeometry(m) {
    if (!m || !m.standalone || !m.ios) return null;
    const portrait = m.innerH >= m.innerW;
    // screen 比窗口宽时可能正在分屏。outer 和 lvh 也能来自分屏窗口，不能推翻这个信号。
    const screenW = portrait ? Math.min(m.screenW, m.screenH) : Math.max(m.screenW, m.screenH);
    if (screenW > m.innerW + 2) return null;
    // 折叠屏可能报出更窄的外屏。在这种情况下，仍可参考匹配窗口宽度的 outer 或竖屏 lvh。
    // 若分屏也提供相同的尺寸，现有浏览器信号无法区分这两种情况。
    const lvh = portrait && m.lvh > 0 ? m.lvh : 0;
    const fullH = Math.max(fullHeightFrom(m.screenW, m.screenH, m, portrait), fullHeightFrom(m.outerW, m.outerH, m, portrait), lvh);
    if (!fullH) return null;
    const homeBar = portrait && fullH >= 812;                            // 全面屏 iPhone 竖屏才有 Home 条
    const safeBot = m.insetBottom > 0 ? null : (homeBar ? 20 : null);    // env() 错报 0（iOS 26.1 回归 / 27 新装图标）→ 至少留 20px
    const gap = Math.round(fullH - m.innerH);
    // 视口比屏幕矮，且页面画在状态栏下面（顶部安全区 > 0 说明视口从屏幕顶开始）→ 缺口在底部：外壳撑到整屏
    if (gap >= 2 && m.insetTop > 0) return {appH: fullH, safeBot};
    if (gap >= 2) return null;                                           // 状态栏不透明、视口从状态栏下开始：缺口在顶部，不动
    return safeBot === null ? null : {appH: null, safeBot};
  }

  const TOC_MIN_CHARS = 1500;
  const TOC_MIN_HEADINGS = 2;
  /** 长文目录资格与规范化条目（纯函数，无 DOM 依赖）：
   *  仅当主正文可见字数 >= 1500 且非空 h2/h3 标题 >= 2 时返回规范化数组，不依赖 id 属性。 */
  function buildTocEntries(bodyText, rawHeadings) {
    if (visibleLength(bodyText) < TOC_MIN_CHARS || !Array.isArray(rawHeadings)) return [];
    const entries = [];
    for (const h of rawHeadings) {
      if (!h) continue;
      const tag = String(h.tagName || h.tag || '').toUpperCase();
      const level = h.level === 2 || h.level === 3 ? h.level : (tag === 'H2' ? 2 : tag === 'H3' ? 3 : 0);
      if (level !== 2 && level !== 3) continue;
      const raw = h.text != null ? h.text : (h.textContent != null ? h.textContent : '');
      const text = String(raw).replace(/\s+/g, ' ').trim();
      if (!text) continue;
      entries.push({index: entries.length, level, text, el: h.el || (h.nodeType ? h : null)});
    }
    return entries.length >= TOC_MIN_HEADINGS ? entries : [];
  }
  /** 实时计算点击目录项后 #articleBody 的目标 scrollTop（扣掉 #artBar 底边高度与留白，不缓存坐标） */
  function calcTocScrollTop({scrollTop = 0, headingTop = 0, bodyTop = 0, barBottom = 0, gap = 10, maxScroll = Infinity} = {}) {
    const topEdge = Math.max(Number(bodyTop) || 0, Number(barBottom) || 0);
    const raw = Math.round((Number(scrollTop) || 0) + (Number(headingTop) || 0) - topEdge - (Number(gap) || 0));
    const hi = Number.isFinite(maxScroll) ? Math.max(0, maxScroll) : Infinity;
    return Math.max(0, Math.min(hi, raw));
  }
  /** 目录跳转追平决策（纯函数）：途中图片加载或破图占位撑高正文后，决定忽略 / 续滚 smooth / 立即补偿对齐 */
  function planTocJumpRealign({scrollTop = 0, nextTop = null, lastTargetTop = null, arrived = false, reduceMotion = false, tolerance = 1} = {}) {
    if (!Number.isFinite(nextTop)) return {action: 'none', top: null};
    const cur = Number.isFinite(scrollTop) ? scrollTop : 0;
    const target = Math.max(0, Math.round(nextTop));
    const tol = Math.max(0, Number(tolerance) || 0);
    if (arrived || reduceMotion) {
      return Math.abs(target - cur) <= tol ? {action: 'none', top: target} : {action: 'instant', top: target};
    }
    const ref = Number.isFinite(lastTargetTop) ? lastTargetTop : cur;
    return Math.abs(target - ref) <= tol ? {action: 'none', top: target} : {action: 'smooth', top: target};
  }
  /** 根据实时标题视口坐标计算当前阅读章节下标 */
  function resolveActiveTocIndex(headingTops, {topEdge = 0, threshold = 32, atBottom = false} = {}) {
    if (!Array.isArray(headingTops) || !headingTops.length) return -1;
    if (atBottom) return headingTops.length - 1;
    const line = (Number(topEdge) || 0) + (Number(threshold) || 0);
    let active = 0;
    for (let i = 0; i < headingTops.length; i++) {
      if (Number(headingTops[i]) <= line) active = i;
    }
    return active;
  }

  /* ---------- 篇内块级阅读位置记忆纯函数（PR-B3：本机跨进程 LRU <=20，零 DOM 依赖） ---------- */
  const READ_POS_KEY = 'rebang_read_pos_v1';
  const READ_POS_MAX_ENTRIES = 20;
  const READ_POS_DONE_RATIO = 0.95;
  const READ_POS_DONE_MARGIN_PX = 24;
  const READ_POS_TOP_THRESHOLD_PX = 20;
  const READ_POS_MIN_OVERFLOW_PX = 40;
  const READ_POS_MAX_OFFSET_ABS = 4000;
  const FORBIDDEN_POS_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

  function isValidReadPosId(id) {
    return typeof id === 'string' && id.trim().length > 0 && id.length <= 512 && !FORBIDDEN_POS_KEYS.has(id);
  }
  function clampReadPosOffset(v) {
    return Math.max(-READ_POS_MAX_OFFSET_ABS, Math.min(READ_POS_MAX_OFFSET_ABS, Math.round(v)));
  }
  /** 进度与有效性判定：>=95%（或距底 <=24px）视为读完；<=20px 或短文（<=clientHeight+40）不写并清除旧记录 */
  function evaluateReadProgress({scrollTop = 0, clientHeight = 0, scrollHeight = 0} = {}) {
    const top = Math.max(0, Number(scrollTop) || 0);
    const ch = Math.max(0, Number(clientHeight) || 0);
    const sh = Math.max(0, Number(scrollHeight) || 0);
    const shortArticle = sh <= 0 || ch <= 0 || sh <= ch + READ_POS_MIN_OVERFLOW_PX;
    const nearTop = top <= READ_POS_TOP_THRESHOLD_PX;
    const ratio = sh > 0 ? Math.min(1, (top + ch) / sh) : 0;
    const remaining = Math.max(0, sh - (top + ch));
    const finished = !shortArticle && (ratio >= READ_POS_DONE_RATIO || remaining <= READ_POS_DONE_MARGIN_PX);
    return {
      shortArticle,
      nearTop,
      finished,
      ratio,
      remaining,
      shouldSave: !shortArticle && !nearTop && !finished,
      shouldClear: shortArticle || nearTop || finished,
    };
  }
  /** 单条阅读位置记录规范化与字段强校验（非法字段静默丢弃，防脏数据崩溃） */
  function sanitizeReadPosEntry(raw) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
    let updatedAt = 0;
    if (raw.updatedAt !== undefined) {
      if (typeof raw.updatedAt !== 'number' || !Number.isFinite(raw.updatedAt) || raw.updatedAt < 0) return null;
      updatedAt = Math.floor(raw.updatedAt);
    }
    const kind = raw.kind === undefined ? 'block' : raw.kind;
    if (kind === 'scroll') {
      if (typeof raw.scrollTop !== 'number' || !Number.isFinite(raw.scrollTop)) return null;
      const scrollTop = Math.round(raw.scrollTop);
      if (scrollTop <= READ_POS_TOP_THRESHOLD_PX || scrollTop > 1e7) return null;
      return {kind: 'scroll', scrollTop, updatedAt};
    }
    if (kind === 'block') {
      if (typeof raw.blockIndex !== 'number' || !Number.isInteger(raw.blockIndex) || raw.blockIndex < 0 || raw.blockIndex >= 100000) return null;
      if (typeof raw.offsetPx !== 'number' || !Number.isFinite(raw.offsetPx)) return null;
      const source = raw.source === undefined ? 'blocks' : raw.source;
      if (source !== 'blocks' && source !== 'p') return null;
      return {
        kind: 'block',
        source,
        blockIndex: raw.blockIndex,
        offsetPx: clampReadPosOffset(raw.offsetPx),
        updatedAt,
      };
    }
    return null;
  }
  function pruneReadPosMap(map, maxEntries = READ_POS_MAX_ENTRIES) {
    const cap = Number.isInteger(maxEntries) && maxEntries > 0 ? maxEntries : READ_POS_MAX_ENTRIES;
    const rows = [];
    if (map && typeof map === 'object' && !Array.isArray(map)) {
      const keys = Object.keys(map);
      for (let i = 0; i < keys.length; i++) {
        const id = keys[i];
        if (!isValidReadPosId(id)) continue;
        const clean = sanitizeReadPosEntry(map[id]);
        if (clean) rows.push({id, entry: clean, order: i});
      }
    }
    if (rows.length > cap) {
      rows.sort((a, b) => (b.entry.updatedAt - a.entry.updatedAt) || (b.order - a.order));
      rows.length = cap;
      rows.sort((a, b) => (a.entry.updatedAt - b.entry.updatedAt) || (a.order - b.order));
    }
    const out = {};
    for (const r of rows) out[r.id] = r.entry;
    return out;
  }
  /** 安全解析 localStorage JSON（100% try/catch，损坏/非对象/脏字段静默降级为空映射） */
  function parseReadPosMap(rawJson, maxEntries = READ_POS_MAX_ENTRIES) {
    if (typeof rawJson !== 'string' || !rawJson.trim()) return {};
    try {
      const parsed = JSON.parse(rawJson);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
      return pruneReadPosMap(parsed, maxEntries);
    } catch (e) {
      return {};
    }
  }
  function serializeReadPosMap(map, maxEntries = READ_POS_MAX_ENTRIES) {
    try {
      return JSON.stringify(pruneReadPosMap(map, maxEntries));
    } catch (e) {
      return '{}';
    }
  }
  /** 不可变 LRU 写入：更新 updatedAt 并将当前文章置为最新，超出 maxEntries 自动淘汰最旧记录 */
  function upsertReadPos(map, id, entry, opts = {}) {
    const cap = Number.isInteger(opts.maxEntries) && opts.maxEntries > 0 ? opts.maxEntries : READ_POS_MAX_ENTRIES;
    const base = pruneReadPosMap(map, cap);
    if (!isValidReadPosId(id) || !entry || typeof entry !== 'object') return base;
    let maxTs = 0;
    for (const k of Object.keys(base)) {
      if (base[k].updatedAt > maxTs) maxTs = base[k].updatedAt;
    }
    const ts = entry.updatedAt !== undefined ? entry.updatedAt
      : (opts.now !== undefined ? opts.now : Math.max(Date.now(), maxTs + 1));
    const clean = sanitizeReadPosEntry({...entry, updatedAt: ts});
    if (!clean) return base;
    const next = {};
    for (const k of Object.keys(base)) {
      if (k !== id) next[k] = base[k];
    }
    next[id] = clean;
    return pruneReadPosMap(next, cap);
  }
  function deleteReadPos(map, id) {
    const base = pruneReadPosMap(map, READ_POS_MAX_ENTRIES);
    if (!isValidReadPosId(id) || !own(base, id)) return base;
    const next = {};
    for (const k of Object.keys(base)) {
      if (k !== id) next[k] = base[k];
    }
    return next;
  }
  /** 在主正文子块视口矩形列表中定位顶部第一个可见块序号与相对 #articleBody 顶沿的偏移量 */
  function findFirstVisibleBlockAnchor(blockRects, bodyTop, {source = 'blocks', minVisiblePx = 1} = {}) {
    if (!Array.isArray(blockRects) || !blockRects.length) return null;
    const topEdge = Number(bodyTop) || 0;
    const minVis = Math.max(0, Number(minVisiblePx) || 0);
    const src = source === 'p' ? 'p' : 'blocks';
    for (let i = 0; i < blockRects.length; i++) {
      const r = blockRects[i];
      if (!r) continue;
      const top = Number(r.top);
      const bottom = Number(r.bottom);
      const height = r.height !== undefined ? Number(r.height) : (bottom - top);
      if (!Number.isFinite(top) || !Number.isFinite(bottom)) continue;
      if (height <= 0 && bottom <= top) continue;
      if (bottom > topEdge + minVis) {
        return {
          kind: 'block',
          source: src,
          blockIndex: i,
          offsetPx: clampReadPosOffset(top - topEdge),
        };
      }
    }
    return null;
  }
  /** 根据块级锚点与实时视口坐标计算恢复后的目标 scrollTop（钳位在 [0, maxScroll]，兼容 Aa 调字号重排） */
  function calcRestoreScrollTop(entry, {scrollTop = 0, bodyTop = 0, blockRect = null, maxScroll = Infinity} = {}) {
    const clean = sanitizeReadPosEntry(entry);
    if (!clean) return null;
    const hi = Number.isFinite(maxScroll) ? Math.max(0, Math.round(maxScroll)) : Infinity;
    if (clean.kind === 'scroll') {
      return Math.max(0, Math.min(hi, clean.scrollTop));
    }
    if (!blockRect || typeof blockRect.top !== 'number' || !Number.isFinite(blockRect.top)) return null;
    const blockHeight = Number.isFinite(blockRect.height)
      ? Math.max(0, blockRect.height)
      : (Number.isFinite(blockRect.bottom) ? Math.max(0, blockRect.bottom - blockRect.top) : 0);
    let effectiveOffset = clean.offsetPx;
    if (effectiveOffset < 0 && blockHeight > 0 && -effectiveOffset >= blockHeight - 4) {
      effectiveOffset = -Math.max(0, Math.round(blockHeight - Math.min(24, Math.floor(blockHeight / 2))));
    }
    const raw = Math.round((Number(scrollTop) || 0) + (blockRect.top - (Number(bodyTop) || 0)) - effectiveOffset);
    return Math.max(0, Math.min(hi, raw));
  }

  /* ---------- 最近看过纯函数（item:259 PR-1：本机最多 50 篇，零网络上传） ---------- */
  const RECENT_KEY = 'rebang_recent_v1';
  const RECENT_MAX_ENTRIES = 50;
  const RECENT_TITLE_MAX = 160;
  const RECENT_TITLE_CAP = 320;
  const RECENT_META_CAP = 200;

  function isValidRecentId(id) {
    return typeof id === 'string' && id.trim().length > 0 && id.length <= 512 && !FORBIDDEN_POS_KEYS.has(id);
  }
  function isRecentEligible(item) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return false;
    if (!isValidRecentId(item.id) || item.id.startsWith('hot-')) return false;
    if (item.hot) return false;
    if (item.kind !== 'news' && item.kind !== 'post') return false;
    return !display(item).held;
  }
  function clipChars(text, maxLen) {
    const chars = Array.from(String(text || ''));
    if (chars.length <= maxLen) return chars.join('');
    if (maxLen <= 1) return chars.slice(0, maxLen).join('');
    return chars.slice(0, maxLen - 1).join('').trimEnd() + '…';
  }
  /** 无标题博主帖兜底：取已过中文闸门的摘要首段并截断至 <=160 字，绝不取正文/HTML/未译原稿 */
  function recentFallbackTitle(summary, maxLen = RECENT_TITLE_MAX) {
    if (typeof summary !== 'string') return '';
    const paras = summary.split(/\r?\n+/).map(p => cardText(p).replace(/\s+/g, ' ').trim()).filter(Boolean);
    if (!paras.length) return '';
    return clipChars(paras[0], maxLen);
  }
  function recentTitleOf(item, d) {
    const shown = d || display(item);
    const title = typeof shown.title === 'string' ? shown.title.replace(/\s+/g, ' ').trim() : '';
    if (title) return clipChars(title, RECENT_TITLE_CAP);
    const fromSummary = recentFallbackTitle(shown.summary, RECENT_TITLE_MAX);
    if (fromSummary) return fromSummary;
    const src = typeof item.source_name === 'string' ? item.source_name.replace(/\s+/g, ' ').trim() : '';
    if (src) return clipChars(src, RECENT_TITLE_CAP);
    return item.kind === 'post' ? clipChars(bloggerName(item).replace(/\s+/g, ' ').trim(), RECENT_TITLE_CAP) : '';
  }
  function recentSafeUrlFor(item, previewOnly) {
    if (previewOnly && item.chinese_release !== true) return '';
    return strictHttpUrl(item.url);
  }
  function buildRecentRecord(item, opts = {}) {
    if (!isRecentEligible(item)) return null;
    const d = display(item);
    const previewOnly = Boolean(opts.previewOnly || isPreviewBlog(item));
    const ts = opts.now !== undefined ? Number(opts.now) : Date.now();
    if (!Number.isFinite(ts) || ts < 0) return null;
    const b = item.blogger && typeof item.blogger === 'object' ? item.blogger : null;
    const sourceName = typeof item.source_name === 'string' && item.source_name.trim()
      ? item.source_name.trim()
      : (item.kind === 'post' ? bloggerName(item).trim() : '');
    return sanitizeRecentEntry({
      id: item.id,
      kind: item.kind,
      title: recentTitleOf(item, d),
      source_id: typeof item.source_id === 'string' ? item.source_id.trim() : '',
      source_name: sourceName,
      channel: item.kind === 'news' && typeof item.channel === 'string' ? item.channel.trim() : '',
      platform: item.kind === 'post' ? String((b && b.platform) || item.platform || '').trim() : '',
      published_at: typeof item.published_at === 'string' ? item.published_at.trim() : '',
      url: recentSafeUrlFor(item, previewOnly),
      preview_only: previewOnly,
      viewed_at: Math.floor(ts),
    });
  }
  function sanitizeRecentEntry(raw) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
    if (!isValidRecentId(raw.id) || raw.id.startsWith('hot-')) return null;
    if (raw.kind !== 'news' && raw.kind !== 'post') return null;
    if (typeof raw.viewed_at !== 'number' || !Number.isFinite(raw.viewed_at) || raw.viewed_at < 0) return null;
    const str = (v, cap) => (typeof v === 'string' ? clipChars(v.replace(/\s+/g, ' ').trim(), cap) : '');
    const rawStr = (v, cap) => (typeof v === 'string' ? v.trim().slice(0, cap) : '');
    const rec = {
      id: raw.id,
      kind: raw.kind,
      title: str(raw.title, RECENT_TITLE_CAP),
      source_id: rawStr(raw.source_id, RECENT_META_CAP),
      source_name: str(raw.source_name, RECENT_META_CAP),
      channel: raw.kind === 'news' ? rawStr(raw.channel, 100) : '',
      platform: raw.kind === 'post' ? rawStr(raw.platform, 64) : '',
      published_at: rawStr(raw.published_at, 64),
      url: strictHttpUrl(raw.url),
      preview_only: raw.preview_only === true,
      viewed_at: Math.floor(raw.viewed_at),
    };
    if (!rec.title && rec.source_name) rec.title = rec.source_name;
    return rec;
  }
  function normalizeRecentList(rawList, maxEntries = RECENT_MAX_ENTRIES) {
    const cap = Number.isInteger(maxEntries) && maxEntries > 0 ? maxEntries : RECENT_MAX_ENTRIES;
    if (!Array.isArray(rawList)) return [];
    const cleaned = [];
    for (let i = 0; i < rawList.length; i++) {
      const entry = sanitizeRecentEntry(rawList[i]);
      if (entry) cleaned.push({entry, order: i});
    }
    cleaned.sort((a, b) => (b.entry.viewed_at - a.entry.viewed_at) || (a.order - b.order));
    const seen = new Set();
    const out = [];
    for (const row of cleaned) {
      if (seen.has(row.entry.id)) continue;
      seen.add(row.entry.id);
      out.push(row.entry);
      if (out.length >= cap) break;
    }
    return out;
  }
  function parseRecentList(rawJson, maxEntries = RECENT_MAX_ENTRIES) {
    if (typeof rawJson !== 'string' || !rawJson.trim()) return [];
    try {
      const parsed = JSON.parse(rawJson);
      return Array.isArray(parsed) ? normalizeRecentList(parsed, maxEntries) : [];
    } catch { return []; }
  }
  function serializeRecentList(list, maxEntries = RECENT_MAX_ENTRIES) {
    try {
      return JSON.stringify(normalizeRecentList(list, maxEntries));
    } catch { return '[]'; }
  }
  function upsertRecentList(list, item, opts = {}) {
    const cap = Number.isInteger(opts.maxEntries) && opts.maxEntries > 0 ? opts.maxEntries : RECENT_MAX_ENTRIES;
    const base = normalizeRecentList(list, cap);
    let maxTs = 0;
    for (const r of base) {
      if (r.viewed_at > maxTs) maxTs = r.viewed_at;
    }
    const ts = opts.now !== undefined ? opts.now : Math.max(Date.now(), maxTs + 1);
    const rec = buildRecentRecord(item, {now: ts, previewOnly: opts.previewOnly});
    if (!rec) return base;
    return normalizeRecentList([rec, ...base.filter(r => r.id !== rec.id)], cap);
  }
  function removeRecentItem(list, id) {
    const base = normalizeRecentList(list, RECENT_MAX_ENTRIES);
    if (!isValidRecentId(id)) return base;
    return base.filter(r => r.id !== id);
  }
  function clearRecentList() { return []; }
  function resolveRecentStorage(storage) {
    if (storage !== undefined) return storage;
    try { return typeof localStorage !== 'undefined' ? localStorage : null; } catch { return null; }
  }
  function loadRecent(storage) {
    const st = resolveRecentStorage(storage);
    if (!st || typeof st.getItem !== 'function') return [];
    try { return parseRecentList(st.getItem(RECENT_KEY), RECENT_MAX_ENTRIES); } catch { return []; }
  }
  /** 跨标签安全写入：每次均先重读当前存储再合并落盘，写盘异常不抛错并返回 {ok:false} */
  function recordRecent(item, opts = {}, storage) {
    const st = resolveRecentStorage(storage);
    const cur = loadRecent(st);
    if (!isRecentEligible(item)) return {ok: true, saved: false, list: cur};
    const next = upsertRecentList(cur, item, opts);
    if (!st || typeof st.setItem !== 'function') return {ok: false, saved: false, list: cur};
    try {
      st.setItem(RECENT_KEY, serializeRecentList(next, RECENT_MAX_ENTRIES));
      return {ok: true, saved: true, list: next};
    } catch (error) {
      return {ok: false, saved: false, list: cur, error};
    }
  }
  function deleteRecent(id, storage) {
    const st = resolveRecentStorage(storage);
    const cur = loadRecent(st);
    const next = removeRecentItem(cur, id);
    if (!st || typeof st.setItem !== 'function') return {ok: false, list: cur};
    try {
      st.setItem(RECENT_KEY, serializeRecentList(next, RECENT_MAX_ENTRIES));
      return {ok: true, list: next};
    } catch (error) {
      return {ok: false, list: cur, error};
    }
  }
  function clearRecent(storage) {
    const st = resolveRecentStorage(storage);
    const cur = loadRecent(st);
    if (!st || typeof st.setItem !== 'function') return {ok: false, list: cur};
    try {
      st.setItem(RECENT_KEY, '[]');
      return {ok: true, list: []};
    } catch (error) {
      return {ok: false, list: cur, error};
    }
  }

  /* ---------- 搜索组合筛选纯函数（item:259 PR-2：100% 纯前端平台归类 + 固定 UTC+8 北京日期） ---------- */
  const BEIJING_OFFSET_MS = 8 * 3600 * 1000;
  const ISO_DATE_TZ_RE = /^(\d{4})-(\d{2})-(\d{2})(?:[T\s]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?(?:[Zz]|[+-]\d{2}:?\d{2})$/;
  const SEARCH_CHANNEL_SCOPES = [
    {value: 'news:current', slug: 'current', label: '时事'},
    {value: 'news:finance', slug: 'finance', label: '财经'},
    {value: 'news:tech-ai', slug: 'tech-ai', label: '科技与 AI'},
    {value: 'news:digital', slug: 'digital', label: '数码'},
    {value: 'news:tools', slug: 'tools', label: '工具与项目'},
  ];
  const SEARCH_CHANNEL_SET = new Set(SEARCH_CHANNEL_SCOPES.map(s => s.slug));
  const SEARCH_PLATFORM_SCOPES = [
    {value: 'post:telegram', platform: 'telegram', label: '电报'},
    {value: 'post:x', platform: 'x', label: '推特'},
    {value: 'post:blog', platform: 'blog', label: '博客'},
    {value: 'post:jike', platform: 'jike', label: '即刻'},
    {value: 'post:weibo', platform: 'weibo', label: '微博'},
    {value: 'post:wechat', platform: 'wechat', label: '公众号'},
    {value: 'post:youtube', platform: 'youtube', label: '油管'},
  ];
  const SEARCH_PLATFORM_SET = new Set(SEARCH_PLATFORM_SCOPES.map(s => s.platform));
  const SEARCH_DATE_OPTIONS = [
    {value: 'all', label: '全部日期'},
    {value: 'today', label: '今天'},
    {value: '7d', label: '近 7 天'},
    {value: '30d', label: '近 30 天'},
  ];
  const POST_SOURCE_PREFIXES = [
    ['blog-', 'blog'],
    ['x-', 'x'],
    ['weibo-', 'weibo'],
    ['jike-', 'jike'],
    ['wechat-', 'wechat'],
    ['youtube-', 'youtube'],
    ['yt-', 'youtube'],
    ['telegram-', 'telegram'],
    ['tg-', 'telegram'],
  ];

  /** 纯前端博主平台归类：非电报前缀映射对应平台，其余裸 source_id（含 19 个无前缀电报频道）一律归 telegram */
  function inferPostPlatform(sourceIdOrEntry) {
    let sid = '';
    let explicit = '';
    if (typeof sourceIdOrEntry === 'string') {
      sid = sourceIdOrEntry.trim();
    } else if (sourceIdOrEntry && typeof sourceIdOrEntry === 'object') {
      if (sourceIdOrEntry.kind && sourceIdOrEntry.kind !== 'post') return '';
      if (typeof sourceIdOrEntry.source_id === 'string') sid = sourceIdOrEntry.source_id.trim();
      const b = sourceIdOrEntry.blogger && typeof sourceIdOrEntry.blogger === 'object' ? sourceIdOrEntry.blogger : null;
      const rawPlat = (b && typeof b.platform === 'string' ? b.platform : (typeof sourceIdOrEntry.platform === 'string' ? sourceIdOrEntry.platform : '')).trim().toLowerCase();
      if (SEARCH_PLATFORM_SET.has(rawPlat)) explicit = rawPlat;
    }
    if (sid) {
      const lower = sid.toLowerCase();
      for (let i = 0; i < POST_SOURCE_PREFIXES.length; i++) {
        const prefix = POST_SOURCE_PREFIXES[i][0];
        if (lower.startsWith(prefix) && sid.length > prefix.length) return POST_SOURCE_PREFIXES[i][1];
      }
      return 'telegram';
    }
    return explicit;
  }

  /** 统一搜索范围键：新闻 -> news:<channel>，博主 -> post:<platform>，其它返回空串 */
  function searchScopeOf(entry) {
    if (!entry || typeof entry !== 'object') return '';
    if (entry.kind === 'news') {
      const raw = String(entry.channel || '').trim().toLowerCase();
      const slug = raw === 'world' ? 'current' : raw;
      return SEARCH_CHANNEL_SET.has(slug) ? `news:${slug}` : '';
    }
    if (entry.kind === 'post') {
      const plat = inferPostPlatform(entry);
      return plat ? `post:${plat}` : '';
    }
    return '';
  }

  /** 严格解析带时区 ISO 字符串 / Date / 有限毫秒时间戳为 UTC epoch ms（不依赖本地时区） */
  function parseUtcMs(v) {
    if (v instanceof Date) {
      const ms = v.getTime();
      return Number.isFinite(ms) ? ms : NaN;
    }
    if (typeof v === 'number') return Number.isFinite(v) ? v : NaN;
    if (typeof v !== 'string') return NaN;
    const s = v.trim();
    if (!s) return NaN;
    const m = ISO_DATE_TZ_RE.exec(s);
    if (!m) return NaN;
    const y = Number(m[1]), mo = Number(m[2]), d = Number(m[3]);
    if (mo < 1 || mo > 12 || d < 1 || d > new Date(Date.UTC(y, mo, 0)).getUTCDate()) return NaN;
    const ms = Date.parse(s);
    return Number.isFinite(ms) ? ms : NaN;
  }

  /** 按固定 UTC+8 偏移计算北京日期键 YYYY-MM-DD（无 Intl.DateTimeFormat，非法或缺失返回空串） */
  function beijingDateKey(v) {
    const ms = parseUtcMs(v);
    if (!Number.isFinite(ms)) return '';
    const d = new Date(ms + BEIJING_OFFSET_MS);
    const y = d.getUTCFullYear();
    const mo = String(d.getUTCMonth() + 1).padStart(2, '0');
    const day = String(d.getUTCDate()).padStart(2, '0');
    return `${y}-${mo}-${day}`;
  }

  function shiftBeijingDateKey(dateKey, deltaDays) {
    if (typeof dateKey !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(dateKey)) return '';
    const [y, mo, d] = dateKey.split('-').map(Number);
    const shifted = new Date(Date.UTC(y, mo - 1, d + deltaDays));
    const sy = shifted.getUTCFullYear();
    const sm = String(shifted.getUTCMonth() + 1).padStart(2, '0');
    const sd = String(shifted.getUTCDate()).padStart(2, '0');
    return `${sy}-${sm}-${sd}`;
  }

  /** 计算当前北京日期下的筛选闭区间 [min, max]（含今天）；每次动态重算不缓存 */
  function beijingDateRangeBounds(range, now) {
    if (!range || range === 'all') return null;
    const ref = now === undefined || now === null ? Date.now() : (typeof now === 'function' ? now() : now);
    const today = beijingDateKey(ref);
    if (!today) return null;
    if (range === 'today') return {min: today, max: today};
    if (range === '7d') return {min: shiftBeijingDateKey(today, -6), max: today};
    if (range === '30d') return {min: shiftBeijingDateKey(today, -29), max: today};
    return null;
  }

  function matchesBeijingDateRange(dateKey, range, now) {
    if (!range || range === 'all') return true;
    if (typeof dateKey !== 'string' || !dateKey) return false;
    const bounds = beijingDateRangeBounds(range, now);
    if (!bounds) return false;
    return dateKey >= bounds.min && dateKey <= bounds.max;
  }

  /* ---------- v3.0 瑞士锐报阅读偏好（sg_reader_prefs_v1：浅/深/跟随系统，旧 sepia/暖纸自动平滑映射为 light）---------- */
  const READER_PREFS_KEY = 'sg_reader_prefs_v1';
  const READER_THEMES = ['light', 'dark', 'system'];
  const LEGACY_LIGHT_THEMES = new Set(['sepia', 'warm', 'paper', 'eye', 'eyecare']);
  const READER_FONTS = ['sys', 'sans', 'serif', 'kai'];
  const READER_LINE_HEIGHTS = ['compact', 'normal', 'loose'];
  const READER_COL_WIDTHS = ['narrow', 'normal', 'wide'];
  const READER_FONT_SIZE_MIN = 15;
  const READER_FONT_SIZE_MAX = 22;
  const READER_CHARS_PER_MIN = 400;
  const DEFAULT_READER_PREFS = Object.freeze({
    theme: 'light',
    font: 'sys',
    fontSize: 17,
    lineHeight: 'normal',
    colWidth: 'normal',
  });
  function normalizeReaderTheme(raw) {
    const key = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
    if (READER_THEMES.includes(key)) return key;
    if (LEGACY_LIGHT_THEMES.has(key)) return 'light';
    return DEFAULT_READER_PREFS.theme;
  }
  function clampReaderFontSize(v) {
    const rawSize = Number(v);
    return Number.isFinite(rawSize)
      ? Math.max(READER_FONT_SIZE_MIN, Math.min(READER_FONT_SIZE_MAX, Math.round(rawSize)))
      : DEFAULT_READER_PREFS.fontSize;
  }
  function normalizeReaderFont(raw) {
    if (raw === 'system') return 'sys';
    return READER_FONTS.includes(raw) ? raw : DEFAULT_READER_PREFS.font;
  }
  function normalizeReaderLineHeight(raw) {
    if (READER_LINE_HEIGHTS.includes(raw)) return raw;
    const n = Number(raw);
    if (Number.isFinite(n)) {
      if (Math.abs(n - 1.6) < 0.02) return 'compact';
      if (Math.abs(n - 1.85) < 0.02) return 'normal';
      if (Math.abs(n - 2.05) < 0.02) return 'loose';
    }
    return DEFAULT_READER_PREFS.lineHeight;
  }
  function normalizeReaderColWidth(raw) {
    if (READER_COL_WIDTHS.includes(raw)) return raw;
    const s = typeof raw === 'string' ? raw.replace(/px$/i, '').trim() : raw;
    const n = Number(s);
    if (Number.isFinite(n)) {
      if (n === 580) return 'narrow';
      if (n === 680) return 'normal';
      if (n === 780) return 'wide';
    }
    return DEFAULT_READER_PREFS.colWidth;
  }
  function sanitizeReaderPrefs(raw) {
    const src = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
    const theme = normalizeReaderTheme(src.theme);
    const font = normalizeReaderFont(src.font);
    const fontSize = clampReaderFontSize(src.fontSize);
    const lineHeight = normalizeReaderLineHeight(src.lineHeight);
    const colWidth = normalizeReaderColWidth(src.colWidth);
    return {theme, font, fontSize, lineHeight, colWidth};
  }
  function parseReaderPrefs(rawJson) {
    if (typeof rawJson !== 'string' || !rawJson.trim()) return {prefs: {...DEFAULT_READER_PREFS}, hasExplicitTheme: false};
    try {
      const parsed = JSON.parse(rawJson);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        return {prefs: {...DEFAULT_READER_PREFS}, hasExplicitTheme: false};
      }
      const rawTheme = typeof parsed.theme === 'string' ? parsed.theme.trim().toLowerCase() : '';
      return {prefs: sanitizeReaderPrefs(parsed), hasExplicitTheme: READER_THEMES.includes(rawTheme) || LEGACY_LIGHT_THEMES.has(rawTheme)};
    } catch {
      return {prefs: {...DEFAULT_READER_PREFS}, hasExplicitTheme: false};
    }
  }
  function loadReaderPrefs(storage) {
    const st = resolveRecentStorage(storage);
    if (!st || typeof st.getItem !== 'function') return {prefs: {...DEFAULT_READER_PREFS}, hasExplicitTheme: false};
    try { return parseReaderPrefs(st.getItem(READER_PREFS_KEY)); } catch { return {prefs: {...DEFAULT_READER_PREFS}, hasExplicitTheme: false}; }
  }
  function saveReaderPrefs(prefs, storage) {
    const clean = sanitizeReaderPrefs(prefs);
    const st = resolveRecentStorage(storage);
    if (!st || typeof st.setItem !== 'function') return {ok: false, prefs: clean};
    try {
      st.setItem(READER_PREFS_KEY, JSON.stringify(clean));
      return {ok: true, prefs: clean};
    } catch (error) {
      return {ok: false, prefs: clean, error};
    }
  }

  const WORKBENCH_KEY = 'sg_workbench_v1';
  const LIST_WIDTH_MIN = 300;
  const LIST_WIDTH_MAX = 420;
  const LIST_WIDTH_DEF = 344;
  function clampListWidth(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return LIST_WIDTH_DEF;
    return Math.max(LIST_WIDTH_MIN, Math.min(LIST_WIDTH_MAX, Math.round(n)));
  }
  function sanitizeWorkbenchPrefs(raw) {
    const src = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
    return {
      navCollapsed: src.navCollapsed === true,
      listWidth: clampListWidth(src.listWidth),
    };
  }
  function loadWorkbenchPrefs(storage) {
    const st = resolveRecentStorage(storage);
    if (!st || typeof st.getItem !== 'function') return {navCollapsed: false, listWidth: LIST_WIDTH_DEF};
    try {
      const raw = st.getItem(WORKBENCH_KEY);
      if (!raw) return {navCollapsed: false, listWidth: LIST_WIDTH_DEF};
      return sanitizeWorkbenchPrefs(JSON.parse(raw));
    } catch {
      return {navCollapsed: false, listWidth: LIST_WIDTH_DEF};
    }
  }
  function saveWorkbenchPrefs(prefs, storage) {
    const clean = sanitizeWorkbenchPrefs(prefs);
    const st = resolveRecentStorage(storage);
    if (!st || typeof st.setItem !== 'function') return {ok: false, prefs: clean};
    try {
      st.setItem(WORKBENCH_KEY, JSON.stringify(clean));
      return {ok: true, prefs: clean};
    } catch (error) {
      return {ok: false, prefs: clean, error};
    }
  }

  const READ_IDS_KEY = 'sg_read_ids_v1';
  const LEGACY_READ_KEY = 'rebang-v11-read';
  const READ_IDS_MAX = 6000;
  function isValidReadId(id) {
    return typeof id === 'string' && id.trim().length > 0 && id.length <= 512 && !FORBIDDEN_POS_KEYS.has(id);
  }
  function normalizeReadIds(rawList, max = READ_IDS_MAX) {
    const cap = Number.isInteger(max) && max > 0 ? max : READ_IDS_MAX;
    const arr = Array.isArray(rawList) ? rawList : [];
    const seen = new Set();
    const out = [];
    for (let i = arr.length - 1; i >= 0; i--) {
      const id = arr[i];
      if (!isValidReadId(id) || seen.has(id)) continue;
      seen.add(id);
      out.push(id);
      if (out.length >= cap) break;
    }
    out.reverse();
    return out;
  }
  function parseReadIds(rawJson, max = READ_IDS_MAX) {
    if (typeof rawJson !== 'string' || !rawJson.trim()) return [];
    try {
      const parsed = JSON.parse(rawJson);
      if (Array.isArray(parsed)) return normalizeReadIds(parsed, max);
      if (parsed && typeof parsed === 'object' && Array.isArray(parsed.ids)) return normalizeReadIds(parsed.ids, max);
      return [];
    } catch {
      return [];
    }
  }
  function loadReadIds(storage, max = READ_IDS_MAX) {
    const st = resolveRecentStorage(storage);
    if (!st || typeof st.getItem !== 'function') return [];
    let primary = [];
    let legacy = [];
    try { primary = parseReadIds(st.getItem(READ_IDS_KEY), max); } catch { primary = []; }
    try { legacy = parseReadIds(st.getItem(LEGACY_READ_KEY), max); } catch { legacy = []; }
    return normalizeReadIds(legacy.concat(primary), max);
  }
  function saveReadIds(ids, storage, max = READ_IDS_MAX) {
    const clean = normalizeReadIds(ids, max);
    const st = resolveRecentStorage(storage);
    if (!st || typeof st.setItem !== 'function') return {ok: false, ids: clean};
    try {
      st.setItem(READ_IDS_KEY, JSON.stringify(clean));
      return {ok: true, ids: clean};
    } catch (error) {
      return {ok: false, ids: clean, error};
    }
  }
  function addReadIds(currentIds, incomingIds, max = READ_IDS_MAX) {
    const base = normalizeReadIds(currentIds, max);
    const existing = new Set(base);
    const list = Array.isArray(incomingIds) ? incomingIds : [incomingIds];
    const addedIds = [];
    const seenAdded = new Set();
    const touched = [];
    for (const id of list) {
      if (!isValidReadId(id)) continue;
      touched.push(id);
      if (!existing.has(id) && !seenAdded.has(id)) {
        seenAdded.add(id);
        addedIds.push(id);
      }
    }
    const nextIds = normalizeReadIds(base.concat(touched), max);
    return {nextIds, addedIds};
  }
  function undoReadIds(currentIds, addedIds, max = READ_IDS_MAX) {
    const base = normalizeReadIds(currentIds, max);
    const drop = new Set(Array.isArray(addedIds) ? addedIds.filter(isValidReadId) : []);
    if (!drop.size) return base;
    return base.filter(id => !drop.has(id));
  }

  /* ---------- v2 PR-2：书页元信息、原文副标题、复制全文、今日导读与快捷键焦点拦截纯函数 ---------- */
  function formatNumberComma(n) {
    const num = Math.max(0, Math.round(Number(n) || 0));
    return String(num).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }
  function readingStats(item, d) {
    if (!item || typeof item !== 'object') return {chars: 0, minutes: 0, text: ''};
    if (isVideoPost(item)) return {chars: 0, minutes: 0, text: ''};
    const disp = d || display(item);
    const pending = disp.bodyPending && !(disp.blocks && disp.blocks.length);
    const blocks = articleBlocks(item, disp);
    const rawParts = pending
      ? [disp.summary]
      : blocks && blocks.length
        ? blocks.flatMap(b => blockText(b, false))
        : [disp.body || disp.summary];
    let chars = isBareForward(item) && !pending && !(blocks && blocks.length)
      ? articleLength('', [item.quote && item.quote.text])
      : articleLength(disp.title || '', rawParts);
    if (!Number.isFinite(chars) || chars <= 0) return {chars: 0, minutes: 0, text: ''};
    const minutes = Math.max(1, Math.round(chars / READER_CHARS_PER_MIN));
    return {chars, minutes, text: `约 ${minutes} 分钟 · ${formatNumberComma(chars)} 字`};
  }
  function originalSubtitleOf(item, d) {
    if (!item || typeof item !== 'object') return '';
    const disp = d || display(item);
    if (!disp.translated || !disp.orig || typeof disp.orig.title !== 'string') return '';
    const origTitle = disp.orig.title.trim();
    const zhTitle = String(disp.title || '').trim();
    if (!origTitle) return '';
    if (zhTitle && plainKey(origTitle) === plainKey(zhTitle)) return '';
    return origTitle;
  }
  /** 统一判定与解析站内独立原文正文（hasStandaloneOriginalBody / articleOriginalHTML / detailOriginalHTML 唯一源头）。
   *  回退顺序：d.orig.blocks（非空且渲染非空）→ item.blocks（仅 d.orig 存在且 d.blocks 为独立译文块或 bodyPending，且非空）
   *  → d.orig.body.trim() → d.orig.summary.trim()（仅 subscription_preview 博主帖保留 o.title 兜底）。 */
  function resolveStandaloneOriginal(item, d, opts = {}) {
    if (!item || typeof item !== 'object') return null;
    const disp = d || display(item);
    if (!disp || !disp.translated || !disp.orig) return null;
    const o = disp.orig;
    const links = Boolean(opts.links);
    const title = typeof o.title === 'string' ? o.title.trim() : '';
    if (Array.isArray(o.blocks) && o.blocks.length > 0) {
      const html = blocksHTML(o.blocks, links);
      if (html) return {kind: 'blocks', html: `<div class="art-blocks">${html}</div>`, title};
    }
    const pending = disp.bodyPending && !(disp.blocks && disp.blocks.length);
    const hasIndependentTranslatedBlocks = Array.isArray(disp.blocks) && disp.blocks.length > 0 && item.blocks !== disp.blocks;
    if ((pending || hasIndependentTranslatedBlocks) && Array.isArray(item.blocks) && item.blocks.length > 0) {
      const html = blocksHTML(item.blocks, links);
      if (html) return {kind: 'blocks', html: `<div class="art-blocks">${html}</div>`, title};
    }
    const body = typeof o.body === 'string' ? o.body.trim() : '';
    if (body) {
      return {kind: 'text', text: body, html: links ? linkify(body) : esc(body), title};
    }
    const summary = typeof o.summary === 'string' ? o.summary.trim() : '';
    if (summary) {
      return {kind: 'text', text: summary, html: links ? linkify(summary) : esc(summary), title};
    }
    if (item.kind === 'post' && item.subscription_preview === true && title) {
      return {kind: 'text', text: title, html: links ? linkify(title) : esc(title), title};
    }
    return null;
  }
  function hasStandaloneOriginalBody(item, d) {
    return resolveStandaloneOriginal(item, d, {links: Boolean(item && item.kind === 'post')}) !== null;
  }
  function articleOriginalHTML(item, d, opts = {}) {
    const resolved = resolveStandaloneOriginal(item, d, {links: false});
    if (!resolved) return '';
    const heading = opts.includeTitle && resolved.title ? `<h4>${esc(resolved.title)}</h4>` : '';
    return `${heading}${resolved.html}`;
  }
  const ORIG_REF_RE = /^[0-9a-f]{32}$/;
  function validOrigRef(ref) {
    return typeof ref === 'string' && ORIG_REF_RE.test(ref);
  }
  function isPreviewOrigExcluded(item) {
    if (!item || typeof item !== 'object') return false;
    if (item.preview_policy || item.subscription_preview) return true;
    if (item.kind === 'post') {
      const plat = item.blogger && typeof item.blogger === 'object' ? item.blogger.platform : '';
      if (plat === 'youtube') return true;
      if (plat === 'blog') return item.orig_eligible !== true || isPreviewOnlyPost(item);
    }
    return false;
  }
  function itemOrigRef(item) {
    if (!item || typeof item !== 'object' || isPreviewOrigExcluded(item)) return '';
    return validOrigRef(item.orig_ref) ? item.orig_ref : '';
  }
  function hasArticleOriginal(item, d) {
    if (!item || typeof item !== 'object') return false;
    if (itemOrigRef(item)) return true;
    return hasStandaloneOriginalBody(item, d);
  }
  /** 与后端 rebang/chinese_news.py `_block_texts(blocks)`（captions=False, finance_tables=False）完全一致的纯文本槽计数。 */
  function countBlockTextSlots(blocks) {
    if (!Array.isArray(blocks)) return 0;
    let total = 0;
    for (const b of blocks) {
      if (!b || typeof b !== 'object') continue;
      if (b.type === 'p' || b.type === 'h' || b.type === 'quote' || b.type === 'pre') {
        total += 1;
      } else if ((b.type === 'ul' || b.type === 'ol') && Array.isArray(b.items)) {
        total += b.items.length;
      }
    }
    return total;
  }
  /** 校验按需拉回的 `data/orig/<orig_ref>.json` 并构建纯文本渲染模型（零 URL / 零 HTML / 零图片重复）。 */
  function buildOrigRenderModel(payload, item, d) {
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
      return {ok: false, reason: 'invalid'};
    }
    if (payload.v !== 1) return {ok: false, reason: 'invalid'};
    if (!item || typeof item !== 'object' || typeof item.id !== 'string' || !item.id || payload.id !== item.id) {
      return {ok: false, reason: 'invalid'};
    }
    if (payload.title !== undefined && typeof payload.title !== 'string') {
      return {ok: false, reason: 'invalid'};
    }
    if (payload.summary !== undefined && typeof payload.summary !== 'string') {
      return {ok: false, reason: 'invalid'};
    }
    const title = typeof payload.title === 'string' ? payload.title.trim() : '';
    const rawSummary = typeof payload.summary === 'string' ? payload.summary.trim() : '';
    const summary = rawSummary && (!title || plainKey(rawSummary) !== plainKey(title)) ? rawSummary : '';

    if (Object.prototype.hasOwnProperty.call(payload, 'texts') && payload.texts !== undefined) {
      if (!Array.isArray(payload.texts) || !payload.texts.length || !payload.texts.every(t => typeof t === 'string')) {
        return {ok: false, reason: 'invalid'};
      }
      const disp = d || display(item);
      const pubBlocks = articleBlocks(item, disp);
      if (!Array.isArray(pubBlocks) || !pubBlocks.length) {
        return {ok: false, reason: 'mismatch'};
      }
      const expectedSlots = countBlockTextSlots(pubBlocks);
      if (expectedSlots !== payload.texts.length) {
        return {ok: false, reason: 'mismatch'};
      }
      const origBlocks = [];
      let cursor = 0;
      let hasNonEmptyText = false;
      for (const b of pubBlocks) {
        if (!b || typeof b !== 'object') continue;
        if (b.type === 'p' || b.type === 'quote' || b.type === 'pre') {
          const slot = cursor++;
          const text = payload.texts[slot];
          if (text.trim()) hasNonEmptyText = true;
          origBlocks.push({type: b.type, text, slot});
        } else if (b.type === 'h') {
          const slot = cursor++;
          const text = payload.texts[slot];
          if (text.trim()) hasNonEmptyText = true;
          const level = Number.isInteger(b.level) && b.level >= 1 && b.level <= 6 ? b.level : 2;
          origBlocks.push({type: 'h', level, text, slot});
        } else if ((b.type === 'ul' || b.type === 'ol') && Array.isArray(b.items)) {
          const slot = cursor;
          const items = payload.texts.slice(cursor, cursor + b.items.length);
          cursor += b.items.length;
          if (items.some(t => t.trim())) hasNonEmptyText = true;
          if (items.length) origBlocks.push({type: b.type, items, slot});
        } else if (b.type === 'hr') {
          origBlocks.push({type: 'hr'});
        }
        // img 块与其他非文本块跳过（不引入外链 URL、不重复出图）
      }
      if (!hasNonEmptyText && !title && !summary) {
        return {ok: false, reason: 'empty'};
      }
      return {ok: true, mode: 'texts', title, summary, blocks: origBlocks};
    }

    if (payload.body !== undefined && typeof payload.body !== 'string') {
      return {ok: false, reason: 'invalid'};
    }
    const rawBody = typeof payload.body === 'string' ? payload.body.trim() : '';
    if (rawBody) {
      const paragraphs = rawBody.replace(/\r\n?/g, '\n').split(/\n+/).map(x => x.trim()).filter(Boolean);
      const distinctSummary = summary && plainKey(summary) !== plainKey(rawBody) ? summary : '';
      return {ok: true, mode: 'body', title, summary: distinctSummary, paragraphs};
    }

    if (title || summary) {
      return {ok: true, mode: 'meta-only', title, summary, note: '仅含原文标题/摘要'};
    }
    return {ok: false, reason: 'empty'};
  }
  /** 定位当前视口首个可见文本槽（供切「看原文」时精确对齐对应英文段落，绝不猜配）。 */
  function findFirstVisibleSlotAnchor(entries, bodyTop, {minVisiblePx = 1} = {}) {
    if (!Array.isArray(entries) || !entries.length) return null;
    const topEdge = Number(bodyTop) || 0;
    const minVis = Math.max(0, Number(minVisiblePx) || 0);
    for (const item of entries) {
      if (!item || typeof item !== 'object') continue;
      const slot = item.slot;
      if (!Number.isInteger(slot) || slot < 0) continue;
      const top = Number(item.top);
      const bottom = Number(item.bottom);
      const height = item.height !== undefined ? Number(item.height) : (bottom - top);
      if (!Number.isFinite(top) || !Number.isFinite(bottom)) continue;
      if (height <= 0 && bottom <= top) continue;
      if (bottom > topEdge + minVis) {
        return {slot, offsetPx: clampReadPosOffset(top - topEdge)};
      }
    }
    return null;
  }
  /** 计算原文对应槽块的目标 scrollTop，钳位在 [0, maxScroll]，若当前段已被滚掉半截则对齐到该原文段段首。 */
  function calcOrigSlotScrollTop({scrollTop = 0, bodyTop = 0, bodyHeight = 0, targetTop = 0, maxScroll = Infinity, offsetPx = 0} = {}) {
    const sTop = Number(scrollTop);
    const bTop = Number(bodyTop);
    const tTop = Number(targetTop);
    const bH = Number(bodyHeight);
    const off = Number(offsetPx);
    if (!Number.isFinite(sTop) || !Number.isFinite(bTop) || !Number.isFinite(tTop)) return null;
    const safeOff = Number.isFinite(off) ? off : 0;
    let desiredOffset = safeOff;
    if (safeOff < 0) {
      desiredOffset = 12;
    } else if (Number.isFinite(bH) && bH > 0) {
      desiredOffset = Math.min(safeOff, Math.max(12, Math.floor(bH * 0.45)));
    }
    const raw = Math.round(sTop + (tTop - bTop) - desiredOffset);
    const hi = Number.isFinite(maxScroll) ? Math.max(0, Math.round(maxScroll)) : Infinity;
    return Math.max(0, Math.min(hi, raw));
  }
  function serializeBlocksPlain(blocks) {
    if (!Array.isArray(blocks) || !blocks.length) return '';
    const lines = [];
    for (const b of blocks) {
      if (!b || typeof b !== 'object') continue;
      if (b.type === 'h' && b.text) {
        const lvl = Math.min(4, Math.max(2, Number(b.level) || 2));
        lines.push(`${'#'.repeat(lvl)} ${String(b.text).trim()}`);
      } else if (b.type === 'p' && b.text) {
        lines.push(String(b.text).trim());
      } else if (b.type === 'quote' && b.text) {
        lines.push(String(b.text).trim().split('\n').map(l => `> ${l}`).join('\n'));
      } else if (b.type === 'ul' && Array.isArray(b.items)) {
        const items = b.items.map(x => String(x || '').trim()).filter(Boolean).map(x => `- ${x}`);
        if (items.length) lines.push(items.join('\n'));
      } else if (b.type === 'ol' && Array.isArray(b.items)) {
        const items = b.items.map(x => String(x || '').trim()).filter(Boolean).map((x, idx) => `${idx + 1}. ${x}`);
        if (items.length) lines.push(items.join('\n'));
      } else if (b.type === 'pre' && b.text) {
        lines.push('```\n' + String(b.text).trim() + '\n```');
      } else if (b.type === 'hr') {
        lines.push('---');
      } else if (b.type === 'img' && b.alt) {
        lines.push(`[图片：${String(b.alt).trim()}]`);
      }
    }
    return lines.filter(Boolean).join('\n\n');
  }
  function formatArticlePlainText(item, d) {
    if (!item || typeof item !== 'object') return '';
    const disp = d || display(item);
    const sections = [];
    const title = String(disp.title || item.title || '').trim();
    if (title) sections.push(`# ${title}`);
    const origSub = originalSubtitleOf(item, disp);
    if (origSub) sections.push(`> ${origSub}`);
    const src = item.kind === 'post' ? bloggerName(item) : (item.source_name || '');
    const when = fmtFull(item.published_at);
    const metaParts = [];
    if (src) metaParts.push(`来源：${src}`);
    if (when) metaParts.push(when);
    const safeUrl = safeHttpUrl(item.url);
    const metaLines = [];
    if (metaParts.length) metaLines.push(metaParts.join(' · '));
    if (safeUrl) metaLines.push(`原文：${safeUrl}`);
    if (metaLines.length) sections.push(metaLines.join('\n'));
    const blocks = articleBlocks(item, disp);
    let bodyText = '';
    if (blocks && blocks.length) {
      bodyText = serializeBlocksPlain(blocks);
    } else if (isBareForward(item) && item.quote && item.quote.text) {
      bodyText = String(item.quote.text).trim();
    } else {
      bodyText = String(disp.body || disp.summary || '').trim();
    }
    if (bodyText) sections.push(bodyText);
    return sections.filter(Boolean).join('\n\n').trim();
  }
  function readerGreeting(now) {
    const d = toDate(now || new Date()) || new Date();
    const hour = Number(parts(d).hour);
    if (hour >= 5 && hour < 12) {
      return {period: 'morning', heading: '早。先读一篇，再开始今天', sub: '从左侧挑一篇，正文会在这里排成书页。'};
    }
    if (hour >= 12 && hour < 18) {
      return {period: 'afternoon', heading: '午后好。挑一篇慢慢读', sub: '从左侧挑一篇，正文会在这里排成书页。'};
    }
    return {period: 'evening', heading: '晚上好。挑一篇收尾今天', sub: '从左侧挑一篇，正文会在这里排成书页。'};
  }
  function selectGuideItems({briefDoc = null, briefIndex = null, fallbackItems = [], max = 5} = {}) {
    const cap = Number.isInteger(max) && max > 0 ? max : 5;
    const isTodayBrief = Boolean(
      briefDoc && typeof briefDoc === 'object' && briefDoc.schema === 'rebang.brief/1'
      && (!briefIndex || !briefIndex.today || !briefDoc.date || briefDoc.date === briefIndex.today)
    );
    if (isTodayBrief) {
      const picked = [];
      const seen = new Set();
      const groups = Array.isArray(briefDoc.groups) ? briefDoc.groups : [];
      for (const g of groups) {
        const list = g && Array.isArray(g.items) ? g.items : [];
        for (const it of list) {
          const id = it && it.item_id;
          const title = String((it && (it.title_zh || it.title)) || '').trim();
          if (!id || !title || seen.has(id)) continue;
          seen.add(id);
          picked.push({
            id,
            title,
            source: String(it.author || it.source_name || it.platform || '').trim(),
            published_at: it.published_at || '',
            url: safeHttpUrl(it.url) || '',
            fromBrief: true,
          });
          if (picked.length >= cap) break;
        }
        if (picked.length >= cap) break;
      }
      if (picked.length < cap && Array.isArray(briefDoc.channels)) {
        for (const chItem of briefDoc.channels) {
          const id = chItem && chItem.item_id;
          const title = String((chItem && (chItem.title_zh || chItem.title)) || '').trim();
          if (!id || !title || seen.has(id)) continue;
          seen.add(id);
          picked.push({
            id,
            title,
            source: String(chItem.source_name || chItem.author || chItem.channel || '').trim(),
            published_at: chItem.published_at || '',
            url: safeHttpUrl(chItem.url) || '',
            fromBrief: true,
          });
          if (picked.length >= cap) break;
        }
      }
      if (picked.length) {
        return {source: 'brief', date: briefDoc.date || '', items: picked};
      }
    }
    const listOut = [];
    const seenList = new Set();
    for (const it of (Array.isArray(fallbackItems) ? fallbackItems : [])) {
      if (!it || !it.id || seenList.has(it.id)) continue;
      const disp = display(it);
      if (disp.held) continue;
      const rawTitle = String(disp.title || it.title || disp.summary || '').trim();
      const plat = it.blogger && it.blogger.platform;
      const guarded = guardLongPostTitle(rawTitle, '', plat);
      const title = guarded.title || rawTitle;
      if (!title) continue;
      seenList.add(it.id);
      listOut.push({
        id: it.id,
        title,
        source: String(it.kind === 'post' ? bloggerName(it) : (it.source_name || channelName(it.channel) || '')).trim(),
        published_at: it.published_at || '',
        url: safeHttpUrl(it.url) || '',
        fromBrief: false,
      });
      if (listOut.length >= cap) break;
    }
    if (listOut.length) {
      return {source: 'list', date: '', items: listOut};
    }
    return {source: 'empty', date: '', items: []};
  }
  function isEditableTarget(target) {
    if (!target || typeof target !== 'object') return false;
    const tag = typeof target.tagName === 'string' ? target.tagName.toUpperCase() : '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
    if (target.isContentEditable === true) return true;
    if (typeof target.getAttribute === 'function') {
      const ce = target.getAttribute('contenteditable');
      if (ce !== null && ce.toLowerCase() !== 'false') return true;
    }
    if (typeof target.closest === 'function') {
      if (target.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"])')) return true;
    }
    return false;
  }

  function articleBelongsToStream(item, target) {
    if (!item || !target || !target.view) return false;
    const view = target.view;
    if (view === 'channels') {
      if (item.kind === 'post') return false;
      const targetCh = target.channel === 'world' ? 'current' : (target.channel || '');
      if (!targetCh) return true;
      const itemCh = item.channel === 'world' ? 'current' : (item.channel || '');
      if (itemCh !== targetCh) return false;
      const targetGroup = typeof target.group === 'string' && target.group.trim() && target.group.trim() !== 'all'
        ? target.group.trim() : '';
      if (targetGroup) {
        const itemGroup = typeof item.source_group === 'string' && item.source_group.trim()
          ? item.source_group.trim()
          : sourceGroupOf(item, target.sourceGroups);
        return itemGroup === targetGroup;
      }
      return true;
    }
    if (view === 'blogger') {
      if (item.kind !== 'post') return false;
      const targetPlat = target.platform || 'all';
      const itemPlat = item.blogger?.platform || '';
      if (targetPlat !== 'all' && itemPlat !== targetPlat) return false;
      if (target.person) return (item.blogger?.handle || '') === target.person;
      return true;
    }
    if (view === 'favorites') {
      if (typeof target.isFavorite === 'boolean') return target.isFavorite;
      if (target.favoriteIds && typeof target.favoriteIds.has === 'function') {
        return Boolean(item.id && target.favoriteIds.has(item.id));
      }
      if (Array.isArray(target.favoriteIds)) {
        return Boolean(item.id && target.favoriteIds.includes(item.id));
      }
      return false;
    }
    return false;
  }
  function shouldClearDetailOnStreamSwitch(opts = {}) {
    const {isSplitPane, articleOpen, item, target, reason = 'user_switch'} = opts || {};
    if (!isSplitPane || !articleOpen) return false;
    if (reason === 'refresh' || reason === 'read_filter' || reason === 'mark_read') return false;
    return !articleBelongsToStream(item, target);
  }

  /* ---------- v2.1 PR-863-FE2：三节奏分流（快刷 / 精读 / 看片）、独立已读语义、降噪聚合与看片进度 ---------- */
  const BLOGGER_RHYTHMS = Object.freeze(['quick', 'read', 'video']);
  const QUICK_PLATFORMS = new Set(['x', 'jike', 'weibo', 'telegram']);
  const READ_PLATFORMS = new Set(['wechat', 'blog']);
  const READ_LONG_POST_THRESHOLD = 800;
  const QUICK_ANCHOR_KEY = 'sg_bl_quick_anchor_v1';
  const VIDEO_WATCH_KEY = 'sg_video_watch_v1';
  const VIDEO_WATCH_MAX = 200;

  function formatBadgeCount(n) {
    const v = Math.max(0, Math.round(Number(n) || 0));
    if (v <= 0) return '';
    return v > 99 ? '99+' : String(v);
  }
  function bloggerRhythmOf(item) {
    if (!item || typeof item !== 'object') return 'quick';
    const pre = item.list_meta && typeof item.list_meta === 'object' ? item.list_meta.rhythm : '';
    if (pre === 'quick' || pre === 'read' || pre === 'video') return pre;
    const b = item.blogger || {};
    const p = String(b.platform || '').toLowerCase();
    if (p === 'youtube') return 'video';
    if (READ_PLATFORMS.has(p)) return 'read';
    const d = display(item);
    const blocks = articleBlocks(item, d);
    const raw = blocks && blocks.length ? blocks.flatMap(bl => blockText(bl, false)).join('') : String(d.body || d.summary || '');
    const len = Array.from(String(d.title || '').trim() + raw.trim()).length;
    if (len > READ_LONG_POST_THRESHOLD) return 'read';
    return 'quick';
  }
  function defaultRhythmForPlatform(platId) {
    const p = String(platId || '').toLowerCase();
    if (p === 'youtube') return 'video';
    if (READ_PLATFORMS.has(p)) return 'read';
    return 'quick';
  }
  function platformMatchesRhythm(platId, rhythm) {
    const p = String(platId || '').toLowerCase();
    if (!p || p === 'all') return true;
    if (rhythm === 'video') return p === 'youtube';
    if (rhythm === 'read') return READ_PLATFORMS.has(p) || QUICK_PLATFORMS.has(p);
    return !READ_PLATFORMS.has(p) && p !== 'youtube';
  }
  /** 推特以 @ 开头的无上下文孤立回复判定（有 quote 或 reply_to 不算无上下文） */
  function isContextlessAtReply(item) {
    if (!item || typeof item !== 'object' || item.kind !== 'post') return false;
    const b = item.blogger || {};
    if (b.platform !== 'x') return false;
    if (b.quote || b.reply_to) return false;
    const d = display(item);
    const raw = cardText(d.summary || d.body || d.title || '').trim();
    return /^@[A-Za-z0-9_]+/.test(raw);
  }
  /** 推特纯他评判定：带 reply_to 且非自回复（reply_to.handle 与博主自身 handle 大小写忽略后不一致） */
  function isXReplyToOther(item) {
    if (!item || typeof item !== 'object' || item.kind !== 'post') return false;
    const b = item.blogger || {};
    if (b.platform !== 'x') return false;
    if (!b.reply_to || typeof b.reply_to !== 'object') return false;
    const selfHandle = String(b.handle || '').trim().replace(/^@+/, '').toLowerCase();
    const targetHandle = String(b.reply_to.handle || '').trim().replace(/^@+/, '').toLowerCase();
    if (selfHandle && targetHandle && selfHandle === targetHandle) return false;
    return true;
  }
  /** 推特纯转推判定：is_retweet=true、quote.kind==='forward'（x_inbox 纯转推），或无 quote 的 RT @handle 前缀 */
  function isPureXRetweet(item) {
    if (!item || typeof item !== 'object' || item.kind !== 'post') return false;
    const b = item.blogger || {};
    if (b.platform !== 'x') return false;
    if (b.is_retweet === true) return true;
    if (isBloggerForward(b)) return true;
    if (b.quote) return false;
    const d = display(item);
    const raw = cardText(d.summary || d.body || d.title || '').trim();
    return /^RT\s+@[A-Za-z0-9_]+/i.test(raw);
  }
  /** 推特列表默认止噪判定：纯他评（reply_to 非自回复）+ 孤立 @ 回复 + 纯转推 */
  function isXNoisePost(item) {
    return isContextlessAtReply(item) || isXReplyToOther(item) || isPureXRetweet(item);
  }
  function beijingHourKey(value) {
    const ms = Date.parse(value);
    if (!Number.isFinite(ms)) return '';
    const d = new Date(ms + BEIJING_OFFSET_MS);
    const yyyy = d.getUTCFullYear();
    const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
    const dd = String(d.getUTCDate()).padStart(2, '0');
    const hh = String(d.getUTCHours()).padStart(2, '0');
    return `${yyyy}-${mm}-${dd} ${hh}`;
  }
  /** 降噪与聚合管道（纯函数）：
   *  ① 默认止噪：电报快讯不混入「全部」流（仅在「博主 → 电报」或显式 includeTelegram 时展示）；
   *     X 博主列表（快刷/X 平台列表）默认隐藏纯他评（reply_to 非自回复）、孤立 @ 回复与纯转推，
   *     进入单个博主个人页或显式开启开关时展示完整帖子；
   *  ② 若显式 includeTelegram，快刷全部流下电报按北京小时桶 >= digestMin(3) 聚合为可展开卡；
   *  ③ 非个人页下，同作者连续 >= streakMin(3) 条动态折叠成 32px「展开 某博主 其余 N 条动态 ›」折叠条。 */
  function prepareBloggerFeedEntries(items, opts = {}) {
    const list = Array.isArray(items) ? items : [];
    const rhythm = opts.rhythm || 'quick';
    const plat = opts.plat || 'all';
    const person = opts.person || null;
    const showAtReplies = Boolean(opts.showAtReplies || opts.showXNoise);
    const includeTelegram = Boolean(opts.includeTelegram);
    const digestMin = Number.isInteger(opts.digestMin) && opts.digestMin >= 2 ? opts.digestMin : 3;
    const streakMin = Number.isInteger(opts.streakMin) && opts.streakMin >= 2 ? opts.streakMin : 3;

    let hiddenAtReplies = 0;
    let hiddenTelegram = 0;
    const filtered = [];
    for (const it of list) {
      if (!it || !it.id) continue;
      if (plat === 'all' && !person && !includeTelegram && it.blogger && it.blogger.platform === 'telegram') {
        hiddenTelegram++;
        continue;
      }
      if (!person && !showAtReplies && (rhythm === 'quick' || plat === 'x') && isXNoisePost(it)) {
        hiddenAtReplies++;
        continue;
      }
      filtered.push(it);
    }

    // 步骤 2：显式包含电报时，快刷全部流下按小时桶聚合（>= digestMin 条）
    let stage2 = [];
    if (rhythm === 'quick' && plat === 'all' && !person && includeTelegram) {
      const tgBuckets = new Map();
      for (const it of filtered) {
        if (it.blogger && it.blogger.platform === 'telegram') {
          const hk = beijingHourKey(it.published_at);
          if (hk) {
            if (!tgBuckets.has(hk)) tgBuckets.set(hk, []);
            tgBuckets.get(hk).push(it);
          }
        }
      }
      const emittedHours = new Set();
      for (const it of filtered) {
        if (it.blogger && it.blogger.platform === 'telegram') {
          const hk = beijingHourKey(it.published_at);
          const bucket = hk ? tgBuckets.get(hk) : null;
          if (bucket && bucket.length >= digestMin) {
            if (!emittedHours.has(hk)) {
              emittedHours.add(hk);
              const hh = hk.slice(11, 13);
              stage2.push({
                kind: 'digest',
                id: `tg-digest:${hk.replace(' ', 'T')}`,
                hourKey: hk,
                hourLabel: `${hh}:00–${hh}:59`,
                items: bucket,
              });
            }
            continue;
          }
        }
        stage2.push({kind: 'item', item: it});
      }
    } else {
      stage2 = filtered.map(item => ({kind: 'item', item}));
    }

    // 步骤 3：快刷非个人页下，同作者连续 >= streakMin 条折叠为 32px 折叠条
    if (rhythm !== 'quick' || person) {
      return {entries: stage2, hiddenAtReplies, hiddenTelegram};
    }
    const entries = [];
    const authorKeyOf = it => {
      const b = it && it.blogger ? it.blogger : {};
      return `${b.platform || ''}:${b.handle || bloggerName(it)}`;
    };
    let i = 0;
    while (i < stage2.length) {
      const cur = stage2[i];
      if (cur.kind !== 'item') {
        entries.push(cur);
        i++;
        continue;
      }
      const ak = authorKeyOf(cur.item);
      let j = i + 1;
      while (j < stage2.length && stage2[j].kind === 'item' && authorKeyOf(stage2[j].item) === ak) j++;
      const runLen = j - i;
      if (runLen >= streakMin) {
        const runItems = stage2.slice(i, j).map(e => e.item);
        const first = runItems[0];
        const b = first.blogger || {};
        entries.push({
          kind: 'streak',
          id: `streak:${first.id}`,
          author: bloggerName(first),
          platform: b.platform || '',
          handle: b.handle || '',
          avatar: b.avatar || null,
          items: runItems,
        });
      } else {
        for (let k = i; k < j; k++) entries.push(stage2[k]);
      }
      i = j;
    }
    return {entries, hiddenAtReplies, hiddenTelegram};
  }
  function digestLineText(it) {
    const d = display(it);
    const raw = String(d.title || d.summary || d.body || '').replace(/\s+/g, ' ').trim();
    const guarded = guardLongPostTitle(raw, '', 'telegram');
    const who = bloggerName(it);
    const body = guarded.title || raw || NO_SUMMARY;
    return {who, body};
  }
  /** 电报按小时聚合卡 HTML：默认显示前 3 条，点击「展开全部 N 条 ›」原地展开全量 */
  function tgDigestCardHTML(entry) {
    if (!entry || !Array.isArray(entry.items) || !entry.items.length) return '';
    const count = entry.items.length;
    const renderLi = it => {
      const {who, body} = digestLineText(it);
      return `<li><button type="button" class="bl-digest-item" data-digest-item="${esc(it.id)}"><span class="bl-digest-src">${esc(who)}</span><span class="bl-digest-txt">${esc(body)}</span></button></li>`;
    };
    const headLis = entry.items.slice(0, 3).map(renderLi).join('');
    const extraLis = entry.items.slice(3).map(renderLi).join('');
    const extraBox = extraLis ? `<ul class="bl-digest-list bl-digest-extra" data-digest-extra hidden>${extraLis}</ul>` : '';
    const toggleBtn = extraLis
      ? `<button type="button" class="bl-digest-toggle" data-digest-toggle aria-expanded="false" data-count="${count}">展开全部 ${count} 条 ›</button>`
      : '';
    const ico = platformIcon('telegram', 18, 'round', 'bl-digest-ico');
    return `<article class="tweet brow brow-digest noimg" data-id="${esc(entry.id)}" data-card-kind="digest" data-digest-id="${esc(entry.id)}" data-ch="telegram"><div class="b-main bl-digest-main"><div class="bl-digest-head">${ico}<h3 class="bl-digest-title">电报快讯 · ${esc(entry.hourLabel)} · ${count} 条</h3></div><ul class="bl-digest-list">${headLis}</ul>${extraBox}${toggleBtn}</div></article>`;
  }
  /** 同作者连发折叠组（露最新第 1 条 + 32px 折叠条收起其余 N-1 条） */
  function authorStreakBarHTML(entry, platNameResolver, rowOpts = {}) {
    if (!entry || !Array.isArray(entry.items) || !entry.items.length) return '';
    const first = entry.items[0];
    const rest = entry.items.slice(1);
    const renderPost = it => {
      const pName = typeof platNameResolver === 'function' ? platNameResolver(it.blogger && it.blogger.platform) : '';
      return postRowHTML(it, pName, rowOpts);
    };
    const firstHtml = renderPost(first);
    if (!rest.length) return firstHtml;
    const av = entry.avatar
      ? `<img class="bl-streak-av" src="${esc(entry.avatar)}" alt="" loading="lazy">`
      : `<span class="bl-streak-av bl-letter" aria-hidden="true">${esc(Array.from(entry.author || '?')[0])}</span>`;
    const restHtml = rest.map(renderPost).join('');
    return `<div class="bl-streak" data-streak-id="${esc(entry.id)}">${firstHtml}<button type="button" class="bl-streak-bar" data-streak-toggle data-streak-author="${esc(entry.author)}" data-streak-rest="${rest.length}" aria-expanded="false">${av}<span class="bl-streak-txt">展开 ${esc(entry.author)} 其余 ${rest.length} 条动态</span><span class="bl-streak-chev" aria-hidden="true">›</span></button><div class="bl-streak-items" data-streak-items hidden>${restHtml}</div></div>`;
  }
  function loadQuickAnchor(storage) {
    const st = storage || (typeof localStorage !== 'undefined' ? localStorage : null);
    if (!st) return null;
    try {
      const raw = st.getItem(QUICK_ANCHOR_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed.id !== 'string' || !parsed.id.trim()) return null;
      const ts = Number(parsed.ts);
      return {id: parsed.id.trim(), ts: Number.isFinite(ts) && ts > 0 ? ts : Date.now()};
    } catch { return null; }
  }
  function saveQuickAnchor(anchor, storage) {
    const st = storage || (typeof localStorage !== 'undefined' ? localStorage : null);
    if (!st || !anchor || typeof anchor.id !== 'string' || !anchor.id.trim()) return false;
    try {
      const ts = Number(anchor.ts);
      st.setItem(QUICK_ANCHOR_KEY, JSON.stringify({id: anchor.id.trim(), ts: Number.isFinite(ts) && ts > 0 ? ts : Date.now()}));
      return true;
    } catch { return false; }
  }
  function formatAnchorTime(ts) {
    const ms = Number(ts);
    if (!Number.isFinite(ms) || ms <= 0) return '';
    const d = new Date(ms + BEIJING_OFFSET_MS);
    return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`;
  }
  function quickAnchorDividerHTML(anchor) {
    if (!anchor || !anchor.id) return '';
    const hhmm = formatAnchorTime(anchor.ts);
    return `<div class="bl-anchor-line" data-quick-anchor="${esc(anchor.id)}" role="separator"><span>上次看到这里${hhmm ? ` · ${esc(hhmm)}` : ''}</span></div>`;
  }
  function computeReadQueueStats(list, readSet) {
    const items = Array.isArray(list) ? list : [];
    const seen = readSet instanceof Set ? readSet : new Set(Array.isArray(readSet) ? readSet : []);
    let readCount = 0, unreadCount = 0, unreadMinutes = 0, totalMinutes = 0;
    for (const it of items) {
      if (!it || !it.id) continue;
      const mins = Math.max(1, readingStats(it).minutes || 1);
      totalMinutes += mins;
      if (seen.has(it.id)) readCount++;
      else { unreadCount++; unreadMinutes += mins; }
    }
    const total = readCount + unreadCount;
    const pct = total > 0 ? Math.round((readCount / total) * 100) : 0;
    return {total, readCount, unreadCount, unreadMinutes, totalMinutes, pct};
  }
  function readQueueBarHTML(stats) {
    if (!stats || !stats.total) return '';
    const label = stats.unreadCount > 0
      ? `已加载的精读 ${stats.unreadCount} 篇 · 约 ${stats.unreadMinutes} 分钟`
      : `已加载的精读 ${stats.total} 篇已全部读完`;
    return `<div class="bl-queue-bar" id="blQueueBar" data-queue-bar><div class="bl-q-top"><strong class="bl-q-lbl">${esc(label)}</strong><span class="bl-q-meta">已读 ${stats.readCount} / ${stats.total}</span></div><div class="bl-q-track" aria-hidden="true"><span class="bl-q-fill" style="width:${stats.pct}%"></span></div></div>`;
  }
  function computeVideoWatchPct(currentTime, duration, {ended = false} = {}) {
    const dur = Number(duration);
    if (!Number.isFinite(dur) || dur <= 0) return 0;
    if (ended) return 100;
    const cur = Number(currentTime);
    if (!Number.isFinite(cur) || cur <= 0) return 0;
    const pct = Math.round((cur / dur) * 100);
    if (!Number.isFinite(pct) || pct <= 0) return 0;
    return Math.min(99, pct);
  }
  function resolveVideoWatchState(entryOrOpts) {
    if (!entryOrOpts || typeof entryOrOpts !== 'object') {
      return {opened: false, showBar: false, pct: 0, state: ''};
    }
    if ('status' in entryOrOpts) {
      if (entryOrOpts.status === 'progress') {
        const pct = Number(entryOrOpts.pct);
        if (Number.isFinite(pct) && pct > 0) {
          return {opened: true, showBar: true, pct: Math.max(1, Math.min(100, Math.round(pct))), state: 'progress'};
        }
        return {opened: false, showBar: false, pct: 0, state: ''};
      }
      if (entryOrOpts.status === 'opened' || entryOrOpts.status === 'legacy') {
        return {opened: true, showBar: false, pct: 0, state: 'opened'};
      }
      return {opened: false, showBar: false, pct: 0, state: ''};
    }
    const rawPct = Number(entryOrOpts.watchPct);
    if (Number.isFinite(rawPct) && rawPct > 0) {
      return {opened: true, showBar: true, pct: Math.max(1, Math.min(100, Math.round(rawPct))), state: 'progress'};
    }
    if (entryOrOpts.opened === true || entryOrOpts.watched === true) {
      return {opened: true, showBar: false, pct: 0, state: 'opened'};
    }
    return {opened: false, showBar: false, pct: 0, state: ''};
  }
  function persistVideoWatchMap(map, st) {
    const keys = Object.keys(map);
    if (keys.length > VIDEO_WATCH_MAX) {
      keys.sort((a, b) => (map[a].ts || 0) - (map[b].ts || 0));
      for (const k of keys.slice(0, keys.length - VIDEO_WATCH_MAX)) delete map[k];
    }
    const raw = {};
    for (const [k, v] of Object.entries(map)) {
      if (!v || typeof v !== 'object') continue;
      if (v.status === 'progress') raw[k] = {pct: v.pct, status: 'progress', ts: v.ts};
      else if (v.status === 'opened') raw[k] = {status: 'opened', ts: v.ts};
      else if (v.status === 'legacy') raw[k] = {pct: v.pct, ts: v.ts};
    }
    try { st.setItem(VIDEO_WATCH_KEY, JSON.stringify(raw)); } catch { /* 隐私模式兜底 */ }
    return map;
  }
  function loadVideoWatchMap(storage) {
    const st = storage || (typeof localStorage !== 'undefined' ? localStorage : null);
    if (!st) return {};
    try {
      const raw = st.getItem(VIDEO_WATCH_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
      const out = {};
      for (const [k, v] of Object.entries(parsed)) {
        if (!k || !v || typeof v !== 'object' || Array.isArray(v)) continue;
        const ts = Number.isFinite(Number(v.ts)) ? Number(v.ts) : 0;
        if (v.status === 'progress') {
          const num = Number(v.pct);
          if (Number.isFinite(num) && num > 0) {
            out[k] = {pct: Math.max(1, Math.min(100, Math.round(num))), status: 'progress', ts};
          }
        } else if (v.status === 'opened' || v.opened === true) {
          out[k] = {pct: 0, status: 'opened', ts};
        } else {
          const num = Number(v.pct);
          if (Number.isFinite(num) && num > 0) {
            out[k] = {pct: Math.max(1, Math.min(100, Math.round(num))), status: 'legacy', ts};
          }
        }
      }
      return out;
    } catch { return {}; }
  }
  function saveVideoOpened(id, storage) {
    const st = storage || (typeof localStorage !== 'undefined' ? localStorage : null);
    if (!st || typeof id !== 'string' || !id.trim()) return {};
    const key = id.trim();
    const map = loadVideoWatchMap(st);
    const prev = map[key];
    if (prev && prev.status === 'progress' && prev.pct > 0) return map;
    map[key] = {pct: 0, status: 'opened', ts: Date.now()};
    return persistVideoWatchMap(map, st);
  }
  function saveVideoWatchProgress(id, pct, storage) {
    const st = storage || (typeof localStorage !== 'undefined' ? localStorage : null);
    if (!st || typeof id !== 'string' || !id.trim()) return {};
    const key = id.trim();
    const map = loadVideoWatchMap(st);
    const num = Number(pct);
    if (!Number.isFinite(num) || num <= 0) return map;
    const val = Math.max(1, Math.min(100, Math.round(num)));
    const prev = map[key];
    const prevMeasured = prev && prev.status === 'progress' ? prev.pct : 0;
    map[key] = {pct: Math.max(prevMeasured, val), status: 'progress', ts: Date.now()};
    return persistVideoWatchMap(map, st);
  }
  /** 看片双列/四列/桌面宽网格视频格 HTML：16:9 缩略图 + 右下角 duration_ms + 实测观看进度红条 / 打开过标记 + 加载失败诚实降级格 */
  function videoGridCardHTML(item, opts = {}) {
    const b = item.blogger || {};
    const d = display(item);
    const media = postMediaOf(item);
    const primary = media[0] || null;
    const durMs = (primary && primary.duration_ms) || item.duration_ms || 0;
    const dur = fmtDur(durMs);
    const thumbUrl = (primary && (primary.preview_url || (primary.type === 'image' ? primary.url : ''))) || (item.image && item.image.url) || '';
    const safeUrl = safeHttpUrl(item.url);
    const ws = resolveVideoWatchState(opts.watch !== undefined ? opts.watch : opts);
    const watched = ws.opened;
    const name = bloggerName(item);
    const when = postTime(item.published_at, fmtWhen);
    const rawTitle = String(d.title || d.summary || d.body || NO_SUMMARY).replace(/\s+/g, ' ').trim();
    const title = guardLongPostTitle(rawTitle, '', b.platform).title || rawTitle;
    const platKey = platformKey(b.platform) || 'youtube';
    const mediaItem = primary && primary.url
      ? {t: primary.type === 'youtube' || primary.type === 'video' ? primary.type : 'youtube', u: primary.url, p: thumbUrl}
      : (safeUrl ? {t: 'youtube', u: safeUrl, p: thumbUrl} : null);
    const progBar = ws.showBar ? `<div class="bl-vid-prog" data-watch-pct="${ws.pct}" aria-hidden="true"><span style="width:${ws.pct}%"></span></div>` : '';
    const openedBadge = ws.opened && !ws.showBar ? '<span class="bl-vid-state" data-watch-opened>打开过</span>' : '';
    const watchStateAttr = ws.state ? ` data-watch-state="${esc(ws.state)}"` : '';
    let thumbBox;
    if (thumbUrl) {
      const mListAttr = mediaItem ? ` data-media-list="${esc(JSON.stringify([mediaItem]))}"` : '';
      const origAttr = safeUrl ? ` data-origin="${esc(safeUrl)}"` : '';
      thumbBox = `<div class="media-grid n1 bl-vid-grid-media"${mListAttr}${origAttr}><div class="cell is-vid"><img src="${esc(thumbUrl)}" alt="${esc(title)}" loading="lazy" data-media-i="0"><div class="vid-mark" aria-label="播放视频"><i>${ICO.play}</i>${dur ? `<span class="vid-dur">${esc(dur)}</span>` : ''}</div>${progBar}</div></div>`;
    } else {
      thumbBox = `<div class="media-grid n1 bl-vid-grid-media"${safeUrl ? ` data-origin="${esc(safeUrl)}"` : ''}><div class="cell is-vid is-broken"><div class="media-fallback"><span class="media-fb-msg">缩略图加载失败</span><span class="media-fb-acts">${safeUrl ? `<a class="media-open" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">打开原视频 ↗</a>` : ''}</span></div>${dur ? `<span class="vid-dur">${esc(dur)}</span>` : ''}${progBar}</div></div>`;
    }
    const mt = d.translated ? `<span class="tag mt-badge" title="${esc(d.label)}">译</span>` : '';
    const personAttr = b.handle ? ` data-person="${esc(b.handle)}" data-plat-of="${esc(b.platform || 'youtube')}"` : '';
    const chEl = b.handle
      ? `<button type="button" class="bl-name bl-vid-ch"${personAttr}>${esc(name)}</button>`
      : `<span class="bl-vid-ch">${esc(name)}</span>`;
    return `<article class="tweet brow brow-video bl-vid-tile${watched ? ' is-watched' : ''}" data-id="${esc(item.id)}" data-card-kind="video" data-ch="${esc(platKey)}"${watchStateAttr}>${thumbBox}<div class="bl-vid-tile-body"><h3 class="b-title"><a href="${esc(itemHash(item.id))}" data-bl-item>${esc(title)}</a></h3><div class="bl-vid-tile-meta">${chEl}${mt}${openedBadge}${when ? `<time datetime="${esc(item.published_at)}">${esc(when)}</time>` : ''}</div></div></article>`;
  }

  function createScrollMemory() {
    const map = new Map();
    return {
      save(key, top) {
        if (!key) return;
        const val = Number(top);
        if (Number.isFinite(val) && val >= 0) map.set(String(key), Math.round(val));
      },
      get(key) {
        if (!key || !map.has(String(key))) return null;
        return map.get(String(key));
      },
      delete(key) { if (key) map.delete(String(key)); },
      clear() { map.clear(); },
      get size() { return map.size; },
    };
  }

  const Lib = {TZ, NO_SUMMARY, NO_BODY, BODY_PENDING, HOT_FAIL, esc, beijingDate, fmtTime, fmtHHMM, fmtListTime, fmtWhen, fmtFull, fmtItemWhen, fmtItemFullTime, ITEM_AVAILABILITY_COPY, itemAvailabilityState, itemAvailabilityCopy, dayLabel, fmtDay, fmtRefreshed, fmtN, display, articleBlocks, isWebNews, DEFAULT_WEB_SOURCES, setWebSources, getWebSources, setSourceGroups, sourceGroupOf, channelGroupsOf, activeChannelGroup, channelPagePath, normalizeCodeLang, preBlockHTML, thumbOk, coverOk, LEAD_MIN_SHORT_EDGE, leadImageOk, tinyImage, imageSize, rememberImageSize, sourceTone, excerpt, setSourcePlatforms, swissBriefCardHTML, LEGACY_LIGHT_THEMES,
    CHANNEL_ICONS, channelIconKey, channelIcon, PLATFORM_ICONS, platformKey, platformIcon, SHUHEI_CHARS, shuheiOk, shClass, ICON_PATHS, avatarTone,
    tgStatsHTML, quoteCardHTML, dupHTML, isBareForward, isBloggerForward, isRefExpandable, refCardHTML, postQuote, refsHTML, linkify, safeHttpUrl, strictHttpUrl, PREVIEW_BLOGS, isPreviewBlog, isPreviewOnlyPost, splitTitleText, stripLeadingReplyMention, guardLongPostTitle, MAX_SAFE_TITLE_CHARS, SHORT_POST_MAX_CHARS, POST_DEDUP_WINDOW_MS, isVideoPost, bloggerCardKind, isShortBloggerPost, bloggerDedupSignature, createBloggerDedupState, isDuplicateBloggerPost, dedupeBloggerPosts, formatListStat, postInlineBodyHTML, postInlineDetailHTML, forwardChainHTML, bloggerName, bloggerFaceHTML, platformStaleNote, postDetailHTML, blocksHTML, annotateBlockTextSlots, prepareDisplayBlocks, prepareDisplayParagraphs, renderDisplayParagraphs, feedRowHTML, heroHTML, bannerHTML, hotsearchHTML, hotShort, tweetCardHTML, postRowHTML, bloggerAvatar, BLOGGER_PLATFORM_ORDER, orderBloggerPlatforms, bloggerPlatformLabel, channelName, emptyStateHTML, endHintHTML, LIST_END, comparePosts, xCommentsHTML, hotCommentHTML, rowHTML, parseItemHash, itemHash, ICO, icon, mediaGrid, fmtDur, standaloneGeometry, canonicalImageKey, areConsecutiveDuplicateImages, hasRedundantBbcLeadingCover, hasImageInBlocks, firstDetailImageUrl, postDetailMediaPlan, newsDetailMediaPlan, filterBlogDetailMedia, isPrefetchableImageUrl, visibleLength, TOC_MIN_CHARS, TOC_MIN_HEADINGS, buildTocEntries, calcTocScrollTop, planTocJumpRealign, resolveActiveTocIndex,
    READ_POS_KEY, READ_POS_MAX_ENTRIES, READ_POS_DONE_RATIO, READ_POS_DONE_MARGIN_PX, READ_POS_TOP_THRESHOLD_PX, READ_POS_MIN_OVERFLOW_PX, READ_POS_MAX_OFFSET_ABS, evaluateReadProgress, sanitizeReadPosEntry, parseReadPosMap, serializeReadPosMap, upsertReadPos, deleteReadPos, findFirstVisibleBlockAnchor, calcRestoreScrollTop,
    RECENT_KEY, RECENT_MAX_ENTRIES, RECENT_TITLE_MAX, isValidRecentId, isRecentEligible, recentFallbackTitle, recentTitleOf, buildRecentRecord, sanitizeRecentEntry, normalizeRecentList, parseRecentList, serializeRecentList, upsertRecentList, removeRecentItem, clearRecentList, loadRecent, recordRecent, deleteRecent, clearRecent,
    BEIJING_OFFSET_MS, SEARCH_CHANNEL_SCOPES, SEARCH_PLATFORM_SCOPES, SEARCH_DATE_OPTIONS, inferPostPlatform, searchScopeOf, parseUtcMs, beijingDateKey, shiftBeijingDateKey, beijingDateRangeBounds, matchesBeijingDateRange,
    READER_PREFS_KEY, READER_THEMES, READER_FONTS, READER_LINE_HEIGHTS, READER_COL_WIDTHS, READER_FONT_SIZE_MIN, READER_FONT_SIZE_MAX, READER_CHARS_PER_MIN, DEFAULT_READER_PREFS, clampReaderFontSize, sanitizeReaderPrefs, parseReaderPrefs, loadReaderPrefs, saveReaderPrefs,
    WORKBENCH_KEY, LIST_WIDTH_MIN, LIST_WIDTH_MAX, LIST_WIDTH_DEF, clampListWidth, sanitizeWorkbenchPrefs, loadWorkbenchPrefs, saveWorkbenchPrefs,
    READ_IDS_KEY, LEGACY_READ_KEY, READ_IDS_MAX, isValidReadId, normalizeReadIds, parseReadIds, loadReadIds, saveReadIds, addReadIds, undoReadIds,
    formatNumberComma, readingStats, originalSubtitleOf, resolveStandaloneOriginal, hasStandaloneOriginalBody, articleOriginalHTML, ORIG_REF_RE, validOrigRef, itemOrigRef, hasArticleOriginal, countBlockTextSlots, buildOrigRenderModel, findFirstVisibleSlotAnchor, calcOrigSlotScrollTop, formatArticlePlainText, readerGreeting, selectGuideItems, isEditableTarget, articleBelongsToStream, shouldClearDetailOnStreamSwitch, createScrollMemory,
    BLOGGER_RHYTHMS, QUICK_PLATFORMS, READ_PLATFORMS, READ_LONG_POST_THRESHOLD, QUICK_ANCHOR_KEY, VIDEO_WATCH_KEY, formatBadgeCount, bloggerRhythmOf, defaultRhythmForPlatform, platformMatchesRhythm, isContextlessAtReply, isXReplyToOther, isPureXRetweet, isXNoisePost, beijingHourKey, prepareBloggerFeedEntries, tgDigestCardHTML, authorStreakBarHTML, loadQuickAnchor, saveQuickAnchor, formatAnchorTime, quickAnchorDividerHTML, computeReadQueueStats, readQueueBarHTML, computeVideoWatchPct, resolveVideoWatchState, loadVideoWatchMap, saveVideoOpened, saveVideoWatchProgress, videoGridCardHTML,
    YT_VIDEO_ID_RE, YT_CHAPTERS_MIN, YT_CHAPTERS_COLLAPSE_LIMIT, YT_CHAPTERS_MAX, YT_CHAPTER_MAX_START_S, extractYoutubeVideoId, formatChapterTime, youtubeWatchUrl, youtubeEmbedAtUrl, normalizeYoutubeChapters, extractYoutubeChapters, youtubeChaptersHTML};
  if (typeof module !== 'undefined' && module.exports) module.exports = Lib;
  else root.RebangLib = Lib;
})(typeof window !== 'undefined' ? window : globalThis);

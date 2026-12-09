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
  const WEB_SOURCES = new Set('bbc-world guardian-world cna-world france24-en dw-world npr-world google-blog openai-blog github-blog apple-newsroom android-authority macrumors github-trending selfhst itsfoss of-dollars-and-data liberty-street-economics conversable-economist chattymoney pekingnology net-interest'.split(' '));
  function isWebNews(item) { return item.kind === 'news' && WEB_SOURCES.has(item.source_id); }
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
  function coverOk(image) {
    const size = thumbOk(image) && imageSize(image);
    return !!size && size[0] >= COVER_MIN_W && size[1] >= COVER_MIN_H;
  }
  /** 比右侧小图框还小（头像、图标）：按原大小居中，不拉大 */
  function tinyImage(image) {
    const size = imageSize(image);
    return !!size && (size[0] < THUMB_W || size[1] < THUMB_H);
  }
  /** 全 13 渠道统一 20×20 纯 currentColor 矢量核（8 博主平台 + 5 新闻频道，与 web-v11/icons/*.svg 一一对应） */
  const CHANNEL_SVGS = {
    telegram: '<path fill="currentColor" d="M16.4 4.3c.3-.1.6.2.5.5l-2.1 10.1c-.1.5-.6.7-1 .4l-3-2.2-1.5 1.4c-.2.2-.6.1-.6-.3l.2-2.6 4.9-4.4c.2-.2 0-.4-.2-.3l-6 3.8-2.6-.8c-.5-.2-.5-.8 0-1l11.4-4.6z"/>',
    x: '<path fill="currentColor" d="M11.1 9.1 15.8 4h-1.3l-4 4.4L7.3 4H4l4.9 6.6L4 16h1.3l4.3-4.7L13 16h3.3l-5.2-6.9zm-1.6 1.8-.6-.8L5.7 5h1.9l3.1 4.1.6.8 3.6 4.9h-1.9l-3.5-4.7z"/>',
    weibo: '<path fill="currentColor" d="M9.1 14.8c-2.9.2-5.3-1-5.4-2.8-.1-1.3.9-2.8 2.6-3.9 1.6-1 3.1-1.2 3.7-.4.2.3.2.7 0 1.2.9-.3 1.9-.2 2.4.2.4.3.5.7.3 1.1.9.3 1.5 1 1.5 1.8 0 1.6-2.2 2.7-5.1 2.8zm-.7-3.9c-1.1.2-1.9.9-1.8 1.6.1.7 1 1.1 2.1.9 1.1-.2 1.9-.9 1.8-1.6-.1-.7-1-1.1-2.1-.9z"/><path fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" d="M12.7 6.7c1.6.2 2.8 1.4 3 3m-2.7-5c2.7.3 4.8 2.4 5 5.1"/>',
    jike: '<path fill="currentColor" d="M12.6 4h2.5v7.4c0 2.7-1.9 4.6-4.8 4.6-2.2 0-3.8-1.1-4.5-2.8l2.2-1c.4.9 1.2 1.4 2.2 1.4 1.4 0 2.4-.9 2.4-2.4V4z"/><circle cx="7.4" cy="7.2" r="1.5" fill="currentColor"/>',
    wechat: '<path fill="currentColor" d="M8.5 5C5.6 5 3.3 6.9 3.3 9.3c0 1.3.7 2.5 1.9 3.3l-.5 1.5 1.7-.9c.7.2 1.4.3 2.1.3h.4c-.2-.5-.3-1-.3-1.6 0-2.3 2.1-4.1 4.7-4.1h.3C13.1 6.1 11 5 8.5 5zm-1.7 3a.7.7 0 1 1 0 1.4.7.7 0 0 1 0-1.4zm3.3 0a.7.7 0 1 1 0 1.4.7.7 0 0 1 0-1.4z"/><path fill="currentColor" d="M13.3 8.8c-2.2 0-3.9 1.4-3.9 3.2s1.7 3.2 3.9 3.2c.5 0 1-.1 1.4-.2l1.3.7-.3-1.2c.9-.6 1.5-1.5 1.5-2.5 0-1.8-1.7-3.2-3.9-3.2zm-1.2 2.4a.6.6 0 1 1 0 1.2.6.6 0 0 1 0-1.2zm2.4 0a.6.6 0 1 1 0 1.2.6.6 0 0 1 0-1.2z"/>',
    youtube: '<path fill="currentColor" d="M16.5 6.8c-.2-.7-.7-1.2-1.4-1.4C13.9 5.1 10 5.1 10 5.1s-3.9 0-5.1.3c-.7.2-1.2.7-1.4 1.4-.3 1.2-.3 3.2-.3 3.2s0 2 .3 3.2c.2.7.7 1.2 1.4 1.4 1.2.3 5.1.3 5.1.3s3.9 0 5.1-.3c.7-.2 1.2-.7 1.4-1.4.3-1.2.3-3.2.3-3.2s0-2-.3-3.2zM8.6 12.2V7.8l3.8 2.2-3.8 2.2z"/>',
    blog: '<circle cx="5.8" cy="14.2" r="1.5" fill="currentColor"/><path fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" d="M4.6 9.8a5.6 5.6 0 0 1 5.6 5.6M4.6 5.4a10 10 0 0 1 10 10"/>',
    zhihu: '<path fill="currentColor" d="M4.5 5.2h4.7v1.5H7.6v2.1h2v1.5H7.5c-.2 1.5-.8 3-2.2 4.3l-1.1-1.1c1-.9 1.5-2 1.7-3.2H4.3V8.8H6V6.7H4.5V5.2zm6.1.3h5.1v8.7h-1.8l-1.3 1-.3-1h-1.7V5.5zm1.5 1.5v5.7h2.1V7h-2.1z"/>',
    news: '<circle cx="10" cy="10" r="6" fill="none" stroke="currentColor" stroke-width="1.75"/><path fill="none" stroke="currentColor" stroke-width="1.55" d="M4.3 10h11.4M10 4c1.7 1.6 2.6 3.7 2.6 6S11.7 14.4 10 16c-1.7-1.6-2.6-3.7-2.6-6S8.3 5.6 10 4z"/>',
    finance: '<path fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" d="M4.5 14.5 8.2 10.6l2.6 2.2 4.7-5.8M12.4 7h3.1v3.1"/>',
    ai: '<path fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" d="M10 3.8 11.7 8.3 16.2 10l-4.5 1.7L10 16.2l-1.7-4.5L3.8 10l4.5-1.7L10 3.8z"/>',
    gadgets: '<rect x="6" y="3.8" width="8" height="12.4" rx="2" fill="none" stroke="currentColor" stroke-width="1.75"/><path fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" d="M9 13.8h2"/>',
    tools: '<path fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" d="m7.2 6.8-3 3.2 3 3.2m5.6-6.4 3 3.2-3 3.2M11 5.6 9 14.4"/>',
  };
  const CHANNEL_KEY_MAP = {
    current: 'news', world: 'news', news: 'news',
    finance: 'finance',
    'tech-ai': 'ai', ai: 'ai',
    digital: 'gadgets', gadgets: 'gadgets',
    tools: 'tools',
    feed: 'blog', rss: 'blog',
  };
  function channelIconKey(id) {
    const raw = String(id || '').trim().toLowerCase();
    if (CHANNEL_SVGS[raw]) return raw;
    return CHANNEL_KEY_MAP[raw] || 'tools';
  }
  function channelIcon(id, cls = '', attrs = '') {
    const key = channelIconKey(id);
    const classes = cls ? `ch-ico ${cls}` : 'ch-ico';
    return `<svg class="${esc(classes)}" viewBox="0 0 20 20" data-ch-icon="${esc(key)}"${attrs ? ' ' + attrs : ''} aria-hidden="true">${CHANNEL_SVGS[key]}</svg>`;
  }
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
  function visibleLength(text) { return [...text.replace(COUNT_SPACE, '')].length; }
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
    return `<div class="f-meta">${mark}<span class="src">${esc(name)}</span>${mt}${hl}<span class="when">${esc(fmtWhen(item.published_at))}</span></div>${wordCountHTML(item, d)}`;
  }
  /** TG 互动：表情回应 + 浏览数（都来自 t.me 公开页面；没有就不显示，不编）。
   *  列表卡的评论入口唯一归口底部互动栏，这里不再重复评论数；详情（full）里照常列出评论总数。 */
  function tgStatsHTML(item, full) {
    const tg = item.tg; if (!tg) return '';
    const rs = (tg.reactions || []).slice().sort((a, b) => b.count - a.count);
    const show = full ? rs : rs.slice(0, 3);
    const parts = show.map(r => `<span class="rx" title="${esc(r.emoji)} ${esc(r.label || r.count)}">${esc(r.emoji)}<b>${esc(r.label || fmtN(r.count))}</b></span>`);
    if (!full && rs.length > 3) parts.push(`<span class="rx more">+${rs.length - 3}</span>`);
    const views = tg.views != null ? `<span class="tv" aria-label="浏览 ${esc(tg.views_label || tg.views)}">${icon('eye')}${esc(tg.views_label || fmtN(tg.views))}</span>` : '';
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
    return `<div class="act-group-r"><button type="button" class="act-btn act-fav" data-card-fav aria-label="收藏" aria-pressed="false">${icon('bookmark')}</button><button type="button" class="act-btn act-share" data-card-share aria-label="分享">${icon('share')}</button></div>`;
  }
  function feedRowHTML(item) {
    const d = display(item);
    const chSlug = item.channel || '';
    const chKey = channelIconKey(chSlug || 'news');
    const chLabel = channelNames[chSlug] || '';
    // 方案 M 选项 A：顶部通栏眉标 + 全宽正文与配图，没有左侧头像列；无互动数的新闻卡只留 30px 紧凑尾行
    const head = metaLine(item, d);
    const footBar = `<div class="act-bar card-act-bar slim">${chLabel ? `<span class="topic-chip" data-ch="${esc(chKey)}"><span class="hash" aria-hidden="true">#</span>${esc(chLabel)}</span>` : '<span></span>'}${cardActionButtonsHTML()}</div>`;
    let body;
    if (isBareForward(item)) {
      body = `<div class="fwd-tag">转发</div>${quoteCardHTML(item, false)}${dupHTML(item)}`;
    } else {
      const ex = excerpt(d.summary, d.title);
      const sum = ex.text ? `<p class="sum">${esc(ex.text)}${ex.more ? ' <span class="more">继续读 ›</span>' : ''}</p>` :
        (item.quote || thumbOk(item.image) || d.summary.trim() ? '' : `<p class="sum none">${NO_SUMMARY}</p>`);
      body = `<h3>${esc(d.title)}</h3>${sum}${quoteCardHTML(item, false)}${dupHTML(item)}`;
    }
    if (thumbOk(item.image)) {
      // 视频：能内播的是 type video；只有封面时采集端记成 image 并标 video_unavailable，两种都标「视频」
      const tg = item.tg || {}, media = Array.isArray(tg.media) ? tg.media : [];
      const video = !!(tg.video_unavailable || media.some(m => m && m.type === 'video'));
      const badge = video ? '<span class="vid-badge">视频</span>' : '';
      const im = item.image, size = imageSize(im);
      const img = `<img src="${esc(im.url)}" alt=""${size ? ` width="${size[0]}" height="${size[1]}"` : ''} loading="lazy" decoding="async" data-zoom="${esc(im.url)}">`;
      if (coverOk(im)) {
        // 大图放在标题与摘要下方：全宽、限高 240px、居中圆角；视频只标出来，不自动播
        const ratio = ` style="aspect-ratio:${size[0]}/${size[1]}"`;
        return `<article class="feed-row cover" data-id="${esc(item.id)}" data-ch="${esc(chKey)}">${head}<div class="f-main">${body}</div><div class="thumb${video ? ' video' : ''}"${ratio}>${img}${badge}</div>${footBar}</article>`;
      }
      return `<article class="feed-row" data-id="${esc(item.id)}" data-ch="${esc(chKey)}">${head}<div class="f-body"><div class="f-main">${body}</div><div class="thumb${video ? ' video' : ''}${tinyImage(im) ? ' tiny' : ''}">${img}${badge}</div></div>${footBar}</article>`;
    }
    return `<article class="feed-row noimg" data-id="${esc(item.id)}" data-ch="${esc(chKey)}">${head}<div class="f-main">${body}</div>${footBar}</article>`;
  }
  /** 正文块（公众号/博客）：严格按原文顺序；没存下的公众号图如实说，不顶替 */
  function blocksHTML(blocks, links = false) {
    const txt = links ? linkify : esc;
    return (blocks || []).map(b => {
      if (!b) return '';
      if (b.type === 'p') return `<p class="b-p">${txt(b.text)}</p>`;
      if (b.type === 'h') return `<h4 class="b-h l${esc(b.level || 2)}">${esc(b.text)}</h4>`;
      if (b.type === 'quote') return `<blockquote class="b-q">${txt(b.text)}</blockquote>`;
      if (b.type === 'pre') return `<pre class="b-pre">${esc(b.text)}</pre>`;
      if (b.type === 'hr') return '<hr class="b-hr">';
      if (b.type === 'ul' || b.type === 'ol') return `<${b.type} class="b-list">${(b.items || []).map(t => `<li>${txt(t)}</li>`).join('')}</${b.type}>`;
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
    const when = fmtWhen(item.published_at);
    const sum = ex.text ? `<p class="hero-sum">${esc(ex.text)}</p>` : '';
    return `<article class="hero" data-id="${esc(item.id)}"><div class="hero-media" data-src="${esc(item.source_name || '')}"><img src="${esc(item.image.url)}" alt="" data-zoom="${esc(item.image.url)}"></div><div class="cap">${kicker}<div class="src">${esc(item.source_name)}${d.translated ? ' · ' + esc(d.label) : ''}</div><h3>${esc(d.title)}</h3>${sum}<div class="hero-foot"><span class="hero-src">${esc(item.source_name)}</span>${when ? `<span class="hero-when">${esc(when)}</span>` : ''}${wordCountHTML(item, d)}</div>${dupHTML(item)}</div></article>`;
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
      return `<button type="button" role="tab" data-hot="${esc(p.id)}" aria-selected="${p.id === active.id}" class="${p.id === active.id ? 'on' : ''}${p.status === 'ok' ? '' : ' bad'}"><b>${esc(hotShort(p.name))}</b><small>${esc(n)}</small></button>`;
    }).join('');
    let body;
    if (active.status !== 'ok' || !(active.items || []).length) {
      body = `<p class="hot-empty" data-state="${esc(active.status)}">${esc(active.name)}${HOT_FAIL}</p>`;
    } else {
      const rows = expanded ? active.items : active.items.slice(0, limit);
      body = `<ol class="hot-list">${rows.map(e => `<li><a href="${esc(e.url)}" target="_blank" rel="noopener"><span class="rk${e.pinned ? ' pin-rk' : (Number(e.rank) <= 3 ? ' hi' : '')}"${e.pinned ? ' aria-label="置顶"' : ''}>${e.pinned ? icon('flame') : esc(e.rank)}</span><span class="t">${esc(e.title)}</span>${hotLabel(e)}</a></li>`).join('')}</ol>` +
        (active.items.length > limit ? `<button type="button" class="hot-more" data-hot-more="${expanded ? 0 : 1}">${expanded ? '收起' : `展开全部 ${active.items.length} 条`}</button>` : '');
    }
    const note = opts.note != null ? opts.note : (active.fetched_at ? `${hotShort(active.name)} · 抓取于 ${fmtWhen(active.fetched_at)}` : '');
    return `<section class="hot" aria-label="热搜"><div class="hot-top">${opts.dates || ''}<div class="hot-tabs" role="tablist">${tabs}<span class="tab-indicator" data-tab-indicator aria-hidden="true"></span></div></div>${note ? `<p class="hot-note">${esc(note)}</p>` : ''}${body}</section>`;
  }
  /** 全站唯一图标集：Lucide（ISC，v1.73.0 原样路径，见 LICENSES/lucide.txt 与 docs/rebang-v1/DESIGN-SYSTEM.md）。
   *  不引运行时依赖；index.html 里的静态图标用同一份路径。 */
  const LUCIDE = {
    'message-circle': '<path d="M2.992 16.342a2 2 0 0 1 .094 1.167l-1.065 3.29a1 1 0 0 0 1.236 1.168l3.413-.998a2 2 0 0 1 1.099.092 10 10 0 1 0-4.777-4.719"/>',
    'repeat-2': '<path d="m2 9 3-3 3 3"/><path d="M13 18H7a2 2 0 0 1-2-2V6"/><path d="m22 15-3 3-3-3"/><path d="M11 6h6a2 2 0 0 1 2 2v10"/>',
    'heart': '<path d="M2 9.5a5.5 5.5 0 0 1 9.591-3.676.56.56 0 0 0 .818 0A5.49 5.49 0 0 1 22 9.5c0 2.29-1.5 4-3 5.5l-5.492 5.313a2 2 0 0 1-3 .019L5 15c-1.5-1.5-3-3.2-3-5.5"/>',
    'play': '<path d="M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z"/>',
    'check': '<path d="M20 6 9 17l-5-5"/>',
    'eye': '<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/>',
    'chevron-left': '<path d="m15 18-6-6 6-6"/>',
    'chevron-right': '<path d="m9 18 6-6-6-6"/>',
    'x': '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    'chevron-down': '<path d="m6 9 6 6 6-6"/>',
    'arrow-left': '<path d="m12 19-7-7 7-7"/><path d="M19 12H5"/>',
    'ellipsis': '<circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/>',
    'flame': '<path d="M12 3q1 4 4 6.5t3 5.5a1 1 0 0 1-14 0 5 5 0 0 1 1-3 1 1 0 0 0 5 0c0-2-1.5-3-1.5-5q0-2 2.5-4"/>',
    'bookmark': '<path d="M17 3a2 2 0 0 1 2 2v15a1 1 0 0 1-1.496.868l-4.512-2.578a2 2 0 0 0-1.984 0l-4.512 2.578A1 1 0 0 1 5 20V5a2 2 0 0 1 2-2z"/>',
    'bookmark-check': '<path d="M17 3a2 2 0 0 1 2 2v15a1 1 0 0 1-1.496.868l-4.512-2.578a2 2 0 0 0-1.984 0l-4.512 2.578A1 1 0 0 1 5 20V5a2 2 0 0 1 2-2z"/><path d="m9 10 2 2 4-4"/>',
    'share': '<path d="M12 2v13"/><path d="m16 6-4-4-4 4"/><path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8"/>',
    'link': '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
    'external-link': '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
    'copy': '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
    'a-large-small': '<path d="m15 16 2.536-7.328a1.02 1.02 1 0 1 1.928 0L22 16"/><path d="M15.697 14h5.606"/><path d="m2 16 4.039-9.69a.5.5 0 0 1 .923 0L11 16"/><path d="M3.304 13h6.392"/>',
    'list-filter': '<path d="M2 5h20"/><path d="M6 12h12"/><path d="M9 19h6"/>',
  };
  function icon(name, attrs = '') {
    return `<svg class="lucide lucide-${name}"${attrs ? ' ' + attrs : ''} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${LUCIDE[name]}</svg>`;
  }
  const ICO = {
    reply: icon('message-circle'),
    repost: icon('repeat-2'),
    like: icon('heart'),
    play: icon('play', 'fill="currentColor"'),
    check: icon('check', 'style="stroke-width:3"')
  };
  function fmtDur(ms) {
    const t = Math.round(Number(ms) / 1000);
    if (!Number.isFinite(t) || t <= 0) return '';
    return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`;
  }
  /** 推文媒体九宫格（最多直接排布 9 格，超 9 张在第 9 格标 +N）。视频/GIF 显示封面 + 播放标；
   *  data-media-list 带完整媒体清单（类型、地址、封面），点开后在全屏查看器里可全量左右翻看与播放；data-origin 是原帖链接。 */
  function mediaGrid(media, origin) {
    if (!media || !media.length) return '';
    const list = media.filter(m => m && (m.url || m.preview_url));
    if (!list.length) return '';
    const show = list.slice(0, 9);
    const extra = list.length > 9 ? list.length - 9 : 0;
    const n = show.length;
    const all = list.map(m => m.preview_url || m.url);
    const items = list.map(m => {
      const vid = (m.type === 'video' || m.type === 'gif' || m.type === 'youtube') && m.url;
      return vid ? {t: m.type, u: m.url, p: m.preview_url || ''} : {t: 'image', u: m.preview_url || m.url};
    });
    return `<div class="media-grid n${n}" data-zoom-list="${esc(all.join('|'))}" data-media-list="${esc(JSON.stringify(items))}"${origin ? ` data-origin="${esc(origin)}"` : ''}>` + show.map((m, i) => {
      const vid = items[i].t !== 'image';
      const src = m.preview_url || m.url;
      const dur = vid && (m.type === 'video' || m.type === 'youtube') ? fmtDur(m.duration_ms) : '';
      const mark = vid ? `<div class="vid-mark" aria-label="${m.type === 'gif' ? '播放动图' : '播放视频'}"><i>${ICO.play}</i>${m.type === 'gif' ? '<span class="vid-dur">GIF</span>' : dur ? `<span class="vid-dur">${esc(dur)}</span>` : ''}</div>` : '';
      const img = vid && !m.preview_url ? `<video src="${esc(m.url)}#t=0.1" muted playsinline preload="metadata" data-media-i="${i}"></video>` : `<img src="${esc(src)}" alt="" loading="lazy" data-zoom="${esc(src)}" data-media-i="${i}">`;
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
      return `<div class="comment${isHot ? ' is-hot' : ''}">${avatar(c.avatar, 'av', cName)}<div class="c-main"><div class="nm c-nm">${hotTag}${esc(cName)}${meta ? ` <span class="meta">${meta}</span>` : ''}${like}${mt}</div><div class="t-body">${esc(text)}</div></div></div>`;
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
  /** 唯一的引用卡组件：按 kind 显示「引用 / 转发 / 回复」。回复的头部是「回复 @某人」，不放头像。
   *  compact = 列表卡：正文截行、不链接化、不出打开按钮（「原帖翻译中」除外）。 */
  function refCardHTML(ref, compact = false) {
    if (!ref) return '';
    const reply = ref.kind === 'reply';
    const name = ref.name || '原帖';
    const at = atHandle(ref.platform, ref.handle);
    const when = postTime(ref.published_at, compact ? fmtListTime : fmtFull);
    const meta = [reply ? '' : at, esc(when)].filter(Boolean).join(' · ');
    const head = `<div class="q-hd" data-av-tone="${avatarTone(name)}"><span class="q-kind">${REF_KIND[ref.kind]}</span>${reply ? '' : quoteAvatar(ref.avatar, name)}<div class="nm">${reply && at ? at : esc(name)}${meta ? ` <span class="meta">${meta}</span>` : ''}</div></div>`;
    const origin = safeHttpUrl(ref.url);
    const open = cls => origin ? `<a class="${cls}" href="${esc(origin)}" target="_blank" rel="noopener" data-quote-link>${isProfileUrl(origin) ? '看 TA 的主页' : '打开原帖'} ›</a>` : '';
    if (ref.pending) {
      return `<div class="quote is-pending" data-ref="${ref.kind}">${head}<div class="q-pending"><div class="skel-lines" aria-hidden="true"><span class="skel-line w90"></span><span class="skel-line w65"></span></div><div class="skel-foot"><span>原帖翻译中</span>${open('q-open-inline')}</div></div></div>`;
    }
    const text = ref.text_zh || ref.text;
    const mt = ref.text_zh ? '<span class="tag mt-badge" title="机器翻译">译</span>' : '';
    const body = text ? `<div class="t-body">${compact ? esc(text) : linkify(text)}</div>`
      : reply || ref.media.length ? '' : '<div class="t-body none">原帖没有文字（可能只有图片或视频）。</div>';
    return `<div class="quote${ref.kind === 'forward' ? ' is-fwd' : ''}" data-ref="${ref.kind}">${head}${mt}${body}${mediaGrid(ref.media, origin)}${compact ? '' : open('q-open')}</div>`;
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
    const platKey = platform ? channelIconKey(platform) : '';
    const av = src ? bloggerAvatar(src) : `<span class="bl-avatar bl-letter" aria-hidden="true">${esc(Array.from(who || '?')[0])}</span>`;
    const inner = profile ? `<button type="button" class="bl-face"${profile} aria-label="查看${esc(who)}的帖子">${av}</button>` : av;
    const badge = platKey ? `<span class="ch-badge" aria-hidden="true">${channelIcon(platKey)}</span>` : '';
    return `<div class="av-wrap"${platKey ? ` data-ch="${esc(platKey)}"` : ''} data-av-tone="${avatarTone(who)}">${inner}${badge}</div>`;
  }
  /** 平台筛选条小字：健康数据显示停更（status 不是 ok/empty）且上次成功不是今天 → 「停更于 MM-DD」。
   *  当天偶发一轮失败不算停更；从没成功过的没有日期可写，也不显示 */
  function platformStaleNote(p, now = new Date()) {
    if (!p || !p.status || ['ok', 'empty'].includes(p.status)) return '';
    const day = p.last_ok_at ? beijingDate(p.last_ok_at) : '';
    return day && day !== beijingDate(now) ? `停更于 ${day.slice(5)}` : '';
  }
  function bloggerPlatformLabel(platform, name) {
    if (platform === 'telegram') return '电报';
    if (platform === 'x') return '推特';
    if (platform === 'youtube') return '油管';
    return name || {weibo: '微博', jike: '即刻', wechat: '公众号', blog: '博客', zhihu: '知乎'}[platform] || '';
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
  function postRowHTML(item, platformName) {
    const b = item.blogger || {};
    const telegram = b.platform === 'telegram';
    const tg = telegram ? item.tg || {} : {};
    const media = telegram ? (tg.media || []) : b.media;
    const breathe = breathingCard({...b, media}) && !(telegram && (item.quote || tg.video_unavailable));
    const d = display(item);
    let text = cardText(d.summary || d.body || '').replace(/\s+/g, ' ').trim();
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
    const title = split.title;
    text = split.text;
    const link = label => `<a href="${esc(itemHash(item.id))}" data-bl-item>${esc(label)}</a>`;
    // 标题整句直出（不再折叠、不再挂「展开标题」）；只有长正文保留「展开全文」
    const longBody = breathe && Array.from(text).length > 140;
    const bodyExpand = longBody ? '<button type="button" class="body-expand" data-body-expand aria-expanded="false">展开全文</button>' : '';
    const main = (telegram && isBareForward(item)) || bareBloggerFwd ? `<div class="fwd-tag">${link('转发')}</div>` : title
      ? `<h3 class="b-title">${link(title)}</h3>${text ? `<p class="b-sum">${esc(longBody ? text : text.slice(0, 300))}</p>${bodyExpand}` : ''}`
      : text ? `<p class="b-text">${link(longBody ? text : text.slice(0, 400))}</p>${bodyExpand}`
      : (b.quote || b.reply_to ? '' : `<p class="b-text">${link(NO_SUMMARY)}</p>`);
    const m = b.metrics || {};
    const metricItems = [['reply', '回复'], ['repost', '转发'], ['like', '点赞']]
      .filter(([k]) => hasMetric(m[k]))
      .map(([k, lbl]) => {
        const interactive = k === 'reply' || k === 'like' ? ' role="button" tabindex="0"' : '';
        const extra = k === 'reply' ? ' data-open-comments' : (k === 'like' ? ' aria-pressed="false"' : '');
        return `<span class="n" data-metric="${k}"${interactive}${extra} aria-label="${lbl} ${esc(fmtN(m[k]))}">${ICO[k]}${fmtN(m[k])}</span>`;
      })
      .join('');
    const metrics = metricItems ? `<span class="metrics">${metricItems}</span>` : '';
    const name = bloggerName(item);
    const platKey = b.platform ? channelIconKey(b.platform) : '';
    const profile = b.platform && b.handle ? ` data-plat-of="${esc(b.platform)}" data-person="${esc(b.handle)}"` : '';
    const face = bloggerFaceHTML({name, avatar: b.avatar, platform: b.platform, profile});
    const who = profile ? `<button type="button" class="bl-name"${profile}>${esc(name)}</button>` : `<span class="bl-name">${esc(name)}</span>`;
    // 列表卡只在头行标「译」；原文对照留在详情页，卡片不再挂「看原文」
    const headMt = d.translated ? `<span class="tag mt-badge" title="${esc(d.label)}">译</span>` : '';
    const cover = telegram && breathe && item.image?.url ? [{type: 'image', ...item.image}] : [];
    const grid = mediaGrid(media?.length ? media : cover, item.url);
    const hasQuoteMedia = !!(b.quote && Array.isArray(b.quote.media) && b.quote.media.length);
    const th = (grid || hasQuoteMedia) ? '' : postThumbHTML(item);
    const quote = refsHTML(item, true);
    const tgStats = telegram ? tgStatsHTML(item, false) : '';
    const hotCmt = hotCommentHTML(item);
    const tgCmt = tg.comments_total || (tg.comments || []).length || 0;
    const tgReplyBtn = `<button type="button" class="act-btn act-reply" data-open-comments aria-label="${tgCmt ? `评论 ${esc(fmtN(tgCmt))} 条` : '查看评论'}">${ICO.reply}${tgCmt ? `<span>${esc(fmtN(tgCmt))}</span>` : ''}</button>`;
    const extraReplyBtn = !telegram && !hasMetric(m.reply) && ((b.comments || []).length || b.hot_comment)
      ? `<button type="button" class="act-btn act-reply" data-open-comments aria-label="查看评论">${ICO.reply}${(b.comments || []).length ? `<span>${esc(fmtN(b.comments.length))}</span>` : ''}</button>`
      : '';
    // 没有任何互动数的短帖不硬撑整行空白：改成 30px 紧凑尾行
    const slim = !telegram && !metrics && !extraReplyBtn;
    const actBar = `<div class="act-bar${slim ? ' slim' : ''}">${telegram ? `<div class="act-group-l">${tgReplyBtn}</div>` : `<div class="act-group-l">${metrics}${extraReplyBtn}</div>`}${cardActionButtonsHTML()}</div>`;
    const videoNote = tg.video_unavailable ? '<span class="bl-video-note">视频 · 前往电报观看</span>' : '';
    const label = (telegram || platformName) && bloggerPlatformLabel(b.platform, platformName);
    const when = postTime(item.published_at, fmtWhen);
    return `<article class="tweet brow${th || grid || hasQuoteMedia ? '' : ' noimg'}${breathe ? ' breathing-card' : ''}${telegram ? ' tg-post' : ''}" data-id="${esc(item.id)}"${platKey ? ` data-ch="${esc(platKey)}"` : ''}>${face}<div class="b-main">
      <div class="bl-who"><div class="bl-who-l"><span class="bl-who-name">${who}${b.verified ? `<span class="blue" title="认证">${ICO.check}</span>` : ''}</span>${label ? `<span class="bl-platform">${esc(label)}</span>` : ''}</div><div class="bl-who-r">${headMt}${when ? `<time datetime="${esc(item.published_at)}">${esc(when)}</time>` : ''}<button type="button" class="bl-more" data-bl-menu aria-label="帖子菜单">${icon('ellipsis')}</button></div></div>
      <div class="bl-content"><div>${main}</div>${th}</div>${grid}${videoNote}${quote}${tgStats}${hotCmt}${actBar}</div></article>`;
  }
  /** 详情插槽 · 媒体：推特等用 blogger.media，电报用 tg.media；文章类和电报没有媒体时用封面（正文块里已有同一张就不放） */
  function detailMediaHTML(item, blocks) {
    const b = item.blogger || {}, tg = item.tg || {};
    const telegram = b.platform === 'telegram';
    const im = item.image && item.image.url ? item.image : null;
    const inBlocks = im && blocks.some(x => x && x.type === 'img' && !x.missing && x.src === im.url);
    const cover = im && !inBlocks ? `<img class="cover" src="${esc(im.url)}" alt="${esc(im.alt || '')}" data-zoom="${esc(im.url)}">` : '';
    if (!telegram) return mediaGrid(b.media, item.url) || (['wechat', 'blog'].includes(b.platform) ? cover : '');
    const media = Array.isArray(tg.media) ? tg.media : [];
    const gallery = media.length > 1 || media.some(m => m && m.type === 'video') ? mediaGrid(media, item.url) : cover;
    const url = safeHttpUrl(item.url);
    const note = tg.video_unavailable && url ? `<p class="muted"><a href="${esc(url)}" target="_blank" rel="noopener">在电报查看无法内播的视频</a></p>` : '';
    // 电报即时预览文章：预览卡的图就是文章首图，正文里已有，不再单独放封面
    return (blocks.length && !media.length ? '' : gallery) + note;
  }
  /** 详情插槽 · 互动：电报是表情 / 浏览 / 评论数，其余是回复 / 转发 / 点赞；拿不到的不显示 */
  function detailStatsHTML(item) {
    const b = item.blogger || {};
    if (b.platform === 'telegram') return tgStatsHTML(item, true);
    const m = b.metrics || {};
    const main = [['reply', '回复'], ['repost', '转发'], ['like', '点赞']].filter(([k]) => hasMetric(m[k]))
      .map(([k, label]) => `<span data-metric="${k}">${ICO[k]}${fmtN(m[k])}<em>${label}</em></span>`).join('');
    const extra = [['view', '浏览'], ['bookmark', '收藏'], ['quote', '引用']].filter(([k]) => Number.isInteger(m[k]) && m[k])
      .map(([k, label]) => `${label} ${fmtN(m[k])}`).join(' · ');
    return `${main ? `<div class="metrics">${main}</div>` : ''}${extra ? `<div class="detail-meta">${esc(extra)}</div>` : ''}`;
  }
  function detailOriginalHTML(item, d) {
    if (!d.translated || !d.orig) return '';
    const o = d.orig, key = esc(`${item.id}-d`);
    const text = o.blocks && o.blocks.length ? `<div class="art-blocks">${blocksHTML(o.blocks, true)}</div>`
      : linkify(o.body || o.summary || (item.subscription_preview === true ? o.title : ''));
    if (!text) return '';
    return `<div class="t-tools"><span class="t-badge">${esc(d.label)}</span><button type="button" class="orig-btn" aria-expanded="false" data-orig="${key}">看原文</button></div><div class="orig" data-orig-box="${key}">${text}</div>`;
  }
  /** 博主详情唯一骨架（全平台）：头部 → 标题 → 正文或正文块 → 转发链 → 媒体 → 引用 → 互动 → 评论。
   *  渠道差异只在插槽里；有正文块的长文把封面放在正文前。opts.comments = 电报评论楼（app.js 渲染）。 */
  function postDetailHTML(item, opts = {}) {
    const b = item.blogger || {};
    const telegram = b.platform === 'telegram';
    const d = display(item);
    let blocks = (articleBlocks(item, d) || []).filter(Boolean);
    const bareFwd = !blocks.length && (telegram ? isBareForward(item) : isBloggerForward(b));
    const raw = blocks.length || bareFwd ? '' : String(d.body || d.summary || '').trim();
    const {title, text} = splitTitleText(d.title, raw, b.platform);
    if (title && blocks.length && ['p', 'h'].includes(blocks[0].type) && norm(blocks[0].text) === norm(title)) blocks = blocks.slice(1);
    const refs = refsHTML(item);
    const media = detailMediaHTML(item, blocks);
    const name = bloggerName(item);
    const meta = [esc(bloggerPlatformLabel(b.platform, opts.platformName)), atHandle(b.platform, b.handle), esc(postTime(item.published_at, fmtFull))].filter(Boolean).join(' · ');
    const badges = `${d.translated ? `<span class="tag mt-badge" title="${esc(d.label)}">译</span>` : ''}${item.highlight ? '<span class="mt-badge hlb">今日重点</span>' : ''}`;
    const head = `<div class="hd">${avatar(b.avatar, 'av', name || '?')}<div class="d-who"><div class="nm">${esc(name)} ${b.verified ? `<span class="blue" title="认证">${ICO.check}</span>` : ''}</div><div class="meta">${meta}</div></div>${badges}</div>`;
    const titleEl = !bareFwd && title ? `<h3 class="b-title">${esc(title)}</h3>` : '';
    const pending = d.bodyPending && !blocks.length ? `<p class="art-pending">${esc(BODY_PENDING)}</p>` : '';
    // 没正文就如实说；只有图、视频或引用的短帖不用说
    const needsBody = telegram || ['wechat', 'blog'].includes(b.platform) || !media;
    const body = bareFwd ? '<div class="fwd-tag">转发</div>'
      : blocks.length ? `<div class="art-blocks" data-blocks>${blocksHTML(blocks, true)}</div>`
      : text ? `<div class="t-body">${linkify(text)}</div>`
      : !raw && !refs && needsBody ? `<div class="t-body none">${esc(NO_BODY)}</div>` : '';
    const content = blocks.length ? media + body + forwardChainHTML(b) : body + forwardChainHTML(b) + media;
    const comments = telegram ? opts.comments || '' : xCommentsHTML(item, false);
    return `<article class="tweet breathing-detail${telegram ? ' tg-detail' : ''}" data-id="${esc(item.id)}">${head}${titleEl}${detailOriginalHTML(item, d)}${pending}${content}${refs}${detailStatsHTML(item)}${comments}</article>`;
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
  function standaloneGeometry(m) {
    if (!m || !m.standalone || !m.ios) return null;
    const portrait = m.innerH >= m.innerW;
    const long = Math.max(m.screenW || 0, m.screenH || 0), short = Math.min(m.screenW || 0, m.screenH || 0);
    const fullH = portrait ? long : short, fullW = portrait ? short : long;
    if (!fullH || Math.abs(fullW - m.innerW) > 2) return null;          // iPad 分屏/窗口：不是整屏，不猜
    const homeBar = portrait && fullH >= 812;                            // 全面屏 iPhone 竖屏才有 Home 条
    const safeBot = m.insetBottom > 0 ? null : (homeBar ? 20 : null);    // env() 错报 0（iOS 26.1 回归 / 27 新装图标）→ 至少留 20px
    const gap = Math.round(fullH - m.innerH);
    // 视口比屏幕矮，且页面画在状态栏下面（顶部安全区 > 0 说明视口从屏幕顶开始）→ 缺口在底部：外壳撑到整屏
    if (gap >= 2 && m.insetTop > 0) return {appH: fullH, safeBot};
    if (gap >= 2) return null;                                           // 状态栏不透明、视口从状态栏下开始：缺口在顶部，不动
    return safeBot === null ? null : {appH: null, safeBot};
  }

  const Lib = {TZ, NO_SUMMARY, NO_BODY, BODY_PENDING, HOT_FAIL, esc, beijingDate, fmtTime, fmtListTime, fmtWhen, fmtFull, dayLabel, fmtDay, fmtRefreshed, fmtN, display, articleBlocks, isWebNews, thumbOk, coverOk, tinyImage, imageSize, rememberImageSize, sourceTone, excerpt, setSourcePlatforms,
    CHANNEL_SVGS, channelIconKey, channelIcon, avatarTone,
    tgStatsHTML, quoteCardHTML, dupHTML, isBareForward, isBloggerForward, postQuote, refsHTML, linkify, safeHttpUrl, splitTitleText, forwardChainHTML, bloggerFaceHTML, platformStaleNote, postDetailHTML, blocksHTML, feedRowHTML, heroHTML, bannerHTML, hotsearchHTML, hotShort, tweetCardHTML, postRowHTML, bloggerAvatar, bloggerPlatformLabel, comparePosts, xCommentsHTML, hotCommentHTML, rowHTML, parseItemHash, itemHash, ICO, icon, mediaGrid, fmtDur, standaloneGeometry};
  if (typeof module !== 'undefined' && module.exports) module.exports = Lib;
  else root.RebangLib = Lib;
})(typeof window !== 'undefined' ? window : globalThis);

// 拾光资讯 方案 M 清场重构：8 项差距的结构回归 + 极端合成样本（只用合成数据）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB_DIR = path.join(__dirname, '../web-v11');
const css = fs.readFileSync(path.join(WEB_DIR, 'app.css'), 'utf8');
const html = fs.readFileSync(path.join(WEB_DIR, 'index.html'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
const T = '2026-12-08T01:00:00Z';
const count = (s, re) => (s.match(re) || []).length;

const SAMPLES = {
  longTitleNews: {
    id: 'cna:long', kind: 'news', channel: 'current', source_id: 'cna',
    source_name: '一个名字非常非常长的国际新闻来源（亚太区域英文频道 · 新加坡总部 · 实时滚动快讯）',
    title: '超长标题'.repeat(40), summary: '摘要第一句。'.repeat(40), published_at: T, lang: 'en', translated: true,
    highlight: true, image: {url: 'media/wide.webp', width: 1600, height: 900},
    translation: {title: '超长标题'.repeat(40), summary: '摘要第一句。'.repeat(40), label: '机器翻译'},
  },
  noImageNoSummary: {id: 'x1:bare', kind: 'news', channel: 'tools', source_id: 'gh', source_name: 'GitHub', title: '只有标题', summary: '', published_at: T, lang: 'zh'},
  pendingTranslation: {
    id: 'bbc:pending', kind: 'news', channel: 'current', source_id: 'bbc-world', source_name: 'BBC World', lang: 'en',
    title: 'Original English title', summary: 'An English preview', published_at: T, translated: true,
    blocks: [{type: 'p', text: 'Original English title'}, {type: 'p', text: 'Long English article. '.repeat(20)}],
    translation: {title: '中文标题', summary: '中文摘要。', summary_source: 'An English preview'},
  },
  whiteMultiImageWeibo: {
    id: 'weibo:white', kind: 'post', channel: null, source_id: 'weibo-demo', source_name: '陈栖迟', title: '', published_at: T,
    summary: '两张白底聊天截屏并排。', body: '两张白底聊天截屏并排。', lang: 'zh',
    blogger: {platform: 'weibo', handle: 'chenqichi', display_name: '陈栖迟', metrics: {reply: 48, repost: 0, like: 315},
      media: [{type: 'image', url: 'media/white-1.png'}, {type: 'image', url: 'media/white-2.png'}],
      comments: [{display_name: '知微见著', handle: 'zhiwei', like: 186, is_hot: true, text: '白底截图也要有边界。'}]},
  },
  oneLineX: {
    id: 'x:short', kind: 'post', channel: null, source_id: 'x-demo', source_name: '归藏', title: '', published_at: T,
    summary: '@williamdotai 对 一屋子电脑', body: '@williamdotai 对 一屋子电脑', lang: 'zh',
    blogger: {platform: 'x', handle: 'op7418', display_name: '归藏'},
  },
  zeroInteractionTg: {
    id: 'tg:zero', kind: 'post', channel: null, source_id: 'zaihuapd', source_name: '在花科技圈', title: '零互动电报', summary: '没有表情也没有评论。',
    url: 'https://t.me/zaihuapd/1', published_at: T, blogger: {platform: 'telegram', handle: 'zaihuapd', display_name: '在花科技圈'},
    tg: {views: 0, views_label: '0', comments_total: 0, reactions: []},
  },
  tgWithComments: {
    id: 'tg:cmt', kind: 'post', channel: null, source_id: 'fxq', source_name: '风向旗参考快讯', title: '长文标题'.repeat(12),
    summary: '电报长正文。'.repeat(40), url: 'https://t.me/fxq/2', published_at: T,
    blogger: {platform: 'telegram', handle: 'fxq', display_name: '风向旗参考快讯'},
    tg: {views: 381, views_label: '381', comments_total: 12, reactions: [{emoji: '👏', count: 2, label: '2'}, {emoji: '🤡', count: 2, label: '2'}]},
  },
  pendingQuote: {
    id: 'x:pending-quote', kind: 'post', channel: null, source_id: 'x-demo', source_name: 'X', title: '', published_at: T,
    summary: '引用一条还没译完的外文帖。', body: '引用一条还没译完的外文帖。', lang: 'zh',
    blogger: {platform: 'x', handle: 'demo', display_name: '苏明远', metrics: {reply: 0, repost: 0, like: 0},
      quote: {handle: 'orig', display_name: 'Original Author', text: 'SECRET ENGLISH ORIGINAL', translation_pending: true, url: 'https://x.com/orig/status/1'}},
  },
};

test('差距 1 / 8：单一导航容器（手机 44px 顶栏 = 桌面 68px 左轨），胶囊条在滚动容器里吸顶；手机底栏 5 项', () => {
  assert.doesNotMatch(html, /class="nav-shell"|id="navShell"|class="desk-rail"/);
  assert.equal(count(html, /<header class="top" id="top">/g), 1);
  assert.match(html, /<div id="channelRoot" class="feed-root"><nav class="chips ch-bar" id="chBar"/);
  assert.equal(count(html, /data-view="/g), 5);
  assert.doesNotMatch(css, /top:338px|top:14px;left:max/);
  assert.match(css, /\.ch-bar,#platChips\{position:sticky;top:0/);
  assert.match(css, /scrollbar-gutter:stable both-edges/, '桌面滚动容器两侧对称留槽，左轨与主列零错位');
  assert.match(css, /--top:44px/);
  assert.match(css, /@media \(max-width:959px\)\{\s*\.feed-root,\.sub,[^}]*scrollbar-width:none/, '手机端滚动条不穿顶栏');
  assert.match(appJs, /dataset\.view === 'brief' && currentView\(\) !== 'brief'\) \{ openBrief\(\)/);
});

test('差距 2 / 3：首屏无荧光黄热搜块；胶囊下不画蓝杠（滑动下划线只留给纯文字分段 Tab）', () => {
  assert.doesNotMatch(appJs, /bento|data-go-hot/);
  assert.doesNotMatch(css, /bento/);
  assert.doesNotMatch(appJs, /chBarInd|moveTabIndicator\(\$\('#platChips'\)|moveTabIndicator\(chips/);
  assert.doesNotMatch(css, /#platChips::after/);
  assert.match(css, /\.tab-indicator\{/);
  assert.match(L.hotsearchHTML({providers: [{id: 'baidu', name: '百度热搜', status: 'ok', items: [{rank: 1, title: 't', url: 'https://a'}]}]}, 'baidu'), /class="hot-tabs"[\s\S]*data-tab-indicator/);
});

test('差距 4：新闻卡顶部通栏眉标 + 全宽正文，无左侧徽标列；已读不整卡灰化、不插「已读」', () => {
  for (const item of [SAMPLES.longTitleNews, SAMPLES.noImageNoSummary, SAMPLES.pendingTranslation]) {
    const row = L.feedRowHTML(item);
    assert.doesNotMatch(row, /news-av/);
    assert.ok(row.indexOf('class="f-meta"') < row.indexOf('<h3>'), '眉标在标题之前');
    assert.match(row, /class="act-bar card-act-bar slim"/, '新闻卡只留 30px 紧凑尾行');
  }
  assert.doesNotMatch(css, /content:"已读"/);
  assert.doesNotMatch(css, /\.read[^{]*\{[^}]*!important/);
  assert.match(css, /\.read :is\(h3,\.b-title,\.t,\.brief-item-title,\.channel-title\)\{color:var\(--read-fg\)\}/);
});

test('差距 5：电报卡评论数只出现一次（底部互动栏），无「看原文」「展开标题」', () => {
  const row = L.postRowHTML(SAMPLES.tgWithComments, '电报');
  assert.equal(count(row, /data-open-comments/g), 1);
  assert.match(row, /class="act-btn act-reply" data-open-comments aria-label="评论 12 条">[\s\S]*?<span>12<\/span><\/button>/);
  assert.doesNotMatch(row, /class="tc"/);
  assert.match(row, /class="tv"[^>]*>[\s\S]*?381<\/span>/, '浏览量弱化收在表情条右端');
  for (const s of Object.values(SAMPLES)) {
    const out = s.kind === 'post' ? L.postRowHTML(s, s.blogger.platform) : L.feedRowHTML(s);
    assert.doesNotMatch(out, /看原文|展开标题|data-title-expand|orig-btn/);
  }
  assert.doesNotMatch(appJs, /data-title-expand/);
  // 弹层打开时程序聚焦落在 tabindex=-1 面板上，不把焦点环直接套在 ✕ 上
  assert.match(appJs, /box\.tabIndex = -1;[\s\S]{0,400}?box\.focus\(\{preventScroll: true\}\)/);
  assert.match(css, /html\.pointer-nav :focus-visible,\[tabindex="-1"\]:focus\{outline:none\}/);
});

test('差距 6：白底多图每格内描边 + 5px 间距；零互动短帖紧凑尾行；标题与正文 6px', () => {
  assert.match(css, /\.media-grid\{margin-top:10px;display:grid;gap:6px\}/, 'D 方案：多图间距 6');
  assert.match(css, /\.media-grid \.cell\{[^}]*border-radius:12px;border:1px solid var\(--media-line\)/, 'D 方案：多图圆角 12');
  assert.match(css, /--media-line:rgba\(15,23,42,\.07\)/);
  assert.match(css, /--media-line:rgba\(255,255,255,\.08\)/);
  assert.match(css, /\.act-bar\.slim\{margin-top:10px;min-height:30px\}/, 'D 方案：卡片底部一行与正文间距 10');
  assert.match(css, /\.brow \.b-title\{margin:0 0 6px;font-size:17px;line-height:25px;font-weight:700/, 'D 方案：卡片标题 17/25/700');
  const shortX = L.postRowHTML(SAMPLES.oneLineX, 'X');
  assert.match(shortX, /class="act-bar slim"/);
  assert.doesNotMatch(shortX, /class="metrics"/);
  const white = L.postRowHTML(SAMPLES.whiteMultiImageWeibo, '微博');
  assert.match(white, /class="media-grid n2"/);
  assert.match(white, /class="hot-cmt" data-open-comments/, '微博热评高亮条照常保留');
  assert.match(white, /class="act-bar"><div class="act-group-l"><span class="metrics">/);
  const zero = L.postRowHTML(SAMPLES.zeroInteractionTg, '电报');
  assert.match(zero, /class="act-btn act-reply" data-open-comments aria-label="查看评论">/, '零互动电报仍有诚实评论入口');
  assert.doesNotMatch(zero, /class="rx"/);
});

test('差距 7：D 方案画布 #F4F5F7 / #0B0D12；评论抽屉「原楼」并入灰色元信息行', () => {
  assert.match(css, /--background:#F4F5F7/);
  assert.match(css, /--background:#0B0D12/);
  assert.match(css, /\.comment \.c-open\{color:var\(--muted-foreground-2\)/);
  assert.match(css, /\.feed-row \.sum \.more\{[^}]*color:var\(--muted-foreground\)/);
  assert.match(css, /\.body-expand\{[^}]*color:var\(--foreground-soft\)/);
});

test('极端样本：超长标题 / 超长来源名不撑破眉标，译文未好才单独说明，外文原文不泄进列表', () => {
  const long = L.feedRowHTML(SAMPLES.longTitleNews);
  assert.match(long, /<div class="f-meta"><span class="src-mark" data-av-tone="[1-6]" aria-hidden="true">一<\/span><span class="src">一个名字非常/);
  assert.match(long, /<span class="tag hl">重点<\/span><span class="when">/);
  assert.match(css, /\.f-meta \.src\{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis/);
  assert.match(css, /\.feed-row h3\{[^}]*-webkit-line-clamp:3/);
  const pending = L.feedRowHTML(SAMPLES.pendingTranslation);
  assert.match(pending, /<\/div><span class="word-count pending">约 \d+ 字 · 原文约 \d+ 字，译文未好<\/span>/);
  assert.doesNotMatch(pending, /Original English title|Long English article/);
  const bare = L.feedRowHTML(SAMPLES.noImageNoSummary);
  assert.match(bare, /class="feed-row noimg"/);
  assert.match(bare, /<p class="sum none">这条没有正文摘要。<\/p>/);
  const quote = L.postRowHTML(SAMPLES.pendingQuote, 'X');
  assert.match(quote, /class="quote is-pending"[\s\S]*原帖翻译中/);
  assert.doesNotMatch(quote, /SECRET ENGLISH ORIGINAL/, '外文译完才上架：待译原帖文字不进卡片');
  const esc = L.feedRowHTML({...SAMPLES.noImageNoSummary, source_name: '<img src=x onerror=alert(1)>', title: '<script>x</script>'});
  assert.doesNotMatch(esc, /<img src=x|<script>/);
});

test('来源微标：同频道同首字的来源颜色不同，同一来源颜色固定且与配置顺序无关', () => {
  const channels = [
    {slug: 'current', source_platforms: {'bbc-world': 'feed', 'guardian-world': 'feed', 'cna-world': 'feed', 'france24-en': 'feed', 'dw-world': 'feed', 'npr-world': 'feed'}},
    {slug: 'finance', source_platforms: {'of-dollars-and-data': 'feed', 'liberty-street-economics': 'feed', 'conversable-economist': 'feed', chattymoney: 'feed', pekingnology: 'feed', 'net-interest': 'feed'}},
    {slug: 'tech-ai', source_platforms: {'google-blog': 'feed', 'openai-blog': 'feed', 'github-blog': 'feed'}},
    {slug: 'digital', source_platforms: {'apple-newsroom': 'feed', 'android-authority': 'feed', macrumors: 'feed'}},
    {slug: 'tools', source_platforms: {'github-trending': 'page', selfhst: 'feed', itsfoss: 'feed'}},
  ];
  const tones = list => Object.fromEntries(list.flatMap(c => Object.keys(c.source_platforms)).map(id => [id, L.sourceTone({source_id: id, source_name: id})]));
  try {
    L.setSourcePlatforms(channels);
    const first = tones(channels);
    for (const c of channels) {
      const ids = Object.keys(c.source_platforms);
      assert.equal(new Set(ids.map(id => first[id])).size, ids.length, `${c.slug} 有来源重色`);
    }
    const reversed = channels.map(c => ({...c, source_platforms: Object.fromEntries(Object.entries(c.source_platforms).reverse())}));
    L.setSourcePlatforms(reversed);
    assert.deepEqual(tones(channels), first);
    // 超过 6 个来源：允许重色，不能死循环
    L.setSourcePlatforms([{slug: 'x', source_platforms: Object.fromEntries(Array.from({length: 9}, (_, i) => [`s${i}`, 'feed']))}]);
    assert.match(L.sourceTone({source_id: 's8', source_name: 's8'}), /^[1-6]$/);
  } finally { L.setSourcePlatforms([]); }
});

test('热评标签与品牌标：不用荧光黄，深浅两色文字对比度 ≥ 4.5；左轨品牌标不铺选中底色', () => {
  assert.doesNotMatch(css, /#FFE411|#F7D23E;--signal/i);
  const lum = hex => hex.match(/\w\w/g).map(x => parseInt(x, 16) / 255).map(v => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
    .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  const pairs = [...css.matchAll(/--signal-bg:#(\w{6});--signal-ink:#(\w{6})/g)];
  assert.equal(pairs.length, 2);
  for (const [, bg, ink] of pairs) {
    const [hi, lo] = [lum(bg), lum(ink)].sort((a, b) => b - a);
    assert.ok((hi + 0.05) / (lo + 0.05) >= 4.5, `${bg}/${ink}`);
  }
  assert.match(css, /\.rail-logo\{[^}]*background:none/);
});

test('热评条：抓到的少于原帖总数时写「原帖 N 条」，齐了才写「查看全部」', () => {
  const post = SAMPLES.whiteMultiImageWeibo;
  assert.match(L.postRowHTML(post, '微博'), /原帖 48 条评论/);
  const full = {...post, blogger: {...post.blogger, metrics: {reply: 1}}};
  assert.match(L.postRowHTML(full, '微博'), /查看全部 1 条评论/);
});

test('新闻大图限高：桌面 200px、手机 160px（阿欢 item 117 e1674）', () => {
  assert.match(css, /\.feed-row\.cover \.thumb\{width:100%;max-height:200px;/);
  assert.match(css, /@media \(width < 600px\)\{\s*\.feed-row\.cover \.thumb\{max-height:160px\}/);
  assert.doesNotMatch(css, /max-height:240px/);
});

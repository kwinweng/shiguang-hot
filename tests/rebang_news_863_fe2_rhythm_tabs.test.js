// item:863 组合 A+C 收官 PR-863-FE2（纯前端）单测：三节奏分流、独立已读语义、降噪聚合、44px 顶栏与筛选抽屉契约（全合成样本）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB_DIR = path.join(__dirname, '../web-v11');
const css = fs.readFileSync(path.join(WEB_DIR, 'app.css'), 'utf8');
const html = fs.readFileSync(path.join(WEB_DIR, 'index.html'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');

function memoryStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem(k) { return store.has(k) ? store.get(k) : null; },
    setItem(k, v) { store.set(k, String(v)); },
    removeItem(k) { store.delete(k); },
  };
}

function makePost(overrides = {}) {
  const b = overrides.blogger || {};
  return {
    id: overrides.id || 'x-demo:1',
    kind: 'post',
    channel: null,
    source_id: overrides.source_id || 'x-demo',
    source_name: overrides.source_name || '合成博主',
    title: overrides.title ?? '',
    summary: overrides.summary ?? '合成短动态内容。',
    body: overrides.body ?? overrides.summary ?? '合成短动态内容。',
    url: overrides.url || 'https://example.test/post/1',
    published_at: overrides.published_at || '2026-12-20T02:15:00Z',
    lang: overrides.lang || 'zh',
    translated: Boolean(overrides.translated),
    tg: overrides.tg,
    blogger: {
      platform: 'x',
      handle: 'demo',
      display_name: '合成博主',
      avatar: null,
      media: [],
      ...b,
    },
  };
}

test('FE2-1 三节奏分流阈值：短社交→快刷、公众号/博客与 >800 字长动态→精读、油管/视频→看片', () => {
  assert.deepEqual(L.BLOGGER_RHYTHMS, ['quick', 'read', 'video']);
  assert.equal(L.READ_LONG_POST_THRESHOLD, 800);

  assert.equal(L.bloggerRhythmOf(makePost({blogger: {platform: 'x'}, body: '简短看法'})), 'quick');
  assert.equal(L.bloggerRhythmOf(makePost({blogger: {platform: 'jike'}, body: '即刻短动态'})), 'quick');
  assert.equal(L.bloggerRhythmOf(makePost({blogger: {platform: 'telegram'}, body: '电报快讯'})), 'quick');
  assert.equal(L.bloggerRhythmOf(makePost({blogger: {platform: 'weibo'}, body: '字'.repeat(800)})), 'quick', '边界 800 字留在快刷');
  assert.equal(L.bloggerRhythmOf(makePost({blogger: {platform: 'weibo'}, body: '字'.repeat(801)})), 'read', '801 字长微博分流到精读');
  assert.equal(L.bloggerRhythmOf(makePost({blogger: {platform: 'x'}, body: '论'.repeat(850)})), 'read', '>800 字长推分流到精读');
  assert.equal(L.bloggerRhythmOf(makePost({blogger: {platform: 'wechat'}, body: '短公众号'})), 'read');
  assert.equal(L.bloggerRhythmOf(makePost({blogger: {platform: 'blog'}, body: '独立博客'})), 'read');
  assert.equal(L.bloggerRhythmOf(makePost({blogger: {platform: 'youtube'}, title: '视频'})), 'video');
  assert.equal(L.bloggerRhythmOf(makePost({
    blogger: {platform: 'x', media: [{type: 'video', url: 'https://example.test/v.mp4', duration_ms: 90000}]},
    body: '一条带短片的推特留在快刷',
  })), 'quick');

  assert.equal(L.defaultRhythmForPlatform('x'), 'quick');
  assert.equal(L.defaultRhythmForPlatform('wechat'), 'read');
  assert.equal(L.defaultRhythmForPlatform('blog'), 'read');
  assert.equal(L.defaultRhythmForPlatform('youtube'), 'video');
  assert.equal(L.platformMatchesRhythm('weibo', 'read'), true, '微博可能有 >800 字长动态，切精读兼容');
  assert.equal(L.platformMatchesRhythm('wechat', 'quick'), false);
  assert.equal(L.platformMatchesRhythm('youtube', 'video'), true);
});

test('FE2-2 未读角标封顶 99+ 与精读独立口径', () => {
  assert.equal(L.formatBadgeCount(0), '');
  assert.equal(L.formatBadgeCount(-5), '');
  assert.equal(L.formatBadgeCount(Number.NaN), '');
  assert.equal(L.formatBadgeCount(1), '1');
  assert.equal(L.formatBadgeCount(99), '99');
  assert.equal(L.formatBadgeCount(100), '99+');
  assert.equal(L.formatBadgeCount(3394), '99+');
  assert.match(appJs, /function bloggerReadUnreadCount\(\)/);
  assert.match(appJs, /navBl\.textContent = L\.formatBadgeCount\(bloggerReadUnreadCount\(\)\)/);
});

test('FE2-3 推特他评/孤立 @ 回复/纯转推识别与默认收起（自回复保留、抽屉可开、个人页始终可见）', () => {
  const bareAt = makePost({id: 'x:at1', summary: '@alice 确实太强了', body: '@alice 确实太强了', blogger: {platform: 'x', handle: 'bob'}});
  const replyToOther = makePost({
    id: 'x:at2', summary: '@alice 确实太强了', body: '@alice 确实太强了',
    blogger: {platform: 'x', handle: 'bob', reply_to: {handle: 'alice', text: '原推文'}},
  });
  const selfReply = makePost({
    id: 'x:self', summary: '补充一条线程自回复', body: '补充一条线程自回复',
    blogger: {platform: 'x', handle: 'carol', reply_to: {handle: 'Carol', text: '上一条'}},
  });
  const pureRt = makePost({
    id: 'x:rt1', summary: '', body: '',
    blogger: {platform: 'x', handle: 'bob', quote: {kind: 'forward', handle: 'alice', text: '被转推原帖'}},
  });
  const withQuote = makePost({
    id: 'x:at3', summary: '@alice 看这条', body: '@alice 看这条',
    blogger: {platform: 'x', handle: 'bob', quote: {handle: 'alice', text: '引用内容'}},
  });
  const normalX = makePost({id: 'x:ok', summary: '正常原创推文', body: '正常原创推文', blogger: {platform: 'x', handle: 'bob'}});
  const weiboAt = makePost({id: 'wb:at', summary: '@官方 微博不误杀', body: '@官方 微博不误杀', blogger: {platform: 'weibo', handle: 'wb1'}});

  assert.equal(L.isContextlessAtReply(bareAt), true);
  assert.equal(L.isContextlessAtReply(replyToOther), false);
  assert.equal(L.isContextlessAtReply(withQuote), false);
  assert.equal(L.isContextlessAtReply(normalX), false);
  assert.equal(L.isContextlessAtReply(weiboAt), false);
  assert.equal(L.isXReplyToOther(replyToOther), true);
  assert.equal(L.isXReplyToOther(selfReply), false);
  assert.equal(L.isPureXRetweet(pureRt), true);
  assert.equal(L.isPureXRetweet(withQuote), false);

  const defaultRes = L.prepareBloggerFeedEntries(
    [bareAt, normalX, replyToOther, selfReply, pureRt, withQuote],
    {rhythm: 'quick', plat: 'all', showAtReplies: false},
  );
  assert.equal(defaultRes.hiddenAtReplies, 3);
  assert.deepEqual(defaultRes.entries.map(e => e.item.id), ['x:ok', 'x:self', 'x:at3']);

  const shownRes = L.prepareBloggerFeedEntries([bareAt, normalX, replyToOther, pureRt], {rhythm: 'quick', plat: 'all', showAtReplies: true, streakMin: 10});
  assert.equal(shownRes.hiddenAtReplies, 0);
  assert.equal(shownRes.entries.length, 4);

  const profileRes = L.prepareBloggerFeedEntries([bareAt, normalX, replyToOther, pureRt], {rhythm: 'quick', plat: 'x', person: 'bob', showAtReplies: false});
  assert.equal(profileRes.hiddenAtReplies, 0);
  assert.equal(profileRes.entries.length, 4);
});

test('FE2-4 降噪聚合：电报默认不混入全部流、显式开启按北京小时聚合 + 同作者连续 >=3 条折叠成 32px 条', () => {
  assert.equal(L.beijingHourKey('2026-12-20T02:05:00Z'), '2026-12-20 10');
  assert.equal(L.beijingHourKey('2026-12-20T02:58:00Z'), '2026-12-20 10');

  const tg1 = makePost({id: 'tg:1', title: '快讯一', published_at: '2026-12-20T02:50:00Z', blogger: {platform: 'telegram', handle: 'ch1', display_name: '华尔街见闻'}});
  const tg2 = makePost({id: 'tg:2', title: '快讯二', published_at: '2026-12-20T02:40:00Z', blogger: {platform: 'telegram', handle: 'ch2', display_name: '动察'}});
  const tg3 = makePost({id: 'tg:3', title: '快讯三', published_at: '2026-12-20T02:30:00Z', blogger: {platform: 'telegram', handle: 'ch1', display_name: '华尔街见闻'}});
  const tg4 = makePost({id: 'tg:4', title: '<script>xss</script>快讯四', published_at: '2026-12-20T02:20:00Z', blogger: {platform: 'telegram', handle: 'ch3', display_name: '在花'}});

  const wb1 = makePost({id: 'wb:1', summary: '发布会第 1 条', published_at: '2026-12-20T02:19:00Z', blogger: {platform: 'weibo', handle: 'feiwei', display_name: '肥威'}});
  const wb2 = makePost({id: 'wb:2', summary: '发布会第 2 条', published_at: '2026-12-20T02:18:00Z', blogger: {platform: 'weibo', handle: 'feiwei', display_name: '肥威'}});
  const wb3 = makePost({id: 'wb:3', summary: '发布会第 3 条', published_at: '2026-12-20T02:17:00Z', blogger: {platform: 'weibo', handle: 'feiwei', display_name: '肥威'}});
  const solo = makePost({id: 'jk:1', summary: '独立一条', published_at: '2026-12-20T02:16:00Z', blogger: {platform: 'jike', handle: 'lijigang', display_name: '李继刚'}});

  // item:953 默认「全部」流不混入电报快讯
  const defaultAll = L.prepareBloggerFeedEntries([tg1, tg2, tg3, tg4, wb1, wb2, wb3, solo], {rhythm: 'quick', plat: 'all'});
  assert.equal(defaultAll.hiddenTelegram, 4);
  assert.deepEqual(defaultAll.entries.map(e => e.kind), ['streak', 'item']);

  // 显式 includeTelegram=true 时仍保留电报按小时聚合卡能力
  const res = L.prepareBloggerFeedEntries([tg1, tg2, tg3, tg4, wb1, wb2, wb3, solo], {rhythm: 'quick', plat: 'all', includeTelegram: true});
  assert.deepEqual(res.entries.map(e => e.kind), ['digest', 'streak', 'item']);
  assert.equal(res.entries[0].hourLabel, '10:00–10:59');
  assert.equal(res.entries[0].items.length, 4);
  assert.equal(res.entries[1].author, '肥威');
  assert.equal(res.entries[1].items.length, 3);

  const digestHtml = L.tgDigestCardHTML(res.entries[0]);
  assert.match(digestHtml, /电报快讯 · 10:00–10:59 · 4 条/);
  assert.match(digestHtml, /data-digest-extra hidden/);
  assert.match(digestHtml, /展开全部 4 条 ›/);
  assert.doesNotMatch(digestHtml, /<script>/, '快讯标题必须转义 XSS');

  const streakHtml = L.authorStreakBarHTML(res.entries[1], () => '微博');
  assert.match(streakHtml, /发布会第 1 条/, '同作者连发默认露出最新第 1 条');
  assert.match(streakHtml, /class="bl-streak-bar" data-streak-toggle[^>]*aria-expanded="false"/);
  assert.match(streakHtml, /展开 肥威 其余 2 条动态/);
  assert.match(streakHtml, /data-streak-items hidden/);
  assert.ok(streakHtml.indexOf('发布会第 1 条') < streakHtml.indexOf('data-streak-items hidden'));
  assert.ok(streakHtml.indexOf('发布会第 2 条') > streakHtml.indexOf('data-streak-items hidden'));

  // 精读不折叠同作者长文
  const readRes = L.prepareBloggerFeedEntries([wb1, wb2, wb3], {rhythm: 'read', plat: 'all'});
  assert.deepEqual(readRes.entries.map(e => e.kind), ['item', 'item', 'item']);
});

test('FE2-5 三节奏独立已读：快刷蓝线锚点 / 精读队列统计条 / 看片观看进度红条与诚实降级格', () => {
  // 1) 快刷蓝线锚点
  const st = memoryStorage();
  assert.equal(L.loadQuickAnchor(st), null);
  const ts = Date.parse('2026-12-20T02:42:00Z'); // 北京时间 10:42
  assert.equal(L.saveQuickAnchor({id: 'x:123', ts}, st), true);
  assert.deepEqual(L.loadQuickAnchor(st), {id: 'x:123', ts});
  assert.equal(L.formatAnchorTime(ts), '10:42');
  const anchorHtml = L.quickAnchorDividerHTML({id: 'x:123', ts});
  assert.match(anchorHtml, /class="bl-anchor-line" data-quick-anchor="x:123"/);
  assert.match(anchorHtml, /上次看到这里 · 10:42/);
  // 坏 JSON 容错
  assert.equal(L.loadQuickAnchor(memoryStorage({[L.QUICK_ANCHOR_KEY]: '{bad'})), null);

  // 2) 精读队列条
  const a1 = makePost({id: 'wx:1', body: '文'.repeat(1200), blogger: {platform: 'wechat'}});
  const a2 = makePost({id: 'wx:2', body: '文'.repeat(900), blogger: {platform: 'wechat'}});
  const stats = L.computeReadQueueStats([a1, a2], new Set(['wx:1']));
  assert.equal(stats.total, 2);
  assert.equal(stats.readCount, 1);
  assert.equal(stats.unreadCount, 1);
  assert.equal(stats.pct, 50);
  const qHtml = L.readQueueBarHTML(stats);
  assert.match(qHtml, /已加载的精读 1 篇 · 约 \d+ 分钟/);
  assert.match(qHtml, /已读 1 \/ 2/);
  assert.match(qHtml, /width:50%/);
  const doneHtml = L.readQueueBarHTML(L.computeReadQueueStats([a1], new Set(['wx:1'])));
  assert.match(doneHtml, /已加载的精读 1 篇已全部读完/);

  // 3) 看片进度红条与破图诚实占位
  const vSt = memoryStorage();
  L.saveVideoWatchProgress('yt:1', 65, vSt);
  assert.equal(L.loadVideoWatchMap(vSt)['yt:1'].pct, 65);
  const ytOk = makePost({
    id: 'yt:1', title: '深入解析注意力机制', url: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
    blogger: {
      platform: 'youtube', handle: 'karpathy', display_name: 'Karpathy',
      media: [{type: 'youtube', url: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', preview_url: 'https://img.test/yt.svg', duration_ms: 1122000}],
    },
  });
  const tileHtml = L.videoGridCardHTML(ytOk, {watchPct: 65});
  assert.match(tileHtml, /bl-vid-tile is-watched/);
  assert.doesNotMatch(tileHtml, /bl-vid-tile is-watched read/, '视频观看状态与文章已读分离');
  assert.match(tileHtml, /class="vid-dur">18:42<\/span>/);
  assert.match(tileHtml, /class="bl-vid-prog" data-watch-pct="65"/);
  assert.match(tileHtml, /data-person="karpathy" data-plat-of="youtube"/);

  // 无缩略图视频直接落诚实降级格
  const ytNoThumb = makePost({
    id: 'yt:2', title: '缺失缩略图视频', url: 'https://www.youtube.com/watch?v=abcdefghijk',
    blogger: {platform: 'youtube', handle: 'ch', display_name: '油管主', media: [{type: 'youtube', url: 'https://www.youtube.com/watch?v=abcdefghijk', duration_ms: 65000}]},
  });
  const brokenTile = L.videoGridCardHTML(ytNoThumb);
  assert.match(brokenTile, /cell is-vid is-broken/);
  assert.match(brokenTile, /缩略图加载失败/);
  assert.match(brokenTile, /打开原视频 ↗/);
  assert.match(brokenTile, /1:05/);

  // 详情页内嵌 YouTube 播放器使用 youtube-nocookie iframe
  const detailHtml = L.postDetailHTML(ytOk, {platformName: '油管'});
  assert.match(detailHtml, /class="bl-vid-embed"/);
  assert.match(detailHtml, /https:\/\/www\.youtube-nocookie\.com\/embed\/dQw4w9WgXcQ/);
});

test('FE2-6 结构与样式契约：44px 下划线顶栏、废除 .bl-chip、横屏四列网格与防抖滚动收起', () => {
  assert.doesNotMatch(html, /id="platChips"/);
  assert.match(html, /id="blTopBar"/);
  assert.match(html, /id="blRhythmTabs"[\s\S]*data-rhythm="quick"[\s\S]*data-rhythm="read"[\s\S]*data-rhythm="video"/);
  assert.match(html, /id="btnBlFilter"/);
  assert.match(html, /id="blQueueHost"/);

  assert.doesNotMatch(css, /#platChips|\.bl-chip\b/);
  assert.match(css, /\.bl-topbar\{[^}]*height:44px/);
  assert.match(css, /\.bl-topbar\.is-bar-hidden\{transform:translateY\(-100%\)/);
  assert.match(css, /\.bl-streak-bar\{[^}]*height:32px/);
  assert.match(css, /\.bl-video-grid\{display:grid;grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/);
  assert.match(css, /grid-template-columns:repeat\(4,minmax\(0,1fr\)\)/);
  assert.match(css, /\.bl-vid-prog span\{[^}]*background:var\(--like\)/);
  assert.ok(
    css.indexOf('.media-grid.bl-vid-grid-media') > css.indexOf('.media-grid .cell.is-broken'),
    '.media-grid.bl-vid-grid-media 必须声明在通用 .media-grid .cell.is-broken 之后，避免破图格缩水或被覆盖',
  );
  assert.match(appJs, /function syncBloggerScrollPos\(/);
  assert.match(appJs, /function bindBloggerScroll\(\)/);
});

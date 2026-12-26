// item:863 组合 A+C 第一棒底座（DESIGN.md v2.1 + 4 形态卡片 + 标题 2 行截断 + 同篇多 ID 去重 + 横屏双栏 + 详情解耦）回归测试。
// 全部使用合成样本，不碰生产数据。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const ROOT = path.join(__dirname, '..');
const designMd = fs.readFileSync(path.join(ROOT, 'docs/DESIGN.md'), 'utf8');
const appJs = fs.readFileSync(path.join(ROOT, 'web-v11/app.js'), 'utf8');
const css = fs.readFileSync(path.join(ROOT, 'web-v11/app.css'), 'utf8');

const T = '2026-12-20T03:00:00Z';

const mkPost = (platform, extra = {}, blogger = {}) => ({
  id: `${platform}-syn:1`,
  kind: 'post',
  channel: null,
  source_id: `${platform}-syn`,
  source_name: '合成博主',
  url: `https://example.test/${platform}/1`,
  published_at: T,
  title: '',
  summary: '这是一条合成短帖正文。',
  body: '这是一条合成短帖正文。',
  lang: 'zh',
  translated: false,
  chinese_release: true,
  ...extra,
  blogger: {platform, handle: 'syn', display_name: '合成博主', avatar: null, ...blogger},
});

test('1) docs/DESIGN.md 完整吸收 Claude §6 全部 9 项口径适配组合 A+C', () => {
  assert.match(designMd, /横屏手机（`orientation:landscape` 且 `max-height ≤ 520px`/);
  assert.match(designMd, /禁止命中平板三栏/);
  assert.match(designMd, /快刷 · 精读 · 看片/);
  assert.match(designMd, /orderBloggerPlatforms/);
  assert.match(designMd, /已加载 X \/ 共 Y 条/);
  assert.match(designMd, /位置锚点/);
  assert.match(designMd, /队列计数/);
  assert.match(designMd, /观看进度/);
  assert.match(designMd, /短帖（`< 280` 字且无正文块）点击原地展开全文与评论/);
  assert.match(designMd, /不显示阅读时长/);
  assert.match(designMd, /触屏设备/);
  assert.match(designMd, /## 6\. 博主模块规格/);
  assert.match(designMd, /动态卡[\s\S]*长文卡[\s\S]*视频卡[\s\S]*快讯聚合卡/);
  assert.match(designMd, /稍后读/);
});

test('2) 双端平台排序统一走 orderBloggerPlatforms；统计行诚实标示「已加载 X / 共 Y 条」；单平台去重平台小字', () => {
  assert.match(appJs, /function bloggerFilters\(\)[\s\S]{0,160}L\.orderBloggerPlatforms\(/);
  assert.match(appJs, /function renderNavTree\(\)[\s\S]{0,1600}L\.orderBloggerPlatforms\(/);
  assert.equal(L.formatListStat({loaded: 30, total: 2240, unread: 28, paginate: true}), '已加载 30 / 共 2240 条 · 28 未读');
  assert.equal(L.formatListStat({loaded: 12, total: 12, unread: 5, paginate: true}), '已加载 12 / 共 12 条 · 5 未读');
  assert.equal(L.formatListStat({loaded: 12, total: 12, unread: 5, paginate: false}), '共 12 篇 · 5 未读');
  assert.equal(L.formatListStat({loaded: 0, total: 0, unread: 0}), '');

  // 全部视图保留平台小字；单平台视图（hidePlatform: true）去掉重复平台小字
  const xPost = mkPost('x', {}, {display_name: '宝玉', handle: 'dotey'});
  assert.match(L.postRowHTML(xPost, 'X', {hidePlatform: false}), /<span class="bl-platform">推特<\/span>/);
  assert.doesNotMatch(L.postRowHTML(xPost, 'X', {hidePlatform: true}), /class="bl-platform"/);

  // 单平台视图对 4 家仅预览博客仍保留「仅预览 · 读原文」入口，不误删
  const previewBlog = mkPost('blog', {title: '云风随笔', summary: '摘要内容'}, {handle: 'codingnow', display_name: '云风'});
  const singleBlogRow = L.postRowHTML(previewBlog, '博客', {hidePlatform: true});
  assert.doesNotMatch(singleBlogRow, /博客/);
  assert.match(singleBlogRow, /仅预览/);
  assert.match(singleBlogRow, /读原文/);
});

test('3) 标题 2 行强制截断兜底（根治 1104 字文字墙）+ 同篇多 ID 前端渲染保护', () => {
  assert.match(css, /\.brow \.b-title\{[^}]*-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden/);
  assert.match(css, /\.article-body \.tweet \.b-title\{[^}]*-webkit-line-clamp:unset;overflow:visible/);

  const wallBody = '当中国品牌开始替代进口时，这是一篇正文被异常灌入标题字段的公众号超长文字墙样本。' + '详细段落内容用来模拟 1104 字公众号正文直接落进 title 字段的极端异常样本。'.repeat(28);
  const guarded = L.guardLongPostTitle(wallBody, '', 'wechat');
  assert.ok(Array.from(guarded.title).length <= L.MAX_SAFE_TITLE_CHARS, '异常超长标题必须被拆分至 ≤120 字');
  assert.ok(guarded.text.length > 100, '剩余正文回填至摘要/正文槽位，不丢内容');

  const wallPost = mkPost('wechat', {id: 'wechat:wall-1', title: wallBody, summary: wallBody, body: wallBody}, {handle: 'mactalk', display_name: 'MacTalk'});
  const wallRow = L.postRowHTML(wallPost, '公众号');
  assert.match(wallRow, /data-card-kind="longform"/);
  const h3Text = wallRow.match(/<h3 class="b-title"><a[^>]*>([^<]+)<\/a><\/h3>/)[1];
  assert.ok(Array.from(h3Text).length <= L.MAX_SAFE_TITLE_CHARS);
  assert.match(wallRow, /<p class="b-sum">/);

  // 同篇多 ID 前端去重：不同 ID + 作者括注变体（MacTalk vs MacTalk（池建强））+ ±5 分钟内自动合并
  const dupA = mkPost('wechat', {id: 'MP_WXS_WR17h8', title: '当中国品牌开始替代进口时，重做一台咖啡机', published_at: '2026-12-20T03:00:00Z'}, {handle: 'mactalk_1', display_name: 'MacTalk'});
  const dupB = mkPost('wechat', {id: 'MP_WXS_iiRjV', title: '当中国品牌开始替代进口时，重做一台咖啡机', published_at: '2026-12-20T03:03:00Z'}, {handle: 'mactalk_2', display_name: 'MacTalk（池建强）'});
  const dupC = mkPost('wechat', {id: '__biz_MjM5_3', title: '当中国品牌开始替代进口时，重做一台咖啡机。' + '正文被灌入标题变体'.repeat(20), published_at: '2026-12-20T03:04:00Z'}, {handle: 'mactalk_3', display_name: 'MacTalk'});
  const farTime = mkPost('wechat', {id: 'MP_WXS_FAR', title: '当中国品牌开始替代进口时，重做一台咖啡机', published_at: '2026-12-20T05:00:00Z'}, {handle: 'mactalk_1', display_name: 'MacTalk'});
  const diffTitle = mkPost('wechat', {id: 'MP_WXS_OTHER', title: '另一篇完全不同的公众号深度长文标题', published_at: '2026-12-20T03:01:00Z'}, {handle: 'mactalk_1', display_name: 'MacTalk'});

  const deduped = L.dedupeBloggerPosts([dupA, dupB, dupC, farTime, diffTitle]);
  assert.deepEqual(deduped.map(x => x.id), ['MP_WXS_WR17h8', 'MP_WXS_FAR', 'MP_WXS_OTHER']);
});

test('4) 4 形态卡片骨架（动态/长文/视频/快讯聚合）+ 外链占位防塌成细线', () => {
  // 动态卡：单行灰字互动、取消 3 层堆叠尾巴
  const tgFeed = mkPost('telegram', {
    id: 'tg:feed-1',
    title: '简短电报动态',
    summary: '这是一条简短电报动态内容。',
    body: '这是一条简短电报动态内容。',
    tg: {views: 12000, views_label: '12K', comments_total: 8, reactions: [{emoji: '👍', count: 32, label: '32'}]},
  });
  const feedRow = L.postRowHTML(tgFeed, '电报');
  assert.equal(L.bloggerCardKind(tgFeed), 'feed');
  assert.match(feedRow, /data-card-kind="feed"/);
  assert.match(feedRow, /data-short-post="1"/);
  assert.doesNotMatch(feedRow, /class="tg-stats"/);
  assert.doesNotMatch(feedRow, /class="hot-cmt"/);
  assert.match(feedRow, /class="bl-tg-meta"/);

  // 长文卡：标题 2 行 + 摘要 2 行 + 右侧 72×72 封面 + 阅读时长
  const longWechat = mkPost('wechat', {
    id: 'wx:long-1',
    title: '深度长文：重做一台咖啡机',
    summary: '这是一篇深度长文摘要。',
    body: '深度长文正文段落。'.repeat(120),
    image: {url: 'https://img.test/cover-72.jpg', width: 600, height: 600},
    blocks: [{type: 'p', text: '深度长文正文段落。'.repeat(120)}],
  });
  const lfRow = L.postRowHTML(longWechat, '公众号');
  assert.equal(L.bloggerCardKind(longWechat), 'longform');
  assert.match(lfRow, /data-card-kind="longform"/);
  assert.match(lfRow, /class="thumb bl-cover-72"/);
  assert.match(lfRow, /class="bl-read-time">约 \d+ 分钟<\/span>/);
  assert.match(css, /\.brow \.thumb\.bl-cover-72\{width:72px;height:72px/);

  // 视频卡：16:9 缩略图 + 右下角 duration_ms 时长角标（含小时格式化），绝不显示阅读时长
  const ytVideo = mkPost('youtube', {
    id: 'yt:vid-1',
    title: '从零手写一个 Tokenizer',
    summary: '详细讲解分词器实现。',
    body: '详细讲解分词器实现。',
  }, {
    handle: 'karpathy',
    display_name: 'Andrej Karpathy',
    media: [{
      type: 'youtube',
      url: 'https://www.youtube-nocookie.com/embed/zduSFxRajkE',
      preview_url: 'https://i.ytimg.com/vi/zduSFxRajkE/hqdefault.jpg',
      duration_ms: 7985000, // 2:13:05
    }],
  });
  assert.equal(L.fmtDur(7985000), '2:13:05');
  assert.equal(L.bloggerCardKind(ytVideo), 'video');
  assert.deepEqual(L.readingStats(ytVideo), {chars: 0, minutes: 0, text: ''});
  const vidRow = L.postRowHTML(ytVideo, '油管');
  assert.match(vidRow, /data-card-kind="video"/);
  assert.match(vidRow, /class="vid-dur">2:13:05<\/span>/);
  assert.doesNotMatch(vidRow, /bl-read-time|约 \d+ 分钟/);
  const vidDetail = L.postDetailHTML(ytVideo, {platformName: '油管'});
  assert.doesNotMatch(vidDetail, /约 \d+ 分钟/);

  // 快讯聚合卡骨架
  const digestCard = mkPost('telegram', {
    id: 'tg:digest-10',
    card_kind: 'digest',
    title: '电报快讯 · 10:00–11:00 · 4 条',
    digest_items: ['快讯一', '快讯二', '快讯三', '快讯四'],
  });
  const dgRow = L.postRowHTML(digestCard, '电报');
  assert.equal(L.bloggerCardKind(digestCard), 'digest');
  assert.match(dgRow, /data-card-kind="digest"/);
  assert.match(dgRow, /展开全部 4 条 ›/);

  // 外链单图最小占位高防塌成细线 + 诚实占位降级
  assert.match(css, /\.media-grid\.n1 \.cell\{[^}]*min-height:140px/);
  assert.match(css, /\.media-grid \.cell\.is-broken\{[^}]*min-height:140px/);
  assert.match(appJs, /function markMediaCellBroken\(/);
  assert.match(appJs, /data-media-retry/);
});

test('5) 横屏手机专属双栏断点 + 详情解耦（短帖原地展开、触屏隐藏 J 键）', () => {
  const landBlock = css.match(/@media \(orientation:landscape\) and \(max-height:520px\)\{([\s\S]*?)\n\}/);
  assert.ok(landBlock, '缺少横屏手机专属双栏断点');
  const lb = landBlock[1];
  assert.match(lb, /\.app\{display:grid;grid-template-columns:min\(380px,46vw\) minmax\(0,1fr\)/);
  assert.match(lb, /\.mini-rail,\.pane-resizer,\.tabbar\{display:none\}/);
  assert.match(lb, /\.list-head\{[^}]*height:36px/);
  assert.match(lb, /\.article-bar\{height:36px/);
  assert.match(lb, /\.reader-empty \.empty-kicker,\.reader-empty \.reader-empty-acts,\.reader-empty \.kbd-sheet\{display:none\}/);
  assert.match(lb, /\.bl-video-layout\{display:grid;grid-template-columns:160px minmax\(0,1fr\)/);

  // 触屏设备隐藏 J 连读与快捷键速查
  assert.match(css, /@media \(hover:none\) and \(pointer:coarse\)\{\s*\.nc-kbd,\.kbd-sheet\{display:none\}\s*\}/);
  assert.match(appJs, /function isTouchDevice\(\)/);
  assert.match(appJs, /const kbdHint = isTouchDevice\(\) \? '' : '<span class="nc-kbd">/);

  // 详情解耦：短帖判定 + 原地展开面板（含防 XSS）
  const shortJike = mkPost('jike', {
    id: 'jike:short-1',
    summary: '明天见 <script>alert(1)</script> https://example.test/ok',
    body: '明天见 <script>alert(1)</script> https://example.test/ok',
  }, {
    handle: 'u1',
    display_name: '少楠',
    comments: [{display_name: '读者', text: '不见不散！', like: 5}],
  });
  assert.equal(L.isShortBloggerPost(shortJike), true);
  assert.doesNotMatch(L.postDetailHTML(shortJike), /约 \d+ 分钟/);
  const inlineHtml = L.postInlineDetailHTML(shortJike);
  assert.match(inlineHtml, /data-inline-detail/);
  assert.match(inlineHtml, /data-inline-collapse/);
  assert.match(inlineHtml, /不见不散/);
  assert.match(inlineHtml, /https:\/\/example\.test\/ok/);
  assert.doesNotMatch(inlineHtml, /<script>/);

  // 长帖（≥280 字）与带 blocks 帖子不判为短帖
  const longX = mkPost('x', {id: 'x:long-1', summary: '这是一段超长推特串内容。'.repeat(30), body: '这是一段超长推特串内容。'.repeat(30)});
  assert.equal(L.isShortBloggerPost(longX), false);
  const blockPost = mkPost('telegram', {id: 'tg:blk-1', summary: '短摘要', blocks: [{type: 'p', text: '正文块'}]});
  assert.equal(L.isShortBloggerPost(blockPost), false);
});

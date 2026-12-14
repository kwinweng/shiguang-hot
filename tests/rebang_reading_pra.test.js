// 拾光资讯 item:258 PR-A（6 钮底栏实底托盘 + 相邻下一篇首图预取同源解析 + 破图安全边界）纯函数与静态契约单测。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB = path.join(__dirname, '../web-v11');
const html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');

function firstImgSrcFromHTML(markup) {
  const m = markup.match(/<img\b[^>]*\bsrc="([^"]+)"/);
  if (!m) return '';
  return m[1].replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'");
}

test('首图解析与新闻详情渲染同源：封面与正文 b-img 去重、缺图跳过、待译与查询参数逐字符一致', () => {
  const coverUrl = 'https://cdn.example.test/img/cover.jpg?sig=abc&w=1200';
  const bodyUrl = 'https://cdn.example.test/img/body-1.jpg?sig=def&w=800';

  // 1. 封面与正文首图不同：渲染先出封面，预取返回封面
  const distinct = {
    id: 'rss:1', kind: 'news', source_id: 'rss', source_name: 'RSS',
    title: '中文标题', summary: '摘要', lang: 'zh',
    image: {url: coverUrl},
    blocks: [{type: 'p', text: '段落'}, {type: 'img', src: bodyUrl}],
  };
  assert.equal(L.firstDetailImageUrl(distinct), coverUrl);

  // 2. 封面与正文图重复：封面被去重，渲染出正文首图，预取返回同一正文首图
  const dupCover = {
    id: 'rss:2', kind: 'news', source_id: 'rss', source_name: 'RSS',
    title: '中文标题', summary: '摘要', lang: 'zh',
    image: {url: bodyUrl},
    blocks: [{type: 'p', text: '段落'}, {type: 'img', src: bodyUrl}],
  };
  assert.equal(L.firstDetailImageUrl(dupCover), bodyUrl);
  assert.equal(L.newsDetailMediaPlan(dupCover, L.display(dupCover), dupCover.blocks).kind, 'none');

  // 3. 正文首张 missing 跳过，取下一张真实 b-img
  const skipMissing = {
    id: 'rss:3', kind: 'news', source_id: 'rss', source_name: 'RSS',
    title: '中文标题', summary: '摘要', lang: 'zh',
    blocks: [{type: 'img', missing: true}, {type: 'img', src: bodyUrl}],
  };
  assert.equal(L.firstDetailImageUrl(skipMissing), bodyUrl);

  // 4. TG 多图 / 视频（有 preview_url vs 无 preview_url）
  const tgMulti = {
    id: 'tg:1', kind: 'news', source_id: 'tg', source_name: 'TG',
    title: '标题', summary: '摘要', lang: 'zh',
    tg: {media: [{type: 'video', url: 'https://v.test/a.mp4'}, {type: 'image', url: 'https://img.test/p2.jpg', preview_url: 'https://img.test/p2-prev.jpg'}]},
  };
  assert.equal(L.firstDetailImageUrl(tgMulti), 'https://img.test/p2-prev.jpg');
  assert.equal(firstImgSrcFromHTML(L.mediaGrid(tgMulti.tg.media)), 'https://img.test/p2-prev.jpg');

  // 5. 待译外文新闻（held）返回空串，不预取
  const held = {
    id: 'bbc-world:99', kind: 'news', source_id: 'bbc-world', source_name: 'BBC World',
    title: 'English only headline for testing', summary: 'English summary', lang: 'en', translated: false,
    image: {url: coverUrl},
  };
  assert.equal(L.firstDetailImageUrl(held), '');
});

test('首图解析与博主详情 detailMediaHTML 同源：preview_url || url、博客封面去重、X 不误取 item.image', () => {
  const prevUrl = 'https://cdn.example.test/blog/prev.jpg?a=1&b=2';
  const fullUrl = 'https://cdn.example.test/blog/full.jpg?a=1&b=2';
  const bodyImg = 'https://cdn.example.test/blog/in-body.png?k=9&v=2';

  // 1. 博主 media 优先 preview_url || url，与 postDetailHTML 实际渲染完全一致
  const blogWithMedia = {
    id: 'blog:1', kind: 'post', source_id: 'blog-a', source_name: '甲博客',
    title: '博客长文', summary: '摘要', lang: 'zh',
    blogger: {
      platform: 'blog', handle: 'a', display_name: '甲',
      media: [{type: 'image', url: fullUrl, preview_url: prevUrl}],
    },
    blocks: [{type: 'img', src: bodyImg}],
  };
  const renderedBlog = L.postDetailHTML(blogWithMedia);
  assert.equal(L.firstDetailImageUrl(blogWithMedia), prevUrl);
  assert.equal(firstImgSrcFromHTML(renderedBlog), prevUrl);

  // 2. 博客无 media、封面不在 blocks -> 取封面；封面已在 blocks -> 取 blocks 首图
  const blogCoverOnly = {
    id: 'blog:2', kind: 'post', source_id: 'blog-a', source_name: '甲博客',
    title: '博客长文', summary: '摘要', lang: 'zh',
    image: {url: fullUrl},
    blogger: {platform: 'blog', handle: 'a', display_name: '甲'},
    blocks: [{type: 'p', text: '段落'}, {type: 'img', src: bodyImg}],
  };
  assert.equal(L.firstDetailImageUrl(blogCoverOnly), fullUrl);
  assert.equal(firstImgSrcFromHTML(L.postDetailHTML(blogCoverOnly)), fullUrl);

  const blogCoverInBlocks = {
    ...blogCoverOnly,
    image: {url: bodyImg},
  };
  assert.equal(L.firstDetailImageUrl(blogCoverInBlocks), bodyImg);
  assert.equal(firstImgSrcFromHTML(L.postDetailHTML(blogCoverInBlocks)), bodyImg);

  // 3. X 帖子无 blogger.media 时，detailMediaHTML 不渲染 item.image，firstDetailImageUrl 也不应误预取
  const xNoMedia = {
    id: 'x:1', kind: 'post', source_id: 'x-u', source_name: 'X',
    title: '', summary: '短帖', body: '短帖', lang: 'zh',
    image: {url: fullUrl},
    blogger: {platform: 'x', handle: 'u', display_name: 'U', media: []},
  };
  assert.equal(L.firstDetailImageUrl(xNoMedia), '');
  assert.equal(firstImgSrcFromHTML(L.postDetailHTML(xNoMedia)), '');

  // 4. 电报长文（有 blocks 无 tg.media）跳过重复封面，取 blocks 首图
  const tgArticle = {
    id: 'tg:2', kind: 'post', source_id: 'tg-u', source_name: 'TG',
    title: '电报长文', summary: '摘要', lang: 'zh',
    image: {url: fullUrl},
    blogger: {platform: 'telegram', handle: 'ch', display_name: '频道'},
    blocks: [{type: 'p', text: '正文'}, {type: 'img', src: bodyImg}],
  };
  assert.equal(L.firstDetailImageUrl(tgArticle), bodyImg);
  assert.equal(firstImgSrcFromHTML(L.postDetailHTML(tgArticle)), bodyImg);
});

test('预取地址安全过滤：允许 http/https 与相对路径，拒绝危险协议与协议相对地址', () => {
  assert.equal(L.isPrefetchableImageUrl('https://cdn.test/a.jpg?x=1&y=2'), true);
  assert.equal(L.isPrefetchableImageUrl('http://cdn.test/a.png'), true);
  assert.equal(L.isPrefetchableImageUrl('media/a.jpg'), true);
  assert.equal(L.isPrefetchableImageUrl('javascript:alert(1)'), false);
  assert.equal(L.isPrefetchableImageUrl('data:image/svg+xml,<svg/>'), false);
  assert.equal(L.isPrefetchableImageUrl('blob:https://example.test/1'), false);
  assert.equal(L.isPrefetchableImageUrl('//evil.test/a.jpg'), false);
  assert.equal(L.isPrefetchableImageUrl(''), false);
  assert.equal(L.isPrefetchableImageUrl(null), false);
});

test('PR-A 结构与安全契约：6 钮底栏在 .d-dock 内、破图占位纯 DOM 构建无 innerHTML、预取不设 crossOrigin', () => {
  const dockMatch = html.match(/<div class="d-dock" id="dDock">([\s\S]*?)<\/div>\s*<\/div>/);
  assert.ok(dockMatch, 'index.html 存在 #dDock 实底托盘');
  const barIdx = html.indexOf('id="dBar"');
  const navIdx = html.indexOf('id="artNav"');
  const sepIdx = html.indexOf('id="dBarSep"');
  const fontIdx = html.indexOf('id="dFont"');
  const favIdx = html.indexOf('id="dFav"');
  const shareIdx = html.indexOf('id="dShare"');
  const cmtIdx = html.indexOf('id="dCmt"');
  assert.ok(barIdx < navIdx && navIdx < sepIdx && sepIdx < fontIdx && fontIdx < favIdx && favIdx < shareIdx && shareIdx < cmtIdx,
    '6 钮与分隔线顺序严格为 < > | Aa 收藏 分享 评论');

  assert.match(css, /\.article-bar\{position:relative;flex:none;/);
  assert.match(css, /\.d-dock\{flex:none;/);
  assert.match(css, /env\(safe-area-inset-bottom|var\(--safe-bot\)/);

  const brokenBlock = appJs.match(/function bindArticleBrokenImages\([\s\S]*?\n  \}\n/);
  assert.ok(brokenBlock, '存在 bindArticleBrokenImages');
  assert.doesNotMatch(brokenBlock[0], /innerHTML/, '破图占位严禁使用 innerHTML 拼接');

  const prefetchBlock = appJs.match(/function prefetchNextFirstImage\([\s\S]*?\n  \}\n/);
  assert.ok(prefetchBlock, '存在 prefetchNextFirstImage');
  assert.doesNotMatch(prefetchBlock[0], /crossOrigin/, '预取 new Image() 严禁设置 crossOrigin');
  assert.doesNotMatch(prefetchBlock[0], /findItem/, '预取严禁调用 findItem');
});

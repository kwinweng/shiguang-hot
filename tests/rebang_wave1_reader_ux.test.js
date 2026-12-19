'use strict';
// 拾光资讯 item:840 波次 1（纯前端阅读器排版、CDN 防重图、全站灯箱、纯原文切换、工具栏去重与全局交互收口）红队回归单测。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');
const H = require('../web-v11/health.js');
const Brief = require('../web-v11/features/brief.js');
const Search = require('../web-v11/features/search.js');
const Favorites = require('../web-v11/features/favorites.js');

const WEB = path.join(__dirname, '../web-v11');
const html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');

test('红队 1：CDN 归一化 canonicalImageKey 消除 BBC/CNA/Substack/WP 重图，严守跨站/跨路径同名 image.png 不误杀', () => {
  // 1. BBC ichef：240px 糊封面 vs 976px/1024px .jpg.webp 高清正文图
  const bbcThumb = 'https://ichef.bbci.co.uk/news/240/cpsprodpb/7a9f/live/abc12345.jpg';
  const bbcHd = 'https://ichef.bbci.co.uk/ace/standard/1024/cpsprodpb/7a9f/live/abc12345.jpg.webp?itok=xyz';
  assert.equal(L.canonicalImageKey(bbcThumb), L.canonicalImageKey(bbcHd));

  const bbcNews = {
    id: 'bbc-world:dedup-1', kind: 'news', channel: 'current', source_id: 'bbc-world', source_name: 'BBC 国际',
    chinese_release: true, lang: 'zh', title: 'BBC 去重测试', summary: '摘要',
    image: {url: bbcThumb},
    blocks: [{type: 'p', text: '正文第一段。'}, {type: 'img', src: bbcHd, alt: 'BBC 高清配图'}],
  };
  assert.equal(L.hasImageInBlocks(bbcNews.blocks, bbcThumb), true);
  assert.equal(L.newsDetailMediaPlan(bbcNews, L.display(bbcNews), bbcNews.blocks).kind, 'none');
  assert.equal(L.firstDetailImageUrl(bbcNews), bbcHd);

  // 2. CNA Cloudinary：不同签名/裁切段/水印/query 参数 + dam.mediacorp.sg vs onecms-res.cloudinary.com
  const cnaCover = 'https://dam.mediacorp.sg/image/upload/s--AAA111--/c_crop,h_675,w_1200,x_0,y_0/c_fill,g_auto,h_468,w_830/f_auto,q_auto/v1/mediacorp/cna/image/2026/12/19/hero.jpg?itok=foo';
  const cnaBody = 'https://onecms-res.cloudinary.com/image/upload/s--BBB222--/c_fill,g_auto,h_676,w_1200/fl_relative,l_mediacorp:cna:wm/f_auto,q_auto/v1734567/mediacorp/cna/image/2026/12/19/hero.jpg?itok=bar';
  assert.equal(L.canonicalImageKey(cnaCover), L.canonicalImageKey(cnaBody));
  assert.equal(L.hasImageInBlocks([{type: 'img', src: cnaBody}], cnaCover), true);

  // 3. Substack / Latent Space 代理 URL vs 原始 S3 URL
  const subProxy = 'https://substackcdn.com/image/fetch/w_1456,c_limit,f_webp,q_auto:good/https%3A%2F%2Fsubstack-post-media.s3.amazonaws.com%2Fpublic%2Fimages%2F550e8400-e29b-41d4-a716-446655440000_1200x630.png';
  const subRaw = 'https://substack-post-media.s3.amazonaws.com/public/images/550e8400-e29b-41d4-a716-446655440000_1200x630.png';
  assert.equal(L.canonicalImageKey(subProxy), L.canonicalImageKey(subRaw));
  assert.deepEqual(L.filterBlogDetailMedia([{type: 'image', url: subProxy}], [{type: 'img', src: subRaw}]), []);

  // 4. WordPress 尺寸后缀 + Jetpack Photon
  const wpThumb = 'https://i0.wp.com/blog.example.test/wp-content/uploads/2026/12/diagram-830x468.jpg?resize=830%2C468';
  const wpFull = 'https://blog.example.test/wp-content/uploads/2026/12/diagram-1024x576.jpg';
  assert.equal(L.canonicalImageKey(wpThumb), L.canonicalImageKey(wpFull));

  // 5. 安全边界：裸通用文件名 image.png / cover.jpg 跨站或跨不同路径绝不误判为同图
  assert.notEqual(
    L.canonicalImageKey('https://site-a.example/2026/image.png'),
    L.canonicalImageKey('https://site-b.example/2026/image.png'),
  );
  assert.notEqual(
    L.canonicalImageKey('https://site-a.example/post-1/cover.jpg'),
    L.canonicalImageKey('https://site-a.example/post-2/cover.jpg'),
  );
  assert.equal(
    L.hasImageInBlocks([{type: 'img', src: 'https://site-a.example/post-1/image.png'}], 'https://site-a.example/post-2/image.png'),
    false,
  );
});

test('红队 2：展示层无损去噪与降噪样式（文首重复/面包屑/署名/过时时间/图注/广告/相关话题）+ 严防误杀正常正文', () => {
  const title = '芯片出口管制迎来新一轮评估';
  const summary = '多国监管机构将于下月召开闭门磋商，评估先进制程设备出口清单。';
  const rawBlocks = [
    {type: 'p', text: '世界'},
    {type: 'h', level: 1, text: title},
    {type: 'p', text: summary},
    {type: 'p', text: '38分钟前更新'},
    {type: 'p', text: '作者：林清远'},
    {type: 'p', text: '华盛顿记者'},
    {type: 'p', text: '世界格局正在加速重塑，半导体供应链成为多方博弈焦点。'},
    {type: 'img', src: 'https://cdn.example.test/chip.jpg', alt: '晶圆厂'},
    {type: 'p', text: '图片来源：路透社（资料照片）'},
    {type: 'p', text: '↓ 下载图片'},
    {type: 'p', text: '广告'},
    {type: 'p', text: '作者在最新研究报告中指出，先进封装产能明年仍将保持紧平衡状态。'},
    {type: 'h', level: 2, text: '相关话题'},
    {type: 'ul', items: ['半导体', '国际贸易', '供应链']},
    {type: 'h', level: 2, text: '更多相关报道'},
  ];

  const cleaned = L.prepareDisplayBlocks(rawBlocks, {title, summary});
  const htmlOut = L.blocksHTML(cleaned, false, false);

  // 噪音被无损隐藏
  assert.doesNotMatch(htmlOut, />世界</);
  assert.doesNotMatch(htmlOut, /38分钟前更新/);
  assert.doesNotMatch(htmlOut, /下载图片/);
  assert.doesNotMatch(htmlOut, />广告</);
  assert.doesNotMatch(htmlOut, /更多相关报道/);

  // 署名、图注、相关话题降噪/芯片化
  assert.match(htmlOut, /<p class="b-meta-line">作者：林清远<\/p>/);
  assert.match(htmlOut, /<p class="b-meta-line">华盛顿记者<\/p>/);
  assert.match(htmlOut, /<p class="b-caption">图片来源：路透社（资料照片）<\/p>/);
  assert.match(htmlOut, /<div class="b-topics"[^>]*>.*<span class="b-topic-chip">半导体<\/span>.*<span class="b-topic-chip">供应链<\/span><\/div>/);

  // 防误杀：含「世界」「作者」字样的正常正文段落 100% 完整保留为普通 .b-p
  assert.match(htmlOut, /<p class="b-p">世界格局正在加速重塑，半导体供应链成为多方博弈焦点。<\/p>/);
  assert.match(htmlOut, /<p class="b-p">作者在最新研究报告中指出，先进封装产能明年仍将保持紧平衡状态。<\/p>/);
  // 原始数组未被就地修改
  assert.equal(rawBlocks.length, 15);
  assert.equal(rawBlocks[4]._role, undefined);

  // 唯一正文防删空边界：即使唯一段落与 summary 完全相同，也必须保留
  const soleBlocks = [{type: 'p', text: summary}];
  const soleCleaned = L.prepareDisplayBlocks(soleBlocks, {title, summary});
  assert.equal(soleCleaned.length, 1);
  assert.equal(soleCleaned[0].text, summary);

  // 纯文本 paras 路径同步支持
  const paraHtml = L.renderDisplayParagraphs(
    `World\n${title}\nUpdated 5 minutes ago\nBy Alice Chen\n第一段正常正文内容，绝不会被误伤。\n图片来源：CNA\n相关话题\n· 科技\n· 经济\nMore on this story`,
    {title, summary},
  );
  assert.doesNotMatch(paraHtml, />World</);
  assert.doesNotMatch(paraHtml, /Updated 5 minutes ago/);
  assert.doesNotMatch(paraHtml, /More on this story/);
  assert.match(paraHtml, /<p class="b-meta-line">By Alice Chen<\/p>/);
  assert.match(paraHtml, /<p>第一段正常正文内容，绝不会被误伤。<\/p>/);
  assert.match(paraHtml, /<p class="b-caption">图片来源：CNA<\/p>/);
  assert.match(paraHtml, /<span class="b-topic-chip">科技<\/span>/);
});

test('红队 3：公众号有正文不误显 NO_BODY（含 blocks 仅重复标题但 body 有 1205 字），真正空正文仍诚实提示', () => {
  const longBody = '这是 MacTalk 公众号的真实深度长文正文内容。'.repeat(60); // > 1200 字
  const wechatTitleOnlyBlock = {
    id: 'wechat-mactalk:1', kind: 'post', source_id: 'wechat-mactalk', source_name: 'MacTalk',
    title: '聊聊工程效率与工具演进',
    summary: longBody.slice(0, 120),
    body: longBody,
    blocks: [{type: 'h', level: 1, text: '聊聊工程效率与工具演进'}],
    url: 'https://mp.weixin.qq.com/s/demo',
    published_at: '2026-12-19T08:00:00+08:00',
    lang: 'zh',
    blogger: {platform: 'wechat', handle: 'mactalk', display_name: 'MacTalk'},
  };
  const rendered = L.postDetailHTML(wechatTitleOnlyBlock);
  assert.doesNotMatch(rendered, /这条没有正文/);
  assert.ok(rendered.includes('真实深度长文正文内容'));

  const wechatWithBlocks = {
    ...wechatTitleOnlyBlock,
    id: 'wechat-mactalk:2',
    blocks: [{type: 'p', text: longBody}],
  };
  const renderedBlocks = L.postDetailHTML(wechatWithBlocks);
  assert.doesNotMatch(renderedBlocks, /这条没有正文/);
  assert.match(renderedBlocks, /class="art-body-zh" data-art-zh/);

  // 真正空正文公众号仍如实说明
  const wechatEmpty = {
    ...wechatTitleOnlyBlock,
    id: 'wechat-mactalk:empty',
    summary: '',
    body: '',
    blocks: [],
  };
  assert.ok(L.postDetailHTML(wechatEmpty).includes(L.NO_BODY));
});

test('红队 4：锁定左栏博主平台固定顺序、内存滚动记忆、推特零互动降噪与 X 称谓统一为推特', () => {
  assert.deepEqual(L.BLOGGER_PLATFORM_ORDER, ['x', 'telegram', 'weibo', 'jike', 'wechat', 'youtube', 'blog']);
  const shuffled = [
    {id: 'blog', name: '博客'},
    {id: 'wechat', name: '公众号'},
    {id: 'youtube', name: '油管'},
    {id: 'telegram', name: '电报'},
    {id: 'jike', name: '即刻'},
    {id: 'x', name: '推特'},
    {id: 'weibo', name: '微博'},
  ];
  assert.deepEqual(L.orderBloggerPlatforms(shuffled).map(p => p.id), L.BLOGGER_PLATFORM_ORDER);

  // 内存滚动记忆：按视图+频道键保存与恢复
  const mem = L.createScrollMemory();
  mem.save('ch:digital', 420.6);
  mem.save('bl:x:', 180);
  assert.equal(mem.get('ch:digital'), 421);
  assert.equal(mem.get('bl:x:'), 180);
  assert.equal(mem.get('ch:missing'), null);
  mem.clear();
  assert.equal(mem.size, 0);

  // 推特 0 回复 0 转发 0 点赞 零互动降噪隐藏；有任一非零互动照常展示
  const zeroX = {
    id: 'x-demo:zero', kind: 'post', source_id: 'x-demo', source_name: 'Demo',
    title: '', summary: '一条零互动推文。', body: '一条零互动推文。', lang: 'zh',
    published_at: '2026-12-19T08:00:00Z',
    blogger: {platform: 'x', handle: 'demo', display_name: 'Demo', metrics: {reply: 0, repost: 0, like: 0}},
  };
  assert.doesNotMatch(L.postRowHTML(zeroX, 'X'), /class="metrics"/);
  assert.doesNotMatch(L.postDetailHTML(zeroX), /class="metrics"/);

  const nonZeroX = {...zeroX, id: 'x-demo:nz', blogger: {...zeroX.blogger, metrics: {reply: 0, repost: 0, like: 5}}};
  assert.match(L.postRowHTML(nonZeroX, 'X'), /class="metrics"/);

  // 每日简报将平台称谓 X 对齐为「推特」
  const briefDoc = {
    schema: 'rebang.brief/1', date: '2026-12-19', overview: '简报总览。',
    groups: [{
      id: 'g1', name: 'AI', items: [{
        item_id: 'x-ak:1', author: 'Andrej Karpathy', platform: 'X', platform_id: 'x',
        title_zh: '模型推理优化', summary_zh: '中文要点。', url: 'https://x.com/karpathy/status/1',
      }],
    }],
    channels: [],
  };
  const bHtml = Brief.briefHTML({today: '2026-12-19', dates: [{date: '2026-12-19', has_data: true}]}, briefDoc, '2026-12-19');
  assert.match(bHtml, /<span class="bl-platform">推特<\/span>/);
  assert.doesNotMatch(bHtml, /<span class="bl-platform">X<\/span>/);
  assert.equal(L.bloggerPlatformLabel('', 'X'), '推特');
});

test('红队 5：搜索栏「全部来源」同名跨平台作者自动附带平台后缀，唯一作者不加冗余后缀', () => {
  const entries = [
    {id: 'x-karpathy:1', kind: 'post', source_id: 'x-karpathy', source_name: 'Andrej Karpathy', title: '推文'},
    {id: 'yt-karpathy:1', kind: 'post', source_id: 'yt-karpathy', source_name: 'Andrej Karpathy', title: '视频'},
    {id: 'bbc-world:1', kind: 'news', channel: 'current', source_id: 'bbc-world', source_name: 'BBC 国际', chinese_release: true, lang: 'zh', title: '新闻', summary: '中文摘要'},
  ];
  const sources = Search.collectSources(entries, '');
  const labels = new Map(sources.map(s => [s.id, s.label]));
  assert.equal(labels.get('x-karpathy'), 'Andrej Karpathy（推特）');
  assert.equal(labels.get('yt-karpathy'), 'Andrej Karpathy（油管）');
  assert.equal(labels.get('bbc-world'), 'BBC 国际');
});

test('红队 6：结构与样式契约（灯箱/图注、纯原文切换、顶栏目录 0 压字、桌面简报/热搜宽屏、宽横图不裁切、6 秒撤销、收藏准确文案）', () => {
  // 全站灯箱 class 与图注槽
  assert.match(html, /class="zoom-view img-lightbox" id="zoomView"/);
  assert.match(html, /id="zoomCaption"/);
  assert.match(css, /\.zoom-stage img\{max-width:92vw;max-height:88vh;object-fit:contain/);

  // 顶栏目录按钮与隐藏右下角压字浮球
  assert.match(html, /id="btnArtToc"[^>]*aria-controls="tocPanel"/);
  assert.match(css, /\.article-view \.toc-fab\{display:none\}/);

  // 纯原文切换模式隐藏中文正文
  assert.match(css, /\.article-body\.is-orig-mode \.art-body-zh\{display:none\}/);
  assert.match(appJs, /body\.classList\.add\('is-orig-mode'\)/);
  assert.match(appJs, /body\.classList\.remove\('is-orig-mode'\)/);

  // 操作栏去重：桌面隐藏底栏重复按钮、手机隐藏冗余关闭 X、无评论隐藏 #dCmt
  assert.match(css, /#dFont,#dFav,#dShare\{display:none\}/);
  assert.match(css, /\.art-close-btn,\.art-toc-lbl\{display:none\}/);
  assert.match(appJs, /if \(cmtBtn\) cmtBtn\.hidden = !hasComments\(it\)/);

  // 桌面简报/热搜铺满主读区，隐藏无意义 最新/未读 0
  assert.match(css, /\.app\[data-tab="brief"\] \.list-tabs,\.app\[data-tab="hot"\] \.list-tabs,\.app\[data-tab="favorites"\] \.list-tabs\{display:none\}/);
  assert.match(css, /\.app\[data-tab="brief"\]:not\(\.is-article-open\) \.pane-list/);

  // 电报超宽横条图不再强行 4:3 裁切
  assert.match(css, /\.tg-detail \.cover\{aspect-ratio:auto;[^}]*object-fit:contain/);

  // 6 秒撤销与快照恢复
  assert.match(appJs, /duration:\s*6000/);
  assert.match(appJs, /prevReadIds\.concat\(readIds\)/);

  // 收藏空态文案不误导卡片右下角星星
  assert.doesNotMatch(Favorites.EMPTY_TEXT, /卡片右下角收藏按钮/);
  assert.doesNotMatch(Favorites.DEVICE_NOTE, /卡片右下角收藏按钮/);
  assert.doesNotMatch(H.subscriptionsHTML([{id: 'a', name: 'A', status: 'ok'}], Date.now()), /X 请检查/);
});

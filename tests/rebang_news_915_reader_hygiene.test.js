'use strict';
// 拾光资讯 item:915 阅读器展示层去重与防误杀回归单测（零网络、零外部依赖）。
const test = require('node:test');
const assert = require('node:assert/strict');
const L = require('../web-v11/lib.js');

test('item:915 类 1A：prepareDisplayBlocks 折叠相邻同图与明暗主题双图，保留不同图表与非相邻同图', () => {
  const dots = 'https://developers.openai.com/images/blog/webmcp-with-dots/dots.webp';
  const raw = [
    {type: 'p', text: '智能体与网站协作的第一段正常正文内容。'},
    {type: 'img', src: dots, alt: ''},
    {type: 'img', src: dots, alt: '一个戴着贝雷帽的蓝色 dot 与黄色 dot'},
    {type: 'p', text: '中间正常过渡段落。'},
    {type: 'img', src: 'https://storage.googleapis.com/gdm/AAA/af-kinome__figure-03__light.svg', alt: 'Figure 3'},
    {type: 'img', src: 'https://storage.googleapis.com/gdm/BBB/af-kinome__figure-03__dark.svg', alt: ''},
    {type: 'p', text: '连续两张不同图表必须全部保留：'},
    {type: 'img', src: 'https://cdn.example.test/charts/hero-chart-1.png', alt: '图 1'},
    {type: 'img', src: 'https://cdn.example.test/charts/hero-chart-2.png', alt: '图 2'},
    {type: 'p', text: '文末再次提及同一示意图时非相邻应保留：'},
    {type: 'img', src: dots, alt: '回顾示意图'},
  ];

  const cleaned = L.prepareDisplayBlocks(raw, {title: '网站智能体如何与 dot 协作', summary: '摘要'});
  const imgs = cleaned.filter(b => b.type === 'img');
  assert.deepEqual(
    imgs.map(b => b.src),
    [
      dots,
      'https://storage.googleapis.com/gdm/AAA/af-kinome__figure-03__light.svg',
      'https://cdn.example.test/charts/hero-chart-1.png',
      'https://cdn.example.test/charts/hero-chart-2.png',
      dots,
    ],
  );
  // 第一张缺 alt 时继承第二张描述性 alt
  assert.equal(imgs[0].alt, '一个戴着贝雷帽的蓝色 dot 与黄色 dot');
  assert.equal(L.areConsecutiveDuplicateImages(dots, dots + '?w=1200'), true);
  assert.equal(
    L.areConsecutiveDuplicateImages(
      'https://deepmind.google/static/video_poster_fallback_light.57b61d57842a.jpg',
      'https://deepmind.google/static/video_poster_fallback_dark.4d55bc99efa6.jpg',
    ),
    true,
  );
  assert.equal(
    L.areConsecutiveDuplicateImages(
      'https://cdn.example.test/charts/hero-chart-1.png',
      'https://cdn.example.test/charts/hero-chart-2.png',
    ),
    false,
  );
});

test('item:915 类 1B：BBC 240px 缩略图遇正文高清 BBC 头图及 CNA 同稿路透重发图去重；不同配图与普通文章封面 100% 保留', () => {
  // 1. BBC 中文：240px RSS 缩略图与正文 800px 头图 UUID 不同，且 blocks[0] 是重复标题
  const bbcTitle = '美國國會通過「史上最強」AI晶片出口管制法案 對中國意味著甚麼？';
  const bbcThumb = 'https://ichef.bbci.co.uk/ace/ws/240/cpsprodpb/a59a/live/8aa1c3a0-fdd3-11f1-ba26-2d78d80197b2.jpg';
  const bbcHero = 'https://ichef.bbci.co.uk/ace/ws/800/cpsprodpb/f177/live/ec1affd0-fd41-11f1-b462-6bbda1ac84cb.jpg.webp';
  const bbcZh = {
    id: 'bbc-zh:1', kind: 'news', channel: 'current', source_id: 'bbc-zh', source_name: 'BBC 中文',
    chinese_release: true, lang: 'zh', translated: false,
    title: bbcTitle, summary: '摘要内容。',
    image: {url: bbcThumb},
    blocks: [
      {type: 'h', level: 1, text: bbcTitle},
      {type: 'img', src: bbcHero, alt: '黃仁勳'},
      {type: 'p', text: '圖像來源，Getty Images'},
      {type: 'p', text: '中美科技競爭持續升溫，美國國會表決通過新一輪晶片出口管制法案。'},
    ],
  };
  assert.equal(L.hasRedundantBbcLeadingCover(bbcThumb, bbcZh.blocks, bbcTitle), true);
  assert.equal(L.newsDetailMediaPlan(bbcZh, L.display(bbcZh), bbcZh.blocks).kind, 'none');
  assert.equal(L.firstDetailImageUrl(bbcZh), bbcHero);

  // 2. BBC World：blocks[0] 直接是 976px 头图，覆盖 240px 不同 UUID 缩略图
  const bbcWorld = {
    id: 'bbc-world:4', kind: 'news', channel: 'current', source_id: 'bbc-world', source_name: 'BBC World',
    chinese_release: true, lang: 'zh', translated: true,
    title: '白宫附近历史建筑出售协议', summary: '摘要。',
    image: {url: 'https://ichef.bbci.co.uk/ace/standard/240/cpsprodpb/bb18/live/1f293ae0.jpg'},
    blocks: [
      {type: 'img', src: 'https://ichef.bbci.co.uk/ace/standard/976/cpsprodpb/31c1/live/54116960.jpg'},
      {type: 'p', text: '正文第一段内容。'},
    ],
  };
  assert.equal(L.newsDetailMediaPlan(bbcWorld, L.display(bbcWorld), bbcWorld.blocks).kind, 'none');
  assert.equal(L.firstDetailImageUrl(bbcWorld), 'https://ichef.bbci.co.uk/ace/standard/976/cpsprodpb/31c1/live/54116960.jpg');

  // 3. CNA 路透社同稿重发图（不同时间戳前缀但同 LYNX wire ID）经 canonicalImageKey 归一化去重
  const cnaRev2 = 'https://dam.mediacorp.sg/image/upload/s--AAA--/f_auto/c_fill,h_468,w_830/v1/one-cms/core/2026-12-22T203145Z_2_LYNXMPEMBL0OY_RTROPTP_3_SPACEX-STARSHIP.JPG?itok=a';
  const cnaRev1 = 'https://dam.mediacorp.sg/image/upload/s--BBB--/c_fill,h_598,w_747/f_auto/v1/one-cms/core/2026-12-22T100521Z_1_LYNXMPEMBL0OY_RTROPTP_3_SPACEX-STARSHIP.JPG?itok=b';
  assert.equal(L.canonicalImageKey(cnaRev2), L.canonicalImageKey(cnaRev1));
  const cnaItem = {
    id: 'cna-world:40', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA',
    chinese_release: true, lang: 'zh', translated: true,
    title: '星舰试飞', summary: '摘要。',
    image: {url: cnaRev2},
    blocks: [{type: 'img', src: cnaRev1}, {type: 'p', text: '正文。'}],
  };
  assert.equal(L.newsDetailMediaPlan(cnaItem, L.display(cnaItem), cnaItem.blocks).kind, 'none');

  // 4. 防误杀对照：普通文章封面与正文不同首图（含 blocks[0] 为其他图）均 100% 保留封面
  const otherCover = 'https://img.test/rss.png';
  const otherItem = {
    id: 'generic:1', kind: 'news', channel: 'current', source_id: 'generic', source_name: 'Generic',
    chinese_release: true, lang: 'zh', translated: false,
    title: '普通新闻', summary: '摘要。',
    image: {url: otherCover, width: 800, height: 400},
    blocks: [{type: 'img', src: 'https://img.test/other.png'}, {type: 'p', text: '文字'}],
  };
  assert.equal(L.hasRedundantBbcLeadingCover(otherCover, otherItem.blocks, otherItem.title), false);
  const otherPlan = L.newsDetailMediaPlan(otherItem, L.display(otherItem), otherItem.blocks);
  assert.equal(otherPlan.kind, 'cover');
  assert.equal(otherPlan.cover.url, otherCover);
  assert.equal(L.firstDetailImageUrl(otherItem), otherCover);
});

test('item:915 类 2：prepareDisplayBlocks 隐藏文首数码面包屑与重复标题摘要，不误杀正文中的「移动端/音频」', () => {
  const title = 'TCL 类纸护眼屏手机 60 XE NXTPAPER 5G 优惠 28%';
  const summary = '这款主打类纸护眼屏的入门手机目前正在限时特惠中。';
  const raw = [
    {type: 'p', text: '移动端'},
    {type: 'h', level: 1, text: title},
    {type: 'p', text: summary},
    {type: 'p', text: '移动端用户越来越关注长时间阅读的护眼表现，音频体验也在同步升级。'},
    {type: 'p', text: '该机型配备 6.78 英寸防眩光屏幕并支持多种阅读模式切换。'},
  ];
  const cleaned = L.prepareDisplayBlocks(raw, {title, summary});
  const texts = cleaned.map(b => b.text);
  assert.deepEqual(texts, [
    '移动端用户越来越关注长时间阅读的护眼表现，音频体验也在同步升级。',
    '该机型配备 6.78 英寸防眩光屏幕并支持多种阅读模式切换。',
  ]);
});

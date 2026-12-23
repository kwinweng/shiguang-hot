// 拾光资讯信息流改版 1A（单列 / 9 图 / 跨年与详情年份 / 三项互动 / 轻量动效）纯函数与样式契约回归测试。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const CSS_PATH = path.join(__dirname, '../web-v11/app.css');
const JS_PATH = path.join(__dirname, '../web-v11/app.js');
const css = fs.readFileSync(CSS_PATH, 'utf8');
const appJs = fs.readFileSync(JS_PATH, 'utf8');

const postBase = {
  id: 'x:1a-1',
  kind: 'post',
  channel: null,
  source_id: 'x-demo',
  source_name: 'X',
  title: '',
  summary: '合成测试正文',
  body: '合成测试正文',
  url: 'https://x.com/demo/status/1',
  published_at: '2026-11-15T11:00:00Z',
  lang: 'zh',
  translated: false,
  blogger: {platform: 'x', handle: 'demo', display_name: '演示博主', media: [], quote: null},
};

test('1A 时间年份：详情页始终带完整年份；列表跨年按北京时间自动补齐年份，当年保持简洁', () => {
  const now2026 = Date.parse('2026-01-05T12:00:00+08:00');
  // 跨年时间戳（北京时间 2025-12-31 23:59 vs 2026-01-01 00:01）
  assert.equal(L.fmtFull('2025-12-31T23:59:00+08:00'), '2025年12月31日 23:59');
  assert.equal(L.fmtFull('2026-01-01T00:01:00+08:00'), '2026年1月1日 00:01');
  assert.equal(L.fmtWhen('2025-12-31T23:59:00+08:00', now2026), '2025年12月31日 23:59');
  assert.equal(L.fmtWhen('2026-01-01T00:01:00+08:00', now2026), '1月1日 00:01');

  // UTC 跨日跨年边界：2025-12-31T15:59:00Z = 北京 2025-12-31 23:59；16:00:00Z = 北京 2026-01-01 00:00
  assert.equal(L.fmtWhen('2025-12-31T15:59:00Z', now2026), '2025年12月31日 23:59');
  assert.equal(L.fmtWhen('2025-12-31T16:00:00Z', now2026), '1月1日 00:00');
  assert.equal(L.fmtFull('2025-12-31T15:59:00Z'), '2025年12月31日 23:59');
  assert.equal(L.fmtFull('2025-12-31T16:00:00Z'), '2026年1月1日 00:00');

  // 24 小时内相对时间不受跨年午夜影响
  const justAfterNewYear = Date.parse('2026-01-01T00:05:00+08:00');
  assert.equal(L.fmtWhen('2025-12-31T23:59:00+08:00', justAfterNewYear), '6 分钟前');
  assert.equal(L.fmtWhen('2025-12-30T23:59:00+08:00', justAfterNewYear), '2025年12月30日 23:59');

  // 帖子详情页（含主帖与引用原帖）均带完整年份
  const detail = L.tweetCardHTML({
    ...postBase,
    published_at: '2025-12-31T23:59:00+08:00',
    blogger: {
      ...postBase.blogger,
      quote: {display_name: '原博主', handle: 'orig', text: '原帖', published_at: '2025-12-31T15:59:00Z'},
    },
  }, false);
  assert.match(detail, /2025年12月31日 23:59/);
  const detail2026 = L.tweetCardHTML({...postBase, published_at: '2026-01-01T00:01:00+08:00'}, false);
  assert.match(detail2026, /2026年1月1日 00:01/);

  // 信息流列表跨年条目自动带年份
  const rowCrossYear = L.postRowHTML({...postBase, published_at: '2025-12-31T23:59:00+08:00'}, 'X');
  assert.match(rowCrossYear, /<time datetime="2025-12-31T23:59:00\+08:00">2025年12月31日 23:59<\/time>/);
});

test('1A 多图九宫格：1/2/4/5/9/12 张网格排布、第 9 格 +N 角标、全量灯箱清单与无图不留空壳', () => {
  const imgs = (n) => Array.from({length: n}, (_, i) => ({type: 'image', url: `https://img.test/${i + 1}.png`}));

  // 无图或无效媒体不渲染空壳
  assert.equal(L.mediaGrid([]), '');
  assert.equal(L.mediaGrid([null, {}, {type: 'image'}]), '');

  for (const count of [1, 2, 4, 5, 9]) {
    const html = L.mediaGrid(imgs(count), 'https://x.com/demo/status/1');
    assert.match(html, new RegExp(`class="media-grid n${count}"`), `${count} 张图应使用 .n${count}`);
    assert.equal((html.match(/class="cell/g) || []).length, count, `${count} 张图应渲染 ${count} 格`);
    assert.doesNotMatch(html, /class="more-ph"/, `${count} 张图不应有 +N 角标`);
  }

  // 12 张图：展示前 9 格，第 9 格标 +3，灯箱清单保留全部 12 张
  const html12 = L.mediaGrid(imgs(12), 'https://x.com/demo/status/12');
  assert.match(html12, /class="media-grid n9"/);
  assert.equal((html12.match(/class="cell/g) || []).length, 9);
  assert.match(html12, /data-media-i="8"[\s\S]*<div class="more-ph">\+3<\/div>/);
  const rawList = html12.match(/data-media-list="([^"]+)"/)[1].replace(/&quot;/g, '"');
  const parsed = JSON.parse(rawList);
  assert.equal(parsed.length, 12);
  assert.equal(parsed[0].u, 'https://img.test/1.png');
  assert.equal(parsed[11].u, 'https://img.test/12.png');
});

test('1A 三项互动数：全有 / 部分有 / 全缺 / 0 vs null/undefined 绝不造假 0，不破坏 TG 统计', () => {
  const mk = (metrics) => ({...postBase, blogger: {...postBase.blogger, metrics}});

  // 全有：按 回复 / 转发 / 点赞 顺序展示
  const all = L.postRowHTML(mk({reply: 12, repost: 345, like: 12800}), 'X');
  assert.match(all, /data-metric="reply"[^>]*>.*12<\/span><span class="n" data-metric="repost"[^>]*>.*345<\/span><span class="n" data-metric="like"[^>]*>.*1\.3万<\/span>/);

  // 仅部分有 + 真实 0 vs null / undefined / 非法值
  const partial = L.postRowHTML(mk({reply: 0, repost: null, like: undefined}), 'X');
  assert.match(partial, /data-metric="reply"[^>]*>.*0<\/span>/);
  assert.doesNotMatch(partial, /data-metric="repost"|data-metric="like"/);

  const onlyRepost = L.postRowHTML(mk({repost: 0}), 'X');
  assert.match(onlyRepost, /data-metric="repost"[^>]*>.*0<\/span>/);
  assert.doesNotMatch(onlyRepost, /data-metric="reply"|data-metric="like"/);

  // 全缺失或全非法值：不渲染 .metrics 容器
  for (const bad of [undefined, null, {}, {reply: null, repost: undefined, like: ''}, {reply: -1, repost: 1.5, like: NaN}]) {
    assert.doesNotMatch(L.postRowHTML(mk(bad), 'X'), /class="metrics"/);
    assert.doesNotMatch(L.tweetCardHTML(mk(bad), false), /class="metrics"/);
  }

  // TG 帖子列表卡收口为单行灰字互动栏（不堆叠 3 层尾巴），完整表情与浏览在详情/原地展开中保留
  const tgPost = {
    ...postBase,
    id: 'tnews365:9',
    blogger: {platform: 'telegram', handle: 'tnews365', display_name: '竹新社'},
    tg: {views: 9800, views_label: '9.8K', reactions: [{emoji: '👍', count: 15, label: '15'}], comments_total: 3},
  };
  const tgHtml = L.postRowHTML(tgPost, '电报');
  assert.match(tgHtml, /class="bl-tg-meta"/);
  assert.match(tgHtml, /9\.8K/);
  assert.match(tgHtml, /👍/);
  assert.doesNotMatch(tgHtml, /class="metrics"/);
  assert.match(L.postInlineDetailHTML(tgPost), /class="tg-stats full"/);
});

test('1A 展开全文与轻量动效契约：支持长正文展开全文、不做看原文动效、reduced-motion 全关', () => {
  const longText = '这是一段超过一百四十个字的合成长正文，用来验证信息流呼吸卡片自动折叠并提供展开全文按钮。'.repeat(7);
  const rowLong = L.postRowHTML({...postBase, summary: longText, body: longText}, 'X');
  assert.match(rowLong, /data-body-expand[^>]*aria-expanded="false"[^>]*>展开全文<\/button>/);
  assert.ok(rowLong.includes(longText), '长正文完整保留在卡片内供原地展开');

  // 短正文不出展开全文按钮
  assert.doesNotMatch(L.postRowHTML(postBase, 'X'), /data-body-expand/);

  // CSS 契约：v2 中栏紧凑博主流、1-9 图网格、tabular-nums、灯箱 44px 按钮、reduced-motion 归零 transition/animation、看原文无动效
  assert.match(css, /#blRows \.chunk\{padding:0\}/);
  assert.match(css, /\.media-grid\.n2,\.media-grid\.n4\{grid-template-columns:repeat\(2,minmax\(0,1fr\)\)\}/);
  assert.match(css, /\.media-grid\.n3,\.media-grid\.n5,\.media-grid\.n6,\.media-grid\.n7,\.media-grid\.n8,\.media-grid\.n9\{grid-template-columns:repeat\(3,minmax\(0,1fr\)\)\}/);
  assert.match(css, /\.metrics\{[^}]*font-variant-numeric:tabular-nums/);
  assert.match(css, /\.zoom-close\{[^}]*width:44px;height:44px/);
  assert.match(css, /\.zoom-bar button\{[^}]*width:44px;height:44px/);
  assert.match(css, /@media \(prefers-reduced-motion:reduce\)\{[\s\S]*?transition-duration:0ms!important/);
  assert.doesNotMatch(css, /\.orig(?:-btn)?\{[^}]*(?:transition|animation)/);
  assert.doesNotMatch(css, /\.art-orig\{[^}]*(?:transition|animation)/);
  assert.match(appJs, /data-body-expand/);
  assert.match(appJs, /data-metric="like"/);
});

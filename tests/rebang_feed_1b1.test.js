// 拾光资讯信息流改版 1B-1（微博转发原帖、纯转/带评区分、原帖头像/媒体灯箱、原帖翻译中安全占位）纯函数单元测试。
const test = require('node:test');
const assert = require('node:assert/strict');
const L = require('../web-v11/lib.js');

const baseWeibo = {
  id: 'weibo-1560906700:1b1',
  kind: 'post',
  channel: null,
  source_id: 'weibo-1560906700',
  source_name: '阑夕',
  title: '',
  summary: '',
  body: '',
  url: 'https://weibo.com/1560906700/Outer1',
  published_at: '2026-12-08T01:00:00+08:00',
  lang: 'zh',
  translated: false,
  chinese_release: true,
  blogger: {
    platform: 'weibo',
    handle: '1560906700',
    display_name: '阑夕',
    avatar: 'media/weibo/outer-av.webp',
    media: [],
    quote: null,
  },
};

test('1B-1 纯转发只按 quote.kind === forward 识别（不看 summary），顶部标「转发」且绝不重复渲染原帖正文或重复缩略图', () => {
  const quoteText = '这是被纯转发的原帖全文，建站端会将其同步写入 summary 供 RSS 使用。';
  const item = {
    ...baseWeibo,
    summary: quoteText, // 建站端派生自 quote.text，前端绝不能据此重复渲染！
    body: '',
    image: {url: 'media/weibo/q1.webp'},
    blogger: {
      ...baseWeibo.blogger,
      quote: {
        kind: 'forward',
        handle: '1708877153',
        display_name: '都市报道',
        avatar: 'media/weibo/q-av.webp',
        published_at: '2026-12-07T23:30:00+08:00',
        url: 'https://weibo.com/1708877153/Orig1',
        text: quoteText,
        media: [
          {type: 'image', url: 'media/weibo/q1.webp'},
          {type: 'image', url: 'media/weibo/q2.webp'},
        ],
      },
    },
  };

  assert.equal(L.isBloggerForward(item.blogger), true);
  const row = L.postRowHTML(item, '微博');
  assert.match(row, /<div class="fwd-tag"><a href="[^"]+" data-bl-item>转发<\/a><\/div>/);
  assert.equal(row.split(quoteText).length - 1, 1, '列表卡片内原帖正文只能出现一次，绝不重复');
  assert.doesNotMatch(row, /class="thumb"/, '原帖已有 mediaGrid 时不再重复渲染右侧 thumb');
  assert.match(row, /<img class="q-av" src="media\/weibo\/q-av\.webp"/);
  assert.match(row, /class="media-grid n2"[^>]*data-origin="https:\/\/weibo\.com\/1708877153\/Orig1"/);
  assert.doesNotMatch(row, /@1708877153/, '微博纯数字 uid 不显示 @');
  assert.match(row, /<a class="q-open q-origin" href="https:\/\/weibo\.com\/1708877153\/Orig1" target="_blank" rel="noopener noreferrer" data-quote-link>原帖 ↗<\/a>/, '列表态引用卡右上角直出原帖链接');

  const detail = L.tweetCardHTML(item, false);
  assert.match(detail, /<div class="fwd-tag">转发<\/div>/);
  assert.equal(detail.split(quoteText).length - 1, 1, '详情页原帖正文只能出现一次');
  assert.match(detail, /<a class="q-open q-origin" href="https:\/\/weibo\.com\/1708877153\/Orig1" target="_blank" rel="noopener noreferrer" data-quote-link>原帖 ↗<\/a>/);
});

test('1B-1 带评转发：先显博主评论再显原帖卡；缺失原帖头像降级首字圆标；阻止 javascript: 危险原帖链接', () => {
  const item = {
    ...baseWeibo,
    summary: '这是博主自己的中文评论。',
    body: '这是博主自己的中文评论。',
    blogger: {
      ...baseWeibo.blogger,
      quote: {
        handle: '1708877153',
        display_name: '科技观察',
        published_at: '2026-12-07T20:00:00+08:00',
        url: 'javascript:alert(1)',
        text: '被评论的原帖正文。',
      },
    },
  };

  assert.equal(L.isBloggerForward(item.blogger), false);
  const row = L.postRowHTML(item, '微博');
  assert.doesNotMatch(row, /class="fwd-tag"/);
  assert.ok(row.indexOf('这是博主自己的中文评论。') < row.indexOf('被评论的原帖正文。'));
  assert.match(row, /<span class="q-av q-av-letter" aria-hidden="true">科<\/span>/);

  const detail = L.tweetCardHTML(item, false);
  assert.ok(detail.indexOf('这是博主自己的中文评论。') < detail.indexOf('被评论的原帖正文。'));
  assert.doesNotMatch(detail, /javascript:/i);
  assert.doesNotMatch(detail, /class="q-open"/);
});

test('1B-1 带评转发英文原帖未译完安全态：显示「原帖翻译中」+ 原帖链接，零未译英文外露', () => {
  const item = {
    ...baseWeibo,
    summary: '先看看博主对这条英文动态的中文解读。',
    body: '先看看博主对这条英文动态的中文解读。',
    blogger: {
      ...baseWeibo.blogger,
      quote: {
        handle: '90001',
        display_name: '原帖作者',
        published_at: '2026-12-07T21:00:00+08:00',
        url: 'https://weibo.com/90001/origEn',
        text: '',
        translation_pending: true,
      },
    },
  };

  for (const html of [L.postRowHTML(item, '微博'), L.tweetCardHTML(item, false)]) {
    assert.match(html, /class="quote is-pending"/);
    assert.match(html, /原帖翻译中/);
    assert.match(html, /<a class="q-open-inline q-origin" href="https:\/\/weibo\.com\/90001\/origEn" target="_blank" rel="noopener noreferrer" data-quote-link>原帖 ↗<\/a>/);
  }
});

test('1B-1 存量旧卡与即刻旧卡零回归：无 avatar/media/kind 的 quote 正常渲染且首字圆标兜底', () => {
  const jikeItem = {
    ...baseWeibo,
    id: 'jike-u1:old1',
    source_id: 'jike-u1',
    source_name: '即刻博主',
    summary: '即刻转发点评',
    body: '即刻转发点评',
    blogger: {
      platform: 'jike',
      handle: 'C0052298-F57E-483F-9BBA-0C6BF17AB59E',
      display_name: '即刻博主',
      media: [],
      quote: {handle: 'orig-uuid', display_name: '造App', text: '旧版即刻原帖正文。', url: 'https://m.okjike.com/users/orig-uuid'},
    },
  };
  const row = L.postRowHTML(jikeItem, '即刻');
  assert.match(row, /即刻转发点评/);
  assert.match(row, /旧版即刻原帖正文。/);
  assert.match(row, /<span class="q-av q-av-letter" aria-hidden="true">造<\/span>/);
  assert.doesNotMatch(row, /@orig-uuid/);
});

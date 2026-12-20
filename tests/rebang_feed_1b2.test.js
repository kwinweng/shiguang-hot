// 拾光资讯 1B-2：微博热评高亮条、隐藏微博纯数字 @uid、莫兰迪首字圆标、hot_comment 兜底 data-av-tone、纯表情短评转发防重复纯函数测试。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const appJs = fs.readFileSync(path.join(__dirname, '../web-v11/app.js'), 'utf8');

test('1B-2 xCommentsHTML 隐藏微博纯数字 @uid、缺头像渲染莫兰迪首字圆标、最多 10 条，X 保留 @handle', () => {
  const weiboItem = {
    id: 'weibo-1560906700:5373596746648722',
    kind: 'post',
    channel: null,
    source_id: 'weibo-1560906700',
    source_name: '测试博主',
    title: '',
    summary: '合成微博正文。',
    body: '合成微博正文。',
    url: 'https://weibo.com/1560906700/Demo1',
    published_at: '2026-12-08T01:00:00+08:00',
    lang: 'zh',
    chinese_release: true,
    blogger: {
      platform: 'weibo',
      handle: '1560906700',
      display_name: '测试博主',
      metrics: {reply: 67, repost: 5, like: 120},
      comments: Array.from({length: 12}, (_, i) => ({
        handle: String(9000000001 + i),
        display_name: `评论用户${i + 1}`,
        like: 147 - i * 10,
        text: `第 ${i + 1} 条微博热评内容`,
        published_at: '2026-12-07T21:10:17+08:00',
      })),
    },
  };

  for (const inSheet of [false, true]) {
    const html = L.xCommentsHTML(weiboItem, inSheet);
    assert.doesNotMatch(html, /@90000000\d+/, '微博纯数字 @uid 必须隐藏');
    assert.match(html, /class="av letter" data-av-tone="[1-6]"/, '缺头像必须用莫兰迪首字圆标');
    assert.doesNotMatch(html, /<img /, '微博热评不渲染外链头像图');
    assert.equal((html.match(/class="comment(?:"| )/g) || []).length, 10, '客户端最多渲染 10 条评论');
    assert.match(html, /<span class="hc-tag">热评<\/span>评论用户1/);
    assert.match(html, /147/);
  }

  // 个性域名微博 handle 仍正常显示 @alias；X 平台保留 @handle
  const xItem = {
    ...weiboItem,
    id: 'x-demo:1',
    blogger: {
      platform: 'x',
      handle: 'karpathy',
      display_name: 'Andrej',
      metrics: {reply: 3, like: 10},
      comments: [{handle: 'alice_dev', display_name: 'Alice', like: 8, text: '很棒的解读。', published_at: '2026-12-08T01:00:00Z'}],
    },
  };
  const xHtml = L.xCommentsHTML(xItem, true);
  assert.match(xHtml, /@alice_dev/);
  assert.match(xHtml, /class="av letter" data-av-tone="[1-6]"/);
});

test('1B-2 hotCommentHTML 接通微博带赞热评（无需 is_hot），X 保持诚实降级不编造热评条', () => {
  const weiboPost = {
    id: 'weibo-1560906700:hot1',
    kind: 'post',
    channel: null,
    source_id: 'weibo-1560906700',
    source_name: '测试博主',
    title: '',
    summary: '测试微博正文。',
    body: '测试微博正文。',
    url: 'https://weibo.com/1560906700/Hot1',
    published_at: '2026-12-08T01:00:00+08:00',
    lang: 'zh',
    chinese_release: true,
    blogger: {
      platform: 'weibo',
      handle: '1560906700',
      display_name: '测试博主',
      metrics: {reply: 67, like: 200},
      comments: [
        {handle: '9000000001', display_name: '评论用户1', like: 147, text: '女鬼直播，在线刷纸火箭'},
        {handle: '9000000003', display_name: '评论用户3', like: 115, text: '蔡明太有先见之明了'},
      ],
    },
  };

  const row = L.postRowHTML(weiboPost, '微博');
  // v2.1 组合 A+C：动态列表卡取消 3 层尾巴（不堆叠 .hot-cmt），hotCommentHTML 纯函数与短帖原地展开/评论抽屉照常输出热评
  assert.doesNotMatch(row, /class="hot-cmt"/);
  assert.match(row, /data-metric="reply"[^>]*data-open-comments/);
  const hotBar = L.hotCommentHTML(weiboPost);
  assert.match(hotBar, /class="hot-cmt" data-open-comments/);
  assert.match(hotBar, /<span class="hc-tag">热评<\/span>/);
  assert.match(hotBar, /评论用户1/);
  assert.match(hotBar, /147 赞/);
  assert.match(hotBar, /原帖 67 条评论 ›/);
  assert.match(hotBar, /女鬼直播，在线刷纸火箭/);
  assert.doesNotMatch(hotBar, /@9000000001/);

  // 微博 0 赞评论与 X 平台无 is_hot 评论均不出热评高亮条
  const weiboZero = {
    ...weiboPost,
    blogger: {
      ...weiboPost.blogger,
      comments: [{handle: '9000000002', display_name: '评论用户2', like: 0, text: '零赞最新评'}],
    },
  };
  assert.equal(L.hotCommentHTML(weiboZero), '');

  const xHonest = {
    ...weiboPost,
    id: 'x-demo:honest',
    blogger: {platform: 'x', handle: 'demo', display_name: 'X 博主', metrics: {reply: 12, like: 99}},
  };
  const xRow = L.postRowHTML(xHonest, '推特');
  assert.doesNotMatch(xRow, /class="hot-cmt"/);
  assert.match(xRow, /data-metric="reply"[^>]*data-open-comments/);
});

test('1B-2 app.js hot_comment 兜底头像补齐 data-av-tone 且评论数取 reply/comments 最大值', () => {
  assert.match(appJs, /<span class="av letter" data-av-tone="\$\{L\.avatarTone\(who\)\}" aria-hidden="true">/);
  assert.match(appJs, /Math\.max\(Number\(b\.metrics && b\.metrics\.reply\) \|\| 0, \(b\.comments \|\| \[\]\)\.length\)/);
});

test('1B-1 尾巴修复：纯表情短评转发（body="🐎"）在列表卡不重复输出原帖预览文本（新构建与旧快照双防）', () => {
  const quoteText = '这是一条被纯表情转发的原帖长段正文，在列表卡只能出现于引用框内一次。';

  // 1) 新构建：后端保持 summary="🐎", body="🐎"
  const freshItem = {
    id: 'weibo-1560906700:horse-fresh',
    kind: 'post',
    channel: null,
    source_id: 'weibo-1560906700',
    source_name: '测试博主',
    title: '',
    summary: '🐎',
    body: '🐎',
    url: 'https://weibo.com/1560906700/Horse1',
    published_at: '2026-12-08T01:00:00+08:00',
    lang: 'zh',
    chinese_release: true,
    blogger: {
      platform: 'weibo',
      handle: '1560906700',
      display_name: '测试博主',
      media: [],
      quote: {
        handle: '1708877153',
        display_name: '原帖作者',
        text: quoteText,
        url: 'https://weibo.com/1708877153/Orig1',
      },
    },
  };
  const freshRow = L.postRowHTML(freshItem, '微博');
  assert.match(freshRow, /<p class="b-text"><a[^>]*>🐎<\/a><\/p>/);
  assert.equal(freshRow.split(quoteText).length - 1, 1, '新构建列表卡中原帖文本只能出现一次');

  // 2) 旧快照兼容：summary 曾被写为 quoteText，body="🐎"
  const legacyItem = {...freshItem, id: 'weibo-1560906700:horse-legacy', summary: quoteText, body: '🐎'};
  const legacyRow = L.postRowHTML(legacyItem, '微博');
  assert.match(legacyRow, /<p class="b-text"><a[^>]*>🐎<\/a><\/p>/);
  assert.equal(legacyRow.split(quoteText).length - 1, 1, '旧快照列表卡中也不得重复输出原帖预览文本');
});

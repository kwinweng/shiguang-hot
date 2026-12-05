const {test} = require('node:test');
const assert = require('node:assert/strict');
const L = require('../web-v11/lib.js');

const post = {
  id: 'x:long', kind: 'post', title: '这是一条在卡片里也能展开读完的新闻标题。'.repeat(4),
  summary: '合成摘要', published_at: '2026-12-05T09:08:00Z', blogger: {platform: 'x', handle: 'fixture'},
};

test('普通博主帖使用呼吸卡片，长标题另有展开按钮且原详情链接保留', () => {
  const row = L.postRowHTML(post, 'X');
  assert.match(row, /class="[^"\n]*\bbreathing-card\b/);
  assert.match(row, /<a href="[^"]+" data-bl-item>/);
  assert.match(row, /<button[^>]+data-title-expand[^>]+aria-expanded="false"[^>]*>展开标题<\/button>/);
  assert.doesNotMatch(L.postRowHTML({...post, title: '短标题'}, 'X'), /data-title-expand/);
  assert.match(L.tweetCardHTML(post), /class="tweet breathing-detail"/);
});

test('列表平台名本地化，不改平台标识', () => {
  assert.match(L.postRowHTML(post, 'X'), /class="bl-platform">推特<\/span>/);
  assert.match(L.postRowHTML(post, 'X'), /data-plat-of="x" data-person="fixture"/);
  assert.match(L.postRowHTML({...post, blogger: {platform: 'youtube'}}, 'YouTube'), /class="bl-platform">油管<\/span>/);
});

test('缺原帖时间时不渲染列表日期或详情里的假时间', () => {
  for (const value of [null, undefined, '', false, 'invalid']) {
    const item = {...post, published_at: value};
    assert.doesNotMatch(L.postRowHTML(item, 'X'), /<time\b/);
    assert.match(L.tweetCardHTML(item), /class="meta">@fixture<\/div>/);
  }
  assert.match(L.postRowHTML(post, 'X'), /<time datetime="2026-12-05T09:08:00Z">[^<]+<\/time>/);
});

test('有引用、显式转发或视频的卡片保留旧卡片内容与布局入口', () => {
  for (const extra of [
    {quote: {text: '旧微博引用格式'}},
    {quote: {kind: 'repost', text: '纯转发'}},
    {quote: {kind: 'quote', text: '带话转发'}},
    {media: [{type: 'video', preview_url: 'cover.png'}]},
    {media: [{type: 'video', url: 'fixture.mp4'}]},
    {media: [{type: 'gif', url: 'fixture.gif'}]},
    {media: [{type: 'youtube', url: 'fixture'}]},
  ]) {
    const item = {...post, blogger: {...post.blogger, ...extra}};
    assert.doesNotMatch(L.postRowHTML(item, 'X'), /breathing-card|data-title-expand/);
    assert.doesNotMatch(L.tweetCardHTML(item), /breathing-detail/);
  }
});

// 博主模块外观统一：一个引用组件、一套详情骨架、安全链接、停更小字、简报卡复用头像徽标。全部合成数据。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const L = require('../web-v11/lib.js');
const Brief = require('../web-v11/features/brief.js');

const post = (platform, extra = {}, blogger = {}) => ({
  id: `${platform}-syn:1`, kind: 'post', source_id: `${platform}-syn`, source_name: '合成来源', url: 'https://example.com/1',
  published_at: '2026-12-09T08:00:00+08:00', title: '', summary: '合成正文。', body: '合成正文。', lang: 'zh',
  translated: false, chinese_release: true, ...extra,
  blogger: {platform, handle: 'syn', display_name: '合成博主', avatar: null, ...blogger},
});
const hrefs = html => [...html.matchAll(/href="([^"]*)"/g)].map(m => m[1]);
const count = (s, x) => s.split(x).length - 1;

test('引用组件同时读 blogger.quote 和 item.quote，按 kind 标「引用 / 转发 / 回复」', () => {
  for (const [kind, label] of [[undefined, '引用'], ['quote', '引用'], ['repost', '引用'], ['forward', '转发'], ['reply', '回复']]) {
    const q = {kind, text: '原帖摘要', url: 'https://example.com/o'};
    for (const it of [post('weibo', {}, {quote: {...q, handle: 'orig', display_name: '原作者'}}), post('telegram', {quote: {...q, source_name: '原频道'}})]) {
      for (const html of [L.postRowHTML(it, '平台'), L.postDetailHTML(it)]) {
        assert.equal(count(html, 'class="quote'), 1);
        assert.match(html, new RegExp(`<span class="q-kind">${label}</span>`));
        assert.match(html, /原帖摘要/);
      }
    }
  }
});

test('回复样式是「回复 @某人」+ 原帖摘要；只有账号没有摘要时不编文案', () => {
  const html = L.postDetailHTML(post('x', {}, {quote: {kind: 'reply', handle: 'orig', display_name: '原作者', text: '原帖摘要'}}));
  assert.match(html, /回复<\/span><div class="nm">@orig<\/div><\/div><div class="t-body">原帖摘要/);
  const bare = L.postDetailHTML(post('x', {}, {reply_to: {handle: 'orig', id: '9'}}));
  assert.match(bare, /回复<\/span><div class="nm">@orig/);
  assert.doesNotMatch(bare, /原帖没有文字|打开原帖/);
});

test('收件包 v2 的 blogger.reply_to 带已译摘要：先「回复 @某人」+ 摘要，再引用框；列表卡也出摘要', () => {
  const it = post('x', {}, {
    reply_to: {handle: 'other', text: '已译摘要', text_zh: '已译摘要', url: 'https://x.com/other/status/8'},
    quote: {handle: 'orig', display_name: '原作者', text: '被引用的原帖', url: 'https://x.com/orig/status/9'},
  });
  const detail = L.postDetailHTML(it);
  assert.match(detail, /回复<\/span><div class="nm">@other<\/div><a class="q-open q-origin"[^>]*href="https:\/\/x\.com\/other\/status\/8"[^>]*>原帖 ↗<\/a><\/div><span class="tag mt-badge" title="机器翻译">译<\/span><div class="t-body">已译摘要/);
  assert.ok(detail.indexOf('data-ref="reply"') < detail.indexOf('data-ref="quote"'));
  assert.deepEqual(hrefs(detail).filter(h => h.includes('/status/')), ['https://x.com/other/status/8', 'https://x.com/orig/status/9']);
  assert.match(L.postRowHTML(it, '平台'), /data-ref="reply"[^]*已译摘要/);
});

test('即刻引用只有主页地址时写「看 TA 的主页 ↗」，有原帖地址才写「原帖 ↗」', () => {
  const html = url => L.postDetailHTML(post('jike', {}, {quote: {handle: 'u', display_name: '日央', text: '原帖', url}}));
  assert.match(html('https://m.okjike.com/users/bd1b8fa8'), /看 TA 的主页 ↗/);
  assert.doesNotMatch(html('https://m.okjike.com/users/bd1b8fa8'), /原帖 ↗/);
  assert.match(html('https://m.okjike.com/originalPosts/6b17'), /原帖 ↗/);
});

test('引用套引用只显示一层；恶意原帖地址不出链接', () => {
  for (const url of ['javascript:alert(1)', ' JaVaScRiPt:alert(1)', 'data:text/html,x', '//evil.test', 'https://', null, {}]) {
    const html = L.postDetailHTML(post('weibo', {}, {quote: {handle: '2', display_name: '外层', text: '外层原帖', url, quote: {handle: '3', text: '内层原帖'}}}));
    assert.deepEqual(hrefs(html), [], String(url));
    assert.doesNotMatch(html, /内层原帖/);
    assert.deepEqual(hrefs(L.postDetailHTML(post('telegram', {quote: {text: 'x', url}}))), []);
  }
});

test('正文链接化：只认 http/https，标点和汉字不进地址，其余原样转义', () => {
  const link = s => hrefs(L.linkify(s));
  assert.deepEqual(link('看 https://a.test/x?b=1&c=2 。'), ['https://a.test/x?b=1&amp;c=2']);
  assert.deepEqual(link('(https://a.test/w_(x)), http://t.cn/abc后面'), ['https://a.test/w_(x)', 'http://t.cn/abc']);
  assert.deepEqual(link('HTTPS://A.test/end.'), ['HTTPS://A.test/end']);
  assert.deepEqual(link('https://a.test/‮gpj.exe'), ['https://a.test/']);
  for (const bad of ['javascript:alert(1)', 'data:text/html;base64,xx', 'ftp://a.test', 'https://', 'https://...', 'vbscript:x']) assert.deepEqual(link(bad), [], bad);
  const evil = L.linkify('https://a.test/"onmouseover="alert(1) <img src=x onerror=alert(1)>');
  assert.doesNotMatch(evil, /<img|"onmouseover/);
  assert.equal(L.linkify('无链接 <b>&'), '无链接 &lt;b&gt;&amp;');
  assert.equal(L.linkify(null), '');
  const blocks = [{type: 'p', text: 'https://a.test'}, {type: 'ul', items: ['http://b.test']}, {type: 'pre', text: 'https://c.test'}];
  assert.deepEqual(hrefs(L.postDetailHTML(post('wechat', {title: '标题', blocks}))), ['https://a.test', 'http://b.test']);
  assert.deepEqual(hrefs(L.blocksHTML(blocks)), [], '新闻正文块不变');
});

test('标题和正文去重：短帖不出合成标题，文章去掉重复的第一句，半句不切', () => {
  const same = {title: '同一句话', summary: '同一句话', body: '同一句话', translated: true};
  for (const p of ['x', 'weibo', 'jike']) {
    for (const html of [L.postDetailHTML(post(p, same)), L.postRowHTML(post(p, same), p)]) {
      assert.equal(count(html, '同一句话'), 1, p);
      assert.doesNotMatch(html, /b-title/);
    }
  }
  assert.equal(count(L.postDetailHTML(post('telegram', same)), '同一句话'), 1);
  assert.deepEqual(L.splitTitleText('标题', '【标题】\n正文', 'telegram'), {title: '标题', text: '正文'});
  assert.deepEqual(L.splitTitleText('标题', '标题。正文', 'blog'), {title: '标题', text: '正文'});
  assert.deepEqual(L.splitTitleText('苹果', '苹果发布新机', 'blog'), {title: '苹果', text: '苹果发布新机'});
  assert.deepEqual(L.splitTitleText('很长的一…', '很长的一句话', 'telegram'), {title: '', text: '很长的一句话'});
  assert.deepEqual(L.splitTitleText('…', '正文', 'x'), {title: '…', text: '正文'});
  assert.equal(count(L.postDetailHTML(post('wechat', {title: '文章名', blocks: [{type: 'h', text: '文章名'}, {type: 'p', text: '正文'}]})), '文章名'), 1);
});

test('全平台详情同一套骨架：电报先媒体再正文，其余无 blocks 短帖保持头部 → 正文 → 媒体 → 引用 → 互动 → 评论', () => {
  const media = [{type: 'image', url: 'https://img.test/a.png'}];
  const quote = {handle: 'o', display_name: '原作者', source_name: '原作者', text: '原帖摘要'};
  for (const p of ['x', 'weibo', 'jike', 'wechat', 'blog', 'youtube', 'telegram']) {
    const tg = p === 'telegram';
    const it = post(p, tg ? {quote, image: media[0], tg: {views: 5}} : {}, tg ? {} : {media, quote, metrics: {like: 1}, comments: [{handle: 'c', text: '评论'}]});
    const html = L.postDetailHTML(it, {comments: '<section class="tg-comments"></section>'});
    assert.match(html, /^<article class="tweet breathing-detail/);
    const seq = tg
      ? ['class="hd"', 'https://img.test/a.png', '合成正文', 'class="quote"', 'class="tg-stats', 'class="tg-comments"']
      : ['class="hd"', '合成正文', 'https://img.test/a.png', 'class="quote"', 'class="metrics"', 'class="comments"'];
    const order = seq.map(x => html.indexOf(x));
    assert.ok(order.every((v, i) => v >= 0 && (!i || v > order[i - 1])), `${p}: ${order}`);
    assert.match(html, /<span class="av letter"[^>]*>合<\/span>/, '没头像用首字');
  }
});

test('博客不显示 @slug；无名即刻不露 UUID；空正文如实说明', () => {
  assert.doesNotMatch(L.postDetailHTML(post('blog', {}, {handle: 'hyperallergic'})), /@hyperallergic/);
  const html = L.postDetailHTML(post('jike', {summary: '', body: ''}, {handle: '0000-uuid', display_name: ''}));
  assert.doesNotMatch(html, /uuid/);
  assert.match(html, /合成来源/);
  assert.ok(html.includes(L.NO_BODY));
});

test('forward_chain 折叠显示并转义；缺失、空串或类型不对都不显示', () => {
  const html = L.postDetailHTML(post('weibo', {}, {forward_chain: '回复@甲:对\n//@乙:<b>x</b> https://a.test/1'}));
  assert.match(html, /<details class="fwd-chain"><summary>转发链 · 2 段<\/summary>/);
  assert.match(html, /&lt;b&gt;x&lt;\/b&gt;/);
  assert.deepEqual(hrefs(html), ['https://a.test/1']);
  for (const v of [undefined, null, '', ' \n ', ['x'], 3]) assert.equal(L.forwardChainHTML({forward_chain: v}), '');
});

test('停更小字：状态异常且上次成功不是今天才显示，日期按北京时间', () => {
  const now = new Date('2026-12-09T09:00:00+08:00');
  const note = (status, last_ok_at) => L.platformStaleNote({status, last_ok_at}, now);
  assert.equal(note('error', '2026-12-06T20:55:55+08:00'), '停更于 12-06');
  assert.equal(note('login_expired', '2026-12-07T16:30:00Z'), '停更于 12-08');
  for (const args of [['ok', '2026-12-01T00:00:00Z'], ['empty', '2026-12-01T00:00:00Z'], [null, null], ['error', null], ['error', 'bad'], ['error', '2026-12-09T08:00:00+08:00']]) assert.equal(note(...args), '', String(args));
});

test('简报卡用博主列表同一个头像徽标组件；取不到原帖用首字头像', () => {
  const item = {item_id: 'a', author: '高飞', platform: '微博', platform_id: 'weibo', title_zh: 't', summary_zh: 's'};
  const doc = {schema: 'rebang.brief/1', date: '2026-12-09', overview: 'o', channels: [], groups: [{id: 'g', name: 'g', items: [item]}]};
  const render = localItem => Brief.briefHTML({today: '2026-12-09', dates: []}, doc, '2026-12-09', {localItem});
  assert.ok(render().includes(L.bloggerFaceHTML({name: '高飞', platform: 'weibo'})));
  assert.ok(render(() => ({blogger: {avatar: 'media/a.webp'}})).includes(L.bloggerFaceHTML({name: '高飞', avatar: 'media/a.webp', platform: 'weibo'})));
  delete item.platform_id;
  assert.doesNotMatch(render(), /ch-badge/);
});

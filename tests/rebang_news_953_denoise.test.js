// item:953 前端默认止噪（X 纯他评/纯转推默认隐藏 + 自回复/引用保留 + 个人页/开关可见 + 电报不混入全部流）单测。
const test = require('node:test');
const assert = require('node:assert/strict');
const L = require('../web-v11/lib.js');

function mkPost(overrides = {}) {
  const b = overrides.blogger || {};
  return {
    id: overrides.id || 'x-demo:1',
    kind: 'post',
    channel: null,
    source_id: overrides.source_id || `x-${b.handle || 'demo'}`,
    source_name: overrides.source_name || '合成博主',
    title: overrides.title ?? '',
    summary: overrides.summary ?? '合成推文内容。',
    body: overrides.body ?? overrides.summary ?? '合成推文内容。',
    url: overrides.url || 'https://x.com/demo/status/1',
    published_at: overrides.published_at || '2026-12-24T02:00:00Z',
    lang: overrides.lang || 'zh',
    translated: Boolean(overrides.translated),
    blogger: {
      platform: 'x',
      handle: 'karpathy',
      display_name: 'Andrej Karpathy',
      avatar: null,
      media: [],
      ...b,
    },
  };
}

test('item:953 X 列表默认隐藏纯他评（reply_to 非自回复）与纯转推，保留自回复与引用推文', () => {
  const own = mkPost({id: 'x:own', summary: '正常原创推文'});
  const selfReply = mkPost({
    id: 'x:self-reply',
    summary: '补充线程第二条',
    blogger: {platform: 'x', handle: 'karpathy', reply_to: {handle: 'Karpathy', text: '第一条'}},
  });
  const replyOther = mkPost({
    id: 'x:reply-other',
    summary: '同意你的看法',
    blogger: {platform: 'x', handle: 'karpathy', reply_to: {handle: 'simonw', text: '别人原推'}},
  });
  const pureRtForward = mkPost({
    id: 'x:rt-fwd',
    summary: '被转推的中文摘要',
    body: '',
    blogger: {platform: 'x', handle: 'karpathy', quote: {kind: 'forward', handle: 'simonw', text: '原推正文'}},
  });
  const pureRtFlag = mkPost({
    id: 'x:rt-flag',
    summary: 'RT 标记帖',
    blogger: {platform: 'x', handle: 'karpathy', is_retweet: true},
  });
  const pureRtText = mkPost({
    id: 'x:rt-text',
    summary: 'RT @simonw: 经典转发格式',
    body: 'RT @simonw: 经典转发格式',
  });
  const quoteTweet = mkPost({
    id: 'x:quote',
    summary: '这个实验很有意思',
    blogger: {platform: 'x', handle: 'karpathy', quote: {handle: 'simonw', text: '被引用推文'}},
  });
  const weiboForward = mkPost({
    id: 'wb:fwd',
    source_id: 'weibo-1560906700',
    summary: '',
    body: '',
    blogger: {platform: 'weibo', handle: '1560906700', quote: {kind: 'forward', handle: 'other', text: '微博转发不误杀'}},
  });

  assert.equal(L.isXReplyToOther(selfReply), false);
  assert.equal(L.isXReplyToOther(replyOther), true);
  assert.equal(L.isPureXRetweet(pureRtForward), true);
  assert.equal(L.isPureXRetweet(pureRtFlag), true);
  assert.equal(L.isPureXRetweet(pureRtText), true);
  assert.equal(L.isPureXRetweet(quoteTweet), false);
  assert.equal(L.isPureXRetweet(weiboForward), false);

  const allItems = [own, selfReply, replyOther, pureRtForward, pureRtFlag, pureRtText, quoteTweet, weiboForward];

  // 1) 快刷「全部」流默认隐藏纯他评 + 纯转推
  const quickAll = L.prepareBloggerFeedEntries(allItems, {rhythm: 'quick', plat: 'all', streakMin: 10});
  assert.equal(quickAll.hiddenAtReplies, 4);
  assert.deepEqual(quickAll.entries.map(e => e.item.id), ['x:own', 'x:self-reply', 'x:quote', 'wb:fwd']);

  // 2) X 平台列表（含快刷与精读切换）默认同样隐藏纯他评 + 纯转推
  const xOnlyQuick = L.prepareBloggerFeedEntries(allItems, {rhythm: 'quick', plat: 'x', streakMin: 10});
  assert.equal(xOnlyQuick.hiddenAtReplies, 4);
  assert.deepEqual(xOnlyQuick.entries.map(e => e.item.id), ['x:own', 'x:self-reply', 'x:quote', 'wb:fwd']);

  const xOnlyRead = L.prepareBloggerFeedEntries(allItems, {rhythm: 'read', plat: 'x', streakMin: 10});
  assert.equal(xOnlyRead.hiddenAtReplies, 4);
  assert.deepEqual(xOnlyRead.entries.map(e => e.item.id), ['x:own', 'x:self-reply', 'x:quote', 'wb:fwd']);

  // 3) 显式开启开关后全部可见（零丢数据）
  const toggled = L.prepareBloggerFeedEntries(allItems, {rhythm: 'quick', plat: 'x', showAtReplies: true, streakMin: 10});
  assert.equal(toggled.hiddenAtReplies, 0);
  assert.equal(toggled.entries.length, allItems.length);

  // 4) 点击进入单个博主个人页时全部可见（零丢数据）
  const profile = L.prepareBloggerFeedEntries(allItems, {rhythm: 'quick', plat: 'x', person: 'karpathy', showAtReplies: false});
  assert.equal(profile.hiddenAtReplies, 0);
  assert.equal(profile.entries.length, allItems.length);
});

test('item:953 电报快讯默认不混入「全部」流，仅在「博主 → 电报」与原位查看', () => {
  const tg1 = mkPost({
    id: 'tnews365:1',
    source_id: 'tnews365',
    title: '电报快讯甲',
    summary: '快讯正文甲',
    blogger: {platform: 'telegram', handle: 'tnews365', display_name: '竹新社'},
  });
  const tg2 = mkPost({
    id: 'zaihuapd:2',
    source_id: 'zaihuapd',
    title: '电报快讯乙',
    summary: '快讯正文乙',
    blogger: {platform: 'telegram', handle: 'zaihuapd', display_name: '在花科技圈'},
  });
  const xOwn = mkPost({id: 'x:1', summary: '正常 X 推文'});

  const quickAll = L.prepareBloggerFeedEntries([tg1, tg2, xOwn], {rhythm: 'quick', plat: 'all'});
  assert.equal(quickAll.hiddenTelegram, 2);
  assert.deepEqual(quickAll.entries.map(e => e.item.id), ['x:1']);

  const readAll = L.prepareBloggerFeedEntries([tg1, tg2, xOwn], {rhythm: 'read', plat: 'all'});
  assert.equal(readAll.hiddenTelegram, 2);
  assert.deepEqual(readAll.entries.map(e => e.item.id), ['x:1']);

  // 切到「博主 → 电报」原位全量展示
  const tgPlat = L.prepareBloggerFeedEntries([tg1, tg2], {rhythm: 'quick', plat: 'telegram'});
  assert.equal(tgPlat.hiddenTelegram, 0);
  assert.deepEqual(tgPlat.entries.map(e => e.item.id), ['tnews365:1', 'zaihuapd:2']);

  // 单个电报频道个人页原位展示
  const tgPerson = L.prepareBloggerFeedEntries([tg1], {rhythm: 'quick', plat: 'telegram', person: 'tnews365'});
  assert.equal(tgPerson.hiddenTelegram, 0);
  assert.deepEqual(tgPerson.entries.map(e => e.item.id), ['tnews365:1']);
});

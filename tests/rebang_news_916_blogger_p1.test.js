// item:916 PR-2：博主信息流 P1 全部 5 项纯前端单测与代码/样式契约回归。
// 覆盖：P1-1 listContext & #btnStartReading 排除 digest + J/K/Enter 游标；
//       P1-2 桌面灯箱双击 2×/滚轮缩放、单图隐藏置灰箭头、快刷灯箱视频写入 blVideoWatch；
//       P1-3 同作者连发露 1 折 N-1、pickPlat 记忆/恢复原节奏、#blFilterLineNote 一键切换、电报聚合子项已读态；
//       P1-4 桌面禁隐藏 .bl-topbar + 手机 48/32 阈值 + loadSeg 锚定防跳 + blswipe 1.6 锁定比；
//       P1-5 X 回复正文剥离大小写一致的前导 @handle。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB = path.join(__dirname, '../web-v11');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
const html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');

function makeXReply(text, handle = 'lqdsggd') {
  return {
    id: 'x-yihui_indie:2135571380540420280',
    kind: 'post',
    channel: null,
    source_id: 'x-yihui_indie',
    source_name: 'yihui_indie',
    title: '',
    summary: text,
    body: text,
    url: 'https://x.com/yihui_indie/status/2135571380540420280',
    published_at: '2026-12-23T11:01:00+08:00',
    lang: 'zh',
    translated: false,
    chinese_release: true,
    blogger: {
      platform: 'x',
      handle: 'yihui_indie',
      display_name: 'yihui_indie',
      avatar: null,
      media: [],
      reply_to: {
        handle,
        text: '我前两年买的几块8t企业盘在吃灰，1000多买的😄',
        url: `https://x.com/${handle}/status/2135568560839889130`,
      },
    },
  };
}

test('P1-1：listContext 与 #btnStartReading 严格排除 digest 聚合卡，博主列表态支持 J/K/Enter 游标', () => {
  assert.match(appJs, /querySelectorAll\('\[data-id\]:not\(\[data-card-kind="digest"\]\), \[data-item-id\]:not\(\[data-favorite-unavailable\]\)'\)/);
  assert.match(appJs, /const firstRow = \$\('\.view\.on \[data-id\]:not\(\[data-card-kind="digest"\]\):not\(\[hidden\]\)'\)/);
  assert.match(appJs, /moveBloggerCursor\(1\)/);
  assert.match(appJs, /moveBloggerCursor\(-1\)/);
  assert.match(appJs, /e\.key === 'Enter' && !articleOpen && currentView\(\) === 'blogger' && blCursorId/);
  assert.match(css, /\.tweet\.brow\.is-kbd-focus\{[^}]*outline:2px solid var\(--accent\)/);
});

test('P1-2：灯箱支持桌面双击 2× 与滚轮缩放、单图隐藏置灰左右箭头、快刷灯箱视频同步写入 blVideoWatch', () => {
  assert.match(appJs, /stage\.addEventListener\('dblclick'/);
  assert.match(appJs, /view\.addEventListener\('wheel'/);
  assert.match(appJs, /#zoomPrev'\)\.hidden = !multi/);
  assert.match(appJs, /#zoomNext'\)\.hidden = !multi/);
  assert.match(appJs, /#zoomView'\)\.classList\.toggle\('is-single', !multi\)/);
  assert.match(appJs, /bindNativeVideoProgress\(v, trackId,/);
  assert.match(appJs, /markVideoOpened\(zoom\.itemId\)/);
  assert.match(css, /\.zoom-view\.is-single \.zoom-bar\{justify-content:center\}/);
  assert.match(css, /\.zoom-bar button\[hidden\]\{display:none\}/);
  assert.match(css, /\.zoom-view\.is-zoomed \.zoom-stage img\{cursor:zoom-out\}/);
});

test('P1-3：同作者连发露第 1 条折 N-1 条、pickPlat 恢复原节奏、#blFilterLineNote 一键切换按钮、电报聚合子项已读态', () => {
  const mk = (n) => ({
    id: `wb:${n}`, kind: 'post', channel: null, source_id: 'wb-f', source_name: '肥威',
    title: '', summary: `连发动态第 ${n} 条`, body: `连发动态第 ${n} 条`,
    url: `https://weibo.com/1/${n}`, published_at: `2026-12-23T03:0${5 - n}:00Z`,
    lang: 'zh', translated: false,
    blogger: {platform: 'weibo', handle: 'feiwei', display_name: '肥威', media: []},
  });
  const streakHtml = L.authorStreakBarHTML({
    kind: 'streak', id: 'streak:wb:1', author: '肥威', platform: 'weibo', handle: 'feiwei', avatar: null,
    items: [mk(1), mk(2), mk(3), mk(4)],
  }, () => '微博');
  const hiddenPos = streakHtml.indexOf('data-streak-items hidden');
  assert.ok(hiddenPos > 0);
  assert.ok(streakHtml.indexOf('连发动态第 1 条') < hiddenPos, '最新第 1 条必须露在折叠区之前');
  assert.ok(streakHtml.indexOf('连发动态第 2 条') > hiddenPos, '第 2 条起收进折叠区');
  assert.ok(streakHtml.indexOf('连发动态第 4 条') > hiddenPos, '第 4 条收进折叠区');
  assert.match(streakHtml, /展开 肥威 其余 3 条动态/);

  // #blFilterLineNote 改为可直点按钮
  assert.match(html, /<button type="button" id="blFilterLineNote" class="bl-filter-note is-toggle" data-bl-toggle-at-replies/);
  assert.match(appJs, /t\.closest\('\[data-bl-toggle-at-replies\]'\)/);

  // pickPlat 记录并恢复切平台前节奏
  assert.match(appJs, /blRhythmBeforePlat/);

  // 电报聚合子项用 data-digest-item 同步已读态（不含 data-id，隔离 listContext）
  const digestHtml = L.tgDigestCardHTML({
    kind: 'digest', id: 'tg-digest:2026-12-23T11', hourLabel: '11:00–11:59',
    items: [
      {id: 'tg:1', kind: 'post', title: '快讯甲', summary: '快讯甲', published_at: '2026-12-23T03:10:00Z', blogger: {platform: 'telegram', handle: 'c1', display_name: '频道甲'}},
      {id: 'tg:2', kind: 'post', title: '快讯乙', summary: '快讯乙', published_at: '2026-12-23T03:09:00Z', blogger: {platform: 'telegram', handle: 'c2', display_name: '频道乙'}},
      {id: 'tg:3', kind: 'post', title: '快讯丙', summary: '快讯丙', published_at: '2026-12-23T03:08:00Z', blogger: {platform: 'telegram', handle: 'c3', display_name: '频道丙'}},
    ],
  });
  assert.match(digestHtml, /data-digest-item="tg:1"/);
  assert.doesNotMatch(digestHtml, /bl-digest-item"[^>]*data-id=/, '聚合子项不挂 data-id，与 listContext 彻底隔离');
  assert.match(appJs, /\[data-digest-item\]/);
  assert.match(css, /\.bl-digest-item\.read/);
});

test('P1-4：桌面禁隐藏 .bl-topbar、手机防抖 48/32、loadSeg 锚定防跳与 blswipe 1.6 水平锁定比', () => {
  assert.match(appJs, /matchMedia\('\(hover: hover\) and \(pointer: fine\)'\)/);
  assert.match(appJs, /blScrollCtl\.accumDown >= 48/);
  assert.match(appJs, /blScrollCtl\.accumUp >= 32/);
  assert.match(appJs, /anchorEl|anchorTop = r\.top/);
  assert.match(appJs, /nextEl\.getBoundingClientRect\(\)\.top - anchorTop/);
  assert.match(appJs, /Math\.abs\(dx\) > Math\.abs\(dy\) \* 1\.6/);
});

test('P1-5：带 reply_to.handle 的 X 正文剥离大小写一致的前导 @handle，大小写不同/前缀碰撞/纯 @handle 不误伤', () => {
  // 大小写完全一致：剥离前导 @lqdsggd + 空白/标点
  const exact = makeXReply('@lqdsggd 8T 企业盘现在二手价都涨回来了');
  assert.equal(L.stripLeadingReplyMention('@lqdsggd 8T 企业盘现在二手价都涨回来了', exact), '8T 企业盘现在二手价都涨回来了');
  assert.equal(L.stripLeadingReplyMention('@lqdsggd：确实涨了', exact), '确实涨了');

  // 渲染到列表卡、原地展开与详情页均不再重复 @lqdsggd
  const row = L.postRowHTML(exact, '推特');
  assert.match(row, /<p class="b-text"><a[^>]*>8T 企业盘现在二手价都涨回来了<\/a><\/p>/);
  assert.match(row, /回复<\/span><div class="nm">@lqdsggd<\/div>/);
  const inlineBody = L.postInlineBodyHTML(exact);
  assert.match(inlineBody, />8T 企业盘现在二手价都涨回来了<\/div>/);
  const detail = L.postDetailHTML(exact);
  assert.match(detail, /<div class="t-body">8T 企业盘现在二手价都涨回来了<\/div>/);

  // 大小写不一致：不剥离
  const wrongCase = makeXReply('@LQDSGGD 大小写不同保留');
  assert.equal(L.stripLeadingReplyMention('@LQDSGGD 大小写不同保留', wrongCase), '@LQDSGGD 大小写不同保留');

  // 前缀碰撞（@lqdsggd2）：不误剥离
  const prefixCollision = makeXReply('@lqdsggd2 不是同一个人');
  assert.equal(L.stripLeadingReplyMention('@lqdsggd2 不是同一个人', prefixCollision), '@lqdsggd2 不是同一个人');

  // 仅有 @lqdsggd 没其他字：保留原样不造空正文
  const onlyMention = makeXReply('@lqdsggd');
  assert.equal(L.stripLeadingReplyMention('@lqdsggd', onlyMention), '@lqdsggd');

  // 非 X 平台不剥离
  const wbReply = {...exact, blogger: {...exact.blogger, platform: 'weibo'}};
  assert.equal(L.stripLeadingReplyMention('@lqdsggd 微博正文保留', wbReply), '@lqdsggd 微博正文保留');
});

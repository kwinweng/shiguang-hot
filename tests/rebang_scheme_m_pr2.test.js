// 拾光资讯 PR-2：方案 M 微动效 × 桌面 420px / 手机半屏评论抽屉 × 无障碍精修 + PR-1 收藏同步契约测试。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');
const Favorites = require('../web-v11/features/favorites.js');

const WEB_DIR = path.join(__dirname, '../web-v11');
const css = fs.readFileSync(path.join(WEB_DIR, 'app.css'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');

test('PR-2 动效 Token、零 transition:all、无「看原文」动效、prefers-reduced-motion 全量归零', () => {
  assert.match(css, /--dur-fast:140ms;--dur-base:220ms;--dur-slow:280ms;/);
  assert.match(css, /--duration-fast:140ms;--duration-base:220ms;--duration-slow:280ms;/);
  assert.match(css, /--ease-out:cubic-bezier\(\.22,1,\.36,1\)/);
  assert.match(css, /--ease-spring:cubic-bezier\(\.34,1\.56,\.64,1\)/);
  assert.match(css, /@media \(prefers-reduced-motion:reduce\)\{:root\{--dur-fast:0ms;--dur-base:0ms;--dur-slow:0ms;--duration-fast:0ms;--duration-base:0ms;--duration-slow:0ms\}/);
  assert.match(css, /animation-duration:0ms!important;animation-iteration-count:1!important;transition-duration:0ms!important/);
  assert.doesNotMatch(css, /transition\s*:\s*all\b/i, '严禁使用 transition: all');
  assert.doesNotMatch(css, /\.orig(?:-btn)?\{[^}]*(?:transition|animation)/, '严禁给已下线「看原文」加动效');
  assert.doesNotMatch(css, /\.art-orig\{[^}]*(?:transition|animation)/, '严禁给已下线「看原文」加动效');
  // 滑动 Tab 指示条、收藏微弹（去除假红心点赞动画）、灯箱缩放淡入、桌面 420px 右侧评论抽屉
  assert.match(css, /\.tab-indicator\{/);
  assert.doesNotMatch(css, /@keyframes popLike\{/);
  assert.match(css, /@keyframes popFav\{/);
  assert.match(css, /@keyframes zoomStageIn\{/);
  assert.match(css, /@media \(min-width:1024px\)\{[\s\S]*\.sheet\.is-drawer \.box\.cmt-drawer\{[^}]*width:420px/);
  assert.match(css, /\.drawer-close\{[^}]*width:44px;height:44px/);
});

test('PR-2 评论触发入口与 1B-2 热评高亮条契约：显式热评展示、普通评论不泄入列表卡、无评论保留诚实触发入口', () => {
  const weiboHot = {
    id: 'weibo-pr2:hot',
    kind: 'post',
    channel: null,
    source_id: 'weibo-demo',
    source_name: '陈栖迟',
    title: '',
    summary: '合成微博正文内容。',
    body: '合成微博正文内容。',
    url: 'https://weibo.com/10001/hot',
    published_at: '2026-12-08T01:00:00Z',
    lang: 'zh',
    blogger: {
      platform: 'weibo',
      handle: '10001',
      display_name: '陈栖迟',
      metrics: {reply: 48, repost: 12, like: 315},
      comments: [
        {display_name: '知微见著', handle: 'zhiwei', like: 186, is_hot: true, text: '低反镀膜在户外阅读的增益非常明显。'},
        {display_name: '行云小记', handle: 'xingyun', like: 54, text: '稳态亮度曲线更有参考价值。'},
      ],
    },
  };
  const rowHot = L.postRowHTML(weiboHot, '微博');
  // v2.1 动态卡列表收口为 1 行灰字互动（取消 3 层堆叠尾巴）；热评条在 hotCommentHTML 纯函数与原地展开/评论抽屉中保留
  assert.doesNotMatch(rowHot, /class="hot-cmt"/);
  assert.match(rowHot, /data-metric="reply"[^>]*data-open-comments/);
  assert.match(rowHot, /data-metric="like"[^>]*data-metric-readonly="1"/);
  assert.doesNotMatch(rowHot, /data-metric="like"[^>]*aria-pressed/);
  const hotBar = L.hotCommentHTML(weiboHot);
  assert.match(hotBar, /class="hot-cmt" data-open-comments/);
  assert.match(hotBar, /<span class="hc-tag">热评<\/span>/);
  assert.match(hotBar, /知微见著/);
  assert.match(hotBar, /186 赞/);
  assert.match(hotBar, /原帖 48 条评论/);

  // 普通非 is_hot 评论不在列表卡泄出热评条，遵守既有推文列表契约
  const plainX = {
    ...weiboHot,
    id: 'x-pr2:plain',
    blogger: {
      platform: 'x',
      handle: 'demo',
      display_name: '苏明远',
      metrics: {reply: 5, like: 20},
      comments: [{display_name: '路人', handle: 'user1', text: '普通评论内容'}],
    },
  };
  const rowPlain = L.postRowHTML(plainX, 'X');
  assert.doesNotMatch(rowPlain, /class="hot-cmt"/);
  assert.match(rowPlain, /data-metric="reply"[^>]*data-open-comments/);

  // 电报卡带评论触发按钮（有评论显示数字，无评论仍可点击进入诚实空态）
  const tgWithCmt = {
    id: 'zaihuapd:pr2-1',
    kind: 'post',
    channel: null,
    source_id: 'zaihuapd',
    source_name: '在花科技圈',
    title: '电报测试',
    summary: '电报正文。',
    url: 'https://t.me/zaihuapd/1',
    published_at: '2026-12-08T01:00:00Z',
    blogger: {platform: 'telegram', handle: 'zaihuapd', display_name: '在花科技圈'},
    tg: {views: 5000, views_label: '5K', comments_total: 12, reactions: [{emoji: '👍', count: 20, label: '20'}]},
  };
  const tgNoCmt = {
    ...tgWithCmt,
    id: 'zaihuapd:pr2-2',
    tg: {views: 1000, views_label: '1K', comments_total: 0, reactions: []},
  };
  assert.match(L.postRowHTML(tgWithCmt, '电报'), /class="act-btn act-reply" data-open-comments[^>]*>[\s\S]*12<\/span><\/button>/);
  assert.match(L.postRowHTML(tgNoCmt, '电报'), /class="act-btn act-reply" data-open-comments/);
});

test('PR-1 两项非阻断收口：favorites.js 空态/说明文案准确引导（不误导点不存在的卡片右下角星星），且取消收藏触发回调同步', () => {
  assert.equal(Favorites.EMPTY_TITLE, '还没有收藏');
  assert.doesNotMatch(Favorites.EMPTY_TEXT, /卡片右下角收藏按钮/);
  assert.doesNotMatch(Favorites.DEVICE_NOTE, /卡片右下角收藏按钮/);
  assert.match(Favorites.EMPTY_TEXT, /收藏按钮/);
  assert.match(Favorites.DEVICE_NOTE, /收藏按钮/);
  assert.match(Favorites.DEVICE_NOTE, /换手机或清理数据会消失/);
  assert.match(appJs, /onFavoritesChange:\s*\(\)\s*=>\s*\{\s*syncCardFavs\(\)/);
  assert.match(appJs, /if \(name === 'channels'\) \{[^}]*syncCardFavs\(\)/);
  assert.match(appJs, /if \(name === 'blogger'\) \{[^}]*syncCardFavs\(\)/);
});

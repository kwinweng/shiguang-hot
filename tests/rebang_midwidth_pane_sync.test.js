// 拾光资讯 item:823 红队单测：中宽屏 56px Mini Rail 契约 + 分栏模式跨流切换清旧详情纯函数与防误杀边界。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');

const NEWS_CURRENT = {id: 'dw:1', kind: 'news', channel: 'current', source_name: 'DW World'};
const NEWS_WORLD = {id: 'legacy:1', kind: 'news', channel: 'world', source_name: 'Legacy World'};
const NEWS_TECH = {id: 'tech:1', kind: 'news', channel: 'tech-ai', source_name: 'TechCrunch'};
const POST_X_ALICE = {id: 'x-alice:1', kind: 'post', blogger: {platform: 'x', handle: 'alice', display_name: 'Alice'}};
const POST_X_BOB = {id: 'x-bob:1', kind: 'post', blogger: {platform: 'x', handle: 'bob', display_name: 'Bob'}};
const POST_TG = {id: 'tg-news:1', kind: 'post', blogger: {platform: 'telegram', handle: 'tnews', display_name: '竹新社'}};

test('红队 1：跨一级视图切换归属判定（资讯 ↔ 博主 ↔ 简报 ↔ 热搜 ↔ 收藏）', () => {
  // 资讯文章切到博主 / 简报 / 热搜 → 不归属 → 必清旧详情
  assert.equal(L.articleBelongsToStream(NEWS_CURRENT, {view: 'blogger', platform: 'all'}), false);
  assert.equal(L.articleBelongsToStream(NEWS_CURRENT, {view: 'blogger', platform: 'x'}), false);
  assert.equal(L.articleBelongsToStream(NEWS_CURRENT, {view: 'brief'}), false);
  assert.equal(L.articleBelongsToStream(NEWS_CURRENT, {view: 'hot'}), false);

  // 博主帖子切回资讯 / 简报 / 热搜 → 不归属 → 必清旧详情
  assert.equal(L.articleBelongsToStream(POST_X_ALICE, {view: 'channels', channel: 'current'}), false);
  assert.equal(L.articleBelongsToStream(POST_X_ALICE, {view: 'brief'}), false);
  assert.equal(L.articleBelongsToStream(POST_X_ALICE, {view: 'hot'}), false);

  // 切到收藏：已收藏则归属保留，未收藏则清掉
  assert.equal(L.articleBelongsToStream(NEWS_CURRENT, {view: 'favorites', isFavorite: true}), true);
  assert.equal(L.articleBelongsToStream(NEWS_CURRENT, {view: 'favorites', isFavorite: false}), false);
  assert.equal(L.articleBelongsToStream(POST_X_ALICE, {view: 'favorites', favoriteIds: new Set(['x-alice:1'])}), true);
  assert.equal(L.articleBelongsToStream(POST_X_ALICE, {view: 'favorites', favoriteIds: new Set(['other:1'])}), false);
  assert.equal(L.articleBelongsToStream(POST_TG, {view: 'favorites', favoriteIds: ['tg-news:1']}), true);
  assert.equal(L.articleBelongsToStream(POST_TG, {view: 'favorites'}), false);
});

test('红队 2：跨资讯频道 / 跨博主平台 / 指定博主筛选归属判定与 legacy world 归一', () => {
  // 资讯频道：同频道保留，跨频道清除；legacy world 归一到 current
  assert.equal(L.articleBelongsToStream(NEWS_CURRENT, {view: 'channels', channel: 'current'}), true);
  assert.equal(L.articleBelongsToStream(NEWS_CURRENT, {view: 'channels', channel: 'tech-ai'}), false);
  assert.equal(L.articleBelongsToStream(NEWS_TECH, {view: 'channels', channel: 'current'}), false);
  assert.equal(L.articleBelongsToStream(NEWS_WORLD, {view: 'channels', channel: 'current'}), true);
  assert.equal(L.articleBelongsToStream(NEWS_CURRENT, {view: 'channels', channel: 'world'}), true);

  // 博主平台：跨平台清除，切到「全部」保留
  assert.equal(L.articleBelongsToStream(POST_X_ALICE, {view: 'blogger', platform: 'x'}), true);
  assert.equal(L.articleBelongsToStream(POST_X_ALICE, {view: 'blogger', platform: 'telegram'}), false);
  assert.equal(L.articleBelongsToStream(POST_X_ALICE, {view: 'blogger', platform: 'all'}), true);
  assert.equal(L.articleBelongsToStream(POST_TG, {view: 'blogger', platform: 'x'}), false);

  // 指定博主筛选：同博主保留，换人或跨平台清除
  assert.equal(L.articleBelongsToStream(POST_X_ALICE, {view: 'blogger', platform: 'x', person: 'alice'}), true);
  assert.equal(L.articleBelongsToStream(POST_X_ALICE, {view: 'blogger', platform: 'x', person: 'bob'}), false);
  assert.equal(L.articleBelongsToStream(POST_X_BOB, {view: 'blogger', platform: 'x', person: 'bob'}), true);
  assert.equal(L.articleBelongsToStream(POST_TG, {view: 'blogger', platform: 'x', person: 'alice'}), false);
});

test('红队 3：铁律防误杀边界（doRefresh 静默刷新、未读筛选切换、标已读、非分栏态与空值容错）', () => {
  const crossTarget = {view: 'blogger', platform: 'telegram', person: null};
  // 正常用户跨流切换 → 清除
  assert.equal(L.shouldClearDetailOnStreamSwitch({
    isSplitPane: true, articleOpen: true, item: NEWS_CURRENT, target: crossTarget, reason: 'user_switch',
  }), true);

  // 防误杀①：doRefresh 静默刷新绝不踢出正在读的文章
  assert.equal(L.shouldClearDetailOnStreamSwitch({
    isSplitPane: true, articleOpen: true, item: NEWS_CURRENT, target: crossTarget, reason: 'refresh',
  }), false);

  // 防误杀②：最新 ↔ 未读筛选或打开未读后即时标已读绝不踢出正在读的文章
  assert.equal(L.shouldClearDetailOnStreamSwitch({
    isSplitPane: true, articleOpen: true, item: NEWS_CURRENT, target: crossTarget, reason: 'read_filter',
  }), false);
  assert.equal(L.shouldClearDetailOnStreamSwitch({
    isSplitPane: true, articleOpen: true, item: NEWS_CURRENT, target: crossTarget, reason: 'mark_read',
  }), false);

  // 非分栏态 / 未打开文章 → false
  assert.equal(L.shouldClearDetailOnStreamSwitch({
    isSplitPane: false, articleOpen: true, item: NEWS_CURRENT, target: crossTarget,
  }), false);
  assert.equal(L.shouldClearDetailOnStreamSwitch({
    isSplitPane: true, articleOpen: false, item: NEWS_CURRENT, target: crossTarget,
  }), false);

  // 空值 / 畸形参数不抛错
  assert.equal(L.articleBelongsToStream(null, {view: 'channels'}), false);
  assert.equal(L.articleBelongsToStream(NEWS_CURRENT, null), false);
  assert.equal(L.shouldClearDetailOnStreamSwitch(), false);
});

test('红队 4：index.html 56px Mini Rail 6 入口（含热搜榜）与 Lucide 1.6px / 无障碍属性契约', () => {
  const railMatch = html.match(/<nav class="mini-rail" id="miniRail"[^>]*>([\s\S]*?)<\/nav>/);
  assert.ok(railMatch, '缺少 #miniRail 导航容器');
  const railHtml = railMatch[1];
  for (const [aria, lbl] of [['简报', '简报'], ['资讯', '资讯'], ['博主', '博主'], ['热搜榜', '热搜'], ['收藏', '收藏'], ['订阅', '订阅']]) {
    assert.ok(railHtml.includes(`aria-label="${aria}"`), `导轨缺少入口 aria-label="${aria}"`);
    assert.ok(railHtml.includes(`<span class="rail-lbl">${lbl}</span>`), `导轨缺少入口标签 ${lbl}`);
  }
  const svgs = railHtml.match(/<svg\b[^>]*>/g) || [];
  assert.equal(svgs.length, 6, '导轨必须含 6 个内联 Lucide SVG');
  for (const s of svgs) {
    assert.match(s, /viewBox="0 0 24 24"/);
    assert.match(s, /stroke-width="1\.6"/);
    assert.match(s, /stroke-linecap="round"/);
    assert.match(s, /stroke-linejoin="round"/);
  }
  assert.match(railHtml, /data-rail-view="brief"/);
  assert.match(railHtml, /data-rail-view="channels"[^>]*aria-current="page"/);
  assert.match(railHtml, /data-rail-view="blogger"/);
  assert.match(railHtml, /data-rail-view="hot"/);
  assert.match(railHtml, /data-rail-view="favorites"/);
  assert.match(railHtml, /id="railSubsBtn"[^>]*href="#\/subscriptions"/);
});

test('红队 5：app.css 中宽屏导轨三列、横滑条恢复、沉浸/折叠隐藏、底部留白与安全区契约', () => {
  assert.match(css, /\.mini-rail\{display:none\}/, '默认（手机）隐藏导轨');
  const m768 = css.match(/@media \(min-width:768px\)\{([\s\S]*?)\n\}\n\/\* 档 5/);
  assert.ok(m768, '缺少 768px 断点块');
  const block768 = m768[1];
  assert.match(block768, /grid-template-columns:calc\(56px \+ var\(--safe-left\)\) clamp\(260px,34vw,320px\) minmax\(0,1fr\)/);
  assert.match(block768, /\.rail-btn\{[^}]*min-width:44px;min-height:48px/);
  assert.match(block768, /\.app\.is-nav-collapsed \.mini-rail\{display:none\}/);
  assert.match(block768, /\.app\.is-immersive \.pane-nav,\.app\.is-immersive \.mini-rail/);
  assert.doesNotMatch(block768, /\.ch-bar,#platChips\{display:none\}/, '768–1023px 不得隐藏 .ch-bar 与 #platChips');
  assert.match(block768, /\.article-bar\{height:52px;padding:0 max\(16px,var\(--safe-right\)\) 0 16px\}/);
  assert.match(block768, /\.article-body\{padding:28px 36px 56px\}/);

  const m1024 = css.match(/@media \(min-width:1024px\)\{([\s\S]*?)\n\}\n\/\* 横屏矮屏/);
  assert.ok(m1024, '缺少 1024px 断点块');
  const block1024 = m1024[1];
  assert.match(block1024, /\.mini-rail\{display:none\}/, '桌面 ≥1024px 隐藏导轨');
  assert.match(block1024, /\.ch-bar,#platChips\{display:none\}/, '桌面 ≥1024px 继续隐藏横滑条（使用左栏树）');
});

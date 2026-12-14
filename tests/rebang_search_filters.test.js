'use strict';
// 拾光资讯 item:259 PR-2（100% 纯前端组合筛选查找）纯函数、bloggers.json 全量守门与状态机红队单测。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const L = require(path.join(WEB, 'lib.js'));
const Search = require(path.join(WEB, 'features/search.js'));

const bloggersContract = JSON.parse(fs.readFileSync(path.join(ROOT, 'rebang/contract/bloggers.json'), 'utf8'));
const channelsContract = JSON.parse(fs.readFileSync(path.join(ROOT, 'rebang/contract/channels.json'), 'utf8'));

const libJs = fs.readFileSync(path.join(WEB, 'lib.js'), 'utf8');
const searchJs = fs.readFileSync(path.join(WEB, 'features/search.js'), 'utf8');
const appCss = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
const designMd = fs.readFileSync(path.join(ROOT, 'docs/DESIGN.md'), 'utf8');

function memoryStorage(initial) {
  const data = { ...(initial || {}) };
  let writes = 0;
  return {
    getItem: (key) => (Object.prototype.hasOwnProperty.call(data, key) ? data[key] : null),
    setItem: (key, value) => { writes++; data[key] = String(value); },
    removeItem: (key) => { writes++; delete data[key]; },
    clear: () => { writes++; for (const k of Object.keys(data)) delete data[k]; },
    get writeCount() { return writes; },
    _data: data,
  };
}

function createFilterPanel() {
  const mkNode = (initial = '') => ({
    value: initial,
    innerHTML: '',
    textContent: '',
    hidden: false,
    dataset: {},
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
    focus() {},
    insertAdjacentHTML(pos, html) { assert.equal(pos, 'beforeend'); this.innerHTML += html; },
  });
  const input = mkNode('');
  const scope = mkNode('');
  const source = mkNode('');
  const date = mkNode('all');
  const reset = mkNode('');
  reset.hidden = true;
  const list = mkNode('');
  list.parentElement = { scrollTop: 0 };
  const more = mkNode('');
  more.hidden = true;
  const close = mkNode('');
  const classes = new Set();
  const nodes = {
    '[data-search-input]': input,
    '[data-search-scope]': scope,
    '[data-search-source]': source,
    '[data-search-date]': date,
    '[data-search-reset]': reset,
    '[data-search-list]': list,
    '[data-search-more]': more,
    '[data-search-close]': close,
  };
  const el = {
    dataset: {},
    innerHTML: '',
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
    },
    querySelector: (sel) => nodes[sel] || null,
    contains: () => false,
  };
  return { el, input, scope, source, date, reset, list, more, close };
}

test('红队 1（真实 contract 守门）：bloggers.json 全量账号（含 19 个无前缀电报裸号）与 channels.json 5 频道 100% 零误归、零前缀碰撞', () => {
  const telegramPlatform = bloggersContract.platforms.find((p) => p.id === 'telegram');
  assert.ok(telegramPlatform, 'bloggers.json 必须包含 telegram 平台');
  assert.equal(telegramPlatform.accounts.length, 19, 'telegram 平台应包含 19 个频道');

  let totalAccounts = 0;
  for (const platform of bloggersContract.platforms) {
    assert.ok(platform.accounts.length > 0, `平台 ${platform.id} 账号列表不应为空`);
    for (const acc of platform.accounts) {
      totalAccounts++;
      const sid = platform.id === 'telegram' ? acc.handle : `${platform.id}-${acc.handle}`;
      const entry = {
        id: `${sid}:1`,
        kind: 'post',
        channel: null,
        source_id: sid,
        source_name: acc.name || acc.handle,
      };
      assert.equal(
        L.inferPostPlatform(entry),
        platform.id,
        `账号 ${sid}（平台 ${platform.id}）归类错误`,
      );
      assert.equal(
        L.searchScopeOf(entry),
        `post:${platform.id}`,
        `账号 ${sid} 搜索范围错误`,
      );
      // 同时检验字符串直传
      assert.equal(L.inferPostPlatform(sid), platform.id);
    }
  }
  assert.ok(totalAccounts >= 130, `全量博主账号应覆盖完整，实际 ${totalAccounts}`);

  // 额外校验 yt- 与 tg- / telegram- 兼容前缀
  assert.equal(L.inferPostPlatform({ kind: 'post', source_id: 'yt-UCbfYPyITQ-7l4upoX8nvctg' }), 'youtube');
  assert.equal(L.inferPostPlatform({ kind: 'post', source_id: 'tg-tnews365' }), 'telegram');
  assert.equal(L.inferPostPlatform({ kind: 'post', source_id: 'telegram-reorx_share' }), 'telegram');

  // 5 个新闻频道 + legacy world 归一化为 news:current
  assert.equal(channelsContract.channels.length, 5);
  for (const ch of channelsContract.channels) {
    for (const src of ch.sources) {
      const entry = { id: `${src.id}:1`, kind: 'news', channel: ch.slug, source_id: src.id, source_name: src.name };
      assert.equal(L.searchScopeOf(entry), `news:${ch.slug}`);
      assert.equal(L.inferPostPlatform(entry), '');
    }
  }
  assert.equal(L.searchScopeOf({ kind: 'news', channel: 'world', source_id: 'bbc-world' }), 'news:current');
  assert.equal(L.searchScopeOf({ kind: 'unknown', source_id: 'x-dotey' }), '');
  assert.equal(L.searchScopeOf(null), '');
});

test('红队 2：纯筛选无关键词按 published_at 倒序、20 条/批分页，关键词 + 筛选取 AND 交集并排除 held', async () => {
  const raw = [
    // 故意乱序输入
    { id: 'cna-world:old', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '旧时事', published_at: '2026-12-10T08:00:00+08:00' },
    { id: 'cna-world:nodate', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '无日期时事', published_at: '' },
    { id: 'cna-world:new', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '新时事 关键词', published_at: '2026-12-14T20:00:00+08:00' },
    { id: 'cna-world:mid', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '中时事 关键词', published_at: '2026-12-12T08:00:00+08:00' },
    { id: 'bbc-world:held', kind: 'news', channel: 'current', source_id: 'bbc-world', source_name: 'BBC World', lang: 'en', title: 'Untranslated 关键词', summary: 'Untranslated English summary', translated: false, published_at: '2026-12-14T21:00:00+08:00' },
    { id: 'tnews365:1', kind: 'post', channel: null, source_id: 'tnews365', source_name: '竹新社', lang: 'zh', title: '电报快讯 关键词', published_at: '2026-12-14T22:00:00+08:00' },
  ].map(Search.prepareEntry);

  // 纯筛选（无词）：按 published_at 倒序，缺日期沉底，held 被排除
  const pureNews = Search.search(raw, '', { scope: 'news:current' }, '2026-12-14T23:00:00+08:00');
  assert.deepEqual(pureNews.map((e) => e.id), ['cna-world:new', 'cna-world:mid', 'cna-world:old', 'cna-world:nodate']);

  // 关键词 + 范围 + 日期 AND 交集
  const combo = Search.search(raw, '关键词', { scope: 'news:current', date: 'today' }, '2026-12-14T23:00:00+08:00');
  assert.deepEqual(combo.map((e) => e.id), ['cna-world:new']);

  // 纯筛选 25 条分页：首批 20 条 + 点击更多加载剩余 5 条
  const many = Array.from({ length: 25 }, (_, i) => ({
    id: `tnews365:${i}`,
    kind: 'post',
    channel: null,
    source_id: 'tnews365',
    source_name: '竹新社',
    title: `电报条目 ${i}`,
    published_at: `2026-12-14T${String(i % 24).padStart(2, '0')}:${String(i).padStart(2, '0')}:00+08:00`,
  }));
  const p = createFilterPanel();
  const api = Search.mount(p.el, { entries: many });
  api.setFilters({ scope: 'post:telegram' });
  await api.ready;
  const hitIds = () => [...p.list.innerHTML.matchAll(/data-search-hit="([^"]+)"/g)].map((m) => m[1]);
  assert.equal(p.el.dataset.searchCount, '25');
  assert.equal(hitIds().length, 20);
  assert.equal(p.more.hidden, false);
  assert.equal(p.more.textContent, '显示更多（还有 5 条）');
  p.more.listeners.click();
  assert.equal(hitIds().length, 25);
  assert.equal(p.more.hidden, true);
});

test('红队 3：固定 UTC+8 北京日期（15:59:59Z/16:00:00Z 跨日、动态重算今天、零 Intl.DateTimeFormat、非法日期仅全部可见）', () => {
  const OrigDTF = Intl.DateTimeFormat;
  let dtfCalls = 0;
  Intl.DateTimeFormat = function (...args) {
    dtfCalls++;
    return new OrigDTF(...args);
  };
  try {
    // UTC 15:59:59Z -> 北京 2026-12-14 23:59:59；UTC 16:00:00Z -> 北京 2026-12-15 00:00:00
    assert.equal(L.beijingDateKey('2026-12-14T15:59:59Z'), '2026-12-14');
    assert.equal(L.beijingDateKey('2026-12-14T16:00:00Z'), '2026-12-15');
    assert.equal(L.beijingDateKey('2026-12-14T11:00:00-05:00'), '2026-12-15'); // NY 11:00 = UTC 16:00 = BJ 00:00 next day
    assert.equal(L.beijingDateKey('2026-12-14T10:59:59-05:00'), '2026-12-14');
    // 闰年跨月回推
    assert.equal(L.shiftBeijingDateKey('2024-03-01', -1), '2024-02-29');
    assert.equal(L.shiftBeijingDateKey('2026-03-01', -1), '2026-02-28');

    // 非法或无时区日期返回空串
    for (const bad of ['', null, undefined, 'not-a-date', '2026-12-14', '2026-12-14T10:00:00', '2026-02-30T10:00:00Z', NaN, Infinity]) {
      assert.equal(L.beijingDateKey(bad), '', `非法日期必须返回空串: ${String(bad)}`);
    }

    const entries = [
      { id: 'd:15', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '15日', published_at: '2026-12-14T16:00:00Z' },
      { id: 'd:14', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '14日', published_at: '2026-12-14T15:59:59Z' },
      { id: 'd:09', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '7天边界内', published_at: '2026-12-09T00:00:00+08:00' },
      { id: 'd:08', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '7天边界外', published_at: '2026-12-08T23:59:59+08:00' },
      { id: 'd:nov16', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '30天边界内', published_at: '2026-11-16T00:00:00+08:00' },
      { id: 'd:nov15', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '30天边界外', published_at: '2026-11-15T23:59:59+08:00' },
      { id: 'd:bad', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '坏日期', published_at: '2026-02-30T10:00:00Z' },
      { id: 'd:none', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '缺日期', published_at: '' },
    ].map(Search.prepareEntry);

    // 1. 当前时刻 UTC 15:59:59Z（北京 2026-12-14）
    const now14 = Date.parse('2026-12-14T15:59:59Z');
    assert.deepEqual(Search.search(entries, '', { date: 'today' }, now14).map((e) => e.id), ['d:14']);

    // 2. 1 秒后 UTC 16:00:00Z（北京 2026-12-15）-> 动态重算今天，无陈旧缓存！
    const now15 = Date.parse('2026-12-14T16:00:00Z');
    assert.deepEqual(Search.search(entries, '', { date: 'today' }, now15).map((e) => e.id), ['d:15']);
    assert.deepEqual(Search.search(entries, '', { date: '7d' }, now15).map((e) => e.id), ['d:15', 'd:14', 'd:09']);
    assert.deepEqual(Search.search(entries, '', { date: '30d' }, now15).map((e) => e.id), ['d:15', 'd:14', 'd:09', 'd:08', 'd:nov16']);

    // 3. 全部日期（叠加范围）：缺日期与坏日期仅在此可见
    assert.deepEqual(
      Search.search(entries, '', { scope: 'news:current', date: 'all' }, now15).map((e) => e.id),
      ['d:15', 'd:14', 'd:09', 'd:08', 'd:nov16', 'd:nov15', 'd:bad', 'd:none'],
    );
    assert.equal(dtfCalls, 0, '北京日期预计算与筛选循环严禁调用 new Intl.DateTimeFormat');
  } finally {
    Intl.DateTimeFormat = OrigDTF;
  }
});

test('红队 4：XSS 载荷与正则特殊字符（<img src=x onerror=...>, .*+?^$()）先转义再 <mark> 零 XSS 零异常', async () => {
  const xss = '<img src=x onerror=alert(1)>';
  const regexMeta = '价格 .*+?^$()[]{}|\\ 测试';
  const html1 = Search.highlight(`前缀 ${xss} 后缀`, '<img src=x');
  assert.ok(html1.includes('<mark>&lt;img src=x</mark>'));
  assert.doesNotMatch(html1, /<img\b/i);

  const html2 = Search.highlight(regexMeta, '.*+?^$()[]{}|\\');
  assert.ok(html2.includes('<mark>.*+?^$()[]{}|\\</mark>'));

  // 恶意 source_name 在来源下拉中必须转义
  const p = createFilterPanel();
  const api = Search.mount(p.el, {
    entries: [{
      id: 'cna-world:xss',
      kind: 'news',
      channel: 'current',
      source_id: 'cna-world',
      source_name: '<svg onload=alert(1)>',
      lang: 'zh',
      chinese_release: true,
      title: `中文标题 ${xss}`,
      published_at: '2026-12-14T10:00:00+08:00',
    }],
  });
  api.open();
  await api.ready;
  assert.doesNotMatch(p.source.innerHTML, /<svg\b/i);
  assert.ok(p.source.innerHTML.includes('&lt;svg onload=alert(1)&gt;'));
});

test('红队 5：冷启动零请求、加载中/失败不误报「没找到相关内容」保留 [data-search-empty]、跨版竞态、零 localStorage 写入与重置回显最近看过', async () => {
  const storage = memoryStorage({
    rebang_recent_v1: JSON.stringify([{
      id: 'cna-world:1',
      kind: 'news',
      title: '最近看过样本',
      source_id: 'cna-world',
      source_name: 'CNA',
      channel: 'current',
      platform: '',
      published_at: '2026-12-14T10:00:00+08:00',
      url: 'https://example.org/1',
      preview_only: false,
      viewed_at: 1700000000000,
    }]),
  });

  // 5a. 冷启动未打开/未筛选时 fetch = 0；失败态（503）保留 data-search-empty 且不误报没找到相关内容
  let calls = 0;
  let release;
  const gate = new Promise((r) => { release = r; });
  const p = createFilterPanel();
  const api = Search.mount(p.el, {
    storage,
    fetch: async () => {
      calls++;
      await gate;
      return { ok: false, status: 503 };
    },
  });
  assert.equal(calls, 0, '首页冷启动严禁提前拉取 search-index.json');
  p.scope.value = 'news:current';
  p.scope.listeners.change();
  assert.equal(calls, 1);
  assert.match(p.list.innerHTML, /data-search-loading/);
  assert.equal(p.reset.hidden, false);
  release();
  await api.ready;
  assert.match(p.list.innerHTML, /data-search-empty/);
  assert.match(p.list.innerHTML, /data-search-error/);
  assert.doesNotMatch(p.list.innerHTML, /没找到相关内容|没有相关内容/);
  assert.equal(storage.writeCount, 0, '筛选全过程零 localStorage 写入');

  // 5b. 重置筛选（无词时）立即回显「最近看过」
  p.reset.listeners.click();
  assert.equal(p.scope.value, '');
  assert.equal(p.source.value, '');
  assert.equal(p.date.value, 'all');
  assert.equal(p.reset.hidden, true);
  assert.match(p.list.innerHTML, /data-recent-section/);
  assert.match(p.list.innerHTML, /最近看过样本/);
  assert.equal(storage.writeCount, 0);

  // 5c. 跨发布版本竞态：旧版慢响应晚到不得覆盖新版结果
  let pub = 'pub-1';
  const resolvers = {};
  const racePanel = createFilterPanel();
  const raceApi = Search.mount(racePanel.el, {
    storage,
    publicationId: () => pub,
    fetch: (url) => new Promise((resolve) => { resolvers[url] = resolve; }),
  });
  raceApi.open();
  racePanel.scope.value = 'post:telegram';
  racePanel.scope.listeners.change();
  pub = 'pub-2';
  const refreshPromise = raceApi.refresh();
  const url2 = Object.keys(resolvers).find((u) => u.includes('pub-2'));
  const url1 = Object.keys(resolvers).find((u) => u.includes('pub-1'));
  resolvers[url2]({
    ok: true,
    json: async () => ({
      schema: 'rebang.search-index/1',
      publication_id: 'pub-2',
      entries: [{ id: 'tnews365:new', kind: 'post', source_id: 'tnews365', source_name: '竹新社', title: '新版电报', published_at: '2026-12-14T12:00:00+08:00' }],
    }),
  });
  await refreshPromise;
  assert.match(racePanel.list.innerHTML, /data-search-hit="tnews365:new"/);

  // 晚到的旧版响应不得覆盖新版结果
  resolvers[url1]({
    ok: true,
    json: async () => ({
      schema: 'rebang.search-index/1',
      publication_id: 'pub-1',
      entries: [{ id: 'tnews365:old', kind: 'post', source_id: 'tnews365', source_name: '竹新社', title: '旧版电报', published_at: '2026-12-14T11:00:00+08:00' }],
    }),
  });
  await Promise.resolve();
  assert.match(racePanel.list.innerHTML, /data-search-hit="tnews365:new"/);
  assert.doesNotMatch(racePanel.list.innerHTML, /tnews365:old/);
  assert.equal(storage.writeCount, 0);
});

test('红队 6：动态来源联动、取消关闭重置与静态红线契约（筛选条在 .sub 外、无后行断言、无硬编码色、DESIGN.md 同步）', async () => {
  const p = createFilterPanel();
  const api = Search.mount(p.el, {
    entries: [
      { id: 'cna-world:1', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', lang: 'zh', title: '新闻一', published_at: '2026-12-14T10:00:00+08:00' },
      { id: 'tnews365:1', kind: 'post', channel: null, source_id: 'tnews365', source_name: '竹新社', lang: 'zh', title: '电报一', published_at: '2026-12-14T11:00:00+08:00' },
      { id: 'reorx_share:1', kind: 'post', channel: null, source_id: 'reorx_share', source_name: 'Reorx’s Forge', lang: 'zh', title: '电报二', published_at: '2026-12-14T12:00:00+08:00' },
    ],
  });
  api.open();
  await api.ready;

  // 选电报 -> 来源只列电报 2 家
  p.scope.value = 'post:telegram';
  p.scope.listeners.change();
  assert.ok(p.source.innerHTML.includes('value="tnews365"'));
  assert.ok(p.source.innerHTML.includes('value="reorx_share"'));
  assert.ok(!p.source.innerHTML.includes('value="cna-world"'));

  // 选中具体来源后再切范围 -> 原不匹配来源自动重置为全部来源
  p.source.value = 'tnews365';
  p.source.listeners.change();
  assert.equal(p.el.dataset.searchCount, '1');
  p.scope.value = 'news:current';
  p.scope.listeners.change();
  assert.equal(p.source.value, '');
  assert.equal(api.getFilters().source, '');
  assert.equal(p.el.dataset.searchCount, '1');
  assert.match(p.list.innerHTML, /data-search-hit="cna-world:1"/);

  // 点击取消关闭 -> 清空词与筛选
  p.input.value = '新闻';
  p.date.value = 'today';
  p.date.listeners.change();
  p.close.listeners.click();
  assert.equal(p.input.value, '');
  assert.deepEqual(api.getFilters(), { scope: '', source: '', date: 'all' });

  // 静态红线：.search-filters 必须位于 .sub 之前（之外）
  const filtersPos = searchJs.indexOf('class="search-filters"');
  const subPos = searchJs.indexOf('<div class="sub">');
  assert.ok(filtersPos > 0 && subPos > filtersPos, '筛选条必须放在 .sub 滚动区之外');

  // 静态红线：无后行断言、无 <input type="date">、search.js 零 Intl.DateTimeFormat、零 localStorage
  assert.doesNotMatch(libJs, /\(\?<[=!]/);
  assert.doesNotMatch(searchJs, /\(\?<[=!]/);
  assert.doesNotMatch(searchJs, /type="date"/i);
  assert.doesNotMatch(searchJs, /Intl\.DateTimeFormat/);
  assert.doesNotMatch(searchJs, /localStorage/);
  assert.match(appCss, /\.search-filters\{[^}]*min-width:0/);
  assert.match(appCss, /\.sf-select\{[^}]*min-width:0/);

  // docs/DESIGN.md 同步条款
  assert.match(designMd, /组合筛选条/);
  assert.match(designMd, /全部日期/);
  assert.match(designMd, /重置筛选/);
});

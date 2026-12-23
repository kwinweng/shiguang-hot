'use strict';
/**
 * 拾光资讯 item:920 第 0 笔：纯前端收藏止血与搜索提示/异常态修复单元测试 + 红队 7 合成样本回归。
 */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { dirname, join } = require('node:path');

const ROOT = join(dirname(__filename), '..');
const L = require(join(ROOT, 'web-v11/lib.js'));
const Favorites = require(join(ROOT, 'web-v11/features/favorites.js'));
const Search = require(join(ROOT, 'web-v11/features/search.js'));

function makeStorage(initial = {}, opts = {}) {
  const data = { ...initial };
  return {
    getItem(key) {
      if (opts.throwGet) throw opts.throwGet;
      return Object.prototype.hasOwnProperty.call(data, key) ? data[key] : null;
    },
    setItem(key, value) {
      if (opts.throwSet) throw opts.throwSet;
      data[key] = String(value);
    },
    removeItem(key) {
      if (opts.throwSet) throw opts.throwSet;
      delete data[key];
    },
    _data: data,
  };
}

function fakeEl() {
  const classes = new Set();
  const attrs = {};
  return {
    innerHTML: '',
    textContent: '',
    value: '',
    hidden: false,
    dataset: {},
    listeners: {},
    children: [],
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : Boolean(force);
        if (on) classes.add(c);
        else classes.delete(c);
        return on;
      },
      contains: (c) => classes.has(c),
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    addEventListener(type, fn) { this.listeners[type] = fn; },
    appendChild(child) { this.children.push(child); return child; },
    focus() {},
    insertAdjacentHTML(pos, html) {
      assert.equal(pos, 'beforeend');
      this.innerHTML += html;
    },
  };
}

function createSearchPanel() {
  const input = fakeEl();
  const list = fakeEl();
  list.parentElement = { scrollTop: 0 };
  const more = fakeEl();
  const close = fakeEl();
  const scope = fakeEl();
  const source = fakeEl();
  const date = fakeEl();
  date.value = 'all';
  const reset = fakeEl();
  reset.hidden = true;
  const nodes = {
    '[data-search-input]': input,
    '[data-search-list]': list,
    '[data-search-more]': more,
    '[data-search-close]': close,
    '[data-search-scope]': scope,
    '[data-search-source]': source,
    '[data-search-date]': date,
    '[data-search-reset]': reset,
  };
  const el = fakeEl();
  el.querySelector = (sel) => nodes[sel] || null;
  return { el, input, list, more, close, scope, source, date, reset };
}

function createFavoritesPanel() {
  const list = fakeEl();
  const foot = fakeEl();
  const toolbar = fakeEl();
  const note = fakeEl();
  const exportBtn = fakeEl();
  const scroller = fakeEl();
  const nodes = {
    '[data-favorites-list]': list,
    '[data-favorites-foot]': foot,
    '[data-favorites-toolbar]': toolbar,
    '[data-favorites-note]': note,
    '[data-favorites-export]': exportBtn,
    '.rebang-favorites': scroller,
  };
  const el = fakeEl();
  el.querySelector = (sel) => nodes[sel] || null;
  el.querySelectorAll = () => [];
  return { el, list, foot, toolbar, note, exportBtn };
}

test('红队 1：下架收藏保留中文/外文译题/无标题快照并过滤危险 javascript: 外链，四态清晰区分', () => {
  // 1a. 中文下架快照
  const zhOff = {
    id: 'tnews365:off-1',
    kind: 'news',
    source_id: 'tnews365',
    source_name: '竹新社',
    title: '合成中文下架标题',
    summary: '合成中文下架摘要，用于验证下架后保留真实线索。',
    url: 'https://example.test/zh-off-1',
  };
  const zhHtml = Favorites.rowHTML(zhOff, 'off_shelf');
  assert.match(zhHtml, /data-favorite-unavailable/);
  assert.match(zhHtml, /data-favorite-snapshot="1"/);
  assert.match(zhHtml, /data-item-state="off_shelf"/);
  assert.match(zhHtml, /本机旧快照 · 本期已下架 · 打开原文/);
  assert.match(zhHtml, /合成中文下架标题/);
  assert.match(zhHtml, /竹新社/);
  assert.match(zhHtml, /合成中文下架摘要/);
  assert.match(zhHtml, /href="https:\/\/example\.test\/zh-off-1"[^>]*data-fav-ext/);

  // 1b. 外文译题下架快照（过中文闸门，显示译题译摘、不泄露未译英文）
  const enTranslatedOff = {
    id: 'bbc-world:off-2',
    kind: 'news',
    source_id: 'bbc-world',
    source_name: 'BBC News',
    lang: 'en',
    title: 'English original headline',
    summary: 'English original summary',
    translated: true,
    translation: {
      title: '外文译题中文标题',
      summary: '外文译题中文摘要。',
      summary_source: 'English original summary',
    },
    url: 'https://example.test/en-off-2',
  };
  const trHtml = Favorites.rowHTML(enTranslatedOff, 'off_shelf');
  assert.match(trHtml, /外文译题中文标题/);
  assert.match(trHtml, /外文译题中文摘要/);
  assert.match(trHtml, /BBC News/);
  assert.match(trHtml, /本机旧快照 · 本期已下架 · 打开原文/);
  assert.doesNotMatch(trHtml, /English original headline/);

  // 1c. 未译外文 web 新闻旧快照：仍守中文出版闸门，绝不泄露英文原文，也不当作上架证明
  const enUntranslatedOff = {
    id: 'bbc-world:off-untranslated',
    kind: 'news',
    source_id: 'bbc-world',
    source_name: 'BBC News',
    lang: 'en',
    title: 'Stale untranslated English headline',
    summary: 'Stale untranslated summary',
    translated: false,
    chinese_release: true, // 本地快照声明 chinese_release 不得绕过闸门
    url: 'https://example.test/en-untranslated',
  };
  const untranslatedHtml = Favorites.rowHTML(enUntranslatedOff, 'off_shelf');
  assert.match(untranslatedHtml, /本机旧快照 · 本期已下架/);
  assert.doesNotMatch(untranslatedHtml, /Stale untranslated/);

  // 1d. 无标题快照 + 危险 javascript: 外链过滤
  const dangerousUrlOff = {
    id: 'tnews365:no-title-xss',
    kind: 'news',
    source_id: 'tnews365',
    source_name: '测试源',
    title: '',
    summary: '',
    url: 'javascript:alert(1)',
  };
  const xssHtml = Favorites.rowHTML(dangerousUrlOff, 'off_shelf');
  assert.match(xssHtml, /已收藏的条目（无本地标题）/);
  assert.match(xssHtml, /本机旧快照 · 本期已下架/);
  assert.doesNotMatch(xssHtml, /javascript:/i);
  assert.doesNotMatch(xssHtml, /data-fav-ext/);

  // 1e. 「暂时没连上 · 重试」与「仅存链接（热搜/无正文）」状态区分
  const netErrHtml = Favorites.rowHTML(zhOff, 'network_error');
  assert.match(netErrHtml, /data-item-state="network_error"/);
  assert.match(netErrHtml, /暂时没连上 · 重试/);
  assert.match(netErrHtml, /合成中文下架标题/);
  assert.match(netErrHtml, /data-retry-favorite/);
  assert.doesNotMatch(netErrHtml, /本期已下架/);

  const hotItem = {
    id: 'hot-abc123',
    kind: 'news',
    hot: true,
    source_name: '知乎热榜',
    title: '合成热搜条目',
    url: 'https://example.test/hot/1',
  };
  const hotHtml = Favorites.rowHTML(hotItem, true);
  assert.match(hotHtml, /data-item-state="link_only"/);
  assert.match(hotHtml, /仅存链接（热搜\/无正文）/);
  assert.match(hotHtml, /合成热搜条目/);
  assert.match(hotHtml, /data-fav-ext/);
  assert.doesNotMatch(hotHtml, /data-favorite-unavailable/);
});

test('红队 2：旧版纯字符串 ID 收藏记录兼容与新收藏自动记录 saved_at', () => {
  const storage = makeStorage({
    [Favorites.STORAGE_KEY]: JSON.stringify(['legacy:only-id-1', { id: 'legacy:obj-no-saved-at', title: '无时间戳旧收藏' }]),
  });
  const loaded = Favorites.load(storage);
  assert.equal(loaded.length, 2);
  assert.deepEqual(loaded[0], { id: 'legacy:only-id-1' });
  assert.equal(loaded[1].title, '无时间戳旧收藏');

  const legacyOffHtml = Favorites.rowHTML(loaded[0], 'off_shelf');
  assert.match(legacyOffHtml, /旧版收藏记录（无本地标题）/);
  assert.match(legacyOffHtml, /本机旧快照 · 本期已下架/);

  // 新收藏写入自动补记录 ISO saved_at，且不破坏原有旧记录
  const addedRes = Favorites.add(
    { id: 'tnews365:fresh-1', title: '新收藏标题', source_name: '竹新社', url: 'https://example.test/fresh' },
    storage,
    { now: new Date('2026-12-23T12:00:00.000Z') },
  );
  assert.equal(addedRes.ok, true);
  assert.equal(addedRes.added.saved_at, '2026-12-23T12:00:00.000Z');
  const after = Favorites.load(storage);
  assert.deepEqual(after.map((it) => it.id), ['tnews365:fresh-1', 'legacy:only-id-1', 'legacy:obj-no-saved-at']);
});

test('红队 3：损坏 JSON 严禁在下一次点星时被静默覆盖，并提供导出原始损坏数据与重置出口', () => {
  const brokenRaw = '{"version":1,"items":[{"id":"precious:1","title":"珍贵旧收藏"';
  const storage = makeStorage({ [Favorites.STORAGE_KEY]: brokenRaw });

  const state = Favorites.inspect(storage);
  assert.equal(state.ok, false);
  assert.equal(state.corrupted, true);
  assert.equal(state.raw, brokenRaw);
  assert.deepEqual(Favorites.load(storage), []);

  // 下一次 add / toggle / save / remove 均拒绝静默覆盖，原值 100% 保留
  const toggleRes = Favorites.toggle({ id: 'new:1', title: '新条目' }, storage);
  assert.equal(toggleRes.ok, false);
  assert.equal(toggleRes.on, false);
  assert.equal(toggleRes.errorCode, 'corrupted');
  assert.equal(storage.getItem(Favorites.STORAGE_KEY), brokenRaw);

  const saveRes = Favorites.save([{ id: 'new:2', title: '强写' }], storage);
  assert.equal(saveRes.ok, false);
  assert.equal(saveRes.errorCode, 'corrupted');
  assert.equal(storage.getItem(Favorites.STORAGE_KEY), brokenRaw);

  // 挂载收藏页：显示损坏异常提示与导出/重置出口，而非假空态
  const panel = createFavoritesPanel();
  const downloaded = [];
  const toasts = [];
  Favorites.mount(panel.el, {
    storage,
    toast: (msg) => toasts.push(msg),
    downloadFile: (filename, content) => downloaded.push({ filename, content }),
    now: new Date('2026-12-23T13:00:00.000Z'),
  });
  assert.equal(panel.el.dataset.favoritesCorrupted, 'true');
  assert.match(panel.list.innerHTML, /data-favorites-corrupted/);
  assert.match(panel.list.innerHTML, /data-favorites-export-raw/);
  assert.match(panel.list.innerHTML, /data-favorites-reset-corrupted/);
  assert.doesNotMatch(panel.list.innerHTML, /还没有收藏/);

  // 点击导出原始损坏数据
  panel.list.listeners.click({
    target: { closest: (sel) => (sel === '[data-favorites-export-raw]' ? {} : null) },
  });
  assert.equal(downloaded.length, 1);
  const exportedRaw = JSON.parse(downloaded[0].content);
  assert.equal(exportedRaw.raw, brokenRaw);
  assert.equal(exportedRaw.local_only, true);
  assert.equal(storage.getItem(Favorites.STORAGE_KEY), brokenRaw);

  // 显式点击重置后才清空并恢复写入能力
  panel.list.listeners.click({
    target: { closest: (sel) => (sel === '[data-favorites-reset-corrupted]' ? {} : null) },
  });
  assert.equal(panel.el.dataset.favoritesCorrupted, 'false');
  const afterReset = Favorites.add({ id: 'after:1', title: '重置后新收藏' }, storage);
  assert.equal(afterReset.ok, true);
  assert.equal(Favorites.isFavorite('after:1', storage), true);
});

test('红队 4：localStorage.setItem 抛 QuotaExceededError 时明确报错且绝不假亮星', () => {
  const quotaErr = new DOMException('The quota has been exceeded.', 'QuotaExceededError');
  const storage = makeStorage({}, { throwSet: quotaErr });

  const saveRes = Favorites.save([{ id: 'q:1', title: '测试' }], storage);
  assert.equal(saveRes.ok, false);
  assert.equal(saveRes.errorCode, 'quota_exceeded');
  assert.equal(saveRes.message, '浏览器存储空间不足，未能保存');

  const toggleRes = Favorites.toggle({ id: 'q:1', title: '测试' }, storage);
  assert.equal(toggleRes.ok, false);
  assert.equal(toggleRes.on, false);
  assert.equal(toggleRes.message, '浏览器存储空间不足，未能保存');
  assert.equal(Favorites.isFavorite('q:1', storage), false);

  // attachButton 也不抛错、不假亮星，并触发明确错误提示
  const host = fakeEl();
  const prevDoc = global.document;
  global.document = { createElement: () => fakeEl() };
  try {
    const msgs = [];
    let changed = 0;
    const btn = Favorites.attachButton(host, { id: 'q:1', title: '测试' }, {
      storage,
      toast: (msg) => msgs.push(msg),
      onChange: () => { changed++; },
    });
    btn.listeners.click({ preventDefault() {}, stopPropagation() {} });
    assert.equal(btn.getAttribute('aria-pressed'), 'false');
    assert.equal(btn.classList.contains('on'), false);
    assert.equal(changed, 0);
    assert.deepEqual(msgs, ['浏览器存储空间不足，未能保存']);
  } finally {
    global.document = prevDoc;
  }
});

test('红队 5：取消收藏后点撤销，完整恢复原快照字段、saved_at 与原始顺序', () => {
  const storage = makeStorage();
  const itemA = { id: 'a:1', title: '甲文章', source_name: '源甲', url: 'https://example.test/a' };
  const itemB = { id: 'b:2', title: '乙文章', source_name: '源乙', summary: '乙摘要', url: 'https://example.test/b' };
  const itemC = { id: 'c:3', title: '丙文章', source_name: '源丙', url: 'https://example.test/c' };
  Favorites.add(itemC, storage, { now: '2026-12-23T01:00:00.000Z' });
  Favorites.add(itemB, storage, { now: '2026-12-23T02:00:00.000Z' });
  Favorites.add(itemA, storage, { now: '2026-12-23T03:00:00.000Z' });
  assert.deepEqual(Favorites.load(storage).map((x) => x.id), ['a:1', 'b:2', 'c:3']);

  // 经 attachButton 取消中间的 b:2，触发带撤销回调的 toast，点击撤销恢复原位与原快照
  const host = fakeEl();
  const prevDoc = global.document;
  global.document = { createElement: () => fakeEl() };
  try {
    const toastCalls = [];
    const btn = Favorites.attachButton(host, itemB, {
      storage,
      toast: (msg, opts) => toastCalls.push({ msg, opts }),
    });
    assert.equal(btn.getAttribute('aria-pressed'), 'true');
    btn.listeners.click({ preventDefault() {}, stopPropagation() {} });
    assert.deepEqual(Favorites.load(storage).map((x) => x.id), ['a:1', 'c:3']);
    assert.equal(btn.getAttribute('aria-pressed'), 'false');
    assert.equal(toastCalls.length, 1);
    assert.match(toastCalls[0].msg, /已取消收藏/);
    assert.equal(toastCalls[0].opts.actionLabel, '撤销');
    assert.equal(typeof toastCalls[0].opts.onAction, 'function');

    // 执行撤销
    toastCalls[0].opts.onAction();
    const restored = Favorites.load(storage);
    assert.deepEqual(restored.map((x) => x.id), ['a:1', 'b:2', 'c:3']);
    assert.equal(restored[1].saved_at, '2026-12-23T02:00:00.000Z');
    assert.equal(restored[1].summary, '乙摘要');
    assert.equal(btn.getAttribute('aria-pressed'), 'true');
  } finally {
    global.document = prevDoc;
  }
});

test('红队 6：一键导出 JSON 结构、内存线索补充、诚实本地标注与危险外链/未译英文脱敏', () => {
  const storage = makeStorage({
    [Favorites.STORAGE_KEY]: JSON.stringify({
      version: 1,
      items: [
        {
          id: 'tnews365:exp-1',
          kind: 'news',
          source_id: 'tnews365',
          source_name: '竹新社',
          title: '包含 "引号" & <尖括号> 的标题',
          summary: '本地摘要',
          url: 'https://example.test/exp-1',
          saved_at: '2026-12-23T10:00:00.000Z',
        },
        {
          id: 'tnews365:exp-xss',
          kind: 'news',
          source_id: 'tnews365',
          title: '危险外链条目',
          url: 'javascript:alert(1)',
        },
        {
          id: 'bbc-world:exp-untranslated',
          kind: 'news',
          source_id: 'bbc-world',
          lang: 'en',
          title: 'Secret untranslated English',
          summary: 'Secret untranslated body',
          translated: false,
          url: 'https://example.test/en-exp',
        },
      ],
    }),
  });

  const liveMap = new Map([
    ['tnews365:exp-1', {
      id: 'tnews365:exp-1',
      kind: 'news',
      source_id: 'tnews365',
      source_name: '竹新社',
      title: '包含 "引号" & <尖括号> 的标题',
      summary: '内存中的最新补充摘要',
      url: 'https://example.test/exp-1',
      published_at: '2026-12-23T09:50:00+08:00',
    }],
  ]);

  const panel = createFavoritesPanel();
  const downloaded = [];
  Favorites.mount(panel.el, {
    storage,
    now: new Date('2026-12-23T14:30:00.000Z'),
    localItem: (id) => liveMap.get(id) || null,
    downloadFile: (filename, content) => downloaded.push({ filename, content }),
    toast: () => {},
  });
  assert.match(panel.el.innerHTML, /仅导出当前浏览器本地记录，非云端备份/);
  assert.match(panel.el.innerHTML, /导出本机记录/);

  panel.exportBtn.listeners.click();
  assert.equal(downloaded.length, 1);
  assert.match(downloaded[0].filename, /^shiguang-favorites-\d{8}-\d{6}\.json$/);

  const parsed = JSON.parse(downloaded[0].content);
  assert.equal(parsed.version, 1);
  assert.equal(parsed.exported_at, '2026-12-23T14:30:00.000Z');
  assert.equal(parsed.local_only, true);
  assert.match(parsed.note, /仅导出当前浏览器本地记录，非云端备份/);
  assert.equal(parsed.count, 3);
  assert.equal(parsed.items[0].title, '包含 "引号" & <尖括号> 的标题');
  assert.equal(parsed.items[0].summary, '内存中的最新补充摘要');
  assert.equal(parsed.items[0].in_memory_enriched, true);
  assert.equal(parsed.items[0].saved_at, '2026-12-23T10:00:00.000Z');
  assert.equal(parsed.items[1].url, '');
  assert.equal(parsed.items[2].title, '');
  assert.equal(parsed.items[2].summary, '');
  assert.doesNotMatch(downloaded[0].content, /javascript:/i);
  assert.doesNotMatch(downloaded[0].content, /Secret untranslated/);
});

test('红队 7：搜索诚实文案（不宣称可搜原文）+ 404 / 500 / 超时 / 错版与合法 200 空结果三态区分及原位重试', async () => {
  // 7a. 搜索提示文案诚实：不再宣称搜「原文」，明确搜本期标题、摘要与来源
  assert.doesNotMatch(Search.HINT, /原文/);
  assert.doesNotMatch(Search.PLACEHOLDER, /原文/);
  assert.match(Search.HINT, /标题/);
  assert.match(Search.HINT, /摘要/);
  assert.match(Search.HINT, /来源/);

  // 7b. HTTP 404：严禁静默渲染「没找到相关内容」，必须报加载失败并提供原位「重试」按钮，点击重试后可恢复
  let calls404 = 0;
  const p404 = createSearchPanel();
  const api404 = Search.mount(p404.el, {
    fetch: async () => {
      calls404++;
      if (calls404 === 1) return { ok: false, status: 404 };
      return {
        ok: true,
        status: 200,
        json: async () => ({ entries: [{ id: 'cna-world:1', title: '重试恢复命中的新闻', source_name: 'CNA' }] }),
      };
    },
  });
  api404.query('重试恢复');
  await api404.ready;
  assert.match(p404.list.innerHTML, /data-search-error/);
  assert.match(p404.list.innerHTML, /data-search-retry/);
  assert.match(p404.list.innerHTML, /搜索索引没加载出来/);
  assert.doesNotMatch(p404.list.innerHTML, /没找到相关内容|没有找到/);

  // 点击原位重试按钮，恢复并自动重新搜索命中
  p404.list.listeners.click({
    target: { closest: (sel) => (sel === '[data-search-retry]' ? {} : null) },
  });
  await api404.ready;
  assert.equal(calls404, 2);
  assert.match(p404.list.innerHTML, /data-search-hit="cna-world:1"/);

  // 7c. HTTP 500：报加载失败 + 重试按钮，不误报没找到
  const p500 = createSearchPanel();
  const api500 = Search.mount(p500.el, {
    fetch: async () => ({ ok: false, status: 500 }),
  });
  api500.query('关键词');
  await api500.ready;
  assert.match(p500.list.innerHTML, /data-search-error/);
  assert.match(p500.list.innerHTML, /data-search-retry/);
  assert.doesNotMatch(p500.list.innerHTML, /没找到相关内容/);

  // 7d. 超时：报加载失败 + 重试按钮，不误报没找到
  const pTimeout = createSearchPanel();
  const apiTimeout = Search.mount(pTimeout.el, {
    indexTimeoutMs: 25,
    fetch: () => new Promise(() => {}),
  });
  apiTimeout.query('超时词');
  await apiTimeout.ready;
  assert.match(pTimeout.list.innerHTML, /data-search-error/);
  assert.match(pTimeout.list.innerHTML, /data-search-retry/);
  assert.doesNotMatch(pTimeout.list.innerHTML, /没找到相关内容/);

  // 7e. 错版 publication_id：报加载失败 + 重试按钮
  const pWrongPub = createSearchPanel();
  const apiWrongPub = Search.mount(pWrongPub.el, {
    publicationId: () => 'pub-new',
    fetch: async () => ({
      ok: true,
      status: 200,
      json: async () => ({ schema: 'rebang.search-index/1', publication_id: 'pub-old', entries: [] }),
    }),
  });
  apiWrongPub.query('错版词');
  await apiWrongPub.ready;
  assert.match(pWrongPub.list.innerHTML, /data-search-error/);
  assert.match(pWrongPub.list.innerHTML, /data-search-retry/);
  assert.doesNotMatch(pWrongPub.list.innerHTML, /没找到相关内容/);

  // 7f. 合法 200 空结果：才展示「没找到相关内容」，不带 data-search-error
  const pEmpty200 = createSearchPanel();
  const apiEmpty200 = Search.mount(pEmpty200.el, {
    publicationId: () => 'pub-current',
    fetch: async () => ({
      ok: true,
      status: 200,
      json: async () => ({ schema: 'rebang.search-index/1', publication_id: 'pub-current', entries: [] }),
    }),
  });
  apiEmpty200.query('不存在的词');
  await apiEmpty200.ready;
  assert.match(pEmpty200.list.innerHTML, /data-search-empty/);
  assert.match(pEmpty200.list.innerHTML, /没找到相关内容/);
  assert.doesNotMatch(pEmpty200.list.innerHTML, /data-search-error/);
});

test('已读上限提高至 6000：现网 ~4000 在架条目全标已读不再回流未读', () => {
  assert.equal(L.READ_IDS_MAX, 6000);
  const fourThousand = Array.from({ length: 4000 }, (_, i) => `live:${i}`);
  const kept = L.normalizeReadIds(fourThousand);
  assert.equal(kept.length, 4000);
  assert.equal(kept[0], 'live:0');
  assert.equal(kept[3999], 'live:3999');
});

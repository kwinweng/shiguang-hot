'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { dirname, join } = require('node:path');

const root = join(dirname(__filename), '..');
const Favorites = require(join(root, 'web-v11/features/favorites.js'));
const Search = require(join(root, 'web-v11/features/search.js'));

function memoryStorage(initial) {
  const data = { ...(initial || {}) };
  return {
    getItem: (key) => (Object.prototype.hasOwnProperty.call(data, key) ? data[key] : null),
    setItem: (key, value) => { data[key] = String(value); },
    removeItem: (key) => { delete data[key]; },
    _data: data,
  };
}

const published = JSON.parse(readFileSync(join(root, 'tests/fixtures/rebang/archive/published-items.json'), 'utf8'));
const items = published.items;
const zhItem = items.find((it) => it.id === 'tnews365:1001');
const enItem = items.find((it) => it.id === 'bbc-world:abc123');
const postItem = items.find((it) => it.id === 'x-dotey:1');

const searchEntries = [
  {
    id: zhItem.id,
    title: zhItem.title,
    summary: zhItem.summary,
    source_name: zhItem.source_name,
    display_title: zhItem.title,
    display_summary: zhItem.summary,
    translation_title: '',
    translation_summary: '',
    original_title: '',
    original_summary: '',
  },
  {
    id: enItem.id,
    title: enItem.title,
    summary: enItem.summary,
    source_name: enItem.source_name,
    display_title: enItem.translation.title,
    display_summary: enItem.translation.summary,
    translation_title: enItem.translation.title,
    translation_summary: enItem.translation.summary,
    original_title: enItem.title,
    original_summary: enItem.summary,
    translated: true,
  },
  {
    id: postItem.id,
    title: postItem.title,
    summary: postItem.summary,
    source_name: postItem.source_name,
    display_title: postItem.summary,
    display_summary: postItem.summary,
  },
];

test('收藏增删后刷新存储仍在，取消后消失', () => {
  const storage = memoryStorage();
  Favorites.add(zhItem, storage);
  Favorites.add(enItem, storage);
  let saved = Favorites.load(storage);
  assert.deepEqual(saved.map((it) => it.id), [enItem.id, zhItem.id]);
  assert.equal(Favorites.isFavorite(zhItem.id, storage), true);

  const again = memoryStorage({ [Favorites.STORAGE_KEY]: storage.getItem(Favorites.STORAGE_KEY) });
  const persisted = Favorites.load(again);
  assert.equal(persisted.length, 2);
  assert.equal(persisted.find((it) => it.id === zhItem.id).title, '合成标题一');
  assert.ok(Favorites.DEVICE_NOTE.includes('换手机或清理数据会消失'));

  Favorites.toggle(zhItem, again);
  assert.equal(Favorites.isFavorite(zhItem.id, again), false);
  assert.deepEqual(Favorites.load(again).map((it) => it.id), [enItem.id]);
  assert.equal(Favorites.isFavorite(zhItem.id, storage), true);
});

test('搜索命中中文标题、英文原文与译文', () => {
  assert.deepEqual(Search.search(searchEntries, '合成标题一').map((it) => it.id), [zhItem.id]);
  assert.deepEqual(Search.search(searchEntries, 'SYNTHETIC HEADLINE').map((it) => it.id), [enItem.id]);
  assert.deepEqual(Search.search(searchEntries, '合成译文标题').map((it) => it.id), [enItem.id]);
  assert.deepEqual(Search.search(searchEntries, 'synthetic summary').map((it) => it.id), [enItem.id]);
  assert.deepEqual(Search.search(searchEntries, '竹新社').map((it) => it.id), [zhItem.id]);
  assert.deepEqual(Search.search(searchEntries, '合成推文正文').map((it) => it.id), [postItem.id]);
  assert.deepEqual(Search.search(searchEntries, '不存在的关键词'), []);
  assert.ok(!JSON.stringify(searchEntries).includes('ai_summary'));
});

test('历史模块已去掉（底栏改为热搜）', () => {
  assert.equal(require('node:fs').existsSync(join(root, 'web-v11/features/history.js')), false);
});

function fakeNode() {
  return { innerHTML: '', value: '', dataset: {}, listeners: {}, hidden: false,
    addEventListener(type, fn) { this.listeners[type] = fn; }, focus() {},
    insertAdjacentHTML(pos, html) { assert.equal(pos, 'beforeend'); this.innerHTML += html; } };
}

function searchPanel() {
  const input = fakeNode();
  const list = fakeNode();
  list.parentElement = {scrollTop: 0};
  const more = fakeNode();
  const close = fakeNode();
  const classes = new Set();
  const nodes = {'[data-search-input]': input, '[data-search-list]': list,
    '[data-search-more]': more, '[data-search-close]': close};
  const el = {
    dataset: {}, innerHTML: '',
    classList: { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c) },
    querySelector: sel => nodes[sel],
  };
  return {el, input, list, more, close};
}

for (const inputMode of ['typed', 'query API']) test(`search (${inputMode}) re-runs once the index arrives`, async () => {
  const {el, input, list} = searchPanel();
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  let calls = 0;
  const fetchFn = async () => { calls++; await gate; return { ok: true, json: async () => ({ entries: searchEntries }) }; };
  const api = Search.mount(el, { fetch: fetchFn, searchButton: fakeNode() });
  assert.equal(calls, 0);
  if (inputMode === 'typed') {
    input.value = 'SYNTHETIC HEADLINE';
    input.listeners.input();
  } else {
    assert.deepEqual(api.query('SYNTHETIC HEADLINE'), []);
  }
  assert.equal(calls, 1);
  assert.match(list.innerHTML, /data-search-loading/);
  release();
  await api.ready;
  assert.equal(el.dataset.searchCount, '1');
  assert.match(list.innerHTML, new RegExp(`data-search-hit="${enItem.id}"`));
});

test('搜索每次追加最多 20 条，保持完整结果、原顺序和总数', async () => {
  const {el, list, more} = searchPanel();
  const entries = Array.from({length: 47}, (_, i) => ({id: `sample:${i}`, title: `合成样本 ${i}`}));
  const api = Search.mount(el, {entries});
  api.query('合');
  await api.ready;
  const rowIds = () => [...list.innerHTML.matchAll(/data-search-hit="([^"]+)"/g)].map(match => match[1]);
  const ids = entries.map(entry => entry.id);
  for (const count of [20, 40, 47]) {
    assert.deepEqual(rowIds(), ids.slice(0, count));
    assert.equal(el.dataset.searchCount, '47');
    assert.equal(more.hidden, count === 47);
    if (!more.hidden) more.listeners.click();
  }
});

test('新查询或关闭后重开搜索时，从首批开始', async () => {
  const {el, input, list, more, close} = searchPanel();
  const entries = Array.from({length: 42}, (_, i) => ({id: `sample:${i}`, title: `${i % 2 ? '甲' : '乙'}合成样本 ${i}`}));
  let fetches = 0;
  const api = Search.mount(el, {fetch: async () => {
    fetches++;
    return {ok: true, json: async () => ({entries})};
  }});
  assert.equal(fetches, 0);
  api.open();
  await api.ready;
  const rowCount = () => (list.innerHTML.match(/data-search-hit=/g) || []).length;
  const type = value => { input.value = value; input.listeners.input(); };
  type('合');
  assert.equal(rowCount(), 20);
  more.listeners.click();
  assert.equal(rowCount(), 40);
  type('甲');
  assert.equal(rowCount(), 20);
  assert.equal(el.dataset.searchCount, '21');
  assert.doesNotMatch(list.innerHTML, /乙合成样本/);
  more.listeners.click();
  assert.equal(rowCount(), 21);
  close.listeners.click();
  api.open();
  assert.equal(input.value, '');
  assert.equal(rowCount(), 0);
  assert.equal(more.hidden, true);
  type('合');
  assert.equal(rowCount(), 20);
  type('不存在');
  assert.equal(rowCount(), 0);
  assert.equal(more.hidden, true);
  assert.equal(fetches, 1);
});

test('搜索结果的图片标记为懒加载', async () => {
  const {el, list} = searchPanel();
  const api = Search.mount(el, {entries: [{id: 'sample:1', title: '合成样本', image: 'sample.png'}]});
  api.query('合');
  await api.ready;
  assert.match(list.innerHTML, /<img\b[^>]*loading="lazy"/);
});

test('搜索空态展示最近看过时兼容假面板且不复用 data-search-hit / data-item-id', async () => {
  const storage = memoryStorage({
    rebang_recent_v1: JSON.stringify([
      {
        id: zhItem.id,
        kind: 'news',
        title: zhItem.title,
        source_id: zhItem.source_id,
        source_name: zhItem.source_name,
        channel: zhItem.channel,
        platform: '',
        published_at: zhItem.published_at,
        url: zhItem.url,
        preview_only: false,
        viewed_at: 1700000000000,
      },
    ]),
  });
  const {el, list} = searchPanel();
  const api = Search.mount(el, {entries: searchEntries, storage});
  api.open();
  await api.ready;
  assert.match(list.innerHTML, /data-recent-section/);
  assert.match(list.innerHTML, /合成标题一/);
  assert.doesNotMatch(list.innerHTML, /data-search-hit=|data-item-id=/);
});

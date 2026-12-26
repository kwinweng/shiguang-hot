'use strict';
// Wave-1A（我有 5 分钟 + 关注单/追后续）Node 纯逻辑、容错与静态门禁单测。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const L = require(path.join(WEB, 'lib.js'));
const QW = require(path.join(WEB, 'features/quick_watch.js'));
const Search = require(path.join(WEB, 'features/search.js'));

function memoryStorage(initial = {}, opts = {}) {
  const data = { ...initial };
  let writes = 0;
  return {
    getItem(k) {
      if (opts.throwOnGet) throw new Error('StorageReadError');
      return Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null;
    },
    setItem(k, v) {
      if (opts.throwOnSet) throw new Error('QuotaExceededError');
      writes++;
      data[k] = String(v);
    },
    removeItem(k) {
      if (opts.throwOnSet) throw new Error('QuotaExceededError');
      writes++;
      delete data[k];
    },
    get writeCount() { return writes; },
    _data: data,
  };
}

function makeEntry(id, overrides = {}) {
  return {
    id,
    kind: 'news',
    channel: 'current',
    source_id: 'cna-world',
    source_name: 'CNA',
    title: `合成条目 ${id}`,
    summary: `合成摘要 ${id}`,
    display_title: `合成条目 ${id}`,
    display_summary: `合成摘要 ${id}`,
    published_at: '2026-12-25T10:00:00+08:00',
    lang: 'zh',
    translated: false,
    word_count: 400,
    ...overrides,
  };
}

test('Wave-1A: 预算拼包（5/10 分钟、L.READER_CHARS_PER_MIN=400、未读优先、保留范围外频道、未知字数不硬估）', () => {
  assert.equal(QW.CHARS_PER_MIN, L.READER_CHARS_PER_MIN);
  assert.equal(QW.CHARS_PER_MIN, 400);

  const entries = [
    // 已读深度（应降权到未读之后）
    makeEntry('cur:read-deep', { channel: 'current', source_id: 'cna-world', source_name: 'CNA', word_count: 1200, published_at: '2026-12-25T12:00:00+08:00' }),
    // 未读深度（科技频道，约 2 分钟）
    makeEntry('ai:deep-1', { channel: 'tech-ai', source_id: 'openai-blog', source_name: 'OpenAI', word_count: 850, published_at: '2026-12-25T11:50:00+08:00' }),
    // 未读深度（财经频道，约 3 分钟）
    makeEntry('fin:deep-2', { channel: 'finance', source_id: 'chattymoney', source_name: '财经', word_count: 1200, published_at: '2026-12-25T11:40:00+08:00' }),
    // 未读短帖（X 平台，1 分钟）
    makeEntry('x-dotey:1', { kind: 'post', channel: null, source_id: 'x-dotey', source_name: '宝玉', word_count: 120, published_at: '2026-12-25T11:30:00+08:00' }),
    // 未读快讯（数码频道，1 分钟）
    makeEntry('dig:quick-1', { channel: 'digital', source_id: 'apple-newsroom', source_name: 'Apple', word_count: 300, published_at: '2026-12-25T11:20:00+08:00' }),
    // 未读短视频（油管，2 分钟 = 120000ms）
    makeEntry('youtube-karpathy:1', { kind: 'post', channel: null, source_id: 'youtube-karpathy', source_name: 'Karpathy', word_count: 0, duration_ms: 120000, published_at: '2026-12-25T11:10:00+08:00' }),
    // 未知时长视频（无 duration_ms，绝不硬估）
    makeEntry('youtube-unknown:1', { kind: 'post', channel: null, source_id: 'youtube-unknown', source_name: 'UnknownYT', word_count: 0, published_at: '2026-12-25T11:55:00+08:00' }),
    // 无正文条目（word_count=0，绝不硬估）
    makeEntry('tools:empty', { channel: 'tools', source_id: 'selfhst', source_name: 'selfh.st', word_count: 0, published_at: '2026-12-25T11:58:00+08:00' }),
    // 超预算长文（15 分钟 = 6000 字）
    makeEntry('ai:too-long', { channel: 'tech-ai', source_id: 'mit-news-ai', source_name: 'MIT', word_count: 6000, published_at: '2026-12-25T11:59:00+08:00' }),
    // 额外未读工具快讯用于「换一批」
    makeEntry('tools:quick-2', { channel: 'tools', source_id: 'selfhst', source_name: 'selfh.st', word_count: 360, published_at: '2026-12-25T11:00:00+08:00' }),
    makeEntry('cur:quick-3', { channel: 'current', source_id: 'npr-world', source_name: 'NPR', word_count: 350, published_at: '2026-12-25T10:50:00+08:00' }),
  ];

  const readIds = new Set(['cur:read-deep']);
  const pack5 = QW.buildFiveMinPack(entries, { budget: 5, readIds, batch: 0 });
  assert.equal(pack5.degraded, false);
  assert.equal(pack5.budget, 5);
  assert.ok(pack5.items.length >= 2, '5 分钟包应拼出多条组合');
  assert.ok(pack5.totalMinutes <= 5, `总耗时应 <= 5 分钟，实际 ${pack5.totalMinutes}`);
  const pickedIds = pack5.items.map((x) => x.id);
  // 未知时长视频、无正文条目、超预算长文严禁入选
  assert.ok(!pickedIds.includes('youtube-unknown:1'));
  assert.ok(!pickedIds.includes('tools:empty'));
  assert.ok(!pickedIds.includes('ai:too-long'));
  // 已读条目在所有批次中严格排除（绝不返回 isRead=true）
  for (let b = 0; b < pack5.totalBatches; b++) {
    const bp = QW.buildFiveMinPack(entries, { budget: 5, readIds, batch: b });
    assert.ok(bp.items.every((x) => x.id !== 'cur:read-deep' && !x.isRead), `第 ${b} 批不得包含已读条目`);
  }
  // 跨频道/平台多样性
  const scopes = new Set(pack5.items.map((x) => x.scope));
  assert.ok(scopes.size >= 2, `应保留多频道/平台，实际 ${[...scopes]}`);

  // 换一批应确定性切出新批次并最终回环
  assert.equal(pack5.hasMoreBatches, true);
  const pack5b1 = QW.buildFiveMinPack(entries, { budget: 5, readIds, batch: 1 });
  assert.notDeepEqual(pack5b1.items.map((x) => x.id), pickedIds);
  const pack5Wrap = QW.buildFiveMinPack(entries, { budget: 5, readIds, batch: pack5.totalBatches });
  assert.deepEqual(pack5Wrap.items.map((x) => x.id), pickedIds);

  // 单条已读池绝不返回 isRead=true；excludeIds 严格排除
  const singleReadPack = QW.buildFiveMinPack([makeEntry('only:read', { word_count: 360 })], {
    budget: 5,
    readIds: new Set(['only:read']),
    batch: 0,
  });
  assert.deepEqual(singleReadPack.items, []);
  const excludedPack = QW.buildFiveMinPack(entries, {
    budget: 5,
    readIds,
    excludeIds: new Set(['ai:deep-1', 'fin:deep-2']),
    batch: 0,
  });
  assert.ok(excludedPack.items.every((x) => x.id !== 'ai:deep-1' && x.id !== 'fin:deep-2'));

  // 10 分钟预算允许容纳更多内容且总耗时 <= 10
  const pack10 = QW.buildFiveMinPack(entries, { budget: 10, readIds, batch: 0 });
  assert.equal(pack10.budget, 10);
  assert.ok(pack10.totalMinutes <= 10 && pack10.totalMinutes >= pack5.totalMinutes);
});

test('Wave-1A: 旧索引缺失 word_count 诚实降级，绝不编造耗时', () => {
  const legacyEntries = [
    { id: 'n1', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: 'CNA', title: '旧索引一', summary: '摘要一', lang: 'zh', translated: false, published_at: '2026-12-25T10:00:00+08:00' },
    { id: 'n2', kind: 'news', channel: 'tech-ai', source_id: 'openai-blog', source_name: 'OpenAI', title: '旧索引二', summary: '摘要二', lang: 'zh', translated: false, published_at: '2026-12-25T09:00:00+08:00' },
  ];
  assert.equal(QW.isLegacyIndex(legacyEntries), true);
  const pack = QW.buildFiveMinPack(legacyEntries, { budget: 5, readIds: new Set(['n1']), batch: 0 });
  assert.equal(pack.degraded, true);
  assert.equal(pack.totalMinutes, null);
  assert.deepEqual(pack.items.map((x) => x.id), ['n2'], '降级态严格排除已读条目');
  assert.equal(pack.items[0].minutes, null);
  assert.equal(pack.items[0].costLabel, '字数未知');
  const html = QW.desktopPackHTML({ budget: 5, loading: false, loadFailed: false, pack });
  assert.match(html, /data-qw-degraded/);
  assert.match(html, /不估算耗时/);
});

test('Wave-1A: 关注单 CRUD、上限 30、单主题 <=40 字、seen_ids <=20、<=12KB、新增计数与推进 seen_at', () => {
  const store = memoryStorage();
  const entries = [
    makeEntry('a:1', { title: 'Claude 4 发布细节', published_at: '2026-12-25T08:00:00+08:00' }),
    makeEntry('a:2', { title: 'Claude 4 同秒评测', published_at: '2026-12-25T08:00:00+08:00' }),
    makeEntry('a:3', { title: 'Claude 4 后续更新', published_at: '2026-12-25T09:30:00+08:00' }),
    makeEntry('b:1', { channel: 'finance', title: 'Claude 财经影响', published_at: '2026-12-25T10:00:00+08:00' }),
  ];

  // 1. 新增主题（按初始 2 条记录 seen_at / seen_ids）
  const r1 = QW.addWatchTopic('  Claude  ', {
    scope: 'news:current',
    entries: entries.slice(0, 2),
    now: '2026-12-25T08:05:00+08:00',
    storage: store,
  });
  assert.equal(r1.ok, true);
  assert.equal(r1.duplicate, false);
  assert.equal(r1.item.q, 'Claude');
  assert.equal(r1.item.scope, 'news:current');
  assert.equal(r1.item.seen_at, '2026-12-25T08:00:00+08:00');
  assert.deepEqual(r1.item.seen_ids, ['a:1', 'a:2']);
  // 绝不污染主已读键
  assert.equal(store.getItem('sg_read_ids_v1'), null);

  // 重复大小写不重复写入
  const dup = QW.addWatchTopic('claude', { scope: 'news:current', storage: store });
  assert.equal(dup.ok, true);
  assert.equal(dup.duplicate, true);
  assert.equal(QW.loadWatchTopics(store).length, 1);

  // 2. 新动态增量计数：a:3 (09:30 > 08:00) 计为新增 1 条；b:1 属于 finance 被 scope 过滤不计入
  const stat1 = QW.countWatchNew(r1.item, entries);
  assert.equal(stat1.newCount, 1);
  assert.equal(stat1.total, 3);

  // 3. 点击查看推进 seen_at -> 新增归 0
  const seen = QW.markWatchTopicSeen(r1.item.id, entries, { now: '2026-12-25T10:05:00+08:00', storage: store });
  assert.equal(seen.ok, true);
  assert.equal(seen.item.seen_at, '2026-12-25T09:30:00+08:00');
  assert.equal(QW.countWatchNew(seen.item, entries).newCount, 0);

  // 4. 超长主题自动截断 <=40 字符
  const longQuery = '这是一段超过四十个字符的超长关注主题测试字符串需要被安全截断到刚好四十个字以内不要超长了';
  const rLong = QW.addWatchTopic(longQuery, { storage: store, now: '2026-12-25T10:10:00+08:00' });
  assert.equal(rLong.ok, true);
  assert.equal(Array.from(rLong.item.q).length, 40);

  // 5. 删除
  const del = QW.removeWatchTopic(rLong.item.id, store);
  assert.equal(del.ok, true);
  assert.equal(del.removed, true);
  assert.equal(QW.loadWatchTopics(store).length, 1);

  // 6. 上限 30 个主题，第 31 个拒绝返回 reason='limit'，且序列化体积严格 <= 12KB
  const manyEntries = Array.from({ length: 25 }, (_, i) => makeEntry(`id-very-long-item-${i}`, {
    title: '共同命中词',
    published_at: `2026-12-25T08:${String(i).padStart(2, '0')}:00+08:00`,
  }));
  for (let i = 0; i < 29; i++) {
    const res = QW.addWatchTopic(`主题编号${String(i).padStart(2, '0')}共同命中词`, {
      entries: manyEntries,
      now: '2026-12-25T10:15:00+08:00',
      storage: store,
    });
    assert.equal(res.ok, true, `第 ${i + 2} 个主题应成功`);
    assert.ok(res.item.seen_ids.length <= 20);
  }
  assert.equal(QW.loadWatchTopics(store).length, 30);
  const rawBytes = Buffer.byteLength(store.getItem(QW.WATCH_STORAGE_KEY), 'utf8');
  assert.ok(rawBytes <= QW.WATCH_MAX_BYTES, `存储体积 ${rawBytes} 超出 12KB`);
  const over = QW.addWatchTopic('第31个主题', { storage: store });
  assert.equal(over.ok, false);
  assert.equal(over.reason, 'limit');
  assert.equal(QW.loadWatchTopics(store).length, 30);
  assert.equal(store.getItem('sg_read_ids_v1'), null);
});

test('Wave-1A: localStorage 损坏与隐私模式抛错 100% try/catch 容错 + sg_five_min_prefs_v1 < 64B', () => {
  const broken = memoryStorage({
    [QW.WATCH_STORAGE_KEY]: '{broken-json',
    [QW.FIVE_MIN_PREFS_KEY]: '{broken-json',
  });
  assert.deepEqual(QW.loadWatchTopics(broken), []);
  assert.deepEqual(QW.loadFiveMinPrefs(broken), { v: 1, budget: 5 });

  const readonlyStore = memoryStorage({}, { throwOnSet: true });
  assert.equal(QW.addWatchTopic('K3.2', { storage: readonlyStore }).ok, false);
  assert.equal(QW.saveFiveMinPrefs(10, readonlyStore).ok, false);

  const unreadableStore = memoryStorage({}, { throwOnGet: true });
  assert.deepEqual(QW.loadWatchTopics(unreadableStore), []);
  assert.deepEqual(QW.loadFiveMinPrefs(unreadableStore), { v: 1, budget: 5 });

  const okStore = memoryStorage();
  const savedPref = QW.saveFiveMinPrefs(10, okStore);
  assert.equal(savedPref.ok, true);
  const prefRaw = okStore.getItem(QW.FIVE_MIN_PREFS_KEY);
  assert.ok(Buffer.byteLength(prefRaw, 'utf8') < 64, `偏好键超 64B: ${prefRaw}`);
  assert.deepEqual(QW.loadFiveMinPrefs(okStore), { v: 1, budget: 10 });
  assert.equal(okStore.getItem('sg_read_ids_v1'), null);
});

test('Wave-1A: 静态合规红线（无 lookbehind、无内联 script/on*、search.js 零 localStorage、自动挂载 window.RebangQuickWatch）', () => {
  const qwJs = fs.readFileSync(path.join(WEB, 'features/quick_watch.js'), 'utf8');
  const searchJs = fs.readFileSync(path.join(WEB, 'features/search.js'), 'utf8');
  assert.doesNotMatch(qwJs, /\(\?<[=!]/);
  assert.doesNotMatch(qwJs, /\bon[a-z]{2,}\s*=/i);
  assert.doesNotMatch(qwJs, /<script\b/i);
  assert.doesNotMatch(searchJs, /localStorage/);
  assert.match(qwJs, /window\.RebangQuickWatch\s*=\s*api/);
  assert.match(qwJs, /module\.exports\s*=\s*api/);
  assert.equal(typeof Search.mount, 'function');
});

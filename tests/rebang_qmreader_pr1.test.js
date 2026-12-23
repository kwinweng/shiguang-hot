// 拾光资讯 item:677 PR-1 红队边界回归测试（Node 单测：隐私无痕/损坏 JSON、全标已读精确撤销、2000 条上限裁剪、三栏尺寸钳位、零外链与无重卡契约）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
const html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
const designMd = fs.readFileSync(path.join(ROOT, 'docs/DESIGN.md'), 'utf8');

function makeStorage(initial = {}, opts = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem(k) {
      if (opts.throwGet) throw opts.throwGet;
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      if (opts.throwSet) throw opts.throwSet;
      map.set(k, String(v));
    },
    removeItem(k) {
      if (opts.throwSet) throw opts.throwSet;
      map.delete(k);
    },
    dump() { return Object.fromEntries(map.entries()); },
  };
}

test('红队 1：无痕模式（localStorage 抛 SecurityError/QuotaExceededError）与损坏 JSON 写入 sg_read_ids_v1 / sg_reader_prefs_v1 / sg_workbench_v1 安全降级零抛错', () => {
  const secErr = new DOMException('blocked', 'SecurityError');
  const quotaErr = new DOMException('quota', 'QuotaExceededError');
  const brokenGet = makeStorage({}, {throwGet: secErr});
  const brokenSet = makeStorage({}, {throwSet: quotaErr});

  assert.deepEqual(L.loadReaderPrefs(brokenGet), {prefs: L.DEFAULT_READER_PREFS, hasExplicitTheme: false});
  assert.equal(L.saveReaderPrefs({theme: 'sepia'}, brokenSet).ok, false);
  assert.deepEqual(L.loadWorkbenchPrefs(brokenGet), {navCollapsed: false, listWidth: L.LIST_WIDTH_DEF});
  assert.equal(L.saveWorkbenchPrefs({navCollapsed: true, listWidth: 380}, brokenSet).ok, false);
  assert.deepEqual(L.loadReadIds(brokenGet), []);
  assert.equal(L.saveReadIds(['a:1'], brokenSet).ok, false);

  const corrupt = makeStorage({
    [L.READER_PREFS_KEY]: '{broken-json',
    [L.WORKBENCH_KEY]: '["not-an-object"]',
    [L.READ_IDS_KEY]: '{"bad":true}',
    [L.LEGACY_READ_KEY]: '<<<invalid>>>',
  });
  assert.deepEqual(L.loadReaderPrefs(corrupt), {prefs: L.DEFAULT_READER_PREFS, hasExplicitTheme: false});
  assert.deepEqual(L.loadWorkbenchPrefs(corrupt), {navCollapsed: false, listWidth: L.LIST_WIDTH_DEF});
  assert.deepEqual(L.loadReadIds(corrupt), []);

  // 原型污染与非法取值安全清洗
  const polluted = makeStorage({
    [L.READER_PREFS_KEY]: JSON.stringify({theme: 'neon', font: '__proto__', fontSize: 999, lineHeight: 'bad', colWidth: 'huge'}),
    [L.WORKBENCH_KEY]: JSON.stringify({navCollapsed: 'yes', listWidth: -999}),
    [L.READ_IDS_KEY]: JSON.stringify(['', '   ', null, 123, 'x'.repeat(600), 'ok:1', 'ok:1', 'ok:2']),
  });
  const loaded = L.loadReaderPrefs(polluted);
  assert.deepEqual(loaded, {prefs: {theme: 'light', font: 'sys', fontSize: 22, lineHeight: 'normal', colWidth: 'normal'}, hasExplicitTheme: false});
  assert.deepEqual(L.loadWorkbenchPrefs(polluted), {navCollapsed: false, listWidth: L.LIST_WIDTH_MIN});
  assert.deepEqual(L.loadReadIds(polluted), ['ok:1', 'ok:2']);
});

test('红队 2：一键全标已读精确撤销（只回滚本批次、绝不误改此前已读）+ 超 2,000 条 FIFO/LRU 裁剪 + 旧键兼容', () => {
  const prev = ['old:1', 'old:2'];
  const {nextIds, addedIds} = L.addReadIds(prev, ['old:2', 'new:1', 'new:2', 'new:1', '']);
  assert.deepEqual(addedIds, ['new:1', 'new:2'], '仅记录本次新增未读，不把原本已读的 old:2 算入批次');
  assert.equal(nextIds.length, 4);
  assert.ok(nextIds.includes('old:1') && nextIds.includes('old:2') && nextIds.includes('new:1') && nextIds.includes('new:2'));

  const undone = L.undoReadIds(nextIds, addedIds);
  assert.deepEqual(undone, ['old:1', 'old:2'], '点撤销仅回滚本批次，此前已读原封不动');

  // 超过上限时按 FIFO/LRU 保留最新 READ_IDS_MAX（6,000）条
  const many = Array.from({length: L.READ_IDS_MAX + 150}, (_, i) => `item:${i}`);
  const capped = L.normalizeReadIds(many);
  assert.equal(capped.length, L.READ_IDS_MAX);
  assert.equal(capped[0], 'item:150');
  assert.equal(capped[capped.length - 1], `item:${L.READ_IDS_MAX + 149}`);

  // 兼容旧 rebang-v11-read 并去重合并
  const st = makeStorage({
    [L.LEGACY_READ_KEY]: JSON.stringify(['legacy:1', 'shared:1']),
    [L.READ_IDS_KEY]: JSON.stringify(['shared:1', 'v2:1']),
  });
  assert.deepEqual(L.loadReadIds(st), ['legacy:1', 'shared:1', 'v2:1']);
  assert.equal(L.saveReadIds(['v2:1', 'v2:2'], st).ok, true);
  assert.deepEqual(JSON.parse(st.dump()[L.READ_IDS_KEY]), ['v2:1', 'v2:2']);
});

test('红队 3：三栏中栏宽度 300–420px 钳位与主题/排版偏好字段完整衔接 PR-2', () => {
  assert.equal(L.clampListWidth(200), 300);
  assert.equal(L.clampListWidth(300), 300);
  assert.equal(L.clampListWidth(344.6), 345);
  assert.equal(L.clampListWidth(420), 420);
  assert.equal(L.clampListWidth(900), 420);
  assert.equal(L.clampListWidth(NaN), L.LIST_WIDTH_DEF);
  assert.equal(L.clampListWidth(Infinity), L.LIST_WIDTH_DEF);

  const st = makeStorage();
  const saved = L.saveReaderPrefs({theme: 'dark', font: 'serif', fontSize: 19, lineHeight: 'loose', colWidth: 'wide'}, st);
  assert.equal(saved.ok, true);
  assert.deepEqual(L.loadReaderPrefs(st), {
    prefs: {theme: 'dark', font: 'serif', fontSize: 19, lineHeight: 'loose', colWidth: 'wide'},
    hasExplicitTheme: true,
  });
});

test('红队 4：超长中英文标题、无图与有图条目在无重卡列表流下结构稳定且零 XSS', () => {
  const base = {
    id: 'ai:long-1', kind: 'news', channel: 'tech-ai', source_id: 'openai-blog',
    source_name: 'SuperUltraLongSourceNameWithoutSpaces_ABCDEFGHIJKLMN_超长来源名',
    title: 'SuperLongUnbrokenEnglishTitle_1234567890_ABCDEFGHIJKLMNOPQRSTUVWXYZ_超长中文标题用于验证三栏和手机端零横向溢出<script>alert(1)</script>',
    summary: '这是一段用来测试双行截断与右侧小方图并排排版的合成摘要内容。',
    url: 'https://example.test/long', published_at: '2026-12-16T08:00:00Z', lang: 'zh', translated: false,
  };
  const withImg = L.feedRowHTML({...base, image: {url: 'https://example.test/pic.jpg', width: 1200, height: 675}});
  assert.doesNotMatch(withImg, /<script>/);
  assert.doesNotMatch(withImg, /feed-row cover|topic-chip|card-act-bar/);
  assert.match(withImg, /<div class="f-body"><div class="f-main"><h3>.*<\/h3><p class="sum">.*<\/p><\/div><div class="thumb"><img src="https:\/\/example\.test\/pic\.jpg"/);

  const noImg = L.feedRowHTML({...base, image: null});
  assert.match(noImg, /class="feed-row noimg"/);
  assert.doesNotMatch(noImg, /class="thumb"/);
});

test('红队 5：零外部字库 / 图标 CDN、无假「中文｜原文」按钮、docs/DESIGN.md 正式生效版同步', () => {
  const externalCdn = /(?:fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|zeoseven\.com|lucide\.dev)/i;
  for (const text of [css, html, appJs]) {
    assert.doesNotMatch(text, externalCdn);
  }
  assert.doesNotMatch(html, /中文｜原文|中文\|原文/);
  assert.doesNotMatch(appJs, /中文｜原文|中文\|原文/);
  assert.match(designMd, /正式生效版/);
  assert.match(designMd, /仅用系统本机字体/);
  assert.match(css, /--font-sys:/);
  assert.match(css, /--font-sans:/);
  assert.match(css, /--font-serif:/);
  assert.match(css, /--font-kai:/);
});

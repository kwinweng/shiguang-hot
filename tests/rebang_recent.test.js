'use strict';
// 拾光资讯 item:259 PR-1（本机「最近看过 ≤50 篇」）纯函数、交互与静态红线契约红队单测。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const L = require(path.join(WEB, 'lib.js'));
const Search = require(path.join(WEB, 'features/search.js'));

const libJs = fs.readFileSync(path.join(WEB, 'lib.js'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
const searchJs = fs.readFileSync(path.join(WEB, 'features/search.js'), 'utf8');
const indexHtml = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const designMd = fs.readFileSync(path.join(ROOT, 'docs/DESIGN.md'), 'utf8');

function memoryStorage(initial, opts = {}) {
  const data = { ...(initial || {}) };
  return {
    getItem(key) {
      if (opts.throwOnGet) throw opts.throwOnGet;
      return Object.prototype.hasOwnProperty.call(data, key) ? data[key] : null;
    },
    setItem(key, value) {
      if (opts.throwOnSet) throw opts.throwOnSet;
      data[key] = String(value);
    },
    removeItem(key) {
      if (opts.throwOnRemove) throw opts.throwOnRemove;
      delete data[key];
    },
    _data: data,
  };
}

function makeNews(n, extra = {}) {
  return {
    id: `cna-world:${n}`,
    kind: 'news',
    channel: 'current',
    source_id: 'cna-world',
    source_name: '合成新闻源',
    title: `合成新闻标题 ${n}`,
    summary: `合成新闻摘要 ${n}`,
    body: `长正文不应落盘 ${n}`,
    blocks: [{ type: 'p', text: `正文块不应落盘 ${n}` }],
    url: `https://example.org/news/${n}`,
    published_at: '2026-12-14T10:00:00+08:00',
    lang: 'zh',
    translated: false,
    ...extra,
  };
}

function makePost(handle = 'dotey', extra = {}) {
  return {
    id: `x-${handle}:1`,
    kind: 'post',
    channel: null,
    source_id: `x-${handle}`,
    source_name: 'X',
    title: '',
    summary: '合成博主摘要第一段。\n第二段不应进入标题。',
    body: '合成博主正文不应落盘。',
    url: `https://x.com/${handle}/status/1`,
    published_at: '2026-12-14T11:00:00+08:00',
    lang: 'zh',
    translated: false,
    blogger: { platform: 'x', handle, display_name: handle },
    ...extra,
  };
}

function makePreviewBlog(handle = 'codingnow', extra = {}) {
  return {
    id: `blog-${handle}:9`,
    kind: 'post',
    channel: null,
    source_id: `blog-${handle}`,
    source_name: '合成博客',
    title: `仅预览博客 ${handle}`,
    summary: '合成预览摘要',
    url: `https://blog.example.org/${handle}/9`,
    published_at: '2026-12-14T12:00:00+08:00',
    chinese_release: true,
    blogger: { platform: 'blog', handle, display_name: `作者 ${handle}` },
    ...extra,
  };
}

test('红队 1：正常记录、倒序置顶去重、超 50 篇 LRU 淘汰最旧与最小字段白名单脱敏', () => {
  assert.equal(L.RECENT_KEY, 'rebang_recent_v1');
  assert.equal(L.RECENT_MAX_ENTRIES, 50);

  let list = [];
  for (let i = 1; i <= 50; i++) {
    list = L.upsertRecentList(list, makeNews(i), { now: 1000 + i });
  }
  assert.equal(list.length, 50);
  assert.equal(list[0].id, 'cna-world:50');
  assert.equal(list[49].id, 'cna-world:1');

  // 最小字段白名单校验：绝不存 body / blocks / summary / orig
  assert.deepEqual(
    Object.keys(list[0]).sort(),
    ['channel', 'id', 'kind', 'platform', 'preview_only', 'published_at', 'source_id', 'source_name', 'title', 'url', 'viewed_at'],
  );
  assert.equal('body' in list[0], false);
  assert.equal('summary' in list[0], false);
  assert.equal('blocks' in list[0], false);

  // 复看最旧第 1 篇 -> 置顶且不重复，仍保持 50 篇
  list = L.upsertRecentList(list, makeNews(1), { now: 2000 });
  assert.equal(list.length, 50);
  assert.equal(list[0].id, 'cna-world:1');
  assert.equal(list.filter((r) => r.id === 'cna-world:1').length, 1);
  assert.equal(list[49].id, 'cna-world:2');

  // 写入第 51 篇 -> 淘汰当前最旧（cna-world:2），保留已复看的 cna-world:1
  list = L.upsertRecentList(list, makeNews(51), { now: 2001 });
  assert.equal(list.length, 50);
  assert.equal(list[0].id, 'cna-world:51');
  assert.equal(list.some((r) => r.id === 'cna-world:2'), false);
  assert.equal(list.some((r) => r.id === 'cna-world:1'), true);

  // 单调时间戳：即使未显式传 now 且系统时钟不前进，也保持严格递增置顶
  const mono1 = L.upsertRecentList([{ ...list[0], viewed_at: Date.now() + 60000 }], makeNews(99));
  assert.equal(mono1[0].id, 'cna-world:99');
  assert.ok(mono1[0].viewed_at > list[0].viewed_at);
});

test('红队 2：跨标签页并发安全合并——增、单条删、清空均先重读 localStorage 绝不互相覆盖', () => {
  const shared = memoryStorage();
  // Tab A 先写文章 1
  const r1 = L.recordRecent(makeNews(1), { now: 100 }, shared);
  assert.equal(r1.ok, true);
  assert.deepEqual(L.loadRecent(shared).map((x) => x.id), ['cna-world:1']);

  // Tab B 并发写入文章 2（通过同一底层存储模拟另一标签）
  const r2 = L.recordRecent(makeNews(2), { now: 200 }, shared);
  assert.equal(r2.ok, true);
  assert.deepEqual(L.loadRecent(shared).map((x) => x.id), ['cna-world:2', 'cna-world:1']);

  // Tab A 又写文章 3（无缓存覆盖，先重读再合并 -> 保留文章 2！）
  const r3 = L.recordRecent(makeNews(3), { now: 300 }, shared);
  assert.equal(r3.ok, true);
  assert.deepEqual(L.loadRecent(shared).map((x) => x.id), ['cna-world:3', 'cna-world:2', 'cna-world:1']);

  // Tab B 又写文章 4 后，Tab A 删除文章 1 -> 文章 4 必须被保留
  L.recordRecent(makeNews(4), { now: 400 }, shared);
  const delRes = L.deleteRecent('cna-world:1', shared);
  assert.equal(delRes.ok, true);
  assert.deepEqual(delRes.list.map((x) => x.id), ['cna-world:4', 'cna-world:3', 'cna-world:2']);

  // 一键清空落盘为 JSON 数组 []
  const clrRes = L.clearRecent(shared);
  assert.equal(clrRes.ok, true);
  assert.deepEqual(clrRes.list, []);
  assert.equal(shared.getItem(L.RECENT_KEY), '[]');
});

test('红队 3：跳过 held / hot / hot-；无标题博主帖取已过中文闸门摘要首段 <=160 字兜底并回退 source_name', () => {
  // 1. 跳过热搜（it.hot 或 hot- 前缀）
  assert.equal(L.isRecentEligible({ id: 'hot-abc123', kind: 'news', title: '热搜项' }), false);
  assert.equal(L.isRecentEligible({ id: 'baidu:1', kind: 'news', hot: true, title: '热搜项' }), false);
  assert.equal(L.buildRecentRecord({ id: 'hot-abc123', kind: 'news', title: '热搜项' }), null);

  // 2. 跳过未过中文闸门（held: true）的英文网站新闻
  const heldNews = makeNews(88, {
    id: 'bbc-world:held-1',
    source_id: 'bbc-world',
    lang: 'en',
    title: 'Untranslated English Headline',
    summary: 'Untranslated English summary.',
    translated: false,
  });
  assert.equal(L.display(heldNews).held, true);
  assert.equal(L.isRecentEligible(heldNews), false);
  assert.equal(L.buildRecentRecord(heldNews), null);

  // 3. 无标题博主帖：取摘要首段（去掉开头裸链接，不取第二段），超 160 字截断至 <=160 字
  const longPara = 'https://example.org/link ' + '甲'.repeat(200) + '\n第二段不应该出现';
  const postRec = L.buildRecentRecord(makePost('dotey', { title: '', summary: longPara }), { now: 500 });
  assert.ok(postRec);
  assert.ok(Array.from(postRec.title).length <= 160);
  assert.ok(postRec.title.endsWith('…'));
  assert.doesNotMatch(postRec.title, /example\.org|第二段/);

  // 4. 无标题且无摘要（即使有 body）：回退 source_name，绝不把 body 写进 title
  const emptyPost = makePost('simonw', { title: '', summary: '', body: '绝不落盘的正文内容', source_name: 'X 合成源' });
  const fallbackRec = L.buildRecentRecord(emptyPost, { now: 501 });
  assert.equal(fallbackRec.title, 'X 合成源');

  // 5. 已译外文网站新闻只落中文译文标题，绝不落英文原题
  const translatedNews = makeNews(90, {
    id: 'bbc-world:ok-1',
    source_id: 'bbc-world',
    lang: 'en',
    title: 'English Original Should Not Leak',
    summary: 'English original summary.',
    translated: true,
    translation: { title: '已过闸门中文标题', summary: '已过闸门中文摘要。', summary_source: 'English original summary.' },
  });
  const trRec = L.buildRecentRecord(translatedNews, { now: 502 });
  assert.equal(trRec.title, '已过闸门中文标题');
});

test('红队 4：单一 PREVIEW_BLOGS 判定严格边界（4 家命中、禁裸名 source_id、禁误含 prusa-blog）', () => {
  for (const h of ['codingnow', '1q43', 'biaodianfu', 'sean-goedecke']) {
    assert.equal(L.isPreviewBlog(makePreviewBlog(h)), true, `完整博主卡 ${h} 应命中`);
    assert.equal(L.isPreviewBlog({ kind: 'post', platform: 'blog', source_id: `blog-${h}` }), true, `快照 blog-${h} 应命中`);
    // 禁止裸名比 source_id
    assert.equal(L.isPreviewBlog({ kind: 'post', platform: 'blog', source_id: h }), false, `裸名 source_id ${h} 禁止命中`);
    // 非 post 或非 blog 平台禁止命中
    assert.equal(L.isPreviewBlog({ ...makePreviewBlog(h), kind: 'news' }), false);
    assert.equal(L.isPreviewBlog({ ...makePreviewBlog(h), blogger: { platform: 'x', handle: h } }), false);
  }
  // 严禁误含 prusa-blog（即便带 preview_policy: 'feed_summary'）
  assert.equal(
    L.isPreviewBlog({
      id: 'blog-prusa-blog:1',
      kind: 'post',
      source_id: 'blog-prusa-blog',
      preview_policy: 'feed_summary',
      blogger: { platform: 'blog', handle: 'prusa-blog' },
    }),
    false,
  );
  // 4 家仅预览博客未标 chinese_release: true 时不写 url
  const unpub = L.buildRecentRecord(makePreviewBlog('codingnow', { chinese_release: false }), { now: 600 });
  assert.equal(unpub.preview_only, true);
  assert.equal(unpub.url, '');
});

test('红队 5：单一严格 URL 校验 strictHttpUrl 写盘与读盘/渲染双校验（防 XSS/凭据/反斜杠/0端口）', () => {
  const badUrls = [
    null, undefined, 123, '', '  ',
    '/relative/path', '//evil.example/path',
    'javascript:alert(1)', 'JAVASCRIPT:alert(1)', 'data:text/html,<script>alert(1)</script>',
    'file:///etc/passwd', 'vbscript:msgbox(1)',
    'https://', 'https://[', 'https://example.org:65536/a', 'https://example.org:0/a',
    'https://example.org/a\\b', 'https://example.org/a\x01b', 'https://example.org/a\nb',
    'https://user:pass@example.org/a', 'https://user@example.org/a', 'https://:pass@example.org/a', 'https://@example.org/a',
    ' https://example.org/padded ',
  ];
  for (const u of badUrls) {
    assert.equal(L.strictHttpUrl(u), '', `危险或非法 URL 必须被拒: ${String(u)}`);
  }
  const goodUrls = [
    'https://example.org/post/1?a=1&b=2#sec',
    'http://example.org/path/@user',
    'https://sub.example.org:8443/%E4%BA%91',
  ];
  for (const u of goodUrls) {
    assert.equal(L.strictHttpUrl(u), u, `合法 URL 应放行: ${u}`);
  }

  // 即使攻击者直接篡改 localStorage 写入 javascript: 或含凭据 URL，读盘清洗必须剥离为空串
  const tampered = JSON.stringify([
    { id: 'cna-world:1', kind: 'news', title: '<img src=x onerror=alert(1)>', source_name: '<b>源</b>', url: 'javascript:alert(1)', viewed_at: 1000 },
    { id: 'cna-world:2', kind: 'news', title: '凭据攻击', source_name: '源', url: 'https://admin:secret@evil.test/x', viewed_at: 999 },
  ]);
  const cleaned = L.parseRecentList(tampered);
  assert.equal(cleaned.length, 2);
  assert.equal(cleaned[0].url, '');
  assert.equal(cleaned[1].url, '');
});

test('红队 6：脏 JSON、非数组、原型污染键、超长 ID 与写盘 QuotaExceededError / SecurityError 安全降级', () => {
  for (const raw of ['{bad', 'null', '{}', '"str"', '42', undefined, null, '']) {
    assert.deepEqual(L.parseRecentList(raw), []);
  }
  // 原型污染与超长 ID 与 hot- 前缀均被剔除
  const hostile = JSON.stringify([
    { id: '__proto__', kind: 'news', title: 'bad1', viewed_at: 10 },
    { id: 'constructor', kind: 'news', title: 'bad2', viewed_at: 11 },
    { id: 'prototype', kind: 'news', title: 'bad3', viewed_at: 12 },
    { id: 'hot-xyz', kind: 'news', title: 'bad4', viewed_at: 13 },
    { id: 'a'.repeat(513), kind: 'news', title: 'bad5', viewed_at: 14 },
    { id: 'cna-world:ok', kind: 'news', title: '正常条目', viewed_at: 15, extra: 'dropme', __proto__: { polluted: true } },
  ]);
  const safe = L.parseRecentList(hostile);
  assert.deepEqual(safe.map((r) => r.id), ['cna-world:ok']);
  assert.equal(({}).polluted, undefined);
  assert.equal('extra' in safe[0], false);

  // QuotaExceededError & SecurityError：recordRecent / deleteRecent / clearRecent 均不抛错且返回 ok:false
  for (const errName of ['QuotaExceededError', 'SecurityError']) {
    const err = new Error(errName);
    err.name = errName;
    const st = memoryStorage({ [L.RECENT_KEY]: JSON.stringify([L.buildRecentRecord(makeNews(1), { now: 100 })]) }, { throwOnSet: err });
    assert.equal(L.recordRecent(makeNews(2), { now: 200 }, st).ok, false);
    assert.equal(L.deleteRecent('cna-world:1', st).ok, false);
    assert.equal(L.clearRecent(st).ok, false);
    // 底层原数据仍完整保留
    assert.equal(L.loadRecent(st).length, 1);
  }
});

test('红队 7：静态红线契约（未侵入 closeArticle/popstate/阅读位置块、无后行断言、可访问标签与 DESIGN.md 同步）', () => {
  // 1. index.html 可访问标签更新
  assert.match(indexHtml, /id="btnSearch"[^>]*aria-label="搜索与最近看过"/);
  assert.match(indexHtml, /id="search-panel"[^>]*aria-label="搜索与最近看过"/);

  // 2. 无正则后行断言
  for (const [name, src] of [['lib.js', libJs], ['app.js', appJs], ['search.js', searchJs]]) {
    assert.doesNotMatch(src, /\(\?<[=!]/, `${name} 严禁正则后行断言`);
  }

  // 3. openItem 仅在成功渲染后且 !opts.refreshing 时记录
  const openStart = appJs.indexOf('async function openItem(');
  const openEnd = appJs.indexOf('function closeArticle(');
  const openBlock = appJs.slice(openStart, openEnd);
  assert.match(openBlock, /if \(!opts\.refreshing\) saveRecentItem\(it\);/);

  // 4. app.js 在放行 a,button 前无侵入识别 .brow .bl-platform a.q-open
  const clickIdx = appJs.indexOf("t.closest('.brow .bl-platform a.q-open')");
  const fallbackLinkIdx = appJs.indexOf("else if (t.closest('a,button')) return;");
  assert.ok(clickIdx > 0 && clickIdx < fallbackLinkIdx, '预览博客外链记录必须位于 a,button 放行之前');

  // 5. closeArticle / popstate 零新增最近看过代码
  const closeFn = appJs.match(/function closeArticle\([\s\S]*?\n  \}\n/);
  assert.ok(closeFn);
  assert.doesNotMatch(closeFn[0], /Recent|recent|rebang_recent/);
  const popStart = appJs.indexOf("window.addEventListener('popstate'");
  const popEnd = appJs.indexOf('/* ---------- 刷新 ---------- */');
  assert.doesNotMatch(appJs.slice(popStart, popEnd), /Recent|recent|rebang_recent/);

  // 6. docs/DESIGN.md 同步条款
  assert.match(designMd, /\*\*搜索与最近看过\*\*/);
  assert.match(designMd, /rebang_recent_v1/);
  assert.match(designMd, /50 篇/);
});

/** 支持 DOM 属性检查与原地 patch 验证的轻量模拟节点（仅测试用） */
function createInteractivePanel() {
  function mkEl(tag, attrs = {}) {
    const classes = new Set((attrs.class || '').split(/\s+/).filter(Boolean));
    const map = { ...attrs };
    delete map.class;
    return {
      tagName: tag.toUpperCase(),
      hidden: Boolean(attrs.hidden),
      textContent: '',
      _attrs: map,
      classList: {
        add: (c) => classes.add(c),
        remove: (c) => classes.delete(c),
        contains: (c) => classes.has(c),
        toggle: (c, force) => (force ? classes.add(c) : classes.delete(c)),
      },
      getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; },
      setAttribute(k, v) { this._attrs[k] = String(v); },
      removeAttribute(k) { delete this._attrs[k]; },
      focus() { panel.activeElement = this; },
    };
  }

  let parsedRows = [];
  function parseRowsFromHTML(html) {
    parsedRows = [];
    const rowRe = /<div class="([^"]*)" data-recent-row="([^"]+)" data-recent-state="([^"]+)" data-item-state="([^"]+)" data-recent-preview="([01])" data-recent-has-url="([01])">([\s\S]*?)<\/div>\s*<\/div>/g;
    let m;
    while ((m = rowRe.exec(html)) !== null) {
      const row = mkEl('div', {
        class: m[1],
        'data-recent-row': m[2],
        'data-recent-state': m[3],
        'data-item-state': m[4],
        'data-recent-preview': m[5],
        'data-recent-has-url': m[6],
      });
      const body = m[7];
      const openBtn = mkEl('button', { 'data-recent-open': m[2] });
      if (/data-recent-open="[^"]+" aria-disabled="true"/.test(body)) openBtn.setAttribute('aria-disabled', 'true');
      const liveTag = mkEl('span', { hidden: /data-recent-live-tag hidden/.test(body) });
      const archTag = mkEl('span', { hidden: /data-recent-archived-tag hidden/.test(body) });
      const unavailEl = mkEl('span', { hidden: /data-recent-unavail hidden/.test(body) });
      const retryBtn = mkEl('button', { hidden: /data-recent-retry="[^"]+" hidden/.test(body) });
      retryBtn.textContent = '暂时没连上 · 重试';
      const extM = body.match(/data-recent-ext href="([^"]+)"[^>]*?( hidden)?>([^<]+)<\/a>/);
      const extLink = extM ? mkEl('a', { href: extM[1], hidden: Boolean(extM[2]) }) : null;
      if (extLink) extLink.textContent = extM[3];
      const delBtn = mkEl('button', { 'data-recent-del': m[2] });
      row.querySelector = (sel) => ({
        '[data-recent-open]': openBtn,
        '[data-recent-live-tag]': liveTag,
        '[data-recent-archived-tag]': archTag,
        '[data-recent-unavail]': unavailEl,
        '[data-recent-retry]': retryBtn,
        '[data-recent-ext]': extLink,
        '[data-recent-del]': delBtn,
      }[sel] || null);
      parsedRows.push(row);
    }
  }

  let innerHtmlWrites = 0;
  let listHtml = '';
  const parent = { scrollTop: 0 };
  const input = {
    value: '', dataset: {}, listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
    focus() { panel.activeElement = input; },
  };
  const list = {
    parentElement: parent,
    listeners: {},
    get innerHTML() { return listHtml; },
    set innerHTML(v) { innerHtmlWrites++; listHtml = String(v); parseRowsFromHTML(listHtml); },
    insertAdjacentHTML(pos, html) { listHtml += html; },
    addEventListener(type, fn) { this.listeners[type] = fn; },
    querySelectorAll(sel) {
      if (sel === '[data-recent-row]') return parsedRows;
      if (sel === '[data-recent-del]') return parsedRows.map((r) => r.querySelector('[data-recent-del]'));
      return [];
    },
  };
  const more = { hidden: true, textContent: '', listeners: {}, addEventListener(t, f) { this.listeners[t] = f; } };
  const close = { listeners: {}, addEventListener(t, f) { this.listeners[t] = f; } };
  const classes = new Set();
  const nodes = { '[data-search-input]': input, '[data-search-list]': list, '[data-search-more]': more, '[data-search-close]': close };
  const el = {
    dataset: {}, innerHTML: '',
    classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c) },
    querySelector: (sel) => nodes[sel],
    contains: () => false,
  };
  const panel = {
    el, input, list, parent, more, close,
    activeElement: null,
    get writes() { return innerHtmlWrites; },
    get rows() { return parsedRows; },
  };
  return panel;
}

test('红队 8：Search.mount 空态渲染、索引加载中/失败不误标归档、到货原地 patch 零重建、写盘失败 toast 提示', async () => {
  const storage = memoryStorage();
  L.recordRecent(makeNews(1), { now: 100 }, storage);
  L.recordRecent(makePreviewBlog('codingnow'), { now: 200, previewOnly: true }, storage);
  L.recordRecent(makeNews(2, { url: 'javascript:alert(1)' }), { now: 300 }, storage);

  const panel = createInteractivePanel();
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const opened = [];
  const toasts = [];
  const api = Search.mount(panel.el, {
    storage,
    toast: (msg) => toasts.push(msg),
    openItem: (id, opts) => {
      // 验证打开时 panel 仍带 .on（不先调 close）
      opened.push({ id, opts, panelWasOn: panel.el.classList.contains('on') });
    },
    fetch: async () => {
      await gate;
      return {
        ok: true,
        json: async () => ({
          entries: [{ id: 'blog-codingnow:9', title: '仅预览博客 codingnow' }],
        }),
      };
    },
  });

  api.open();
  // 标题走 L.shClass -> sh-off；无 data-item-id / data-search-hit；加载中全部为 unknown
  assert.match(panel.list.innerHTML, /class="sh-off" data-recent-title>最近看过<\/h2>/);
  assert.match(panel.list.innerHTML, /（3\/50）/);
  assert.doesNotMatch(panel.list.innerHTML, /data-item-id=|data-search-hit=/);
  assert.equal(panel.rows.length, 3);
  assert.ok(panel.rows.every((r) => r.getAttribute('data-recent-state') === 'unknown'));
  assert.ok(panel.rows.every((r) => r.querySelector('[data-recent-archived-tag]').hidden === true));

  // 索引尚未到货时点击第一条即可按 id 打开，且先 openItem 后移除 .on
  const firstOpenBtn = panel.rows[0].querySelector('[data-recent-open]');
  panel.list.listeners.click({ target: { closest: (sel) => (sel === '[data-recent-open]' ? firstOpenBtn : null) } });
  assert.equal(opened.length, 1);
  assert.equal(opened[0].id, 'cna-world:2');
  assert.equal(opened[0].opts.fromSearch, true);
  assert.equal(opened[0].panelWasOn, true);
  assert.equal(panel.el.classList.contains('on'), false);

  // 回到面板，模拟用户已滚动且聚焦到第 2 行按钮，然后释放索引
  panel.el.classList.add('on');
  panel.parent.scrollTop = 180;
  const focusTarget = panel.rows[1].querySelector('[data-recent-open]');
  focusTarget.focus();
  const writesBefore = panel.writes;
  const rowsBefore = panel.rows.slice();

  release();
  await api.ready;

  // 原地 patch：innerHTML 写入次数 0 增量、行对象引用 100% 一致、scrollTop 与焦点零跳变！
  assert.equal(panel.writes, writesBefore, '索引到货绝不重建整个列表');
  assert.deepEqual(panel.rows, rowsBefore, '行节点必须原位复用');
  assert.equal(panel.parent.scrollTop, 180, '滚动条绝不归零');
  assert.equal(panel.activeElement, focusTarget, '焦点绝不被抢走');

  // 校验原地 patch 后的四态统一话术：cna-world:2 无安全 url -> archived + 链接不可用；blog-codingnow:9 在架 -> live + 仅预览 · 去原文；cna-world:1 归档带安全外链 -> archived + 本期已下架 · 打开原文
  assert.equal(panel.rows[0].getAttribute('data-recent-state'), 'archived');
  assert.equal(panel.rows[0].getAttribute('data-item-state'), 'off_shelf');
  assert.equal(panel.rows[0].querySelector('[data-recent-unavail]').hidden, false);
  assert.equal(panel.rows[0].querySelector('[data-recent-ext]'), null, '非法 javascript: URL 绝不生成外链元素');

  assert.equal(panel.rows[1].getAttribute('data-recent-state'), 'live');
  assert.equal(panel.rows[1].getAttribute('data-item-state'), 'preview_only');
  assert.equal(panel.rows[1].querySelector('[data-recent-archived-tag]').hidden, true);
  assert.equal(panel.rows[1].querySelector('[data-recent-ext]').hidden, false);
  assert.equal(panel.rows[1].querySelector('[data-recent-ext]').textContent, '仅预览 · 去原文');

  assert.equal(panel.rows[2].getAttribute('data-recent-state'), 'archived');
  assert.equal(panel.rows[2].getAttribute('data-item-state'), 'off_shelf');
  assert.equal(panel.rows[2].querySelector('[data-recent-archived-tag]').hidden, false);
  assert.equal(panel.rows[2].querySelector('[data-recent-ext]').hidden, false);
  assert.equal(panel.rows[2].querySelector('[data-recent-ext]').textContent, '本期已下架 · 打开原文');

  // 索引加载失败（503）绝不误标已下架，展示「暂时没连上 · 重试」
  const failPanel = createInteractivePanel();
  const failApi = Search.mount(failPanel.el, {
    storage,
    fetch: async () => ({ ok: false, status: 503 }),
  });
  failApi.open();
  await failApi.ready;
  assert.ok(failPanel.rows.every((r) => r.getAttribute('data-recent-state') === 'network_error'));
  assert.ok(failPanel.rows.every((r) => r.getAttribute('data-item-state') === 'network_error'));
  assert.ok(failPanel.rows.every((r) => r.querySelector('[data-recent-archived-tag]').hidden === true));
  assert.ok(failPanel.rows.every((r) => r.querySelector('[data-recent-retry]').hidden === false));

  // 写盘失败时删除与清空必须弹「没有保存成功」且保留列表
  const roErr = new Error('QuotaExceededError');
  const roStorage = memoryStorage({ [L.RECENT_KEY]: storage.getItem(L.RECENT_KEY) }, { throwOnSet: roErr });
  const roPanel = createInteractivePanel();
  const roToasts = [];
  const roApi = Search.mount(roPanel.el, {
    storage: roStorage,
    entries: [],
    toast: (m) => roToasts.push(m),
  });
  roApi.open();
  const delBtn = roPanel.rows[0].querySelector('[data-recent-del]');
  roPanel.list.listeners.click({ target: { closest: (sel) => (sel === '[data-recent-del]' ? delBtn : null) } });
  roPanel.list.listeners.click({ target: { closest: (sel) => (sel === '[data-recent-clear]' ? {} : null) } });
  assert.deepEqual(roToasts, ['没有保存成功', '没有保存成功']);
  assert.equal(roPanel.rows.length, 3, '写盘失败绝不得假装已删除或已清空');
});

'use strict';
// item:983 阅读体验三项修复回归单测（纯离线合成样本）：
// 1) 看片进度假满格修复（实测比例、0/NaN/未 ended 边界、跨域 iframe 仅打开过、历史旧值安全降级与不覆盖、已读分离）
// 2) 全文翻译博客「看原文」资格与拦截边界
// 3) 点「看原文」停在当前段（清洗/去重前原始文本槽号、列表按项计数、图/hr/财经表不占槽、锚点计算与回退）
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB_DIR = path.join(__dirname, '../web-v11');
const appJs = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
const VALID_REF = '0123456789abcdef0123456789abcdef';

function memoryStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem(k) { return store.has(k) ? store.get(k) : null; },
    setItem(k, v) { store.set(k, String(v)); },
    removeItem(k) { store.delete(k); },
    dump() { return Object.fromEntries(store.entries()); },
  };
}

function makeVideoItem(overrides = {}) {
  const b = overrides.blogger || {};
  return {
    id: overrides.id || 'yt-demo:1',
    kind: 'post',
    channel: null,
    source_id: overrides.source_id || 'yt-demo',
    source_name: overrides.source_name || 'Demo Video',
    title: overrides.title || '合成视频标题',
    summary: overrides.summary || '合成视频摘要',
    body: overrides.body || '合成视频说明',
    url: overrides.url || 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
    published_at: overrides.published_at || '2026-12-25T08:00:00Z',
    lang: 'zh',
    translated: false,
    blogger: {
      platform: 'youtube',
      handle: 'demo',
      display_name: 'Demo Video',
      media: [{
        type: 'youtube',
        url: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
        preview_url: 'https://img.test/yt.svg',
        duration_ms: 1000000,
      }],
      ...b,
    },
  };
}

function makeBlogPost(overrides = {}) {
  const b = overrides.blogger || {};
  return {
    id: overrides.id || 'blog-construction-physics:1',
    kind: 'post',
    channel: null,
    source_id: overrides.source_id || 'blog-construction-physics',
    source_name: overrides.source_name || 'Construction Physics',
    chinese_release: true,
    lang: 'zh',
    translated: true,
    title: overrides.title || '为何建筑业生产率长期停滞',
    summary: overrides.summary || '基于长期实证数据的深度梳理。',
    body: overrides.body !== undefined ? overrides.body : '第一段完整中文正文。\n\n第二段完整中文正文。',
    blocks: overrides.blocks !== undefined ? overrides.blocks : [
      {type: 'p', text: '第一段完整中文正文。'},
      {type: 'p', text: '第二段完整中文正文。'},
    ],
    orig_ref: overrides.orig_ref !== undefined ? overrides.orig_ref : VALID_REF,
    orig_eligible: overrides.orig_eligible,
    subscription_preview: overrides.subscription_preview,
    preview_policy: overrides.preview_policy,
    url: overrides.url || 'https://www.construction-physics.com/p/productivity',
    published_at: overrides.published_at || '2026-12-25T08:00:00Z',
    blogger: {
      platform: 'blog',
      handle: 'construction-physics',
      display_name: 'Construction Physics',
      media: [],
      ...b,
    },
  };
}

test('983-1A computeVideoWatchPct 严格按实测比例：5/1000s 不垫高、0/NaN/未知时长不 coerce 100%、未 ended 不取整 100%', () => {
  // 5/1000s -> 1%（严禁垫高到 15%）
  assert.equal(L.computeVideoWatchPct(5, 1000), 1);
  assert.equal(L.computeVideoWatchPct(50, 1000), 5);
  assert.equal(L.computeVideoWatchPct(500, 1000), 50);

  // 0 / 负值 / NaN / Infinity / 未知时长 -> 0，严禁 coerce 成 100%
  for (const [cur, dur] of [
    [0, 1000],
    [-5, 1000],
    [NaN, 1000],
    [Infinity, 1000],
    [10, 0],
    [10, -100],
    [10, NaN],
    [10, Infinity],
    [undefined, undefined],
    [null, null],
  ]) {
    assert.equal(L.computeVideoWatchPct(cur, dur), 0, `expected 0 for cur=${cur}, dur=${dur}`);
    assert.equal(L.computeVideoWatchPct(cur, dur, {ended: true}), (Number.isFinite(Number(dur)) && Number(dur) > 0) ? 100 : 0);
  }

  // 最后一秒未 ended 严禁取整为 100%，仅 ended 事件记 100%
  assert.equal(L.computeVideoWatchPct(99.6, 100, {ended: false}), 99);
  assert.equal(L.computeVideoWatchPct(999.4, 1000, {ended: false}), 99);
  assert.equal(L.computeVideoWatchPct(1000, 1000, {ended: false}), 99);
  assert.equal(L.computeVideoWatchPct(999.4, 1000, {ended: true}), 100);
  assert.equal(L.computeVideoWatchPct(1000, 1000, {ended: true}), 100);
});

test('983-1B 观看进度存储：不 coerce 非法值、opened 不画红条、历史旧值安全降级且不清空、不以旧 100% 覆盖新进度', () => {
  const st = memoryStorage();
  // 非法值 0 / NaN / undefined / null / -1 / Infinity 绝不写入或 coerce 成 100%
  for (const bad of [0, NaN, undefined, null, -1, Infinity, '']) {
    L.saveVideoWatchProgress('v:bad', bad, st);
  }
  assert.equal(L.loadVideoWatchMap(st)['v:bad'], undefined);

  // 跨域 iframe 仅记 opened，不写 pct: 100，不画进度红条，也不附带文章 read 类
  L.saveVideoOpened('yt:1', st);
  const rawAfterOpen = JSON.parse(st.getItem(L.VIDEO_WATCH_KEY));
  assert.equal(rawAfterOpen['yt:1'].status, 'opened');
  assert.equal(rawAfterOpen['yt:1'].pct, undefined);
  const loadedOpen = L.loadVideoWatchMap(st)['yt:1'];
  assert.deepEqual(L.resolveVideoWatchState(loadedOpen), {opened: true, showBar: false, pct: 0, state: 'opened'});
  const ytHtml = L.videoGridCardHTML(makeVideoItem({id: 'yt:1'}), {watch: loadedOpen});
  assert.match(ytHtml, /bl-vid-tile is-watched/);
  assert.doesNotMatch(ytHtml, /bl-vid-tile is-watched read/);
  assert.match(ytHtml, /data-watch-state="opened"/);
  assert.match(ytHtml, /data-watch-opened>打开过</);
  assert.doesNotMatch(ytHtml, /bl-vid-prog/);

  // 历史已存旧值（无 status 字段的旧 100%）：安全降级为 opened 显示、不清空旧历史、也不用旧 100% 覆盖新进度
  const legacyStorage = memoryStorage({
    [L.VIDEO_WATCH_KEY]: JSON.stringify({
      'yt:old-fake': {pct: 100, ts: 1000},
      'v:replay': {pct: 100, ts: 2000},
    }),
  });
  const legacyMap = L.loadVideoWatchMap(legacyStorage);
  assert.equal(legacyMap['yt:old-fake'].status, 'legacy');
  assert.deepEqual(L.resolveVideoWatchState(legacyMap['yt:old-fake']), {opened: true, showBar: false, pct: 0, state: 'opened'});
  const legacyTile = L.videoGridCardHTML(makeVideoItem({id: 'yt:old-fake'}), {watch: legacyMap['yt:old-fake']});
  assert.doesNotMatch(legacyTile, /bl-vid-prog/, '历史旧 100% 安全降级后不得画虚假红条');
  assert.match(legacyTile, /data-watch-opened>打开过</);

  // 对历史旧 100% 条目写入新实测 12%：必须落盘为 12%（绝不被旧 100% 覆盖），同时保留另一条旧历史不清空
  L.saveVideoWatchProgress('v:replay', 12, legacyStorage);
  const afterReplay = L.loadVideoWatchMap(legacyStorage);
  assert.equal(afterReplay['v:replay'].status, 'progress');
  assert.equal(afterReplay['v:replay'].pct, 12);
  assert.equal(afterReplay['yt:old-fake'].status, 'legacy', '其他历史旧记录必须保留不清空');
  assert.equal(afterReplay['yt:old-fake'].pct, 100);

  // 再次打开已实测进度的视频：saveVideoOpened 不得降级已实测进度
  L.saveVideoOpened('v:replay', legacyStorage);
  assert.equal(L.loadVideoWatchMap(legacyStorage)['v:replay'].pct, 12);
  assert.equal(L.loadVideoWatchMap(legacyStorage)['v:replay'].status, 'progress');

  // 静态契约：openItem 不再写 100%，zoomGo 不耦合 setRead，双播放位均走 bindNativeVideoProgress
  assert.doesNotMatch(appJs, /if \(L\.isVideoPost\(it\)\) markVideoWatched\(id, 100\)/);
  assert.doesNotMatch(appJs, /setRead\(zoom\.itemId\)/);
  assert.match(appJs, /function bindNativeVideoProgress\(/);
});

test('983-2 全文翻译博客「看原文」资格消费与全量拦截边界', () => {
  // 合规 full_translate 博客（orig_eligible === true + 非预览 + 合法 32 位 orig_ref）-> 放行并渲染按钮
  const cp = makeBlogPost({orig_eligible: true});
  assert.equal(L.itemOrigRef(cp), VALID_REF);
  assert.equal(L.hasArticleOriginal(cp, L.display(cp)), true);
  const cpHtml = L.postDetailHTML(cp);
  assert.match(cpHtml, /data-art-orig/);
  assert.match(cpHtml, new RegExp(`data-art-orig-box data-orig-ref="${VALID_REF}"`));

  // 普通预览博客（缺 orig_eligible）、伪造非布尔 orig_eligible、付费降级摘要、preview_policy、
  // 四家仅预览博客、无正文预览博客、YouTube、非法 orig_ref -> 全部严格拦截
  const blockedCases = [
    ['普通博客缺 orig_eligible', makeBlogPost({orig_eligible: undefined})],
    ['伪造 orig_eligible=false', makeBlogPost({orig_eligible: false})],
    ['伪造字符串 orig_eligible="true"', makeBlogPost({orig_eligible: 'true'})],
    ['伪造数字 orig_eligible=1', makeBlogPost({orig_eligible: 1})],
    ['付费降级 subscription_preview=true', makeBlogPost({orig_eligible: true, subscription_preview: true})],
    ['带 preview_policy', makeBlogPost({orig_eligible: true, preview_policy: 'title_only'})],
    ['PREVIEW_BLOGS 名单账号伪造资格', makeBlogPost({
      id: 'blog-sean-goedecke:1', source_id: 'blog-sean-goedecke', orig_eligible: true,
      blogger: {platform: 'blog', handle: 'sean-goedecke', display_name: 'Sean Goedecke', media: []},
    })],
    ['无正文空块博客伪造资格', makeBlogPost({orig_eligible: true, body: '', blocks: []})],
    ['YouTube 伪造资格与引用', makeBlogPost({
      id: 'yt-demo:9', orig_eligible: true,
      blogger: {platform: 'youtube', handle: 'demo', display_name: 'YT', media: []},
    })],
    ['非法 orig_ref（路径穿越）', makeBlogPost({orig_eligible: true, orig_ref: '../meta.json'})],
    ['非法 orig_ref（大写）', makeBlogPost({orig_eligible: true, orig_ref: 'A'.repeat(32)})],
    ['非法 orig_ref（缺位）', makeBlogPost({orig_eligible: true, orig_ref: '0'.repeat(31)})],
  ];
  for (const [label, item] of blockedCases) {
    assert.equal(L.itemOrigRef(item), '', `${label}: itemOrigRef 必须拦截`);
    assert.equal(L.hasArticleOriginal(item, L.display(item)), false, `${label}: hasArticleOriginal 必须为 false`);
  }
});

test('983-3A 原始文本槽号在清洗/插图/去重前标注：列表按项计数，图/hr/财经表不占槽，清洗后下标不漂移', () => {
  const title = '半导体供应链深度观察';
  const financeTable = {
    caption: '季度数据',
    columns: ['项目', '数值'],
    rows: [[{text: '营收', header: true}, {text: '100', header: false}]],
    note: '合成数据',
  };
  const rawBlocks = [
    {type: 'p', text: '世界'},                                 // slot 0 -> 清洗丢弃（面包屑）
    {type: 'h', level: 1, text: title},                        // slot 1 -> 清洗丢弃（重复标题）
    {type: 'p', text: '↓ 下载图片'},                            // slot 2 -> 清洗丢弃（噪音行）
    {type: 'img', src: 'https://img.test/a.png', alt: ''},     // 不占槽
    {type: 'img', src: 'https://img.test/a.png', alt: '配图'},  // 不占槽（相邻重复去重）
    {type: 'p', text: '第一段保留的正式中文内容，足够长不会被当作短噪音误杀。'}, // slot 3
    {type: 'hr'},                                              // 不占槽
    {type: 'ul', items: ['列表项一', '列表项二', '列表项三']},      // slot 4, 5, 6
    {type: 'quote', text: '核心引语内容'},                       // slot 7
    {type: 'pre', text: 'echo 1'},                             // slot 8（普通代码块占槽）
    {type: 'pre', text: '表文本', table: financeTable},          // financeTables=true 时不占槽
    {type: 'p', text: '末尾保留段内容，继续验证槽位精确对齐。'},    // slot 9（financeTables=true）或 10（false）
  ];

  // 1) 普通外文翻译长文（financeTables=false）：总槽数与 countBlockTextSlots 一致
  const annotated = L.annotateBlockTextSlots(rawBlocks, {financeTables: false});
  assert.equal(rawBlocks[0]._origSlot, undefined, '不就地污染原始 blocks');
  assert.equal(L.countBlockTextSlots(rawBlocks), 11);
  const cleaned = L.prepareDisplayBlocks(annotated, {title, summary: ''});
  const html = L.blocksHTML(cleaned, false, false);
  // slot 0/1/2 被清洗掉，保留的首段仍准确持有 slot 3
  assert.doesNotMatch(html, /data-orig-slot="0"/);
  assert.doesNotMatch(html, /data-orig-slot="1"/);
  assert.doesNotMatch(html, /data-orig-slot="2"/);
  assert.match(html, /<p class="b-p" data-orig-slot="3">第一段保留/);
  assert.match(html, /<li data-orig-slot="4">列表项一<\/li><li data-orig-slot="5">列表项二<\/li><li data-orig-slot="6">列表项三<\/li>/);
  assert.match(html, /<blockquote class="b-q" data-orig-slot="7">核心引语内容<\/blockquote>/);
  assert.match(html, /<div class="b-code" data-code-block data-orig-slot="8">/);
  assert.match(html, /<p class="b-p" data-orig-slot="10">末尾保留段/);
  // 图和 hr 绝不带 data-orig-slot
  assert.doesNotMatch(html, /<figure[^>]*data-orig-slot/);
  assert.doesNotMatch(html, /<hr[^>]*data-orig-slot/);

  // 2) 财经表模式（financeTables=true）：有效财经表不占槽，不带 data-orig-slot
  const annotatedFin = L.annotateBlockTextSlots(rawBlocks, {financeTables: true});
  const htmlFin = L.blocksHTML(L.prepareDisplayBlocks(annotatedFin, {title, summary: ''}), false, true);
  assert.doesNotMatch(htmlFin, /<figure class="b-table"[^>]*data-orig-slot/);
  assert.match(htmlFin, /<p class="b-p" data-orig-slot="9">末尾保留段/);

  // 3) 博主长文 postDetailHTML 在去掉重复首块标题前标注槽号，确保后续段落仍与 payload.texts 精确对齐
  const blogWithDupHead = makeBlogPost({
    orig_eligible: true,
    title: '完整博客标题',
    blocks: [
      {type: 'h', level: 1, text: '完整博客标题'}, // slot 0（postDetailHTML 会切掉）
      {type: 'img', src: 'https://img.test/hero.png', alt: ''}, // 不占槽
      {type: 'p', text: '博客正文首段内容，用于验证切掉首标题后槽号依然是 1。'}, // slot 1
      {type: 'ol', items: ['步骤一', '步骤二']}, // slot 2, 3
    ],
  });
  const blogHtml = L.postDetailHTML(blogWithDupHead);
  assert.match(blogHtml, /<p class="b-p" data-orig-slot="1">博客正文首段/);
  assert.match(blogHtml, /<li data-orig-slot="2">步骤一<\/li><li data-orig-slot="3">步骤二<\/li>/);
  const origModel = L.buildOrigRenderModel({
    v: 1,
    id: blogWithDupHead.id,
    title: 'Full Blog Title',
    texts: ['Full Blog Title', 'First English paragraph.', 'Step 1', 'Step 2'],
  }, blogWithDupHead);
  assert.equal(origModel.ok, true);
  assert.equal(origModel.mode, 'texts');
  assert.deepEqual(origModel.blocks.map(b => b.slot), [0, 1, 2]);
});

test('983-3B findFirstVisibleSlotAnchor 与 calcOrigSlotScrollTop 边界与安全回退', () => {
  // 命中首个 bottom > bodyTop + minVisiblePx 的有效槽，跳过负槽/非法槽/零高块
  const anchor = L.findFirstVisibleSlotAnchor([
    {slot: 0, top: -220, bottom: -40, height: 180},
    {slot: -1, top: 10, bottom: 80, height: 70},
    {slot: 1, top: 10, bottom: 10, height: 0},
    {slot: 2, top: 32, bottom: 160, height: 128},
    {slot: 3, top: 170, bottom: 260, height: 90},
  ], 50);
  assert.deepEqual(anchor, {slot: 2, offsetPx: -18});
  assert.equal(L.findFirstVisibleSlotAnchor([], 50), null);
  assert.equal(L.findFirstVisibleSlotAnchor([{slot: 0, top: -100, bottom: 50, height: 150}], 50), null);

  // offsetPx < 0（当前段已滚掉半截）-> 对齐到原文段首留白 12px
  assert.equal(L.calcOrigSlotScrollTop({
    scrollTop: 0, bodyTop: 48, bodyHeight: 700, targetTop: 648, maxScroll: 1200, offsetPx: -80,
  }), 588);
  // 正偏移保持原相对位置（并在高视口下限制在上半屏内）
  assert.equal(L.calcOrigSlotScrollTop({
    scrollTop: 0, bodyTop: 48, bodyHeight: 700, targetTop: 648, maxScroll: 1200, offsetPx: 24,
  }), 576);
  // 钳位在 [0, maxScroll]
  assert.equal(L.calcOrigSlotScrollTop({
    scrollTop: 0, bodyTop: 48, bodyHeight: 700, targetTop: 2000, maxScroll: 900, offsetPx: 10,
  }), 900);
  assert.equal(L.calcOrigSlotScrollTop({
    scrollTop: 0, bodyTop: 48, bodyHeight: 700, targetTop: 40, maxScroll: 900, offsetPx: 50,
  }), 0);
  // 非法输入返回 null（安全回退）
  assert.equal(L.calcOrigSlotScrollTop({scrollTop: NaN, bodyTop: 0, targetTop: 100}), null);
});

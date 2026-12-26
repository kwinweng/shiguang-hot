'use strict';
// item:1041 PR-1：拾光资讯简报页二合一（砍本轮导读，保留每日简报 + 我有 5 分钟上下合页）Node 契约与回归单测。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const Brief = require(path.join(WEB, 'features/brief.js'));
const QW = require(path.join(WEB, 'features/quick_watch.js'));

const SAMPLE_INDEX = {
  schema: 'rebang.brief-index/1',
  timezone: 'Asia/Shanghai',
  today: '2026-12-26',
  latest_date: '2026-12-26',
  degraded: false,
  dates: [
    { date: '2026-12-26', has_data: true, generated_at: '2026-12-26T06:08:00+08:00', short_lead: '今日导语', blogger_count: 2, channel_count: 1, read_minutes: 2 },
    { date: '2026-12-25', has_data: true, generated_at: '2026-12-25T06:08:00+08:00', short_lead: '昨日导语', blogger_count: 2, channel_count: 1, read_minutes: 2 },
  ],
  latest: { date: '2026-12-26', generated_at: '2026-12-26T06:08:00+08:00', short_lead: '今日导语', blogger_count: 2, channel_count: 1, read_minutes: 2 },
};

const SAMPLE_DOC = {
  schema: 'rebang.brief/1',
  date: '2026-12-26',
  timezone: 'Asia/Shanghai',
  generated_at: '2026-12-26T06:08:00+08:00',
  model: 'deepseek-flash',
  read_minutes: 2,
  short_lead: '今日导语',
  overview: '今日总览第一句。今日总览第二句。',
  groups: [
    {
      id: 'ai',
      name: 'AI 工程',
      items: [{
        item_id: 'blog-a:1',
        source_type: 'blogger',
        author: '林知行',
        platform: '博客',
        platform_id: 'blog',
        published_at: '2026-12-26T05:10:00+08:00',
        title_zh: '本地工具实测',
        summary_zh: '简洁中文摘要。',
        url: 'https://example.test/p/1',
      }],
    },
  ],
  channels: [
    {
      item_id: 'cna:1',
      source_type: 'channel',
      channel: '时事',
      author: 'CNA',
      source_name: 'CNA',
      platform: '时事',
      published_at: '2026-12-26T04:20:00+08:00',
      title_zh: '频道要闻示例',
      summary_zh: '频道要闻摘要。',
      url: 'https://example.test/n/1',
    },
  ],
};

test('item:1041 PR-1 静态契约：移除三段切换与全部前端「本轮导读」入口/拉取，保留交叉提及与瑞士直角样式', () => {
  const indexHtml = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
  const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
  const appCss = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
  const briefJs = fs.readFileSync(path.join(WEB, 'features/brief.js'), 'utf8');
  const qwJs = fs.readFileSync(path.join(WEB, 'features/quick_watch.js'), 'utf8');
  const designMd = fs.readFileSync(path.join(ROOT, 'docs/DESIGN.md'), 'utf8');

  // 频道页与简报页不得残留旧堆叠容器或三段切换/本轮导读前端入口
  for (const retired of [
    'sgBriefHost', 'sgBriefBlock', 'sgRoundBlock', 'sgFiveMinBlock',
    'readerGuideList', 'qwEmptySwitch', 'qwDesktopHost',
    'briefSubTabs', 'briefRoundPanel', 'briefRoundTabCnt', 'loadRoundGuide',
  ]) {
    assert.ok(!indexHtml.includes(retired), `index.html 不得残留 ${retired}`);
    assert.ok(!appJs.includes(retired), `app.js 不得残留 ${retired}`);
    assert.ok(!briefJs.includes(retired), `brief.js 不得残留 ${retired}`);
  }
  // 前端页面与脚本零可见「本轮导读」文案与 round.json 拉取
  assert.doesNotMatch(indexHtml, /本轮导读/);
  assert.doesNotMatch(briefJs, /本轮导读/);
  assert.doesNotMatch(appJs, /getJSON\(['"]round\.json['"]/);
  // 保留交叉提及与简报缓存
  assert.match(appJs, /ensureCrossMentions/);
  assert.match(appJs, /loadGuideBrief/);
  // 桌面空态保留极简入口与「前往简报」按钮
  assert.match(indexHtml, /id="btnStartReading"[^>]*>开始读第一篇 →</);
  assert.match(indexHtml, /id="btnGoBrief"[^>]*>前往「简报」看早报与 5 分钟短读 →</);
  assert.match(appJs, /#btnGoBrief[\s\S]*openBrief\(\)/);
  // 样式满足 3px 分栏线、0 圆角、≥44px 触控热区
  assert.match(appCss, /\.brief-five-section\{[^}]*border-top:3px solid var\(--rule\)/);
  assert.match(appCss, /\.brief-jump-five\{[^}]*min-height:44px[^}]*border-radius:0/);
  assert.match(appCss, /\.qw-start-btn\{[^}]*min-height:44px[^}]*border-radius:0/);
  // 严禁正则 lookbehind（Safari <16.4 兼容）
  assert.doesNotMatch(briefJs, /\(\?<[=!]/);
  assert.doesNotMatch(qwJs, /\(\?<[=!]/);
  // DESIGN.md 同步记录二合一上下合页与零可见「本轮导读」入口
  assert.match(designMd, /二合一上下合页/);
  assert.match(designMd, /我有 5 分钟/);
});

test('item:1041 PR-1：合页渲染（上每日简报 + 下折叠我有 5 分钟 + 页内跳转），往期隐藏 5 分钟，零本轮导读文案', () => {
  // 1) 当日合页：含日期条、顶部跳转「5 分钟读什么 ↓」、黑底总览、下半段折叠待启动「我有 5 分钟」
  const latestHtml = Brief.briefHTML(SAMPLE_INDEX, SAMPLE_DOC, '2026-12-26');
  assert.doesNotMatch(latestHtml, /本轮导读|briefSubTabs|briefRoundPanel/);
  assert.match(latestHtml, /id="briefDates"/);
  assert.match(latestHtml, /id="briefJumpFive"[^>]*data-brief-jump="briefFiveSection"[^>]*>5 分钟读什么 ↓</);
  assert.match(latestHtml, /class="overview-card"/);
  assert.match(latestHtml, /id="briefFiveSection"/);
  assert.match(latestHtml, /按当前在架未读挑选/);
  assert.match(latestHtml, /data-qw-budget="5"/);
  assert.match(latestHtml, /data-qw-budget="10"/);
  assert.match(latestHtml, /data-qw-start[^>]*>开始挑选</);
  assert.match(latestHtml, /data-qw-standby/);
  assert.doesNotMatch(latestHtml, /data-qw-list/);

  // 2) 往期日期（2026-12-25 !== latest_date 2026-12-26）：隐藏「我有 5 分钟」与顶部跳转入口
  const pastDoc = { ...SAMPLE_DOC, date: '2026-12-25' };
  const pastHtml = Brief.briefHTML(SAMPLE_INDEX, pastDoc, '2026-12-25');
  assert.equal(Brief.isPastBriefDate(SAMPLE_INDEX, '2026-12-25'), true);
  assert.equal(Brief.isPastBriefDate(SAMPLE_INDEX, '2026-12-26'), false);
  assert.match(pastHtml, /data-brief-past="1"/);
  assert.match(pastHtml, /id="briefDates"/);
  assert.doesNotMatch(pastHtml, /id="briefFiveSection"/);
  assert.doesNotMatch(pastHtml, /id="briefJumpFive"/);
  assert.doesNotMatch(pastHtml, /本轮导读/);

  // 3) 历史 round 状态优雅回退到 daily，不抛错
  assert.equal(Brief.normalizeBriefTab('round'), 'daily');
  assert.equal(Brief.normalizeBriefTab('five'), 'daily');
});

test('item:1041 PR-1：冷启动、切换日期与旧 round 状态严格 0 次触发索引加载，仅点击开始挑选按需触发', async () => {
  let fiveIndexCalls = 0;
  let startActions = 0;
  let clickHandler = null;
  const el = {
    innerHTML: '',
    classList: { contains: () => true },
    addEventListener(type, fn) { if (type === 'click') clickHandler = fn; },
    querySelector: () => null,
  };
  const api = Brief.mount(el, {
    fetch: async (url) => ({
      ok: true,
      json: async () => (url.includes('index.json') ? SAMPLE_INDEX : { ...SAMPLE_DOC, date: url.includes('2026-12-25') ? '2026-12-25' : '2026-12-26' }),
    }),
    getFiveMinState: () => ({ started: false, budget: 5, loading: false, loadFailed: false, hasBriefContext: true, pack: null }),
    ensureFiveMinIndex: () => { fiveIndexCalls++; },
    handleFiveMinAction: async (ev) => {
      if (ev.target.closest('[data-qw-start]')) {
        startActions++;
        fiveIndexCalls++;
      }
    },
  });
  await api.ready;
  await api.open();
  assert.equal(fiveIndexCalls, 0);

  // 切换往期日期与切回当日均严格 0 次索引加载
  await api.open('2026-12-25', { updateHash: true });
  assert.equal(fiveIndexCalls, 0);
  await api.open('2026-12-26', { updateHash: true });
  assert.equal(fiveIndexCalls, 0);

  // 兼容旧 setSubTab('round') / setSubTab('five') 调用：仍严格 0 次索引加载
  api.setSubTab('round');
  api.setSubTab('five');
  assert.equal(fiveIndexCalls, 0);

  // 仅当用户主动点击「开始挑选」才触发按需加载
  const startBtn = { hasAttribute: (k) => k === 'data-qw-start' };
  await clickHandler({
    target: {
      closest: (sel) => (sel.includes('data-qw-start') ? startBtn : null),
    },
  });
  assert.equal(startActions, 1);
  assert.equal(fiveIndexCalls, 1);
});

test('item:1041 PR-1：去重硬红线 — buildFiveMinPack 严格排除 allBriefItems(doc) 与 readIds，绝不返回已读或重样', () => {
  const entries = [
    { id: 'blog-a:1', kind: 'post', channel: null, source_id: 'blog-a', source_name: '林知行', title: '当期简报博主条', summary: '当期简报博主摘要', lang: 'zh', translated: false, word_count: 400, published_at: '2026-12-26T10:00:00+08:00' },
    { id: 'cna:1', kind: 'news', channel: 'current', source_id: 'cna', source_name: 'CNA', title: '当期简报频道条', summary: '当期简报频道摘要', lang: 'zh', translated: false, word_count: 400, published_at: '2026-12-26T09:50:00+08:00' },
    { id: 'fin:read-1', kind: 'news', channel: 'finance', source_id: 'fin', source_name: '财经', title: '主列表已读条', summary: '主列表已读摘要', lang: 'zh', translated: false, word_count: 360, published_at: '2026-12-26T09:40:00+08:00' },
    { id: 'tech:unread-1', kind: 'news', channel: 'tech-ai', source_id: 'mit', source_name: 'MIT', title: '未读补充一条', summary: '未读补充一条中文摘要', lang: 'zh', translated: false, word_count: 400, published_at: '2026-12-26T09:30:00+08:00' },
    { id: 'tools:unread-2', kind: 'news', channel: 'tools', source_id: 'cna-world', source_name: 'CNA', title: '未读补充二条', summary: '未读补充二条中文摘要', lang: 'zh', translated: false, word_count: 400, published_at: '2026-12-26T09:20:00+08:00' },
  ];
  const briefIds = Brief.allBriefItems(SAMPLE_DOC).map((x) => x.item_id);
  const readIds = new Set(['fin:read-1']);

  const pack = QW.buildFiveMinPack(entries, { budget: 5, readIds, excludeIds: briefIds, batch: 0 });
  const pickedIds = pack.items.map((x) => x.id);
  assert.deepEqual(pickedIds, ['tech:unread-1', 'tools:unread-2']);
  assert.ok(pack.items.every((x) => !x.isRead), '绝不返回 isRead=true 条目');
  assert.ok(pickedIds.every((id) => !briefIds.includes(id)), '与当期简报严格 0 重合');
  assert.ok(pickedIds.every((id) => !readIds.has(id)), '与主已读集合严格 0 重合');

  // 全部非简报条目均已读 -> 返回空包并展示诚实空态，绝不拿已读或简报条目充数
  const allRead = new Set(['fin:read-1', 'tech:unread-1', 'tools:unread-2']);
  const emptyPack = QW.buildFiveMinPack(entries, { budget: 5, readIds: allRead, excludeIds: briefIds, batch: 0 });
  assert.deepEqual(emptyPack.items, []);
  assert.equal(emptyPack.totalBatches, 0);
  const emptyHtml = QW.desktopPackHTML({
    started: true,
    budget: 5,
    loading: false,
    loadFailed: false,
    hasBriefContext: true,
    pack: emptyPack,
  }, { standbyMode: true });
  assert.match(emptyHtml, /data-qw-empty/);
  assert.match(emptyHtml, /这期简报之外暂无符合当前预算的未读条目/);
});

test('item:1041 PR-1：从每日简报或 5 分钟打开详情返回时精准恢复滚动位置与焦点，旧 round 快照优雅兜底', async () => {
  let focusedId = null;
  const makeCard = (attrName, val, top) => ({
    dataset: { [attrName]: val },
    getBoundingClientRect: () => ({ top }),
    focus: () => { focusedId = val; },
  });
  const dailyCard = makeCard('briefItem', 'blog-a:1', 310);
  const fiveCard = makeCard('qwItemId', 'tech:unread-1', 640);
  const sub = {
    scrollTop: 0,
    scrollHeight: 2000,
    clientHeight: 700,
    getBoundingClientRect: () => ({ top: 20 }),
    querySelectorAll: (sel) => (sel === '[data-qw-item-id]' ? [fiveCard] : [dailyCard]),
  };
  const nodes = { '.brief-sub': sub };
  const api = Brief.mount({
    classList: { contains: () => true },
    addEventListener() {},
    querySelector: (sel) => nodes[sel] || null,
  }, {
    fetch: async (url) => ({ ok: true, json: async () => (url.includes('index.json') ? SAMPLE_INDEX : SAMPLE_DOC) }),
  });
  await api.ready;
  await api.open();

  // 1) 从「我有 5 分钟」返回：精准滚回原位并恢复焦点
  api.restore({ section: 'five', date: '2026-12-26', id: 'tech:unread-1', top: 500, y: 120 });
  assert.equal(sub.scrollTop, 500);
  assert.equal(focusedId, 'tech:unread-1');

  // 2) 从「每日简报」返回：精准滚回原位并恢复焦点
  sub.scrollTop = 0;
  api.restore({ date: '2026-12-26', id: 'blog-a:1', top: 100, y: 90 });
  assert.equal(sub.scrollTop, 200);
  assert.equal(focusedId, 'blog-a:1');

  // 3) 旧 round 快照：不抛错并优雅恢复到当前滚动位置
  sub.scrollTop = 0;
  api.restore({ tab: 'round', date: '2026-12-26', id: 'cna:1', top: 240, y: 80 });
  assert.equal(sub.scrollTop, 240);
});

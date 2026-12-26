'use strict';
// item:1006 全局布局优化 · 方案 A（清空频道首页简报堆叠 + 简报页顶栏三段信号线切换）Node 单测。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const Brief = require(path.join(WEB, 'features/brief.js'));
const RoundGuide = require(path.join(WEB, 'features/round_guide.js'));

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

const SAMPLE_ROUND = {
  schema: 'rebang.round/1',
  publication_id: 'pub-1006',
  blogger_revision: 'rev-1006',
  done_label: '本轮已看完',
  items: [
    { id: 'cna:1', kind: 'news', slot: 'channel', title: '频道新闻一', source: 'CNA', channel: 'current', channel_name: '时事' },
    { id: 'x-karpathy:own', kind: 'post', slot: 'blogger', title: '原创推文：实测新模型', source: 'Karpathy', platform: 'x', author_key: 'x:karpathy' },
    { id: 'x-karpathy:self', kind: 'post', slot: 'blogger', title: '@karpathy 补充一条自回复进展', source: 'Karpathy', platform: 'x', author_key: 'x:karpathy', reply_to: { handle: 'karpathy' } },
    { id: 'x-karpathy:rt', kind: 'post', slot: 'blogger', title: 'RT @other_dev 这是一条纯转推噪音', source: 'Karpathy', platform: 'x', author_key: 'x:karpathy' },
    { id: 'x-karpathy:reply-other', kind: 'post', slot: 'blogger', title: '@someone_else 纯他评噪音', source: 'Karpathy', platform: 'x', author_key: 'x:karpathy' },
    { id: 'x-karpathy:reply-meta', kind: 'post', slot: 'blogger', title: '已剥离前缀但 reply_to 指向他人的纯他评', source: 'Karpathy', platform: 'x', author_key: 'x:karpathy', reply_to: { handle: 'other_user' } },
  ],
};

test('item:1006 静态契约：频道页清空 #sgBriefHost 堆叠，桌面空态瘦身保留极简入口与 #btnGoBrief', () => {
  const indexHtml = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
  const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
  const appCss = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
  const briefJs = fs.readFileSync(path.join(WEB, 'features/brief.js'), 'utf8');
  const roundJs = fs.readFileSync(path.join(WEB, 'features/round_guide.js'), 'utf8');
  const designMd = fs.readFileSync(path.join(ROOT, 'docs/DESIGN.md'), 'utf8');

  // 频道页与桌面空态不再包含旧堆叠容器
  for (const retired of ['sgBriefHost', 'sgBriefBlock', 'sgRoundBlock', 'sgFiveMinBlock', 'readerGuideList', 'qwEmptySwitch', 'qwDesktopHost']) {
    assert.ok(!indexHtml.includes(retired), `index.html 不得残留 ${retired}`);
    assert.ok(!appJs.includes(retired), `app.js 不得残留 ${retired}`);
  }
  // 桌面空态保留极简入口与「前往简报」按钮
  assert.match(indexHtml, /id="btnStartReading"[^>]*>开始读第一篇 →</);
  assert.match(indexHtml, /id="btnGoBrief"[^>]*>前往「简报」看早报与本轮导读 →</);
  assert.match(appJs, /#btnGoBrief[\s\S]*openBrief\(\)/);
  // 简报页顶栏三段信号线样式满足 0 圆角、≥44px 触控热区、朱红信号指示线
  assert.match(appCss, /\.brief-stab\{[^}]*min-height:44px[^}]*border-radius:0/);
  assert.match(appCss, /\.brief-stab\.active::after\{[^}]*background:var\(--accent\)/);
  // 严禁正则 lookbehind（Safari <16.4 兼容）
  assert.doesNotMatch(briefJs, /\(\?<[=!]/);
  assert.doesNotMatch(roundJs, /\(\?<[=!]/);
  // DESIGN.md 同步记录纯净频道流 + 简报中心方案 A
  assert.match(designMd, /方案 A/);
  assert.match(designMd, /本轮导读/);
  assert.match(designMd, /我有 5 分钟/);
});

test('item:1006 方案 A：round_guide 严守 item:953 过滤 X 纯转推与纯他评，保留原创与自回复', () => {
  const filtered = RoundGuide.filterRoundDoc(SAMPLE_ROUND);
  assert.deepEqual(
    filtered.items.map((x) => x.id),
    ['cna:1', 'x-karpathy:own', 'x-karpathy:self'],
  );
  const prog = RoundGuide.roundProgress(SAMPLE_ROUND, new Set(['cna:1']));
  assert.deepEqual(prog, { total: 3, readCount: 1, done: false });

  // 通过 localItem 兜底也能拦下仅有本地 blogger 元数据的纯转推
  const localNoise = {
    'x-local:rt': {
      id: 'x-local:rt',
      kind: 'post',
      blogger: { platform: 'x', handle: 'demo', is_retweet: true },
    },
  };
  const docWithLocalNoise = {
    ...SAMPLE_ROUND,
    items: [
      SAMPLE_ROUND.items[0],
      { id: 'x-local:rt', kind: 'post', slot: 'blogger', title: '无 RT 前缀但 is_retweet=true', source: 'demo', platform: 'x', author_key: 'x:demo' },
    ],
  };
  const filtered2 = RoundGuide.filterRoundDoc(docWithLocalNoise, { localItem: (id) => localNoise[id] || null });
  assert.deepEqual(filtered2.items.map((x) => x.id), ['cna:1']);
});

test('item:1006 方案 A：briefHTML 三段切换正确渲染、日期条仅在每日简报显示、冷启动 0 索引请求', async () => {
  // 1) daily 子视图：含三段顶栏 + 实时本轮已读计数 + 近 7 天日期条
  const dailyHtml = Brief.briefHTML(SAMPLE_INDEX, SAMPLE_DOC, '2026-12-26', {
    activeTab: 'daily',
    roundDoc: SAMPLE_ROUND,
    roundReadSet: new Set(['cna:1']),
  });
  assert.match(dailyHtml, /id="briefSubTabs"/);
  assert.match(dailyHtml, /data-brief-tab="daily"[^>]*aria-selected="true"/);
  assert.match(dailyHtml, /id="briefRoundTabCnt">1\/3</);
  assert.match(dailyHtml, /id="briefDates"/);
  assert.match(dailyHtml, /overview-card/);

  // 2) round 子视图：隐藏日期条、展示过滤后的本轮导读与已读进度
  const roundHtml = Brief.briefHTML(SAMPLE_INDEX, SAMPLE_DOC, '2026-12-26', {
    activeTab: 'round',
    roundDoc: SAMPLE_ROUND,
    roundReadSet: new Set(['cna:1']),
  });
  assert.doesNotMatch(roundHtml, /id="briefDates"/);
  assert.match(roundHtml, /id="briefRoundPanel"/);
  assert.match(roundHtml, /已读 1\/3/);
  assert.doesNotMatch(roundHtml, /纯转推噪音|纯他评噪音|reply_to 指向他人/);
  assert.match(roundHtml, /原创推文：实测新模型/);

  // 3) five 子视图：隐藏日期条、渲染 #briefFivePanel
  const fiveHtml = Brief.briefHTML(SAMPLE_INDEX, SAMPLE_DOC, '2026-12-26', {
    activeTab: 'five',
    roundDoc: SAMPLE_ROUND,
    fiveMinState: { budget: 5, loading: true, loadFailed: false, pack: null },
  });
  assert.doesNotMatch(fiveHtml, /id="briefDates"/);
  assert.match(fiveHtml, /id="briefFivePanel"/);
  assert.match(fiveHtml, /data-qw-budget="5"/);
  assert.match(fiveHtml, /data-qw-budget="10"/);

  // 4) mount 冷启动（含 open 默认 daily 与切 round）严守 ensureFiveMinIndex 调用 === 0，切 five 才按需触发 1 次
  let fiveIndexCalls = 0;
  const el = {
    innerHTML: '',
    classList: { contains: () => true },
    addEventListener() {},
    querySelector: () => null,
  };
  const api = Brief.mount(el, {
    fetch: async (url) => ({ ok: true, json: async () => (url.includes('index.json') ? SAMPLE_INDEX : SAMPLE_DOC) }),
    getRoundDoc: () => SAMPLE_ROUND,
    getRoundReadSet: () => new Set(),
    getFiveMinState: () => ({ budget: 5, loading: false, loadFailed: false, pack: null }),
    ensureFiveMinIndex: () => { fiveIndexCalls++; },
  });
  await api.ready;
  await api.open();
  assert.equal(api.getSubTab(), 'daily');
  assert.equal(fiveIndexCalls, 0);

  api.setSubTab('round');
  assert.equal(api.getSubTab(), 'round');
  assert.equal(fiveIndexCalls, 0);

  api.setSubTab('five');
  assert.equal(api.getSubTab(), 'five');
  assert.equal(fiveIndexCalls, 1);
});

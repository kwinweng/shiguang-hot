'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { dirname, join } = require('node:path');

const root = join(dirname(__filename), '..');
const Brief = require(join(root, 'web-v11/features/brief.js'));

const SAMPLE_INDEX = {
  schema: 'rebang.brief-index/1',
  timezone: 'Asia/Shanghai',
  today: '2026-12-07',
  latest_date: '2026-12-07',
  degraded: false,
  dates: [
    { date: '2026-12-07', has_data: true, generated_at: '2026-12-07T06:08:00+08:00', short_lead: '今日导语示例', blogger_count: 8, channel_count: 3, read_minutes: 2 },
    { date: '2026-12-06', has_data: true, generated_at: '2026-12-06T06:06:00+08:00', short_lead: '昨日导语示例', blogger_count: 6, channel_count: 2, read_minutes: 2 },
    { date: '2026-12-05', has_data: false },
    { date: '2026-12-04', has_data: true, generated_at: '2026-12-04T06:05:00+08:00', short_lead: '12/4 导语', blogger_count: 6, channel_count: 2, read_minutes: 2 },
    { date: '2026-12-03', has_data: true, generated_at: '2026-12-03T06:05:00+08:00', short_lead: '12/3 导语', blogger_count: 6, channel_count: 2, read_minutes: 2 },
    { date: '2026-12-02', has_data: true, generated_at: '2026-12-02T06:05:00+08:00', short_lead: '12/2 导语', blogger_count: 6, channel_count: 2, read_minutes: 2 },
    { date: '2026-12-01', has_data: true, generated_at: '2026-12-01T06:05:00+08:00', short_lead: '12/1 导语', blogger_count: 6, channel_count: 2, read_minutes: 2 },
  ],
  latest: {
    date: '2026-12-07',
    generated_at: '2026-12-07T06:08:00+08:00',
    short_lead: '今日导语示例',
    blogger_count: 8,
    channel_count: 3,
    read_minutes: 2,
  },
};

const SAMPLE_DOC = {
  schema: 'rebang.brief/1',
  date: '2026-12-07',
  timezone: 'Asia/Shanghai',
  generated_at: '2026-12-07T06:08:00+08:00',
  model: 'deepseek-flash',
  read_minutes: 2,
  short_lead: '今日导语示例',
  overview: '第一句中文总览。第二句中文总览。第三句中文总览。',
  groups: [
    {
      id: 'ai',
      name: 'AI 与工程实践',
      items: [
        {
          item_id: 'blog-a:1',
          source_type: 'blogger',
          author: '林知行',
          platform: '博客',
          published_at: '2026-12-07T05:12:00+08:00',
          title_zh: '本地化摘要实测',
          summary_zh: '这是第一条中文要点总结。',
          url: 'https://example.test/posts/1',
        },
      ],
    },
  ],
  channels: [
    {
      item_id: 'tnews365:1001',
      source_type: 'channel',
      channel: '科技与 AI',
      author: '合成科技联播',
      source_name: '合成科技联播',
      platform: '科技与 AI',
      published_at: '2026-12-07T04:50:00+08:00',
      title_zh: '晶圆代工披露扩产节奏',
      summary_zh: '业内预计下半年供货趋稳。',
      url: 'https://example.test/news/1',
    },
  ],
};

test('parseBriefHash 正确解析 #/brief 与 #/brief/YYYY-MM-DD', () => {
  assert.deepEqual(Brief.parseBriefHash('#/brief'), { date: null });
  assert.deepEqual(Brief.parseBriefHash('#/brief/2026-12-06'), { date: '2026-12-06' });
  assert.equal(Brief.parseBriefHash('#/health'), null);
  assert.equal(Brief.parseBriefHash('#/brief/not-a-date'), null);
});

test('resolveDisplayDate 在今日缺档时自动回落最近一期并标记降级', () => {
  const degradedIndex = {
    ...SAMPLE_INDEX,
    latest_date: '2026-12-06',
    degraded: true,
    dates: SAMPLE_INDEX.dates.map((d) => (d.date === '2026-12-07' ? { date: d.date, has_data: false } : d)),
    latest: SAMPLE_INDEX.dates[1],
  };
  assert.deepEqual(Brief.resolveDisplayDate(degradedIndex, null), {
    date: '2026-12-06',
    degraded: true,
    unavailableRequested: false,
  });
  assert.deepEqual(Brief.resolveDisplayDate(degradedIndex, '2026-12-04'), {
    date: '2026-12-04',
    degraded: false,
    unavailableRequested: false,
  });
  assert.deepEqual(Brief.resolveDisplayDate(degradedIndex, '2026-12-05'), {
    date: '2026-12-06',
    degraded: false,
    unavailableRequested: true,
  });
});

test('entryHTML 与 briefHTML 正常态、降级态及防 XSS/危险 URL 校验', () => {
  const normal = Brief.entryHTML(SAMPLE_INDEX);
  assert.match(normal, /class="brief-entry"/);
  assert.match(normal, />2 分钟读完</);
  assert.match(normal, /订阅博主 8 条/);

  const degradedHtml = Brief.entryHTML({
    ...SAMPLE_INDEX,
    latest_date: '2026-12-06',
    degraded: true,
    latest: SAMPLE_INDEX.dates[1],
  });
  assert.match(degradedHtml, /brief-entry is-degraded/);
  assert.match(degradedHtml, /今日暂未生成/);
  assert.match(degradedHtml, />看上期</);

  assert.equal(Brief.isSafeUrl('https://example.test/a'), true);
  assert.equal(Brief.isSafeUrl('javascript:alert(1)'), false);

  const injectedDoc = {
    ...SAMPLE_DOC,
    overview: '<script>alert(1)</script>中文总览一。中文总览二。中文总览三。',
    groups: [
      {
        id: 'ai',
        name: '<b>主题</b>',
        items: [{ ...SAMPLE_DOC.groups[0].items[0], url: 'javascript:alert(1)' }],
      },
    ],
  };
  const rendered = Brief.briefHTML(SAMPLE_INDEX, injectedDoc, '2026-12-07', { degraded: false });
  assert.doesNotMatch(rendered, /<script>/);
  assert.doesNotMatch(rendered, /javascript:/);
  assert.match(rendered, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(rendered, /data-brief-date="2026-12-05" disabled/);
});

test('mount 支持静默降级（404 不报错）、openItem 优先调用与失效条目原链兜底', async () => {
  const slot = { innerHTML: '', hidden: true, querySelector: () => null };
  const handlers = {};
  const el = {
    innerHTML: '',
    classList: { contains: () => false },
    addEventListener(type, fn) { handlers[type] = fn; },
    querySelector: () => null,
  };

  // 1. 404 时静默隐藏入口卡
  const emptyApi = Brief.mount(el, {
    fetch: async () => ({ ok: false, status: 404 }),
    entrySlot: () => slot,
  });
  await emptyApi.ready;
  assert.equal(slot.hidden, true);
  assert.equal(slot.innerHTML, '');

  // 2. 正常加载并点击条目：优先调 openItem(id)，若站内缺失且有安全原链则提示兜底
  const opened = [];
  const toasts = [];
  const liveApi = Brief.mount(el, {
    fetch: async (url) => {
      if (url.includes('brief/index.json')) return { ok: true, json: async () => SAMPLE_INDEX };
      if (url.includes('brief/2026-12-07.json')) return { ok: true, json: async () => SAMPLE_DOC };
      return { ok: false, status: 404 };
    },
    entrySlot: () => slot,
    openItem: async (id, opts) => {
      opened.push({ id, opts });
      return id === 'blog-a:1';
    },
    toast: (msg) => toasts.push(msg),
    getIdIndex: async () => ({ 'blog-a:1': 'blogger/blog/all/page-1.json' }),
  });
  await liveApi.ready;
  assert.equal(slot.hidden, false);
  assert.match(slot.innerHTML, /每日简报/);

  await liveApi.open(null);
  assert.match(el.innerHTML, /AI 与工程实践/);
  assert.match(el.innerHTML, /频道要闻/);

  // 模拟点击站内存在的博主条目
  await handlers.click({
    target: {
      closest: (sel) => (sel === '[data-brief-item]' ? {
        getAttribute: (k) => (k === 'data-brief-item' ? 'blog-a:1' : 'https://example.test/posts/1'),
      } : null),
    },
  });
  assert.equal(opened.length, 1);
  assert.equal(opened[0].id, 'blog-a:1');
  assert.deepEqual(opened[0].opts.list, ['blog-a:1', 'tnews365:1001']);
  assert.equal(toasts.length, 0);

  // 模拟点击已超出站内期次的频道条目 -> 回退原链提示
  await handlers.click({
    target: {
      closest: (sel) => (sel === '[data-brief-item]' ? {
        getAttribute: (k) => (k === 'data-brief-item' ? 'tnews365:1001' : 'https://example.test/news/1'),
      } : null),
    },
  });
  assert.equal(opened.length, 2);
  assert.equal(opened[1].id, 'tnews365:1001');
  assert.match(toasts[0], /本期已下架 · 打开原文/);
});

const OLD_COPY = /站内详情|原链直达|补位|频道重点速览|独立紧凑列表|整点管线|避免漏看大事|优先取自你订阅|返回频道流|今日总览|✦|→/;

test('设计底线：简报正常态与空态不再出现旧文案，频道要闻没有编号', () => {
  const html = Brief.briefHTML(SAMPLE_INDEX, SAMPLE_DOC, '2026-12-07');
  assert.doesNotMatch(html, OLD_COPY);
  assert.doesNotMatch(html, /channel-num|channel-go|>01</);
  assert.match(html, /id="ovDateLabel"><span class="sr-only">2026年12月7日 · 星期一<\/span>/, '完整日期留给读屏');
  assert.match(html, /<span class="ov-day sh" aria-hidden="true">07<\/span>/, 'D 方案：数黑体 44 日号');
  assert.match(html, /每天早上更新，可回看最近 7 天/);
  assert.match(html, /data-brief-back>返回频道</);
  assert.doesNotMatch(Brief.briefHTML(SAMPLE_INDEX, null, null), OLD_COPY);
  assert.doesNotMatch(Brief.entryHTML(SAMPLE_INDEX), OLD_COPY);
  assert.doesNotMatch(Brief.entryHTML({ ...SAMPLE_INDEX, degraded: true, latest: SAMPLE_INDEX.dates[1] }), OLD_COPY);
});

test('设计底线：简报四态统一话术且危险 URL 不输出外链图标或协议', () => {
  const render = (hasLocal, url, extra = {}) => Brief.briefHTML(SAMPLE_INDEX, {
    ...SAMPLE_DOC,
    groups: [{ ...SAMPLE_DOC.groups[0], items: [{ ...SAMPLE_DOC.groups[0].items[0], url }] }],
    channels: [{ ...SAMPLE_DOC.channels[0], url }],
  }, '2026-12-07', { hasLocal: () => hasLocal, ...extra });
  assert.match(render(true, 'https://example.test/a'), /data-brief-state="in_site"><span>站内读</);
  assert.match(render(false, 'https://example.test/a'), /data-brief-state="off_shelf"><span>本期已下架 · 打开原文</);
  assert.match(render(true, 'https://example.test/a', { indexFailed: true }), /data-brief-state="network_error"><span>暂时没连上 · 重试</);
  assert.doesNotMatch(render(false, 'javascript:alert(1)'), /本期已下架 · 打开原文|javascript:/);
});

test('设计底线：没有条目的主题和空简报不留空卡', () => {
  const some = Brief.briefHTML(SAMPLE_INDEX, { ...SAMPLE_DOC, groups: [{ id: 'none', name: '空主题', items: [] }, { id: 'bad', name: '缺字段' }, ...SAMPLE_DOC.groups] }, '2026-12-07');
  assert.equal(some.match(/class="brief-cards"/g).length, 1);
  assert.doesNotMatch(some, /空主题|缺字段/);
  const none = Brief.briefHTML(SAMPLE_INDEX, { ...SAMPLE_DOC, groups: [], channels: [] }, '2026-12-07');
  assert.match(none, /overview-card/);
  assert.doesNotMatch(none, /brief-cards|channel-list|tier-head|overview-topics/);
});

test('主题按实际栏高限位，详情按同日首卡位置恢复，缺卡限幅', async () => {
  let click, snapshot;
  const rect = top => ({getBoundingClientRect: () => ({top})});
  const card = {...rect(220), dataset: {briefItem: 'blog-a:1'}, getAttribute: () => 'blog-a:1'};
  const sub = {...rect(20), scrollHeight: 1400, clientHeight: 600, scrollTop: 0,
    scrollTo({top}) { this.scrollTop = top; }, querySelectorAll: () => [card]};
  const nodes = {'.brief-sub': sub, '.brief-top': {getBoundingClientRect: () => ({bottom: 143})}, '#topic': rect(630)};
  const api = Brief.mount({
    classList: {contains: () => true}, addEventListener(_, fn) { click = fn; },
    querySelector: key => nodes[key],
  }, {
    fetch: async url => ({ok: true, json: async () => url.includes('index.json') ? SAMPLE_INDEX : SAMPLE_DOC}),
    openItem: async (_, opts) => { snapshot = opts.briefCard; return true; },
  });
  await api.ready;
  await api.open();
  const hit = (key, node) => click({target: {closest: selector => selector === key ? node : null}});
  await hit('[data-brief-jump]', {getAttribute: () => 'topic'});
  assert.equal(sub.scrollTop, 477);
  await hit('[data-brief-item]', card);
  assert.deepEqual(snapshot, {date: SAMPLE_INDEX.today, id: 'blog-a:1', y: 200, top: 477});
  card.getBoundingClientRect = () => ({top: 277});
  api.restore(snapshot);
  assert.equal(sub.scrollTop, 534);
  sub.querySelectorAll = () => [];
  sub.scrollHeight = 700;
  api.restore({...snapshot, date: '2026-12-06'});
  assert.equal(sub.scrollTop, 534);
  api.restore(snapshot);
  assert.equal(sub.scrollTop, 100);
});

test('v4 L2a：localItem 缺失（bloggers.items=[]）时 briefHTML 从 bloggerProfile 渲染真实头像与昵称', () => {
  const html = Brief.briefHTML(SAMPLE_INDEX, SAMPLE_DOC, '2026-12-07', {
    localItem: () => null,
    bloggerProfile: (item) => (item.item_id === 'blog-a:1' ? {
      platform: 'blog',
      handle: 'a',
      display_name: '工程博主真名',
      avatar: 'assets/blogger-a.png',
    } : null),
  });
  assert.match(html, /<img[^>]+class="bl-avatar"[^>]+src="assets\/blogger-a\.png"/);
  assert.doesNotMatch(html, /bl-letter/);
  assert.match(html, /<span class="author-name">工程博主真名<\/span>/);
});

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
  assert.match(normal, /2 分钟速览 →/);
  assert.match(normal, /订阅博主 8 条/);

  const degradedHtml = Brief.entryHTML({
    ...SAMPLE_INDEX,
    latest_date: '2026-12-06',
    degraded: true,
    latest: SAMPLE_INDEX.dates[1],
  });
  assert.match(degradedHtml, /brief-entry is-degraded/);
  assert.match(degradedHtml, /今日暂未生成/);
  assert.match(degradedHtml, /看上期 →/);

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
    getIdIndex: async () => ({ 'blog-a:1': 'bloggers.json' }),
  });
  await liveApi.ready;
  assert.equal(slot.hidden, false);
  assert.match(slot.innerHTML, /每日简报/);

  await liveApi.open(null);
  assert.match(el.innerHTML, /AI 与工程实践/);
  assert.match(el.innerHTML, /重点频道补位/);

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
  assert.match(toasts[0], /原文链接/);
});

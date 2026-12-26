'use strict';
// Wave-2A（item:1004）：详情页零 AI 找前情（三区回溯）与双源手动对照看 Node 纯逻辑、安全与静态契约单测。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const CC = require(path.join(WEB, 'features/context_compare.js'));
const QW = require(path.join(WEB, 'features/quick_watch.js'));
const L = require(path.join(WEB, 'lib.js'));

function memoryStorage(initial = {}) {
  const data = { ...initial };
  return {
    getItem(k) { return Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null; },
    setItem(k, v) { data[k] = String(v); },
    removeItem(k) { delete data[k]; },
    _data: data,
  };
}

function makeSearchEntry(id, overrides = {}) {
  return {
    id,
    kind: 'news',
    channel: 'tech-ai',
    source_id: 'mit-news-ai',
    source_name: 'MIT News AI',
    title: `默认标题 ${id}`,
    summary: `默认摘要 ${id}`,
    display_title: `默认标题 ${id}`,
    display_summary: `默认摘要 ${id}`,
    published_at: '2026-12-26T08:00:00+08:00',
    url: `https://example.test/item/${encodeURIComponent(id)}`,
    lang: 'zh',
    translated: false,
    word_count: 600,
    ...overrides,
  };
}

function makeBriefDoc(date, overrides = {}) {
  return {
    schema: 'rebang.brief/1',
    date,
    generated_at: `${date}T06:00:00+08:00`,
    read_minutes: 3,
    overview: `${date} 今日简报总览`,
    groups: [],
    channels: [],
    ...overrides,
  };
}

test('1004-1 零 AI 关键词提取：高区分度模型/仓库/引号/中文短语、1–2 词上限与回落兜底', () => {
  // 1) 模型版本 + 中文主题词
  const r1 = CC.extractKeywords({
    id: 'n:1',
    kind: 'news',
    title: '科技频道：Qwen3-32B 推理框架进展',
    summary: '关于本地量化的说明',
    source_name: 'MIT News AI',
    lang: 'zh',
    translated: false,
  });
  assert.ok(r1.keywords.length >= 1 && r1.keywords.length <= 2);
  assert.equal(r1.primary, 'Qwen3-32B');

  // 2) 仓库 slug
  const r2 = CC.extractKeywords({
    id: 'n:2',
    kind: 'news',
    title: '开源项目 openai/codex-cli 更新沙箱权限控制',
    summary: '',
    source_name: 'GitHub Trending',
    lang: 'zh',
    translated: false,
  });
  assert.equal(r2.primary, 'openai/codex-cli');
  assert.ok(r2.keywords.length <= 2);

  // 3) 纯中文标题（去栏目头与常见动作尾）
  const r3 = CC.extractKeywords({
    id: 'n:3',
    kind: 'news',
    title: '财经快讯：芯片供应链季度观察',
    summary: '',
    source_name: 'ChattyMoney',
    lang: 'zh',
    translated: false,
  });
  assert.ok(r3.keywords.length >= 1 && r3.keywords.length <= 2);
  assert.equal(r3.primary, '芯片供应链');

  // 4) 书名号实体
  const r4 = CC.extractKeywords({
    id: 'n:4',
    kind: 'news',
    title: '关于《星际穿越》重映的讨论',
    summary: '',
    source_name: '影评',
    lang: 'zh',
    translated: false,
  });
  assert.equal(r4.primary, '星际穿越');

  // 5) 无标题短帖回落摘要，全空回落来源名
  const r5 = CC.extractKeywords({
    id: 'x:1',
    kind: 'post',
    title: '',
    summary: '今天实测了 DeepSeek-R1 的本地部署速度',
    source_name: '宝玉',
    lang: 'zh',
    translated: false,
  });
  assert.equal(r5.primary, 'DeepSeek-R1');

  const r6 = CC.extractKeywords({
    id: 'n:6',
    kind: 'news',
    title: '最新消息',
    summary: '',
    source_name: 'Apple Newsroom',
    lang: 'zh',
    translated: false,
  });
  assert.equal(r6.primary, 'Apple Newsroom');

  // 6) 未译英文 web news（held）绝不泄漏英文原题作为关键词
  const held = CC.extractKeywords({
    id: 'bbc-world:held',
    kind: 'news',
    channel: 'current',
    source_id: 'bbc-world',
    source_name: 'BBC',
    title: 'SECRET ENGLISH HEADLINE NEVER LEAK',
    summary: 'SECRET ENGLISH SUMMARY',
    lang: 'en',
    translated: false,
  });
  assert.ok(!held.keywords.some((k) => /SECRET|ENGLISH|HEADLINE/i.test(k)));
});

test('1004-2 「本期相关」匹配：排除当前条目、去重、过滤未译 held、时间倒序且最多 8 条', () => {
  const entries = [
    makeSearchEntry('cur:self', { title: 'K3.2 基准评测主篇', published_at: '2026-12-26T09:00:00+08:00' }),
    // 重复 ID
    makeSearchEntry('hit:dup', { title: 'K3.2 重复条目', published_at: '2026-12-26T08:50:00+08:00' }),
    makeSearchEntry('hit:dup', { title: 'K3.2 重复条目', published_at: '2026-12-26T08:50:00+08:00' }),
    // 未译英文 web news（held，应拦截）
    {
      id: 'bbc-world:en-held',
      kind: 'news',
      channel: 'current',
      source_id: 'bbc-world',
      source_name: 'BBC',
      title: 'K3.2 Untranslated English News',
      summary: 'K3.2 Untranslated Summary',
      lang: 'en',
      translated: false,
      published_at: '2026-12-26T09:30:00+08:00',
    },
    // 无关条目
    makeSearchEntry('other:1', { title: '完全不相关的话题', summary: '无关摘要', published_at: '2026-12-26T09:20:00+08:00' }),
  ];
  // 额外造 10 条合法命中验证倒序与 8 条封顶
  for (let i = 1; i <= 10; i++) {
    entries.push(makeSearchEntry(`hit:${i}`, {
      title: `K3.2 深度追踪第 ${i} 篇`,
      source_name: `来源${i}`,
      published_at: `2026-12-${String(10 + i).padStart(2, '0')}T08:00:00+08:00`,
    }));
  }

  const hits = CC.matchCurrentIssue(entries, 'k3.2', { currentId: 'cur:self' });
  assert.equal(hits.length, 8, '本期相关最多返回 8 条');
  assert.ok(!hits.some((h) => h.id === 'cur:self'), '必须排除当前条目自身');
  assert.ok(!hits.some((h) => h.id === 'bbc-world:en-held'), '必须拦截未译 held 条目');
  assert.equal(new Set(hits.map((h) => h.id)).size, 8, '结果 ID 必须唯一去重');
  assert.equal(hits[0].id, 'hit:dup', '最新条目应排在首位');
  assert.equal(hits[1].id, 'hit:10', '次新条目应按时间倒序紧随其后');
  assert.equal(hits[7].id, 'hit:4');
});

test('1004-3 「近期简报提及」：仅取最近 7 期有数据简报、匹配三类字段、标注期号与异常静默降级', () => {
  const index = {
    schema: 'rebang.brief-index/1',
    today: '2026-12-26',
    latest_date: '2026-12-26',
    dates: [
      { date: '2026-12-26', has_data: true },
      { date: '2026-12-25', has_data: false },
      { date: '2026-12-24', has_data: true },
      { date: '2026-12-23', has_data: true },
      { date: '2026-12-22', has_data: true },
      { date: '2026-12-21', has_data: true },
      { date: '2026-12-20', has_data: true },
      { date: '2026-12-19', has_data: true },
      { date: '2026-12-18', has_data: true }, // 第 8 期应被截断
      { date: 'bad-date', has_data: true },
    ],
  };
  const dates = CC.selectRecentBriefDates(index);
  assert.deepEqual(dates, [
    '2026-12-26', '2026-12-24', '2026-12-23', '2026-12-22', '2026-12-21', '2026-12-20', '2026-12-19',
  ]);
  // 坏索引静默返回空数组
  assert.deepEqual(CC.selectRecentBriefDates(null), []);
  assert.deepEqual(CC.selectRecentBriefDates({ schema: 'wrong/1', dates: [] }), []);

  const docs = [
    makeBriefDoc('2026-12-26', {
      groups: [{
        id: 'ai',
        name: 'AI 动态',
        items: [{
          item_id: 'x:k1',
          author: 'Karpathy',
          title_zh: 'K3.2 首日实测体验',
          summary_zh: 'K3.2 上下文窗口表现稳定。',
          published_at: '2026-12-26T05:00:00+08:00',
          url: 'https://example.test/x/k1',
        }],
      }],
    }),
    makeBriefDoc('2026-12-24', {
      channels: [{
        item_id: 'news:k2',
        channel: '科技与 AI',
        source_name: 'MIT News AI',
        title_zh: 'K3.2 论文技术拆解',
        summary_zh: '详细梳理 K3.2 注意力机制改进。',
        published_at: '2026-12-24T04:00:00+08:00',
        url: 'https://example.test/news/k2',
      }],
    }),
    makeBriefDoc('2026-12-22', {
      overview: '本期总览重点讨论了 K3.2 开源计划与行业反响。',
    }),
    { schema: 'broken' }, // 非法文档应静默忽略
  ];

  const hits = CC.matchRecentBriefs(docs, 'K3.2');
  assert.equal(hits.length, 3);
  assert.equal(hits[0].date, '2026-12-26');
  assert.equal(hits[0].kind, 'group');
  assert.equal(hits[1].date, '2026-12-24');
  assert.equal(hits[1].kind, 'channel');
  assert.equal(hits[2].date, '2026-12-22');
  assert.equal(hits[2].kind, 'overview');
});

test('1004-4 「本机曾看过」匹配：只读 rebang_recent_v1、排除当前篇、按 viewed_at 倒序且不碰 sg_read_ids_v1', () => {
  const recent = [
    { id: 'cur:self', kind: 'news', title: 'K3.2 当前篇', source_name: 'CNA', viewed_at: 1798250000000, url: 'https://example.test/self' },
    { id: 'hist:old', kind: 'news', title: 'K3.2 早期预告', source_name: 'MIT', viewed_at: 1798100000000, url: 'https://example.test/old' },
    { id: 'hist:new', kind: 'post', title: 'K3.2 架构讨论', source_name: '宝玉', viewed_at: 1798200000000, url: 'https://example.test/new' },
    { id: 'hist:other', kind: 'news', title: '天气预报', source_name: '气象台', viewed_at: 1798240000000, url: 'https://example.test/other' },
  ];
  const snapshot = JSON.stringify(recent);
  const hits = CC.matchLocalHistory(recent, 'K3.2', { currentId: 'cur:self' });
  assert.equal(JSON.stringify(recent), snapshot, '绝不修改输入历史数组');
  assert.equal(hits.length, 2);
  assert.equal(hits[0].id, 'hist:new');
  assert.equal(hits[1].id, 'hist:old');
  assert.match(CC.formatViewedTime(hits[0].viewedAt), /\d+月\d+日 \d{2}:\d{2}/);
});

test('1004-5 XSS 防护与 http(s) 协议白名单校验（关键词高亮、标题、来源、简报、历史与对照视图）', () => {
  const payload = '<img src=x onerror="alert(1)"><script>alert(2)</script>';
  const badUrl = 'javascript:alert(1)';
  const dataUrl = 'data:text/html,<script>alert(3)</script>';

  assert.equal(CC.safeHttpUrl(badUrl), '');
  assert.equal(CC.safeHttpUrl(dataUrl), '');
  assert.equal(CC.safeHttpUrl('//evil.example/a'), '');
  assert.equal(CC.safeHttpUrl('https://example.test/ok?a=1'), 'https://example.test/ok?a=1');

  const hl = CC.highlightText(`前文 ${payload} 后文`, '<img');
  assert.ok(hl.includes('<mark class="cc-hl">&lt;img</mark>'));
  assert.doesNotMatch(hl, /<img\b|<script\b|<[^>]*\bon[a-z]+\s*=/i);

  const panelHtml = CC.renderContextPanelHTML({
    query: payload,
    keywords: [payload],
    watched: false,
    currentHits: [{
      id: 'x:1',
      title: payload,
      sourceName: payload,
      scopeLabel: '推特',
      publishedAt: '2026-12-26T08:00:00Z',
      url: badUrl,
    }],
    briefHits: [{
      date: '2026-12-25',
      kind: 'group',
      section: payload,
      itemId: 'b:1',
      title: payload,
      snippet: payload,
      sourceName: payload,
      url: badUrl,
    }],
    historyHits: [{
      id: 'h:1',
      title: payload,
      sourceName: payload,
      viewedAt: 1798200000000,
      url: badUrl,
    }],
  });
  const stripQuoted = (html) => html.replace(/"[^"]*"/g, '""');
  assert.doesNotMatch(panelHtml, /<script\b|<img\b|javascript:/i);
  assert.doesNotMatch(stripQuoted(panelHtml), /<[^>]*\bon[a-z]+\s*=/i);

  // 对照看回落态 + 恶意字段与危险 URL 均安全拦截
  const cmpHtml = CC.renderCompareViewHTML({
    primaryItem: {
      id: 'p:1',
      kind: 'news',
      title: payload,
      source_name: payload,
      summary: payload,
      url: badUrl,
    },
    compareId: 'c:1',
    compareItem: null,
    compareFallback: {
      id: 'c:1',
      title: payload,
      source_name: payload,
      summary: '安全回落摘要内容',
      published_at: '2026-12-25T10:00:00Z',
      url: dataUrl,
    },
    loading: false,
    swapped: false,
    activeTab: 'compare',
    candidates: [{ id: 'c:1', title: payload, sourceName: payload }],
  });
  assert.doesNotMatch(cmpHtml, /<script\b|<img\b|javascript:|data:text\/html/i);
  assert.doesNotMatch(stripQuoted(cmpHtml), /<[^>]*\bon[a-z]+\s*=/i);
  assert.doesNotMatch(cmpHtml, /href=/, '危险协议 URL 不得输出任何 href');
  assert.match(cmpHtml, /未获取到完整正文，以下如实展示索引摘要与原文链接/);
  assert.match(cmpHtml, /安全回落摘要内容/);
});

test('1004-6 与 Wave-1A 关注单（quick_watch.js）联动：共享存储与 30 条上限，绝不污染 sg_read_ids_v1', () => {
  const store = memoryStorage();
  const prevLS = global.localStorage;
  global.localStorage = store;
  try {
    const toasts = [];
    let synced = 0;
    const ctxHost = { hidden: true, innerHTML: '', dataset: {}, addEventListener() {} };
    const cmpHost = { hidden: true, innerHTML: '', dataset: {}, addEventListener() {} };
    const triggerBtn = { attrs: {}, classList: { toggle() {} }, setAttribute(k, v) { this.attrs[k] = v; } };
    const av = { classList: { toggle() {} } };

    const ctrl = CC.createController({
      getArticleView: () => av,
      getContextHost: () => ctxHost,
      getCompareHost: () => cmpHost,
      getTriggerButton: () => triggerBtn,
      toast: (msg) => toasts.push(msg),
      getSearchIndexState: () => ({ loaded: true, loading: false, loadFailed: false, entries: [] }),
      ensureSearchIndex: async () => {},
      getCachedBriefIndex: async () => null,
      skipBriefFetchWhenCachedNull: true,
      loadRecent: () => [],
      onWatchChanged: () => { synced++; },
    });

    ctrl.toggleContext({
      id: 'n:watch-test',
      kind: 'news',
      title: '科技频道：Qwen3-32B 推理进展',
      summary: '',
      source_name: 'MIT',
      lang: 'zh',
      translated: false,
    });
    assert.equal(ctrl.getState().ctxState.query, 'Qwen3-32B');
    // 通过 quick_watch.js 写入（模拟点击 + 追后续）
    const addRes = QW.addWatchTopic('Qwen3-32B', { storage: store });
    assert.equal(addRes.ok, true);
    assert.equal(QW.hasWatchTopic('Qwen3-32B', '', store), true);
    assert.equal(store.getItem('sg_read_ids_v1'), null, '严禁污染 sg_read_ids_v1');

    // 验证满 30 条上限后拒绝新增
    for (let i = 0; i < 29; i++) {
      assert.equal(QW.addWatchTopic(`监控主题${i}`, { storage: store }).ok, true);
    }
    assert.equal(QW.loadWatchTopics(store).length, 30);
    const over = QW.addWatchTopic('第31个主题', { storage: store });
    assert.equal(over.ok, false);
    assert.equal(over.reason, 'limit');
    assert.equal(store.getItem('sg_read_ids_v1'), null);
    assert.equal(synced, 0);
  } finally {
    if (prevLS === undefined) delete global.localStorage;
    else global.localStorage = prevLS;
  }
});

test('1004-7 静态合规与架构边界：无 lookbehind、无内联 script/on*、无独立关注存储、不触碰 sg_read_ids_v1', () => {
  const ccJs = fs.readFileSync(path.join(WEB, 'features/context_compare.js'), 'utf8');
  const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
  const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
  assert.doesNotMatch(ccJs, /\(\?<[=!]/, '严禁使用正则 lookbehind');
  assert.doesNotMatch(ccJs, /<[a-zA-Z][a-zA-Z0-9:-]*(?:\s+[^<>]*?)?\s+on[a-zA-Z]{2,}\s*=/i, '严禁内联事件属性');
  assert.doesNotMatch(ccJs, /<script\b/i, '严禁内联 script');
  const ccCodeOnly = ccJs.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '');
  assert.doesNotMatch(ccCodeOnly, /sg_read_ids_v1/, '严禁读写主已读存储 sg_read_ids_v1');
  assert.doesNotMatch(ccJs, /localStorage\.setItem/, '不得自建第二套 localStorage 写入');
  assert.match(ccJs, /window\.RebangContextCompare\s*=\s*api/);
  assert.match(ccJs, /module\.exports\s*=\s*api/);
  assert.match(appJs, /window\.RebangContextCompare/);
  assert.match(css, /@media \(min-width:900px\)/);
  assert.ok(typeof L.loadRecent === 'function');
});

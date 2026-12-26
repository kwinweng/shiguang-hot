'use strict';
// item:1002（Wave-1C 前端 PR-2）：YouTube 详情页章节目录与一键跳原片时间戳纯逻辑单测（零联网、100% 合成数据）
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB_DIR = path.join(__dirname, '../web-v11');
const appJs = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
const VID = 'dQw4w9WgXcQ';

function makeYoutubeItem(overrides = {}) {
  const b = overrides.blogger || {};
  const media = overrides.media !== undefined
    ? overrides.media
    : [{
      type: 'youtube',
      url: `https://www.youtube-nocookie.com/embed/${VID}`,
      preview_url: 'https://img.test/yt.jpg',
      duration_ms: 4800000,
      ...(overrides.chapters !== undefined ? {chapters: overrides.chapters} : {}),
    }];
  return {
    id: overrides.id || `youtube-demo:${VID}`,
    kind: 'post',
    channel: null,
    source_id: 'youtube-demo',
    source_name: 'Demo Channel',
    title: overrides.title || '深度技术讲解视频',
    summary: overrides.summary || '合成视频简介。',
    body: overrides.body || '合成视频简介。',
    url: overrides.url !== undefined ? overrides.url : `https://www.youtube.com/watch?v=${VID}`,
    published_at: '2026-12-26T08:00:00Z',
    lang: 'zh',
    translated: false,
    blogger: {
      platform: 'youtube',
      handle: 'demo',
      display_name: 'Demo Channel',
      media,
      ...b,
    },
  };
}

function makeChapters(n, step = 120) {
  return Array.from({length: n}, (_, i) => ({
    start_s: i * step,
    title: `第 ${i + 1} 章主题`,
  }));
}

test('1002-1 formatChapterTime：等宽 MM:SS / H:MM:SS 格式化与非法输入拦截', () => {
  assert.equal(L.formatChapterTime(0), '00:00');
  assert.equal(L.formatChapterTime(5), '00:05');
  assert.equal(L.formatChapterTime(65), '01:05');
  assert.equal(L.formatChapterTime(599), '09:59');
  assert.equal(L.formatChapterTime(600), '10:00');
  assert.equal(L.formatChapterTime(3599), '59:59');
  assert.equal(L.formatChapterTime(3600), '1:00:00');
  assert.equal(L.formatChapterTime(3661), '1:01:01');
  assert.equal(L.formatChapterTime(36000), '10:00:00');
  assert.equal(L.formatChapterTime(359999), '99:59:59');

  for (const bad of [-1, -100, 1.5, NaN, Infinity, -Infinity, '60', true, false, null, undefined, {}, 360000]) {
    assert.equal(L.formatChapterTime(bad), '', `非法 start_s=${String(bad)} 必须返回空串`);
  }
});

test('1002-2 extractYoutubeVideoId / youtubeWatchUrl / youtubeEmbedAtUrl：严格 11 位白名单与防注入', () => {
  const validUrls = [
    `https://www.youtube.com/watch?v=${VID}`,
    `https://youtube.com/watch?v=${VID}&t=99s&list=PL123`,
    `https://m.youtube.com/watch?v=${VID}`,
    `https://youtu.be/${VID}?si=abc`,
    `https://www.youtube-nocookie.com/embed/${VID}?rel=0`,
    `https://youtube-nocookie.com/embed/${VID}`,
    `https://www.youtube.com/shorts/${VID}`,
    `https://www.youtube.com/live/${VID}/`,
  ];
  for (const u of validUrls) {
    assert.equal(L.extractYoutubeVideoId(u), VID, `应提取 11 位 ID: ${u}`);
  }
  // 含 - 与 _ 的合法 11 位 ID
  assert.equal(L.extractYoutubeVideoId('https://youtu.be/Ab_09-Xy_1Z'), 'Ab_09-Xy_1Z');

  // 安全跳转与内嵌链接构造
  assert.equal(L.youtubeWatchUrl(VID, 0), `https://www.youtube.com/watch?v=${VID}&t=0s`);
  assert.equal(L.youtubeWatchUrl(VID, 125), `https://www.youtube.com/watch?v=${VID}&t=125s`);
  assert.equal(L.youtubeWatchUrl(`https://youtu.be/${VID}`, 3661), `https://www.youtube.com/watch?v=${VID}&t=3661s`);
  assert.equal(L.youtubeEmbedAtUrl(VID, 125), `https://www.youtube-nocookie.com/embed/${VID}?start=125&rel=0`);

  // 非法域名、协议注入、长度非 11 位、非法字符 -> 全部拒绝
  const invalidInputs = [
    'javascript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'vbscript:msgbox(1)',
    `//www.youtube.com/watch?v=${VID}`,
    `https://evil.example/watch?v=${VID}`,
    `https://youtube.com.evil.example/watch?v=${VID}`,
    'https://www.youtube.com/watch?v=short10chr',
    'https://www.youtube.com/watch?v=toolong12chr',
    'https://www.youtube.com/watch?v=bad!char123',
    `https://youtu.be/${VID}/extra`,
    'short10chr',
    'toolong12chr',
    'bad"quote12',
    '',
    null,
    undefined,
  ];
  for (const bad of invalidInputs) {
    assert.equal(L.extractYoutubeVideoId(bad), '', `extractYoutubeVideoId 必须拦截: ${String(bad)}`);
    assert.equal(L.youtubeWatchUrl(bad, 10), '', `youtubeWatchUrl 必须拦截: ${String(bad)}`);
    assert.equal(L.youtubeEmbedAtUrl(bad, 10), '', `youtubeEmbedAtUrl 必须拦截: ${String(bad)}`);
  }

  // 合法 ID 但非法 start_s -> 同样拒绝
  for (const badSec of [-1, 1.5, NaN, Infinity, '10', true, null, undefined, 400000]) {
    assert.equal(L.youtubeWatchUrl(VID, badSec), '', `非法 start_s=${String(badSec)} 不得构造链接`);
    assert.equal(L.youtubeEmbedAtUrl(VID, badSec), '', `非法 start_s=${String(badSec)} 不得构造嵌入链接`);
  }
});

test('1002-3 normalizeYoutubeChapters 与 extractYoutubeChapters：单调递增、>=2 门槛、异常容错与非油管隔离', () => {
  // 空、缺失、非数组、仅 1 条 -> 全部返回 []
  for (const empty of [null, undefined, '', {}, [], [{start_s: 0, title: '只有一章'}]]) {
    assert.deepEqual(L.normalizeYoutubeChapters(empty), []);
  }

  // 全倒序或重复时间戳过滤后不足 2 条 -> 返回 []
  assert.deepEqual(L.normalizeYoutubeChapters([
    {start_s: 120, title: '后'},
    {start_s: 60, title: '前'},
  ]), []);
  assert.deepEqual(L.normalizeYoutubeChapters([
    {start_s: 30, title: '甲'},
    {start_s: 30, title: '乙'},
  ]), []);

  // 混入负值、浮点、字符串、布尔、空标题、重复、回退、超 duration_ms、控制字符 -> 仅保留合法严格递增章节
  const cleaned = L.normalizeYoutubeChapters([
    null,
    'bad',
    {start_s: -5, title: '负秒数'},
    {start_s: 0, title: '  开场\t导言\n '},
    {start_s: 12.5, title: '浮点秒数'},
    {start_s: '30', title: '字符串秒数'},
    {start_s: true, title: '布尔秒数'},
    {start_s: 60, title: '   '},
    {start_s: 60, title: '第一部分'},
    {start_s: 60, title: '重复时间戳'},
    {start_s: 45, title: '回退时间戳'},
    {start_s: 180, title: '第二部分\x00控制符'},
    {start_s: 300, title: '越界等于总时长'},
    {start_s: 360, title: '越界大于总时长'},
  ], {durationMs: 300000});
  assert.deepEqual(cleaned, [
    {start_s: 0, title: '开场 导言'},
    {start_s: 60, title: '第一部分'},
    {start_s: 180, title: '第二部分 控制符'},
  ]);

  // 超过上限 100 章时截断在 100
  const huge = makeChapters(120, 10);
  assert.equal(L.normalizeYoutubeChapters(huge).length, 100);

  // 非 YouTube 帖子即使误带 chapters 也不解析
  const xItem = {
    id: 'x-demo:1',
    kind: 'post',
    url: `https://www.youtube.com/watch?v=${VID}`,
    chapters: makeChapters(3),
    blogger: {platform: 'x', handle: 'demo', display_name: 'X', media: []},
  };
  assert.deepEqual(L.extractYoutubeChapters(xItem), {videoId: '', chapters: []});
});

test('1002-4 youtubeChaptersHTML 与 postDetailHTML：空数据零渲染、>8 章折叠边界、防 XSS 转义与 item:983 诚实观看契约', () => {
  // 1) 无 chapters / 空数组 / 仅 1 章 -> 完全不渲染、零报错
  for (const ch of [undefined, [], [{start_s: 0, title: '唯一章节'}]]) {
    const it = makeYoutubeItem({chapters: ch});
    assert.equal(L.youtubeChaptersHTML(it), '');
    assert.doesNotMatch(L.postDetailHTML(it), /data-yt-chapters/);
  }

  // 2) 精确边界 8 章：全部显示、不渲染展开按钮
  const html8 = L.youtubeChaptersHTML(makeYoutubeItem({chapters: makeChapters(8, 60)}));
  assert.match(html8, /data-yt-chapters-count="8"/);
  assert.doesNotMatch(html8, /data-yt-chapters-toggle/);
  assert.doesNotMatch(html8, /data-yt-chapter-extra/);
  assert.doesNotMatch(html8, /is-collapsed/);

  // 3) 9 章与 12 章：默认显示前 8 章，余下带 hidden data-yt-chapter-extra，按钮为「展开全部 N 章」
  const html9 = L.youtubeChaptersHTML(makeYoutubeItem({chapters: makeChapters(9, 60)}));
  assert.match(html9, /is-collapsed/);
  assert.equal((html9.match(/data-yt-chapter-extra/g) || []).length, 1);
  assert.match(html9, /data-yt-chapters-toggle[^>]*aria-expanded="false"[^>]*>展开全部 9 章<\/button>/);

  const ch12 = makeChapters(12, 400); // 最后一章 4400s >= 3600s -> has-hours + H:MM:SS
  const html12 = L.postDetailHTML(makeYoutubeItem({chapters: ch12}));
  assert.match(html12, /class="yt-chapters is-collapsed has-hours"/);
  assert.equal((html12.match(/data-yt-chapter-extra/g) || []).length, 4);
  assert.match(html12, />展开全部 12 章<\/button>/);
  assert.match(html12, /href="https:\/\/www\.youtube\.com\/watch\?v=dQw4w9WgXcQ&amp;t=0s"/);
  assert.match(html12, /href="https:\/\/www\.youtube\.com\/watch\?v=dQw4w9WgXcQ&amp;t=4400s"/);
  assert.match(html12, /target="_blank" rel="noopener noreferrer"/);
  assert.match(html12, /<span class="yt-chapter-time">00:00<\/span>/);
  assert.match(html12, /<span class="yt-chapter-time">1:13:20<\/span>/);

  // 4) 防 XSS 与 javascript: 注入
  const xssItem = makeYoutubeItem({
    url: 'javascript:alert(1)',
    media: [{
      type: 'youtube',
      url: 'javascript:alert(2)',
      chapters: [
        {start_s: 0, title: '<img src=x onerror="alert(1)">开场'},
        {start_s: 90, title: '<script>alert(2)</script>"\'&结尾'},
      ],
    }],
  });
  const xssHtml = L.youtubeChaptersHTML(xssItem);
  assert.ok(xssHtml.includes('&lt;img src=x onerror=&quot;alert(1)&quot;&gt;开场'));
  assert.ok(xssHtml.includes('&lt;script&gt;alert(2)&lt;/script&gt;&quot;&#39;&amp;结尾'));
  assert.doesNotMatch(xssHtml, /<script\b|<img\b|<[^>]*\bon[a-z]+\s*=|javascript:/i);
  assert.doesNotMatch(xssHtml, /href=/, '非法 video_id / javascript: URL 不得输出任何 href');
  assert.match(xssHtml, /class="yt-chapter-row is-static"/);

  // 5) 静态契约：点击章节走 markVideoOpened（严守 item:983 诚实观看状态，绝不写假 100%）
  assert.match(appJs, /const ytChap = t\.closest\('\[data-yt-chapter\]'\)/);
  assert.match(appJs, /markVideoOpened\(articleId\)/);
  assert.doesNotMatch(appJs, /markVideoWatched\([^)]*100/);
});

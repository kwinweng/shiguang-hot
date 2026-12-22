'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { dirname, join } = require('node:path');

const ROOT = join(dirname(__filename), '..');
const L = require(join(ROOT, 'web-v11/lib.js'));
const Brief = require(join(ROOT, 'web-v11/features/brief.js'));
const Favorites = require(join(ROOT, 'web-v11/features/favorites.js'));

const F4 = JSON.parse(
  fs.readFileSync(join(ROOT, 'tests/fixtures/rebang/v4_synthetic/f4_brief_four_states.json'), 'utf8'),
);

test('v4 L1: fmtItemWhen / fmtItemFullTime 按 time_kind 诚实标「收录」', () => {
  const now = new Date('2026-12-22T10:00:00+08:00');
  const pub = { published_at: '2026-12-22T09:30:00+08:00', time_kind: 'published' };
  const fsItem = { published_at: '2026-10-15T08:00:00+08:00', time_kind: 'first_seen' };
  assert.equal(L.fmtItemWhen(pub, now), '30 分钟前');
  assert.match(L.fmtItemWhen(fsItem, now), /^收录 10月15日 08:00$/);
  assert.match(L.fmtItemFullTime(fsItem), /^收录 2026年10月15日 08:00$/);
  assert.doesNotMatch(L.fmtItemFullTime(pub), /^收录 /);

  const rowHtml = L.feedRowHTML({
    id: 'meituan-tech:1', kind: 'news', channel: 'tech-ai', source_id: 'meituan-tech',
    source_name: '美团技术团队', title: '测试旧文', summary: '摘要', url: 'https://example.test/1',
    published_at: '2026-10-15T08:00:00+08:00', lang: 'zh', translated: false, time_kind: 'first_seen',
  });
  assert.match(rowHtml, /data-time-kind="first_seen">收录 /);
});

test('v4 L1: bloggerRhythmOf 优先消费 builder 单点 list_meta.rhythm', () => {
  assert.equal(
    L.bloggerRhythmOf({ kind: 'post', blogger: { platform: 'x' }, body: '短文', list_meta: { rhythm: 'read' } }),
    'read',
  );
  assert.equal(
    L.bloggerRhythmOf({ kind: 'post', blogger: { platform: 'wechat' }, body: '长文', list_meta: { rhythm: 'quick' } }),
    'quick',
  );
  assert.equal(
    L.bloggerRhythmOf({ kind: 'post', blogger: { platform: 'x' }, body: '字'.repeat(800) }),
    'quick',
  );
  assert.equal(
    L.bloggerRhythmOf({ kind: 'post', blogger: { platform: 'x' }, body: '字'.repeat(801) }),
    'read',
  );
});

test('v4 L1: F4 简报频道行与博主行 + 收藏四态统一话术，断网不误判下架', () => {
  const localById = new Map(F4.items_envelope.items.map((it) => [it.id, it]));
  const html = Brief.briefHTML(F4.brief_index, F4.brief_doc, '2026-12-22', {
    hasLocal: (id) => Object.prototype.hasOwnProperty.call(F4.id_index, id),
    localItem: (id) => localById.get(id) || null,
  });
  assert.match(html, /data-brief-item="blog-ruanyifeng:f4-in-site-1"[^>]*data-item-state="in_site"/);
  assert.match(html, /data-brief-item="blog-codingnow:f4-preview-1"[^>]*data-item-state="preview_only"/);
  assert.match(html, /data-brief-item="x-karpathy:f4-off-shelf-1"[^>]*data-item-state="off_shelf"/);
  assert.match(html, /data-brief-item="bbc-zh:f4-in-site-1"[^>]*data-item-state="in_site"/);
  assert.match(html, /data-brief-item="cna-world:f4-off-shelf-1"[^>]*data-item-state="off_shelf"/);
  assert.match(html, /站内读/);
  assert.match(html, /仅预览 · 去原文/);
  assert.match(html, /本期已下架 · 打开原文/);

  const netErrHtml = Brief.briefHTML(F4.brief_index, F4.brief_doc, '2026-12-22', {
    hasLocal: () => false,
    indexFailed: true,
  });
  assert.match(netErrHtml, /data-brief-state="network_error"><span>暂时没连上 · 重试</);
  assert.doesNotMatch(netErrHtml, /data-brief-state="off_shelf"|data-item-state="off_shelf"/);

  const favSample = { id: 'bbc-zh:f4-in-site-1', title: '测试', url: 'https://example.test/1', source_name: 'BBC 中文' };
  assert.match(Favorites.rowHTML(favSample, 'in_site'), /站内读/);
  assert.match(Favorites.rowHTML(favSample, 'preview_only'), /仅预览 · 去原文/);
  assert.match(Favorites.rowHTML(favSample, 'off_shelf'), /本期已下架 · 打开原文/);
  assert.match(Favorites.rowHTML(favSample, 'network_error'), /暂时没连上 · 重试/);
  assert.doesNotMatch(Favorites.rowHTML(favSample, 'network_error'), /本期已下架/);
});

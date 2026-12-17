'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const L = require('../web-v11/lib.js');

const VALID_REF = '0123456789abcdef0123456789abcdef';

function sampleNews(extra = {}) {
  return {
    id: 'bbc-world:pr3b-1',
    kind: 'news',
    channel: 'current',
    source_id: 'bbc-world',
    source_name: 'BBC 国际',
    chinese_release: true,
    lang: 'zh',
    translated: true,
    title: '中文新闻标题',
    summary: '中文新闻摘要。',
    body: '第一段中文。\n\n小标题一\n\n第二段中文。',
    blocks: [
      {type: 'p', text: '第一段中文。'},
      {type: 'h', level: 2, text: '小标题一'},
      {type: 'img', src: 'https://img.test/hero.png', alt: '配图'},
      {type: 'quote', text: '中文引语'},
      {type: 'ul', items: ['要点一', '要点二']},
      {type: 'ol', items: ['步骤一']},
      {type: 'pre', text: 'echo ok'},
      {type: 'hr'},
      {type: 'p', text: '第二段中文。'},
    ],
    orig_ref: VALID_REF,
    url: 'https://example.test/bbc/1',
    published_at: '2026-12-17T08:00:00Z',
    ...extra,
  };
}

test('validOrigRef accepts exact 32 lowercase hex and rejects invalid formats', () => {
  assert.equal(L.validOrigRef(VALID_REF), true);
  assert.equal(L.validOrigRef('a'.repeat(32)), true);
  const bad = [
    '',
    'abc123',
    '0'.repeat(31),
    '0'.repeat(33),
    'A'.repeat(32),
    '0123456789abcdef0123456789abcdeG',
    '../meta.json',
    'id_0123456789abcdef0123456789abc',
    '0123456789abcdef0123456789abcde ',
    null,
    undefined,
    123456,
    {},
  ];
  for (const ref of bad) {
    assert.equal(L.validOrigRef(ref), false, `should reject ${JSON.stringify(ref)}`);
  }
});

test('hasArticleOriginal supports valid orig_ref without breaking display().orig === null contract', () => {
  const item = sampleNews();
  const d = L.display(item);
  assert.equal(d.orig, null);
  assert.equal(L.itemOrigRef(item), VALID_REF);
  assert.equal(L.hasArticleOriginal(item, d), true);

  // 纯中文无 orig_ref
  const zhOnly = sampleNews({translated: false, orig_ref: undefined});
  assert.equal(L.hasArticleOriginal(zhOnly, L.display(zhOnly)), false);

  // 非法 orig_ref 严格隐藏
  const badRef = sampleNews({orig_ref: '../secret.json'});
  assert.equal(L.itemOrigRef(badRef), '');
  assert.equal(L.hasArticleOriginal(badRef, L.display(badRef)), false);

  // 预览类帖子（blog / youtube / preview_policy / subscription_preview）即使带 orig_ref 也排除
  for (const preview of [
    sampleNews({kind: 'post', blogger: {platform: 'blog', handle: 'demo'}}),
    sampleNews({kind: 'post', blogger: {platform: 'youtube', handle: 'yt'}}),
    sampleNews({preview_policy: 'title_only'}),
    sampleNews({subscription_preview: true}),
  ]) {
    assert.equal(L.itemOrigRef(preview), '');
    assert.equal(L.hasArticleOriginal(preview, L.display(preview)), false);
  }

  // 非预览外文博主（X / Telegram）合法 orig_ref 放行，且 postDetailHTML 渲染空 [data-art-orig-box]
  const xPost = sampleNews({
    id: 'x-karpathy:1',
    kind: 'post',
    blocks: null,
    blogger: {platform: 'x', handle: 'karpathy', display_name: 'Karpathy'},
  });
  assert.equal(L.itemOrigRef(xPost), VALID_REF);
  assert.equal(L.hasArticleOriginal(xPost, L.display(xPost)), true);
  const xHtml = L.postDetailHTML(xPost);
  assert.match(xHtml, /data-art-orig/);
  assert.match(xHtml, new RegExp(`data-art-orig-box data-orig-ref="${VALID_REF}"`));

  // 兼容无 chinese_release 的历史内联 orig 合成单测
  const legacy = {
    id: 'tg-legacy:1',
    kind: 'news',
    source_id: 'tg-legacy',
    lang: 'en',
    title: 'Original headline',
    summary: 'Original summary',
    body: 'Original body paragraph.',
    translated: true,
    translation: {title: '中文标题', summary: '中文摘要', body: '中文正文'},
  };
  assert.equal(L.hasArticleOriginal(legacy, L.display(legacy)), true);
});

test('countBlockTextSlots matches rebang/chinese_news.py _block_texts parity', () => {
  const item = sampleNews();
  // p(1) + h(1) + img(0) + quote(1) + ul(2) + ol(1) + pre(1) + hr(0) + p(1) = 8
  assert.equal(L.countBlockTextSlots(item.blocks), 8);
  assert.equal(L.countBlockTextSlots([]), 0);
  assert.equal(L.countBlockTextSlots(null), 0);
});

test('buildOrigRenderModel handles texts overlay, skips img blocks, and rejects slot mismatch', () => {
  const item = sampleNews();
  const payload = {
    v: 1,
    id: item.id,
    title: 'Original English Headline',
    summary: 'Original English Summary.',
    texts: [
      'First English paragraph.',
      'Section One',
      'English quote text',
      'Bullet one',
      'Bullet two',
      'Step one',
      'echo ok',
      'Second English paragraph.',
    ],
  };
  const model = L.buildOrigRenderModel(payload, item);
  assert.equal(model.ok, true);
  assert.equal(model.mode, 'texts');
  assert.equal(model.title, 'Original English Headline');
  assert.equal(model.summary, 'Original English Summary.');
  // img 跳过不重复出图，其余 7 个块（p/h/quote/ul/ol/pre/hr/p => 8 个非 img 块）全部保留纯文本
  assert.equal(model.blocks.some(b => b.type === 'img'), false);
  assert.deepEqual(model.blocks.map(b => b.type), ['p', 'h', 'quote', 'ul', 'ol', 'pre', 'hr', 'p']);
  assert.equal(model.blocks[1].level, 2);
  assert.equal(model.blocks[1].text, 'Section One');
  assert.deepEqual(model.blocks[3].items, ['Bullet one', 'Bullet two']);

  // 槽数不匹配 -> mismatch
  const shortPayload = {...payload, texts: payload.texts.slice(0, 7)};
  assert.deepEqual(L.buildOrigRenderModel(shortPayload, item), {ok: false, reason: 'mismatch'});

  const extraPayload = {...payload, texts: [...payload.texts, 'Extra slot']};
  assert.deepEqual(L.buildOrigRenderModel(extraPayload, item), {ok: false, reason: 'mismatch'});

  const noBlocksItem = sampleNews({blocks: null});
  assert.deepEqual(L.buildOrigRenderModel(payload, noBlocksItem), {ok: false, reason: 'mismatch'});
});

test('buildOrigRenderModel handles plain body and meta-only shapes', () => {
  const plainItem = sampleNews({blocks: null});
  const bodyModel = L.buildOrigRenderModel({
    v: 1,
    id: plainItem.id,
    title: 'Plain English Title',
    summary: 'Distinct English summary.',
    body: 'First paragraph.\n\nSecond paragraph.\nThird paragraph.',
  }, plainItem);
  assert.equal(bodyModel.ok, true);
  assert.equal(bodyModel.mode, 'body');
  assert.equal(bodyModel.title, 'Plain English Title');
  assert.equal(bodyModel.summary, 'Distinct English summary.');
  assert.deepEqual(bodyModel.paragraphs, ['First paragraph.', 'Second paragraph.', 'Third paragraph.']);

  // summary 与 body 完全一致时去重，避免重复刷屏
  const dupBodyModel = L.buildOrigRenderModel({
    v: 1,
    id: plainItem.id,
    summary: 'Same single tweet body.',
    body: 'Same single tweet body.',
  }, plainItem);
  assert.equal(dupBodyModel.ok, true);
  assert.equal(dupBodyModel.summary, '');
  assert.deepEqual(dupBodyModel.paragraphs, ['Same single tweet body.']);

  // 仅 title / summary（无 texts 与 body）
  const metaModel = L.buildOrigRenderModel({
    v: 1,
    id: plainItem.id,
    title: 'Headline Only',
    summary: 'Summary Only.',
  }, plainItem);
  assert.equal(metaModel.ok, true);
  assert.equal(metaModel.mode, 'meta-only');
  assert.equal(metaModel.title, 'Headline Only');
  assert.equal(metaModel.summary, 'Summary Only.');
  assert.match(metaModel.note, /仅含原文标题\/摘要/);
});

test('buildOrigRenderModel rejects invalid versions, id mismatch, bad types, and empty payloads', () => {
  const item = sampleNews({blocks: null});
  const badPayloads = [
    null,
    'string',
    [],
    {v: 2, id: item.id, body: 'hi'},
    {v: '1', id: item.id, body: 'hi'},
    {v: 1, id: 'other:1', body: 'hi'},
    {v: 1, id: item.id, title: 123, body: 'hi'},
    {v: 1, id: item.id, summary: {}, body: 'hi'},
    {v: 1, id: item.id, body: 456},
    {v: 1, id: item.id, texts: ['ok', 123]},
    {v: 1, id: item.id, texts: []},
    {v: 1, id: item.id},
    {v: 1, id: item.id, title: '   ', summary: '\n'},
  ];
  for (const p of badPayloads) {
    const res = L.buildOrigRenderModel(p, item);
    assert.equal(res.ok, false, `should reject ${JSON.stringify(p)}`);
  }
});

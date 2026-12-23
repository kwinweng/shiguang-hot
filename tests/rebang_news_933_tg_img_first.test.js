'use strict';
// item:933 电报详情页先图片再正文 + 解除桌面/平板 420px 压扁限高契约测试（100% 合成数据）。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB_DIR = path.join(__dirname, '..', 'web-v11');
const CSS = fs.readFileSync(path.join(WEB_DIR, 'app.css'), 'utf8');

function makePost(platform, extra = {}, blogger = {}) {
  return {
    id: `${platform}-933:1`,
    kind: 'post',
    source_id: `${platform}-933`,
    source_name: '合成频道',
    url: `https://example.test/${platform}/1`,
    published_at: '2026-12-23T10:00:00+08:00',
    title: '合成标题',
    summary: '合成摘要内容。',
    body: '合成正文段落。',
    lang: 'zh',
    translated: false,
    chinese_release: true,
    ...extra,
    blogger: {
      platform,
      handle: 'syn933',
      display_name: '合成博主',
      avatar: null,
      ...blogger,
    },
  };
}

test('item:933 电报详情页无 blocks 时（单封面图 / 多图宫格 / 仅视频提示）均按 media → body → forwardChain 渲染', () => {
  // 1. 单图封面（无 blocks）
  const tgSingle = makePost('telegram', {
    title: '电报信息图标题',
    body: '【电报信息图标题】\n这是配图下方的详细电报正文。',
    image: {url: 'media/tnews365/933_1.jpg', width: 600, height: 800},
    quote: {kind: 'quote', source_name: '引用频道', text: '被引用内容'},
    tg: {views: 1200},
  });
  const htmlSingle = L.postDetailHTML(tgSingle, {platformName: '电报', comments: '<section class="tg-comments"></section>'});
  const posSingle = [
    htmlSingle.indexOf('class="hd"'),
    htmlSingle.indexOf('class="b-title"'),
    htmlSingle.indexOf('media/tnews365/933_1.jpg'),
    htmlSingle.indexOf('这是配图下方的详细电报正文'),
    htmlSingle.indexOf('class="quote"'),
    htmlSingle.indexOf('class="tg-stats'),
    htmlSingle.indexOf('class="tg-comments"'),
  ];
  assert.ok(posSingle.every((v, i) => v >= 0 && (!i || v > posSingle[i - 1])), `单图电报顺序异常: ${posSingle}`);

  // 2. 多图宫格（无 blocks）
  const tgMulti = makePost('telegram', {
    title: '电报多图标题',
    body: '【电报多图标题】\n多图宫格后的电报正文。',
    tg: {
      media: [
        {type: 'image', url: 'https://img.test/tg-1.jpg'},
        {type: 'image', url: 'https://img.test/tg-2.png'},
      ],
    },
  });
  const htmlMulti = L.postDetailHTML(tgMulti, {platformName: '电报'});
  assert.ok(htmlMulti.indexOf('class="media-grid') > 0);
  assert.ok(htmlMulti.indexOf('class="media-grid') < htmlMulti.indexOf('多图宫格后的电报正文'));

  // 3. 带 blocks 的电报长文（如 Telegraph + tg.media）仍按 media → body 渲染
  const tgBlocks = makePost('telegram', {
    title: '电报长文标题',
    blocks: [{type: 'p', text: '电报长文正文块。'}],
    tg: {
      media: [
        {type: 'image', url: 'https://img.test/tg-b1.jpg'},
        {type: 'image', url: 'https://img.test/tg-b2.jpg'},
      ],
    },
  });
  const htmlBlocks = L.postDetailHTML(tgBlocks, {platformName: '电报'});
  assert.ok(htmlBlocks.indexOf('https://img.test/tg-b1.jpg') > 0);
  assert.ok(htmlBlocks.indexOf('https://img.test/tg-b1.jpg') < htmlBlocks.indexOf('电报长文正文块'));
});

test('item:933 非电报无 blocks 博主短帖严格保持 body → forwardChain → media 原顺序', () => {
  for (const platform of ['x', 'weibo', 'jike', 'youtube', 'wechat', 'blog']) {
    const isWeibo = platform === 'weibo';
    const isYt = platform === 'youtube';
    const media = isYt
      ? [{type: 'youtube', url: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', preview_url: 'https://img.test/yt.jpg'}]
      : [{type: 'image', url: `https://img.test/${platform}-933.jpg`}];
    const it = makePost(
      platform,
      {title: '', summary: `${platform} 短帖正文内容`, body: `${platform} 短帖正文内容`},
      {media, ...(isWeibo ? {forward_chain: '//@转发者:补充一句'} : {})},
    );
    const html = L.postDetailHTML(it);
    const bodyIdx = html.indexOf(`${platform} 短帖正文内容`);
    const mediaToken = isYt ? 'data-vid-embed="youtube"' : `https://img.test/${platform}-933.jpg`;
    const mediaIdx = html.indexOf(mediaToken);
    assert.ok(bodyIdx >= 0 && mediaIdx > bodyIdx, `${platform} 应保持正文在媒体之前: body=${bodyIdx}, media=${mediaIdx}`);
    if (isWeibo) {
      const chainIdx = html.indexOf('class="fwd-chain"');
      assert.ok(bodyIdx < chainIdx && chainIdx < mediaIdx, `微博应保持 body → forwardChain → media: ${bodyIdx}, ${chainIdx}, ${mediaIdx}`);
    }
  }
});

test('item:933 app.css 解除桌面/平板 420px 与 66vh 封面压扁限制，保留横屏矮屏与 item:919 对齐划词契约', () => {
  // 基础 .article-body .cover 不再用 max-height:66vh / object-fit:cover 压扁或裁切，且 width:auto 不强拉小图
  assert.match(
    CSS,
    /\.article-body \.cover\{[^}]*width:auto;max-width:min\(100%,var\(--reader-maxw\)\);height:auto;max-height:none;object-fit:contain/,
  );
  // .tg-detail .cover 保持自然比例
  assert.match(CSS, /\.tg-detail \.cover\{aspect-ratio:auto;width:auto;max-width:100%;height:auto;object-fit:contain/);
  // 桌面/平板断点不再存在 .article-body .cover 或 .article-body .b-img img 的 420px 压扁规则
  assert.doesNotMatch(CSS, /\.article-body \.cover,\.article-body \.b-img img\{max-height:420px\}/);
  assert.doesNotMatch(CSS, /\.article-body \.cover\{[^}]*max-height:420px/);
  // 横屏矮屏（844x390）仍保留 max-height:min(220px,50dvh) 防撑破矮屏
  const landBlock = CSS.match(/@media \(orientation:landscape\) and \(max-height:520px\)\{([\s\S]*?)\n\}/);
  assert.ok(landBlock, '缺少横屏矮屏断点');
  assert.match(landBlock[1], /\.article-body \.cover\{max-height:min\(220px,50dvh\)\}/);
  // item:919 对齐与划词复制契约无回归
  assert.match(CSS, /#articleBody\s*>\s*\*\{[^}]*width:100%[^}]*max-width:var\(--reader-maxw\)/);
  assert.match(CSS, /#articleView \.article-body[^}]*user-select:text/);
});

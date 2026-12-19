// 拾光资讯 item:258 PR-B1（博客宫格逐张精确去重 + 详情页灯箱全文 1 / N 串联）纯函数与静态契约红队单测。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB = path.join(__dirname, '../web-v11');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');

function firstImgSrcFromHTML(markup) {
  const m = markup.match(/<img\b[^>]*\bsrc="([^"]+)"/);
  if (!m) return '';
  return m[1].replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'");
}

function makeBlogPost(id, media, blocks, extra = {}) {
  return {
    id,
    kind: 'post',
    source_id: 'blog-ruanyf',
    source_name: '合成技术博客',
    title: '科技爱好者周刊（合成测试）',
    summary: '用于验证博客顶部宫格精确去重与首图预取同源。',
    body: '',
    lang: 'zh',
    translated: false,
    blogger: {
      platform: 'blog',
      handle: 'ruanyf-synth',
      display_name: '合成博客',
      avatar: null,
      media,
      ...(extra.blogger || {}),
    },
    blocks,
    ...extra,
  };
}

test('红队 1：博客 4 图全重叠 -> 隐藏顶部宫格，首图预取与正文首图逐字符一致', () => {
  const urls = [1, 2, 3, 4].map(i => `https://cdn.example.test/blog/fig-${i}.png?v=1&n=${i}`);
  const post = makeBlogPost(
    'blog:all-dup',
    urls.map(url => ({type: 'image', url})),
    [
      {type: 'p', text: '导语段'},
      ...urls.map((src, i) => ({type: 'img', src, alt: `正文图 ${i + 1}`})),
    ],
    {image: {url: urls[0]}},
  );
  const plan = L.postDetailMediaPlan(post, post.blocks);
  assert.deepEqual(plan, {kind: 'none', media: null, cover: null});

  const html = L.postDetailHTML(post);
  assert.doesNotMatch(html, /class="media-grid/);
  assert.doesNotMatch(html, /class="cover art-cover"/);
  assert.equal(L.firstDetailImageUrl(post), urls[0]);
  assert.equal(firstImgSrcFromHTML(html), urls[0]);
});

test('红队 2：博客部分重叠（剩 1 张退化单图 cover / 剩 2 张保留 2 图网格）且与首图预取同源', () => {
  const dup1 = 'https://cdn.example.test/blog/dup-1.png';
  const dup2 = 'https://cdn.example.test/blog/dup-2.png';
  const dup3 = 'https://cdn.example.test/blog/dup-3.png';
  const uniq1 = 'https://cdn.example.test/blog/enclosure-unique.png?tag=hero&v=2';
  const uniq2 = 'https://cdn.example.test/blog/extra-unique.png?tag=2';

  // 3 张重叠 + 1 张独有 -> 退化为单图 cover，绝不套 .media-grid
  const oneLeft = makeBlogPost(
    'blog:one-left',
    [
      {type: 'image', url: dup1},
      {type: 'image', url: uniq1, alt: '独有头图'},
      {type: 'image', url: dup2},
      {type: 'image', url: dup3},
    ],
    [
      {type: 'img', src: dup1},
      {type: 'p', text: '正文'},
      {type: 'img', src: dup2},
      {type: 'img', src: dup3},
    ],
  );
  const planOne = L.postDetailMediaPlan(oneLeft, oneLeft.blocks);
  assert.equal(planOne.kind, 'cover');
  assert.equal(planOne.cover.url, uniq1);
  const htmlOne = L.postDetailHTML(oneLeft);
  assert.doesNotMatch(htmlOne, /class="media-grid/);
  assert.match(htmlOne, /class="cover art-cover"/);
  assert.equal(L.firstDetailImageUrl(oneLeft), uniq1);
  assert.equal(firstImgSrcFromHTML(htmlOne), uniq1);

  // 2 张重叠 + 2 张独有 -> 保留 2 图网格
  const twoLeft = makeBlogPost(
    'blog:two-left',
    [
      {type: 'image', url: uniq1},
      {type: 'image', url: dup1},
      {type: 'image', url: uniq2},
      {type: 'image', url: dup2},
    ],
    [
      {type: 'img', src: dup1},
      {type: 'img', src: dup2},
    ],
  );
  const planTwo = L.postDetailMediaPlan(twoLeft, twoLeft.blocks);
  assert.equal(planTwo.kind, 'grid');
  assert.deepEqual(planTwo.media.map(m => m.url), [uniq1, uniq2]);
  const htmlTwo = L.postDetailHTML(twoLeft);
  assert.match(htmlTwo, /class="media-grid n2"/);
  assert.equal(L.firstDetailImageUrl(twoLeft), uniq1);
  assert.equal(firstImgSrcFromHTML(htmlTwo), uniq1);
});

test('红队 3：CDN 归一化去重安全边界（同源 query/scheme 去重，异域/异路径/missing 块均不误删）与 preview_url 匹配', () => {
  const base = 'https://cdn.example.test/blog/chart.png';
  const queryDiff = 'https://cdn.example.test/blog/chart.png?w=800';
  const schemeDiff = 'http://cdn.example.test/blog/chart.png';
  const hostDiff = 'https://img.example.test/blog/chart.png';
  const pathDiff = 'https://cdn.example.test/other/chart.png';
  const missingImg = 'https://cdn.example.test/blog/missing-in-body.png';

  const normalized = makeBlogPost(
    'blog:canonical-boundary',
    [
      {type: 'image', url: queryDiff},
      {type: 'image', url: schemeDiff},
      {type: 'image', url: hostDiff},
      {type: 'image', url: pathDiff},
      {type: 'image', url: missingImg},
    ],
    [
      {type: 'img', src: base},
      {type: 'img', src: missingImg, missing: true},
    ],
  );
  const plan = L.postDetailMediaPlan(normalized, normalized.blocks);
  assert.equal(plan.kind, 'grid');
  assert.deepEqual(plan.media.map(m => m.url), [hostDiff, pathDiff, missingImg]);

  // 仅 enclosure（无 media 仅 item.image，且未出现在正文）-> 完整保留为单图 cover
  const enclosureOnly = makeBlogPost(
    'blog:enclosure-only',
    [],
    [{type: 'p', text: '段落'}, {type: 'img', src: base}],
    {image: {url: 'https://cdn.example.test/blog/enclosure.jpg'}},
  );
  const planEnc = L.postDetailMediaPlan(enclosureOnly, enclosureOnly.blocks);
  assert.equal(planEnc.kind, 'cover');
  assert.equal(planEnc.cover.url, 'https://cdn.example.test/blog/enclosure.jpg');
  assert.equal(L.firstDetailImageUrl(enclosureOnly), 'https://cdn.example.test/blog/enclosure.jpg');

  // preview_url 或 url 任一与正文 img.src 完全一致 -> 精确过滤
  const prevMatch = makeBlogPost(
    'blog:prev-match',
    [
      {type: 'image', url: 'https://cdn.example.test/full-1.jpg', preview_url: 'https://cdn.example.test/prev-1.jpg'},
      {type: 'image', url: 'https://cdn.example.test/full-2.jpg', preview_url: 'https://cdn.example.test/prev-2.jpg'},
    ],
    [
      {type: 'img', src: 'https://cdn.example.test/prev-1.jpg'},
      {type: 'img', src: 'https://cdn.example.test/full-2.jpg'},
    ],
  );
  assert.deepEqual(L.postDetailMediaPlan(prevMatch, prevMatch.blocks), {kind: 'none', media: null, cover: null});

  // 剩 1 张带 preview_url 的独有图 -> 退化 cover 时取 preview_url（与 firstDetailImageUrl 严格一致）
  const singleWithPrev = makeBlogPost(
    'blog:single-prev',
    [
      {type: 'image', url: 'https://cdn.example.test/full-1.jpg', preview_url: 'https://cdn.example.test/prev-1.jpg'},
      {type: 'image', url: base},
    ],
    [{type: 'img', src: base}],
  );
  const planPrev = L.postDetailMediaPlan(singleWithPrev, singleWithPrev.blocks);
  assert.equal(planPrev.kind, 'cover');
  assert.equal(planPrev.cover.url, 'https://cdn.example.test/prev-1.jpg');
  assert.equal(L.firstDetailImageUrl(singleWithPrev), 'https://cdn.example.test/prev-1.jpg');
  assert.equal(firstImgSrcFromHTML(L.postDetailHTML(singleWithPrev)), 'https://cdn.example.test/prev-1.jpg');
});

test('红队 4：翻译博客仅按主正文渲染块去重（不按折叠原稿去重）；非博客平台完全隔离不变', () => {
  const origImg = 'https://cdn.example.test/orig-only.png';
  const trImg = 'https://cdn.example.test/tr-body.png';
  const translatedBlog = {
    id: 'blog:tr',
    kind: 'post',
    source_id: 'blog-en',
    source_name: '英文博客',
    title: 'Original EN Title',
    summary: 'Original summary',
    lang: 'en',
    translated: true,
    translation: {
      title: '中文译文标题',
      summary: '中文摘要',
      blocks: [{type: 'p', text: '中文正文'}, {type: 'img', src: trImg}],
    },
    blocks: [{type: 'p', text: 'EN body'}, {type: 'img', src: origImg}],
    blogger: {
      platform: 'blog',
      handle: 'en-blog',
      display_name: '英文博客',
      media: [{type: 'image', url: origImg}, {type: 'image', url: trImg}],
    },
  };
  const htmlTr = L.postDetailHTML(translatedBlog);
  // trImg 在译文主正文 blocks 中被过滤，origImg 仅在折叠原稿中不被误删 -> 剩 origImg 退化为单图 cover
  assert.doesNotMatch(htmlTr, /class="media-grid/);
  assert.match(htmlTr, /class="cover art-cover" src="https:\/\/cdn\.example\.test\/orig-only\.png"/);
  assert.equal(L.firstDetailImageUrl(translatedBlog), origImg);

  // 非博客平台（weibo / x / jike）即使 media 与 blocks 存在相同 URL，也保持原网格不受博客去重影响
  const sharedUrl = 'https://cdn.example.test/social/same.jpg';
  for (const platform of ['weibo', 'x', 'jike']) {
    const socialPost = {
      id: `${platform}:dup`,
      kind: 'post',
      source_id: `${platform}-u`,
      source_name: platform,
      title: '',
      summary: '社交帖正文',
      body: '社交帖正文',
      lang: 'zh',
      blogger: {
        platform,
        handle: 'u',
        display_name: '博主',
        media: [{type: 'image', url: sharedUrl}, {type: 'image', url: 'https://cdn.example.test/social/2.jpg'}],
      },
      blocks: [{type: 'p', text: '段'}, {type: 'img', src: sharedUrl}],
    };
    const plan = L.postDetailMediaPlan(socialPost, socialPost.blocks);
    assert.equal(plan.kind, 'grid', `${platform} 应保持原网格逻辑`);
    assert.equal(plan.media.length, 2, `${platform} 不得触发博客宫格去重`);
  }
});

test('红队 5：静态红线契约（未改动 closeArticle/popstate 返回栈、详情灯箱排除原稿/引用/破图）', () => {
  assert.match(appJs, /function articleZoomUrlsFrom\(articleBody, el\)/);
  assert.match(appJs, /ARTICLE_ZOOM_EXCLUDE_SEL\s*=\s*'\.art-orig, \.orig, \.quote/);
  assert.match(appJs, /if \(articleBody && !el\.closest\('\.art-orig, \.orig, \.quote'\)\)/);
  assert.match(appJs, /if \(!got\.items\.length\) return;/);
  // 灯箱逻辑内不得写入 browser history
  const zoomStart = appJs.indexOf('function articleZoomUrlsFrom(');
  const zoomEnd = appJs.indexOf('/* ---------- 事件 ---------- */');
  assert.ok(zoomStart > 0 && zoomEnd > zoomStart);
  const zoomSection = appJs.slice(zoomStart, zoomEnd);
  assert.doesNotMatch(zoomSection, /history\.(pushState|replaceState|back|go)/, '灯箱严禁操作 browser history');
});

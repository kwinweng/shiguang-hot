'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const BLOGGERS = JSON.parse(
  fs.readFileSync(path.join(__dirname, '..', 'rebang', 'contract', 'bloggers.json'), 'utf8'),
);
const BLOG_ACCOUNTS = BLOGGERS.platforms.find(p => p.id === 'blog').accounts;
const PREVIEW_POLICY_HANDLES = BLOG_ACCOUNTS.filter(a => Boolean(a.preview_policy)).map(a => a.handle);
const FULLTEXT_BLOG_HANDLES = BLOG_ACCOUNTS.filter(a => !a.preview_policy).map(a => a.handle);

function publicBlogPost(handle, overrides = {}) {
  return {
    id: `blog-${handle}:1`,
    kind: 'post',
    channel: null,
    source_id: `blog-${handle}`,
    source_name: handle,
    title: '合成中文标题',
    summary: '合成中文预览摘要。',
    body: '',
    blocks: [],
    url: `https://example.org/${handle}/1`,
    published_at: '2026-12-20T12:00:00+08:00',
    lang: 'zh',
    translated: true,
    chinese_release: true,
    blogger: {platform: 'blog', handle, display_name: handle},
    ...overrides,
  };
}

test('全部 15 家配置 preview_policy 博客与空正文博客在公开脱敏态均命中 isPreviewOnlyPost', () => {
  assert.equal(PREVIEW_POLICY_HANDLES.length, 15);
  for (const handle of [...PREVIEW_POLICY_HANDLES, 'extra-preview-blog']) {
    // 公开 data/bloggers.json 经 site_item 剥离 subscription_preview / preview_policy 后，body='' 且 blocks=[]
    const pub = publicBlogPost(handle);
    assert.equal(L.isPreviewOnlyPost(pub), true, `${handle} 公开脱敏态应命中 isPreviewOnlyPost`);
    // 含 subscription_preview: true 的形态同样命中
    assert.equal(
      L.isPreviewOnlyPost(publicBlogPost(handle, {body: '已有文本', subscription_preview: true})),
      true,
      `${handle} 显式 subscription_preview=true 应命中`,
    );
    // 含 preview_policy 的形态同样命中
    assert.equal(
      L.isPreviewOnlyPost(publicBlogPost(handle, {body: '已有文本', preview_policy: 'standard'})),
      true,
      `${handle} 显式 preview_policy 应命中`,
    );
  }
});

test('toodaylab 原生中文仅预览态命中横幅判定且不改变四博客 isPreviewBlog 边界', () => {
  const tooday = publicBlogPost('toodaylab', {translated: false});
  assert.equal(L.isPreviewOnlyPost(tooday), true);
  assert.equal(L.isPreviewBlog(tooday), false);
  // 严格保持 PREVIEW_BLOGS 仅为 4 家，不误伤 prusa-blog / phodal / interconnects 等列表卡语义
  for (const handle of PREVIEW_POLICY_HANDLES) {
    const expected = L.PREVIEW_BLOGS.has(handle);
    assert.equal(L.isPreviewBlog(publicBlogPost(handle)), expected, `isPreviewBlog(${handle})`);
  }
});

test('8 家全文博客在带 body 或 blocks 时绝不误判为仅预览', () => {
  assert.equal(FULLTEXT_BLOG_HANDLES.length, 8);
  for (const handle of FULLTEXT_BLOG_HANDLES) {
    assert.equal(
      L.isPreviewOnlyPost(publicBlogPost(handle, {body: '这是完整中文正文段落。', blocks: []})),
      false,
      `${handle} 有 body 时不应命中仅预览`,
    );
    assert.equal(
      L.isPreviewOnlyPost(publicBlogPost(handle, {body: '', blocks: [{type: 'p', text: '这是正文块。'}]})),
      false,
      `${handle} 有 blocks 时不应命中仅预览`,
    );
    assert.equal(
      L.isPreviewOnlyPost(publicBlogPost(handle, {
        body: '',
        blocks: [],
        translated: true,
        translation: {title: '中文标题', summary: '中文摘要', body: '译文全文段落。'},
      })),
      false,
      `${handle} 有已翻译 translation.body 时不应命中仅预览`,
    );
    assert.equal(
      L.isPreviewOnlyPost(publicBlogPost(handle, {
        body: '',
        blocks: [],
        translated: true,
        translation: {title: '中文标题', summary: '中文摘要', blocks: [{type: 'p', text: '译文正文块。'}]},
      })),
      false,
      `${handle} 有已翻译 translation.blocks 时不应命中仅预览`,
    );
  }
});

test('红队边界：非法入参、非 post、非 blog 平台、空白 body、伪布尔 subscription_preview', () => {
  for (const bad of [null, undefined, '', 0, 123, false, [], {}]) {
    assert.equal(L.isPreviewOnlyPost(bad), false, `非法入参应返回 false: ${JSON.stringify(bad)}`);
  }

  // kind !== 'post' 即使带 blog 平台与空正文也绝不命中
  assert.equal(
    L.isPreviewOnlyPost({kind: 'news', blogger: {platform: 'blog', handle: 'prusa-blog'}, body: '', blocks: []}),
    false,
  );
  assert.equal(
    L.isPreviewOnlyPost({kind: 'hotsearch', platform: 'blog', body: '', blocks: []}),
    false,
  );

  // 非 blog 平台（wechat / x / weibo / jike / telegram / youtube）缺正文且无 preview 标记时不误判
  for (const plat of ['wechat', 'x', 'weibo', 'jike', 'telegram', 'youtube']) {
    const item = {
      id: `${plat}-demo:1`,
      kind: 'post',
      source_id: `${plat}-demo`,
      title: '无正文帖',
      summary: '短摘要',
      body: '',
      blocks: [],
      blogger: {platform: plat, handle: 'demo', display_name: 'Demo'},
    };
    assert.equal(L.isPreviewOnlyPost(item), false, `平台 ${plat} 无 preview 标记不应误判`);
    // 若显式带 subscription_preview === true（例如订阅预览 YouTube）则命中
    assert.equal(L.isPreviewOnlyPost({...item, subscription_preview: true}), true);
    // 非严格布尔值不命中
    for (const fakeFlag of ['true', 1, {}, []]) {
      assert.equal(L.isPreviewOnlyPost({...item, subscription_preview: fakeFlag}), false);
    }
  }

  // 仅空白字符的 body + 空 blocks 的博客仍视作缺正文 → 命中仅预览
  assert.equal(L.isPreviewOnlyPost(publicBlogPost('prusa-blog', {body: '  \n\t  ', blocks: []})), true);
  assert.equal(L.isPreviewOnlyPost(publicBlogPost('prusa-blog', {body: null, blocks: null})), true);

  // translated=false 时残留的 translation.body 不应误认为有正文
  assert.equal(
    L.isPreviewOnlyPost(publicBlogPost('interconnects', {
      body: '',
      blocks: [],
      translated: false,
      translation: {body: '未启用译文'},
    })),
    true,
  );

  // 轻量对象省略 kind 但明确 platform='blog' 且缺 body/blocks → 命中
  assert.equal(L.isPreviewOnlyPost({blogger: {platform: 'blog', handle: 'phodal'}, body: '', blocks: []}), true);
});

test('app.js previewDetailBannerHTML 契约接线：仅预览博客输出统一横幅文案与安全链接', () => {
  const appSrc = fs.readFileSync(path.join(__dirname, '..', 'web-v11', 'app.js'), 'utf8');
  assert.match(appSrc, /function previewDetailBannerHTML\(it\)\s*\{\s*if \(!L\.isPreviewOnlyPost \|\| !L\.isPreviewOnlyPost\(it\)\) return '';/);
  assert.match(appSrc, /仅预览 · 去原文读全文/);
  assert.match(appSrc, /打开原文 ↗/);
  // 与 app.js 同口径验证危险链接过滤
  assert.equal(L.safeHttpUrl('https://www.toodaylab.com/posts/1'), 'https://www.toodaylab.com/posts/1');
  assert.equal(L.safeHttpUrl('javascript:alert(1)'), '');
});

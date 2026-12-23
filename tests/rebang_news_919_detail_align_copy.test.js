'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB_DIR = path.join(__dirname, '..', 'web-v11');
const CSS = fs.readFileSync(path.join(WEB_DIR, 'app.css'), 'utf8');
const APP_JS = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
const CM_JS = fs.readFileSync(path.join(WEB_DIR, 'features', 'cross_mentions.js'), 'utf8');

function extractRuleBody(cssText, selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const re = new RegExp(`(?:^|\\n)\\s*${escaped}\\s*\\{([^}]+)\\}`, 'g');
  const matches = [];
  let m;
  while ((m = re.exec(cssText)) !== null) matches.push(m[1]);
  return matches;
}

test('item:919 对齐契约：#articleBody 直系子块统一等宽居中，横幅/原文框/评论按钮不覆盖水平居中', () => {
  assert.match(
    CSS,
    /#articleBody\s*>\s*\*\{[^}]*width:100%[^}]*max-width:var\(--reader-maxw\)[^}]*margin-left:auto[^}]*margin-right:auto/,
    '#articleBody > * 必须强制 width:100%、max-width:var(--reader-maxw) 且左右 margin:auto',
  );

  const bannerRules = extractRuleBody(CSS, '.preview-detail-banner');
  assert.ok(bannerRules.length >= 1, '缺少 .preview-detail-banner 样式');
  for (const body of bannerRules) {
    assert.doesNotMatch(body, /(?:^|;)\s*margin\s*:/, '.preview-detail-banner 不得使用 margin 简写覆盖水平 auto 居中');
    assert.match(body, /margin-top:18px/, '.preview-detail-banner 应只设置垂直 margin-top');
  }

  const origNoticeRules = extractRuleBody(CSS, '.art-orig-notice');
  assert.ok(origNoticeRules.length >= 1, '缺少 .art-orig-notice 样式');
  for (const body of origNoticeRules) {
    assert.doesNotMatch(body, /(?:^|;)\s*margin\s*:/, '.art-orig-notice 不得使用 margin 简写覆盖水平 auto 居中');
  }

  const artOrigRules = extractRuleBody(CSS, '.art-orig');
  assert.ok(artOrigRules.length >= 1, '缺少 .art-orig 样式');
  for (const body of artOrigRules) {
    assert.doesNotMatch(body, /max-width:100%/, '.art-orig 不得用 max-width:100% 冲破 --reader-maxw 阅读列宽');
    assert.match(body, /max-width:var\(--reader-maxw\)/, '.art-orig 应锁定 --reader-maxw 阅读列宽');
  }

  const cMoreRules = extractRuleBody(CSS, '.c-more');
  assert.ok(cMoreRules.length >= 1, '缺少 .c-more 样式');
  assert.match(cMoreRules[0], /width:100%/, '.c-more 应覆盖 .more-btn 的 calc(100% - 32px) 与阅读列齐平');

  const coverFallbackRules = extractRuleBody(CSS, '.img-fallback.is-cover');
  assert.ok(coverFallbackRules.length >= 1, '缺少 .img-fallback.is-cover 样式');
  assert.doesNotMatch(coverFallbackRules[0], /(?:^|;)\s*margin\s*:/, '.img-fallback.is-cover 不得使用 margin 简写');
});

test('item:919 去重契约：仅预览详情展示 preview-detail-banner 时不再重复输出底部 a.d-src 大按钮', () => {
  // 保持原有 previewDetailBannerHTML 签名与文案契约
  assert.match(
    APP_JS,
    /function previewDetailBannerHTML\(it\)\s*\{\s*if \(!L\.isPreviewOnlyPost \|\| !L\.isPreviewOnlyPost\(it\)\) return '';/,
  );
  // artActions 收到 hasPreviewBanner 时仅返回隐藏 fav-slot，不重复渲染 .actions / a.d-src
  assert.match(
    APP_JS,
    /function artActions\(it,\s*opts\s*=\s*\{\}\)\s*\{[\s\S]*?if \(opts\.hasPreviewBanner\) return slot;/,
  );
  // post 分支将 previewBanner 显式传入 artActions
  assert.match(
    APP_JS,
    /if \(it\.kind === 'post'\)\s*\{\s*const previewBanner = previewDetailBannerHTML\(it\);[\s\S]*?artActions\(it,\s*\{hasPreviewBanner:\s*Boolean\(previewBanner\)\}\)/,
  );

  // 验证 lib.js postDetailHTML 自身不会渲染任何 a.d-src 主按钮（覆盖预览博客、全文博客、长帖、视频帖）
  const samples = [
    {
      id: 'blog-macstories:1',
      kind: 'post',
      source_id: 'blog-macstories',
      title: 'MacStories 预览文章',
      summary: '这是一篇仅预览博客的摘要。',
      body: '',
      blocks: [],
      url: 'https://www.macstories.net/stories/test/',
      published_at: '2026-12-23T10:00:00+08:00',
      lang: 'zh',
      translated: true,
      chinese_release: true,
      blogger: {platform: 'blog', handle: 'macstories', display_name: 'MacStories'},
    },
    {
      id: 'blog-simonwillison:1',
      kind: 'post',
      source_id: 'blog-simonwillison',
      title: '全文博客示例',
      summary: '全文摘要。',
      body: '完整博客正文内容。',
      blocks: [{type: 'p', text: '完整博客正文段落。'}],
      url: 'https://simonwillison.net/2026/Dec/23/test/',
      published_at: '2026-12-23T10:00:00+08:00',
      lang: 'zh',
      translated: false,
      chinese_release: true,
      blogger: {platform: 'blog', handle: 'simonwillison', display_name: 'Simon Willison'},
    },
    {
      id: 'yt-demo:1',
      kind: 'post',
      source_id: 'yt-demo',
      title: '视频帖示例',
      summary: '视频简介。',
      body: '视频简介。',
      url: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
      published_at: '2026-12-23T10:00:00+08:00',
      lang: 'zh',
      translated: false,
      chinese_release: true,
      blogger: {
        platform: 'youtube',
        handle: 'demo',
        display_name: 'Demo Channel',
        media: [{type: 'youtube', url: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', preview_url: 'https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg'}],
      },
    },
  ];
  assert.equal(L.isPreviewOnlyPost(samples[0]), true);
  assert.equal(L.isPreviewOnlyPost(samples[1]), false);
  assert.equal(L.isPreviewOnlyPost(samples[2]), false);
  for (const sample of samples) {
    const html = L.postDetailHTML(sample, {platformName: '博客'});
    assert.doesNotMatch(html, /class="[^"]*\bd-src\b/, `${sample.id} 的 postDetailHTML 不应自带 .d-src 主按钮`);
    assert.doesNotMatch(html, /data-preview-banner/, `${sample.id} 的 postDetailHTML 不应重复渲染预览横幅`);
  }
});

test('item:919 划词复制契约：详情页开放 user-select:text，不拦右键菜单，有选区或修饰键不误触单键快捷键', () => {
  // CSS 强制为 #articleView 详情页内容（含 .tweet / .quote / .art-cross-mentions）开放划词复制
  assert.match(
    CSS,
    /#articleView \.article-body,#articleView \.article-body \.tweet,#articleView \.article-body \.quote,#articleView \.article-body \.art-cross-mentions[^{]*\{[^}]*-webkit-touch-callout:default;-webkit-user-select:text;user-select:text/,
  );
  // 纯控件按钮仍保持不可选，不破坏交互
  assert.match(
    CSS,
    /#articleView \.article-body :is\([^)]*\.orig-btn[^)]*\.b-code-copy[^)]*\.d-src[^)]*\)\{-webkit-user-select:none;user-select:none\}/,
  );
  // contextmenu 放行 #articleView
  assert.match(
    APP_JS,
    /app\.addEventListener\('contextmenu',\s*e\s*=>\s*\{\s*if\s*\(!e\.target\.closest\('#articleView'\)/,
  );
  // 存在 hasActiveTextSelection 守卫，并保护 keydown 单键快捷键与文章内触摸手势
  assert.match(APP_JS, /function hasActiveTextSelection\(\)/);
  assert.match(
    APP_JS,
    /if \(inField \|\| e\.metaKey \|\| e\.ctrlKey \|\| e\.altKey \|\| hasActiveTextSelection\(\)\) return;/,
  );
  assert.match(APP_JS, /if \(inArticle && hasActiveTextSelection\(\)\)\s*\{\s*g = null;\s*return;\s*\}/);
  // cross_mentions 点击放行划词
  assert.match(CM_JS, /if \(sel && !sel\.isCollapsed && btn\.contains\(sel\.anchorNode\)\) return;/);
});

// 拾光资讯 v2（item:677）：三栏工作台骨架 × 无重卡列表流 × 渠道/平台图标契约测试。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB_DIR = path.join(__dirname, '../web-v11');
const ICONS_DIR = path.join(WEB_DIR, 'icons');
const css = fs.readFileSync(path.join(WEB_DIR, 'app.css'), 'utf8');
const html = fs.readFileSync(path.join(WEB_DIR, 'index.html'), 'utf8');

const DESIGN_ASSETS = path.join(__dirname, '../docs/archive/design-news-d/assets');
const CHANNEL_FILES = {news: 'world', finance: 'fin', ai: 'ai', gadgets: 'digital', tools: 'tools'};
const PLATFORMS = ['telegram', 'x', 'weibo', 'jike', 'wechat', 'youtube', 'blog', 'zhihu', 'baidu', 'bilibili'];

test('v2 图标资产：5 频道为 Lucide 24×24 1.6px 线性 SVG，10 平台微标纯 currentColor 无硬编码色值', () => {
  for (const [key, slot] of Object.entries(CHANNEL_FILES)) {
    const svg = fs.readFileSync(path.join(ICONS_DIR, `${key}.svg`), 'utf8');
    assert.match(svg, /viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1\.6" stroke-linecap="round" stroke-linejoin="round"/);
    assert.doesNotMatch(svg, /#[0-9a-fA-F]{3,8}\b|linearGradient/i);
    assert.equal(L.CHANNEL_ICONS[key], slot);
    assert.ok(L.channelIcon(key).includes(L.ICON_PATHS[slot]), `频道 ${key} 内联图标必须与 ${slot} 一致`);
  }
  for (const key of PLATFORMS) {
    const svg = fs.readFileSync(path.join(ICONS_DIR, `${key}.svg`), 'utf8');
    assert.equal(svg, fs.readFileSync(path.join(DESIGN_ASSETS, 'platforms', `${key}.svg`), 'utf8'), `${key}.svg 必须是 4.1 的平台标志`);
    assert.match(svg, /viewBox="0 0 24 24" fill="currentColor"/);
    assert.doesNotMatch(svg, /#[0-9a-fA-F]{3,8}\b|linearGradient/i, `${key}.svg 禁止硬编码色值或渐变`);
    assert.ok(svg.includes(L.PLATFORM_ICONS[key].svg), `${key} 平台图形必须与 lib.js 保持一致`);
  }
  assert.deepEqual(Object.keys(L.PLATFORM_ICONS).sort(), [...PLATFORMS].sort());
  assert.equal(L.channelIconKey('current'), 'news');
  assert.equal(L.channelIconKey('tech-ai'), 'ai');
  assert.equal(L.channelIconKey('digital'), 'gadgets');
  assert.equal(L.channelIconKey('unknown-extra'), 'tools', '扩展频道兜底复用「工具与项目」图标');
  assert.equal(L.CHANNEL_SVGS, undefined, '旧的 20×20 渠道矢量表已拿掉');
});

test('v3.0 瑞士锐报双主题令牌、三栏工作台骨架与 44px 热区契约', () => {
  assert.match(html, /<meta name="theme-color" content="#0B0D10" media="\(prefers-color-scheme: dark\)">/);
  assert.match(html, /<meta name="theme-color" content="#FFFFFF" media="\(prefers-color-scheme: light\)">/);
  assert.match(html, /<aside class="pane-nav" id="paneNav"/);
  assert.match(html, /<section class="pane-list" id="paneList"/);
  assert.match(html, /<main class="pane-reader" id="readerPane"/);
  assert.equal((html.match(/data-desk-view="/g) || []).length, 5);
  assert.equal((html.match(/data-view="/g) || []).length, 5);
  assert.match(html, /<button data-view="brief" type="button">[\s\S]*?<b>简报<\/b><\/button>/);
  assert.match(html, /<div id="channelRoot" class="feed-root"><nav class="chips ch-bar" id="chBar"/);

  for (const re of [/--nav-bg:#F7F7F7/, /--list-bg:#FFFFFF/, /--reader-bg:#FFFFFF/, /--accent:#C83A3A/,
    /--nav-bg:#14171D/, /--list-bg:#0B0D10/, /--reader-bg:#0B0D10/, /--accent:#FF6A3D/,
    /--wb-nav-w:232px/, /--wb-list-w:344px/]) assert.match(css, re);

  assert.doesNotMatch(css, /--ch-[a-z]+-(fg|bg)|--av\d-(bg|fg|bd)|--p-fg|--p-bg|\[data-ch="|\[data-av-tone=/);
  assert.doesNotMatch(css, /\.feed-list \.chunk\{[^}]*repeat\([23],/);
  assert.match(css, /@media \(min-width:1024px\)\{\s*\.app\{grid-template-columns:var\(--wb-nav-w\) var\(--wb-list-w\) minmax\(0,1fr\)\}/);
  assert.match(css, /\.act-btn::after,\.act-bar \.metrics \.n\[data-open-comments\]::after\{[^}]*width:max\(100%,44px\)[^}]*height:max\(100%,44px\)/);
  assert.doesNotMatch(css, /transition\s*:\s*all\b/i, '严禁使用 transition: all');
});

test('v2 无重卡新闻流与博主卡 DOM 契约：去重底栏/#频道药丸、保留博主翻译中骨架与互动栏', () => {
  const newsItem = {
    id: 'openai-blog:1', kind: 'news', channel: 'tech-ai', source_id: 'openai-blog', source_name: 'OpenAI Blog',
    title: '合成中文标题', summary: '合成中文摘要。', body: '合成中文正文。',
    url: 'https://openai.com/news/1', published_at: '2026-12-08T01:00:00Z', lang: 'zh', translated: true,
    chinese_release: true,
  };
  const newsRow = L.feedRowHTML(newsItem);
  assert.doesNotMatch(newsRow, /news-av|topic-chip|card-act-bar|看原文/);
  assert.match(newsRow, /<div class="f-meta"><span class="src-mark" data-av-tone="[1-6]" aria-hidden="true">O<\/span><span class="src">OpenAI Blog<\/span><span class="tag mt-badge"[^>]*>译<\/span><span class="when">/);

  const bloggerPost = {
    id: 'x:scheme-m-1', kind: 'post', channel: null, source_id: 'x-demo', source_name: 'X',
    title: '', summary: '合成中文动态正文。', body: '合成中文动态正文。',
    url: 'https://x.com/demo/status/9', published_at: '2026-12-08T01:00:00Z', lang: 'en', translated: true,
    chinese_release: true,
    blogger: {
      platform: 'x', handle: 'demo', display_name: '苏明远', avatar: null, verified: true,
      metrics: {reply: 12, repost: 34, like: 56},
      quote: {handle: 'orig', display_name: '原博主', text: '', translation_pending: true, url: 'https://x.com/orig/status/1'},
    },
  };
  const blRow = L.postRowHTML(bloggerPost, 'X');
  assert.match(blRow, /class="av-wrap" data-ch="x">/, '首字色盘停用，头像外框不再带 data-av-tone');
  assert.match(blRow, /<span class="pl pl-round ch-badge" data-pl="x" style="width:18px;height:18px;[^"]*" aria-hidden="true"><svg viewBox="0 0 24 24"/, '头像角标：18 圆形平台色块');
  assert.match(blRow, /class="bl-who-l"[\s\S]*class="bl-platform">推特<\/span>[\s\S]*class="bl-who-r"[\s\S]*class="tag mt-badge"[^>]*>译<\/span>/);
  assert.match(blRow, /class="skel-lines"[\s\S]*class="skel-line w90"[\s\S]*原帖翻译中/);
  assert.match(blRow, /class="act-bar"[\s\S]*data-card-fav[\s\S]*data-card-share/);
  assert.doesNotMatch(blRow, /看原文/);
});

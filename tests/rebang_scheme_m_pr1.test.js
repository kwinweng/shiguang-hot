// 拾光资讯 PR-1：方案 M + 款 1「温润浮卡（即刻精装版）」全站骨架 × 13 渠道 Logo 体系 × 核心组件契约测试。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB_DIR = path.join(__dirname, '../web-v11');
const ICONS_DIR = path.join(WEB_DIR, 'icons');
const css = fs.readFileSync(path.join(WEB_DIR, 'app.css'), 'utf8');
const html = fs.readFileSync(path.join(WEB_DIR, 'index.html'), 'utf8');

const DESIGN_ASSETS = path.join(__dirname, '../docs/design/news-d/assets');
// D 方案：5 个频道换成 24347 功能图标，平台标志换成 4.1 的 10 个（多了百度、B 站）
const CHANNEL_FILES = {news: 'world', finance: 'fin', ai: 'ai', gadgets: 'digital', tools: 'tools'};
const PLATFORMS = ['telegram', 'x', 'weibo', 'jike', 'wechat', 'youtube', 'blog', 'zhihu', 'baidu', 'bilibili'];

test('D 方案图标资产：web-v11/icons 与设计素材逐字一致，纯 currentColor，不带硬编码色值', () => {
  for (const [key, slot] of Object.entries(CHANNEL_FILES)) {
    const svg = fs.readFileSync(path.join(ICONS_DIR, `${key}.svg`), 'utf8');
    assert.equal(svg, fs.readFileSync(path.join(DESIGN_ASSETS, 'icons', `${slot}.svg`), 'utf8'), `${key}.svg 必须是 24347 的 ${slot}`);
    assert.equal(L.CHANNEL_ICONS[key], slot);
    assert.ok(L.channelIcon(key).includes(L.ICON_PATHS[slot]), `频道 ${key} 内联图标必须与 ${slot}.svg 一致`);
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

test('D 方案令牌、620px 单列新闻/博主、左 68px 悬浮轨；渠道色与首字色盘停用', () => {
  // theme-color 跟 D 方案画布
  assert.match(html, /<meta name="theme-color" content="#0B0D12" media="\(prefers-color-scheme: dark\)">/);
  assert.match(html, /<meta name="theme-color" content="#F4F5F7" media="\(prefers-color-scheme: light\)">/);
  // 外壳只有一个导航容器：手机 44px 单行顶栏 / 桌面 68px 左轨（5 主入口）；手机底栏同步 5 项含「简报」
  assert.match(html, /<header class="top" id="top">\s*<button type="button" class="rail-logo"/);
  assert.doesNotMatch(html, /nav-shell|navShell|desk-rail/, '不再有全宽 nav-shell 横线和第二个 fixed 左轨');
  assert.equal((html.match(/data-desk-view="/g) || []).length, 5);
  assert.equal((html.match(/data-view="/g) || []).length, 5);
  assert.match(html, /<button data-view="brief" type="button">[\s\S]*?<b>简报<\/b><\/button>/);
  // 频道胶囊条在频道滚动容器里吸顶，不再挂在全宽顶栏上
  assert.match(html, /<div id="channelRoot" class="feed-root"><nav class="chips ch-bar" id="chBar"/);

  // D 方案核心令牌（DESIGN.md 第 2 节）
  for (const re of [/--background:#0B0D12/, /--card:#151821/, /--primary:#4DA3FF/, /--ink:#F3F5F8;--on-ink:#0B0D12/,
    /--background:#F4F5F7/, /--card:#FFFFFF/, /--primary:#1868DB/, /--ink:#14161A;--on-ink:#FFFFFF/,
    /--destructive-bg:rgba\(242,121,121,\.14\)/, /--destructive-bg:rgba\(185,43,43,\.10\)/, /--col-max:620px/]) assert.match(css, re);

  // 渠道色与 6 组首字色盘停用：频道不按颜色区分，来源首字统一「品牌蓝浅底 + 品牌蓝字」
  assert.doesNotMatch(css, /--ch-[a-z]+-(fg|bg)|--av\d-(bg|fg|bd)|--p-fg|--p-bg|\[data-ch="|\[data-av-tone=/);
  assert.doesNotMatch(css, /lucide|--icon-stroke/i);
  assert.match(css, /\.src-mark\{[^}]*background:var\(--accent\);color:var\(--primary\)\}/);

  // 全站含桌面宽屏新闻频道统一居中 620px 单列流，彻底取消 2/3 列 Bento 网格
  assert.doesNotMatch(css, /\.feed-list \.chunk\{[^}]*repeat\([23],/);
  assert.match(css, /@media \(min-width:960px\)\{\s*\.top\{position:fixed;top:16px;left:calc\(50% - 352px\);width:68px/);
  assert.doesNotMatch(css, /top:338px|\.nav-shell|\.bento-hot/, '不再有两段 fixed 硬拼左轨或首屏热搜块');
  assert.match(css, /\.act-btn::after,\.act-bar \.metrics \.n::after\{[^}]*width:max\(100%,44px\)[^}]*height:max\(100%,44px\)/);
  assert.doesNotMatch(css, /transition\s*:\s*all\b/i, '严禁使用 transition: all');
});

test('款 1 新闻频道单列卡与博主卡 DOM 契约：单 Logo、莫兰迪色盘、无「看原文」互动栏、1B-1 翻译中骨架', () => {
  const newsItem = {
    id: 'openai-blog:1', kind: 'news', channel: 'tech-ai', source_id: 'openai-blog', source_name: 'OpenAI Blog',
    title: '合成中文标题', summary: '合成中文摘要。', body: '合成中文正文。',
    url: 'https://openai.com/news/1', published_at: '2026-12-08T01:00:00Z', lang: 'zh', translated: true,
    chinese_release: true,
  };
  const newsRow = L.feedRowHTML(newsItem);
  // 选项 A：顶部通栏眉标（20px 首字微标 + 来源名 + 译 | 时间），没有左侧 40px 频道徽标列
  assert.doesNotMatch(newsRow, /news-av/);
  assert.match(newsRow, /<div class="f-meta"><span class="src-mark" data-av-tone="[1-6]" aria-hidden="true">O<\/span><span class="src">OpenAI Blog<\/span><span class="tag mt-badge"[^>]*>译<\/span><span class="when">/);
  assert.match(newsRow, /class="topic-chip" data-ch="ai"><span class="hash"[^>]*>#<\/span>科技与 AI<\/span>/);
  assert.match(newsRow, /data-card-fav/);
  assert.match(newsRow, /data-card-share/);
  assert.doesNotMatch(newsRow, /看原文/);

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

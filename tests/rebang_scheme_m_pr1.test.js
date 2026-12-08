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

const ALL_13_CHANNELS = [
  'telegram', 'x', 'weibo', 'jike', 'wechat', 'youtube', 'blog', 'zhihu',
  'news', 'finance', 'ai', 'gadgets', 'tools',
];

test('13 渠道 SVG 资产全部齐全、统一 20×20 视口、纯 currentColor 且无硬编码色值或外框贴片', () => {
  for (const key of ALL_13_CHANNELS) {
    const file = path.join(ICONS_DIR, `${key}.svg`);
    assert.ok(fs.existsSync(file), `缺少图标资产: web-v11/icons/${key}.svg`);
    const svg = fs.readFileSync(file, 'utf8').trim();
    assert.match(svg, /viewBox="0 0 20 20"/, `${key}.svg 必须统一 viewBox="0 0 20 20"`);
    assert.match(svg, /currentColor/, `${key}.svg 必须使用 currentColor 继承语义色`);
    assert.doesNotMatch(svg, /#[0-9a-fA-F]{3,8}\b/, `${key}.svg 禁止硬编码色值`);
    assert.doesNotMatch(svg, /width="24"|r="12"|linearGradient/i, `${key}.svg 禁止旧外框底色或渐变`);
    assert.ok(L.CHANNEL_SVGS[key], `lib.js 缺少渠道内联矢量: ${key}`);
    assert.ok(svg.includes(L.CHANNEL_SVGS[key]), `${key}.svg 矢量核必须与 lib.js 保持一致`);
  }
  assert.equal(L.channelIconKey('current'), 'news');
  assert.equal(L.channelIconKey('tech-ai'), 'ai');
  assert.equal(L.channelIconKey('digital'), 'gadgets');
  assert.equal(L.channelIconKey('unknown-extra'), 'tools', '扩展频道兜底复用 tools 线性图标');
});

test('方案 M + 款 1 双模令牌、620px 单列新闻/博主、左 68px 悬浮轨、13 渠道与 6 组莫兰迪头像色盘契约', () => {
  // theme-color 同步更新
  assert.match(html, /<meta name="theme-color" content="#0B0D12" media="\(prefers-color-scheme: dark\)">/);
  assert.match(html, /<meta name="theme-color" content="#F5F5F7" media="\(prefers-color-scheme: light\)">/);
  // 外壳只有一个导航容器：手机 44px 单行顶栏 / 桌面 68px 左轨（5 主入口）；手机底栏同步 5 项含「简报」
  assert.match(html, /<header class="top" id="top">\s*<button type="button" class="rail-logo"/);
  assert.doesNotMatch(html, /nav-shell|navShell|desk-rail/, '不再有全宽 nav-shell 横线和第二个 fixed 左轨');
  assert.equal((html.match(/data-desk-view="/g) || []).length, 5);
  assert.equal((html.match(/data-view="/g) || []).length, 5);
  assert.match(html, /<button data-view="brief" type="button">[\s\S]*?<b>简报<\/b><\/button>/);
  // 频道胶囊条在频道滚动容器里吸顶，不再挂在全宽顶栏上
  assert.match(html, /<div id="channelRoot" class="feed-root"><nav class="chips ch-bar" id="chBar"/);

  // 双模画布与款 1 温润浮卡核心令牌
  assert.match(css, /--background:#0B0D12/);
  assert.match(css, /--card:#151821/);
  assert.match(css, /--primary:#4DA3FF/);
  assert.match(css, /--background:#F5F5F7/);
  assert.match(css, /--card:#FFFFFF/);
  assert.match(css, /--primary:#1868DB/);
  assert.match(css, /--col-max:620px/);

  // 13 渠道色板与 6 组莫兰迪色盘全定义
  for (const key of ALL_13_CHANNELS) {
    assert.match(css, new RegExp(`--ch-${key}-fg:`), `缺少 --ch-${key}-fg`);
    assert.match(css, new RegExp(`--ch-${key}-bg:`), `缺少 --ch-${key}-bg`);
    assert.match(css, new RegExp(`\\[data-ch="${key}"\\]`), `缺少 [data-ch="${key}"] 绑定`);
  }
  for (let i = 1; i <= 6; i++) {
    assert.match(css, new RegExp(`--av${i}-bg:`));
    assert.match(css, new RegExp(`--av${i}-fg:`));
    assert.match(css, new RegExp(`--av${i}-bd:`));
  }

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
  assert.match(blRow, /class="av-wrap" data-ch="x" data-av-tone="[1-6]"/);
  assert.match(blRow, /class="ch-badge"[^>]*><svg class="ch-ico" viewBox="0 0 20 20" data-ch-icon="x"/);
  assert.match(blRow, /class="bl-who-l"[\s\S]*class="bl-platform">推特<\/span>[\s\S]*class="bl-who-r"[\s\S]*class="tag mt-badge"[^>]*>译<\/span>/);
  assert.match(blRow, /class="skel-lines"[\s\S]*class="skel-line w90"[\s\S]*原帖翻译中/);
  assert.match(blRow, /class="act-bar"[\s\S]*data-card-fav[\s\S]*data-card-share/);
  assert.doesNotMatch(blRow, /看原文/);
});

// 拾光资讯 app.css 净身清债与 44px 触控热区契约回归测试。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const WEB_DIR = path.join(__dirname, '../web-v11');
const CSS_PATH = path.join(WEB_DIR, 'app.css');
const css = fs.readFileSync(CSS_PATH, 'utf8');

function walkTextFiles(dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walkTextFiles(full));
    else if (/\.(css|html|js)$/i.test(entry.name)) out.push(full);
  }
  return out;
}

test('web-v11 全目录不再出现误导旧变量别名（--gold / --on-gold / --gold-line / --fav / --warn）', () => {
  const forbidden = /--(?:gold|on-gold|gold-line|fav|warn)\b/g;
  for (const file of walkTextFiles(WEB_DIR)) {
    const content = fs.readFileSync(file, 'utf8');
    const hits = content.match(forbidden);
    assert.equal(hits, null, `${path.relative(WEB_DIR, file)} 存在禁止别名: ${hits}`);
  }
});

test('app.css 所有 var(--*) 引用均有定义且无悬空设计稿注释', () => {
  const defined = new Set(['--app-h']);
  for (const m of css.matchAll(/(--[a-zA-Z0-9_-]+)\s*:/g)) defined.add(m[1]);
  const missing = [];
  for (const m of css.matchAll(/var\((--[a-zA-Z0-9_-]+)/g)) {
    if (!defined.has(m[1])) missing.push(m[1]);
  }
  assert.deepEqual([...new Set(missing)], [], `未定义 CSS 变量: ${missing.join(', ')}`);
  assert.doesNotMatch(css, /DESIGN-SYSTEM\.md|rebang-v10\.html/, '不得保留指向不存在文件的过期注释');
});

test('app.css 业务选择器不含硬编码色值（仅 :root 令牌块可声明具体颜色）', () => {
  const lines = css.split(/\r?\n/);
  let inRoot = false;
  const leaks = [];
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.includes(':root{')) inRoot = true;
    const clean = line.replace(/\/\*.*?\*\//g, '');
    if (!inRoot) {
      const colors = clean.match(/#[0-9a-fA-F]{3,8}\b|rgba?\([^)]+\)|hsla?\([^)]+\)/g);
      if (colors) leaks.push(`L${i + 1}: ${colors.join(', ')}`);
    }
    if (inRoot && line.includes('}') && !line.includes(':root{')) inRoot = false;
  }
  assert.deepEqual(leaks, [], `业务选择器存在硬编码颜色:\n${leaks.join('\n')}`);
});

test('app.css 为 .icon-btn（含齿轮、搜索）/ .tabbar button 提供 ≥44px 透明 ::after 热区；右上角搜索是放大镜，不再写 ⌘K', () => {
  assert.match(css, /\.icon-btn::after\{[^}]*width:max\(100%,44px\)[^}]*height:max\(100%,44px\)/);
  assert.match(css, /\.tabbar button::after\{[^}]*height:max\(100%,44px\)/);
  // 2026-12-10 阿欢：「⌘K」换成放大镜（快捷键 ⌘K 照常能用），任何宽度都不再藏掉图标
  assert.doesNotMatch(css, /content:"⌘K"/);
  assert.doesNotMatch(css, /#btnSearch svg\{display:none\}/);
  assert.doesNotMatch(css, /health-entry/);
});

test('app.css 保留全部 6 档响应式断点', () => {
  const breakpoints = [
    /@media \(max-width:480px\) and \(max-height:690px\)/,
    /@media \(width < 600px\)/,
    /@media \(min-width:600px\)/,
    /@media \(min-width:768px\)/,
    /@media \(min-width:960px\)/,
    /@media \(orientation:landscape\) and \(max-height:520px\)/,
  ];
  for (const bp of breakpoints) {
    assert.match(css, bp, `缺少断点规则: ${bp}`);
  }
});

// 拾光资讯 v2（item:677）：三套纸感主题令牌、三主题对比度 ≥4.5:1、Lucide 24×24 1.6px 内联图标、平台图标组件、数黑体子集与零外部 CDN 契约回归测试（合成数据）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const L = require('../web-v11/lib.js');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
const html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const platformSpec = JSON.parse(fs.readFileSync(path.join(ROOT, 'docs/archive/design-news-d/assets/platforms/platform-icons.json'), 'utf8'));

function webFiles(dir = WEB) {
  return fs.readdirSync(dir, {withFileTypes: true}).flatMap(e => {
    const p = path.join(dir, e.name);
    return e.isDirectory() ? webFiles(p) : [p];
  });
}
function readTokenMap(block) {
  return Object.fromEntries([...block.matchAll(/(--[a-z0-9-]+):([^;]+);/g)].map(m => [m[1], m[2].trim()]));
}
function resolveToken(map, key, depth = 0) {
  if (depth > 8) return map[key] || '';
  const val = map[key];
  if (!val) return '';
  const m = val.match(/^var\((--[a-z0-9-]+)\)$/);
  return m ? resolveToken(map, m[1], depth + 1) : val;
}
function tokenBlock(theme) {
  const light = readTokenMap(css.match(/:root\{\n  color-scheme:light;([\s\S]*?)\n\}/)[1]);
  if (theme === 'light') return light;
  const sepia = readTokenMap(css.match(/html\[data-theme="sepia"\]:root\{([\s\S]*?)\n\}/)[1]);
  if (theme === 'sepia') return {...light, ...sepia};
  const dark = readTokenMap(css.match(/html\[data-theme="dark"\]:root\{([\s\S]*?)\n\}/)[1]);
  return {...light, ...dark};
}
function rgba(v) {
  const hex = v.match(/^#([0-9a-f]{6})$/i);
  if (hex) return [0, 2, 4].map(i => parseInt(hex[1].slice(i, i + 2), 16)).concat(1);
  const m = v.match(/^rgba?\(([^)]+)\)$/);
  const p = m[1].split(',').map(Number);
  return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
}
function over(top, base) { return [0, 1, 2].map(i => top[i] * top[3] + base[i] * (1 - top[3])).concat(1); }
function lum(c) { return 0.2126 * ch(c[0]) + 0.7152 * ch(c[1]) + 0.0722 * ch(c[2]); }
function ch(v) { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }
function contrast(fg, bg) { const a = lum(fg), b = lum(bg); return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05); }

test('三套纸感主题令牌按 docs/DESIGN.md v2.0 落盘（浅色默认 / 护眼 Sepia / 暖灰深色，非死黑不发蓝）', () => {
  const light = tokenBlock('light');
  assert.equal(light['--nav-bg'], '#F6F6F5');
  assert.equal(light['--list-bg'], '#FFFFFF');
  assert.equal(light['--reader-bg'], '#FFFFFF');
  const sepia = tokenBlock('sepia');
  assert.equal(sepia['--nav-bg'], '#EDE4CE');
  assert.equal(sepia['--list-bg'], '#F4ECD8');
  assert.equal(sepia['--reader-bg'], '#F4ECD8');
  const dark = tokenBlock('dark');
  assert.equal(dark['--nav-bg'], '#141414');
  assert.equal(dark['--list-bg'], '#181818');
  assert.equal(dark['--reader-bg'], '#121212');
  assert.equal(dark['--border'], 'rgba(255,255,255,.08)');
  for (const t of [light, sepia, dark]) {
    assert.ok(t['--ink'] && t['--on-ink'] && t['--destructive-bg'] && t['--ink-read']);
  }
});

test('文字对比度：三套主题（浅色 / 护眼 / 暖灰深色）正文、次文字、弱文字、已读文字与状态色全部 ≥ 4.5:1', () => {
  for (const theme of ['light', 'sepia', 'dark']) {
    const t = tokenBlock(theme);
    const surfaces = ['--nav-bg', '--list-bg', '--reader-bg', '--surface-subtle', '--nav-active'].map(k => rgba(resolveToken(t, k)));
    for (const fg of ['--ink', '--ink-body', '--ink-secondary', '--ink-muted', '--ink-read']) {
      for (const bg of surfaces) {
        const c = contrast(rgba(resolveToken(t, fg)), bg);
        assert.ok(c >= 4.5, `${theme} ${fg} ${c.toFixed(2)}`);
      }
    }
    const listBg = rgba(resolveToken(t, '--list-bg'));
    assert.ok(contrast(rgba(resolveToken(t, '--accent')), over(rgba(resolveToken(t, '--accent-soft')), listBg)) >= 4.5, `${theme} accent on accent-soft`);
    for (const [fg, bg] of [['--ok', '--ok-bg'], ['--warning', '--warning-bg'], ['--destructive', '--destructive-bg']]) {
      const c = contrast(rgba(resolveToken(t, fg)), over(rgba(resolveToken(t, bg)), listBg));
      assert.ok(c >= 4.5, `${theme} ${fg} on ${bg} ${c.toFixed(2)}`);
    }
    assert.ok(contrast(rgba(resolveToken(t, '--on-ink')), rgba(resolveToken(t, '--ink'))) >= 4.5, `${theme} 选中墨色`);
    assert.ok(contrast(rgba(resolveToken(t, '--primary-foreground')), rgba(resolveToken(t, '--primary'))) >= 4.5, `${theme} 主按钮`);
  }
});

test('平台图标：10 个平台的配色与 platform-icons.json 一致，图形与色块对比度 ≥ 3:1（三主题与选中态反转都过）', () => {
  assert.deepEqual(Object.keys(L.PLATFORM_ICONS).sort(), Object.keys(platformSpec).sort());
  for (const [key, spec] of Object.entries(platformSpec)) {
    const p = L.PLATFORM_ICONS[key];
    assert.equal(p.label, spec.label);
    assert.equal(p.scale, spec.tile_scale);
    assert.deepEqual(p.light, [spec.light.bg, spec.light.fg]);
    assert.deepEqual(p.dark, [spec.dark.bg, spec.dark.fg]);
    for (const [bg, fg] of [p.light, p.dark]) assert.ok(contrast(rgba(fg), rgba(bg)) >= 3, `${key} ${bg}/${fg}`);
    const tile = L.platformIcon(key, 20);
    assert.match(tile, new RegExp(`^<span class="pl pl-tile" data-pl="${key}" style="width:20px;height:20px;--pl-lb:${p.light[0]};--pl-lf:${p.light[1]};--pl-db:${p.dark[0]};--pl-df:${p.dark[1]}" aria-hidden="true"><svg viewBox="0 0 24 24" fill="currentColor" style="width:([\\d.]+)%;height:\\1%">`));
    const pct = Number(tile.match(/width:([\d.]+)%/)[1]);
    assert.ok(Math.abs(pct - spec.tile_scale / 0.94 * 100) < 0.1, `${key} 图形占色块 ${pct}`);
  }
  assert.match(L.platformIcon('x', 18, 'round', 'ch-badge'), /^<span class="pl pl-round ch-badge" data-pl="x" style="width:18px;height:18px;--pl-lb:/);
  const mono = L.platformIcon('baidu', 14, 'mono');
  assert.match(mono, /^<span class="pl pl-mono" data-pl="baidu" style="width:14px;height:14px" aria-hidden="true"><svg [^>]*style="width:100%;height:100%">/);
  assert.doesNotMatch(mono, /#[0-9A-F]{6}/i);
  assert.match(css, /\.bl-chip\.on \.pl\{background:var\(--pl-db\);color:var\(--pl-df\)\}/);
  assert.match(css, /html\[data-theme="dark"\] \.bl-chip\.on \.pl\{background:var\(--pl-lb\);color:var\(--pl-lf\)\}/);
  assert.match(css, /\.pl-tile\{border-radius:28%\}/);
});

test('红队：未知平台只显示文字、不报错，也不拿别的图标顶替', () => {
  for (const id of ['grok', 'mastodon', '', null, undefined, '__proto__', 'constructor', 'toString', 'X ', ' Weibo']) {
    const out = L.platformIcon(id, 20);
    if (['X ', ' Weibo'].includes(id)) assert.match(out, /data-pl="(x|weibo)"/, `大小写和空格归一：${id}`);
    else assert.equal(out, '', `未知平台 ${String(id)} 不出图标`);
  }
  assert.equal(L.platformKey('feed'), 'blog', 'RSS 来源用博客标志');
  const post = {
    id: 'mastodon:1', kind: 'post', channel: null, source_id: 'mastodon', source_name: '长毛象', title: '', summary: '合成内容', body: '合成内容',
    url: 'https://example.test/1', published_at: '2026-12-08T01:00:00Z', lang: 'zh', translated: false,
    blogger: {platform: 'mastodon', handle: 'a', display_name: '合成博主', avatar: null},
  };
  const row = L.postRowHTML(post, '长毛象');
  assert.doesNotMatch(row, /class="pl |ch-badge/, '没有图标的平台不出头像角标');
  assert.match(row, /class="bl-platform">长毛象<\/span>/, '平台名文字照常显示');
  const hot = L.hotsearchHTML({providers: [{id: 'douyin', name: '抖音热榜', status: 'ok', fetched_at: null, items: [{rank: 1, title: 't', url: 'https://example.test/d'}]}]}, null, false);
  assert.match(hot, /class="on"><b>抖音<\/b>/, '热搜里没有图标的平台只显示名字');
});

test('红队：频道或功能图标缺失时不抛错——全站功能图标统一 24×24、1.6px 线性内联 SVG', () => {
  assert.match(L.channelIcon('brand-new-channel'), /data-ch-icon="tools"/);
  assert.match(L.channelIcon(null), /data-ch-icon="tools"/);
  for (const name of ['nope', 'bookmark', 'flame', 'lucide', '__proto__', 'constructor', '']) assert.equal(L.icon(name), '', name);
  const slots = ['channel', 'blogger', 'brief', 'hot', 'fav', 'health', 'settings', 'refresh', 'search', 'more', 'close', 'back', 'left', 'right', 'down',
    'world', 'fin', 'ai', 'digital', 'tools', 'share', 'link', 'ulink', 'copy', 'comment', 'repost', 'like', 'view', 'play', 'check',
    'filter', 'rows', 'cols', 'top', 'history', 'clear', 'calendar', 'ok', 'warn', 'fail', 'all', 'moon', 'sun', 'sepia', 'panelLeft', 'panelOpen', 'checkAll', 'menu'];
  for (const s of slots) {
    assert.ok(L.ICON_PATHS[s], `${s} 路径存在`);
    assert.match(L.icon(s), new RegExp(`^<svg class="ico ico-${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1\\.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">`));
  }
});

test('红队：字库外的标题整段回退系统粗体，不混排', () => {
  for (const t of ['拾光资讯', '博主', '每日简报', '热搜', '收藏', '来源健康', '还没有收藏', '没找到相关内容', '网络断开了', '没加载出来', '最近搜过', '找到 12 条',
    '12月', '周一', '2026', ' 博主 ']) assert.equal(L.shClass(t), 'sh', t);
  for (const t of ['科技与 AI', 'AI 与工程实践', '时事', '拾光资讯!', '博主😀', '𠮷', '', '   ', null, undefined, '收藏​']) {
    assert.equal(L.shClass(t), 'sh-off', `「${String(t)}」有字库外的字，整段用系统粗体`);
  }
  assert.match(css, /@font-face\{font-family:ShuHei;src:url\("fonts\/shuhei\.woff2\?v=[0-9a-f]{10}"\) format\("woff2"\);font-weight:400 900;font-style:normal;font-display:swap\}/);
  assert.match(css, /\.sh\{font-family:ShuHei,"PingFang SC",[^}]*font-weight:700;font-synthesis:none/);
  assert.match(css, /\.sh-off\{font-weight:700\}/);
  const sh = [...html.matchAll(/<([a-z0-9]+)[^>]*class="(?:[^"]* )?sh(?: [^"]*)?"[^>]*>/g)].map(m => m[0]);
  assert.equal(sh.length, 1, sh.join('\n'));
  assert.ok(sh.every(tag => !/^<(button|p|a)\b/.test(tag)));
});

test('数黑体子集 ≤ 40KB，字表与 lib.js 一致，CSS 版本号跟着文件内容走', () => {
  const font = fs.readFileSync(path.join(WEB, 'fonts/shuhei.woff2'));
  assert.ok(font.length <= 40 * 1024, `${font.length} 字节`);
  assert.equal(font.subarray(0, 4).toString('latin1'), 'wOF2');
  const v = crypto.createHash('sha256').update(font).digest('hex').slice(0, 10);
  assert.match(css, new RegExp(`fonts/shuhei\\.woff2\\?v=${v}"`), '换字表后改 CSS 里的版本号，避免旧缓存缺字');
  const script = fs.readFileSync(path.join(ROOT, 'tools/build_shuhei_subset.py'), 'utf8');
  const consts = ['PAGE_TITLES', 'EMPTY_TITLES', 'SECTION_TITLES', 'DIGITS_AND_DATES'].map(name => script.match(new RegExp(`^${name} = (.+)$`, 'm'))[1]);
  const listed = consts.flatMap(line => [...line.matchAll(/'([^']+)'/g)].map(m => m[1]));
  const chars = [...new Set(listed.join(''))].sort().join('');
  assert.equal(L.SHUHEI_CHARS, chars);
});

test('零外部字库 / 图标 CDN；除 app.css 三套主题令牌、平台图标配置和 theme-color 外没有写死的颜色', () => {
  const cdnRe = /(?:fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|zeoseven\.com|lucide\.dev)/i;
  for (const f of webFiles()) {
    if (!/\.(html|js|css|svg|json|webmanifest)$/.test(f)) continue;
    assert.doesNotMatch(fs.readFileSync(f, 'utf8'), cdnRe, path.relative(ROOT, f));
  }
  const outside = css
    .replace(/:root\{[\s\S]*?\n\}/, '')
    .replace(/html\[data-theme="sepia"\]:root\{[\s\S]*?\n\}/, '')
    .replace(/html\[data-theme="dark"\]:root\{[\s\S]*?\n\}/, '')
    .replace(/@media \(prefers-color-scheme:dark\)\{:not\(\[data-theme\]\):root\{[\s\S]*?\}\}/, '')
    .replace(/\/\*[\s\S]*?\*\//g, '');
  assert.doesNotMatch(outside, /#[0-9a-f]{3,8}\b|rgba?\(|hsla?\(/i);
  const lib = fs.readFileSync(path.join(WEB, 'lib.js'), 'utf8');
  const cfgStart = lib.indexOf('const PLATFORM_ICONS = {'), cfgEnd = lib.indexOf('};', cfgStart);
  assert.doesNotMatch(lib.slice(0, cfgStart) + lib.slice(cfgEnd), /#[0-9A-F]{6}\b/i, 'lib.js 只有平台图标配置带颜色');
  for (const f of ['app.js', 'health.js', 'features/brief.js', 'features/favorites.js', 'features/search.js']) {
    assert.doesNotMatch(fs.readFileSync(path.join(WEB, f), 'utf8'), /#[0-9A-F]{6}\b|rgba?\(\d/i, f);
  }
  const htmlColors = [...html.matchAll(/#[0-9A-F]{6}\b/gi)].map(m => m.index);
  for (const i of htmlColors) assert.match(html.slice(html.lastIndexOf('<', i), i), /<meta name="theme-color" content="$/);
});

test('v2 列表排版与零 transition:all 契约：标题 2 行截断、摘要 2 行截断、56×56 右侧小方图', () => {
  assert.match(css, /\.feed-row h3\{[^}]*-webkit-line-clamp:2;/);
  assert.match(css, /\.feed-row \.sum\{[^}]*-webkit-line-clamp:2;/);
  assert.match(css, /\.f-body \.thumb\{width:56px;height:56px;border-radius:8px;/);
  assert.match(css, /\.tabbar button\.on\{color:var\(--accent\)\}/);
  assert.match(css, /\.nav-item\.on\{background:var\(--nav-active\);color:var\(--ink\);font-weight:650\}/);
  assert.doesNotMatch(css, /transition\s*:\s*all\b/);
});

// 拾光资讯 D「醒目饱满」第一笔：颜色令牌、iconfont 24347、平台图标组件、数黑体子集、字号底线的契约与红队边界样本（全部合成数据）。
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
const design = JSON.parse(fs.readFileSync(path.join(ROOT, 'docs/design/news-d/tokens.json'), 'utf8'));
const platformSpec = JSON.parse(fs.readFileSync(path.join(ROOT, 'docs/design/news-d/assets/platforms/platform-icons.json'), 'utf8'));

function webFiles(dir = WEB) {
  return fs.readdirSync(dir, {withFileTypes: true}).flatMap(e => {
    const p = path.join(dir, e.name);
    return e.isDirectory() ? webFiles(p) : [p];
  });
}
function tokenBlock(scheme) {
  const dark = css.match(/:root\{\n  color-scheme:dark;([\s\S]*?)\n\}/)[1];
  const light = css.match(/@media \(prefers-color-scheme:light\)\{:root\{([\s\S]*?)\}\}/)[1];
  const read = block => Object.fromEntries([...block.matchAll(/(--[a-z0-9-]+):([^;]+);/g)].map(m => [m[1], m[2].trim()]));
  return scheme === 'dark' ? read(dark) : {...read(dark), ...read(light)};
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

test('令牌按 DESIGN.md 第 2 节取值，深浅两套都有 --ink / --on-ink / --destructive-bg', () => {
  const map = {
    '--background': 'bg', '--canvas': 'bg', '--card': 'card', '--sheet': 'card', '--muted': 'muted', '--border': 'line',
    '--card-border': 'line', '--border-strong': 'line2', '--foreground': 'fg', '--foreground-soft': 'fg2', '--muted-foreground': 'mf',
    '--muted-foreground-2': 'mf2', '--primary': 'pri', '--accent': 'pri_soft', '--accent-border': 'pri_line', '--primary-foreground': 'on_pri',
    '--ink': 'ink', '--on-ink': 'on_ink', '--ok': 'ok', '--ok-bg': 'ok_soft', '--warning': 'warn', '--warning-bg': 'warn_soft',
    '--destructive': 'bad', '--destructive-bg': 'bad_soft', '--canvas-glass': 'glass', '--shadow-card': 'sh',
  };
  for (const scheme of ['dark', 'light']) {
    const t = tokenBlock(scheme);
    for (const [v, k] of Object.entries(map)) assert.equal(t[v], design[scheme][k], `${scheme} ${v}`);
  }
});

test('文字对比度：所有文字色在底色、卡片、弱底上 ≥ 4.5:1；状态色在自己的浅底上 ≥ 4.5:1；深浅都过', () => {
  for (const scheme of ['dark', 'light']) {
    const t = tokenBlock(scheme);
    const surfaces = ['--background', '--card', '--muted'].map(k => rgba(t[k]));
    for (const fg of ['--foreground', '--foreground-soft', '--muted-foreground', '--muted-foreground-2', '--primary']) {
      for (const bg of surfaces) assert.ok(contrast(rgba(t[fg]), bg) >= 4.5, `${scheme} ${fg} ${contrast(rgba(t[fg]), bg).toFixed(2)}`);
    }
    // 品牌蓝浅底上的品牌蓝字（首字方块、频道翻法按钮）都在卡片上，≥ 4.5；底栏 / 左轨胶囊里只有图标，按非文字 ≥ 3:1
    assert.ok(contrast(rgba(t['--primary']), over(rgba(t['--accent']), rgba(t['--card']))) >= 4.5, `${scheme} primary on accent/card`);
    for (const base of ['--background', '--canvas-glass']) {
      const bg = over(rgba(t['--accent']), over(rgba(t[base]), rgba(t['--background'])));
      assert.ok(contrast(rgba(t['--primary']), bg) >= 3, `${scheme} 胶囊图标 on ${base}`);
    }
    for (const [fg, bg] of [['--ok', '--ok-bg'], ['--warning', '--warning-bg'], ['--destructive', '--destructive-bg']]) {
      const c = contrast(rgba(t[fg]), over(rgba(t[bg]), rgba(t['--card'])));
      assert.ok(c >= 4.5, `${scheme} ${fg} on ${bg} ${c.toFixed(2)}`);
    }
    assert.ok(contrast(rgba(t['--on-ink']), rgba(t['--ink'])) >= 4.5, `${scheme} 芯片选中墨色`);
    assert.ok(contrast(rgba(t['--primary-foreground']), rgba(t['--primary'])) >= 4.5, `${scheme} 主按钮`);
  }
});

test('平台图标：10 个平台的配色与 platform-icons.json 一致，图形与色块对比度 ≥ 3:1（深浅、芯片选中反转都过）', () => {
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
  // 三种样式：色块 / 圆形色块 / 单色（单色不带品牌色）
  assert.match(L.platformIcon('x', 18, 'round', 'ch-badge'), /^<span class="pl pl-round ch-badge" data-pl="x" style="width:18px;height:18px;--pl-lb:/);
  const mono = L.platformIcon('baidu', 14, 'mono');
  assert.match(mono, /^<span class="pl pl-mono" data-pl="baidu" style="width:14px;height:14px" aria-hidden="true"><svg [^>]*style="width:100%;height:100%">/);
  assert.doesNotMatch(mono, /#[0-9A-F]{6}/i);
  // 芯片选中时取另一套主题的取值：深色默认用浅色套，浅色主题下用深色套
  assert.match(css, /\.bl-chip\.on \.pl\{background:var\(--pl-lb\);color:var\(--pl-lf\)\}/);
  assert.match(css, /@media \(prefers-color-scheme:light\)\{\.bl-chip\.on \.pl\{background:var\(--pl-db\);color:var\(--pl-df\)\}\}/);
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

test('红队：频道或功能图标缺失时不抛错——未知频道兜底「工具与项目」，未知图标名输出空串', () => {
  assert.match(L.channelIcon('brand-new-channel'), /data-ch-icon="tools"/);
  assert.match(L.channelIcon(null), /data-ch-icon="tools"/);
  for (const name of ['nope', 'bookmark', 'flame', 'lucide', '__proto__', 'constructor', '']) assert.equal(L.icon(name), '', name);
  // 用到的槽位都在 24347 导出里（DESIGN.md 第 4 节表格）
  const slots = ['channel', 'blogger', 'brief', 'hot', 'fav', 'health', 'refresh', 'search', 'more', 'close', 'back', 'left', 'right', 'down',
    'world', 'fin', 'ai', 'digital', 'tools', 'share', 'link', 'ulink', 'copy', 'comment', 'repost', 'like', 'view', 'play', 'check',
    'filter', 'rows', 'cols', 'top', 'history', 'clear', 'calendar', 'ok', 'warn', 'fail'];
  for (const s of slots) {
    const svg = fs.readFileSync(path.join(ROOT, 'docs/design/news-d/assets/icons', `${s}.svg`), 'utf8');
    assert.ok(svg.replace(/\s*\/>/g, '/>').includes(L.ICON_PATHS[s]), `${s} 与导出 SVG 一致`);
    assert.match(L.icon(s), new RegExp(`^<svg class="ico ico-${s}" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true">`));
  }
  // 卡片收藏 / 分享仍由 cardActionButtonsHTML 输出，只换图标
  const row = L.feedRowHTML({id: 'a:1', kind: 'news', channel: 'current', source_id: 'a', source_name: 'A', title: 't', summary: 's', body: 'b',
    url: 'https://example.test/a', published_at: '2026-12-08T01:00:00Z', lang: 'zh', translated: false});
  assert.match(row, /data-card-fav aria-label="收藏" aria-pressed="false"><svg class="ico ico-fav"/);
  assert.match(row, /data-card-share aria-label="分享"><svg class="ico ico-share"/);
});

test('红队：字库外的标题整段回退系统粗体，不混排', () => {
  for (const t of ['拾光资讯', '博主', '每日简报', '热搜', '收藏', '来源健康', '还没有收藏', '没找到相关内容', '网络断开了', '没加载出来', '最近搜过', '找到 12 条',
    '12月', '周一', '2026', ' 博主 ']) assert.equal(L.shClass(t), 'sh', t);
  for (const t of ['科技与 AI', 'AI 与工程实践', '时事', '拾光资讯!', '博主😀', '𠮷', '', '   ', null, undefined, '收藏​']) {
    assert.equal(L.shClass(t), 'sh-off', `「${String(t)}」有字库外的字，整段用系统粗体`);
  }
  // 系统粗体与数黑体同为一个字重；字体声明覆盖 400–900，加载前、断网时回退字体也是粗体
  assert.match(css, /@font-face\{font-family:ShuHei;src:url\("fonts\/shuhei\.woff2\?v=[0-9a-f]{10}"\) format\("woff2"\);font-weight:400 900;font-style:normal;font-display:swap\}/);
  assert.match(css, /\.sh\{font-family:ShuHei,"PingFang SC",[^}]*font-weight:700;font-synthesis:none/);
  assert.match(css, /\.sh-off\{font-weight:700\}/);
  // 数黑体不进正文、摘要、按钮：只挂在页面标题上（第二笔再加分区标题、大数字、空状态标题）
  const sh = [...html.matchAll(/<([a-z0-9]+)[^>]*class="(?:[^"]* )?sh(?: [^"]*)?"[^>]*>/g)].map(m => m[0]);
  // 2026-12-10：原「来源健康」标题换成「设置 / 订阅管理」，这两个词不在字库里，由 app.js 按 shClass 整段回退，静态 HTML 只剩品牌名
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

test('全站没有 Lucide；除 app.css 令牌、平台图标配置和 theme-color 外没有写死的颜色', () => {
  for (const f of webFiles()) {
    if (!/\.(html|js|css|svg|json|webmanifest)$/.test(f)) continue;
    assert.doesNotMatch(fs.readFileSync(f, 'utf8'), /lucide/i, path.relative(ROOT, f));
  }
  assert.equal(fs.existsSync(path.join(ROOT, 'LICENSES/lucide.txt')), false);
  const outside = css.replace(/:root\{[\s\S]*?\n\}/, '').replace(/@media \(prefers-color-scheme:light\)\{:root\{[\s\S]*?\}\}/, '').replace(/\/\*[\s\S]*?\*\//g, '');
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

test('字号：网页里没有 12px 及以下的字（只有底栏文字和「译」角标可用 11）；卡片标题 17/700、摘要 14', () => {
  const small = [];
  for (const m of css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    for (const f of m[2].matchAll(/font-size:(\d+(?:\.\d+)?)px/g)) {
      if (Number(f[1]) < 13) small.push(`${m[1].trim()} ${f[1]}`);
    }
  }
  assert.deepEqual(small.sort(), ['.tabbar button b 11', '.tag.mt-badge 11']);
  assert.match(css, /\.feed-row h3\{margin:0;font-size:17px;line-height:25px;font-weight:700;/);
  assert.match(css, /\.feed-row \.sum\{margin:4px 0 0;font-size:14px;line-height:22px;[^}]*-webkit-line-clamp:2;/, '摘要 14/22，最多 2 行');
  assert.match(css, /\.brow \.b-title\{margin:0 0 6px;font-size:17px;line-height:25px;font-weight:700;/);
  assert.match(css, /\.f-meta\{[^}]*font-size:13px/);
});

test('选中态：底栏、左轨统一「品牌蓝 + 52×32 浅底胶囊」，图标 24、文字 11/600', () => {
  assert.match(css, /\.tabbar svg,\.desk-nav button svg\{box-sizing:content-box;width:24px;height:24px;padding:4px 14px;border-radius:var\(--radius-full\);/);
  assert.match(css, /\.tabbar button\.on,\.desk-nav button\.on\{color:var\(--primary\)\}/);
  assert.match(css, /\.tabbar button\.on svg,\.desk-nav button\.on svg\{background:var\(--accent\)\}/);
  assert.match(css, /\.tabbar button b\{font-size:11px;font-weight:600;line-height:16px\}/);
  assert.doesNotMatch(css, /\.desk-nav button\.on::before/, '左轨不再画左侧竖条');
  assert.doesNotMatch(css, /transition:all\b/);
});

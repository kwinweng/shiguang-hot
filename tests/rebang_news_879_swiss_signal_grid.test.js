// item:879 方案 C「瑞士锐报 · Swiss Signal Grid」v3.0 全站纯前端单测：
// 校验瑞士 Token、0 玻璃、0 圆角、0 暖黄纸底、旧 sepia 平滑映射、探针 2 01 头条 <240px 降级、编号网格、高对比简报块与左侧时间轴。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
const html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
const designMd = fs.readFileSync(path.join(ROOT, 'docs/DESIGN.md'), 'utf8');

function memStorage(initial = {}) {
  const m = new Map(Object.entries(initial));
  return {
    getItem(k) { return m.has(k) ? m.get(k) : null; },
    setItem(k, v) { m.set(k, String(v)); },
    removeItem(k) { m.delete(k); },
  };
}

test('SSG-1：docs/DESIGN.md v3.0 规范完整落盘（瑞士 Token / 0 圆角 / 0 玻璃 / 0 药丸 / 0 暖黄 / 探针 2 8 条护栏）', () => {
  assert.match(designMd, /v3\.0.*瑞士锐报/);
  for (const hex of ['#FFFFFF', '#F7F7F7', '#0A0A0A', '#5B616B', '#C83A3A', '#E3E5E9',
    '#0B0D10', '#14171D', '#F5F6F8', '#9AA1AD', '#FF6A3D', '#252A33']) {
    assert.ok(designMd.includes(hex), `docs/DESIGN.md 缺少色值 ${hex}`);
  }
  assert.match(designMd, /0 圆角/);
  assert.match(designMd, /0 玻璃/);
  assert.match(designMd, /0 药丸/);
  assert.match(designMd, /0 暖黄纸底/);
  assert.match(designMd, /3px 粗栏线/);
  assert.match(designMd, /PingFang SC/);
  assert.match(designMd, /SF Pro/);
  assert.match(designMd, /tabular-nums/);
  assert.match(designMd, /探针 2/);
  assert.match(designMd, /1440×900/);
  assert.match(designMd, /844×390/);
  assert.match(designMd, /390×844/);
});

test('SSG-2：CSS 严守 0 玻璃（backdrop-filter:none）、0 暖黄纸底、0 药丸圆角与完整瑞士 Token', () => {
  assert.doesNotMatch(css, /backdrop-filter\s*:\s*blur\(/i, '严禁保留毛玻璃模糊滤镜');
  assert.doesNotMatch(css, /html\[data-theme="sepia"\]/i, '严禁保留 sepia 暖纸主题块');
  for (const warmHex of ['#F4ECD8', '#EDE4CE', '#F1E6CC', '#FAF8F3', '#FBF6E6', '#EFE4CA', '#F8F2E3', '#EAE0C8']) {
    assert.ok(!css.toUpperCase().includes(warmHex), `app.css 存在旧暖黄残余色 ${warmHex}`);
  }
  for (const token of ['--bg:#FFFFFF', '--surface:#F7F7F7', '--ink:#0A0A0A', '--ink-secondary:#5B616B',
    '--accent:#C83A3A', '--line:#E3E5E9', '--rule:#0A0A0A',
    '--bg:#0B0D10', '--surface:#14171D', '--ink:#F5F6F8', '--ink-secondary:#9AA1AD',
    '--accent:#FF6A3D', '--line:#252A33', '--rule:#F5F6F8',
    '--radius-xs:0px', '--radius-sm:0px', '--radius-md:0px', '--radius-lg:0px', '--radius-xl:0px', '--radius-full:0px']) {
    assert.ok(css.includes(token), `app.css 缺少瑞士令牌 ${token}`);
  }
  assert.match(css, /\.sg-big\{[^}]*font-size:56px/);
  assert.match(css, /\.sg-sec-head\{[^}]*border-top:3px solid var\(--rule\)/);
  assert.match(css, /\.tweet\.brow\.brow-digest\{[^}]*border-top:3px solid var\(--rule\)/);
  assert.match(css, /\.bl-anchor-line\{[^}]*border-bottom:2px solid var\(--accent\)/);
  assert.match(html, /data-aa-theme="light"[^>]*>浅色<\/button>/);
  assert.match(html, /data-aa-theme="dark"[^>]*>深色<\/button>/);
  assert.match(html, /data-aa-theme="system"[^>]*>跟随系统<\/button>/);
  assert.doesNotMatch(html, /data-aa-theme="sepia"/);
});

test('SSG-3：旧 localStorage 暖纸/护眼主题平滑映射为 light，保留浅/深/跟随系统切换', () => {
  assert.deepEqual(L.READER_THEMES, ['light', 'dark', 'system']);
  for (const oldVal of ['sepia', 'warm', 'paper', 'eye', 'eyecare', 'SEPIA']) {
    const st = memStorage({[L.READER_PREFS_KEY]: JSON.stringify({theme: oldVal, fontSize: 18})});
    const loaded = L.loadReaderPrefs(st);
    assert.equal(loaded.prefs.theme, 'light', `${oldVal} 应映射为 light`);
    assert.equal(loaded.hasExplicitTheme, true);
  }
  const sysSt = memStorage({[L.READER_PREFS_KEY]: JSON.stringify({theme: 'system'})});
  assert.equal(L.loadReaderPrefs(sysSt).prefs.theme, 'system');
  assert.equal(L.loadReaderPrefs(sysSt).hasExplicitTheme, true);
});

test('SSG-4：01 瑞士头条严格守探针 2 护栏（缺图或短边 <240px 自动降级纯排版，≥240px 显示 16:9 头图）', () => {
  const base = {
    id: 'dw:1', kind: 'news', channel: 'current', source_id: 'dw-world', source_name: '德国之声中文',
    title: '合成瑞士头条标题', summary: '合成瑞士头条摘要。', url: 'https://example.test/1',
    published_at: '2026-12-21T02:00:00Z', lang: 'zh', translated: false,
  };
  assert.equal(L.LEAD_MIN_SHORT_EDGE, 240);
  assert.equal(L.leadImageOk({url: 'https://img.test/big.jpg', width: 1200, height: 675}), true);
  assert.equal(L.leadImageOk({url: 'https://img.test/aa96.jpg', width: 96, height: 96}), false);
  assert.equal(L.leadImageOk({url: 'https://img.test/bbc240x135.jpg', width: 240, height: 135}), false);
  assert.equal(L.leadImageOk(null), false);

  const bigLead = L.feedRowHTML({...base, image: {url: 'https://img.test/big.jpg', width: 1200, height: 675}}, {rank: 1, variant: 'lead'});
  assert.match(bigLead, /is-lead has-lead-img/);
  assert.match(bigLead, /data-rank="01"/);
  assert.match(bigLead, /<span class="sg-no" aria-hidden="true">01<\/span>/);

  const tinyLead = L.feedRowHTML({...base, image: {url: 'https://img.test/aa96.jpg', width: 96, height: 96}}, {rank: 1, variant: 'lead'});
  assert.match(tinyLead, /is-lead lead-typographic/);
  assert.doesNotMatch(tinyLead, /has-lead-img/);

  const noImgLead = L.feedRowHTML({...base, image: null}, {rank: 1, variant: 'lead'});
  assert.match(noImgLead, /is-lead lead-typographic/);

  const gridCard = L.feedRowHTML(base, {rank: 2, variant: 'card'});
  assert.match(gridCard, /is-grid-card/);
  assert.match(gridCard, /<span class="sg-no" aria-hidden="true">02<\/span>/);

  const numRow = L.feedRowHTML(base, {rank: 6, variant: 'row'});
  assert.match(numRow, /is-num-row/);
  assert.match(numRow, /<span class="sg-no" aria-hidden="true">06<\/span>/);

  // 运行时 onload 兜底：短边 < 240px 的未知尺寸头图在 thumbLoaded 中降级
  assert.match(appJs, /Math\.min\(img\.naturalWidth \|\| 0, img\.naturalHeight \|\| 0\) < L\.LEAD_MIN_SHORT_EDGE/);
});

test('SSG-5：高对比简报块（swissBriefCardHTML）与博主页左侧等宽 HH:MM 时间轴', () => {
  const briefHtml = L.swissBriefCardHTML({
    schema: 'rebang.brief-index/1',
    today: '2026-12-21',
    latest_date: '2026-12-20',
    degraded: true,
    latest: {
      date: '2026-12-20',
      read_minutes: 3,
      short_lead: '今日简报聚焦 AI 治理与独立开发进展。',
      group_names: ['AI 治理', '独立开发', '消费电子', '社会文化'],
    },
  });
  assert.match(briefHtml, /class="sg-brief" id="sgBriefBlock" data-sg-brief-open/);
  assert.match(briefHtml, /<i>01<\/i>AI 治理/);
  assert.match(briefHtml, /<i>04<\/i>社会文化/);
  assert.equal(L.swissBriefCardHTML(null), '');

  const post = {
    id: 'x:timeline-1', kind: 'post', channel: null, source_id: 'x-demo', source_name: 'X',
    title: '', summary: '快刷短动态测试时间轴。', body: '快刷短动态测试时间轴。',
    url: 'https://example.test/x/1', published_at: '2026-12-20T13:58:00Z', lang: 'zh', translated: false,
    blogger: {platform: 'x', handle: 'miles', display_name: 'miles_mazy'},
  };
  assert.equal(L.fmtHHMM('2026-12-20T13:58:00Z'), '21:58');
  const postHtml = L.postRowHTML(post, 'X');
  assert.match(postHtml, /<div class="bl-tcol"><span class="bl-hm">21:58<\/span>/);
});

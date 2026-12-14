// 拾光资讯 D 第二笔：来源健康三块统计与状态方块、搜索命中高亮、空状态与列表到底的纯函数契约（合成数据）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');
const H = require('../web-v11/health.js');
const S = require('../web-v11/features/search.js');

const WEB = path.join(__dirname, '../web-v11');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');

test('来源健康：需处理 = 失败 + 登录失效，变慢 = 断更，其余 4 种不计入；统计取真实条数', () => {
  const rows = ['failed', 'login_expired', 'stale', 'empty', 'not_configured', 'unknown', 'disabled', 'ok', 'ok']
    .map((status, i) => ({id: `s${i}`, name: `来源 ${i}`, status}));
  const html = H.healthHTML(rows, Date.parse('2026-12-08T02:30:00Z'));
  const stats = [...html.matchAll(/data-tone="(\w+)"><b class="sh">(\d+)<\/b><span>([^<]+)</g)].map(m => m.slice(1));
  assert.deepEqual(stats, [['ok', '2', '正常'], ['warn', '1', '变慢'], ['bad', '2', '需处理']]);
  assert.deepEqual(['failed', 'login_expired', 'stale', 'empty', 'not_configured', 'unknown', 'disabled', 'ok'].map(H.toneOf),
    ['bad', 'bad', 'warn', 'other', 'other', 'other', 'other', 'ok']);
  const marks = [...html.matchAll(/class="health-mark" data-tone="(\w+)" aria-hidden="true"><svg class="ico ico-(\w+)"/g)].map(m => `${m[1]}:${m[2]}`);
  assert.deepEqual([...new Set(marks)], ['bad:fail', 'warn:warn', 'other:history', 'ok:ok'], '排序需处理 → 变慢 → 其他 → 正常，图标形状各不相同');
  assert.doesNotMatch(html, /ico-right/, '行不能点，不加进入箭头');
});

test('来源健康：只有带平台的行在原因前放 14 的单色平台图标；空数据不出统计块', () => {
  const html = H.healthHTML([{id: 'weibo', name: '微博', status: 'failed', reason: '需要重新登录了'},
    {id: 'bbc-world', name: 'BBC', status: 'ok', reason: '本轮正常'}], Date.now());
  assert.match(html, /<p class="health-meta"><span class="pl pl-mono" data-pl="weibo" style="width:14px;height:14px"/);
  assert.doesNotMatch(html, /data-pl="bbc/);
  assert.doesNotMatch(H.healthHTML([], Date.now()), /health-stats/);
});

test('搜索：命中词品牌蓝加粗，先转义再标记，不分大小写，不改动原文', () => {
  assert.equal(S.highlight('<b>Apple</b> 苹果 APPLE', 'apple'), '&lt;b&gt;<mark>Apple</mark>&lt;/b&gt; 苹果 <mark>APPLE</mark>');
  assert.equal(S.highlight('没有命中', 'xyz'), '没有命中');
  assert.equal(S.highlight('空查询', '  '), '空查询');
  assert.match(css, /\.search-hit mark\{color:var\(--primary\);font-weight:700\}/);
});

test('空状态与列表到底：插画只用仓库里压缩过的 5 张，到底只写「没有更多了」', () => {
  for (const kind of ['fav', 'search', 'offline', 'error']) {
    const html = L.emptyStateHTML(kind, '没加载出来', '说明', '');
    const src = html.match(/src="(empty\/\w+\.png)"/)[1];
    assert.ok(fs.existsSync(path.join(WEB, src)), src);
    assert.ok(fs.statSync(path.join(WEB, src)).size < 20 * 1024, `${src} 已压缩`);
  }
  assert.match(L.emptyStateHTML('fav', '还没有收藏', 'x'), /<h3 class="sh">还没有收藏<\/h3>/);
  assert.match(L.emptyStateHTML('x', 'Oops 404', 'x'), /src="empty\/empty\.png"[^]*<h3 class="sh-off">/, '未知种类兜底、字库外标题整段系统粗体');
  assert.equal(L.endHintHTML('all').replace(/<img[^>]*>/, ''), '<div class="end-hint end-all" data-end="all"><span>没有更多了</span></div>');
  assert.deepEqual(fs.readdirSync(path.join(WEB, 'empty')).sort(), ['empty.png', 'end.png', 'error.png', 'offline.png', 'search.png']);
  assert.match(css, /\.empty-art\{width:210px;height:210px;filter:var\(--ill-filter\)\}/);
  assert.match(css, /--ill-filter:invert\(\.9\) hue-rotate\(180deg\) brightness\(1\.05\) contrast\(\.9\);/);
});

test('收藏选中态与 6 钮底栏实底托盘：卡片 34×30 圆角 10、底栏高 52 圆角 16、收藏 40×40 圆角 12', () => {
  assert.match(css, /\.act-group-r \.act-btn\{width:34px;min-width:34px;height:30px;padding:0;border-radius:10px\}/);
  assert.match(css, /\.act-btn\.act-fav\.on,\.act-btn\.act-fav\.on:hover\{color:var\(--primary\);background:var\(--accent\)/);
  assert.match(css, /\.d-dock\{flex:none;[^}]*background:var\(--bg-surface\);border-top:1px solid var\(--border-soft\)/);
  assert.match(css, /\.d-bar\{[^}]*max-width:556px;height:52px;[^}]*border-radius:16px/);
  assert.match(css, /\.d-bar button\.faved\{width:40px;padding:0;color:var\(--primary\);background:var\(--accent\)\}/);
  assert.match(css, /\.d-bar button\{[^}]*height:40px;[^}]*border-radius:12px/);
  assert.match(css, /\.img-fallback\{[^}]*height:172px;[^}]*border-radius:14px/);
  assert.match(css, /\.img-fallback\{height:184px\}/);
});

test('来源健康：同一页只出现一个口径的「需处理」（统计块），摘要行写「不正常」', () => {
  const rows = ['failed', 'stale', 'empty', 'not_configured', 'ok'].map((status, i) => ({id: `s${i}`, name: `来源 ${i}`, status}));
  const html = H.healthHTML(rows, Date.parse('2026-12-08T02:30:00Z'));
  const text = html.replace(/<[^>]+>/g, ' ');
  assert.equal((text.match(/需处理/g) || []).length, 1, text);
  assert.match(html, /<b class="sh">1<\/b><span>需处理<\/span>/);
  assert.match(html, /<b>4 个来源不正常<\/b> · 1 正常/);
});

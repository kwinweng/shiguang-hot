// 2026-12-10 订阅管理（只读）+ 折叠屏竖屏底栏：红队合成样本，全部是假数据。
const test = require('node:test');
const assert = require('node:assert/strict');
const L = require('../web-v11/lib.js');
const H = require('../web-v11/health.js');

const NOW = Date.parse('2026-12-10T12:00:00+08:00');
const AGO = h => new Date(NOW - h * 3600e3).toISOString();
const src = (id, status, extra = {}) => ({id, name: id, group: '时事', status, last_ok_at: AGO(2), ...extra});
const plat = (id, name, accounts, extra = {}) => ({id, name, group: '博主', status: 'ok', accounts, ...extra});
const acct = (id, name, status, extra = {}) => ({id, name, group: name, status, last_ok_at: AGO(3), ...extra});

test('订阅管理：两组拆分，博主取平台下的账号，平台名用中文叫法', () => {
  const rows = H.subscriptionRows([
    src('bbc-world', 'ok'),
    plat('x', 'X', [acct('x-a', '甲', 'ok')]),
    plat('weibo', '微博', [acct('weibo-b', '乙', 'login_expired', {reason: '微博需要重新登录'})]),
    plat('wechat', '公众号', []),   // 平台没列账号：整行算一个订阅
  ]);
  assert.deepEqual(rows.sources.map(r => r.name), ['bbc-world']);
  assert.deepEqual(rows.bloggers.map(r => [r.name, r.platform.label, r.status]),
    [['乙', '微博', 'login_expired'], ['公众号', '公众号', 'ok'], ['甲', '推特', 'ok']]);
  assert.equal(rows.damaged, false);
});

test('红队：全部来源都失败——异常排前面、三态胶囊计数一致、原因写出来', () => {
  const rows = [
    src('a', 'failed', {reason: '网络异常 http_503', issue_since: AGO(5)}),
    src('b', 'login_expired', {reason: '登录已失效，需要重新登录', issue_since: AGO(9)}),
    src('c', 'failed', {reason: '本轮采集失败', issue_since: AGO(1)}),
  ];
  const html = H.subscriptionsHTML(rows, NOW);
  assert.doesNotMatch(html, /health-stats|data-health-filter/);
  assert.match(html, /data-sub-filter="all" aria-pressed="true">全部 <span class="sub-filter-count">3<\/span>/);
  assert.match(html, /data-sub-filter="issue" data-has-issues="true" aria-pressed="false">异常·断更 <span class="sub-filter-count">3<\/span>/);
  assert.match(html, /data-sub-filter="ok" aria-pressed="false">正常 <span class="sub-filter-count">0<\/span>/);
  assert.match(html, /3 个异常/);
  const order = [...html.matchAll(/class="sub-name">([^<]+)</g)].map(m => m[1]);
  assert.deepEqual(order, ['b', 'a', 'c'], '登录失效最前，同类按出问题的早晚');
  assert.match(html, /登录失效/);
  assert.match(html, /暂时取不到<\/span><span class="sub-reason">网络异常 http_503/);
  assert.doesNotMatch(html, /本轮采集失败|需要重新登录/, '只重述状态的固定文案不重复写');
});

test('红队：没有任何博主、也没有来源——两组都给空态文字，不报错', () => {
  const html = H.subscriptionsHTML([], NOW);
  assert.match(html, /还没有订阅来源。/);
  assert.match(html, /还没有订阅博主。/);
  const onlySources = H.subscriptionsHTML([src('a', 'ok')], NOW);
  assert.match(onlySources, /订阅的博主 <span class="sub-count">0<\/span>/);
  assert.match(onlySources, /还没有订阅博主。/);
});

test('红队：超长名字、HTML 注入和坏行——转义、照常排版，坏行只记「部分数据缺损」', () => {
  const long = '超长的来源名字'.repeat(30) + '<img src=x onerror=alert(1)>';
  const html = H.subscriptionsHTML([
    src(long, 'ok', {name: long}),
    {id: 'bad', status: 'ok'},                   // 没有名字
    plat('x', 'X', 'not-a-list'),               // accounts 不是数组
    null,
  ], NOW);
  assert.ok(html.includes(L.esc(long)));
  assert.doesNotMatch(html, /<img src=x/);
  assert.match(html, /部分数据缺损。/);
});

test('首页「暂时取不到」横条搬进来：meta 里的 unavailable 来源按「暂时取不到」排到前面', () => {
  const rows = H.subscriptionRows([src('ok-one', 'ok'), src('selfhst', 'not_configured', {last_ok_at: null}), src('gone', 'ok')],
    [{id: 'selfhst', name: 'selfhst', status: 'not_fetched'}, 'gone']);
  assert.deepEqual(rows.sources.map(r => [r.id, r.status]), [['gone', 'unavailable'], ['selfhst', 'unavailable'], ['ok-one', 'ok']]);
  const html = H.subscriptionsHTML([src('selfhst', 'not_configured', {last_ok_at: null})], NOW, {unavailable: [{id: 'selfhst'}]});
  assert.match(html, /暂时取不到/);
  assert.match(html, /还没更新过/);
  // 已经是更严重的状态（登录失效）不被降成「暂时取不到」
  assert.equal(H.subscriptionRows([src('w', 'login_expired')], ['w']).sources[0].status, 'login_expired');
});

test('每行写上次更新时间：相对时间 + 精确北京时间；时间坏掉写「还没更新过」', () => {
  const html = H.subscriptionsHTML([src('a', 'ok', {last_ok_at: AGO(3)}), src('b', 'ok', {last_ok_at: '2026-02-30T00:00:00Z'})], NOW);
  assert.match(html, /aria-label="上次更新 [^"]+（北京时间）"[^>]*>3 小时前<\/time>/);
  assert.match(html, /还没更新过/);
});

test('坏来源、平台、账号和 unavailable ID 不吞掉有效行', () => {
  const id = {toString: null, valueOf: null};
  const rows = [src('bad', 'ok', {id}), src(42, 'ok'), plat(id, '合成平台', [
    acct(id, '坏账号', 'ok'), acct('valid', '有效账号', 'ok'),
  ])];
  const unavailable = [{id, name: '坏 unavailable'}, 42, {name: '只有名字', channel: '财经'}];
  const result = H.subscriptionRows(rows, unavailable);
  assert.deepEqual(result.sources.map(r => [r.id, r.name, r.status]), [['42', '42', 'unavailable'], ['', '只有名字', 'unavailable']]);
  assert.deepEqual(result.bloggers.map(r => [r.name, r.platform.label]), [['有效账号', '合成平台']]);
  const html = H.subscriptionsHTML(rows, NOW, {unavailable});
  assert.match(html, /部分数据缺损/);
  assert.match(html, /财经/);
  assert.doesNotMatch(html, /坏账号|坏 unavailable/);
});

test('折叠屏内屏主屏幕 app：screen 尺寸对不上窗口时，用 outer 尺寸或 100lvh 把外壳补到整屏', () => {
  const fold = {standalone: true, ios: true, insetTop: 74, insetBottom: 24, innerW: 626, innerH: 792};
  assert.deepEqual(L.standaloneGeometry({...fold, screenW: 626, screenH: 890}), {appH: 890, safeBot: null});
  assert.deepEqual(L.standaloneGeometry({...fold, screenW: 890, screenH: 626}), {appH: 890, safeBot: null}, '屏幕按横向报也认');
  assert.deepEqual(L.standaloneGeometry({...fold, screenW: 466, screenH: 678, outerW: 626, outerH: 890}), {appH: 890, safeBot: null});
  assert.deepEqual(L.standaloneGeometry({...fold, screenW: 466, screenH: 678, outerW: 626, outerH: 792, lvh: 890}), {appH: 890, safeBot: null});
  assert.equal(L.standaloneGeometry({...fold, screenW: 466, screenH: 678, outerW: 626, outerH: 792, lvh: 792}), null, '都对不上：不猜');
  // 原有保护不变：iPad 分屏不是整屏、横屏不补、浏览器里不动
  assert.equal(L.standaloneGeometry({standalone: true, ios: true, insetTop: 24, insetBottom: 20, screenW: 1024, screenH: 1366, innerW: 600, innerH: 1300}), null);
  assert.equal(L.standaloneGeometry({...fold, innerW: 890, innerH: 600, screenW: 466, screenH: 678, lvh: 626}), null);
  assert.equal(L.standaloneGeometry({...fold, standalone: false, screenW: 626, screenH: 890}), null);
});

test('设置 / 订阅管理图标使用 Lucide 24×24、1.6px 线性内联 SVG', () => {
  const svg = L.icon('settings');
  assert.match(svg, /^<svg class="ico ico-settings" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1\.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">/);
});

test('iPad 分屏的 100lvh 和 outer 尺寸不能当作整屏证据', () => {
  const split = {standalone: true, ios: true, insetTop: 24, insetBottom: 0, screenW: 834, screenH: 1194,
    innerW: 626, innerH: 792, outerH: 890, lvh: 890};
  for (const outerW of [900, 626]) assert.equal(L.standaloneGeometry({...split, outerW}), null);
});

test('名称查找只过滤公开显示名，保留原分组、顺序和异常状态', () => {
  const rows = H.subscriptionRows([
    src('internal-only', 'failed', {name: 'OpenNews 科技', reason: '模拟故障'}),
    src('b', 'ok', {name: '科技早报'}),
    plat('weibo', '微博', [acct('c', 'OpenLab', 'ok')]),
  ]);
  const list = term => H.subscriptionListHTML(rows, NOW, term);
  const original = list('');
  const matched = list('　opEN ');
  assert.match(matched, /OpenNews 科技.*模拟故障.*订阅的博主.*OpenLab/s);
  assert.doesNotMatch(matched, /科技早报/);
  assert.match(list('科技'), /OpenNews 科技.*科技早报/s);
  for (const term of ['微博', '模拟故障', 'internal-only', '<script>', '时事']) {
    const empty = list(term);
    assert.match(empty, /data-sub-empty="no-match"/);
    assert.match(empty, /没有匹配的订阅/);
    assert.match(empty, /data-sub-reset/);
    assert.doesNotMatch(empty, /sub-row|<script>/);
  }
  assert.equal(list('　 '), original);
  assert.equal(list(''), original);
});

test('红队①②③：9 种状态统一 isIssue 口径，无新稿与已停用独立分流，全部计数严格等于各分组之和且组异常数等于 M', () => {
  assert.equal(H.isIssue('ok'), false);
  assert.equal(H.isIssue('disabled'), false);
  assert.equal(H.isIssue('empty'), false);
  for (const s of ['login_expired', 'failed', 'unavailable', 'stale', 'not_configured', 'unknown', '', null, undefined, 'brand_new_status']) {
    assert.equal(H.isIssue(s), true, `isIssue(${JSON.stringify(s)}) 应为 true`);
  }
  const rows = H.subscriptionRows([
    src('s-ok', 'ok', {name: '正常源'}),
    src('guardian-world', 'disabled', {name: 'Guardian 已停用'}),
    src('s-login', 'login_expired', {name: '登录失效源'}),
    src('s-fail', 'failed', {name: '采集失败源'}),
    src('s-stale', 'stale', {name: '断更源'}),
    src('s-empty', 'empty', {name: '十四天无新稿源'}),
    src('s-nc', 'not_configured', {name: '未配置源'}),
    src('s-unk', 'weird_status', {name: '未知状态源'}),
    plat('blog', '博客', [
      // 低频高质量博主：220 天前发过文，status === 'ok'，绝不进入异常·断更
      acct('b-lowfreq', '低频好博主', 'ok', {last_ok_at: AGO(220 * 24)}),
      acct('b-stale', '断更博主', 'stale', {issue_since: AGO(60)}),
      acct('b-disabled', '停用博主', 'disabled'),
    ]),
  ], [{id: 's-unavail', name: '暂时取不到源', channel: '时事'}]);

  const counts = H.subscriptionCounts(rows);
  // 7 条真实异常 + 1 条无新稿 + 2 条正常 + 2 条已停用 = 12，严格守恒
  assert.deepEqual(counts, {all: 12, issue: 7, empty: 1, ok: 2, disabled: 2});
  assert.equal(counts.issue + counts.empty + counts.ok + counts.disabled, counts.all);

  const fullHtml = H.subscriptionGroupsHTML(rows, NOW, false);
  assert.match(fullHtml, /role="group" aria-label="按订阅状态筛选"/);
  assert.doesNotMatch(fullHtml, /data-health-filter|health-stats/);
  assert.match(fullHtml, /id="subClear" hidden>清除<\/button>/, '搜索框为空时隐藏清除按钮');
  assert.match(fullHtml, /data-sub-filter="all" aria-pressed="true">全部 <span class="sub-filter-count">12<\/span>/);
  assert.match(fullHtml, /data-sub-filter="issue" data-has-issues="true" aria-pressed="false">异常·断更 <span class="sub-filter-count">7<\/span>/);
  assert.match(fullHtml, /data-sub-filter="empty" aria-pressed="false">无新稿 <span class="sub-filter-count">1<\/span>/);
  assert.match(fullHtml, /data-sub-filter="ok" aria-pressed="false">正常 <span class="sub-filter-count">2<\/span>/);
  assert.match(fullHtml, /data-sub-filter="disabled" aria-pressed="false">已停用 <span class="sub-filter-count">2<\/span>/);
  const badSum = [...fullHtml.matchAll(/class="sub-bad">(\d+) 个异常/g)].reduce((s, m) => s + Number(m[1]), 0);
  assert.equal(badSum, counts.issue, '新闻来源组 + 博主组异常数必须严格等于胶囊异常数 M');

  const issueHtml = H.subscriptionListHTML(rows, NOW, '', 'issue');
  for (const name of ['登录失效源', '采集失败源', '暂时取不到源', '断更源', '未配置源', '未知状态源', '断更博主']) {
    assert.ok(issueHtml.includes(name), `异常态应包含 ${name}`);
  }
  for (const excluded of ['正常源', '低频好博主', 'Guardian 已停用', '停用博主', '十四天无新稿源']) {
    assert.ok(!issueHtml.includes(excluded), `异常态绝不包含 ${excluded}`);
  }

  const emptyHtml = H.subscriptionListHTML(rows, NOW, '', 'empty');
  assert.ok(emptyHtml.includes('十四天无新稿源'));
  assert.ok(!emptyHtml.includes('采集失败源'));

  const disabledHtml = H.subscriptionListHTML(rows, NOW, '', 'disabled');
  assert.ok(disabledHtml.includes('Guardian 已停用'));
  assert.ok(disabledHtml.includes('停用博主'));
  assert.ok(!disabledHtml.includes('正常源'));

  const okHtml = H.subscriptionListHTML(rows, NOW, '', 'ok');
  assert.ok(okHtml.includes('正常源'));
  assert.ok(okHtml.includes('低频好博主'));
  for (const excluded of ['Guardian 已停用', '停用博主', '断更博主', '十四天无新稿源', '未配置源', '未知状态源']) {
    assert.ok(!okHtml.includes(excluded), `正常态绝不包含 ${excluded}`);
  }

  const allHtml = H.subscriptionListHTML(rows, NOW, '', 'all');
  assert.ok(allHtml.includes('Guardian 已停用'));
  assert.ok(allHtml.includes('停用博主'));
});

test('红队④⑤⑥⑦：胶囊 + 搜索词 AND 组合、重绘保态且计数固定、双空态区分与位置在搜索框下方', () => {
  const rows = H.subscriptionRows([
    src('a', 'failed', {name: 'OpenNews 故障'}),
    src('b', 'ok', {name: 'OpenNews 正常'}),
    src('c', 'stale', {name: '科技断更'}),
    plat('x', 'X', [acct('x1', 'OpenNews 博主无新稿', 'empty'), acct('x2', 'OpenNews 博主正常', 'ok')]),
  ]);

  // 胶囊在 #subQuery 搜索框之后渲染，且重绘传 filter+query 时保态不重置、胶囊计数固定全量
  const html = H.subscriptionGroupsHTML(rows, NOW, false, {filter: 'issue', query: 'opennews'});
  assert.ok(html.indexOf('id="subQuery"') < html.indexOf('class="sub-filters"'), '胶囊条置于 #subQuery 搜索框下方');
  assert.match(html, /id="subClear">清除<\/button>/, '有搜索词时显示清除按钮');
  assert.match(html, /data-sub-filter="all" aria-pressed="false">全部 <span class="sub-filter-count">5<\/span>/);
  assert.match(html, /data-sub-filter="issue" data-has-issues="true" aria-pressed="true">异常·断更 <span class="sub-filter-count">2<\/span>/);
  assert.match(html, /data-sub-filter="empty" aria-pressed="false">无新稿 <span class="sub-filter-count">1<\/span>/);
  assert.match(html, /data-sub-filter="ok" aria-pressed="false">正常 <span class="sub-filter-count">2<\/span>/);
  const shown = [...html.matchAll(/class="sub-name">([^<]+)</g)].map(m => m[1]);
  assert.deepEqual(shown, ['OpenNews 故障']);

  // 非法 filter 值回落到 all
  assert.equal(H.subFilterKey('evil'), 'all');

  // 空态区分 1：选中「异常·断更」且无搜索词、异常数为 0 -> 正向无异常提示，不误报「没有匹配」
  const allOkRows = H.subscriptionRows([src('ok1', 'ok', {name: '正常源'}), src('off1', 'disabled', {name: '已停用源'})]);
  const noIssues = H.subscriptionListHTML(allOkRows, NOW, '', 'issue');
  assert.match(noIssues, /data-sub-empty="no-issues"/);
  assert.match(noIssues, /当前没有异常或断更的订阅/);
  assert.doesNotMatch(noIssues, /没有匹配|没找到/);
  assert.match(noIssues, /data-sub-reset>显示全部<\/button>/);

  // 空态区分 2：选中「异常·断更」+ 无命中搜索词 -> 显示「没有匹配的订阅」+ 一键清空
  const noMatchWithQuery = H.subscriptionListHTML(rows, NOW, '完全不存在', 'issue');
  assert.match(noMatchWithQuery, /data-sub-empty="no-match"/);
  assert.match(noMatchWithQuery, /没有匹配的订阅/);
  assert.doesNotMatch(noMatchWithQuery, /当前没有异常或断更的订阅/);
  assert.match(noMatchWithQuery, /data-sub-reset>清空筛选与搜索<\/button>/);

  // 空态区分 3：全异常快照下选「正常」无搜索词 -> 显示「没有匹配的订阅」+ 显示全部
  const allBadRows = H.subscriptionRows([src('bad1', 'failed', {name: '故障源'})]);
  const noOk = H.subscriptionListHTML(allBadRows, NOW, '', 'ok');
  assert.match(noOk, /data-sub-empty="no-match"/);
  assert.match(noOk, /没有匹配的订阅/);
  assert.match(noOk, /data-sub-reset>显示全部<\/button>/);
});

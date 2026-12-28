// 拾光资讯 item:258 PR-B2（右下角折叠长文目录）纯函数与静态红线契约红队单测。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB = path.join(__dirname, '../web-v11');
const html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
const libJs = fs.readFileSync(path.join(WEB, 'lib.js'), 'utf8');
const designMd = fs.readFileSync(path.join(__dirname, '../docs/DESIGN.md'), 'utf8');

test('红队 1：字数与有效标题门槛精确判定（<1500 字、仅 1 个有效标题、空白标题凑数均静默隐藏）', () => {
  assert.equal(L.TOC_MIN_CHARS, 1500);
  assert.equal(L.TOC_MIN_HEADINGS, 2);

  // 1499 可见字 + 大量空白填充 + 3 个标题 -> 必须返回空数组
  const text1499 = '字'.repeat(1499) + ' \n\t\u0085\u3000 '.repeat(200);
  assert.equal(L.visibleLength(text1499), 1499);
  assert.deepEqual(
    L.buildTocEntries(text1499, [
      {tagName: 'H2', textContent: '一、前言'},
      {tagName: 'H2', textContent: '二、正文'},
      {tagName: 'H3', textContent: '2.1 细则'},
    ]),
    [],
  );

  // 1500 可见字但只有 1 个有效标题 + 空白标题 + 非 h2/h3 标题 -> 必须返回空数组
  const text1500 = '文'.repeat(1500);
  assert.equal(L.visibleLength(text1500), 1500);
  assert.deepEqual(
    L.buildTocEntries(text1500, [
      {tagName: 'H1', textContent: '一级标题不算'},
      {tagName: 'H2', textContent: '唯一有效小标题'},
      {tagName: 'H2', textContent: '   \n\t  '},
      {tagName: 'H3', textContent: ''},
      {tagName: 'H4', textContent: '四级标题不算'},
    ]),
    [],
  );

  // null / undefined 防御
  assert.equal(L.visibleLength(null), 0);
  assert.equal(L.visibleLength(undefined), 0);
  assert.deepEqual(L.buildTocEntries(text1500, null), []);
});

test('红队 2：13 节嵌套长文与重名标题按 DOM 序号独立保留，保留节点引用零 id 依赖', () => {
  const longText = '测'.repeat(2200);
  const nodeDup1 = {nodeType: 1, tagName: 'H2', textContent: '  核心要点  '};
  const nodeDup2 = {nodeType: 1, tagName: 'H3', textContent: '核心要点'};
  const raw = [
    {nodeType: 1, tagName: 'H2', textContent: '一、概览'},
    {nodeType: 1, tagName: 'H3', textContent: '1.1 背景'},
    nodeDup1,
    {nodeType: 1, tagName: 'H2', textContent: '   '}, // 空标题过滤
    {nodeType: 1, tagName: 'H2', textContent: '二、深度拆解'},
    nodeDup2,
    {nodeType: 1, tagName: 'H3', textContent: '"><img src=x onerror=window.__xss=1>'},
  ];
  const entries = L.buildTocEntries(longText, raw);
  assert.equal(entries.length, 6);
  assert.deepEqual(entries.map(e => [e.index, e.level, e.text]), [
    [0, 2, '一、概览'],
    [1, 3, '1.1 背景'],
    [2, 2, '核心要点'],
    [3, 2, '二、深度拆解'],
    [4, 3, '核心要点'],
    [5, 3, '"><img src=x onerror=window.__xss=1>'],
  ]);
  assert.strictEqual(entries[2].el, nodeDup1, '重名标题 1 保留原始 DOM 节点引用');
  assert.strictEqual(entries[4].el, nodeDup2, '重名标题 2 保留原始 DOM 节点引用');
  assert.notStrictEqual(entries[2].el, entries[4].el);
});

test('红队 3：实时跳转坐标计算（扣 #artBar 底边与留白、支持调字号重排与边界钳位）与当前章节计算', () => {
  // 手机端：barBottom === bodyTop === 56，当前 scrollTop 100，目标 headingTop 600，gap 10 -> 634
  assert.equal(
    L.calcTocScrollTop({scrollTop: 100, headingTop: 600, bodyTop: 56, barBottom: 56, gap: 10, maxScroll: 4000}),
    634,
  );
  // 桌面端居中弹窗：barBottom === bodyTop === 75，scrollTop 0，headingTop 1200，gap 10 -> 1115
  assert.equal(
    L.calcTocScrollTop({scrollTop: 0, headingTop: 1200, bodyTop: 75, barBottom: 75, gap: 10, maxScroll: 5000}),
    1115,
  );
  // 若 barBottom 大于 bodyTop（顶栏覆盖）：取较大值 barBottom，确保不被顶栏遮挡
  assert.equal(
    L.calcTocScrollTop({scrollTop: 200, headingTop: 400, bodyTop: 0, barBottom: 56, gap: 10, maxScroll: 5000}),
    534,
  );
  // 上下边界钳位
  assert.equal(
    L.calcTocScrollTop({scrollTop: 0, headingTop: 40, bodyTop: 56, barBottom: 56, gap: 10, maxScroll: 1000}),
    0,
  );
  assert.equal(
    L.calcTocScrollTop({scrollTop: 800, headingTop: 900, bodyTop: 56, barBottom: 56, gap: 10, maxScroll: 1200}),
    1200,
  );

  // 当前章节高亮判定
  assert.equal(L.resolveActiveTocIndex([], {topEdge: 56}), -1);
  assert.equal(L.resolveActiveTocIndex([120, 480, 960], {topEdge: 56, threshold: 32}), 0);
  assert.equal(L.resolveActiveTocIndex([-300, 66, 520], {topEdge: 56, threshold: 32}), 1);
  assert.equal(L.resolveActiveTocIndex([-800, -300, 88], {topEdge: 56, threshold: 32}), 2);
  assert.equal(L.resolveActiveTocIndex([-800, -300, 320], {topEdge: 56, threshold: 32, atBottom: true}), 2);
});

test('红队 4：静态红线与安全契约（不改 blocksHTML/无标题 id、不改 closeArticle/popstate、无 innerHTML/location.hash/外侧栏/进度条）', () => {
  // 1. blocksHTML 标题严格不写 id 属性
  const blocksFn = libJs.match(/function blocksHTML\([\s\S]*?\n  \}\n/);
  assert.ok(blocksFn, 'lib.js 存在 blocksHTML');
  assert.match(blocksFn[0], /return `<h\$\{level\} class="b-h l\$\{level\}">\$\{esc\(b\.text\)\}<\/h\$\{level\}>`;/);
  assert.doesNotMatch(blocksFn[0], /\bid=/, 'blocksHTML 严禁往标题写 id');

  // 2. index.html 存在 #artToc / #tocBtn（24347 rows 图标）/ #tocPanel，位于 #articleBody 与 #dDock 之间，无 <a href="#...">
  const bodyIdx = html.indexOf('id="articleBody"');
  const tocIdx = html.indexOf('id="artToc"');
  const dockIdx = html.indexOf('id="dDock"');
  assert.ok(bodyIdx > 0 && tocIdx > bodyIdx && dockIdx > tocIdx, '#artToc 位于 #articleBody 与 #dDock 之间');
  assert.match(html, /id="tocBtn"[^>]*aria-expanded="false"[^>]*aria-controls="tocPanel"/);
  assert.match(html, /id="tocBtn"[\s\S]*?class="ico ico-rows" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1\.6"/);
  const tocMarkup = html.slice(tocIdx, dockIdx);
  assert.doesNotMatch(tocMarkup, /<a\b/i, '目录面板严禁使用 <a href="#...">');

  // 3. app.js TOC 实现块：严禁 innerHTML、location.hash、history 操作、localStorage（PR-B3）
  const tocStart = appJs.indexOf('/* ---------- 长文折叠目录');
  const tocEnd = appJs.indexOf('/* ---------- 详情破图定高占位');
  assert.ok(tocStart > 0 && tocEnd > tocStart, 'app.js 包含独立的长文目录实现块');
  const tocBlock = appJs.slice(tocStart, tocEnd);
  assert.doesNotMatch(tocBlock, /innerHTML/, '长文目录严禁使用 innerHTML 拼接');
  assert.doesNotMatch(tocBlock, /location\.hash/, '长文目录严禁读写 location.hash');
  assert.doesNotMatch(tocBlock, /history\.(pushState|replaceState|back|go)/, '长文目录严禁操作 history');
  assert.doesNotMatch(tocBlock, /localStorage|sessionStorage/, 'PR-B2 严禁夹带 PR-B3 存储逻辑');
  assert.match(tocBlock, /\.closest\('\.art-orig, \.orig, \.quote'\)/, '严格排除原稿与引用区');
  assert.match(tocBlock, /textContent\s*=\s*entry\.text/, '标题文本严格通过 textContent 构建');

  // 4. closeArticle 未被改动加入 TOC 调用（收口依赖 #articleView MutationObserver）
  const closeFn = appJs.match(/function closeArticle\([\s\S]*?\n  \}\n/);
  assert.ok(closeFn, '存在 closeArticle');
  assert.doesNotMatch(closeFn[0], /Toc|toc/, '严禁触碰 closeArticle，收口须走 #articleView MutationObserver');
  assert.match(appJs, /if \(!avEl\.classList\.contains\('on'\)\) \{[\s\S]*?resetArticleToc\(\);/);

  // 5. app.css 不含桌面外侧栏目录与细阅读进度条，且不引入硬编码颜色
  assert.match(css, /\.toc-fab\{[^}]*bottom:10px;/);
  assert.match(css, /\.toc-item\.is-active::before\{[^}]*width:3px;[^}]*background:var\(--primary\)/);
  assert.doesNotMatch(css, /reading-progress|toc-sidebar/, '严禁夹带细阅读进度条或桌面外侧栏目录');

  // 6. docs/DESIGN.md 第 5 节已同步更新长文目录条款
  assert.match(designMd, /\*\*长文目录\*\*/);
  assert.match(designMd, /1500/);
  assert.match(designMd, /\.d-dock/);
  assert.match(designMd, /blocksHTML/);
});

test('红队 5：目录跳转图片延迟撑高追平决策 planTocJumpRealign 与生命周期收口契约（item:1021）', () => {
  // 1. 平滑滚动途中：上方图片延迟加载撑高 425px -> 续滚 smooth 至新目标
  assert.deepEqual(
    L.planTocJumpRealign({scrollTop: 900, nextTop: 2225, lastTargetTop: 1800, arrived: false, reduceMotion: false}),
    {action: 'smooth', top: 2225},
  );
  // 2. 平滑滚动途中：目标坐标未变化（误差 <= 1px）-> 忽略，不重打断动画
  assert.deepEqual(
    L.planTocJumpRealign({scrollTop: 900, nextTop: 1801, lastTargetTop: 1800, arrived: false, reduceMotion: false}),
    {action: 'none', top: 1801},
  );
  // 3. 滚动到站后：慢图或破图占位再撑高 425px -> 立即 instant 补偿对齐顶部
  assert.deepEqual(
    L.planTocJumpRealign({scrollTop: 1800, nextTop: 2225, lastTargetTop: 1800, arrived: true, reduceMotion: false}),
    {action: 'instant', top: 2225},
  );
  // 4. 滚动到站后：已精确对齐（误差 <= 1px）-> 忽略
  assert.deepEqual(
    L.planTocJumpRealign({scrollTop: 2225, nextTop: 2224.4, lastTargetTop: 2225, arrived: true, reduceMotion: false}),
    {action: 'none', top: 2224},
  );
  // 5. reduced-motion 模式下：无论 arrived 与否都走 instant 补偿
  assert.deepEqual(
    L.planTocJumpRealign({scrollTop: 1800, nextTop: 2225, lastTargetTop: 1800, arrived: false, reduceMotion: true}),
    {action: 'instant', top: 2225},
  );
  // 6. 非法输入与负值安全钳位
  assert.deepEqual(L.planTocJumpRealign({scrollTop: 100, nextTop: NaN, arrived: true}), {action: 'none', top: null});
  assert.deepEqual(L.planTocJumpRealign({scrollTop: 100, nextTop: -50, arrived: true}), {action: 'instant', top: 0});

  // 7. app.js TOC 追平实现契约：捕获图片 load/error + ResizeObserver + 用户交互立即放手 + 切篇/原文/重开清理
  const tocStart = appJs.indexOf('/* ---------- 长文折叠目录');
  const tocEnd = appJs.indexOf('/* ---------- 详情破图定高占位');
  const tocBlock = appJs.slice(tocStart, tocEnd);
  assert.match(tocBlock, /L\.planTocJumpRealign\(/);
  assert.match(tocBlock, /body\.addEventListener\('load',\s*onMedia,\s*true\)/);
  assert.match(tocBlock, /body\.addEventListener\('error',\s*onMedia,\s*true\)/);
  assert.match(tocBlock, /ResizeObserver/);
  assert.match(tocBlock, /\['wheel',\s*'touchstart',\s*'pointerdown'\]/);
  assert.match(tocBlock, /resetArticleToc\(\)\s*\{\s*cancelTocJumpSettle\(\);/);
  assert.match(tocBlock, /armRecheck\(\)/, '写入 scrollTop 后必须复核，防止合成器残余增量过冲后无守卫拉回');
  assert.match(tocBlock, /if \(hasScrollEnd && sawScroll\) return;/, '原生支持 scrollend 且已开始滚动时不得被 idleTimer 中途打断');
  assert.match(appJs, /function syncTocForOrigMode\(inOrig\)\s*\{\s*if \(inOrig\)\s*\{\s*cancelTocJumpSettle\(\);/);
});

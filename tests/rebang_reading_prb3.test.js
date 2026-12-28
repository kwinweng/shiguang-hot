// 拾光资讯 item:258 PR-B3（篇内块级阅读位置记忆 · 本机跨进程最多 20 篇）纯函数与静态红线契约红队单测。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB = path.join(__dirname, '../web-v11');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
const libJs = fs.readFileSync(path.join(WEB, 'lib.js'), 'utf8');
const designMd = fs.readFileSync(path.join(__dirname, '../docs/DESIGN.md'), 'utf8');

test('红队 1：进度判定精确边界（>=95%、距底 <=24px、顶部 <=20px、短文 <=clientHeight+40）', () => {
  assert.equal(L.READ_POS_KEY, 'rebang_read_pos_v1');
  assert.equal(L.READ_POS_MAX_ENTRIES, 20);
  assert.equal(L.READ_POS_DONE_RATIO, 0.95);
  assert.equal(L.READ_POS_DONE_MARGIN_PX, 24);
  assert.equal(L.READ_POS_TOP_THRESHOLD_PX, 20);
  assert.equal(L.READ_POS_MIN_OVERFLOW_PX, 40);

  // 短文不足一屏（含恰好 +40px 边界）-> shouldClear=true, shouldSave=false
  const shortExact = L.evaluateReadProgress({scrollTop: 30, clientHeight: 700, scrollHeight: 740});
  assert.equal(shortExact.shortArticle, true);
  assert.equal(shortExact.shouldSave, false);
  assert.equal(shortExact.shouldClear, true);

  // 滚回顶部附近（<=20px）-> shouldClear=true, shouldSave=false
  const nearTop = L.evaluateReadProgress({scrollTop: 20, clientHeight: 700, scrollHeight: 3000});
  assert.equal(nearTop.nearTop, true);
  assert.equal(nearTop.shouldSave, false);
  assert.equal(nearTop.shouldClear, true);

  // 正常中段（21px 且进度 < 95%）-> shouldSave=true, shouldClear=false
  const mid = L.evaluateReadProgress({scrollTop: 21, clientHeight: 700, scrollHeight: 3000});
  assert.equal(mid.shortArticle, false);
  assert.equal(mid.nearTop, false);
  assert.equal(mid.finished, false);
  assert.equal(mid.shouldSave, true);
  assert.equal(mid.shouldClear, false);

  // 恰好 95%（(2150 + 700) / 3000 = 0.95）-> finished=true, shouldClear=true
  const done95 = L.evaluateReadProgress({scrollTop: 2150, clientHeight: 700, scrollHeight: 3000});
  assert.equal(done95.finished, true);
  assert.equal(done95.shouldSave, false);
  assert.equal(done95.shouldClear, true);

  // 超长文距底恰好 24px（即使比例 94.9%）-> finished=true, shouldClear=true
  const doneMargin = L.evaluateReadProgress({scrollTop: 49276, clientHeight: 700, scrollHeight: 50000});
  assert.equal(doneMargin.remaining, 24);
  assert.equal(doneMargin.finished, true);
  assert.equal(doneMargin.shouldClear, true);

  // 94.9% 且距底 > 24px -> 仍应保存
  const almostDone = L.evaluateReadProgress({scrollTop: 2140, clientHeight: 700, scrollHeight: 3000});
  assert.equal(almostDone.finished, false);
  assert.equal(almostDone.shouldSave, true);
});

test('红队 2：块级锚点定位与 Aa 调字号重排恢复坐标计算（不按百分比、防越界钳位）', () => {
  // bodyTop = 56：块 0/1 已滚出视口，块 2 跨过视口顶沿（top=-40, bottom=140），应选中块 2 且 offsetPx = -96
  const anchor = L.findFirstVisibleBlockAnchor(
    [
      {top: -260, bottom: -140, height: 120},
      {top: -120, bottom: 56, height: 176}, // bottom === bodyTop，不算可见
      {top: -40, bottom: 140, height: 180},
      {top: 156, bottom: 320, height: 164},
    ],
    56,
    {source: 'blocks'},
  );
  assert.deepEqual(anchor, {kind: 'block', source: 'blocks', blockIndex: 2, offsetPx: -96});

  // 同字号恢复：scrollTop=0 时块 2 位于 top=500 -> 目标 scrollTop = 0 + (500 - 56) - (-96) = 540
  assert.equal(
    L.calcRestoreScrollTop(
      {...anchor, updatedAt: 100},
      {scrollTop: 0, bodyTop: 56, blockRect: {top: 500, bottom: 680, height: 180}, maxScroll: 3000},
    ),
    540,
  );

  // Aa 调大字号（16px -> 26px）重排：块 2 上方总高暴增，scrollTop=0 时块 2 下移到 top=1180、高变为 280
  // 恢复后目标 scrollTop = 0 + (1180 - 56) - (-96) = 1220，块 2 仍精准留在原偏移，不受总高变化影响
  assert.equal(
    L.calcRestoreScrollTop(
      {...anchor, updatedAt: 100},
      {scrollTop: 0, bodyTop: 56, blockRect: {top: 1180, bottom: 1460, height: 280}, maxScroll: 5000},
    ),
    1220,
  );

  // Aa 调小字号（26px -> 14px）：块 2 高度缩至 70px（小于 |-96|），应钳位偏移防止整块滚出视口上方
  const shrunkTop = L.calcRestoreScrollTop(
    {...anchor, updatedAt: 100},
    {scrollTop: 0, bodyTop: 56, blockRect: {top: 300, bottom: 370, height: 70}, maxScroll: 3000},
  );
  // 块顶 300 - bodyTop 56 = 244；有效偏移被钳位至 -(70 - 24) = -46 -> 244 + 46 = 290，保留 24px 可见
  assert.equal(shrunkTop, 290);

  // 上下边界钳位 & scroll 降级类型
  assert.equal(
    L.calcRestoreScrollTop(
      {kind: 'block', source: 'p', blockIndex: 0, offsetPx: 200, updatedAt: 100},
      {scrollTop: 0, bodyTop: 56, blockRect: {top: 100, bottom: 200, height: 100}, maxScroll: 800},
    ),
    0,
  );
  assert.equal(
    L.calcRestoreScrollTop({kind: 'scroll', scrollTop: 950, updatedAt: 100}, {maxScroll: 600}),
    600,
  );
});

test('红队 3：LRU 最多保留 20 篇淘汰与更新既有篇目刷新新近度', () => {
  let map = {};
  for (let i = 1; i <= 20; i++) {
    map = L.upsertReadPos(map, `art:${i}`, {kind: 'block', source: 'blocks', blockIndex: i, offsetPx: -i}, {now: 1000 + i});
  }
  assert.equal(Object.keys(map).length, 20);
  assert.ok(map['art:1']);
  assert.ok(map['art:20']);

  // 写入第 21 篇 -> 自动淘汰最旧的 art:1，严格保持 <= 20
  map = L.upsertReadPos(map, 'art:21', {kind: 'block', source: 'blocks', blockIndex: 21, offsetPx: 0}, {now: 2000});
  assert.equal(Object.keys(map).length, 20);
  assert.equal(map['art:1'], undefined, '第 21 篇写入后必须淘汰最旧第 1 篇');
  assert.ok(map['art:2']);
  assert.ok(map['art:21']);

  // 刷新最旧存活篇 art:2 的新近度后再写第 22 篇 -> 淘汰 art:3 而保留 art:2
  map = L.upsertReadPos(map, 'art:2', {kind: 'block', source: 'blocks', blockIndex: 9, offsetPx: -12}, {now: 3000});
  map = L.upsertReadPos(map, 'art:22', {kind: 'block', source: 'blocks', blockIndex: 5, offsetPx: 0}, {now: 3001});
  assert.equal(Object.keys(map).length, 20);
  assert.ok(map['art:2'], '更新既有篇目应刷新其新近度不被淘汰');
  assert.equal(map['art:2'].blockIndex, 9);
  assert.equal(map['art:3'], undefined, '次旧篇目 art:3 应被淘汰');
  assert.ok(map['art:22']);

  // deleteReadPos 不可变删除
  const afterDel = L.deleteReadPos(map, 'art:22');
  assert.equal(Object.keys(afterDel).length, 19);
  assert.equal(afterDel['art:22'], undefined);
  assert.ok(map['art:22'], '原 map 不应被原地修改');
});

test('红队 4：脏 JSON、非法字段、超量记录与原型污染键 100% 安全降级', () => {
  assert.deepEqual(L.parseReadPosMap('{bad'), {});
  assert.deepEqual(L.parseReadPosMap('null'), {});
  assert.deepEqual(L.parseReadPosMap('[]'), {});
  assert.deepEqual(L.parseReadPosMap('"str"'), {});
  assert.deepEqual(L.parseReadPosMap('42'), {});
  assert.deepEqual(L.parseReadPosMap(undefined), {});
  assert.deepEqual(L.parseReadPosMap(null), {});

  // 非法字段全部丢弃，合法条目照常保留
  const mixed = JSON.stringify({
    badNeg: {blockIndex: -3, offsetPx: 'NaN'},
    badFloat: {kind: 'block', blockIndex: 1.5, offsetPx: 0, updatedAt: 100},
    badKind: {kind: 'percent', blockIndex: 2, offsetPx: 0, updatedAt: 100},
    badSource: {kind: 'block', source: 'div', blockIndex: 2, offsetPx: 0, updatedAt: 100},
    badScroll: {kind: 'scroll', scrollTop: 10, updatedAt: 100},
    badUpdated: {kind: 'block', blockIndex: 2, offsetPx: 0, updatedAt: -5},
    okBlock: {kind: 'block', source: 'blocks', blockIndex: 4, offsetPx: -99999, updatedAt: 500},
    okScroll: {kind: 'scroll', scrollTop: 320.6, updatedAt: 600},
  });
  const parsed = L.parseReadPosMap(mixed);
  assert.deepEqual(Object.keys(parsed).sort(), ['okBlock', 'okScroll']);
  assert.equal(parsed.okBlock.offsetPx, -L.READ_POS_MAX_OFFSET_ABS, '极端 offsetPx 应被安全钳位');
  assert.equal(parsed.okScroll.scrollTop, 321);

  // 原型污染防御
  const protoJson = '{"__proto__":{"kind":"block","blockIndex":1,"offsetPx":0,"updatedAt":1},"constructor":{"kind":"block","blockIndex":1,"offsetPx":0,"updatedAt":1},"safe:1":{"kind":"block","blockIndex":2,"offsetPx":0,"updatedAt":2}}';
  const safeParsed = L.parseReadPosMap(protoJson);
  assert.deepEqual(Object.keys(safeParsed), ['safe:1']);
  assert.equal(({}).blockIndex, undefined);

  // 超量 25 条原始 JSON 解析自动按 LRU 裁剪至 20 条
  const huge = {};
  for (let i = 1; i <= 25; i++) huge[`k:${i}`] = {kind: 'block', source: 'blocks', blockIndex: i, offsetPx: 0, updatedAt: i};
  const trimmed = L.parseReadPosMap(JSON.stringify(huge));
  assert.equal(Object.keys(trimmed).length, 20);
  assert.equal(trimmed['k:5'], undefined);
  assert.ok(trimmed['k:6']);
  assert.ok(trimmed['k:25']);
});

test('红队 5：静态红线契约（未改 blocksHTML / closeArticle / popstate、100% try/catch、step 区分、DESIGN.md 同步）', () => {
  // 1. blocksHTML 严禁改动写入 id
  const blocksFn = libJs.match(/function blocksHTML\([\s\S]*?\n  \}\n/);
  assert.ok(blocksFn, 'lib.js 存在 blocksHTML');
  assert.doesNotMatch(blocksFn[0], /\bid=/, 'blocksHTML 严禁写 id');

  // 2. closeArticle 与 popstate 处理器严禁被 PR-B3 改动
  const closeFn = appJs.match(/function closeArticle\([\s\S]*?\n  \}\n/);
  assert.ok(closeFn, '存在 closeArticle');
  assert.doesNotMatch(closeFn[0], /ReadPos|readPos|localStorage/, '严禁触碰 closeArticle');

  const popStart = appJs.indexOf("window.addEventListener('popstate'");
  const popEnd = appJs.indexOf('/* ---------- 刷新 ---------- */');
  assert.ok(popStart > 0 && popEnd > popStart);
  const popBlock = appJs.slice(popStart, popEnd);
  assert.doesNotMatch(popBlock, /ReadPos|readPos|localStorage/, '严禁触碰 popstate 返回栈');

  // 3. PR-B3 实现块独立且全部 localStorage 访问包在 try/catch 中
  const posStart = appJs.indexOf('/* ---------- 篇内块级阅读位置记忆');
  const posEnd = appJs.indexOf('async function step(dir)');
  assert.ok(posStart > 0 && posEnd > posStart, 'app.js 包含独立的 PR-B3 实现块');
  const posBlock = appJs.slice(posStart, posEnd);
  assert.match(posBlock, /function safeReadPosLoad\(\)\s*\{\s*try\s*\{[\s\S]*?localStorage\.getItem\(L\.READ_POS_KEY\)/);
  assert.match(posBlock, /function safeReadPosWrite\(map\)\s*\{\s*try\s*\{[\s\S]*?localStorage\.setItem\(L\.READ_POS_KEY/);
  // 确认 PR-B3 块内仅上述两处 localStorage. 访问且均在 try 中
  assert.equal((posBlock.match(/localStorage\./g) || []).length, 2, 'PR-B3 所有 localStorage 访问均须经安全包装函数');
  assert.match(posBlock, /updateTocActive\(false\)/, '恢复位置后必须立刻同步长文目录高亮节');
  assert.match(posBlock, /body\.dataset\.readPosSettling\s*=\s*'1'/, '待解码图片重定位期间必须暴露明确就绪状态');
  assert.match(posBlock, /delete body\.dataset\.readPosSettling/, '全部待解码图片重定位完成或取消时必须清除就绪标记');
  assert.match(posBlock, /settledImgs\.size\s*>=\s*pendingImgs\.length\)\s*cancelReadPosSettle\(\)/, '全部图片落定后必须立刻结束 settle 并回收监听');

  // 4. step() 传入 fromStep: true
  const stepFn = appJs.match(/async function step\(dir\)\s*\{[\s\S]*?\n  \}\n/);
  assert.ok(stepFn);
  assert.match(stepFn[0], /fromStep:\s*true/, 'step() 连续翻篇必须标记 fromStep: true');

  // 5. openItem 在 body.scrollTop = 0 之后恢复，且切篇前先补存旧文章
  const openStart = appJs.indexOf('async function openItem(');
  const openEnd = appJs.indexOf('function closeArticle(');
  assert.ok(openStart > 0 && openEnd > openStart);
  const openBlock = appJs.slice(openStart, openEnd);
  const flushIdx = openBlock.indexOf('flushArticleReadPos(');
  const htmlIdx = openBlock.indexOf('body.innerHTML = articleHTML(it)');
  const zeroIdx = openBlock.indexOf('body.scrollTop = 0');
  const tocIdx = openBlock.indexOf('initArticleToc(body)');
  const initPosIdx = openBlock.indexOf('initArticleReadPos(body, id');
  assert.ok(flushIdx > 0 && flushIdx < htmlIdx, 'openItem 必须在替换 DOM 前补存上一篇阅读位置');
  assert.ok(zeroIdx > htmlIdx && tocIdx > zeroIdx && initPosIdx > tocIdx, 'openItem 必须在 scrollTop=0 和 initArticleToc 之后恢复阅读位置');

  // 6. MutationObserver、pagehide、visibilitychange 离场补存
  assert.match(appJs, /if \(!avEl\.classList\.contains\('on'\)\) \{[\s\S]*?flushArticleReadPos\(\{clearActive:\s*true\}\);/);
  assert.match(appJs, /window\.addEventListener\('pagehide',\s*\(\)\s*=>\s*flushArticleReadPos/);
  assert.match(appJs, /visibilitychange[\s\S]*?document\.hidden[\s\S]*?flushArticleReadPos/);

  // 7. docs/DESIGN.md 第 5 节同步条款
  assert.match(designMd, /\*\*阅读位置记忆\*\*/);
  assert.match(designMd, /localStorage/);
  assert.match(designMd, /20 篇/);
  assert.match(designMd, /95%/);
});

// item:841-C 红队单测：WEB_SOURCES 动态化、工具与项目分组筛选路径/归属判定、代码块语言标签与复制按钮、DOM/CSS 契约。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');

test('WEB_SOURCES 动态扩展与静态兜底兼容（新增源无需手工改 lib.js）', () => {
  try {
    // 1. 默认离线兜底集仍包含已知源与旧停用快照源
    assert.equal(L.isWebNews({kind: 'news', source_id: 'bbc-world'}), true);
    assert.equal(L.isWebNews({kind: 'news', source_id: 'guardian-world'}), true);
    assert.equal(L.isWebNews({kind: 'news', source_id: 'future-llm-blog'}), false);

    // 2. meta.web_sources 动态扩展：新网站立即被识别，同时保留历史静态兜底
    L.setWebSources(['future-llm-blog', '  new-cookbook-hub  ', '', null, 123]);
    assert.equal(L.isWebNews({kind: 'news', source_id: 'future-llm-blog'}), true);
    assert.equal(L.isWebNews({kind: 'news', source_id: 'new-cookbook-hub'}), true);
    assert.equal(L.isWebNews({kind: 'news', source_id: 'guardian-world'}), true);
    assert.equal(L.isWebNews({kind: 'post', source_id: 'future-llm-blog'}), false);

    // 3. dupHTML 同样遵循动态 WEB_SOURCES（未中文放行的新源合并引用不泄漏英文原文）
    const dup = L.dupHTML({
      id: 'main:1', source_id: 'google-blog', source_name: 'Google Blog',
      merged: [{id: 'new:2', source_id: 'future-llm-blog', source_name: 'Future LLM', title: 'English only headline'}],
    });
    assert.equal(dup, '');

    // 4. replace 模式与重置回静态兜底
    L.setWebSources(['only-this-source'], {replace: true});
    assert.equal(L.isWebNews({kind: 'news', source_id: 'only-this-source'}), true);
    assert.equal(L.isWebNews({kind: 'news', source_id: 'bbc-world'}), false);

    L.setWebSources(null);
    assert.equal(L.isWebNews({kind: 'news', source_id: 'bbc-world'}), true);
    assert.equal(L.isWebNews({kind: 'news', source_id: 'only-this-source'}), false);
  } finally {
    L.setWebSources(null);
  }
});

test('分组分页路径解析、分组列表校验与防路径穿越红队', () => {
  assert.equal(L.channelPagePath('tools', 1), 'channel/tools/page-1.json');
  assert.equal(L.channelPagePath('tools', 2, ''), 'channel/tools/page-2.json');
  assert.equal(L.channelPagePath('tools', 2, 'all'), 'channel/tools/page-2.json');
  assert.equal(L.channelPagePath('tools', 1, 'official-blog'), 'channel/tools/g-official-blog/page-1.json');
  assert.equal(L.channelPagePath('tools', 3, 'oss-tools'), 'channel/tools/g-oss-tools/page-3.json');

  // 非法/穿越路径与坏页码安全退回全量分页第 1 页
  assert.equal(L.channelPagePath('tools', 0, '../etc/passwd'), 'channel/tools/page-1.json');
  assert.equal(L.channelPagePath('tools', -5, 'bad/group'), 'channel/tools/page-1.json');
  assert.equal(L.channelPagePath('tools', 1, 'UPPER_BAD'), 'channel/tools/page-1.json');

  // channelGroupsOf 仅在有效分组 >1 时返回，自动去重与过滤坏数据
  assert.deepEqual(L.channelGroupsOf({slug: 'current'}), []);
  assert.deepEqual(L.channelGroupsOf({slug: 'single', groups: [{id: 'only', name: '唯一', count: 5}]}), []);
  const toolsMeta = {
    slug: 'tools',
    groups: [
      {id: 'official-blog', name: '模型官方', count: 10, pages: 1},
      {id: 'cookbook', name: 'Cookbook', count: 2, pages: 1},
      {id: 'oss-tools', name: '开源工具', count: 35, pages: 2},
      {id: 'official-blog', name: '重复', count: 99, pages: 4},
      {id: '../evil', name: '非法', count: 1, pages: 1},
    ],
  };
  assert.deepEqual(L.channelGroupsOf(toolsMeta), [
    {id: 'official-blog', name: '模型官方', count: 10, pages: 1},
    {id: 'cookbook', name: 'Cookbook', count: 2, pages: 1},
    {id: 'oss-tools', name: '开源工具', count: 35, pages: 2},
  ]);

  assert.equal(L.activeChannelGroup(toolsMeta, 'cookbook'), 'cookbook');
  assert.equal(L.activeChannelGroup(toolsMeta, 'all'), '');
  assert.equal(L.activeChannelGroup(toolsMeta, 'non-existent'), '');
  assert.equal(L.activeChannelGroup({slug: 'current'}, 'official-blog'), '');
});

test('item:823 分栏同步扩展：工具频道切换分组时精准判定右栏详情归属且不误杀', () => {
  try {
    L.setSourceGroups({
      'google-blog': 'official-blog',
      'claude-cookbooks': 'cookbook',
      'github-trending': 'oss-tools',
    });
    const officialItem = {id: 'google-blog:1', kind: 'news', channel: 'tools', source_id: 'google-blog'};
    const ossItem = {id: 'github-trending:1', kind: 'news', channel: 'tools', source_id: 'github-trending'};

    // 同分组保留，跨分组清除，回「全部」保留
    assert.equal(L.articleBelongsToStream(officialItem, {view: 'channels', channel: 'tools', group: ''}), true);
    assert.equal(L.articleBelongsToStream(officialItem, {view: 'channels', channel: 'tools', group: 'official-blog'}), true);
    assert.equal(L.articleBelongsToStream(officialItem, {view: 'channels', channel: 'tools', group: 'cookbook'}), false);
    assert.equal(L.articleBelongsToStream(ossItem, {view: 'channels', channel: 'tools', group: 'official-blog'}), false);
    assert.equal(L.articleBelongsToStream(ossItem, {view: 'channels', channel: 'tools', group: 'oss-tools'}), true);

    assert.equal(L.shouldClearDetailOnStreamSwitch({
      isSplitPane: true, articleOpen: true, item: ossItem,
      target: {view: 'channels', channel: 'tools', group: 'official-blog'}, reason: 'user_switch',
    }), true);
    assert.equal(L.shouldClearDetailOnStreamSwitch({
      isSplitPane: true, articleOpen: true, item: officialItem,
      target: {view: 'channels', channel: 'tools', group: 'official-blog'}, reason: 'user_switch',
    }), false);
    assert.equal(L.shouldClearDetailOnStreamSwitch({
      isSplitPane: true, articleOpen: true, item: ossItem,
      target: {view: 'channels', channel: 'tools', group: 'official-blog'}, reason: 'refresh',
    }), false);
  } finally {
    L.setSourceGroups(null);
  }
});

test('代码块 <pre class="b-pre"> 渲染：语言标签、复制按钮、无障碍属性与 XSS 防护', () => {
  // 1. 带合法 lang 字段
  const pyHtml = L.blocksHTML([{
    type: 'pre',
    lang: 'language-Python',
    text: 'def greet(name: str) -> str:\n    return f"Hello <{name}>"',
  }]);
  assert.match(pyHtml, /class="b-code" data-code-block/);
  assert.match(pyHtml, /<span class="b-code-lang" data-code-lang="python">python<\/span>/);
  assert.match(pyHtml, /<button type="button" class="b-code-copy" data-copy-code aria-label="复制 python 代码">/);
  assert.match(pyHtml, /<span>复制<\/span><\/button>/);
  assert.match(pyHtml, /<pre class="b-pre" data-lang="python"><code>def greet\(name: str\) -&gt; str:\n    return f&quot;Hello &lt;\{name\}&gt;&quot;<\/code><\/pre>/);
  assert.doesNotMatch(pyHtml, /\bid=/);

  // 2. 无 lang 或含非法注入字符时省略语言标签，不产生 XSS
  const plainHtml = L.blocksHTML([{type: 'pre', text: 'echo "ok"'}]);
  assert.doesNotMatch(plainHtml, /b-code-lang/);
  assert.match(plainHtml, /aria-label="复制代码"/);
  assert.match(plainHtml, /<pre class="b-pre"><code>echo &quot;ok&quot;<\/code><\/pre>/);

  const evilHtml = L.blocksHTML([{type: 'pre', lang: '"><script>alert(1)</script>', text: 'curl https://example.test'}]);
  assert.doesNotMatch(evilHtml, /b-code-lang/);
  assert.doesNotMatch(evilHtml, /<script>/);
  assert.match(evilHtml, /aria-label="复制代码"/);
});

test('DOM / app.js / app.css 契约：分组胶囊条、空态文案、切频道重置与代码块样式', () => {
  assert.match(html, /<nav class="chips ch-bar" id="chBar"[^>]*><\/nav><nav class="chips ch-group-bar" id="chGroupBar" role="group" aria-label="分组筛选" hidden><\/nav>/);
  assert.match(appJs, /L\.setWebSources\(meta\?\.web_sources\)/);
  assert.match(appJs, /L\.setSourceGroups\(meta\?\.source_groups\)/);
  assert.match(appJs, /该分组暂无最新内容/);
  assert.match(appJs, /resetChannelGroupIfNeeded/);
  assert.match(appJs, /\[data-copy-code\]/);
  assert.match(appJs, /已复制/);

  assert.match(css, /\.ch-group-bar\{[^}]*overflow-x:auto/);
  assert.match(css, /\.ch-group-pill::after\{[^}]*height:44px/);
  assert.match(css, /\.b-code-copy::after\{[^}]*width:max\(100%,44px\)[^}]*height:max\(100%,44px\)/);
  assert.match(css, /\.art-blocks \.b-code \.b-pre\{[^}]*overflow-x:auto/);
  assert.match(css, /@media \(min-width:1024px\)\{[\s\S]*?\.ch-group-bar\{top:0\}/);
});

test('R1 回归：#chGroupBar 仅在 boot() 绑定 1 次，切换分组保留 savedOffset 且空分组重试渲染 data-group-empty', () => {
  // 1. 严格单次 click 绑定，绝不误插入 trackInputModality
  const clickBindings = appJs.match(/chGroupBar\.addEventListener\('click'/g) || [];
  assert.equal(clickBindings.length, 1, '#chGroupBar click 监听器全文件必须且仅能绑定 1 次');

  const trackBlock = appJs.match(/\(function trackInputModality\(\)[\s\S]*?\}\)\(\);/);
  assert.ok(trackBlock, 'app.js 存在 trackInputModality');
  assert.doesNotMatch(trackBlock[0], /chGroupBar|selectChannelGroup/, 'trackInputModality 内严禁绑定 #chGroupBar');

  const bootIdx = appJs.indexOf('async function boot()');
  const bindIdx = appJs.indexOf("chGroupBar.addEventListener('click'");
  assert.ok(bootIdx > 0 && bindIdx > bootIdx, '#chGroupBar click 监听器必须位于 boot() 内');

  // 2. 模拟单次绑定 vs 双次绑定行为：切回已滚动的分组必须恢复 savedOffset，不得因二次触发重置为 0
  const scrollMem = L.createScrollMemory();
  scrollMem.save('ch:tools:g:oss-tools', 420);
  let activeGroup = 'official-blog';
  const pinnedOffsets = [];
  const selectOnce = (nextGroup) => {
    if (nextGroup === activeGroup) {
      pinnedOffsets.push(0);
      return;
    }
    activeGroup = nextGroup;
    pinnedOffsets.push(scrollMem.get(`ch:tools:g:${nextGroup}`) || 0);
  };
  for (let i = 0; i < clickBindings.length; i++) selectOnce('oss-tools');
  assert.deepEqual(pinnedOffsets, [420], '单次点击切换分组必须仅触发一次并恢复 savedOffset=420');

  // 3. renderFeed 失败重试若返回空分组，必须插入 GROUP_EMPTY_HTML（data-group-empty + 该分组暂无最新内容）
  assert.match(appJs, /const GROUP_EMPTY_HTML\s*=\s*'<div class="group-empty" data-group-empty role="status"><p class="muted">该分组暂无最新内容<\/p><\/div>';/);
  const renderFeedFn = appJs.match(/function renderFeed\(slug, from, group = activeGroupOf\(slug\)\)[\s\S]*?\n  \}/);
  assert.ok(renderFeedFn, 'app.js 存在 renderFeed');
  assert.match(renderFeedFn[0], /shouldShowGroupEmpty\s*=\s*Boolean\(group && st\.loaded && !st\.loading && !st\.error && !st\.list\.length\)/);
  assert.match(renderFeedFn[0], /feedEl\.insertAdjacentHTML\('afterbegin',\s*GROUP_EMPTY_HTML\)/);
});

test('item:879 回归：频道/分组跨构建版本 StaleBuild 自动恢复、重试解锁与冷启动保留 #chGroupBar', () => {
  // 1. loadPage 记录 StaleBuild 状态，selectChannelGroup 与 loadMore 均接入 recoverChannelBuild
  assert.match(appJs, /st\.stale\s*=\s*e instanceof StaleBuild/);
  assert.match(appJs, /async function recoverChannelBuild\(/);
  assert.match(appJs, /if \(!manual && chRecoveryEpoch === expectedEpoch\) return false;/);
  assert.match(appJs, /async function installFreshPublication\(/);

  // 2. [data-retry] 手动重试走 {manual: true}，可刷新 meta.json 并绕过浏览器缓存
  assert.match(appJs, /loadMore\(slug, group, \{manual: true\}\)/);

  // 3. #chGroupBar 点击优先读取自身 data-ch；冷启动失败分支不得移除 #chGroupBar
  assert.match(appJs, /const slug = chGroupBar\.dataset\.ch \|\| channels\(\)\[curCh\]\?\.slug \|\| ''/);
  assert.match(appJs, /\$\$\('#channelRoot > :not\(#chBar\):not\(#chGroupBar\)'\)\.forEach\(el => el\.remove\(\)\)/);
  assert.doesNotMatch(appJs, /\$\$\('#channelRoot > :not\(#chBar\)'\)\.forEach/);
});

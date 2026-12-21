// 拾光资讯 item:677 PR-2 红队 8 组边界单测（Aa 排版设置/系统字体栈/焦点安全/Esc 分层/复制全文/今日导读/书页元信息/静态契约）。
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

function makeStorage(initial = {}, opts = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem(k) {
      if (opts.throwGet) throw opts.throwGet;
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      if (opts.throwSet) throw opts.throwSet;
      map.set(k, String(v));
    },
    removeItem(k) {
      if (opts.throwSet) throw opts.throwSet;
      map.delete(k);
    },
    dump() { return Object.fromEntries(map.entries()); },
  };
}

test('红队 1：Aa 排版偏好三主题/四系统字体/15–22px 钳位/3 档行距/3 档栏宽/别名兼容/无痕与脏 JSON 零抛错', () => {
  assert.equal(L.READER_FONT_SIZE_MIN, 15);
  assert.equal(L.READER_FONT_SIZE_MAX, 22);
  assert.equal(L.clampReaderFontSize(10), 15);
  assert.equal(L.clampReaderFontSize(15), 15);
  assert.equal(L.clampReaderFontSize(17.4), 17);
  assert.equal(L.clampReaderFontSize(22), 22);
  assert.equal(L.clampReaderFontSize(99), 22);
  assert.equal(L.clampReaderFontSize('bad'), 17);

  // 别名与数值归一化（v3.0 旧 sepia / 暖纸平滑映射为 light，保留 light / dark / system）
  assert.deepEqual(
    L.sanitizeReaderPrefs({theme: 'sepia', font: 'system', fontSize: 18, lineHeight: 1.6, colWidth: 580}),
    {theme: 'light', font: 'sys', fontSize: 18, lineHeight: 'compact', colWidth: 'narrow'},
  );
  assert.deepEqual(
    L.sanitizeReaderPrefs({theme: 'system', font: 'sans', fontSize: 17, lineHeight: 1.85, colWidth: 680}),
    {theme: 'system', font: 'sans', fontSize: 17, lineHeight: 'normal', colWidth: 'normal'},
  );
  assert.deepEqual(
    L.sanitizeReaderPrefs({theme: 'dark', font: 'kai', fontSize: 22, lineHeight: 2.05, colWidth: '780px'}),
    {theme: 'dark', font: 'kai', fontSize: 22, lineHeight: 'loose', colWidth: 'wide'},
  );

  // 持久化、恢复默认与损坏 JSON / 无痕抛错安全降级（旧 sepia 存储值自动映射为 light）
  const st = makeStorage({[L.READER_PREFS_KEY]: JSON.stringify({theme: 'sepia', font: 'serif', fontSize: 20})});
  assert.deepEqual(L.loadReaderPrefs(st), {
    prefs: {theme: 'light', font: 'serif', fontSize: 20, lineHeight: 'normal', colWidth: 'normal'},
    hasExplicitTheme: true,
  });
  assert.equal(L.saveReaderPrefs({theme: 'system', font: 'serif', fontSize: 21, lineHeight: 'loose', colWidth: 'wide'}, st).ok, true);
  assert.deepEqual(L.loadReaderPrefs(st), {
    prefs: {theme: 'system', font: 'serif', fontSize: 21, lineHeight: 'loose', colWidth: 'wide'},
    hasExplicitTheme: true,
  });
  assert.equal(L.saveReaderPrefs(L.DEFAULT_READER_PREFS, st).ok, true);
  assert.deepEqual(L.loadReaderPrefs(st).prefs, L.DEFAULT_READER_PREFS);

  const broken = makeStorage({}, {throwGet: new DOMException('denied', 'SecurityError'), throwSet: new DOMException('full', 'QuotaExceededError')});
  assert.deepEqual(L.loadReaderPrefs(broken).prefs, L.DEFAULT_READER_PREFS);
  assert.equal(L.saveReaderPrefs({theme: 'dark'}, broken).ok, false);

  const corrupt = makeStorage({[L.READER_PREFS_KEY]: '{not-json'});
  assert.deepEqual(L.loadReaderPrefs(corrupt).prefs, L.DEFAULT_READER_PREFS);
});

test('红队 2：isEditableTarget 精确识别 input/textarea/select/contenteditable 及子节点，普通元素放行', () => {
  assert.equal(L.isEditableTarget(null), false);
  assert.equal(L.isEditableTarget({tagName: 'DIV'}), false);
  assert.equal(L.isEditableTarget({tagName: 'BUTTON'}), false);
  assert.equal(L.isEditableTarget({tagName: 'INPUT'}), true);
  assert.equal(L.isEditableTarget({tagName: 'textarea'}), true);
  assert.equal(L.isEditableTarget({tagName: 'SELECT'}), true);
  assert.equal(L.isEditableTarget({tagName: 'DIV', isContentEditable: true}), true);
  assert.equal(L.isEditableTarget({tagName: 'DIV', getAttribute: k => (k === 'contenteditable' ? '' : null)}), true);
  assert.equal(L.isEditableTarget({tagName: 'DIV', getAttribute: k => (k === 'contenteditable' ? 'true' : null)}), true);
  assert.equal(L.isEditableTarget({tagName: 'DIV', getAttribute: k => (k === 'contenteditable' ? 'false' : null)}), false);
  assert.equal(L.isEditableTarget({tagName: 'SPAN', closest: sel => (sel.includes('contenteditable') ? {} : null)}), true);
});

test('红队 3：书页阅读时长/字数确定性计算、原文副标题不重复、无站内原文不暴露切换', () => {
  const zhArticle = {
    id: 'cna:1', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: '中央社国际',
    title: '合成中文原创新闻标题',
    body: '这是一篇用于校验阅读时长与字数确定性计算的真实合成正文。'.repeat(40),
    url: 'https://example.test/zh-1', published_at: '2026-12-16T08:00:00Z', lang: 'zh', translated: false,
  };
  const stats = L.readingStats(zhArticle);
  assert.ok(stats.chars > 1000);
  assert.equal(stats.minutes, Math.max(1, Math.round(stats.chars / L.READER_CHARS_PER_MIN)));
  assert.match(stats.text, /^约 \d+ 分钟 · \d{1,3}(?:,\d{3})* 字$/);
  assert.equal(L.originalSubtitleOf(zhArticle), '');
  assert.equal(L.hasStandaloneOriginalBody(zhArticle), false);

  // 空正文绝不编造数字
  const emptyItem = {id: 'empty:1', kind: 'news', title: '', summary: '', body: ''};
  assert.deepEqual(L.readingStats(emptyItem), {chars: 0, minutes: 0, text: ''});

  // 含独立外文标题与站内原文正文
  const enTranslated = {
    id: 'openai:tr-1', kind: 'news', channel: 'tech-ai', source_id: 'openai-blog', source_name: 'OpenAI Blog',
    title: 'Building Reliable Agent Evals',
    summary: 'Original English summary for testing.',
    body: 'Original English full body text.',
    blocks: [{type: 'p', text: 'Original English full body text.'}],
    url: 'https://example.test/en-1', published_at: '2026-12-16T09:00:00Z', lang: 'en', translated: true,
    translation: {
      title: '构建可靠的 Agent 评测体系',
      summary: '中文合成摘要内容。',
      summary_source: 'Original English summary for testing.',
      body: '中文合成完整正文内容。',
      blocks: [{type: 'p', text: '中文合成完整正文内容。'}],
    },
  };
  assert.equal(L.originalSubtitleOf(enTranslated), 'Building Reliable Agent Evals');
  assert.equal(L.hasStandaloneOriginalBody(enTranslated), true);

  // 原标题与中文标题相同绝不重复显示
  const dupTitle = {
    ...enTranslated,
    title: '构建可靠的 Agent 评测体系',
  };
  assert.equal(L.originalSubtitleOf(dupTitle), '');
});

test('红队 3B：hasStandaloneOriginalBody 与 articleOriginalHTML / postDetailHTML 双向一致（6 组边界）', () => {
  // 1. d.orig.body 有正文但 it.blocks 缺失（译文走 blocks）：必须显示切换且渲染真实原文正文
  const bodyNoBlocks = {
    id: 'tg-bilingual:no-blocks', kind: 'news', channel: 'tools', source_id: 'tg-bilingual-demo', source_name: '双语源',
    title: 'Body Only Original',
    summary: '',
    body: 'Original English full body without blocks array.',
    url: 'https://example.test/no-blocks', published_at: '2026-12-16T09:00:00Z', lang: 'en', translated: true,
    translation: {
      title: '无原文块但有正文',
      summary: '中文摘要',
      body: '中文翻译正文。',
      blocks: [{type: 'p', text: '中文翻译正文段落。'}],
    },
  };
  const d1 = L.display(bodyNoBlocks);
  assert.equal(L.hasStandaloneOriginalBody(bodyNoBlocks, d1), true);
  const html1 = L.articleOriginalHTML(bodyNoBlocks, d1);
  assert.ok(html1.includes('Original English full body without blocks array.'));
  assert.doesNotMatch(html1, /<div class="art-blocks"><\/div>/);

  // 2. it.blocks 为空数组 []，但 d.orig.body 非空：绝不出空 .art-blocks，回退渲染真实 body
  const emptyBlocksWithBody = {
    ...bodyNoBlocks,
    id: 'tg-bilingual:empty-blocks-body',
    blocks: [],
  };
  const d2 = L.display(emptyBlocksWithBody);
  assert.equal(L.hasStandaloneOriginalBody(emptyBlocksWithBody, d2), true);
  const html2 = L.articleOriginalHTML(emptyBlocksWithBody, d2);
  assert.ok(html2.includes('Original English full body without blocks array.'));
  assert.doesNotMatch(html2, /<div class="art-blocks"><\/div>/);

  // 3. d.orig 仅有 title（blocks 为空数组、body/summary 为空白）：严格隐藏 #artLangToggle 且行内无空看原文按钮
  const titleOnlyNews = {
    id: 'tg-bilingual:title-only', kind: 'news', channel: 'tools', source_id: 'tg-bilingual-demo', source_name: '双语源',
    title: 'Headline Only Without Body',
    summary: '   ',
    body: '   ',
    blocks: [],
    url: 'https://example.test/title-only', published_at: '2026-12-16T09:00:00Z', lang: 'en', translated: true,
    translation: {
      title: '仅译标题无原文正文',
      summary: '中文摘要',
      body: '中文补充正文。',
      blocks: [{type: 'p', text: '中文补充正文。'}],
    },
  };
  const d3 = L.display(titleOnlyNews);
  assert.equal(L.hasStandaloneOriginalBody(titleOnlyNews, d3), false);
  assert.equal(L.articleOriginalHTML(titleOnlyNews, d3, {includeTitle: true}), '');
  const titleOnlyPost = {
    kind: 'post', id: 'x-demo:title-only', blogger: {platform: 'x', display_name: 'Demo', handle: 'demo'},
    title: 'Headline Only Post', summary: '', body: '', blocks: [],
    translated: true, translation: {title: '仅译标题帖', body: '中文内容'},
  };
  assert.equal(L.hasStandaloneOriginalBody(titleOnlyPost), false);
  assert.doesNotMatch(L.postDetailHTML(titleOnlyPost), /data-orig|看原文/);

  // 4. d.orig.blocks 非空：优先渲染原文块
  const withOrigBlocks = {
    ...bodyNoBlocks,
    id: 'tg-bilingual:orig-blocks',
    blocks: [{type: 'p', text: 'Structured original block paragraph.'}],
  };
  const d4 = L.display(withOrigBlocks);
  assert.equal(L.hasStandaloneOriginalBody(withOrigBlocks, d4), true);
  const html4 = L.articleOriginalHTML(withOrigBlocks, d4);
  assert.match(html4, /<div class="art-blocks">.*Structured original block paragraph\./);

  // 5. d.orig.blocks 缺失、body 为空但 summary 非空：回退渲染 summary
  const summaryOnly = {
    ...bodyNoBlocks,
    id: 'tg-bilingual:summary-only',
    body: '',
    summary: 'Original English summary fallback.',
  };
  const d5 = L.display(summaryOnly);
  assert.equal(L.hasStandaloneOriginalBody(summaryOnly, d5), true);
  assert.ok(L.articleOriginalHTML(summaryOnly, d5).includes('Original English summary fallback.'));

  // 6. 正常纯中文稿：严格隐藏且无原文区
  const pureZh = {
    id: 'cna:pure-zh', kind: 'news', channel: 'current', source_id: 'cna-world', source_name: '中央社国际',
    title: '纯中文原创新闻', body: '纯中文正文内容。', blocks: [{type: 'p', text: '纯中文正文内容。'}],
    url: 'https://example.test/zh', published_at: '2026-12-16T09:00:00Z', lang: 'zh', translated: false,
  };
  assert.equal(L.hasStandaloneOriginalBody(pureZh), false);
  assert.equal(L.articleOriginalHTML(pureZh, L.display(pureZh), {includeTitle: true}), '');
});

test('红队 4：复制全文 formatArticlePlainText 生成完整结构化 Markdown 且清洗危险链接', () => {
  const item = {
    id: 'blog:md-1', kind: 'news', channel: 'tech-ai', source_id: 'google-blog', source_name: 'Google 工程',
    title: 'Original Title',
    url: 'https://example.test/article-1',
    published_at: '2026-12-16T08:40:00+08:00',
    lang: 'en', translated: true,
    translation: {
      title: '合成中文大标题',
      summary: '摘要',
      summary_source: 'Orig sum',
      blocks: [
        {type: 'p', text: '第一段正文。'},
        {type: 'h', level: 2, text: '核心小节'},
        {type: 'quote', text: '引用句内容'},
        {type: 'ul', items: ['条目一', '条目二']},
      ],
    },
    summary: 'Orig sum',
    blocks: [{type: 'p', text: 'Original body.'}],
  };
  const md = L.formatArticlePlainText(item);
  assert.match(md, /^# 合成中文大标题/m);
  assert.match(md, /^> Original Title/m);
  assert.match(md, /来源：Google 工程/);
  assert.match(md, /原文：https:\/\/example\.test\/article-1/);
  assert.match(md, /## 核心小节/);
  assert.match(md, /- 条目一/);

  const badUrl = {...item, url: 'javascript:alert(1)'};
  assert.doesNotMatch(L.formatArticlePlainText(badUrl), /javascript:/i);
});

test('红队 5：右栏今日导读 selectGuideItems 有简报用简报（≤5 条）、无简报降级真实列表、空列表返回 empty 不编造 + 北京时段问候', () => {
  assert.equal(L.readerGreeting('2026-12-16T08:00:00+08:00').period, 'morning');
  assert.equal(L.readerGreeting('2026-12-16T14:30:00+08:00').period, 'afternoon');
  assert.equal(L.readerGreeting('2026-12-16T21:15:00+08:00').period, 'evening');

  const briefDoc = {
    schema: 'rebang.brief/1',
    date: '2026-12-16',
    overview: '今日简报总览。',
    groups: [
      {
        id: 'ai', name: 'AI 动态',
        items: [
          {item_id: 'b:1', title_zh: '简报精选一', author: '博主甲', published_at: '2026-12-16T08:00:00+08:00', url: 'https://example.test/b1'},
          {item_id: 'b:2', title_zh: '简报精选二', author: '博主乙', published_at: '2026-12-16T07:30:00+08:00', url: 'https://example.test/b2'},
          {item_id: 'b:3', title_zh: '简报精选三', author: '博主丙', published_at: '2026-12-16T07:00:00+08:00', url: 'https://example.test/b3'},
        ],
      },
    ],
    channels: [
      {item_id: 'b:3', title_zh: '重复条目应去重', source_name: '重复源'},
      {item_id: 'c:4', title_zh: '频道精选四', source_name: '时事源', published_at: '2026-12-16T06:30:00+08:00', url: 'https://example.test/c4'},
      {item_id: 'c:5', title_zh: '频道精选五', source_name: '财经源', published_at: '2026-12-16T06:00:00+08:00', url: 'https://example.test/c5'},
      {item_id: 'c:6', title_zh: '超出上限第六条', source_name: '数码源', published_at: '2026-12-16T05:30:00+08:00', url: 'https://example.test/c6'},
    ],
  };
  const withBrief = L.selectGuideItems({briefDoc, briefIndex: {today: '2026-12-16'}, fallbackItems: []});
  assert.equal(withBrief.source, 'brief');
  assert.equal(withBrief.items.length, 5);
  assert.deepEqual(withBrief.items.map(x => x.id), ['b:1', 'b:2', 'b:3', 'c:4', 'c:5']);

  // 当日无简报（过旧日期或缺失）-> 降级展示真实列表前 ≤5 条
  const fallbackItems = Array.from({length: 7}, (_, i) => ({
    id: `news:${i + 1}`, kind: 'news', channel: 'current', source_id: 'cna-world', source_name: '中央社国际',
    title: `真实列表条目 #${i + 1}`, summary: '真实摘要', published_at: '2026-12-16T08:00:00+08:00', lang: 'zh',
  }));
  const degraded = L.selectGuideItems({briefDoc, briefIndex: {today: '2026-12-17'}, fallbackItems});
  assert.equal(degraded.source, 'list');
  assert.equal(degraded.items.length, 5);
  assert.equal(degraded.items[0].id, 'news:1');

  // 完全无数据 -> 返回 empty，绝不编造假标题
  const empty = L.selectGuideItems({briefDoc: null, briefIndex: null, fallbackItems: []});
  assert.deepEqual(empty, {source: 'empty', date: '', items: []});
});

test('红队 6：静态结构与红线契约（四套系统字体名/无假中文｜原文/无外部 CDN/Esc 分层/桌面 .toast>=76px 防遮挡）', () => {
  const externalCdn = /(?:fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|zeoseven\.com|lucide\.dev)/i;
  for (const text of [html, css, appJs]) {
    assert.doesNotMatch(text, externalCdn);
  }
  // 无假「中文｜原文」字样
  assert.doesNotMatch(html, /中文｜原文|中文\|原文/);
  assert.doesNotMatch(appJs, /中文｜原文|中文\|原文/);
  // Aa 面板四套本机字体名
  assert.match(html, /data-aa-font="sys"[^>]*>系统默认<\/button>/);
  assert.match(html, /data-aa-font="sans"[^>]*>黑体<\/button>/);
  assert.match(html, /data-aa-font="serif"[^>]*>宋体<\/button>/);
  assert.match(html, /data-aa-font="kai"[^>]*>楷体<\/button>/);
  assert.match(html, /id="aaReset"[^>]*>恢复默认<\/button>/);
  // 手机隐藏栏宽行，桌面 >=1024px 显示
  assert.match(css, /\.aa-widths-row\{display:none\}/);
  assert.match(css, /@media \(min-width:1024px\)\{[\s\S]*?\.aa-widths-row\{display:block\}/);
  // 桌面 .toast bottom >= 76px，避免与 .d-bar 重叠
  const toastDesktop = css.match(/@media \(min-width:768px\)\{[\s\S]*?\.toast\{bottom:(\d+)px\}/);
  assert.ok(toastDesktop && Number(toastDesktop[1]) >= 76, `桌面 .toast bottom 应 >= 76px，实际 ${toastDesktop?.[1]}`);
  // Esc 分层优先级按序出现在 keydown 处理器中
  const escStart = appJs.indexOf("if (e.key === 'Escape') {");
  const escEnd = appJs.indexOf("if (zoom.open) {\n        if (e.key === 'Tab')", escStart);
  assert.ok(escStart > 0 && escEnd > escStart);
  const escBlock = appJs.slice(escStart, escEnd);
  const order = ['if (aaOpen)', 'if (moreMenuOpen)', 'if (zoom.open)', "if ($('#search-panel').classList.contains('on'))", 'if (tocState.open)', 'if (isImmersive())', "if ($('#app').classList.contains('is-nav-drawer-open'))"];
  let prevIdx = -1;
  for (const needle of order) {
    const idx = escBlock.indexOf(needle);
    assert.ok(idx > prevIdx, `Esc 分层顺序异常: ${needle}`);
    prevIdx = idx;
  }
});

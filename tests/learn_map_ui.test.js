'use strict';
// item:1041 PR-3：`#/learn` 公开静态学习地图前端专项离线单测（纯 Node，零联网、零 Playwright）。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const LearnMap = require(path.join(WEB, 'features/learn_map.js'));
const Brief = require(path.join(WEB, 'features/brief.js'));

const BEFORE_EXPIRY_MS = Date.parse('2027-01-03T10:00:00+08:00');
const ONE_SEC_BEFORE_EXPIRY_MS = Date.parse('2027-01-10T23:59:59+08:00');
const EXACT_EXPIRY_MS = Date.parse('2027-01-11T00:00:00+08:00');
const UTC_EXPIRY_MS = Date.parse('2027-01-10T16:00:00Z');

/* ---------- 轻量纯内存 DOM 模拟器（零外部依赖，精确校验纯 textContent、属性与序列化一致性） ---------- */
function createFakeDocument() {
  const listeners = new Map();
  function makeNode(tag, ns = null) {
    const attrs = new Map();
    const children = [];
    const node = {
      tagName: String(tag).toUpperCase(),
      namespaceURI: ns,
      attributes: attrs,
      children,
      parentNode: null,
      hidden: false,
      scrollTop: 0,
      scrollHeight: 2000,
      clientHeight: 700,
      _text: '',
      _classList: new Set(),
      _listeners: new Map(),
      _rectTop: 260,
      _focused: false,
      get firstChild() { return children[0] || null; },
      get id() { return attrs.get('id') || ''; },
      set id(v) { attrs.set('id', String(v || '')); },
      get className() { return Array.from(this._classList).join(' '); },
      set className(v) {
        this._classList = new Set(String(v || '').split(/\s+/).filter(Boolean));
        if (v) attrs.set('class', String(v));
        else attrs.delete('class');
      },
      get classList() {
        const self = this;
        return {
          contains: (c) => self._classList.has(c),
          add: (c) => { self._classList.add(c); attrs.set('class', self.className); },
          remove: (c) => { self._classList.delete(c); attrs.set('class', self.className); },
          toggle: (c, force) => {
            const on = force !== undefined ? Boolean(force) : !self._classList.has(c);
            if (on) self._classList.add(c); else self._classList.delete(c);
            attrs.set('class', self.className);
            return on;
          },
        };
      },
      get textContent() {
        if (children.length) return children.map((c) => c.textContent).join('');
        return this._text;
      },
      set textContent(v) {
        children.length = 0;
        this._text = String(v ?? '');
      },
      set innerHTML(_) {
        throw new Error('FORBIDDEN: innerHTML must never be called in learn_map.js');
      },
      setAttribute(k, v) {
        const key = String(k);
        const val = String(v);
        attrs.set(key, val);
        if (key === 'class') this._classList = new Set(val.split(/\s+/).filter(Boolean));
      },
      getAttribute(k) { return attrs.has(String(k)) ? attrs.get(String(k)) : null; },
      hasAttribute(k) { return attrs.has(String(k)); },
      appendChild(child) {
        child.parentNode = this;
        children.push(child);
        return child;
      },
      removeChild(child) {
        const idx = children.indexOf(child);
        if (idx >= 0) { children.splice(idx, 1); child.parentNode = null; }
      },
      replaceChildren(...next) {
        children.length = 0;
        this._text = '';
        for (const c of next) this.appendChild(c);
      },
      addEventListener(type, fn) {
        if (!this._listeners.has(type)) this._listeners.set(type, []);
        this._listeners.get(type).push(fn);
      },
      removeEventListener(type, fn) {
        const arr = this._listeners.get(type);
        if (!arr) return;
        const idx = arr.indexOf(fn);
        if (idx >= 0) arr.splice(idx, 1);
      },
      dispatch(type, event) {
        for (const fn of (this._listeners.get(type) || []).slice()) fn(event);
      },
      focus() { this._focused = true; },
      scrollIntoView() {},
      scrollTo(opts) { if (opts && typeof opts.top === 'number') this.scrollTop = opts.top; },
      getBoundingClientRect() { return { top: this._rectTop }; },
      matches(sel) {
        if (sel.startsWith('.')) return this._classList.has(sel.slice(1));
        if (sel.startsWith('#')) return attrs.get('id') === sel.slice(1);
        const attrEq = /^\[([^=\]]+)="([^"]*)"\]$/.exec(sel);
        if (attrEq) return attrs.get(attrEq[1]) === attrEq[2];
        const attrHas = /^\[([^=\]]+)\]$/.exec(sel);
        if (attrHas) return attrs.has(attrHas[1]);
        return this.tagName.toLowerCase() === sel.toLowerCase();
      },
      closest(sel) {
        let cur = this;
        while (cur) {
          if (cur.matches && cur.matches(sel)) return cur;
          cur = cur.parentNode;
        }
        return null;
      },
      querySelectorAll(sel) {
        const out = [];
        const walk = (n) => {
          for (const c of n.children || []) {
            if (c.tagName && c.matches(sel)) out.push(c);
            walk(c);
          }
        };
        walk(this);
        return out;
      },
      querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    };
    return node;
  }

  function makeText(text) {
    return {
      nodeType: 3,
      textContent: String(text ?? ''),
      parentNode: null,
      children: [],
    };
  }

  return {
    hidden: false,
    createElement: (tag) => makeNode(tag, null),
    createElementNS: (ns, tag) => makeNode(tag, ns),
    createTextNode: (txt) => makeText(txt),
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const arr = listeners.get(type);
      if (!arr) return;
      const idx = arr.indexOf(fn);
      if (idx >= 0) arr.splice(idx, 1);
    },
    emit(type, ev = {}) {
      for (const fn of (listeners.get(type) || []).slice()) fn(ev);
    },
  };
}

function createFakeWindow() {
  const listeners = new Map();
  return {
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const arr = listeners.get(type);
      if (!arr) return;
      const idx = arr.indexOf(fn);
      if (idx >= 0) arr.splice(idx, 1);
    },
    emit(type, ev = {}) {
      for (const fn of (listeners.get(type) || []).slice()) fn(ev);
    },
  };
}

function serializeTree(node) {
  if (!node) return '';
  if (node.nodeType === 3) return JSON.stringify(node.textContent);
  const attrs = Array.from(node.attributes.entries())
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
    .join(' ');
  const kids = node.children.length
    ? node.children.map(serializeTree).join('')
    : (node._text ? JSON.stringify(node._text) : '');
  return `<${node.tagName}${attrs ? ' ' + attrs : ''}>${kids}</${node.tagName}>`;
}

function makeSignedLearnMapPayload({
  publicationId = 'pub-v1',
  issueDate = '2027-01-03',
  available = true,
  expired = false,
  expiresAt = LearnMap.LEARN_MAP_EXPIRES_AT,
  articlesT1 = null,
} = {}) {
  const issue = available ? {
    subtopics: LearnMap.FIXED_SUBTOPICS.map((spec) => ({
      id: spec.id,
      name: spec.name,
      evolution_summary: spec.id === 'T1' ? 'T1 演进总结文本。' : null,
      articles: spec.id === 'T1' ? (articlesT1 || [{
        aid: 'A01',
        item_id: 'openai-blog:1',
        title: '推理架构深度分析',
        source_name: 'OpenAI 官方博客',
        published_at: '2027-01-02T08:00:00+08:00',
        article_url: 'https://openai.com/index/reasoning-1',
        quote_para_idx: 1,
        evidence_para_idxs: [1],
        quote: '实验显示复杂规划较基线提升 14.2%，但仍受验证器覆盖率约束。',
        insight: '验证器覆盖率是规划能力持续提升的核心边界。',
      }]) : [],
    })),
    top_takeaways: [{
      id: 'TK1',
      title: '验证器覆盖率决定上限',
      why_now: '规划任务提升 14.2% 但受限于验证器。',
      evidence_aids: ['A01'],
    }],
    keyword_index: [{
      id: 'KW1',
      keyword: '验证器覆盖率',
      brief: '约束多步推理可靠性的关键指标。',
      aids: ['A01'],
    }],
  } : null;

  const contentDigest = LearnMap.sha256HexSync(LearnMap.canonicalJsonString(issue));
  const doc = {
    schema: LearnMap.LEARN_MAP_SCHEMA,
    publication_id: publicationId,
    built_at: '2027-01-03T10:05:00+08:00',
    expires_at: expiresAt,
    available,
    expired,
    issue_date: available ? issueDate : null,
    content_digest: contentDigest,
    issue,
  };
  const rawText = JSON.stringify(doc);
  const fileDigest = LearnMap.sha256HexSync(rawText);
  return {
    doc,
    rawText,
    meta: {
      publication_id: publicationId,
      learn_map_issue_date: available ? issueDate : null,
      learn_map_digest: fileDigest,
    },
  };
}

test('静态契约：#view-learn、5 项底栏、6 项导轨、5 处 app.js 路由钩子、0 innerHTML、0 lookbehind 与瑞士样式', () => {
  const indexHtml = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
  const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
  const appCss = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
  const learnJs = fs.readFileSync(path.join(WEB, 'features/learn_map.js'), 'utf8');
  const briefJs = fs.readFileSync(path.join(WEB, 'features/brief.js'), 'utf8');

  // index.html 约束
  assert.match(indexHtml, /<section class="view" id="view-learn" aria-label="学习地图"><\/section>/);
  assert.equal((indexHtml.match(/data-view="/g) || []).length, 5, '手机底栏严守 5 项');
  assert.equal((indexHtml.match(/data-desk-view="/g) || []).length, 5, '静态 index.html 保持 5 项核心导航，learn 动态按需挂载');
  const railMatch = /<nav class="mini-rail"[\s\S]*?<\/nav>/.exec(indexHtml);
  assert.ok(railMatch);
  assert.equal((railMatch[0].match(/class="rail-btn/g) || []).length, 6, '平板 mini-rail 严守 6 项');
  assert.doesNotMatch(indexHtml, /#\/learn/, '不加 #/settings 或静态杂项入口');

  // app.js 5 处必齐挂钩
  assert.match(appJs, /MOUNT_EL\s*=\s*\{[^}]*learn:\s*'#view-learn'/);
  assert.match(appJs, /PLACEHOLDER\s*=\s*\{[^}]*learn:/);
  assert.match(appJs, /function parseLearnHash\(/);
  assert.match(appJs, /const deepLearn = parseLearnHash\(location\.hash\)/);
  assert.match(appJs, /function openLearn\(/);
  assert.match(appJs, /function leaveLearn\(/);
  assert.match(appJs, /else if \(v === 'learn'\) setTopName\('学习地图'\)/);
  assert.match(appJs, /if \(currentView\(\) === 'learn'\) \{ e\.preventDefault\(\); leaveLearn\(\); return; \}/);
  assert.match(appJs, /const learnRoute = parseLearnHash\(location\.hash\)/);
  assert.match(appJs, /learnMapDoc = null; learnMapReq = null;/);
  assert.match(appJs, /mounted\.learn\?\.onPublicationChange\?\.\(meta\)/);

  // learn_map.js 安全与隔离约束
  assert.doesNotMatch(learnJs, /\.innerHTML\b|\.outerHTML\b|insertAdjacentHTML/, '严禁 innerHTML');
  assert.doesNotMatch(learnJs, /\(\?<[=!]/, '严禁正则后行断言（Safari < 16.4）');
  assert.doesNotMatch(learnJs, /localStorage|sessionStorage|cookie|readIds|vaultClient|favorites/i, '零读登录/收藏/已读态');
  assert.doesNotMatch(learnJs, /['"]data-id['"]|['"]data-item-id['"]/, '严禁 data-id / data-item-id');
  assert.match(learnJs, /data-learn-id/);

  // brief.js 轻入口
  assert.match(briefJs, /data-brief-open-learn/);
  assert.match(briefJs, /本周 AI 与开发学习地图 →/);

  // app.css 瑞士锐报 v3.0 约束
  assert.match(appCss, /\.learn-top\{[^}]*backdrop-filter:none[^}]*border-bottom:2px solid var\(--rule\)/);
  assert.match(appCss, /\.learn-topic-sec\{[^}]*border-top:3px solid var\(--rule\)/);
  assert.match(appCss, /\.learn-card\{[^}]*border:1px solid var\(--line\);border-radius:0/);
  assert.match(appCss, /\.learn-btn\{[^}]*min-height:44px;min-width:44px[^}]*border-radius:0/);
  assert.match(appCss, /\.brief-learn-btn\{[^}]*min-height:44px[^}]*border-radius:0/);
});

test('首页与简报页展示入口时 data/learn-map.json 请求严格 === 0；空壳 meta 亦 0 请求', async () => {
  const docObj = createFakeDocument();
  const winObj = createFakeWindow();
  const viewEl = docObj.createElement('section');
  const { meta } = makeSignedLearnMapPayload();
  let learnFetchCount = 0;

  const learnHandle = LearnMap.mount(viewEl, {
    document: docObj,
    window: winObj,
    nowMs: () => BEFORE_EXPIRY_MS,
    getMeta: () => meta,
    fetch: async (url) => {
      if (String(url).includes('learn-map.json')) learnFetchCount++;
      throw new Error('should not fetch');
    },
  });

  // 1) 首页冷启动 + 桌面入口判断：0 请求
  assert.equal(LearnMap.shouldShowDeskLearnEntry(meta, { nowMs: BEFORE_EXPIRY_MS, activeView: 'channels' }), true);
  assert.equal(LearnMap.shouldShowBriefLearnEntry(meta, BEFORE_EXPIRY_MS), true);
  assert.equal(learnFetchCount, 0);

  // 2) 简报页展示轻入口：0 learn-map.json 请求
  const briefHtml = Brief.briefHTML(
    {
      schema: 'rebang.brief-index/1',
      today: '2027-01-03',
      latest_date: '2027-01-03',
      dates: [{ date: '2027-01-03', has_data: true }],
    },
    {
      schema: 'rebang.brief/1',
      date: '2027-01-03',
      overview: '今日总览。',
      groups: [],
      channels: [],
    },
    '2027-01-03',
    { showLearnEntry: LearnMap.shouldShowBriefLearnEntry(meta, BEFORE_EXPIRY_MS) },
  );
  assert.match(briefHtml, /data-brief-open-learn/);
  assert.match(briefHtml, /本周 AI 与开发学习地图 →/);
  assert.equal(learnFetchCount, 0);

  // 3) meta.learn_map_issue_date 为 null 时进入 #/learn 也严格 0 请求，诚实渲染空态
  const emptyMeta = { publication_id: 'pub-empty', learn_map_issue_date: null, learn_map_digest: 'a'.repeat(64) };
  const viewEmpty = docObj.createElement('section');
  const emptyHandle = LearnMap.mount(viewEmpty, {
    document: docObj,
    window: winObj,
    nowMs: () => BEFORE_EXPIRY_MS,
    getMeta: () => emptyMeta,
    fetch: async () => { learnFetchCount++; throw new Error('must not fetch when issue_date is null'); },
  });
  await emptyHandle.open();
  assert.equal(learnFetchCount, 0);
  assert.ok(viewEmpty.querySelector('[data-learn-empty]'));

  learnHandle.dispose();
  emptyHandle.dispose();
});

test('路由哈希解析、直开/点击打开详情并返回恢复滚动与焦点（含 #/brief -> #/learn -> 详情 -> 返回）', async () => {
  assert.deepEqual(LearnMap.parseLearnHash('#/learn'), { learn: true });
  assert.equal(LearnMap.parseLearnHash('#/learn/extra'), null);
  assert.equal(LearnMap.parseLearnHash('#/brief'), null);
  assert.equal(LearnMap.parseLearnHash(''), null);

  const docObj = createFakeDocument();
  const winObj = createFakeWindow();
  const viewEl = docObj.createElement('section');
  viewEl.classList.add('on');
  const { rawText, meta } = makeSignedLearnMapPayload();
  let capturedOpenCall = null;
  let leftLearn = false;

  const handle = LearnMap.mount(viewEl, {
    document: docObj,
    window: winObj,
    nowMs: () => BEFORE_EXPIRY_MS,
    getMeta: () => meta,
    leaveLearn: () => { leftLearn = true; },
    openItem: async (itemId, opts) => {
      capturedOpenCall = { itemId, opts };
      return { ok: true, state: 'in_site' };
    },
    fetch: async () => ({ ok: true, status: 200, text: async () => rawText }),
  });

  await handle.open();
  const sub = viewEl.querySelector('.learn-sub');
  const card = viewEl.querySelector('[data-learn-id="A01"]');
  const openBtn = viewEl.querySelector('[data-learn-open="A01"]');
  assert.ok(sub && card && openBtn);

  sub.scrollTop = 320;
  sub._rectTop = 40;
  card._rectTop = 180;

  // 点击「站内阅读」触发 ctx.openItem 并捕获 learnCard 快照
  viewEl.dispatch('click', { target: openBtn });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(capturedOpenCall.itemId, 'openai-blog:1');
  assert.deepEqual(capturedOpenCall.opts.learnCard, { aid: 'A01', top: 320, y: 140 });

  // 模拟详情关闭返回 #/learn -> 精确恢复滚动位并聚焦卡片主按钮
  sub.scrollTop = 0;
  card._rectTop = 460;
  handle.restore(capturedOpenCall.opts.learnCard);
  assert.equal(sub.scrollTop, 280);
  assert.equal(openBtn._focused, true);

  // 点击返回按钮离开 #/learn
  const backBtn = viewEl.querySelector('[data-learn-back]');
  viewEl.dispatch('click', { target: backBtn });
  assert.equal(leftLearn, true);

  handle.dispose();
});

test('5 时点客户端到期硬验（冷启动 / visibilitychange / pageshow / fetch 返回 / 跨午夜定时器）：立即隐藏入口清缓存与 DOM 且 0 请求', async () => {
  assert.equal(LearnMap.isLearnMapExpired(ONE_SEC_BEFORE_EXPIRY_MS), false);
  assert.equal(LearnMap.isLearnMapExpired(EXACT_EXPIRY_MS), true);
  assert.equal(LearnMap.isLearnMapExpired(UTC_EXPIRY_MS), true);
  assert.equal(LearnMap.shouldShowDeskLearnEntry({ learn_map_issue_date: '2027-01-09' }, { nowMs: EXACT_EXPIRY_MS, activeView: 'learn' }), false);
  assert.equal(LearnMap.shouldShowBriefLearnEntry({ learn_map_issue_date: '2027-01-09' }, EXACT_EXPIRY_MS), false);

  const { rawText, meta } = makeSignedLearnMapPayload();

  // 时点 1：冷启动已超期 -> 0 请求、DOM 空、触发 onLearnExpired
  {
    const docObj = createFakeDocument();
    const winObj = createFakeWindow();
    const el = docObj.createElement('section');
    let fetches = 0;
    let expiredEvents = 0;
    const h = LearnMap.mount(el, {
      document: docObj,
      window: winObj,
      nowMs: () => EXACT_EXPIRY_MS,
      getMeta: () => meta,
      onLearnExpired: () => { expiredEvents++; },
      fetch: async () => { fetches++; return { ok: true, text: async () => rawText }; },
    });
    await h.open();
    assert.equal(fetches, 0);
    assert.ok(expiredEvents >= 1);
    assert.equal(el.children.length, 0);
    assert.equal(h.getCachedDoc(), null);
    h.dispose();
  }

  // 时点 2 & 3：visibilitychange（切前台）与 pageshow（bfcache 恢复）过点 -> 立即清缓存与 DOM 且隐藏入口
  for (const trigger of ['visibilitychange', 'pageshow']) {
    const docObj = createFakeDocument();
    const winObj = createFakeWindow();
    const el = docObj.createElement('section');
    el.classList.add('on');
    let clock = ONE_SEC_BEFORE_EXPIRY_MS;
    let expiredEvents = 0;
    const h = LearnMap.mount(el, {
      document: docObj,
      window: winObj,
      nowMs: () => clock,
      getMeta: () => meta,
      onLearnExpired: () => { expiredEvents++; },
      fetch: async () => ({ ok: true, text: async () => rawText }),
    });
    await h.open();
    assert.ok(h.getCachedDoc());
    assert.ok(el.children.length > 0);

    clock = EXACT_EXPIRY_MS;
    if (trigger === 'visibilitychange') {
      docObj.hidden = false;
      docObj.emit('visibilitychange');
    } else {
      winObj.emit('pageshow', { persisted: true });
    }
    assert.equal(h.getCachedDoc(), null, `${trigger} 必须清空缓存`);
    assert.equal(el.children.length, 0, `${trigger} 必须清空 #view-learn DOM`);
    assert.ok(expiredEvents >= 1, `${trigger} 必须触发 onLearnExpired 隐藏 2 入口`);
    h.dispose();
  }

  // 时点 4：fetch 返回瞬间已跨过截止时间 -> 丢弃响应、清缓存与 DOM、触发到期隐藏
  {
    const docObj = createFakeDocument();
    const winObj = createFakeWindow();
    const el = docObj.createElement('section');
    el.classList.add('on');
    let clock = ONE_SEC_BEFORE_EXPIRY_MS;
    let expiredEvents = 0;
    const h = LearnMap.mount(el, {
      document: docObj,
      window: winObj,
      nowMs: () => clock,
      getMeta: () => meta,
      onLearnExpired: () => { expiredEvents++; },
      fetch: async () => {
        clock = EXACT_EXPIRY_MS; // 模拟网络往返期间跨过 2027-01-11T00:00:00+08:00
        return { ok: true, text: async () => rawText };
      },
    });
    const res = await h.open();
    assert.equal(res, null);
    assert.equal(h.getCachedDoc(), null);
    assert.equal(el.children.length, 0);
    assert.ok(expiredEvents >= 1);
    h.dispose();
  }

  // 时点 5：跨午夜定时器自动触发到期清空
  {
    const docObj = createFakeDocument();
    const winObj = createFakeWindow();
    const el = docObj.createElement('section');
    el.classList.add('on');
    const startWall = Date.now();
    // 让虚拟时钟距离截止仅剩 25ms，测试真实 setTimeout 到期回调
    let expiredEvents = 0;
    const h = LearnMap.mount(el, {
      document: docObj,
      window: winObj,
      nowMs: () => (EXACT_EXPIRY_MS - 25) + (Date.now() - startWall),
      getMeta: () => meta,
      onLearnExpired: () => { expiredEvents++; },
      fetch: async () => ({ ok: true, text: async () => rawText }),
    });
    await h.open();
    assert.ok(h.getCachedDoc());
    await new Promise((r) => setTimeout(r, 80));
    assert.equal(h.getCachedDoc(), null);
    assert.equal(el.children.length, 0);
    assert.ok(expiredEvents >= 1);
    h.dispose();
  }
});

test('同日错版限 1 次无缓存重取（成功恢复 & 仍错止损）与单调请求序号防慢响应覆盖', async () => {
  const docObj = createFakeDocument();
  const winObj = createFakeWindow();

  const v1 = makeSignedLearnMapPayload({ publicationId: 'pub-1', issueDate: '2027-01-03' });
  const v2 = makeSignedLearnMapPayload({
    publicationId: 'pub-2',
    issueDate: '2027-01-03',
    articlesT1: [{
      aid: 'A01',
      item_id: 'openai-blog:v2',
      title: '同日重算新版标题',
      source_name: 'OpenAI 官方博客',
      published_at: '2027-01-03T08:00:00+08:00',
      article_url: 'https://openai.com/index/v2',
      quote_para_idx: 0,
      evidence_para_idxs: [0],
      quote: '同日重算后的新版原文引文。',
      insight: '同日重算后的新版忠实要点。',
    }],
  });

  // 1) 首次返回旧版 v1（与 meta=v2.meta 不符）-> 自动发起 1 次 cache:'no-store' 重取 -> 拿到 v2 渲染成功
  {
    const el = docObj.createElement('section');
    el.classList.add('on');
    const calls = [];
    const h = LearnMap.mount(el, {
      document: docObj,
      window: winObj,
      nowMs: () => BEFORE_EXPIRY_MS,
      getMeta: () => v2.meta,
      fetch: async (url, opts) => {
        calls.push({ url, opts });
        const body = calls.length === 1 ? v1.rawText : v2.rawText;
        return { ok: true, status: 200, text: async () => body };
      },
    });
    const loaded = await h.open();
    assert.equal(calls.length, 2, '错版应恰好重取 1 次');
    assert.equal(calls[1].opts?.cache, 'no-store');
    assert.equal(loaded.publication_id, 'pub-2');
    assert.match(serializeTree(el), /同日重算新版标题/);
    h.dispose();
  }

  // 2) 重取仍为错版 -> 严格止步于 2 次请求（1 次初取 + 1 次重取），绝不死循环且不渲染脏数据
  {
    const el = docObj.createElement('section');
    el.classList.add('on');
    let count = 0;
    const h = LearnMap.mount(el, {
      document: docObj,
      window: winObj,
      nowMs: () => BEFORE_EXPIRY_MS,
      getMeta: () => v2.meta,
      fetch: async () => {
        count++;
        return { ok: true, status: 200, text: async () => v1.rawText };
      },
    });
    const loaded = await h.open();
    assert.equal(count, 2, '最多 1 次重取，绝不无限重试');
    assert.equal(loaded, null);
    assert.equal(h.getCachedDoc(), null);
    assert.ok(el.querySelector('[data-learn-error]'));
    h.dispose();
  }

  // 3) 单调请求序号防慢响应覆盖：旧请求慢于换版撤展态（learn_map_issue_date=null），慢响应到达后不得覆盖空态
  {
    const el = docObj.createElement('section');
    el.classList.add('on');
    let curMeta = v1.meta;
    let resolveSlow;
    const h = LearnMap.mount(el, {
      document: docObj,
      window: winObj,
      nowMs: () => BEFORE_EXPIRY_MS,
      getMeta: () => curMeta,
      fetch: () => new Promise((resolve) => { resolveSlow = resolve; }),
    });
    const slowPromise = h.open();
    // 期间站点换版为撤展空壳
    curMeta = { publication_id: 'pub-withdrawn', learn_map_issue_date: null, learn_map_digest: 'b'.repeat(64) };
    h.onPublicationChange(curMeta);
    // 慢响应迟到返回旧 v1
    resolveSlow({ ok: true, status: 200, text: async () => v1.rawText });
    await slowPromise;
    assert.equal(h.getCachedDoc(), null, '慢响应绝不得覆盖撤展态');
    assert.ok(el.querySelector('[data-learn-empty]'));
    h.dispose();
  }
});

test('strictPublicHttpsUrl 严格放行公网 https:// 并拦截全部恶意与私网链接', () => {
  const allowed = [
    'https://openai.com/index/reasoning',
    'https://docs.anthropic.com:443/en/docs/welcome?a=1#sec',
    'https://xn--bcher-kva.example/article',
  ];
  for (const u of allowed) {
    assert.equal(LearnMap.strictPublicHttpsUrl(u), u, `应放行合法公网链接: ${u}`);
  }

  const blocked = [
    '',
    'http://openai.com/index/reasoning',
    'javascript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'https://user:pass@openai.com/x',
    'https://user@openai.com/x',
    'https://openai.com:8443/x',
    'https://openai.com:0/x',
    'https://openai.com\\@evil.com/x',
    'https://openai.com/path\nnewline',
    'https://openai.com/path with space',
    'https://localhost/admin',
    'https://sub.localhost/admin',
    'https://printer.local/status',
    'https://service.internal/api',
    'https://127.0.0.1/secret',
    'https://10.0.0.1/secret',
    'https://172.16.0.1/secret',
    'https://192.168.1.1/secret',
    'https://169.254.169.254/latest/meta-data/',
    'https://[::1]/secret',
    'https://0x7f.0.0.1/secret',
    'https://0177.0.0.1/secret',
    'https://2130706433/secret',
    'https://127.1/secret',
    'https://intranet/path',
    ' https://openai.com/leading-space',
  ];
  for (const u of blocked) {
    assert.equal(LearnMap.strictPublicHttpsUrl(u), '', `必须拦截非法链接: ${JSON.stringify(u)}`);
  }
});

test('纯 textContent 防 XSS、专属 data-learn-id 防串改，且匿名与合成登录/收藏/已读态 #view-learn DOM 子树逐字节一致', () => {
  const xssTitle = '<img src=x onerror=alert(1)> <script>alert(2)</script> 推理分析';
  const xssQuote = '"><svg onload=alert(3)> 真实引文片段';
  const xssInsight = '<a href="javascript:alert(4)">要点</a> 不应被解析为 HTML';

  const payload = makeSignedLearnMapPayload({
    articlesT1: [
      {
        aid: 'A01',
        item_id: 'openai-blog:xss-1',
        title: xssTitle,
        source_name: '<b>来源</b>',
        published_at: '2027-01-02T08:00:00+08:00',
        article_url: 'javascript:alert(1)',
        quote_para_idx: 1,
        evidence_para_idxs: [1],
        quote: xssQuote,
        insight: xssInsight,
      },
      {
        aid: 'A02',
        item_id: 'github-blog:ok-2',
        title: '正常公网链接长文',
        source_name: 'GitHub 官方博客',
        published_at: '2027-01-02T09:00:00+08:00',
        article_url: 'https://github.blog/ai/ok-2',
        quote_para_idx: 0,
        evidence_para_idxs: [0],
        quote: '安全外链必须带有 noopener noreferrer。',
        insight: '仅公网 https 链接才会生成外链节点。',
      },
    ],
  });

  // 1) 匿名态构建
  const anonDoc = createFakeDocument();
  const anonTree = LearnMap.buildLearnViewDOM(anonDoc, {
    loading: false,
    errorMsg: '',
    issueDoc: payload.doc,
  });

  // XSS 断言：0 <script> / 0 <img> / 恶意 javascript: URL 不生成 <a>
  assert.equal(anonTree.querySelectorAll('script').length, 0);
  assert.equal(anonTree.querySelectorAll('img').length, 0);
  const links = anonTree.querySelectorAll('a');
  assert.equal(links.length, 1, '恶意 javascript: URL 绝不生成 <a>，仅合法 https:// 生成 1 个');
  assert.equal(links[0].getAttribute('href'), 'https://github.blog/ai/ok-2');
  assert.equal(links[0].getAttribute('target'), '_blank');
  assert.equal(links[0].getAttribute('rel'), 'noopener noreferrer');

  // 恶意文本原样落为纯文本节点
  const h3s = anonTree.querySelectorAll('h3');
  assert.ok(h3s.some((h) => h.textContent === xssTitle));

  // 专属 data-learn-id 防串改：全树 0 个 data-id / data-item-id
  assert.equal(anonTree.querySelectorAll('[data-id]').length, 0);
  assert.equal(anonTree.querySelectorAll('[data-item-id]').length, 0);
  assert.equal(anonTree.querySelectorAll('[data-learn-id]').length, 2);

  // 2) 合成登录/收藏/已读态下挂载同一期数据 -> 序列化 #view-learn DOM 子树逐字节一致
  const anonHost = createFakeDocument().createElement('section');
  const authHost = createFakeDocument().createElement('section');
  const origGlobalState = {
    fav: globalThis.RebangFavorites,
    vault: globalThis.RebangVault,
    ls: globalThis.localStorage,
  };
  try {
    const anonMount = LearnMap.mount(anonHost, {
      document: createFakeDocument(),
      window: createFakeWindow(),
      nowMs: () => BEFORE_EXPIRY_MS,
      getMeta: () => payload.meta,
      fetch: async () => ({ ok: true, status: 200, text: async () => payload.rawText }),
    });

    // 注入合成已登录、已收藏、已读态全局上下文
    globalThis.RebangVault = { authenticated: true, user: 'owner' };
    globalThis.localStorage = {
      getItem: (k) => (k === 'sg_read_ids_v1' ? JSON.stringify(['openai-blog:xss-1', 'github-blog:ok-2']) : '1'),
    };
    const authMount = LearnMap.mount(authHost, {
      document: createFakeDocument(),
      window: createFakeWindow(),
      nowMs: () => BEFORE_EXPIRY_MS,
      getMeta: () => payload.meta,
      fetch: async () => ({ ok: true, status: 200, text: async () => payload.rawText }),
    });

    return Promise.all([anonMount.open(), authMount.open()]).then(() => {
      const anonBytes = serializeTree(anonHost);
      const authBytes = serializeTree(authHost);
      assert.ok(anonBytes.length > 100);
      assert.equal(anonBytes, authBytes, '匿名态与登录/收藏/已读态 #view-learn DOM 子树必须逐字节一致');
      anonMount.dispose();
      authMount.dispose();
    });
  } finally {
    globalThis.RebangFavorites = origGlobalState.fav;
    globalThis.RebangVault = origGlobalState.vault;
    globalThis.localStorage = origGlobalState.ls;
  }
});

/**
 * 从真实 web-v11/app.js 提取原样路由与 popstate 源码，在带真实历史栈语义（pushState / replaceState / back / popstate）
 * 的隔离 VM 中执行，杜绝仅靠静态正则漏测历史栈覆写 Bug（PR #298 R1 B1 & N1 回归防线）。
 */
function createRealAppRoutingHarness({ expired = false, initialHash = '', initialState = { home: true } } = {}) {
  const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');

  function sliceBlock(startMarker, endMarker) {
    const start = appJs.indexOf(startMarker);
    assert.ok(start >= 0, `app.js 缺少起始标记: ${startMarker}`);
    const end = appJs.indexOf(endMarker, start);
    assert.ok(end > start, `app.js 缺少结束标记: ${endMarker}`);
    return appJs.slice(start, end);
  }

  const routingSrc = sliceBlock('  function parseBriefHash(hash) {', '  /* ---------- 正文（整页）与返回原位 ---------- */');
  const popstateSrc = sliceBlock("  window.addEventListener('popstate', e => {", '  /* ---------- 刷新 ---------- */');

  const docObj = createFakeDocument();
  const appEl = docObj.createElement('div');
  appEl.setAttribute('id', 'app');
  appEl.dataset = { tab: 'channels' };
  const views = {};
  for (const name of ['channels', 'blogger', 'hot', 'favorites', 'brief', 'learn']) {
    const sec = docObj.createElement('section');
    sec.setAttribute('id', `view-${name}`);
    sec.classList.add('view');
    if (name === 'channels') sec.classList.add('on');
    views[name] = sec;
    appEl.appendChild(sec);
  }

  const entries = [{ state: initialState, hash: initialHash }];
  let idx = 0;
  const popListeners = [];

  const location = {
    pathname: '/rebang/',
    search: '',
    get hash() { return entries[idx].hash; },
  };
  function parseHashFromUrl(url) {
    const s = String(url || '');
    const hashPos = s.indexOf('#');
    return hashPos >= 0 ? s.slice(hashPos) : '';
  }
  const cloneState = (s) => (s && typeof s === 'object' ? JSON.parse(JSON.stringify(s)) : s);
  const history = {
    get state() { return entries[idx].state; },
    get length() { return entries.length; },
    pushState(state, _title, url) {
      entries.splice(idx + 1);
      entries.push({ state: cloneState(state), hash: parseHashFromUrl(url) });
      idx = entries.length - 1;
    },
    replaceState(state, _title, url) {
      entries[idx] = { state: cloneState(state), hash: parseHashFromUrl(url) };
    },
    back() {
      if (idx <= 0) return;
      idx -= 1;
      const ev = { state: entries[idx].state };
      for (const fn of popListeners.slice()) fn(ev);
    },
    forward() {
      if (idx >= entries.length - 1) return;
      idx += 1;
      const ev = { state: entries[idx].state };
      for (const fn of popListeners.slice()) fn(ev);
    },
  };

  let briefSelectedDate = null;
  let briefHasDoc = false;
  let briefOpenCalls = 0;
  let briefSyncSubViewCalls = 0;
  let fiveMinQueue = ['tech:unread-1', 'tools:unread-2'];
  let learnOpenCalls = 0;
  let learnSyncEntryCalls = 0;
  let expiredFlag = Boolean(expired);

  const mounted = {
    brief: {
      open(date) {
        briefOpenCalls++;
        briefSelectedDate = date || '2027-01-03';
        briefHasDoc = true;
      },
      getCurrentDoc: () => (briefHasDoc ? { date: briefSelectedDate } : null),
      getSelectedDate: () => briefSelectedDate,
      syncSubViews: () => { briefSyncSubViewCalls++; },
      syncLearnEntry: () => { learnSyncEntryCalls++; },
    },
    learn: {
      open() {
        learnOpenCalls++;
        views.learn.replaceChildren(docObj.createElement('div'));
      },
    },
  };

  const sandbox = {
    console,
    Date,
    Boolean,
    String,
    Object,
    Array,
    Map,
    Set,
    RegExp,
    document: docObj,
    window: {
      RebangLearnMap: {
        isLearnMapExpired: () => expiredFlag,
        shouldShowBriefLearnEntry: () => !expiredFlag,
        shouldShowDeskLearnEntry: () => !expiredFlag,
      },
      addEventListener(type, fn) { if (type === 'popstate') popListeners.push(fn); },
    },
    location,
    history,
    L: {
      parseItemHash: () => null,
      shouldClearDetailOnStreamSwitch: () => false,
    },
    $: (sel) => {
      if (sel === '#app') return appEl;
      if (sel === '#view-learn') return views.learn;
      if (sel === '#view-brief') return views.brief;
      if (sel === '#view-channels') return views.channels;
      if (sel === '#healthView') return { open: false, dataset: {} };
      if (sel === '#search-panel') return { classList: { contains: () => false } };
      return null;
    },
    $$: (sel) => {
      if (sel === '.view') return Object.values(views);
      return [];
    },
    MOUNT_EL: { favorites: '#view-favorites', search: '#search-panel', brief: '#view-brief', learn: '#view-learn' },
    PLACEHOLDER: { favorites: '', brief: '', learn: '' },
    LEARN_MAP_EXPIRES_AT: LearnMap.LEARN_MAP_EXPIRES_AT,
    LEARN_MAP_EXPIRES_MS: LearnMap.LEARN_MAP_EXPIRES_MS,
    meta: { publication_id: 'pub-1', learn_map_issue_date: '2027-01-03' },
    mounted,
    registry: {},
    ctx: {},
    openSeq: 0,
    navSeq: 0,
    learnMapDoc: null,
    learnMapReq: null,
    learnReturnView: 'channels',
    pendingBriefBack: null,
    pendingLearnBack: null,
    pendingStackPop: null,
    articleOpen: false,
    articleId: null,
    artItem: null,
    articleStack: [],
    returnState: null,
    navList: null,
    curCh: 0,
    plat: 'all',
    person: null,
    blRhythm: 'quick',
    blRequest: null,
    blRecoveryUsed: false,
    blQuickAnchor: null,
    blVideoWatch: null,
    vaultArticleDetail: null,
    items: new Map(),
    viewScroll: { get: () => null },
    channels: () => [{ slug: 'current' }],
    activeGroupOf: () => '',
    safeIsFav: () => false,
    isWideWorkbench: () => false,
    setNavDrawer: () => {},
    closeSheet: () => {},
    closeMenu: () => {},
    closePanel: () => {},
    openPanel: () => {},
    panelOfHash: () => null,
    updateTopName: () => {},
    saveCurrentViewScroll: () => {},
    spyChannels: () => {},
    syncCardFavs: () => {},
    applyReadFilter: () => {},
    syncBloggerTopBar: () => {},
    ensureBloggers: () => {},
    renderHot: () => {},
    syncWorkbenchUnread: () => {},
    syncBriefSubViews: () => { briefSyncSubViewCalls++; },
    closeArticle: () => {},
    openItem: () => {},
    openMoreLink: () => {},
    restoreScroll: () => {},
    requestAnimationFrame: () => {},
    scrollTopOf: () => null,
    syncBloggerScrollPos: () => {},
  };

  vm.runInNewContext(`${routingSrc}\n${popstateSrc}\nthis.__exports = { parseBriefHash, parseLearnHash, openBrief, leaveBrief, openLearn, leaveLearn, onLearnExpired, showView, currentView };`, sandbox);
  return {
    api: sandbox.__exports,
    history,
    location,
    entries,
    views,
    setExpired: (v) => { expiredFlag = Boolean(v); },
    getStats: () => ({
      briefSelectedDate,
      briefOpenCalls,
      briefSyncSubViewCalls,
      fiveMinQueue: fiveMinQueue.slice(),
      learnOpenCalls,
      learnSyncEntryCalls,
    }),
  };
}

test('PR #298 R1 B1 & N1 行为回归：#/brief/2027-01-02 <-> #/learn 双向完整回退、#/brief -> channels 清 hash、冷启动到期清 #/learn hash', () => {
  // 1) #/brief/2027-01-02 -> #/learn -> leaveLearn / popstate -> 精确回到 #/brief/2027-01-02（保留日期与 5 分钟队列）
  {
    const h = createRealAppRoutingHarness();
    h.api.openBrief('2027-01-02');
    assert.equal(h.api.currentView(), 'brief');
    assert.equal(h.location.hash, '#/brief/2027-01-02');
    assert.deepEqual(h.history.state, { brief: true, date: '2027-01-02' });

    const beforeLearnBriefOpens = h.getStats().briefOpenCalls;
    h.api.openLearn({ fromBrief: true });
    assert.equal(h.api.currentView(), 'learn');
    assert.equal(h.location.hash, '#/learn');
    // 关键 B1 断言：进入 #/learn 时绝不能把上一条历史记录 #/brief/2027-01-02 覆写为 {home: true}！
    assert.equal(h.entries.length, 3);
    assert.equal(h.entries[1].hash, '#/brief/2027-01-02');
    assert.deepEqual(h.entries[1].state, { brief: true, date: '2027-01-02' });

    // 经 leaveLearn()（等价 #learnBack / Escape）返回 -> 命中 history.back() -> popstate 精准回到 #/brief/2027-01-02
    h.api.leaveLearn();
    assert.equal(h.api.currentView(), 'brief');
    assert.equal(h.location.hash, '#/brief/2027-01-02');
    assert.deepEqual(h.history.state, { brief: true, date: '2027-01-02' });
    assert.equal(h.getStats().briefSelectedDate, '2027-01-02');
    assert.equal(h.getStats().briefOpenCalls, beforeLearnBriefOpens, '返回已加载同日期简报走快路径不重开丢态');
    assert.ok(h.getStats().briefSyncSubViewCalls >= 1);
    assert.deepEqual(h.getStats().fiveMinQueue, ['tech:unread-1', 'tools:unread-2']);
  }

  // 2) 对称场景：#/learn -> #/brief -> 浏览器后退（popstate）-> 精准回到 #/learn
  {
    const h = createRealAppRoutingHarness();
    h.api.openLearn();
    assert.equal(h.api.currentView(), 'learn');
    assert.equal(h.location.hash, '#/learn');

    h.api.openBrief();
    assert.equal(h.api.currentView(), 'brief');
    assert.equal(h.location.hash, '#/brief');
    assert.equal(h.entries.length, 3);
    assert.equal(h.entries[1].hash, '#/learn');
    assert.equal(h.entries[1].state.learn, true);

    h.history.back();
    assert.equal(h.api.currentView(), 'learn');
    assert.equal(h.location.hash, '#/learn');
  }

  // 3) 非 hash 常规视图切换不回归：#/brief/2027-01-02 -> channels 与 #/learn -> channels 均清理 hash
  {
    const h = createRealAppRoutingHarness();
    h.api.openBrief('2027-01-02');
    assert.equal(h.location.hash, '#/brief/2027-01-02');
    h.api.showView('channels');
    assert.equal(h.api.currentView(), 'channels');
    assert.equal(h.location.hash, '');
    assert.deepEqual(h.history.state, { home: true });

    h.api.openLearn();
    assert.equal(h.location.hash, '#/learn');
    h.api.showView('channels');
    assert.equal(h.api.currentView(), 'channels');
    assert.equal(h.location.hash, '');
    assert.deepEqual(h.history.state, { home: true });
  }

  // 4) N1 加固：客户端已到期时冷启动直开 #/learn（此时 currentView() 仍为 channels）也必须清干净地址栏 #/learn hash
  {
    const h = createRealAppRoutingHarness({
      expired: true,
      initialHash: '#/learn',
      initialState: { learn: true, pushed: false },
    });
    assert.equal(h.api.currentView(), 'channels');
    assert.equal(h.location.hash, '#/learn');

    h.api.openLearn({ fromPop: true });
    assert.equal(h.api.currentView(), 'channels');
    assert.equal(h.location.hash, '', '冷启动到期拦截后地址栏不得残留 #/learn hash');
    assert.deepEqual(h.history.state, { home: true });
    assert.equal(h.views.learn.children.length, 0);
    assert.equal(h.getStats().learnOpenCalls, 0);
  }
});

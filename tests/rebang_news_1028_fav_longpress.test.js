'use strict';
// item:1028 回归单测：拾光资讯收藏页长按期间列表刷新导致弹窗「取消」约 60 秒无响应。
// 从真实 web-v11/app.js 提取原样长按/菜单代码，在严格遵循 W3C DOM 断链事件冒泡语义
// （节点从 DOM 移除后，派发到该节点的 touchend/touchcancel/touchmove 不再冒泡到 .app / document / window）
// 的虚拟时钟与 DOM 沙箱中执行，验证修复前后对比与红队边界。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..');
const APP_JS_PATH = path.join(ROOT, 'web-v11/app.js');

function createDomSandbox() {
  let now = 1000;
  let nextTimerId = 1;
  const timers = new Map();

  function fakeSetTimeout(fn, delay = 0) {
    const id = nextTimerId++;
    timers.set(id, { id, fn, at: now + Math.max(0, Number(delay) || 0) });
    return id;
  }
  function fakeClearTimeout(id) {
    timers.delete(id);
  }
  function advanceTime(ms) {
    const targetTime = now + ms;
    while (true) {
      let earliest = null;
      for (const t of timers.values()) {
        if (t.at <= targetTime && (!earliest || t.at < earliest.at || (t.at === earliest.at && t.id < earliest.id))) {
          earliest = t;
        }
      }
      if (!earliest) break;
      timers.delete(earliest.id);
      now = earliest.at;
      earliest.fn();
    }
    now = targetTime;
  }

  class FakeClassList {
    constructor(el) {
      this._el = el;
      this._set = new Set();
    }
    add(...cls) { cls.forEach(c => c && this._set.add(c)); }
    remove(...cls) { cls.forEach(c => this._set.delete(c)); }
    contains(c) { return this._set.has(c); }
    toggle(c, force) {
      const on = force === undefined ? !this._set.has(c) : Boolean(force);
      if (on) this._set.add(c); else this._set.delete(c);
      return on;
    }
    setFromString(str) {
      this._set = new Set(String(str || '').trim().split(/\s+/).filter(Boolean));
    }
  }

  class FakeNode {
    constructor(tag = 'div', attrs = {}) {
      this.tagName = String(tag).toUpperCase();
      this.parentNode = null;
      this.children = [];
      this.attributes = new Map();
      this.dataset = {};
      this.style = { setProperty() {}, getPropertyValue() { return ''; } };
      this.classList = new FakeClassList(this);
      this._listeners = [];
      this._innerHTML = '';
      this.textContent = '';
      this.hidden = false;
      this.scrollTop = 0;
      this.scrollWidth = 390;
      this.clientWidth = 390;
      this.offsetWidth = 240;
      this.offsetHeight = 200;
      for (const [k, v] of Object.entries(attrs)) {
        this.setAttribute(k, v);
      }
    }
    get isConnected() {
      let cur = this;
      while (cur) {
        if (cur === doc.documentElement) return true;
        cur = cur.parentNode;
      }
      return false;
    }
    get id() { return this.attributes.get('id') || ''; }
    set id(v) { this.setAttribute('id', v); }
    setAttribute(name, val) {
      const s = String(val);
      this.attributes.set(name, s);
      if (name === 'class') this.classList.setFromString(s);
      if (name.startsWith('data-')) {
        const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[camel] = s;
      }
    }
    getAttribute(name) {
      return this.attributes.has(name) ? this.attributes.get(name) : null;
    }
    hasAttribute(name) { return this.attributes.has(name); }
    removeAttribute(name) { this.attributes.delete(name); }
    appendChild(child) {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.children.push(child);
      return child;
    }
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) {
        this.children.splice(idx, 1);
        child.parentNode = null;
      }
      return child;
    }
    clearChildren() {
      for (const ch of this.children.slice()) {
        this.removeChild(ch);
      }
    }
    get innerHTML() { return this._innerHTML; }
    set innerHTML(html) {
      this._innerHTML = String(html || '');
      this.clearChildren();
      // 极简解析 #cardMenu .box 中的 data-menu 按钮，供测试点击「取消」「收藏」等按钮
      const btnRe = /<button\b([^>]*)>([\s\S]*?)<\/button>/g;
      let m;
      while ((m = btnRe.exec(this._innerHTML))) {
        const attrStr = m[1];
        const btn = new FakeNode('button');
        const dm = attrStr.match(/data-menu="([^"]+)"/);
        if (dm) btn.setAttribute('data-menu', dm[1]);
        const cls = attrStr.match(/class="([^"]+)"/);
        if (cls) btn.setAttribute('class', cls[1]);
        btn.textContent = m[2].replace(/<[^>]+>/g, '').trim();
        this.appendChild(btn);
      }
    }
    matches(selector) {
      return String(selector).split(',').some(raw => {
        const sel = raw.trim();
        if (!sel) return false;
        // 简单支持 .a.b / #id / [attr] / [attr="val"] / tag
        const parts = sel.split(/\s+/);
        if (parts.length > 1) {
          if (!this._matchSimple(parts[parts.length - 1])) return false;
          let p = this.parentNode;
          for (let i = parts.length - 2; i >= 0; i--) {
            while (p && !p._matchSimple(parts[i])) p = p.parentNode;
            if (!p) return false;
            p = p.parentNode;
          }
          return true;
        }
        return this._matchSimple(sel);
      });
    }
    _matchSimple(token) {
      let rest = token;
      // 支持 :not(...)
      const notMatches = [];
      rest = rest.replace(/:not\(([^)]+)\)/g, (_, inner) => {
        notMatches.push(inner);
        return '';
      });
      for (const neg of notMatches) {
        if (this.matches(neg)) return false;
      }
      // 属性选择器
      const attrs = [];
      rest = rest.replace(/\[([^\]=]+)(?:="([^"]*)")?\]/g, (_, k, v) => {
        attrs.push([k.trim(), v]);
        return '';
      });
      for (const [k, v] of attrs) {
        if (!this.hasAttribute(k)) return false;
        if (v !== undefined && this.getAttribute(k) !== v) return false;
      }
      // #id
      const idMatch = rest.match(/#([A-Za-z0-9_-]+)/);
      if (idMatch) {
        if (this.id !== idMatch[1]) return false;
        rest = rest.replace(idMatch[0], '');
      }
      // .class
      const clsMatches = [...rest.matchAll(/\.([A-Za-z0-9_-]+)/g)];
      for (const cm of clsMatches) {
        if (!this.classList.contains(cm[1])) return false;
      }
      rest = rest.replace(/\.[A-Za-z0-9_-]+/g, '');
      // tag
      if (rest && rest !== '*') {
        if (this.tagName !== rest.toUpperCase()) return false;
      }
      return true;
    }
    closest(selector) {
      let cur = this;
      while (cur) {
        if (typeof cur.matches === 'function' && cur.matches(selector)) return cur;
        cur = cur.parentNode;
      }
      return null;
    }
    querySelector(selector) {
      for (const ch of this.children) {
        if (ch.matches(selector)) return ch;
        const deep = ch.querySelector(selector);
        if (deep) return deep;
      }
      return null;
    }
    querySelectorAll(selector) {
      const out = [];
      for (const ch of this.children) {
        if (ch.matches(selector)) out.push(ch);
        out.push(...ch.querySelectorAll(selector));
      }
      return out;
    }
    addEventListener(type, fn, opts) {
      const capture = typeof opts === 'boolean' ? opts : Boolean(opts && opts.capture);
      this._listeners.push({ type, fn, capture });
    }
    removeEventListener(type, fn, opts) {
      const capture = typeof opts === 'boolean' ? opts : Boolean(opts && opts.capture);
      this._listeners = this._listeners.filter(l => !(l.type === type && l.fn === fn && l.capture === capture));
    }
    getBoundingClientRect() {
      return { left: 0, top: 0, right: 390, bottom: 844, width: 390, height: 844 };
    }
    focus() {}
    dispatchEvent(ev) {
      ev.target = this;
      ev.defaultPrevented = false;
      ev._stopped = false;
      ev._stoppedImmediate = false;
      ev.preventDefault = () => { ev.defaultPrevented = true; };
      ev.stopPropagation = () => { ev._stopped = true; };
      ev.stopImmediatePropagation = () => { ev._stopped = true; ev._stoppedImmediate = true; };
      const bubbles = ev.bubbles !== false;

      // W3C DOM 事件路径：仅当节点连接到文档时才包含 document / window
      const pathNodes = [];
      let cur = this;
      while (cur) {
        pathNodes.push(cur);
        cur = cur.parentNode;
      }
      if (this.isConnected) {
        pathNodes.push(doc, win);
      }

      // Capture phase (top -> down, excluding target)
      for (let i = pathNodes.length - 1; i >= 1; i--) {
        if (ev._stopped) break;
        const node = pathNodes[i];
        ev.currentTarget = node;
        for (const l of node._listeners.slice()) {
          if (ev._stoppedImmediate) break;
          if (l.type === ev.type && l.capture) l.fn.call(node, ev);
        }
      }
      // Target phase
      if (!ev._stopped) {
        ev.currentTarget = this;
        for (const l of this._listeners.slice()) {
          if (ev._stoppedImmediate) break;
          if (l.type === ev.type) l.fn.call(this, ev);
        }
      }
      // Bubble phase (parent -> up)
      if (bubbles) {
        for (let i = 1; i < pathNodes.length; i++) {
          if (ev._stopped) break;
          const node = pathNodes[i];
          ev.currentTarget = node;
          for (const l of node._listeners.slice()) {
            if (ev._stoppedImmediate) break;
            if (l.type === ev.type && !l.capture) l.fn.call(node, ev);
          }
        }
      }
      return !ev.defaultPrevented;
    }
  }

  const doc = {
    documentElement: new FakeNode('html'),
    body: new FakeNode('body'),
    activeElement: null,
    hidden: false,
    _listeners: [],
    addEventListener(type, fn, opts) {
      const capture = typeof opts === 'boolean' ? opts : Boolean(opts && opts.capture);
      this._listeners.push({ type, fn, capture });
    },
    removeEventListener(type, fn, opts) {
      const capture = typeof opts === 'boolean' ? opts : Boolean(opts && opts.capture);
      this._listeners = this._listeners.filter(l => !(l.type === type && l.fn === fn && l.capture === capture));
    },
    dispatchEvent(ev) {
      ev.target = this;
      ev.currentTarget = this;
      ev.preventDefault = () => {};
      ev.stopPropagation = () => {};
      ev.stopImmediatePropagation = () => {};
      for (const l of this._listeners.slice()) {
        if (l.type === ev.type) l.fn.call(this, ev);
      }
    },
    querySelector(sel) { return this.documentElement.querySelector(sel); },
    querySelectorAll(sel) { return this.documentElement.querySelectorAll(sel); },
  };
  doc.documentElement.appendChild(doc.body);

  const win = {
    innerWidth: 390,
    innerHeight: 844,
    _listeners: [],
    addEventListener(type, fn, opts) {
      const capture = typeof opts === 'boolean' ? opts : Boolean(opts && opts.capture);
      this._listeners.push({ type, fn, capture });
    },
    removeEventListener(type, fn, opts) {
      const capture = typeof opts === 'boolean' ? opts : Boolean(opts && opts.capture);
      this._listeners = this._listeners.filter(l => !(l.type === type && l.fn === fn && l.capture === capture));
    },
    dispatchEvent(ev) {
      ev.target = ev.target || this;
      ev.currentTarget = this;
      ev.preventDefault = () => {};
      ev.stopPropagation = () => {};
      ev.stopImmediatePropagation = () => {};
      for (const l of this._listeners.slice()) {
        if (l.type === ev.type) l.fn.call(this, ev);
      }
    },
    getSelection() { return null; },
    open() {},
  };

  // 构建最小真实 DOM 树：.app -> #view-favorites -> [data-favorites-list] -> article.row-item & #cardMenu
  const appEl = new FakeNode('div', { id: 'app', class: 'app' });
  const viewsEl = new FakeNode('div', { class: 'views' });
  const favView = new FakeNode('section', { id: 'view-favorites', class: 'view on' });
  const favSub = new FakeNode('div', { class: 'rebang-favorites sub' });
  const favList = new FakeNode('div', { class: 'list', 'data-favorites-list': '' });
  favSub.appendChild(favList);
  favView.appendChild(favSub);
  viewsEl.appendChild(favView);
  appEl.appendChild(viewsEl);

  const cardMenu = new FakeNode('div', { id: 'cardMenu', class: 'sheet', 'aria-hidden': 'true' });
  const cardMenuBox = new FakeNode('div', { class: 'box menu-box' });
  cardMenu.appendChild(cardMenuBox);
  appEl.appendChild(cardMenu);

  const actSheet = new FakeNode('div', { id: 'actSheet', class: 'sheet', 'aria-hidden': 'true' });
  appEl.appendChild(actSheet);

  const ptr = new FakeNode('div', { id: 'ptr', class: 'ptr' });
  ptr.appendChild(new FakeNode('span', { class: 'ptr-txt' }));
  appEl.appendChild(ptr);

  doc.body.appendChild(appEl);

  function addFavCard({ id = 'tnews365:1001', title = '合成收藏标题', unavailable = false } = {}) {
    const attrs = { class: 'row-item noimg', 'data-item-id': id };
    if (unavailable) attrs['data-favorite-unavailable'] = '';
    const article = new FakeNode('article', attrs);
    const wrap = new FakeNode('div');
    const h3 = new FakeNode('h3');
    h3.textContent = title;
    wrap.appendChild(h3);
    article.appendChild(wrap);
    favList.appendChild(article);
    return { article, h3 };
  }

  function refreshFavList(itemsSpec = [{ id: 'tnews365:1001', title: '合成收藏标题（刷新后）' }]) {
    // 模拟 favorites.js refreshLocal() 的 listEl.innerHTML = ...，旧节点全部从 DOM 树摘除
    favList.clearChildren();
    return itemsSpec.map(spec => addFavCard(spec));
  }

  // 从真实 web-v11/app.js 提取原样长按 + 菜单代码段
  const appJs = fs.readFileSync(APP_JS_PATH, 'utf8');
  const startMarker = '  const EDGE = 24, LOCK = 8, CH_SWIPE = 64, PULL_GO = 56, LONG_MS = 500;';
  const endMarker = '  function scrollTopOf(view) {';
  const startIdx = appJs.indexOf(startMarker);
  const endIdx = appJs.indexOf(endMarker, startIdx);
  assert.ok(startIdx >= 0 && endIdx > startIdx, 'web-v11/app.js 缺少手势与菜单源码块边界');
  const gestureBlock = appJs.slice(startIdx, endIdx);

  const itemsMap = new Map([
    ['tnews365:1001', { id: 'tnews365:1001', kind: 'news', title: '合成收藏标题', summary: '合成摘要', url: 'https://example.com/1001', source_name: '测试源' }],
    ['tnews365:1002', { id: 'tnews365:1002', kind: 'news', title: '合成收藏标题二', summary: '合成摘要二', url: 'https://example.com/1002', source_name: '测试源' }],
  ]);

  const sandbox = {
    window: win,
    document: doc,
    navigator: {},
    location: { origin: 'https://news.kwinweng.com', pathname: '/' },
    CSS: { escape: s => String(s) },
    performance: { now: () => now },
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    $: sel => doc.querySelector(sel),
    $$: (sel, scope) => (scope || doc).querySelectorAll(sel),
    L: {
      esc: s => String(s ?? ''),
      icon: name => `<i data-ico="${name}"></i>`,
      display: it => ({ title: it.title || '', summary: it.summary || '' }),
      safeHttpUrl: u => u || '',
      itemHash: id => `#/item/${id}`,
      BLOGGER_RHYTHMS: ['quick', 'read', 'video'],
    },
    MOTION: { fast: 120, base: 180, slow: 240, tr: () => '' },
    REDUCE: { matches: true },
    items: itemsMap,
    hotDay: '',
    hotIdOf: u => `hot-${u}`,
    safeFavList: () => [...itemsMap.values()],
    safeIsFav: () => true,
    vaultClient: () => null,
    mounted: {},
    articleId: null,
    articleOpen: false,
    articleGen: 0,
    openSeq: 0,
    navSeq: 0,
    swipeClosing: false,
    vaultArticleDetail: null,
    person: null,
    plat: 'all',
    blRhythm: 'quick',
    curCh: 0,
    zoom: { open: false },
    insetProbe: () => ({ top: 0, bottom: 0 }),
    closeToc() {},
    closeZoom() {},
    closeSheet() {},
    syncModalScrollLock() {},
    restoreFocus() {},
    syncArtFav() {},
    syncWorkbenchUnread() {},
    openVaultItem() {},
    toast() {},
    canRefresh: () => false,
    doRefresh() {},
    closeArticle() {},
    step() {},
    jumpChannel() {},
    currentView: () => 'favorites',
    pickRhythm() {},
    bloggerFilters: () => [],
    pickPlat() {},
    console,
  };

  vm.runInNewContext(`
    ${gestureBlock}
    this.__exports = {
      bindTouch,
      openMenu,
      closeMenu,
      onMenu,
      getSuppressClickUntil: () => suppressClickUntil,
      getGesture: () => g,
    };
  `, sandbox);

  const exportsObj = sandbox.__exports;
  exportsObj.bindTouch();
  cardMenu.addEventListener('click', exportsObj.onMenu);

  // 同时挂上与 app.js 一致的 click 屏蔽哨兵，检验整页点击是否仍被锁死
  let appClickHandled = 0;
  appEl.addEventListener('click', ev => {
    if (now < exportsObj.getSuppressClickUntil()) {
      ev.preventDefault();
      ev.stopPropagation();
      return;
    }
    appClickHandled++;
  });

  function touchEv(type, target, x = 120, y = 260, touchCount = 1) {
    const pt = { identifier: 1, target, clientX: x, clientY: y };
    const touches = type === 'touchend' || type === 'touchcancel'
      ? []
      : Array.from({ length: touchCount }, (_, i) => ({ identifier: i + 1, target, clientX: x + i * 20, clientY: y }));
    return { type, touches, changedTouches: [pt], bubbles: true, cancelable: true };
  }

  return {
    win,
    doc,
    appEl,
    favList,
    cardMenu,
    addFavCard,
    refreshFavList,
    advanceTime,
    now: () => now,
    exportsObj,
    touchEv,
    getAppClickHandled: () => appClickHandled,
  };
}

test('1028-1 回归核心：长按弹菜单后、松手前列表刷新摘除原卡片，松手后点「取消」立即可响应（不再卡 60 秒）', () => {
  const env = createDomSandbox();
  const { h3 } = env.addFavCard();

  // 1) 按住收藏卡片 500ms 弹出菜单
  h3.dispatchEvent(env.touchEv('touchstart', h3));
  env.advanceTime(500);
  assert.equal(env.cardMenu.classList.contains('on'), true, '长按 500ms 后应弹出卡片菜单');

  // 2) 手指仍按住期间，收藏列表刷新（原卡片 DOM 从文档摘除）
  env.refreshFavList();
  assert.equal(h3.isConnected, false, '刷新后原触摸节点已脱离文档树');

  // 3) 松手：按 W3C Touch Events 规范，touchend 仍派发在已脱离文档的原 target 上（不冒泡到 .app）
  h3.dispatchEvent(env.touchEv('touchend', h3));

  // 4) 松手瞬间（+10ms）浏览器补发在遮罩上的幽灵 click 仍应被吞掉，菜单不误关
  env.advanceTime(10);
  env.cardMenu.dispatchEvent({ type: 'click', bubbles: true });
  assert.equal(env.cardMenu.classList.contains('on'), true, '松手补发的幽灵 click 不得误关菜单');

  // 5) 松手后 300ms（无需等 60 秒）直接点击「取消」按钮应立即关闭菜单
  env.advanceTime(290);
  const cancelBtn = env.cardMenu.querySelector('[data-menu="cancel"]');
  assert.ok(cancelBtn, '菜单内应存在「取消」按钮');
  cancelBtn.dispatchEvent({ type: 'click', bubbles: true });
  assert.equal(env.cardMenu.classList.contains('on'), false, '点「取消」后弹窗应立即关闭，而非 60 秒无响应');
});

test('1028-2 回归核心：按住后未满 500ms 列表刷新摘除原卡片，满 500ms 弹菜单松手后立即触屏点「取消」即刻关闭', () => {
  const env = createDomSandbox();
  const { h3 } = env.addFavCard();

  h3.dispatchEvent(env.touchEv('touchstart', h3));
  env.advanceTime(200);
  env.refreshFavList();
  assert.equal(h3.isConnected, false);

  env.advanceTime(300);
  assert.equal(env.cardMenu.classList.contains('on'), true);

  // 松手派发在已脱离 DOM 的原节点上
  env.advanceTime(80);
  h3.dispatchEvent(env.touchEv('touchend', h3));

  // 松手仅 50ms 后，用户在触摸屏上主动点「取消」（新 touchstart -> touchend -> click）
  env.advanceTime(50);
  const cancelBtn = env.cardMenu.querySelector('[data-menu="cancel"]');
  cancelBtn.dispatchEvent(env.touchEv('touchstart', cancelBtn));
  cancelBtn.dispatchEvent(env.touchEv('touchend', cancelBtn));
  cancelBtn.dispatchEvent({ type: 'click', bubbles: true });
  assert.equal(env.cardMenu.classList.contains('on'), false, '新一次触摸点「取消」应立即可响应');
});

test('1028-3 红队：若浏览器在 DOM 摘除后完全丢弃 detached touchend、仅在 window 派发 pointerup，松手后仍正常收口', () => {
  const env = createDomSandbox();
  const { h3 } = env.addFavCard();

  h3.dispatchEvent(env.touchEv('touchstart', h3));
  env.advanceTime(500);
  assert.equal(env.cardMenu.classList.contains('on'), true);
  env.refreshFavList();

  // 不派发 touchend，仅在 window 派发 pointerup(touch)
  env.win.dispatchEvent({ type: 'pointerup', pointerType: 'touch', bubbles: true });
  env.advanceTime(10);
  env.cardMenu.dispatchEvent({ type: 'click', bubbles: true });
  assert.equal(env.cardMenu.classList.contains('on'), true, 'pointerup 后 10ms 的补发点击仍被吞掉');

  env.advanceTime(260);
  env.cardMenu.querySelector('[data-menu="cancel"]').dispatchEvent({ type: 'click', bubbles: true });
  assert.equal(env.cardMenu.classList.contains('on'), false, 'pointerup 兜底后点「取消」立即可响应');
});

test('1028-4 红队极端：touchend 与 pointerup 双双丢失时，新一轮触摸点击或鼠标点击「取消」均可立即关闭', () => {
  // 4A：触屏点击「取消」
  {
    const env = createDomSandbox();
    const { h3 } = env.addFavCard();
    h3.dispatchEvent(env.touchEv('touchstart', h3));
    env.advanceTime(500);
    env.refreshFavList();
    // 故意既不发 touchend 也不发 pointerup
    env.advanceTime(100);
    const cancelBtn = env.cardMenu.querySelector('[data-menu="cancel"]');
    cancelBtn.dispatchEvent(env.touchEv('touchstart', cancelBtn));
    cancelBtn.dispatchEvent(env.touchEv('touchend', cancelBtn));
    cancelBtn.dispatchEvent({ type: 'click', bubbles: true });
    assert.equal(env.cardMenu.classList.contains('on'), false, '触屏新一次点击「取消」必须立即解除残留屏蔽并关闭');
  }

  // 4B：鼠标点击「取消」
  {
    const env = createDomSandbox();
    const { h3 } = env.addFavCard();
    h3.dispatchEvent(env.touchEv('touchstart', h3));
    env.advanceTime(500);
    env.refreshFavList();
    env.advanceTime(100);
    const cancelBtn = env.cardMenu.querySelector('[data-menu="cancel"]');
    cancelBtn.dispatchEvent({ type: 'pointerdown', pointerType: 'mouse', bubbles: true });
    cancelBtn.dispatchEvent({ type: 'click', bubbles: true });
    assert.equal(env.cardMenu.classList.contains('on'), false, '鼠标 pointerdown+click 点「取消」必须立即关闭');
  }
});

test('1028-5 红队：未满 500ms 刷新摘除节点后已松手或拖动，不得弹出幽灵菜单且不锁点击', () => {
  // 5A：刷新后松手
  {
    const env = createDomSandbox();
    const { h3 } = env.addFavCard();
    h3.dispatchEvent(env.touchEv('touchstart', h3));
    env.advanceTime(150);
    env.refreshFavList();
    env.advanceTime(100);
    h3.dispatchEvent(env.touchEv('touchend', h3));
    env.advanceTime(400);
    assert.equal(env.cardMenu.classList.contains('on'), false, '未满 500ms 已松手不得弹幽灵菜单');
    assert.ok(env.exportsObj.getSuppressClickUntil() <= env.now(), '不得残留点击屏蔽');
  }

  // 5B：刷新后手指明显滑动（>= 8px）
  {
    const env = createDomSandbox();
    const { h3 } = env.addFavCard();
    h3.dispatchEvent(env.touchEv('touchstart', h3, 120, 260));
    env.advanceTime(150);
    env.refreshFavList();
    env.advanceTime(50);
    h3.dispatchEvent(env.touchEv('touchmove', h3, 120, 290));
    env.advanceTime(400);
    assert.equal(env.cardMenu.classList.contains('on'), false, '刷新后已滑动不得误弹菜单');
  }
});

test('1028-6 红队：长按 data-favorite-unavailable 校验中卡片，不得空设 60 秒点击屏蔽', () => {
  const env = createDomSandbox();
  const { h3 } = env.addFavCard({ unavailable: true });
  h3.dispatchEvent(env.touchEv('touchstart', h3));
  env.advanceTime(150);
  env.refreshFavList();
  env.advanceTime(450);
  assert.equal(env.cardMenu.classList.contains('on'), false, '不可用卡片不弹菜单');
  assert.ok(env.exportsObj.getSuppressClickUntil() <= env.now(), '未弹菜单时不得设置 60 秒点击屏蔽');
});

test('1028-7 红队：多指中断、切后台(visibilitychange/blur)与 Esc closeMenu 均不得遗留 60 秒屏蔽；正常长按仍吞掉松手幽灵点击', () => {
  // 7A：多指中断
  {
    const env = createDomSandbox();
    const { h3 } = env.addFavCard();
    h3.dispatchEvent(env.touchEv('touchstart', h3));
    env.advanceTime(500);
    h3.dispatchEvent(env.touchEv('touchstart', h3, 120, 260, 2));
    assert.ok(env.exportsObj.getSuppressClickUntil() <= env.now() + 250, '多指中断后屏蔽上限不得超过 250ms');
  }

  // 7B：blur / visibilitychange(hidden) 中断
  {
    const env = createDomSandbox();
    const { h3 } = env.addFavCard();
    h3.dispatchEvent(env.touchEv('touchstart', h3));
    env.advanceTime(500);
    env.win.dispatchEvent({ type: 'blur' });
    assert.ok(env.exportsObj.getSuppressClickUntil() <= env.now() + 250, '窗口失焦后屏蔽上限不得超过 250ms');
  }
  {
    const env = createDomSandbox();
    const { h3 } = env.addFavCard();
    h3.dispatchEvent(env.touchEv('touchstart', h3));
    env.advanceTime(500);
    env.doc.hidden = true;
    env.doc.dispatchEvent({ type: 'visibilitychange' });
    assert.ok(env.exportsObj.getSuppressClickUntil() <= env.now() + 250, '切后台后屏蔽上限不得超过 250ms');
  }

  // 7C：Esc closeMenu()
  {
    const env = createDomSandbox();
    const { h3 } = env.addFavCard();
    h3.dispatchEvent(env.touchEv('touchstart', h3));
    env.advanceTime(500);
    env.exportsObj.closeMenu();
    assert.equal(env.cardMenu.classList.contains('on'), false);
    assert.ok(env.exportsObj.getSuppressClickUntil() <= env.now() + 250, 'closeMenu 后不得残留 60 秒点击屏蔽');
  }

  // 7D：正常无刷新长按（保留原有防误关契约）
  {
    const env = createDomSandbox();
    const { h3 } = env.addFavCard();
    h3.dispatchEvent(env.touchEv('touchstart', h3));
    env.advanceTime(500);
    assert.equal(env.cardMenu.classList.contains('on'), true);
    env.advanceTime(1200);
    h3.dispatchEvent(env.touchEv('touchend', h3));
    env.advanceTime(20);
    env.cardMenu.dispatchEvent({ type: 'click', bubbles: true });
    assert.equal(env.cardMenu.classList.contains('on'), true, '正常长按松手后 20ms 遮罩幽灵点击仍被吞掉');
    env.advanceTime(250);
    env.cardMenu.querySelector('[data-menu="cancel"]').dispatchEvent({ type: 'click', bubbles: true });
    assert.equal(env.cardMenu.classList.contains('on'), false, '250ms 后点取消正常关闭');
  }
});

'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const WEB = path.join(ROOT, 'web-v11');
const LP = require(path.join(WEB, 'features/longform_points.js'));
const Lib = require(path.join(WEB, 'lib.js'));

const lpJs = fs.readFileSync(path.join(WEB, 'features/longform_points.js'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
const appCss = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');

/** 极简严格 DOM 桩：写入 innerHTML / insertAdjacentHTML / outerHTML 立即抛错（证明 N7 纯文本构造） */
function createStrictFakeDOM() {
  class FakeClassList {
    constructor(el) { this.el = el; this.set = new Set(); }
    add(...cls) { cls.forEach(c => this.set.add(c)); this.el._syncClass(); }
    remove(...cls) { cls.forEach(c => this.set.delete(c)); this.el._syncClass(); }
    contains(c) { return this.set.has(c); }
    toggle(c, force) {
      const on = force === undefined ? !this.set.has(c) : Boolean(force);
      if (on) this.set.add(c); else this.set.delete(c);
      this.el._syncClass();
      return on;
    }
  }

  class FakeElement {
    constructor(tagName, ownerDocument) {
      this.tagName = String(tagName).toUpperCase();
      this.nodeType = 1;
      this.ownerDocument = ownerDocument;
      this.parentNode = null;
      this.children = [];
      this.attrs = new Map();
      this.listeners = new Map();
      this.classList = new FakeClassList(this);
      this._textContent = '';
      this.hidden = false;
      this.id = '';
      this.type = '';
      this.scrollTop = 0;
      this.scrollHeight = 2000;
      this.clientHeight = 600;
      this._rectTop = 0;
      this._height = 0;
      this.isConnected = true;
    }
    _syncClass() {
      this._className = [...this.classList.set].join(' ');
    }
    get className() { return this._className || ''; }
    set className(val) {
      this.classList.set.clear();
      String(val || '').trim().split(/\s+/).filter(Boolean).forEach(c => this.classList.set.add(c));
      this._syncClass();
    }
    get innerHTML() { throw new Error('N7 violation: innerHTML read forbidden'); }
    set innerHTML(_v) { throw new Error('N7 violation: innerHTML write forbidden'); }
    get outerHTML() { throw new Error('N7 violation: outerHTML read forbidden'); }
    set outerHTML(_v) { throw new Error('N7 violation: outerHTML write forbidden'); }
    insertAdjacentHTML() { throw new Error('N7 violation: insertAdjacentHTML forbidden'); }
    get textContent() {
      if (!this.children.length) return this._textContent;
      return this.children.map(c => c.textContent).join('');
    }
    set textContent(v) {
      this.children = [];
      this._textContent = String(v ?? '');
    }
    setAttribute(k, v) { this.attrs.set(k, String(v)); }
    getAttribute(k) { return this.attrs.has(k) ? this.attrs.get(k) : null; }
    removeAttribute(k) { this.attrs.delete(k); }
    hasAttribute(k) { return this.attrs.has(k); }
    appendChild(child) {
      if (child.parentNode) child.remove();
      child.parentNode = this;
      this.children.push(child);
      return child;
    }
    insertBefore(child, ref) {
      if (child.parentNode) child.remove();
      child.parentNode = this;
      const idx = this.children.indexOf(ref);
      if (idx < 0) this.children.push(child);
      else this.children.splice(idx, 0, child);
      return child;
    }
    remove() {
      if (!this.parentNode) return;
      const idx = this.parentNode.children.indexOf(this);
      if (idx >= 0) this.parentNode.children.splice(idx, 1);
      this.parentNode = null;
    }
    addEventListener(ev, fn) {
      if (!this.listeners.has(ev)) this.listeners.set(ev, []);
      this.listeners.get(ev).push(fn);
    }
    click() {
      (this.listeners.get('click') || []).forEach(fn => fn({target: this}));
    }
    contains(node) {
      if (node === this) return true;
      return this.children.some(c => c.contains(node));
    }
    _matchesSingle(sel) {
      const s = sel.trim();
      if (s.startsWith('.')) return this.classList.contains(s.slice(1));
      const attrEq = s.match(/^\[([a-z0-9-]+)="([^"]*)"\]$/i);
      if (attrEq) return this.getAttribute(attrEq[1]) === attrEq[2];
      const attrHas = s.match(/^\[([a-z0-9-]+)\]$/i);
      if (attrHas) return this.hasAttribute(attrHas[1]);
      return this.tagName === s.toUpperCase();
    }
    matches(selector) {
      return selector.split(',').some(part => {
        const tokens = part.trim().match(/(?:\.[a-zA-Z0-9_-]+|\[[^\]]+\]|[a-zA-Z0-9_-]+)/g) || [];
        return tokens.length > 0 && tokens.every(tok => this._matchesSingle(tok));
      });
    }
    closest(selector) {
      let cur = this;
      while (cur) {
        if (cur.matches(selector)) return cur;
        cur = cur.parentNode;
      }
      return null;
    }
    querySelectorAll(selector) {
      const out = [];
      const walk = (node) => {
        for (const c of node.children) {
          if (c.matches(selector)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    }
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    }
    getBoundingClientRect() {
      return {top: this._rectTop, bottom: this._rectTop + this._height, height: this._height};
    }
    scrollTo({top}) {
      this.scrollTop = top;
    }
    get offsetWidth() { return 600; }
  }

  const doc = {
    createElement(tag) { return new FakeElement(tag, doc); },
  };
  return {doc, FakeElement};
}

test('1005-1 静态安全与模块契约：零 innerHTML、零 lookbehind、白名单门禁与看原文隐藏', () => {
  const lpCodeOnly = lpJs.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.doesNotMatch(lpCodeOnly, /\binnerHTML\b|\binsertAdjacentHTML\b|\bouterHTML\b/, 'longform_points.js 严禁使用 innerHTML 系列 API');
  assert.doesNotMatch(lpJs, /\(\?<[=!]/, 'longform_points.js 严禁 lookbehind 正则');
  assert.doesNotMatch(lpCodeOnly, /\beval\s*\(|\bnew\s+Function\b/, 'longform_points.js 严禁 eval/new Function');

  assert.match(appJs, /LP\.hasLongformPoints\(meta,\s*it\.id\)/, 'app.js 必须先走 meta.longform_point_ids 白名单门禁');
  assert.match(appJs, /if\s*\(gen\s*!==\s*articleGen\s*\|\|\s*!articleOpen\s*\|\|\s*articleId\s*!==\s*it\.id\)\s*return;/, 'app.js 必须核对 articleGen 与 articleId 防串卡');
  assert.match(appJs, /longformPointsDoc\s*=\s*null;\s*longformPointsReq\s*=\s*null;/, '刷新时必须重置 longformPoints 内存缓存');

  assert.match(appCss, /\.article-body\.is-orig-mode[^{]*\.lp-card\{display:none\}/, '看原文模式必须隐藏 .lp-card');
  assert.match(appCss, /\.lp-card\{[^}]*border-radius:0;/, '瑞士锐报 0 圆角约束');
});

test('1005-2 白名单门禁（A16）与文档校验 / 坏数据静默降级', () => {
  assert.equal(LP.hasLongformPoints(null, 'a:1'), false);
  assert.equal(LP.hasLongformPoints({}, 'a:1'), false);
  assert.equal(LP.hasLongformPoints({longform_point_ids: []}, 'a:1'), false);
  assert.equal(LP.hasLongformPoints({longform_point_ids: ['a:2', 'a:3']}, 'a:1'), false);
  assert.equal(LP.hasLongformPoints({longform_point_ids: ['a:1', 'a:2']}, 'a:1'), true);
  assert.equal(LP.hasLongformPoints({longform_point_ids: ['a:1']}, ''), false);

  const meta = {publication_id: 'pub-20261226'};
  assert.equal(LP.isValidDoc(null, meta), false);
  assert.equal(LP.isValidDoc([], meta), false);
  assert.equal(LP.isValidDoc({schema: 'wrong/1', items: {}}, meta), false);
  assert.equal(LP.isValidDoc({schema: LP.SCHEMA, items: []}, meta), false);
  assert.equal(LP.isValidDoc({schema: LP.SCHEMA, publication_id: 'pub-old', items: {}}, meta), false);

  const validDoc = {
    schema: LP.SCHEMA,
    publication_id: 'pub-20261226',
    items: {
      'bbc-world:1': {
        ai_summary: true,
        points: [
          {slot_idx: 1, point: '第一条概括', quote: '第一段原文引文', ai_summary: true},
          {slot_idx: 3, point: '第二条概括', quote: '第三段原文引文', ai_summary: true},
        ],
      },
    },
  };
  assert.equal(LP.isValidDoc(validDoc, meta), true);
  assert.ok(LP.getEntryForItem(validDoc, 'bbc-world:1'));
  assert.equal(LP.getEntryForItem(validDoc, 'missing:1'), null);
  assert.equal(LP.getEntryForItem(validDoc, 'constructor'), null);
  assert.equal(LP.getEntryForItem(validDoc, '__proto__'), null);
  assert.equal(LP.getEntryForItem(validDoc, 'toString'), null);
});

test('1005-3 A13 二次校验：引文子串去空白匹配、去重槽号、最多 3 条、有效 <2 条静默隐藏', () => {
  const slots = new Map([
    [1, '第一段正文：芯片制造工艺在 2026 年进入关键验证周期，良率稳步提升。'],
    [2, '第二段正文：多家代工厂同步扩大先进封装产能以满足推理集群需求。'],
    [4, '第四段正文：业内普遍关注内存带宽与互联功耗的长期平衡。'],
    [6, '第六段正文：供应链本地化与标准接口成为下阶段重点议题。'],
  ]);
  const lookup = (idx) => slots.get(idx) || null;

  // 4 条合法输入最多保留 3 条，支持去空白匹配
  const res4 = LP.verifyPointsAgainstSlots({
    points: [
      {slot_idx: 1, point: '概括一：工艺进入关键验证周期', quote: '芯片制造工艺在\n 2026年进入关键验证周期'},
      {slot_idx: 2, point: '概括二：先进封装扩产应对推理需求', quote: '扩大先进封装产能以满足推理集群需求'},
      {slot_idx: 2, point: '重复槽号应被跳过', quote: '扩大先进封装产能以满足推理集群需求'},
      {slot_idx: 4, point: '概括三：关注内存带宽与互联功耗', quote: '内存带宽与互联功耗的长期平衡'},
      {slot_idx: 6, point: '第四条超限截断', quote: '供应链本地化与标准接口'},
    ],
  }, lookup);
  assert.equal(res4.length, 3);
  assert.deepEqual(res4.map(p => p.slot_idx), [1, 2, 4]);

  // 3 条中有 2 条引文不匹配（或槽号缺失），仅剩 1 条 (<2) -> 整张卡片静默隐藏（返回 []）
  const resLessThan2 = LP.verifyPointsAgainstSlots({
    points: [
      {slot_idx: 1, point: '仅此一条匹配', quote: '进入关键验证周期'},
      {slot_idx: 2, point: '引文已被正文修订不匹配', quote: '这是一段原文里根本不存在的引文'},
      {slot_idx: 99, point: '越界槽号', quote: '越界'},
    ],
  }, lookup);
  assert.deepEqual(resLessThan2, []);
});

test('1005-4 N7 严格纯文本渲染：免疫未闭合 HTML 标签（<img src=x onerror=...）与 XSS 注入', () => {
  const {doc} = createStrictFakeDOM();
  const payload1 = '警惕未闭合标签 <img src=x onerror=alert(1)';
  const payload2 = '尝试闭合注入 </button><script>alert(2)</script><svg/onload=alert(3)';
  const quotePayload = '正文含 <img src=x onerror=alert(9) 字面片段';

  const card = LP.buildCardElement(doc, [
    {slot_idx: 1, point: payload1, quote: quotePayload, ai_summary: true},
    {slot_idx: 2, point: payload2, quote: '第二段纯文本引文片段', ai_summary: true},
  ]);
  assert.ok(card, '应成功创建纯文本卡片节点');
  assert.equal(card.getAttribute('data-lp-card'), '1');
  assert.ok(card.hasAttribute('data-art-zh'));
  assert.equal(card.querySelector('.lp-title').textContent, '长文导读');
  assert.equal(card.querySelector('[data-lp-disclaimer]').textContent, 'AI 概括 · 以原文为准');

  // 严禁产生任何 img / script / svg 子元素
  assert.equal(card.querySelectorAll('img').length, 0);
  assert.equal(card.querySelectorAll('script').length, 0);
  assert.equal(card.querySelectorAll('svg').length, 0);

  // 原样保留为安全纯文本
  const points = card.querySelectorAll('[data-lp-point]');
  const quotes = card.querySelectorAll('[data-lp-quote-txt]');
  assert.equal(points[0].textContent, payload1);
  assert.equal(points[1].textContent, payload2);
  assert.equal(quotes[0].textContent, quotePayload);

  // 折叠与展开交互
  const toggle = card.querySelector('[data-lp-toggle]');
  const list = card.querySelector('[data-lp-list]');
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');
  assert.equal(list.hidden, false);
  toggle.click();
  assert.equal(toggle.getAttribute('aria-expanded'), 'false');
  assert.equal(list.hidden, true);
  assert.equal(card.querySelector('[data-lp-chevron]').textContent, '展开');
  toggle.click();
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');
  assert.equal(list.hidden, false);
  assert.equal(card.querySelector('[data-lp-chevron]').textContent, '收起');
});

test('1005-5 A11/A12 挂载在 [data-blocks] 外部上方、排除英文原文槽位、延迟插入补偿 scrollTop 不跳位', () => {
  const {doc} = createStrictFakeDOM();
  const body = doc.createElement('div');
  body.className = 'article-body';
  body.scrollTop = 420;
  body.scrollHeight = 3000;
  body.clientHeight = 700;
  body._rectTop = 56;

  // 新闻结构中隐藏英文原文 .art-orig 排在中文 [data-blocks] 之前，且带有相同 data-orig-slot
  const origBox = doc.createElement('div');
  origBox.className = 'art-orig';
  const origBlocks = doc.createElement('div');
  origBlocks.className = 'orig-blocks';
  origBlocks.setAttribute('data-blocks', '');
  const origSlot2 = doc.createElement('p');
  origSlot2.setAttribute('data-orig-slot', '2');
  origSlot2.textContent = 'English paragraph 2 with fake matching text';
  origBlocks.appendChild(origSlot2);
  origBox.appendChild(origBlocks);
  body.appendChild(origBox);

  // 中文主正文 [data-blocks]
  const zhBlocks = doc.createElement('div');
  zhBlocks.className = 'art-blocks';
  zhBlocks.setAttribute('data-blocks', '');
  zhBlocks._rectTop = 200;

  const zhSlot1 = doc.createElement('p');
  zhSlot1.setAttribute('data-orig-slot', '1');
  zhSlot1.textContent = '中文第一段：完整展示技术路线与阶段目标。';
  zhSlot1._rectTop = 220;

  const zhSlot2 = doc.createElement('p');
  zhSlot2.setAttribute('data-orig-slot', '2');
  zhSlot2.textContent = '中文第二段：明确说明能耗预算与可靠性约束。';
  zhSlot2._rectTop = 980;

  zhBlocks.appendChild(zhSlot1);
  zhBlocks.appendChild(zhSlot2);
  body.appendChild(zhBlocks);

  // 模拟插入卡片把 zhBlocks 往下推 180px
  const origInsertBefore = body.insertBefore.bind(body);
  body.insertBefore = (child, ref) => {
    const res = origInsertBefore(child, ref);
    if (child.getAttribute('data-lp-card') === '1' && ref === zhBlocks) {
      zhBlocks._rectTop += 180;
    }
    return res;
  };

  let compensatedTo = null;
  const card = LP.mountIntoArticle(body, {
    points: [
      {slot_idx: 1, point: '第一段概述技术路线', quote: '技术路线与阶段目标'},
      {slot_idx: 2, point: '第二段说明能耗约束', quote: '能耗预算与可靠性约束'},
    ],
  }, {
    calcOrigSlotScrollTop: Lib.calcOrigSlotScrollTop,
    reduceMotion: true,
    onScrollCompensated: (top) => { compensatedTo = top; },
  });

  assert.ok(card);
  // 卡片必须在 zhBlocks 外部正上方，绝不在 zhBlocks 内部
  assert.equal(zhBlocks.contains(card), false);
  assert.equal(body.children.indexOf(card), body.children.indexOf(zhBlocks) - 1);
  assert.equal(zhBlocks.children.length, 2, '[data-blocks] 内块序号与子元素数量绝不改变');

  // 延迟插入后按 180px 高度差精确补偿 scrollTop（420 + 180 = 600）
  assert.equal(body.scrollTop, 600);
  assert.equal(compensatedTo, 600);

  // 点击第 2 条导读，验证精准命中中文 zhSlot2 而绝不命中前置英文 origSlot2
  const jumped = LP.jumpToSlot(body, 2, {
    calcOrigSlotScrollTop: Lib.calcOrigSlotScrollTop,
    reduceMotion: true,
  });
  assert.equal(jumped, true);
  assert.equal(zhSlot2.classList.contains(LP.HIGHLIGHT_CLASS), true);
  assert.equal(origSlot2.classList.contains(LP.HIGHLIGHT_CLASS), false);
  // 600 + (980 - 56) - 16 = 1508
  assert.equal(body.scrollTop, 1508);

  // 进入看原文模式时拒绝跳转
  body.classList.add('is-orig-mode');
  assert.equal(LP.jumpToSlot(body, 1, {calcOrigSlotScrollTop: Lib.calcOrigSlotScrollTop, reduceMotion: true}), false);
  LP.clearSlotHighlight();
});

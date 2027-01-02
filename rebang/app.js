/* 拾光资讯 v1 新版前端（纯静态、无框架、无第三方依赖）。
   交互以 v10 设计稿为准：两种翻法、频道顶部 banner、信息流、时事热搜块、整页正文 + 返回原位、无限加载、刷新/下拉刷新。
   收藏 / 搜索由 web-v11/features/*.js 通过 Rebang.register(name, mount) 挂到 #view-favorites / #search-panel。
   2026-11-15 21:26 阿欢改：底栏「历史」→「热搜」（当前热搜 + 按北京日期回看），时事频道不再嵌热搜；
   2026-11-16 阿欢改：频道区、博主区各是一条一直往下刷的长流（见「一直往下刷」段），去掉「查看更多」整页；卡片去掉横滑收藏/分享，只留长按菜单。
   2026-11-15 22:08–22:11 阿欢改（v13）：各页标题吸顶；TG 引用/转发卡、表情回应/浏览/公开评论；详情上一条/下一条；
   卡片手势（左滑收藏、右滑分享、长按菜单）、详情左边缘右滑返回、所有列表下拉刷新、双击底栏回顶部；公众号正文按原文顺序；
   顶栏日期居左只写一次。手势优先级见下方「手势」段注释。 */
(function () {
  'use strict';
  const L = window.RebangLib;

  /* ---------- iOS 主屏幕 web app：外壳撑满整屏、底栏贴底（见 lib.js standaloneGeometry）---------- */
  function insetProbe() {
    const probe = document.createElement('div');
    probe.style.cssText = 'position:fixed;left:0;top:0;width:0;height:0;visibility:hidden;pointer-events:none;padding-top:env(safe-area-inset-top,0px);padding-bottom:env(safe-area-inset-bottom,0px)';
    document.body.appendChild(probe);
    const cs = getComputedStyle(probe), r = {top: parseFloat(cs.paddingTop) || 0, bottom: parseFloat(cs.paddingBottom) || 0};
    probe.style.padding = '0'; probe.style.height = '100lvh';   // 大视口高度；不支持 lvh 的老系统量出 0
    r.lvh = probe.getBoundingClientRect().height || 0;
    probe.remove();
    return r;
  }
  function fitStandalone() {
    const de = document.documentElement;
    const standalone = navigator.standalone === true || !!(window.matchMedia && matchMedia('(display-mode: standalone)').matches);
    de.classList.toggle('is-standalone', standalone);
    const env = insetProbe(), fake = window.__rebangTestInsets;   // 只给验收脚本模拟真机安全区用（模拟器里 env() 恒为 0）
    const m = {standalone, ios: typeof navigator.standalone === 'boolean', insetTop: fake ? fake.top : env.top,
      insetBottom: fake ? fake.bottom : env.bottom, screenW: screen.width, screenH: screen.height,
      innerW: window.innerWidth, innerH: window.innerHeight, outerW: window.outerWidth, outerH: window.outerHeight, lvh: env.lvh};
    if (window.__rebangTestScreen) Object.assign(m, window.__rebangTestScreen);   // 只给验收脚本模拟真机屏幕尺寸用
    const g = L.standaloneGeometry(m);
    if (g && g.appH) { de.style.setProperty('--app-h', g.appH + 'px'); de.classList.add('app-fullscreen'); }
    else { de.style.removeProperty('--app-h'); de.classList.remove('app-fullscreen'); }
    if (g && g.safeBot !== null) de.style.setProperty('--safe-bot', g.safeBot + 'px'); else de.style.removeProperty('--safe-bot');
    m.geom = g;
    window.__rebangViewport = m;
    return m;
  }
  fitStandalone();
  let viewportTimer;
  function scheduleViewportFit() {
    clearTimeout(viewportTimer);
    viewportTimer = setTimeout(() => {
      fitStandalone();
      if (document.getElementById('cardMenu')?.classList.contains('on')) placeMenu();
    }, 60);
  }
  ['resize', 'orientationchange', 'pageshow'].forEach(ev => window.addEventListener(ev, scheduleViewportFit));
  if (window.visualViewport) visualViewport.addEventListener('resize', scheduleViewportFit);

  /* ---------- 诊断浮层：长按左上角标题 1 秒开/关（记在本机），或网址带 ?diag=1。主屏幕 app 打开时网址参数会丢，所以要长按 ---------- */
  const DIAG_KEY = 'rebang-v11-diag';
  function diagData() {
    const m = fitStandalone(), env = insetProbe(), de = document.documentElement, vv = window.visualViewport;
    const rect = sel => { const el = document.querySelector(sel); if (!el) return null; const r = el.getBoundingClientRect(); return {top: Math.round(r.top), bottom: Math.round(r.bottom), h: Math.round(r.height)}; };
    const mq = q => !!(window.matchMedia && matchMedia(q).matches);
    const bar = document.querySelector('.tabbar');
    return {
      standalone: m.standalone, navStandalone: navigator.standalone,
      displayMode: ['standalone', 'fullscreen', 'minimal-ui', 'browser'].find(d => mq(`(display-mode: ${d})`)) || '?',
      innerH: innerHeight, innerW: innerWidth, outerH: outerHeight, outerW: outerWidth, lvh: Math.round(env.lvh), screen: `${screen.width}x${screen.height}`,
      vvH: vv ? Math.round(vv.height) : null, vvTop: vv ? Math.round(vv.offsetTop) : null, docClientH: de.clientHeight,
      safeTop: env.top, safeBot: env.bottom, geom: m.geom, appH: de.style.getPropertyValue('--app-h') || null,
      tabbar: rect('.tabbar'), tabbarPadBot: bar ? getComputedStyle(bar).paddingBottom : null,
      body: rect('body'), app: rect('#app'), dpr: devicePixelRatio, ua: navigator.userAgent,
    };
  }
  let diagTimer = 0;
  function diagRender() {
    let box = document.getElementById('diagBox');
    if (!box) {
      box = document.createElement('div');
      box.id = 'diagBox';
      box.innerHTML = '<a href="#/subscriptions">订阅管理</a><pre></pre>';
      box.querySelector('a').addEventListener('click', e => { e.preventDefault(); openHealth(); });
      document.body.appendChild(box);
    }
    box.querySelector('pre').textContent = JSON.stringify(diagData(), null, 1);
  }
  function diagSet(on) {
    try { on ? localStorage.setItem(DIAG_KEY, '1') : localStorage.removeItem(DIAG_KEY); } catch (e) { /* 隐私模式 */ }
    clearInterval(diagTimer);
    if (on) { diagRender(); diagTimer = setInterval(diagRender, 1000); }
    else { const box = document.getElementById('diagBox'); if (box) box.remove(); }
  }
  function diagOn() { try { return localStorage.getItem(DIAG_KEY) === '1'; } catch (e) { return false; } }
  if (/[?&]diag=1/.test(location.search) || diagOn()) window.addEventListener('load', () => setTimeout(() => diagSet(true), 300));
  window.__rebangDiag = {data: diagData, set: diagSet};
  function bindDiagLongPress(el, onToggle) {
    if (!el) return;
    let t = 0, x = 0, y = 0, longPressed = false;
    const cancel = () => { clearTimeout(t); t = 0; };
    el.addEventListener('pointerdown', e => {
      if (!e.isPrimary || e.button !== 0) return;
      longPressed = false;
      x = e.clientX; y = e.clientY;
      cancel();
      t = setTimeout(() => { t = 0; longPressed = true; onToggle(); }, 1000);
    });
    el.addEventListener('pointermove', e => { if (t && Math.hypot(e.clientX - x, e.clientY - y) > 10) cancel(); });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach(ev => el.addEventListener(ev, cancel));
    el.addEventListener('contextmenu', e => e.preventDefault());
    // 松手后补发的 click 归这次手势，下一次按下或键盘激活照常处理。
    el.addEventListener('click', e => {
      if (!longPressed || e.detail === 0) return;
      e.preventDefault();
      e.stopImmediatePropagation();
    }, true);
  }
  const DATA = 'data';
  const MKEY = 'rebang-v11-mode';
  const NOTE_KEY = 'rebang-v11-note-closed';
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  /* 动效令牌：与 app.css 的 --duration-* / --dur-* / --ease-out 保持同步（由 tools/lint_repo_rules.py 校验）。系统开了「减少动态效果」就全部归零 */
  const REDUCE = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : {matches: false};
  const MOTION = {
    get fast() { return REDUCE.matches ? 0 : 140; }, get base() { return REDUCE.matches ? 0 : 220; }, get slow() { return REDUCE.matches ? 0 : 280; },
    ease: 'cubic-bezier(.22,1,.36,1)',
    spring: 'cubic-bezier(.34,1.56,.64,1)',
    tr(prop, ms) { return ms ? `${prop} ${ms}ms ${this.ease}` : 'none'; }
  };
  const FOCUSABLE_SEL = 'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
  function focusablesIn(root) {
    return root ? $$(FOCUSABLE_SEL, root).filter(el => !el.hidden && el.offsetParent !== null) : [];
  }
  function trapTab(e, root) {
    if (e.key !== 'Tab' || !root) return;
    const list = focusablesIn(root);
    if (!list.length) { e.preventDefault(); return; }
    const first = list[0], last = list[list.length - 1];
    // 焦点停在面板自身（tabindex=-1 承接的程序聚焦）也算「在外面」：Tab 进第一个，Shift+Tab 进最后一个
    const outside = document.activeElement === root || !root.contains(document.activeElement);
    if (e.shiftKey && (document.activeElement === first || outside)) {
      e.preventDefault(); last.focus({preventScroll: true});
    } else if (!e.shiftKey && (document.activeElement === last || outside)) {
      e.preventDefault(); first.focus({preventScroll: true});
    }
  }
  /* 区分键盘聚焦与程序聚焦：最近一次输入是指针（鼠标 / 触摸）时，弹层打开、关闭后程序挪动的焦点不画焦点环；
     一按 Tab / 方向键就恢复键盘焦点环（html.pointer-nav 由 app.css 读取） */
  (function trackInputModality() {
    const de = document.documentElement;
    document.addEventListener('pointerdown', () => de.classList.add('pointer-nav'), {capture: true, passive: true});
    document.addEventListener('keydown', e => {
      if (e.key === 'Tab' || e.key.startsWith('Arrow') || e.key === 'Enter' || e.key === ' ') de.classList.remove('pointer-nav');
    }, {capture: true});
  })();
  function restoreFocus(el) {
    if (el && el.isConnected && typeof el.focus === 'function') {
      try { el.focus({preventScroll: true}); } catch (e) {}
    }
  }
  function syncModalScrollLock() {
    const app = $('#app');
    if (!app) return;
    const locked = Boolean(aaOpen || $('#actSheet')?.classList.contains('on') || $('#cardMenu')?.classList.contains('on') || zoom.open);
    app.classList.toggle('is-scroll-locked', locked);
  }
  function moveTabIndicator(bar, activeBtn, immediate = false) {
    if (!bar) return;
    const ind = bar.querySelector(':scope > [data-tab-indicator]');
    const hasRect = Boolean(activeBtn && activeBtn.offsetWidth > 0);
    if (!hasRect) {
      if (ind) ind.style.opacity = '0';
      else bar.style.setProperty('--ind-o', '0');
      return;
    }
    const inset = bar.classList.contains('hot-tabs') ? 14 : 8;
    const w = Math.max(16, activeBtn.offsetWidth - inset * 2);
    const x = activeBtn.offsetLeft + Math.round((activeBtn.offsetWidth - w) / 2);
    if (ind) {
      const snap = immediate || REDUCE.matches || !bar._indReady;
      if (snap) ind.style.transition = 'none';
      ind.style.width = w + 'px';
      ind.style.transform = `translateX(${x}px)`;
      ind.style.opacity = '1';
      if (snap) {
        void ind.offsetWidth;
        ind.style.transition = '';
      }
    } else {
      bar.style.setProperty('--ind-x', x + 'px');
      bar.style.setProperty('--ind-w', w + 'px');
      bar.style.setProperty('--ind-o', '1');
    }
    bar._indReady = true;
    bar._lastInd = {x, w};
  }
  function animateExpand(textEl, btn, expanded, expandLabel, collapseLabel) {
    if (!textEl || !btn) return;
    const gen = (textEl._expGen || 0) + 1;
    textEl._expGen = gen;
    clearTimeout(textEl._expT);
    const fromH = textEl.getBoundingClientRect().height;
    btn.setAttribute('aria-expanded', String(expanded));
    btn.textContent = expanded ? collapseLabel : expandLabel;
    if (REDUCE.matches || fromH <= 0) {
      textEl.style.height = '';
      textEl.style.overflow = '';
      textEl.style.transition = '';
      textEl.classList.remove('is-collapsing', 'is-expanding');
      return;
    }
    textEl.style.height = '';
    textEl.style.overflow = '';
    textEl.style.transition = '';
    textEl.classList.remove('is-collapsing');
    const toH = textEl.getBoundingClientRect().height;
    if (Math.abs(toH - fromH) >= 2) {
      if (!expanded) textEl.classList.add('is-collapsing');
      textEl.style.overflow = 'hidden';
      textEl.style.height = fromH + 'px';
      textEl.style.transition = 'none';
      void textEl.offsetHeight;
      textEl.style.transition = MOTION.tr('height', MOTION.base);
      textEl.style.height = toH + 'px';
      if (expanded) pulseClass(textEl, 'is-expanding', MOTION.base);
      textEl._expT = setTimeout(() => {
        if (textEl._expGen !== gen) return;
        textEl.style.height = '';
        textEl.style.overflow = '';
        textEl.style.transition = '';
        textEl.classList.remove('is-collapsing');
      }, MOTION.base + 24);
    } else if (expanded) {
      pulseClass(textEl, 'is-expanding', MOTION.base);
    }
  }

  /* ---------- 功能模块注册（features 先到会进 _queue） ---------- */
  let booted = false;
  let pendingBriefDate = null;
  const registry = {};
  const mounted = {};
  const pre = window.Rebang || {};
  const Rebang = window.Rebang = Object.assign(pre, {
    register(name, mount) {
      registry[name] = mount;
      if (!booted) return;
      if (name === 'search') {
        mountFeature('search');
      } else if (name === 'brief') {
        const h = mountFeature('brief');
        if (currentView() === 'brief' && h && typeof h.open === 'function') {
          const d = pendingBriefDate;
          pendingBriefDate = null;
          h.open(d);
        }
      } else if (name === 'learn') {
        const h = mountFeature('learn');
        syncLearnEntries();
        if (currentView() === 'learn' && h && typeof h.open === 'function') h.open();
      } else if (name === 'favorites') {
        ensureVaultSubscribed();
        syncCardFavs();
        if (articleOpen) syncArtFav();
        syncWorkbenchUnread();
        if (currentView() === 'favorites') {
          const h = mountFeature('favorites');
          if (h && typeof h.onViewShown === 'function') h.onViewShown();
        }
      } else if (currentView() === name) {
        mountFeature(name);
      }
    },
  });
  (pre._queue || []).splice(0).forEach(([n, m]) => Rebang.register(n, m));

  /* ---------- 状态 ---------- */
  let meta = null;
  let hot = null, hotRequest = null, hotAttemptedEpoch = -1;
  let hotActive = null;
  let hotDay = null;              // null = 现在（data/hotsearch.json），否则 YYYY-MM-DD
  let hotIndex = null;
  let hotIndexReq = null;
  let hotIndexSeq = 0;
  const hotDays = {};
  let bloggers = null;
  let plat = 'all';
  let person = null;
  // 2026-12-10 阿欢：去掉「左右滑换频道 / 只上下刷」开关，固定为左右滑换频道 + 刷到底接下一个频道；旧设置一并清掉
  const mode = 'lr';
  try { localStorage.removeItem(MKEY); } catch (e) { /* 隐私模式 */ }
  const items = new Map();        // id → 完整条目
  const ch = {};                  // slug → {list, page, pages, total, loading, error}
  const chGroup = {};             // slug → 当前激活分组 ID（'' 表示全部）
  const chGroupState = {};        // slug → { [groupId]: {list, seen, page, pages, total, loading, error, loaded} }
  let articleOpen = false, articleId = null, returnState = null;
  let vaultArticleDetail = null;  // L2：当前打开的私库快照详情（与公开站解耦）
  const articleStack = [];        // v4 L3：点进「另一侧同样提到」压栈原文章 ID 与滚动位，逐级精准恢复
  let pendingStackPop = null;
  let qwStarted = false, qwBudgetLoaded = false, qwBudget = 5, qwBatch = 0;
  let qwPack = null, qwPackVersion = null, qwPackBriefKey = null, qwLoading = false, qwLoadFailed = false, qwFallbackEntries = null;
  let crossMentionsDoc = null, crossMentionsReq = null;
  let longformPointsDoc = null, longformPointsReq = null, longformPointsFailed = false;
  let learnMapDoc = null, learnMapReq = null;
  let learnReturnView = 'channels';
  let idIndex = null;
  let dataEpoch = 0;
  const pendingFindCtls = new Set();
  function abortPendingFinds() {
    pendingFindCtls.forEach(c => { try { c.abort(); } catch (e) {} });
    pendingFindCtls.clear();
  }
  let pendingList = null;         // 收藏点开条目时的同列表顺序（给详情的上一条/下一条）

  const ctx = {
    dataBase: DATA,
    get now() { return new Date(); },
    openItem: (it, {fromSearch = false, searchNav = null, list = undefined, briefCard, learnCard, silentMissing = false, detailed = false, fromFiveMin = false} = {}) => {
      const fallbackList = pendingList; pendingList = null;
      return openItem(it, {list: fromSearch ? null : (list !== undefined ? list : fallbackList), briefCard, learnCard, fromSearch, searchNav, silentMissing, detailed, fromFiveMin});
    },
    cancelSearchOpen: () => {
      if (searchOpenSeq !== openSeq) return;
      searchOpenSeq = null;
      openSeq++; navSeq++;
    },
    toast: (t, opts) => toast(t, opts),
    fetch: (u, o) => fetch(u, o),
    publicationId: () => meta?.publication_id,
    searchVersion: () => JSON.stringify([meta?.publication_id, meta?.built_at, meta?.blogger_revision]),
    resolveFavorite: findItem,
    resolveFavoriteState: findItemDetailed,
    openVaultItem: (favId) => openVaultItem(favId),
    onVaultCloseReader: () => clearVaultPrivateUI(),
    onFavoritesChange: () => { syncCardFavs(); if (articleOpen) syncArtFav(); syncWorkbenchUnread(); },
    showChannels: () => showView('channels'),
    searchButton: null,
    canOpenSearch: () => (!articleOpen || (isWideWorkbench() && !returnState?.search)) && !zoom.open && !$('#healthView').open && !$('#actSheet')?.classList.contains('on'),
    openBrief: (date, opts) => openBrief(date, opts),
    leaveBrief: (opts) => leaveBrief(opts),
    setBriefDateHash: (date) => {
      if (currentView() === 'brief') history.replaceState({brief: true, date: date || null}, '', briefHash(date));
    },
    getMeta: () => meta,
    openLearn: (opts) => openLearn(opts),
    leaveLearn: (opts) => leaveLearn(opts),
    canShowLearnEntry: () => canShowBriefLearnEntry(),
    onLearnExpired: () => onLearnExpired(),
    syncLearnEntries: () => syncLearnEntries(),
    entrySlot: () => null,   // 2026-12-10 阿欢：首页不再放「每日简报」横条，底栏「简报」入口保留
    hasLocalItem: (id) => items.has(id),
    localItem: (id) => items.get(id) || null,
    bloggerProfile: (ref) => lookupBloggerProfile(ref),
    loadBloggers: () => ensureBloggers(),
    fmtItemWhen: (item) => (L.fmtItemWhen ? L.fmtItemWhen(item, ctx.now) : L.fmtWhen(item?.published_at, ctx.now)),
    getFiveMinState: () => currentFiveMinRenderState(),
    ensureFiveMinIndex: (force = false) => ensureFiveMinIndex(force),
    handleFiveMinAction: (ev, opts) => handleFiveMinAction(ev, opts),
    goToView: (targetView) => { showView(targetView === 'blogger' ? 'blogger' : 'channels'); },
    getIdIndex: () => {
      const req = (idIndex ||= getJSON('id-index.json', false, FIND_TIMEOUT, false));
      return req.catch((err) => {
        if (idIndex === req) idIndex = null;
        throw err;
      });
    },
  };

  async function getJSON(path, fresh, timeoutMs, trackFind, raw = false) {
    const opts = fresh ? {cache: 'no-store'} : {};
    // timeoutMs：限时读（详情按 id 查完整条目用），超时就中止请求并报错，调用方处理失败
    const ctl = (timeoutMs || trackFind) && typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = ctl && timeoutMs ? setTimeout(() => ctl.abort(), timeoutMs) : null;
    if (ctl) {
      opts.signal = ctl.signal;
      if (trackFind) pendingFindCtls.add(ctl);
    }
    try {
      const res = await fetch(`${DATA}/${path}${fresh ? (path.includes('?') ? '&' : '?') + 't=' + Date.now() : ''}`, Object.keys(opts).length ? opts : undefined);
      if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
      return await (raw ? res.arrayBuffer() : res.json());
    } finally {
      if (timer) clearTimeout(timer);
      if (ctl && trackFind) pendingFindCtls.delete(ctl);
    }
  }
  function remember(list) {
    const visible = (list || []).filter(it => it && it.id && !L.display(it).held);
    visible.forEach(it => items.set(it.id, it));
    return visible;
  }
  function toast(t, opts = {}) {
    const el = $('#toast');
    if (!el) return;
    clearTimeout(toast._t);
    el.replaceChildren();
    const msg = document.createElement('span');
    msg.textContent = t;
    el.appendChild(msg);
    const hasAction = Boolean(opts && opts.actionLabel && typeof opts.onAction === 'function');
    el.classList.toggle('has-action', hasAction);
    if (hasAction) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'toast-undo';
      btn.textContent = opts.actionLabel;
      btn.addEventListener('click', ev => {
        ev.stopPropagation();
        clearTimeout(toast._t);
        el.classList.remove('on', 'has-action');
        opts.onAction();
      });
      el.appendChild(btn);
    }
    el.classList.add('on');
    const ms = Number(opts && opts.duration) > 0 ? Number(opts.duration) : 3200;
    toast._t = setTimeout(() => { el.classList.remove('on', 'has-action'); }, ms);
  }
  bindDiagLongPress(document.querySelector('#chBtn'), () => { const on = !diagOn(); diagSet(on); toast(on ? '诊断已打开（再长按左上角标题关闭）' : '诊断已关闭'); });
  bindDiagLongPress(document.querySelector('#chName'), () => { const on = !diagOn(); diagSet(on); toast(on ? '诊断已打开（再长按标题关闭）' : '诊断已关闭'); });
  function channels() { return (meta && meta.channels) || []; }
  function channelMetaOf(slug) { return channels().find(c => c.slug === slug) || null; }
  function channelGroups(slug) { return L.channelGroupsOf ? L.channelGroupsOf(channelMetaOf(slug)) : []; }
  function activeGroupOf(slug) {
    if (!slug) return '';
    return L.activeChannelGroup ? L.activeChannelGroup(channelMetaOf(slug), chGroup[slug] || '') : '';
  }
  function ensureGroupState(slug, groupId) {
    if (!chGroupState[slug]) chGroupState[slug] = {};
    if (!chGroupState[slug][groupId]) {
      const gMeta = channelGroups(slug).find(g => g.id === groupId);
      chGroupState[slug][groupId] = {
        list: [], seen: new Set(), page: 0, pages: gMeta?.pages || 1,
        total: gMeta?.count || 0, loading: false, error: null, stale: false, loaded: false,
      };
    }
    return chGroupState[slug][groupId];
  }
  function activeStreamOf(slug, group = activeGroupOf(slug)) {
    return group ? ensureGroupState(slug, group) : ch[slug];
  }
  function channelScrollKey(slug, group = activeGroupOf(slug)) {
    return group ? `ch:${slug}:g:${group}` : `ch:${slug}`;
  }

  /* ---------- v3.0 瑞士锐报双主题（浅 / 深 / 跟随系统，旧 sepia 自动映射为 light）+ 三栏工作台偏好 + 本机未读闭环 ---------- */
  const THEME_CYCLE = ['light', 'dark', 'system'];
  const THEME_LABELS = {light: '浅色', dark: '深色', system: '跟随系统'};
  const THEME_ICONS = {light: 'sun', dark: 'moon', system: 'system'};
  const DEFAULT_BLOGGER_PLATS = [
    {id: 'x', name: '推特'},
    {id: 'telegram', name: '电报'},
    {id: 'weibo', name: '微博'},
    {id: 'jike', name: '即刻'},
    {id: 'wechat', name: '公众号'},
    {id: 'youtube', name: '油管'},
    {id: 'blog', name: '博客'},
  ];
  function isPhoneLandscape() {
    return Boolean(window.matchMedia && matchMedia('(orientation: landscape) and (max-height: 520px)').matches);
  }
  function isTouchDevice() {
    const coarse = Boolean(window.matchMedia && (matchMedia('(pointer: coarse)').matches || matchMedia('(hover: none)').matches));
    const fine = Boolean(window.matchMedia && matchMedia('(hover: hover) and (pointer: fine)').matches);
    return coarse || (!fine && typeof navigator !== 'undefined' && navigator.maxTouchPoints > 0);
  }
  function isWideWorkbench() { return window.innerWidth >= 768 || isPhoneLandscape(); }
  function isDesktopWorkbench() { return window.innerWidth >= 1024 && !isPhoneLandscape(); }
  const LINE_HEIGHT_MAP = {compact: '1.6', normal: '1.85', loose: '2.05'};
  const COL_WIDTH_MAP = {narrow: '580px', normal: '680px', wide: '780px'};
  const loadedReader = L.loadReaderPrefs();
  let hasStoredTheme = Boolean(loadedReader.hasExplicitTheme);
  let readerPrefs = loadedReader.prefs;
  if (!hasStoredTheme) {
    try {
      const legacyFont = localStorage.getItem('rebang-v11-font');
      if (legacyFont) readerPrefs = L.sanitizeReaderPrefs({...readerPrefs, fontSize: Number(legacyFont)});
    } catch (e) { /* 隐私模式 */ }
  }
  let wbPrefs = L.loadWorkbenchPrefs();
  function themeMode() {
    if (!hasStoredTheme) {
      const explicit = document.documentElement.dataset.theme;
      if (explicit === 'light' || explicit === 'dark') return explicit;
      return 'system';
    }
    return THEME_CYCLE.includes(readerPrefs.theme) ? readerPrefs.theme : 'light';
  }
  function effectiveTheme() {
    const explicit = document.documentElement.dataset.theme;
    if (explicit === 'light' || explicit === 'dark') return explicit;
    if (hasStoredTheme && (readerPrefs.theme === 'light' || readerPrefs.theme === 'dark')) return readerPrefs.theme;
    if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) return 'dark';
    return 'light';
  }
  function syncThemeButtons() {
    const curMode = hasStoredTheme ? themeMode() : effectiveTheme();
    const next = THEME_CYCLE[(THEME_CYCLE.indexOf(curMode) + 1) % THEME_CYCLE.length];
    const ico = L.icon(THEME_ICONS[curMode] || 'moon');
    const label = `当前主题：${THEME_LABELS[curMode]}，点击切换至${THEME_LABELS[next]}`;
    ['#btnTheme', '#btnThemeMob'].forEach(sel => {
      const btn = $(sel);
      if (!btn) return;
      btn.innerHTML = ico;
      btn.setAttribute('aria-label', label);
      btn.setAttribute('title', label);
      btn.dataset.themeCurrent = curMode;
    });
  }
  function applyReaderPrefs(prefs, {explicitTheme = hasStoredTheme} = {}) {
    readerPrefs = L.sanitizeReaderPrefs(prefs);
    const de = document.documentElement;
    if (explicitTheme) {
      hasStoredTheme = true;
      if (readerPrefs.theme === 'system') delete de.dataset.theme;
      else de.dataset.theme = readerPrefs.theme;
    }
    de.style.setProperty('--reader-font', `var(--font-${readerPrefs.font})`);
    de.style.setProperty('--reader-size', `${readerPrefs.fontSize}px`);
    de.style.setProperty('--rfs', `${readerPrefs.fontSize}px`);
    de.style.setProperty('--reader-lh', LINE_HEIGHT_MAP[readerPrefs.lineHeight] || '1.85');
    de.style.setProperty('--reader-maxw', COL_WIDTH_MAP[readerPrefs.colWidth] || '680px');
    syncThemeButtons();
    syncAaPanel();
  }
  function cycleTheme() {
    const cur = hasStoredTheme ? themeMode() : effectiveTheme();
    const next = THEME_CYCLE[(THEME_CYCLE.indexOf(cur) + 1) % THEME_CYCLE.length];
    hasStoredTheme = true;
    applyReaderPrefs({...readerPrefs, theme: next}, {explicitTheme: true});
    L.saveReaderPrefs(readerPrefs);
    toast(`已切换至${THEME_LABELS[next]}主题`);
  }
  if (window.matchMedia) {
    const darkMq = matchMedia('(prefers-color-scheme: dark)');
    if (typeof darkMq.addEventListener === 'function') {
      darkMq.addEventListener('change', () => {
        if (!document.documentElement.dataset.theme) { syncThemeButtons(); syncAaPanel(); }
      });
    }
  }
  /* ---------- v2 PR-2：书页级 Aa 排版面板、更多菜单、沉浸阅读与右栏今日导读 ---------- */
  let aaOpen = false, aaOpener = null;
  let moreMenuOpen = false, moreMenuOpener = null;
  let guideBriefIndex = null, guideBriefDoc = null, guideBriefLoading = false;
  function syncAaPanel() {
    const pop = $('#aaPopover');
    if (!pop) return;
    const curTheme = hasStoredTheme ? themeMode() : effectiveTheme();
    $$('[data-aa-theme]', pop).forEach(b => {
      const on = b.dataset.aaTheme === curTheme;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', String(on));
    });
    $$('[data-aa-font]', pop).forEach(b => {
      const on = b.dataset.aaFont === readerPrefs.font;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', String(on));
    });
    const valEl = $('#aaFontVal');
    if (valEl) valEl.textContent = String(readerPrefs.fontSize);
    const decBtn = $('#aaFontDec');
    if (decBtn) decBtn.disabled = readerPrefs.fontSize <= L.READER_FONT_SIZE_MIN;
    const incBtn = $('#aaFontInc');
    if (incBtn) incBtn.disabled = readerPrefs.fontSize >= L.READER_FONT_SIZE_MAX;
    $$('[data-aa-lh]', pop).forEach(b => {
      const on = b.dataset.aaLh === readerPrefs.lineHeight;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', String(on));
    });
    $$('[data-aa-width]', pop).forEach(b => {
      const on = b.dataset.aaWidth === readerPrefs.colWidth;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', String(on));
    });
  }
  function openAaPanel(opener) {
    closeArtMoreMenu({restoreFocus: false});
    closeToc({restoreFocus: false});
    if ($('#actSheet')?.classList.contains('on')) closeSheet({restoreFocus: false});
    if ($('#cardMenu')?.classList.contains('on')) closeMenu({restoreFocus: false});
    const pop = $('#aaPopover');
    if (!pop) return;
    if (!aaOpen) aaOpener = opener || document.activeElement;
    aaOpen = true;
    syncAaPanel();
    pop.hidden = false;
    pop.classList.add('on');
    const scrim = $('#aaScrim');
    if (scrim) scrim.hidden = isWideWorkbench();
    syncModalScrollLock();
    ['#btnArtAa', '#dFont'].forEach(sel => {
      const b = $(sel);
      if (b) { b.setAttribute('aria-expanded', 'true'); b.classList.add('on'); }
    });
  }
  function closeAaPanel(opts = {}) {
    if (!aaOpen) return;
    aaOpen = false;
    const pop = $('#aaPopover');
    if (pop) { pop.hidden = true; pop.classList.remove('on'); }
    const scrim = $('#aaScrim');
    if (scrim) scrim.hidden = true;
    syncModalScrollLock();
    ['#btnArtAa', '#dFont'].forEach(sel => {
      const b = $(sel);
      if (b) { b.setAttribute('aria-expanded', 'false'); b.classList.remove('on'); }
    });
    const back = aaOpener;
    aaOpener = null;
    if (opts.restoreFocus) restoreFocus(back);
  }
  function toggleAaPanel(opener) {
    if (aaOpen) closeAaPanel({restoreFocus: true});
    else openAaPanel(opener);
  }
  function updateReaderPref(patch, opts = {}) {
    const next = L.sanitizeReaderPrefs({...readerPrefs, ...patch});
    const explicitTheme = opts.explicitTheme !== undefined ? opts.explicitTheme : (hasStoredTheme || Boolean(patch && patch.theme));
    applyReaderPrefs(next, {explicitTheme});
    L.saveReaderPrefs(readerPrefs);
    try {
      if (readerPrefs.fontSize === L.DEFAULT_READER_PREFS.fontSize) localStorage.removeItem('rebang-v11-font');
      else localStorage.setItem('rebang-v11-font', String(readerPrefs.fontSize));
    } catch (e) { /* 隐私模式 */ }
    if (tocState && tocState.entries && tocState.entries.length) updateTocActive(false);
  }
  function resetReaderPrefs() {
    hasStoredTheme = true;
    applyReaderPrefs(L.DEFAULT_READER_PREFS, {explicitTheme: true});
    L.saveReaderPrefs(readerPrefs);
    try { localStorage.removeItem('rebang-v11-font'); } catch (e) { /* 隐私模式 */ }
    if (tocState && tocState.entries && tocState.entries.length) updateTocActive(false);
    toast('已恢复默认阅读设置');
  }
  function isImmersive() { return Boolean($('#app')?.classList.contains('is-immersive')); }
  function setImmersive(on, {silent = false} = {}) {
    const app = $('#app');
    if (!app) return;
    const next = Boolean(on) && articleOpen && isWideWorkbench();
    const prev = app.classList.contains('is-immersive');
    app.classList.toggle('is-immersive', next);
    const exitBtn = $('#btnExitImmersive');
    if (exitBtn) exitBtn.hidden = !next;
    if (next && !prev && !silent) toast('已进入沉浸阅读（按 I 或 Esc 退出）');
  }
  function toggleImmersive() {
    if (!articleOpen || !isWideWorkbench()) return;
    setImmersive(!isImmersive());
  }
  async function copyFullArticle(it) {
    if (!it) return;
    const fullText = L.formatArticlePlainText(it);
    if (!fullText) {
      toast('这篇文章暂无可复制的正文内容。');
      return;
    }
    const ok = await copyText(fullText);
    toast(ok ? '已复制全文。' : '当前浏览器限制自动复制，请长按正文或打开原网页手动复制。');
  }
  function openShortcutsSheet(opener) {
    openSheet(`<div class="sh-title drawer-head"><div class="drawer-head-l"><span>快捷键速查</span></div><button type="button" class="drawer-close" data-act="x" aria-label="关闭快捷键速查">${L.icon('close')}</button></div>
      <div class="shortcuts-body">
        <div class="sc-row"><span>下一篇</span><span class="sc-keys"><kbd>J</kbd><kbd>→</kbd></span></div>
        <div class="sc-row"><span>上一篇</span><span class="sc-keys"><kbd>K</kbd><kbd>←</kbd></span></div>
        <div class="sc-row"><span>收藏 / 取消收藏</span><span class="sc-keys"><kbd>S</kbd></span></div>
        <div class="sc-row"><span>沉浸阅读</span><span class="sc-keys"><kbd>I</kbd></span></div>
        <div class="sc-row"><span>搜索文章</span><span class="sc-keys"><kbd>⌘</kbd><kbd>K</kbd></span></div>
        <div class="sc-row"><span>逐层关闭浮层 / 退出</span><span class="sc-keys"><kbd>Esc</kbd></span></div>
      </div>`, {label: '快捷键速查', opener});
  }
  function openArtMoreMenu(it, opener) {
    closeAaPanel({restoreFocus: false});
    closeToc({restoreFocus: false});
    const menu = $('#artMoreMenu');
    if (!menu || !it) return;
    if (!moreMenuOpen) moreMenuOpener = opener || document.activeElement;
    const safeUrl = L.safeHttpUrl(it.url);
    const immOn = isImmersive();
    const showCmt = hasComments(it);
    menu.innerHTML = [
      `<button type="button" class="art-more-item" role="menuitem" data-more-act="copy-full">${L.icon('copy')}<span>复制全文</span></button>`,
      `<button type="button" class="art-more-item" role="menuitem" data-more-act="immersive">${L.icon(immOn ? 'minimize' : 'maximize')}<span>${immOn ? '退出沉浸阅读' : '沉浸阅读'}</span><span class="more-kbd">I</span></button>`,
      `<button type="button" class="art-more-item" role="menuitem" data-more-act="shortcuts">${L.icon('keyboard')}<span>快捷键速查</span></button>`,
      '<div class="art-more-sep" role="separator"></div>',
      `<button type="button" class="art-more-item" role="menuitem" data-more-act="share">${L.icon('share')}<span>分享</span></button>`,
      showCmt ? `<button type="button" class="art-more-item" role="menuitem" data-more-act="comments">${L.icon('comment')}<span>评论</span></button>` : '',
      `<button type="button" class="art-more-item" role="menuitem" data-more-act="copy">${L.icon('ulink')}<span>复制链接</span></button>`,
      safeUrl ? `<button type="button" class="art-more-item" role="menuitem" data-more-act="open">${L.icon('link')}<span>打开原网页</span></button>` : '',
    ].join('');
    moreMenuOpen = true;
    menu.hidden = false;
    menu.classList.add('on');
    const btn = $('#btnArtMore');
    if (btn) btn.setAttribute('aria-expanded', 'true');
  }
  function closeArtMoreMenu(opts = {}) {
    if (!moreMenuOpen) return;
    moreMenuOpen = false;
    const menu = $('#artMoreMenu');
    if (menu) { menu.hidden = true; menu.classList.remove('on'); }
    const btn = $('#btnArtMore');
    if (btn) btn.setAttribute('aria-expanded', 'false');
    const back = moreMenuOpener;
    moreMenuOpener = null;
    if (opts.restoreFocus) restoreFocus(back);
  }
  function toggleArtMoreMenu(it, opener) {
    if (!isWideWorkbench()) { openArtMore(it); return; }
    if (moreMenuOpen) closeArtMoreMenu({restoreFocus: true});
    else openArtMoreMenu(it, opener);
  }
  const origPayloadCache = new Map();
  let origLoadSeq = 0;
  let origInFlight = null;
  let articleOrigOpen = false;
  let zhScrollTopBeforeOrig = null;

  function resetArticleOrigState() {
    origLoadSeq++;
    origInFlight = null;
    articleOrigOpen = false;
    zhScrollTopBeforeOrig = null;
    $('#articleBody')?.classList.remove('is-orig-mode');
  }
  function clearOrigNotice(body) {
    if (!body) return;
    const el = body.querySelector('[data-art-orig-notice]');
    if (el) { el.hidden = true; el.textContent = ''; el.removeAttribute('data-state'); }
  }
  function showOrigNotice(body, message, opts = {}) {
    if (!body || !message) return;
    let el = body.querySelector('[data-art-orig-notice]');
    if (!el) {
      el = document.createElement('p');
      el.className = 'art-orig-notice';
      el.setAttribute('data-art-orig-notice', '1');
      el.setAttribute('role', 'status');
      el.setAttribute('aria-live', 'polite');
      const box = body.querySelector('[data-art-orig-box], [data-orig-box]');
      if (box && box.parentNode) box.parentNode.insertBefore(el, box);
      else body.prepend(el);
    }
    el.dataset.state = opts.loading ? 'loading' : opts.error ? 'error' : 'info';
    el.textContent = message;
    el.hidden = false;
  }
  function renderOrigModelIntoBox(box, model) {
    const frag = document.createDocumentFragment();
    const kicker = document.createElement('div');
    kicker.className = 'orig-kicker';
    kicker.textContent = '原文';
    frag.appendChild(kicker);
    if (model.title) {
      const h = document.createElement('h4');
      h.className = 'orig-title';
      h.textContent = model.title;
      frag.appendChild(h);
    }
    if (model.summary) {
      const s = document.createElement('p');
      s.className = 'orig-summary';
      s.textContent = model.summary;
      frag.appendChild(s);
    }
    if (model.mode === 'texts' && Array.isArray(model.blocks)) {
      const wrap = document.createElement('div');
      wrap.className = 'art-blocks orig-blocks';
      for (const b of model.blocks) {
        if (!b) continue;
        const hasSlot = Number.isInteger(b.slot) && b.slot >= 0;
        if (b.type === 'p') {
          const el = document.createElement('p');
          el.className = 'b-p';
          if (hasSlot) el.setAttribute('data-orig-slot', String(b.slot));
          el.textContent = b.text;
          wrap.appendChild(el);
        } else if (b.type === 'h') {
          const lvl = Math.min(6, Math.max(2, Number.isInteger(b.level) ? b.level : 2));
          const el = document.createElement(`h${lvl}`);
          el.className = `b-h l${lvl}`;
          if (hasSlot) el.setAttribute('data-orig-slot', String(b.slot));
          el.textContent = b.text;
          wrap.appendChild(el);
        } else if (b.type === 'quote') {
          const el = document.createElement('blockquote');
          el.className = 'b-q';
          if (hasSlot) el.setAttribute('data-orig-slot', String(b.slot));
          el.textContent = b.text;
          wrap.appendChild(el);
        } else if (b.type === 'pre') {
          const codeWrap = document.createElement('div');
          codeWrap.className = 'b-code';
          codeWrap.setAttribute('data-code-block', '');
          if (hasSlot) codeWrap.setAttribute('data-orig-slot', String(b.slot));
          const head = document.createElement('div');
          head.className = 'b-code-head';
          const lang = L.normalizeCodeLang ? L.normalizeCodeLang(b.lang) : '';
          if (lang) {
            const langEl = document.createElement('span');
            langEl.className = 'b-code-lang';
            langEl.setAttribute('data-code-lang', lang);
            langEl.textContent = lang;
            head.appendChild(langEl);
          }
          const copyBtn = document.createElement('button');
          copyBtn.type = 'button';
          copyBtn.className = 'b-code-copy';
          copyBtn.setAttribute('data-copy-code', '');
          copyBtn.setAttribute('aria-label', lang ? `复制 ${lang} 代码` : '复制代码');
          copyBtn.innerHTML = `${L.icon('copy')}<span>复制</span>`;
          head.appendChild(copyBtn);
          codeWrap.appendChild(head);
          const preEl = document.createElement('pre');
          preEl.className = 'b-pre';
          if (lang) preEl.setAttribute('data-lang', lang);
          const codeEl = document.createElement('code');
          codeEl.textContent = b.text;
          preEl.appendChild(codeEl);
          codeWrap.appendChild(preEl);
          wrap.appendChild(codeWrap);
        } else if (b.type === 'hr') {
          const el = document.createElement('hr');
          el.className = 'b-hr';
          wrap.appendChild(el);
        } else if ((b.type === 'ul' || b.type === 'ol') && Array.isArray(b.items) && b.items.length) {
          const list = document.createElement(b.type);
          list.className = 'b-list';
          for (let j = 0; j < b.items.length; j++) {
            const li = document.createElement('li');
            if (hasSlot) li.setAttribute('data-orig-slot', String(b.slot + j));
            li.textContent = b.items[j];
            list.appendChild(li);
          }
          wrap.appendChild(list);
        }
      }
      frag.appendChild(wrap);
    } else if (model.mode === 'body' && Array.isArray(model.paragraphs)) {
      const wrap = document.createElement('div');
      wrap.className = 'orig-body';
      for (const para of model.paragraphs) {
        const p = document.createElement('p');
        p.textContent = para;
        wrap.appendChild(p);
      }
      frag.appendChild(wrap);
    } else if (model.mode === 'meta-only') {
      const note = document.createElement('p');
      note.className = 'orig-meta-note';
      note.textContent = model.note || '仅含原文标题/摘要';
      frag.appendChild(note);
    }
    box.replaceChildren(frag);
  }
  function syncTocForOrigMode(inOrig) {
    if (inOrig) {
      cancelTocJumpSettle();
      closeToc({restoreFocus: false});
    }
    const hasToc = tocState.entries.length > 0;
    const host = $('#artToc');
    const barBtn = $('#btnArtToc');
    if (host) host.hidden = !hasToc || inOrig;
    if (barBtn) barBtn.hidden = !hasToc || inOrig;
  }
  function captureZhOrigSlotAnchor(body) {
    if (!body || body.scrollTop <= 2 || body.clientHeight <= 0) return null;
    const mainBlocks = $$('[data-blocks]', body).find(el => !el.closest('.art-orig, .orig, .quote')) || null;
    if (!mainBlocks) return null;
    const nodes = $$('[data-orig-slot]', mainBlocks);
    if (!nodes.length) return null;
    const bodyR = body.getBoundingClientRect();
    const entries = [];
    for (const el of nodes) {
      const slot = Number(el.dataset.origSlot);
      if (!Number.isInteger(slot) || slot < 0) continue;
      const r = el.getBoundingClientRect();
      entries.push({slot, top: r.top, bottom: r.bottom, height: r.height});
    }
    return L.findFirstVisibleSlotAnchor(entries, bodyR.top);
  }
  function openOrigBox(body, box, inlineBtn) {
    let zhAnchor = null;
    if (!articleOrigOpen) {
      flushArticleReadPos({captureIfMoved: false});
      zhScrollTopBeforeOrig = body.scrollTop;
      zhAnchor = captureZhOrigSlotAnchor(body);
      articleOrigOpen = true;
    }
    body.classList.add('is-orig-mode');
    box.classList.add('on');
    if (inlineBtn) {
      inlineBtn.textContent = '返回中文';
      inlineBtn.setAttribute('aria-expanded', 'true');
      inlineBtn.removeAttribute('aria-busy');
    }
    syncLangToggleUI(true);
    syncTocForOrigMode(true);
    let targetScroll = 0;
    if (zhAnchor && Number.isInteger(zhAnchor.slot) && zhAnchor.slot >= 0) {
      const targetEl = box.querySelector(`.orig-blocks [data-orig-slot="${zhAnchor.slot}"]`);
      if (targetEl) {
        body.scrollTop = 0;
        const bodyR = body.getBoundingClientRect();
        const targetR = targetEl.getBoundingClientRect();
        const computed = L.calcOrigSlotScrollTop({
          scrollTop: body.scrollTop,
          bodyTop: bodyR.top,
          bodyHeight: body.clientHeight,
          targetTop: targetR.top,
          maxScroll: Math.max(0, body.scrollHeight - body.clientHeight),
          offsetPx: zhAnchor.offsetPx,
        });
        if (computed !== null) targetScroll = computed;
      }
    }
    body.scrollTop = targetScroll;
    $('#artBar')?.classList.toggle('solid', body.scrollTop > 60);
  }
  function failOrigLoad(body, message) {
    const box = body && body.querySelector('[data-art-orig-box], [data-orig-box]');
    const inlineBtn = body && body.querySelector('[data-art-orig], [data-orig]');
    if (body) body.classList.remove('is-orig-mode');
    if (box) box.classList.remove('on');
    if (inlineBtn) {
      inlineBtn.textContent = '看原文';
      inlineBtn.setAttribute('aria-expanded', 'false');
      inlineBtn.removeAttribute('aria-busy');
    }
    articleOrigOpen = false;
    zhScrollTopBeforeOrig = null;
    syncLangToggleUI(false);
    syncTocForOrigMode(false);
    showOrigNotice(body, message, {error: true});
  }
  function syncLangToggleUI(showOrig) {
    const wrap = $('#artLangToggle');
    if (!wrap) return;
    $$('[data-lang-mode]', wrap).forEach(b => {
      const on = (showOrig && b.dataset.langMode === 'orig') || (!showOrig && b.dataset.langMode === 'zh');
      b.classList.toggle('on', on);
      b.setAttribute('aria-pressed', String(on));
    });
  }
  async function setArticleLangMode(mode) {
    const showOrig = mode === 'orig';
    const body = $('#articleBody');
    if (!body) return;
    const box = body.querySelector('[data-art-orig-box], [data-orig-box]');
    const inlineBtn = body.querySelector('[data-art-orig], [data-orig]');
    if (!showOrig) {
      origLoadSeq++;
      origInFlight = null;
      clearOrigNotice(body);
      body.classList.remove('is-orig-mode');
      if (box) box.classList.remove('on');
      if (inlineBtn) {
        inlineBtn.textContent = '看原文';
        inlineBtn.setAttribute('aria-expanded', 'false');
        inlineBtn.removeAttribute('aria-busy');
      }
      if (articleOrigOpen) {
        const lpDelta = zhScrollTopBeforeOrig !== null && zhScrollTopBeforeOrig > 0 && window.RebangLongformPoints
          ? window.RebangLongformPoints.measurePendingOrigCompensation(body)
          : (window.RebangLongformPoints ? (window.RebangLongformPoints.measurePendingOrigCompensation(body), 0) : 0);
        if (zhScrollTopBeforeOrig !== null) {
          const maxScroll = Math.max(0, body.scrollHeight - body.clientHeight);
          body.scrollTop = Math.min(maxScroll, Math.max(0, Math.round(zhScrollTopBeforeOrig + lpDelta)));
          readPosState.capturedScrollTop = body.scrollTop;
          readPosState.restoredGuardTop = body.scrollTop;
          $('#artBar').classList.toggle('solid', body.scrollTop > 60);
          updateTocActive(false);
        }
        zhScrollTopBeforeOrig = null;
        articleOrigOpen = false;
      }
      syncLangToggleUI(false);
      syncTocForOrigMode(false);
      return;
    }
    if (!articleOpen || !artItem || !box) {
      syncLangToggleUI(false);
      return;
    }
    if (box.classList.contains('on')) {
      syncLangToggleUI(true);
      return;
    }
    const origRef = box.dataset.origRef || '';
    if (!origRef) {
      clearOrigNotice(body);
      openOrigBox(body, box, inlineBtn);
      return;
    }
    if (!L.validOrigRef(origRef)) {
      failOrigLoad(body, '原文数据暂不可用，可点右上角打开原网页。');
      return;
    }
    if (box.dataset.origLoaded === origRef) {
      clearOrigNotice(body);
      openOrigBox(body, box, inlineBtn);
      return;
    }
    if (origPayloadCache.has(origRef)) {
      const model = L.buildOrigRenderModel(origPayloadCache.get(origRef), artItem, L.display(artItem));
      if (!model.ok) {
        failOrigLoad(body, model.reason === 'mismatch'
          ? '原文版式暂不匹配，可点右上角打开原网页。'
          : '原文数据暂不可用，可点右上角打开原网页。');
        return;
      }
      clearOrigNotice(body);
      renderOrigModelIntoBox(box, model);
      box.dataset.origLoaded = origRef;
      openOrigBox(body, box, inlineBtn);
      return;
    }
    if (origInFlight && origInFlight.gen === articleGen && origInFlight.ref === origRef) return;
    const seq = ++origLoadSeq;
    const gen = articleGen;
    const targetItem = artItem;
    origInFlight = {gen, ref: origRef, seq};
    if (inlineBtn) {
      inlineBtn.textContent = '加载原文…';
      inlineBtn.setAttribute('aria-busy', 'true');
    }
    showOrigNotice(body, '正在加载原文…', {loading: true});
    let data;
    try {
      data = await getJSON(`orig/${origRef}.json`, false, FIND_TIMEOUT);
    } catch (e) {
      if (seq !== origLoadSeq || gen !== articleGen || !articleOpen || artItem !== targetItem) return;
      origInFlight = null;
      failOrigLoad(body, '原文暂时加载失败，可点右上角打开原网页。');
      return;
    }
    if (seq !== origLoadSeq || gen !== articleGen || !articleOpen || artItem !== targetItem) return;
    origInFlight = null;
    const model = L.buildOrigRenderModel(data, targetItem, L.display(targetItem));
    if (!model.ok) {
      failOrigLoad(body, model.reason === 'mismatch'
        ? '原文版式暂不匹配，可点右上角打开原网页。'
        : '原文数据暂不可用，可点右上角打开原网页。');
      return;
    }
    if (origPayloadCache.size >= 200) origPayloadCache.delete(origPayloadCache.keys().next().value);
    origPayloadCache.set(origRef, data);
    clearOrigNotice(body);
    renderOrigModelIntoBox(box, model);
    box.dataset.origLoaded = origRef;
    openOrigBox(body, box, inlineBtn);
  }
  async function ensureCrossMentions(fresh = false) {
    const CM = window.RebangCrossMentions;
    if (!CM || !meta) return null;
    if (meta.cross_mentions_count === 0) return null;
    if (!fresh && crossMentionsDoc && crossMentionsDoc.publication_id === meta.publication_id
        && crossMentionsDoc.blogger_revision === meta.blogger_revision) {
      return crossMentionsDoc;
    }
    if (crossMentionsReq && !fresh) return crossMentionsReq;
    const epoch = dataEpoch;
    const req = (async () => {
      try {
        const doc = await getJSON('cross-mentions.json', fresh);
        if (epoch !== dataEpoch) return null;
        if (doc && doc.schema === CM.SCHEMA
            && (!meta?.publication_id || !doc.publication_id || doc.publication_id === meta.publication_id)
            && (!meta?.blogger_revision || !doc.blogger_revision || doc.blogger_revision === meta.blogger_revision)) {
          crossMentionsDoc = doc;
          return doc;
        }
      } catch (e) { /* 离线缺省安全降级 */ }
      return null;
    })();
    crossMentionsReq = req;
    try { return await req; } finally { if (crossMentionsReq === req) crossMentionsReq = null; }
  }
  async function ensureLongformPoints(fresh = false) {
    const LP = window.RebangLongformPoints;
    if (!LP || !meta) return null;
    if (!fresh && longformPointsFailed) return null;
    if (!fresh && longformPointsDoc && LP.isValidDoc(longformPointsDoc, meta)) {
      return longformPointsDoc;
    }
    if (longformPointsReq && !fresh) return longformPointsReq;
    const epoch = dataEpoch;
    const req = (async () => {
      try {
        const doc = await getJSON('longform-points.json', fresh);
        if (epoch !== dataEpoch) return null;
        if (LP.isValidDoc(doc, meta)) {
          longformPointsDoc = doc;
          longformPointsFailed = false;
          return doc;
        }
        longformPointsFailed = true;
      } catch (e) {
        if (epoch === dataEpoch) longformPointsFailed = true;
      }
      return null;
    })();
    longformPointsReq = req;
    try { return await req; } finally { if (longformPointsReq === req) longformPointsReq = null; }
  }
  async function mountArticleLongformPoints(it, gen) {
    const LP = window.RebangLongformPoints;
    const body = $('#articleBody');
    if (!LP || !body || !it || !it.id) return;
    if (!LP.hasLongformPoints(meta, it.id)) return;
    const doc = await ensureLongformPoints(false);
    if (gen !== articleGen || !articleOpen || articleId !== it.id) return;
    const entry = LP.getEntryForItem(doc, it.id);
    if (!entry) return;
    LP.mountIntoArticle(body, entry, {
      barEl: $('#artBar'),
      inOrigMode: Boolean(articleOrigOpen || body.classList.contains('is-orig-mode')),
      calcOrigSlotScrollTop: L.calcOrigSlotScrollTop,
      reduceMotion: REDUCE.matches,
      onScrollCompensated: (nextTop) => {
        readPosState.capturedScrollTop = nextTop;
        readPosState.restoredGuardTop = nextTop;
        $('#artBar')?.classList.toggle('solid', nextTop > 60);
        updateTocActive(false);
      },
      onJump: () => {
        $('#artBar')?.classList.toggle('solid', body.scrollTop > 60);
        updateTocActive(false);
      },
    });
  }
  async function mountArticleCrossMentions(it, gen, {expanded = false, restoreScrollTop = null} = {}) {
    const CM = window.RebangCrossMentions;
    const host = $('#artCrossMentions');
    if (!CM || !host || !it || !it.id) return;
    const doc = await ensureCrossMentions(false);
    if (gen !== articleGen || !articleOpen || articleId !== it.id) return;
    const entry = doc && doc.by_id ? doc.by_id[it.id] : null;
    CM.renderInto(host, entry, {
      expanded,
      channelName: (slug) => L.channelName(slug),
      fmtWhen: (t) => L.fmtWhen(t, ctx.now),
      onSelect: (targetId) => {
        openItem(targetId, {pushReturnStack: true, fromCrossMention: true, list: null});
      },
    });
    const QW = window.RebangQuickWatch;
    if (QW && entry && Array.isArray(entry.tokens) && entry.tokens.length) {
      const box = host.querySelector('.cm-box');
      const toggle = host.querySelector('[data-cm-toggle]');
      const oldToks = toggle ? toggle.querySelector('.cm-toks') : null;
      if (oldToks) oldToks.remove();
      const paintCmWatchBar = () => {
        if (!box || !toggle) return;
        const prev = box.querySelector('[data-cm-watch-bar]');
        if (prev) prev.remove();
        const watched = new Set(QW.loadWatchTopics().map(t => t.id));
        const barHtml = QW.watchCrossMentionsBarHTML(entry.tokens, watched);
        if (barHtml) toggle.insertAdjacentHTML('afterend', barHtml);
      };
      paintCmWatchBar();
      host.addEventListener('click', (ev) => {
        const btn = ev.target && ev.target.closest ? ev.target.closest('[data-watch-token]') : null;
        if (!btn) return;
        const tok = btn.getAttribute('data-watch-token');
        if (!tok) return;
        const id = QW.topicKey(tok, '');
        if (QW.hasWatchTopic(tok, '')) {
          const res = QW.removeWatchTopic(id);
          if (!res.ok) { toast('没有保存成功'); return; }
          toast(`已移出关注单：${tok}`);
        } else {
          const idxState = mounted.search?.getIndexState?.();
          const res = QW.addWatchTopic(tok, {
            scope: '',
            entries: idxState && idxState.loaded ? idxState.entries : null,
            now: ctx.now,
            currentItemId: it.id || '',
          });
          if (!res.ok) {
            toast(res.reason === 'limit' ? `关注单已满（最多 ${QW.WATCH_MAX_TOPICS} 个）` : '没有保存成功');
            return;
          }
          toast(`已加入关注单：${tok}`);
        }
        paintCmWatchBar();
        mounted.search?.syncRecent?.();
      });
    }
    if (typeof restoreScrollTop === 'number' && Number.isFinite(restoreScrollTop)) {
      const body = $('#articleBody');
      if (body) {
        const targetTop = Math.max(0, Math.round(restoreScrollTop));
        body.scrollTop = targetTop;
        $('#artBar').classList.toggle('solid', targetTop > 60);
      }
    }
  }
  let ccCtrl = null;
  function getContextCompare() {
    const CC = window.RebangContextCompare;
    if (!CC || typeof CC.createController !== 'function') return null;
    if (!ccCtrl) {
      ccCtrl = CC.createController({
        getArticleView: () => $('#articleView'),
        getContextHost: () => $('#artContextPanel'),
        getCompareHost: () => $('#artCompareView'),
        getTriggerButton: () => $('#btnArtContext'),
        getEpoch: () => dataEpoch,
        now: () => ctx.now,
        toast,
        getSearchIndexState: () => qwCurrentIndexState(),
        ensureSearchIndex: async () => {
          if (mounted.search && typeof mounted.search.ensureIndex === 'function') {
            await mounted.search.ensureIndex();
            return;
          }
          await ensureFiveMinIndex(false);
        },
        getCachedBriefIndex: async () => {
          if (guideBriefIndex) return guideBriefIndex;
          if (mounted.brief?.ready) {
            try { return (await mounted.brief.ready) || null; } catch (e) { return null; }
          }
          return mounted.brief?.getIndex?.() || null;
        },
        skipBriefFetchWhenCachedNull: true,
        getCachedBriefDoc: () => guideBriefDoc || null,
        fetchJSON: (relPath) => getJSON(relPath, false, 8000, false),
        findItemDetailed: (id) => findItemDetailed(id),
        openItem: (id, opts) => openItem(id, opts),
        openBrief: (date) => {
          if (articleOpen) closeArticle({skipRestore: true, replaceHash: true});
          openBrief(date);
        },
        onWatchChanged: () => { mounted.search?.syncRecent?.(); },
      });
      ccCtrl.bindHosts();
    }
    return ccCtrl;
  }
  async function loadGuideBrief(fresh = false) {
    if (guideBriefLoading && !fresh) return;
    guideBriefLoading = true;
    ensureCrossMentions(fresh);
    try {
      let idx = null;
      if (!fresh && mounted.brief?.ready) {
        try { idx = await mounted.brief.ready; } catch (e) { idx = null; }
      }
      if (!idx) {
        try { idx = await getJSON('brief/index.json', fresh); } catch (e) { idx = null; }
      }
      guideBriefIndex = idx && idx.schema === 'rebang.brief-index/1' ? idx : null;
      const targetDate = guideBriefIndex && guideBriefIndex.latest_date && (!guideBriefIndex.today || guideBriefIndex.latest_date === guideBriefIndex.today)
        ? guideBriefIndex.latest_date : null;
      if (targetDate) {
        try {
          const doc = await getJSON(`brief/${targetDate}.json`, fresh);
          guideBriefDoc = doc && doc.schema === 'rebang.brief/1' ? doc : null;
        } catch (e) {
          guideBriefDoc = null;
        }
      } else {
        guideBriefDoc = null;
      }
    } finally {
      guideBriefLoading = false;
      renderReaderGuide();
      syncBriefSubViews();
    }
  }
  function syncSwissMasthead() {
    const metaEl = $('#sgChMeta');
    if (metaEl) {
      const upd = typeof meta?.built_at === 'string' && meta.built_at ? `站点更新 ${L.fmtRefreshed(meta.built_at)}` : '今日要闻';
      const n = channels().length || 5;
      metaEl.innerHTML = `${L.esc(upd)}<br>${n} 个频道`;
    }
  }
  function ensureQwBudget() {
    if (!qwBudgetLoaded) {
      qwBudgetLoaded = true;
      const QW = window.RebangQuickWatch;
      if (QW && typeof QW.loadFiveMinPrefs === 'function') qwBudget = QW.loadFiveMinPrefs().budget;
    }
    return qwBudget;
  }
  function qwCurrentIndexState() {
    const searchSt = mounted.search && typeof mounted.search.getIndexState === 'function'
      ? mounted.search.getIndexState()
      : null;
    if (searchSt && (searchSt.loading || searchSt.loaded || searchSt.loadFailed)) {
      return searchSt;
    }
    return {
      loading: qwLoading,
      loaded: Array.isArray(qwFallbackEntries),
      loadFailed: qwLoadFailed,
      entries: qwFallbackEntries || [],
    };
  }
  function syncQwPackReadFlags() {
    if (!qwPack || !Array.isArray(qwPack.items)) return;
    qwPack.items.forEach(item => { item.isRead = readSet.has(item.id); });
  }
  function currentBriefExcludeContext() {
    const Brief = window.RebangBrief;
    const bctx = mounted.brief && typeof mounted.brief.getBriefContext === 'function'
      ? mounted.brief.getBriefContext()
      : null;
    const doc = (bctx && bctx.doc) || guideBriefDoc || null;
    const excludeIds = Brief && typeof Brief.allBriefItems === 'function' && doc
      ? Brief.allBriefItems(doc).map(x => x.item_id).filter(Boolean)
      : [];
    const date = (bctx && bctx.date) || (doc && doc.date) || '';
    const loading = Boolean(bctx && bctx.loading);
    const loadError = Boolean(bctx && bctx.loadError);
    const isPastDate = Boolean(bctx && bctx.isPastDate);
    return {
      date,
      doc,
      loading,
      loadError,
      isPastDate,
      excludeIds,
      hasBriefContext: Boolean(doc),
      briefKey: `${date}|${loadError ? 'err' : 'ok'}|${excludeIds.join(',')}`,
    };
  }
  function rebuildQwPack() {
    const QW = window.RebangQuickWatch;
    if (!QW || !qwStarted) { qwPack = null; return null; }
    const st = qwCurrentIndexState();
    if (!st.loaded) { qwPack = null; return null; }
    const bctx = currentBriefExcludeContext();
    qwPack = QW.buildFiveMinPack(st.entries, {
      budget: ensureQwBudget(),
      readIds: readSet,
      excludeIds: bctx.excludeIds,
      batch: qwBatch,
    });
    qwPackVersion = ctx.searchVersion();
    qwPackBriefKey = bctx.briefKey;
    return qwPack;
  }
  function currentFiveMinRenderState() {
    const bctx = currentBriefExcludeContext();
    if (!qwStarted) {
      return {
        started: false,
        budget: ensureQwBudget(),
        loading: false,
        loadFailed: false,
        briefPending: false,
        briefUnavailable: Boolean(bctx.loadError),
        hasBriefContext: bctx.hasBriefContext,
        pack: null,
      };
    }
    const st = qwCurrentIndexState();
    if (st.loaded && !bctx.loading && (!qwPack || qwPackVersion !== ctx.searchVersion() || qwPackBriefKey !== bctx.briefKey)) {
      rebuildQwPack();
    } else {
      syncQwPackReadFlags();
    }
    return {
      started: true,
      budget: ensureQwBudget(),
      loading: Boolean(st.loading || qwLoading),
      loadFailed: Boolean(!st.loading && !st.loaded && (st.loadFailed || qwLoadFailed)),
      briefPending: Boolean(bctx.loading),
      briefUnavailable: Boolean(bctx.loadError),
      hasBriefContext: bctx.hasBriefContext,
      pack: qwPack,
    };
  }
  function syncBriefSubViews() {
    if (!mounted.brief || typeof mounted.brief.syncSubViews !== 'function') return;
    mounted.brief.syncSubViews();
  }
  async function ensureFiveMinIndex(force = false) {
    const QW = window.RebangQuickWatch;
    if (!QW) return;
    const epoch = dataEpoch;
    if (mounted.search && typeof mounted.search.ensureIndex === 'function') {
      const st = mounted.search.getIndexState ? mounted.search.getIndexState() : null;
      if (!force && st && st.loaded && qwPackVersion === ctx.searchVersion() && qwPackBriefKey === currentBriefExcludeContext().briefKey) {
        if (!qwPack) rebuildQwPack();
        syncBriefSubViews();
        return;
      }
      if (!force && st && st.loaded) {
        rebuildQwPack();
        syncBriefSubViews();
        return;
      }
      qwLoading = true;
      qwLoadFailed = false;
      syncBriefSubViews();
      try {
        await mounted.search.ensureIndex();
      } finally {
        if (epoch === dataEpoch) {
          qwLoading = false;
          const after = mounted.search.getIndexState ? mounted.search.getIndexState() : null;
          qwLoadFailed = Boolean(after && after.loadFailed);
          if (after && after.loaded) rebuildQwPack();
          syncBriefSubViews();
        }
      }
      return;
    }
    if (!force && Array.isArray(qwFallbackEntries)) {
      rebuildQwPack();
      syncBriefSubViews();
      return;
    }
    qwLoading = true;
    qwLoadFailed = false;
    syncBriefSubViews();
    try {
      const loaded = window.RebangSearch && typeof window.RebangSearch.loadIndex === 'function'
        ? await window.RebangSearch.loadIndex(ctx)
        : [];
      if (epoch !== dataEpoch) return;
      qwFallbackEntries = Array.isArray(loaded) ? loaded : [];
      qwLoadFailed = false;
      rebuildQwPack();
    } catch (e) {
      if (epoch === dataEpoch) qwLoadFailed = true;
    } finally {
      if (epoch === dataEpoch) {
        qwLoading = false;
        syncBriefSubViews();
      }
    }
  }
  async function handleFiveMinAction(ev, opts = {}) {
    const QW = window.RebangQuickWatch;
    if (!QW) return false;
    if (ev.target.closest('[data-qw-start]')) {
      qwStarted = true;
      qwBatch = 0;
      if (mounted.brief && typeof mounted.brief.waitCurrentDoc === 'function') {
        try { await mounted.brief.waitCurrentDoc(); } catch (e) { /* 降级继续 */ }
      }
      await ensureFiveMinIndex(false);
      return true;
    }
    const budgetBtn = ev.target.closest('[data-qw-budget]');
    if (budgetBtn) {
      const nextBudget = QW.sanitizeBudget(budgetBtn.dataset.qwBudget);
      if (nextBudget !== ensureQwBudget()) {
        qwBudget = nextBudget;
        qwBatch = 0;
        const saved = QW.saveFiveMinPrefs(nextBudget);
        if (!saved.ok) toast('没有保存成功');
        if (qwStarted) rebuildQwPack();
        syncBriefSubViews();
      }
      return true;
    }
    if (ev.target.closest('[data-qw-shuffle]')) {
      if (!qwStarted) return true;
      qwBatch += 1;
      rebuildQwPack();
      syncBriefSubViews();
      return true;
    }
    if (ev.target.closest('[data-qw-retry]')) {
      qwStarted = true;
      await ensureFiveMinIndex(true);
      return true;
    }
    const itemBtn = ev.target.closest('[data-qw-item-id]');
    if (itemBtn) {
      const id = itemBtn.dataset.qwItemId;
      if (!id) return true;
      const packIds = qwPack && Array.isArray(qwPack.items) ? qwPack.items.map(x => x.id).filter(Boolean) : [];
      await openItem(id, {list: packIds.length > 1 ? packIds : null, fromFiveMin: true, briefCard: opts.briefCard || undefined});
      return true;
    }
    return false;
  }
  function bloggerViewTotal(curItems) {
    const loaded = Array.isArray(curItems) ? curItems.length : 0;
    if (person) {
      const accTotal = Number(blFeed?.account?.total);
      return Number.isInteger(accTotal) && accTotal > loaded ? accTotal : loaded;
    }
    if (plat === 'all' && blRhythm === 'read' && Number.isInteger(bloggers?.rhythm_read?.total)) {
      return Math.max(loaded, bloggers.rhythm_read.total);
    }
    const metaTotal = bloggerPlatformUnreadStats(plat).total;
    return Math.max(loaded, metaTotal);
  }
  function renderReaderGuide() {
    const emptyEl = $('#readerEmpty');
    if (!emptyEl) return;
    const v = currentView();
    const phoneLand = isPhoneLandscape();
    emptyEl.dataset.emptyMode = v === 'blogger' ? 'blogger' : 'channels';
    emptyEl.dataset.phoneLandscape = phoneLand ? '1' : '0';
    const curItems = currentViewItems();
    const titleEl = $('#readerEmptyTitle');
    const descEl = $('#readerEmptyDesc');
    const startBtn = $('#btnStartReading');
    const goBriefBtn = $('#btnGoBrief');
    if (v === 'blogger') {
      if (titleEl) titleEl.textContent = '挑选一篇开始阅读';
      if (descEl) descEl.textContent = '短帖点击即可原地展开全文与评论，长文与视频会在这里打开。';
    } else {
      const greet = L.readerGreeting(ctx.now);
      if (titleEl) titleEl.textContent = greet.heading;
      if (descEl) descEl.textContent = '点击中栏任意条目，正文会在这里排成清爽书页；左侧滚动位置保持不断流。';
    }
    if (startBtn) startBtn.hidden = phoneLand || curItems.length === 0;
    if (goBriefBtn) goBriefBtn.hidden = phoneLand;
  }
  function applyWorkbenchPrefs() {
    const app = $('#app');
    const de = document.documentElement;
    const width = L.clampListWidth(wbPrefs.listWidth);
    wbPrefs.listWidth = width;
    de.style.setProperty('--wb-list-w', `${width}px`);
    if (app) app.classList.toggle('is-nav-collapsed', Boolean(wbPrefs.navCollapsed));
    const resizer = $('#paneResizer');
    if (resizer) resizer.setAttribute('aria-valuenow', String(width));
    const collapseBtn = $('#btnCollapseNav');
    const expandBtn = $('#btnExpandNav');
    const open = isDesktopWorkbench() ? !wbPrefs.navCollapsed : Boolean(app && app.classList.contains('is-nav-drawer-open'));
    if (collapseBtn) collapseBtn.setAttribute('aria-expanded', String(open));
    if (expandBtn) expandBtn.setAttribute('aria-expanded', String(open));
  }
  function setNavDrawer(open) {
    const app = $('#app');
    if (!app) return;
    const next = Boolean(open) && isWideWorkbench() && !isDesktopWorkbench();
    app.classList.toggle('is-nav-drawer-open', next);
    applyWorkbenchPrefs();
  }
  function setNavCollapsed(collapsed) {
    wbPrefs = L.sanitizeWorkbenchPrefs({...wbPrefs, navCollapsed: Boolean(collapsed)});
    L.saveWorkbenchPrefs(wbPrefs);
    applyWorkbenchPrefs();
  }
  applyReaderPrefs(readerPrefs, {explicitTheme: hasStoredTheme});
  applyWorkbenchPrefs();

  /* ---------- 本机未读 / 已读闭环（sg_read_ids_v1，上限 6000，兼容旧 rebang-v11-read） ---------- */
  let readIds = L.loadReadIds();
  let readSet = new Set(readIds);
  let readFilter = 'all';   // 'all' = 最新, 'unread' = 未读
  function rebuildReadSet(nextIds) {
    readIds = L.normalizeReadIds(nextIds);
    readSet = new Set(readIds);
    L.saveReadIds(readIds);
  }
  function markRead(scope) {
    $$('[data-id], [data-item-id], [data-digest-item], .hot-list li[data-hid]', scope || document).forEach(el => {
      if (el.closest('#articleBody')) return;
      const id = el.dataset.id || el.dataset.itemId || el.dataset.digestItem || el.dataset.hid;
      if (!id) return;
      const isRead = readSet.has(id);
      el.classList.toggle('read', isRead);
      el.classList.toggle('unread', !isRead);
    });
  }
  function setRead(id) {
    if (!id || readSet.has(id)) return;
    const res = L.addReadIds(readIds, [id]);
    if (!res.addedIds.length) return;
    rebuildReadSet(res.nextIds);
    $$(`[data-id="${CSS.escape(id)}"], [data-item-id="${CSS.escape(id)}"], [data-digest-item="${CSS.escape(id)}"], [data-qw-item-id="${CSS.escape(id)}"], .hot-list li[data-hid="${CSS.escape(id)}"]`).forEach(el => {
      if (el.closest('#articleBody')) return;
      el.classList.add('read');
      el.classList.remove('unread');
    });
    syncQwPackReadFlags();
    applyReadFilter();
    syncWorkbenchUnread();
  }
  function syncSelectedRow(id) {
    $$('.feed-row.is-selected, .tweet.brow.is-selected, .row-item.is-selected, .brief-card.is-selected').forEach(el => el.classList.remove('is-selected'));
    if (!id) return;
    $$(`[data-id="${CSS.escape(id)}"], [data-item-id="${CSS.escape(id)}"]`).forEach(el => {
      if (!el.closest('#articleBody') && el.matches('.feed-row, .tweet.brow, .row-item, .brief-card')) el.classList.add('is-selected');
    });
  }
  function vaultClient() {
    return window.RebangFavVault && typeof window.RebangFavVault.getSharedClient === 'function'
      ? window.RebangFavVault.getSharedClient()
      : null;
  }
  function safeFavList() {
    try { return window.RebangFavorites?.load ? window.RebangFavorites.load() : []; } catch (e) { return []; }
  }
  function safeFavCount() {
    const vc = vaultClient();
    if (vc && vc.authenticated) return vc.activeCount();
    return safeFavList().length;
  }
  function safeIsFav(id, itemOrUrl) {
    const vc = vaultClient();
    if (vc && vc.authenticated) {
      if (itemOrUrl && typeof itemOrUrl === 'object') return vc.isActive(itemOrUrl);
      return vc.isActive(id, typeof itemOrUrl === 'string' ? itemOrUrl : undefined);
    }
    if (vc && vc.isPendingOrUnavailable) return false;
    if (!id) return false;
    try { return Boolean(window.RebangFavorites?.isFavorite && window.RebangFavorites.isFavorite(id)); } catch (e) { return false; }
  }
  function channelUnreadStats(slug) {
    const c = ch[slug];
    const list = c?.list || [];
    let readInList = 0;
    let unreadInList = 0;
    for (const it of list) {
      if (!it || !it.id) continue;
      if (readSet.has(it.id)) readInList++;
      else unreadInList++;
    }
    const metaCh = channels().find(x => x.slug === slug);
    const metaTotal = Number.isInteger(metaCh?.total) ? metaCh.total : 0;
    const total = Math.max(list.length, metaTotal);
    const unread = c && c.page > 0 ? unreadInList : Math.max(unreadInList, total - readInList);
    return {total, unread};
  }
  function bloggerPlatformUnreadStats(platId) {
    let loadedTotal = 0, loadedRead = 0, loadedUnread = 0;
    for (const it of items.values()) {
      if (!it || !it.id || it.kind !== 'post') continue;
      if (platId && platId !== 'all' && it.blogger?.platform !== platId) continue;
      loadedTotal++;
      if (readSet.has(it.id)) loadedRead++;
      else loadedUnread++;
    }
    const plats = bloggers?.platforms || [];
    let metaTotal = 0;
    for (const p of plats) {
      if (!p) continue;
      if (platId && platId !== 'all' && p.id !== platId) continue;
      if ((!platId || platId === 'all') && p.id === 'telegram') continue;
      if (Number.isInteger(p.count) && p.count > 0) metaTotal += p.count;
    }
    const total = Math.max(loadedTotal, metaTotal);
    const unread = loadedTotal >= metaTotal && loadedTotal > 0 ? loadedUnread : Math.max(loadedUnread, total - loadedRead);
    return {total, unread};
  }
  function currentViewItems() {
    const v = currentView();
    if (v === 'channels') {
      const slug = channels()[curCh]?.slug;
      const st = slug ? activeStreamOf(slug) : null;
      return st ? st.list : [];
    }
    if (v === 'blogger') {
      if (blFeed && blFeed.rows && blFeed.rows.length) return blFeed.rows;
      return [...items.values()].filter(it => it && it.kind === 'post'
        && (plat === 'all' ? it.blogger?.platform !== 'telegram' : it.blogger?.platform === plat));
    }
    if (v === 'favorites') {
      return safeFavList();
    }
    return [];
  }
  function unreadEmptyHTML(scopeLabel) {
    return `<div class="unread-empty" data-unread-empty role="status">${L.icon('checkAll')}<p>${L.esc(scopeLabel)}没有未读条目，已经全部看完了。</p><button type="button" data-show-all-read>查看全部</button></div>`;
  }
  function applyReadFilter() {
    const app = $('#app');
    if (app) app.dataset.readFilter = readFilter;
    $$('#listTabs [data-read-filter]').forEach(btn => {
      const on = btn.dataset.readFilter === readFilter;
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-selected', String(on));
    });
    // 频道流过滤
    channels().forEach(c => {
      const sec = hostOf(c.slug);
      if (!sec) return;
      const rows = $$('.feed-row', sec);
      let visibleCount = 0;
      rows.forEach(row => {
        const hide = readFilter === 'unread' && row.classList.contains('read') && row.dataset.id !== articleId;
        row.hidden = hide;
        if (!hide) visibleCount++;
      });
      const feedEl = sec.querySelector('.feed');
      const existing = feedEl?.querySelector('[data-unread-empty]');
      if (readFilter === 'unread' && rows.length > 0 && visibleCount === 0) {
        if (!existing && feedEl) feedEl.insertAdjacentHTML('afterbegin', unreadEmptyHTML(c.name || '当前频道'));
      } else if (existing) {
        existing.remove();
      }
    });
    // 博主流过滤
    const blRows = $('#blRows');
    if (blRows) {
      const rows = $$('.tweet.brow', blRows);
      let visibleCount = 0;
      rows.forEach(row => {
        const hide = readFilter === 'unread' && row.classList.contains('read') && row.dataset.id !== articleId;
        row.hidden = hide;
        if (!hide) visibleCount++;
      });
      const existing = $('#bloggerList')?.querySelector('[data-unread-empty]');
      if (readFilter === 'unread' && rows.length > 0 && visibleCount === 0) {
        if (!existing && $('#bloggerList')) $('#bloggerList').insertAdjacentHTML('afterbegin', unreadEmptyHTML('当前博主列表'));
      } else if (existing) {
        existing.remove();
      }
    }
  }
  function setReadFilter(next) {
    const target = next === 'unread' ? 'unread' : 'all';
    if (readFilter === target) return;
    readFilter = target;
    applyReadFilter();
    syncWorkbenchUnread();
  }
  function markCurrentViewAllRead() {
    const list = currentViewItems();
    const unreadIds = [];
    const seen = new Set();
    for (const it of list) {
      const id = it && it.id;
      if (id && !readSet.has(id) && !seen.has(id)) {
        seen.add(id);
        unreadIds.push(id);
      }
    }
    if (!unreadIds.length) {
      toast('当前列表没有未读条目。');
      return;
    }
    const prevReadIds = [...readIds];
    const {nextIds, addedIds} = L.addReadIds(readIds, unreadIds);
    if (!addedIds.length) {
      toast('当前列表没有未读条目。');
      return;
    }
    const batch = [...addedIds];
    rebuildReadSet(nextIds);
    markRead();
    applyReadFilter();
    syncWorkbenchUnread();
    toast(`已将当前视图 ${batch.length} 条标为已读`, {
      duration: 6000,
      actionLabel: '撤销',
      onAction: () => {
        rebuildReadSet(L.undoReadIds(L.normalizeReadIds(prevReadIds.concat(readIds)), batch));
        markRead();
        applyReadFilter();
        syncWorkbenchUnread();
        toast(`已撤销 ${batch.length} 条已读标记`);
      },
    });
  }
  function syncReadQueueBar() {
    const host = $('#blQueueHost');
    if (!host) return;
    if (blRhythm === 'read' && !person && blFeed && blFeed.rows.length) {
      host.innerHTML = L.readQueueBarHTML(L.computeReadQueueStats(blFeed.rows, readSet));
    } else {
      host.innerHTML = '';
    }
  }
  function syncVideoTileUI(id, entry) {
    if (!id) return;
    const ws = L.resolveVideoWatchState(entry);
    $$(`.bl-vid-tile[data-id="${CSS.escape(id)}"]`).forEach(tile => {
      tile.classList.toggle('is-watched', ws.opened);
      if (ws.state) tile.dataset.watchState = ws.state;
      else delete tile.dataset.watchState;
      const cell = tile.querySelector('.cell');
      if (cell) {
        let prog = cell.querySelector('.bl-vid-prog');
        if (ws.showBar) {
          if (!prog) {
            prog = document.createElement('div');
            prog.className = 'bl-vid-prog';
            prog.setAttribute('aria-hidden', 'true');
            prog.innerHTML = '<span></span>';
            cell.appendChild(prog);
          }
          prog.dataset.watchPct = String(ws.pct);
          const span = prog.querySelector('span');
          if (span) span.style.width = `${ws.pct}%`;
        } else if (prog) {
          prog.remove();
        }
      }
      const meta = tile.querySelector('.bl-vid-tile-meta');
      if (meta) {
        let badge = meta.querySelector('[data-watch-opened]');
        if (ws.opened && !ws.showBar) {
          if (!badge) {
            badge = document.createElement('span');
            badge.className = 'bl-vid-state';
            badge.setAttribute('data-watch-opened', '');
            badge.textContent = '打开过';
            const tm = meta.querySelector('time');
            if (tm) meta.insertBefore(badge, tm);
            else meta.appendChild(badge);
          }
        } else if (badge) {
          badge.remove();
        }
      }
    });
  }
  function markVideoOpened(id) {
    if (!id) return;
    blVideoWatch = L.saveVideoOpened(id);
    syncVideoTileUI(id, blVideoWatch[id]);
  }
  function markVideoWatched(id, pct) {
    if (!id) return;
    const num = Number(pct);
    if (!Number.isFinite(num) || num <= 0) return;
    blVideoWatch = L.saveVideoWatchProgress(id, num);
    syncVideoTileUI(id, blVideoWatch[id]);
  }
  let articleVideoTrackSeq = 0;
  let stopArticleVideoTrack = null;
  let zoomVideoTrackSeq = 0;
  let stopZoomVideoTrack = null;
  function bindNativeVideoProgress(videoEl, itemId, {isValid, throttleMs = 1500} = {}) {
    if (!videoEl || !itemId) return () => {};
    let active = true;
    let failed = false;
    let hasPlayed = false;
    let lastWriteTs = 0;
    let lastSavedPct = 0;
    let maxTimeSeen = 0;
    const ok = () => active && !failed && videoEl.isConnected && (!isValid || isValid());
    const commit = ({ended = false, force = false} = {}) => {
      if (!ok()) return;
      if (!ended && !hasPlayed) return;
      const pct = L.computeVideoWatchPct(videoEl.currentTime, videoEl.duration, {ended});
      if (pct <= 0) return;
      if (!ended && pct <= lastSavedPct) return;
      const now = Date.now();
      if (!ended && !force && lastWriteTs > 0 && (now - lastWriteTs) < throttleMs && pct < 99) return;
      lastWriteTs = now;
      lastSavedPct = Math.max(lastSavedPct, pct);
      markVideoWatched(itemId, pct);
    };
    const onError = () => { failed = true; };
    const onPlay = () => {
      if (!ok()) return;
      hasPlayed = true;
      const cur = Number(videoEl.currentTime);
      if (Number.isFinite(cur) && cur > maxTimeSeen) maxTimeSeen = cur;
    };
    const onTimeUpdate = () => {
      if (!ok()) return;
      const cur = Number(videoEl.currentTime);
      if (!Number.isFinite(cur) || cur <= 0) return;
      if (!videoEl.paused || hasPlayed) {
        if (cur > maxTimeSeen || (hasPlayed && cur > 0)) {
          hasPlayed = true;
          if (cur > maxTimeSeen) maxTimeSeen = cur;
          commit({ended: false, force: false});
        }
      }
    };
    const onPause = () => {
      if (hasPlayed) commit({ended: false, force: true});
    };
    const onEnded = () => {
      hasPlayed = true;
      commit({ended: true, force: true});
    };
    videoEl.addEventListener('error', onError);
    videoEl.addEventListener('play', onPlay);
    videoEl.addEventListener('playing', onPlay);
    videoEl.addEventListener('timeupdate', onTimeUpdate);
    videoEl.addEventListener('pause', onPause);
    videoEl.addEventListener('ended', onEnded);
    return ({flush = false} = {}) => {
      if (flush && hasPlayed && ok()) commit({ended: false, force: true});
      active = false;
      videoEl.removeEventListener('error', onError);
      videoEl.removeEventListener('play', onPlay);
      videoEl.removeEventListener('playing', onPlay);
      videoEl.removeEventListener('timeupdate', onTimeUpdate);
      videoEl.removeEventListener('pause', onPause);
      videoEl.removeEventListener('ended', onEnded);
    };
  }
  function bloggerReadUnreadCount() {
    if (bloggers && bloggers.rhythm_read && Number.isInteger(bloggers.rhythm_read.total)) {
      let loadedReadTotal = 0, loadedReadDone = 0;
      const seen = new Set();
      for (const it of items.values()) {
        if (!it || !it.id || it.kind !== 'post' || seen.has(it.id)) continue;
        seen.add(it.id);
        if (L.bloggerRhythmOf(it) === 'read') {
          loadedReadTotal++;
          if (readSet.has(it.id)) loadedReadDone++;
        }
      }
      return Math.max(0, Math.max(bloggers.rhythm_read.total, loadedReadTotal) - loadedReadDone);
    }
    let loadedRead = 0, extraLongUnread = 0;
    const seen = new Set();
    for (const it of items.values()) {
      if (!it || !it.id || it.kind !== 'post' || seen.has(it.id)) continue;
      seen.add(it.id);
      const p = it.blogger?.platform;
      if (L.READ_PLATFORMS.has(p)) {
        if (readSet.has(it.id)) loadedRead++;
      } else if (L.bloggerRhythmOf(it) === 'read' && !readSet.has(it.id)) {
        extraLongUnread++;
      }
    }
    const plats = bloggers?.platforms || [];
    let metaReadTotal = 0;
    for (const p of plats) {
      if (!p || !L.READ_PLATFORMS.has(p.id)) continue;
      if (Number.isInteger(p.count) && p.count > 0) metaReadTotal += p.count;
    }
    let loadedReadPlatformTotal = 0;
    for (const it of items.values()) {
      if (it && it.id && it.kind === 'post' && L.READ_PLATFORMS.has(it.blogger?.platform)) loadedReadPlatformTotal++;
    }
    const baseTotal = Math.max(metaReadTotal, loadedReadPlatformTotal);
    return Math.max(0, baseTotal - loadedRead) + extraLongUnread;
  }
  function renderNavTree() {
    const chTree = $('#navChannelTree');
    if (chTree) {
      const cs = channels();
      const totalEl = $('#navChannelTotal');
      if (totalEl) totalEl.textContent = String(cs.length);
      const curSlug = cs[curCh]?.slug || '';
      chTree.innerHTML = cs.map(c => {
        const ck = L.channelIconKey(c.slug);
        const on = currentView() === 'channels' && c.slug === curSlug;
        const {unread} = channelUnreadStats(c.slug);
        return `<button type="button" class="nav-item${on ? ' on' : ''}" data-nav-ch="${L.esc(c.slug)}" aria-current="${on ? 'page' : 'false'}">${L.channelIcon(ck)}<span class="txt">${L.esc(c.name)}</span><span class="cnt" data-nav-ch-cnt="${L.esc(c.slug)}">${unread || ''}</span></button>`;
      }).join('');
    }
    const blTree = $('#navBloggerTree');
    if (blTree) {
      const rawPlats = (bloggers && bloggers.platforms && bloggers.platforms.length)
        ? bloggers.platforms.map(p => ({id: p.id, name: L.bloggerPlatformLabel(p.id, p.name)}))
        : DEFAULT_BLOGGER_PLATS;
      const plats = L.orderBloggerPlatforms(rawPlats);
      const totalEl = $('#navBloggerTotal');
      if (totalEl) totalEl.textContent = String(plats.length);
      blTree.innerHTML = plats.map(p => {
        const on = currentView() === 'blogger' && plat === p.id;
        const {unread} = bloggerPlatformUnreadStats(p.id);
        return `<button type="button" class="nav-item${on ? ' on' : ''}" data-nav-plat="${L.esc(p.id)}" aria-current="${on ? 'page' : 'false'}">${L.platformIcon(p.id, 16, 'tile', 'plat-ico')}<span class="txt">${L.esc(p.name)}</span><span class="cnt" data-nav-plat-cnt="${L.esc(p.id)}">${L.formatBadgeCount(unread)}</span></button>`;
      }).join('');
    }
  }
  function syncWorkbenchUnread() {
    const cs = channels();
    let allChUnread = 0;
    cs.forEach(c => {
      const {unread} = channelUnreadStats(c.slug);
      allChUnread += unread;
      const el = $(`[data-nav-ch-cnt="${CSS.escape(c.slug)}"]`);
      if (el) el.textContent = unread ? String(unread) : '';
    });
    const navAll = $('#navAllUnread');
    if (navAll) navAll.textContent = allChUnread ? String(allChUnread) : '';
    // v2.1 FE2：左栏「博主」总角标仅计精读未读且 >99 显示 99+，消除快刷 3394 未读焦虑
    const navBl = $('#navBloggerUnread');
    if (navBl) navBl.textContent = L.formatBadgeCount(bloggerReadUnreadCount());
    const plats = (bloggers && bloggers.platforms && bloggers.platforms.length) ? bloggers.platforms : DEFAULT_BLOGGER_PLATS;
    plats.forEach(p => {
      const {unread} = bloggerPlatformUnreadStats(p.id);
      const el = $(`[data-nav-plat-cnt="${CSS.escape(p.id)}"]`);
      if (el) el.textContent = L.formatBadgeCount(unread);
    });
    const favCount = safeFavCount();
    const navFav = $('#navFavCount');
    if (navFav) navFav.textContent = favCount ? String(favCount) : '';
    const briefDate = $('#navBriefDate');
    if (briefDate && typeof meta?.today === 'string') briefDate.textContent = meta.today.slice(5);
    // 高亮左栏树激活态
    const v = currentView();
    const curSlug = cs[curCh]?.slug || '';
    $$('#navChannelTree [data-nav-ch]').forEach(b => {
      const on = v === 'channels' && b.dataset.navCh === curSlug;
      b.classList.toggle('on', on);
      b.setAttribute('aria-current', on ? 'page' : 'false');
    });
    $$('#navBloggerTree [data-nav-plat]').forEach(b => {
      const on = v === 'blogger' && b.dataset.navPlat === plat;
      b.classList.toggle('on', on);
      b.setAttribute('aria-current', on ? 'page' : 'false');
    });
    // 中栏未读计数与统计条
    const curItems = currentViewItems();
    let curUnread = 0;
    for (const it of curItems) if (it && it.id && !readSet.has(it.id)) curUnread++;
    const unreadNumEl = $('#unreadTabCount');
    if (unreadNumEl) unreadNumEl.textContent = String(curUnread);
    const statEl = $('#listStat');
    if (statEl) {
      if (v === 'blogger') {
        statEl.textContent = curItems.length
          ? L.formatListStat({loaded: curItems.length, total: bloggerViewTotal(curItems), unread: curUnread, paginate: true})
          : '';
      } else if (v === 'channels') {
        const chMetaTotal = chTotal(channels()[curCh]) || 0;
        statEl.textContent = curItems.length
          ? L.formatListStat({loaded: curItems.length, total: chMetaTotal, unread: curUnread, paginate: chMetaTotal > curItems.length})
          : '';
      } else if (v === 'favorites') {
        statEl.textContent = favCount ? `共 ${favCount} 篇收藏` : '';
      } else {
        statEl.textContent = '';
      }
    }
    const updEl = $('#listUpdated');
    if (updEl) updEl.textContent = typeof meta?.built_at === 'string' && meta.built_at ? `站点更新 ${L.fmtRefreshed(meta.built_at)}` : '';
    const markBtn = $('#btnMarkAllRead');
    if (markBtn) markBtn.hidden = !(v === 'channels' || (v === 'blogger' && blRhythm !== 'quick'));
    syncReadQueueBar();
    renderReaderGuide();
    syncBriefSubViews({onlyNonDaily: true});
  }
  function saveRecentItem(it, opts = {}) {
    if (!it || opts.refreshing) return;
    const res = L.recordRecent(it, {previewOnly: Boolean(opts.previewOnly)});
    if (!res.ok) toast('没有保存成功');
    else mounted.search?.syncRecent?.();
  }

  /* ---------- 顶栏（v16）：左上角是当前频道/平台名 + 下拉箭头，没有 logo ---------- */
  function setTopName(name) {
    const el = $('#chName'); if (!el || el.textContent === name) return;
    el.textContent = name;
    // 数黑体子集外的字：整段回退系统粗体，不混排
    el.classList.toggle('sh', L.shuheiOk(name)); el.classList.toggle('sh-off', !L.shuheiOk(name));
    if (!REDUCE.matches && el.animate) el.animate([{opacity: 0.2}, {opacity: 1}], {duration: MOTION.base, easing: MOTION.ease});
  }
  /* 频道胶囊条：选中态只靠「静默柔灰 → 渠道柔色胶囊」表达，胶囊下不画滑动蓝线（蓝线只留给纯文字分段 Tab） */
  function syncChBar(immediate = false) {
    const bar = $('#chBar'); if (!bar) return;
    const slug = channels()[curCh]?.slug || '';
    let active = null;
    $$('[data-ch-pill]', bar).forEach(b => {
      const on = b.dataset.chPill === slug;
      b.classList.toggle('on', on);
      b.setAttribute('aria-current', on ? 'true' : 'false');
      if (on) active = b;
    });
    // 只横向滚动胶囊条本身，不牵动外层纵向滚动容器
    if (active && bar.scrollWidth > bar.clientWidth) {
      const left = active.offsetLeft - (bar.clientWidth - active.offsetWidth) / 2;
      bar.scrollTo({left: Math.max(0, left), behavior: immediate || REDUCE.matches ? 'auto' : 'smooth'});
    }
  }
  function chTotal(c) { const n = Number(c && c.total); return Number.isInteger(n) && n >= 0 ? n : null; }
  function renderChBar() {
    const bar = $('#chBar'); if (!bar) return;
    const cs = channels();
    bar.innerHTML = cs.map((c, i) => {
      const ck = L.channelIconKey(c.slug);
      // 2026-12-10 阿欢：胶囊上写频道总条数（原下拉里的「N 条」），不做未读数；数据里没有总数就不写
      const n = chTotal(c);
      return `<button type="button" class="ch-pill${i === curCh ? ' on' : ''}" data-ch-pill="${L.esc(c.slug)}" data-ch="${L.esc(ck)}" aria-current="${i === curCh ? 'true' : 'false'}"${n === null ? '' : ` aria-label="${L.esc(c.name)}，${n} 条"`}>${L.channelIcon(ck)}<span>${L.esc(c.name)}</span>${n === null ? '' : `<span class="ch-n" aria-hidden="true">${n}</span>`}</button>`;
    }).join('');
    requestAnimationFrame(() => syncChBar(true));
  }
  function syncChGroupBar(immediate = false) {
    const bar = $('#chGroupBar'); if (!bar || bar.hidden) return;
    const slug = channels()[curCh]?.slug || '';
    const active = activeGroupOf(slug);
    let activeBtn = null;
    $$('[data-ch-group]', bar).forEach(b => {
      const on = (b.dataset.chGroup || '') === active;
      b.classList.toggle('on', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
      if (on) activeBtn = b;
    });
    if (activeBtn && bar.scrollWidth > bar.clientWidth) {
      const left = activeBtn.offsetLeft - (bar.clientWidth - activeBtn.offsetWidth) / 2;
      bar.scrollTo({left: Math.max(0, left), behavior: immediate || REDUCE.matches ? 'auto' : 'smooth'});
    }
  }
  function renderChGroupBar(immediate = false) {
    const bar = $('#chGroupBar'); if (!bar) return;
    const cur = channels()[curCh];
    const groups = cur && L.channelGroupsOf ? L.channelGroupsOf(cur) : [];
    if (!groups.length) {
      bar.hidden = true;
      bar.innerHTML = '';
      delete bar.dataset.ch;
      delete bar.dataset.sig;
      const root = $('#channelRoot');
      if (root) root.style.scrollPaddingTop = chStickyH() ? `${chStickyH()}px` : '';
      return;
    }
    const active = activeGroupOf(cur.slug);
    const sig = `${cur.slug}:${groups.map(g => `${g.id}:${g.count}`).join(',')}`;
    if (bar.dataset.sig !== sig || !bar.childElementCount) {
      const allBtn = `<button type="button" class="ch-group-pill${!active ? ' on' : ''}" data-ch-group="" aria-pressed="${!active ? 'true' : 'false'}">全部</button>`;
      const groupBtns = groups.map(g => {
        const on = active === g.id;
        return `<button type="button" class="ch-group-pill${on ? ' on' : ''}" data-ch-group="${L.esc(g.id)}" aria-pressed="${on ? 'true' : 'false'}" aria-label="${L.esc(g.name)}，${g.count} 条">${L.esc(g.name)}</button>`;
      }).join('');
      bar.innerHTML = allBtn + groupBtns;
      bar.dataset.ch = cur.slug;
      bar.dataset.sig = sig;
    }
    bar.hidden = false;
    const root = $('#channelRoot');
    if (root) root.style.scrollPaddingTop = chStickyH() ? `${chStickyH()}px` : '';
    requestAnimationFrame(() => syncChGroupBar(immediate));
  }
  /** 频道胶囊条（+ 当前频道分组胶囊条）吸顶在频道滚动容器里：对齐段落、判断当前段时要扣掉它们的高度 */
  function chStickyH() { return ($('#chBar')?.offsetHeight || 0) + ($('#chGroupBar')?.offsetHeight || 0); }
  function updateTopName() {
    const v = currentView();
    if (v === 'channels') { setTopName(channels()[curCh]?.name || '频道'); syncChBar(); renderChGroupBar(); }
    else if (v === 'blogger') setTopName(plat === 'all' ? '博主' : (L.bloggerPlatformLabel(plat, platOf(plat)?.name || '') || '博主'));
    else if (v === 'hot') setTopName('热搜');
    else if (v === 'brief') setTopName('每日简报');
    else if (v === 'learn') setTopName('学习地图');
    else setTopName('收藏');
    syncWorkbenchUnread();
  }

  /* ---------- 数据 ---------- */
  const BOOT_TIMEOUT = 8000;   // 冷启动 meta / 当前首屏频道 / 刷新元数据的短限时，避免外网弱网永久白屏
  const BG_TIMEOUT = 25000;    // 不阻塞首屏的后台频道与热搜的慢网容忍限时，允许实测 10~15s 慢响应，彻底卡死仍可重试
  async function readPublicationJSON(path, epoch, fresh, timeoutMs, trackFind = false) {
    const publication = meta?.publication_id;
    const read = bypass => getJSON(path, bypass, timeoutMs, trackFind);
    let data = await read(fresh);
    if (!fresh && publication && epoch === dataEpoch && data?.publication_id !== publication) data = await read(true);
    if (epoch !== dataEpoch || !publication || data?.publication_id !== publication) throw new StaleBuild('发布数据版本不一致');
    return data;
  }
  async function loadPage(slug, group = '', {fresh = false, timeoutMs} = {}) {
    const st = activeStreamOf(slug, group);
    if (!st || st.loading || (st.page >= st.pages && st.page > 0)) return false;
    const epoch = dataEpoch;
    st.loading = true; st.error = null; st.stale = false;
    try {
      const path = L.channelPagePath ? L.channelPagePath(slug, st.page + 1, group) : `channel/${slug}/page-${st.page + 1}.json`;
      const page = await readPublicationJSON(path, epoch, fresh || epoch > 0, timeoutMs, false);
      if (epoch !== dataEpoch) return false;
      const seen = st.seen || (st.seen = new Set(st.list.map(x => x.id)));
      for (const it of remember(page.items)) {
        if (!seen.has(it.id)) {
          seen.add(it.id);
          st.list.push(it);
        }
      }
      st.page = page.page; st.pages = page.pages; st.total = page.total; st.loaded = true;
      return true;
    } catch (e) {
      if (epoch === dataEpoch) {
        st.stale = e instanceof StaleBuild;
        st.error = String(e.message || e);
      }
      return false;
    } finally { if (epoch === dataEpoch) st.loading = false; }
  }
  let chRecoveryPromise = null;
  let chRecoveryEpoch = -1;
  async function recoverChannelBuild(expectedEpoch, {slug = '', group = '', manual = false} = {}) {
    if (!meta || expectedEpoch !== dataEpoch) return false;
    if (!manual && chRecoveryEpoch === expectedEpoch) return false;
    if (chRecoveryPromise) {
      await chRecoveryPromise;
      return dataEpoch !== expectedEpoch;
    }
    if (!manual) chRecoveryEpoch = expectedEpoch;
    const req = (async () => {
      let fresh;
      try { fresh = await getJSON('meta.json', true, BOOT_TIMEOUT, false); } catch (e) { return false; }
      if (expectedEpoch !== dataEpoch) return false;
      const changed = fresh.publication_id !== meta.publication_id
        || fresh.built_at !== meta.built_at
        || fresh.blogger_revision !== meta.blogger_revision;
      if (!changed) return false;
      const targetSlug = slug || channels()[curCh]?.slug || '';
      const targetGroup = group !== undefined ? group : activeGroupOf(targetSlug);
      if (targetSlug) chGroup[targetSlug] = targetGroup;
      refreshSeq++;
      return installFreshPublication(fresh, {changed: true, idxSlug: targetSlug, keepGroup: true});
    })();
    chRecoveryPromise = req;
    try { return await req; } finally {
      if (chRecoveryPromise === req) chRecoveryPromise = null;
    }
  }
  function loadCurrentHot(epoch, fresh, repaint = true, {recoverStale = false} = {}) {
    hotAttemptedEpoch = epoch;
    let stale = false;
    const request = readPublicationJSON('hotsearch.json', epoch, fresh, BG_TIMEOUT, false)
      .catch(err => {
        if (err instanceof StaleBuild) stale = true;
        return null;
      })
      .then(async data => {
        if (epoch !== dataEpoch || hotRequest !== request) return;
        hotRequest = null;
        hot = data;
        if (!data && stale && recoverStale && currentView() === 'hot' && !hotDay) {
          const recovered = await recoverChannelBuild(epoch, {manual: true});
          if (recovered || epoch !== dataEpoch) return;
        }
        if (repaint && currentView() === 'hot' && !hotDay) renderHotBody();
      });
    return (hotRequest = request);
  }
  function repaintChannelSectionPreserveScroll(slug) {
    const root = $('#channelRoot');
    const host = hostOf(slug);
    if (!root || !host) { syncWorkbenchUnread(); return; }
    const curSlug = channels()[curCh]?.slug || '';
    const anchorSec = curSlug && curSlug !== slug ? hostOf(curSlug) : null;
    const preserveAnchor = Boolean(
      !host.hidden && anchorSec && !anchorSec.hidden
      && (host.compareDocumentPosition(anchorSec) & Node.DOCUMENT_POSITION_FOLLOWING)
    );
    const beforeTop = preserveAnchor ? anchorSec.getBoundingClientRect().top : 0;
    renderChannelSection(slug);
    if (preserveAnchor) {
      const delta = anchorSec.getBoundingClientRect().top - beforeTop;
      if (Math.abs(delta) >= 1) {
        root.scrollTop += delta;
        if (returnState && returnState.view === 'channels' && returnState.epoch === dataEpoch && returnState.chSlug === curSlug) {
          returnState.pagerY = Math.max(0, (returnState.pagerY || 0) + delta);
        }
      }
    }
    repin();
  }
  function loadBackgroundChannel(slug, epoch, fresh) {
    const st = ch[slug];
    if (!st || st.loaded || st.loading || st.page >= st.pages) return Promise.resolve(false);
    return loadPage(slug, '', {fresh, timeoutMs: BG_TIMEOUT}).then(ok => {
      if (epoch !== dataEpoch) return false;
      if (activeGroupOf(slug) === '') {
        repaintChannelSectionPreserveScroll(slug);
        if (ok) {
          measureFirst(slug).then(() => {
            if (epoch !== dataEpoch) return;
            $$('.feed-row', hostOf(slug) || document.createElement('div')).slice(0, PROBE_N).forEach(promoteRow);
          });
        }
      } else {
        syncWorkbenchUnread();
      }
      return ok;
    });
  }
  function startBackgroundLoads(epoch, fresh, skipSlug = '') {
    if (epoch !== dataEpoch || !meta) return;
    if (!hot && !hotRequest && hotAttemptedEpoch !== epoch) {
      loadCurrentHot(epoch, fresh, true);
    }
    channels().forEach(c => {
      if (!c || !c.slug || c.slug === skipSlug) return;
      const st = ch[c.slug];
      if (st && !st.loaded && !st.loading) {
        loadBackgroundChannel(c.slug, epoch, fresh);
      }
    });
  }
  async function loadAll(snapshot, fresh, {primarySlug = ''} = {}) {
    const epoch = dataEpoch;
    meta = snapshot;
    mounted.search?.refresh?.();
    L.setSourcePlatforms(channels());
    if (L.setWebSources) L.setWebSources(meta?.web_sources);
    if (L.setSourceGroups) L.setSourceGroups(meta?.source_groups);
    paintSubscriptions();
    Object.keys(chGroupState).forEach(k => delete chGroupState[k]);
    channels().forEach(c => {
      c.banner = remember(c.banner);
      const initial = [];
      const seen = new Set();
      for (const it of c.banner) {
        if (it && it.id && !seen.has(it.id)) {
          seen.add(it.id);
          initial.push(it);
        }
      }
      ch[c.slug] = {list: initial, seen, page: 0, pages: c.pages || 1, total: c.feed_total || 0, loading: false, error: null, stale: false, loaded: false};
      chGroup[c.slug] = activeGroupOf(c.slug);
    });
    hot = null;
    hotRequest = null;
    hotAttemptedEpoch = -1;
    const cs = channels();
    const normalizedPrimary = primarySlug === 'world' ? 'current' : primarySlug;
    const primary = (normalizedPrimary && cs.find(c => c.slug === normalizedPrimary)) || cs[0] || null;
    const primaryGroup = primary ? activeGroupOf(primary.slug) : '';
    const primaryLoads = [];
    if (primary) {
      primaryLoads.push(loadPage(primary.slug, '', {fresh, timeoutMs: BOOT_TIMEOUT}));
      if (primaryGroup) primaryLoads.push(loadPage(primary.slug, primaryGroup, {fresh, timeoutMs: BOOT_TIMEOUT}));
    }
    await Promise.all(primaryLoads);
    if (epoch === dataEpoch) await measureFirstScreen(primary?.slug);
    return primary?.slug || '';
  }
  const FIND_TIMEOUT = 5000;   // 详情按 id 读 id-index / merged.json 的限时
  async function findItemDetailed(id) {
    const epoch = dataEpoch;
    if (/^hot-[a-z0-9]+$/.test(id)) {
      if (!hot && !hotRequest && meta && hotAttemptedEpoch !== epoch) {
        loadCurrentHot(epoch, epoch > 0, true);
      }
      await hotRequest;
      if (epoch !== dataEpoch) return {status: 'aborted', item: null};
      for (const provider of hot?.providers || []) {
        if (provider.status !== 'ok') continue;
        for (const entry of provider.items || []) {
          const url = new URL(entry.url, location.href).href;
          if (hotIdOf(url) === id) return {status: 'ok', item: {id, kind: 'news', hot: true, title: entry.title, url, source_name: provider.name}};
        }
      }
      return {status: 'off_shelf', item: null};
    }
    if (items.has(id)) return {status: 'ok', item: items.get(id)};
    // 页面可能缓存着合并前（环球还在）的旧索引或旧分页：第一次没找到就重取一份新索引再试一次
    let hadNetworkError = false;
    for (let attempt = 0; attempt < 2; attempt++) {
      let fetchedIndex = false;
      const version = blVersion || meta;
      const request = idIndex ||= getJSON('id-index.json', true, FIND_TIMEOUT, true);
      try {
        const idx = await request;
        if (epoch !== dataEpoch) return {status: 'aborted', item: null};
        fetchedIndex = true;
        const file = idx?.[id];
        // 合并前的旧索引指向已取消的环球目录：不去读那份旧分页（可能卡住或是旧译文），直接重取新索引
        if (typeof file === 'string' && !file.startsWith('channel/world/')) {
          const bloggerFile = file === 'bloggers.json' || file.startsWith('blogger/');
          if (bloggerFile && version !== (blVersion || meta)) return {status: 'aborted', item: null};
          const data = bloggerFile
            ? await readBloggerJSON(file, epoch, FIND_TIMEOUT, true)
            : file === 'meta.json' ? meta : await readPublicationJSON(file, epoch, epoch > 0 || attempt > 0, FIND_TIMEOUT, true);
          if (epoch !== dataEpoch || (bloggerFile && version !== (blVersion || meta))) return {status: 'aborted', item: null};
          remember(data.items); remember((data.channels || []).flatMap(c => c.banner || []));
          if (items.get(id)) return {status: 'ok', item: items.get(id)};
        }
        if (attempt > 0) return {status: hadNetworkError ? 'network_error' : 'off_shelf', item: null};
      } catch (e) {
        hadNetworkError = true;
        if (!fetchedIndex || e.name === 'AbortError' || attempt > 0) {
          if (idIndex === request) idIndex = null;
          return {status: 'network_error', item: null};
        }
      }
      if (epoch !== dataEpoch) return {status: 'aborted', item: null};
      if (idIndex === request) idIndex = null;
    }
    return {status: hadNetworkError ? 'network_error' : 'off_shelf', item: null};
  }
  async function findItem(id) {
    return (await findItemDetailed(id)).item;
  }

  /* ---------- 一直往下刷（2026-11-16 22:3x 阿欢）----------
     频道区、博主区各是一条不断的长流：每一段（一个频道 / 一个平台 / 一个博主）滑到底自动加载下一批；
     这一段全部加载完，出一条「下一个：<名字>」细分隔，紧接着就是下一段，顺序同顶部从左到右；最后一段刷完写「没有更多了」。
     频道区和博主区不串。段落顺序靠「闸门」保证：第 i 段只有在第 i-1 段可见且已加载完（或被左右滑 / 点图标直接跳到）时才显示，
     所以下一段永远接在上一段真正的末尾，不会出现在还没加载完的上一段中间。
     平滑：每批 30 条包成一个 .chunk，插进去先正常排版一帧，再加 content-visibility:auto（浏览器记住真实高度，离屏的批不再参与绘制），
     往回滚不会因为估算高度不准而跳。加载只在「哨兵从下方进入视口 1200px 内」时触发，视口上方的段落不会偷偷加载把内容往下推。 */
  function chunkHTML(rows) { return rows.length ? `<div class="chunk">${rows.join('')}</div>` : ''; }
  function settleChunks(scope) {
    const fresh = $$('.chunk:not(.cv)', scope).filter(el => !el.closest('[hidden]') && el.previousElementSibling?.classList.contains('chunk'));   // 首屏首批不加 content-visibility:auto，避免切页首帧空白；后续批次排完版再加
    if (!fresh.length) return;
    requestAnimationFrame(() => requestAnimationFrame(() => fresh.forEach(el => { if (el.isConnected) el.classList.add('cv'); })));
  }
  function chainFoot(nextName) {
    return nextName ? `<div class="next-div" data-next-div><span>下一个：<b>${L.esc(nextName)}</b></span></div>` : L.endHintHTML('all');
  }
  /** 段落闸门：返回每段是否显示。exhausted(i)：第 i 段已经全部加载完；revealed(i)：被直接跳到过 */
  function gateList(n, exhausted, revealed) {
    const vis = [];
    for (let i = 0; i < n; i++) vis.push(i === 0 || revealed(i) || (vis[i - 1] && exhausted(i - 1)));
    return vis;
  }
  /** 哨兵进到视口下方 1200px 以内才加载；在视口上方、或被吸顶头盖着（已经滑过去的段落）不加载。stickyH：吸顶头高度 */
  function makeLoader(root, onHit, stickyH = () => 0) {
    return new IntersectionObserver(es => es.forEach(e => {
      if (!e.isIntersecting) return;
      const top = (e.rootBounds ? e.rootBounds.top : 0) + stickyH();
      if (e.boundingClientRect.bottom > top) onHit(e.target);
    }), {root, rootMargin: '0px 0px 1200px 0px', threshold: 0});
  }
  /** 往一段末尾插内容时保住读者正在看的位置：哨兵在视口上半（读者是从下面一段往回滚上来的）时，
   *  插完把滚动位置补上新增的高度，下面那段不会被顶下去。正常往下刷（哨兵在视口下方）不补。
   *  滚动容器都关了浏览器自带的 overflow-anchor，各家浏览器表现一致（Safari 本来就没有） */
  function keepPlace(scroller, sec, stickyH, mutate) {
    const sent = sec && sec.querySelector('.sentinel');
    let nxt = sec && sec.nextElementSibling; while (nxt && nxt.hidden) nxt = nxt.nextElementSibling;
    const r = scroller.getBoundingClientRect(), top = r.top + stickyH;
    // 这一段的开头已经滑过视口顶部、哨兵又在视口上半：读者在下面一段往回看。刚跳到的空段（开头就在顶部）不算
    const above = !!(sent && nxt && sec.getBoundingClientRect().top < top - 4 && sent.getBoundingClientRect().top < top + (r.bottom - top) / 2);
    const before = above ? nxt.getBoundingClientRect().top : 0;
    mutate();
    if (above) scroller.scrollTop += nxt.getBoundingClientRect().top - before;
  }
  /** 把 el 滚到 scroller 顶上（扣掉吸顶头的高度，可带频道内已保存相对偏移） */
  function scrollToEl(scroller, el, stickyH = 0, offset = 0) {
    if (!scroller || !el) return;
    const raw = scroller.scrollTop + el.getBoundingClientRect().top - scroller.getBoundingClientRect().top - stickyH + (Number(offset) || 0);
    scroller.scrollTop = Math.max(0, raw);
  }
  /* 视图与频道滚动位置内存缓存（按 view/channel/platform 键记忆，切回时还原） */
  const viewScroll = L.createScrollMemory();
  function saveCurrentChannelScroll() {
    const root = $('#channelRoot');
    const slug = channels()[curCh]?.slug;
    const sec = slug ? hostOf(slug) : null;
    if (!root || !sec || sec.hidden || currentView() !== 'channels') return;
    const rel = -(sec.getBoundingClientRect().top - root.getBoundingClientRect().top - chStickyH());
    const maxRel = Math.max(0, sec.offsetHeight - 80);
    viewScroll.save(channelScrollKey(slug), Math.max(0, Math.min(maxRel, rel)));
  }
  function saveCurrentViewScroll(viewName) {
    if (viewName === 'channels') { saveCurrentChannelScroll(); return; }
    if (viewName === 'blogger') {
      const el = $('#view-blogger .sub');
      if (el) viewScroll.save(`bl:${blRhythm}:${plat}:${person || ''}`, el.scrollTop);
      return;
    }
    const el = scrollTopOf(viewName);
    if (el) viewScroll.save(`v:${viewName}`, el.scrollTop);
  }
  /* 跳段（左右滑换频道、点平台图标/人物/左栏频道）后先「钉住」目标段开头 1.5 秒，并做两帧排版落定校验：
     防止上方 .chunk.cv（content-visibility:auto）从估算高度切回真实高度后把视口顶偏到「下一个：…」脚标。 */
  let pin = null, pinSeq = 0;
  function clearPin() {
    if (pin) {
      if (pin.raf1) cancelAnimationFrame(pin.raf1);
      if (pin.raf2) cancelAnimationFrame(pin.raf2);
      if (pin.timer) clearTimeout(pin.timer);
      pin = null;
    }
  }
  function pinTo(scroller, el, stickyH, offset = 0) {
    clearPin();
    if (!scroller || !el) return;
    const seq = ++pinSeq;
    const targetOffset = Math.max(0, Number(offset) || 0);
    const p = {scroller, el, stickyH, offset: targetOffset, until: performance.now() + 1500, seq, raf1: 0, raf2: 0, timer: 0};
    pin = p;
    if (!scroller._pinBound) {
      scroller._pinBound = true;
      ['touchstart', 'wheel', 'mousedown'].forEach(ev => scroller.addEventListener(ev, e => {
        if (ev !== 'wheel' && e.target && e.target.closest && e.target.closest('#chBar, #chGroupBar')) return;
        clearPin();
      }, {passive: true}));
    }
    const align = () => {
      if (!pin || pin.seq !== seq || !el.isConnected || el.hidden) return;
      const maxOffset = targetOffset > 0 ? Math.max(0, el.offsetHeight - 80) : 0;
      scrollToEl(scroller, el, stickyH, Math.min(targetOffset, maxOffset));
    };
    align();
    p.raf1 = requestAnimationFrame(() => {
      p.raf1 = 0;
      align();
      p.raf2 = requestAnimationFrame(() => { p.raf2 = 0; align(); });
    });
    p.timer = setTimeout(() => { p.timer = 0; align(); }, 120);
  }
  function repin() {
    if (!pin) return;
    if (performance.now() > pin.until || !pin.el.isConnected) { clearPin(); return; }
    const maxOffset = pin.offset > 0 ? Math.max(0, pin.el.offsetHeight - 80) : 0;
    scrollToEl(pin.scroller, pin.el, pin.stickyH, Math.min(pin.offset, maxOffset));
  }
  function slideIn(el, dir) {
    if (!dir || REDUCE.matches || !el.animate) return;
    el.animate([{transform: `translateX(${dir * 48}px)`, opacity: 0.35}, {transform: 'none', opacity: 1}], {duration: MOTION.base, easing: MOTION.ease});
  }

  /* ---------- 频道渲染 ---------- */
  function chExhausted(slug) {
    const group = activeGroupOf(slug);
    const st = activeStreamOf(slug, group);
    return !st || (!st.error && !st.loading && st.page >= st.pages);
  }
  function feedFooter(slug, group = activeGroupOf(slug)) {
    const st = activeStreamOf(slug, group);
    if (!st) return '';
    if (st.error) return `<div class="load-err">没加载出来。<button type="button" data-retry="${L.esc(slug)}"${group ? ` data-retry-group="${L.esc(group)}"` : ''}>再试一次</button></div>`;
    if (!st.loaded && st.loading) return `<div class="load-hint" role="status" data-load="${L.esc(slug)}">正在加载…</div>`;
    if (st.page < st.pages) return `<div class="sentinel" data-ch="${L.esc(slug)}"${group ? ` data-group="${L.esc(group)}"` : ''}></div><div class="load-hint" data-load="${L.esc(slug)}">正在加载…</div>`;
    if (group) return st.list.length ? L.endHintHTML('all') : '';
    const cs = channels(), i = cs.findIndex(c => c.slug === slug);
    return chainFoot(cs[i + 1] && cs[i + 1].name);
  }
  const GROUP_EMPTY_HTML = '<div class="group-empty" data-group-empty role="status"><p class="muted">该分组暂无最新内容</p></div>';
  function channelRowsHTML(list, offset = 0) {
    if (!Array.isArray(list) || !list.length) return '';
    if (offset > 0) return chunkHTML(list.map((it, i) => L.feedRowHTML(it, {rank: offset + i + 1, variant: 'row'})));
    const leadHtml = L.feedRowHTML(list[0], {rank: 1, variant: 'lead'});
    if (list.length === 1) return leadHtml;
    const gridEnd = Math.min(list.length, 5);
    const gridHtml = `<div class="sg-grid-4">${list.slice(1, gridEnd).map((it, i) => L.feedRowHTML(it, {rank: i + 2, variant: 'card'})).join('')}</div>`;
    const restHtml = list.length > gridEnd ? chunkHTML(list.slice(gridEnd).map((it, i) => L.feedRowHTML(it, {rank: gridEnd + i + 1, variant: 'row'}))) : '';
    return leadHtml + gridHtml + restHtml;
  }
  // 瑞士锐报频道头版：3px 粗栏线 + 01 头条 lead + 02..05 双列编号文字卡 + 06+ 编号列表
  function channelInner(c, idx) {
    const group = activeGroupOf(c.slug);
    const st = activeStreamOf(c.slug, group);
    let empty = '';
    if (group) {
      if (st && st.loaded && !st.loading && !st.error && !st.list.length) {
        empty = GROUP_EMPTY_HTML;
      }
    } else if (!st.loading && !st.error && !st.list.length && !st.total) {
      empty = '<p class="muted">这一频道暂时还没有内容。</p>';
    }
    const gMeta = group ? channelGroups(c.slug).find(g => g.id === group) : null;
    const totalCount = group ? (gMeta ? gMeta.count : st.total) : (c.total ?? st.total);
    const description = [c.desc, gMeta?.name, `${totalCount} 条`].filter(Boolean).join(' · ');
    const secHead = idx > 0 ? `<div class="sg-sec-head"><h3>${L.esc(c.name)}</h3><span>${Number.isFinite(totalCount) ? `${totalCount} 条` : ''}</span></div>` : '';
    return `<p class="desc">${L.esc(description)}</p>${secHead}
      <div class="feed" data-ch="${L.esc(c.slug)}"${group ? ` data-group="${L.esc(group)}"` : ''}>${empty}<div class="feed-list">${channelRowsHTML(st.list, 0)}</div><div class="feed-foot">${feedFooter(c.slug, group)}</div></div>`;
  }
  const chRevealed = new Set();
  function chSections() { return $$('#channelRoot > .ch-sec'); }
  function gateChannels() {
    const cs = channels();
    const vis = gateList(cs.length, i => chExhausted(cs[i].slug), i => chRevealed.has(cs[i].slug));
    const secs = chSections();
    let lastVis = -1;
    secs.forEach((sec, i) => {
      if (sec.hidden === vis[i]) { sec.hidden = !vis[i]; if (vis[i]) settleChunks(sec); }
      if (vis[i]) lastVis = i;
    });
    secs.forEach((sec, i) => sec.classList.toggle('is-last-vis', i === lastVis));
  }
  function applyMode() {
    const root = $('#channelRoot');
    root.classList.toggle('lr', mode === 'lr'); root.classList.toggle('ud', mode === 'ud');
  }
  function renderChannels() {
    const root = $('#channelRoot');
    root.className = 'feed-root';
    // item:1006 方案 A：频道流纯净直达 01 头条，不再在顶部堆叠任何简报/导读/我有 5 分钟块
    const bar = $('#chBar');
    const gBar = $('#chGroupBar');
    $$('#channelRoot > :not(#chBar):not(#chGroupBar)').forEach(el => el.remove());
    root.insertAdjacentHTML('beforeend', channels().map((c, i) => `<section class="ch-sec" data-ch="${c.slug}" data-i="${i}">${channelInner(c, i)}</section>`).join(''));
    if (gBar) root.prepend(gBar);
    if (bar) root.prepend(bar);
    const mast = document.createElement('div');
    mast.id = 'sgChMasthead';
    mast.className = 'sg-masthead';
    mast.innerHTML = '<div class="sg-big">今天</div><div class="sg-meta" id="sgChMeta"></div>';
    root.prepend(mast);
    syncSwissMasthead();
    renderChBar();
    renderChGroupBar(true);
    renderNavTree();
    applyMode(); gateChannels();
    bindLoaders(); bindGestures(); fixBrokenThumbs(root); settleChunks(root); markRead(root); syncCardFavs(root); applyReadFilter(); syncWorkbenchUnread();
    if (!root._spy) { root._spy = true; root.addEventListener('scroll', spyChannels, {passive: true}); }
    spyChannels();
    measureHiddenChannels();
    mounted.brief?.renderEntry?.();
  }
  function hostOf(slug) { return $(`#channelRoot > .ch-sec[data-ch="${slug}"]`); }
  function renderChannelSection(slug) {
    const host = hostOf(slug);
    const c = channelMetaOf(slug);
    if (!host || !c) return;
    const idx = channels().findIndex(x => x.slug === slug);
    host.innerHTML = channelInner(c, idx);
    fixBrokenThumbs(host); settleChunks(host); markRead(host); syncCardFavs(host); applyReadFilter();
    syncSelectedRow(articleId); syncWorkbenchUnread(); gateChannels(); observeSentinels();
  }
  function resetChannelGroupIfNeeded(slug) {
    if (!slug || !activeGroupOf(slug)) return;
    chGroup[slug] = '';
    renderChannelSection(slug);
  }
  async function selectChannelGroup(slug, nextGroup, opts = {}) {
    const c = channelMetaOf(slug);
    if (!c) return;
    const targetGroup = L.activeChannelGroup ? L.activeChannelGroup(c, nextGroup) : '';
    const prevGroup = activeGroupOf(slug);
    const root = $('#channelRoot');
    const sec = hostOf(slug);
    if (targetGroup === prevGroup && !opts.force) {
      if (sec) pinTo(root, sec, chStickyH(), 0);
      return;
    }
    if (currentView() === 'channels') saveCurrentChannelScroll();
    chGroup[slug] = targetGroup;
    syncChGroupBar();
    if (!opts.silent) {
      syncDetailOnStreamSwitch({view: 'channels', channel: slug, group: targetGroup}, 'user_switch');
    }
    const st = activeStreamOf(slug, targetGroup);
    const needsLoad = Boolean(targetGroup && st && !st.loaded && !st.loading);
    if (needsLoad) st.loading = true;
    const savedOffset = viewScroll.get(channelScrollKey(slug, targetGroup)) || 0;
    if (sec) pinTo(root, sec, chStickyH(), savedOffset);
    renderChannelSection(slug);
    if (sec) pinTo(root, sec, chStickyH(), savedOffset);
    if (needsLoad) {
      st.loading = false;
      const epoch = dataEpoch;
      await loadPage(slug, targetGroup);
      if (epoch === dataEpoch && st.stale) {
        if (await recoverChannelBuild(epoch, {slug, group: targetGroup})) return;
      }
      if (epoch !== dataEpoch || activeGroupOf(slug) !== targetGroup) return;
      renderChannelSection(slug);
      const nextSec = hostOf(slug);
      if (nextSec && channels()[curCh]?.slug === slug) {
        pinTo(root, nextSec, chStickyH(), viewScroll.get(channelScrollKey(slug, targetGroup)) || 0);
      }
    }
  }
  function renderFeed(slug, from, group = activeGroupOf(slug)) {
    if (activeGroupOf(slug) !== group) return;
    const host = hostOf(slug); if (!host) return;
    const st = activeStreamOf(slug, group);
    if (!st) return;
    const feedEl = host.querySelector('.feed');
    const list = host.querySelector('.feed-list');
    keepPlace($('#channelRoot'), host, chStickyH(), () => {
      const existingEmpty = host.querySelector('[data-group-empty]');
      const shouldShowGroupEmpty = Boolean(group && st.loaded && !st.loading && !st.error && !st.list.length);
      if (shouldShowGroupEmpty) {
        if (!existingEmpty && feedEl) feedEl.insertAdjacentHTML('afterbegin', GROUP_EMPTY_HTML);
      } else if (existingEmpty) {
        existingEmpty.remove();
      }
      list.insertAdjacentHTML('beforeend', channelRowsHTML(st.list.slice(from), from));
      host.querySelector('.feed-foot').innerHTML = feedFooter(slug, group);
      gateChannels();
    });
    fixBrokenThumbs(list); settleChunks(list); markRead(list); syncCardFavs(list); applyReadFilter(); syncSelectedRow(articleId); syncWorkbenchUnread();
    repin(); observeSentinels();
  }
  /* 配图真实尺寸：数据没带宽高时由浏览器量，量到的记在本机。首屏几张在渲染前先量（限时），量不到就放小图；
     后面的图加载后发现够大，只在卡片还没进视口（或整段没显示）时换成大图，读者眼前的内容不跳 */
  const SIZE_KEY = 'rebang-v11-img-sizes', SIZE_KEEP = 300, PROBE_N = 4, PROBE_MS = 900;
  let sizeRows = [], sizeSave = 0;
  try { sizeRows = JSON.parse(localStorage.getItem(SIZE_KEY) || '[]').filter(Array.isArray); } catch (e) { sizeRows = []; }
  sizeRows.forEach(r => L.rememberImageSize(...r));
  function noteSize(url, w, h) {
    if (!(w > 0 && h > 0) || L.imageSize({url})) return;
    L.rememberImageSize(url, w, h);
    sizeRows.push([url, w, h]); sizeRows = sizeRows.slice(-SIZE_KEEP);
    clearTimeout(sizeSave);
    sizeSave = setTimeout(() => { try { localStorage.setItem(SIZE_KEY, JSON.stringify(sizeRows)); } catch (e) { /* 隐私模式 */ } }, 500);
  }
  function measureImage(url) {
    return new Promise(done => {
      const im = new Image();
      const end = () => { clearInterval(poll); noteSize(url, im.naturalWidth, im.naturalHeight); done(); };
      const poll = setInterval(() => { if (im.naturalWidth) end(); }, 40);   // 图头到了就有尺寸，不必等整张下完
      im.onload = im.onerror = end;
      im.src = url;
    });
  }
  function measureFirst(slug) {
    const urls = ch[slug].list.slice(0, PROBE_N).map(it => it.image).filter(im => L.thumbOk(im) && !L.imageSize(im)).map(im => im.url);
    return Promise.all(urls.map(measureImage));
  }
  async function measureFirstScreen(slug = channels()[0]?.slug) {
    if (slug && ch[slug]) await Promise.race([measureFirst(slug), new Promise(r => setTimeout(r, PROBE_MS))]);
  }
  function measureHiddenChannels() {
    channels().slice(1).forEach(c => measureFirst(c.slug).then(() => $$('.feed-row', hostOf(c.slug) || document.createElement('div')).slice(0, PROBE_N).forEach(promoteRow)));
  }
  function promoteRow(row) {
    const it = items.get(row.dataset.id);
    if (!it || row.matches('.cover, .noimg, .is-lead, .is-grid-card, .is-num-row') || !L.coverOk(it.image)) return;
    if (!row.closest('[hidden]') && row.getBoundingClientRect().top < $('#channelRoot').getBoundingClientRect().bottom) return;
    const box = document.createElement('div');
    box.innerHTML = L.feedRowHTML(it);
    fixBrokenThumbs(box); markRead(box); syncCardFavs(box);
    row.replaceWith(box.firstElementChild);
  }
  function thumbLoaded(img) {
    const row = img.closest('.feed-row'); if (!row) return;
    const url = img.dataset.zoom || img.getAttribute('src') || '';
    noteSize(url, img.naturalWidth, img.naturalHeight);
    if (row.classList.contains('is-lead')) {
      if (Math.min(img.naturalWidth || 0, img.naturalHeight || 0) < L.LEAD_MIN_SHORT_EDGE) {
        row.classList.add('lead-typographic');
        row.classList.remove('has-lead-img');
      }
      return;
    }
    if (row.matches('.cover')) return;
    img.closest('.thumb').classList.toggle('tiny', L.tinyImage({url, width: img.naturalWidth, height: img.naturalHeight}));
    promoteRow(row);
  }
  function markMediaCellBroken(cell, img) {
    if (!cell || !img || cell.classList.contains('is-broken')) return;
    cell.classList.add('is-broken');
    cell.classList.remove('is-loaded');
    img.hidden = true;
    const isVid = cell.classList.contains('is-vid');
    const retries = Number(cell.dataset.mediaRetries || 0);
    const origin = L.safeHttpUrl(cell.closest('[data-origin]')?.dataset.origin || '');
    const msg = isVid ? '缩略图加载失败' : '图片暂未加载出来';
    const retryBtn = retries < 2 ? '<button type="button" class="media-retry" data-media-retry>重试</button>' : '';
    const openLink = origin ? `<a class="media-open" href="${L.esc(origin)}" target="_blank" rel="noopener noreferrer">${isVid ? '打开原视频 ↗' : '打开原帖 ↗'}</a>` : '';
    let fb = cell.querySelector('.media-fallback');
    if (!fb) {
      fb = document.createElement('div');
      fb.className = 'media-fallback';
      cell.appendChild(fb);
    }
    fb.innerHTML = `<span class="media-fb-msg">${L.esc(msg)}</span><span class="media-fb-acts">${retryBtn}${openLink}</span>`;
  }
  function retryMediaCell(cell) {
    if (!cell) return;
    const img = cell.querySelector('img');
    if (!img) return;
    const retries = Number(cell.dataset.mediaRetries || 0);
    if (retries >= 2) return;
    const origSrc = img.dataset.origSrc || img.getAttribute('src') || '';
    if (!origSrc) return;
    img.dataset.origSrc = origSrc;
    cell.dataset.mediaRetries = String(retries + 1);
    cell.classList.remove('is-broken');
    cell.querySelector('.media-fallback')?.remove();
    img.hidden = false;
    img.src = '';
    img.src = origSrc;
  }
  function fixBrokenThumbs(scope) {
    $$('.feed-row .thumb img, .brow .thumb img', scope).forEach(img => {
      if (img._bound) return; img._bound = true;
      if (img.complete && img.naturalWidth) thumbLoaded(img);
      else img.addEventListener('load', () => thumbLoaded(img), {once: true});
      img.addEventListener('error', () => { const row = img.closest('.feed-row, .brow'), th = img.closest('.thumb'); if (th) th.remove(); if (row) { row.classList.add('noimg'); row.classList.remove('cover', 'has-lead-img'); if (row.classList.contains('is-lead')) row.classList.add('lead-typographic'); } }, {once: true});
    });
    $$('.media-grid .cell img', scope).forEach(img => {
      if (img._gridBound) return; img._gridBound = true;
      const cell = img.closest('.cell');
      if (!cell) return;
      const isSingleImg = Boolean(cell.closest('.media-grid.n1')) && !cell.classList.contains('is-vid');
      const onLoaded = () => {
        cell.classList.add('is-loaded');
        cell.classList.remove('is-broken');
        cell.querySelector('.media-fallback')?.remove();
        img.hidden = false;
        if (isSingleImg && img.naturalHeight > 0 && img.naturalWidth / img.naturalHeight >= 2.2) img.classList.add('is-wide-banner');
      };
      if (img.complete && img.naturalWidth > 0) onLoaded();
      img.addEventListener('load', onLoaded);
      img.addEventListener('error', () => markMediaCellBroken(cell, img));
    });
  }
  async function loadMore(slug, group = activeGroupOf(slug), opts = {}) {
    const st = activeStreamOf(slug, group);
    if (!st) return;
    const epoch = dataEpoch;
    const before = st.list.length;
    const manual = Boolean(opts && opts.manual);
    if (manual && !st.loading && activeGroupOf(slug) === group) {
      const foot = hostOf(slug)?.querySelector('.feed-foot');
      if (foot) foot.innerHTML = `<div class="load-hint" role="status" data-load="${L.esc(slug)}">正在加载…</div>`;
    }
    let triedRecovery = false;
    if (manual && st.stale) {
      triedRecovery = true;
      if (await recoverChannelBuild(epoch, {slug, group, manual: true})) return;
    }
    if (!(await loadPage(slug, group, {fresh: manual, timeoutMs: manual ? BOOT_TIMEOUT : undefined}))) {
      if (epoch === dataEpoch && st.stale && !triedRecovery) {
        if (await recoverChannelBuild(epoch, {slug, group, manual})) return;
      }
      if (epoch !== dataEpoch || !st.error) return;
    }
    if (epoch !== dataEpoch || activeGroupOf(slug) !== group) return;
    if (!group && before > 0 && before < 5) {
      renderChannelSection(slug);
      repin();
    } else {
      renderFeed(slug, before, group);
    }
  }
  let chObs = null;
  function bindLoaders() {
    if (chObs) chObs.disconnect();
    chObs = makeLoader($('#channelRoot'), el => { if (el.dataset.ch) loadMore(el.dataset.ch, el.dataset.group || ''); }, chStickyH);
    observeSentinels();
  }
  function observeSentinels() { if (chObs) $$('#channelRoot .sentinel').forEach(el => { if (!el._obs) { el._obs = true; chObs.observe(el); } }); }
  /* 顶栏标题跟随当前段；收缩只改字号，滚动容器的位置保持稳定。 */
  let curCh = 0, spyRaf = 0;
  function spyChannels() {
    if (spyRaf) return;
    spyRaf = requestAnimationFrame(() => {
      spyRaf = 0;
      const root = $('#channelRoot');
      if (currentView() !== 'channels') return;
      const top = root.getBoundingClientRect().top + chStickyH();
      const sections = chSections();
      if (!(pin && pin.scroller === root && performance.now() < pin.until)) {
        let at = 0;
        const atBottom = root.scrollTop > 0 && root.scrollTop + root.clientHeight >= root.scrollHeight - 4;
        sections.forEach((sec, i) => {
          if (!sec.hidden && (atBottom || sec.getBoundingClientRect().top <= top + 8)) at = i;
        });
        if (at !== curCh || root.dataset.cur === undefined) {
          const prevSlug = channels()[curCh]?.slug || '';
          const nextSlug = channels()[at]?.slug || '';
          if (prevSlug && prevSlug !== nextSlug) resetChannelGroupIfNeeded(prevSlug);
          curCh = at;
          root.dataset.cur = nextSlug;
          updateTopName();
        }
      }
      const section = sections[curCh];
      $('#top').classList.toggle('channel-compact', !!section && top - section.getBoundingClientRect().top >= 24);
    });
  }
  function jumpChannel(i, dir, opts = {}) {
    const cs = channels(), root = $('#channelRoot');
    if (i < 0 || i >= cs.length) { toast(i < 0 ? '已经是第一个频道。' : '已经是最后一个频道。'); return false; }
    const prevSlug = cs[curCh]?.slug || '';
    const targetSlug = cs[i].slug;
    if (i !== curCh && currentView() === 'channels') saveCurrentChannelScroll();
    if (i !== curCh && !(opts && opts.keepGroup)) {
      resetChannelGroupIfNeeded(prevSlug);
      resetChannelGroupIfNeeded(targetSlug);
    }
    chRevealed.add(targetSlug); gateChannels();
    const targetSt = activeStreamOf(targetSlug);
    if (targetSt && !targetSt.loaded && !targetSt.loading && !targetSt.error && targetSt.page < targetSt.pages) {
      loadBackgroundChannel(targetSlug, dataEpoch, dataEpoch > 0);
    }
    curCh = i; root.dataset.cur = targetSlug;
    renderChGroupBar(true);
    const sec = hostOf(targetSlug);
    const savedOffset = opts && opts.restoreSaved ? (viewScroll.get(channelScrollKey(targetSlug)) || 0) : 0;
    pinTo(root, sec, chStickyH(), savedOffset);
    updateTopName(); spyChannels();
    if (opts && opts.userSwitch) syncDetailOnStreamSwitch({view: 'channels', channel: targetSlug, group: activeGroupOf(targetSlug)}, 'user_switch');
    slideIn(sec, dir);
    return true;
  }

  /* ---------- 博主（一条长流：平台按顶部图标从左到右；点某个人 = 这个平台按人分段，从这个人开始） ---------- */
  function platIcon(p) { return L.platformIcon(p.id, 20, 'tile', 'plat-ico'); }
  function platOf(id) { return bloggers?.platforms.find(p => p.id === id); }
  function inferBriefPlatformId(ref) {
    const pid = String(ref?.platform_id || '').trim().toLowerCase();
    if (pid) return pid;
    const rawPlat = String(ref?.platform || '').trim().toLowerCase();
    const labelMap = {
      x: 'x', '推特': 'x', twitter: 'x',
      telegram: 'telegram', '电报': 'telegram',
      blog: 'blog', '博客': 'blog',
      weibo: 'weibo', '微博': 'weibo',
      wechat: 'wechat', '公众号': 'wechat',
      jike: 'jike', '即刻': 'jike',
      youtube: 'youtube', '油管': 'youtube',
    };
    if (labelMap[rawPlat]) return labelMap[rawPlat];
    const itemId = String(ref?.item_id || ref?.id || '');
    const src = itemId.includes(':') ? itemId.slice(0, itemId.indexOf(':')) : '';
    const m = /^(x|blog|weibo|wechat|jike|youtube|telegram)-/.exec(src.toLowerCase());
    return m ? m[1] : '';
  }
  /** 从 bloggers.json 的 platforms[] 查找账号元信息（头像/显示名/简介），保证 items=[] 后简报与主页零退化 */
  function lookupBloggerProfile(ref) {
    if (!ref || typeof ref !== 'object') return null;
    const itemId = String(ref.item_id || ref.id || '');
    const cached = itemId ? items.get(itemId) : null;
    if (cached && cached.blogger) {
      const cb = cached.blogger;
      if (cb.avatar || cb.display_name) {
        return {
          platform: cb.platform || '',
          handle: cb.handle || '',
          display_name: cb.display_name || cb.handle || '',
          avatar: cb.avatar || null,
          bio: cb.bio || '',
        };
      }
    }
    const platforms = bloggers && Array.isArray(bloggers.platforms) ? bloggers.platforms : [];
    if (!platforms.length) return null;
    const targetPlat = inferBriefPlatformId(ref);
    const pool = targetPlat ? platforms.filter(p => p && p.id === targetPlat) : platforms;
    const searchPlats = pool.length ? pool : platforms;
    const src = itemId.includes(':') ? itemId.slice(0, itemId.indexOf(':')) : '';
    const author = String(ref.author || ref.display_name || '').trim();
    const authorLower = author.toLowerCase();
    for (const p of searchPlats) {
      const accs = Array.isArray(p?.accounts) ? p.accounts : [];
      const prefix = `${p.id}-`;
      const rawHandle = src.toLowerCase().startsWith(prefix) ? src.slice(prefix.length) : src;
      const handleLower = rawHandle.toLowerCase();
      let hit = null;
      if (handleLower) {
        hit = accs.find(a => a && String(a.handle || '').toLowerCase() === handleLower) || null;
      }
      if (!hit && authorLower) {
        hit = accs.find(a => a && (
          String(a.display_name || '').trim().toLowerCase() === authorLower
          || String(a.name || '').trim().toLowerCase() === authorLower
          || String(a.handle || '').trim().toLowerCase() === authorLower
        )) || null;
      }
      if (hit) {
        return {
          platform: p.id,
          handle: hit.handle || '',
          display_name: hit.display_name || hit.name || hit.handle || '',
          avatar: hit.avatar || null,
          bio: hit.bio || '',
        };
      }
    }
    return null;
  }
  function bloggerFilters() {
    const ordered = L.orderBloggerPlatforms(bloggers?.platforms || []);
    return [{id: 'all', name: '全部'}, ...ordered.map(p => ({...p, name: L.bloggerPlatformLabel(p.id, p.name)}))];
  }
  function emptyText(p, acc) {
    const last = (x) => x && x.last_ok_at ? `上次成功抓取：${L.fmtTime(x.last_ok_at)}。` : '还没有成功抓取过。';
    const label = p && L.bloggerPlatformLabel(p.id, p.name);
    let t;
    if (p && !p.accounts?.length && !p.count) t = `${label}：${p.reason || '本期名单为空'}。`;
    else if (p && !p.connected && p.status && p.status !== 'ok') t = `${label}暂时没有内容：${p.reason || p.status}。${last(p)}`;
    else if (p && !p.connected) t = `${label}的内容还没接上。${last(p)}`;
    else if (acc && acc.status && !['ok', 'empty'].includes(acc.status)) t = `${acc.name}暂时没有内容（${acc.reason || (acc.status === 'not_configured' ? '需要登录，还没接' : '这次没抓到')}）。${last(acc)}`;
    else if (acc) t = `${acc.name}最近没有新帖。${last(acc)}`;
    else t = '这一栏暂时还没有帖子。';
    return t.replace(/。。/g, '。');
  }
  const bloggerFeeds = new Map();
  const BL_BATCH = 30;
  let blFeed = null, blObs = null, blRequest = null, blProfileBack = null;
  let blVersion = null, blFresh = false, blRecoveryUsed = false, blFailure = null;
  let blRhythm = 'quick', blShowAtReplies = false, blHiddenAtReplies = 0;
  let blQuickAnchor = L.loadQuickAnchor(), blVideoWatch = L.loadVideoWatchMap();
  let blRhythmBeforePlat = null, blCursorId = null;
  const blExpandedDigests = new Set(), blExpandedStreaks = new Set(), blExpandedInline = new Set();
  const blScrollCtl = {lastTop: 0, accumDown: 0, accumUp: 0, anchorTimer: 0};
  function syncBloggerScrollPos(scrollTop) {
    const sub = $('#blSub') || $('#view-blogger .sub');
    const bar = $('#blTopBar');
    const target = Math.max(0, Number(scrollTop) || 0);
    clearTimeout(blScrollCtl.anchorTimer);
    blScrollCtl.anchorTimer = 0;
    blScrollCtl.accumDown = 0;
    blScrollCtl.accumUp = 0;
    if (sub) {
      sub.scrollTop = target;
      blScrollCtl.lastTop = sub.scrollTop;
    } else {
      blScrollCtl.lastTop = target;
    }
    bar?.classList.remove('is-bar-hidden');
  }
  const blLoading = '<div class="load-hint" role="status">正在加载…</div>';
  function bloggerFeed() {
    const key = JSON.stringify([blRhythm, plat, person]);
    if (!bloggerFeeds.has(key)) {
      const p = platOf(plat);
      const account = person && p?.accounts?.find(a => a.handle === person);
      let platforms;
      let streams;
      if (!p && !person && blRhythm === 'read' && bloggers.rhythm_read && Number.isInteger(bloggers.rhythm_read.total)) {
        // v4 L1：混合精读直接消费独立分页 data/blogger/rhythm-read/all/page-N.json（取消 4 平台第 1 页截断）
        streams = bloggers.rhythm_read.total > 0
          ? [{
            plat: 'rhythm-read',
            key: 'all',
            page: 0,
            pages: Math.max(1, Number(bloggers.rhythm_read.pages) || 1),
            maxPages: Infinity,
            queue: [],
          }]
          : [];
      } else {
        if (p) {
          platforms = [p];
        } else if (blRhythm === 'video') {
          platforms = bloggers.platforms.filter(x => x.id === 'youtube');
        } else if (blRhythm === 'read') {
          platforms = bloggers.platforms.filter(x => x.id !== 'youtube' && x.id !== 'telegram');
        } else {
          platforms = bloggers.platforms.filter(x => !L.READ_PLATFORMS.has(x.id) && x.id !== 'youtube' && x.id !== 'telegram');
        }
        streams = platforms.filter(x => account ? account.total : x.count).map(x => ({
          plat: x.id,
          key: account?.key || 'all',
          page: 0,
          pages: 1,
          maxPages: Infinity,
          queue: [],
        }));
      }
      bloggerFeeds.set(key, {
        rhythm: blRhythm,
        plat,
        streams,
        rows: [],
        seen: new Set(),
        dedup: L.createBloggerDedupState(),
        account,
        person,
        loading: false,
        error: false,
      });
    }
    return bloggerFeeds.get(key);
  }
  function pendingBlPage(s) { return !s.queue.length && s.page < s.pages && s.page < (s.maxPages || Infinity); }
  function bloggerFailure(error) {
    if (error instanceof StaleBuild) return 'stale';
    return navigator.onLine === false ? 'offline' : 'error';
  }
  function blErrorHTML(failure, retryLoad = false) {
    const message = {stale: '博主数据版本不一致。', offline: '网络断开了。', error: '没加载出来。'}[failure];
    const retry = retryLoad ? '<button type="button" data-bl-retry>再试一次</button>' : '';
    return `<div class="load-err" role="status">${message}${retry}<button type="button" data-bl-refresh>刷新列表</button></div>`;
  }
  function updateBlFoot(feed) {
    const foot = $('#blFoot');
    blObs?.disconnect();
    if (blRequest) foot.innerHTML = blLoading;
    else if (feed.stale && !blRecoveryUsed && currentView() === 'blogger') loadBloggerIndex(true);
    else if (blFailure) foot.innerHTML = blErrorHTML(blFailure, blFailure !== 'stale');
    else if (feed.stale || feed.error) foot.innerHTML = blErrorHTML(feed.stale ? 'stale' : feed.error, !feed.stale);
    else if (feed.streams.some(s => s.queue.length || pendingBlPage(s))) {
      foot.innerHTML = '<div class="sentinel"></div><div class="load-hint" role="status">正在加载…</div>';
      blObs = makeLoader($('#view-blogger .sub'), el => {
        if (el.isConnected && feed === blFeed && currentView() === 'blogger') loadSeg(feed);
      }, () => $('#blTopBar')?.offsetHeight || 44);
      blObs.observe(foot.firstElementChild);
    } else if (feed.rows.length) foot.innerHTML = chainFoot();
    else foot.innerHTML = `<div class="empty-plat">${L.esc(emptyText(platOf(plat), feed.account))}</div>`;
  }
  function renderBloggerRows(feed) {
    const box = $('#blRows');
    if (!box || !feed) return;
    const hidePlatform = plat !== 'all';
    const isVideoGrid = blRhythm === 'video' && !person;
    box.classList.toggle('bl-video-grid', isVideoGrid);
    box.replaceChildren();
    remember(feed.rows);
    if (isVideoGrid) {
      blHiddenAtReplies = 0;
      const html = feed.rows.map(it => L.videoGridCardHTML(it, {watch: blVideoWatch[it.id]})).join('');
      if (html) box.insertAdjacentHTML('beforeend', html);
      fixBrokenThumbs(box);
      markRead(box);
      syncCardFavs(box);
      applyReadFilter();
      syncWorkbenchUnread();
      return;
    }
    const {entries, hiddenAtReplies} = L.prepareBloggerFeedEntries(feed.rows, {
      rhythm: blRhythm,
      plat,
      person,
      showAtReplies: blShowAtReplies,
    });
    blHiddenAtReplies = hiddenAtReplies;
    const showAnchor = blRhythm === 'quick' && plat === 'all' && !person && blQuickAnchor && blQuickAnchor.id;
    let anchorInserted = false;
    const parts = [];
    for (const entry of entries) {
      if (showAnchor && !anchorInserted) {
        const hit = entry.kind === 'item'
          ? entry.item.id === blQuickAnchor.id
          : Array.isArray(entry.items) && entry.items.some(x => x && x.id === blQuickAnchor.id);
        if (hit && parts.length > 0) {
          parts.push(L.quickAnchorDividerHTML(blQuickAnchor));
          anchorInserted = true;
        }
      }
      if (entry.kind === 'digest') {
        parts.push(L.tgDigestCardHTML(entry));
      } else if (entry.kind === 'streak') {
        parts.push(L.authorStreakBarHTML(entry, pid => platOf(pid)?.name, {hidePlatform}));
      } else {
        parts.push(L.postRowHTML(entry.item, platOf(entry.item.blogger.platform)?.name, {hidePlatform}));
      }
    }
    if (!parts.length && hiddenAtReplies > 0) {
      parts.push(`<div class="empty-plat">当前已收起 ${hiddenAtReplies} 条 X 他评与转推，可在右上角筛选抽屉或上方按钮开启显示。</div>`);
    }
    for (let i = 0; i < parts.length; i += BL_BATCH) {
      box.insertAdjacentHTML('beforeend', chunkHTML(parts.slice(i, i + BL_BATCH)));
      const chunk = box.lastElementChild;
      fixBrokenThumbs(chunk); markRead(chunk); syncCardFavs(chunk);
    }
    // 恢复已展开的聚合卡、同作者折叠条与原地展开短帖
    blExpandedDigests.forEach(did => {
      const card = box.querySelector(`[data-digest-id="${CSS.escape(did)}"]`);
      const extra = card?.querySelector('[data-digest-extra]');
      const btn = card?.querySelector('[data-digest-toggle]');
      if (extra && btn) { extra.hidden = false; btn.setAttribute('aria-expanded', 'true'); btn.textContent = '收起快讯'; }
    });
    blExpandedStreaks.forEach(sid => {
      const grp = box.querySelector(`[data-streak-id="${CSS.escape(sid)}"]`);
      const listEl = grp?.querySelector('[data-streak-items]');
      const btn = grp?.querySelector('[data-streak-toggle]');
      if (listEl && btn) {
        grp.classList.add('is-open');
        listEl.hidden = false;
        btn.setAttribute('aria-expanded', 'true');
        const txt = btn.querySelector('.bl-streak-txt');
        if (txt && btn.dataset.streakAuthor && btn.dataset.streakRest) {
          txt.textContent = `收起 ${btn.dataset.streakAuthor} 其余 ${btn.dataset.streakRest} 条动态`;
        }
      }
    });
    blExpandedInline.forEach(iid => {
      const card = box.querySelector(`.tweet.brow[data-id="${CSS.escape(iid)}"]`);
      const it = items.get(iid);
      if (card && it && L.isShortBloggerPost(it)) toggleInlinePostExpand(card, it, true);
    });
    if (blCursorId) {
      const curCard = box.querySelector(`.tweet.brow[data-id="${CSS.escape(blCursorId)}"]:not([data-card-kind="digest"])`);
      if (curCard) curCard.classList.add('is-kbd-focus');
    }
    syncAtReplyNote();
    settleChunks(box);
    applyReadFilter();
    syncWorkbenchUnread();
  }
  function syncAtReplyNote() {
    const fn = $('#blFilterLineNote');
    if (!fn) return;
    const canToggle = !person && (blRhythm === 'quick' || plat === 'x');
    fn.disabled = !canToggle;
    fn.classList.toggle('is-toggle', canToggle);
    if (canToggle) {
      fn.setAttribute('aria-pressed', String(blShowAtReplies));
      const cntNote = !blShowAtReplies && blHiddenAtReplies > 0 ? `（${blHiddenAtReplies}）` : '';
      fn.textContent = blShowAtReplies ? '已显示全部 X 他评/转推 · 收起' : `已收起 X 他评/转推${cntNote} · 显示`;
    } else {
      fn.removeAttribute('aria-pressed');
      fn.textContent = blRhythm === 'read' ? '长文按队列阅读' : '16:9 裁净黑边 · 站内播放';
    }
  }
  function syncBloggerTopBar() {
    const app = $('#app');
    if (app) app.dataset.blRhythm = blRhythm;
    const view = $('#view-blogger');
    if (view) {
      view.dataset.rhythm = blRhythm;
      view.dataset.plat = plat;
    }
    const list = $('#bloggerList');
    if (list) {
      list.dataset.rhythm = blRhythm;
      list.dataset.plat = plat;
    }
    $$('#blRhythmTabs [data-rhythm]').forEach(btn => {
      const on = btn.dataset.rhythm === blRhythm;
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-selected', String(on));
    });
    const activeChip = $('#blActiveFilter');
    if (activeChip) {
      if (plat !== 'all' && !person) {
        const p = platOf(plat);
        const label = L.bloggerPlatformLabel(plat, p?.name);
        activeChip.hidden = false;
        activeChip.textContent = `${label} ×`;
        activeChip.setAttribute('aria-label', `清除平台筛选：${label}`);
      } else {
        activeChip.hidden = true;
        activeChip.textContent = '';
      }
    }
    const dot = $('#blFilterDot');
    if (dot) dot.hidden = !(plat !== 'all' || readFilter === 'unread' || blShowAtReplies);
    const mast = $('#blMasthead');
    if (mast) mast.hidden = Boolean(person);
    const fline = $('#blFilterLine');
    if (fline) {
      fline.hidden = Boolean(person);
      const fp = $('#blFilterLinePlat');
      if (fp) {
        const p = platOf(plat);
        fp.textContent = plat === 'all' ? '全部平台 ▾' : `${L.bloggerPlatformLabel(plat, p?.name)} ▾`;
      }
      syncAtReplyNote();
    }
    $('#blTopBar')?.classList.remove('is-bar-hidden');
  }
  function bloggerFilterDrawerHTML() {
    const curItems = currentViewItems();
    const curUnread = curItems.reduce((n, it) => n + (it && it.id && !readSet.has(it.id) ? 1 : 0), 0);
    const statTxt = curItems.length
      ? L.formatListStat({loaded: curItems.length, total: bloggerViewTotal(curItems), unread: curUnread, paginate: true})
      : '';
    const platButtons = bloggerFilters().map(p => {
      const on = p.id === plat;
      const ck = p.id === 'all' ? 'all' : (L.platformKey(p.id) || p.id);
      const stale = L.platformStaleNote(p);
      return `<button type="button" class="bl-f-plat${on ? ' on' : ''}" data-filter-plat="${L.esc(p.id)}" data-ch="${L.esc(ck)}" aria-pressed="${on}">${p.id === 'all' ? L.icon('all') : platIcon(p)}<span class="bl-f-name">${L.esc(p.name)}</span>${stale ? `<small class="bl-f-stale">${L.esc(stale)}</small>` : ''}${on ? L.icon('check', '', 'bl-f-chk') : ''}</button>`;
    }).join('');
    const atNote = blHiddenAtReplies > 0 ? `已收起 ${blHiddenAtReplies} 条 X 他评与转推` : '默认在列表中收起纯他评与纯转推（进个人页可见）';
    return `<div class="sh-title drawer-head"><div class="drawer-head-l"><span>平台与内容筛选</span>${statTxt ? `<small>${L.esc(statTxt)}</small>` : ''}</div><button type="button" class="drawer-close" data-act="x" aria-label="关闭筛选抽屉">${L.icon('close')}</button></div>
      <div class="bl-filter-body">
        <div class="bl-f-sec">
          <div class="bl-f-hd">按平台筛选</div>
          <div class="bl-f-grid" role="group" aria-label="按平台筛选">${platButtons}</div>
        </div>
        <div class="bl-f-sec">
          <div class="bl-f-hd">阅读筛选</div>
          <div class="bl-f-seg" role="group" aria-label="阅读状态筛选">
            <button type="button" class="bl-f-opt${readFilter === 'all' ? ' on' : ''}" data-filter-read="all" aria-pressed="${readFilter === 'all'}">最新</button>
            <button type="button" class="bl-f-opt${readFilter === 'unread' ? ' on' : ''}" data-filter-read="unread" aria-pressed="${readFilter === 'unread'}">未读</button>
          </div>
        </div>
        <div class="bl-f-sec">
          <div class="bl-f-hd">快刷降噪</div>
          <button type="button" class="bl-f-switch${blShowAtReplies ? ' on' : ''}" data-filter-at-replies role="switch" aria-checked="${blShowAtReplies}">
            <span class="bl-f-sw-l"><strong>显示 X 他评与转推</strong><small>${L.esc(atNote)}</small></span>
            <span class="bl-f-sw-pill" aria-hidden="true"></span>
          </button>
        </div>
        <div class="bl-f-foot">
          <button type="button" class="bl-f-act" data-bl-refresh>刷新列表</button>
          <button type="button" class="bl-f-act" data-filter-reset>重置筛选</button>
        </div>
      </div>`;
  }
  function openBloggerFilterDrawer() {
    $('#btnBlFilter')?.setAttribute('aria-expanded', 'true');
    openSheet(bloggerFilterDrawerHTML(), {half: true, drawer: true, label: '平台与内容筛选', cls: 'bl-filter-sheet', opener: $('#btnBlFilter')});
  }
  function renderBloggers(scrollTop = 0) {
    if (!bloggers) return;
    syncBloggerTopBar();
    const feed = blFeed = bloggerFeed();
    const profile = $('#blProfile');
    profile.hidden = !person;
    if (person) {
      const p = platOf(plat);
      const matches = it => it.blogger?.platform === plat && it.blogger.handle === person;
      const b = (feed.rows.find(matches) || (bloggers.items || []).find(matches))?.blogger;
      const acc = feed.account;
      const name = b?.display_name || acc?.display_name || acc?.name || person;
      const avSrc = b?.avatar || acc?.avatar || null;
      const av = !avSrc
        ? `<span class="bl-avatar bl-letter" aria-hidden="true">${L.esc(Array.from(name || '?')[0])}</span>`
        : L.bloggerAvatar(avSrc);
      const bio = acc?.bio || b?.bio ? `<p class="bl-bio">${L.esc(acc?.bio || b?.bio)}</p>` : '';
      profile.dataset.avTone = L.avatarTone(name);
      profile.innerHTML = `<button type="button" class="icon-btn" data-bl-back aria-label="返回博主列表">${L.icon('back')}</button>${av}<div class="bl-profile-info"><h2>${L.esc(name)}</h2><div class="meta">${L.esc(L.bloggerPlatformLabel(p.id, p.name))}</div>${bio}</div>`;
    } else profile.innerHTML = '';
    renderBloggerRows(feed);
    updateBlFoot(feed);
    syncBloggerScrollPos(scrollTop);
    renderNavTree();
    updateTopName();
  }
  class StaleBuild extends Error {}
  function validBloggerVersion(doc) {
    return typeof doc?.blogger_revision === 'string' && doc.blogger_revision &&
      Number.isFinite(window.RebangHealth.timeMs(doc.built_at));
  }
  // 索引、列表页、正文查找走同一道检查。在建立流或记入 items 之前认版；不明就停下。
  async function readBloggerJSON(path, epoch, timeoutMs, trackFind, snapshot = blVersion || meta, fresh = blFresh || epoch > 0) {
    if (!validBloggerVersion(snapshot)) throw new Error('Invalid blogger version');
    const data = await getJSON(path, fresh, timeoutMs, trackFind);
    if (epoch !== dataEpoch || !validBloggerVersion(data)) throw new Error('Invalid blogger version');
    if (data.blogger_revision !== snapshot.blogger_revision || data.built_at !== snapshot.built_at) throw new StaleBuild();
    return data;
  }
  async function loadBlPage(stream, epoch, handle) {
    const n = stream.page + 1;
    const page = await readBloggerJSON(`blogger/${stream.plat}/${stream.key}/page-${n}.json`, epoch);
    if (epoch !== dataEpoch) return;
    if (page.platform !== stream.plat || page.key !== stream.key || page.page !== n || !Number.isInteger(page.pages) ||
        page.pages < n || !Array.isArray(page.items) || page.items.some(it => !Number.isSafeInteger(it?.feed_order) || it.feed_order < 0)) throw new Error('Invalid blogger page');
    stream.page = n;
    stream.pages = page.pages;
    stream.queue = page.items.filter(it =>
      it.id
      && (stream.plat === 'rhythm-read' || it.blogger?.platform === stream.plat)
      && (!handle || it.blogger.handle === handle)
    );
  }
  async function loadSeg(feed) {
    if (!feed || feed.loading || feed.stale || blRequest || blFailure) return;
    const epoch = dataEpoch, version = blVersion;
    feed.loading = true; feed.error = false;
    const fresh = [];
    try {
      // 每条未读完的分页流都要有队首，才能知道跨平台的下一帖。
      while (fresh.length < BL_BATCH && epoch === dataEpoch) {
        const pending = feed.streams.filter(pendingBlPage);
        if (pending.length) {
          const results = await Promise.allSettled(pending.map(s => loadBlPage(s, epoch, feed.person)));
          if (epoch !== dataEpoch || version !== blVersion) return;
          if (results.some(r => r.status === 'rejected' && r.reason instanceof StaleBuild)) { feed.stale = true; break; }
          const failed = results.find(r => r.status === 'rejected');
          if (failed) { feed.error = bloggerFailure(failed.reason); break; }
          continue;
        }
        const next = feed.streams.reduce((best, s) => s.queue.length && (!best || L.comparePosts(s.queue[0], best.queue[0]) < 0) ? s : best, null);
        if (!next) break;
        const it = next.queue.shift();
        if (feed.seen.has(it.id)) continue;
        feed.seen.add(it.id);
        if (L.isDuplicateBloggerPost(it, feed.dedup)) continue;
        if (!feed.person && feed.plat === 'all' && it.blogger?.platform === 'telegram') continue;
        if (!feed.person && feed.plat === 'all' && L.bloggerRhythmOf(it) !== feed.rhythm) continue;
        fresh.push(it);
      }
    } finally {
      feed.loading = false;
    }
    if (epoch !== dataEpoch || version !== blVersion) return;
    feed.rows.push(...fresh);
    if (feed === blFeed) {
      const sub = $('#blSub') || $('#view-blogger .sub');
      let anchorId = null, anchorTop = 0;
      if (sub && sub.scrollTop > 0) {
        const subTop = sub.getBoundingClientRect().top;
        const cards = $$('#blRows .tweet.brow[data-id]:not([hidden])');
        for (const el of cards) {
          const r = el.getBoundingClientRect();
          if (r.bottom > subTop + 8) {
            anchorId = el.dataset.id;
            anchorTop = r.top;
            break;
          }
        }
      }
      renderBloggerRows(feed);
      updateBlFoot(feed);
      if (sub && anchorId) {
        const nextEl = $(`#blRows .tweet.brow[data-id="${CSS.escape(anchorId)}"]`);
        if (nextEl) {
          const delta = nextEl.getBoundingClientRect().top - anchorTop;
          if (Math.abs(delta) > 0.5) {
            sub.scrollTop += delta;
            blScrollCtl.lastTop = sub.scrollTop;
          }
        }
      }
    }
  }
  function pickRhythm(nextRhythm, scrollTop = null, opts = {}) {
    if (!L.BLOGGER_RHYTHMS.includes(nextRhythm)) return;
    if (currentView() === 'blogger') {
      const el = $('#view-blogger .sub');
      if (el) viewScroll.save(`bl:${blRhythm}:${plat}:${person || ''}`, el.scrollTop);
    }
    openSeq++;
    const rhythmChanged = blRhythm !== nextRhythm;
    blRhythm = nextRhythm;
    blRhythmBeforePlat = null;
    blCursorId = null;
    person = null;
    blProfileBack = null;
    if (plat !== 'all' && !L.platformMatchesRhythm(plat, nextRhythm)) plat = 'all';
    if (rhythmChanged && nextRhythm === 'quick') blQuickAnchor = L.loadQuickAnchor();
    syncDetailOnStreamSwitch({view: 'blogger', platform: plat, person: null}, opts.reason || 'user_switch');
    const nextScroll = typeof scrollTop === 'number' ? scrollTop : (viewScroll.get(`bl:${blRhythm}:${plat}:`) || 0);
    renderBloggers(nextScroll);
  }
  function pickPlat(id, scrollTop = null, opts = {}) {
    if (id !== 'all' && !platOf(id)) return;
    let nextRhythm = blRhythm;
    if (!opts.preserveRhythm) {
      if (id === 'all') {
        if (blRhythmBeforePlat) nextRhythm = blRhythmBeforePlat;
      } else {
        if (plat === 'all' && !blRhythmBeforePlat) blRhythmBeforePlat = blRhythm;
        nextRhythm = L.defaultRhythmForPlatform(id);
      }
    }
    if (plat === id && blRhythm === nextRhythm && !person) {
      if (id === 'all') blRhythmBeforePlat = null;
      syncDetailOnStreamSwitch({view: 'blogger', platform: id, person: null}, opts.reason || 'user_switch');
      return;
    }
    if (currentView() === 'blogger') {
      const el = $('#view-blogger .sub');
      if (el) viewScroll.save(`bl:${blRhythm}:${plat}:${person || ''}`, el.scrollTop);
    }
    openSeq++;   // 换筛选：在途的正文打开作废（不动 navSeq，深链的地址栏照常收回）
    blRhythm = nextRhythm;
    if (id === 'all') blRhythmBeforePlat = null;
    blCursorId = null;
    plat = id; person = null; blProfileBack = null;
    syncDetailOnStreamSwitch({view: 'blogger', platform: id, person: null}, opts.reason || 'user_switch');
    const nextScroll = typeof scrollTop === 'number' ? scrollTop : (viewScroll.get(`bl:${blRhythm}:${id}:`) || 0);
    renderBloggers(nextScroll);
  }
  function pickPerson(id, handle, opts = {}) {
    if (!platOf(id)) return;
    if (handle == null) { pickPlat(id, 0, opts); return; }
    if (plat === id && person === handle) {
      syncDetailOnStreamSwitch({view: 'blogger', platform: id, person: handle}, opts.reason || 'user_switch');
      return;
    }
    openSeq++;
    if (!person) blProfileBack = {rhythm: blRhythm, plat, scrollTop: $('#view-blogger .sub').scrollTop};
    plat = id; person = handle;
    blCursorId = null;
    syncDetailOnStreamSwitch({view: 'blogger', platform: id, person: handle}, opts.reason || 'user_switch');
    renderBloggers();
  }
  function leaveBlProfile() {
    const back = blProfileBack || {rhythm: blRhythm, plat, scrollTop: 0};
    blRhythm = back.rhythm || blRhythm;
    pickPlat(back.plat, back.scrollTop, {preserveRhythm: true});
    $('#blRhythmTabs .active')?.focus({preventScroll: true});
  }
  async function ensureBloggers() {
    if (!meta) return;
    if (blRequest) return blRequest;
    if (!bloggers) return loadBloggerIndex();
    if (blFeed?.stale && currentView() === 'blogger') updateBlFoot(blFeed);
  }
  function loadBloggerIndex(refresh = false, manual = false) {
    if (!meta || blRequest) return blRequest;
    const epoch = dataEpoch;
    // One cache-bypassing attempt per visit, shared by the active filters and account.
    if (refresh && !manual) blRecoveryUsed = true;
    blFailure = null;
    blObs?.disconnect();
    $('#blFoot').innerHTML = blLoading;
    const previous = blVersion || meta;
    async function fetchIndex(fresh) {
      const snapshot = fresh ? await getJSON('meta.json', true, FIND_TIMEOUT) : previous;
      if (epoch !== dataEpoch) return null;
      const data = await readBloggerJSON('bloggers.json', epoch, FIND_TIMEOUT, false, snapshot, fresh || manual || epoch > 0);
      if (!Array.isArray(data.platforms) || !Array.isArray(data.items)) throw new Error('Invalid blogger index');
      return {snapshot, data};
    }
    blRequest = (async () => {
      let result;
      try {
        try { result = await fetchIndex(refresh); }
        catch (e) {
          if (!(e instanceof StaleBuild) || epoch !== dataEpoch || refresh || blRecoveryUsed || currentView() !== 'blogger') throw e;
          blRecoveryUsed = refresh = true;
          result = await fetchIndex(true);
        }
      } catch (e) {
        if (epoch === dataEpoch) {
          blFailure = bloggerFailure(e);
          $('#blFoot').innerHTML = blErrorHTML(blFailure, blFailure !== 'stale');
        }
      } finally {
        if (epoch === dataEpoch) blRequest = null;
      }
      if (epoch !== dataEpoch || !result) return;
      const {snapshot, data} = result;
      const changed = previous.built_at !== snapshot.built_at || previous.blogger_revision !== snapshot.blogger_revision;
      const scrollTop = changed ? 0 : $('#view-blogger .sub').scrollTop;
      const resume = !changed && refresh && blFeed?.stale ? blFeed : null;
      if (changed) {
        // Direct detail lookups can cache posts from pages the list never rendered.
        for (const [id, it] of items) if (it.kind === 'post') items.delete(id);
        idIndex = null;
        bloggerFeeds.clear();
        if (blProfileBack) blProfileBack.scrollTop = 0;
      } else if (refresh) {
        // A fresh read of the same version can continue from its verified pages.
        for (const [key, feed] of bloggerFeeds) {
          if (feed.loading) bloggerFeeds.delete(key);
          else feed.stale = feed.error = false;
        }
      }
      if (changed || !blVersion) blVersion = snapshot;
      blFresh = refresh || blFresh;
      bloggers = data;
      remember(bloggers.items);
      if (plat !== 'all' && !platOf(plat)) { plat = 'all'; person = null; blProfileBack = null; }
      renderBloggers(scrollTop);
      if (resume === blFeed && currentView() === 'blogger') loadSeg(blFeed);
      if (manual && changed && currentView() === 'blogger') toast('有新内容，已更新。');
    })();
    return blRequest;
  }

  /* ---------- 热搜（底栏，替换原历史页） ---------- */
  function resetHotIndex() {
    hotIndex = null;
    hotIndexReq = null;
    hotIndexSeq++;
  }
  async function ensureHotIndex() {
    if (hotIndex) return hotIndex;
    if (hotIndexReq) return hotIndexReq;
    const epoch = dataEpoch;
    const seq = ++hotIndexSeq;
    let req;
    req = (async () => {
      let data;
      try { data = await getJSON('hotsearch/index.json', epoch > 0, BG_TIMEOUT, false); } catch (e) { data = {dates: []}; }
      if (epoch !== dataEpoch || seq !== hotIndexSeq || hotIndexReq !== req) return hotIndex || {dates: []};
      hotIndex = data;
      return hotIndex;
    })();
    hotIndexReq = req;
    try { return await req; } finally {
      if (hotIndexReq === req) hotIndexReq = null;
    }
  }
  function hotPayload() { return hotDay ? hotDays[hotDay] : hot; }
  /** 日期：「今天」+ 存下来的往日（「11月15日」） */
  function hotDayChips() {
    const today = (meta && meta.today) || L.beijingDate(new Date());
    const past = ((hotIndex && hotIndex.dates) || []).filter(d => d.date !== today);
    return [{date: null, label: '今天'}].concat(past.map(d => { const [, m, dd] = d.date.split('-').map(Number); return {date: d.date, label: `${m}月${dd}日`}; }));
  }
  function hotDatesHTML() {
    const chips = hotDayChips().map(c => `<button type="button" role="tab" class="chip${(c.date || null) === hotDay ? ' on' : ''}" data-hot-day="${c.date || ''}" aria-selected="${(c.date || null) === hotDay}">${L.esc(c.label)}</button>`).join('');
    const loading = !hotIndex && hotIndexReq ? '<span class="subbar-stat" data-hot-dates-loading role="status">正在加载往日…</span>' : '';
    return `<div class="dates hot-dates" id="hotDates" role="tablist" aria-label="选日期">${chips}${loading}</div>`;
  }
  function syncHotDates() {
    const bar = $('#hotDates');
    if (!bar) return false;
    bar.outerHTML = hotDatesHTML();
    return true;
  }
  /** 一行热搜的站内 id（已读变灰、长按收藏都用它）：外链地址的哈希 */
  function hotIdOf(href) { let h = 0; for (const c of String(href)) h = (h * 31 + c.charCodeAt(0)) >>> 0; return 'hot-' + h.toString(36); }
  function renderHotBody() {
    const host = $('#hotHost');
    const payload = hotPayload();
    if ((hotDay && payload === undefined) || (!hotDay && !payload && (hotRequest || (bootInFlight && !meta)))) { host.innerHTML = `<div class="hot-top">${hotDatesHTML()}</div><p class="muted" role="status">正在加载…</p>`; return; }
    if (!payload || !(payload.providers || []).length) {
      host.innerHTML = `<div class="hot-top">${hotDatesHTML()}</div>${hotDay
        ? '<p class="muted">这天没有存下热搜。</p>'
        : '<div class="load-err" role="status"><span>热搜暂时没加载出来。</span><button type="button" data-hot-retry>再试一次</button></div>'}`;
      return;
    }
    const act = (payload.providers || []).find(p => p.id === hotActive) || payload.providers.find(p => p.status === 'ok') || payload.providers[0];
    const note = hotDay && payload.generated_at ? `这是 ${L.fmtDay(hotDay + 'T12:00:00+08:00')} 最后一次抓到的榜单（${L.fmtTime(payload.generated_at)}）` :
      (act && act.status === 'ok' && (act.fetched_at || payload.generated_at) ? `${L.hotShort(act.name)} · 抓取于 ${L.fmtWhen(act.fetched_at || payload.generated_at)}` : '');
    const end = act && act.status === 'ok' && (act.items || []).length ? L.endHintHTML('hot') : '';
    const prevHotInd = host.querySelector('.hot-tabs')?._lastInd || host._lastHotInd || null;
    host.innerHTML = `${L.hotsearchHTML(payload, hotActive, false, 1000, {dates: hotDatesHTML(), note})}${end}`;
    $$('.hot-list li', host).forEach(li => { const a = li.querySelector('a'); if (a) li.dataset.hid = hotIdOf(a.href); });
    const hotTabs = host.querySelector('.hot-tabs');
    if (hotTabs) {
      const ind = hotTabs.querySelector(':scope > [data-tab-indicator]');
      const activeTab = hotTabs.querySelector('.on');
      if (prevHotInd && ind && !REDUCE.matches) {
        ind.style.transition = 'none';
        ind.style.width = prevHotInd.w + 'px';
        ind.style.transform = `translateX(${prevHotInd.x}px)`;
        ind.style.opacity = '1';
        void ind.offsetWidth;
        ind.style.transition = '';
        hotTabs._indReady = true;
      }
      moveTabIndicator(hotTabs, activeTab, !prevHotInd);
      host._lastHotInd = hotTabs._lastInd || null;
    }
    markRead(host);
  }
  // 注意：不要在 #view-hot 这类外层容器上挂 data-hot-day——点击委托按 closest('[data-hot-day]') 找日期，
  // 外层带了它，点热搜页任何空白处都会被当成「选了某天」（2026-12-10 线上「这天没有存下热搜」）。
  async function renderHot() {
    if (!hot && !hotRequest && meta && hotAttemptedEpoch !== dataEpoch) {
      loadCurrentHot(dataEpoch, dataEpoch > 0, true);
    }
    const idxPromise = !hotIndex ? ensureHotIndex() : null;
    const idxEpoch = dataEpoch;
    const idxSeq = hotIndexSeq;
    renderHotBody();
    if (idxPromise) {
      await idxPromise;
      if (idxEpoch === dataEpoch && idxSeq === hotIndexSeq && currentView() === 'hot') {
        if (!syncHotDates()) renderHotBody();
      }
    }
  }
  function retryCurrentHot() {
    if (hotDay || hotRequest || (!meta && bootInFlight)) return;
    if (!meta) {
      resetHotIndex();
      runBootLoad({retry: true});
      renderHotBody();
      return;
    }
    hot = null;
    loadCurrentHot(dataEpoch, true, true, {recoverStale: true});
    renderHotBody();
  }
  async function pickHotDay(day) {
    hotDay = /^\d{4}-\d{2}-\d{2}$/.test(day || '') ? day : null;  // 只认 YYYY-MM-DD，其余一律回到「今天」
    renderHot();
    if (hotDay && hotDays[hotDay] === undefined) {
      try { hotDays[hotDay] = await getJSON(`hotsearch/${hotDay}.json`); } catch (e) { hotDays[hotDay] = null; }
      if (hotDay === day) renderHotBody();
    }
  }

  /* ---------- 旧「查看更多」整页链接（#/more/ch:<频道> 或 #/more/bl:<平台>:<人>）：直接跳到长流里那一段 ---------- */
  async function openMoreLink(key) {
    const [type, a, b] = String(key).split(':');
    if (type === 'ch') {
      const slug = a === 'world' ? 'current' : a;  // 2026-11-28 环球并入时事，旧链接落到时事
      const i = channels().findIndex(c => c.slug === slug);
      showView('channels');
      if (i >= 0) jumpChannel(i);
    } else if (type === 'bl') {
      showView('blogger');
      await ensureBloggers();
      const p = platOf(a);
      if (!p) return;
      const acc = b && b !== 'all' ? p.accounts?.find(x => x.key === b) : null;
      pickPerson(p.id, acc?.handle);
    }
  }

  /* ---------- 视图与功能挂载 ---------- */
  const MOUNT_EL = {favorites: '#view-favorites', search: '#search-panel', brief: '#view-brief', learn: '#view-learn'};
  const PLACEHOLDER = {favorites: '收藏功能还没接入。', brief: '每日简报功能还没接入。', learn: '学习地图功能还没接入。'};
  const LEARN_MAP_EXPIRES_AT = '2027-01-11T00:00:00+08:00';
  const LEARN_MAP_EXPIRES_MS = Date.parse(LEARN_MAP_EXPIRES_AT);
  function parseBriefHash(hash) {
    const m = /^#\/brief(?:\/(\d{4}-\d{2}-\d{2}))?$/.exec(String(hash || ''));
    return m ? {date: m[1] || null} : null;
  }
  function parseLearnHash(hash) {
    return /^#\/learn$/.test(String(hash || '')) ? {learn: true} : null;
  }
  function isLearnExpiredClient() {
    if (window.RebangLearnMap && typeof window.RebangLearnMap.isLearnMapExpired === 'function') {
      return window.RebangLearnMap.isLearnMapExpired();
    }
    return Date.now() >= LEARN_MAP_EXPIRES_MS;
  }
  function canShowBriefLearnEntry() {
    if (window.RebangLearnMap && typeof window.RebangLearnMap.shouldShowBriefLearnEntry === 'function') {
      return window.RebangLearnMap.shouldShowBriefLearnEntry(meta);
    }
    return !isLearnExpiredClient() && Boolean(meta && typeof meta.learn_map_issue_date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(meta.learn_map_issue_date));
  }
  function canShowDeskLearnEntry() {
    if (window.RebangLearnMap && typeof window.RebangLearnMap.shouldShowDeskLearnEntry === 'function') {
      return window.RebangLearnMap.shouldShowDeskLearnEntry(meta, {activeView: currentView()});
    }
    if (isLearnExpiredClient()) return false;
    return canShowBriefLearnEntry() || currentView() === 'learn';
  }
  function createFallbackLearnIcon() {
    const NS = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('class', 'ico ico-learn');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.6');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    const poly = document.createElementNS(NS, 'polygon');
    poly.setAttribute('points', '3 6 9 3 15 6 21 3 21 18 15 21 9 18 3 21');
    const l1 = document.createElementNS(NS, 'line');
    l1.setAttribute('x1', '9'); l1.setAttribute('x2', '9'); l1.setAttribute('y1', '3'); l1.setAttribute('y2', '18');
    const l2 = document.createElementNS(NS, 'line');
    l2.setAttribute('x1', '15'); l2.setAttribute('x2', '15'); l2.setAttribute('y1', '6'); l2.setAttribute('y2', '21');
    svg.append(poly, l1, l2);
    return svg;
  }
  function syncLearnEntries() {
    const deskNav = $('.desk-nav');
    const showDesk = canShowDeskLearnEntry();
    const showBrief = canShowBriefLearnEntry();
    if (deskNav) {
      let btn = $('#navLearnBtn');
      if (showDesk) {
        if (!btn) {
          btn = document.createElement('button');
          btn.className = 'nav-item';
          btn.id = 'navLearnBtn';
          btn.dataset.deskView = 'learn';
          btn.type = 'button';
          btn.setAttribute('aria-label', '学习地图');
          const ico = window.RebangLearnMap && typeof window.RebangLearnMap.createLearnMapIcon === 'function'
            ? window.RebangLearnMap.createLearnMapIcon(document)
            : createFallbackLearnIcon();
          const txt = document.createElement('span');
          txt.className = 'txt';
          txt.textContent = '学习地图';
          const cnt = document.createElement('span');
          cnt.className = 'cnt';
          cnt.id = 'navLearnDate';
          btn.append(ico, txt, cnt);
          deskNav.appendChild(btn);
        }
        const on = currentView() === 'learn';
        btn.classList.toggle('on', on);
        btn.setAttribute('aria-current', on ? 'page' : 'false');
        const dateEl = $('#navLearnDate');
        if (dateEl) {
          const d = meta && typeof meta.learn_map_issue_date === 'string' ? meta.learn_map_issue_date : '';
          dateEl.textContent = /^\d{4}-\d{2}-\d{2}$/.test(d) ? d.slice(5) : '';
        }
      } else if (btn) {
        btn.remove();
      }
    }
    mounted.brief?.syncLearnEntry?.(showBrief);
  }
  function onLearnExpired() {
    learnMapDoc = null;
    learnMapReq = null;
    const viewEl = $('#view-learn');
    if (viewEl) viewEl.replaceChildren();
    if (currentView() === 'learn') {
      showView('channels', true);
    }
    if (parseLearnHash(location.hash)) {
      history.replaceState({home: true}, '', location.pathname + location.search);
    }
    syncLearnEntries();
  }
  function openLearn(opts = {}) {
    setNavDrawer(false);
    closeSheet();
    closeMenu();
    if ($('#healthView')?.open) closePanel();
    if ($('#search-panel')?.classList.contains('on')) mounted.search?.close?.();
    if (isLearnExpiredClient()) {
      onLearnExpired();
      return;
    }
    openSeq++; navSeq++;
    const fromBrief = Boolean(opts.fromBrief || (!opts.fromPop && currentView() === 'brief'));
    if (!opts.fromPop) learnReturnView = fromBrief ? 'brief' : 'channels';
    showView('learn');
    if (!opts.fromPop) {
      if (opts.replace) history.replaceState({learn: true, pushed: false, fromBrief}, '', '#/learn');
      else history.pushState({learn: true, pushed: true, fromBrief}, '', '#/learn');
    }
    const handle = mountFeature('learn');
    if (handle && typeof handle.open === 'function') handle.open();
    syncLearnEntries();
  }
  function leaveLearn(opts = {}) {
    const backToBrief = Boolean((history.state && history.state.fromBrief) || learnReturnView === 'brief');
    if (!opts.fromPop && !opts.replace && history.state && history.state.learn && history.state.pushed) {
      history.back();
      return;
    }
    showView(backToBrief && !opts.replace ? 'brief' : 'channels');
    if (!opts.fromPop && parseLearnHash(location.hash)) {
      history.replaceState({home: true}, '', location.pathname + location.search);
    }
    syncLearnEntries();
  }
  function briefHash(date) {
    return date ? `#/brief/${date}` : '#/brief';
  }
  function openBrief(date = null, opts = {}) {
    openSeq++; navSeq++;
    const targetDate = date || null;
    pendingBriefDate = targetDate;
    showView('brief');
    if (!opts.fromPop) {
      if (opts.replace) history.replaceState({brief: true, date: targetDate}, '', briefHash(targetDate));
      else history.pushState({brief: true, date: targetDate}, '', briefHash(targetDate));
    }
    const handle = mountFeature('brief');
    if (handle && typeof handle.open === 'function') {
      pendingBriefDate = null;
      handle.open(targetDate);
    }
  }
  function leaveBrief(opts = {}) {
    showView('channels');
    if (!opts.fromPop) {
      if (history.state && history.state.brief) history.back();
      else if (parseBriefHash(location.hash)) history.replaceState({home: true}, '', location.pathname + location.search);
    }
  }
  function mountFeature(name) {
    const el = $(MOUNT_EL[name]);
    if (!el) return null;
    if (mounted[name]) { const h = mounted[name]; if (h && typeof h.refresh === 'function' && name !== 'brief' && name !== 'learn') h.refresh(); return h; }
    if (!registry[name]) {
      if (PLACEHOLDER[name] && !el.innerHTML.trim()) el.innerHTML = `<div class="sub"><p class="muted">${PLACEHOLDER[name]}</p></div>`;
      return null;
    }
    if (name === 'search' && ctx.searchButton) ctx.searchButton.onclick = null;
    el.innerHTML = '';
    mounted[name] = registry[name](el, ctx) || {};
    return mounted[name];
  }
  function currentView() { const v = $$('.view').find(el => el.classList.contains('on')); return v ? v.id.replace('view-', '') : 'channels'; }
  function syncMiniRail(activeView = currentView()) {
    const dialog = $('#healthView');
    const subsOpen = Boolean(dialog && dialog.open && dialog.dataset.page === 'subs');
    $$('#miniRail [data-rail-view]').forEach(b => {
      const on = !subsOpen && b.dataset.railView === activeView;
      b.classList.toggle('on', on);
      b.setAttribute('aria-current', on ? 'page' : 'false');
    });
    const subsBtn = $('#railSubsBtn');
    if (subsBtn) {
      subsBtn.classList.toggle('on', subsOpen);
      subsBtn.setAttribute('aria-current', subsOpen ? 'page' : 'false');
    }
  }
  function syncDetailOnStreamSwitch(overrides = {}, reason = 'user_switch') {
    if (!articleOpen) return false;
    const view = overrides.view !== undefined ? overrides.view : currentView();
    const channel = overrides.channel !== undefined ? overrides.channel : (channels()[curCh]?.slug || '');
    const group = overrides.group !== undefined ? overrides.group : (view === 'channels' ? activeGroupOf(channel) : '');
    const platform = overrides.platform !== undefined ? overrides.platform : plat;
    const targetPerson = overrides.person !== undefined ? overrides.person : person;
    const it = artItem || (articleId ? items.get(articleId) : null);
    const target = {
      view,
      channel,
      group,
      sourceGroups: meta?.source_groups,
      platform,
      person: targetPerson,
      isFavorite: view === 'favorites' ? (Boolean(vaultArticleDetail) || safeIsFav(it?.id || articleId, it)) : undefined,
    };
    if (L.shouldClearDetailOnStreamSwitch({
      isSplitPane: isWideWorkbench(),
      articleOpen,
      item: it,
      target,
      reason,
    })) {
      closeArticle({skipRestore: true, replaceHash: true});
      return true;
    }
    return false;
  }
  function showView(name, keepArticle) {
    const prev = currentView();
    if (prev !== name) saveCurrentViewScroll(prev);
    $$('.view').forEach(v => v.classList.toggle('on', v.id === 'view-' + name));
    $$('.tabbar button').forEach(b => { b.classList.toggle('on', b.dataset.view === name); b.setAttribute('aria-current', b.dataset.view === name ? 'page' : 'false'); });
    $$('.desk-nav button').forEach(b => { b.classList.toggle('on', b.dataset.deskView === name); b.setAttribute('aria-current', b.dataset.deskView === name ? 'page' : 'false'); });
    syncMiniRail(name);
    $('#app').dataset.tab = name;
    setNavDrawer(false);
    updateTopName();
    if (prev === 'brief' && name !== 'brief' && name !== 'learn' && !keepArticle && parseBriefHash(location.hash)) {
      history.replaceState({home: true}, '', location.pathname + location.search);
    }
    if (prev === 'learn' && name !== 'learn' && name !== 'brief' && !keepArticle && parseLearnHash(location.hash)) {
      history.replaceState({home: true}, '', location.pathname + location.search);
    }
    if (name === 'channels') { spyChannels(); syncCardFavs(); applyReadFilter(); requestAnimationFrame(() => syncChBar(true)); }
    if (name === 'blogger') {
      if (prev !== 'blogger') blQuickAnchor = L.loadQuickAnchor();
      if (prev !== 'blogger') blVideoWatch = L.loadVideoWatchMap();
      if (prev !== 'blogger' && !blRequest) blRecoveryUsed = false;
      syncBloggerTopBar();
      ensureBloggers();
      syncCardFavs();
      applyReadFilter();
    }
    if (name === 'hot') renderHot();
    if (name === 'favorites') {
      const h = mountFeature(name);
      if (h && typeof h.onViewShown === 'function') h.onViewShown();
    }
    if (name === 'brief') mountFeature(name);
    if (name === 'learn') mountFeature(name);
    if (prev !== name && name !== 'channels' && name !== 'brief' && name !== 'learn') {
      const saved = name === 'blogger' ? viewScroll.get(`bl:${blRhythm}:${plat}:${person || ''}`) : viewScroll.get(`v:${name}`);
      if (saved !== null) {
        const scroller = scrollTopOf(name);
        if (scroller) requestAnimationFrame(() => {
          if (name === 'blogger') syncBloggerScrollPos(saved);
          else scroller.scrollTop = saved;
        });
      }
    }
    syncLearnEntries();
    syncWorkbenchUnread();
    if (!keepArticle) {
      if (isWideWorkbench()) syncDetailOnStreamSwitch({view: name}, 'user_switch');
      else closeArticle({skipRestore: true});   // 切页关闭正文时不倒回旧视图
    }
  }

  /* ---------- 正文（整页）与返回原位 ---------- */
  let pendingBriefBack = null;
  let pendingLearnBack = null;
  function captureScroll(briefCard, learnCard) {
    const root = $('#channelRoot');
    const st = {view: currentView(), mode, search: $('#search-panel').classList.contains('on')};
    if (briefCard) st.brief = briefCard;
    if (learnCard) st.learn = learnCard;
    st.bannersX = $$('.banner-rail').map(c => c.scrollLeft);
    st.pagerY = root.scrollTop;
    st.epoch = dataEpoch; st.chSlug = channels()[curCh]?.slug;
    st.subY = $$('.view.on .sub, .view.on [class*="sub"]').map(s => s.scrollTop);
    st.searchY = $$('#search-panel .sub').map(s => s.scrollTop);
    return st;
  }
  let restoreScrollToken = 0;
  let cancelPendingRestoreScroll = null;
  function cancelRestoreScroll() {
    restoreScrollToken++;
    if (cancelPendingRestoreScroll) {
      const fn = cancelPendingRestoreScroll;
      cancelPendingRestoreScroll = null;
      fn();
    }
  }
  function restoreScroll(st) {
    cancelRestoreScroll();
    if (!st) return;
    const token = restoreScrollToken;
    if (st.brief && currentView() === 'brief') {
      mounted.brief?.restore?.(st.brief);
      return;
    }
    if (st.learn && currentView() === 'learn') {
      mounted.learn?.restore?.(st.learn);
      return;
    }
    if (st.view && currentView() !== st.view) showView(st.view, true);
    if (st.epoch !== undefined && st.epoch !== dataEpoch && st.view === 'channels') {
      // 看正文时数据换了一版（频道数、条目位置都可能变）：旧像素和轮播下标不可信，回到原来那个频道的开头
      const want = st.chSlug === 'world' ? 'current' : st.chSlug;
      const i = Math.max(0, channels().findIndex(c => c.slug === want));
      const rafId = requestAnimationFrame(() => {
        if (token !== restoreScrollToken) return;
        cancelPendingRestoreScroll = null;
        jumpChannel(i);
      });
      cancelPendingRestoreScroll = () => cancelAnimationFrame(rafId);
      if (st.search) $('#search-panel').classList.add('on');  // 从搜索结果进来的，搜索层照样回来
      return;
    }
    if (isWideWorkbench() && !st.search && !st.brief && !st.learn && (!st.view || st.view === currentView()) && (st.epoch === undefined || st.epoch === dataEpoch)) {
      return;
    }
    const lastApplied = new Map();
    const recordApplied = el => {
      if (el) lastApplied.set(el, {top: el.scrollTop, left: el.scrollLeft});
    };
    const apply = () => {
      const root = $('#channelRoot');
      if (root) {
        root.scrollTop = st.pagerY || 0;
        recordApplied(root);
        const rails = $$('.banner-rail');
        (st.bannersX || []).forEach((x, i) => {
          if (rails[i]) { rails[i].scrollLeft = x; recordApplied(rails[i]); }
        });
      }
      const subs = $$('.view.on .sub, .view.on [class*="sub"]');
      const blSubEl = $('#blSub') || $('#view-blogger .sub');
      (st.subY || []).forEach((y, i) => {
        if (subs[i]) {
          if (subs[i] === blSubEl) syncBloggerScrollPos(y);
          else subs[i].scrollTop = y;
          recordApplied(subs[i]);
        }
      });
      if (st.search) {
        $('#search-panel').classList.add('on');
        const ss = $$('#search-panel .sub');
        (st.searchY || []).forEach((y, i) => {
          if (ss[i]) { ss[i].scrollTop = y; recordApplied(ss[i]); }
        });
      }
    };
    apply();
    let raf1 = 0, raf2 = 0;
    const onUserScroll = e => {
      if (e.type === 'scroll' && e.target && lastApplied.has(e.target)) {
        const prev = lastApplied.get(e.target);
        lastApplied.delete(e.target);
        if (Math.abs(e.target.scrollTop - prev.top) <= 1 && Math.abs(e.target.scrollLeft - prev.left) <= 1) return;
      }
      cancelRestoreScroll();
    };
    const cleanup = () => {
      if (raf1) { cancelAnimationFrame(raf1); raf1 = 0; }
      if (raf2) { cancelAnimationFrame(raf2); raf2 = 0; }
      document.removeEventListener('scroll', onUserScroll, true);
      document.removeEventListener('wheel', onUserScroll, true);
      document.removeEventListener('touchstart', onUserScroll, true);
      lastApplied.clear();
    };
    cancelPendingRestoreScroll = cleanup;
    document.addEventListener('scroll', onUserScroll, {capture: true, passive: true});
    document.addEventListener('wheel', onUserScroll, {capture: true, passive: true});
    document.addEventListener('touchstart', onUserScroll, {capture: true, passive: true});
    raf1 = requestAnimationFrame(() => {
      raf1 = 0;
      if (token !== restoreScrollToken) return;
      raf2 = requestAnimationFrame(() => {
        raf2 = 0;
        if (token !== restoreScrollToken) return;
        cancelPendingRestoreScroll = null;
        cleanup();
        apply();
      });
    });
  }
  /** TG 评论楼：讨论组公开挂件里能看到的评论，按时间从早到晚；楼中楼显示「回复 某人」和被回复的原话。
   *  先放 COMMENT_FOLD 条，其余点「展开」再显示；没有公开评论就不出这一块，不编。 */
  const COMMENT_FOLD = 10;
  function commentsHTML(it) {
    const tg = it.tg || {};
    const list = tg.comments || [];
    if (!list.length) return '';
    const total = tg.comments_total && tg.comments_total > list.length ? tg.comments_total : list.length;
    const note = total > list.length ? `共 ${L.esc(L.fmtN(total))} 条，这里是电报公开页面上能看到的最近 ${list.length} 条。` : `共 ${list.length} 条，来自电报公开页面。`;
    const base = (it.url || '').split('?')[0];
    const rows = list.map((c, i) => {
      const name = (c.display_name || '').trim() || '匿名';
      const reply = c.reply_to || c.reply_text ? `<div class="c-reply">${c.reply_to ? `<b>${L.esc(c.reply_to)}</b>` : ''}${c.reply_text ? `<span>${L.esc(c.reply_text)}</span>` : ''}</div>` : '';
      const when = c.published_at ? `<span class="meta">${L.esc(L.fmtListTime(c.published_at))}</span>` : '';
      const link = base && Number.isInteger(c.id) ? ` <a class="meta c-open" href="${L.esc(base)}?comment=${c.id}" target="_blank" rel="noopener">原楼</a>` : '';
      const hotTag = c.is_hot === true ? '<span class="hc-tag">热评</span>' : '';
      return `<div class="comment${i < list.length - COMMENT_FOLD ? ' c-fold' : ''}${c.is_hot === true ? ' is-hot' : ''}"><span class="av letter" data-av-tone="${L.avatarTone(name)}">${L.esc(Array.from(name)[0])}</span><div class="c-main"><div class="nm c-nm">${hotTag}${L.esc(name)}${c.reply_to ? ' <span class="meta">回复</span>' : ''} ${when}${link}</div>${reply}<div class="t-body">${L.esc(c.text)}</div></div></div>`;
    }).join('');
    const hidden = Math.max(0, list.length - COMMENT_FOLD);
    const more = hidden ? `<button type="button" class="more-btn c-more" data-cmt-more>展开更早的 ${hidden} 条</button>` : '';
    return `<section class="tg-comments${hidden ? ' folded' : ''}" data-tg-comments><h4>评论楼 <span class="meta">${L.esc(L.fmtN(total))}</span></h4><p class="cmt-note">${note}<a href="${L.esc(it.url)}" target="_blank" rel="noopener">在电报看全部</a></p>${more}${rows}</section>`;
  }
  /* 新闻正文页（v16）：大标题 → 来源行（首字 / 名字 / 完整时间）→ 机器翻译标记 + 看原文 → 配图 → 正文（字号可调）→ 引用卡、互动、评论。
     博主帖子全平台走 L.postDetailHTML 一套骨架。 */
  function artMeta(it, d) {
    const name = it.source_name || '';
    const chLabel = L.channelName(it.channel);
    const stats = L.readingStats(it, d);
    const tmParts = [chLabel, L.fmtItemFullTime(it), stats.text].filter(Boolean);
    return `<div class="d-meta" data-av-tone="${L.sourceTone(it)}"><span class="av letter">${L.esc(Array.from(name || '?')[0])}</span><div class="d-who"><div class="nm">${L.esc(name)}</div><div class="tm">${L.esc(tmParts.join(' · '))}</div></div>${it.highlight ? '<span class="mt-badge hlb">今日重点</span>' : ''}</div>`;
  }
  function paras(text, opts = {}) {
    if (L.renderDisplayParagraphs) return L.renderDisplayParagraphs(text, opts);
    return String(text || '').split(/\n+/).map(x => x.trim()).filter(Boolean).map(x => `<p>${L.esc(x)}</p>`).join('');
  }
  function mtRow(d, origHTML, origRef = '') {
    const hasOrig = Boolean(origHTML || origRef);
    if (!d.translated && !hasOrig) return '';
    const btn = hasOrig ? '<button type="button" class="orig-btn" data-art-orig aria-expanded="false">看原文</button>' : '';
    const box = origHTML
      ? `<div class="art-orig" data-art-orig-box>${origHTML}</div>`
      : origRef
        ? `<div class="art-orig" data-art-orig-box data-orig-ref="${L.esc(origRef)}"></div>`
        : '';
    return `<div class="mt-row art-tools">${d.translated ? `<span class="mt-badge">${L.esc(d.label)}</span>` : ''}${btn}</div>${box}`;
  }
  function previewDetailBannerHTML(it) {
    if (!L.isPreviewOnlyPost || !L.isPreviewOnlyPost(it)) return '';
    const safeUrl = L.safeHttpUrl(it && it.url);
    return `<div class="preview-detail-banner" data-preview-banner><span>仅预览 · 去原文读全文</span>${safeUrl ? `<a href="${L.esc(safeUrl)}" target="_blank" rel="noopener noreferrer">打开原文 ↗</a>` : ''}</div>`;
  }
  function artActions(it, opts = {}) {
    const slot = '<div class="fav-slot" data-fav-slot></div>';
    if (opts.hasPreviewBanner) return slot;
    const safeUrl = L.safeHttpUrl(it && it.url);
    const open = safeUrl ? `<a class="primary d-src" href="${L.esc(safeUrl)}" target="_blank" rel="noopener noreferrer">${L.icon('link')}${it.blogger?.platform === 'telegram' ? '在电报看全部' : '打开原文'}</a>` : '';
    return open ? `<div class="actions">${slot}${open}</div>` : slot;
  }
  function articleHTML(it) {
    if (it.kind === 'post') {
      const previewBanner = previewDetailBannerHTML(it);
      return `${L.postDetailHTML(it, {platformName: platOf(it.blogger?.platform)?.name, comments: commentsHTML(it)})}${previewBanner}${artActions(it, {hasPreviewBanner: Boolean(previewBanner)})}`;
    }
    const d = L.display(it);
    const blocks = L.articleBlocks(it, d);
    const origSub = L.originalSubtitleOf(it, d);
    const title = (d.title ? `<h3 class="art-title">${L.esc(d.title)}</h3>` : '') + (origSub ? `<p class="art-sub">${L.esc(origSub)}</p>` : '');
    const plan = L.newsDetailMediaPlan(it, d, blocks);
    const gallery = plan.kind === 'grid' ? L.mediaGrid(plan.media, it.url)
      : plan.kind === 'cover' ? `<img class="cover art-cover" src="${L.esc(plan.cover.url)}" alt="${L.esc(plan.cover.alt || '')}" data-zoom="${L.esc(plan.cover.url)}">` : '';
    const videoNote = it.tg && it.tg.video_unavailable ? `<p class="muted"><a href="${L.esc(it.url)}" target="_blank" rel="noopener">在电报查看无法内播的视频</a></p>` : '';
    const media = gallery + videoNote;
    if (d.bodyPending && !(d.blocks && d.blocks.length)) {
      // 全文译文没好时，原文照样能看
      const origHTML = L.articleOriginalHTML(it, d, {includeTitle: true});
      const origRef = origHTML ? '' : L.itemOrigRef(it);
      return `${title}${artMeta(it, d)}${mtRow(d, origHTML, origRef)}<div class="art-body-zh" data-art-zh>${media}<p class="art-pending">${L.esc(d.bodyWithheld ? '正文待译' : L.BODY_PENDING)}</p>${d.summary ? `<div class="art-text">${paras(d.summary, {title: d.title})}</div>` : ''}</div>${artActions(it)}`;
    }
    if (blocks && blocks.length) {
      // 抽出的新闻正文：按原文顺序；展示层无损去噪与降噪样式；有译文 blocks 时直接显示中文，原文可切换
      const origHTML = L.articleOriginalHTML(it, d, {includeTitle: false});
      const origRef = origHTML ? '' : L.itemOrigRef(it);
      // TG 即时预览文章：预览卡的图就是文章首图，正文里已有，不再单独放封面
      const tgOwn = !!(it.tg && it.tg.media && it.tg.media.length);
      const lead = it.tg ? (tgOwn ? media : '') : gallery;
      const financeTables = it.kind === 'news' && it.source_id === 'chattymoney'
        && it.chinese_release === true && !d.translated;
      const slottedBlocks = L.annotateBlockTextSlots ? L.annotateBlockTextSlots(blocks, {financeTables}) : blocks;
      const displayBlocks = L.prepareDisplayBlocks ? L.prepareDisplayBlocks(slottedBlocks, {title: d.title, summary: d.summary}) : slottedBlocks;
      const leadBox = lead ? `<div class="art-body-zh" data-art-zh>${lead}</div>` : '';
      const content = `${mtRow(d, origHTML, origRef)}${leadBox}<div class="art-blocks" data-blocks data-art-zh>${L.blocksHTML(displayBlocks, false, financeTables)}</div>`;
      return `${title}${artMeta(it, d)}${content}${artActions(it)}`;
    }
    let text = (d.body || d.summary || '').trim();
    // TG 正文第一行常是「【标题】」，标题已单独显示，正文里不再重复
    const nlIdx = text.indexOf('\n');
    const first = (nlIdx >= 0 ? text.slice(0, nlIdx) : text).replace(/[【】\s]/g, '');
    if (first && first === d.title.replace(/[【】\s]/g, '')) text = nlIdx >= 0 ? text.slice(nlIdx + 1).trim() : '';
    const orig = L.articleOriginalHTML(it, d, {includeTitle: true});
    const origRef = orig ? '' : L.itemOrigRef(it);
    const bare = L.isBareForward(it);
    const pending = d.bodyPending ? `<p class="art-pending">${L.esc(L.BODY_PENDING)}</p>` : '';
    const main = bare ? '<div class="fwd-tag">转发</div>' :
      `${pending}${text || !it.quote ? `<div class="art-text${text ? '' : ' none'}">${text ? paras(text, {title: d.title, summary: d.summary}) : `<p>${L.esc(L.NO_BODY)}</p>`}</div>` : ''}`;
    return `${bare ? '' : title}${artMeta(it, d)}${mtRow(d, orig, origRef)}<div class="art-body-zh" data-art-zh>${media}${main}${L.quoteCardHTML(it, true)}${L.tgStatsHTML(it, true)}</div>${commentsHTML(it)}${artActions(it)}`;
  }
  /** 评论数：TG 评论总数 / 抓到的评论 / X 回复数；都没有就 0（按钮上只写「评论」） */
  function cmtCount(it) {
    const tg = it.tg || {}, b = it.blogger || {};
    return Math.max(Number(tg.comments_total) || 0, (tg.comments || []).length)
      || Math.max(Number(b.metrics && b.metrics.reply) || 0, (b.comments || []).length)
      || 0;
  }
  function hasComments(it) {
    if (!it) return false;
    if (cmtCount(it) > 0) return true;
    const tg = it.tg || {}, b = it.blogger || {};
    if ((tg.comments || []).length || (b.comments || []).length) return true;
    return Boolean(b.hot_comment && (b.hot_comment.text_zh || b.hot_comment.text));
  }

  /* ---------- 底部半屏 / 桌面右侧 420px 评论抽屉 ---------- */
  let sheetOpener = null;
  function openSheet(html, opts = {}) {
    closeToc({restoreFocus: false});
    if (zoom.open) closeZoom({restoreFocus: false});
    if ($('#cardMenu')?.classList.contains('on')) closeMenu({restoreFocus: false});
    const sh = $('#actSheet');
    if (!sh.classList.contains('on')) sheetOpener = opts.opener || document.activeElement;
    sh.classList.toggle('is-drawer', Boolean(opts.drawer));
    sh.setAttribute('aria-modal', 'true');
    sh.setAttribute('aria-label', opts.label || '操作');
    $('#actBody').innerHTML = html;
    const box = sh.querySelector('.box');
    box.className = 'box act-box' + (opts.half ? ' half' : '') + (opts.drawer ? ' cmt-drawer' : '') + (opts.cls ? ' ' + opts.cls : '');
    box.tabIndex = -1;
    sh.classList.add('on'); sh.setAttribute('aria-hidden', 'false');
    $('#actBody').scrollTop = 0;
    syncModalScrollLock();
    // 程序聚焦落在 tabindex=-1 的面板上，不把焦点环直接套在 ✕ 上；按 Tab 即进入面板内第一个控件
    try { box.focus({preventScroll: true}); } catch (e) {}
  }
  function closeSheet(opts = {}) {
    const sh = $('#actSheet');
    if (!sh.classList.contains('on')) return;
    sh.classList.remove('on'); sh.setAttribute('aria-hidden', 'true');
    $('#btnBlFilter')?.setAttribute('aria-expanded', 'false');
    syncModalScrollLock();
    const back = sheetOpener;
    sheetOpener = null;
    if (opts.restoreFocus !== false) restoreFocus(back);
  }
  let artItem = null;
  function curItem() { return articleOpen ? artItem : null; }
  function openComments(it, opener) {
    const tg = it.tg || {}, b = it.blogger || {};
    const n = cmtCount(it);
    // 标题里的数和下面列出的一致；原帖总数更多（楼中楼、没抓到的）时两个数都写明
    const listed = (tg.comments || []).length || Math.min((b.comments || []).length, 10) || (b.hot_comment && (b.hot_comment.text_zh || b.hot_comment.text) ? 1 : 0);
    const countText = !n ? '' : listed === n ? `${L.fmtN(n)} 条` : listed ? `显示 ${listed} 条 · 原帖共 ${L.fmtN(n)} 条` : `原帖共 ${L.fmtN(n)} 条`;
    let body;
    if ((tg.comments || []).length) body = commentsHTML(it).replace(' folded', '').replace(/<button type="button" class="more-btn c-more" data-cmt-more>[^<]*<\/button>/, '');
    else if ((b.comments || []).length) body = L.xCommentsHTML(it, true);
    else if (b.hot_comment && (b.hot_comment.text_zh || b.hot_comment.text)) {
      const hc = b.hot_comment;
      const safeHandle = b.platform === 'weibo' && /^\d+$/.test(String(hc.handle || '')) ? '' : hc.handle;
      const who = hc.display_name || hc.author || safeHandle || '热门评论';
      const like = Number.isInteger(hc.like) && hc.like > 0 ? `<span class="meta c-like">${L.ICO.like}${L.esc(L.fmtN(hc.like))}</span>` : '';
      body = `<div class="comments"><p class="cmt-note">精选热评。完整讨论请打开原文。</p><div class="comment is-hot"><span class="av letter" data-av-tone="${L.avatarTone(who)}" aria-hidden="true">${L.esc(Array.from(who)[0] || '热')}</span><div class="c-main"><div class="nm c-nm"><span class="hc-tag">热评</span>${L.esc(who)}${like}</div><div class="t-body">${L.esc(hc.text_zh || hc.text)}</div></div></div></div>`;
    } else {
      body = `<div class="empty-cmt">暂时没有抓到公开评论。${it.url ? `<a class="d-link" href="${L.esc(it.url)}" target="_blank" rel="noopener">到原文看讨论 ›</a>` : ''}</div>`;
    }
    const who = (it.kind === 'post' ? (b.display_name || b.handle) : it.source_name) || '';
    const ttlKind = (tg.comments || []).length ? '电报评论' : ((b.comments || []).length || b.hot_comment) ? '热门回复' : '评论';
    const ttl = who ? `${who} · ${ttlKind}` : ttlKind;
    openSheet(`<div class="sh-title drawer-head"><div class="drawer-head-l"><span>${L.esc(ttl)}</span>${countText ? `<small>${L.esc(countText)}</small>` : ''}</div><button type="button" class="drawer-close" data-act="x" aria-label="关闭评论抽屉">${L.icon('close')}</button></div><div class="cmts">${body}</div>`, {half: true, drawer: true, label: ttl, opener});
  }
  function openShare(it) {
    openSheet(`<div class="sh-title">分享<small>${L.esc(it.source_name || ((it.blogger || {}).display_name) || '')}</small></div><div class="share-grid">
      <button type="button" data-act="sys"><span>${L.icon('share')}</span>系统分享</button><button type="button" data-act="copy"><span>${L.icon('ulink')}</span>复制链接</button>
      <button type="button" data-act="text"><span>${L.icon('copy')}</span>复制标题</button>${it.url ? `<button type="button" data-act="open"><span>${L.icon('link')}</span>打开原文</button>` : ''}</div><button type="button" class="sh-cancel" data-act="x">取消</button>`);
  }
  const FONT_KEY = 'rebang-v11-font', FONT_DEF = L.DEFAULT_READER_PREFS.fontSize;
  function setFont(v) {
    v = L.clampReaderFontSize(v);
    updateReaderPref({fontSize: v});
    return v;
  }
  function fontNow() { return readerPrefs.fontSize || FONT_DEF; }
  function openFont(opener) {
    toggleAaPanel(opener);
  }
  function openArtMore(it) {
    const safeUrl = L.safeHttpUrl(it && it.url);
    const cmtItem = hasComments(it) ? `<button type="button" data-act="comments">${L.icon('comment')}评论</button>` : '';
    openSheet(`<div class="menu-list"><button type="button" data-act="copy-full">${L.icon('copy')}复制全文</button><button type="button" data-act="font"><span class="aa" aria-hidden="true">Aa</span>阅读设置</button><button type="button" data-act="share">${L.icon('share')}分享</button>${cmtItem}<button type="button" data-act="copy">${L.icon('ulink')}复制链接</button>${safeUrl ? `<button type="button" data-act="open">${L.icon('link')}打开原网页</button>` : ''}</div><button type="button" class="sh-cancel" data-act="x">取消</button>`, {cls: it.kind === 'post' ? 'article-more' : ''});
  }
  async function onSheet(e) {
    const sh = $('#actSheet');
    if (performance.now() < suppressClickUntil) return;
    const fp = e.target.closest('[data-filter-plat]');
    if (fp) {
      pickPlat(fp.dataset.filterPlat);
      closeSheet();
      return;
    }
    const fr = e.target.closest('[data-filter-read]');
    if (fr) {
      setReadFilter(fr.dataset.filterRead);
      $('#actBody').innerHTML = bloggerFilterDrawerHTML();
      syncBloggerTopBar();
      return;
    }
    const fat = e.target.closest('[data-filter-at-replies]');
    if (fat) {
      blShowAtReplies = !blShowAtReplies;
      renderBloggers($('#view-blogger .sub')?.scrollTop || 0);
      $('#actBody').innerHTML = bloggerFilterDrawerHTML();
      return;
    }
    if (e.target.closest('[data-filter-reset]')) {
      readFilter = 'all';
      blShowAtReplies = false;
      if (blRhythmBeforePlat) {
        blRhythm = blRhythmBeforePlat;
        blRhythmBeforePlat = null;
      }
      plat = 'all';
      person = null;
      blProfileBack = null;
      blCursorId = null;
      applyReadFilter();
      renderBloggers(0);
      closeSheet();
      return;
    }
    if (e.target.closest('[data-bl-refresh]')) {
      closeSheet();
      loadBloggerIndex(true, true);
      return;
    }
    const b = e.target.closest('[data-act]');
    if (!b) { if (e.target === sh) closeSheet(); return; }
    const act = b.dataset.act, it = curItem();
    if (act === 'font') { closeSheet({restoreFocus: false}); openAaPanel($('#dFont')); return; }
    if (act === 'font-def') { resetReaderPrefs(); return; }
    closeSheet();
    if (!it || act === 'x') return;
    if (act === 'copy-full') await copyFullArticle(it);
    else if (act === 'share') openShare(it);
    else if (act === 'comments') openComments(it);
    else if (act === 'sys') shareItem(it);
    else if (act === 'copy') {
      const u = linkOf(it);
      toast(u ? (await copyText(u) ? '链接已复制。' : '没能复制链接。') : '该条没有可分享的公开原链。');
    }
    else if (act === 'text') {
      const u = linkOf(it);
      const t = ((L.display(it).title || it.title || '') + (u ? ' ' + u : '')).trim();
      toast(await copyText(t) ? '已复制标题和链接。' : '没能复制。');
    }
    else if (act === 'open' && L.safeHttpUrl(it.url)) window.open(L.safeHttpUrl(it.url), '_blank', 'noopener,noreferrer');
  }
  function syncArtFav() {
    const on = safeIsFav(articleId, artItem);
    ['#dFav', '#btnArtFav'].forEach(sel => {
      const btn = $(sel);
      if (!btn) return;
      btn.classList.toggle('faved', on);
      btn.setAttribute('aria-pressed', String(on));
      btn.setAttribute('aria-label', on ? '取消收藏' : '收藏');
      btn.innerHTML = L.icon('fav');
    });
    const artBtn = $('#articleBody [data-favorite-button]');
    if (artBtn && articleId && artBtn.getAttribute('data-favorite-button') === articleId) {
      artBtn.classList.toggle('on', on);
      artBtn.textContent = on ? '取消收藏' : '收藏这条';
      artBtn.setAttribute('aria-pressed', String(on));
    }
  }
  function attachFav(slot, it) {
    try {
      const handle = mounted.favorites || (registry.favorites && mountFeature('favorites'));
      if (handle && typeof handle.attachButton === 'function') return handle.attachButton(slot, it);
      if (window.RebangFavorites && window.RebangFavorites.attachButton) return window.RebangFavorites.attachButton(slot, it, {toast});
    } catch (e) { /* 隐私模式存储受限 */ }
    slot.remove();
  }
  /* 详情里的「上一条 / 下一条」：在打开它的那个列表里按顺序走（频道信息流、banner、查看更多、博主、收藏、搜索结果） */
  let navList = null;   // {ids, isCurrent?}；只有搜索的序列绑定到查询快照
  const LIST_SCOPE = '.feed-list, .banner-rail, #bloggerList, .hot-list, [data-favorites-list]';
  function listContext(card) {
    const scope = card && card.closest(LIST_SCOPE);
    if (!scope) return null;
    const ids = [];
    scope.querySelectorAll('[data-id]:not([data-card-kind="digest"]), [data-item-id]:not([data-favorite-unavailable])').forEach(el => { const id = el.dataset.id || el.dataset.itemId; if (id && !ids.includes(id)) ids.push(id); });
    return ids.length > 1 ? ids : null;
  }
  function navHTML() {
    const at = navList ? navList.ids.indexOf(articleId) : -1;
    const prev = at > 0, next = at >= 0 && at < navList.ids.length - 1;
    return `<button type="button" class="art-nav-btn" data-nav="-1" aria-label="上一条"${prev ? '' : ' disabled'}>${L.icon('left')}</button>` +
      (at >= 0 ? `<span class="art-nav-pos">${at + 1} / ${navList.ids.length}</span>` : '') +
      `<button type="button" class="art-nav-btn" data-nav="1" aria-label="下一条"${next ? '' : ' disabled'}>${L.icon('right')}</button>`;
  }
  function renderNextCard() {
    const body = $('#articleBody');
    if (!body) return;
    const existing = body.querySelector('#artNextCard');
    if (existing) existing.remove();
    if (!articleOpen || !navList || !navList.ids.includes(articleId)) return;
    const at = navList.ids.indexOf(articleId);
    const nextId = navList.ids[at + 1];
    if (!nextId) return;
    const nextIt = items.get(nextId) || safeFavList().find(x => x && x.id === nextId) || null;
    let title = '';
    let source = '';
    if (nextIt) {
      const disp = L.display(nextIt);
      title = String(disp.title || nextIt.title || disp.summary || '').trim();
      source = nextIt.kind === 'post' ? L.bloggerName(nextIt) : String(nextIt.source_name || L.channelName(nextIt.channel) || '').trim();
    } else {
      const row = document.querySelector(`[data-id="${CSS.escape(nextId)}"]`);
      if (row) {
        title = (row.querySelector('h3, .b-title, .t, .dg-ttl')?.textContent || '').trim();
        source = (row.querySelector('.src, .nm')?.textContent || '').trim();
      }
    }
    if (!title) return;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'next-card';
    btn.id = 'artNextCard';
    btn.dataset.nav = '1';
    btn.setAttribute('aria-label', `下一篇：${title}`);
    const kbdHint = isTouchDevice() ? '' : '<span class="nc-kbd"><kbd>J</kbd><span>连读</span></span>';
    btn.innerHTML = `<div class="nc-main"><div class="nc-kicker"><span>下一篇</span>${source ? `<span>·</span><span>${L.esc(source)}</span>` : ''}</div><div class="nc-title">${L.esc(title)}</div></div>${kbdHint}`;
    body.appendChild(btn);
  }
  function syncDockVisibility() {
    const dock = $('#dDock');
    const navEl = $('#artNav');
    const cmtEl = $('#dCmt');
    const sep = $('#dBarSep');
    const hasNav = Boolean(navEl && !navEl.hidden);
    const hasCmt = Boolean(cmtEl && !cmtEl.hidden);
    if (sep) sep.hidden = !hasNav || (isWideWorkbench() && !hasCmt);
    if (dock) dock.classList.toggle('is-empty-desktop', !hasNav && !hasCmt);
  }
  function renderNav() {
    if (navList?.isCurrent && !navList.isCurrent()) navList = null;
    const el = $('#artNav');
    const hide = !(navList && navList.ids.includes(articleId));
    el.hidden = hide;
    el.innerHTML = hide ? '' : navHTML();
    syncDockVisibility();
    renderNextCard();
  }
  /* ---------- 长文折叠目录（PR-B2：主正文 >=1500 字 + >=2 非空 h2/h3，右下角 .d-dock 上方 10px，零 id/hash 污染） ---------- */
  const TOC_JUMP_SETTLE_MS = 4500;
  const TOC_SCROLL_IDLE_MS = 260;
  const TOC_SCROLL_START_FALLBACK_MS = 450;
  const TOC_RECHECK_MS = 60;
  const tocState = {entries: [], open: false, activeIndex: -1, scrollRaf: 0, jumpClean: null};
  function cancelTocJumpSettle() {
    if (tocState.jumpClean) {
      tocState.jumpClean();
      tocState.jumpClean = null;
    }
  }
  function measureTocTargetTop(entry, body, bar) {
    const headingR = entry.el.getBoundingClientRect();
    const bodyR = body.getBoundingClientRect();
    const barR = bar ? bar.getBoundingClientRect() : bodyR;
    const maxScroll = Math.max(0, body.scrollHeight - body.clientHeight);
    return L.calcTocScrollTop({
      scrollTop: body.scrollTop,
      headingTop: headingR.top,
      bodyTop: bodyR.top,
      barBottom: barR.bottom,
      gap: 10,
      maxScroll,
    });
  }
  function hasPendingImagesBefore(body, targetEl) {
    if (!body || !targetEl) return false;
    return $$('img', body).some(img =>
      !img.hidden &&
      !img.closest('.art-orig, .orig, .quote') &&
      ((img.compareDocumentPosition(targetEl) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0) &&
      (!img.complete || img.naturalWidth === 0),
    );
  }
  function syncTocPanelMaxHeight() {
    const panel = $('#tocPanel'), av = $('#articleView'), bar = $('#artBar'), btn = $('#tocBtn'), list = $('#tocList'), hint = $('#tocHint');
    if (!panel || !av) return;
    const avR = av.getBoundingClientRect();
    const avH = avR.height;
    if (avH > 0) {
      const cap58 = Math.floor(avH * 0.56);
      const barBot = bar ? bar.getBoundingClientRect().bottom : avR.top;
      const btnTop = btn && btn.offsetParent !== null ? btn.getBoundingClientRect().top : 0;
      const avail = btnTop > barBot ? Math.floor(btnTop - barBot - 16) : Math.floor(avR.bottom - barBot - 24);
      const maxH = Math.max(160, Math.min(cap58, avail));
      panel.style.setProperty('--toc-max-h', maxH + 'px');
    }
    if (list && hint) {
      hint.textContent = list.scrollHeight > list.clientHeight + 2 ? '向下滚动查看其余章节' : '点击章节跳转';
    }
  }
  function setTocActiveIndex(idx, {scrollItem = false} = {}) {
    const total = tocState.entries.length;
    if (!total || idx < 0 || idx >= total) return;
    const listEl = $('#tocList');
    const posEl = $('#tocPos');
    let activeBtn = null;
    if (listEl) {
      $$('[data-toc-i]', listEl).forEach((b, i) => {
        const on = i === idx;
        b.classList.toggle('is-active', on);
        if (on) { b.setAttribute('aria-current', 'location'); activeBtn = b; }
        else b.removeAttribute('aria-current');
      });
    }
    if (posEl) posEl.textContent = `${idx + 1} / ${total}`;
    tocState.activeIndex = idx;
    if (scrollItem && tocState.open && activeBtn && listEl) {
      const bTop = activeBtn.offsetTop;
      const bBot = bTop + activeBtn.offsetHeight;
      if (bTop < listEl.scrollTop + 8) listEl.scrollTop = Math.max(0, bTop - 8);
      else if (bBot > listEl.scrollTop + listEl.clientHeight - 8) listEl.scrollTop = Math.max(0, bBot - listEl.clientHeight + 8);
    }
  }
  function updateTocActive(scrollItem = false) {
    if (!tocState.entries.length || !articleOpen) return;
    const body = $('#articleBody'), bar = $('#artBar');
    if (!body) return;
    const bodyR = body.getBoundingClientRect();
    const barR = bar ? bar.getBoundingClientRect() : bodyR;
    const topEdge = Math.max(bodyR.top, barR.bottom);
    const atBottom = body.scrollTop > 0 && body.scrollTop + body.clientHeight >= body.scrollHeight - 4;
    const tops = tocState.entries.map(e => (e.el && e.el.isConnected ? e.el.getBoundingClientRect().top : Infinity));
    const idx = L.resolveActiveTocIndex(tops, {topEdge, threshold: 32, atBottom});
    if (idx >= 0) setTocActiveIndex(idx, {scrollItem});
  }
  function scheduleTocScrollSpy() {
    if (!tocState.entries.length || tocState.scrollRaf) return;
    tocState.scrollRaf = requestAnimationFrame(() => {
      tocState.scrollRaf = 0;
      updateTocActive(false);
    });
  }
  function openToc() {
    if (!tocState.entries.length || tocState.open) return;
    cancelTocJumpSettle();
    closeAaPanel({restoreFocus: false});
    closeArtMoreMenu({restoreFocus: false});
    if ($('#actSheet')?.classList.contains('on')) closeSheet({restoreFocus: false});
    if ($('#cardMenu')?.classList.contains('on')) closeMenu({restoreFocus: false});
    const panel = $('#tocPanel'), btn = $('#tocBtn'), barBtn = $('#btnArtToc');
    if (!panel || (!btn && !barBtn)) return;
    tocState.open = true;
    panel.hidden = false;
    [btn, barBtn].forEach(b => {
      if (!b) return;
      b.setAttribute('aria-expanded', 'true');
      b.classList.add('is-open');
    });
    syncTocPanelMaxHeight();
    updateTocActive(true);
    requestAnimationFrame(() => {
      if (!tocState.open) return;
      syncTocPanelMaxHeight();
      setTocActiveIndex(Math.max(0, tocState.activeIndex), {scrollItem: true});
    });
    panel.tabIndex = -1;
    try { panel.focus({preventScroll: true}); } catch (e) {}
  }
  function closeToc(opts = {}) {
    if (!tocState.open) return;
    const panel = $('#tocPanel'), btn = $('#tocBtn'), barBtn = $('#btnArtToc');
    const fromPanel = Boolean(panel && panel.contains(document.activeElement));
    tocState.open = false;
    if (panel) panel.hidden = true;
    [btn, barBtn].forEach(b => {
      if (!b) return;
      b.setAttribute('aria-expanded', 'false');
      b.classList.remove('is-open');
    });
    const backTarget = barBtn && !barBtn.hidden && barBtn.offsetParent !== null ? barBtn : btn;
    if (opts.restoreFocus === true || (opts.restoreFocus !== false && fromPanel)) restoreFocus(backTarget);
  }
  function jumpToTocIndex(idx) {
    cancelTocJumpSettle();
    cancelReadPosSettle();
    const entry = tocState.entries[idx];
    const body = $('#articleBody'), bar = $('#artBar');
    if (!entry || !entry.el || !entry.el.isConnected || !body) return;
    const top = measureTocTargetTop(entry, body, bar);
    const reduce = Boolean(REDUCE.matches);
    setTocActiveIndex(idx);
    closeToc({restoreFocus: true});
    body.scrollTo({top, behavior: reduce ? 'auto' : 'smooth'});

    // 图片延迟加载或破图定高占位会在跳转途中/到达后撑高正文，追踪并实时重新对齐目标小节顶部；用户一介入立即放手
    const gen = articleGen;
    const av = $('#articleView');
    const mainBlocks = $$('[data-blocks]', body).find(el => !el.closest('.art-orig, .orig, .quote')) || null;
    const hasScrollEnd = 'onscrollend' in body;
    let lastTargetTop = top;
    let arrived = reduce || Math.abs(top - body.scrollTop) <= 1;
    let sawScroll = false;
    let lastIdleSampleTop = body.scrollTop;
    let realignRaf = 0;
    let pendingForceArrived = false;
    let idleTimer = 0;
    let recheckTimer = 0;
    let settleTimer = 0;
    let ro = null;
    let prevObservedH = mainBlocks ? mainBlocks.getBoundingClientRect().height : 0;

    const isActiveJump = () => Boolean(
      articleOpen &&
      articleGen === gen &&
      !articleOrigOpen &&
      entry.el &&
      entry.el.isConnected &&
      tocState.entries[idx] === entry,
    );

    const clearIdle = () => {
      if (idleTimer) { clearTimeout(idleTimer); idleTimer = 0; }
    };

    const armIdle = (ms) => {
      clearIdle();
      lastIdleSampleTop = body.scrollTop;
      idleTimer = setTimeout(() => {
        idleTimer = 0;
        if (!isActiveJump()) { cancelTocJumpSettle(); return; }
        if (hasScrollEnd && sawScroll) return;
        if (!hasScrollEnd && Math.abs(body.scrollTop - lastIdleSampleTop) > 1) {
          armIdle(TOC_SCROLL_IDLE_MS);
          return;
        }
        scheduleRealign(true);
      }, ms);
    };

    const armRecheck = () => {
      if (recheckTimer) clearTimeout(recheckTimer);
      recheckTimer = setTimeout(() => {
        recheckTimer = 0;
        scheduleRealign(true);
      }, TOC_RECHECK_MS);
    };

    const realign = (forceArrived) => {
      if (!isActiveJump()) { cancelTocJumpSettle(); return; }
      if (forceArrived) arrived = true;
      const nextTop = measureTocTargetTop(entry, body, bar);
      const plan = L.planTocJumpRealign({
        scrollTop: body.scrollTop,
        nextTop,
        lastTargetTop,
        arrived,
        reduceMotion: reduce,
        tolerance: 1,
      });
      if (plan.action === 'instant') {
        lastTargetTop = plan.top;
        body.scrollTop = plan.top;
        $('#artBar')?.classList.toggle('solid', body.scrollTop > 60);
        setTocActiveIndex(idx);
        // 写入 scrollTop 后不立刻拆守卫：防止 Chromium 合成器残余平滑滚动增量随后把页面冲偏
        armRecheck();
        return;
      }
      if (plan.action === 'smooth') {
        lastTargetTop = plan.top;
        body.scrollTo({top: plan.top, behavior: 'smooth'});
        if (!hasScrollEnd) armIdle(TOC_SCROLL_IDLE_MS);
        else if (!sawScroll) armIdle(TOC_SCROLL_START_FALLBACK_MS);
        return;
      }
      if (arrived) {
        setTocActiveIndex(idx);
        if (!hasPendingImagesBefore(body, entry.el)) {
          cancelTocJumpSettle();
        }
      }
    };

    const scheduleRealign = (forceArrived = false) => {
      pendingForceArrived = pendingForceArrived || forceArrived;
      if (realignRaf) return;
      realignRaf = requestAnimationFrame(() => {
        const force = pendingForceArrived;
        realignRaf = 0;
        pendingForceArrived = false;
        realign(force);
      });
    };

    const onMedia = (ev) => {
      const t = ev && ev.target;
      if (!t || t.tagName !== 'IMG' || t.closest('.art-orig, .orig, .quote')) return;
      scheduleRealign(false);
    };
    const onScroll = () => {
      sawScroll = true;
      if (arrived) return;
      if (hasScrollEnd) clearIdle();
      else armIdle(TOC_SCROLL_IDLE_MS);
    };
    const onScrollEnd = () => {
      clearIdle();
      scheduleRealign(true);
    };
    const onUser = () => cancelTocJumpSettle();

    body.addEventListener('load', onMedia, true);
    body.addEventListener('error', onMedia, true);
    body.addEventListener('scroll', onScroll, {passive: true});
    if (hasScrollEnd) body.addEventListener('scrollend', onScrollEnd, {passive: true});
    ['wheel', 'touchstart', 'pointerdown'].forEach(ev => av?.addEventListener(ev, onUser, {once: true, passive: true}));
    document.addEventListener('keydown', onUser, {once: true, passive: true});
    if (mainBlocks && typeof window.ResizeObserver === 'function') {
      ro = new window.ResizeObserver(() => {
        const h = mainBlocks.getBoundingClientRect().height;
        if (Math.abs(h - prevObservedH) > 0.5) {
          prevObservedH = h;
          scheduleRealign(false);
        }
      });
      ro.observe(mainBlocks);
    }
    settleTimer = setTimeout(onUser, TOC_JUMP_SETTLE_MS);
    tocState.jumpClean = () => {
      if (realignRaf) { cancelAnimationFrame(realignRaf); realignRaf = 0; }
      clearIdle();
      if (recheckTimer) { clearTimeout(recheckTimer); recheckTimer = 0; }
      if (settleTimer) { clearTimeout(settleTimer); settleTimer = 0; }
      if (ro) { ro.disconnect(); ro = null; }
      body.removeEventListener('load', onMedia, true);
      body.removeEventListener('error', onMedia, true);
      body.removeEventListener('scroll', onScroll);
      if (hasScrollEnd) body.removeEventListener('scrollend', onScrollEnd);
      ['wheel', 'touchstart', 'pointerdown'].forEach(ev => av?.removeEventListener(ev, onUser));
      document.removeEventListener('keydown', onUser);
    };

    if (!arrived) armIdle(hasScrollEnd ? TOC_SCROLL_START_FALLBACK_MS : TOC_SCROLL_IDLE_MS);
    else if (!hasPendingImagesBefore(body, entry.el)) cancelTocJumpSettle();
  }
  function resetArticleToc() {
    cancelTocJumpSettle();
    if (tocState.scrollRaf) { cancelAnimationFrame(tocState.scrollRaf); tocState.scrollRaf = 0; }
    tocState.entries = [];
    tocState.open = false;
    tocState.activeIndex = -1;
    const host = $('#artToc'), panel = $('#tocPanel'), btn = $('#tocBtn'), barBtn = $('#btnArtToc'), list = $('#tocList');
    const btnN = $('#tocBtnN'), barBtnN = $('#artTocN'), totalEl = $('#tocTotal'), posEl = $('#tocPos'), av = $('#articleView');
    if (panel) { panel.hidden = true; panel.style.removeProperty('--toc-max-h'); }
    [btn, barBtn].forEach(b => {
      if (!b) return;
      b.setAttribute('aria-expanded', 'false');
      b.setAttribute('aria-label', '文章目录');
      b.classList.remove('is-open');
    });
    if (barBtn && !barBtn.hidden) barBtn.hidden = true;
    if (list) list.replaceChildren();
    if (btnN) btnN.textContent = '';
    if (barBtnN) barBtnN.textContent = '';
    if (totalEl) totalEl.textContent = '';
    if (posEl) posEl.textContent = '';
    if (host && !host.hidden) host.hidden = true;
    if (av && av.classList.contains('has-toc')) av.classList.remove('has-toc');
  }
  function initArticleToc(body) {
    resetArticleToc();
    const host = $('#artToc'), list = $('#tocList'), btn = $('#tocBtn'), barBtn = $('#btnArtToc'), btnN = $('#tocBtnN'), barBtnN = $('#artTocN'), totalEl = $('#tocTotal'), av = $('#articleView');
    if (!body || !host || !list || (!btn && !barBtn)) return;
    const mainBlocks = $$('[data-blocks]', body).find(el => !el.closest('.art-orig, .orig, .quote')) || null;
    if (!mainBlocks) return;
    const rawHeadings = $$('h2, h3', mainBlocks).filter(el => !el.closest('.art-orig, .orig, .quote'));
    const entries = L.buildTocEntries(mainBlocks.textContent || '', rawHeadings);
    if (!entries.length) return;
    const frag = document.createDocumentFragment();
    entries.forEach((entry, i) => {
      const itemBtn = document.createElement('button');
      itemBtn.type = 'button';
      itemBtn.className = `toc-item toc-l${entry.level}`;
      itemBtn.dataset.tocI = String(i);
      itemBtn.textContent = entry.text;
      frag.appendChild(itemBtn);
    });
    list.replaceChildren(frag);
    tocState.entries = entries;
    if (btnN) btnN.textContent = String(entries.length);
    if (barBtnN) barBtnN.textContent = String(entries.length);
    if (totalEl) totalEl.textContent = `共 ${entries.length} 节`;
    if (btn) btn.setAttribute('aria-label', `文章目录，共 ${entries.length} 节`);
    if (barBtn) {
      barBtn.setAttribute('aria-label', `文章目录，共 ${entries.length} 节`);
      barBtn.hidden = false;
    }
    host.hidden = false;
    if (av) av.classList.add('has-toc');
    updateTocActive(false);
  }

  /* ---------- 详情破图定高占位与安全手动重试（纯 DOM 构建，不拼接 innerHTML，不暴露原图 URL） ---------- */
  const MAX_IMG_RETRIES = 2;
  function createIconSvg(name, cls = '') {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', `ico ico-${name}${cls ? ' ' + cls : ''}`);
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.6');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    const raw = (L.ICON_PATHS && L.ICON_PATHS[name]) || '';
    const allowedTags = new Set(['path', 'circle', 'rect', 'line', 'polyline', 'polygon']);
    for (const m of raw.matchAll(/<(path|circle|rect|line|polyline|polygon)\b([^>]*)\/?>/g)) {
      const tag = m[1];
      if (!allowedTags.has(tag)) continue;
      const el = document.createElementNS(ns, tag);
      for (const a of m[2].matchAll(/([a-zA-Z0-9-]+)="([^"]*)"/g)) {
        el.setAttribute(a[1], a[2]);
      }
      svg.appendChild(el);
    }
    return svg;
  }
  function bindArticleBrokenImages(body, it, gen) {
    const safeOrigin = L.safeHttpUrl(it && it.url);
    const imgs = $$('.b-img img, img.art-cover, img.cover', body).filter(img => !img.closest('.art-orig, .orig, .media-grid, .hd, .d-meta, .q-hd, .comment'));
    imgs.forEach(img => {
      if (img._brokenBound) return;
      img._brokenBound = true;
      const origSrc = img.getAttribute('src') || '';
      if (!origSrc) return;
      const state = {retries: 0, retrying: false, fallback: null, origSrc, gen};
      const isCover = img.classList.contains('art-cover') || img.classList.contains('cover');

      const ensureFallback = () => {
        if (state.fallback && state.fallback.isConnected) return state.fallback;
        const box = document.createElement('div');
        box.className = 'img-fallback' + (isCover ? ' is-cover' : '');
        box.setAttribute('role', 'status');
        box.setAttribute('data-img-fallback', '1');
        box.appendChild(createIconSvg('warn', 'img-fallback-ico'));
        const title = document.createElement('p');
        title.className = 'img-fallback-title';
        box.appendChild(title);
        const desc = document.createElement('p');
        desc.className = 'img-fallback-desc';
        box.appendChild(desc);
        const act = document.createElement('div');
        act.className = 'img-fallback-act';
        box.appendChild(act);
        img.insertAdjacentElement('afterend', box);
        state.fallback = box;
        return box;
      };

      const renderFallback = () => {
        const box = ensureFallback();
        const title = box.querySelector('.img-fallback-title');
        const desc = box.querySelector('.img-fallback-desc');
        const act = box.querySelector('.img-fallback-act');
        act.replaceChildren();
        if (state.retrying) {
          title.textContent = '正在重新加载图片…';
          desc.textContent = `第 ${state.retries} 次重试`;
          desc.hidden = false;
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'img-fallback-btn';
          btn.setAttribute('data-img-retry', '1');
          btn.disabled = true;
          btn.appendChild(createIconSvg('refresh'));
          const span = document.createElement('span');
          span.textContent = '重试中…';
          btn.appendChild(span);
          act.appendChild(btn);
          return;
        }
        if (state.retries >= MAX_IMG_RETRIES) {
          title.textContent = '图片仍无法加载 · 已重试 2 次';
          desc.textContent = '';
          desc.hidden = true;
          if (safeOrigin) {
            const link = document.createElement('a');
            link.className = 'img-fallback-link';
            link.setAttribute('href', safeOrigin);
            link.setAttribute('target', '_blank');
            link.setAttribute('rel', 'noopener noreferrer');
            link.textContent = '打开原文查看';
            act.appendChild(link);
          }
          act.hidden = !act.childElementCount;
          return;
        }
        title.textContent = '图片暂时加载失败';
        desc.textContent = state.retries === 0 ? '可手动重试（最多 2 次）' : `还可手动重试 ${MAX_IMG_RETRIES - state.retries} 次`;
        desc.hidden = false;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'img-fallback-btn';
        btn.setAttribute('data-img-retry', '1');
        btn.appendChild(createIconSvg('refresh'));
        const span = document.createElement('span');
        span.textContent = '点击重试';
        btn.appendChild(span);
        btn.addEventListener('click', ev => {
          ev.preventDefault();
          ev.stopPropagation();
          if (state.retrying || state.retries >= MAX_IMG_RETRIES || !img.isConnected) return;
          if (!articleOpen || state.gen !== articleGen) return;
          state.retrying = true;
          state.retries += 1;
          renderFallback();
          img.removeAttribute('src');
          requestAnimationFrame(() => {
            if (!img.isConnected || !articleOpen || state.gen !== articleGen) return;
            img.loading = 'eager';
            img.setAttribute('src', state.origSrc);
          });
        });
        act.appendChild(btn);
        act.hidden = false;
      };

      const onError = () => {
        if (!img.isConnected || !img.getAttribute('src')) return;
        state.retrying = false;
        img.hidden = true;
        if (img.parentElement && img.parentElement.classList.contains('b-img')) img.parentElement.classList.add('is-broken');
        renderFallback();
      };

      const onLoad = () => {
        if (!img.isConnected || !img.getAttribute('src') || img.naturalWidth === 0) return;
        state.retrying = false;
        img.hidden = false;
        if (img.naturalHeight > 0 && img.naturalWidth / img.naturalHeight >= 2.2) img.classList.add('is-wide-banner');
        if (img.parentElement && img.parentElement.classList.contains('b-img')) img.parentElement.classList.remove('is-broken');
        if (state.fallback) { state.fallback.remove(); state.fallback = null; }
      };

      img.addEventListener('error', onError);
      img.addEventListener('load', onLoad);
      if (img.complete && img.naturalWidth === 0) onError();
      else if (img.complete && img.naturalWidth > 0) onLoad();
    });
  }

  /* ---------- 相邻下一篇 1 张首图空闲预取（仅内存 items，不拉 JSON，尊重 saveData，切篇/关闭立即作废） ---------- */
  const prefetchedUrls = new Set();
  const prefetchingUrls = new Set();
  let prefetchRaf = 0, prefetchIdle = 0, prefetchTimer = 0, prefetchImgClean = null;
  function cancelNextPrefetch() {
    if (prefetchRaf) { cancelAnimationFrame(prefetchRaf); prefetchRaf = 0; }
    if (prefetchIdle && typeof window.cancelIdleCallback === 'function') { window.cancelIdleCallback(prefetchIdle); prefetchIdle = 0; }
    if (prefetchTimer) { clearTimeout(prefetchTimer); prefetchTimer = 0; }
    if (prefetchImgClean) { prefetchImgClean(); prefetchImgClean = null; }
  }
  function isSaveDataOn() {
    return !!(navigator.connection && navigator.connection.saveData === true);
  }
  function findFirstContentImg(body) {
    const imgs = $$('img.art-cover, img.cover, .media-grid img, .b-img img', body);
    return imgs.find(img => !img.closest('.art-orig, .orig, .hd, .d-meta, .q-hd, .comment')) || null;
  }
  function prefetchNextFirstImage(gen) {
    if (!articleOpen || gen !== articleGen || isSaveDataOn()) return;
    if (!navList || !Array.isArray(navList.ids)) return;
    if (typeof navList.isCurrent === 'function' && !navList.isCurrent()) return;
    const at = navList.ids.indexOf(articleId);
    const nextId = at >= 0 ? navList.ids[at + 1] : null;
    if (!nextId || !items.has(nextId)) return;
    const nextIt = items.get(nextId);
    if (!nextIt || L.display(nextIt).held) return;
    const url = L.firstDetailImageUrl(nextIt);
    if (!url || !L.isPrefetchableImageUrl(url) || prefetchedUrls.has(url) || prefetchingUrls.has(url)) return;
    const im = new Image();
    im.decoding = 'async';
    if ('fetchPriority' in im) im.fetchPriority = 'low';
    prefetchingUrls.add(url);
    im.addEventListener('load', () => {
      prefetchingUrls.delete(url);
      if (prefetchedUrls.size >= 200) prefetchedUrls.delete(prefetchedUrls.values().next().value);
      prefetchedUrls.add(url);
    }, {once: true});
    im.addEventListener('error', () => {
      prefetchingUrls.delete(url);
    }, {once: true});
    im.src = url;
  }
  function scheduleIdlePrefetch(gen) {
    if (!articleOpen || gen !== articleGen || isSaveDataOn()) return;
    if (prefetchRaf || prefetchIdle || prefetchTimer) return;
    prefetchRaf = requestAnimationFrame(() => {
      prefetchRaf = 0;
      if (!articleOpen || gen !== articleGen || isSaveDataOn()) return;
      const run = () => {
        prefetchIdle = 0; prefetchTimer = 0;
        if (!articleOpen || gen !== articleGen) return;
        prefetchNextFirstImage(gen);
      };
      if (typeof window.requestIdleCallback === 'function') {
        prefetchIdle = window.requestIdleCallback(run, {timeout: 1500});
      } else {
        prefetchTimer = setTimeout(run, 200);
      }
    });
  }
  function queueNextFirstImagePrefetch(body, gen) {
    cancelNextPrefetch();
    if (!articleOpen || gen !== articleGen || isSaveDataOn()) return;
    const firstImg = findFirstContentImg(body);
    if (!firstImg || firstImg.complete) {
      scheduleIdlePrefetch(gen);
      return;
    }
    const done = () => {
      if (prefetchImgClean) { prefetchImgClean(); prefetchImgClean = null; }
      scheduleIdlePrefetch(gen);
    };
    firstImg.addEventListener('load', done, {once: true});
    firstImg.addEventListener('error', done, {once: true});
    prefetchImgClean = () => {
      firstImg.removeEventListener('load', done);
      firstImg.removeEventListener('error', done);
    };
  }

  /* ---------- 篇内块级阅读位置记忆（PR-B3：本机 localStorage 跨进程 LRU <=20，100% try/catch，不碰 closeArticle/popstate） ---------- */
  const READ_POS_EXCLUDE_SEL = '.art-orig, .orig, .quote, .tg-comments, .comments, .actions, .img-fallback';
  const readPosState = {
    activeId: null,
    pendingAction: null,
    dirty: false,
    saveTimer: 0,
    capturedScrollTop: 0,
    restoredGuardTop: null,
    settleClean: null,
    lastTs: 0,
  };
  function safeReadPosLoad() {
    try {
      const raw = window.localStorage.getItem(L.READ_POS_KEY);
      return L.parseReadPosMap(raw, L.READ_POS_MAX_ENTRIES);
    } catch (e) {
      return {};
    }
  }
  function safeReadPosWrite(map) {
    try {
      const payload = L.serializeReadPosMap(map, L.READ_POS_MAX_ENTRIES);
      window.localStorage.setItem(L.READ_POS_KEY, payload);
      return true;
    } catch (e) {
      return false;
    }
  }
  function readPosNextTs(map) {
    let maxTs = readPosState.lastTs;
    if (map && typeof map === 'object') {
      for (const k of Object.keys(map)) {
        const t = map[k] && map[k].updatedAt;
        if (typeof t === 'number' && Number.isFinite(t) && t > maxTs) maxTs = t;
      }
    }
    const next = Math.max(Date.now(), maxTs + 1);
    readPosState.lastTs = next;
    return next;
  }
  function cancelReadPosSettle() {
    if (readPosState.settleClean) {
      readPosState.settleClean();
      readPosState.settleClean = null;
    }
  }
  function collectArticleContentBlocks(body) {
    if (!body) return {source: 'scroll', nodes: []};
    const mainBlocks = $$('[data-blocks]', body).find(el => !el.closest('.art-orig, .orig, .quote')) || null;
    if (mainBlocks) {
      const kids = [...mainBlocks.children].filter(el => el && el.nodeType === 1);
      if (kids.length) return {source: 'blocks', nodes: kids};
    }
    const artText = $$('.art-text', body).find(el => !el.closest('.art-orig, .orig, .quote')) || null;
    const pScope = artText || body;
    const ps = $$('p', pScope).filter(el => !el.closest(READ_POS_EXCLUDE_SEL) && !el.classList.contains('art-pending') && !el.classList.contains('muted'));
    if (ps.length) return {source: 'p', nodes: ps};
    return {source: 'scroll', nodes: []};
  }
  function captureArticleReadPos(body) {
    if (!body || !readPosState.activeId || !articleOpen || articleId !== readPosState.activeId) return;
    if (body.clientHeight <= 0 || body.scrollHeight <= 0) return;
    const prog = L.evaluateReadProgress({
      scrollTop: body.scrollTop,
      clientHeight: body.clientHeight,
      scrollHeight: body.scrollHeight,
    });
    readPosState.capturedScrollTop = body.scrollTop;
    if (prog.shouldClear) {
      readPosState.pendingAction = {type: 'clear', id: readPosState.activeId};
      readPosState.dirty = true;
      return;
    }
    const collected = collectArticleContentBlocks(body);
    const bodyR = body.getBoundingClientRect();
    let entry = null;
    if (collected.nodes.length) {
      const rects = collected.nodes.map(el => el.getBoundingClientRect());
      entry = L.findFirstVisibleBlockAnchor(rects, bodyR.top, {source: collected.source});
    }
    if (!entry) entry = {kind: 'scroll', scrollTop: Math.round(body.scrollTop)};
    readPosState.pendingAction = {type: 'save', id: readPosState.activeId, entry};
    readPosState.dirty = true;
  }
  function scheduleReadPosSave() {
    if (readPosState.saveTimer) return;
    readPosState.saveTimer = setTimeout(() => {
      readPosState.saveTimer = 0;
      flushArticleReadPos();
    }, 200);
  }
  function onArticleBodyScrollReadPos() {
    if (articleOrigOpen) return;
    const body = $('#articleBody');
    if (!body || !readPosState.activeId || !articleOpen || articleId !== readPosState.activeId) return;
    if (readPosState.restoredGuardTop !== null) {
      const diff = Math.abs(body.scrollTop - readPosState.restoredGuardTop);
      readPosState.restoredGuardTop = null;
      if (diff <= 2) return;
    }
    cancelReadPosSettle();
    captureArticleReadPos(body);
    if (readPosState.dirty) scheduleReadPosSave();
  }
  function flushArticleReadPos({captureIfMoved = false, clearActive = false} = {}) {
    if (readPosState.saveTimer) {
      clearTimeout(readPosState.saveTimer);
      readPosState.saveTimer = 0;
    }
    if (captureIfMoved && !articleOrigOpen && readPosState.activeId && articleOpen && articleId === readPosState.activeId) {
      const body = $('#articleBody');
      if (body && body.clientHeight > 0 && Math.abs(body.scrollTop - readPosState.capturedScrollTop) > 1) {
        captureArticleReadPos(body);
      }
    }
    if (readPosState.dirty && readPosState.pendingAction) {
      const act = readPosState.pendingAction;
      readPosState.dirty = false;
      readPosState.pendingAction = null;
      const map = safeReadPosLoad();
      if (act.type === 'clear') {
        if (Object.prototype.hasOwnProperty.call(map, act.id)) {
          safeReadPosWrite(L.deleteReadPos(map, act.id));
        }
      } else if (act.type === 'save') {
        const ts = readPosNextTs(map);
        const next = L.upsertReadPos(map, act.id, {...act.entry, updatedAt: ts}, {maxEntries: L.READ_POS_MAX_ENTRIES});
        safeReadPosWrite(next);
      }
    }
    if (clearActive) {
      cancelReadPosSettle();
      readPosState.activeId = null;
      readPosState.pendingAction = null;
      readPosState.dirty = false;
      readPosState.restoredGuardTop = null;
    }
  }
  function applyReadPosEntry(body, entry, collected) {
    if (!body || !entry) return false;
    const maxScroll = Math.max(0, body.scrollHeight - body.clientHeight);
    let target = null;
    if (entry.kind === 'scroll') {
      target = L.calcRestoreScrollTop(entry, {maxScroll});
    } else if (entry.kind === 'block' && collected && collected.source === entry.source && entry.blockIndex < collected.nodes.length) {
      const targetEl = collected.nodes[entry.blockIndex];
      if (!targetEl || !targetEl.isConnected) return false;
      const bodyR = body.getBoundingClientRect();
      const blockR = targetEl.getBoundingClientRect();
      target = L.calcRestoreScrollTop(entry, {
        scrollTop: body.scrollTop,
        bodyTop: bodyR.top,
        blockRect: blockR,
        maxScroll,
      });
    }
    if (target === null || target <= 0) return false;
    body.scrollTop = target;
    readPosState.capturedScrollTop = body.scrollTop;
    readPosState.restoredGuardTop = body.scrollTop;
    $('#artBar').classList.toggle('solid', body.scrollTop > 60);
    updateTocActive(false);
    return true;
  }
  function initArticleReadPos(body, id, {fromStep = false} = {}) {
    cancelReadPosSettle();
    if (body) delete body.dataset.readPosSettling;
    if (readPosState.saveTimer) {
      clearTimeout(readPosState.saveTimer);
      readPosState.saveTimer = 0;
    }
    readPosState.activeId = id || null;
    readPosState.pendingAction = null;
    readPosState.dirty = false;
    readPosState.capturedScrollTop = body ? body.scrollTop : 0;
    readPosState.restoredGuardTop = body ? body.scrollTop : null;
    if (!body || !id) return;
    const prog = L.evaluateReadProgress({
      scrollTop: 0,
      clientHeight: body.clientHeight,
      scrollHeight: body.scrollHeight,
    });
    if (prog.shortArticle) {
      const map = safeReadPosLoad();
      if (Object.prototype.hasOwnProperty.call(map, id)) {
        safeReadPosWrite(L.deleteReadPos(map, id));
      }
      return;
    }
    if (fromStep) return;
    const map = safeReadPosLoad();
    const entry = Object.prototype.hasOwnProperty.call(map, id) ? map[id] : null;
    if (!entry) return;
    const collected = collectArticleContentBlocks(body);
    if (!applyReadPosEntry(body, entry, collected)) return;
    if (entry.kind === 'block' && collected.nodes[entry.blockIndex]) {
      const targetEl = collected.nodes[entry.blockIndex];
      const gen = articleGen;
      const pendingImgs = $$('img', body).filter(img =>
        !img.complete &&
        !img.closest('.art-orig, .orig, .quote') &&
        ((img.compareDocumentPosition(targetEl) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0),
      );
      if (pendingImgs.length) {
        const av = $('#articleView');
        const settledImgs = new Set();
        body.dataset.readPosSettling = '1';
        const onImg = ev => {
          if (!articleOpen || articleGen !== gen || readPosState.activeId !== id) { cancelReadPosSettle(); return; }
          applyReadPosEntry(body, entry, collected);
          if (ev && ev.currentTarget) settledImgs.add(ev.currentTarget);
          if (settledImgs.size >= pendingImgs.length) cancelReadPosSettle();
        };
        const onUser = () => cancelReadPosSettle();
        const timer = setTimeout(onUser, 2500);
        pendingImgs.forEach(img => {
          img.addEventListener('load', onImg, {once: true});
          img.addEventListener('error', onImg, {once: true});
        });
        ['wheel', 'touchstart', 'pointerdown'].forEach(ev => av?.addEventListener(ev, onUser, {once: true, passive: true}));
        document.addEventListener('keydown', onUser, {once: true, passive: true});
        readPosState.settleClean = () => {
          delete body.dataset.readPosSettling;
          clearTimeout(timer);
          pendingImgs.forEach(img => {
            img.removeEventListener('load', onImg);
            img.removeEventListener('error', onImg);
          });
          ['wheel', 'touchstart', 'pointerdown'].forEach(ev => av?.removeEventListener(ev, onUser));
          document.removeEventListener('keydown', onUser);
        };
      }
    }
  }
  async function step(dir) {
    if (!articleOpen) return false;
    if (!navList) {
      const ids = currentViewItems().map(x => x && x.id).filter(Boolean);
      if (ids.length > 1 && ids.includes(articleId)) navList = {ids};
    }
    if (!navList) return false;
    if (navList.isCurrent && !navList.isCurrent()) { renderNav(); return false; }
    const at = navList.ids.indexOf(articleId), to = navList.ids[at + dir];
    if (at < 0 || !to) { toast(dir > 0 ? '已经是这个列表的最后一条。' : '已经是这个列表的第一条。'); return false; }
    await openItem(to, {replace: true, keepNav: true, fromStep: true});
    return true;
  }
  // 作废令牌：每次打开详情、关闭详情（返回按钮、右滑、切页）、来源状态、搜索、浏览器前进后退都递增；
  // 异步读完发现已不是最新一次，就丢弃结果（不打开详情、不改地址栏），包括正文还没显示的情况
  let openSeq = 0;
  let navSeq = 0;       // 仅用户导航递增，刷新不递增；用于区分刷新取消的深链与更新的用户导航
  let searchOpenSeq = null;  // 仅搜索结果发起、仍可被搜索作废的详情打开
  let swipeClosing = false;
  let articleGen = 0;   // 每次实际打开/关闭正文时递增，给右滑关闭动画绑定当前正文实例
  // Release metadata may choose a disposition, but cannot add a route to this inventory.
  // Keep in sync with rebang/site/legacy_bbc.py; covered by the historical snapshot check.
  const bbcLegacyId = path => 'bbc-world:https://www.bbc.co.uk' + path;
  const retiredBbcIds = new Set([
    '/news/articles/cwp9d85mlp88o#1', '/news/articles/cq36gk151xkdo#1',
    '/news/articles/cqkgr4g5nrnlo#1', '/news/articles/cmx2898wq2qjo#1',
    '/news/articles/c8wy5p4gdnwvo#0', '/news/articles/ckd71ypy9e8eo#1',
    '/news/articles/c820q9wgrpyyo#1', '/news/articles/cmy49de4xx1zo#1',
    '/news/articles/cq3dgpy9lem3o#1', '/news/articles/cw074p95ye5do#1',
    '/news/videos/cq808d704m22o#2',
  ].map(bbcLegacyId));
  const legacyBbcIds = new Set([
    ...retiredBbcIds,
    ...[
      '/news/articles/ckp80jyz6dl8o#0', '/news/articles/cm15ekqvlezeo#0',
      '/news/articles/cm5y10yydln3o#0', '/news/articles/cvwy08g70ldko#0',
    ].map(bbcLegacyId),
  ]);
  // Use an isolated, release-bound lookup for these reviewed BBC routes only.
  // A failed request never turns into an absence result, and shared idIndex is not consulted.
  async function resolveLegacyBbc(id, proof) {
    const epoch = dataEpoch;
    const existing = items.get(id);
    if (existing) return {item: existing};
    const decision = proof.decisions[id];
    const match = /^bbc-world:(https:\/\/www\.bbc\.co\.uk(\/news\/(?:articles|videos)\/[a-z0-9]+))#[0-9]+$/.exec(id);
    if (!match || !decision || proof.schema !== 'rebang.legacy-bbc/1' ||
        !/^[a-f0-9]{64}$/.test(proof.index_sha256) || !window.crypto?.subtle) return {};
    try {
      const bytes = await getJSON('id-index.json', true, FIND_TIMEOUT, true, true);
      const hash = await window.crypto.subtle.digest('SHA-256', bytes);
      if (Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('') !== proof.index_sha256) return {};
      const index = JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes));
      if (!index || typeof index !== 'object' || Array.isArray(index)) return {};
      const entries = Object.entries(index);
      const indexPath = /^(?:(?:meta|bloggers)\.json|channel\/[a-z0-9-]+\/(?:page-[1-9][0-9]*|merged)\.json|blogger\/[a-z0-9-]+\/all\/page-[1-9][0-9]*\.json)$/;
      if (!entries.length || entries.some(([key, file]) => !key.includes(':') || typeof file !== 'string' || !indexPath.test(file))) return {};
      if (Object.prototype.hasOwnProperty.call(index, id) || decision.article) {
        const target = Object.prototype.hasOwnProperty.call(index, id) ? id : decision.article;
        const file = index[target];
        if (typeof file !== 'string' || !/^(?:meta\.json|channel\/current\/(?:page-[1-9][0-9]*|merged)\.json)$/.test(file)) return {};
        const data = file === 'meta.json' ? meta : await readPublicationJSON(file, epoch, true, FIND_TIMEOUT, true);
        if (epoch !== dataEpoch) return {};
        const rows = file === 'meta.json' ? (data.channels || []).flatMap(c => c.banner || []) : data.items || [];
        const item = rows.find(row => row?.id === target && row.source_id === 'bbc-world' && !L.display(row).held);
        if (!item) return {};
        const url = new URL(item.url);
        if ((url.origin === 'https://www.bbc.co.uk' || url.origin === 'https://www.bbc.com') && url.pathname === match[2]) return {item};
        return {};
      }
      // Only the exact original BBC address carried by this reviewed ID is allowed.
      if (retiredBbcIds.has(id) && decision.retired === match[1]) return {original: match[1]};
    } catch (e) { /* Unavailable or invalid data is never evidence of retirement. */ }
    return {};
  }
  async function openItem(ref, opts = {}) {
    const id = typeof ref === 'string' ? ref : ref && ref.id;
    if (!id) return;
    const seq = ++openSeq;
    const myNav = ++navSeq;
    searchOpenSeq = opts.fromSearch ? seq : null;
    // 进入 await 之前先记下返回位置：调用方（如搜索）可能紧接着就把自己的层收起来
    const prevStackFrame = opts.pushReturnStack && articleOpen && articleId
      ? {
        id: articleId,
        scrollTop: $('#articleBody')?.scrollTop || 0,
        cmExpanded: Boolean($('#artCrossMentions [data-cm-panel]') && !$('#artCrossMentions [data-cm-panel]').hidden),
        navList,
        returnState,
      }
      : null;
    const ret = !opts.fromPop && !opts.fromStackPop && !opts.pushReturnStack && !(articleOpen && articleId === id)
      ? (articleOpen ? returnState : captureScroll(opts.briefCard, opts.learnCard))
      : null;
    const epoch = dataEpoch;
    const proof = meta?.legacy_bbc;
    const legacy = opts.deepLink && legacyBbcIds.has(id) && proof?.decisions && Object.prototype.hasOwnProperty.call(proof.decisions, id);
    const resolved = legacy ? await resolveLegacyBbc(id, proof) : await findItemDetailed(id);
    if (searchOpenSeq === seq) searchOpenSeq = null;
    if (legacy) {
      const current = meta?.legacy_bbc;
      const oldDecision = proof.decisions[id], newDecision = current?.decisions?.[id];
      if (epoch !== dataEpoch || proof.schema !== current?.schema || proof.index_sha256 !== current?.index_sha256 ||
          !newDecision || oldDecision.article !== newDecision.article || oldDecision.retired !== newDecision.retired) return;
    }
    if (seq !== openSeq) {
      if ((opts.fromPop || opts.replaceHash) && myNav === navSeq && L.parseItemHash(location.hash) === id) {
        if (articleOpen) closeArticle({fromPop: true});
        history.replaceState({home: true}, '', location.pathname + location.search);
      }
      return;
    }
    const it = resolved.item;
    if (!it && resolved.original && !opts.refreshing) { location.replace(resolved.original); return; }
    if (!it && resolved.status === 'network_error') {
      if (opts.fromPop || opts.replaceHash) {
        if (articleOpen) closeArticle({fromPop: true});
        if (L.parseItemHash(location.hash) || (history.state && history.state.article)) {
          history.replaceState({home: true}, '', location.pathname + location.search);
        }
      }
      if (!opts.silentMissing) toast('暂时没连上 · 重试');
      return opts.detailed ? {ok: false, state: 'network_error', item: null} : false;
    }
    if (!it || L.display(it).held) {
      if (opts.fromPop || opts.replaceHash) {
        if (articleOpen) closeArticle({fromPop: true});
        if (L.parseItemHash(location.hash) || (history.state && history.state.article)) {
          history.replaceState({home: true}, '', location.pathname + location.search);
        }
      }
      if (!opts.silentMissing) toast('本期已下架 · 打开原文');
      return opts.detailed ? {ok: false, state: 'off_shelf', item: null} : false;
    }
    if (prevStackFrame) articleStack.push(prevStackFrame);
    else if (!opts.fromPop && !opts.fromStackPop && !opts.fromStep && !opts.keepNav) articleStack.length = 0;
    if (!opts.keepNav && !opts.fromPop) navList = opts.searchNav || (opts.list ? {ids: opts.list} : null);
    if (ret) returnState = ret;
    $('#search-panel').classList.remove('on');
    const backToPrevArticle = articleStack.length > 0;
    const backToTelegram = !backToPrevArticle && !ret?.search && it.blogger?.platform === 'telegram' && currentView() === 'blogger' && plat === 'telegram';
    $('#btnBack').setAttribute('aria-label', backToPrevArticle ? '返回原文' : (backToTelegram ? '返回电报' : '返回'));
    const tgBack = $('#tgBackText');
    if (tgBack) {
      tgBack.textContent = backToPrevArticle ? '返回原文' : '返回电报';
      tgBack.hidden = !(backToPrevArticle || backToTelegram);
    }
    $('#articleTitle').textContent = it.kind === 'post' ? ((it.blogger && it.blogger.display_name) || '帖子') : (L.display(it).title || '正文');
    // 顶栏中间写来源名 / 频道名；只显示原网页直达，无站内原文时不摆假切换钮
    $('#artCh').textContent = it.kind === 'post' ? (it.blogger?.display_name || L.bloggerPlatformLabel(it.blogger?.platform, platOf(it.blogger?.platform)?.name || '') || '') : (it.source_name || L.channelName(it.channel));
    const langToggle = $('#artLangToggle');
    if (langToggle) {
      const hasOrig = L.hasArticleOriginal(it, L.display(it));
      langToggle.hidden = !hasOrig;
      syncLangToggleUI(false);
    }
    closeArtMoreMenu({restoreFocus: false});
    const origLink = $('#btnArtOrig');
    if (origLink) {
      const safeOrigin = L.safeHttpUrl(it && it.url);
      if (safeOrigin) { origLink.href = safeOrigin; origLink.hidden = false; }
      else { origLink.removeAttribute('href'); origLink.hidden = true; }
    }
    const body = $('#articleBody');
    if (stopArticleVideoTrack) {
      stopArticleVideoTrack({flush: true});
      stopArticleVideoTrack = null;
    }
    articleVideoTrackSeq++;
    if (articleOpen && articleId) flushArticleReadPos({captureIfMoved: true, clearActive: true});
    vaultArticleDetail = null;
    const ctxBtn = $('#btnArtContext');
    if (ctxBtn) ctxBtn.hidden = !window.RebangContextCompare;
    getContextCompare()?.setArticle(it);
    resetArticleOrigState();
    body.innerHTML = articleHTML(it);
    body.insertAdjacentHTML('beforeend', '<section class="art-cross-mentions" id="artCrossMentions" data-cross-mentions hidden></section>');
    const slot = body.querySelector('[data-fav-slot]');
    if (slot) attachFav(slot, it);
    const av = $('#articleView');
    av.style.transition = ''; av.style.transform = '';
    av.classList.add('on');
    $('#app')?.classList.add('is-article-open');
    body.scrollTop = 0; $('#artBar').classList.remove('solid');
    swipeClosing = false;
    articleOpen = true; articleId = id; artItem = it; articleGen++;
    initArticleToc(body);
    bindArticleBrokenImages(body, it, articleGen);
    if (typeof opts.restoreScrollTop === 'number' && Number.isFinite(opts.restoreScrollTop)) {
      const targetTop = Math.max(0, Math.round(opts.restoreScrollTop));
      readPosState.activeId = id;
      readPosState.restoredGuardTop = targetTop;
      body.scrollTop = targetTop;
      $('#artBar').classList.toggle('solid', targetTop > 60);
      requestAnimationFrame(() => {
        if (articleOpen && articleId === id) {
          const expectedTop = readPosState.restoredGuardTop !== null ? readPosState.restoredGuardTop : targetTop;
          body.scrollTop = expectedTop;
          $('#artBar').classList.toggle('solid', expectedTop > 60);
        }
      });
    } else {
      initArticleReadPos(body, id, {fromStep: Boolean(opts.fromStep)});
    }
    const n = cmtCount(it);
    const cmtBtn = $('#dCmt');
    if (cmtBtn) cmtBtn.hidden = !hasComments(it);
    $('#dCmtN').textContent = n ? L.fmtN(n) : '评论';
    syncArtFav(); syncSelectedRow(id);
    setRead(id);
    const detailVideo = body.querySelector('[data-vid-embed="video"] video');
    if (detailVideo) {
      const vidToken = ++articleVideoTrackSeq;
      stopArticleVideoTrack = bindNativeVideoProgress(detailVideo, id, {
        isValid: () => vidToken === articleVideoTrackSeq && articleOpen && articleId === id,
      });
    } else if (body.querySelector('[data-vid-embed="youtube"] iframe') || (L.isVideoPost(it) && it.blogger?.platform === 'youtube')) {
      markVideoOpened(id);
    }
    if (!opts.refreshing) saveRecentItem(it);
    renderNav();
    mountArticleLongformPoints(it, articleGen);
    mountArticleCrossMentions(it, articleGen, {
      expanded: Boolean(opts.expandCrossMentions),
      restoreScrollTop: typeof opts.restoreScrollTop === 'number' ? opts.restoreScrollTop : null,
    });
    queueNextFirstImagePrefetch(body, articleGen);
    const histState = {article: id, stackDepth: articleStack.length};
    if (opts.replaceHash || (history.state && history.state.article && (opts.replace || history.state.article === id))) history.replaceState(histState, '', L.itemHash(id));
    else if (!opts.fromPop) history.pushState(histState, '', L.itemHash(id));
    return opts.detailed
      ? {ok: true, state: L.isPreviewOnlyPost && L.isPreviewOnlyPost(it) ? 'preview_only' : 'in_site', item: it}
      : true;
  }
  function clearVaultPrivateUI() {
    openSeq++;
    const hasVaultZoom = Boolean(
      zoom.open && (
        vaultArticleDetail
        || (Array.isArray(zoom.urls) && zoom.urls.some(u => typeof u === 'string' && u.startsWith('/api/fav/v1/media/')))
        || Boolean($('#zoomStage img[src^="/api/fav/v1/media/"]'))
      )
    );
    if (hasVaultZoom) {
      closeZoom({restoreFocus: false});
      zoom.items = [];
      zoom.urls = [];
    }
    if (vaultArticleDetail) {
      closeArticle({skipRestore: true, replaceHash: true});
    } else {
      const bodyEl = $('#articleBody');
      if (bodyEl && bodyEl.querySelector('.vault-snapshot-reader')) {
        bodyEl.replaceChildren();
      }
    }
  }
  async function openVaultItem(favoriteId) {
    const vc = vaultClient();
    const V = window.RebangFavVault;
    if (!vc || !V || !favoriteId) return false;
    if (!vc.authenticated) {
      if (window.RebangFavorites && typeof window.RebangFavorites.openLoginModal === 'function') {
        window.RebangFavorites.openLoginModal({vault: vc, toast, notice: '请先登录私人收藏'});
      }
      return false;
    }
    const seq = ++openSeq;
    const reqEpoch = vc.sessionEpoch;
    const ret = articleOpen ? returnState : captureScroll();
    const res = await vc.getItem(favoriteId);
    if (seq !== openSeq || res.stale || reqEpoch !== vc.sessionEpoch || !vc.authenticated) return false;
    if (res.unauthorized) return false;
    if (!res.ok || !res.data) {
      toast(res.status === 429 ? '请求过于频繁，请稍后重试' : '暂时没连上，无法读取私库快照');
      return false;
    }
    const detail = res.data;
    articleStack.length = 0;
    navList = null;
    if (ret) returnState = ret;
    $('#search-panel').classList.remove('on');
    $('#btnBack').setAttribute('aria-label', '返回');
    const tgBack = $('#tgBackText');
    if (tgBack) tgBack.hidden = true;
    $('#articleTitle').textContent = detail.title || '私人收藏快照';
    $('#artCh').textContent = '私人收藏快照';
    const langToggle = $('#artLangToggle');
    if (langToggle) {
      const hasSavedOrig = Boolean(detail.orig_status === 'saved' && detail.payload && detail.payload.orig);
      langToggle.hidden = !hasSavedOrig;
      syncLangToggleUI(false);
    }
    closeArtMoreMenu({restoreFocus: false});
    const origLink = $('#btnArtOrig');
    if (origLink) {
      const safeOrigin = L.safeHttpUrl(detail.canonical_url);
      if (safeOrigin) { origLink.href = safeOrigin; origLink.hidden = false; }
      else { origLink.removeAttribute('href'); origLink.hidden = true; }
    }
    const body = $('#articleBody');
    if (stopArticleVideoTrack) {
      stopArticleVideoTrack({flush: true});
      stopArticleVideoTrack = null;
    }
    articleVideoTrackSeq++;
    if (articleOpen && articleId) flushArticleReadPos({captureIfMoved: true, clearActive: true});
    const ctxBtn = $('#btnArtContext');
    if (ctxBtn) ctxBtn.hidden = true;
    ccCtrl?.reset();
    resetArticleOrigState();
    resetArticleToc();
    body.innerHTML = V.renderVaultSnapshotHTML(detail);
    const av = $('#articleView');
    av.style.transition = ''; av.style.transform = '';
    av.classList.add('on');
    $('#app')?.classList.add('is-article-open');
    body.scrollTop = 0; $('#artBar').classList.remove('solid');
    swipeClosing = false;
    vaultArticleDetail = detail;
    articleOpen = true;
    articleId = detail.item_id || detail.favorite_id;
    artItem = {
      id: detail.item_id || detail.favorite_id,
      item_id: detail.item_id || '',
      item_type: detail.item_type || 'news',
      kind: detail.item_type === 'post' ? 'post' : 'news',
      hot: detail.item_type === 'hot',
      canonical_url: detail.canonical_url || '',
      url: detail.canonical_url || '',
      title: detail.title || '',
      source_name: detail.source_name || detail.author_name || '',
      _vaultDetail: detail,
    };
    articleGen++;
    const cmtBtn = $('#dCmt');
    if (cmtBtn) cmtBtn.hidden = true;
    syncArtFav();
    syncSelectedRow(null);
    renderNav();
    return true;
  }
  function closeArticle(opts = {}) {
    if (!opts.clearStack && !opts.fromPop && articleOpen && articleStack.length > 0) {
      const prev = articleStack.pop();
      if (history.state && history.state.stackDepth > 0) {
        pendingStackPop = prev;
        history.back();
        return;
      }
      navList = prev.navList;
      returnState = prev.returnState;
      openItem(prev.id, {
        fromPop: true,
        fromStackPop: true,
        restoreScrollTop: prev.scrollTop,
        expandCrossMentions: prev.cmExpanded,
        keepNav: true,
      });
      history.replaceState({article: prev.id, stackDepth: articleStack.length}, '', L.itemHash(prev.id));
      return;
    }
    articleStack.length = 0;
    pendingStackPop = null;
    openSeq++; navSeq++;               // 离开详情：在途的打开（如「下一条」、慢深链）一律作废
    if (!articleOpen) {
      if (pendingBriefBack || pendingLearnBack) return;
      if (!opts.fromPop && (L.parseItemHash(location.hash) || (history.state && history.state.article))) {
        history.replaceState({home: true}, '', location.pathname + location.search);
      }
      return;
    }
    swipeClosing = false;
    if (stopArticleVideoTrack) {
      stopArticleVideoTrack({flush: true});
      stopArticleVideoTrack = null;
    }
    articleVideoTrackSeq++;
    const wasVault = Boolean(vaultArticleDetail);
    vaultArticleDetail = null;
    const ctxBtn = $('#btnArtContext');
    if (ctxBtn) ctxBtn.hidden = true;
    ccCtrl?.reset();
    resetArticleOrigState();
    syncLangToggleUI(false);
    articleOpen = false; articleId = null; artItem = null; articleGen++;
    if (wasVault) {
      if (zoom.open) {
        closeZoom({restoreFocus: false});
        zoom.items = [];
        zoom.urls = [];
      }
      const bodyEl = $('#articleBody');
      if (bodyEl) bodyEl.replaceChildren();
    }
    syncSelectedRow(null);
    closeSheet();
    $('#articleView').classList.remove('on');
    $('#app')?.classList.remove('is-article-open');
    $('#articleView').style.transition = '';
    $('#articleView').style.transform = '';
    // 两个关闭按钮等回退落定再恢复，避免 popstate 把刚恢复的列表重画。
    if (!opts.fromPop && returnState?.brief && currentView() === 'brief' && history.state?.article) {
      pendingBriefBack = returnState;
      history.back();
      return;
    }
    if (!opts.fromPop && returnState?.learn && currentView() === 'learn' && history.state?.article) {
      pendingLearnBack = returnState;
      history.back();
      return;
    }
    if (!opts.skipRestore) restoreScroll(returnState);
    if (!opts.fromPop) {
      if (opts.replaceHash) {
        if (L.parseItemHash(location.hash) || (history.state && history.state.article)) {
          history.replaceState({home: true}, '', location.pathname + location.search);
        }
      } else if (history.state && history.state.article) history.back();
      else if (L.parseItemHash(location.hash)) history.replaceState({home: true}, '', location.pathname + location.search);
    }
  }
  /* ---------- 设置 / 订阅管理（2026-12-10 阿欢）----------
     顶栏齿轮 → 设置页（目前只有「订阅管理」一项）→ 订阅管理（只读）。旧的来源健康入口 #/health 指到订阅管理。
     两页共用一个对话框：#/settings、#/subscriptions 各占一条历史记录，返回键一层层退。 */
  const SETTINGS_HASH = '#/settings', SUBS_HASH = '#/subscriptions', HEALTH_HASH = '#/health';
  function panelOfHash(h) { return h === SETTINGS_HASH ? 'settings' : (h === SUBS_HASH || h === HEALTH_HASH) ? 'subs' : null; }
  let healthLoad = 0, healthSnapshot = null, subFilter = 'all';
  function paintSubscriptions() {
    const dialog = $('#healthView');
    if (!healthSnapshot || !dialog.open || dialog.dataset.page !== 'subs') return;
    const now = Date.now();
    const H = window.RebangHealth;
    const unavailable = channels().flatMap(c => Array.isArray(c.unavailable) ? c.unavailable.map(entry => ({
      id: entry && typeof entry === 'object' ? entry.id : entry,
      name: entry?.name, channel: c.name,
    })) : []);
    const {sources, generated_at} = healthSnapshot;
    const rows = H.subscriptionRows(sources, unavailable);
    const prevInput = $('#subQuery');
    const query = prevInput?.value || '';
    const prevActive = document.activeElement;
    const hadQueryFocus = !!prevInput && prevActive === prevInput;
    const prevFilterFocus = prevActive?.dataset?.subFilter ? (H.subFilterKey ? H.subFilterKey(prevActive.dataset.subFilter) : prevActive.dataset.subFilter) : '';
    const selStart = hadQueryFocus ? prevInput.selectionStart : null;
    const selEnd = hadQueryFocus ? prevInput.selectionEnd : null;
    subFilter = H.subFilterKey ? H.subFilterKey(subFilter) : subFilter;
    $('#healthBody').innerHTML = H.subscriptionGroupsHTML(
      rows, now, H.snapshotFreshness(generated_at, now) !== 'fresh', {filter: subFilter, query},
    );
    const input = $('#subQuery');
    const results = $('#subResults');
    const filters = $('#healthBody').querySelector('.sub-filters');
    const clearBtn = $('#subClear');
    const syncClearBtn = () => { if (clearBtn) clearBtn.hidden = !input.value.trim(); };
    const syncButtons = () => {
      for (const btn of $('#healthBody').querySelectorAll('[data-sub-filter]')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.subFilter === subFilter));
      }
    };
    const applyFilter = () => {
      syncButtons();
      syncClearBtn();
      results.innerHTML = H.subscriptionListHTML(rows, now, input.value, subFilter);
    };
    input.value = query;
    syncClearBtn();
    if (hadQueryFocus) {
      input.focus({preventScroll: true});
      if (selStart != null && selEnd != null) {
        try { input.setSelectionRange(selStart, selEnd); } catch { /* ignore */ }
      }
    } else if (prevFilterFocus) {
      $('#healthBody').querySelector(`[data-sub-filter="${prevFilterFocus}"]`)?.focus({preventScroll: true});
    }
    input.oninput = event => { if (!event.isComposing) applyFilter(); };
    input.addEventListener('compositionend', applyFilter);
    if (filters) {
      filters.onclick = event => {
        const btn = event.target.closest('[data-sub-filter]');
        if (!btn) return;
        const next = H.subFilterKey ? H.subFilterKey(btn.dataset.subFilter) : btn.dataset.subFilter;
        if (next === subFilter) return;
        subFilter = next;
        applyFilter();
      };
    }
    results.onclick = event => {
      if (!event.target.closest('[data-sub-reset]')) return;
      subFilter = 'all';
      input.value = '';
      applyFilter();
      $('#healthBody').querySelector('[data-sub-filter="all"]')?.focus();
    };
    $('#subClear').onclick = () => {
      input.value = '';
      applyFilter();
      input.focus();
    };
    healthSnapshot.counts = {sources: rows.sources.length, bloggers: rows.bloggers.length};
    updateHealthFreshness();
  }
  function updateHealthFreshness() {
    const dialog = $('#healthView');
    if (!healthSnapshot || !dialog.open || dialog.dataset.page !== 'subs') return;
    const now = Date.now();
    const state = window.RebangHealth.snapshotFreshness(healthSnapshot.generated_at, now);
    const stamp = $('#healthStamp');
    const {sources, bloggers} = healthSnapshot.counts;
    stamp.textContent = (state === 'unknown' ? '检查时间未知' :
      `${state === 'stale' ? '数据已过期 · ' : ''}检查于 ${L.fmtFull(healthSnapshot.generated_at)}`) + ` · ${sources} 个来源 · ${bloggers} 个博主`;
    stamp.hidden = false;
  }
  function setPanelTitle(text) {
    const h = $('#healthTitle');
    h.textContent = text;
    h.className = L.shuheiOk(text) ? 'sh' : 'sh-off';
  }
  function settingsHTML() {
    return `<ul class="health-rows settings-list"><li><button type="button" class="settings-row" data-open-subs>
      <span class="settings-row-main"><b>订阅管理</b><span>订阅的来源和博主，各自现在能不能取到</span></span>${L.icon('right')}</button></li></ul>`;
  }
  async function renderSubs() {
    const body = $('#healthBody'), stamp = $('#healthStamp'), dialog = $('#healthView');
    const load = ++healthLoad;
    healthSnapshot = null;
    subFilter = 'all';
    stamp.hidden = true;
    body.innerHTML = '<p class="muted" role="status">正在加载订阅状态…</p>';
    try {
      const data = await getJSON('health.json', true);
      if (load !== healthLoad || !dialog.open || dialog.dataset.page !== 'subs') return;
      if (data.schema !== 'rebang.source-health/1' || !Array.isArray(data.sources)) throw new Error('Invalid health snapshot');
      healthSnapshot = data;
      paintSubscriptions();
    } catch (e) {
      if (load === healthLoad && dialog.open) body.innerHTML = '<p class="muted" role="status">订阅状态暂时加载不出来。</p>';
    }
  }
  /** 打开设置面板的某一页。fromPop：浏览器前进后退触发，不再写历史 */
  function openPanel(page, fromPop = false) {
    openSeq++; navSeq++;
    const dialog = $('#healthView');
    if (!fromPop) history.pushState({panel: page}, '', page === 'subs' ? SUBS_HASH : SETTINGS_HASH);
    else if (location.hash === HEALTH_HASH) history.replaceState({...(history.state || {}), panel: 'subs'}, '', SUBS_HASH);   // 旧入口改指订阅管理
    if (dialog.open && dialog.dataset.page === page) return;
    dialog.dataset.page = page;
    if (!dialog.open) dialog.showModal();
    const body = $('#healthBody');
    body.scrollTop = 0;
    if (page === 'subs') { setPanelTitle('订阅管理'); renderSubs(); }
    else { ++healthLoad; healthSnapshot = null; subFilter = 'all'; setPanelTitle('设置'); $('#healthStamp').hidden = true; body.innerHTML = settingsHTML(); }
    syncMiniRail();
  }
  function openHealth() { openPanel('subs'); }
  function closePanel() {
    const dialog = $('#healthView');
    if (dialog.open) dialog.close();
    if (dialog.dataset.page === 'subs') $('#healthBody').replaceChildren();
    ++healthLoad; healthSnapshot = null; subFilter = 'all';
    syncMiniRail();
  }
  function leaveHealth() {
    if (history.state && history.state.panel) history.back();
    else { closePanel(); history.replaceState({home: true}, '', location.pathname + location.search); }
  }
  window.addEventListener('popstate', e => {
    const briefBack = pendingBriefBack;
    pendingBriefBack = null;
    const learnBack = pendingLearnBack;
    pendingLearnBack = null;
    const stackPop = pendingStackPop;
    pendingStackPop = null;
    openSeq++; navSeq++;               // 浏览器前进/后退：先作废在途的详情打开；要打开详情的分支下面会重新开
    const panel = panelOfHash(location.hash);
    if (panel) { openPanel(panel, true); return; }
    if ($('#healthView').open) closePanel();
    const st = e.state || {};
    if (stackPop && (!st.article || st.article === stackPop.id)) {
      navList = stackPop.navList;
      returnState = stackPop.returnState;
      openItem(stackPop.id, {
        fromPop: true,
        fromStackPop: true,
        restoreScrollTop: stackPop.scrollTop,
        expandCrossMentions: stackPop.cmExpanded,
        keepNav: true,
      });
      return;
    }
    if (st.article && articleStack.length > 0 && articleStack[articleStack.length - 1].id === st.article) {
      const prev = articleStack.pop();
      navList = prev.navList;
      returnState = prev.returnState;
      openItem(prev.id, {
        fromPop: true,
        fromStackPop: true,
        restoreScrollTop: prev.scrollTop,
        expandCrossMentions: prev.cmExpanded,
        keepNav: true,
      });
      return;
    }
    const briefRoute = parseBriefHash(location.hash);
    const learnRoute = parseLearnHash(location.hash);
    const hashId = !e.state ? L.parseItemHash(location.hash) : null;
    if (st.article) openItem(st.article, {fromPop: true, deepLink: L.parseItemHash(location.hash) === st.article});
    else if (learnRoute) {
      const wasArticle = articleOpen;
      const hadLearnReturn = Boolean(wasArticle && returnState && returnState.learn);
      const learnReturn = hadLearnReturn ? returnState : null;
      if (articleOpen) closeArticle({fromPop: true});
      if (isLearnExpiredClient()) {
        onLearnExpired();
        return;
      }
      if (learnBack && currentView() === 'learn') {
        restoreScroll(learnBack);
        return;
      }
      if (wasArticle && currentView() === 'learn') {
        if (learnReturn) restoreScroll(learnReturn);
        return;
      }
      openLearn({fromPop: true});
    } else if (briefRoute) {
      const wasArticle = articleOpen;
      const hadBriefReturn = Boolean(wasArticle && returnState && returnState.brief);
      const wasLearn = currentView() === 'learn';
      if (articleOpen) closeArticle({fromPop: true});
      const targetDate = briefRoute.date || st.date || null;
      if (briefBack && currentView() === 'brief' && (briefBack.brief.section === 'five' || briefBack.brief.tab === 'five' || briefBack.brief.tab === 'round' || !targetDate || targetDate === briefBack.brief.date)) {
        restoreScroll(briefBack);
        return;
      }
      if (wasLearn && mounted.brief?.getCurrentDoc?.() && (!targetDate || mounted.brief?.getSelectedDate?.() === targetDate)) {
        showView('brief', true);
        mounted.brief?.syncSubViews?.();
        return;
      }
      if (wasArticle && currentView() === 'brief' && (!targetDate || mounted.brief?.getSelectedDate?.() === targetDate)) {
        if (!hadBriefReturn) syncBriefSubViews();
        return;
      }
      openBrief(targetDate, {fromPop: true});
    } else if (/^#\/more\//.test(location.hash)) {
      // 旧「查看更多」链接（例如私聊稿里的）在已开着的页面里点开：跳到长流里那一段
      if (articleOpen) closeArticle({fromPop: true});
      const key = location.hash.slice(7);
      history.replaceState({home: true}, '', location.pathname + location.search);
      try { openMoreLink(decodeURIComponent(key)); } catch (err) { /* 坏链接 */ }
    } else if (hashId) {
      // 已开着的页面里再点一次私聊稿链接（只改了 #/item/…）：加载成功后才把历史条目替换成 {article}，失败时保持正文与地址栏一致
      openItem(hashId, {replaceHash: true, deepLink: true});
    } else {
      if (articleOpen) closeArticle({fromPop: true});
      if (currentView() === 'brief' || currentView() === 'learn') showView('channels', true);
    }
  });

  /* ---------- 刷新 ---------- */
  let refreshSeq = 0;
  function canRefresh() { return !$('#app').hasAttribute('aria-busy'); }
  async function installFreshPublication(fresh, {changed = true, idxSlug = channels()[curCh]?.slug, keepGroup = false} = {}) {
    const epoch = ++dataEpoch;
    const refreshOpenSeq = ++openSeq;
    const refreshNavSeq = navSeq;
    origLoadSeq++; origInFlight = null; abortPendingFinds();
    articleStack.length = 0; pendingStackPop = null;
    crossMentionsDoc = null; crossMentionsReq = null;
    longformPointsDoc = null; longformPointsReq = null; longformPointsFailed = false;
    learnMapDoc = null; learnMapReq = null;
    qwPack = null; qwPackVersion = null; qwPackBriefKey = null; qwBatch = 0; qwFallbackEntries = null; qwLoadFailed = false;
    items.clear(); idIndex = null; bloggers = null; bloggerFeeds.clear(); blFeed = null; blObs?.disconnect();
    blRequest = blVersion = blFailure = null; blFresh = blRecoveryUsed = false;
    $('#blRows').replaceChildren(); $('#blProfile').hidden = true; $('#blFoot').replaceChildren(); syncBloggerTopBar();
    if (blProfileBack) blProfileBack.scrollTop = 0;
    resetHotIndex(); Object.keys(hotDays).forEach(k => delete hotDays[k]);
    if (changed) {
      viewScroll.clear();
      pendingList = null;
      navList = null;
      closeMenu();
      if (zoom.open) closeZoom();
    }
    const reopen = changed && articleOpen && !swipeClosing && L.parseItemHash(location.hash) === articleId ? articleId : null;
    if (changed && articleOpen && !reopen && !swipeClosing) {
      closeArticle({fromPop: true});
      $('#articleBody').replaceChildren();
      history.replaceState({home: true}, '', location.pathname + location.search);
    }
    if (reopen) {
      flushArticleReadPos({captureIfMoved: true, clearActive: true});
      resetArticleOrigState();
      const lt = $('#artLangToggle');
      if (lt) { lt.hidden = true; syncLangToggleUI(false); }
      artItem = null;
      articleGen++;
      closeSheet();
      resetArticleToc();
      $('#articleTitle').textContent = '正在加载…'; $('#artCh').textContent = '';
      $('#articleBody').replaceChildren();
    }
    const primarySlug = await loadAll(fresh, true, {primarySlug: idxSlug});  // 只安装刚核对的这一份，不再请求第二份 meta
    if (epoch !== dataEpoch) return false;
    startBackgroundLoads(epoch, true, primarySlug);
    renderChannels();
    if (currentView() === 'hot') renderHot();
    mounted.favorites?.refresh?.();
    mounted.brief?.refresh?.(true);
    syncLearnEntries();
    mounted.learn?.onPublicationChange?.(meta);
    loadGuideBrief(true);
    if (currentView() === 'brief' && qwStarted && !mounted.brief?.getBriefContext?.()?.isPastDate) ensureFiveMinIndex(true);
    // 按频道名（slug）而不是下标恢复位置；旧的 world（环球）并入时事
    const idx = channels().findIndex(c => c.slug === (idxSlug === 'world' ? 'current' : idxSlug));
    if (idx > 0 || (idx === 0 && idxSlug === 'world')) jumpChannel(idx, 0, {keepGroup});
    else if (idx === 0 && keepGroup) renderChGroupBar(true);
    if (!booted) finalizeBoot({skipGuideBrief: true});
    const stillReopen = Boolean(
      reopen
      && openSeq === refreshOpenSeq
      && navSeq === refreshNavSeq
      && articleOpen
      && !swipeClosing
      && articleId === reopen
      && L.parseItemHash(location.hash) === reopen
    );
    if (stillReopen) await openItem(reopen, {fromPop: true, keepNav: true, deepLink: true, refreshing: true});
    if (epoch !== dataEpoch) return false;
    if (currentView() === 'blogger') await ensureBloggers();
    return epoch === dataEpoch;
  }
  async function doRefresh() {
    if (!canRefresh()) return;
    if (!booted) {
      const btn = $('#btnRefresh');
      btn.classList.remove('spin'); void btn.offsetWidth; btn.classList.add('spin'); setTimeout(() => btn.classList.remove('spin'), MOTION.slow + 50);
      const ok = await runBootLoad({retry: true});
      if (!ok) { updateHealthFreshness(); toast('刷新失败，网络或站点暂时连不上。'); }
      hidePtr();
      return;
    }
    const seq = ++refreshSeq;
    const btn = $('#btnRefresh');
    btn.classList.remove('spin'); void btn.offsetWidth; btn.classList.add('spin'); setTimeout(() => btn.classList.remove('spin'), MOTION.slow + 50);
    const NOTE = '刷新拿到的是最近一次发布的数据。';
    let fresh;
    try { fresh = await getJSON('meta.json', true, BOOT_TIMEOUT, false); } catch (e) {
      if (seq === refreshSeq) { updateHealthFreshness(); toast('刷新失败，网络或站点暂时连不上。'); hidePtr(); }
      return;
    }
    if (seq !== refreshSeq) return;  // 更早发起的检查不能倒写 meta，也不能重置新列表
    const changed = !meta || fresh.publication_id !== meta.publication_id || fresh.built_at !== meta.built_at || fresh.blogger_revision !== meta.blogger_revision;
    const recover = currentView() === 'blogger' && (!bloggers || blFeed?.stale || blFeed?.error || blFailure);
    if (changed || recover) {
      const ok = await installFreshPublication(fresh, {changed, idxSlug: channels()[curCh]?.slug, keepGroup: true});
      if (!ok || seq !== refreshSeq) return;
      toast((changed ? '有新内容，已更新。' : '已重新读取博主列表。') + NOTE);
    } else {
      meta = fresh;
      mounted.search?.refresh?.();
      idIndex = null;
      if (!hot && !hotRequest) loadCurrentHot(dataEpoch, true, true);
      mounted.favorites?.refresh?.();
      mounted.brief?.refresh?.(true);
      syncLearnEntries();
      mounted.learn?.onPublicationChange?.(meta);
      L.setSourcePlatforms(channels());
      paintSubscriptions();
      const curSlug = channels()[curCh]?.slug || '';
      const curGroup = activeGroupOf(curSlug);
      const curSt = curSlug ? activeStreamOf(curSlug, curGroup) : null;
      if (curSt && curSt.error) {
        curSt.error = null;
        curSt.stale = false;
        loadMore(curSlug, curGroup, {manual: true});
      }
      toast('没有新内容，已是最新。' + NOTE);
    }
    hidePtr();
  }
  function hidePtr() { const p = $('#ptr'); p.classList.remove('spin', 'show'); p.hidden = true; }

  /* ---------- 手势（沿用 v10：跟手、回弹、动量翻页；banner 内横滑不交给换频道） ---------- */
  function ensureHInd(s) { let ind = s.querySelector(':scope > .h-ind'); if (!ind) { ind = document.createElement('div'); ind.className = 'h-ind'; ind.innerHTML = '<i></i>'; ind.setAttribute('aria-hidden', 'true'); s.appendChild(ind); } return ind; }
  function updateHInd(s) {
    const ind = s.querySelector(':scope > .h-ind'); if (!ind) return;
    const thumb = ind.querySelector('i'); const cw = s.clientWidth, sw = s.scrollWidth, sl = s.scrollLeft;
    const track = ind.clientWidth || Math.max(0, cw - 32); const w = Math.max(24, track * (sw > cw ? cw / sw : 1));
    thumb.style.width = w + 'px'; thumb.style.transform = 'translateX(' + (track - w) * (Math.max(0, sl) / Math.max(1, sw - cw)) + 'px)';
  }
  function animateScrollX(el, to, ms) {
    const from = el.scrollLeft, dist = to - from;
    if (Math.abs(dist) < 1) { el.scrollLeft = to; return; }
    const dur = REDUCE.matches ? 1 : (ms != null ? ms : Math.min(MOTION.slow, MOTION.fast + Math.abs(dist) * 0.25)); const t0 = performance.now();
    el.style.scrollSnapType = 'none';
    (function frame(now) { const p = Math.min(1, (now - t0) / dur); el.scrollLeft = from + dist * (1 - Math.pow(1 - p, 3)); updateHInd(el); if (p < 1) requestAnimationFrame(frame); else { el.scrollLeft = to; el.style.scrollSnapType = 'x mandatory'; } })(t0);
  }
  function bindHSwipe(scroller) {
    if (!scroller) return;
    if (scroller._gAbort) scroller._gAbort.abort();
    const ac = new AbortController(); scroller._gAbort = ac;
    ensureHInd(scroller); updateHInd(scroller);
    let sx, sy, sl, axis, lastX, lastT, vel, dragging, skip = false;
    const opt = {signal: ac.signal, passive: true};
    scroller.addEventListener('touchstart', e => {
      skip = false;
      const t = e.touches[0]; sx = t.clientX; sy = t.clientY; sl = scroller.scrollLeft; axis = null; lastT = performance.now(); lastX = sx; vel = 0; dragging = false;
      scroller.style.scrollSnapType = 'none'; scroller.style.transform = '';
    }, opt);
    scroller.addEventListener('touchmove', e => {
      if (skip) return;
      const t = e.touches[0]; const dx = t.clientX - sx, dy = t.clientY - sy;
      if (!axis) { if (Math.abs(dx) + Math.abs(dy) < 8) return; axis = Math.abs(dx) > Math.abs(dy) + 4 ? 'x' : 'y'; }
      if (axis !== 'x') return;
      if (e.cancelable) e.preventDefault();
      dragging = true; scroller.classList.add('is-drag');
      const now = performance.now(); vel = (t.clientX - lastX) / Math.max(1, now - lastT); lastX = t.clientX; lastT = now;
      const max = Math.max(0, scroller.scrollWidth - scroller.clientWidth);
      let next = sl - dx, extra = 0;
      if (next < 0) { extra = next * 0.32; next = 0; } else if (next > max) { extra = (next - max) * 0.32; next = max; }
      scroller.scrollLeft = next; scroller.style.transform = extra ? 'translateX(' + (-extra) + 'px)' : ''; updateHInd(scroller);
    }, {signal: ac.signal, passive: false});
    const end = () => {
      if (skip) { skip = false; return; }
      if (!dragging && axis == null) { scroller.style.scrollSnapType = 'x mandatory'; return; }
      dragging = false; axis = null;
      if (scroller.style.transform) { scroller.style.transition = MOTION.tr('transform', MOTION.slow); scroller.style.transform = 'translateX(0)'; setTimeout(() => { scroller.style.transition = ''; scroller.style.transform = ''; }, MOTION.slow + 20); }
      const w = scroller.clientWidth || 1, raw = scroller.scrollLeft, max = Math.max(0, scroller.scrollWidth - scroller.clientWidth);
      let idx = Math.round(raw / w); if (Math.abs(vel) > 0.35) idx = vel < 0 ? Math.ceil(raw / w) : Math.floor(raw / w);
      animateScrollX(scroller, Math.max(0, Math.min(max, idx * w)));
      setTimeout(() => scroller.classList.remove('is-drag'), MOTION.base + 20);
    };
    scroller.addEventListener('touchend', end, opt); scroller.addEventListener('touchcancel', end, opt);
    scroller.addEventListener('scroll', () => updateHInd(scroller), opt);
  }
  /* ---------- 手势总表（2026-11-15 22:08 阿欢要求「定好优先级并测试」）----------
     一次触摸只归一种手势，先按「从哪里开始」判，再按「先往哪个方向动」判（动 8px 后锁定方向）：
       1. 详情页：从屏幕左边缘 24px 内开始往右滑 → 返回；其余横滑 → 上一条 / 下一条（详情页里没有频道和 banner 横滑）。
       2. banner 区域里横滑 → 只翻 banner（bindHSwipe，换频道不接手）。
       3. 横向可滚的条（平台图标、日期、人物、热搜 tab）→ 原生横滚，谁也不接手。
       4. 频道长流、博主平台列表 → 横滑只切到相邻频道或平台。博主列表给屏幕边缘、配图和个人页保留原手势。
       5. 收藏、分享等一律长按卡片弹菜单，频道/博主/收藏/热搜/搜索结果都一样。
       6. 竖向：列表已在最顶上且往下拉 → 下拉刷新；否则正常滚动。
       7. 长按卡片 0.5 秒且手指几乎没动（< 8px）→ 卡片菜单（收藏/分享/复制链接/打开原文）；之后的点击不再打开详情。
       8. 底栏同一个按钮 0.35 秒内点两下 → 当前页回到顶部（点一下照常切页）。 */
  const EDGE = 24, LOCK = 8, CH_SWIPE = 64, PULL_GO = 56, LONG_MS = 500;
  const CARD_SEL = '.feed-row, .tweet, .row-item, .hero, .hot-list li';
  const HSCROLL_SEL = '.chips, .dates, .hot-tabs, .banner-rail, .banner-wrap, .drop, pre, .b-pre';
  const SCROLLER_SEL = '.feed-root, .sub, .article-body';
  let g = null, suppressClickUntil = 0;
  /** 热搜一行没有站内条目：用它的外链拼一个只读条目（收藏里点开显示标题 +「打开原文」，分享给外链） */
  function hotItem(li) {
    const a = li.querySelector('a'); if (!a || !a.href) return null;
    const sec = li.closest('.hot'), tab = sec && sec.querySelector('.hot-tabs .on b');
    const title = (li.querySelector('.t') || a).textContent.trim();
    return {id: hotIdOf(a.href), kind: 'news', hot: true, hot_date: hotDay || '', title, summary: '', url: a.href, source_name: tab ? `${tab.textContent.trim()}热搜` : '热搜', published_at: ''};
  }
  function cardItem(card) {
    if (card?.hasAttribute('data-favorite-unavailable')) return null;
    if (card && card.matches('.hot-list li')) return hotItem(card);
    const id = card && (card.dataset.id || card.dataset.itemId);
    if (!id) return null;
    if (items.get(id)) return items.get(id);
    const fav = safeFavList().find(x => x.id === id) || null;
    return fav || {id};
  }
  function linkOf(it) {
    if (it && it._vaultDetail) return L.safeHttpUrl(it._vaultDetail.canonical_url || it.url) || '';
    if (it && it.hot) return L.safeHttpUrl(it.url) || '';
    return location.origin + location.pathname + L.itemHash(it.id);
  }
  async function copyText(t) {
    const str = String(t ?? '');
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      try { await navigator.clipboard.writeText(str); return true; } catch (e) { /* 降级 */ }
    }
    let ta = null;
    try {
      ta = document.createElement('textarea');
      ta.value = str;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      return Boolean(document.execCommand && document.execCommand('copy'));
    } catch (e2) {
      return false;
    } finally {
      if (ta && ta.parentNode) ta.remove();
    }
  }
  async function shareItem(it) {
    const url = linkOf(it), title = L.display(it).title || it.title || '拾光资讯';
    if (!url) { toast('该条没有可分享的公开原链。'); return; }
    if (navigator.share) { try { await navigator.share({title, url}); return; } catch (e) { if (e && e.name === 'AbortError') return; } }
    toast(await copyText(url) ? '已复制这条的链接，可以粘贴分享。' : '没能复制链接，请长按卡片选「复制链接」再试。');
  }
  function pulseClass(el, cls, ms) {
    if (!el || REDUCE.matches || !ms) return;
    el.classList.remove(cls);
    void el.offsetWidth;
    el.classList.add(cls);
    clearTimeout(el._pulseT);
    el._pulseT = setTimeout(() => el.classList.remove(cls), ms + 30);
  }
  function syncCardFavs(scope) {
    const F = window.RebangFavorites;
    const vc = vaultClient();
    if ((!F || !F.isFavorite) && !(vc && vc.authenticated)) return;
    $$('[data-card-fav]', scope || document).forEach(btn => {
      const card = btn.closest('[data-id]');
      const id = card && card.dataset.id;
      const it = id ? items.get(id) : null;
      const on = safeIsFav(id, it || id);
      btn.classList.toggle('on', on);
      btn.setAttribute('aria-pressed', String(on));
      btn.setAttribute('aria-label', on ? '取消收藏' : '收藏');
      btn.innerHTML = L.icon('fav');
    });
  }
  function toggleFav(it) {
    const F = window.RebangFavorites;
    const vc = vaultClient();
    if (vc && (vc.authenticated || vc.isPendingOrUnavailable) && F && typeof F.performFavoriteAction === 'function') {
      const full = (it && it._vaultDetail) ? it : (items.get(it.id) || it);
      return F.performFavoriteAction(full, {
        vault: vc,
        toast,
        onSync: ({action, res}) => {
          syncCardFavs();
          syncWorkbenchUnread();
          if (articleId === full.id) syncArtFav();
          if (mounted.favorites && typeof mounted.favorites.reloadVaultList === 'function') {
            mounted.favorites.reloadVaultList();
          }
          if (res && res.ok && action === 'save') {
            $$(`[data-id="${CSS.escape(full.id)}"] [data-card-fav]`).forEach(b => pulseClass(b, 'is-pop', MOTION.base));
            if (articleId === full.id) {
              pulseClass($('#dFav'), 'is-pop', MOTION.base);
              const artBtn = $('#articleBody [data-favorite-button]');
              if (artBtn) pulseClass(artBtn, 'is-pop', MOTION.base);
            }
          }
          if (vaultArticleDetail && res && res.ok && (action === 'trash' || action === 'restore')) {
            openVaultItem(vaultArticleDetail.favorite_id);
          }
        },
      });
    }
    if (!F || !F.toggle) { toast('收藏功能还没接入。'); return; }
    const full = items.get(it.id) || it;
    const res = F.toggle(full);
    if (mounted.favorites && mounted.favorites.refresh) mounted.favorites.refresh();
    syncCardFavs();
    const on = res && res.ok !== false ? Boolean(res.on) : safeIsFav(it.id, full);
    const btn = $('#articleBody [data-favorite-button]');
    if (btn && articleId === it.id) { btn.classList.toggle('on', on); btn.textContent = on ? '取消收藏' : '收藏这条'; btn.setAttribute('aria-pressed', String(on)); }
    if (articleId === it.id) syncArtFav();
    syncWorkbenchUnread();
    if (!res || res.ok === false) {
      toast((res && res.message) || '浏览器存储空间不足，未能保存');
      return res;
    }
    if (res.on) {
      $$(`[data-id="${CSS.escape(it.id)}"] [data-card-fav]`).forEach(b => pulseClass(b, 'is-pop', MOTION.base));
      if (articleId === it.id) { pulseClass($('#dFav'), 'is-pop', MOTION.base); if (btn) pulseClass(btn, 'is-pop', MOTION.base); }
      toast('已收藏，只存在这台设备的浏览器里。');
    } else if (res.removed && typeof F.restore === 'function') {
      const removedSnap = res.removed;
      const removedIdx = res.index;
      toast('已取消收藏', {
        duration: 6000,
        actionLabel: '撤销',
        onAction: () => {
          const restored = F.restore(removedSnap, removedIdx);
          if (mounted.favorites && mounted.favorites.refresh) mounted.favorites.refresh();
          syncCardFavs();
          syncWorkbenchUnread();
          if (articleId === it.id) {
            syncArtFav();
            const artBtn = $('#articleBody [data-favorite-button]');
            const nowOn = safeIsFav(it.id, full);
            if (artBtn) { artBtn.classList.toggle('on', nowOn); artBtn.textContent = nowOn ? '取消收藏' : '收藏这条'; artBtn.setAttribute('aria-pressed', String(nowOn)); }
          }
          toast(restored && restored.ok ? '已恢复收藏' : ((restored && restored.message) || '浏览器存储空间不足，未能保存'));
        },
      });
    } else {
      toast('已取消收藏。');
    }
    return res;
  }
  let menuOpener = null, menuAnchor = null;
  /* 长按菜单贴着手指出（2026-12-10 阿欢：竖屏时菜单跑到别处）。原来是底部弹层 / ≥768 居中对话框，和长按位置无关；
     底部弹层又跟着外壳底边走，外壳高度报短时整块浮在半空。现在按长按点（没有点就用打开它的按钮）放，
     放不下就翻到上面，再夹进去掉安全区后的屏幕范围里。坐标全部相对 #cardMenu 自身（它铺满外壳）。 */
  const MENU_GAP = 12, MENU_EDGE = 12;
  function placeMenu() {
    const menu = $('#cardMenu'), box = menu && menu.querySelector('.box');
    if (!box || !menu.classList.contains('is-pop')) return;
    const r = menu.getBoundingClientRect(), env = insetProbe();
    env.bottom = Math.max(env.bottom, parseFloat(document.documentElement.style.getPropertyValue('--safe-bot')) || 0);   // env() 报 0 时 fitStandalone 补的值
    const W = r.width, H = r.height;
    const maxHeight = Math.max(0, Math.floor(H - 2 * MENU_EDGE - env.top - env.bottom));
    box.style.maxHeight = maxHeight + 'px';
    const w = box.offsetWidth, h = box.offsetHeight;
    const minTop = MENU_EDGE + env.top, maxTop = Math.max(minTop, H - MENU_EDGE - env.bottom - h);
    const minLeft = MENU_EDGE, maxLeft = Math.max(minLeft, W - MENU_EDGE - w);
    let ax = W / 2, below = H / 2 - h / 2, above = below + h, viaPoint = false;
    if (menuAnchor && menuAnchor.point) {
      ax = menuAnchor.point.x - r.left; const y = menuAnchor.point.y - r.top;
      below = y + MENU_GAP; above = y - MENU_GAP - h; viaPoint = true;
    } else if (menuAnchor && menuAnchor.el && menuAnchor.el.isConnected) {
      const b = menuAnchor.el.getBoundingClientRect();
      ax = b.left + b.width / 2 - r.left; below = b.bottom - r.top + 6; above = b.top - r.top - 6 - h; viaPoint = true;
    }
    let top = viaPoint ? (below <= maxTop ? below : above >= minTop ? above : below) : below;
    top = Math.min(Math.max(top, minTop), maxTop);
    const left = Math.min(Math.max(ax - w / 2, minLeft), maxLeft);
    box.style.left = Math.round(left) + 'px'; box.style.top = Math.round(top) + 'px';
    box.style.setProperty('--pop-ox', Math.round(Math.min(Math.max(ax - left, 0), w)) + 'px');
    box.style.setProperty('--pop-oy', top >= below - 1 ? '0px' : Math.round(h) + 'px');
  }
  function openMenu(card, opener, point) {
    const it = cardItem(card); if (!it) return false;
    closeToc({restoreFocus: false});
    if (zoom.open) closeZoom({restoreFocus: false});
    if ($('#actSheet')?.classList.contains('on')) closeSheet({restoreFocus: false});
    const full = items.get(it.id) || it;
    const on = safeIsFav(it.id, full);
    const menu = $('#cardMenu');
    menuOpener = opener || document.activeElement;
    const prev = L.display(full).title || full.title || String(L.display(full).summary || '').slice(0, 90);
    const box = menu.querySelector('.box');
    box.innerHTML = `<div class="handle"></div>${prev ? `<div class="menu-ttl">${L.esc(prev)}</div>` : ''}
      <div class="menu-list"><button type="button" data-menu="fav" class="${on ? 'red' : ''}">${L.icon('fav')}<span>${on ? '取消收藏' : '收藏'}</span></button><button type="button" data-menu="share">${L.icon('share')}<span>分享</span></button>
      <button type="button" data-menu="copy">${L.icon('ulink')}<span>复制链接</span></button>${full.url ? `<button type="button" data-menu="open">${L.icon('link')}<span>打开原文</span></button>` : ''}</div><button type="button" data-menu="cancel" class="cancel sh-cancel">取消</button>`;
    box.tabIndex = -1;
    menuAnchor = {point: point || null, el: point ? null : (opener && opener !== document.body ? opener : card)};
    menu.classList.add('is-pop');
    placeMenu();
    menu._item = full; menu.setAttribute('aria-modal', 'true'); menu.classList.add('on'); menu.setAttribute('aria-hidden', 'false');
    syncModalScrollLock();
    try { box.focus({preventScroll: true}); } catch (e) {}
    return true;
  }
  function closeMenu(opts = {}) {
    const m = $('#cardMenu');
    if (!m.classList.contains('on')) return;
    m.classList.remove('on'); m.setAttribute('aria-hidden', 'true'); m._item = null; menuAnchor = null;
    if (g && g.kind === 'menu') clearGesture();
    else if (suppressClickUntil > performance.now() + MENU_SUPPRESS_AFTER_LIFT_MS) {
      suppressClickUntil = performance.now() + MENU_SUPPRESS_AFTER_LIFT_MS;
    }
    syncModalScrollLock();
    const back = menuOpener;
    menuOpener = null;
    if (opts.restoreFocus !== false) restoreFocus(back);
  }
  async function onMenu(e) {
    const m = $('#cardMenu');
    if (performance.now() < suppressClickUntil) return;   // 长按松手时浏览器补发的那次点击会落在菜单遮罩上，不能当成「点空白关闭」
    const b = e.target.closest('[data-menu]');
    if (!b) { if (e.target === m) closeMenu(); return; }
    const it = m._item; const act = b.dataset.menu; closeMenu();
    if (!it || act === 'cancel') return;
    if (act === 'fav') toggleFav(it);
    else if (act === 'share') shareItem(it);
    else if (act === 'copy') toast(await copyText(linkOf(it)) ? '链接已复制。' : '没能复制链接。');
    else if (act === 'open' && it.url) window.open(it.url, '_blank', 'noopener');
  }
  function setPtr(show, txt, spin) { const ptr = $('#ptr'); ptr.style.top = Math.max(0, $('.views').getBoundingClientRect().top) + 'px'; ptr.hidden = !show; ptr.classList.toggle('show', !!show); ptr.classList.toggle('spin', !!spin); if (txt) ptr.querySelector('.ptr-txt').textContent = txt; }
  function hasActiveTextSelection() {
    const sel = window.getSelection && window.getSelection();
    return Boolean(sel && !sel.isCollapsed && String(sel.toString() || '').length > 0);
  }
  const MENU_SUPPRESS_AFTER_LIFT_MS = 250;
  function clearGesture(opts = {}) {
    if (!g) return null;
    const prev = g;
    g = null;
    clearTimeout(prev.long);
    if (prev.unbind) prev.unbind();
    if (prev.kind === 'menu') {
      if (opts.clearSuppress) suppressClickUntil = 0;
      else if (opts.capSuppress !== false) {
        suppressClickUntil = Math.min(suppressClickUntil, performance.now() + MENU_SUPPRESS_AFTER_LIFT_MS);
      }
    }
    return prev;
  }
  function onTouchStart(e) {
    if (zoom.open || e.target.closest('#zoomView, #artToc')) { clearGesture(); return; }
    if (e.touches.length !== 1) { clearGesture(); return; }
    clearGesture({clearSuppress: true});
    const t = e.touches[0], target = e.target;
    if (target.closest('#cardMenu')) { suppressClickUntil = 0; return; }
    const inArticle = !!target.closest('#articleView');
    if (inArticle && hasActiveTextSelection()) { g = null; return; }
    const tableScroll = inArticle && target.closest('.b-table-scroll');
    // 「另有 N 个来源」折叠控件、互动栏按钮与已展开支持划词复制的正文/引用区不算卡片长按区域：按住不弹卡片菜单
    const card = !inArticle && !target.closest('[data-dup], #bloggerList button, .act-bar button, .is-inline-expanded, .quote.is-ref-expanded') ? target.closest(CARD_SEL) : null;
    const bloggerPlat = !person && t.clientX > EDGE && t.clientX < window.innerWidth - EDGE &&
      target.closest('#view-blogger .sub') && !target.closest('.media-grid') ? plat : null;
    const state = {x0: t.clientX, y0: t.clientY, x: t.clientX, y: t.clientY, t0: performance.now(), axis: null, target, card,
      inArticle, edge: inArticle && t.clientX <= EDGE,
      hscroll: !!target.closest(HSCROLL_SEL) || !!(tableScroll && tableScroll.scrollWidth > tableScroll.clientWidth),
      bloggerPlat,
      lrChannels: !!target.closest('.feed-root.lr'), scroller: target.closest(SCROLLER_SEL), kind: null, long: null, unbind: null};
    g = state;
    // 列表刷新会摘除正在按住的卡片节点：按 Touch Events 规范，后续事件仍派发到该离屏节点且不再冒泡到 .app，必须在原 target 监听兜底
    if (target && target !== $('.app') && typeof target.addEventListener === 'function') {
      const onDetachedEnd = ev => { if (g === state && !target.isConnected) onTouchEnd(ev); };
      const onDetachedMove = ev => {
        if (g !== state || target.isConnected) return;
        const pt = ev.touches && ev.touches[0];
        if (!pt) return;
        if (Math.abs(pt.clientX - state.x0) >= LOCK || Math.abs(pt.clientY - state.y0) >= LOCK) {
          clearTimeout(state.long);
          state.long = null;
          if (state.kind !== 'menu') state.axis = 'y';
        }
      };
      target.addEventListener('touchend', onDetachedEnd, {passive: true});
      target.addEventListener('touchcancel', onDetachedEnd, {passive: true});
      target.addEventListener('touchmove', onDetachedMove, {passive: true});
      state.unbind = () => {
        target.removeEventListener('touchend', onDetachedEnd);
        target.removeEventListener('touchcancel', onDetachedEnd);
        target.removeEventListener('touchmove', onDetachedMove);
      };
    }
    if (card) state.long = setTimeout(() => {
      if (g !== state || state.axis) return;
      if (!openMenu(card, null, {x: state.x, y: state.y})) { clearGesture(); return; }
      state.kind = 'menu';
      suppressClickUntil = performance.now() + 60000;
      if (navigator.vibrate) navigator.vibrate(10);
      card.classList.add('press');
      setTimeout(() => card.classList.remove('press'), MOTION.slow);
    }, LONG_MS);
  }
  function onTouchMove(e) {
    if (!g) return;
    if (g.inArticle && hasActiveTextSelection()) { clearGesture(); return; }
    const t = e.touches[0]; g.x = t.clientX; g.y = t.clientY;
    const dx = g.x - g.x0, dy = g.y - g.y0;
    if (!g.axis) {
      if (Math.abs(dx) < LOCK && Math.abs(dy) < LOCK) return;
      clearTimeout(g.long);
      if (g.kind === 'menu') return;
      const blSwipeLock = !g.inArticle && !g.hscroll && !g.lrChannels && Boolean(g.bloggerPlat);
      g.axis = (blSwipeLock ? Math.abs(dx) > Math.abs(dy) * 1.6 : Math.abs(dx) > Math.abs(dy) + 4) ? 'x' : 'y';
      if (g.axis === 'x') {
        if (g.inArticle) g.kind = g.edge && dx > 0 ? 'back' : (g.hscroll ? null : 'step');                       // 规则 1
        else if (g.hscroll) g.kind = null;                                                                         // 规则 2–3
        else if (g.lrChannels) g.kind = 'chswipe';                                                                 // 规则 4
        else if (g.bloggerPlat) g.kind = 'blswipe';
      } else if (dy > 0 && g.scroller && g.scroller.scrollTop <= 0 && !g.inArticle && canRefresh()) {
        g.kind = 'pull';  // 首屏还在加载时，不提示用户松开刷新
      }
    }
    if (!g.kind || g.kind === 'menu') return;
    if (e.cancelable) e.preventDefault();
    if (g.kind === 'back') { $('#articleView').style.transform = `translateX(${Math.max(0, dx)}px)`; }
    else if (g.kind === 'step') { $('#articleBody').style.transform = `translateX(${dx * 0.35}px)`; }
    else if (g.kind === 'chswipe') { $('#channelRoot').style.transform = `translateX(${dx * 0.3}px)`; } else if (g.kind === 'pull') {
      g.pull = Math.max(0, dy * 0.42); g.scroller.style.transform = `translateY(${Math.min(72, g.pull)}px)`;
      setPtr(true, g.pull > PULL_GO ? '松开刷新' : '下拉刷新', false);
    }
  }
  function onTouchEnd(e) {
    const s0 = clearGesture({capSuppress: false});
    if (!s0) return;
    const dx = s0.x - s0.x0;
    if (s0.kind === 'menu') { suppressClickUntil = performance.now() + MENU_SUPPRESS_AFTER_LIFT_MS; return; }   // 只吞掉松手时补发的那一下点击
    if (s0.kind === 'back') {
      const av = $('#articleView');
      const gen = articleGen;
      if (dx > 80) {
        swipeClosing = true;
        openSeq++; navSeq++;
        av.style.transition = MOTION.tr('transform', MOTION.fast);
        av.style.transform = 'translateX(100%)';
        setTimeout(() => {
          if (articleGen !== gen) return;
          av.style.transition = '';
          if (articleOpen) closeArticle();
        }, MOTION.fast);
      }
      else { av.style.transition = MOTION.tr('transform', MOTION.base); av.style.transform = ''; setTimeout(() => { if (articleGen === gen) av.style.transition = ''; }, MOTION.base); }
    } else if (s0.kind === 'step') {
      const body = $('#articleBody'); body.style.transform = '';
      if (Math.abs(dx) > 60) step(dx < 0 ? 1 : -1);
    } else if (s0.kind === 'chswipe') {
      const root = $('#channelRoot');
      suppressClickUntil = performance.now() + 300;
      root.style.transition = MOTION.tr('transform', MOTION.fast); root.style.transform = '';
      setTimeout(() => { root.style.transition = ''; }, MOTION.fast + 10);
      if (Math.abs(dx) >= CH_SWIPE) jumpChannel(curCh + (dx < 0 ? 1 : -1), dx < 0 ? 1 : -1);
    } else if (s0.kind === 'blswipe') {
      if (e.type === 'touchcancel' || e.type === 'pointercancel' || currentView() !== 'blogger' || articleOpen || person || plat !== s0.bloggerPlat) return;
      suppressClickUntil = performance.now() + 300;
      if (Math.abs(dx) < CH_SWIPE) return;
      if (plat === 'all') {
        const idx = L.BLOGGER_RHYTHMS.indexOf(blRhythm);
        const nextR = L.BLOGGER_RHYTHMS[idx + (dx < 0 ? 1 : -1)];
        if (idx >= 0 && nextR) pickRhythm(nextR);
      } else {
        const filters = bloggerFilters();
        const i = filters.findIndex(p => p.id === plat);
        const next = filters[i + (dx < 0 ? 1 : -1)];
        if (i >= 0 && next) pickPlat(next.id);
      }
    } else if (s0.kind === 'pull') {
      const el = s0.scroller; const go = (s0.pull || 0) > PULL_GO;
      el.style.transition = MOTION.tr('transform', MOTION.slow); el.style.transform = 'translateY(0)';
      setTimeout(() => { el.style.transition = ''; el.style.transform = ''; }, MOTION.slow);
      if (go) { setPtr(true, '正在刷新', true); doRefresh(); } else setPtr(false);
    }
  }
  function bindTouch() {
    const app = $('.app');
    app.addEventListener('touchstart', onTouchStart, {passive: true});
    app.addEventListener('touchmove', onTouchMove, {passive: false});
    app.addEventListener('touchend', onTouchEnd, {passive: true});
    app.addEventListener('touchcancel', onTouchEnd, {passive: true});
    app.addEventListener('contextmenu', e => { if (!e.target.closest('#articleView') && e.target.closest(CARD_SEL) && !e.target.closest('.is-inline-expanded, .quote.is-ref-expanded')) e.preventDefault(); });
    // 列表一滚动就取消长按计时：有的浏览器滚动开始后不再派发 touchmove，手指停住会被误判成长按弹菜单
    app.addEventListener('scroll', () => { if (g && g.long && g.kind !== 'menu') { clearTimeout(g.long); g.long = null; } }, {passive: true, capture: true});
    // 浏览器若因节点脱离 DOM 跳过 touchend，由全局 pointerup/pointercancel 兜底收口
    const onGlobalPointerEnd = ev => {
      if (!g) return;
      if (ev.pointerType && ev.pointerType !== 'touch') return;
      if (g.target && g.target.isConnected) return;
      onTouchEnd(ev);
    };
    window.addEventListener('pointerup', onGlobalPointerEnd, {capture: true, passive: true});
    window.addEventListener('pointercancel', onGlobalPointerEnd, {capture: true, passive: true});
    // 鼠标/触控笔主动点击菜单或新操作，立即解除残留的长按屏蔽
    window.addEventListener('pointerdown', ev => {
      if (ev.pointerType === 'touch') return;
      if (g && g.kind === 'menu') clearGesture({clearSuppress: true});
      else if (ev.target && typeof ev.target.closest === 'function' && ev.target.closest('#cardMenu')) suppressClickUntil = 0;
    }, {capture: true, passive: true});
    window.addEventListener('blur', () => clearGesture());
    document.addEventListener('visibilitychange', () => { if (document.hidden) clearGesture(); });
  }
  function scrollTopOf(view) {
    if (view === 'channels') return $('#channelRoot');
    if (view === 'favorites') return $('#view-favorites .sub');
    return $(`#view-${view} .sub`);
  }
  let lastTab = {view: null, t: 0};
  function onTab(view) {
    const now = performance.now();
    if (lastTab.view === view && now - lastTab.t < 350 && currentView() === view) {
      const el = scrollTopOf(view); if (el) el.scrollTo({top: 0, behavior: REDUCE.matches ? 'auto' : 'smooth'});
      lastTab = {view: null, t: 0}; return;
    }
    lastTab = {view, t: now};
    showView(view);
  }
  function updateBannerPager(rail) {
    const pager = rail.closest('.banner-wrap').querySelector('.banner-pager');
    const n = rail.querySelectorAll('.banner-slide').length; const i = Math.min(n, Math.max(1, Math.round(rail.scrollLeft / (rail.clientWidth || 1)) + 1));
    pager.textContent = i + ' / ' + n; pager.setAttribute('aria-label', `第 ${i} 屏，共 ${n} 条`);
  }
  function bindGestures() {
    $$('.banner-rail').forEach(rail => { bindHSwipe(rail); rail.addEventListener('scroll', () => updateBannerPager(rail), {passive: true}); updateBannerPager(rail); });
  }

  /* ---------- 图片/视频全屏查看（现有栈，不另加依赖）：点开、左右滑、图片双指缩放、点空白或下滑关闭 ----------
   * 视频用原生 <video controls playsinline>，不自动出声；GIF 静音循环；离开当前一项就暂停；
   * 播放出错保留封面，并给出原帖链接。 */
  const zoom = {items: [], urls: [], i: 0, open: false, scale: 1, tx: 0, ty: 0, start: null, origin: '', opener: null};
  const ARTICLE_ZOOM_EXCLUDE_SEL = '.art-orig, .orig, .quote, .hd, .d-meta, .q-hd, .comment';
  function isHiddenBrokenArticleImg(img) {
    if (!img) return true;
    if (img.hidden) return true;
    if (img.closest('.b-img.is-broken')) return true;
    const next = img.nextElementSibling;
    if (next && next.classList && next.classList.contains('img-fallback')) return true;
    return false;
  }
  function imageCaptionOf(imgEl) {
    if (!imgEl) return '';
    const fig = imgEl.closest('figure.b-img');
    if (fig) {
      const next = fig.nextElementSibling;
      if (next && next.classList && next.classList.contains('b-caption')) {
        const cap = (next.textContent || '').trim();
        if (cap) return cap;
      }
      const fc = fig.querySelector('figcaption');
      if (fc && fc.textContent.trim()) return fc.textContent.trim();
    }
    return (imgEl.getAttribute('alt') || '').trim();
  }
  function zoomImageDedupKey(type, src) {
    if (type !== 'image') return `${type}:${src}`;
    const canon = L.canonicalImageKey ? L.canonicalImageKey(src) : '';
    return `image:${canon || src}`;
  }
  /** 详情页灯箱全文 1 / N 串联：按 DOM 顺序汇总主正文、顶部宫格与 cover，CDN 归一化去重并采集图注，排除原稿/引用/破图隐藏项 */
  function articleZoomUrlsFrom(articleBody, el) {
    const items = [];
    const seen = new Map();
    let origin = '';
    let activeIndex = -1;
    const clickedGrid = el.closest('[data-media-list]');
    const clickedGridIdx = clickedGrid ? Number(el.dataset.mediaI) : -1;
    articleBody.querySelectorAll('.media-grid[data-media-list], img[data-zoom]').forEach(node => {
      if (node.closest(ARTICLE_ZOOM_EXCLUDE_SEL)) return;
      if (node.matches('.media-grid[data-media-list]')) {
        let gridItems = [];
        try {
          gridItems = JSON.parse(node.dataset.mediaList)
            .map(m => ({type: m.t, src: m.u, poster: m.p || '', caption: m.a || m.alt || ''}))
            .filter(m => m.src);
        } catch (e) { gridItems = []; }
        if (!origin && node.dataset.origin) origin = node.dataset.origin;
        gridItems.forEach((m, gi) => {
          const cellEl = node.querySelector(`[data-media-i="${gi}"]`);
          if (m.type === 'image') {
            if (cellEl && cellEl.tagName === 'IMG' && isHiddenBrokenArticleImg(cellEl)) return;
            if (!m.caption && cellEl && cellEl.tagName === 'IMG') m.caption = imageCaptionOf(cellEl);
          }
          const key = zoomImageDedupKey(m.type, m.src);
          if (!seen.has(key)) {
            seen.set(key, items.length);
            items.push(m);
          }
          if (clickedGrid === node && gi === clickedGridIdx) {
            activeIndex = seen.get(key);
            if (node.dataset.origin) origin = node.dataset.origin;
          }
        });
        return;
      }
      if (node.closest('.media-grid[data-media-list]')) return;
      if (isHiddenBrokenArticleImg(node)) return;
      const u = node.dataset.zoom || node.getAttribute('src') || node.currentSrc || node.src;
      if (!u) return;
      const key = zoomImageDedupKey('image', u);
      const caption = imageCaptionOf(node);
      if (!seen.has(key)) {
        seen.set(key, items.length);
        items.push({type: 'image', src: u, caption});
      } else if (caption && !items[seen.get(key)].caption) {
        items[seen.get(key)].caption = caption;
      }
      if (node === el) activeIndex = seen.get(key);
    });
    if (activeIndex < 0) {
      const cur = el.dataset.zoom || el.getAttribute('src') || el.currentSrc || el.src;
      const curKey = cur ? zoomImageDedupKey('image', cur) : '';
      if (curKey && seen.has(curKey)) activeIndex = seen.get(curKey);
      else if (items.length) activeIndex = 0;
      else if (cur && !isHiddenBrokenArticleImg(el)) return {items: [{type: 'image', src: cur, caption: imageCaptionOf(el)}], i: 0, origin};
    }
    return {items, i: Math.max(0, activeIndex), origin};
  }
  function zoomUrlsFrom(el) {
    const articleBody = el.closest('#articleBody');
    if (articleBody && !el.closest('.art-orig, .orig, .quote')) {
      return articleZoomUrlsFrom(articleBody, el);
    }
    const mgrid = el.closest('[data-media-list]');
    if (mgrid) {
      let items = [];
      try { items = JSON.parse(mgrid.dataset.mediaList).map(m => ({type: m.t, src: m.u, poster: m.p || '', caption: m.a || m.alt || ''})).filter(m => m.src); } catch (e) { items = []; }
      if (items.length) {
        const i = Number(el.dataset.mediaI);
        return {items, i: Number.isInteger(i) && i >= 0 && i < items.length ? i : 0, origin: mgrid.dataset.origin || ''};
      }
    }
    const asImages = (urls, i) => ({items: urls.map(u => ({type: 'image', src: u})), i, origin: ''});
    const grid = el.closest('[data-zoom-list]');
    if (grid && grid.dataset.zoomList) {
      const urls = grid.dataset.zoomList.split('|').filter(Boolean);
      const i = Math.max(0, urls.indexOf(el.dataset.zoom || el.src));
      return asImages(urls, i < 0 ? 0 : i);
    }
    const scope = el.closest('.art-orig, .orig, .quote, .article-body, .tweet, .feed-row, .hero, .row-item, .more-body') || document;
    const urls = [];
    scope.querySelectorAll('img[data-zoom]').forEach(x => { const u = x.dataset.zoom || x.getAttribute('src') || x.currentSrc || x.src; if (u && !urls.includes(u)) urls.push(u); });
    const cur = el.dataset.zoom || el.getAttribute('src') || el.currentSrc || el.src;
    const i = Math.max(0, urls.indexOf(cur));
    return asImages(urls.length ? urls : [cur], i < 0 ? 0 : i);
  }
  function zoomCur() { return zoom.items[zoom.i] || {type: 'image'}; }
  function zoomPaint() {
    const stage = $('#zoomStage'), el = stage.firstElementChild;
    if (el) el.style.transform = `translate(${zoom.tx}px, ${zoom.ty}px) scale(${zoom.scale})`;
    stage.dataset.zoomScale = String(zoom.scale);
    const multi = zoom.items.length > 1;
    $('#zoomView').classList.toggle('is-single', !multi);
    $('#zoomView').classList.toggle('is-zoomed', zoom.scale > 1);
    $('#zoomCount').textContent = `${zoom.i + 1} / ${zoom.items.length}`;
    $('#zoomPrev').disabled = !multi;
    $('#zoomNext').disabled = !multi;
    $('#zoomPrev').hidden = !multi;
    $('#zoomNext').hidden = !multi;
  }
  /** 停掉舞台上的视频：移出 DOM 的 <video> 在部分浏览器里会继续出声，所以先暂停再卸地址 */
  function zoomStopMedia() {
    $$('#zoomStage video').forEach(v => { try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) { /* 已卸载 */ } });
    $$('#zoomStage iframe').forEach(f => { try { f.src = 'about:blank'; } catch (e) { /* 已卸载 */ } });
  }
  function zoomVideoFail(v) {
    const m = zoomCur();
    const box = v.closest('.zoom-media');
    if (!box || box.dataset.failed) return;
    box.dataset.failed = '1';
    zoomStopMedia();
    const link = zoom.origin || m.src;
    box.className = 'zoom-media zoom-fail';
    box.innerHTML = `${m.poster ? `<img src="${L.esc(m.poster)}" alt="">` : ''}<p>视频暂时播不了${link ? ` · <a href="${L.esc(link)}" target="_blank" rel="noopener">${zoom.origin ? '打开原帖' : '打开视频文件'}</a>` : ''}</p>`;
  }
  function zoomGo(i, dir = 0) {
    if (!zoom.items.length) return;
    if (stopZoomVideoTrack) {
      stopZoomVideoTrack({flush: true});
      stopZoomVideoTrack = null;
    }
    zoomVideoTrackSeq++;
    zoomStopMedia();
    zoom.i = (i + zoom.items.length) % zoom.items.length;
    zoom.scale = 1; zoom.tx = 0; zoom.ty = 0;
    const stage = $('#zoomStage'), m = zoomCur();
    const poster = m.poster ? ` poster="${L.esc(m.poster)}"` : '';
    if (m.type === 'video') {
      stage.innerHTML = `<div class="zoom-media is-video"><video src="${L.esc(m.src)}"${poster} controls playsinline preload="metadata"></video></div>`;
    } else if (m.type === 'youtube') {
      // YouTube 用 youtube-nocookie 嵌入播放器，点播放才出声；页面整体 referrer 是 same-origin，
      // 嵌入播放器没有来源会报「播放器配置错误」，所以这一个 iframe 单独带来源域名（不带路径）。
      const open = zoom.origin || m.src;
      stage.innerHTML = `<div class="zoom-media is-video is-yt"><div class="yt-frame"><iframe src="${L.esc(m.src)}?playsinline=1&rel=0" title="YouTube 视频" allow="encrypted-media; picture-in-picture; fullscreen" allowfullscreen referrerpolicy="strict-origin-when-cross-origin" loading="eager"></iframe></div>${open ? `<p class="yt-open"><a href="${L.esc(open)}" target="_blank" rel="noopener">播不了？在 YouTube 打开</a></p>` : ''}</div>`;
    } else if (m.type === 'gif') {
      stage.innerHTML = `<div class="zoom-media is-gif"><video src="${L.esc(m.src)}"${poster} autoplay muted loop playsinline preload="auto"></video></div>`;
    } else {
      stage.innerHTML = `<img src="${L.esc(m.src)}" alt="${L.esc(m.caption || '')}">`;
    }
    const capEl = $('#zoomCaption');
    if (capEl) {
      const cap = m.type === 'image' && m.caption ? String(m.caption).trim() : '';
      capEl.textContent = cap;
      capEl.hidden = !cap;
    }
    const v = stage.querySelector('video');
    if (v) {
      v.addEventListener('error', () => zoomVideoFail(v));
      if (m.type === 'gif') { v.muted = true; const p = v.play(); if (p && p.catch) p.catch(() => {}); }
      if (m.type === 'video' && zoom.itemId) {
        const trackId = zoom.itemId;
        const vidToken = ++zoomVideoTrackSeq;
        stopZoomVideoTrack = bindNativeVideoProgress(v, trackId, {
          isValid: () => vidToken === zoomVideoTrackSeq && zoom.open && zoom.itemId === trackId,
        });
      }
    } else if (m.type === 'youtube' && zoom.itemId) {
      markVideoOpened(zoom.itemId);
    }
    if (dir && !REDUCE.matches) pulseClass(stage, dir > 0 ? 'step-next' : 'step-prev', MOTION.fast);
    zoomPaint();
  }
  function openZoom(el) {
    closeToc({restoreFocus: false});
    if ($('#actSheet')?.classList.contains('on')) closeSheet({restoreFocus: false});
    if ($('#cardMenu')?.classList.contains('on')) closeMenu({restoreFocus: false});
    const got = zoomUrlsFrom(el);
    if (!got.items.length) return;
    const cardEl = el && el.closest ? el.closest('[data-id]') : null;
    zoom.itemId = (cardEl && cardEl.dataset.id) || (articleOpen ? articleId : '') || '';
    zoom.items = got.items; zoom.urls = got.items.map(m => m.src); zoom.i = got.i; zoom.origin = got.origin;
    zoom.opener = document.activeElement && document.activeElement !== document.body ? document.activeElement : el;
    zoom.open = true; zoom.scale = 1; zoom.tx = 0; zoom.ty = 0;
    const view = $('#zoomView'); view.hidden = false; view.classList.add('on');
    syncModalScrollLock();
    zoomGo(zoom.i, 0);
    try { $('#zoomClose')?.focus({preventScroll: true}); } catch (e) {}
  }
  function closeZoom(opts = {}) {
    if (!zoom.open) return;
    if (stopZoomVideoTrack) {
      stopZoomVideoTrack({flush: true});
      stopZoomVideoTrack = null;
    }
    zoomVideoTrackSeq++;
    zoom.open = false; zoom.start = null; zoom.itemId = '';
    zoomStopMedia();
    const view = $('#zoomView'); view.classList.remove('on'); view.hidden = true;
    $('#zoomStage').innerHTML = '';
    const capEl = $('#zoomCaption');
    if (capEl) { capEl.textContent = ''; capEl.hidden = true; }
    syncModalScrollLock();
    if (!REDUCE.matches && MOTION.fast > 0) {
      const veil = document.createElement('div');
      veil.className = 'zoom-exit-veil';
      veil.setAttribute('aria-hidden', 'true');
      document.body.appendChild(veil);
      setTimeout(() => veil.remove(), MOTION.fast + 30);
    }
    const back = zoom.opener;
    zoom.opener = null;
    if (opts.restoreFocus !== false) restoreFocus(back);
  }
  /** 触点落在原生播放控件（视频底部一条）或兜底链接上：交给浏览器，不当成滑动/关闭 */
  function zoomNativeTouch(ev) {
    const t = ev.target;
    if (t.closest && t.closest('.zoom-fail a, .yt-open a, .yt-frame')) return true;
    const v = t.closest && t.closest('.zoom-media.is-video video');
    if (!v || !ev.touches || !ev.touches.length) return false;
    const r = v.getBoundingClientRect();
    return ev.touches[0].clientY > r.bottom - 64;
  }
  function bindZoom() {
    const view = $('#zoomView'), stage = $('#zoomStage');
    $('#zoomPrev').onclick = ev => { ev.stopPropagation(); zoomGo(zoom.i - 1, -1); };
    $('#zoomNext').onclick = ev => { ev.stopPropagation(); zoomGo(zoom.i + 1, 1); };
    view.addEventListener('click', ev => { if (ev.target === view || ev.target === stage) closeZoom(); });
    $('#zoomClose').onclick = ev => { ev.stopPropagation(); closeZoom(); };
    stage.addEventListener('dblclick', ev => {
      if (!zoom.open || zoomCur().type !== 'image' || !ev.target.closest('img')) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (zoom.scale > 1) { zoom.scale = 1; zoom.tx = 0; zoom.ty = 0; }
      else { zoom.scale = 2; zoom.tx = 0; zoom.ty = 0; }
      zoomPaint();
    });
    view.addEventListener('wheel', ev => {
      if (!zoom.open || zoomCur().type !== 'image') return;
      ev.preventDefault();
      ev.stopPropagation();
      const factor = ev.deltaY < 0 ? 1.25 : 0.8;
      zoom.scale = Math.max(1, Math.min(5, Number((zoom.scale * factor).toFixed(3))));
      if (zoom.scale <= 1.01) { zoom.scale = 1; zoom.tx = 0; zoom.ty = 0; }
      zoomPaint();
    }, {passive: false});
    view.addEventListener('touchstart', ev => {
      ev.stopPropagation();
      if (ev.target.closest && ev.target.closest('#zoomClose, .zoom-bar button')) { zoom.start = null; return; }
      if (zoomNativeTouch(ev)) { zoom.start = {mode: 'native'}; return; }
      const pts = ev.touches;
      if (pts.length === 2 && zoomCur().type === 'image') {
        const dx = pts[1].clientX - pts[0].clientX, dy = pts[1].clientY - pts[0].clientY;
        zoom.start = {mode: 'pinch', dist: Math.hypot(dx, dy), scale: zoom.scale, x: (pts[0].clientX + pts[1].clientX) / 2, y: (pts[0].clientY + pts[1].clientY) / 2, tx: zoom.tx, ty: zoom.ty};
      } else if (pts.length === 1) {
        zoom.start = {mode: 'drag', x: pts[0].clientX, y: pts[0].clientY, tx: zoom.tx, ty: zoom.ty, t0: performance.now(), moved: false,
          onMedia: !!(ev.target.closest && ev.target.closest('.zoom-media'))};
      }
    }, {passive: false});
    view.addEventListener('touchmove', ev => {
      ev.stopPropagation();
      if (zoom.start && zoom.start.mode === 'native') return;   // 拖进度条等原生操作
      ev.preventDefault();
      if (!zoom.start) return;
      const pts = ev.touches;
      if (zoom.start.mode === 'pinch' && pts.length === 2) {
        const dist = Math.hypot(pts[1].clientX - pts[0].clientX, pts[1].clientY - pts[0].clientY);
        zoom.scale = Math.max(1, Math.min(5, zoom.start.scale * (dist / (zoom.start.dist || 1))));
        if (zoom.scale === 1) { zoom.tx = 0; zoom.ty = 0; }
        zoomPaint();
      } else if (zoom.start.mode === 'drag' && pts.length === 1) {
        const dx = pts[0].clientX - zoom.start.x, dy = pts[0].clientY - zoom.start.y;
        if (Math.abs(dx) > 6 || Math.abs(dy) > 6) zoom.start.moved = true;
        if (zoom.scale > 1) { zoom.tx = zoom.start.tx + dx; zoom.ty = zoom.start.ty + dy; }
        else { zoom.tx = dx * 0.9; zoom.ty = dy * 0.9; }
        zoomPaint();
      }
    }, {passive: false});
    view.addEventListener('touchend', ev => {
      ev.stopPropagation();
      const s = zoom.start; zoom.start = null;
      if (!s) return;
      if (s.mode === 'drag' && zoom.scale <= 1) {
        const dx = zoom.tx, dy = zoom.ty, dt = performance.now() - s.t0;
        zoom.tx = 0; zoom.ty = 0; zoomPaint();
        const tap = !s.moved || (Math.abs(dx) < 10 && Math.abs(dy) < 10 && dt < 350);
        if (tap && s.onMedia) return;   // 点在视频上：交给原生控件播放/暂停，不关闭
        if (tap) { closeZoom(); return; }
        if (dy > 80 && Math.abs(dy) > Math.abs(dx)) { closeZoom(); return; }
        if (Math.abs(dx) > 60 && zoom.items.length > 1) zoomGo(zoom.i + (dx < 0 ? 1 : -1), dx < 0 ? 1 : -1);
        else zoomPaint();
      }
    });
    view.addEventListener('touchcancel', () => { zoom.start = null; if (zoom.scale <= 1) { zoom.tx = 0; zoom.ty = 0; zoomPaint(); } });
  }

  function toggleInlinePostExpand(card, it, force) {
    if (!card) return;
    const expanded = card.classList.contains('is-inline-expanded');
    const next = typeof force === 'boolean' ? force : !expanded;
    if (!next) {
      card.classList.remove('is-inline-expanded');
      card.setAttribute('aria-expanded', 'false');
      card.querySelector('[data-inline-content]')?.remove();
      card.querySelector('[data-inline-detail]')?.remove();
      if (card.dataset.id) blExpandedInline.delete(card.dataset.id);
      return;
    }
    if (!it) return;
    const main = card.querySelector('.b-main') || card;
    if (!card.querySelector('[data-inline-content]')) {
      const bodyHtml = L.postInlineBodyHTML(it);
      if (bodyHtml) {
        const blContent = main.querySelector('.bl-content');
        if (blContent) blContent.insertAdjacentHTML('afterend', bodyHtml);
        else main.insertAdjacentHTML('afterbegin', bodyHtml);
      }
    }
    if (!card.querySelector('[data-inline-detail]')) {
      const actBar = main.querySelector('.act-bar');
      const html = L.postInlineDetailHTML(it, {comments: commentsHTML(it), includeBody: false});
      if (actBar) actBar.insertAdjacentHTML('beforebegin', html);
      else main.insertAdjacentHTML('beforeend', html);
    }
    card.classList.add('is-inline-expanded');
    card.setAttribute('aria-expanded', 'true');
    blExpandedInline.add(it.id);
    setRead(it.id);
    saveRecentItem(it);
  }
  /* ---------- 事件 ---------- */
  function onClick(e) {
    const t = e.target;
    if (performance.now() < suppressClickUntil) { e.preventDefault(); e.stopPropagation(); return; }
    const mediaRetry = t.closest('[data-media-retry]');
    if (mediaRetry) {
      e.preventDefault();
      e.stopPropagation();
      retryMediaCell(mediaRetry.closest('.cell'));
      return;
    }
    const inlineCollapse = t.closest('[data-inline-collapse]');
    if (inlineCollapse) {
      e.preventDefault();
      e.stopPropagation();
      toggleInlinePostExpand(inlineCollapse.closest('.tweet.brow'), null, false);
      return;
    }
    const inlineReader = t.closest('[data-inline-reader]');
    if (inlineReader) {
      e.preventDefault();
      e.stopPropagation();
      const card = inlineReader.closest('.tweet.brow[data-id]');
      if (card) openItem(card.dataset.id, {list: listContext(card)});
      return;
    }
    const inlineExpand = t.closest('#blRows [data-inline-expand]');
    if (inlineExpand) {
      e.preventDefault();
      e.stopPropagation();
      const card = inlineExpand.closest('.tweet.brow[data-id]');
      const it = card ? cardItem(card) : null;
      if (card && it) toggleInlinePostExpand(card, it, true);
      return;
    }
    const digestToggle = t.closest('[data-digest-toggle]');
    if (digestToggle) {
      e.preventDefault();
      e.stopPropagation();
      const card = digestToggle.closest('[data-digest-id]');
      const extra = card?.querySelector('[data-digest-extra]');
      if (card && extra) {
        const expanded = digestToggle.getAttribute('aria-expanded') !== 'true';
        extra.hidden = !expanded;
        digestToggle.setAttribute('aria-expanded', String(expanded));
        const cnt = digestToggle.dataset.count || '';
        digestToggle.textContent = expanded ? '收起快讯' : `展开全部 ${cnt} 条 ›`;
        if (expanded) blExpandedDigests.add(card.dataset.digestId);
        else blExpandedDigests.delete(card.dataset.digestId);
      }
      return;
    }
    const digestItem = t.closest('[data-digest-item]');
    if (digestItem) {
      e.preventDefault();
      e.stopPropagation();
      openItem(digestItem.dataset.digestItem);
      return;
    }
    const streakToggle = t.closest('[data-streak-toggle]');
    if (streakToggle) {
      e.preventDefault();
      e.stopPropagation();
      const grp = streakToggle.closest('[data-streak-id]');
      const listEl = grp?.querySelector('[data-streak-items]');
      if (grp && listEl) {
        const expanded = streakToggle.getAttribute('aria-expanded') !== 'true';
        listEl.hidden = !expanded;
        grp.classList.toggle('is-open', expanded);
        streakToggle.setAttribute('aria-expanded', String(expanded));
        const txt = streakToggle.querySelector('.bl-streak-txt');
        if (txt && streakToggle.dataset.streakAuthor && streakToggle.dataset.streakRest) {
          txt.textContent = `${expanded ? '收起' : '展开'} ${streakToggle.dataset.streakAuthor} 其余 ${streakToggle.dataset.streakRest} 条动态`;
        }
        if (expanded) blExpandedStreaks.add(grp.dataset.streakId);
        else blExpandedStreaks.delete(grp.dataset.streakId);
      }
      return;
    }
    // A2：列表大图点了进详情（详情里的图再点放大），只有右侧小图和阅读器内容图点了直接放大；看片网格格点了进内嵌播放面板；链接/按钮/头像/破图占位不触发灯箱
    const zhit = (t.closest('.feed-row.cover') || t.closest('.feed-row.is-lead') || t.closest('.bl-vid-tile') || t.closest('.img-fallback, [data-img-retry], .media-fallback, [data-media-retry]') || t.closest('.b-img.is-broken, .cell.is-broken:not(.is-vid)') || t.closest('a, button') || t.closest('.hd, .d-meta, .q-hd, .comment')) ? null : t.closest('img[data-zoom], .art-cover, .b-media img, .ref-media img, .media-grid .cell, .thumb .cell, .post-cover, .feed-row .thumb, .brow .thumb, .b-img');
    if (zhit && !zoom.open) {
      const cell = zhit.closest('[data-media-list] .cell') || (zhit.matches('[data-media-list]') ? zhit.querySelector('.cell') : null);
      const mel = cell && cell.querySelector('[data-media-i]');
      if (mel) { e.preventDefault(); e.stopPropagation(); openZoom(mel); return; }
      const img = zhit.matches && zhit.matches('img') ? zhit : zhit.querySelector('img[data-zoom], img');
      if (img && !img.hidden && (img.dataset.zoom || img.getAttribute('src'))) { e.preventDefault(); e.stopPropagation(); openZoom(img); return; }
    }
    const quoteLink = t.closest('[data-quote-link]');
    if (quoteLink) {
      e.stopPropagation();
      return;
    }
    const quoteBox = t.closest('.quote');
    if (quoteBox && !quoteBox.closest('#articleBody')) {
      const refToggle = t.closest('[data-ref-toggle]');
      if (t.closest('a.t-link')) {
        e.stopPropagation();
        return;
      }
      if (!t.closest('button') || refToggle) {
        e.stopPropagation();
        const parentCard = quoteBox.closest('.tweet.brow');
        const parentExpanded = Boolean(parentCard && parentCard.classList.contains('is-inline-expanded'));
        if (!parentExpanded) {
          const bodyEl = quoteBox.querySelector('.t-body');
          const expandable = quoteBox.matches('[data-ref-expandable="1"]') ||
            (bodyEl && bodyEl.scrollHeight > bodyEl.clientHeight + 2);
          if (expandable) {
            const sel = window.getSelection && window.getSelection();
            if (!refToggle && sel && !sel.isCollapsed && quoteBox.contains(sel.anchorNode)) return;
            const next = !quoteBox.classList.contains('is-ref-expanded');
            quoteBox.classList.toggle('is-ref-expanded', next);
            quoteBox.setAttribute('aria-expanded', String(next));
            const btn = quoteBox.querySelector('[data-ref-toggle]');
            if (btn) {
              btn.setAttribute('aria-expanded', String(next));
              btn.textContent = next ? '收起' : '展开';
            }
          }
        }
        return;
      }
    }
    const showAllRead = t.closest('[data-show-all-read]');
    if (showAllRead) { e.stopPropagation(); setReadFilter('all'); return; }
    const nav = t.closest('[data-nav]'); if (nav) { step(Number(nav.dataset.nav)); return; }
    const hotA = t.closest('.hot-list a'); if (hotA) { const li = hotA.closest('li'); if (li && li.dataset.hid) setRead(li.dataset.hid); return; }
    const orig = t.closest('[data-orig]');
    if (orig) {
      e.stopPropagation();
      if (orig.closest('#articleBody')) {
        const box = $(`#articleBody [data-orig-box="${CSS.escape(orig.dataset.orig)}"]`);
        setArticleLangMode(box && box.classList.contains('on') ? 'zh' : 'orig');
        return;
      }
      const box = $(`[data-orig-box="${CSS.escape(orig.dataset.orig)}"]`);
      if (box) { const on = box.classList.toggle('on'); orig.textContent = on ? '收起原文' : '看原文'; orig.setAttribute('aria-expanded', String(on)); }
      return;
    }
    const bodyExpand = t.closest('#blRows [data-body-expand]');
    if (bodyExpand) {
      e.stopPropagation();
      const expanded = bodyExpand.getAttribute('aria-expanded') !== 'true';
      animateExpand(bodyExpand.previousElementSibling, bodyExpand, expanded, '展开全文', '收起');
      return;
    }
    const openCmt = t.closest('[data-open-comments]');
    if (openCmt) {
      e.stopPropagation();
      const it = cardItem(openCmt.closest('[data-id]'));
      if (it) openComments(it, openCmt);
      return;
    }
    const cardFav = t.closest('[data-card-fav]');
    if (cardFav) {
      e.stopPropagation();
      const it = cardItem(cardFav.closest('[data-id]'));
      if (it) toggleFav(it);
      return;
    }
    const cardShare = t.closest('[data-card-share]');
    if (cardShare) {
      e.stopPropagation();
      const it = cardItem(cardShare.closest('[data-id]'));
      if (it) shareItem(it);
      return;
    }
    const staticMetric = t.closest('[data-metric="repost"], [data-metric="like"], [data-metric-readonly="1"]');
    if (staticMetric) {
      e.stopPropagation();
      return;
    }
    const dupT = t.closest('[data-dup-toggle]');
    if (dupT) { e.stopPropagation(); const box = dupT.closest('[data-dup]'); const listEl = box && box.querySelector('.dup-list'); if (listEl) { listEl.hidden = !listEl.hidden; dupT.setAttribute('aria-expanded', String(!listEl.hidden)); box.classList.toggle('on', !listEl.hidden); } return; }
    const dupR = t.closest('[data-dup-id]');
    if (dupR) { e.stopPropagation(); openItem(dupR.dataset.dupId); return; }
    const cmore = t.closest('[data-cmt-more]');
    if (cmore) { const sec = cmore.closest('[data-tg-comments]'); if (sec) sec.classList.remove('folded'); cmore.remove(); return; }
    const copyCodeBtn = t.closest('[data-copy-code]');
    if (copyCodeBtn) {
      e.stopPropagation();
      const box = copyCodeBtn.closest('[data-code-block]');
      const codeEl = box && (box.querySelector('pre.b-pre code') || box.querySelector('pre.b-pre'));
      const text = codeEl ? codeEl.textContent : '';
      copyText(text).then(ok => {
        if (ok) {
          clearTimeout(copyCodeBtn._copiedT);
          copyCodeBtn.classList.add('is-copied');
          const origAria = copyCodeBtn.dataset.origAria || copyCodeBtn.getAttribute('aria-label') || '复制代码';
          copyCodeBtn.dataset.origAria = origAria;
          copyCodeBtn.setAttribute('aria-label', '已复制代码');
          copyCodeBtn.innerHTML = `${L.icon('check')}<span>已复制</span>`;
          copyCodeBtn._copiedT = setTimeout(() => {
            copyCodeBtn.classList.remove('is-copied');
            copyCodeBtn.setAttribute('aria-label', origAria);
            copyCodeBtn.innerHTML = `${L.icon('copy')}<span>复制</span>`;
          }, 1800);
        } else {
          toast('当前浏览器限制自动复制，请长按代码手动复制。');
        }
      });
      return;
    }
    const artOrig = t.closest('[data-art-orig]');
    if (artOrig) {
      e.stopPropagation();
      const box = $('#articleBody')?.querySelector('[data-art-orig-box]');
      setArticleLangMode(box && box.classList.contains('on') ? 'zh' : 'orig');
      return;
    }
    const ytChapToggle = t.closest('[data-yt-chapters-toggle]');
    if (ytChapToggle) {
      e.stopPropagation();
      const sec = ytChapToggle.closest('[data-yt-chapters]');
      if (sec) {
        const expanded = ytChapToggle.getAttribute('aria-expanded') !== 'true';
        ytChapToggle.setAttribute('aria-expanded', String(expanded));
        sec.classList.toggle('is-expanded', expanded);
        sec.classList.toggle('is-collapsed', !expanded);
        sec.querySelectorAll('[data-yt-chapter-extra]').forEach(li => { li.hidden = !expanded; });
        const total = Number(ytChapToggle.dataset.total) || sec.querySelectorAll('[data-yt-chapter-idx]').length;
        ytChapToggle.textContent = expanded ? '收起' : `展开全部 ${total} 章`;
      }
      return;
    }
    const ytChap = t.closest('[data-yt-chapter]');
    if (ytChap) {
      e.stopPropagation();
      const sec = ytChap.closest('[data-yt-chapters]');
      if (sec) {
        sec.querySelectorAll('[data-yt-chapter].is-active').forEach(el => {
          el.classList.remove('is-active');
          el.removeAttribute('aria-current');
        });
        ytChap.classList.add('is-active');
        ytChap.setAttribute('aria-current', 'true');
        const activeEl = sec.querySelector('[data-yt-chapters-active]');
        const tsText = ytChap.querySelector('.yt-chapter-time')?.textContent || '';
        if (activeEl) activeEl.textContent = tsText ? `已选 ${tsText}` : '';
      }
      const startS = Number(ytChap.dataset.ytStartS);
      const vid = ytChap.dataset.ytVideoId || '';
      const embedFrame = $('#articleBody [data-vid-embed="youtube"] iframe');
      const embedAt = L.youtubeEmbedAtUrl ? L.youtubeEmbedAtUrl(vid, startS) : '';
      if (embedFrame && embedAt && embedFrame.getAttribute('src') !== embedAt) {
        embedFrame.setAttribute('src', embedAt);
      }
      if (articleId) markVideoOpened(articleId);
      return;
    }
    const vaultRefillBtn = t.closest('[data-vault-refill]');
    if (vaultRefillBtn) {
      e.stopPropagation();
      const vc = vaultClient();
      const V = window.RebangFavVault;
      if (!vc || !V) return;
      const favId = vaultRefillBtn.dataset.vaultRefill;
      const rev = Number(vaultRefillBtn.dataset.vaultRev) || 1;
      vaultRefillBtn.disabled = true;
      vc.refillFavorite(favId, rev).then((res) => {
        vaultRefillBtn.disabled = false;
        if (res.ok && res.data) {
          toast(`已补存：${V.completenessLabel(res.data)}`);
          openVaultItem(favId);
          mounted.favorites?.reloadVaultList?.();
          syncWorkbenchUnread();
        } else if (res.status === 409 && res.data?.error === 'STILL_BODY_PENDING') {
          toast('站内全文译文尚未就绪，稍后再试');
        } else if (res.status === 409 && res.data?.error === 'NOT_BODY_PENDING') {
          toast('该条已不是待译状态');
          openVaultItem(favId);
        } else if (res.status === 409 && res.data?.error === 'REV_CONFLICT') {
          toast('状态已更新，请重试');
          openVaultItem(favId);
        } else if (res.status === 410) {
          toast('该条已从本期下架，暂无法补存全文');
        } else if (res.status === 507) {
          toast('私库容量/磁盘预留已达上限，暂不可补存（现有收藏可读可导出）');
        } else if (!res.unauthorized) {
          toast('没连上，联网后再点');
        }
      });
      return;
    }
    const vaultRestoreBtn = t.closest('[data-vault-restore]');
    if (vaultRestoreBtn) {
      e.stopPropagation();
      const vc = vaultClient();
      if (!vc) return;
      const favId = vaultRestoreBtn.dataset.vaultRestore;
      const rev = Number(vaultRestoreBtn.dataset.vaultRev) || 1;
      vaultRestoreBtn.disabled = true;
      vc.restoreFavorite(favId, rev).then((res) => {
        vaultRestoreBtn.disabled = false;
        if (res.ok) {
          toast('已从回收站恢复');
          openVaultItem(favId);
          mounted.favorites?.reloadVaultList?.();
          syncCardFavs();
          syncWorkbenchUnread();
        } else if (res.status === 409) {
          toast('状态已更新，请确认');
          openVaultItem(favId);
        } else if (!res.unauthorized) {
          toast('没连上，联网后再点');
        }
      });
      return;
    }
    const vaultOpenLiveBtn = t.closest('[data-vault-open-live]');
    if (vaultOpenLiveBtn) {
      e.stopPropagation();
      const liveId = vaultOpenLiveBtn.dataset.vaultOpenLive;
      if (liveId) openItem(liveId);
      return;
    }
    const tab = t.closest('[data-hot]');
    if (tab) { hotActive = tab.dataset.hot; renderHotBody(); return; }
    const day = t.closest('#hotDates [data-hot-day]');
    if (day) { pickHotDay(day.dataset.hotDay); return; }
    if (t.closest('[data-hot-retry]')) { retryCurrentHot(); return; }
    const r = t.closest('[data-retry]');
    if (r) {
      const slug = r.dataset.retry;
      const group = r.dataset.retryGroup || '';
      const st = activeStreamOf(slug, group);
      if (st) st.error = null;
      loadMore(slug, group, {manual: true});
      return;
    }
    if (t.closest('[data-bl-refresh]')) { loadBloggerIndex(true, true); return; }
    if (t.closest('[data-bl-retry]')) { if (blFailure) loadBloggerIndex(false, true); else loadSeg(blFeed); return; }
    if (t.closest('[data-bl-back]')) { leaveBlProfile(); return; }
    const rtab = t.closest('#blRhythmTabs [data-rhythm]'); if (rtab) { pickRhythm(rtab.dataset.rhythm); return; }
    if (t.closest('[data-bl-toggle-at-replies]')) {
      if (person || (blRhythm !== 'quick' && plat !== 'x')) return;
      blShowAtReplies = !blShowAtReplies;
      renderBloggers($('#view-blogger .sub')?.scrollTop || 0);
      return;
    }
    if (t.closest('[data-bl-clear-plat]')) { pickPlat('all'); return; }
    if (t.closest('#btnBlFilter, [data-bl-open-filter]')) { openBloggerFilterDrawer(); return; }
    if (t.closest('#btnBlSearch')) { $('#btnSearch')?.click(); return; }
    if (t.closest('#btnBlExpandNav')) {
      if (isDesktopWorkbench()) setNavCollapsed(false);
      else setNavDrawer(!$('#app').classList.contains('is-nav-drawer-open'));
      return;
    }
    const bm = t.closest('[data-bl-menu]'); if (bm) { openMenu(bm.closest('.tweet'), bm); return; }
    const pe = t.closest('#bloggerList [data-person]'); if (pe) { pickPerson(pe.dataset.platOf, pe.dataset.person); return; }
    const previewLink = t.closest('.brow .bl-platform a.q-open');
    if (previewLink) {
      if (!e.button) {
        const previewCard = previewLink.closest('.brow[data-id]');
        const previewIt = previewCard ? cardItem(previewCard) : null;
        if (previewIt && L.isPreviewBlog(previewIt)) {
          setRead(previewIt.id);
          saveRecentItem(previewIt, {previewOnly: true});
        }
      }
      return;
    }
    const blLink = t.closest('[data-bl-item]');
    if (blLink && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)) e.preventDefault();
    else if (t.closest('a,button')) return;
    const card = t.closest('[data-id]');
    if (card && !card.closest('#articleBody')) {
      if (card.matches('[data-card-kind="digest"]')) return;
      if (card.closest('#blRows')) {
        const it = cardItem(card);
        if (it && L.isShortBloggerPost(it)) {
          if (card.classList.contains('is-inline-expanded')) return;
          toggleInlinePostExpand(card, it, true);
          return;
        }
      }
      openItem(card.dataset.id, {list: listContext(card)});
    }
  }

  function bindBloggerScroll() {
    const sub = $('#blSub') || $('#view-blogger .sub');
    const bar = $('#blTopBar');
    if (!sub || !bar || sub._blScrollBound) return;
    sub._blScrollBound = true;
    blScrollCtl.lastTop = sub.scrollTop;
    const captureQuickAnchor = () => {
      if (currentView() !== 'blogger' || blRhythm !== 'quick' || plat !== 'all' || person || sub.scrollTop <= 30) return;
      const topEdge = sub.getBoundingClientRect().top + (bar.offsetHeight || 44);
      const cards = $$('#blRows .tweet.brow[data-id]:not([data-card-kind="digest"]):not([hidden])');
      for (const el of cards) {
        const rect = el.getBoundingClientRect();
        if (rect.bottom > topEdge + 12) {
          if (el.dataset.id) L.saveQuickAnchor({id: el.dataset.id, ts: Date.now()});
          break;
        }
      }
    };
    const isDesktopMouse = () => Boolean(window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches);
    sub.addEventListener('scroll', () => {
      const st = sub.scrollTop;
      const maxSt = Math.max(0, sub.scrollHeight - sub.clientHeight);
      if (st <= 0) {
        bar.classList.remove('is-bar-hidden');
        blScrollCtl.accumDown = 0;
        blScrollCtl.accumUp = 0;
        blScrollCtl.lastTop = 0;
        return;
      }
      // 忽略 iOS 底部橡皮筋回弹抖动
      if (maxSt > 0 && st >= maxSt - 8) {
        blScrollCtl.lastTop = st;
        return;
      }
      const dy = st - blScrollCtl.lastTop;
      blScrollCtl.lastTop = st;
      if (isDesktopMouse()) {
        bar.classList.remove('is-bar-hidden');
        blScrollCtl.accumDown = 0;
        blScrollCtl.accumUp = 0;
      } else if (dy > 0) {
        blScrollCtl.accumDown += dy;
        blScrollCtl.accumUp = 0;
        if (st > 48 && blScrollCtl.accumDown >= 48 && !articleOpen && !person) bar.classList.add('is-bar-hidden');
      } else if (dy < 0) {
        blScrollCtl.accumUp += -dy;
        blScrollCtl.accumDown = 0;
        if (st <= 12 || blScrollCtl.accumUp >= 32) bar.classList.remove('is-bar-hidden');
      }
      if (blRhythm === 'quick' && plat === 'all' && !person && st > 30) {
        clearTimeout(blScrollCtl.anchorTimer);
        blScrollCtl.anchorTimer = setTimeout(captureQuickAnchor, 280);
      }
    }, {passive: true});
  }

  let bootLoadingEl = $('#bootLoading');
  let bootInFlight = false;
  let bootRunSeq = 0;
  let bootDeep = null;
  let vaultSubscribed = false;
  function ensureVaultSubscribed() {
    if (vaultSubscribed) return;
    const vc = vaultClient();
    if (!vc || typeof vc.subscribe !== 'function') return;
    vaultSubscribed = true;
    vc.subscribe((evType, detail) => {
      if (evType === 'session_expired') {
        clearVaultPrivateUI();
        syncCardFavs();
        if (articleOpen) syncArtFav();
        syncWorkbenchUnread();
        if (window.RebangFavorites && typeof window.RebangFavorites.openLoginModal === 'function') {
          window.RebangFavorites.openLoginModal({
            vault: vc,
            toast,
            notice: '登录已过期，请重新登录私人收藏',
            onSuccess: () => {
              syncCardFavs();
              if (articleOpen) syncArtFav();
              syncWorkbenchUnread();
              mounted.favorites?.refresh?.();
            },
          });
        }
        return;
      }
      if (evType === 'auth_changed' && !vc.authenticated) {
        clearVaultPrivateUI();
        syncCardFavs();
        if (articleOpen) syncArtFav();
        syncWorkbenchUnread();
        return;
      }
      if (evType === 'service_error' && detail && detail.rateLimited) {
        toast('请求过于频繁，请稍后重试');
      }
      if (evType === 'state_changed' || evType === 'auth_changed') {
        syncCardFavs();
        if (articleOpen) syncArtFav();
        syncWorkbenchUnread();
      }
    });
    // M11：仅当本机曾主动标记登录态时才在启动后探测 /auth/status；匿名访客发起 0 次 /api/fav/* 请求
    vc.initIfHinted();
  }
  function showBootLoading() {
    const root = $('#channelRoot');
    $$('#channelRoot > :not(#chBar):not(#chGroupBar)').forEach(el => el.remove());
    if (root) {
      if (bootLoadingEl) root.appendChild(bootLoadingEl);
      else root.insertAdjacentHTML('beforeend', '<div class="boot-loading" id="bootLoading" data-boot-loading role="status" aria-live="polite"><div class="boot-loading-head"><span class="boot-loading-lead"><span class="boot-spinner" aria-hidden="true"></span><span class="boot-loading-txt">正在加载今日资讯…</span></span></div></div>');
    }
    $('#app')?.setAttribute('aria-busy', 'true');
  }
  function showBootError(err) {
    // 只替换段落区，保留吸顶频道条与分组条节点（之后刷新成功还要用它们）
    $$('#channelRoot > :not(#chBar):not(#chGroupBar)').forEach(el => el.remove());
    // 首次加载失败（DESIGN 第 6 节）：浏览器离线显示「网络断开了」，否则「没加载出来」；两个按钮都只是重新拉一遍数据，和右上角刷新一样
    const offline = navigator.onLine === false;
    const msg = String(err?.message || err || '');
    $('#channelRoot').insertAdjacentHTML('beforeend', offline
      ? L.emptyStateHTML('offline', '网络断开了', '连上网后点下面的按钮重新加载。', '<button type="button" class="btn-pri" data-boot-retry>重新连接</button>', `title="${L.esc(msg)}"`)
      : L.emptyStateHTML('error', '没加载出来', '稍后再试；一直不行就去「设置 → 订阅管理」看看。', '<button type="button" class="btn-pri" data-boot-retry>重试</button>', `title="${L.esc(msg)}"`));
    $('#channelRoot [data-boot-retry]').onclick = () => runBootLoad({retry: true});
    $('#app').removeAttribute('aria-busy');
  }
  function finalizeBoot({skipGuideBrief = false} = {}) {
    bootInFlight = false;
    bootLoadingEl = null;
    const note = meta?.note || (meta?.fixture ? '这是用测试样例数据构建的页面，不是真实内容。' : '');
    let closedNote = null;
    try { closedNote = sessionStorage.getItem(NOTE_KEY); } catch (e) { /* 隐私模式 */ }
    if (note && closedNote !== note) {
      const box = $('#previewNote');
      if (box) {
        box.querySelector('span').textContent = note;
        box.hidden = false;
        box.querySelector('button').onclick = () => { box.hidden = true; try { sessionStorage.setItem(NOTE_KEY, note); } catch (e) {} };
      }
    }
    if (!booted) {
      booted = true;
      ctx.searchButton = $('#btnSearch');
      if (registry.search) mountFeature('search');
      else $('#btnSearch').onclick = () => toast('搜索功能还没接入。');
      if (registry.brief) mountFeature('brief');
      if (registry.learn) mountFeature('learn');
      if (currentView() === 'favorites' && registry.favorites) {
        const fh = mountFeature('favorites');
        if (fh && typeof fh.onViewShown === 'function') fh.onViewShown();
      }
      syncLearnEntries();
      ensureVaultSubscribed();
      if (!skipGuideBrief) loadGuideBrief(false);
    }
    $('#app').dataset.tab = currentView();
    updateTopName();
    $('#app').removeAttribute('aria-busy');
    const d = bootDeep;
    bootDeep = null;
    if (d && openSeq === d.bootSeq) {
      if (d.deepBrief) openBrief(d.deepBrief.date, {fromPop: true});
      else if (d.deepLearn) openLearn({fromPop: true});
      else if (d.deep) openItem(d.deep, {deepLink: true});
      else if (d.deepMore) { try { openMoreLink(decodeURIComponent(d.deepMore)); } catch (e) { /* 坏链接就留在首页 */ } }
    }
  }
  async function runBootLoad({retry = false} = {}) {
    if (booted || bootInFlight) return false;
    const myBootSeq = ++bootRunSeq;
    bootInFlight = true;
    if (retry) {
      resetHotIndex();
      showBootLoading();
    }
    const epoch = dataEpoch;
    const deepMoreCh = bootDeep?.deepMore && String(bootDeep.deepMore).startsWith('ch:')
      ? String(bootDeep.deepMore).split(':')[1] || ''
      : '';
    let primarySlug = '';
    try {
      // 冷启动不用浏览器缓存的旧 meta（合并前的旧版还有「环球」）
      const snapshot = await getJSON('meta.json', true, BOOT_TIMEOUT, false);
      if (epoch !== dataEpoch) return false;
      primarySlug = await loadAll(snapshot, false, {primarySlug: deepMoreCh});
      if (epoch !== dataEpoch) return false;
    } catch (e) {
      if (bootRunSeq === myBootSeq) bootInFlight = false;
      if (epoch === dataEpoch) {
        showBootError(e);
        if (currentView() === 'hot' && !hotDay) renderHotBody();
      }
      return false;
    } finally {
      if (bootRunSeq === myBootSeq) bootInFlight = false;
    }
    startBackgroundLoads(epoch, false, primarySlug);
    renderChannels();
    if (currentView() === 'blogger') ensureBloggers();
    if (currentView() === 'hot') renderHot();
    finalizeBoot();
    return true;
  }
  function onDocumentReady() {
    if (!booted) return;
    ensureVaultSubscribed();
    syncLearnEntries();
    syncCardFavs();
    if (articleOpen) {
      syncArtFav();
      const ctxBtn = $('#btnArtContext');
      if (ctxBtn) ctxBtn.hidden = !window.RebangContextCompare || Boolean(vaultArticleDetail);
    }
    syncWorkbenchUnread();
    renderReaderGuide();
  }

  async function boot() {
    bindBloggerScroll();
    // 手机底栏 5 项（频道 / 博主 / 简报 / 热搜 / 收藏），与桌面左轨同一组入口
    $$('.tabbar button').forEach(b => b.addEventListener('click', () => {
      if (b.dataset.view === 'brief' && currentView() !== 'brief') { openBrief(); return; }
      onTab(b.dataset.view);
    }));
    const deskNav = $('.desk-nav');
    if (deskNav) deskNav.addEventListener('click', e => {
      const b = e.target.closest('button[data-desk-view]');
      if (!b) return;
      if (b.dataset.deskView === 'brief') { openBrief(); return; }
      if (b.dataset.deskView === 'learn') { openLearn(); return; }
      onTab(b.dataset.deskView);
    });
    // 中宽屏 56px 图标导轨 5 入口（简报 / 资讯 / 博主 / 收藏 / 订阅）
    $$('#miniRail [data-rail-view]').forEach(b => b.addEventListener('click', () => {
      if (b.dataset.railView === 'brief') { openBrief(); return; }
      onTab(b.dataset.railView);
    }));
    const railSubsBtn = $('#railSubsBtn');
    if (railSubsBtn) railSubsBtn.addEventListener('click', e => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      setNavDrawer(false);
      openPanel('subs');
    });
    // v2 主题快捷切（浅色 / 护眼 / 深色）、左栏折叠/展开与平板抽屉、中栏 300–420px 拖拽调宽、最新/未读切换与全标已读
    ['#btnTheme', '#btnThemeMob'].forEach(sel => { const b = $(sel); if (b) b.addEventListener('click', cycleTheme); });
    const btnCollapseNav = $('#btnCollapseNav');
    if (btnCollapseNav) btnCollapseNav.addEventListener('click', () => {
      if (isDesktopWorkbench()) setNavCollapsed(true);
      else setNavDrawer(false);
    });
    const btnExpandNav = $('#btnExpandNav');
    if (btnExpandNav) btnExpandNav.addEventListener('click', () => {
      if (isDesktopWorkbench()) setNavCollapsed(false);
      else setNavDrawer(!$('#app').classList.contains('is-nav-drawer-open'));
    });
    const navBackdrop = $('#navBackdrop');
    if (navBackdrop) navBackdrop.addEventListener('click', () => setNavDrawer(false));
    const paneResizer = $('#paneResizer');
    if (paneResizer) {
      let dragActive = false;
      paneResizer.addEventListener('pointerdown', e => {
        if (!isDesktopWorkbench() || e.button !== 0) return;
        dragActive = true;
        paneResizer.classList.add('is-dragging');
        try { paneResizer.setPointerCapture(e.pointerId); } catch (err) {}
        e.preventDefault();
      });
      paneResizer.addEventListener('pointermove', e => {
        if (!dragActive) return;
        const paneList = $('#paneList');
        if (!paneList) return;
        const w = L.clampListWidth(e.clientX - paneList.getBoundingClientRect().left);
        wbPrefs.listWidth = w;
        document.documentElement.style.setProperty('--wb-list-w', `${w}px`);
        paneResizer.setAttribute('aria-valuenow', String(w));
      });
      const finishDrag = () => {
        if (!dragActive) return;
        dragActive = false;
        paneResizer.classList.remove('is-dragging');
        L.saveWorkbenchPrefs(wbPrefs);
      };
      paneResizer.addEventListener('pointerup', finishDrag);
      paneResizer.addEventListener('pointercancel', finishDrag);
      paneResizer.addEventListener('keydown', e => {
        if (!isDesktopWorkbench()) return;
        let next = null;
        if (e.key === 'ArrowLeft') next = wbPrefs.listWidth - 12;
        else if (e.key === 'ArrowRight') next = wbPrefs.listWidth + 12;
        else if (e.key === 'Home') next = L.LIST_WIDTH_MIN;
        else if (e.key === 'End') next = L.LIST_WIDTH_MAX;
        if (next === null) return;
        e.preventDefault();
        wbPrefs = L.sanitizeWorkbenchPrefs({...wbPrefs, listWidth: next});
        L.saveWorkbenchPrefs(wbPrefs);
        applyWorkbenchPrefs();
      });
    }
    const listTabs = $('#listTabs');
    if (listTabs) listTabs.addEventListener('click', e => {
      const btn = e.target.closest('[data-read-filter]');
      if (!btn) return;
      setReadFilter(btn.dataset.readFilter);
    });
    const btnMarkAll = $('#btnMarkAllRead');
    if (btnMarkAll) btnMarkAll.addEventListener('click', markCurrentViewAllRead);
    const navChTree = $('#navChannelTree');
    if (navChTree) navChTree.addEventListener('click', e => {
      const b = e.target.closest('[data-nav-ch]');
      if (!b) return;
      const slug = b.dataset.navCh;
      const i = channels().findIndex(c => c.slug === slug);
      if (i < 0) return;
      const wasChView = currentView() === 'channels';
      if (isWideWorkbench()) {
        showView('channels', true);
        if (i !== curCh) jumpChannel(i, i > curCh ? 1 : -1, {userSwitch: true, restoreSaved: true});
        else if (!wasChView) {
          const sec = hostOf(slug);
          if (sec) pinTo($('#channelRoot'), sec, chStickyH(), viewScroll.get(channelScrollKey(slug)) || 0);
        } else {
          syncDetailOnStreamSwitch({view: 'channels', channel: slug}, 'user_switch');
          const sec = hostOf(slug); if (sec) pinTo($('#channelRoot'), sec, chStickyH(), 0);
        }
      } else {
        showView('channels');
        if (i !== curCh) jumpChannel(i, i > curCh ? 1 : -1, {restoreSaved: true});
        else { const sec = hostOf(slug); if (sec) pinTo($('#channelRoot'), sec, chStickyH(), 0); }
      }
      setNavDrawer(false);
    });
    const navBlTree = $('#navBloggerTree');
    if (navBlTree) navBlTree.addEventListener('click', async e => {
      const b = e.target.closest('[data-nav-plat]');
      if (!b) return;
      const targetPlat = b.dataset.navPlat;
      if (isWideWorkbench()) {
        showView('blogger', true);
        syncDetailOnStreamSwitch({view: 'blogger', platform: targetPlat, person: null}, 'user_switch');
      } else {
        showView('blogger');
      }
      setNavDrawer(false);
      await ensureBloggers();
      if (platOf(targetPlat)) pickPlat(targetPlat);
    });
    ['#navSubsBtn', '#navHealthFoot'].forEach(sel => {
      const a = $(sel);
      if (!a) return;
      a.addEventListener('click', e => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        setNavDrawer(false);
        openPanel('subs');
      });
    });
    const btnStart = $('#btnStartReading');
    if (btnStart) btnStart.addEventListener('click', () => {
      const firstRow = $('.view.on [data-id]:not([data-card-kind="digest"]):not([hidden])');
      if (firstRow) { openItem(firstRow.dataset.id, {list: listContext(firstRow)}); return; }
      const viewList = currentViewItems();
      const firstItem = viewList[0];
      if (firstItem && firstItem.id) {
        const ids = viewList.map(x => x && x.id).filter(Boolean);
        openItem(firstItem.id, {list: ids.length > 1 ? ids : null});
      }
    });
    const btnGoBrief = $('#btnGoBrief');
    if (btnGoBrief) btnGoBrief.addEventListener('click', () => openBrief());
    const aaPop = $('#aaPopover');
    if (aaPop) aaPop.addEventListener('click', e => {
      const themeBtn = e.target.closest('[data-aa-theme]');
      if (themeBtn) {
        hasStoredTheme = true;
        updateReaderPref({theme: themeBtn.dataset.aaTheme}, {explicitTheme: true});
        return;
      }
      const fontBtn = e.target.closest('[data-aa-font]');
      if (fontBtn) {
        updateReaderPref({font: fontBtn.dataset.aaFont});
        return;
      }
      const sizeBtn = e.target.closest('[data-aa-size]');
      if (sizeBtn && !sizeBtn.disabled) {
        const delta = Number(sizeBtn.dataset.aaSize) || 0;
        updateReaderPref({fontSize: readerPrefs.fontSize + delta});
        return;
      }
      const lhBtn = e.target.closest('[data-aa-lh]');
      if (lhBtn) {
        updateReaderPref({lineHeight: lhBtn.dataset.aaLh});
        return;
      }
      const widthBtn = e.target.closest('[data-aa-width]');
      if (widthBtn) {
        updateReaderPref({colWidth: widthBtn.dataset.aaWidth});
        return;
      }
      if (e.target.closest('[data-aa-reset]')) {
        resetReaderPrefs();
      }
    });
    const aaScrim = $('#aaScrim');
    if (aaScrim) aaScrim.addEventListener('click', () => closeAaPanel({restoreFocus: false}));
    const moreMenuEl = $('#artMoreMenu');
    if (moreMenuEl) moreMenuEl.addEventListener('click', async e => {
      const btn = e.target.closest('[data-more-act]');
      if (!btn) return;
      const act = btn.dataset.moreAct;
      const it = curItem();
      closeArtMoreMenu({restoreFocus: false});
      if (!it) return;
      if (act === 'copy-full') await copyFullArticle(it);
      else if (act === 'immersive') toggleImmersive();
      else if (act === 'shortcuts') openShortcutsSheet($('#btnArtMore'));
      else if (act === 'share') openShare(it);
      else if (act === 'comments') openComments(it, $('#btnArtMore'));
      else if (act === 'copy') toast(await copyText(linkOf(it)) ? '链接已复制。' : '没能复制链接。');
      else if (act === 'open' && L.safeHttpUrl(it.url)) window.open(L.safeHttpUrl(it.url), '_blank', 'noopener,noreferrer');
    });
    const langToggleEl = $('#artLangToggle');
    if (langToggleEl) langToggleEl.addEventListener('click', e => {
      const b = e.target.closest('[data-lang-mode]');
      if (b) setArticleLangMode(b.dataset.langMode);
    });
    const exitImmBtn = $('#btnExitImmersive');
    if (exitImmBtn) exitImmBtn.addEventListener('click', () => setImmersive(false));
    const ctxBtnEl = $('#btnArtContext');
    if (ctxBtnEl) ctxBtnEl.addEventListener('click', () => {
      const it = curItem();
      const ctrl = getContextCompare();
      if (it && ctrl && !vaultArticleDetail) ctrl.toggleContext(it);
    });
    const chBtn = $('#chBtn');
    if (chBtn) chBtn.addEventListener('click', () => onTab('channels'));
    bindTouch();
    bindZoom();
    $('#cardMenu').addEventListener('click', onMenu);
    $('#actSheet').addEventListener('click', onSheet);
    // 顶栏标题不再开下拉（2026-12-10 阿欢）；长按 1 秒开/关诊断仍在（见 bindDiagLongPress）
    // 顶部横滑频道胶囊：点击直切目标频道
    const chBar = $('#chBar');
    if (chBar) chBar.addEventListener('click', e => {
      const b = e.target.closest('[data-ch-pill]'); if (!b) return;
      const slug = b.dataset.chPill;
      const i = channels().findIndex(c => c.slug === slug);
      if (i < 0) return;
      if (isWideWorkbench()) {
        showView('channels', true);
        if (i !== curCh) jumpChannel(i, i > curCh ? 1 : -1, {userSwitch: true, restoreSaved: true});
        else {
          syncDetailOnStreamSwitch({view: 'channels', channel: slug}, 'user_switch');
          const sec = hostOf(slug); if (sec) pinTo($('#channelRoot'), sec, chStickyH(), 0);
        }
      } else {
        showView('channels');
        if (i !== curCh) jumpChannel(i, i > curCh ? 1 : -1, {restoreSaved: true});
        else { const sec = hostOf(slug); if (sec) pinTo($('#channelRoot'), sec, chStickyH(), 0); }
      }
    });
    const chGroupBar = $('#chGroupBar');
    if (chGroupBar) chGroupBar.addEventListener('click', e => {
      const b = e.target.closest('[data-ch-group]'); if (!b) return;
      const slug = chGroupBar.dataset.ch || channels()[curCh]?.slug || '';
      if (!slug) return;
      selectChannelGroup(slug, b.dataset.chGroup || '');
    });
    document.addEventListener('keydown', e => {
      // Esc 分层关闭优先级：Aa/更多菜单/弹层 → 灯箱 → 搜索面板 → 长文目录 → 沉浸阅读 → 平板抽屉 → 正文/简报
      if (e.key === 'Escape') {
        if (aaOpen) { e.preventDefault(); closeAaPanel({restoreFocus: true}); return; }
        if (moreMenuOpen) { e.preventDefault(); closeArtMoreMenu({restoreFocus: true}); return; }
        if ($('#actSheet').classList.contains('on')) { e.preventDefault(); closeSheet(); return; }
        if ($('#cardMenu').classList.contains('on')) { e.preventDefault(); closeMenu(); return; }
        if (zoom.open) { e.preventDefault(); closeZoom(); return; }
        if ($('#healthView').open) return;
        if ($('#search-panel').classList.contains('on')) { e.preventDefault(); mounted.search?.close(); return; }
        if (tocState.open) { e.preventDefault(); e.stopPropagation(); closeToc({restoreFocus: true}); return; }
        if (ccCtrl && ccCtrl.isContextOpen()) { e.preventDefault(); ccCtrl.closeContext({restoreFocus: true}); return; }
        if (ccCtrl && ccCtrl.isCompareOpen()) { e.preventDefault(); ccCtrl.exitCompare({restoreFocus: true}); return; }
        if (isImmersive()) { e.preventDefault(); setImmersive(false); return; }
        if ($('#app').classList.contains('is-nav-drawer-open')) { e.preventDefault(); setNavDrawer(false); return; }
        if (articleOpen) { e.preventDefault(); closeArticle(); return; }
        if (currentView() === 'brief') { e.preventDefault(); leaveBrief(); return; }
        if (currentView() === 'learn') { e.preventDefault(); leaveLearn(); return; }
        return;
      }
      if (zoom.open) {
        if (e.key === 'Tab') { trapTab(e, $('#zoomView')); return; }
        if (e.key === 'ArrowLeft') { e.preventDefault(); zoomGo(zoom.i - 1, -1); }
        else if (e.key === 'ArrowRight') { e.preventDefault(); zoomGo(zoom.i + 1, 1); }
        return;
      }
      if (aaOpen) {
        if (e.key === 'Tab') { trapTab(e, $('#aaPopover')); return; }
      } else if (moreMenuOpen) {
        if (e.key === 'Tab') { trapTab(e, $('#artMoreMenu')); return; }
      } else if ($('#actSheet').classList.contains('on')) {
        if (e.key === 'Tab') { trapTab(e, $('#actSheet .box')); return; }
      } else if ($('#cardMenu').classList.contains('on')) {
        if (e.key === 'Tab') { trapTab(e, $('#cardMenu .box')); return; }
        if (e.key === 'Enter' || e.key === ' ') { clearGesture({clearSuppress: true}); suppressClickUntil = 0; }
      } else if (tocState.open && !$('#healthView').open) {
        if (e.key === 'Tab') { trapTab(e, $('#tocPanel')); return; }
        if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
          e.preventDefault();
          e.stopPropagation();
          closeToc({restoreFocus: true});
          return;
        }
      }
      if ((e.key === 'Enter' || e.key === ' ') && e.target && e.target.getAttribute && e.target.getAttribute('role') === 'button' && e.target.tagName !== 'BUTTON' && e.target.tagName !== 'A') {
        if (e.target.matches('[data-open-comments]')) {
          e.preventDefault();
          e.target.click();
          return;
        }
      }
      const inField = e.isComposing || L.isEditableTarget(e.target);
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        if (ctx.canOpenSearch()) { e.preventDefault(); $('#btnSearch').click(); }
        return;
      }
      if (inField || e.metaKey || e.ctrlKey || e.altKey || hasActiveTextSelection()) return;
      const modalBlocking = $('#actSheet').classList.contains('on') || $('#cardMenu').classList.contains('on') || $('#healthView').open || $('#search-panel').classList.contains('on') || Boolean($('[data-vault-modal]'));
      if (modalBlocking) return;
      const bloggerFocusableCards = () => $$('#blRows .tweet.brow[data-id]:not([data-card-kind="digest"]):not([hidden])').filter(el => !el.closest('[hidden]'));
      const moveBloggerCursor = delta => {
        const cards = bloggerFocusableCards();
        if (!cards.length) return false;
        const curIdx = blCursorId ? cards.findIndex(el => el.dataset.id === blCursorId) : -1;
        const nextIdx = curIdx < 0 ? (delta > 0 ? 0 : cards.length - 1) : Math.max(0, Math.min(cards.length - 1, curIdx + delta));
        $$('#blRows .tweet.brow.is-kbd-focus').forEach(el => el.classList.remove('is-kbd-focus'));
        const next = cards[nextIdx];
        blCursorId = next.dataset.id;
        next.classList.add('is-kbd-focus');
        if (document.activeElement && document.activeElement !== document.body && typeof document.activeElement.blur === 'function') {
          document.activeElement.blur();
        }
        next.scrollIntoView({block: 'nearest'});
        return true;
      };
      const key = e.key.toLowerCase();
      if (key === 'j') {
        if (articleOpen) { e.preventDefault(); step(1); }
        else if (currentView() === 'blogger') {
          if (moveBloggerCursor(1)) e.preventDefault();
        } else if (isWideWorkbench()) {
          const btnStartEl = $('#btnStartReading');
          if (btnStartEl && !btnStartEl.hidden) { e.preventDefault(); btnStartEl.click(); }
        }
      } else if (key === 'k') {
        if (articleOpen) { e.preventDefault(); step(-1); }
        else if (currentView() === 'blogger') {
          if (moveBloggerCursor(-1)) e.preventDefault();
        }
      } else if (e.key === 'Enter' && !articleOpen && currentView() === 'blogger' && blCursorId) {
        if (e.target && e.target.closest && e.target.closest('a, button, input, textarea, select')) return;
        const curCard = bloggerFocusableCards().find(el => el.dataset.id === blCursorId);
        if (curCard) {
          e.preventDefault();
          const it = cardItem(curCard);
          if (it && L.isShortBloggerPost(it)) toggleInlinePostExpand(curCard, it);
          else openItem(curCard.dataset.id, {list: listContext(curCard)});
        }
      } else if (key === 's') {
        const it = curItem();
        if (it) { e.preventDefault(); toggleFav(it); }
      } else if (key === 'i') {
        if (articleOpen && isWideWorkbench()) { e.preventDefault(); toggleImmersive(); }
      } else if (articleOpen) {
        if (e.key === 'ArrowLeft') step(-1);
        else if (e.key === 'ArrowRight') step(1);
      }
    });
    let resizeIndRaf = 0;
    window.addEventListener('resize', () => {
      if (resizeIndRaf) return;
      resizeIndRaf = requestAnimationFrame(() => {
        resizeIndRaf = 0;
        syncChBar(true);
        if (isDesktopWorkbench() || !isWideWorkbench()) setNavDrawer(false);
        if (!isWideWorkbench() && isImmersive()) setImmersive(false, {silent: true});
        if (aaOpen) { const scrim = $('#aaScrim'); if (scrim) scrim.hidden = isWideWorkbench(); }
        applyWorkbenchPrefs();
        syncDockVisibility();
        renderReaderGuide();
        const ht = $('#hotHost .hot-tabs');
        if (ht) moveTabIndicator(ht, ht.querySelector('.on'), true);
        if (tocState.open) syncTocPanelMaxHeight();
      });
    }, {passive: true});
    // 正文顶栏、底部浮条与长文目录
    $('#dFont').onclick = () => toggleAaPanel($('#dFont'));
    const btnArtAa = $('#btnArtAa');
    if (btnArtAa) btnArtAa.onclick = () => toggleAaPanel(btnArtAa);
    const btnArtFav = $('#btnArtFav');
    if (btnArtFav) btnArtFav.onclick = () => { const it = curItem(); if (it) toggleFav(it); };
    $('#dFav').onclick = () => { const it = curItem(); if (it) toggleFav(it); };
    $('#dShare').onclick = () => { const it = curItem(); if (it) openShare(it); };
    $('#dCmt').onclick = () => { const it = curItem(); if (it) openComments(it, $('#dCmt')); };
    $('#btnArtMore').onclick = () => { const it = curItem(); if (it) toggleArtMoreMenu(it, $('#btnArtMore')); };
    const toggleTocClick = e => {
      e.stopPropagation();
      if (tocState.open) closeToc({restoreFocus: true});
      else openToc();
    };
    $('#tocBtn').addEventListener('click', toggleTocClick);
    const btnArtToc = $('#btnArtToc');
    if (btnArtToc) btnArtToc.addEventListener('click', toggleTocClick);
    $('#tocClose').addEventListener('click', e => {
      e.stopPropagation();
      closeToc({restoreFocus: true});
    });
    $('#tocList').addEventListener('click', e => {
      const b = e.target.closest('[data-toc-i]');
      if (!b) return;
      e.stopPropagation();
      jumpToTocIndex(Number(b.dataset.tocI));
    });
    document.addEventListener('click', e => {
      if (aaOpen && !(e.target && e.target.closest && e.target.closest('#aaPopover, #btnArtAa, #dFont'))) {
        closeAaPanel({restoreFocus: false});
      }
      if (moreMenuOpen && !(e.target && e.target.closest && e.target.closest('#artMoreMenu, #btnArtMore'))) {
        closeArtMoreMenu({restoreFocus: false});
      }
      if (!tocState.open) return;
      if (e.target && e.target.closest && e.target.closest('#tocPanel, #tocBtn, #btnArtToc')) return;
      closeToc({restoreFocus: false});
    }, true);
    $('#articleBody').addEventListener('scroll', () => {
      $('#artBar').classList.toggle('solid', $('#articleBody').scrollTop > 60);
      scheduleTocScrollSpy();
      onArticleBodyScrollReadPos();
    }, {passive: true});
    // 收藏 / 搜索 / 简报模块自己渲染的列表也标已读；监听 #articleView 关闭态立即落盘阅读位置、取消预取并收起清理目录与浮层（不改动 closeArticle）
    if (window.MutationObserver) {
      ['#view-favorites', '#search-panel', '#view-brief'].forEach(sel => { const el = $(sel); if (el) new MutationObserver(() => markRead(el)).observe(el, {childList: true, subtree: true}); });
      const avEl = $('#articleView');
      if (avEl) new MutationObserver(() => {
        if (!avEl.classList.contains('on')) {
          $('#app')?.classList.remove('is-article-open');
          flushArticleReadPos({clearActive: true});
          cancelNextPrefetch();
          resetArticleToc();
          closeAaPanel({restoreFocus: false});
          closeArtMoreMenu({restoreFocus: false});
          setImmersive(false, {silent: true});
          syncSelectedRow(null);
          renderReaderGuide();
        }
      }).observe(avEl, {attributes: true, attributeFilter: ['class']});
    }
    // 收藏从 DOM 带上「上一条/下一条」的列表；搜索模块直接提供完整序列。
    document.addEventListener('click', e => {
      const row = e.target.closest('[data-item-id]:not([data-favorite-unavailable])');
      if (row && performance.now() >= suppressClickUntil) pendingList = row.closest('#search-panel') ? null : listContext(row);
      else if (row) { e.preventDefault(); e.stopImmediatePropagation(); }
    }, true);
    $('#btnRefresh').onclick = doRefresh;
    $('#btnBack').onclick = $('#btnArtClose').onclick = $('#articleBackdrop').onclick = () => closeArticle();
    document.querySelector('.app').addEventListener('click', onClick);
    $('#settingsEntry').addEventListener('click', e => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      openPanel('settings');
    });
    $('#healthBody').addEventListener('click', e => {
      e.target.closest('.health-age')?.focus();
      if (e.target.closest('[data-open-subs]')) openPanel('subs');
    });
    $('#healthBack').onclick = leaveHealth;
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) flushArticleReadPos({captureIfMoved: true});
      else {
        updateHealthFreshness();
        mounted.learn?.checkExpiry?.();
        syncLearnEntries();
        const vc = vaultClient();
        if (vc && (vc.authenticated || vc.isPendingOrUnavailable)) vc.refreshOnForeground();
      }
    });
    window.addEventListener('pagehide', () => flushArticleReadPos({captureIfMoved: true}));
    setInterval(updateHealthFreshness, 60_000);
    $('#healthView').addEventListener('cancel', e => { e.preventDefault(); leaveHealth(); });
    const deepPanel = panelOfHash(location.hash);
    const deepBrief = parseBriefHash(location.hash);
    const deepLearn = parseLearnHash(location.hash);
    const deep = L.parseItemHash(location.hash);
    const deepMore = (location.hash.match(/^#\/more\/(.+)$/) || [])[1];
    if (deepPanel && history.state && history.state.panel) openPanel(deepPanel, true);
    else if (deepBrief) {
      if (!history.state || !history.state.brief) history.replaceState({brief: true, date: deepBrief.date}, '', briefHash(deepBrief.date));
    } else if (deepLearn) {
      if (!history.state || !history.state.learn) history.replaceState({learn: true, pushed: false}, '', '#/learn');
    } else {
      if (!history.state || !history.state.home) history.replaceState({home: true}, '', location.pathname + location.search);
      if (deepPanel) openPanel(deepPanel);
    }
    bootDeep = {deepBrief, deepLearn, deep, deepMore, bootSeq: openSeq};
    await runBootLoad({retry: false});
  }
  window.Rebang.openItem = (x) => openItem(x);
  window.Rebang.ctx = ctx;
  if (document.readyState === 'loading' && !document.getElementById('app')) {
    document.addEventListener('DOMContentLoaded', boot, {once: true});
  } else {
    boot();
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', onDocumentReady, {once: true});
  }
})();

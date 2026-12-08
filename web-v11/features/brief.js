'use strict';
(function () {
/**
 * 每日简报模块：展示基于订阅的每日中文简报（首屏呼吸入口卡 + #/brief 主视图 + 近 7 天归档切换 + 降级回落）。
 * 约定：window.Rebang.register('brief', mount)；数据缺失时静默降级不报错。
 * 不使用正则后行断言（兼容 Safari < 16.4），零外部依赖。
 */
const TZ = 'Asia/Shanghai';
const WEEK_SHORT = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
const WEEK_FULL = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六'];
const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const BRIEF_HASH_RE = /^#\/brief(?:\/(\d{4}-\d{2}-\d{2}))?$/;

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function isSafeUrl(url) {
  if (typeof url !== 'string') return false;
  const trimmed = url.trim();
  if (!trimmed) return false;
  return /^https?:\/\/[^\s<>"']+$/i.test(trimmed);
}

function parseBriefHash(hash) {
  const match = BRIEF_HASH_RE.exec(String(hash || ''));
  if (!match) return null;
  return { date: match[1] || null };
}

function parseDateParts(dateStr) {
  const match = DATE_RE.exec(String(dateStr || ''));
  if (!match) return null;
  const y = Number(match[1]);
  const m = Number(match[2]);
  const d = Number(match[3]);
  const dt = new Date(Date.UTC(y, m - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) return null;
  return { y, m, d, dow: dt.getUTCDay(), ms: dt.getTime() };
}

function dayDiff(dateStr, todayStr) {
  const a = parseDateParts(dateStr);
  const b = parseDateParts(todayStr);
  if (!a || !b) return null;
  return Math.round((b.ms - a.ms) / 86400000);
}

function formatChipLabel(dateStr, todayStr) {
  const p = parseDateParts(dateStr);
  if (!p) return String(dateStr || '');
  const short = `${p.m}/${p.d}`;
  const diff = dayDiff(dateStr, todayStr);
  if (diff === 0) return `今天 ${short}`;
  if (diff === 1) return `昨天 ${short}`;
  return short;
}

function formatFullDate(dateStr) {
  const p = parseDateParts(dateStr);
  if (!p) return String(dateStr || '');
  return `${p.y}年${p.m}月${p.d}日 · ${WEEK_FULL[p.dow]}`;
}

function formatShortDate(dateStr) {
  const p = parseDateParts(dateStr);
  if (!p) return String(dateStr || '');
  return `${p.m}月${p.d}日 · ${WEEK_SHORT[p.dow]}`;
}

function formatMonthDay(dateStr) {
  const p = parseDateParts(dateStr);
  if (!p) return String(dateStr || '');
  return `${p.m}月${p.d}日`;
}

function formatSlashDate(dateStr) {
  const p = parseDateParts(dateStr);
  if (!p) return String(dateStr || '');
  return `${p.m}/${p.d}`;
}

function beijingParts(isoStr) {
  if (typeof isoStr !== 'string' || !isoStr) return null;
  const d = new Date(isoStr);
  if (isNaN(d.getTime())) return null;
  const out = {};
  for (const part of new Intl.DateTimeFormat('en-US', {
    timeZone: TZ,
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(d)) {
    out[part.type] = part.value;
  }
  const dateStr = `${out.year}-${String(out.month).padStart(2, '0')}-${String(out.day).padStart(2, '0')}`;
  return { dateStr, month: Number(out.month), day: Number(out.day), hm: `${out.hour}:${out.minute}` };
}

function formatGenStamp(doc, todayStr) {
  const bp = beijingParts(doc && doc.generated_at);
  const mins = Number(doc && doc.read_minutes) || 2;
  if (!bp) return `约 ${mins} 分钟`;
  const prefix = doc && doc.date && todayStr && doc.date !== todayStr ? `${bp.month}月${bp.day}日 ` : '';
  return `${prefix}${bp.hm} 生成 · 约 ${mins} 分钟`;
}

function formatEntryGenTime(isoStr) {
  const bp = beijingParts(isoStr);
  return bp ? `${bp.hm} 生成` : '';
}

function formatItemTime(isoStr, briefDate) {
  const bp = beijingParts(isoStr);
  if (!bp) return '';
  if (!briefDate) return `${bp.month}月${bp.day}日`;
  const diff = dayDiff(bp.dateStr, briefDate);
  if (diff === 0) return bp.hm;
  if (diff === 1) return `昨日 ${bp.hm}`;
  return `${bp.month}月${bp.day}日`;
}

function resolveDisplayDate(index, requestedDate) {
  if (!index || !Array.isArray(index.dates) || !index.latest_date) {
    return { date: null, degraded: false, unavailableRequested: false };
  }
  const today = index.today || '';
  const available = new Map(index.dates.filter((d) => d && d.has_data && d.date).map((d) => [d.date, d]));
  if (requestedDate && available.has(requestedDate)) {
    return { date: requestedDate, degraded: false, unavailableRequested: false };
  }
  const fallback = available.has(index.latest_date) ? index.latest_date : [...available.keys()][0] || null;
  const degraded = Boolean(fallback && today && fallback !== today && (!requestedDate || requestedDate === today));
  const unavailableRequested = Boolean(requestedDate && !available.has(requestedDate) && requestedDate !== today);
  return { date: fallback, degraded, unavailableRequested };
}

function validIndex(data) {
  return Boolean(data && typeof data === 'object' && data.schema === 'rebang.brief-index/1' && Array.isArray(data.dates));
}

function validBriefDoc(data) {
  return Boolean(
    data && typeof data === 'object' && data.schema === 'rebang.brief/1'
    && typeof data.overview === 'string' && data.overview.trim()
    && Array.isArray(data.groups) && Array.isArray(data.channels)
  );
}

function allBriefItems(doc) {
  if (!validBriefDoc(doc)) return [];
  const out = [];
  for (const g of doc.groups) {
    for (const it of (g && Array.isArray(g.items) ? g.items : [])) {
      if (it && it.item_id) out.push(it);
    }
  }
  for (const ch of doc.channels) {
    if (ch && ch.item_id) out.push(ch);
  }
  return out;
}

function entryHTML(index) {
  if (!validIndex(index) || !index.latest_date || !index.latest) return '';
  const latest = index.latest;
  const today = index.today || '';
  const degraded = Boolean(index.degraded || (today && index.latest_date !== today));
  const bloggerCount = Number(latest.blogger_count) || 0;
  const channelCount = Number(latest.channel_count) || 0;
  const readMins = Number(latest.read_minutes) || 2;
  const genTime = formatEntryGenTime(latest.generated_at);

  if (degraded) {
    return `<button type="button" class="brief-entry is-degraded" id="briefEntry" data-brief-open aria-label="今日暂未生成简报，查看最近一期每日简报">
      <div class="brief-entry-top">
        <span class="brief-entry-kicker">
          <span class="brief-badge">每日简报</span>
          <span class="brief-entry-date">今日暂未生成 · 最近一期 ${esc(formatSlashDate(latest.date))}</span>
        </span>
        <span class="brief-entry-cta">看上期 →</span>
      </div>
      <div class="brief-entry-body">
        <p class="brief-entry-lead">暂未生成今日简报，主站照常每小时更新；点此回看 ${esc(formatMonthDay(latest.date))} 简报及近 7 天归档。</p>
        <div class="brief-entry-meta"><span>最近一期：订阅博主 ${bloggerCount} 条</span><span class="sep">·</span><span>频道补位 ${channelCount} 条</span></div>
      </div>
    </button>`;
  }

  return `<button type="button" class="brief-entry" id="briefEntry" data-brief-open aria-label="进入每日简报">
    <div class="brief-entry-top">
      <span class="brief-entry-kicker">
        <span class="brief-badge">每日简报</span>
        <span class="brief-entry-date">${esc(formatShortDate(latest.date))}</span>
      </span>
      <span class="brief-entry-cta">${readMins} 分钟速览 →</span>
    </div>
    <div class="brief-entry-body">
      <p class="brief-entry-lead">${esc(latest.short_lead || '')}</p>
      <div class="brief-entry-meta"><span>订阅博主 ${bloggerCount} 条</span><span class="sep">·</span><span>重点频道 ${channelCount} 条</span>${genTime ? `<span class="sep">·</span><span>${esc(genTime)}</span>` : ''}</div>
    </div>
  </button>`;
}

const SVG_BACK = '<svg class="lucide lucide-arrow-left" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 19-7-7 7-7"/><path d="M19 12H5"/></svg>';
const SVG_CLOCK = '<svg class="lucide lucide-clock" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>';
const SVG_MOON = '<svg class="lucide lucide-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>';
const SVG_SUN = '<svg class="lucide lucide-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2v4"/><path d="m16.2 7.8 2.9-2.9"/><path d="M18 12h4"/><path d="m16.2 16.2 2.9 2.9"/><path d="M12 18v4"/><path d="m4.9 19.1 2.9-2.9"/><path d="M2 12h4"/><path d="m4.9 4.9 2.9 2.9"/></svg>';
const SVG_CHEVRON = '<svg class="lucide lucide-chevron-right" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>';
const SVG_EXT = '<svg class="lucide lucide-external-link" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>';

function initialOf(name) {
  const s = String(name || '').trim();
  return s ? [...s][0] : '简';
}
function avatarTone(name) {
  const s = String(name || '');
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  return String((h % 6) + 1);
}

function briefHTML(index, doc, selectedDate, opts = {}) {
  const today = (index && index.today) || '';
  const days = (index && Array.isArray(index.dates) ? index.dates : []);
  const degraded = Boolean(opts.degraded);
  const unavailableRequested = Boolean(opts.unavailableRequested);
  const loading = Boolean(opts.loading);
  const loadError = Boolean(opts.loadError);
  const hasLocal = typeof opts.hasLocal === 'function' ? opts.hasLocal : () => true;

  const datesBar = days.length ? `<div class="dates hot-dates" id="briefDates" role="tablist" aria-label="最近 7 天简报日期">${days.map((d) => {
    const on = d.date === selectedDate;
    const chipText = formatChipLabel(d.date, today);
    const label = d.has_data ? chipText : `${chipText} · 无`;
    const dot = d.date === today && d.has_data ? '<span class="dot" aria-hidden="true"></span>' : '';
    return `<button type="button" role="tab" class="chip${on ? ' on' : ''}${!d.has_data ? ' empty' : ''}" data-brief-date="${esc(d.date)}"${!d.has_data ? ' disabled' : ''} aria-selected="${on}">${dot}${esc(label)}</button>`;
  }).join('')}</div>` : '';

  const stamp = validBriefDoc(doc) ? formatGenStamp(doc, today) : '';

  let bodyHTML = '';
  if (loading) {
    bodyHTML = '<p class="muted" role="status" data-brief-loading>正在加载每日简报…</p>';
  } else if (loadError || !validBriefDoc(doc)) {
    bodyHTML = `<div class="brief-empty" role="status" data-brief-empty>
      <strong>暂时没有可展示的每日简报</strong>
      <p>主站频道与博主流照常每小时更新不受影响，稍后可再来看看。</p>
      <button type="button" class="brief-foot-btn" data-brief-back>返回频道流继续浏览</button>
    </div>`;
  } else {
    const bloggerCount = doc.groups.reduce((n, g) => n + ((g && Array.isArray(g.items)) ? g.items.length : 0), 0);
    const channelCount = doc.channels.length;
    const degradedBanner = degraded
      ? `<div class="brief-degraded" id="briefDegraded" role="status">
          ${SVG_CLOCK}
          <div>
            <strong>暂未生成今日（${esc(formatMonthDay(today))}）简报，当前展示最近一期（${esc(formatMonthDay(doc.date))}）</strong>
            <p>主站频道与博主流照常每小时更新不受影响；你也可以继续点击上方日期回看最近 7 天历史简报。</p>
          </div>
        </div>`
      : unavailableRequested
        ? `<div class="brief-degraded" id="briefDegraded" role="status">
            ${SVG_CLOCK}
            <div>
              <strong>所选日期暂无简报，当前展示最近一期（${esc(formatMonthDay(doc.date))}）</strong>
              <p>你可以点击上方日期条查看最近 7 天内已生成的历史简报。</p>
            </div>
          </div>`
        : '';

    const topicJumps = [
      ...doc.groups.map((g) => `<button type="button" class="topic-jump" data-brief-jump="brief-topic-${esc(g.id)}">${esc(g.name)} <span>${g.items.length}</span></button>`),
      ...(channelCount ? [`<button type="button" class="topic-jump is-channel" data-brief-jump="briefChannelAnchor">重点频道补位 <span>${channelCount}</span></button>`] : []),
    ].join('');

    const groupsHTML = doc.groups.map((g) => `
      <section class="topic-section" id="brief-topic-${esc(g.id)}">
        <div class="topic-bar">
          <h3>${esc(g.name)}</h3>
          <span class="cnt">${g.items.length}</span>
          <span class="rule" aria-hidden="true"></span>
        </div>
        <div class="brief-cards">
          ${g.items.map((item) => {
            const local = hasLocal(item.item_id);
            const tLabel = formatItemTime(item.published_at, doc.date);
            const actionLabel = local || !isSafeUrl(item.url) ? '站内详情' : '原链直达';
            const actionIcon = local || !isSafeUrl(item.url) ? SVG_CHEVRON : SVG_EXT;
            return `<button type="button" class="brief-card" data-brief-item="${esc(item.item_id)}" data-item-id="${esc(item.item_id)}"${isSafeUrl(item.url) ? ` data-brief-url="${esc(item.url)}"` : ''}>
              <div class="brief-who">
                <div class="brief-author" data-av-tone="${avatarTone(item.author)}">
                  <span class="avatar" aria-hidden="true">${esc(initialOf(item.author))}</span>
                  <span class="author-name">${esc(item.author)}</span>
                  <span class="plat-pill">${esc(item.platform)}</span>
                  ${tLabel ? `<span class="brief-time">${esc(tLabel)}</span>` : ''}
                </div>
                <span class="brief-action-hint">
                  <span>${actionLabel}</span>
                  ${actionIcon}
                </span>
              </div>
              <h4 class="brief-item-title">${esc(item.title_zh)}</h4>
              <p class="brief-item-sum">${esc(item.summary_zh)}</p>
            </button>`;
          }).join('')}
        </div>
      </section>`).join('');

    const channelSection = channelCount ? `
      <div class="tier-head" id="briefChannelAnchor">
        <span class="tier-title is-channel">重点频道补位</span>
        <span class="tier-desc">2–3 条重要大事件 · 避免漏看大事</span>
      </div>
      <section class="channel-wrap" aria-label="重点频道大事件补位">
        <div class="channel-wrap-hd">
          <span class="channel-badge">${SVG_SUN}<span>频道重点速览</span></span>
          <span class="channel-sub">共 ${channelCount} 条 · 独立紧凑列表</span>
        </div>
        <div class="channel-list" id="briefChannelList">
          ${doc.channels.map((ch, idx) => {
            const num = String(idx + 1).padStart(2, '0');
            const tLabel = formatItemTime(ch.published_at, doc.date);
            const srcLabel = [ch.source_name || ch.author, tLabel].filter(Boolean).join(' · ');
            return `<button type="button" class="channel-row" data-brief-item="${esc(ch.item_id)}" data-item-id="${esc(ch.item_id)}"${isSafeUrl(ch.url) ? ` data-brief-url="${esc(ch.url)}"` : ''}>
              <span class="channel-num">${num}</span>
              <span class="channel-body">
                <span class="channel-meta">
                  <span class="ch-tag">${esc(ch.channel || ch.platform)}</span>
                  <span class="channel-src">${esc(srcLabel)}</span>
                </span>
                <span class="channel-title">${esc(ch.title_zh)}</span>
                <span class="channel-sum">${esc(ch.summary_zh)}</span>
              </span>
              <span class="channel-go" aria-hidden="true">${SVG_CHEVRON}</span>
            </button>`;
          }).join('')}
        </div>
      </section>` : '';

    bodyHTML = `
      ${degradedBanner}
      <section class="overview-card" aria-label="今日总览">
        <div class="overview-hd">
          <span class="overview-kicker">${SVG_MOON}<span id="ovDateLabel">${esc(formatFullDate(doc.date))} · 今日总览</span></span>
          <span class="overview-counts" id="ovCounts"><b>订阅博主 ${bloggerCount} 条</b> · 频道补位 ${channelCount} 条</span>
        </div>
        <p class="overview-body" id="ovText">${esc(doc.overview)}</p>
        ${topicJumps ? `<div class="overview-topics" id="ovTopics">${topicJumps}</div>` : ''}
      </section>
      ${bloggerCount ? `<div class="tier-head">
        <span class="tier-title">订阅博主精选</span>
        <span class="tier-desc">优先取自你订阅的长文与视频 · 全部已译中文</span>
      </div>
      <div class="brief-groups" id="briefGroups">${groupsHTML}</div>` : ''}
      ${channelSection}
      <footer class="brief-foot">
        <span>全部条目均来自站内已公开中文已译内容 · 保留近 7 天归档 · 每日清晨随整点管线自动生成</span>
        <button type="button" class="brief-foot-btn" id="briefBackToChannels" data-brief-back>返回频道流继续浏览</button>
      </footer>`;
  }

  return `<div class="sub brief-sub">
    <div class="brief-shell">
      <div class="brief-top">
        <div class="brief-top-inner">
          <div class="brief-head-row">
            <button type="button" class="brief-back" id="briefBack" data-brief-back>${SVG_BACK}<span>频道</span></button>
            <div class="brief-title-wrap">
              <h2>每日简报</h2>
              <span class="brief-stamp" id="briefStamp">${esc(stamp)}</span>
            </div>
          </div>
          ${datesBar}
        </div>
      </div>
      <main class="brief-main">${bodyHTML}</main>
    </div>
  </div>`;
}

function register(name, mountFn) {
  const root = typeof window !== 'undefined' ? window : globalThis;
  root.Rebang = root.Rebang || {};
  if (typeof root.Rebang.register === 'function') {
    root.Rebang.register(name, mountFn);
    return;
  }
  root.Rebang._queue = root.Rebang._queue || [];
  root.Rebang._queue.push([name, mountFn]);
}

function mount(el, ctx) {
  const dataBase = (ctx && ctx.dataBase) || 'data';
  const fetchFn = (ctx && ctx.fetch) || fetch;
  let index = null;
  let indexPromise = null;
  const docs = new Map();
  let selectedDate = null;
  let degradedState = false;
  let unavailableRequestedState = false;
  let idIndexMap = null;
  let loadSeq = 0;

  async function fetchJSON(relPath, fresh) {
    const sep = relPath.includes('?') ? '&' : '?';
    const url = `${dataBase}/${relPath}${fresh ? `${sep}t=${Date.now()}` : ''}`;
    const res = await fetchFn(url, fresh ? { cache: 'no-store' } : undefined);
    if (!res || !res.ok) return null;
    return res.json();
  }

  function renderEntry() {
    const slot = ctx && typeof ctx.entrySlot === 'function' ? ctx.entrySlot() : (typeof document !== 'undefined' && document.getElementById('briefEntrySlot'));
    if (!slot) return;
    const html = entryHTML(index);
    if (!html) {
      slot.innerHTML = '';
      slot.hidden = true;
      return;
    }
    slot.innerHTML = html;
    slot.hidden = false;
    const btn = slot.querySelector('[data-brief-open]');
    if (btn && !btn.dataset.briefBound) {
      btn.dataset.briefBound = '1';
      btn.addEventListener('click', () => {
        if (ctx && typeof ctx.openBrief === 'function') ctx.openBrief();
      });
    }
  }

  async function loadIndex(fresh = false) {
    if (!fresh && indexPromise) return indexPromise;
    const req = (async () => {
      try {
        const data = await fetchJSON('brief/index.json', fresh);
        index = validIndex(data) ? data : null;
      } catch (e) {
        index = null;
      }
      renderEntry();
      return index;
    })();
    indexPromise = req;
    return req;
  }

  async function loadDay(dateStr, fresh = false) {
    if (!dateStr) return null;
    if (!fresh && docs.has(dateStr)) return docs.get(dateStr);
    try {
      const data = await fetchJSON(`brief/${dateStr}.json`, fresh);
      const valid = validBriefDoc(data) ? data : null;
      if (valid) docs.set(dateStr, valid);
      return valid;
    } catch (e) {
      return null;
    }
  }

  function hasLocal(itemId) {
    if (ctx && typeof ctx.hasLocalItem === 'function' && ctx.hasLocalItem(itemId)) return true;
    if (idIndexMap && typeof idIndexMap === 'object') return Object.prototype.hasOwnProperty.call(idIndexMap, itemId);
    return true;
  }

  function paint(doc, opts = {}) {
    if (!el) return;
    el.innerHTML = briefHTML(index, doc, selectedDate, {
      degraded: degradedState,
      unavailableRequested: unavailableRequestedState,
      hasLocal,
      ...opts,
    });
  }

  async function open(requestedDate = null, opts = {}) {
    const seq = ++loadSeq;
    const fresh = Boolean(opts.fresh);
    if (!index || fresh) {
      paint(null, { loading: true });
      await loadIndex(fresh);
      if (seq !== loadSeq) return null;
    }
    const resolved = resolveDisplayDate(index, requestedDate);
    selectedDate = resolved.date;
    degradedState = resolved.degraded;
    unavailableRequestedState = resolved.unavailableRequested;

    if (!selectedDate) {
      paint(null, { loadError: false });
      return null;
    }

    if (!docs.has(selectedDate) || fresh) paint(null, { loading: true });
    const [doc, idxMap] = await Promise.all([
      loadDay(selectedDate, fresh),
      !idIndexMap && ctx && typeof ctx.getIdIndex === 'function' ? ctx.getIdIndex().catch(() => null) : Promise.resolve(idIndexMap),
    ]);
    if (seq !== loadSeq) return null;
    if (idxMap && typeof idxMap === 'object') idIndexMap = idxMap;
    paint(doc, { loadError: !doc });
    if (opts.updateHash && ctx && typeof ctx.setBriefDateHash === 'function') {
      const hashDate = selectedDate === index?.latest_date && !degradedState ? null : selectedDate;
      ctx.setBriefDateHash(hashDate);
    }
    const scroller = el && el.querySelector('.brief-sub');
    if (scroller) scroller.scrollTop = 0;
    return doc;
  }

  async function refresh(fresh = true) {
    docs.clear();
    idIndexMap = null;
    indexPromise = null;
    await loadIndex(fresh);
    if (el && el.classList && el.classList.contains('on')) {
      await open(selectedDate, { fresh: false });
    }
    return index;
  }

  if (el && el.addEventListener) {
    el.addEventListener('click', async (event) => {
      const back = event.target.closest('[data-brief-back]');
      if (back) {
        if (ctx && typeof ctx.leaveBrief === 'function') ctx.leaveBrief();
        return;
      }
      const chip = event.target.closest('[data-brief-date]');
      if (chip && !chip.disabled) {
        const nextDate = chip.getAttribute('data-brief-date');
        if (nextDate && nextDate !== selectedDate) {
          await open(nextDate, { updateHash: true });
        }
        return;
      }
      const jump = event.target.closest('[data-brief-jump]');
      if (jump) {
        const targetId = jump.getAttribute('data-brief-jump');
        const target = targetId && el.querySelector(`#${targetId}`);
        if (target && typeof target.scrollIntoView === 'function') {
          target.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
        return;
      }
      const card = event.target.closest('[data-brief-item]');
      if (card) {
        const itemId = card.getAttribute('data-brief-item');
        const fallbackUrl = card.getAttribute('data-brief-url') || '';
        const doc = selectedDate ? docs.get(selectedDate) : null;
        const listIds = allBriefItems(doc).map((x) => x.item_id);
        const openItemFn = ctx && ctx.openItem;
        let opened = false;
        if (typeof openItemFn === 'function') {
          opened = Boolean(await openItemFn(itemId, {
            list: listIds.length > 1 ? listIds : null,
            silentMissing: isSafeUrl(fallbackUrl),
          }));
        }
        if (!opened) {
          if (isSafeUrl(fallbackUrl)) {
            if (typeof window !== 'undefined' && typeof window.open === 'function') {
              window.open(fallbackUrl, '_blank', 'noopener,noreferrer');
            }
            if (ctx && typeof ctx.toast === 'function') {
              ctx.toast('已超过当前站内期次，为你打开原文链接。');
            }
          } else if (ctx && typeof ctx.toast === 'function') {
            ctx.toast('这条已经不在最近一次发布的数据里了。');
          }
        }
      }
    });
  }

  loadIndex(false);

  return {
    open,
    refresh,
    renderEntry,
    getIndex: () => index,
    getSelectedDate: () => selectedDate,
    get ready() { return indexPromise || Promise.resolve(null); },
  };
}

const api = {
  parseBriefHash,
  formatChipLabel,
  formatFullDate,
  formatShortDate,
  formatGenStamp,
  formatItemTime,
  isSafeUrl,
  resolveDisplayDate,
  validIndex,
  validBriefDoc,
  allBriefItems,
  entryHTML,
  briefHTML,
  mount,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = api;
}
if (typeof window !== 'undefined') {
  window.RebangBrief = api;
  register('brief', mount);
}
})();

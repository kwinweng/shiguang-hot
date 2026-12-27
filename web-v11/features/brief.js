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

/** 摘要卡大日期（DESIGN 第 5 节）：数黑体 44 日号 +「12 月 · 周二」+「06:00 生成 · 3 个主题 · 11 条」。
 *  「12 月」「周二」分开放进数黑体，中间的「·」用系统字，不在一个词里混排两种字体。生成时间取不到就不写第三行。 */
function overviewDateHTML(doc, topics, count) {
  const p = parseDateParts(doc && doc.date);
  if (!p) return `<p class="overview-date" id="ovDateLabel">${esc(formatFullDate(doc && doc.date))}</p>`;
  const bp = beijingParts(doc.generated_at);
  const meta = bp ? `<span class="ov-meta">${esc(`${bp.hm} 生成 · ${topics} 个主题 · ${count} 条`)}</span>` : '';
  return `<div class="overview-date" id="ovDateLabel"><span class="sr-only">${esc(formatFullDate(doc.date))}</span>
          <span class="ov-day sh" aria-hidden="true">${String(p.d).padStart(2, '0')}</span>
          <span class="ov-side"><span class="ov-month" aria-hidden="true"><span class="sh">${p.m} 月</span> · <span class="sh">${WEEK_SHORT[p.dow]}</span></span>${meta}</span>
        </div>`;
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
        <span class="brief-entry-cta">看上期</span>
      </div>
      <div class="brief-entry-body">
        <p class="brief-entry-lead">暂未生成今日简报，主站照常每小时更新；点此回看 ${esc(formatMonthDay(latest.date))} 简报及近 7 天归档。</p>
        <div class="brief-entry-meta"><span>最近一期：订阅博主 ${bloggerCount} 条</span><span class="sep">·</span><span>频道要闻 ${channelCount} 条</span></div>
      </div>
    </button>`;
  }

  return `<button type="button" class="brief-entry" id="briefEntry" data-brief-open aria-label="进入每日简报">
    <div class="brief-entry-top">
      <span class="brief-entry-kicker">
        <span class="brief-badge">每日简报</span>
        <span class="brief-entry-date">${esc(formatShortDate(latest.date))}</span>
      </span>
      <span class="brief-entry-cta">${readMins} 分钟读完</span>
    </div>
    <div class="brief-entry-body">
      <p class="brief-entry-lead">${esc(latest.short_lead || '')}</p>
      <div class="brief-entry-meta"><span>订阅博主 ${bloggerCount} 条</span><span class="sep">·</span><span>重点频道 ${channelCount} 条</span>${genTime ? `<span class="sep">·</span><span>${esc(genTime)}</span>` : ''}</div>
    </div>
  </button>`;
}

// 功能图标统一走 lib.js 的 icon()（内联 Lucide 线性图标）；浏览器里 lib.js 先加载，Node 测试里按路径引入
const IconLib = (typeof globalThis !== 'undefined' && globalThis.RebangLib) || (typeof require === 'function' ? require('../lib.js') : null);
const SVG_BACK = IconLib ? IconLib.icon('back') : '';
const SVG_CLOCK = IconLib ? IconLib.icon('history') : '';
const SVG_EXT = IconLib ? IconLib.icon('link') : '';
const SVG_ARROW_RIGHT = IconLib && typeof IconLib.icon === 'function' ? IconLib.icon('arrowRight', '', 'dg-arr') : '';

const BRIEF_TABS = ['daily'];
function normalizeBriefTab() {
  return 'daily';
}

function isPastBriefDate(index, selectedDate) {
  if (!index || !selectedDate || !index.latest_date) return false;
  return selectedDate !== index.latest_date;
}

function resolveQuickWatch() {
  if (typeof window !== 'undefined' && window.RebangQuickWatch) return window.RebangQuickWatch;
  if (typeof module !== 'undefined' && module.exports) {
    try { return require('./quick_watch.js'); } catch { return null; }
  }
  return null;
}

function fiveMinInnerHTML(fiveMinState, hasBriefContext) {
  const QW = resolveQuickWatch();
  if (!QW || typeof QW.desktopPackHTML !== 'function') {
    return '<div class="brief-empty" role="status" data-qw-empty><strong>我有 5 分钟暂不可用</strong></div>';
  }
  const st = fiveMinState && typeof fiveMinState === 'object'
    ? fiveMinState
    : { started: false, budget: 5, loading: false, loadFailed: false, hasBriefContext: Boolean(hasBriefContext), pack: null };
  return QW.desktopPackHTML(st, { arrowIcon: SVG_ARROW_RIGHT, standbyMode: true });
}

/** 头像和平台徽标用博主列表同一个组件；依次取本地原帖与 bloggers.json platforms[] 账号头像，还没加载到再退回首字头像 */
const Lib = () => (typeof module !== 'undefined' && module.exports ? require('../lib.js') : window.RebangLib);
function resolvedBloggerMeta(item, localItem, bloggerProfile) {
  const post = typeof localItem === 'function' ? localItem(item.item_id) : null;
  const b = (post && post.blogger) || {};
  const prof = typeof bloggerProfile === 'function' ? bloggerProfile(item) : null;
  return {
    avatar: b.avatar || (prof && prof.avatar) || null,
    display_name: b.display_name || (prof && prof.display_name) || item.author,
    platform: item.platform_id || b.platform || (prof && prof.platform) || '',
  };
}
function briefFaceHTML(item, localItem, bloggerProfile) {
  const meta = resolvedBloggerMeta(item, localItem, bloggerProfile);
  return Lib().bloggerFaceHTML({ name: meta.display_name || item.author, avatar: meta.avatar, platform: meta.platform });
}

function briefPlatformLabel(item) {
  const lib = Lib();
  const raw = String((item && item.platform) || '').trim();
  const pid = String((item && item.platform_id) || '').trim();
  if (lib && typeof lib.bloggerPlatformLabel === 'function') {
    return lib.bloggerPlatformLabel(pid || (raw.toLowerCase() === 'x' ? 'x' : ''), raw) || raw;
  }
  return raw.toLowerCase() === 'x' ? '推特' : raw;
}

function briefItemState(item, opts = {}) {
  const hasLocal = typeof opts.hasLocal === 'function' ? opts.hasLocal : () => true;
  const localItemFn = typeof opts.localItem === 'function' ? opts.localItem : null;
  const itemErrors = opts.itemErrors instanceof Set ? opts.itemErrors : null;
  const id = item && item.item_id;
  if (opts.indexFailed || (itemErrors && id && itemErrors.has(id))) return 'network_error';
  if (!hasLocal(id)) return 'off_shelf';
  const lib = Lib();
  const local = localItemFn ? localItemFn(id) : null;
  const preview = Boolean(
    (local && lib && typeof lib.isPreviewOnlyPost === 'function' && lib.isPreviewOnlyPost(local))
    || (lib && typeof lib.isPreviewBlog === 'function' && lib.isPreviewBlog({
      kind: item.source_type === 'channel' ? 'news' : 'post',
      source_id: id ? String(id).split(':')[0] : '',
      platform: item.platform_id || (item.platform === '博客' ? 'blog' : ''),
    }))
  );
  return preview ? 'preview_only' : 'in_site';
}

function briefStateHintHTML(item, state) {
  const safe = isSafeUrl(item && item.url);
  if (state === 'network_error') {
    return '<span class="brief-action-hint is-error" data-brief-state="network_error"><span>暂时没连上 · 重试</span></span>';
  }
  if (state === 'off_shelf') {
    if (!safe) return '<span class="brief-action-hint is-off-shelf" data-brief-state="off_shelf"><span>本期已下架</span></span>';
    return `<span class="brief-action-hint is-off-shelf" data-brief-state="off_shelf"><span>本期已下架 · 打开原文</span>${SVG_EXT}</span>`;
  }
  if (state === 'preview_only') {
    return `<span class="brief-action-hint is-preview" data-brief-state="preview_only"><span>仅预览 · 去原文</span>${safe ? SVG_EXT : ''}</span>`;
  }
  return '<span class="brief-action-hint is-in-site" data-brief-state="in_site"><span>站内读</span></span>';
}

function briefHTML(index, doc, selectedDate, opts = {}) {
  const today = (index && index.today) || '';
  const days = (index && Array.isArray(index.dates) ? index.dates : []);
  const degraded = Boolean(opts.degraded);
  const unavailableRequested = Boolean(opts.unavailableRequested);
  const loading = Boolean(opts.loading);
  const loadError = Boolean(opts.loadError);
  const pastDate = isPastBriefDate(index, selectedDate);
  const showFiveMin = !pastDate;

  const datesBar = days.length ? `<div class="dates hot-dates" id="briefDates" role="tablist" aria-label="最近 7 天简报日期">${days.map((d) => {
    const on = d.date === selectedDate;
    const chipText = formatChipLabel(d.date, today);
    const label = d.has_data ? chipText : `${chipText} · 无`;
    const dot = d.date === today && d.has_data ? '<span class="dot" aria-hidden="true"></span>' : '';
    return `<button type="button" role="tab" class="chip${on ? ' on' : ''}${!d.has_data ? ' empty' : ''}" data-brief-date="${esc(d.date)}"${!d.has_data ? ' disabled' : ''} aria-selected="${on}">${dot}${esc(label)}</button>`;
  }).join('')}</div>` : '';

  let dailyBodyHTML = '';
  if (loading) {
    dailyBodyHTML = '<p class="muted" role="status" data-brief-loading>正在加载每日简报…</p>';
  } else if (loadError || !validBriefDoc(doc)) {
    dailyBodyHTML = `<div class="brief-empty" role="status" data-brief-empty>
      <strong>暂时没有可展示的每日简报</strong>
      <p>主站频道与博主流照常每小时更新不受影响，稍后可再来看看。</p>
      <button type="button" class="brief-foot-btn" data-brief-back>返回频道</button>
    </div>`;
  } else {
    // 没有条目的主题不渲染，免得留下一张空卡
    const groups = doc.groups.filter((g) => g && Array.isArray(g.items) && g.items.length);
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
      ...groups.map((g) => `<button type="button" class="topic-jump" data-brief-jump="brief-topic-${esc(g.id)}">${esc(g.name)} <span>${g.items.length}</span></button>`),
      ...(channelCount ? [`<button type="button" class="topic-jump is-channel" data-brief-jump="briefChannelAnchor">频道要闻 <span>${channelCount}</span></button>`] : []),
    ].join('');

    const groupsHTML = groups.map((g) => `
      <section class="topic-section" id="brief-topic-${esc(g.id)}">
        <div class="topic-bar">
          <h3>${esc(g.name)}</h3>
          <span class="cnt">${g.items.length}</span>
          <span class="rule" aria-hidden="true"></span>
        </div>
        <div class="brief-cards">
          ${g.items.map((item) => {
            const state = briefItemState(item, opts);
            const tLabel = formatItemTime(item.published_at, doc.date);
            const stateHint = briefStateHintHTML(item, state);
            return `<button type="button" class="brief-card" data-brief-item="${esc(item.item_id)}" data-item-id="${esc(item.item_id)}" data-item-state="${esc(state)}"${isSafeUrl(item.url) ? ` data-brief-url="${esc(item.url)}"` : ''}>
              <div class="brief-who">
                <div class="brief-author">
                  ${briefFaceHTML(item, opts.localItem, opts.bloggerProfile)}
                  <span class="author-name">${esc(resolvedBloggerMeta(item, opts.localItem, opts.bloggerProfile).display_name || item.author)}</span>
                  <span class="bl-platform">${esc(briefPlatformLabel(item))}</span>
                  ${tLabel ? `<span class="brief-time">${esc(tLabel)}</span>` : ''}
                </div>
                ${stateHint}
              </div>
              <h4 class="brief-item-title">${esc(item.title_zh)}</h4>
              <p class="brief-item-sum">${esc(item.summary_zh)}</p>
            </button>`;
          }).join('')}
        </div>
      </section>`).join('');

    const channelSection = channelCount ? `
      <div class="tier-head" id="briefChannelAnchor">
        <span class="tier-title">频道要闻</span>
      </div>
      <section class="channel-list" id="briefChannelList" aria-label="频道要闻">
        ${doc.channels.map((ch) => {
          const state = briefItemState(ch, opts);
          const tLabel = formatItemTime(ch.published_at, doc.date);
          const srcLabel = [ch.source_name || ch.author, tLabel].filter(Boolean).join(' · ');
          const stateHint = briefStateHintHTML(ch, state);
          return `<button type="button" class="channel-row" data-brief-item="${esc(ch.item_id)}" data-item-id="${esc(ch.item_id)}" data-item-state="${esc(state)}"${isSafeUrl(ch.url) ? ` data-brief-url="${esc(ch.url)}"` : ''}>
            <span class="channel-meta">
              <span class="ch-tag">${esc(ch.channel || ch.platform)}</span>
              <span class="channel-src">${esc(srcLabel)}</span>
              ${stateHint}
            </span>
            <span class="channel-title">${esc(ch.title_zh)}</span>
            <span class="channel-sum">${esc(ch.summary_zh)}</span>
          </button>`;
        }).join('')}
      </section>` : '';

    dailyBodyHTML = `
      ${degradedBanner}
      <section class="overview-card" aria-label="总览">
        ${overviewDateHTML(doc, groups.length, groups.reduce((n, g) => n + g.items.length, 0) + channelCount)}
        <p class="overview-body" id="ovText">${esc(doc.overview)}</p>
        ${topicJumps ? `<div class="overview-topics" id="ovTopics">${topicJumps}</div>` : ''}
      </section>
      ${groups.length ? `<div class="tier-head">
        <span class="tier-title">订阅博主精选</span>
      </div>
      <div class="brief-groups" id="briefGroups">${groupsHTML}</div>` : ''}
      ${channelSection}`;
  }

  const fiveSectionHTML = showFiveMin ? `
      <section class="brief-five-section" id="briefFiveSection" aria-label="我有 5 分钟">
        <div class="brief-five-head">
          <h2 class="brief-five-title">我有 5 分钟</h2>
          <span class="brief-five-sub">按当前在架未读挑选</span>
        </div>
        <div class="brief-five-panel" id="briefFivePanel" data-qw-host>${fiveMinInnerHTML(opts.fiveMinState, validBriefDoc(doc))}</div>
      </section>` : '';

  const footHTML = validBriefDoc(doc) && !loading && !loadError ? `
      <footer class="brief-foot">
        <span>每天早上更新，可回看最近 7 天</span>
        <button type="button" class="brief-foot-btn" id="briefBackToChannels" data-brief-back>返回频道</button>
      </footer>` : '';

  const showLearnEntry = Boolean(opts.showLearnEntry);
  const learnEntryBarHTML = showLearnEntry
    ? '<div class="brief-learn-bar" id="briefLearnBar"><button type="button" class="brief-learn-btn" id="briefLearnEntry" data-brief-open-learn>本周 AI 与开发学习地图 →</button></div>'
    : '';

  return `<div class="sub brief-sub" data-brief-layout="merged"${pastDate ? ' data-brief-past="1"' : ''}>
    <div class="brief-shell">
      <div class="brief-top">
        <div class="brief-top-inner">
          <div class="brief-head-row">
            <button type="button" class="brief-back" id="briefBack" data-brief-back aria-label="返回频道">${SVG_BACK}</button>
            <h1 class="brief-page-title">每日简报</h1>
            <div class="brief-head-acts">
              <span class="brief-top-meta">每天 06:00 生成 · 保留近 7 天</span>
              ${showFiveMin ? '<button type="button" class="brief-jump-five" id="briefJumpFive" data-brief-jump="briefFiveSection">5 分钟读什么 ↓</button>' : ''}
            </div>
          </div>
          ${datesBar}
        </div>
      </div>
      <main class="brief-main">
        ${learnEntryBarHTML}
        <section class="brief-daily-section" id="briefDailySection" aria-label="每日简报">${dailyBodyHTML}</section>
        ${fiveSectionHTML}
        ${footHTML}
      </main>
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
  let dayLoading = false;
  let dayLoadError = false;
  let currentDayPromise = null;
  let idIndexMap = null;
  let idIndexFailed = false;
  const itemErrors = new Set();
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

  function currentFiveMinData() {
    if (ctx && typeof ctx.getFiveMinState === 'function') return ctx.getFiveMinState();
    return { started: false, budget: 5, loading: false, loadFailed: false, hasBriefContext: Boolean(selectedDate && docs.get(selectedDate)), pack: null };
  }

  function getBriefContext() {
    const doc = selectedDate ? (docs.get(selectedDate) || null) : null;
    return {
      date: selectedDate,
      doc,
      loading: Boolean(dayLoading),
      loadError: Boolean(dayLoadError),
      isPastDate: isPastBriefDate(index, selectedDate),
    };
  }

  function canShowLearnEntry() {
    return Boolean(ctx && typeof ctx.canShowLearnEntry === 'function' && ctx.canShowLearnEntry());
  }

  function paint(doc, opts = {}) {
    if (!el) return;
    const pastDate = isPastBriefDate(index, selectedDate);
    el.innerHTML = briefHTML(index, doc, selectedDate, {
      degraded: degradedState,
      unavailableRequested: unavailableRequestedState,
      hasLocal,
      indexFailed: idIndexFailed,
      itemErrors,
      localItem: ctx && ctx.localItem,
      bloggerProfile: ctx && ctx.bloggerProfile,
      fiveMinState: !pastDate ? currentFiveMinData() : null,
      showLearnEntry: canShowLearnEntry(),
      ...opts,
    });
    if (doc) fillFaces(doc);
  }

  function syncLearnEntry(visible) {
    if (!el || !el.querySelector) return;
    const show = visible !== undefined ? Boolean(visible) : canShowLearnEntry();
    const existing = el.querySelector('#briefLearnBar');
    if (!show) {
      if (existing && typeof existing.remove === 'function') existing.remove();
      return;
    }
    if (existing) return;
    const main = el.querySelector('.brief-main');
    if (!main || typeof document === 'undefined' || !document.createElement) return;
    const bar = document.createElement('div');
    bar.className = 'brief-learn-bar';
    bar.id = 'briefLearnBar';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'brief-learn-btn';
    btn.id = 'briefLearnEntry';
    btn.setAttribute('data-brief-open-learn', '');
    btn.textContent = '本周 AI 与开发学习地图 →';
    bar.appendChild(btn);
    main.insertBefore(bar, main.firstChild);
  }

  function syncSubViews() {
    if (!el || !el.querySelector || !el.querySelector('.brief-sub')) return;
    if (isPastBriefDate(index, selectedDate)) return;
    const panel = el.querySelector('#briefFivePanel');
    const doc = selectedDate ? (docs.get(selectedDate) || null) : null;
    if (panel) {
      const active = typeof document !== 'undefined' ? document.activeElement : null;
      const inPanel = Boolean(active && panel.contains && panel.contains(active));
      const refocusBudget = inPanel && active.dataset && active.dataset.qwBudget ? active.dataset.qwBudget : null;
      const refocusItemId = inPanel && active.dataset && active.dataset.qwItemId ? active.dataset.qwItemId : null;
      const refocusAttr = inPanel && !refocusBudget && !refocusItemId
        ? (active.hasAttribute && active.hasAttribute('data-qw-shuffle') ? '[data-qw-shuffle]'
          : active.hasAttribute && active.hasAttribute('data-qw-start') ? '[data-qw-start]'
          : null)
        : null;
      panel.innerHTML = fiveMinInnerHTML(currentFiveMinData(), validBriefDoc(doc));
      if (inPanel && panel.querySelector) {
        let nextFocus = null;
        if (refocusBudget) nextFocus = panel.querySelector(`[data-qw-budget="${refocusBudget === '10' ? '10' : '5'}"]`);
        else if (refocusItemId && panel.querySelectorAll) {
          nextFocus = Array.from(panel.querySelectorAll('[data-qw-item-id]')).find((n) => n.dataset && n.dataset.qwItemId === refocusItemId) || null;
        } else if (refocusAttr) {
          nextFocus = panel.querySelector(refocusAttr);
        }
        if (nextFocus && typeof nextFocus.focus === 'function') nextFocus.focus({ preventScroll: true });
      }
      return;
    }
    const prevSub = el.querySelector('.brief-sub');
    const prevTop = prevSub ? prevSub.scrollTop : 0;
    paint(doc, { loading: dayLoading, loadError: dayLoadError });
    const nextSub = el.querySelector('.brief-sub');
    if (nextSub && prevTop > 0) nextSub.scrollTop = prevTop;
  }

  function scrollToAnchor(targetId) {
    const target = targetId && el && el.querySelector ? el.querySelector(`#${targetId}`) : null;
    const sub = el && el.querySelector ? el.querySelector('.brief-sub') : null;
    const bar = el && el.querySelector ? el.querySelector('.brief-top') : null;
    if (target && sub && bar) {
      const top = sub.scrollTop + target.getBoundingClientRect().top - bar.getBoundingClientRect().bottom - 10;
      sub.scrollTo({ behavior: 'smooth', top: Math.max(0, Math.min(top, sub.scrollHeight - sub.clientHeight)) });
    }
  }

  function setSubTab(nextTab) {
    // 兼容历史调用：旧 'round' / 'five' 状态优雅回退到合页每日简报，不触发索引加载
    if (nextTab === 'five') scrollToAnchor('briefFiveSection');
  }

  /** 博主数据还没加载时，后台取一次 bloggers.json，回来从 platforms[] 或本地原帖补全头像，不重画整页 */
  async function fillFaces(doc) {
    if (!ctx || typeof ctx.loadBloggers !== 'function') return;
    if (typeof ctx.localItem !== 'function' && typeof ctx.bloggerProfile !== 'function') return;
    const items = doc.groups.flatMap((g) => (g && Array.isArray(g.items) ? g.items : []));
    const hasAvatar = (it) => Boolean(resolvedBloggerMeta(it, ctx.localItem, ctx.bloggerProfile).avatar);
    if (!items.some((it) => !hasAvatar(it))) return;
    try { await ctx.loadBloggers(); } catch (e) { return; }
    const byId = new Map(items.map((it) => [it.item_id, it]));
    el.querySelectorAll('.brief-card').forEach((card) => {
      const item = byId.get(card.dataset.itemId);
      const face = card.querySelector('.av-wrap');
      const meta = item ? resolvedBloggerMeta(item, ctx.localItem, ctx.bloggerProfile) : null;
      if (item && face && meta && meta.avatar) {
        face.outerHTML = briefFaceHTML(item, ctx.localItem, ctx.bloggerProfile);
      }
      const nameEl = card.querySelector('.author-name');
      if (item && nameEl && meta && meta.display_name && meta.display_name !== nameEl.textContent) {
        nameEl.textContent = meta.display_name;
      }
    });
  }

  let pendingRestore = null;
  function restore(snapshot) {
    if (!snapshot || !el.classList.contains('on')) return;
    const sub = el.querySelector('.brief-sub');
    if (snapshot.section === 'five' || snapshot.tab === 'five') {
      if (snapshot.date && selectedDate && snapshot.date !== selectedDate) return;
      syncSubViews();
      const nextSub = el.querySelector('.brief-sub');
      if (!nextSub) return;
      const card = snapshot.id
        ? Array.from(nextSub.querySelectorAll('[data-qw-item-id]')).find((node) => node.dataset.qwItemId === snapshot.id)
        : null;
      const top = card && typeof snapshot.y === 'number'
        ? nextSub.scrollTop + card.getBoundingClientRect().top - nextSub.getBoundingClientRect().top - snapshot.y
        : (typeof snapshot.top === 'number' ? snapshot.top : 0);
      nextSub.scrollTop = Math.max(0, Math.min(top, Math.max(0, nextSub.scrollHeight - nextSub.clientHeight)));
      if (card && typeof card.focus === 'function') card.focus({ preventScroll: true });
      return;
    }
    // 兼容旧 'round' 快照：优雅回退到当前每日简报滚动位置
    if (snapshot.tab === 'round') {
      if (sub && typeof snapshot.top === 'number') {
        sub.scrollTop = Math.max(0, Math.min(snapshot.top, Math.max(0, sub.scrollHeight - sub.clientHeight)));
      }
      return;
    }
    if (snapshot.date !== selectedDate) return;
    if (!sub || el.querySelector('[data-brief-loading]') || !docs.has(selectedDate)) {
      pendingRestore = snapshot;
      if (!sub) open(snapshot.date);
      return;
    }
    const card = Array.from(sub.querySelectorAll('[data-brief-item]'))
      .find((node) => node.dataset.briefItem === snapshot.id);
    const top = card ? sub.scrollTop + card.getBoundingClientRect().top - sub.getBoundingClientRect().top - snapshot.y : snapshot.top;
    sub.scrollTop = Math.max(0, Math.min(top, Math.max(0, sub.scrollHeight - sub.clientHeight)));
    if (card && typeof card.focus === 'function') card.focus({ preventScroll: true });
  }

  async function open(requestedDate = null, opts = {}) {
    const seq = ++loadSeq;
    if (!requestedDate || requestedDate !== selectedDate || opts.updateHash) pendingRestore = null;
    const fresh = Boolean(opts.fresh);
    if (!index || fresh) {
      dayLoading = true;
      dayLoadError = false;
      paint(null, { loading: true });
      await loadIndex(fresh);
      if (seq !== loadSeq) return null;
    }
    const resolved = resolveDisplayDate(index, requestedDate);
    selectedDate = resolved.date;
    degradedState = resolved.degraded;
    unavailableRequestedState = resolved.unavailableRequested;

    if (!selectedDate) {
      dayLoading = false;
      dayLoadError = false;
      currentDayPromise = null;
      paint(null, { loadError: false });
      return null;
    }

    dayLoading = !docs.has(selectedDate) || fresh;
    dayLoadError = false;
    if (dayLoading) paint(null, { loading: true });
    let idxFailed = false;
    const dayReq = loadDay(selectedDate, fresh);
    currentDayPromise = dayReq;
    const [doc, idxMap] = await Promise.all([
      dayReq,
      !idIndexMap && ctx && typeof ctx.getIdIndex === 'function'
        ? ctx.getIdIndex().then((res) => {
            if (!res || typeof res !== 'object') { idxFailed = true; return null; }
            return res;
          }).catch(() => { idxFailed = true; return null; })
        : Promise.resolve(idIndexMap),
    ]);
    if (seq !== loadSeq) return null;
    if (currentDayPromise === dayReq) currentDayPromise = null;
    dayLoading = false;
    dayLoadError = !doc;
    if (idxMap && typeof idxMap === 'object') {
      idIndexMap = idxMap;
      idIndexFailed = false;
      itemErrors.clear();
    } else if (idxFailed) {
      idIndexFailed = true;
    }
    paint(doc, { loadError: !doc });
    if (opts.updateHash && ctx && typeof ctx.setBriefDateHash === 'function') {
      const hashDate = selectedDate === index?.latest_date && !degradedState ? null : selectedDate;
      ctx.setBriefDateHash(hashDate);
    }
    const scroller = el && el.querySelector('.brief-sub');
    const snapshot = pendingRestore;
    pendingRestore = null;
    if (doc && snapshot?.date === selectedDate) restore(snapshot);
    else if (scroller) scroller.scrollTop = 0;
    return doc;
  }

  async function refresh(fresh = true) {
    docs.clear();
    idIndexMap = null;
    idIndexFailed = false;
    itemErrors.clear();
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
        scrollToAnchor(targetId);
        return;
      }
      const openLearnBtn = event.target.closest('[data-brief-open-learn]');
      if (openLearnBtn) {
        if (ctx && typeof ctx.openLearn === 'function') ctx.openLearn({ fromBrief: true });
        return;
      }
      const qwTrigger = event.target.closest('[data-qw-start], [data-qw-budget], [data-qw-shuffle], [data-qw-retry], [data-qw-item-id]');
      if (qwTrigger) {
        if (ctx && typeof ctx.handleFiveMinAction === 'function') {
          if (qwTrigger.hasAttribute && qwTrigger.hasAttribute('data-qw-start') && currentDayPromise) {
            try { await currentDayPromise; } catch (e) { /* dayLoadError 兜底 */ }
          }
          const itemBtn = event.target.closest('[data-qw-item-id]');
          const sub = el.querySelector('.brief-sub');
          const briefCard = itemBtn && sub ? {
            section: 'five',
            date: selectedDate,
            id: itemBtn.getAttribute('data-qw-item-id'),
            top: sub.scrollTop,
            y: itemBtn.getBoundingClientRect().top - sub.getBoundingClientRect().top,
          } : (itemBtn ? { section: 'five', date: selectedDate, id: itemBtn.getAttribute('data-qw-item-id'), top: 0, y: 0 } : null);
          await ctx.handleFiveMinAction(event, { briefCard });
        }
        return;
      }
      const card = event.target.closest('[data-brief-item]');
      if (card) {
        const itemId = card.getAttribute('data-brief-item');
        const fallbackUrl = card.getAttribute('data-brief-url') || '';
        const doc = selectedDate ? docs.get(selectedDate) : null;
        if (idIndexFailed && ctx && typeof ctx.getIdIndex === 'function') {
          try {
            const retried = await ctx.getIdIndex();
            if (retried && typeof retried === 'object') {
              idIndexMap = retried;
              idIndexFailed = false;
              itemErrors.clear();
              if (doc) paint(doc);
            } else {
              if (ctx && typeof ctx.toast === 'function') ctx.toast('暂时没连上 · 重试');
              return;
            }
          } catch (e) {
            if (ctx && typeof ctx.toast === 'function') ctx.toast('暂时没连上 · 重试');
            return;
          }
        }
        const listIds = allBriefItems(doc).map((x) => x.item_id);
        const openItemFn = ctx && ctx.openItem;
        let result = false;
        if (typeof openItemFn === 'function') {
          const sub = el.querySelector('.brief-sub');
          const briefCard = sub && selectedDate ? {
            date: selectedDate, id: itemId, top: sub.scrollTop,
            y: card.getBoundingClientRect().top - sub.getBoundingClientRect().top,
          } : null;
          try {
            result = await openItemFn(itemId, {
              briefCard,
              list: listIds.length > 1 ? listIds : null,
              silentMissing: isSafeUrl(fallbackUrl),
              detailed: true,
            });
          } catch (e) {
            result = { ok: false, state: 'network_error' };
          }
        }
        const isObj = result && typeof result === 'object';
        const opened = isObj ? Boolean(result.ok) : Boolean(result);
        const state = isObj ? result.state : (opened ? 'in_site' : 'off_shelf');
        if (opened) {
          if (itemErrors.delete(itemId) && doc) paint(doc);
          return;
        }
        if (state === 'network_error') {
          itemErrors.add(itemId);
          if (doc) paint(doc);
          if (ctx && typeof ctx.toast === 'function') ctx.toast('暂时没连上 · 重试');
          return;
        }
        if (isSafeUrl(fallbackUrl)) {
          if (typeof window !== 'undefined' && typeof window.open === 'function') {
            window.open(fallbackUrl, '_blank', 'noopener,noreferrer');
          }
          if (ctx && typeof ctx.toast === 'function') {
            ctx.toast('本期已下架 · 打开原文');
          }
        } else if (ctx && typeof ctx.toast === 'function') {
          ctx.toast('本期已下架');
        }
      }
    });
  }

  loadIndex(false);

  return {
    open,
    refresh,
    renderEntry,
    syncSubViews,
    syncLearnEntry,
    setSubTab,
    getSubTab: () => 'daily',
    getCurrentDoc: () => (selectedDate ? docs.get(selectedDate) || null : null),
    getBriefContext,
    waitCurrentDoc: () => currentDayPromise || Promise.resolve(selectedDate ? docs.get(selectedDate) || null : null),
    getIndex: () => index,
    restore,
    getSelectedDate: () => selectedDate,
    get ready() { return indexPromise || Promise.resolve(null); },
  };
}

const api = {
  BRIEF_TABS,
  normalizeBriefTab,
  isPastBriefDate,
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
  briefItemState,
  briefStateHintHTML,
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

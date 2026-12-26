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

const BRIEF_TABS = ['daily', 'round', 'five'];
function normalizeBriefTab(tab) {
  return tab === 'round' || tab === 'five' ? tab : 'daily';
}

function resolveRoundGuide() {
  if (typeof window !== 'undefined' && window.RebangRoundGuide) return window.RebangRoundGuide;
  if (typeof module !== 'undefined' && module.exports) {
    try { return require('./round_guide.js'); } catch { return null; }
  }
  return null;
}

function resolveQuickWatch() {
  if (typeof window !== 'undefined' && window.RebangQuickWatch) return window.RebangQuickWatch;
  if (typeof module !== 'undefined' && module.exports) {
    try { return require('./quick_watch.js'); } catch { return null; }
  }
  return null;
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
  const activeTab = normalizeBriefTab(opts.activeTab);
  const today = (index && index.today) || '';
  const days = (index && Array.isArray(index.dates) ? index.dates : []);
  const degraded = Boolean(opts.degraded);
  const unavailableRequested = Boolean(opts.unavailableRequested);
  const loading = Boolean(opts.loading);
  const loadError = Boolean(opts.loadError);
  const RG = resolveRoundGuide();
  const QW = resolveQuickWatch();

  let roundBadge = '';
  if (RG && opts.roundDoc && Array.isArray(opts.roundDoc.items)) {
    const prog = RG.roundProgress(opts.roundDoc, opts.roundReadSet, { localItem: opts.localItem });
    if (prog.total > 0) {
      roundBadge = `<span class="brief-tab-cnt" id="briefRoundTabCnt">${prog.readCount}/${prog.total}</span>`;
    }
  }

  const datesBar = activeTab === 'daily' && days.length ? `<div class="dates hot-dates" id="briefDates" role="tablist" aria-label="最近 7 天简报日期">${days.map((d) => {
    const on = d.date === selectedDate;
    const chipText = formatChipLabel(d.date, today);
    const label = d.has_data ? chipText : `${chipText} · 无`;
    const dot = d.date === today && d.has_data ? '<span class="dot" aria-hidden="true"></span>' : '';
    return `<button type="button" role="tab" class="chip${on ? ' on' : ''}${!d.has_data ? ' empty' : ''}" data-brief-date="${esc(d.date)}"${!d.has_data ? ' disabled' : ''} aria-selected="${on}">${dot}${esc(label)}</button>`;
  }).join('')}</div>` : '';


  let bodyHTML = '';
  if (activeTab === 'round') {
    bodyHTML = RG && typeof RG.briefPanelHTML === 'function'
      ? RG.briefPanelHTML(opts.roundDoc, opts.roundReadSet, {
          arrowIcon: SVG_ARROW_RIGHT,
          fmtWhen: opts.fmtRoundWhen,
          localItem: opts.localItem,
        })
      : '<div class="brief-empty" role="status" data-round-empty><strong>本轮导读暂不可用</strong></div>';
  } else if (activeTab === 'five') {
    const fiveInner = QW && typeof QW.desktopPackHTML === 'function'
      ? QW.desktopPackHTML(opts.fiveMinState || { budget: 5, loading: false, loadFailed: false, pack: null }, { arrowIcon: SVG_ARROW_RIGHT })
      : '<div class="brief-empty" role="status" data-qw-empty><strong>我有 5 分钟暂不可用</strong></div>';
    bodyHTML = `<section class="brief-five-panel" id="briefFivePanel" data-qw-host aria-label="我有 5 分钟">${fiveInner}</section>`;
  } else if (loading) {
    bodyHTML = '<p class="muted" role="status" data-brief-loading>正在加载每日简报…</p>';
  } else if (loadError || !validBriefDoc(doc)) {
    bodyHTML = `<div class="brief-empty" role="status" data-brief-empty>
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

    bodyHTML = `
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
      ${channelSection}
      <footer class="brief-foot">
        <span>每天早上更新，可回看最近 7 天</span>
        <button type="button" class="brief-foot-btn" id="briefBackToChannels" data-brief-back>返回频道</button>
      </footer>`;
  }

  return `<div class="sub brief-sub" data-brief-active-tab="${esc(activeTab)}">
    <div class="brief-shell">
      <div class="brief-top">
        <div class="brief-top-inner">
          <div class="brief-head-row">
            <button type="button" class="brief-back" id="briefBack" data-brief-back aria-label="返回频道">${SVG_BACK}</button>
            <div class="brief-sub-tabs" id="briefSubTabs" role="tablist" aria-label="简报视图切换">
              <button type="button" class="brief-stab${activeTab === 'daily' ? ' active' : ''}" data-brief-tab="daily" role="tab" aria-selected="${activeTab === 'daily'}">每日简报</button>
              <button type="button" class="brief-stab${activeTab === 'round' ? ' active' : ''}" data-brief-tab="round" role="tab" aria-selected="${activeTab === 'round'}">本轮导读${roundBadge}</button>
              <button type="button" class="brief-stab${activeTab === 'five' ? ' active' : ''}" data-brief-tab="five" role="tab" aria-selected="${activeTab === 'five'}">我有 5 分钟</button>
            </div>
            ${activeTab === 'daily' ? '<span class="brief-top-meta">每天 06:00 生成 · 保留近 7 天</span>' : ''}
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
  let activeSubTab = 'daily';
  let degradedState = false;
  let unavailableRequestedState = false;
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

  function currentRoundData() {
    const rawDoc = ctx && typeof ctx.getRoundDoc === 'function' ? ctx.getRoundDoc() : null;
    const valid = !rawDoc ? null : (
      ctx && typeof ctx.isValidRoundDoc === 'function'
        ? (ctx.isValidRoundDoc(rawDoc) ? rawDoc : null)
        : rawDoc
    );
    const readSet = valid && ctx && typeof ctx.getRoundReadSet === 'function'
      ? ctx.getRoundReadSet()
      : new Set();
    return { roundDoc: valid, roundReadSet: readSet };
  }

  function currentFiveMinData() {
    if (ctx && typeof ctx.getFiveMinState === 'function') return ctx.getFiveMinState();
    return { budget: 5, loading: false, loadFailed: false, pack: null };
  }

  function paint(doc, opts = {}) {
    if (!el) return;
    const { roundDoc, roundReadSet } = currentRoundData();
    const fmtRoundWhen = ctx && typeof ctx.fmtItemWhen === 'function'
      ? (published_at, time_kind) => ctx.fmtItemWhen({ published_at, time_kind })
      : null;
    el.innerHTML = briefHTML(index, doc, selectedDate, {
      activeTab: activeSubTab,
      degraded: degradedState,
      unavailableRequested: unavailableRequestedState,
      hasLocal,
      indexFailed: idIndexFailed,
      itemErrors,
      localItem: ctx && ctx.localItem,
      bloggerProfile: ctx && ctx.bloggerProfile,
      roundDoc,
      roundReadSet,
      fmtRoundWhen,
      fiveMinState: activeSubTab === 'five' ? currentFiveMinData() : null,
      ...opts,
    });
    if (activeSubTab === 'daily' && doc) fillFaces(doc);
  }

  function syncSubViews() {
    if (!el || !el.querySelector || !el.querySelector('.brief-sub')) return;
    const prevSub = el.querySelector('.brief-sub');
    const prevTop = prevSub ? prevSub.scrollTop : 0;
    const doc = selectedDate ? docs.get(selectedDate) : null;
    const wasLoading = Boolean(el.querySelector('[data-brief-loading]'));
    paint(doc, { loading: activeSubTab === 'daily' && wasLoading, loadError: activeSubTab === 'daily' && !wasLoading && Boolean(selectedDate && !doc) });
    const nextSub = el.querySelector('.brief-sub');
    if (nextSub && prevTop > 0) nextSub.scrollTop = prevTop;
  }

  function setSubTab(nextTab) {
    const target = normalizeBriefTab(nextTab);
    const changed = target !== activeSubTab;
    activeSubTab = target;
    if (activeSubTab === 'five' && ctx && typeof ctx.ensureFiveMinIndex === 'function') {
      ctx.ensureFiveMinIndex(false);
    }
    if (activeSubTab === 'daily') {
      const doc = selectedDate ? docs.get(selectedDate) : null;
      if (!doc && (!index || selectedDate)) {
        open(selectedDate, { keepSubTab: true });
        return;
      }
      paint(doc, { loadError: false });
    } else {
      paint(selectedDate ? docs.get(selectedDate) : null);
    }
    if (changed) {
      const sub = el && el.querySelector ? el.querySelector('.brief-sub') : null;
      if (sub) sub.scrollTop = 0;
    }
  }

  /** 博主数据还没加载时，后台取一次 bloggers.json，回来从 platforms[] 或本地原帖补全头像，不重画整页 */
  async function fillFaces(doc) {
    if (!ctx || typeof ctx.loadBloggers !== 'function') return;
    if (typeof ctx.localItem !== 'function' && typeof ctx.bloggerProfile !== 'function') return;
    const items = doc.groups.flatMap((g) => (g && Array.isArray(g.items) ? g.items : []));
    const hasAvatar = (it) => Boolean(resolvedBloggerMeta(it, ctx.localItem, ctx.bloggerProfile).avatar);
    if (!items.some((it) => !hasAvatar(it))) return;
    try { await ctx.loadBloggers(); } catch (e) { return; }
    if (activeSubTab !== 'daily') return;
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
    if (snapshot.tab === 'round' || snapshot.tab === 'five') {
      if (activeSubTab !== snapshot.tab) {
        activeSubTab = snapshot.tab;
        paint(selectedDate ? docs.get(selectedDate) : null);
      } else {
        syncSubViews();
      }
      const sub = el.querySelector('.brief-sub');
      if (!sub) return;
      const sel = snapshot.tab === 'round' ? '[data-round-id]' : '[data-qw-item-id]';
      const attr = snapshot.tab === 'round' ? 'roundId' : 'qwItemId';
      const card = snapshot.id
        ? Array.from(sub.querySelectorAll(sel)).find((node) => node.dataset[attr] === snapshot.id)
        : null;
      const top = card && typeof snapshot.y === 'number'
        ? sub.scrollTop + card.getBoundingClientRect().top - sub.getBoundingClientRect().top - snapshot.y
        : (typeof snapshot.top === 'number' ? snapshot.top : 0);
      sub.scrollTop = Math.max(0, Math.min(top, Math.max(0, sub.scrollHeight - sub.clientHeight)));
      return;
    }
    if (snapshot.date !== selectedDate) return;
    if (activeSubTab !== 'daily') {
      activeSubTab = 'daily';
      paint(docs.get(selectedDate) || null);
    }
    const sub = el.querySelector('.brief-sub');
    if (!sub || el.querySelector('[data-brief-loading]') || !docs.has(selectedDate)) {
      pendingRestore = snapshot;
      if (!sub) open(snapshot.date);
      return;
    }
    const card = Array.from(sub.querySelectorAll('[data-brief-item]'))
      .find(node => node.dataset.briefItem === snapshot.id);
    const top = card ? sub.scrollTop + card.getBoundingClientRect().top - sub.getBoundingClientRect().top - snapshot.y : snapshot.top;
    sub.scrollTop = Math.max(0, Math.min(top, sub.scrollHeight - sub.clientHeight));
  }

  async function open(requestedDate = null, opts = {}) {
    const seq = ++loadSeq;
    if (opts.subTab) activeSubTab = normalizeBriefTab(opts.subTab);
    else if (requestedDate) activeSubTab = 'daily';
    else if (!opts.keepSubTab) activeSubTab = 'daily';
    if (!requestedDate || requestedDate !== selectedDate || opts.updateHash) pendingRestore = null;
    const fresh = Boolean(opts.fresh);
    if (activeSubTab === 'five' && ctx && typeof ctx.ensureFiveMinIndex === 'function') {
      ctx.ensureFiveMinIndex(false);
    }
    if (activeSubTab !== 'daily') {
      paint(selectedDate ? docs.get(selectedDate) : null);
      if (!index || fresh) {
        await loadIndex(fresh);
        if (seq !== loadSeq) return null;
        if (activeSubTab !== 'daily') syncSubViews();
      }
      return null;
    }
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
    let idxFailed = false;
    const [doc, idxMap] = await Promise.all([
      loadDay(selectedDate, fresh),
      !idIndexMap && ctx && typeof ctx.getIdIndex === 'function'
        ? ctx.getIdIndex().then((res) => {
            if (!res || typeof res !== 'object') { idxFailed = true; return null; }
            return res;
          }).catch(() => { idxFailed = true; return null; })
        : Promise.resolve(idIndexMap),
    ]);
    if (seq !== loadSeq) return null;
    if (idxMap && typeof idxMap === 'object') {
      idIndexMap = idxMap;
      idIndexFailed = false;
      itemErrors.clear();
    } else if (idxFailed) {
      idIndexFailed = true;
    }
    if (activeSubTab !== 'daily') return doc;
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
      await open(selectedDate, { fresh: false, keepSubTab: true });
    }
    return index;
  }

  if (el && el.addEventListener) {
    el.addEventListener('click', async (event) => {
      const subTabBtn = event.target.closest('[data-brief-tab]');
      if (subTabBtn) {
        const nextTab = subTabBtn.getAttribute('data-brief-tab');
        if (nextTab) setSubTab(nextTab);
        return;
      }
      const back = event.target.closest('[data-brief-back]');
      if (back) {
        if (ctx && typeof ctx.leaveBrief === 'function') ctx.leaveBrief();
        return;
      }
      const goBtn = event.target.closest('[data-round-go]');
      if (goBtn) {
        const targetView = goBtn.getAttribute('data-round-go');
        if (ctx && typeof ctx.goToView === 'function') ctx.goToView(targetView);
        else if (ctx && typeof ctx.showChannels === 'function') ctx.showChannels();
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
        const sub = el.querySelector('.brief-sub');
        const bar = el.querySelector('.brief-top');
        if (target && sub && bar) {
          const top = sub.scrollTop + target.getBoundingClientRect().top - bar.getBoundingClientRect().bottom - 10;
          sub.scrollTo({ behavior: 'smooth', top: Math.max(0, Math.min(top, sub.scrollHeight - sub.clientHeight)) });
        }
        return;
      }
      const roundRow = event.target.closest('[data-round-id]');
      if (roundRow) {
        const itemId = roundRow.getAttribute('data-round-id');
        const fallbackUrl = roundRow.getAttribute('data-guide-url') || '';
        const ids = el.querySelectorAll ? Array.from(el.querySelectorAll('#briefRoundList [data-round-id]')).map((b) => b.getAttribute('data-round-id')).filter(Boolean) : [];
        const sub = el.querySelector('.brief-sub');
        const briefCard = sub ? {
          tab: 'round',
          date: selectedDate,
          id: itemId,
          top: sub.scrollTop,
          y: roundRow.getBoundingClientRect().top - sub.getBoundingClientRect().top,
        } : { tab: 'round', date: selectedDate, id: itemId, top: 0, y: 0 };
        const opened = ctx && typeof ctx.openItem === 'function'
          ? await ctx.openItem(itemId, {
              list: ids.length > 1 ? ids : null,
              fromRound: true,
              briefCard,
              silentMissing: isSafeUrl(fallbackUrl),
            })
          : false;
        if (!opened && isSafeUrl(fallbackUrl)) {
          if (typeof window !== 'undefined' && typeof window.open === 'function') {
            window.open(fallbackUrl, '_blank', 'noopener,noreferrer');
          }
          if (ctx && typeof ctx.toast === 'function') ctx.toast('本期已下架 · 打开原文');
        }
        return;
      }
      if (event.target.closest('[data-qw-budget], [data-qw-shuffle], [data-qw-retry], [data-qw-item-id]')) {
        if (ctx && typeof ctx.handleFiveMinAction === 'function') {
          const itemBtn = event.target.closest('[data-qw-item-id]');
          const sub = el.querySelector('.brief-sub');
          const briefCard = itemBtn && sub ? {
            tab: 'five',
            date: selectedDate,
            id: itemBtn.getAttribute('data-qw-item-id'),
            top: sub.scrollTop,
            y: itemBtn.getBoundingClientRect().top - sub.getBoundingClientRect().top,
          } : (itemBtn ? { tab: 'five', date: selectedDate, id: itemBtn.getAttribute('data-qw-item-id'), top: 0, y: 0 } : null);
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
    setSubTab,
    getSubTab: () => activeSubTab,
    getIndex: () => index,
    restore,
    getSelectedDate: () => selectedDate,
    get ready() { return indexPromise || Promise.resolve(null); },
  };
}

const api = {
  BRIEF_TABS,
  normalizeBriefTab,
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

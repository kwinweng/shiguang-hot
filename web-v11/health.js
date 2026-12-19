/* 来源健康看板的排序和文案。与主站一样按北京时间展示。 */
(function (root) {
  'use strict';
  const node = typeof module !== 'undefined' && module.exports;
  const Lib = node ? require('./lib.js') : root.RebangLib;
  const {esc, fmtFull} = Lib;
  const LABELS = {ok: '正常', failed: '失败', login_expired: '登录失效', stale: '断更', empty: '无新稿',
    not_configured: '未配置', unknown: '状态未知', disabled: '已停用'};
  const ORDER = ['login_expired', 'failed', 'stale', 'empty', 'not_configured', 'unknown', 'disabled', 'ok'];
  const ADVICE = {
    login_expired: '更新 Cookie 或扫码重新登录。',
    failed: '等下轮重试，若仍失败则检查采集。',
    stale: '检查来源更新，推特请检查原始转储。',
    empty: '最近 14 天没有稿件。',
    not_configured: '来源或账号需要时再接入。',
    unknown: '请核对最近一次采集状态。',
  };
  // 这些固定文案只重述状态。保留网络异常、未收到导出数据、断更阈值等具体线索。
  const REPEATED_REASONS = {
    failed: ['本轮采集失败', '电报本轮采集失败', 'Telegram 本轮采集失败', '微博本轮采集失败'],
    login_expired: ['登录已失效，需要重新登录', '微博需要重新登录', '微信读书需要重新登录'],
    not_configured: ['尚未配置账号'],
  };
  // 三块统计和状态方块（DESIGN 第 5 节）：需处理 = 失败 + 登录失效，变慢 = 断更，正常 = 正常；
  // 其余 4 种不计入统计，方块用中性灰底 + 时间图标。每种归类的图标形状都不同，不只靠颜色区分。
  const TONE = {login_expired: 'bad', failed: 'bad', stale: 'warn', ok: 'ok'};
  const TONE_ICON = {bad: 'fail', warn: 'warn', ok: 'ok', other: 'history'};
  const toneOf = status => TONE[status] || 'other';
  function statusMark(status) {
    const tone = toneOf(status);
    return `<span class="health-mark" data-tone="${tone}" aria-hidden="true">${Lib.icon(TONE_ICON[tone])}</span>`;
  }
  function statsHTML(groups) {
    const n = keys => keys.reduce((sum, k) => sum + (groups[k]?.length || 0), 0);
    const cells = [['ok', '正常', n(['ok'])], ['warn', '变慢', n(['stale'])], ['bad', '需处理', n(['login_expired', 'failed'])]];
    return `<div class="health-stats" role="group" aria-label="来源状态统计">${cells.map(([tone, label, count]) =>
      `<div class="health-stat" data-tone="${tone}"><b class="sh">${count}</b><span>${label}</span></div>`).join('')}</div>`;
  }
  const STALE_SNAPSHOT_MS = 3 * 60 * 60 * 1000; // 每小时发布，给连续延迟留出余量
  // 只认带时区的 ISO 时间；缺时区的字符串各浏览器解读不一，按未知处理。
  // 日期还要逐项核对：2 月 30 日这类不存在的日子，Date.parse 会悄悄挪到下个月。
  const ISO_WITH_ZONE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(?:Z|[+-](\d{2}):?(\d{2}))$/;
  function date(value) {
    const m = typeof value === 'string' && ISO_WITH_ZONE.exec(value);
    if (!m) return NaN;
    const [year, month, day, hour, minute, second = 0, zh = 0, zm = 0] = m.slice(1).map(x => x === undefined ? undefined : Number(x));
    const days = new Date(Date.UTC(year, month, 0)).getUTCDate();
    if (month < 1 || month > 12 || day < 1 || day > days || hour > 23 || minute > 59 || second > 59 || zh > 23 || zm > 59) return NaN;
    return Date.parse(value);
  }
  const byAge = value => Number.isFinite(date(value)) ? date(value) : Infinity;
  const isCount = value => Number.isInteger(value) && value >= 0;
  const statusKey = status => ORDER.includes(status) ? status : 'unknown';
  const scalar = value => typeof value === 'string' || typeof value === 'number';
  const DISPLAY_FIELDS = ['group', 'reason', 'last_ok_at', 'issue_since', 'count', 'run_count'];
  const validRow = row => row && scalar(row.name) && String(row.name).trim()
    && scalar(row.status) && String(row.status).trim()
    && DISPLAY_FIELDS.every(key => row[key] == null || scalar(row[key]));

  function snapshotFreshness(value, now) {
    const age = now - date(value);
    if (!Number.isFinite(age) || age < 0) return 'unknown';
    return age > STALE_SNAPSHOT_MS ? 'stale' : 'fresh';
  }

  function healthSections(rows) {
    const groups = Object.fromEntries(ORDER.map(status => [status, []]));
    for (const row of rows) if (validRow(row)) groups[statusKey(row.status)].push(row);
    for (const status of ORDER) {
      if (status !== 'ok') groups[status].sort((a, b) => byAge(a.issue_since) - byAge(b.issue_since));
      if (!groups[status].length) delete groups[status];
    }
    return groups;
  }

  function elapsed(value, now) {
    const age = now - date(value);
    if (!Number.isFinite(age) || age < 0) return '';
    const hours = Math.floor(age / 3600000);
    if (hours >= 24) return `${Math.floor(hours / 24)} 天前`;
    return hours ? `${hours} 小时前` : '刚刚';
  }

  function rowTime(row, now) {
    const since = Number.isFinite(date(row.issue_since)) ? row.issue_since : row.last_ok_at;
    const age = elapsed(since, now);
    if (!age) return '';
    const label = since === row.last_ok_at ? '上次成功' : '数据时间';
    const exact = `${label} ${fmtFull(since)}（北京时间）`;
    return `<time class="health-age" tabindex="0" datetime="${esc(since)}" aria-label="${esc(exact)}" title="${esc(exact)}">${age}</time>`;
  }

  function rowBody(row, now, account = false) {
    const name = account ? 'health-account-name' : 'health-name';
    const status = statusKey(row.status);
    const tag = account ? `<span class="health-group" data-status="${status}">${LABELS[status]}</span>`
      : row.group ? `<span class="health-group">${esc(row.group)}</span>` : '';
    const meta = [];
    if (row.reason && !REPEATED_REASONS[status]?.includes(row.reason)) meta.push(esc(row.reason));
    if (isCount(row.run_count)) meta.push(`本轮 ${row.run_count} 条`);
    if (isCount(row.count) && (row.count > 0 || isCount(row.run_count))) meta.push(`最近 ${row.count} 条`);
    // 行数据带平台（博主平台行）时，原因前放 14 的单色平台图标；没有就不放
    const plat = !account && Lib.platformKey && Lib.platformKey(row.id) ? Lib.platformIcon(row.id, 14, 'mono') : '';
    return `<div class="health-row-head"><div><b class="${name}">${esc(row.name)}</b>${tag}</div>${rowTime(row, now)}</div>
      ${meta.length || plat ? `<p class="health-meta">${plat}${meta.join(' · ')}</p>` : ''}`;
  }

  function section(status, rows, initial) {
    const advice = ADVICE[status];
    return `<details class="health-section" data-health-group="${status}"${initial !== 'issues' && initial !== status ? ' hidden' : ''}${status !== 'ok' || initial === status ? ' open' : ''}>
      <summary class="health-section-head"${initial === status ? ' hidden' : ''}><span>${LABELS[status]} <span class="health-group-count">${rows.length}</span></span></summary>
      ${advice ? `<p class="health-advice">${advice}</p>` : ''}
      <ul class="health-rows">${rows.map(row => row.html).join('')}</ul></details>`;
  }

  function healthHTML(sources, now, stale = false) {
    let damaged = false;
    function render(row, account) {
      try {
        if (validRow(row)) {
          const body = rowBody(row, now, account);
          if (account) return {...row, html: `<li class="health-account">${body}</li>`};
          if (row.accounts !== undefined && !Array.isArray(row.accounts)) damaged = true;
          const accounts = Array.isArray(row.accounts) ? row.accounts.map(a => render(a, true)).filter(Boolean) : [];
          const details = accounts.length ? `<details class="health-accounts"><summary>查看 ${accounts.length} 个账号</summary>
            <ul>${Object.values(healthSections(accounts)).flat().map(a => a.html).join('')}</ul></details>` : '';
          return {...row, html: `<li class="health-row">${statusMark(statusKey(row.status))}<div class="health-row-main">${body}${details}</div></li>`};
        }
      } catch { /* 不让单条展示数据阻断整个看板。 */ }
      damaged = true;
      return null;
    }
    const rows = sources.map(row => render(row, false)).filter(Boolean);
    const warning = damaged ? '<p class="health-data-warning" role="status">部分数据缺损。</p>' : '';
    if (!rows.length) return `${warning}<p class="muted">暂无来源健康数据。</p>`;
    const groups = healthSections(rows);
    const good = groups.ok?.length || 0;
    const disabled = groups.disabled?.length || 0;
    // 摘要行按「正常、已停用以外」计数，和统计块的「需处理」（失败 + 登录失效）口径不同，所以用「不正常」，不在同一页出现两个口径的「需处理」
    const issues = rows.length - good - disabled;
    const initial = issues ? 'issues' : good ? 'ok' : 'disabled';
    const summary = issues
      ? `<button type="button" data-health-filter="issues" aria-pressed="true"><b>${issues} 个来源不正常</b> · ${good} 正常</button>`
      : !good ? '<b>暂无启用的来源</b>' : stale || warning ? `<b>${good} 个可用来源记录为正常</b>` : `<b>${good} 个来源全部正常</b>`;
    return `${statsHTML(groups)}<div class="health-controls">
      ${warning}
      <p class="health-overview" data-overview="${stale || warning ? 'warning' : initial}"${!issues && good ? ` data-healthy-count="${good}"` : ''}>${summary}</p>
      <div class="health-filters" role="group" aria-label="按来源状态筛选">${Object.entries(groups).map(([status, sources]) =>
        `<button type="button" data-health-filter="${status}" aria-pressed="${status === initial}">${LABELS[status]} <span>${sources.length}</span></button>`
      ).join('')}</div>
    </div>
    ${Object.entries(groups).map(([status, sources]) => section(status, sources, initial)).join('')}`;
  }

  /* ---------- 订阅管理（2026-12-10 阿欢）：只读，合并原「来源健康」页和首页「暂时取不到」横条 ----------
     只用现有 health.json（来源行 + 博主平台行下的 accounts）和 meta.json 里各频道的 unavailable，不加新数据。
     两组：订阅的来源、订阅的博主。每行：名字、平台（来源写所在频道）、正常或异常、上次更新时间；异常排前面并写原因。 */
  const SUB_LABELS = {ok: '正常', failed: '暂时取不到', login_expired: '登录失效', stale: '断更', unavailable: '暂时取不到',
    empty: '无新稿', not_configured: '未配置', unknown: '状态未知', disabled: '已停用'};
  // 排序：需处理（登录失效、取不到）→ 变慢（断更）→ 其他 → 正常
  const SUB_RANK = {login_expired: 0, failed: 1, unavailable: 1, stale: 2, empty: 3, not_configured: 3, unknown: 3, disabled: 4, ok: 5};
  const SUB_FILTERS = ['all', 'issue', 'empty', 'ok', 'disabled'];
  const isIssue = status => status !== 'ok' && status !== 'disabled' && status !== 'empty';
  const subFilterKey = filter => SUB_FILTERS.includes(filter) ? filter : 'all';
  const subTone = status => status === 'unavailable' ? 'bad' : toneOf(status);
  const isBloggerPlatform = row => row && (row.group === '博主' || Array.isArray(row.accounts));

  /** 订阅状态来自 health.json；用各频道的 unavailable 补充暂时取不到的来源。 */
  function subscriptionRows(rows, unavailable = []) {
    const sources = [], bloggers = [];
    let damaged = false;
    const onlyUnavailable = [];
    const away = new Set();
    const matched = new Set();
    for (const entry of Array.isArray(unavailable) ? unavailable : []) {
      const row = scalar(entry) ? {id: entry} : entry;
      if (!row || typeof row !== 'object' || (row.id != null && !scalar(row.id))) { damaged = true; continue; }
      const id = row.id == null ? '' : String(row.id);
      const name = (scalar(row.name) ? String(row.name).trim() : '') || id;
      if (!name) { damaged = true; continue; }
      if (id && away.has(id)) continue;
      if (id) away.add(id);
      onlyUnavailable.push({id, name, group: row.channel, status: 'unavailable'});
    }
    const take = (row, list, platform) => {
      if (!validRow(row) || (row.id != null && !scalar(row.id))) { damaged = true; return; }
      const id = row.id == null ? '' : String(row.id);
      let status = row.status === 'unavailable' ? 'unavailable' : statusKey(row.status);
      if (list === sources && away.has(id)) {
        matched.add(id);
        if (SUB_RANK[status] > SUB_RANK.unavailable) status = 'unavailable';
      }
      list.push({id, name: String(row.name).trim(), status, platform,
        reason: row.reason == null ? '' : String(row.reason), last_ok_at: row.last_ok_at, issue_since: row.issue_since});
    };
    const takeSource = row => {
      const group = scalar(row.group) ? String(row.group) : '';
      take(row, sources, {id: '', name: group, label: group});
    };
    for (const row of Array.isArray(rows) ? rows : []) {
      if (!row || typeof row !== 'object') { damaged = true; continue; }
      if (isBloggerPlatform(row)) {
        if (row.id != null && !scalar(row.id)) damaged = true;
        const platform = {id: scalar(row.id) ? String(row.id) : '', name: scalar(row.name) ? String(row.name) : ''};
        platform.label = Lib.bloggerPlatformLabel(Lib.platformKey(platform.id) || platform.id, platform.name);
        if (row.accounts !== undefined && !Array.isArray(row.accounts)) damaged = true;
        const accounts = Array.isArray(row.accounts) ? row.accounts : [];
        if (accounts.length) accounts.forEach(a => take(a, bloggers, platform));
        else take(row, bloggers, platform);   // 平台没列账号：整行当一个订阅
      } else {
        takeSource(row);
      }
    }
    for (const row of onlyUnavailable) if (!matched.has(row.id)) takeSource(row);
    const order = (a, b) => SUB_RANK[a.status] - SUB_RANK[b.status] || byAge(a.issue_since) - byAge(b.issue_since) ||
      a.name.localeCompare(b.name, 'zh-CN');
    sources.sort(order); bloggers.sort(order);
    return {sources, bloggers, damaged};
  }

  function subTime(row, now) {
    const age = elapsed(row.last_ok_at, now);
    if (!age) return '<span class="sub-age">还没更新过</span>';
    const exact = `上次更新 ${fmtFull(row.last_ok_at)}（北京时间）`;
    return `<time class="health-age sub-age" tabindex="0" datetime="${esc(row.last_ok_at)}" aria-label="${esc(exact)}" title="${esc(exact)}">${age}</time>`;
  }

  function subRowHTML(row, now) {
    const tone = subTone(row.status);
    const label = SUB_LABELS[row.status] || SUB_LABELS.unknown;
    const repeated = REPEATED_REASONS[row.status === 'unavailable' ? 'failed' : row.status] || [];
    const reason = row.status !== 'ok' && row.reason && row.reason !== label && !repeated.includes(row.reason) ? row.reason : '';
    const plat = row.platform.id && Lib.platformKey(row.platform.id) ? Lib.platformIcon(row.platform.id, 14, 'mono') : '';
    const where = row.platform.label ? `<span class="sub-plat">${plat}${esc(row.platform.label)}</span>` : '';
    return `<li class="sub-row" data-status="${row.status}">${statusMark(row.status === 'unavailable' ? 'failed' : row.status)}
      <div class="sub-main"><div class="sub-head"><b class="sub-name">${esc(row.name)}</b>${subTime(row, now)}</div>
      <p class="sub-meta">${where}<span class="sub-status" data-tone="${tone}">${label}</span>${reason ? `<span class="sub-reason">${esc(reason)}</span>` : ''}</p></div></li>`;
  }

  function subGroupHTML(key, title, rows, now, empty) {
    const bad = rows.filter(r => isIssue(r.status)).length;
    return `<section class="sub-group" data-sub-group="${key}" aria-labelledby="subg-${key}">
      <h2 class="sub-group-head" id="subg-${key}">${title} <span class="sub-count">${rows.length}</span>${bad ? `<span class="sub-bad">${bad} 个异常</span>` : ''}</h2>
      ${rows.length ? `<ul class="health-rows sub-rows">${rows.map(r => subRowHTML(r, now)).join('')}</ul>` : `<p class="sub-empty">${empty}</p>`}</section>`;
  }

  function subscriptionCounts({sources, bloggers}) {
    const all = sources.concat(bloggers);
    return {
      all: all.length,
      issue: all.filter(r => isIssue(r.status)).length,
      empty: all.filter(r => r.status === 'empty').length,
      ok: all.filter(r => r.status === 'ok').length,
      disabled: all.filter(r => r.status === 'disabled').length,
    };
  }

  function subFiltersHTML(counts, active = 'all') {
    const cur = subFilterKey(active);
    const pills = [
      ['all', '全部', counts.all],
      ['issue', '异常·断更', counts.issue],
    ];
    if (counts.empty > 0) pills.push(['empty', '无新稿', counts.empty]);
    pills.push(['ok', '正常', counts.ok]);
    if (counts.disabled > 0) pills.push(['disabled', '已停用', counts.disabled]);
    return `<div class="sub-filters" role="group" aria-label="按订阅状态筛选">${pills.map(([key, label, count]) =>
      `<button type="button" class="sub-filter" data-sub-filter="${key}"${key === 'issue' && count > 0 ? ' data-has-issues="true"' : ''} aria-pressed="${key === cur}">${label} <span class="sub-filter-count">${count}</span></button>`
    ).join('')}</div>`;
  }

  function subscriptionsHTML(rows, now, {unavailable = [], stale = false, filter = 'all', query = ''} = {}) {
    return subscriptionGroupsHTML(subscriptionRows(rows, unavailable), now, stale, {filter, query});
  }

  function subscriptionGroupsHTML({sources, bloggers, damaged}, now, stale, {filter = 'all', query = ''} = {}) {
    const counts = subscriptionCounts({sources, bloggers});
    const hasQuery = Boolean(String(query || '').trim());
    const warn = [damaged ? '部分数据缺损。' : '', stale ? '这份状态不是最新的，可能和现在不一致。' : ''].filter(Boolean)
      .map(t => `<p class="health-data-warning" role="status">${t}</p>`).join('');
    return `${warn}
      <div class="search-bar sub-search-bar">
        <input id="subQuery" aria-label="搜索来源或博主" placeholder="搜索来源或博主" autocomplete="off" spellcheck="false">
        <button type="button" class="cancel" id="subClear"${hasQuery ? '' : ' hidden'}>清除</button>
      </div>
      ${subFiltersHTML(counts, filter)}
      <div id="subResults">${subscriptionListHTML({sources, bloggers}, now, query, filter)}</div>`;
  }

  function subscriptionListHTML({sources, bloggers}, now, query = '', filter = 'all') {
    const mode = subFilterKey(filter);
    const term = String(query || '').trim().toLowerCase();
    const matchStatus = mode === 'issue' ? row => isIssue(row.status)
      : mode === 'empty' ? row => row.status === 'empty'
      : mode === 'ok' ? row => row.status === 'ok'
      : mode === 'disabled' ? row => row.status === 'disabled'
      : () => true;
    const matchTerm = term ? row => row.name.toLowerCase().includes(term) : () => true;
    const match = row => matchStatus(row) && matchTerm(row);
    sources = sources.filter(match);
    bloggers = bloggers.filter(match);
    if (!sources.length && !bloggers.length) {
      if (mode === 'issue' && !term) {
        return `<div class="sub-empty sub-empty-card sub-empty-ok" data-sub-empty="no-issues" role="status">
          <p class="sub-empty-text">当前没有异常或断更的订阅</p>
          <button type="button" class="sub-empty-reset" data-sub-reset>显示全部</button>
        </div>`;
      }
      if (mode !== 'all' || term) {
        return `<div class="sub-empty sub-empty-card sub-empty-nomatch" data-sub-empty="no-match" role="status">
          <p class="sub-empty-text">没有匹配的订阅</p>
          <button type="button" class="sub-empty-reset" data-sub-reset>${term ? '清空筛选与搜索' : '显示全部'}</button>
        </div>`;
      }
    }
    const emptyFor = kind => term ? `没有匹配的${kind}。`
      : mode === 'issue' ? `没有异常或断更的${kind}。`
      : mode === 'empty' ? `没有无新稿的${kind}。`
      : mode === 'ok' ? `没有正常的${kind}。`
      : mode === 'disabled' ? `没有已停用的${kind}。`
      : `还没有订阅${kind}。`;
    return subGroupHTML('sources', '订阅的来源', sources, now, emptyFor('来源')) +
      subGroupHTML('bloggers', '订阅的博主', bloggers, now, emptyFor('博主'));
  }

  const api = {healthSections, elapsed, snapshotFreshness, healthHTML, statsHTML, toneOf, timeMs: date,
    isIssue, subFilterKey, subscriptionCounts, subscriptionRows, subscriptionsHTML, subscriptionGroupsHTML, subscriptionListHTML, SUB_LABELS};
  if (node) module.exports = api;
  else root.RebangHealth = api;
})(typeof window !== 'undefined' ? window : globalThis);

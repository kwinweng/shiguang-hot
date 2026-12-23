'use strict';
(function () {
/**
 * v4.0 L3：正文底部按需展开「另一侧同样提到」
 * - 零 lookbehind 正则（严格兼容 Safari 15 / < 16.4）。
 * - 仅标「同样提到」，绝不宣称共识/印证，绝不折叠或隐藏任何原始流。
 * - 支持纯前端工具导出（供 Node 单测与运行时复用）。
 */
const SCHEMA = 'rebang.cross-mentions/1';
const UI_LABEL = '同样提到';
const MAX_PER_ITEM = 5;

const BROAD_BLOCKLIST = new Set([
  'ai', 'ml', 'dl', 'llm', 'llms', 'vlm', 'agi', 'asi', 'gpu', 'gpus', 'cpu', 'cpus',
  'tpu', 'npu', 'api', 'apis', 'sdk', 'cli', 'ide', 'rag', 'mcp', 'agent', 'agents',
  'openai', 'spacex', 'apple', 'google', 'meta', 'nvidia', 'microsoft', 'amazon',
  'tesla', 'anthropic', 'deepseek', 'claude', 'gpt', 'gemini', 'qwen', 'llama',
  'grok', 'kimi', 'mistral', 'cohere', 'xai', 'github', 'gitlab', 'linux', 'macos',
  'windows', 'android', 'ios', 'iphone', 'ipad', 'mac', 'python', 'rust', 'node',
  'react', 'docker', 'kubernetes', 'k8s', 'cuda', 'web3', 'crypto', 'bitcoin',
  'btc', 'eth', 'usd', 'cny', 'rmb', 'gdp', 'cpi', 'ipo', 'etf', 'fed', 'sec',
  '芯片', '苹果', '华为', '小米', '腾讯', '阿里', '字节', '百度', '谷歌', '微软',
  '英伟达', '特斯拉', '大模型', '模型', '人工智能', '科技', '开源', '发布', '更新',
]);

const NON_REPO_SLUGS = new Set([
  'http/1.0', 'http/1.1', 'http/2', 'http/3', 'tcp/ip', 'ui/ux', 'ux/ui',
  'ci/cd', 'i/o', 'a/b', 'q/a', 'os/x', 'pc/mac', 'mac/pc', 'ios/android',
  'android/ios', 'read/write', 'true/false', 'yes/no', 'on/off', 'and/or',
  'input/output', 'client/server', 'front/back', 'src/main', 'app/page',
  'tokens/s', 'token/s', 'tok/s', 'gb/s', 'mb/s', 'kb/s', 'tb/s', 'pb/s',
  'km/h', 'm/s', 'w/h', 'kw/h', 'per/sec', 'day/night', 'pros/cons',
  'up/down', 'in/out', 'min/max', 'left/right', 'top/bottom',
]);

const DOMAIN_TLDS = new Set([
  'com', 'org', 'net', 'io', 'dev', 'ai', 'app', 'cn', 'co', 'me', 'tv',
  'gov', 'edu', 'test', 'local', 'example', 'info', 'biz', 'xyz', 'gg',
  'sh', 'uk', 'jp', 'de', 'fr', 'tw', 'hk', 'kr', 'sg', 'cc', 'to', 'ly',
]);

const NON_MODEL_SPACED_HEADS = new Set([
  'about', 'above', 'after', 'around', 'below', 'between', 'chapter', 'day', 'days',
  'down', 'drop', 'dropped', 'fell', 'for', 'from', 'gain', 'gained', 'grew', 'growth',
  'hour', 'hours', 'in', 'into', 'just', 'last', 'less', 'like', 'min', 'max', 'more',
  'near', 'nearly', 'next', 'now', 'of', 'on', 'only', 'or', 'over', 'page', 'part',
  'past', 'per', 'phase', 'plus', 'point', 'points', 'rate', 'rose', 'round', 'score',
  'section', 'since', 'step', 'than', 'the', 'this', 'to', 'top', 'under', 'up', 'usd',
  'version', 'week', 'weeks', 'with', 'year', 'years', 'stage', 'level', 'tier', 'rank',
]);

const BARE_VERSION_RE = /^(?:v|ver|rc|rev|rel|build|patch|step|part|ch|sec|fig|eq|no)[.-]?\d+(?:\.\d+)*$/i;
const GENERIC_CODE_RE = /^(?:q[1-4]|h[12]|fy\d{2,4}|utf-\d+|iso-\d+|sha-?\d+|md5|http-?\d+|ipv[46]|tls-?\d+(?:\.\d+)?|x86-?64|arm-?64|es20\d{2}|rfc-?\d+|cve-\d{4}-\d+|s\d+e\d+|b2b|b2c|c2c|p2p|e2e|l[1-4](?:a|b)?|pr-\d+|item-\d+)$/i;

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function isBoundaryChar(ch) {
  if (!ch) return false;
  const code = ch.charCodeAt(0);
  if (code >= 48 && code <= 57) return true;   // 0-9
  if (code >= 65 && code <= 90) return true;   // A-Z
  if (code >= 97 && code <= 122) return true;  // a-z
  return ch === '_' || ch === '.' || ch === '/' || ch === '-';
}

function hasBoundary(text, start, end) {
  if (start > 0 && isBoundaryChar(text.charAt(start - 1))) return false;
  if (end < text.length && isBoundaryChar(text.charAt(end))) return false;
  return true;
}

function validRepo(owner, repo) {
  const oLow = owner.toLowerCase();
  const rLow = repo.toLowerCase();
  if (NON_REPO_SLUGS.has(`${oLow}/${rLow}`)) return false;
  if (owner.length < 2 || repo.length < 2) return false;
  if (['http', 'https', 'ftp', 'mailto', 'file', 'data', 'blob', 'tree', 'issues', 'pull', 'pulls', 'releases', 'wiki'].includes(oLow)) return false;
  if (['issues', 'pulls', 'releases', 'actions', 'wiki', 'settings', 'blob', 'tree', 'commits', 'tags', 'branches'].includes(rLow)) return false;
  if (owner.includes('.')) {
    const tld = oLow.slice(oLow.lastIndexOf('.') + 1);
    if (DOMAIN_TLDS.has(tld) || oLow.startsWith('www.')) return false;
  }
  if (/^\d+$/.test(owner) || /^\d+$/.test(repo)) return false;
  if (owner.length < 3 && repo.length < 4 && !repo.includes('-') && !repo.includes('_')) return false;
  if (repo.length < 3 && !repo.includes('-') && !repo.includes('_') && !/\d/.test(repo)) return false;
  return true;
}

function validModelToken(raw) {
  const s = String(raw || '').trim().replace(/\s+/g, ' ');
  if (s.length < 3) return false;
  const low = s.toLowerCase();
  if (BROAD_BLOCKLIST.has(low)) return false;
  if (!/[a-z]/.test(low) || !/\d/.test(low)) return false;
  if (BARE_VERSION_RE.test(low) || GENERIC_CODE_RE.test(low)) return false;
  if (s.includes(' ')) {
    const head = s.slice(0, s.indexOf(' '));
    if (NON_MODEL_SPACED_HEADS.has(head.toLowerCase())) return false;
    if (!/[A-Z]/.test(head)) return false;
  }
  return true;
}

/** 零 lookbehind 字面实体提取（与 rebang/site/cross_mentions.py 同口径） */
function extractLiteralTokens(text) {
  if (typeof text !== 'string' || !text.trim()) return [];
  const found = new Map();
  function record(kind, raw) {
    const cleaned = String(raw || '').trim().replace(/\s+/g, ' ');
    const key = `${kind}:${cleaned.toLowerCase()}`;
    if (!found.has(key)) found.set(key, { key, token: cleaned, kind });
  }

  const ghRe = /https?:\/\/(?:www\.)?github\.com\/([A-Za-z0-9][A-Za-z0-9_.-]{1,38})\/([A-Za-z0-9][A-Za-z0-9._-]{1,63})(?=[/?#\s"')\]>,;]|$)/gi;
  let m;
  while ((m = ghRe.exec(text)) !== null) {
    const owner = m[1];
    const repo = m[2].endsWith('.git') ? m[2].slice(0, -4) : m[2];
    if (validRepo(owner, repo)) record('repo_slug', `${owner}/${repo}`);
  }

  const prose = text.replace(/https?:\/\/\S+/gi, ' ');
  const repoRe = /([A-Za-z][A-Za-z0-9_-]{1,38})\/([A-Za-z0-9][A-Za-z0-9._-]{1,63})/g;
  while ((m = repoRe.exec(prose)) !== null) {
    if (!hasBoundary(prose, m.index, m.index + m[0].length)) continue;
    if (validRepo(m[1], m[2])) record('repo_slug', `${m[1]}/${m[2]}`);
  }

  const modelPatterns = [
    /[A-Za-z][A-Za-z0-9]{0,19}-(?:[A-Za-z]{0,4}\d+[A-Za-z0-9.]*|\d+[A-Za-z][A-Za-z0-9.]*)(?:-[A-Za-z0-9.]+)?/g,
    /[A-Z][A-Za-z0-9-]{0,19}\d+\.\d+(?:\.\d+)?/g,
    /[A-Za-z][A-Za-z0-9+]{1,19}\s+\d+\.\d+(?:\.\d+)?/g,
  ];
  for (const re of modelPatterns) {
    while ((m = re.exec(prose)) !== null) {
      if (!hasBoundary(prose, m.index, m.index + m[0].length)) continue;
      if (validModelToken(m[0])) record('model_version', m[0]);
    }
  }

  return [...found.values()].sort((a, b) => {
    const ka = a.kind === 'repo_slug' ? 0 : 1;
    const kb = b.kind === 'repo_slug' ? 0 : 1;
    if (ka !== kb) return ka - kb;
    return a.key < b.key ? -1 : a.key > b.key ? 1 : 0;
  });
}

function platformLabel(plat) {
  const L = typeof window !== 'undefined' ? window.RebangLib : null;
  if (L && typeof L.bloggerPlatformLabel === 'function') return L.bloggerPlatformLabel(plat, plat);
  const map = { x: '推特', telegram: '电报', weibo: '微博', jike: '即刻', wechat: '公众号', youtube: '油管', blog: '博客' };
  return map[plat] || plat || '';
}

function sideMeta(row, channelName) {
  if (row.kind === 'post') {
    const p = platformLabel(row.platform);
    return ['博主', row.source, p].filter(Boolean).join(' · ');
  }
  const ch = typeof channelName === 'function' && row.channel ? channelName(row.channel) : '';
  return ['频道', row.source, ch].filter(Boolean).join(' · ');
}

function renderSectionHTML(entry, opts = {}) {
  if (!entry || !Array.isArray(entry.items) || !entry.items.length) return '';
  const items = entry.items.slice(0, MAX_PER_ITEM);
  const tokens = Array.isArray(entry.tokens) ? entry.tokens.slice(0, 4) : [];
  const expanded = Boolean(opts.expanded);
  const tokenTags = tokens.map((t) => `<span class="cm-tok">${esc(t)}</span>`).join('');
  const rowsHTML = items.map((row) => {
    const meta = sideMeta(row, opts.channelName);
    const when = typeof opts.fmtWhen === 'function' && row.published_at ? opts.fmtWhen(row.published_at) : '';
    const tokLine = Array.isArray(row.tokens) && row.tokens.length
      ? `${UI_LABEL} · ${row.tokens.join(' / ')}`
      : UI_LABEL;
    return `<button type="button" class="cm-row" data-cm-item="${esc(row.id)}" role="listitem">
      <div class="cm-row-meta"><span>${esc(meta)}</span>${when ? `<span>${esc(when)}</span>` : ''}</div>
      <div class="cm-row-title">${esc(row.title)}</div>
      <div class="cm-row-tok">${esc(tokLine)}</div>
    </button>`;
  }).join('');

  return `<div class="cm-box">
    <button type="button" class="cm-toggle" data-cm-toggle aria-expanded="${expanded ? 'true' : 'false'}">
      <span class="cm-toggle-l">
        <strong class="cm-heading">另一侧${UI_LABEL}（${items.length}）</strong>
        ${tokenTags ? `<span class="cm-toks">${tokenTags}</span>` : ''}
      </span>
      <span class="cm-chevron" aria-hidden="true">${expanded ? '收起' : '展开'}</span>
    </button>
    <div class="cm-panel" data-cm-panel${expanded ? '' : ' hidden'}>
      <p class="cm-note">按高置信字面「${UI_LABEL}」关联，原文均完整保留在各自列表。</p>
      <div class="cm-list" role="list" aria-label="另一侧同样提到列表">${rowsHTML}</div>
    </div>
  </div>`;
}

function renderInto(host, entry, opts = {}) {
  if (!host) return false;
  const html = renderSectionHTML(entry, opts);
  if (!html) {
    host.hidden = true;
    host.innerHTML = '';
    return false;
  }
  host.innerHTML = html;
  host.hidden = false;
  const toggle = host.querySelector('[data-cm-toggle]');
  const panel = host.querySelector('[data-cm-panel]');
  const chev = host.querySelector('.cm-chevron');
  if (toggle && panel) {
    toggle.addEventListener('click', () => {
      const next = panel.hidden;
      panel.hidden = !next;
      toggle.setAttribute('aria-expanded', next ? 'true' : 'false');
      if (chev) chev.textContent = next ? '收起' : '展开';
    });
  }
  host.addEventListener('click', (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest('[data-cm-item]') : null;
    if (!btn) return;
    const sel = window.getSelection && window.getSelection();
    if (sel && !sel.isCollapsed && btn.contains(sel.anchorNode)) return;
    const targetId = btn.getAttribute('data-cm-item');
    if (targetId && typeof opts.onSelect === 'function') opts.onSelect(targetId);
  });
  return true;
}

const api = {
  SCHEMA,
  UI_LABEL,
  MAX_PER_ITEM,
  BROAD_BLOCKLIST,
  extractLiteralTokens,
  renderSectionHTML,
  renderInto,
};

if (typeof window !== 'undefined') window.RebangCrossMentions = api;
if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();

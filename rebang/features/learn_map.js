'use strict';
(function () {
/**
 * `#/learn` AI 与开发学习地图（item:1041 PR-3，2 周公开只读试跑静态页）。
 * 硬契约（spec-v2-locked §6.2）：
 * - 全量纯 DOM API + textContent 构建（0 innerHTML / 0 outerHTML），零正则后行断言（兼容 Safari < 16.4）。
 * - 专属 data-learn-id（严禁 data-id / data-item-id），零读登录/收藏/已读态，保证匿名与登录态 #view-learn DOM 子树逐字节一致。
 * - 客户端 5 时点（冷启动 / visibilitychange / pageshow / fetch 返回 / 跨午夜定时器）硬验 expires_at=2027-01-11T00:00:00+08:00，
 *   超期立即隐藏 2 入口、清空内存缓存与 #view-learn DOM 且 0 请求。
 * - 首页与简报页展示入口时 data/learn-map.json 请求严格 === 0；仅处于 #/learn 且未过期且 meta.learn_map_issue_date 非空时懒拉。
 * - 校验 schema / publication_id / content_digest / learn_map_digest / issue_date；同日错版限 1 次无缓存重取；单调请求序号防慢响应覆盖。
 * - 双端严格公网 https:// 外链校验（strictPublicHttpsUrl），<a href> 固定 target="_blank" rel="noopener noreferrer" 仅点击触发。
 */

const LEARN_MAP_SCHEMA = 'rebang.learn-map/1';
const LEARN_MAP_EXPIRES_AT = '2027-01-11T00:00:00+08:00';
const LEARN_MAP_EXPIRES_MS = Date.parse(LEARN_MAP_EXPIRES_AT);
const LEARN_HASH_RE = /^#\/learn$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const SHA256_HEX_RE = /^[a-f0-9]{64}$/;
const MAX_URL_LENGTH = 2048;
const MAX_TIMER_DELAY_MS = 2147483640; // ~24.8 days (safe 32-bit setTimeout ceiling)

const FIXED_SUBTOPICS = Object.freeze([
  Object.freeze({ id: 'T1', name: '基础模型与推理前沿' }),
  Object.freeze({ id: 'T2', name: '智能体架构与上下文工程' }),
  Object.freeze({ id: 'T3', name: 'AI 编程与工程验证实践' }),
  Object.freeze({ id: 'T4', name: '开源基础设施与端侧算力' }),
  Object.freeze({ id: 'T5', name: '安全边界、对齐与可靠性治理' }),
]);
const FIXED_SUBTOPIC_IDS = Object.freeze(FIXED_SUBTOPICS.map((s) => s.id));
const FIXED_SUBTOPIC_NAME_MAP = Object.freeze(
  FIXED_SUBTOPICS.reduce((acc, s) => { acc[s.id] = s.name; return acc; }, Object.create(null))
);

const FORBIDDEN_HOST_SUFFIXES = ['.localhost', '.local', '.internal', '.home.arpa', '.localdomain'];
const DOMAIN_LABEL_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const TLD_LABEL_RE = /^(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})$/;
const NUMERIC_LABEL_RE = /^(?:0x[0-9a-f]+|0[0-7]*|[0-9]+)$/i;
const SVG_NS = 'http://www.w3.org/2000/svg';

function getLib() {
  if (typeof globalThis !== 'undefined' && globalThis.RebangLib) return globalThis.RebangLib;
  if (typeof require === 'function') {
    try { return require('../lib.js'); } catch { return null; }
  }
  return null;
}

function parseLearnHash(hash) {
  return LEARN_HASH_RE.test(String(hash || '')) ? { learn: true } : null;
}

function isValidDateStr(v) {
  return typeof v === 'string' && DATE_RE.test(v);
}

function isLearnMapExpired(nowMs, expiresAt) {
  let cutoff = LEARN_MAP_EXPIRES_MS;
  if (expiresAt !== undefined && expiresAt !== null) {
    if (typeof expiresAt !== 'string' || !expiresAt.trim()) return true;
    const parsed = Date.parse(expiresAt);
    if (!Number.isFinite(parsed)) return true;
    cutoff = Math.min(parsed, LEARN_MAP_EXPIRES_MS);
  }
  const now = typeof nowMs === 'number' && Number.isFinite(nowMs) ? nowMs : Date.now();
  return now >= cutoff;
}

function msUntilExpiry(nowMs) {
  const now = typeof nowMs === 'number' && Number.isFinite(nowMs) ? nowMs : Date.now();
  return Math.max(0, LEARN_MAP_EXPIRES_MS - now);
}

function shouldShowBriefLearnEntry(meta, nowMs) {
  if (isLearnMapExpired(nowMs)) return false;
  return Boolean(meta && isValidDateStr(meta.learn_map_issue_date));
}

function shouldShowDeskLearnEntry(meta, { nowMs, activeView } = {}) {
  if (isLearnMapExpired(nowMs)) return false;
  if (meta && isValidDateStr(meta.learn_map_issue_date)) return true;
  return activeView === 'learn';
}

/**
 * 基于 RebangLib.strictHttpUrl 扩展的严格公网 HTTPS 外链校验（与后端 validate_public_https_url 对齐）：
 * 仅放行公网 https://，拒 http / javascript / data / userinfo / 非 443 端口 / 反斜线与控制符 /
 * localhost / .local / .internal / IPv4 与 IPv6 字面量 / 歧义十进制八进制十六进制数值 IP。
 */
function strictPublicHttpsUrl(rawUrl) {
  if (typeof rawUrl !== 'string' || !rawUrl || rawUrl.length > MAX_URL_LENGTH) return '';
  if (rawUrl !== rawUrl.trim()) return '';
  if (rawUrl.indexOf('\\') !== -1) return '';
  for (let i = 0; i < rawUrl.length; i++) {
    const code = rawUrl.charCodeAt(i);
    if (code <= 32 || code === 127) return '';
  }
  if (!rawUrl.startsWith('https://')) return '';

  const lib = getLib();
  if (lib && typeof lib.strictHttpUrl === 'function') {
    if (!lib.strictHttpUrl(rawUrl)) return '';
  }

  const afterScheme = rawUrl.slice(8);
  let authEnd = afterScheme.length;
  for (let i = 0; i < afterScheme.length; i++) {
    const ch = afterScheme[i];
    if (ch === '/' || ch === '?' || ch === '#') { authEnd = i; break; }
  }
  const rawAuth = afterScheme.slice(0, authEnd);
  if (!rawAuth || rawAuth.indexOf('@') !== -1 || rawAuth.indexOf('[') !== -1 || rawAuth.indexOf(']') !== -1) {
    return '';
  }
  const colonIdx = rawAuth.indexOf(':');
  if (colonIdx !== -1) {
    const rawPort = rawAuth.slice(colonIdx + 1);
    if (rawPort !== '443' || rawAuth.indexOf(':', colonIdx + 1) !== -1) return '';
  }

  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return '';
  }
  if (parsed.protocol !== 'https:') return '';
  if (parsed.username || parsed.password) return '';
  if (parsed.port !== '' && parsed.port !== '443') return '';

  const host = String(parsed.hostname || '').toLowerCase();
  if (!host || host.endsWith('.') || host.indexOf('..') !== -1 || host.indexOf(':') !== -1) return '';
  if (host === 'localhost') return '';
  for (let i = 0; i < FORBIDDEN_HOST_SUFFIXES.length; i++) {
    if (host.endsWith(FORBIDDEN_HOST_SUFFIXES[i])) return '';
  }

  const labels = host.split('.');
  if (labels.length < 2) return '';
  if (labels.every((lbl) => NUMERIC_LABEL_RE.test(lbl))) return '';
  if (!TLD_LABEL_RE.test(labels[labels.length - 1])) return '';
  for (let i = 0; i < labels.length - 1; i++) {
    if (!DOMAIN_LABEL_RE.test(labels[i])) return '';
  }
  return rawUrl;
}

/* ---------- 轻量纯 JS SHA-256（无外部依赖，跨 HTTP/HTTPS/Node 均可用） ---------- */
const SHA256_K = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

function utf8Bytes(str) {
  if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(str);
  const out = [];
  for (let i = 0; i < str.length; i++) {
    let c = str.charCodeAt(i);
    if (c < 0x80) out.push(c);
    else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 0x3f));
    else if (c >= 0xd800 && c <= 0xdbff && i + 1 < str.length) {
      const next = str.charCodeAt(++i);
      const cp = 0x10000 + (((c - 0xd800) << 10) | (next - 0xdc00));
      out.push(0xf0 | (cp >> 18), 0x80 | ((cp >> 12) & 0x3f), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
    } else out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 0x3f), 0x80 | (c & 0x3f));
  }
  return new Uint8Array(out);
}

function sha256HexSync(input) {
  const bytes = input instanceof Uint8Array ? input : utf8Bytes(String(input));
  const bitLenHi = Math.floor((bytes.length * 8) / 0x100000000);
  const bitLenLo = (bytes.length * 8) >>> 0;
  const paddedLen = ((bytes.length + 9 + 63) >> 6) << 6;
  const buf = new Uint8Array(paddedLen);
  buf.set(bytes);
  buf[bytes.length] = 0x80;
  const dv = new DataView(buf.buffer);
  dv.setUint32(paddedLen - 8, bitLenHi, false);
  dv.setUint32(paddedLen - 4, bitLenLo, false);

  let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
  let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
  const w = new Uint32Array(64);

  for (let off = 0; off < paddedLen; off += 64) {
    for (let i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = ((w[i - 15] >>> 7) | (w[i - 15] << 25)) ^ ((w[i - 15] >>> 18) | (w[i - 15] << 14)) ^ (w[i - 15] >>> 3);
      const s1 = ((w[i - 2] >>> 17) | (w[i - 2] << 15)) ^ ((w[i - 2] >>> 19) | (w[i - 2] << 13)) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
    for (let i = 0; i < 64; i++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ ((~e) & g);
      const t1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
  }
  return [h0, h1, h2, h3, h4, h5, h6, h7].map((n) => n.toString(16).padStart(8, '0')).join('');
}

function canonicalJsonString(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) return '[' + value.map(canonicalJsonString).join(',') + ']';
  const keys = Object.keys(value).sort();
  return '{' + keys.map((k) => JSON.stringify(k) + ':' + canonicalJsonString(value[k])).join(',') + '}';
}

function validateLearnMapDoc(doc, meta, opts = {}) {
  const nowMs = opts.nowMs;
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) {
    return { ok: false, reason: 'invalid_doc', retryable: false };
  }
  if (doc.schema !== LEARN_MAP_SCHEMA) {
    return { ok: false, reason: 'invalid_schema', retryable: false };
  }
  if (typeof doc.expires_at !== 'string' || isLearnMapExpired(nowMs, doc.expires_at) || doc.expired === true) {
    return { ok: false, reason: 'expired', retryable: false };
  }
  if (typeof doc.content_digest !== 'string' || !SHA256_HEX_RE.test(doc.content_digest)) {
    return { ok: false, reason: 'invalid_content_digest', retryable: false };
  }
  const expectedContentDigest = sha256HexSync(canonicalJsonString(doc.available ? doc.issue : null));
  if (doc.content_digest !== expectedContentDigest) {
    return { ok: false, reason: 'content_digest_mismatch', retryable: true };
  }
  if (meta && typeof meta === 'object') {
    if (typeof meta.publication_id === 'string' && meta.publication_id && doc.publication_id !== meta.publication_id) {
      return { ok: false, reason: 'publication_mismatch', retryable: true };
    }
    if (typeof meta.learn_map_digest === 'string' && SHA256_HEX_RE.test(meta.learn_map_digest) && typeof opts.rawText === 'string') {
      const actualFileDigest = sha256HexSync(opts.rawText);
      if (actualFileDigest !== meta.learn_map_digest) {
        return { ok: false, reason: 'digest_mismatch', retryable: true };
      }
    }
    if (isValidDateStr(meta.learn_map_issue_date)) {
      if (!doc.available || doc.issue_date !== meta.learn_map_issue_date) {
        return { ok: false, reason: 'issue_date_mismatch', retryable: true };
      }
    } else if (meta.learn_map_issue_date === null && doc.available) {
      return { ok: false, reason: 'availability_mismatch', retryable: true };
    }
  }
  if (!doc.available) {
    return { ok: true, available: false, doc };
  }
  if (!isValidDateStr(doc.issue_date) || !doc.issue || typeof doc.issue !== 'object') {
    return { ok: false, reason: 'invalid_issue', retryable: false };
  }
  if (!Array.isArray(doc.issue.subtopics) || !Array.isArray(doc.issue.top_takeaways) || !Array.isArray(doc.issue.keyword_index)) {
    return { ok: false, reason: 'invalid_issue_structure', retryable: false };
  }
  for (let i = 0; i < doc.issue.subtopics.length; i++) {
    const st = doc.issue.subtopics[i];
    if (!st || typeof st !== 'object' || FIXED_SUBTOPIC_IDS.indexOf(st.id) === -1 || !Array.isArray(st.articles)) {
      return { ok: false, reason: 'invalid_subtopic', retryable: false };
    }
  }
  return { ok: true, available: true, doc };
}

/* ---------- 纯 DOM 构建原语（0 innerHTML / 0 outerHTML） ---------- */
function createEl(doc, tag, attrs, children) {
  const node = doc.createElement(tag);
  if (attrs) {
    const keys = Object.keys(attrs);
    for (let i = 0; i < keys.length; i++) {
      const k = keys[i];
      const v = attrs[k];
      if (v === null || v === undefined || v === false) continue;
      if (k === 'className') node.className = v;
      else if (k === 'textContent') node.textContent = String(v);
      else if (k === 'hidden') node.hidden = Boolean(v);
      else node.setAttribute(k, v === true ? '' : String(v));
    }
  }
  if (children) {
    for (let i = 0; i < children.length; i++) {
      const c = children[i];
      if (c === null || c === undefined || c === false) continue;
      if (typeof c === 'string') node.appendChild(doc.createTextNode(c));
      else node.appendChild(c);
    }
  }
  return node;
}

function createLucideSvg(doc, cls, shapes) {
  const svg = doc.createElementNS
    ? doc.createElementNS(SVG_NS, 'svg')
    : doc.createElement('svg');
  svg.setAttribute('class', cls);
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.6');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  for (let i = 0; i < shapes.length; i++) {
    const [tag, attrs] = shapes[i];
    const part = doc.createElementNS ? doc.createElementNS(SVG_NS, tag) : doc.createElement(tag);
    const keys = Object.keys(attrs);
    for (let j = 0; j < keys.length; j++) {
      part.setAttribute(keys[j], attrs[keys[j]]);
    }
    svg.appendChild(part);
  }
  return svg;
}

function createLearnMapIcon(doc) {
  return createLucideSvg(doc, 'ico ico-learn', [
    ['polygon', { points: '3 6 9 3 15 6 21 3 21 18 15 21 9 18 3 21' }],
    ['line', { x1: '9', x2: '9', y1: '3', y2: '18' }],
    ['line', { x1: '15', x2: '15', y1: '6', y2: '21' }],
  ]);
}

function createBackIcon(doc) {
  return createLucideSvg(doc, 'ico ico-back', [
    ['path', { d: 'm12 19-7-7 7-7' }],
    ['path', { d: 'M19 12H5' }],
  ]);
}

function createExtLinkIcon(doc) {
  return createLucideSvg(doc, 'ico ico-link', [
    ['path', { d: 'M15 3h6v6' }],
    ['path', { d: 'M10 14 21 3' }],
    ['path', { d: 'M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6' }],
  ]);
}

function formatShortPubDate(raw) {
  const s = String(raw || '').trim();
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
  return m ? `${m[2]}-${m[3]}` : s;
}

/**
 * 构建完整 `#view-learn` DOM 树（纯 DOM + textContent，0 innerHTML，专属 data-learn-id）。
 * 严禁读取登录态/收藏/已读态，确保匿名与登录态输出逐字节一致。
 */
function buildLearnViewDOM(doc, state) {
  const { loading, errorMsg, issueDoc, offShelfAids } = state || {};
  const offSet = offShelfAids instanceof Set ? offShelfAids : new Set();

  const backBtn = createEl(doc, 'button', {
    type: 'button',
    className: 'learn-back',
    id: 'learnBack',
    'data-learn-back': '1',
    'aria-label': '返回',
  }, [createBackIcon(doc)]);

  const titleEl = createEl(doc, 'h1', { className: 'learn-page-title', textContent: '学习地图' });

  const metaParts = [];
  if (issueDoc && issueDoc.available && isValidDateStr(issueDoc.issue_date)) {
    metaParts.push(createEl(doc, 'span', {
      className: 'learn-issue-date',
      textContent: `期次 ${issueDoc.issue_date}`,
    }));
  }
  metaParts.push(createEl(doc, 'span', {
    className: 'learn-trial-tag',
    textContent: 'AI 与开发 · 2 周试跑',
  }));
  const headActs = createEl(doc, 'div', { className: 'learn-head-acts' }, metaParts);
  const headRow = createEl(doc, 'div', { className: 'learn-head-row' }, [backBtn, titleEl, headActs]);
  const topBar = createEl(doc, 'header', { className: 'learn-top' }, [
    createEl(doc, 'div', { className: 'learn-top-inner' }, [headRow]),
  ]);

  let liveText = '';
  if (loading) liveText = '正在加载学习地图…';
  else if (errorMsg) liveText = errorMsg;
  else if (issueDoc && issueDoc.available) liveText = `已加载 ${issueDoc.issue_date} 学习地图`;
  else liveText = '当前暂无可展示的学习地图期次';

  const liveRegion = createEl(doc, 'div', {
    className: 'sr-only',
    role: 'status',
    'aria-live': 'polite',
    id: 'learnLiveStatus',
    textContent: liveText,
  });

  const mainChildren = [liveRegion];

  if (loading) {
    mainChildren.push(createEl(doc, 'div', {
      className: 'learn-empty',
      'data-learn-loading': '1',
      role: 'status',
    }, [
      createEl(doc, 'p', { className: 'learn-empty-text', textContent: '正在加载本周 AI 与开发学习地图…' }),
    ]));
  } else if (errorMsg) {
    mainChildren.push(createEl(doc, 'div', {
      className: 'learn-empty',
      'data-learn-error': '1',
      role: 'status',
    }, [
      createEl(doc, 'h2', { className: 'learn-empty-title', textContent: '暂时无法加载学习地图' }),
      createEl(doc, 'p', { className: 'learn-empty-text', textContent: errorMsg }),
      createEl(doc, 'button', {
        type: 'button',
        className: 'learn-btn',
        'data-learn-back': '1',
        textContent: '返回频道',
      }),
    ]));
  } else if (!issueDoc || !issueDoc.available || !issueDoc.issue) {
    mainChildren.push(createEl(doc, 'div', {
      className: 'learn-empty',
      'data-learn-empty': '1',
      role: 'status',
    }, [
      createEl(doc, 'h2', { className: 'learn-empty-title', textContent: '本期学习地图暂未发布' }),
      createEl(doc, 'p', {
        className: 'learn-empty-text',
        textContent: '本页为 2 周只读试跑公开静态页，仅在当期公开长文核验通过后展示；主站频道与博主流照常更新。',
      }),
      createEl(doc, 'button', {
        type: 'button',
        className: 'learn-btn',
        'data-learn-back': '1',
        textContent: '返回频道',
      }),
    ]));
  } else {
    const issue = issueDoc.issue;
    const subtopicById = Object.create(null);
    for (let i = 0; i < issue.subtopics.length; i++) {
      const st = issue.subtopics[i];
      if (st && st.id) subtopicById[st.id] = st;
    }

    // 1. 子主题快速跳转条（0 药丸，纯文字 + tabular-nums 计数）
    const jumpBtns = FIXED_SUBTOPICS.map((spec) => {
      const st = subtopicById[spec.id];
      const count = st && Array.isArray(st.articles) ? st.articles.length : 0;
      return createEl(doc, 'button', {
        type: 'button',
        className: 'learn-jump',
        'data-learn-jump-topic': spec.id,
      }, [
        createEl(doc, 'span', { className: 'learn-jump-id', textContent: spec.id }),
        createEl(doc, 'span', { className: 'learn-jump-name', textContent: spec.name }),
        createEl(doc, 'span', { className: 'learn-jump-cnt', textContent: String(count) }),
      ]);
    });
    mainChildren.push(createEl(doc, 'nav', {
      className: 'learn-jumps',
      'aria-label': '子主题索引',
    }, jumpBtns));

    // 2. 顶部要点（0-2 条，不足留空不凑数）
    if (Array.isArray(issue.top_takeaways) && issue.top_takeaways.length > 0) {
      const tkList = issue.top_takeaways.slice(0, 2).map((tk, idx) => {
        const refBtns = (Array.isArray(tk.evidence_aids) ? tk.evidence_aids : []).map((aid) => (
          createEl(doc, 'button', {
            type: 'button',
            className: 'learn-aid-ref',
            'data-learn-jump-aid': String(aid),
            textContent: String(aid),
          })
        ));
        return createEl(doc, 'article', {
          className: 'learn-takeaway',
          'data-learn-takeaway': String(tk.id || `TK${idx + 1}`),
        }, [
          createEl(doc, 'div', { className: 'learn-tk-head' }, [
            createEl(doc, 'span', { className: 'learn-tk-no', textContent: String(idx + 1).padStart(2, '0') }),
            createEl(doc, 'h3', { className: 'learn-tk-title', textContent: String(tk.title || '') }),
          ]),
          createEl(doc, 'p', { className: 'learn-tk-why', textContent: String(tk.why_now || '') }),
          refBtns.length ? createEl(doc, 'div', { className: 'learn-ref-row' }, refBtns) : null,
        ]);
      });
      mainChildren.push(createEl(doc, 'section', {
        className: 'learn-takeaways-sec',
        'aria-label': '本期要点',
      }, [
        createEl(doc, 'div', { className: 'learn-sec-head' }, [
          createEl(doc, 'h2', { className: 'learn-sec-title', textContent: '本期要点' }),
        ]),
        createEl(doc, 'div', { className: 'learn-takeaways-grid' }, tkList),
      ]));
    }

    // 3. 固定 5 子主题（T1-T5，空节点诚实留空不凑数）
    for (let i = 0; i < FIXED_SUBTOPICS.length; i++) {
      const spec = FIXED_SUBTOPICS[i];
      const st = subtopicById[spec.id] || { id: spec.id, name: spec.name, evolution_summary: null, articles: [] };
      const articles = Array.isArray(st.articles) ? st.articles : [];
      const secChildren = [
        createEl(doc, 'div', { className: 'learn-topic-head' }, [
          createEl(doc, 'span', { className: 'learn-topic-code', textContent: spec.id }),
          createEl(doc, 'h2', { className: 'learn-topic-title', textContent: FIXED_SUBTOPIC_NAME_MAP[spec.id] }),
          createEl(doc, 'span', { className: 'learn-topic-cnt', textContent: `${articles.length} 篇` }),
        ]),
      ];

      if (typeof st.evolution_summary === 'string' && st.evolution_summary.trim()) {
        secChildren.push(createEl(doc, 'p', {
          className: 'learn-evo',
          textContent: st.evolution_summary.trim(),
        }));
      }

      if (!articles.length) {
        secChildren.push(createEl(doc, 'p', {
          className: 'learn-topic-empty',
          textContent: '本期该子主题暂无入选长文。',
        }));
      } else {
        const cards = articles.map((art) => {
          const aid = String(art.aid || '');
          const safeUrl = strictPublicHttpsUrl(art.article_url);
          const isOffShelf = offSet.has(aid);
          const metaRow = createEl(doc, 'div', { className: 'learn-card-meta' }, [
            createEl(doc, 'span', { className: 'learn-card-aid', textContent: aid }),
            createEl(doc, 'span', { className: 'learn-card-src', textContent: String(art.source_name || '') }),
            createEl(doc, 'span', { className: 'learn-card-date', textContent: formatShortPubDate(art.published_at) }),
            typeof art.quote_para_idx === 'number'
              ? createEl(doc, 'span', { className: 'learn-card-para', textContent: `P${art.quote_para_idx}` })
              : null,
          ]);

          const actChildren = [];
          if (!isOffShelf) {
            actChildren.push(createEl(doc, 'button', {
              type: 'button',
              className: 'learn-btn learn-btn-primary',
              'data-learn-open': aid,
              textContent: '站内阅读',
            }));
          } else {
            actChildren.push(createEl(doc, 'span', {
              className: 'learn-offshelf-note',
              textContent: '站内已下架',
            }));
          }
          if (safeUrl) {
            const linkEl = createEl(doc, 'a', {
              className: isOffShelf ? 'learn-btn learn-btn-primary learn-ext-link' : 'learn-btn learn-ext-link',
              href: safeUrl,
              target: '_blank',
              rel: 'noopener noreferrer',
              'data-learn-ext': aid,
            }, [
              createEl(doc, 'span', { textContent: isOffShelf ? '打开原文' : '原文链接' }),
              createExtLinkIcon(doc),
            ]);
            actChildren.push(linkEl);
          }

          return createEl(doc, 'article', {
            className: 'learn-card',
            'data-learn-id': aid,
            tabindex: '-1',
          }, [
            metaRow,
            createEl(doc, 'h3', { className: 'learn-card-title', textContent: String(art.title || '') }),
            createEl(doc, 'blockquote', { className: 'learn-quote', textContent: String(art.quote || '') }),
            createEl(doc, 'p', { className: 'learn-insight', textContent: String(art.insight || '') }),
            createEl(doc, 'div', { className: 'learn-card-acts' }, actChildren),
          ]);
        });
        secChildren.push(createEl(doc, 'div', { className: 'learn-cards' }, cards));
      }

      mainChildren.push(createEl(doc, 'section', {
        className: 'learn-topic-sec',
        id: `learn-topic-${spec.id}`,
        'data-learn-subtopic': spec.id,
        'aria-label': FIXED_SUBTOPIC_NAME_MAP[spec.id],
      }, secChildren));
    }

    // 4. 关键词索引
    if (Array.isArray(issue.keyword_index) && issue.keyword_index.length > 0) {
      const kwRows = issue.keyword_index.map((kw, idx) => {
        const refBtns = (Array.isArray(kw.aids) ? kw.aids : []).map((aid) => (
          createEl(doc, 'button', {
            type: 'button',
            className: 'learn-aid-ref',
            'data-learn-jump-aid': String(aid),
            textContent: String(aid),
          })
        ));
        return createEl(doc, 'div', {
          className: 'learn-kw-row',
          'data-learn-kw': String(kw.id || `KW${idx + 1}`),
        }, [
          createEl(doc, 'div', { className: 'learn-kw-term', textContent: String(kw.keyword || '') }),
          createEl(doc, 'div', { className: 'learn-kw-body' }, [
            createEl(doc, 'p', { className: 'learn-kw-brief', textContent: String(kw.brief || '') }),
            refBtns.length ? createEl(doc, 'div', { className: 'learn-ref-row' }, refBtns) : null,
          ]),
        ]);
      });
      mainChildren.push(createEl(doc, 'section', {
        className: 'learn-kw-sec',
        'aria-label': '关键词索引',
      }, [
        createEl(doc, 'div', { className: 'learn-sec-head' }, [
          createEl(doc, 'h2', { className: 'learn-sec-title', textContent: '关键词索引' }),
        ]),
        createEl(doc, 'div', { className: 'learn-kw-list' }, kwRows),
      ]));
    }

    // 5. 页脚声明
    mainChildren.push(createEl(doc, 'footer', { className: 'learn-foot' }, [
      createEl(doc, 'span', {
        className: 'learn-foot-note',
        textContent: '公开静态试跑页（截止 2027-01-10）· 仅基于当期公开长文原段生成，零个性化追踪',
      }),
      createEl(doc, 'button', {
        type: 'button',
        className: 'learn-btn',
        'data-learn-back': '1',
        textContent: '返回频道',
      }),
    ]));
  }

  const mainEl = createEl(doc, 'div', { className: 'learn-main' }, mainChildren);
  const shellEl = createEl(doc, 'div', { className: 'learn-shell' }, [topBar, mainEl]);
  return createEl(doc, 'div', { className: 'sub learn-sub' }, [shellEl]);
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
  const fetchFn = (ctx && ctx.fetch) || (typeof fetch === 'function' ? fetch : null);
  const nowMsFn = () => {
    if (ctx && typeof ctx.nowMs === 'function') return ctx.nowMs();
    if (ctx && ctx.now instanceof Date) return ctx.now.getTime();
    return Date.now();
  };
  const docObj = (ctx && ctx.document) || (typeof document !== 'undefined' ? document : null);
  const winObj = (ctx && ctx.window) || (typeof window !== 'undefined' ? window : null);

  let cachedDoc = null;
  let cachedPubId = null;
  let cachedDigest = null;
  let reqSeq = 0;
  let expiryTimer = null;
  let articleByAid = new Map();
  let offShelfAids = new Set();
  let isLoading = false;
  let lastError = '';

  function currentMeta() {
    return (ctx && typeof ctx.getMeta === 'function') ? ctx.getMeta() : null;
  }

  function isViewActive() {
    return Boolean(el && el.classList && el.classList.contains('on'));
  }

  function clearDOM() {
    if (!el) return;
    if (typeof el.replaceChildren === 'function') el.replaceChildren();
    else while (el.firstChild) el.removeChild(el.firstChild);
  }

  function rebuildArticleIndex(issueDoc) {
    articleByAid = new Map();
    if (!issueDoc || !issueDoc.available || !issueDoc.issue || !Array.isArray(issueDoc.issue.subtopics)) return;
    for (let i = 0; i < issueDoc.issue.subtopics.length; i++) {
      const st = issueDoc.issue.subtopics[i];
      const arts = st && Array.isArray(st.articles) ? st.articles : [];
      for (let j = 0; j < arts.length; j++) {
        const a = arts[j];
        if (a && typeof a.aid === 'string') {
          articleByAid.set(a.aid, {
            aid: a.aid,
            itemId: typeof a.item_id === 'string' ? a.item_id : '',
            safeUrl: strictPublicHttpsUrl(a.article_url),
          });
        }
      }
    }
  }

  function paint() {
    if (!el || !docObj) return;
    if (isLearnMapExpired(nowMsFn())) {
      clearDOM();
      return;
    }
    const tree = buildLearnViewDOM(docObj, {
      loading: isLoading,
      errorMsg: lastError,
      issueDoc: cachedDoc,
      offShelfAids,
    });
    if (typeof el.replaceChildren === 'function') el.replaceChildren(tree);
    else {
      clearDOM();
      el.appendChild(tree);
    }
  }

  function clearExpiryTimer() {
    if (expiryTimer !== null) {
      clearTimeout(expiryTimer);
      expiryTimer = null;
    }
  }

  function handleExpiry() {
    clearExpiryTimer();
    reqSeq++;
    cachedDoc = null;
    cachedPubId = null;
    cachedDigest = null;
    articleByAid = new Map();
    offShelfAids = new Set();
    isLoading = false;
    lastError = '';
    clearDOM();
    if (ctx && typeof ctx.onLearnExpired === 'function') ctx.onLearnExpired();
    if (ctx && typeof ctx.syncLearnEntries === 'function') ctx.syncLearnEntries();
  }

  function checkExpiry() {
    if (isLearnMapExpired(nowMsFn())) {
      handleExpiry();
      return true;
    }
    return false;
  }

  function scheduleExpiryTimer() {
    clearExpiryTimer();
    const remain = msUntilExpiry(nowMsFn());
    if (remain <= 0) {
      handleExpiry();
      return;
    }
    const delay = Math.min(remain, MAX_TIMER_DELAY_MS);
    expiryTimer = setTimeout(() => {
      expiryTimer = null;
      if (!checkExpiry()) scheduleExpiryTimer();
    }, delay);
    if (expiryTimer && typeof expiryTimer.unref === 'function') expiryTimer.unref();
  }

  async function fetchOnce(fresh) {
    if (!fetchFn) throw new Error('fetch_unavailable');
    const url = `${dataBase}/learn-map.json${fresh ? `?t=${nowMsFn()}` : ''}`;
    const res = await fetchFn(url, fresh ? { cache: 'no-store' } : undefined);
    if (!res || !res.ok) throw new Error(`learn-map HTTP ${res ? res.status : 'error'}`);
    const rawText = typeof res.text === 'function'
      ? await res.text()
      : JSON.stringify(await res.json());
    const parsed = JSON.parse(rawText);
    return { rawText, parsed };
  }

  async function open(opts = {}) {
    if (checkExpiry()) return null;
    const meta = currentMeta();
    const forceFresh = Boolean(opts.fresh);

    // meta.learn_map_issue_date 为空（空壳/未启用）时 0 请求直接展示诚实空态
    if (meta && !isValidDateStr(meta.learn_map_issue_date)) {
      reqSeq++;
      cachedDoc = null;
      cachedPubId = meta.publication_id || null;
      cachedDigest = meta.learn_map_digest || null;
      articleByAid = new Map();
      offShelfAids = new Set();
      isLoading = false;
      lastError = '';
      paint();
      return null;
    }

    // 命中当前同版缓存（publication_id 与 learn_map_digest 一致）直接渲染，不重复请求
    if (
      !forceFresh &&
      cachedDoc &&
      meta &&
      cachedPubId === (meta.publication_id || null) &&
      cachedDigest === (meta.learn_map_digest || null)
    ) {
      isLoading = false;
      lastError = '';
      paint();
      return cachedDoc;
    }

    const seq = ++reqSeq;
    isLoading = true;
    lastError = '';
    paint();

    try {
      let attempt = await fetchOnce(forceFresh);
      if (seq !== reqSeq) return null;
      if (checkExpiry()) return null;

      let liveMeta = currentMeta();
      let verdict = validateLearnMapDoc(attempt.parsed, liveMeta, {
        rawText: attempt.rawText,
        nowMs: nowMsFn(),
      });

      // 同日错版 / 摘要不匹配：最多 1 次无缓存重取
      if (!verdict.ok && verdict.retryable && !forceFresh) {
        attempt = await fetchOnce(true);
        if (seq !== reqSeq) return null;
        if (checkExpiry()) return null;
        liveMeta = currentMeta();
        verdict = validateLearnMapDoc(attempt.parsed, liveMeta, {
          rawText: attempt.rawText,
          nowMs: nowMsFn(),
        });
      }

      if (seq !== reqSeq) return null;
      if (!verdict.ok) {
        if (verdict.reason === 'expired') {
          handleExpiry();
          return null;
        }
        cachedDoc = null;
        cachedPubId = null;
        cachedDigest = null;
        articleByAid = new Map();
        offShelfAids = new Set();
        isLoading = false;
        lastError = '当前学习地图数据版本尚未对齐，请稍后刷新重试。';
        paint();
        return null;
      }

      cachedDoc = verdict.doc;
      cachedPubId = liveMeta ? (liveMeta.publication_id || null) : (verdict.doc.publication_id || null);
      cachedDigest = liveMeta ? (liveMeta.learn_map_digest || null) : null;
      offShelfAids = new Set();
      rebuildArticleIndex(cachedDoc);
      isLoading = false;
      lastError = '';
      paint();
      return cachedDoc;
    } catch {
      if (seq !== reqSeq) return null;
      if (checkExpiry()) return null;
      cachedDoc = null;
      cachedPubId = null;
      cachedDigest = null;
      articleByAid = new Map();
      isLoading = false;
      lastError = '网络或静态数据暂时不可用，请稍后再试。';
      paint();
      return null;
    }
  }

  function onPublicationChange(nextMeta) {
    reqSeq++;
    cachedDoc = null;
    cachedPubId = null;
    cachedDigest = null;
    articleByAid = new Map();
    offShelfAids = new Set();
    isLoading = false;
    lastError = '';
    if (checkExpiry()) return;
    if (isViewActive()) {
      if (nextMeta && isValidDateStr(nextMeta.learn_map_issue_date)) {
        open({ fresh: true });
      } else {
        paint();
      }
    }
  }

  function restore(snapshot) {
    if (!snapshot || !el || !isViewActive()) return;
    const sub = el.querySelector ? el.querySelector('.learn-sub') : null;
    if (!sub) return;
    const aid = snapshot.aid;
    const card = aid && sub.querySelectorAll
      ? Array.from(sub.querySelectorAll('[data-learn-id]')).find((n) => n.getAttribute('data-learn-id') === aid)
      : null;
    if (card && typeof snapshot.y === 'number' && typeof card.getBoundingClientRect === 'function' && typeof sub.getBoundingClientRect === 'function') {
      const top = sub.scrollTop + card.getBoundingClientRect().top - sub.getBoundingClientRect().top - snapshot.y;
      sub.scrollTop = Math.max(0, Math.min(top, Math.max(0, (sub.scrollHeight || 0) - (sub.clientHeight || 0))));
    } else if (typeof snapshot.top === 'number') {
      sub.scrollTop = Math.max(0, snapshot.top);
    }
    const focusTarget = (card && card.querySelector && card.querySelector('[data-learn-open]')) || card;
    if (focusTarget && typeof focusTarget.focus === 'function') {
      focusTarget.focus({ preventScroll: true });
    }
  }

  function scrollToTopic(topicId) {
    if (!el || !el.querySelector) return;
    const target = el.querySelector(`[data-learn-subtopic="${topicId}"]`);
    const sub = el.querySelector('.learn-sub');
    const bar = el.querySelector('.learn-top');
    if (target && sub && typeof target.getBoundingClientRect === 'function' && typeof sub.getBoundingClientRect === 'function') {
      const barBottom = bar && typeof bar.getBoundingClientRect === 'function' ? bar.getBoundingClientRect().bottom : 0;
      const top = sub.scrollTop + target.getBoundingClientRect().top - barBottom - 10;
      if (typeof sub.scrollTo === 'function') sub.scrollTo({ behavior: 'smooth', top: Math.max(0, top) });
      else sub.scrollTop = Math.max(0, top);
    }
  }

  function jumpToAid(aid) {
    if (!el || !el.querySelectorAll) return;
    const card = Array.from(el.querySelectorAll('[data-learn-id]')).find((n) => n.getAttribute('data-learn-id') === aid);
    if (!card) return;
    if (typeof card.scrollIntoView === 'function') card.scrollIntoView({ block: 'center', behavior: 'smooth' });
    if (typeof card.focus === 'function') card.focus({ preventScroll: true });
  }

  if (el && el.addEventListener) {
    el.addEventListener('click', async (event) => {
      const target = event.target;
      if (!target || typeof target.closest !== 'function') return;

      const back = target.closest('[data-learn-back]');
      if (back) {
        if (ctx && typeof ctx.leaveLearn === 'function') ctx.leaveLearn();
        return;
      }
      const topicJump = target.closest('[data-learn-jump-topic]');
      if (topicJump) {
        scrollToTopic(topicJump.getAttribute('data-learn-jump-topic'));
        return;
      }
      const aidJump = target.closest('[data-learn-jump-aid]');
      if (aidJump) {
        jumpToAid(aidJump.getAttribute('data-learn-jump-aid'));
        return;
      }
      const openBtn = target.closest('[data-learn-open]');
      if (openBtn) {
        if (checkExpiry()) return;
        const aid = openBtn.getAttribute('data-learn-open');
        const info = articleByAid.get(aid);
        if (!info || !info.itemId) return;
        const sub = el.querySelector ? el.querySelector('.learn-sub') : null;
        const card = openBtn.closest('[data-learn-id]');
        const learnCard = sub && card && typeof card.getBoundingClientRect === 'function' && typeof sub.getBoundingClientRect === 'function'
          ? { aid, top: sub.scrollTop, y: card.getBoundingClientRect().top - sub.getBoundingClientRect().top }
          : { aid, top: sub ? sub.scrollTop : 0, y: 0 };
        if (ctx && typeof ctx.openItem === 'function') {
          let result = null;
          try {
            result = await ctx.openItem(info.itemId, {
              learnCard,
              silentMissing: Boolean(info.safeUrl),
              detailed: true,
            });
          } catch {
            result = { ok: false, state: 'network_error' };
          }
          const ok = result && typeof result === 'object' ? Boolean(result.ok) : Boolean(result);
          const state = result && typeof result === 'object' ? result.state : (ok ? 'in_site' : 'off_shelf');
          if (!ok && state === 'off_shelf') {
            offShelfAids.add(aid);
            paint();
            if (ctx && typeof ctx.toast === 'function') {
              ctx.toast(info.safeUrl ? '该文站内已下架，可点击卡片「打开原文」' : '该文站内已下架');
            }
          } else if (!ok && state === 'network_error') {
            if (ctx && typeof ctx.toast === 'function') ctx.toast('暂时没连上 · 请稍后重试');
          }
        }
      }
    });
  }

  function onVisibilityChange() {
    if (docObj && docObj.hidden) return;
    if (!checkExpiry() && ctx && typeof ctx.syncLearnEntries === 'function') {
      ctx.syncLearnEntries();
    }
  }

  function onPageShow() {
    if (!checkExpiry() && ctx && typeof ctx.syncLearnEntries === 'function') {
      ctx.syncLearnEntries();
    }
  }

  if (docObj && typeof docObj.addEventListener === 'function') {
    docObj.addEventListener('visibilitychange', onVisibilityChange);
  }
  if (winObj && typeof winObj.addEventListener === 'function') {
    winObj.addEventListener('pageshow', onPageShow);
  }

  // 时点 1（冷启动）+ 时点 5（跨午夜/到期定时器）：严格 0 次 data/learn-map.json 请求
  if (!checkExpiry()) {
    scheduleExpiryTimer();
  }

  return {
    open,
    onPublicationChange,
    restore,
    checkExpiry,
    handleExpiry,
    getCachedDoc: () => cachedDoc,
    dispose: () => {
      clearExpiryTimer();
      if (docObj && typeof docObj.removeEventListener === 'function') {
        docObj.removeEventListener('visibilitychange', onVisibilityChange);
      }
      if (winObj && typeof winObj.removeEventListener === 'function') {
        winObj.removeEventListener('pageshow', onPageShow);
      }
    },
  };
}

const api = {
  LEARN_MAP_SCHEMA,
  LEARN_MAP_EXPIRES_AT,
  LEARN_MAP_EXPIRES_MS,
  FIXED_SUBTOPICS,
  FIXED_SUBTOPIC_IDS,
  FIXED_SUBTOPIC_NAME_MAP,
  parseLearnHash,
  isLearnMapExpired,
  msUntilExpiry,
  shouldShowBriefLearnEntry,
  shouldShowDeskLearnEntry,
  strictPublicHttpsUrl,
  sha256HexSync,
  canonicalJsonString,
  validateLearnMapDoc,
  createLearnMapIcon,
  buildLearnViewDOM,
  mount,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = api;
}
if (typeof window !== 'undefined') {
  window.RebangLearnMap = api;
  register('learn', mount);
}
})();

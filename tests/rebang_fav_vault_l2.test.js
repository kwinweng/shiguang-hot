'use strict';
/**
 * 拾光资讯 item:925 L2 前端私库客户端与诚实降级态 Node 单元测试。
 */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { dirname, join } = require('node:path');

const ROOT = join(dirname(__filename), '..');
const FavVault = require(join(ROOT, 'web-v11/features/fav_vault.js'));
const Favorites = require(join(ROOT, 'web-v11/features/favorites.js'));

function makeStorage(initial = {}) {
  const data = { ...initial };
  return {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null),
    setItem: (k, v) => { data[k] = String(v); },
    removeItem: (k) => { delete data[k]; },
    _data: data,
  };
}

function jsonResp(status, body, contentType = 'application/json; charset=utf-8') {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (name) => (String(name).toLowerCase() === 'content-type' ? contentType : null) },
    json: async () => body,
  };
}

function htmlResp(status, text = '<html>404 Not Found</html>') {
  return {
    ok: false,
    status,
    headers: { get: (name) => (String(name).toLowerCase() === 'content-type' ? 'text/html; charset=utf-8' : null) },
    json: async () => { throw new SyntaxError('Unexpected token <'); },
    text: async () => text,
  };
}

test('M11：匿名访客 initIfHinted 发起 0 次请求；404 HTML 未部署静默回退本机且无错误态', async () => {
  const calls = [];
  const storage = makeStorage();
  const vault = FavVault.createVaultClient({
    storage,
    fetch: async (url, init) => {
      calls.push({ url, init });
      return htmlResp(404);
    },
  });

  // 匿名访客日常浏览：无 hint 时 initIfHinted 不发任何请求
  const initRes = await vault.initIfHinted();
  assert.equal(initRes, null);
  assert.equal(calls.length, 0);

  // 打开收藏页按需探测：遇到 nginx 404 HTML 静默降级为 unavailable，不报 serviceError
  const probe = await vault.probeStatus();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/fav/v1/auth/status');
  assert.equal(probe.unavailable, true);
  assert.equal(vault.availability, 'unavailable');
  assert.equal(vault.authenticated, false);
  assert.equal(vault.serviceError, false);
});

test('M11：已标记登录态遇 5xx 或断网时保留 hint 并标记 serviceError（不显示空列表）', async () => {
  const storage = makeStorage({ [FavVault.HINT_STORAGE_KEY]: '1' });
  const events = [];
  const vault = FavVault.createVaultClient({
    storage,
    fetch: async () => jsonResp(503, { error: 'SERVER_BUSY' }),
  });
  vault.subscribe((ev) => events.push(ev));

  const res = await vault.initIfHinted();
  assert.equal(res.ok, false);
  assert.equal(vault.serviceError, true);
  assert.equal(storage.getItem(FavVault.HINT_STORAGE_KEY), '1');
  assert.ok(events.includes('service_error'));
});

test('完整度标签严格对齐诚实口径（全量/原文/图 X/Y、图 0/N、待译、仅预览、仅链接、关键图缺失、未核验旧卡）', () => {
  assert.equal(
    FavVault.completenessLabel({ completeness: 'full_body', orig_status: 'saved', media_saved_count: 5, media_total_count: 5 }),
    '已存正文 · 原文已存 · 图 5/5',
  );
  assert.equal(
    FavVault.completenessLabel({ completeness: 'full_body', orig_status: 'saved', media_saved_count: 0, media_total_count: 2 }),
    '已存正文 · 原文已存 · 图 0/2',
  );
  assert.equal(
    FavVault.completenessLabel({ completeness: 'full_body', orig_status: 'not_applicable', media_saved_count: 0, media_total_count: 3 }),
    '已存正文 · 图 0/3',
  );
  assert.equal(FavVault.completenessLabel({ completeness: 'body_pending' }), '正文待译，仅存摘要');
  assert.equal(FavVault.completenessLabel({ completeness: 'preview_only' }), '仅存预览');
  assert.equal(FavVault.completenessLabel({ completeness: 'link_only' }), '仅存链接');
  assert.equal(FavVault.completenessLabel({ completeness: 'media_only_missing' }), '关键图未存，仅书签');
  assert.equal(FavVault.completenessLabel({ completeness: 'legacy_card' }), '本机旧卡（未核验）');
  assert.equal(FavVault.completenessLabel({ completeness: 'pending_reconcile' }), '待核对');
});

test('登录、状态同步、显式 save / trash / 撤销恢复与 409 IN_TRASH / 410 NOT_IN_SITE / 507 / 断网 / 401 全链路', async () => {
  const storage = makeStorage();
  const requests = [];
  const events = [];
  let mode = 'normal';

  const vault = FavVault.createVaultClient({
    storage,
    fetch: async (url, init) => {
      const body = init && init.body ? JSON.parse(init.body) : null;
      requests.push({ method: init.method, url, body, credentials: init.credentials });

      if (url === '/api/fav/v1/auth/login') {
        return jsonResp(200, { authenticated: true, device_label: 'test', server_rev: 1 });
      }
      if (url === '/api/fav/v1/auth/status') {
        return jsonResp(200, {
          authenticated: true,
          server_rev: 2,
          last_local_backup_at: '2026-12-23T14:00:00+08:00',
          disk_guard: { active: false },
        });
      }
      if (url === '/api/fav/v1/state') {
        return jsonResp(200, {
          server_rev: 2,
          items: [
            {
              favorite_id: 'fav_000000000000000000000001',
              item_type: 'news',
              item_id: 'mit-news-ai:s1',
              canonical_url: 'https://example.test/s1',
              state: 'active',
              rev: 1,
              completeness: 'full_body',
            },
          ],
        });
      }
      if (url === '/api/fav/v1/ops/save') {
        assert.ok(body && typeof body.op_id === 'string' && body.op_id.length > 4);
        if (mode === 'in_trash') {
          return jsonResp(409, {
            error: 'IN_TRASH',
            favorite_id: 'fav_000000000000000000000002',
            rev: 3,
            state: 'trashed',
          });
        }
        if (mode === 'not_in_site' && !body.fallback_card) {
          return jsonResp(410, { error: 'NOT_IN_SITE', message: 'missing' });
        }
        if (mode === 'disk_guard') {
          return jsonResp(507, { error: 'DISK_GUARD_ACTIVE' });
        }
        if (mode === 'offline') {
          throw new Error('network down');
        }
        if (mode === 'expired') {
          return jsonResp(401, { error: 'UNAUTHORIZED' });
        }
        return jsonResp(200, {
          favorite_id: 'fav_000000000000000000000003',
          item_type: body.item_type,
          item_id: body.item_id,
          canonical_url: body.canonical_url || '',
          state: 'active',
          rev: 1,
          completeness: body.fallback_card ? 'legacy_card' : 'full_body',
          orig_status: body.fallback_card ? 'not_applicable' : 'saved',
          media_saved_count: body.fallback_card ? 0 : 2,
          media_total_count: body.fallback_card ? 0 : 2,
          title: '保存标题',
          captured_at: '2026-12-23T14:10:00+08:00',
          already_saved: false,
          server_rev: 3,
        });
      }
      if (url === '/api/fav/v1/ops/trash') {
        return jsonResp(200, {
          favorite_id: body.favorite_id,
          state: 'trashed',
          rev: body.expected_rev + 1,
          server_rev: 4,
        });
      }
      if (url === '/api/fav/v1/ops/restore') {
        return jsonResp(200, {
          favorite_id: body.favorite_id,
          state: 'active',
          rev: body.expected_rev + 1,
          server_rev: 5,
        });
      }
      return jsonResp(404, { error: 'NOT_FOUND' });
    },
  });
  vault.subscribe((ev) => events.push(ev));

  // 登录成功：绝不保存密码到 storage，只记 hint
  const loginRes = await vault.login('secret-long-passphrase-925');
  assert.equal(loginRes.ok, true);
  assert.equal(vault.authenticated, true);
  assert.equal(storage.getItem(FavVault.HINT_STORAGE_KEY), '1');
  assert.ok(!JSON.stringify(storage._data).includes('secret-long-passphrase'));
  assert.equal(vault.isActive('mit-news-ai:s1'), true);

  // 已收藏条目点击走显式 /ops/trash，附 6 秒撤销按钮走 /ops/restore
  const toasts = [];
  const toastFn = (msg, opts) => toasts.push({ msg, opts });
  const trashOut = await Favorites.performFavoriteAction(
    { id: 'mit-news-ai:s1', kind: 'news', url: 'https://example.test/s1' },
    { vault, storage, toast: toastFn },
  );
  assert.equal(trashOut.ok, true);
  assert.equal(trashOut.on, false);
  assert.equal(vault.isActive('mit-news-ai:s1'), false);
  assert.equal(toasts[0].opts.duration, 6000);
  assert.equal(toasts[0].opts.actionLabel, '撤销');
  await toasts[0].opts.onAction();
  assert.equal(vault.isActive('mit-news-ai:s1'), true);

  // 往日热搜 save 自动带 hot_date 与 canonical_url
  toasts.length = 0;
  const hotSave = await Favorites.performFavoriteAction(
    { id: 'hot-abc', hot: true, hot_date: '2026-12-21', url: 'https://example.test/hot/1', title: '往日热搜' },
    { vault, storage, toast: toastFn },
  );
  assert.equal(hotSave.ok, true);
  assert.equal(hotSave.on, true);
  const saveReq = requests.find((r) => r.url === '/api/fav/v1/ops/save');
  assert.equal(saveReq.credentials, 'same-origin');
  assert.equal(saveReq.body.item_type, 'hot');
  assert.equal(saveReq.body.hot_date, '2026-12-21');
  assert.equal(saveReq.body.canonical_url, 'https://example.test/hot/1');
  assert.equal(toasts[0].msg, '已存正文 · 原文已存 · 图 2/2');

  // 409 IN_TRASH：不假亮星，提供一键「从回收站恢复」走 /ops/restore
  mode = 'in_trash';
  toasts.length = 0;
  const inTrashOut = await Favorites.performFavoriteAction(
    { id: 'news:trashed-1', kind: 'news', url: 'https://example.test/t1' },
    { vault, storage, toast: toastFn },
  );
  assert.equal(inTrashOut.inTrash, true);
  assert.equal(inTrashOut.on, false);
  assert.equal(vault.isActive('news:trashed-1'), false);
  assert.equal(toasts[0].opts.actionLabel, '从回收站恢复');
  await toasts[0].opts.onAction();
  assert.equal(vault.isActive('news:trashed-1'), true);

  // 410 NOT_IN_SITE：回调确认后带 fallback_card 保存
  mode = 'not_in_site';
  toasts.length = 0;
  let capturedConfirm = null;
  const notInSiteOut = await Favorites.performFavoriteAction(
    { id: 'news:off-1', kind: 'news', title: '下架卡片标题', summary: '下架摘要', url: 'https://example.test/off1' },
    {
      vault,
      storage,
      toast: toastFn,
      onNotInSite: (_item, confirmFn) => { capturedConfirm = confirmFn; },
    },
  );
  assert.equal(notInSiteOut.notInSite, true);
  assert.equal(typeof capturedConfirm, 'function');
  const fbRes = await capturedConfirm();
  assert.equal(fbRes.ok, true);
  assert.equal(toasts[0].msg, '本机旧卡（未核验）');

  // 507 DISK_GUARD_ACTIVE：不假亮星并清晰提示
  mode = 'disk_guard';
  toasts.length = 0;
  const diskOut = await Favorites.performFavoriteAction(
    { id: 'news:disk-1', kind: 'news', url: 'https://example.test/d1' },
    { vault, storage, toast: toastFn },
  );
  assert.equal(diskOut.diskGuard, true);
  assert.equal(vault.isActive('news:disk-1'), false);
  assert.match(toasts[0].msg, /磁盘预留已达上限/);

  // 断网：绝不假亮星，提示「没连上，联网后再点」
  mode = 'offline';
  toasts.length = 0;
  const offOut = await Favorites.performFavoriteAction(
    { id: 'news:net-1', kind: 'news', url: 'https://example.test/n1' },
    { vault, storage, toast: toastFn },
  );
  assert.equal(offOut.ok, false);
  assert.equal(offOut.on, false);
  assert.equal(vault.isActive('news:net-1'), false);
  assert.equal(toasts[0].msg, '没连上，联网后再点');

  // 401 登录过期：立即清空私库内存态、清 hint、发出 session_expired 事件
  mode = 'expired';
  const expOut = await Favorites.performFavoriteAction(
    { id: 'news:exp-1', kind: 'news', url: 'https://example.test/e1' },
    { vault, storage, toast: toastFn },
  );
  assert.equal(expOut.unauthorized, true);
  assert.equal(vault.authenticated, false);
  assert.equal(vault.activeCount(), 0);
  assert.equal(storage.getItem(FavVault.HINT_STORAGE_KEY), null);
  assert.ok(events.includes('session_expired'));
});

test('私库快照渲染 100% 纯文本转义、外链图零自动加载防追踪、原文按需显示与补存按钮', () => {
  const sha = 'a'.repeat(64);
  const detail = {
    favorite_id: 'fav_000000000000000000000099',
    item_type: 'news',
    item_id: 'mit-news-ai:xss-test',
    canonical_url: 'https://example.test/article/1',
    state: 'active',
    rev: 2,
    saved_at: '2026-12-23T14:00:00+08:00',
    published_at: '2026-12-23T12:00:00+08:00',
    completeness: 'full_body',
    orig_status: 'saved',
    media_saved_count: 1,
    media_total_count: 2,
    title: '安全标题 <script>alert(1)</script>',
    source_name: 'MIT <img src=x onerror=alert(1)>',
    payload: {
      title: '安全标题 <script>alert(1)</script>',
      summary: '摘要',
      blocks: [
        { type: 'p', text: '正文段落 <img src=x onerror=alert(2)>' },
        { type: 'img', media_ord: 0, status: 'saved', blob_sha256: sha, alt: '已存本站图' },
        { type: 'img', media_ord: 1, status: 'remote_not_fetched', orig_safe_url: 'https://tracker.example.test/p.png', alt: '外链追踪图' },
      ],
      orig: {
        v: 1,
        id: 'mit-news-ai:xss-test',
        title: 'Original <script>bad()</script>',
        texts: ['Original paragraph <b>raw</b>'],
      },
      quote: {
        source_name: '引用者',
        text: '引用正文 <svg onload=alert(3)>',
      },
    },
    media: [
      { ord: 0, role: 'block', block_index: 1, status: 'saved', blob_sha256: sha, media_url: `/api/fav/v1/media/${sha}`, width: 400, height: 300, caption: '已存本站图' },
      { ord: 1, role: 'block', block_index: 2, status: 'remote_not_fetched', blob_sha256: null, media_url: null, orig_safe_url: 'https://tracker.example.test/p.png', caption: '外链追踪图' },
    ],
  };

  const html = FavVault.renderVaultSnapshotHTML(detail);
  assert.doesNotMatch(html, /<script\b/i);
  assert.doesNotMatch(html, /<[^>]*\bonerror\s*=/i);
  assert.doesNotMatch(html, /<[^>]*\bonload\s*=/i);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(html, /&lt;img src=x onerror=alert\(2\)&gt;/);
  assert.match(html, /&lt;svg onload=alert\(3\)&gt;/);
  assert.match(html, new RegExp(`src="/api/fav/v1/media/${sha}"`));
  // 外链图绝不输出 <img>，防止事后追踪，仅输出安全外链占位
  assert.doesNotMatch(html, /<img[^>]*tracker\.example\.test/i);
  assert.match(html, /data-vault-media-status="remote_not_fetched"/);
  assert.match(html, /href="https:\/\/tracker\.example\.test\/p\.png"[^>]*>去原文查看 ↗<\/a>/);
  assert.match(html, /data-art-orig/);
  assert.match(html, /Original &lt;script&gt;bad\(\)&lt;\/script&gt;/);
  assert.doesNotMatch(html, /data-vault-refill/);

  // body_pending 条目显式提供「补存全文」按钮，且无 orig_status='saved' 时隐藏原文切换
  const pendingHtml = FavVault.renderVaultSnapshotHTML({
    ...detail,
    completeness: 'body_pending',
    orig_status: 'not_applicable',
    payload: { title: '待译标题', summary: '仅存摘要', blocks: [] },
    media: [],
  });
  assert.match(pendingHtml, /data-vault-refill="fav_000000000000000000000099"/);
  assert.doesNotMatch(pendingHtml, /data-art-orig/);

  // 危险 javascript: 外链被过滤
  const xssUrlHtml = FavVault.renderMediaSlotHTML(
    { status: 'remote_not_fetched', orig_safe_url: 'javascript:alert(1)', caption: '坏图' },
    'javascript:alert(2)',
  );
  assert.doesNotMatch(xssUrlHtml, /javascript:/i);
  assert.doesNotMatch(xssUrlHtml, /<a\b/i);
});

test('导入恒等式对账与导出原生下载 URL 校验（M13 严禁非同源或恶意下载链接）', () => {
  const summary = FavVault.buildReconciliationSummary({
    total_received: 10,
    imported_backfilled: 3,
    imported_legacy_card: 2,
    imported_pending_reconcile: 1,
    skipped_existing_active: 1,
    skipped_existing_trashed: 1,
    duplicate_in_batch: 1,
    invalid_count: 1,
    deferred_disk_guard: 0,
    identity_ok: true,
  });
  assert.equal(summary.identity_ok, true);
  assert.equal(summary.computed_sum, 10);
  assert.equal(summary.imported_total, 6);

  const receiptHtml = Favorites.renderReceiptHTML(summary);
  assert.match(receiptHtml, /data-identity-ok="true"/);
  assert.match(receiptHtml, /恒等式核验：10 = 3 \+ 2 \+ 1 \+ 1 \+ 1 \+ 1 \+ 1/);

  assert.equal(Favorites.parseImportFileText('{"items":[{"id":"a:1"}]}').ok, true);
  assert.equal(Favorites.parseImportFileText('["a:1"]').ok, true);
  assert.equal(Favorites.parseImportFileText('{bad json').ok, false);

  assert.equal(FavVault.safeExportDownloadUrl('/api/fav/v1/export/download/abc123456789'), '/api/fav/v1/export/download/abc123456789');
  assert.equal(FavVault.safeExportDownloadUrl('https://evil.test/export.zip'), '');
  assert.equal(FavVault.safeExportDownloadUrl('javascript:alert(1)'), '');

  const triggered = [];
  const vault = FavVault.createVaultClient({ storage: makeStorage(), fetch: async () => jsonResp(200, {}) });
  assert.equal(vault.triggerNativeExportDownload('/api/fav/v1/export/download/ticket_123456', (u) => triggered.push(u)), true);
  assert.deepEqual(triggered, ['/api/fav/v1/export/download/ticket_123456']);
  assert.equal(vault.triggerNativeExportDownload('https://evil.test/x', (u) => triggered.push(u)), false);
});

test('R1-B1：nginx 429 HTML / 429 JSON 限流按临时故障处理，绝不误判 unavailable 或清登录态，且 404 仍正确降级', async () => {
  const storage = makeStorage();
  const events = [];
  let statusMode = 'ok';

  const vault = FavVault.createVaultClient({
    storage,
    fetch: async (url) => {
      if (url === '/api/fav/v1/auth/login') {
        return jsonResp(200, { authenticated: true, server_rev: 1 });
      }
      if (url === '/api/fav/v1/auth/status') {
        if (statusMode === '429_html') return htmlResp(429, '<html>429 Too Many Requests</html>');
        if (statusMode === '429_json') return jsonResp(429, { error: 'RATE_LIMITED' });
        if (statusMode === '404_html') return htmlResp(404);
        return jsonResp(200, { authenticated: true, server_rev: 2 });
      }
      if (url === '/api/fav/v1/state') {
        return jsonResp(200, {
          server_rev: 2,
          items: [{ favorite_id: 'fav_000000000000000000000001', item_type: 'news', item_id: 'a:1', canonical_url: '', state: 'active', rev: 1, completeness: 'full_body' }],
        });
      }
      return jsonResp(404, { error: 'NOT_FOUND' });
    },
  });
  vault.subscribe((ev, detail) => events.push({ ev, detail }));

  await vault.login('secret-long-passphrase-925');
  assert.equal(vault.authenticated, true);
  assert.equal(vault.availability, 'available');
  assert.equal(vault.activeCount(), 1);

  // 429 HTML：保留登录态、保留 hint、availability 仍为 available、标记 rate_limited
  statusMode = '429_html';
  const r429Html = await vault.probeStatus({ force: true });
  assert.equal(r429Html.unavailable, false);
  assert.equal(r429Html.rateLimited, true);
  assert.equal(vault.authenticated, true);
  assert.equal(vault.availability, 'available');
  assert.equal(vault.serviceError, true);
  assert.equal(vault.serviceErrorKind, 'rate_limited');
  assert.equal(storage.getItem(FavVault.HINT_STORAGE_KEY), '1');
  assert.equal(vault.activeCount(), 1);

  // 429 JSON：同样保留登录态和 hint
  statusMode = '429_json';
  const r429Json = await vault.probeStatus({ force: true });
  assert.equal(r429Json.unavailable, false);
  assert.equal(r429Json.rateLimited, true);
  assert.equal(vault.authenticated, true);
  assert.equal(storage.getItem(FavVault.HINT_STORAGE_KEY), '1');

  // 限流解除后直接重试恢复，无需重新登录或整页刷新
  statusMode = 'ok';
  const recovered = await vault.probeStatus({ force: true });
  assert.equal(recovered.ok, true);
  assert.equal(vault.authenticated, true);
  assert.equal(vault.serviceError, false);
  assert.equal(vault.serviceErrorKind, '');

  // 明确 404 HTML 仍正确判 unavailable 并清空登录态触发 auth_changed(authenticated:false)
  events.length = 0;
  statusMode = '404_html';
  const r404 = await vault.probeStatus({ force: true });
  assert.equal(r404.unavailable, true);
  assert.equal(vault.availability, 'unavailable');
  assert.equal(vault.authenticated, false);
  assert.equal(storage.getItem(FavVault.HINT_STORAGE_KEY), null);
  assert.ok(events.some((e) => e.ev === 'auth_changed' && e.detail && e.detail.authenticated === false));
});

test('R1-B2：hint=1 且服务 502 / 断网 / 启动探测挂起时，点星绝不偷写 localStorage 或假亮星', async () => {
  const item = { id: 'mit-news-ai:s1', kind: 'news', title: '测试标题', url: 'https://example.test/s1' };

  // Case 1: 502 停服刷新后
  const st502 = makeStorage({ [FavVault.HINT_STORAGE_KEY]: '1' });
  const v502 = FavVault.createVaultClient({ storage: st502, fetch: async () => htmlResp(502, '502 Bad Gateway') });
  await v502.initIfHinted();
  assert.equal(v502.authenticated, false);
  assert.equal(v502.isPendingOrUnavailable, true);
  const toasts502 = [];
  const res502 = await Favorites.performFavoriteAction(item, { vault: v502, storage: st502, toast: (m) => toasts502.push(m) });
  assert.equal(res502.ok, false);
  assert.equal(res502.on, false);
  assert.equal(res502.blocked, true);
  assert.equal(st502.getItem(Favorites.STORAGE_KEY), null);
  assert.deepEqual(toasts502, ['没连上，联网后再点']);

  // Case 2: 启动探测挂起（in-flight）窗口期
  let releaseProbe;
  const probeGate = new Promise((resolve) => { releaseProbe = resolve; });
  const stPending = makeStorage({ [FavVault.HINT_STORAGE_KEY]: '1' });
  const vPending = FavVault.createVaultClient({
    storage: stPending,
    fetch: async () => {
      await probeGate;
      return jsonResp(200, { authenticated: false });
    },
  });
  const pendingPromise = vPending.initIfHinted();
  assert.equal(vPending.probing, true);
  assert.equal(vPending.isPendingOrUnavailable, true);
  const toastsPending = [];
  const resPending = await Favorites.performFavoriteAction(item, { vault: vPending, storage: stPending, toast: (m) => toastsPending.push(m) });
  assert.equal(resPending.blocked, true);
  assert.equal(stPending.getItem(Favorites.STORAGE_KEY), null);
  assert.deepEqual(toastsPending, ['没连上，联网后再点']);

  // 探测返回明确匿名后（authenticated:false），恢复为普通本机收藏
  releaseProbe();
  await pendingPromise;
  assert.equal(vPending.isPendingOrUnavailable, false);
  const resAnon = await Favorites.performFavoriteAction(item, { vault: vPending, storage: stPending, toast: () => {} });
  assert.equal(resAnon.ok, true);
  assert.equal(resAnon.mode, 'local');
  assert.equal(Favorites.isFavorite(item.id, stPending), true);
});

test('R1-B3：导出票据与全设备下线 401 严格区分 UNAUTHORIZED（过期遮蔽）与 AUTH_FAILED（密码错保留会话）', async () => {
  for (const endpoint of ['export', 'revoke']) {
    const storage = makeStorage();
    const events = [];
    let mode = 'wrong_pw';
    const vault = FavVault.createVaultClient({
      storage,
      fetch: async (url) => {
        if (url === '/api/fav/v1/auth/login') return jsonResp(200, { authenticated: true, server_rev: 1 });
        if (url === '/api/fav/v1/auth/status') return jsonResp(200, { authenticated: true, server_rev: 1 });
        if (url === '/api/fav/v1/state') return jsonResp(200, { server_rev: 1, items: [] });
        if (url === '/api/fav/v1/export/ticket' || url === '/api/fav/v1/auth/revoke-all') {
          if (mode === 'wrong_pw') return jsonResp(401, { error: 'AUTH_FAILED', message: 'authentication failed' });
          return jsonResp(401, { error: 'UNAUTHORIZED', message: 'login required' });
        }
        return jsonResp(404, { error: 'NOT_FOUND' });
      },
    });
    vault.subscribe((ev) => events.push(ev));
    await vault.login('secret-long-passphrase-925');
    assert.equal(vault.authenticated, true);

    // AUTH_FAILED：保留会话、不发 session_expired、unauthorized !== true
    mode = 'wrong_pw';
    const wrongRes = endpoint === 'export' ? await vault.issueExportTicket('wrong') : await vault.revokeAll('wrong');
    assert.equal(wrongRes.status, 401);
    assert.equal(wrongRes.errorCode, 'AUTH_FAILED');
    assert.ok(!wrongRes.unauthorized);
    assert.equal(vault.authenticated, true);
    assert.equal(events.includes('session_expired'), false);

    // UNAUTHORIZED：立即清空登录态、清 hint、发出 session_expired
    mode = 'expired';
    const expRes = endpoint === 'export' ? await vault.issueExportTicket('secret-long-passphrase-925') : await vault.revokeAll('secret-long-passphrase-925');
    assert.equal(expRes.status, 401);
    assert.equal(expRes.unauthorized, true);
    assert.equal(vault.authenticated, false);
    assert.equal(storage.getItem(FavVault.HINT_STORAGE_KEY), null);
    assert.equal(events.includes('session_expired'), true);
  }
});

test('R1-B4：单调 sessionEpoch 作废登出/过期前的在途 getItem / listItems / syncState 响应', async () => {
  const storage = makeStorage();
  let releaseGetItem;
  let releaseListItems;
  const getItemGate = new Promise((resolve) => { releaseGetItem = resolve; });
  const listItemsGate = new Promise((resolve) => { releaseListItems = resolve; });

  const vault = FavVault.createVaultClient({
    storage,
    fetch: async (url) => {
      if (url === '/api/fav/v1/auth/login') return jsonResp(200, { authenticated: true, server_rev: 1 });
      if (url === '/api/fav/v1/auth/status') return jsonResp(200, { authenticated: true, server_rev: 1 });
      if (url === '/api/fav/v1/state') return jsonResp(200, { server_rev: 1, items: [] });
      if (url === '/api/fav/v1/auth/logout') return jsonResp(200, { authenticated: false, revoked: true });
      if (url.startsWith('/api/fav/v1/items/')) {
        await getItemGate;
        return jsonResp(200, {
          favorite_id: 'fav_000000000000000000000077',
          item_type: 'news',
          item_id: 'secret:1',
          state: 'active',
          rev: 1,
          title: '机密快照标题',
          payload: { title: '机密快照标题', body: '不应重画' },
          media: [],
        });
      }
      if (url.startsWith('/api/fav/v1/items?')) {
        await listItemsGate;
        return jsonResp(200, {
          items: [{ favorite_id: 'fav_000000000000000000000077', title: '机密列表标题' }],
          next_cursor: null,
          server_rev: 2,
        });
      }
      return jsonResp(404, { error: 'NOT_FOUND' });
    },
  });

  await vault.login('secret-long-passphrase-925');
  const epochBeforeLogout = vault.sessionEpoch;
  const inFlightGet = vault.getItem('fav_000000000000000000000077');
  const inFlightList = vault.listItems({ state: 'active' });

  // 在两个请求返回前主动登出
  await vault.logout();
  assert.equal(vault.authenticated, false);
  assert.ok(vault.sessionEpoch > epochBeforeLogout);

  // 放行在途响应：必须全部丢弃为 stale，绝不回写内存态
  releaseGetItem();
  releaseListItems();
  const [getRes, listRes] = await Promise.all([inFlightGet, inFlightList]);
  assert.equal(getRes.ok, false);
  assert.equal(getRes.stale, true);
  assert.equal(listRes.ok, false);
  assert.equal(listRes.stale, true);
  assert.equal(vault.activeCount(), 0);
});

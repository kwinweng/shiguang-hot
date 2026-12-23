# 拾光资讯「单用户持久收藏私库」PR-0 工程契约与实测锁定基线

> **立项批准**：阿欢本人已在 `item:925`（`e14402`）正式「批准破例立项」并完成 DO / Mini 开工前前置只读核查（2026-12-23 实测全部达标）。关联参谋：`item:920`（`e14380`）｜代码基线：`eed16e817`｜已闭合独立规格合审全部 **14 项必补漏洞（M1–M14）** 与 **8 项 KISS 瘦身（K1–K8）**。
>
> **不可动摇的红线**：公开站 100% 保持纯静态免登录、零改动 `:05` 发布链路与 `tg.db`、不引入外网出站 / SSRF；首次部署、改 nginx、建备份例程、安装 `age` 与设本人密码仍按红线单独报批。
>
> **唯一规则例外**：仅对 [NOT-DOING.md](../NOT-DOING.md) 2026-12-16「纯静态无账号」放开「阿欢本人单用户登录使用 DO 私有收藏库」这一项单一例外（已同步登记于 [DECISIONS.md](../DECISIONS.md) 与 [NOT-DOING.md](../NOT-DOING.md)）；公开站纯静态免登录、零注册/多用户/公开分享、零全量已读同步、零网页管源、零外网抓图 SSRF、零跨项目自动写入、零原生 App、零外链字库/图标 CDN 全部继续锁死。

---

## 0. DO / Mini 前置只读核查实测锁定基线（已取代初稿待核项）

以下参数均经 2026-12-23 DO 生产主机与 Mini 内置盘 100% 只读实测确认，作为 PR-0、L1、L3、L2 的唯一工程锁定值：

| 核查维度 | 实测值 | 工程锁定结论 |
|---|---|---|
| **DO 操作系统与内存** | `Ubuntu 22.04.5 LTS`；RAM `957 MiB`（可用 `405 MiB`）；Swap `2.0 GiB`（已用 `797 MiB`） | L1 严控常驻内存与并发，ZIP 导出强制流式落盘（禁整包驻内存） |
| **DO Python 运行时** | **`Python 3.10.12`** | L1 后端严格锁定 **Python ≥ 3.10 纯标准库**，**禁用 3.11+ 独占 API**（如 `tomllib`、`datetime.UTC`、`StrEnum`） |
| **DO SQLite 版本** | **`SQLite 3.37.2`** | 确处 `3.7.0–3.51.2` WAL-reset 缺陷区间，确认强制 `PRAGMA journal_mode=DELETE` + `PRAGMA synchronous=FULL`，**禁用 WAL** |
| **DO 磁盘与站点树体量（M7）** | `/dev/vda1`（`/`、`/srv`、`/var/www` 同卷）总 `34 GiB`、已用 `77%`、实测余 **`8.08 GiB`**（`8,678,203,392 B`）；单棵公开站点树 **`451 MiB`**（其中 `rebang/` 占 `165 MiB`） | 锁死 **`静态换版预留 = 2.5 GiB`** + **`db_cap = 512 MiB`**（公式需求 `2.5 + 5 × 0.5 = 5.0 GiB ≤ 8.08 GiB`，净余 **`+3.08 GiB`**） |
| **静态目录与 `news-sync.sh` 换树（M10）** | 线上树 `/var/www/news.kwinweng.com/rebang/` 与 `.news-sync-previous/rebang/` 均为 `0755/0644`（`shiguang-read:shiguang-read`）；DO 实装 `/usr/local/libexec/news-sync.sh`（源仓 `shiguang-hot`，换树前对未变动文件做硬链接去重，`nlink=2`）由 `news-sync.timer` 每 20 分钟（`*:00/20:00`）触发 | **实测关键事实**：内容未变时**亦会无条件换树**并覆盖 `.news-sync-previous`，因此 `.news-sync-previous` 实际有效回查窗口约 **20 分钟**（非 1 小时）；未变动文件硬链接共享 inode、变动文件独立解包，L1 通过 `tree_fd -> rebang_fd` 只读打开无撕裂风险，`sgfav` 在 `ReadOnlyPaths=/var/www` 下可直接只读 |
| **nginx 与运行身份（M6/M14）** | **`nginx/1.18.0 (Ubuntu)`**；worker 为 **`www-data:www-data`**；现有 vhost 存在旧遗留 `location ^~ /api/ { return 404; }`，无 CSP，静态图与 `robots.txt` 存在 `add_header` 遗漏 | 锁定 `sgfav` 设 `SupplementaryGroups=www-data`、Socket `/run/shiguang-fav/api.sock` 为 `sgfav:www-data 0660`；L3 必须使用更长前缀 **`location ^~ /api/fav/`**（优先于 `/api/` 并阻断图片正则抢占，保留 `location ^~ /api/ { return 404; }`）并抽出共享安全头 snippet `/etc/nginx/snippets/shiguang-news-headers.conf` |
| **备份加密工具与私钥存放（D3）** | DO 已有 `/usr/bin/rrsync`、`/usr/bin/rsync`、`OpenSSL 3.0.2`；`age` 走 Ubuntu 22.04 官方源 **`1.0.0-1ubuntu0.1`**（纳入 L3 审批清单）；Mini 内置盘余 **`50–52 GiB`** | 维持 `age`（X25519 + ChaCha20-Poly1305）流式加密方案，DO 仅存公钥、永不存私钥；按 `item:925`（`e14402`）批准在 Mini 内置盘 `~/projects/shiguang-news-publish/` 存 1 份 `0600` 解密私钥供每月自动空机恢复演练 + 阿欢离线另留 1 份（严禁让 `launchd` 写外置移动盘） |
| **图片覆盖边界（D1 已确认）** | 现网仅公众号、微博、电报有本站本地图；**X、博客、即刻、YouTube 封面均为 0 本站图** | 首版仅同机固化本站已有图（取消 4 张硬卡，仅控单篇总字节上限 `MAX_MEDIA_TOTAL_BYTES = 2 MiB`），X/博客/即刻/YouTube 外链图如实标 `remote_not_fetched` 与 `图 0/N`，私库保持内核级零出站防 SSRF |

---

## 1. 物理隔离、进程沙箱与只读快照抓取协议

### 1.1 系统账号、目录与权限（M14 实测锁定）

| 路径 / 对象 | 属主与权限 | 隔离说明 |
|---|---|---|
| `sgfav` | 系统用户，`nologin`，`SupplementaryGroups=www-data` | 仅运行私库服务与本地加密备份任务 |
| `sgfav-ro` | 系统用户，SSH `restrict,command="/usr/bin/rrsync -ro /srv/shiguang-fav/backups"` | 仅供 Mini 只读拉取加密包与 `status.json` |
| `/opt/shiguang-fav/releases/<sha>/` + `current` | `root:root 0755` | 独立代码发布与回滚，与 Mini `--code-sha` 解耦 |
| `/srv/shiguang-fav` | `sgfav:sgfav-ro 0750` | 允许 `sgfav-ro` 穿越进入 `backups/`，阻断访问 `db/` 与 `auth/` |
| `/srv/shiguang-fav/db/` | `sgfav:sgfav 0700`（库 `0600`） | 仅存 `favorites.sqlite3`；绝不进 Web 根或 Git |
| `/srv/shiguang-fav/auth/` | `sgfav:sgfav 0700`（`owner.json` `0600`） | 仅存单人密码 PBKDF2-SHA256 哈希与盐（K3：不设多余 `session.key`） |
| `/srv/shiguang-fav/backups/` | `sgfav:sgfav-ro 2750`（文件 `0640`） | 仅放最近 **2–3 份** `.sqlite3.age` + `.sha256` + `status.json`（仅持公钥，无私钥） |
| `/run/shiguang-fav/api.sock` | `RuntimeDirectory=shiguang-fav`，`RuntimeDirectoryMode=0750`，Socket `sgfav:www-data 0660` | 仅 Unix Socket 通信，重启自动重建 `/run/shiguang-fav` |

### 1.2 `systemd` 零出站沙箱与 `rebang/` 锚定抓取（M1/M10/M13）

- `shiguang-fav.service` 启用：`User=sgfav`、`SupplementaryGroups=www-data`、`RuntimeDirectory=shiguang-fav`、`NoNewPrivileges=true`、`PrivateTmp=true`、`ProtectSystem=strict`、`ProtectHome=true`、`ReadOnlyPaths=/var/www`、`ReadWritePaths=/srv/shiguang-fav /run/shiguang-fav`、`RestrictAddressFamilies=AF_UNIX`（内核级物理禁 IPv4/IPv6，**100% 根绝 SSRF 与外网出站**）。
- **只读静态树抓取（M1 & M10）**：
  1. 先 `tree_fd = os.open('/var/www/news.kwinweng.com', O_RDONLY | O_DIRECTORY)`，再用 `os.open('rebang', O_RDONLY | O_DIRECTORY | O_NOFOLLOW, dir_fd=tree_fd)` 锚定阅读器根目录句柄 `rebang_fd`（杜绝漏掉 `rebang/` 外层目录或误读旧站 `data/`）。
  2. 所有子路径经严格白名单校验并用 `O_NOFOLLOW` 相对 `rebang_fd` 打开：`data/meta.json`、`data/id-index.json`、`data/hotsearch.json`、`data/hotsearch/<YYYY-MM-DD>.json`（M9 往日热搜支持）、`data/channel/<slug>/(page-<N>|merged).json`、`data/blogger/<platform>/all/page-<N>.json`、`data/orig/<32hex>.json`、`media/<safe_rel>`。
  3. 核验 `publication_id`（频道/热搜）或 `built_at + blogger_revision`（博主）一致；若当前树未命中，按同样 `tree_fd -> rebang` 方式回查 `/var/www/news.kwinweng.com.news-sync-previous`（有效回查窗口约 **20 分钟**；若遇 `rmtree(previous)` 短暂 `ENOENT` 整次放弃或重试一次，绝不落半份快照）。
  4. **纯 Python 3.10 标准库图片头校验（M13）**：不引入第三方解码库、不解码像素；仅用纯标准库解析文件头魔数与宽高（支持 JPEG SOF / PNG IHDR / GIF87a & GIF89a / WebP 的 `VP8 `、`VP8L`、`VP8X`），拒绝 SVG / HTML / XML 伪装图、拒绝单图超限或异常宽高（单边 `≤ 8192px`、总像素 `≤ 25,000,000`）。

---

## 2. 精简数据模型与 API 契约（M2/M3/M5/M9/M12/M13 + K1–K8）

### 2.1 SQLite 基线与表结构（M2：SQLite 3.37.2 禁用 WAL，采用 DELETE）

- 连接基线：`PRAGMA journal_mode=DELETE;`、`PRAGMA synchronous=FULL;`、`PRAGMA foreign_keys=ON;`、`PRAGMA busy_timeout=5000;`。
- 写前磁盘守卫：实查 `/srv/shiguang-fav` 所在卷 `/dev/vda1` 剩余空间 **`>= 2.5 GiB`（静态换版预留）** 且 **`db_size < 512 MiB`（`db_cap`）**，不达标返回 `507 DISK_GUARD_ACTIVE`。

```sql
CREATE TABLE schema_meta (
  key   TEXT PRIMARY KEY, -- 'server_rev', 'last_local_backup_rev', 'last_local_backup_at'
  value TEXT NOT NULL
);

CREATE TABLE sessions (
  token_sha256 TEXT PRIMARY KEY, -- Cookie 存 32B 随机原值，DB 仅存 SHA-256（K3 去 session.key/csrf_secret）
  device_label TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  idle_exp_at  TEXT NOT NULL,    -- 空闲 30 天
  abs_exp_at   TEXT NOT NULL,    -- 绝对 180 天
  revoked_at   TEXT
);

CREATE TABLE favorites (
  favorite_id   TEXT PRIMARY KEY, -- 'fav_' + 24 hex
  item_type     TEXT NOT NULL CHECK (item_type IN ('news', 'post', 'hot', 'legacy')),
  item_id       TEXT NOT NULL,
  canonical_url TEXT NOT NULL DEFAULT '',
  state         TEXT NOT NULL CHECK (state IN ('active', 'trashed')),
  rev           INTEGER NOT NULL DEFAULT 1,
  saved_at      TEXT,             -- M12：导入旧卡无原时间可为 NULL
  saved_at_kind TEXT NOT NULL CHECK (saved_at_kind IN ('exact', 'imported')),
  updated_at    TEXT NOT NULL,
  trashed_at    TEXT,             -- 软删至少 30 天，首版无物理清空
  backfilled_at TEXT,
  CHECK (item_type != 'hot' OR canonical_url != '')
);
-- M12：非热搜按 item_id 全局唯一（防 legacy 与 news/post 重复或绕过回收站）；热搜按 (item_id, canonical_url) 唯一
CREATE UNIQUE INDEX idx_fav_non_hot ON favorites(item_id) WHERE item_type != 'hot';
CREATE UNIQUE INDEX idx_fav_hot ON favorites(item_id, canonical_url) WHERE item_type = 'hot';

-- M5：支持 body_pending 条目译完后用户主动「补存全文」追加新快照、保留旧快照
CREATE TABLE snapshots (
  snapshot_id       TEXT PRIMARY KEY,
  favorite_id       TEXT NOT NULL REFERENCES favorites(favorite_id) ON DELETE RESTRICT,
  snapshot_seq      INTEGER NOT NULL DEFAULT 1,
  is_current        INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
  capture_source    TEXT NOT NULL CHECK (capture_source IN ('site_live', 'site_prev', 'import_backfill', 'client_card_unverified')),
  completeness      TEXT NOT NULL CHECK (completeness IN ('full_body', 'body_pending', 'preview_only', 'link_only', 'legacy_card', 'media_only_missing', 'pending_reconcile')),
  orig_status       TEXT NOT NULL CHECK (orig_status IN ('saved', 'not_applicable', 'missing')),
  media_saved_count INTEGER NOT NULL DEFAULT 0,
  media_total_count INTEGER NOT NULL DEFAULT 0,
  publication_id    TEXT,
  blogger_revision  TEXT,
  captured_at       TEXT NOT NULL,
  title             TEXT NOT NULL DEFAULT '',
  source_id         TEXT NOT NULL DEFAULT '',
  source_name       TEXT NOT NULL DEFAULT '',
  platform          TEXT NOT NULL DEFAULT '',
  author_name       TEXT NOT NULL DEFAULT '',
  author_handle     TEXT NOT NULL DEFAULT '',
  published_at      TEXT NOT NULL DEFAULT '',
  time_kind         TEXT NOT NULL DEFAULT '',
  payload_json      TEXT NOT NULL, -- 结构化纯文本 JSON，严禁原始 HTML
  UNIQUE (favorite_id, snapshot_seq)
);
CREATE UNIQUE INDEX idx_snap_current ON snapshots(favorite_id) WHERE is_current = 1;

CREATE TABLE media_blobs (
  sha256     TEXT PRIMARY KEY,
  mime       TEXT NOT NULL CHECK (mime IN ('image/jpeg', 'image/png', 'image/webp', 'image/gif')),
  byte_size  INTEGER NOT NULL CHECK (byte_size > 0 AND byte_size <= 2097152),
  width      INTEGER NOT NULL CHECK (width > 0 AND width <= 8192),
  height     INTEGER NOT NULL CHECK (height > 0 AND height <= 8192),
  data       BLOB NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE snapshot_media (
  snapshot_id   TEXT NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  ord           INTEGER NOT NULL,
  role          TEXT NOT NULL CHECK (role IN ('cover', 'block', 'blogger_media', 'quote_media')),
  block_index   INTEGER,
  blob_sha256   TEXT REFERENCES media_blobs(sha256) ON DELETE RESTRICT,
  caption       TEXT NOT NULL DEFAULT '',
  orig_safe_url TEXT NOT NULL DEFAULT '',
  status        TEXT NOT NULL CHECK (status IN ('saved', 'remote_not_fetched', 'over_limit', 'missing_in_site', 'invalid_format')),
  PRIMARY KEY (snapshot_id, ord)
);

CREATE TABLE ops (
  op_id       TEXT PRIMARY KEY,
  op_type     TEXT NOT NULL CHECK (op_type IN ('save', 'refill', 'trash', 'restore', 'import_batch')),
  favorite_id TEXT,
  status_code INTEGER NOT NULL,
  result_json TEXT NOT NULL,
  created_at  TEXT NOT NULL
);
```

- **图片配额（K2）**：取消「4 张」张数硬卡，仅保留单篇总字节上限（默认 `MAX_MEDIA_TOTAL_BYTES = 2 MiB` = `2,097,152 B`），按正文图 → 封面（去重）→ 引用图顺序固化同机本站图，外链图标 `remote_not_fetched`；仅图无文且 0 张固化强制标 `media_only_missing`。

### 2.2 HTTP API 契约（同域 `/api/fav/v1`）

> 所有 `POST` 写接口强制校验：`__Host-sg_fav` 会话 Cookie（`HttpOnly; Secure; SameSite=Strict; Path=/`）+ 精确 `Origin == https://news.kwinweng.com` + `Content-Type: application/json`。禁止远程 `toggle` 与「一键清空全部」。

| 接口 | 核心语义 |
|---|---|
| `GET /auth/status` | 仅收藏页打开时按需调用（M11：匿名刷公开站零请求）；返回 `{authenticated, server_rev?, last_local_backup_at?, disk_guard?}`。 |
| `POST /auth/login` | `{password, device_label?}`；nginx 限流 + 应用内 IP/全局失败防护（K7 去掉账号级自锁）；种 `__Host-sg_fav`。 |
| `POST /auth/logout` / `POST /auth/revoke-all` | `logout` 撤销当前会话；`revoke-all` 需二次验密撤销全部会话；禁 GET 登出。 |
| `GET /state` | **M3**：一次返回全部 `{favorite_id, item_type, item_id, canonical_url, state, rev, completeness}` 与 `server_rev`；前端内存态缓存，确保新设备星标即时点亮且卡片/菜单/`S` 键可直接取消收藏。 |
| `POST /ops/save` | `{op_id, item_type, item_id, canonical_url?, hot_date?, fallback_card?}`（K1 去 `expected_*` 与指纹）：① 查 `op_id` 幂等；② 若已 `active` 直接返现快照；③ **M9**：若已 `trashed` 返 `409 IN_TRASH`（附 `favorite_id`、`rev` 供显式恢复）；④ 同机直读 `rebang/`（热搜支持 `hot_date` 读 `data/hotsearch/<YYYY-MM-DD>.json`），按 `web_body_pending` 判 `body_pending`（M5），按预览策略强守卫 `preview_only`/`link_only`；⑤ **M9**：两棵树均未命中且无 `fallback_card` 时返 `410 NOT_IN_SITE`（前端确认后可带 `fallback_card` 存为 `client_card_unverified`）；⑥ 短事务提交成功返 `200` 附标题、捕获时间与完整度。 |
| `POST /ops/refill` | **M5**：`{op_id, favorite_id, expected_rev}`；仅允许对 `completeness='body_pending'` 条目主动重读站点补存已译全文，追加 `snapshot_seq+1` 置为 `is_current=1`、保留旧快照。 |
| `POST /ops/trash` / `POST /ops/restore` | `{op_id, favorite_id, expected_rev}`；`rev` 不符返 `409 REV_CONFLICT` 附最新态。 |
| `GET /items` | `?state=active\|trashed&source=&cursor=&limit=30`（K8：Phase 1 无 `q` 搜索参数）。 |
| `GET /items/{favorite_id}` / `GET /media/{sha256}` | 均强制鉴权、`Cache-Control: private, no-store`、`X-Content-Type-Options: nosniff`。 |
| `POST /import/commit` | **K5**：直接幂等并集导入旧版 `rebang.favorites.v1`（上限 2000 条 / 5 MiB，不删不覆写不复活回收站），返回恒等式对账回执。 |
| `POST /export/ticket` + `GET /export/download/{ticket}` | **M13**：二次验密申请一次性、60 秒有效、仅绑定当前会话的下载票据；浏览器原生流式下载 ZIP（`manifest.json` + `favorites.json` + `markdown/` + `media/`），避免 DO `957 MiB` RAM 与 iPhone 浏览器内存溢出。 |

---

## 3. 安全头、静态防 XSS 门禁与备份恢复硬规范（M6/M7/M8/M14）

1. **静态防 XSS 门禁（PR-0 已落地于 [lint_repo_rules.py](../tools/lint_repo_rules.py)）**：
   - 强制 `web-v11/` 全部 HTML / SVG / JS 文件满足：**零无 `src` 内联 `<script>`**（允许带本机相对 `src` 的外部脚本）、**零 HTML/SVG `on*=` 内联事件处理器**（含 JS 模板字符串中的 HTML 标签 `on*=`）、**零 `eval(` / `new Function(`**，同时正确跳过注释、正则字面量与合法 JS DOM 属性赋值（如 `btn.onclick = fn`）。
2. **nginx 共享安全头片段与路由隔离（M6，L3 落地）**：
   - 抽出共享片段 `/etc/nginx/snippets/shiguang-news-headers.conf`（`X-Content-Type-Options: nosniff`、`Referrer-Policy: strict-origin-when-cross-origin`、`X-Frame-Options: SAMEORIGIN`、`X-Robots-Tag: noindex, nofollow` 及 CSP），在根路径、静态图片正则、`robots.txt` 与 `/api/fav/` 均显式 `include`，彻底修复 nginx 1.18 `add_header` 不继承遗漏。
   - 使用 **`location ^~ /api/fav/`** 覆盖现有 `location ^~ /api/ { return 404; }` 并防止图片正则抢占；保留 `location ^~ /api/ { return 404; }` 封堵其余 `/api/*` 路径。
   - CSP 显式放行 YouTube：`default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https: data:; media-src 'self' https:; frame-src https://www.youtube-nocookie.com; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'`。**L3 先挂 `Content-Security-Policy-Report-Only` 回归全站图片/视频/油管，零误拦再切强制**。
   - `/api/fav/` 独立设置 `proxy_set_header X-Real-IP $remote_addr;`、`Cache-Control: private, no-store`、`limit_req` 与脱敏日志。
3. **DO 轮转 + 心跳 + Mini 告警闭环（M7/M8）**：
   - DO 每 30 分钟触发 `shiguang-fav-backup.timer`：① 先检磁盘 `可用空间 ≥ 2 × 库大小 + 2.5 GiB`；② 若 `server_rev > last_local_backup_rev`，用 `sqlite3.Connection.backup()` 导出临时库 → `integrity_check` & `foreign_key_check` → `age -r <公钥>` 加密原子落盘并**只保留最近 2–3 份加密包**；③ **每轮必原子更新 `status.json`**（`checked_at`、`server_rev`、`latest_file`、`latest_sha256`、`db_bytes`）。
   - Mini 每 30 分钟（`:12`/`:42`）经 `sgfav-ro`（`/usr/bin/rrsync`）拉取至内置盘 `~/projects/shiguang-news-publish/fav-backup-stage/`，校验 `.sha256`，本地按 **近 7 天每天 1 份 + 近 4 周每周 1 份** 轮转。
   - 告警走私有运维通道（绝不写公开 `health.json`）：检出 `status.json` 心跳超时 `> 3h`、DO `server_rev` 领先 Mini 已核验备份 `> 3h` 或磁盘预警即报警。
4. **裸机恢复手册与自动演练（M14，L3 落地）**：
   - `tools/verify_fav_restore.py` + `docs/fav-recovery-runbook.md` 覆盖完整裸机恢复：用 Mini 内置盘 `0600` 私钥解密 `.sqlite3.age` → 库完整性 / 外键 / 条数 / 全部图片 SHA-256 核验 → 确认回收站未复活 → 清空 `sessions` 表 → 重设 `owner.json` 密码、重装 `shiguang-fav.service` 与 nginx snippet → 临时只读核验双语长文、图片与 ZIP/Markdown 导出可读 → 对照 `RTO ≤ 4h`。

---

## 4. 三条硬验收句与严格上线顺序

### 4.1 三条硬验收句

1. **跨设备 + 下架 + 清缓存 + 覆盖诚实**：手机收藏 1 篇带本站图的已译长文（提示 `已存正文 · 原文已存 · 图 X/Y`）与 1 篇 X 带图帖（如实提示 `图 0/N`），清空手机缓存且条目从下轮公开构建彻底下架、外站不可达后，电脑登录后仍可完整重读已确认正文、合规原文与已存图，卡片与列表星标准确同步。
2. **边界与并发防损**：仅预览博客、正文待译（标 `正文待译，仅存摘要` 且译完后可点「补存全文」）、当期与往日热搜、断网（提示「没连上，联网后再点」）、登录过期、停服（显「暂时没连上」不显空列表）均诚实清晰；双击、双端相反操作、空设备登录、旧收藏重复导入均不丢不覆写不复活回收站。
3. **故障隔离 + 空环境真恢复 + 零越权**：停止私库服务时公开站（含 YouTube 播放、图片与下一轮 `:05` 发布）100% 正常；用 Mini 异机加密包按恢复手册在全新空目录解密还原并通过完整性、条数、图片摘要、回收站、清空旧会话与手机浏览器流式导出 ZIP 核验；未登录匿名访问所有私库接口/图片/导出均被拒且匿名看公开站零私库请求。

### 4.2 严格上线顺序（PR-0 → L1 → L3 → L2，严禁前端抢跑）

| 顺序 | 泳道 | 风险档 | 核心门槛与回滚 |
|---|---|---|---|
| **0** | **前置只读核查**（已完成达标） | 只读 | DO / Mini 实测基线全部锁定于 §0 |
| **1** | **PR-0**（本契约、`DECISIONS.md` & `NOT-DOING.md` 单一例外、[lint_repo_rules.py](../tools/lint_repo_rules.py) 静态防 XSS 门禁、脱敏合成夹具与契约单测） | 普通档 | 离线全测 + 静态门禁全绿；`git revert` |
| **2** | **L1（后端私库引擎）**：`rebang/fav_server/`（Python 3.10 纯标准库 Unix Socket 服务、`DELETE` SQLite、单人鉴权、`/state`、`/ops/save\|refill\|trash\|restore`、往日热搜、纯头解析图片、`import/commit`、单次下载票据流式导出、磁盘守卫）+ 红队单测 | **高风险档** | 全测全绿 + 跨家族独立只读高危终审；`git revert`（未部署零影响） |
| **3** | **L3（DO 部署、nginx、备份与空机恢复演练）**：`deploy/fav-*`、`tools/fav_backup_pull.sh`、`tools/verify_fav_restore.py`、`docs/fav-recovery-runbook.md`（先 Report-Only CSP 回归再强制；安装 `age` `1.0.0-1ubuntu0.1` 纳入单独报批） | **高风险档**（首上/nginx/例程/密钥须单独批 + A5 清单） | 高危终审 + **空环境真恢复实测通过** + 匿名零权限实测；摘 nginx snippet + 停服务即回滚 |
| **4** | **L2（前端接入与降级态）**：统一 5 处收藏入口、接入 `/state` 亮星、收藏页登录/私库/本机/回收站/补存全文/导入对账/原生流式导出/停服断网诚实降级（匿名刷公开站零 `/api/fav/*` 请求，非 JSON 回退本机） | **高风险档** | 高危终审 + 独立真浏览器 4 视口×深浅主题实操验收 + 公开站无退化；按 `--code-sha` 守 [MAC-PUBLISH.md](rebang-v1/MAC-PUBLISH.md) `:15–:35` 回退静态站 |

---

## 5. PR-0 脱敏合成夹具索引

完整夹具位于 `tests/fixtures/rebang/fav_synthetic/`（索引文件：[manifest.json](../tests/fixtures/rebang/fav_synthetic/manifest.json)，校验单测：[test_fav_pr0_contract.py](../tests/test_fav_pr0_contract.py)），严格保留 `rebang/` 外层目录结构且 100% 脱敏（仅使用 `example.test` / `www.youtube-nocookie.com` 合成域名，零密钥、零生产数据）：

- `site_live/rebang/`：模拟 `/var/www/news.kwinweng.com/rebang/` 当期线上静态树，覆盖 `S1`–`S7`（`S1` 带 5 张本站图已译长文 + 合规 `data/orig/<32hex>.json` 与 `merged.json` 折叠条目、`S2` X 外链图 0 本站图、`S3` `web_body_pending=True` 待译正文及已译补存对照条目、`S4` `preview_policy` 博客、`S5` 当期与往日 `data/hotsearch/<YYYY-MM-DD>.json` 热搜、`S6` YouTube、`S7` 仅图缺图帖）。
- `site_prev/rebang/`：模拟 `/var/www/news.kwinweng.com.news-sync-previous/rebang/` 前序静态树，包含当期已下架的电报带图条目与待补存条目旧版。
- `imports/`：旧版 `rebang.favorites.v1` 混合导入样本（对象格式含在架/下架卡/纯 ID/重复项、旧纯数组格式、坏 JSON 文本）。
- `media_samples/`：最小合法头魔数合成图（PNG / JPEG SOF0 / GIF89a / WebP `VP8 ` / WebP `VP8L` / WebP `VP8X`）与恶意伪装样本（伪装 HTML 为 `.png`、伪装 SVG 为 `.webp`、超限宽高 `9000×9000` 伪造 PNG）。

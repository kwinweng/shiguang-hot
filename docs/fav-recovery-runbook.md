# 拾光资讯单用户持久收藏私库：部署、裸机恢复与回滚手册（M14）

> **关联契约**：[fav-contract.md](fav-contract.md)｜**任务单**：`item:925`（L3 高风险档）
>
> **核心指标**：
> - **RTO（裸机恢复目标）**：`≤ 4 小时`（空环境脚本自动演练实测通常 `< 5 秒`，含主机重建与 nginx 切换远低于 4 小时）
> - **RPO（数据丢失上限）**：DO 本地加密快照每 `30 分钟`（`:07`/`:37`）触发；Mini 异机只读拉取每 `30 分钟`（`:12`/`:42`）触发
> - **零影响公开站红线**：任何部署、恢复或回滚均**不触碰** `/var/www/news.kwinweng.com/`、`:05` 发布链路与 `tg.db`

---

## 1. 锁定环境基线与资产清单

DO 生产基线（实测锁定见 [fav-contract.md](fav-contract.md) §0）：
- OS / 运行时：`Ubuntu 22.04.5 LTS` / `Python 3.10.12` / `SQLite 3.37.2`（强制 `DELETE` 模式，禁用 WAL）/ `nginx/1.18.0`（worker `www-data:www-data`）
- 磁盘配额：`/dev/vda1` 静态换版预留 `2.5 GiB` + `db_cap = 512 MiB`
- Mini 备份路径：仅落内置盘 `~/projects/shiguang-news-publish/fav-backup-stage/`（严禁 `launchd` 写外置盘 `/Volumes/kwin_SSD`）；运维状态仅写 `~/projects/shiguang-news-publish/state/fav-backup-ops-status.json`（严禁写公开 `data/health.json`）

| 资产 | 路径 | 用途 |
|---|---|---|
| DO 幂等初始化脚本 | [fav-do-setup.sh](../deploy/fav-do-setup.sh) | 创建 `sgfav`/`sgfav-ro`、精确目录权限、锁定 `rrsync -ro` 公钥与 systemd 单元 |
| DO 独立发版/回滚脚本 | [fav-do-deploy.sh](../deploy/fav-do-deploy.sh) | 按 40 位已审 SHA 绑定源码/归档哈希、落 `/opt/shiguang-fav/releases/<sha>/` 写摘要清单、原子切 `current` 并以 `www-data` 探活（绝不碰 DB） |
| 零出站服务单元与隔离入口 | [shiguang-fav.service](../deploy/shiguang-fav.service) / [fav_server_entry.py](../tools/fav_server_entry.py) | `Group=www-data`（Socket `sgfav:www-data 0660`）、`RestrictAddressFamilies=AF_UNIX` 物理禁外网、`MemoryMax=192M`、任意 cwd 支持 `python3 -I` 启动 |
| DO 定时加密备份单元 | [shiguang-fav-backup.service](../deploy/shiguang-fav-backup.service) / [shiguang-fav-backup.timer](../deploy/shiguang-fav-backup.timer) | 每 30 分钟运行 [fav_backup_do.py](../tools/fav_backup_do.py)，仅留最近 3 份 `.sqlite3.age` |
| nginx 共享安全头与反代 | [nginx-shiguang-news-headers.conf.example](../deploy/nginx-shiguang-news-headers.conf.example) / [nginx-fav.conf.example](../deploy/nginx-fav.conf.example) | 修复 nginx 1.18 `add_header` 遗漏、放行 YouTube CSP（先 Report-Only 后 Enforce）、`location ^~ /api/fav/` |
| Mini 拉取、轮转与告警 | [fav_backup_pull.sh](../tools/fav_backup_pull.sh) / [fav_backup_check.py](../tools/fav_backup_check.py) / [fav-backup-pull.launchd.plist.example](../deploy/fav-backup-pull.launchd.plist.example) | `:12`/`:42` 拉取 + SHA-256 校验 + 7 日 4 周轮转 + >3h 心跳/滞后/磁盘告警 |
| 空环境真恢复演练脚本 | [verify_fav_restore.py](../tools/verify_fav_restore.py) | 零改源库、空目录解密还原、清旧会话、重设密码、HTTP 双语/图片/ZIP 导出全链验真 |

---

## 2. A5 本人审批与手动执行清单（首次部署前必办）

以下事项触及公共规矩「必先问阿欢」红线，**禁止 AI 未经单次明确批准代办**：

1. **安装 `age` 加密工具**：
   - DO：`sudo apt-get update && sudo apt-get install -y age`（Ubuntu 22.04 官方源 `1.0.0-1ubuntu0.1`，无常驻进程）。
   - Mini（供恢复演练解密使用）：`brew install age`。
2. **生成 `age` 密钥对与离线保管私钥（DO 物理零私钥）**：
   - 在 Mini 本机执行（Homebrew `age >= 1.4.0` 默认生成后量子密钥 `age1pq1...`，与 DO Ubuntu 22.04 `age 1.0.0` 及经典 62 字符校验不兼容，需显式加 `-pq=false` 生成经典 X25519 密钥；旧版 `age < 1.4.0` 省略 `-pq=false`）：`age-keygen -pq=false -o ~/projects/shiguang-news-publish/fav-backup-age.key && chmod 600 ~/projects/shiguang-news-publish/fav-backup-age.key`
   - 提取经典 X25519 公钥行（62 字符 `age1...`，可用 `age-keygen -y ~/projects/shiguang-news-publish/fav-backup-age.key > backup-recipient.pub`）保存为 `backup-recipient.pub`（仅此公钥上传至 DO `/etc/shiguang-fav/backup-recipient.pub`）。
   - **离线冷备份**：将 `fav-backup-age.key` 另存一份至阿欢个人离线密码管理器 / 纸质备份（丢失私钥将无法解密任何异机备份）。
3. **生成 `sgfav-ro` 专用只读 SSH 密钥**：
   - 在 Mini 执行：`ssh-keygen -t ed25519 -N '' -C 'mini-sgfav-ro' -f ~/.ssh/shiguang_fav_ro_do`
   - 将公钥 `~/.ssh/shiguang_fav_ro_do.pub` 传给 DO `fav-do-setup.sh install --reader-key`。
4. **首次设置单人登录密码（本人交互输入，绝不入日志/终端历史/Git）**：
   - DO 执行：`sudo -u sgfav /usr/bin/python3 -I /opt/shiguang-fav/current/tools/fav_server_entry.py passwd --auth-path /srv/shiguang-fav/auth/owner.json`
5. **审批首次部署动作**：
   - 批准 DO 执行 `fav-do-setup.sh`、`fav-do-deploy.sh`、启用 `shiguang-fav.service` 与 `shiguang-fav-backup.timer`；
   - 批准 DO 安装 nginx 安全头 snippet（**先挂 `Content-Security-Policy-Report-Only`**，全站无误拦后再切强制 CSP）与 `/api/fav/` 反代配置；
   - 批准 Mini 安装并加载 `/Library/LaunchDaemons/local.shiguang.fav-backup-pull.plist`。

---

## 3. 首次部署与安全上线步骤（审批通过后）

1. **DO 预检（只读零改动）**：
   ```bash
   sudo bash deploy/fav-do-setup.sh --check-only \
     --reader-key /tmp/shiguang_fav_ro_do.pub \
     --age-recipient-file /tmp/backup-recipient.pub
   ```
2. **DO 幂等建账号、目录与 systemd 单元**：
   ```bash
   sudo bash deploy/fav-do-setup.sh install \
     --reader-key /tmp/shiguang_fav_ro_do.pub \
     --age-recipient-file /tmp/backup-recipient.pub
   ```
3. **DO 部署已审 40 位 SHA 代码（强制校验归档 SHA-256 或干净 git `HEAD == SHA`）**：
   ```bash
   sudo bash deploy/fav-do-deploy.sh deploy \
     --sha <APPROVED_40_HEX_SHA> \
     --source /root/fav-release/shiguang-hot-<SHA>.tar.gz \
     --source-sha256 <APPROVED_TARBALL_64_HEX_SHA256> \
     --skip-systemctl --skip-healthcheck
   ```
4. **初始化 SQLite 库与设置本人密码（以 `sgfav` 身份，从任意目录可执行）**：
   ```bash
   sudo -u sgfav /usr/bin/python3 -I /opt/shiguang-fav/current/tools/fav_server_entry.py init-db \
     --db-path /srv/shiguang-fav/db/favorites.sqlite3 \
     --auth-path /srv/shiguang-fav/auth/owner.json \
     --site-root /var/www/news.kwinweng.com
   sudo -u sgfav /usr/bin/python3 -I /opt/shiguang-fav/current/tools/fav_server_entry.py passwd \
     --auth-path /srv/shiguang-fav/auth/owner.json
   ```
5. **启动私库服务、探活并启用 30 分钟加密备份定时器**：
   ```bash
   sudo systemctl enable --now shiguang-fav.service
   sudo bash deploy/fav-do-deploy.sh status
   sudo systemctl enable --now shiguang-fav-backup.timer
   sudo systemctl start shiguang-fav-backup.service
   cat /srv/shiguang-fav/backups/status.json
   ```
6. **配置 nginx（先挂 Report-Only CSP，保留 `location ^~ /api/ { return 404; }`）**：
   - 安装 [nginx-shiguang-news-headers.conf.example](../deploy/nginx-shiguang-news-headers.conf.example) 至 `/etc/nginx/snippets/shiguang-news-headers.conf`（保持 Stage 1 `Content-Security-Policy-Report-Only` 启用）。
   - 按 [nginx-fav.conf.example](../deploy/nginx-fav.conf.example) 拆装：
     - Part 1 → `/etc/nginx/conf.d/shiguang-fav-zones.conf`
     - Part 2 → `/etc/nginx/snippets/shiguang-fav-location.conf`
   - 在 `/etc/nginx/sites-enabled/news.kwinweng.com.conf` 中：
     - 保留原有 `location ^~ /api/ { return 404; }`；
     - 在 `location /`、静态图片正则 `location ~* \.(webp|jpe?g|png|gif|svg|ico)$` 与 `location = /robots.txt` 显式引入 `include /etc/nginx/snippets/shiguang-news-headers.conf;`，**并删除这几处原有的同名重复 `add_header` 行**（避免响应头重复）；
     - 在 HTTPS `server {}` 内引入 `include /etc/nginx/snippets/shiguang-fav-location.conf;`。
   - 验证并重载（使用 GET 验收，注意 L1 对 `HEAD` 请求返回 `405`）：
     ```bash
     sudo nginx -t && sudo systemctl reload nginx
     curl -sS -o /dev/null -D - https://news.kwinweng.com/api/fav/v1/auth/status   # 期望 200 + authenticated:false
     curl -sS -o /dev/null -D - https://news.kwinweng.com/api/other               # 期望 404（旧兜底仍生效）
     curl -sS -o /dev/null -D - https://news.kwinweng.com/api/fav/v1/state        # 期望 401（匿名零权限）
     ```
   - 浏览器回归全站文章、本地图、外链图、视频与 YouTube 嵌入，确认控制台零 CSP Report-Only 误报后，再按注释切换为强制 `Content-Security-Policy` 并 `sudo nginx -t && sudo systemctl reload nginx`。
7. **Mini 安装只读拉取 `launchd` 例程**：
   - 按 [fav-backup-pull.launchd.plist.example](../deploy/fav-backup-pull.launchd.plist.example) 头部注释安装脚本与 plist，并检查 `~/projects/shiguang-news-publish/state/fav-backup-ops-status.json` 中 `"healthy": true`。

---

## 4. 裸机灾备恢复步骤（空 DO 主机恢复，RTO ≤ 4h）

假设原 DO 主机彻底损毁，需从 Mini 内置盘最新加密包恢复至全新 Ubuntu 22.04 主机：

1. **在 Mini 选定并验真最新加密备份包**：
   ```bash
   ls -lt ~/projects/shiguang-news-publish/fav-backup-stage/fav-*.sqlite3.age | head -n 5
   python3 tools/verify_fav_restore.py \
     --backup-age ~/projects/shiguang-news-publish/fav-backup-stage/<LATEST>.sqlite3.age \
     --identity-file ~/projects/shiguang-news-publish/fav-backup-age.key
   ```
   确认输出 JSON 中 `"ok": true`、`"sha256_ok": true`、`"integrity_ok": true`、`"foreign_keys_ok": true`、`"trashed_preserved": true`、`"within_rto": true`。

2. **在目标 DO 主机重装环境与代码**：
   - 安装 `age`、`python3`（3.10+）、`nginx`、`rsync`（含 `/usr/bin/rrsync`）。
   - 执行 `fav-do-setup.sh install --reader-key ... --age-recipient-file ...`。
   - 执行 `fav-do-deploy.sh deploy --sha <APPROVED_SHA> --source <TARBALL> --source-sha256 <APPROVED_TARBALL_SHA256> --skip-systemctl --skip-healthcheck`。

3. **传输密文包与本地离线解密落库（私钥绝不留在 DO，临时落盘仅用 `0700` 目录！）**：
   - **推荐方式**：在 Mini 本地用 `age -d` 解密到受保护 `0700` 临时目录，经加密通道 `scp` 至 DO 的 `0700` 私有目录 `/root/fav-restore-tmp/` 后立即清理两端临时文件，**绝不把 `age` 私钥拷上 DO，也不将明文库落入共享 `/tmp`**。
   - 若紧急在受控临时环境解密，操作完须立即 `shred -u` / 删除私钥副本并轮换密钥对。
   - 在 DO 落库并锁死权限（`sgfav:sgfav 0600`）：
     ```bash
     sudo install -d -o root -g root -m 0700 /root/fav-restore-tmp
     sudo systemctl stop shiguang-fav.service || true
     sudo install -o sgfav -g sgfav -m 0600 /root/fav-restore-tmp/restored-favorites.sqlite3 /srv/shiguang-fav/db/favorites.sqlite3
     sudo rm -rf /root/fav-restore-tmp
     ```

4. **校验库完整性并强制清空旧 `sessions` 表（阻断灾前任何旧会话）**：
   ```bash
   sudo -u sgfav /usr/bin/python3 -I - <<'PY'
   import sqlite3
   conn = sqlite3.connect('/srv/shiguang-fav/db/favorites.sqlite3', timeout=5.0, isolation_level=None)
   conn.execute('PRAGMA journal_mode=DELETE;')
   conn.execute('PRAGMA synchronous=FULL;')
   conn.execute('PRAGMA foreign_keys=ON;')
   assert [r[0] for r in conn.execute('PRAGMA integrity_check;').fetchall()] == ['ok']
   assert conn.execute('PRAGMA foreign_key_check;').fetchall() == []
   conn.execute('BEGIN IMMEDIATE')
   deleted = conn.execute('DELETE FROM sessions').rowcount
   conn.execute('COMMIT')
   print(f'integrity ok, wiped {deleted} old session(s)')
   conn.close()
   PY
   ```

5. **重设 `owner.json` 单人密码（`0600`，从任意目录可执行）**：
   ```bash
   sudo -u sgfav /usr/bin/python3 -I /opt/shiguang-fav/current/tools/fav_server_entry.py passwd \
     --auth-path /srv/shiguang-fav/auth/owner.json \
     --db-path /srv/shiguang-fav/db/favorites.sqlite3
   ```

6. **启动服务、恢复 nginx 配置并执行恢复后验真**：
   ```bash
   sudo systemctl enable --now shiguang-fav.service shiguang-fav-backup.timer
   sudo nginx -t && sudo systemctl reload nginx
   sudo bash deploy/fav-do-deploy.sh status
   ```
   - 核查匿名访问 `/api/fav/v1/state`、`/api/fav/v1/items`、`/api/fav/v1/media/<sha>` 全返 `401`，`/api/other` 返 `404`。
   - 用新密码登录，抽查已存双语长文、图片与回收站状态（确认 `trashed` 未复活），执行一次流式 ZIP 导出确认可读。

---

## 5. 每月空环境自动恢复演练

在 Mini 本机对最新拉回的异机加密包执行只读无损演练（不修改任何源备份，临时目录自动销毁）：

```bash
LATEST=$(ls -1t ~/projects/shiguang-news-publish/fav-backup-stage/fav-*.sqlite3.age | head -n 1)
python3 tools/verify_fav_restore.py \
  --backup-age "${LATEST}" \
  --identity-file ~/projects/shiguang-news-publish/fav-backup-age.key \
  --report-out ~/projects/shiguang-news-publish/state/fav-restore-drill-latest.json
```

验收通过标准：退出码为 `0`，报告中 `"ok": true`、`"within_rto": true`、`"sha256_ok": true`、`"integrity_ok": true`、`"foreign_keys_ok": true`、`"media_blobs_failed": 0`、`"trashed_preserved": true`、`"sessions_after_wipe": 0`、`"http_checks.export_zip_ok": true`。

---

## 6. 秒级回滚手册

### 6.1 DO 代码版本秒级回滚（零触碰 SQLite 数据库）
```bash
sudo bash deploy/fav-do-deploy.sh rollback <PREV_40_HEX_SHA>
```
仅原子切回 `/opt/shiguang-fav/current` 并重启 `shiguang-fav.service` + 探活，`/srv/shiguang-fav/db/favorites.sqlite3` 与 `auth/owner.json` 原封不动。

### 6.2 DO 秒级摘除 `/api/fav/`（故障隔离，公开站 100% 零影响）
1. 从 `/etc/nginx/sites-enabled/news.kwinweng.com.conf` 注释或删去 `include /etc/nginx/snippets/shiguang-fav-location.conf;`。
2. 执行：
   ```bash
   sudo nginx -t && sudo systemctl reload nginx
   sudo systemctl stop shiguang-fav.service shiguang-fav-backup.timer
   ```
3. 核验：`/api/fav/*` 立刻回到原 `location ^~ /api/ { return 404; }`，公开静态站、`news-sync.timer` 与 `:05` 发布 100% 正常运行。

### 6.3 DO 彻底下线只读拉取权限（保留数据）
```bash
sudo bash deploy/fav-do-setup.sh rollback
```
清空 `sgfav-ro` SSH 公钥并停用 `shiguang-fav.service` 与 `shiguang-fav-backup.timer`；`/srv/shiguang-fav/db/` 与历史加密包完整保留供排查。

### 6.4 Mini 一键停用备份拉取 `launchd` 例程
```bash
sudo launchctl bootout system/local.shiguang.fav-backup-pull
sudo rm -f /Library/LaunchDaemons/local.shiguang.fav-backup-pull.plist
```
已拉回至 `~/projects/shiguang-news-publish/fav-backup-stage/` 的本地加密包不会删除。

# X 收件包改投 DO（2026-12-10）

情报站 bot（Grok box）每小时把 `x-posts-*.json` 用专用钥匙 ssh 写到 DO；Mac mini 每小时 `:55` 用只读身份从 DO 拉到内置盘 `~/projects/shiguang-news-publish/x-inbox-stage/`，`:05` 发布器（`tools/mac_publish.py`）直接读取该目录。读取端（`rebang/bloggers/x_inbox.py`）保持不变。

## 布局

| 位置 | 内容 |
|---|---|
| DO `/srv/shiguang-data/x-inbox/` | `xinbox:xinbox-ro 2750`；只有 `xinbox` 能写，`xinbox-ro` 能读，其他用户进不去 |
| DO `/usr/local/libexec/x-inbox-receive` | 接收脚本 = [`deploy/x-inbox-receive.py`](../../deploy/x-inbox-receive.py) |
| DO `/var/lib/xinbox/.ssh/authorized_keys` | root 所有；`restrict,command="/usr/local/libexec/x-inbox-receive /srv/shiguang-data/x-inbox"` + 情报站公钥 |
| DO `/var/lib/xinbox-ro/.ssh/authorized_keys` | root 所有；`restrict,command="/usr/bin/rrsync -ro /srv/shiguang-data/x-inbox"` + mini 拉取公钥 |
| DO `/etc/cron.d/shiguang-x-inbox-retention` | 每天 03:17 UTC 以 `xinbox` 身份删 30 天前的包、1 天前残留的 `.x-posts-*.tmp` |
| mini `~/.ssh/shiguang_xinbox_ro_do` | 只读拉取私钥（公钥见 [`deploy/x-inbox-keys/`](../../deploy/x-inbox-keys/)） |
| mini `~/projects/shiguang-news-publish/x-inbox-pull.sh` | [`tools/x_inbox_pull.sh`](../../tools/x_inbox_pull.sh) 的安装副本（默认只拉内置盘 stage，不访问外置盘；`x_inbox_copy.py` 仅作可选手工 `--dest` 镜像辅助） |
| mini `~/projects/shiguang-news-publish/x-inbox-stage/` | 内置盘上的 DO 镜像主目标（rsync 落盘目录，也是 `:05` 发布器 `REBANG_X_INBOX` 的直接读路径），保留 40 天 |
| mini `/Library/LaunchDaemons/local.shiguang.x-inbox-pull.plist` | [`deploy/x-inbox-pull.launchd.plist`](../../deploy/x-inbox-pull.launchd.plist)，以 `kwin` 身份 `:55` + 加载/开机时各跑一次。不能用用户级 LaunchAgent。 |

**macOS 隐私保护（TCC）**：launchd 任务访问外置盘 `/Volumes/kwin_SSD` 会被 TCC 拦截或触发交互弹窗卡死。自 item:948（方案 B1）起，`:55` 拉取与 `:05` 发布全程留在 Mini 内置盘 `~/projects/shiguang-news-publish/x-inbox-stage/`，默认链路不再读写外置盘，也不依赖 `x_inbox_copy.py` 或 venv Python 的外置盘放行。

两个用户的 shell 是 `/bin/sh`（sshd 要靠它跑强制命令），密码字段为 `*`（不能用密码登录，全局也已 `PasswordAuthentication no`）；`restrict` 禁掉 PTY 和各种转发。没有改 `sshd_config`、`shiguang-read` 或其他服务。

## 生产方调用

```sh
ssh -i <key> xinbox@159.65.11.18 "x-posts-YYYYMMDDTHH00Z.json <sha256>" < 文件
```

`SSH_ORIGINAL_COMMAND` 只按单个空格拆，必须正好两段，不经 shell。退出码：

| 码 | 输出 | 含义 |
|---|---|---|
| 0 | stdout `OK <sha256>` | 已原子落盘（`link`，不覆盖），文件 `0444` |
| 2 | stderr `BAD_ARGS` / `BAD_NAME` / `BAD_SHA` | 参数个数不对、文件名不合正则、sha 不是 64 位小写十六进制 |
| 3 | stdout `EXISTS` | 同名包已在，什么都没改（当正常跳过） |
| 4 | stderr `SHA_MISMATCH` | 内容和 sha 不符，没落盘 |
| 5 | stderr `TOO_LARGE` | 超过 5 MiB（正好 5 MiB 可以），没落盘 |
| 6 | stderr `EMPTY` | 空 stdin，没落盘 |
| 1 | stderr | 内部错误（磁盘满等），没落盘 |

和需求文档 3.1 第 4 条的差别：临时文件名是 `.NAME.<pid>.tmp`（防并发互踩）；新增 5（超限）、6（空包）两个码；`EXISTS` 在 sha 校验之后判定。

## 拉取

1. `rsync -rt --ignore-existing` 从 DO 拉到内置盘 `x-inbox-stage/`，只收 `x-posts-*.json`，排除点文件和子目录。stage 留 40 天（DO 留 30 天），不会重复下载，`:05` 发布器直接从此目录读取（净增 0 B）。
2. 在 `rsync` 前与 40 天清理均执行内置盘强校验：规范化路径后大小写不敏感拦截 `/volumes` 及 `/system/volumes/data/volumes`（含多斜杠与 `..`），复用 `rebang/private_file.py` 逐级 `openat(O_NOFOLLOW|O_DIRECTORY)` 校验从 `$HOME` 到 `$STAGE` 每一级目录均非软链、与 `$HOME` 同设备（`st_dev` 一致）、属主合规且非组/他写（`mode & 0o022 == 0`，严格放行生产默认 `0755`）；40 天清理与计数完全基于已打开的单一 `dir_fd`（`os.listdir(dir_fd)` + `os.stat(..., dir_fd=dir_fd, follow_symlinks=False)` + `os.unlink(..., dir_fd=dir_fd)`），不使用基于路径的 `find`，彻底消除 TOCTOU 窗口、绝不误删外置盘文件。
3. 默认 launchd 调度不传 `--dest`，不调用 `x_inbox_copy.py`，不访问任何 `/Volumes` 外置盘路径。仅在人工显式传 `--dest DIR` 时，才调用 `x_inbox_copy.py` 将 `x-inbox-stage/` 中缺失的包原子补拷到目标目录（先写点开头临时文件，再 `link()` 成正式名，不覆盖、不删目标文件；保留原 mtime，权限 `0644`），不影响 `:05` 发布主链路；支持 `--check-only` 只读预检（不联网、不写文件）。

日志：`~/projects/shiguang-news-publish/log/x-inbox-pull{,.err}.log`，失败不报警，`:05` 发布不依赖它。

## 联动切换与回退（checkout 外脚本 × `code-sha`）

`~/projects/shiguang-news-publish/x-inbox-pull.sh` 位于 `checkout` 之外，**必须与 `release-selection/code-sha` 联动备份、联动切换、失败联动回退**（无需 `sudo`，不改 plist）：
- **备份**：切版前以 `OLD_SHA` 命名备份现有 `x-inbox-pull.sh` 并记录 `shasum -a 256` 校验和。
- **联切**：在 `:15–:35` 窗口先用 `switch.py switch "$TARGET"` 切 `code-sha`；确认 `SWITCH_OK` 后再用同目录临时文件 + `mv` 原子安装 `checkout/tools/x_inbox_pull.sh`、核对 SHA-256 并跑 `/bin/sh "$BASE/x-inbox-pull.sh" --check-only`。严禁只切 `code-sha` 留旧拉取脚本（仍碰 SSD）。
- **联退**：安装/预检失败或 `:55→:05` 核验失败时，先用备份文件 + SHA-256 校验原子恢复旧 `x-inbox-pull.sh`，再在 `:15–:35` 执行 `switch.py rollback "$OLD_SHA"`。严禁只退 `code-sha` 留新拉取脚本（旧发布器读不到外置盘新包）。
- **新鲜度核验**：盯紧下一个 `:55` 拉取日志（`last exit code = 0`、`x-inbox-pull ok: staged=...`、`x-inbox-stage/` 新整点包落盘）与紧随的 `:05` 发布及公网 `/data/health.json`（X 源 `status=ok` 且时间推进）。完整可执行命令见 [MAC-PUBLISH.md](MAC-PUBLISH.md#checkout-外独立脚本-x-inbox-pullsh-联动切换与联动回退)。

## 安装（终审通过后）

DO（root，在放了 `x-inbox-receive.py`、`x-inbox-do-setup.sh` 和两把公钥的暂存目录里）：

```sh
sh x-inbox-do-setup.sh install --writer-key writer-grok-box.pub --reader-key reader-mini.pub
```

mini：见 plist 文件头注释（拷脚本 + `sudo install` plist 到 `/Library/LaunchDaemons` + `sudo launchctl bootstrap system ...`，需要 sudo 一次）。

## 回滚

- DO：`sh x-inbox-do-setup.sh rollback`：清空两把钥匙、删 cron；数据和用户保留。不影响直投 mini 的旧方式。
- mini：`sudo launchctl bootout system/local.shiguang.x-inbox-pull` 并删 plist。已拉到 `x-inbox-stage/` 的包不动。
- 情报站：切回原来直投 mini 的投递步骤即可，两种方式的包格式和文件名一致，读取端按 post id 去重。

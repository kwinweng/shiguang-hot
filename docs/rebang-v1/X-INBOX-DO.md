# X 收件包改投 DO（2026-12-10）

情报站 bot（Grok box）每小时把 `x-posts-*.json` 用专用钥匙 ssh 写到 DO；Mac mini 每小时 `:55` 用只读身份从 DO 拉到原 `x-inbox/`。读取端（`rebang/bloggers/x_inbox.py`）和发布流水线留在 mini，不改。

## 布局

| 位置 | 内容 |
|---|---|
| DO `/srv/shiguang-data/x-inbox/` | `xinbox:xinbox-ro 2750`；只有 `xinbox` 能写，`xinbox-ro` 能读，其他用户进不去 |
| DO `/usr/local/libexec/x-inbox-receive` | 接收脚本 = [`deploy/x-inbox-receive.py`](../../deploy/x-inbox-receive.py) |
| DO `/var/lib/xinbox/.ssh/authorized_keys` | root 所有；`restrict,command="/usr/local/libexec/x-inbox-receive /srv/shiguang-data/x-inbox"` + 情报站公钥 |
| DO `/var/lib/xinbox-ro/.ssh/authorized_keys` | root 所有；`restrict,command="/usr/bin/rrsync -ro /srv/shiguang-data/x-inbox"` + mini 拉取公钥 |
| DO `/etc/cron.d/shiguang-x-inbox-retention` | 每天 03:17 UTC 以 `xinbox` 身份删 30 天前的包、1 天前残留的 `.x-posts-*.tmp` |
| mini `~/.ssh/shiguang_xinbox_ro_do` | 只读拉取私钥（公钥见 [`deploy/x-inbox-keys/`](../../deploy/x-inbox-keys/)） |
| mini `~/projects/shiguang-news-publish/x-inbox-pull.sh`、`x_inbox_copy.py` | [`tools/x_inbox_pull.sh`](../../tools/x_inbox_pull.sh)、[`tools/x_inbox_copy.py`](../../tools/x_inbox_copy.py) 的安装副本 |
| mini `~/projects/shiguang-news-publish/x-inbox-stage/` | 内置盘上的 DO 镜像（rsync 目标），保留 40 天 |
| mini `/Library/LaunchDaemons/local.shiguang.x-inbox-pull.plist` | [`deploy/x-inbox-pull.launchd.plist`](../../deploy/x-inbox-pull.launchd.plist)，以 `kwin` 身份 `:55` + 加载/开机时各跑一次。不能用用户级 LaunchAgent。 |

**macOS 隐私保护（TCC）**：launchd 任务里 `/bin/sh`、`find`、`rsync` 访问 `/Volumes/kwin_SSD` 都报 `Operation not permitted`（12-10 两次实装都踩到），只有发布 venv 的 Python（uv `cpython-3.11.15`）被放行，`:05` 发布读收件箱靠的也是它。所以拉取分两步：rsync 先拉到内置盘的 `x-inbox-stage/`，再由 venv Python 跑 `x_inbox_copy.py` 拷进 SSD。将来换 venv 的 Python 版本时，发布和拉取会一起受影响，要一起验。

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

1. `rsync -rt --ignore-existing` 从 DO 拉到 `x-inbox-stage/`，只收 `x-posts-*.json`，排除点文件和子目录。stage 留 40 天（DO 留 30 天），不会重复下载。
2. `x_inbox_copy.py` 把 SSD `x-inbox/` 里还没有的包拷过去：先写点开头临时文件，再 `link()` 成正式名，已存在就跳过；不覆盖、不删 `x-inbox/` 里的任何文件；保留原 mtime，权限 `0644`。
3. SSD 没挂时第 2 步跳过、不建目录，包留在 stage，下一轮补上。rsync 失败也照样跑第 2 步。

日志：`~/projects/shiguang-news-publish/log/x-inbox-pull{,.err}.log`，失败不报警，`:05` 发布不依赖它。

## 安装（终审通过后）

DO（root，在放了 `x-inbox-receive.py`、`x-inbox-do-setup.sh` 和两把公钥的暂存目录里）：

```sh
sh x-inbox-do-setup.sh install --writer-key writer-grok-box.pub --reader-key reader-mini.pub
```

mini：见 plist 文件头注释（拷脚本 + `sudo install` plist 到 `/Library/LaunchDaemons` + `sudo launchctl bootstrap system ...`，需要 sudo 一次）。

## 回滚

- DO：`sh x-inbox-do-setup.sh rollback`：清空两把钥匙、删 cron；数据和用户保留。不影响直投 mini 的旧方式。
- mini：`sudo launchctl bootout system/local.shiguang.x-inbox-pull` 并删 plist。已拉到 `x-inbox/` 的包不动。
- 情报站：切回原来直投 mini 的投递步骤即可，两种方式的包格式和文件名一致，读取端按 post id 去重。

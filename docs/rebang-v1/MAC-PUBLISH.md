# Mac mini 快进发布

本手册不是上线授权。[项目验收入口](../../AGENTS.md)；已获准的资讯换版见 [手动换代码版本](#手动换代码版本)、[回退](#回退) 和 [上线只读健康检查](#上线只读健康检查)。不要据本手册操作 DO 或启动新的生产任务。首次生产推送和启用定时分别按阿欢批准的提交号、设备和影响范围办理。

## 入口与防护

- `tools/mac_publish.sh --code-sha FULL_SHA` 只用于专用 clone。由同一个标准账号从手动和系统 `launchd` 运行。`PATH` 和 `BOX_PYTHON` 使用绝对路径；需要 Python 3.11+、`beautifulsoup4`、`pillow`、`lxml`、`flock`、`realpath` 和支持原子推送的 Git。`PATH` 将该 Python 环境的 `bin` 放在系统目录之前，以便接收脚本调用同一环境的 `python3`。
- 代码固定在 detached HEAD（必须等于 `--code-sha`），不自动拉入生产代码，换代码只能手动（见下文）；每轮只 `fetch` 两个数据来源 ref，不 reset/clean。首轮以远端 `main:tg.db` 为起点，最多只替换仍与固定提交一致的 `tg.db`；后续保留本地采集数据和运行缓存。专用工作区不要运行任何其他会写 DB、采集缓存或发布的入口。不读取翻译密钥。来源登录只认固定位置 `<账号家目录>/.config/rebang/weibo-cookie.txt`、`weread-session.json`，家目录取系统账号库（`pwd`），不看继承的 `HOME`。规则在 `rebang/private_file.py`：从 `/` 起逐级不跟软链接地打开；每级上级目录须是 root 或本账号所有、组和其他人不可写、没有允许类 ACL（macOS 家目录自带的 `everyone deny delete` 可以）；`rebang` 目录须本账号所有、0700、无 ACL；文件须是本账号的普通文件、0600 以内且本人可读、只有一个硬链接、无 ACL。合格才把**路径**交给采集脚本（发布器只打开检查、不读内容）；否则把对应环境变量置空（明确禁用，不依赖备用路径），该平台显示「未配置」。这只是预检：采集器读取时在同一个文件描述符上按同样规则再查，检查后被换掉只会读失败、降级为未配置。不继承 `REBANG_WEIBO_COOKIE`/`REBANG_WEREAD_SESSION` 环境变量。真正进入采集前打印 `source_credentials=weibo,weread`（或 `none`），只表示本地预检通过，不代表登录有效，也不含内容；`HALT` 等提前停下的轮次不打印。落盘用 `python -m rebang.bloggers.weibo save-cookie` 和 `weread login --session …`，见 `COLLECTION-RECOVERY.md`。
- 持锁依次跑旧流水线、`rebang_refresh.sh --no-publish`、`write_build_info.py`。有 SQLite journal/WAL/SHM 就拒绝。在临时 Git index 上从 `main` 父提交构造纯 `tg.db` 数据提交，提交信息固定为 `Refresh public collection data`；**库没变也照样建一个空的数据提交**（树与父提交相同），所以每轮 `main` 都会前进一个提交。下一轮靠 `refs.json` 记录的 SHA 认出这是自己推的，空提交同样适用。`build-info.json` 的 `source_commit` 是固定运行代码，不是数据提交；`database_sha256` 对比实际入库的 blob。
- `publish_pages.sh --dry-run --already-built` 只打包。新入口以观察到的 `gh-pages` 为唯一父提交，保持打包 tree 不变。把父包和待推包分别 `git archive` 到干净树，给原版 `deploy/news-sync.sh --dry-run` 检查。公网 `data/meta.json` 须与父包 `rebang/data/meta.json` 字节一致，才把父包作为本地基线；它不证明接收端安装的每个文件都相同。
- 持同一把发布锁，从同一父提交取 `rebang/data/search-index.json`（非空普通文件），与公网 HTTPS `data/search-index.json` 的 HTTP 200 响应逐字节比对。仅成功时把该轮私有临时文件路径作为 `REBANG_VERIFIED_SEARCH_BASELINE` 传给 v11 刷新；轮次结束即清理，不持久化、不打包、不改变搜索输出，也不从内部归档兜底。该路径只供后续构建使用，消费者仍须验证索引结构。缺文件、下载失败、非 200 或字节不符，在初始化检查点和采集前退出 1，记录 `Mac publish failed` 到现有错误日志；不推送、不写 HALT，下一轮重新核对。推送前也核对候选包包含非空普通索引、归档字节与候选 Git blob 一致；不推送会使下一轮失去基线的包。`file://` 合成演练不访问公网、不提供这个基线，但与公网发布应用同一候选文件和归档字节校验。
- 校验后再 `ls-remote` 核对远端两个 ref，然后只调用一次 `LC_ALL=C git push --atomic --porcelain`：`main` 和 `gh-pages` 都是**真正的更新**（各自是父提交的新子提交，推送前核对是快进且不等于原值），都进同一个原子事务，每个都带 `--force-with-lease=<ref>:<建包时的 SHA>`。客户端发现任何一边已变就整次拒绝；服务端在同一个事务里核对两边的旧值，推送途中有人改动任何一边（包括 `gh-pages` 回退到祖先、别人改了 `main` 的 `tg.db`），也整次拒绝，不会发布旧库页面、不会清 HALT。不降级、不重试。普通快进不是独占写入权，切换前必须排除其他写入口。
- `.git/mac-publish/HALT` 在发起推送前创建，成功记录两条远端 ref 后才清除。推送被拒、结果不明、或发现未经预期的 ref 变化，都停止后续手动和定时轮次。保留 `tg.db`、`refs.json`、`HALT` 和日志，核对两个真实远端 SHA、候选 SHA、数据库和公网，再另行批准恢复。不要自动删标记、覆盖库、重置分支或强推旧包。接收校验失败未推送，保留本地库；常规下一轮可在同一远端基线上重试。
- `refs.json` 用同目录临时文件 + `fsync` + rename 原子替换。它读不出、不是两条 ref 的完整 SHA 记录、或记录的 SHA 在本地不是可用的 commit（对象不存在、是 tree/blob）时，写 HALT 停发，原文件、库都不动，等人工核对。
- 一开始 `fetch` 失败时从严判断，拿不准就写 HALT（`refs.json` 在 `fetch` 之前就先校验）：
  - `fetch` 的 stderr（`LC_ALL=C`）里有 `couldn't find remote ref` → 立刻写 HALT，不再看后续复查（复查时分支恢复了也一样，远端断开了也一样）。
  - 否则跑 `ls-remote --refs`。它**成功**时一律写 HALT：缺 `main` 或 `gh-pages`、`gh-pages` 不等于 `refs.json` 里的值、输出有看不懂的行，各有对应原因；都没有也写 HALT（`fetch` 失败而远端能连上，原因不明）。
  - 只有 `ls-remote` 本身也失败（断网、认证）、且前面没看到任何明确异常 → 报 `remote unreachable` 退出 1，不写 HALT，下一轮自然重试。
- 推送回执逐行核对：只认 Git 的 `To …` 抬头、恰好两条状态行、`Done`，多出任何行（含残缺状态行、空行）都按回执不明处理，HALT 保留。

旧入口不再直接发布：`rebang_refresh.sh` 必须显式传 `--no-publish`，`publish_pages.sh` 必须传 `--dry-run`。Box 默认模式在采集前拒绝；`--test-dir` 不调用 Git，`--no-publish` 仍可推送 `tg.db` 到 `main`，不可与 Mini 并行运行。

## main 正常合并后继续发布（11/25 起）

每轮开始 `fetch` 远端两条 ref，和 `refs.json`（上次成功推送后的两条 ref）比：

- **一样**：照常。
- **只有 `main` 往前走了，且是正常合并**——新 `main` 是记录里 `main` 的后代、`gh-pages` 与记录完全一致、`tg.db` 在 Git 树里的模式/类型/blob 与记录里的 `main` 一致——日志打印 `main advanced normally <旧>..<新>; publishing on it with pinned code <SHA>`，**不写 HALT**。仍用固定的老代码采集建站，数据提交接在新 `main` 上，推送成功后 `refs.json` 更新为新值。`build-info.json` 的 `source_commit` 仍是固定代码。只改文档、改代码的合并都一样，新代码要等手动换版本才生效。
- **其他情况都 HALT（与原来一样）**：历史改写/非后代、别人改了 `tg.db`（含只改文件模式、删掉它）、`gh-pages` 有任何变化（含回退到祖先）。
- **首次启动/升级**：远端 `main` 必须包含当前 `--code-sha`，否则报 `remote main must contain --code-sha`，不写 `refs.json`、不动库、不写 HALT。

本轮进行中有人合并 `main`：

「跳过」的条件很窄：`gh-pages` 在**每一次**观测里（`ls-remote`、推送回执、重新 `fetch`）都等于建包时的值，而且 `main` 的变化能核实为正常合并。复查只能确认、不能洗掉前面已经看到的异常。

- `ls-remote` 时发现 `main` 已被正常合并、`gh-pages` 等于基线 → 再 `fetch` 一次，`gh-pages` 仍是基线、`main` 从建包值经 `ls-remote` 看到的值到现在都是正常合并 → 不推送，退出码 75，stderr `Mac publish skipped: main advanced normally during this round; nothing published, no HALT, checkpoint unchanged…`。不写 HALT，**不推进 `refs.json`**（首轮跳过时 `refs.json` 停在初始化写入的建包基线）。本地新采的库保留，下一轮在新 `main` 上一起提交。`ls-remote` 看到 `gh-pages` 有任何不同或缺失 → HALT，哪怕复查时已恢复。
- `ls-remote` 之后、推送前被合并 → 客户端 lease 拒绝。只有 `--porcelain` 回执逐行恰好是：`main` 为 `!` + `[rejected] (stale info)`、`gh-pages` 为 `!` + `[rejected] (atomic push failed)`（只是被原子推送连带）、两行的源 SHA 都等于本轮候选、以 `Done` 结尾，并且重新 `fetch` 后 `gh-pages` 仍是基线、`main` 是正常合并，才删掉本轮刚建的 HALT、按上面的「跳过」处理。回执里 `gh-pages` 是 `stale info` 一律 HALT。
- 推送途中（服务端已读出 ref 之后）被人改动 → 服务端回 `[remote rejected] (atomic transaction failed)`，两边都不动。这种情况分不清是正常合并还是别的写入，**一律保守停发（HALT）**，本地库有变化时也一样，人工核对后再恢复。
- 断线、超时（15 分钟）、回执缺行/截断/只有一条 ref、远端钩子拒绝、复查失败或复查发现别的变化 → 退出码 1，HALT 保留；已有的 HALT 从不自动清。

## 手动换代码版本

本节恢复 A-29 的持锁无损换版。只在测试全过、独立复核通过、目标已合入远端 `main` 且本次获准时执行；只操作同一个已存在的发布任务。全程不读库内容、不复制或改写 `tg.db`，不改 `.git/mac-publish/refs.json`，不清 `HALT`，不强推，也不手动补跑发布。

1. **使用发布器的同一把锁。** 在 Mini 的专用发布工作区、避开 `:00–:10`，执行 `sudo flock -n -E 75 .git/mac-publish/lock zsh -f`。退出码 75 表示未拿到锁，此时什么都不改。以下各步（包括出错时的恢复）都在同一个持锁 shell 中逐条执行；Git 命令由 plist 的 `UserName` 专用发布账号运行。换版后核对任务已正确装回才退出 shell。
2. **确认原状和目标。** 工作区必须是 detached HEAD；记录 HEAD、`launchctl print` 的已加载 `--code-sha`、磁盘原 plist 的 `--code-sha` 和公网发布包的 `source_commit`，四者一致才记为 `OLD_SHA`。获取远端 `main`，确认 `TARGET` 是其中一个可解析的完整提交。换版前一并保存 `OLD_SHA`、本次 `TARGET` 和两者的对应关系，供回退核对。不得有其它写入者、挂起推送或 `HALT`。`refs.json` 必须是可读的非符号链接普通文件，且只记录 `refs/heads/main`、`refs/heads/gh-pages`，两者都是完整可解析的本地提交。核对远端 `gh-pages` 与记录一致；远端 `main` 与记录一致，或是 `tg.db` 树条目（模式、类型、blob）未变的正常后继。缺记录或无法核对就停，不让发布器重新初始化检查点。
3. **确认不会触碰数据。** 核对工作树和索引没有其它变更（只允许未暂存的 `tg.db`），`git ls-files --others --exclude-standard` 必须没有输出（发布器会拒绝任何未忽略的未跟踪文件）；已忽略文件不得与目标跟踪路径冲突。确认 `OLD_SHA` 和 `TARGET` 的树中 `tg.db` 都是仓库根目录的普通文件；生产路径也是非符号链接的普通文件，没有 `tg.db-journal`、`tg.db-wal` 或 `tg.db-shm`。只记录 `tg.db` 的 inode、大小和修改时间（`stat -f '%i %z %m' tg.db`），另记 `refs.json` 的指纹，供对照。
4. **先保存原 plist，再暂卸现有任务。** 对照当前已加载的标签和 plist 路径（通常为 `system/local.shiguang.news-publish`、`/Library/LaunchDaemons/local.shiguang.news-publish.plist`）。先把原 plist 备份到权限受限的目录，确认备份与原件一致且 `--code-sha` 等于 `OLD_SHA`；备份或核对失败就停止，不暂卸任务。再用 `launchctl bootout "$LABEL"` 暂卸任务，以 `launchctl print "$LABEL"` 确认确实未加载，方可换代码。如果暂卸或核对出错，按[切换中失败的回退步骤](#回退)确认任务状态并恢复，不开始换代码。
5. **只换代码、HEAD 和索引。** 以下两条在专用工作区根目录以发布账号执行；两条都通过才继续。不要使用 `reset --hard` 或强制检出。

   ```sh
   git restore --source="$TARGET" --staged --worktree -- . ':(top,exclude)tg.db'
   git reset --mixed --no-refresh "$TARGET"
   ```

   核对 HEAD 等于 `TARGET`、无暂存改动、仅 `tg.db` 可有未暂存差异；核对数据库的文件类型、inode、大小和修改时间、SQLite 旁路文件不存在、`refs.json` 指纹和 `HALT` 原状都未变。
6. **同步 `--code-sha` 再装回。** 把原 plist 的 `--code-sha` 值改为同一个 `TARGET`，不改变其它参数和触发配置。用 `plutil -lint` 检查并核对值，用 `launchctl bootstrap system "$PLIST"` 装回原任务。用 `launchctl print "$LABEL"` 查看真实加载的参数，确认是 `TARGET` 后才释放锁。只等下一次定时轮次自然运行，然后做[上线只读健康检查](#上线只读健康检查)。

## 回退

- **切换过程中失败：** 留在原持锁 shell，核对 detached HEAD、磁盘 plist、已加载参数（或已确认暂卸）与刚才执行到的步骤相符。出现记录的 `OLD_SHA` 和本次 `TARGET` 以外的版本，或任务状态不明，立即冻结。如果已经尝试装回，先在锁内确认状态；只在可安全确认的情况下把同一任务暂卸并核实。任务停稳后，用第 5 步（把 `TARGET` 设为 `OLD_SHA`）恢复除 `tg.db` 外的工作树、索引和 detached HEAD，即便 HEAD 没变也要恢复可能部分写入的代码。放回原 plist；先按第 5–6 步核对数据库元数据、检查点、HEAD 和磁盘 plist，再装回原任务。只有核实实际加载的 `--code-sha` 为 `OLD_SHA` 后才释放锁。
- **上线后健康检查失败：** 立即报告，按换版第 1 步取得同一把锁。使用换版前保存的两个完整 SHA 和原 plist 备份。回退时，第 2 步的版本核对改用以下条件：detached HEAD 和已加载的 `--code-sha` 均须等于本次 `TARGET`，磁盘 plist 的 `--code-sha` 也须等于 `TARGET`，原备份须对应 `OLD_SHA`。公网 `source_commit` 可为 `OLD_SHA` 或本次 `TARGET`；其它值或无法核实就冻结。公网仍为旧版时即可在锁内回退，无须等待新版先发布。
- 两种允许的公网状态都须通过第 2 步其余检查，包括无其它写入者、挂起推送或 `HALT`，检查点与远端 ref 可核对。按第 3 步记录本次回退开始时的数据库元数据和检查点指纹，核对数据路径与工作树。保留换版前的 `OLD_SHA` 原 plist 备份，不用本次磁盘 plist 覆盖它；核验原备份后，再按第 4 步的 `bootout` 和 `print` 暂卸并确认任务停稳。第 5 步两条命令的目标均使用已记录的 `OLD_SHA`。核对同一步的全部数据不变量，恢复原 plist，再按第 6 步检查并装回任务，确认 HEAD 和实际加载参数都为 `OLD_SHA` 后释放锁。等原定时任务自然发布，再核验 `OLD_SHA`。不回灌数据，不重置远端引用。
- 拿不到锁、终端断开后状态不明、出现 `HALT`、检查点变化或无法确认未碰数据时，保留现场，立即用「🙋等阿欢」报告。健康检查失败最多回退一次；回退失败或回退后核验仍失败时不重复尝试。

## 上线只读健康检查

等待现有定时发布和接收流程完成。确认该轮 `published main=…` 和发布校验成功、公网首页正常；查看同一 `gh-pages` 提交的 `build-info.json`，其 `source_commit` 必须等于切换后的目标（回退时是 `OLD_SHA`），且公网 `data/meta.json` 与这个提交的 `rebang/data/meta.json` 逐字节一致。只读核验，不写数据、不重启、不读凭据。未核实不报已上线或已恢复；把核验结果和合并提交号回报给小玉米。

## 贴给 Mini 本机 T3 的切换指令（获批后才执行）

1. 在 Mini 本机使用专用标准账号，核对阿欢批准的提交 SHA。新建专用 clone（不使用 Air 工作树、试跑目录或已有开发目录），从 `origin/fix/zixun-collection-recovery` 取该提交，`git checkout --detach "$APPROVED_SHA"` 后确认 `git rev-parse HEAD` 完全一致。准备稳定的日志目录和 Python 环境；用最小权限、可吊销的仓库专用身份及非交互认证，不读凭据文件、不改分支保护。确认盒子与其他采集发布入口无在途写入、不会自动重启。先保留最后可信数据库及所需公开归档/媒体的独立备份；只用可核实的公开缓存，不用 177 文件试跑包替代生产数据。父包检查仍要求 `max(100, ceil(公开基线文件数 × 0.5))`，如果规模或内容不合格就停，不降低门槛或伪造新鲜度。
2. 复制 `tools/mac_publish.launchd.plist.example` 到未安装的本地文件，将账号、路径、HOME 和完整 SHA 改为实际绝对值，`plutil -lint`，确认没有 `RunAtLoad` 或 `KeepAlive`。在相同账号和最小环境中用 `file://` 裸仓库跑 `tests/test_mac_publish.py`；核对 Python/`flock`/`realpath` 路径、GitHub 和公开来源网络。记录现网公网 meta 指纹。没有单轮生产写入批准，不运行指向真实 `origin` 的入口。
3. 批准首发后，在同一账号和 plist 环境**手动运行一次**，不要先装任务。示例路径与模板对应（按实填值，不传密钥）：

   ```sh
   env -i HOME=/Users/shiguang-news \
     PATH=/opt/shiguang-news/venv/bin:/opt/homebrew/bin:/usr/bin:/bin \
     BOX_PYTHON=/opt/shiguang-news/venv/bin/python3 \
     /bin/sh /opt/shiguang-news/checkout/tools/mac_publish.sh --code-sha "$APPROVED_SHA"
   ```

   核对 `validation=passed`、推送回执、两条远端 ref、代码 SHA、数据库哈希与用时。等待现有接收流程自然触发；以回执中的 `gh-pages` SHA 比对 `git show "$PAGES_SHA:rebang/data/meta.json"` 与公网 HTTPS `https://news.kwinweng.com/data/meta.json`（重新请求、比较原始字节 SHA-256，不只看 HTTP 200）。确认新条目能打开、仍 noindex，记录推包到公网更新时间；如果可获得现有接收回执，核对其 `published=true` 和对应包，不自行登录或操作 DO。公网不匹配、无新内容或指标明显异常就停，不重发或装任务。首次真实包要记录采集/建站总耗时、磁盘峰值和上传/收包延迟，确认小时调度有余量。
4. 首发公网验收通过并另获调度批准后，才由获批操作者将已检查的 plist 安装到 `/Library/LaunchDaemons/local.shiguang.news-publish.plist`（root:wheel、0644，日志目录允许专用账号写），执行 `launchctl bootstrap system /Library/LaunchDaemons/local.shiguang.news-publish.plist`。用 `launchctl print system/local.shiguang.news-publish` 核对身份和等待状态。保留 `StartCalendarInterval` 的 `Minute=5`；不 `kickstart`，不手动代跑。等系统本地时间下一个 `:05` 的自然触发，记录启动、结束和日志，再用同一套公网指纹核对该轮是新包。不能看到日志或公网新版本就报待验，不宣称迁移完成。FileVault、来电开机、桌面登录、DO、旧盒子均不在这段指令的变更范围内。

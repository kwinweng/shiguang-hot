# Mac mini 快进发布

本手册不是上线授权。合并 `main` 按 [合并规矩](../../AGENTS.md#合并规矩2026-11-29-阿欢本人确认合并审批以本节为准)。资讯更换 A-61 选择文件、回退和健康检查按 [资讯换版与回退](../../AGENTS.md#资讯换版与回退)。不要据本手册操作 DO 或启动新的生产任务。首次生产推送和启用定时分别按阿欢批准的提交号、设备和影响范围办理。

## 入口与防护

- `tools/mac_publish.sh --code-sha FULL_SHA` 只用于专用 clone。由同一个标准账号从手动和系统 `launchd` 运行。`PATH` 和 `BOX_PYTHON` 使用绝对路径；需要 Python 3.11+、`beautifulsoup4`、`pillow`、`lxml`、`flock`、`realpath` 和支持原子推送的 Git。`PATH` 将该 Python 环境的 `bin` 放在系统目录之前，以便接收脚本调用同一环境的 `python3`。
- 代码固定在 detached HEAD（必须等于 `--code-sha`），不自动拉入生产代码，换代码只能手动（见下文）；每轮只 `fetch` 两条远端 ref，不 reset/clean。`tg.db` 是检出根目录中已存在的被忽略文件，不从 Git 初始化、复制或归档。缺 `refs.json` 或数据库即停止。专用工作区不要运行任何其他会写 DB、采集缓存或发布的入口。不读取翻译密钥。来源登录只认固定位置 `<账号家目录>/.config/rebang/weibo-cookie.txt`、`weread-session.json`，家目录取系统账号库（`pwd`），不看继承的 `HOME`。规则在 `rebang/private_file.py`：从 `/` 起逐级不跟软链接地打开；每级上级目录须是 root 或本账号所有、组和其他人不可写、没有允许类 ACL（macOS 家目录自带的 `everyone deny delete` 可以）；`rebang` 目录须本账号所有、0700、无 ACL；文件须是本账号的普通文件、0600 以内且本人可读、只有一个硬链接、无 ACL。合格才把**路径**交给采集脚本（发布器只打开检查、不读内容）；否则把对应环境变量置空（明确禁用，不依赖备用路径），该平台显示「未配置」。这只是预检：采集器读取时在同一个文件描述符上按同样规则再查，检查后被换掉只会读失败、降级为未配置。不继承 `REBANG_WEIBO_COOKIE`/`REBANG_WEREAD_SESSION` 环境变量。真正进入采集前打印 `source_credentials=weibo,weread`（或 `none`），只表示本地预检通过，不代表登录有效，也不含内容；`HALT` 等提前停下的轮次不打印。落盘用 `python -m rebang.bloggers.weibo save-cookie` 和 `weread login --session …`，见 `COLLECTION-RECOVERY.md`。
- 持锁依次跑旧流水线、`rebang_refresh.sh --no-publish`、`write_build_info.py`。有 SQLite journal/WAL/SHM 就拒绝。`main` 的候选提交沿用父提交的树，永远是空提交；保留 `Refresh public collection data` 提交信息及双引用原子租约。`build-info.json` 的 `source_commit` 是固定运行代码，`database_sha256` 与本地库比对，不生成 Git 数据库对象。
- `publish_pages.sh --dry-run --already-built` 只打包。新入口以观察到的 `gh-pages` 为唯一父提交，保持打包 tree 不变。把父包和待推包分别 `git archive` 到干净树，给原版 `deploy/news-sync.sh --dry-run` 检查。公网 `data/meta.json` 须与父包 `rebang/data/meta.json` 字节一致，才把父包作为本地基线；它不证明接收端安装的每个文件都相同。
- 持同一把发布锁，从同一父提交取 `rebang/data/search-index.json`（非空普通文件），与公网 HTTPS `data/search-index.json` 的 HTTP 200 响应逐字节比对。仅成功时把该轮私有临时文件路径作为 `REBANG_VERIFIED_SEARCH_BASELINE` 传给 v11 刷新；轮次结束即清理，不持久化、不打包、不改变搜索输出，也不从内部归档兜底。该路径只供后续构建使用，消费者仍须验证索引结构。缺文件、下载失败、非 200 或字节不符，在采集前退出 1，记录 `Mac publish failed` 到现有错误日志；不推送、不写 HALT，下一轮重新核对。推送前也核对候选包包含非空普通索引、归档字节与候选 Git blob 一致；不推送会使下一轮失去基线的包。`file://` 合成演练不访问公网、不提供这个基线，但与公网发布应用同一候选文件和归档字节校验。
- 校验后再 `ls-remote` 核对远端两个 ref，然后只调用一次 `LC_ALL=C git push --atomic --porcelain`：`main` 和 `gh-pages` 都是**真正的更新**（各自是父提交的新子提交，推送前核对是快进且不等于原值），都进同一个原子事务，每个都带 `--force-with-lease=<ref>:<建包时的 SHA>`。客户端发现任何一边已变就整次拒绝；服务端在同一个事务里核对两边的旧值，推送途中有人改动任何一边（包括 `gh-pages` 回退到祖先、别人把 `tg.db` 加回 `main`），也整次拒绝，不会发布旧库页面、不会清 HALT。不降级、不重试。普通快进不是独占写入权，切换前必须排除其他写入口。
- `.git/mac-publish/HALT` 在发起推送前创建，成功记录两条远端 ref 后才清除。推送被拒、结果不明、或发现未经预期的 ref 变化，都停止后续手动和定时轮次。保留 `tg.db`、`refs.json`、`HALT` 和日志，核对两个真实远端 SHA、候选 SHA、数据库和公网，再另行批准恢复。不要自动删标记、覆盖库、重置分支或强推旧包。接收校验失败未推送，保留本地库；常规下一轮可在同一远端基线上重试。
- `refs.json` 用同目录临时文件 + `fsync` + rename 原子替换。它读不出、不是两条 ref 的完整 SHA 记录、或记录的 SHA 在本地不是可用的 commit（对象不存在、是 tree/blob）时，写 HALT 停发，原文件、库都不动，等人工核对。
- 一开始 `fetch` 失败时从严判断，拿不准就写 HALT（`refs.json` 在 `fetch` 之前就先校验）：
  - `fetch` 的 stderr（`LC_ALL=C`）里有 `couldn't find remote ref` → 立刻写 HALT，不再看后续复查（复查时分支恢复了也一样，远端断开了也一样）。
  - 否则跑 `ls-remote --refs`。它**成功**时一律写 HALT：缺 `main` 或 `gh-pages`、`gh-pages` 不等于 `refs.json` 里的值、输出有看不懂的行，各有对应原因；都没有也写 HALT（`fetch` 失败而远端能连上，原因不明）。
  - 只有 `ls-remote` 本身也失败（断网、认证）、且前面没看到任何明确异常 → 报 `remote unreachable` 退出 1，不写 HALT，下一轮自然重试。
- 推送回执逐行核对：只认 Git 的 `To …` 抬头、恰好两条状态行、`Done`，多出任何行（含残缺状态行、空行）都按回执不明处理，HALT 保留。

旧入口不再直接发布：`rebang_refresh.sh` 必须显式传 `--no-publish`，`publish_pages.sh` 必须传 `--dry-run`。Box 默认模式在采集前拒绝；`--test-dir` 只供合成数据演练，不调用 Git，不拿生产库做输入。`--no-publish` 的旧数据库同步在任一端不再跟踪 `tg.db` 时拒绝；不可用作 Mini 回退入口。

## main 正常合并后继续发布

每轮开始 `fetch` 远端两条 ref，和 `refs.json`（上次成功推送后的两条 ref）比：

- **一样**：照常。
- **只有 `main` 往前走了，且是正常合并**——新 `main` 是记录里 `main` 的后代、`gh-pages` 与记录完全一致、`tg.db` 未被跟踪，也未在期间临时加入——日志打印 `main advanced normally <旧>..<新>; publishing on it with pinned code <SHA>`，**不写 HALT**。仍用固定的老代码采集建站，空提交接在新 `main` 上，推送成功后 `refs.json` 更新为新值。`build-info.json` 的 `source_commit` 仍是固定代码。只改文档、改代码的合并都一样，新代码要等手动换版本才生效。
- **原地迁移仅有一次例外**：选择已换到新版，远端 `main` 只在第一父链上移除记录中的普通 `tg.db` 一次，移除前库树条目不变、之后未加回；`gh-pages` 仍须等于记录。成功发布后正常推进 `refs.json`，不能手工改它。其余异常（历史改写、重新跟踪数据库、`gh-pages` 变化）写 `HALT`。
- **升级**：远端 `main` 必须包含当前 `--code-sha`，否则报 `remote main must contain --code-sha`，不写 `refs.json`、不动库、不写 HALT。

本轮进行中有人合并 `main`：

「跳过」的条件很窄：`gh-pages` 在**每一次**观测里（`ls-remote`、推送回执、重新 `fetch`）都等于建包时的值，而且 `main` 的变化能核实为正常合并。复查只能确认、不能洗掉前面已经看到的异常。

- `ls-remote` 时发现 `main` 已被正常合并、`gh-pages` 等于基线 → 再 `fetch` 一次，`gh-pages` 仍是基线、`main` 从建包值经 `ls-remote` 看到的值到现在都是正常合并 → 不推送，退出码 75，stderr `Mac publish skipped: main advanced normally during this round; nothing published, no HALT, checkpoint unchanged…`。不写 HALT，**不推进 `refs.json`**。本地新采的库保留，下一轮在新 `main` 上重新构建站点。`ls-remote` 看到 `gh-pages` 有任何不同或缺失 → HALT，哪怕复查时已恢复。
- `ls-remote` 之后、推送前被合并 → 客户端 lease 拒绝。只有 `--porcelain` 回执逐行恰好是：`main` 为 `!` + `[rejected] (stale info)`、`gh-pages` 为 `!` + `[rejected] (atomic push failed)`（只是被原子推送连带）、两行的源 SHA 都等于本轮候选、以 `Done` 结尾，并且重新 `fetch` 后 `gh-pages` 仍是基线、`main` 是正常合并，才删掉本轮刚建的 HALT、按上面的「跳过」处理。回执里 `gh-pages` 是 `stale info` 一律 HALT。
- 推送途中（服务端已读出 ref 之后）被人改动 → 服务端回 `[remote rejected] (atomic transaction failed)`，两边都不动。这种情况分不清是正常合并还是别的写入，**一律保守停发（HALT）**，本地库有变化时也一样，人工核对后再恢复。
- 断线、超时（15 分钟）、回执缺行/截断/只有一条 ref、远端钩子拒绝、复查失败或复查发现别的变化 → 退出码 1，HALT 保留；已有的 HALT 从不自动清。

## A-61：手动换代码版本

- 固定入口读取 `release-selection/code-sha`，只接受完整 SHA。发布工作区必须已经是相同的 detached HEAD；入口只验证、不检出。GitHub 是放行依据：目标必须在 `main` 且该精确提交的 `.github/workflows/news-release-validation.yml` 已成功。PR head 的检查不能替代合并 SHA 的检查。日常换版不改 root 管理的入口、plist 或权限。
- **换版必须同时持有两把现有锁**：`release-selection/lock` 阻止入口读取半套选择，`checkout/.git/mac-publish/lock` 等待在途发布结束并阻止另一轮采集/推送。A-61 入口先取选择锁，发布器随后取发布锁；切换也按这一顺序非阻塞取两把锁。忙或不明就退出，不替换锁文件、不把一次 `lsof` 当成锁。两把锁要覆盖全部核对、代码切换、选择文件原子更新和最终回读。
- 只改选择文件会在拉取前得到 `checkout SHA differs from selected SHA`。#148 成功是两边同为 `c241e53e`；#149 第一次只改选择文件，工作区仍是 `c241e53e`，不是因为缺提交。旧版的 `tg.db` 树条目与 #149 不同：普通 `checkout`、`restore` 或 `reset --hard` 可能改写/删除生产库，不能当换版或回退做法。
- 旧发布器遇到主干移除 `tg.db` 会自动写 `HALT`；**不得先合并移除提交、再等迁移批准**。切换前后都以 [AGENTS.md](../../AGENTS.md#资讯换版与回退) 的拒绝条件为准。跨跟踪边界的唯一方案见 [生产库原地迁移（待批准）](TGDB-MIGRATION.md)。不运行旧版手册的复制库、恢复库、强制检出或清 HALT 步骤。

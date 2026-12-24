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

线上真实机制（2026-12-08 在 Mini 上只读核实）：

- `system/local.shiguang.news-publish` 每小时 `:05` 以 `kwin` 运行 `/Library/ShiguangNewsPublish/news-release-entry.py`（下称门禁），plist 里没有 `--code-sha`。
- 版本由 `/Users/kwin/projects/shiguang-news-publish/release-selection/code-sha` 决定（0600，40 位 SHA 加换行）。门禁要求同级 `checkout` 的 detached HEAD 与它相等、没有 `HALT`、目标在 `main` 上且 `News release validation` 为绿，再把它作为 `--code-sha` 传给 `tools/mac_publish.sh`。
- 所以换版只改两处：`checkout` 里的代码和 `code-sha`。**全程用 `kwin`，不用 root，不改 plist，不 `bootout`/`bootstrap`/`kickstart`。**
- 同时持有三把锁：`release-selection/lock`（门禁）、`checkout/.git/mac-publish/lock`（发布器）、`checkout/var/rebang/translate/.translate.lock`（每小时 `:20`、`:50` 的翻译任务，也从 `checkout` 运行代码）。

只在独立复核通过、目标已合入 `main`、该提交的 `News release validation` 为绿且本次获准时执行。不复制或改写 `tg.db`，不改 `refs.json`，不清 `HALT`，不手动补跑发布。脚本对 `tg.db` 只 `stat`；门禁自带的 `git status` 仍会由 Git 比较它，与每轮发布相同。

**1. 核对任务仍是上述机制**（只读）。`program` 须为 `/Library/ShiguangNewsPublish/news-release-entry.py`，`username` 须为 `kwin`，`state` 须为 `not running`。前两项不同就停，先更新本手册：

```sh
launchctl print system/local.shiguang.news-publish | grep -E '^.(program|username|state) ='
```

**2. 生成切换脚本**（换版和回退共用；核对直接调用线上门禁自己的函数）：

```sh
SWITCH=$(mktemp -d)/switch.py
cat > "$SWITCH" <<'PY'
import contextlib, fcntl, importlib.util, json, os, pwd, re, signal, stat, sys, tempfile, time
from pathlib import Path

ENTRY = '/Library/ShiguangNewsPublish/news-release-entry.py'
spec = importlib.util.spec_from_file_location('gate', ENTRY)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
git, require, CO, STATE = gate.git, gate.require, gate.CHECKOUT, gate.STATE
REFS, REQ, LAST = CO / '.git/mac-publish/refs.json', CO / 'var/rebang/translate-private/requests.sqlite3', STATE / 'last-switch'
MAIN, PAGES = 'refs/heads/main', 'refs/heads/gh-pages'
owner = pwd.getpwnam('kwin').pw_uid

def window():
    require(15 <= time.localtime().tm_min <= 35, 'outside the :15-:35 window')

@contextlib.contextmanager
def lock(path):
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)  # never creates the file
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == owner, f'unsafe lock file: {path}')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise gate.Locked from None
        yield
    finally:
        os.close(fd)

def data():
    """What must not change. tg.db is only stat'ed here."""
    db, req = (CO / 'tg.db').lstat(), REQ.lstat()
    require(stat.S_ISREG(db.st_mode) and not any(os.path.lexists(f'{CO}/tg.db{s}') for s in ('-journal', '-wal', '-shm')),
            'tg.db is not a plain file at rest')
    require(stat.S_ISREG(req.st_mode) and stat.S_IMODE(req.st_mode) == 0o600, 'requests.sqlite3 is not a 0600 file')
    require(stat.S_ISREG(REFS.lstat().st_mode), 'refs.json is not a regular file')
    return (db.st_ino, db.st_size, db.st_mtime_ns), req.st_ino, REFS.read_bytes()

def write(path, text):
    fd, temp = tempfile.mkstemp(dir=STATE)  # 0600
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)

def set_code(sha):
    git('restore', f'--source={sha}', '--staged', '--worktree', '--', '.', ':(top,exclude)tg.db')
    git('reset', '--mixed', '--no-refresh', sha)

def check(sha, before):
    gate.verify_checkout(sha)
    require(gate.read_target(owner) == sha, 'code-sha differs from HEAD')
    require(data() == before, 'tg.db, requests.sqlite3 or refs.json changed')

def say(text):
    with contextlib.suppress(OSError):  # a closed terminal must not stop the recovery
        os.write(2, (text + '\n').encode())

def interrupted(number, _):
    raise InterruptedError(f'signal {number}')

def main(mode, target):
    require(os.geteuid() == owner, 'run as kwin, not root')
    require(mode in ('switch', 'rollback') and gate.SHA.fullmatch(target), 'usage: switch|rollback FULL_SHA')
    window()
    with gate.hold_lock(owner), lock(CO / '.git/mac-publish/lock'), lock(CO / 'var/rebang/translate/.translate.lock'):
        # Read-only checks first: a refusal up to "fetch" leaves every file as it was.
        old = gate.read_target(owner)
        require(old != target, 'current version already equals the target')
        before = data()
        check(old, before)
        last = LAST.read_text() if os.path.lexists(LAST) else None
        if mode == 'rollback':
            require(last == f'switch {target} {old}\n', 'last-switch does not allow this rollback: ' + repr(last))
        refs = json.loads(before[2])
        require(set(refs) == {MAIN, PAGES} and gate.api('/git/ref/heads/gh-pages')['object']['sha'] == refs[PAGES],
                'remote gh-pages differs from refs.json')
        live = json.loads(gate.git_bytes('show', f'{refs[PAGES]}:build-info.json'))['source_commit']
        require(live == old or (mode == 'rollback' and live == target), f'published source_commit is {live}')

        gate.verify_main(target)  # fetches main
        tip = git('rev-parse', 'FETCH_HEAD')
        git('merge-base', '--is-ancestor', refs[MAIN], tip)
        entries = [git('ls-tree', '--full-tree', sha, '--', 'tg.db') for sha in (refs[MAIN], tip, target)]
        require(entries[0] == entries[1] and entries[2].startswith('100644 blob '), 'unexpected tg.db entry in Git')
        if mode == 'switch':
            git('merge-base', '--is-ancestor', old, target)
        run_id, check_id = gate.verify_checks(target)
        added = gate.git_bytes('diff', '--name-only', '--no-renames', '--diff-filter=A', '-z', old, target).split(b'\0')
        require(not any(p and os.path.lexists(os.path.join(os.fsencode(CO), p)) for p in added),
                'a local ignored file is in the way of a new tracked file')
        window()
        check(old, before)
        print(f'PRECHECK_OK OLD_SHA={old} TARGET={target} workflow_run={run_id} check_run={check_id}', flush=True)

        signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        for number in signals:
            signal.signal(number, interrupted)
        try:
            write(LAST, f'{mode} {old} {target}\n')
            set_code(target)
            write(STATE / 'code-sha', target + '\n')
            check(target, before)
            for number in signals:
                signal.signal(number, signal.SIG_IGN)
        except BaseException as error:
            for number in signals:
                signal.signal(number, signal.SIG_IGN)
            say(f'FAILED: {repr(error)}; restoring {old}')
            try:
                set_code(old)
                if gate.read_target(owner) != old:
                    write(STATE / 'code-sha', old + '\n')
                if last is not None:
                    write(LAST, last)
                elif os.path.lexists(LAST):
                    LAST.unlink()
                check(old, before)
            except BaseException as second:
                say(f'FREEZE: {repr(second)}; keep everything as is and report')
                return 3
            say(f'RECOVERED HEAD=code-sha={old}')
            return 2
        say(f'{mode.upper()}_OK HEAD=code-sha={target}; previous={old}')
        return 0

try:
    sys.exit(main(*sys.argv[1:]))
except gate.Locked:
    print('LOCKED: publish or translate is running; nothing changed', file=sys.stderr)
    sys.exit(75)
except Exception as error:
    print(f'REFUSED: {error}; version unchanged', file=sys.stderr)
    sys.exit(1)
PY
```

**3. 换版**（`:15–:35` 内）：

```sh
TARGET=<获批的 40 位合并提交 SHA>
/usr/bin/python3 -I "$SWITCH" switch "$TARGET"; echo "rc=$?"
```

脚本在锁内实录 `OLD_SHA`，并把 `switch OLD_SHA TARGET` 写入 `release-selection/last-switch`（0600）供回退使用。把输出的两个 SHA 记进回报。

| 退出码 | 含义 | 怎么办 |
| --- | --- | --- |
| 0 | `SWITCH_OK` / `ROLLBACK_OK` | 等下一个 `:05` 自然发布，做[健康检查](#上线只读健康检查) |
| 75 | 锁被占，零改动 | 发布常跑到 `:20` 前后，翻译 `:20` 启动；窗口内稍后重试，不要删锁文件 |
| 1 | 预检拒绝，代码和 `code-sha` 都没动 | 按提示处理；有 `HALT`、版本不一致时停下报告，不自行修 |
| 2 | 中途失败，代码和 `code-sha` 已恢复为 `OLD_SHA` | 报告原因，查清前不重试 |
| 3 | `FREEZE`，恢复也没能核实 | 保留现场，「🙋等阿欢」 |

若进程被强杀或断电，没有输出结果，也按 `FREEZE` 处理：代码与 `code-sha` 不一致时，门禁会拒绝发布。

## 回退

- **换版中途失败**：脚本已在锁内自动恢复，见上表退出码 2、3。
- **上线后健康检查失败**：立即报告，在 `:15–:35` 内重做第 1、2 步，然后执行下面的命令。不必等新版先发布；公网包是 `OLD_SHA` 或 `TARGET` 都可以回退。

  ```sh
  cat /Users/kwin/projects/shiguang-news-publish/release-selection/last-switch
  OLD_SHA=<上一行输出 switch OLD_SHA TARGET 的第二列，须与换版时的回报一致>
  /usr/bin/python3 -I "$SWITCH" rollback "$OLD_SHA"; echo "rc=$?"
  ```

  只能退回最近一次换版前的版本，且只能退一次。只回代码，不回灌数据，不重置远端引用。然后等下一个 `:05` 自然发布，按 `OLD_SHA` 做健康检查。
- 回退失败，或回退后健康检查仍失败：不重复尝试，保留现场，「🙋等阿欢」。

## 上线只读健康检查

等换版后的下一个 `:05` 轮次跑完（通常 `:20` 前后），再等接收端同步公网（通常 `:40` 前后）。公网没有 `build-info.json`（404），版本要看 `gh-pages` 根目录的那一份；发布工作区不更新 `origin/gh-pages`，所以按远端 SHA 取：

```sh
BASE=/Users/kwin/projects/shiguang-news-publish
grep -E '^(A-61 verified|published main=)' "$BASE/log/publish.log" | tail -2
tail -3 "$BASE/log/publish.err.log" | cut -c1-200
PAGES=$(git ls-remote https://github.com/kwinweng/shiguang-hot.git refs/heads/gh-pages | cut -f1); echo "gh-pages=$PAGES"
git -C "$BASE/checkout" show "${PAGES}:build-info.json" | grep -E 'source_commit|built_at'
curl -fsS https://news.kwinweng.com/data/meta.json | cmp - <(git -C "$BASE/checkout" show "${PAGES}:rebang/data/meta.json") && echo META_MATCH
curl -sS -o /dev/null -w 'home=%{http_code}\n' https://news.kwinweng.com/
ls "$BASE/checkout/.git/mac-publish/HALT" 2>/dev/null || echo NO_HALT
```

通过条件：`A-61 verified sha=` 和 `source_commit` 都等于本次目标（回退时为 `OLD_SHA`），`published main=… gh-pages=` 等于 `$PAGES`，`built_at` 晚于换版时间，并出现 `META_MATCH`、`home=200`、`NO_HALT`。只有 `META_MATCH` 没出现时，是接收端还没同步（约每 20 分钟一次，见 `deploy/news-sync.timer`），通常到 `:45` 前后再查；到下一个 `:05` 仍不匹配，发布器会拒绝该轮，立即报告。只读核验，不写数据、不重启、不读凭据。未核实不报已上线或已恢复；把结果和合并提交号回报给小玉米。

## 发布进程长时间卡死只读诊断与安全恢复

发布链路自带超时护栏：`tools/rebang_refresh.sh` 为各采集/建站步骤（`tgmeta` 720s、`hotsearch` 120s、`bloggers` 1080s、`ingest` 360s、可选 `brief` 300s、`build` 300s 且硬预留 120s 收尾预算）与整轮刷新（2400s）提供跨平台进程组硬超时（`SIGTERM` → `SIGKILL` 兜底），`tools/mac_publish.py` 也对 `git`（本地 120s / 远端 180s）、`curl`（60s）、`pipeline.py`（900s，15s 优雅落盘宽限）、`rebang_refresh.sh`（2520s）、构建打包（300s）及 `git push`（900s）设了阶段上限与进程组回收。若仍出现远超正常耗时（> 40 分钟）的占锁卡死，按以下顺序处理；**严禁跳过弹窗排查先盲杀，严禁直接 `kill -9`（可能打断 SQLite 写入留下 sidefiles 或脏库）**。

**1. 只读诊断（先查唯一顶层发布进程与 macOS `tccd` 外置盘弹窗）**

```sh
BASE=/Users/kwin/projects/shiguang-news-publish
launchctl print system/local.shiguang.news-publish | grep -E '^\t(state|pid|active count|last exit code) ='
ps -axo pid,ppid,pgid,stat,%cpu,time,etime,command | grep -E 'mac_publish\.py|rebang_refresh\.sh|pipeline\.py|rebang\.|x-inbox-pull|UserNotificationCenter' | grep -v grep
ls -lt "$BASE/checkout/var/rebang/logs"/refresh-*.log | head -3
python3 - <<'PY'
import os, signal, time
signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(TimeoutError('5s timeout')))
signal.alarm(5)
t0 = time.monotonic()
entries = os.listdir('/Volumes/kwin_SSD/Development/shiguang-data/x-inbox')
signal.alarm(0)
print(f'TCCD_PROBE_OK elapsed={time.monotonic()-t0:.4f}s entries={len(entries)}')
PY
```

- 若外置盘只读探测超时，或桌面存在 `UserNotificationCenter` / `tccd` 可移动卷宗权限弹窗：**先由机主在桌面点掉并放行弹窗**，再持续观察 **60 秒**（每 15 秒对比进程累计 CPU `TIME`、活跃子命令与 `refresh-*.log` 尾部）。
- **若 60 秒内进程自行恢复推进或自然退出释放锁：绝不发送任何信号**，等本轮自然结束即可。

**2. 确认真挂死且获授权后安全清理（限定唯一顶层 PGID，严禁直接 `kill -9`）**

- 仅当排除/处理弹窗后满 60 秒仍 `0.0%` CPU 且累计 `TIME` / 日志完全停滞，并在获得清理授权时，先核对 `launchctl` 报告的**唯一顶层 `mac_publish.py` PID** 且确认 `PID == PGID`：

  ```sh
  TOP_PID=$(launchctl print system/local.shiguang.news-publish | awk '/^\tpid = /{print $3}')
  ps -p "$TOP_PID" -o pid,ppid,pgid,stat,time,etime,command
  # 仅当输出唯一且为 mac_publish.py（PID == PGID）时，向该顶层进程组发 SIGTERM（自动级联清理内层会话）：
  kill -TERM -- "-$TOP_PID"
  ```

- 等待 10 秒，**跨全部进程组**核实所有发布/刷新/采集/推送/探测后代进程均已退出且锁文件无持有者（因 `mac_publish.py` 与 `rebang_refresh.sh` 以 `start_new_session=True` 建独立会话，不能只看单一 PGID；显式检查 `ps`/`lsof` 退出码，失败直接报错绝不误报 `NO_PUBLISHER_PROCS`）：

  ```sh
  python3 - <<'PY'
  import os, re, shutil, subprocess, sys

  base = '/Users/kwin/projects/shiguang-news-publish'
  co = f'{base}/checkout'
  ps = subprocess.run(['ps', '-axo', 'pid=,ppid=,pgid=,stat=,time=,etime=,command='],
                      capture_output=True, text=True)
  if ps.returncode != 0:
      sys.exit(f'CHECK_ERROR ps failed (rc={ps.returncode}): {ps.stderr.strip()}')

  me = os.getpid()
  pattern = re.compile(
      r'shiguang-news-publish|mac_publish\.(?:py|sh)|rebang_refresh\.sh|publish_pages\.sh|'
      r'write_build_info\.py|news-sync\.sh|pipeline\.py|x-inbox-pull|rebang-probe|'
      r'rebang\.(?:tgmeta|hotsearch|bloggers|ingest|brief|site)|'
      r'\bgit-remote-(?:https?|ssh)\b|\bgit\s+(?:.*\s)?(?:push|fetch|ls-remote|archive)\b|\bcurl\b'
  )
  matches = []
  for line in ps.stdout.splitlines():
      parts = line.strip().split(None, 6)
      if len(parts) < 7:
          continue
      pid = int(parts[0])
      if pid == me:
          continue
      if pattern.search(parts[6]):
          matches.append(line.strip())

  lsof_bin = shutil.which('lsof')
  if lsof_bin:
      lock_paths = [
          p for p in (
              f'{base}/release-selection/lock',
              f'{co}/.git/mac-publish/lock',
              f'{co}/var/rebang/.refresh.lock',
              f'{co}/var/rebang/translate/.translate.lock',
          ) if os.path.exists(p)
      ]
      if lock_paths:
          held = subprocess.run([lsof_bin, '-F', 'pc', '--', *lock_paths], capture_output=True, text=True)
          if held.returncode not in (0, 1):
              sys.exit(f'CHECK_ERROR lsof failed (rc={held.returncode}): {held.stderr.strip()}')
          if held.stdout.strip():
              matches.append('LSOF_LOCK_HOLDERS: ' + ' '.join(held.stdout.splitlines()))

  if matches:
      print('PUBLISHER_PROCS_FOUND:')
      print('\n'.join(matches))
      sys.exit(1)
  print('NO_PUBLISHER_PROCS')
  PY
  ```

- 若仍有进程因不可中断状态或新弹窗未能退出，立即如实上报，**不要硬上 `kill -9`**。

**3. 恢复后只读核验（逐项显式校验、仅 `ENOENT` 放行，不手动补跑）**

```sh
BASE=/Users/kwin/projects/shiguang-news-publish
launchctl print system/local.shiguang.news-publish | grep -E '^\t(state|pid|last exit code) ='
launchctl print system/local.shiguang.news-translate | grep -E '^\t(state|pid|last exit code) ='
python3 - <<'PY'
import errno, fcntl, os, stat, sys

base = '/Users/kwin/projects/shiguang-news-publish'
co = f'{base}/checkout'

def check_absent(path, label):
    try:
        os.lstat(path)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return True
        sys.exit(f'CHECK_ERROR {label}: {path}: {exc}')
    return False

print('NO_HALT' if check_absent(f'{co}/.git/mac-publish/HALT', 'HALT') else f'HALT_EXISTS: {co}/.git/mac-publish/HALT')

for name, path in (
    ('gate_lock', f'{base}/release-selection/lock'),
    ('publish_lock', f'{co}/.git/mac-publish/lock'),
    ('translate_lock', f'{co}/var/rebang/translate/.translate.lock'),
):
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        print(f'{name}=FREE')
        fcntl.flock(fd, fcntl.LOCK_UN)
    except BlockingIOError:
        print(f'{name}=HELD')
    finally:
        os.close(fd)

db_info = os.lstat(f'{co}/tg.db')
if not stat.S_ISREG(db_info.st_mode):
    sys.exit(f'CHECK_ERROR tg.db is not a regular file: mode={oct(db_info.st_mode)}')
print(f'TG_DB_STAT mode={stat.filemode(db_info.st_mode)} size={db_info.st_size} mtime={int(db_info.st_mtime)}')

present = [s for s in ('-journal', '-wal', '-shm') if not check_absent(f'{co}/tg.db{s}', f'tg.db{s}')]
print('NO_SQLITE_SIDEFILES' if not present else f'SQLITE_SIDEFILES_EXISTS: {present}')
PY
```

- 通过条件：跨组无残留进程（`NO_PUBLISHER_PROCS`）、`news-publish` 与 `news-translate` 均为 `not running`、`NO_HALT`、三把锁全 `FREE`（严禁删锁文件）、`TG_DB_STAT` 为常规文件且 `NO_SQLITE_SIDEFILES`、外置盘 5 秒只读探测 `TCCD_PROBE_OK`。若出现 `CHECK_ERROR`（含权限拒绝）、`HALT_EXISTS` 或 `SQLITE_SIDEFILES_EXISTS`，立即保留现场上报，绝不自动删除 `HALT` 或触碰 `tg.db`。
- 核验通过后**不手动触发发布**，等待下一个 `:05` 自然轮次；若需换版，在 `:15–:35` 窗口按[手动换代码版本](#手动换代码版本)执行。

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
